FROM python:3.12-slim

WORKDIR /app

# System deps
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libffi-dev \
    && rm -rf /var/lib/apt/lists/*

# Python deps
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# App code
COPY . .

# DB lives in a volume
ENV DB_PATH=/data/gate.db

# Init DB on first run (idempotent)
RUN python db.py || true

EXPOSE 8000

# Non-root user
RUN useradd -r -s /bin/false appuser && \
    mkdir -p /data /app/logs && \
    chown -R appuser:appuser /data /app/logs
USER appuser

CMD ["gunicorn", "-c", "gunicorn_docker.conf.py", "app:app"]
