# WebAuthn Deploy Gate

A self-hosted deployment approval gate that uses WebAuthn (FIDO2) hardware authenticators to approve GitHub webhook-triggered deployments. Only you — holding the physical key — can approve a deploy.

## How it works

1. GitHub sends a webhook to `/webhook` after a push/release event.
2. The server queues a **pending deployment** (valid for 30 minutes).
3. You open the web UI, enter the deployment ID, and tap your hardware key.
4. WebAuthn verifies the assertion; on success the deployment is marked approved and `trigger_deploy()` fires.

---

## Requirements

- Docker + Docker Compose (recommended)
- A FIDO2 authenticator (YubiKey, Touch ID, Windows Hello, etc.)
- A domain pointed at your server (Caddy handles HTTPS automatically)
- Or: Python 3.10+ for local dev without Docker

---

## Quick start (Docker — recommended)

```bash
# 1. Clone and enter directory
git clone <your-repo>
cd webauthn-deploy-gate

# 2. Configure environment
cp .env.example .env
# Edit .env — generate a real SECRET_KEY:
python3 -c "import secrets; print(secrets.token_hex(32))"

# 3. Build and run
docker compose up -d --build

# 4. Open http://localhost:8000 and register your key

# Change the port:
HOST_PORT=9000 docker compose up -d
```

### Production with Caddy (auto-HTTPS)

```bash
# Edit Caddyfile — replace YOUR_DOMAIN, YOUR_IP, and email
docker compose up -d --build
# Caddy auto-provisions Let's Encrypt certs — zero config
```

### Useful commands

```bash
docker compose logs -f deploy-gate     # follow logs
docker compose exec deploy-gate python3 db.py  # reinit DB
docker compose down                    # stop
docker compose down -v                 # stop + wipe DB volume
```

---

## Quick start (local dev, no Docker)

```bash
# 1. Clone and enter directory
git clone <your-repo>
cd webauthn-deploy-gate

# 2. Create virtual environment
python3 -m venv venv
source venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment
cp .env.example .env
# Edit .env — at minimum generate a real SECRET_KEY:
python3 -c "import secrets; print(secrets.token_hex(32))"

# 5. Initialise database
python3 db.py

# 6. Run development server
python3 app.py
# Visit http://localhost:5000
```

---

## Environment variables

| Variable | Description | Default |
|---|---|---|
| `SECRET_KEY` | Flask session signing key — **change this** | `dev-insecure-key` |
| `WEBHOOK_SECRET` | GitHub webhook secret for HMAC-SHA256 verification | `""` |
| `RP_ID` | WebAuthn Relying Party ID (domain without scheme/port) | `localhost` |
| `RP_NAME` | Human-readable site name shown to authenticator | `Deploy Gate` |
| `ORIGIN` | Full origin the browser sends (`scheme://host[:port]`) | `http://localhost:5000` |
| `DB_PATH` | Path to SQLite database file | `gate.db` |
| `FLASK_ENV` | Set to `production` to enable `Secure` cookie flag | unset |

---

## Production deployment

### 1. Provision a server

A single small VPS (1 vCPU / 512 MB RAM) is sufficient. Only needs Docker.

```bash
curl -fsSL https://get.docker.com | sh
```

### 2. Deploy

```bash
git clone <your-repo> ~/deploy-gate
cd ~/deploy-gate
cp .env.example .env
```

### 3. Generate a strong SECRET_KEY

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

### 4. Set production env vars in `.env`

```
SECRET_KEY=<generated above>
WEBHOOK_SECRET=<same value as GitHub webhook secret>
RP_ID=your-domain.example.com
RP_NAME=Deploy Gate
ORIGIN=https://your-domain.example.com
```

### 5. Configure Caddy

Edit `Caddyfile`:
- Replace `YOUR_DOMAIN` with your actual domain
- Replace `YOUR_IP` with your static IP
- Replace the email address

### 6. Launch

```bash
docker compose up -d --build
```

That's it. Caddy auto-provisions HTTPS certificates from Let's Encrypt. No certbot, no renewal crons.

### 7. Configure GitHub webhook

In your repository → Settings → Webhooks → Add webhook:

