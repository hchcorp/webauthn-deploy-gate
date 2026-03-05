import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-insecure-key")
    WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")
    RP_ID = os.environ.get("RP_ID", "localhost")
    RP_NAME = os.environ.get("RP_NAME", "Deploy Gate")
    ORIGIN = os.environ.get("ORIGIN", "http://localhost:5000")
    DB_PATH = os.environ.get("DB_PATH", "gate.db")

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Strict"
    PERMANENT_SESSION_LIFETIME = 300

    SESSION_COOKIE_SECURE = os.environ.get("FLASK_ENV") == "production"
