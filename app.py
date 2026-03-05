import hashlib
import hmac
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

from flask import Flask, jsonify, request, session
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
    base64url_to_bytes,
)
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorAttachment,
    PublicKeyCredentialDescriptor,
    UserVerificationRequirement,
)

from config import Config
from db import get_db, init_db

app = Flask(__name__)
app.config.from_object(Config)

limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=[],
    storage_uri="memory://",
)

# Ensure DB is ready on startup
with app.app_context():
    init_db(app.config["DB_PATH"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now_utc():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def trigger_deploy(deploy_id: str):
    line = f"{_iso(_now_utc())} deploy_id={deploy_id}\n"
    try:
        with open("/tmp/deploys.log", "a") as fh:
            fh.write(line)
    except OSError as exc:
        app.logger.error("Could not write /tmp/deploys.log: %s", exc)
    app.logger.info("Triggered deploy for %s", deploy_id)


# ---------------------------------------------------------------------------
# Index – full single-page UI
# ---------------------------------------------------------------------------

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Deploy Gate</title>
  <style>
    *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: system-ui, sans-serif; background: #0f172a; color: #e2e8f0; min-height: 100vh; display: flex; align-items: center; justify-content: center; }
    .container { width: 100%; max-width: 540px; padding: 2rem; }
    h1 { font-size: 1.8rem; font-weight: 700; color: #f8fafc; margin-bottom: 0.25rem; }
    .subtitle { color: #94a3b8; font-size: 0.9rem; margin-bottom: 2rem; }
    .card { background: #1e293b; border: 1px solid #334155; border-radius: 0.75rem; padding: 1.5rem; margin-bottom: 1.5rem; }
    .card h2 { font-size: 1.1rem; font-weight: 600; color: #f1f5f9; margin-bottom: 1rem; }
    label { display: block; font-size: 0.85rem; color: #94a3b8; margin-bottom: 0.4rem; margin-top: 0.8rem; }
    input[type="text"] { width: 100%; padding: 0.55rem 0.75rem; background: #0f172a; border: 1px solid #334155; border-radius: 0.5rem; color: #f1f5f9; font-size: 0.9rem; outline: none; transition: border-color 0.15s; }
    input[type="text"]:focus { border-color: #6366f1; }
    button { margin-top: 1rem; width: 100%; padding: 0.65rem; background: #6366f1; color: #fff; border: none; border-radius: 0.5rem; font-size: 0.95rem; font-weight: 600; cursor: pointer; transition: background 0.15s; }
    button:hover:not(:disabled) { background: #4f46e5; }
    button:disabled { opacity: 0.5; cursor: not-allowed; }
    .status { margin-top: 0.85rem; padding: 0.6rem 0.75rem; border-radius: 0.5rem; font-size: 0.875rem; display: none; }
    .status.info  { background: #1e3a5f; color: #93c5fd; display: block; }
    .status.ok    { background: #14532d; color: #86efac; display: block; }
    .status.error { background: #4c0519; color: #fca5a5; display: block; }
  </style>
</head>
<body>
<div class="container">
  <h1>Deploy Gate</h1>
  <p class="subtitle">WebAuthn self-approval deployment gate</p>

  <!-- Register -->
  <div class="card">
    <h2>Register Authenticator</h2>
    <label for="reg-label">Device label (optional)</label>
    <input type="text" id="reg-label" placeholder="e.g. YubiKey 5C" />
    <button id="reg-btn">Register authenticator</button>
    <div class="status" id="reg-status"></div>
  </div>

  <!-- Approve -->
  <div class="card">
    <h2>Approve Deployment</h2>
    <label for="deploy-id">Deployment ID</label>
    <input type="text" id="deploy-id" placeholder="paste deployment UUID here" />
    <button id="approve-btn">Approve with authenticator</button>
    <div class="status" id="approve-status"></div>
  </div>

  <!-- Pending -->
  <div class="card">
    <h2>Pending Deployments</h2>
    <button id="refresh-btn" style="background:#334155">Refresh list</button>
    <div id="pending-list" style="margin-top:1rem;font-size:0.85rem;color:#94a3b8">Click refresh to load.</div>
  </div>
</div>

<script>
// ── base64url helpers ────────────────────────────────────────────────────────
function b64urlToBuffer(b64url) {
  const padded = b64url.replace(/-/g, '+').replace(/_/g, '/');
  const bin = atob(padded);
  return Uint8Array.from(bin, c => c.charCodeAt(0));
}

function bufferToB64url(buf) {
  const bytes = buf instanceof ArrayBuffer ? new Uint8Array(buf) : buf;
  let bin = '';
  bytes.forEach(b => bin += String.fromCharCode(b));
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=/g, '');
}

// Recursively convert base64url strings to ArrayBuffers for specific fields
function decodeCredentialFields(obj, fields) {
  for (const f of fields) {
    if (obj[f]) obj[f] = b64urlToBuffer(obj[f]);
  }
  return obj;
}

// ── POST helper ─────────────────────────────────────────────────────────────
async function postJSON(url, body) {
  const res = await fetch(url, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || data.message || res.statusText);
  return data;
}

function setStatus(el, type, msg) {
  el.className = 'status ' + type;
  el.textContent = msg;
}

// ── Registration ─────────────────────────────────────────────────────────────
document.getElementById('reg-btn').addEventListener('click', async () => {
  const btn = document.getElementById('reg-btn');
  const statusEl = document.getElementById('reg-status');
  const label = document.getElementById('reg-label').value.trim();
  btn.disabled = true;
  setStatus(statusEl, 'info', 'Starting registration…');

  try {
    // 1. Begin
    const opts = await postJSON('/register/begin', {});

    // 2. Decode fields for navigator.credentials.create
    opts.challenge = b64urlToBuffer(opts.challenge);
    opts.user.id = b64urlToBuffer(opts.user.id);
    if (opts.excludeCredentials) {
      opts.excludeCredentials = opts.excludeCredentials.map(c => ({
        ...c,
        id: b64urlToBuffer(c.id),
      }));
    }

    // 3. Create credential
    const cred = await navigator.credentials.create({ publicKey: opts });

    // 4. Encode response for transport
    const credJSON = {
      id: cred.id,
      rawId: bufferToB64url(cred.rawId),
      type: cred.type,
      response: {
        clientDataJSON: bufferToB64url(cred.response.clientDataJSON),
        attestationObject: bufferToB64url(cred.response.attestationObject),
      },
    };
    if (cred.response.getTransports) credJSON.response.transports = cred.response.getTransports();

    // 5. Complete
    const result = await postJSON('/register/complete', { credential: credJSON, label });
    setStatus(statusEl, 'ok', 'Registered! credential id: ' + result.credential_id);
  } catch (err) {
    setStatus(statusEl, 'error', err.message);
  } finally {
    btn.disabled = false;
  }
});

// ── Approve ──────────────────────────────────────────────────────────────────
document.getElementById('approve-btn').addEventListener('click', async () => {
  const btn = document.getElementById('approve-btn');
  const statusEl = document.getElementById('approve-status');
  const deployId = document.getElementById('deploy-id').value.trim();
  if (!deployId) { setStatus(statusEl, 'error', 'Enter a deployment ID.'); return; }
  btn.disabled = true;
  setStatus(statusEl, 'info', 'Starting authentication…');

  try {
    // 1. Begin
    const opts = await postJSON(`/approve/${deployId}/begin`, {});

    // 2. Decode
    opts.challenge = b64urlToBuffer(opts.challenge);
    if (opts.allowCredentials) {
      opts.allowCredentials = opts.allowCredentials.map(c => ({
        ...c,
        id: b64urlToBuffer(c.id),
      }));
    }

    // 3. Get assertion
    const assertion = await navigator.credentials.get({ publicKey: opts });

    // 4. Encode
    const assertJSON = {
      id: assertion.id,
      rawId: bufferToB64url(assertion.rawId),
      type: assertion.type,
      response: {
        clientDataJSON: bufferToB64url(assertion.response.clientDataJSON),
        authenticatorData: bufferToB64url(assertion.response.authenticatorData),
        signature: bufferToB64url(assertion.response.signature),
        userHandle: assertion.response.userHandle ? bufferToB64url(assertion.response.userHandle) : null,
      },
    };

    // 5. Complete
    const result = await postJSON(`/approve/${deployId}/complete`, assertJSON);
    setStatus(statusEl, 'ok', 'Deployment approved! status: ' + result.status);
  } catch (err) {
    setStatus(statusEl, 'error', err.message);
  } finally {
    btn.disabled = false;
  }
});

// ── Pending list ─────────────────────────────────────────────────────────────
document.getElementById('refresh-btn').addEventListener('click', async () => {
  const listEl = document.getElementById('pending-list');
  listEl.textContent = 'Loading…';
  try {
    const res = await fetch('/pending');
    const data = await res.json();
    if (!data.length) { listEl.textContent = 'No pending deployments.'; return; }
    listEl.innerHTML = data.map(d =>
      `<div style="border:1px solid #334155;border-radius:0.4rem;padding:0.6rem;margin-bottom:0.5rem">
        <strong style="color:#f1f5f9">${d.id}</strong><br/>
        source: ${d.source || '—'} &nbsp;|&nbsp; expires: ${d.expires_at}
       </div>`
    ).join('');
  } catch (err) {
    listEl.textContent = 'Error: ' + err.message;
  }
});
</script>
</body>
</html>
"""


@app.get("/")
def index():
    return INDEX_HTML, 200, {"Content-Type": "text/html; charset=utf-8"}


# ---------------------------------------------------------------------------
# Webhook
# ---------------------------------------------------------------------------

@app.post("/webhook")
def webhook():
    sig_header = request.headers.get("X-Hub-Signature-256", "")
    secret = app.config["WEBHOOK_SECRET"].encode()
    expected = "sha256=" + hmac.new(secret, request.data, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig_header, expected):
        return jsonify({"error": "invalid signature"}), 403

    deploy_id = str(uuid.uuid4())
    now = _now_utc()
    expires = _iso(now + timedelta(minutes=30))
    source = request.headers.get("X-GitHub-Event", "unknown")

    conn = get_db(app.config["DB_PATH"])
    conn.execute(
        "INSERT INTO pending_deployments (id, payload, source, expires_at) VALUES (?, ?, ?, ?)",
        (deploy_id, request.data.decode("utf-8", errors="replace"), source, expires),
    )
    conn.commit()
    conn.close()
    app.logger.info("Queued deployment %s from %s", deploy_id, source)
    return jsonify({"status": "queued", "deploy_id": deploy_id}), 202


# ---------------------------------------------------------------------------
# Pending
# ---------------------------------------------------------------------------

@app.get("/pending")
def pending():
    conn = get_db(app.config["DB_PATH"])
    rows = conn.execute(
        "SELECT id, source, expires_at, created_at FROM pending_deployments WHERE status = 'pending' ORDER BY created_at DESC"
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

@app.post("/register/begin")
@limiter.limit("10/minute")
def register_begin():
    opts = generate_registration_options(
        rp_id=app.config["RP_ID"],
        rp_name=app.config["RP_NAME"],
        user_id=b"owner",
        user_name="owner",
        user_display_name="Owner",
        attestation=AttestationConveyancePreference.NONE,
        timeout=60000,
    )
    session["reg_challenge"] = opts.challenge
    return options_to_json(opts), 200, {"Content-Type": "application/json"}


@app.post("/register/complete")
@limiter.limit("10/minute")
def register_complete():
    challenge = session.pop("reg_challenge", None)
    if challenge is None:
        return jsonify({"error": "no challenge in session"}), 400

    body = request.get_json(force=True)
    if not body or "credential" not in body:
        return jsonify({"error": "missing credential"}), 400

    try:
        verification = verify_registration_response(
            credential=body["credential"],
            expected_challenge=challenge,
            expected_rp_id=app.config["RP_ID"],
            expected_origin=app.config["ORIGIN"],
            require_user_verification=True,
        )
    except Exception as exc:
        app.logger.warning("Registration failed: %s", exc)
        return jsonify({"error": str(exc)}), 400

    cred_id = verification.credential_id.hex()
    public_key = verification.credential_public_key
    sign_count = verification.sign_count
    label = body.get("label", "")

    conn = get_db(app.config["DB_PATH"])
    conn.execute(
        "INSERT OR REPLACE INTO credentials (id, public_key, sign_count, label) VALUES (?, ?, ?, ?)",
        (cred_id, public_key, sign_count, label),
    )
    conn.commit()
    conn.close()
    app.logger.info("Registered credential %s (label=%s)", cred_id[:16], label)
    return jsonify({"status": "registered", "credential_id": cred_id})


# ---------------------------------------------------------------------------
# Approval
# ---------------------------------------------------------------------------

@app.post("/approve/<deploy_id>/begin")
@limiter.limit("10/minute")
def approve_begin(deploy_id):
    conn = get_db(app.config["DB_PATH"])
    row = conn.execute(
        "SELECT id, status, expires_at FROM pending_deployments WHERE id = ?",
        (deploy_id,),
    ).fetchone()
    conn.close()

    if row is None:
        return jsonify({"error": "deployment not found"}), 404
    if row["status"] != "pending":
        return jsonify({"error": "deployment is not pending"}), 409

    expires = datetime.strptime(row["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    if _now_utc() > expires:
        return jsonify({"error": "deployment has expired"}), 410

    conn = get_db(app.config["DB_PATH"])
    creds = conn.execute("SELECT id FROM credentials").fetchall()
    conn.close()

    allow_credentials = [
        PublicKeyCredentialDescriptor(id=bytes.fromhex(r["id"]))
        for r in creds
    ]

    opts = generate_authentication_options(
        rp_id=app.config["RP_ID"],
        allow_credentials=allow_credentials,
        user_verification=UserVerificationRequirement.REQUIRED,
        timeout=60000,
    )
    session["auth_challenge"] = opts.challenge
    session["auth_deploy_id"] = deploy_id
    return options_to_json(opts), 200, {"Content-Type": "application/json"}


@app.post("/approve/<deploy_id>/complete")
@limiter.limit("10/minute")
def approve_complete(deploy_id):
    challenge = session.pop("auth_challenge", None)
    session_deploy_id = session.pop("auth_deploy_id", None)

    if challenge is None or session_deploy_id != deploy_id:
        return jsonify({"error": "invalid or mismatched session"}), 400

    body = request.get_json(force=True)
    if not body:
        return jsonify({"error": "missing body"}), 400

    # Determine which credential was used
    raw_id = body.get("id") or body.get("rawId")
    if not raw_id:
        return jsonify({"error": "missing credential id"}), 400

    # raw_id may arrive as base64url string; convert to hex for DB lookup
    try:
        cred_id_bytes = base64url_to_bytes(raw_id)
    except Exception:
        return jsonify({"error": "invalid credential id encoding"}), 400
    cred_id_hex = cred_id_bytes.hex()

    conn = get_db(app.config["DB_PATH"])
    cred_row = conn.execute(
        "SELECT id, public_key, sign_count FROM credentials WHERE id = ?",
        (cred_id_hex,),
    ).fetchone()
    conn.close()

    if cred_row is None:
        return jsonify({"error": "credential not registered"}), 404

    stored_public_key = bytes(cred_row["public_key"])
    stored_sign_count = int(cred_row["sign_count"])

    try:
        verification = verify_authentication_response(
            credential=body,
            expected_challenge=challenge,
            expected_rp_id=app.config["RP_ID"],
            expected_origin=app.config["ORIGIN"],
            credential_public_key=stored_public_key,
            credential_current_sign_count=stored_sign_count,
            require_user_verification=True,
        )
    except Exception as exc:
        app.logger.warning("Authentication failed: %s", exc)
        return jsonify({"error": str(exc)}), 400

    new_sign_count = verification.new_sign_count

    # Clone detection
    if stored_sign_count != 0 and new_sign_count <= stored_sign_count:
        app.logger.error(
            "Clone detected for credential %s: stored=%d new=%d",
            cred_id_hex[:16], stored_sign_count, new_sign_count,
        )
        return jsonify({"error": "authenticator clone detected"}), 403

    now_iso = _iso(_now_utc())

    conn = get_db(app.config["DB_PATH"])
    conn.execute(
        "UPDATE credentials SET sign_count = ? WHERE id = ?",
        (new_sign_count, cred_id_hex),
    )
    conn.execute(
        "UPDATE pending_deployments SET status = 'approved', approved_at = ? WHERE id = ?",
        (now_iso, deploy_id),
    )
    conn.execute(
        "INSERT INTO audit_log (deploy_id, action, sign_count, credential) VALUES (?, ?, ?, ?)",
        (deploy_id, "approved", new_sign_count, cred_id_hex),
    )
    conn.commit()
    conn.close()

    trigger_deploy(deploy_id)
    app.logger.info("Deployment %s approved via credential %s", deploy_id, cred_id_hex[:16])
    return jsonify({"status": "approved", "deploy_id": deploy_id})


if __name__ == "__main__":
    app.run(debug=True, port=5000)