- **Payload URL**: `https://your-domain.example.com/webhook`
- **Content type**: `application/json`
- **Secret**: same value as `WEBHOOK_SECRET` in `.env`
- **Events**: choose *Push* and/or *Releases*

---

## Usage

### Register your authenticator

1. Open `https://your-domain.example.com` from **your IP** (nginx restricts `/register`).
2. Enter an optional label (e.g. `YubiKey 5C NFC`).
3. Click **Register authenticator** and follow the browser/OS prompt.
4. You can register multiple authenticators (backup key, Touch ID, etc.).

### Approve a deployment

1. GitHub pushes a webhook; the server logs `Queued deployment <uuid>`.
2. Open the UI, paste the deployment UUID into the **Deployment ID** field.
3. Click **Approve with authenticator** and tap/touch your key.
4. On success the deployment is marked `approved` and `trigger_deploy()` is called (writes to `/tmp/deploys.log` by default — replace with your real deploy script).

### View pending deployments

Click **Refresh list** in the UI, or:

```bash
curl https://your-domain.example.com/pending
```

---

## Customising `trigger_deploy`

Edit `app.py`:

```python
def trigger_deploy(deploy_id: str):
    # Replace this with your real deploy logic, e.g.:
    import subprocess
    subprocess.run(["./scripts/deploy.sh", deploy_id], check=True)
    app.logger.info("Triggered deploy for %s", deploy_id)
```

---

## Security notes

- **Webhook signature**: Every `/webhook` request is HMAC-SHA256 verified against `WEBHOOK_SECRET`. Requests with wrong or missing signatures are rejected with 403.
- **IP allowlisting**: nginx restricts `/register` and `/approve/*` to your IP. `/webhook` is restricted to GitHub IP ranges.
- **Rate limiting**: Flask-Limiter enforces 10 requests/minute on all auth endpoints.
- **Clone detection**: If an authenticator's sign counter does not advance, the request is rejected with 403.
- **Session security**: Sessions are signed (`SECRET_KEY`), HttpOnly, SameSite=Strict. `Secure` flag is set in production.
- **No attestation stored server-side**: Only the public key and sign counter are persisted.
- **30-minute expiry**: Pending deployments expire automatically; the UI shows `expires_at`.

---

## Database schema

```sql
credentials (
    id TEXT PRIMARY KEY,          -- credential_id as hex
    public_key BLOB NOT NULL,     -- COSE-encoded public key bytes
    sign_count INTEGER DEFAULT 0,
    label TEXT,
    created_at TEXT
);

pending_deployments (
    id TEXT PRIMARY KEY,          -- UUID
    payload TEXT NOT NULL,        -- raw webhook JSON
    source TEXT,                  -- X-GitHub-Event header
    status TEXT DEFAULT 'pending',
    created_at TEXT,
    approved_at TEXT,
    expires_at TEXT
);

audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deploy_id TEXT,
    action TEXT,
    sign_count INTEGER,
    credential TEXT,
    ts TEXT
);
```

---

## File structure

```
.
├── .dockerignore
├── .env.example          Environment variable template
├── .gitignore
├── Caddyfile             Caddy reverse proxy — auto-HTTPS + IP allowlists
├── Dockerfile            Python 3.12 slim, non-root user
├── README.md
├── app.py                Flask application (all routes + WebAuthn logic)
├── config.py             Config class (loads from .env)
├── db.py                 SQLite helpers + schema init
├── docker-compose.yml    App + Caddy
├── gunicorn.conf.py      Gunicorn config (bare metal)
├── gunicorn_docker.conf.py  Gunicorn config (Docker — logs to stdout)
└── requirements.txt
```

---

## Troubleshooting

**`NotAllowedError` in browser** — The origin in `.env` must exactly match the browser's `window.location.origin`. For localhost: `http://localhost:5000`.

**`InvalidCBORData` or verification errors** — Make sure `RP_ID` is the bare domain (no `https://`, no port). `ORIGIN` must include the scheme and port if non-standard.

**Webhook returns 403** — The `WEBHOOK_SECRET` in `.env` must match the secret configured in GitHub exactly.

**Gunicorn workers restart** — Check `/tmp/deploy-gate-error.log` for tracebacks.
