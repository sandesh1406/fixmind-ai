"""Central configuration. All secrets come from environment variables / .env (never hard-coded)."""
import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _int(name, default):
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def _float(name, default):
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "")  # set in .env; app generates a random one if empty
    MAX_CONTENT_LENGTH = _int("MAX_UPLOAD_MB", 25) * 1024 * 1024
    FORCE_HTTPS = os.getenv("FORCE_HTTPS", "0").strip().lower() in ("1", "true", "yes")
    SESSION_HOURS = _int("SESSION_HOURS", 8)
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

    # --- MySQL (no defaults for credentials) ---
    MYSQL_HOST = os.getenv("MYSQL_HOST", "localhost")
    MYSQL_PORT = _int("MYSQL_PORT", 3306)
    MYSQL_USER = os.getenv("MYSQL_USER", "")
    MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
    MYSQL_DATABASE = os.getenv("MYSQL_DATABASE", "fixmind_ai")
    MYSQL_SSL = os.getenv("MYSQL_SSL", "0").strip().lower() in ("1", "true", "yes")
    MYSQL_SSL_CA = os.getenv("MYSQL_SSL_CA", "").strip()

    # --- Gemini ---
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")
    GEMINI_FALLBACK_MODELS = [m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.5-flash-lite").split(",") if m.strip()]
    GEMINI_TIMEOUT_S = _float("GEMINI_TIMEOUT_S", 12)

    # --- Paths ---
    DATASET_PATH = BASE_DIR / "data" / "ai4i2020.csv"
    MODEL_DIR = BASE_DIR / "models"
    UPLOAD_DIR = BASE_DIR / "uploads"
    MANUAL_DIR = UPLOAD_DIR / "manuals"
    REPORT_DIR = BASE_DIR / "reports"

    # --- Simulation / alerting ---
    SIM_INTERVAL_S = _float("SIM_INTERVAL_S", 2.0)
    ALERT_CLEAR_TICKS = _int("ALERT_CLEAR_TICKS", 3)        # normal ticks before an alert auto-resolves
    ALERT_DOWNGRADE_TICKS = _int("ALERT_DOWNGRADE_TICKS", 3)  # lower-severity ticks before severity drops
    ALERT_COOLDOWN_S = _int("ALERT_COOLDOWN_S", 60)          # suppress re-alert after a user resolves it
    WARN_PROB = _float("WARN_PROB", 0.10)    # ML failure probability for yellow warning
    HIGH_PROB = _float("HIGH_PROB", 0.30)    # ML failure probability for orange high-risk
    ALLOWED_MANUAL_EXT = {".pdf", ".txt", ".md"}
