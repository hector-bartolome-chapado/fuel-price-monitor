"""
Configuration module for the Fuel Price Monitor.
Loads settings from environment variables (.env file).
"""
import json
import os
from datetime import timedelta
from urllib.parse import urlparse
from dotenv import load_dotenv

load_dotenv()

# Base directory of the project
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)
DELIVERY_SNAPSHOT_DIR = os.path.join(DATA_DIR, "delivery_import_snapshots")
os.makedirs(DELIVERY_SNAPSHOT_DIR, exist_ok=True)


def _parse_json_env(name, default):
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


class Config:
    """Application configuration loaded from environment."""

    # --- Email (IMAP) ---
    IMAP_SERVER = os.getenv("IMAP_SERVER", "imap.example-company.com")
    IMAP_PORT = int(os.getenv("IMAP_PORT", "993"))
    EMAIL_ADDRESS = os.getenv("EMAIL_ADDRESS", "operations@example-company.com")
    EMAIL_PASSWORD = os.getenv("EMAIL_PASSWORD", "")
    # Comma-separated list of folders to scan (e.g. "INBOX,Precios")
    IMAP_FOLDERS = [
        folder.strip()
        for folder in os.getenv("IMAP_FOLDERS", "INBOX").split(",")
        if folder.strip()
    ]
    # Overlap between consecutive checks to avoid missing boundary emails
    IMAP_FETCH_OVERLAP_MINUTES = int(os.getenv("IMAP_FETCH_OVERLAP_MINUTES", "2"))
    # Startup/manual fallback lookback when no previous run is available
    IMAP_STARTUP_LOOKBACK_HOURS = int(os.getenv("IMAP_STARTUP_LOOKBACK_HOURS", "24"))
    IMAP_MANUAL_LOOKBACK_HOURS = int(os.getenv("IMAP_MANUAL_LOOKBACK_HOURS", "24"))
    # Dedup query window (days) when fetching with overlap/lookback
    IMAP_DEDUP_LOOKBACK_DAYS = int(os.getenv("IMAP_DEDUP_LOOKBACK_DAYS", "2"))
    IMAP_SOCKET_TIMEOUT_SECONDS = int(os.getenv("IMAP_SOCKET_TIMEOUT_SECONDS", "30"))
    EMAIL_CHECK_MAX_RUNTIME_SECONDS = int(os.getenv("EMAIL_CHECK_MAX_RUNTIME_SECONDS", "50"))
    VEEDER_EMAIL_SENDERS = [
        sender.strip().lower()
        for sender in os.getenv("VEEDER_EMAIL_SENDERS", "").split(",")
        if sender.strip()
    ]
    VEEDER_EMAIL_SUBJECT = os.getenv("VEEDER_EMAIL_SUBJECT", "TANQUES VEEDER ROOT").strip()

    # --- WhatsApp (CallMeBot) ---
    WHATSAPP_PHONE = os.getenv("WHATSAPP_PHONE", "")
    WHATSAPP_API_KEY = os.getenv("WHATSAPP_API_KEY", "")

    # --- Business Constants ---
    TRANSPORT_COST_PER_LITER = float(os.getenv("TRANSPORT_COST_PER_LITER", "0.01248"))
    FUEL_VAT_RATE = float(os.getenv("FUEL_VAT_RATE", "0.21"))
    TRANSPORT_VAT_RATE = float(os.getenv("TRANSPORT_VAT_RATE", "0.21"))
    STOCK_ALERT_THRESHOLD = int(os.getenv("STOCK_ALERT_THRESHOLD", "10000"))
    CISTERN_SIZE = int(os.getenv("CISTERN_SIZE", "32000"))

    # --- Tank Configuration ---
    TANK_GA   = [int(x) for x in os.getenv("TANK_GA",   "40000").split(",")]
    TANK_GB   = [int(x) for x in os.getenv("TANK_GB",   "40000,30000").split(",")]
    TANK_SP95 = [int(x) for x in os.getenv("TANK_SP95", "40000").split(",")]

    # --- Database ---
    # Prefer Supabase (DATABASE_URL), fall back to local SQLite
    _db_url = os.getenv("DATABASE_URL", "")
    if _db_url:
        # SQLAlchemy requires 'postgresql://' instead of 'postgres://'
        _normalized_db_url = _db_url.replace("postgres://", "postgresql://", 1)
        _parsed_db_url = urlparse(_normalized_db_url)
        _db_host = (_parsed_db_url.hostname or "").strip().lower()

        # Resolve postgres driver:
        # - DB_DRIVER=psycopg2 => postgresql://...
        # - DB_DRIVER=psycopg  => postgresql+psycopg://...
        # - DB_DRIVER=auto     => use psycopg if installed, else default.
        _db_driver = os.getenv("DB_DRIVER", "auto").strip().lower()
        if _db_driver not in ("auto", "psycopg", "psycopg2"):
            _db_driver = "auto"

        _use_psycopg = False
        if _db_driver == "psycopg":
            _use_psycopg = True
        elif _db_driver == "auto":
            try:
                import psycopg  # noqa: F401
                _use_psycopg = True
            except Exception:
                _use_psycopg = False

        if _use_psycopg and _normalized_db_url.startswith("postgresql://"):
            SQLALCHEMY_DATABASE_URI = _normalized_db_url.replace(
                "postgresql://", "postgresql+psycopg://", 1
            )
        else:
            SQLALCHEMY_DATABASE_URI = _normalized_db_url

        # Hosted providers usually require SSL, but a local PostgreSQL instance
        # on Windows often does not support it. Allow override and default to
        # disable for localhost / 127.0.0.1 / ::1.
        _db_sslmode = os.getenv("DB_SSLMODE", "").strip().lower()
        if not _db_sslmode:
            if _db_host in {"localhost", "127.0.0.1", "::1"}:
                _db_sslmode = "disable"
            else:
                _db_sslmode = "require"

        SQLALCHEMY_ENGINE_OPTIONS = {
            "pool_pre_ping": True,
            "pool_size": 5,
            "max_overflow": 10,
        }
        if _db_sslmode:
            SQLALCHEMY_ENGINE_OPTIONS["connect_args"] = {"sslmode": _db_sslmode}
    else:
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{os.path.join(DATA_DIR, 'fuel_prices.db')}"
        SQLALCHEMY_ENGINE_OPTIONS = {
            "connect_args": {"timeout": 30},
        }
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # --- Gemini AI ---
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

    # --- Flask ---
    SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "dev-secret-change-me")
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = os.getenv("SESSION_COOKIE_SAMESITE", "Lax")
    SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes", "on"}
    PERMANENT_SESSION_LIFETIME = timedelta(
        minutes=int(os.getenv("AUTH_SESSION_MINUTES", "480"))
    )

    # --- Web authentication ---
    AUTH_USERNAME = os.getenv("AUTH_USERNAME", "").strip()
    AUTH_PASSWORD_HASH = os.getenv("AUTH_PASSWORD_HASH", "").strip()
    AUTH_MAX_ATTEMPTS = int(os.getenv("AUTH_MAX_ATTEMPTS", "5"))
    AUTH_LOCKOUT_SECONDS = int(os.getenv("AUTH_LOCKOUT_SECONDS", "900"))

    # --- App ---
    APP_PORT = int(os.getenv("APP_PORT", "5000"))
    EMAIL_CHECK_HOURS = os.getenv("EMAIL_CHECK_HOURS", "*")
    EMAIL_CHECK_MINUTE = os.getenv("EMAIL_CHECK_MINUTE", "*")

    # --- Delivery routing / Proconsi ---
    PROCONSI_DBF_SOURCE_PATH = os.getenv("PROCONSI_DBF_SOURCE_PATH", "").strip()
    PROCONSI_DBF_TABLE_NAME = os.getenv("PROCONSI_DBF_TABLE_NAME", "").strip()
    PROCONSI_DBF_ENCODING = os.getenv("PROCONSI_DBF_ENCODING", "cp1252").strip() or "cp1252"
    PROCONSI_IMPORT_HOUR = int(os.getenv("PROCONSI_IMPORT_HOUR", "9"))
    PROCONSI_IMPORT_MINUTE = int(os.getenv("PROCONSI_IMPORT_MINUTE", "0"))
    PROCONSI_SNAPSHOT_DIR = os.getenv("PROCONSI_SNAPSHOT_DIR", DELIVERY_SNAPSHOT_DIR)
    PROCONSI_MAPPING_FILE = os.getenv(
        "PROCONSI_MAPPING_FILE",
        os.path.join(BASE_DIR, "config", "proconsi_mapping.json"),
    )

    GEOCODE_PROVIDER = os.getenv("GEOCODE_PROVIDER", "geoapify").strip().lower()
    GEOAPIFY_API_KEY = os.getenv("GEOAPIFY_API_KEY", "").strip()
    GEOAPIFY_BASE_URL = os.getenv(
        "GEOAPIFY_BASE_URL", "https://api.geoapify.com/v1/geocode/search"
    ).strip()
    NOMINATIM_BASE_URL = os.getenv(
        "NOMINATIM_BASE_URL", "https://nominatim.openstreetmap.org/search"
    ).strip()
    GEOCODE_MIN_DELAY_MS = int(os.getenv("GEOCODE_MIN_DELAY_MS", "1200"))
    GEOCODE_USER_AGENT = os.getenv("GEOCODE_USER_AGENT", "FuelPriceMonitor/1.0").strip()
    GEOCODE_AUTO_VALIDATE_THRESHOLD = float(os.getenv("GEOCODE_AUTO_VALIDATE_THRESHOLD", "0.68"))

    ROUTING_PROVIDER = os.getenv("ROUTING_PROVIDER", "openrouteservice").strip().lower()
    ORS_API_KEY = os.getenv("ORS_API_KEY", "").strip()
    ROUTE_MAX_STOPS_PER_MAPS_LINK = int(os.getenv("ROUTE_MAX_STOPS_PER_MAPS_LINK", "8"))
    GOOGLE_MAPS_TRAVELMODE = os.getenv("GOOGLE_MAPS_TRAVELMODE", "driving").strip()

    DEFAULT_BASE = _parse_json_env(
        "DEFAULT_BASE",
        {
            "name": "Example Depot",
            "lat": 37.3891,
            "lon": -5.9845,
            "address": "Example base address",
        },
    )
    DEFAULT_GAS_CENTERS = _parse_json_env(
        "DEFAULT_GAS_CENTERS",
        [
            {
                "code": "GC1",
                "name": "DEPOT A",
                "lat": 37.4020,
                "lon": -5.9900,
                "address": "Example depot A address",
            },
            {
                "code": "GC2",
                "name": "DEPOT B",
                "lat": 37.3600,
                "lon": -5.9600,
                "address": "Example depot B address",
            },
        ],
    )
    DEFAULT_VEHICLES = _parse_json_env(
        "DEFAULT_VEHICLES",
        [
            {
                "name": "Cisterna Reparto",
                "legacy_names": ["Cisterna GOA"],
                "product_code": "MIXED",
                "capacity_liters": 10800,
                "goa_capacity_liters": 7200,
                "gob_capacity_liters": 3600,
                "start_name": "Example Depot",
                "start_lat": 37.3891,
                "start_lon": -5.9845,
            },
            {
                "name": "Cisterna GOB",
                "product_code": "GOB",
                "capacity_liters": 32000,
                "start_name": "Example Depot",
                "start_lat": 37.3891,
                "start_lon": -5.9845,
            },
            {
                "name": "Cisterna SP95",
                "product_code": "SP95",
                "capacity_liters": 32000,
                "start_name": "Example Depot",
                "start_lat": 37.3891,
                "start_lon": -5.9845,
            },
        ],
    )

    # --- Products ---
    PRODUCTS = {
        "GOA":  "Gasóleo A",
        "GOB":  "Gasóleo B",
        "SP95": "Sin Plomo 95",
    }
