"""Django settings for the TrdoMode backend.

All environment-specific values come from environment variables (or backend/.env
in development). See .env.example for the full list.
"""

from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote, urlparse
import os
import sys
import re

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BASE_DIR.parent
load_dotenv(BASE_DIR / ".env")


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def env_bool(name: str, default: bool = False) -> bool:
    return env(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [x.strip() for x in env(name, default).split(",") if x.strip()]


DEBUG = env_bool("DJANGO_DEBUG", False)
SECRET_KEY = env("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = "dev-only-insecure-key-do-not-use-in-production"
    else:
        raise RuntimeError("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is false")

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "apps.core",
    "apps.accounts",
    "apps.marketdata",
    "apps.trading",
    "apps.brokers",
    "apps.quant",
    "apps.aimonitor",
    "apps.fno",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.gzip.GZipMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "trdomode.urls"
WSGI_APPLICATION = "trdomode.wsgi.application"
ASGI_APPLICATION = "trdomode.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]


# --- Database --------------------------------------------------------------
def parse_database_url(url: str) -> dict:
    """postgres://user:pass@host:port/name or mysql://user:pass@host:port/name (MariaDB uses the mysql scheme)."""
    u = urlparse(url)
    common = {
        "NAME": unquote(u.path.lstrip("/")),
        "USER": unquote(u.username or ""),
        "PASSWORD": unquote(u.password or ""),
        "HOST": u.hostname or "",
        "PORT": str(u.port or ""),
        # runserver serves every request on a new thread; a persistent connection is then left open by each dead
        # thread until MariaDB's 151-connection limit is hit (2026-12-08). Django's advice: no persistent connections
        # under the development server.
        "CONN_MAX_AGE": 0 if "runserver" in sys.argv else 60,
        "CONN_HEALTH_CHECKS": True,
    }
    if u.scheme in {"postgres", "postgresql", "pgsql"}:
        return {"ENGINE": "django.db.backends.postgresql", **common}
    if u.scheme in {"mysql", "mariadb"}:
        return {
            "ENGINE": "django.db.backends.mysql",
            **common,
            # utf8mb4 for symbols and headlines; strict mode so a bad value fails instead of being silently truncated.
            "OPTIONS": {"charset": "utf8mb4", "init_command": "SET sql_mode='STRICT_TRANS_TABLES'"},
            "TEST": {"CHARSET": "utf8mb4", "COLLATION": "utf8mb4_unicode_ci"},
        }
    raise RuntimeError(f"Unsupported DATABASE_URL scheme: {u.scheme}")


if env("DATABASE_URL"):
    DATABASES = {"default": parse_database_url(env("DATABASE_URL"))}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
            "OPTIONS": {"timeout": 20},
        }
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"

# --- Cache -------------------------------------------------------------------
if env("REDIS_URL"):
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": env("REDIS_URL")}}
else:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "trdomode"}}

# --- Auth --------------------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework_simplejwt.authentication.JWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "EXCEPTION_HANDLER": "apps.core.exceptions.api_exception_handler",
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.ScopedRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "60/min",
        "user": "600/min",
        "auth": "10/min",
        "refresh": "120/min",
        "orders": "60/min",
        "bootstrap": "30/min",
        "quant_scan": "6/min",
        "quant_decision": "60/min",
        "fno_submit": "30/min",
        "fno_control": "20/min",
    },
    "UNAUTHENTICATED_USER": None,
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=int(env("JWT_ACCESS_MINUTES", "15"))),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=int(env("JWT_REFRESH_DAYS", "7"))),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

CORS_ALLOWED_ORIGINS = env_list("CORS_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")

# --- I18N / time ---------------------------------------------------------------
LANGUAGE_CODE = "en-in"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

# --- Static files & the built frontend ---------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
# `npm run build` writes the SPA to ../dist; Django serves it in production so the
# whole site runs from one origin. In development use the Vite dev server instead.
FRONTEND_DIST = Path(env("FRONTEND_DIST", str(REPO_DIR / "dist")))
WHITENOISE_ROOT = FRONTEND_DIST if FRONTEND_DIST.exists() else None


def _immutable_asset(path: str, url: str) -> bool:
    # Vite emits content-hashed bundles under /assets/ (e.g. index-BE_LypXX.js): cache forever.
    return url.startswith("/assets/") or bool(re.match(r"^.+\.[0-9a-f]{8,12}\..+$", url))


WHITENOISE_IMMUTABLE_FILE_TEST = _immutable_asset
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

# --- Security (production) ---------------------------------------------------------
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", True)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = int(env("SECURE_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
    X_FRAME_OPTIONS = "DENY"

# --- App settings ----------------------------------------------------------------------
MARKET_DATA_SOURCE = env("MARKET_DATA_SOURCE", "yahoo")
KITE_API_KEY = env("KITE_API_KEY")
KITE_ACCESS_TOKEN = env("KITE_ACCESS_TOKEN")
HISTORY_YEARS = int(env("HISTORY_YEARS", "6"))
QUOTE_MAX_AGE_SECONDS = int(env("QUOTE_MAX_AGE_SECONDS", "90"))
# Run the market feed as a thread inside `manage.py runserver` (development). In production
# set false and run exactly one `manage.py run_market_feed` process instead.
MARKET_FEED_IN_WEB = env_bool("MARKET_FEED_IN_WEB", True)
# Live ticks (about 1/second) from the Yahoo price stream, pushed to browsers over Server-Sent Events.
LIVE_TICKS = env_bool("LIVE_TICKS", True)
PAPER_STARTING_CASH = env("PAPER_STARTING_CASH", "1000000")
PAPER_STARTING_CASH_USD = env("PAPER_STARTING_CASH_USD", "100000")
PRIVACY_NOTICE_VERSION = "2026-11-01"

# Broker connections
# Fernet key for encrypting broker credentials (generate one for production; see apps/brokers/crypto.py).
BROKER_ENCRYPTION_KEY = env("BROKER_ENCRYPTION_KEY")
# Public address of this server: brokers redirect here after login (register <PUBLIC_BASE_URL>/api/v1/brokers/callback/<broker>).
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", "http://127.0.0.1:8000")
# Where the browser app lives (same as PUBLIC_BASE_URL when Django serves the built frontend).
FRONTEND_URL = env("FRONTEND_URL", PUBLIC_BASE_URL)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
    "loggers": {"django.db.backends": {"level": "WARNING"}},
}

# Who the voice brain names when asked "who is the founder" (Super Admin → System Heartbeat → Talk to the brain).
TRDOMODE_FOUNDER = os.environ.get("TRDOMODE_FOUNDER", "")
