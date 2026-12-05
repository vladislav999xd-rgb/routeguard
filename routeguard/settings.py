from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DEBUG = os.getenv("DJANGO_DEBUG", "1") == "1"
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "routeguard-local-development-key-only")
if not DEBUG and SECRET_KEY == "routeguard-local-development-key-only":
    raise RuntimeError("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG=0")

ALLOWED_HOSTS = [item.strip() for item in os.getenv("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",") if item.strip()]
CSRF_TRUSTED_ORIGINS = [item.strip() for item in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if item.strip()]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "routeguard.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": [
            "django.template.context_processors.request",
            "django.contrib.auth.context_processors.auth",
            "django.contrib.messages.context_processors.messages",
        ]},
    }
]
WSGI_APPLICATION = "routeguard.wsgi.application"


def database_config() -> dict:
    value = os.getenv("DATABASE_URL", "")
    if not value:
        sqlite_path = os.getenv("ROUTEGUARD_SQLITE_PATH")
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": Path(sqlite_path) if sqlite_path else BASE_DIR / "storage" / "routeguard-v2.sqlite3"}
    parsed = urlparse(value)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise RuntimeError("DATABASE_URL must use PostgreSQL")
    query = parse_qs(parsed.query)
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parsed.path.lstrip("/")),
        "USER": unquote(parsed.username or ""),
        "PASSWORD": unquote(parsed.password or ""),
        "HOST": parsed.hostname or "localhost",
        "PORT": parsed.port or 5432,
        "CONN_MAX_AGE": 60,
        "OPTIONS": {"sslmode": query.get("sslmode", ["prefer"])[0]},
    }


DATABASES = {"default": database_config()}
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "ru"
TIME_ZONE = os.getenv("ROUTEGUARD_TIME_ZONE", "Asia/Yekaterinburg")
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = Path(os.getenv("DJANGO_STATIC_ROOT", str(BASE_DIR / "staticfiles")))
STATICFILES_DIRS = [BASE_DIR / "backend_static"] if (BASE_DIR / "backend_static").exists() else []
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = not DEBUG
SECURE_SSL_REDIRECT = not DEBUG
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_HSTS_SECONDS = 3600 if not DEBUG else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_HSTS_PRELOAD = False
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["core.security.CsrfSessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "EXCEPTION_HANDLER": "core.exceptions.safe_exception_handler",
}

ROUTEGUARD_DEMO_TTL_HOURS = int(os.getenv("ROUTEGUARD_DEMO_TTL_HOURS", "168"))
CLINICAL_KNOWLEDGE_BACKUP_DIR = os.getenv("CLINICAL_KNOWLEDGE_BACKUP_DIR", "")

# External AI is an explicit, synthetic-only demonstrator capability.
AI_ENABLED = os.getenv("AI_ENABLED", "0") == "1"
AI_PROVIDER = os.getenv("AI_PROVIDER", "openai-compatible")
AI_BASE_URL = os.getenv("AI_BASE_URL", "")
AI_API_KEY = os.getenv("AI_API_KEY", "")
AI_MODEL = os.getenv("AI_MODEL", "")
AI_EXTRACTION_MODEL = os.getenv("AI_EXTRACTION_MODEL", AI_MODEL)
AI_SCRIPT_MODEL = os.getenv("AI_SCRIPT_MODEL", AI_MODEL)
AI_ALLOWED_MODELS = tuple(dict.fromkeys(filter(None, (AI_MODEL, AI_EXTRACTION_MODEL, AI_SCRIPT_MODEL,
    *(part.strip() for part in os.getenv("AI_ALLOWED_MODELS", "").split(","))))))
AI_FALLBACK_MODEL = os.getenv("AI_FALLBACK_MODEL", "")
AI_FALLBACK_ENABLED = os.getenv("AI_FALLBACK_ENABLED", "0") == "1"
AI_TIMEOUT = float(os.getenv("AI_TIMEOUT", "15"))
AI_RETRIES = int(os.getenv("AI_RETRIES", "0"))
AI_MAX_INPUT_CHARS = int(os.getenv("AI_MAX_INPUT_CHARS", "12000"))
AI_MAX_OUTPUT_TOKENS = int(os.getenv("AI_MAX_OUTPUT_TOKENS", "1500"))
AI_ALLOW_LOCAL_HTTP = os.getenv("AI_ALLOW_LOCAL_HTTP", "0") == "1"
AI_FOLDER_ID = os.getenv("AI_FOLDER_ID", "")
AI_PROJECT_TOKEN_BUDGET = int(os.getenv("AI_PROJECT_TOKEN_BUDGET", "100000"))
AI_WORKSPACE_REQUEST_LIMIT = int(os.getenv("AI_WORKSPACE_REQUEST_LIMIT", "50"))
AI_USER_REQUEST_LIMIT = int(os.getenv("AI_USER_REQUEST_LIMIT", "20"))
AI_TOKEN_PRICE_PER_MILLION = os.getenv("AI_TOKEN_PRICE_PER_MILLION", "0")
AI_DAILY_TOKEN_BUDGET = int(os.getenv("AI_DAILY_TOKEN_BUDGET", "25000"))
AI_DAILY_USER_REQUEST_LIMIT = int(os.getenv("AI_DAILY_USER_REQUEST_LIMIT", "10"))
AI_DAILY_WORKSPACE_REQUEST_LIMIT = int(os.getenv("AI_DAILY_WORKSPACE_REQUEST_LIMIT", "20"))
AI_INPUT_PRICE_PER_MILLION = os.getenv("AI_INPUT_PRICE_PER_MILLION", AI_TOKEN_PRICE_PER_MILLION)
AI_OUTPUT_PRICE_PER_MILLION = os.getenv("AI_OUTPUT_PRICE_PER_MILLION", AI_TOKEN_PRICE_PER_MILLION)
AI_ADDITIONAL_PRICE_PER_MILLION = os.getenv("AI_ADDITIONAL_PRICE_PER_MILLION", AI_TOKEN_PRICE_PER_MILLION)
AI_ADDITIONAL_TOKEN_RESERVE = int(os.getenv("AI_ADDITIONAL_TOKEN_RESERVE", str(AI_MAX_OUTPUT_TOKENS)))
