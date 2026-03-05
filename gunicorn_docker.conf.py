import os

bind = "0.0.0.0:8000"
workers = int(os.environ.get("GUNICORN_WORKERS", "2"))
timeout = 30
accesslog = "-"      # stdout (docker logs)
errorlog = "-"       # stderr (docker logs)
