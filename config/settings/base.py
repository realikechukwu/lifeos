"""
Django settings for the Family Email Assistant — settings shared by every
environment. `development.py` and `production.py` both start with
`from .base import *` and only override what genuinely differs.
"""

import os
import sys
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent

load_dotenv(BASE_DIR / ".env")


def _bool_env(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _list_env(name, default=""):
    raw = os.environ.get(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def _int_env(name, default=0):
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def _int_list_env(name, default=""):
    return [int(item) for item in _list_env(name, default)]


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "django-insecure-dev-only-change-me")


# Application definition

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
    "assistant",
    "web",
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

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "web.context_processors.pending_review_count",
                "web.context_processors.ask_navigation",
                "web.context_processors.site_metadata",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"


# Database
# Use SQLite locally when DATABASE_URL is unset; PostgreSQL (Supabase) when it is set.

DATABASE_URL = os.environ.get("DATABASE_URL")

if DATABASE_URL:
    DATABASES = {
        "default": dj_database_url.parse(DATABASE_URL, conn_max_age=600)
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

# Automated tests always run against in-memory SQLite, even if DATABASE_URL
# points at Supabase — keeps the suite fast, hermetic, and never touching
# the live project (matches "never make live calls during automated tests").
if "test" in sys.argv:
    DATABASES["default"] = {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }


# Password validation

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


# Internationalization
# LANGUAGE_CODE stays en-gb; TIME_ZONE is the *display* timezone (Europe/London
# per household default) — all datetimes are stored timezone-aware (UTC) and
# converted for display, per USE_TZ = True below.

LANGUAGE_CODE = "en-gb"

APP_TIMEZONE = os.environ.get("APP_TIMEZONE", "Europe/London")
TIME_ZONE = APP_TIMEZONE

USE_I18N = True

USE_TZ = True


# Static files

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"] if (BASE_DIR / "static").exists() else []
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# Auth / login flow — no public signup; accounts are created via Django
# admin only. Every family page requires authentication (see web/views.py).

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "web:upcoming"
LOGOUT_REDIRECT_URL = "login"

# Map Django's "error" message level to Bootstrap's "danger" alert class.
from django.contrib.messages import constants as _message_constants  # noqa: E402

MESSAGE_TAGS = {_message_constants.ERROR: "danger"}


# Reasonable request body limits (this app never accepts large uploads).

DATA_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024  # 5 MB
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024  # 5 MB
DATA_UPLOAD_MAX_NUMBER_FIELDS = 200


# ---------------------------------------------------------------------------
# Application-specific settings
# ---------------------------------------------------------------------------

APP_ENCRYPTION_KEY = os.environ.get("APP_ENCRYPTION_KEY", "")

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "")

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")
GOOGLE_CLIENT_SECRETS_FILE = os.environ.get("GOOGLE_CLIENT_SECRETS_FILE", "")
GOOGLE_CALENDAR_ID = os.environ.get("GOOGLE_CALENDAR_ID", "")
# Optional per-category calendars so each kind of event shows in its own
# colour on the phone. Any left empty falls back to GOOGLE_CALENDAR_ID, which
# also holds everything personal (assistant/services/calendar_categories.py).
GOOGLE_CALENDAR_ID_WORK = os.environ.get("GOOGLE_CALENDAR_ID_WORK", "")
GOOGLE_CALENDAR_ID_FAMILY = os.environ.get("GOOGLE_CALENDAR_ID_FAMILY", "")
GOOGLE_CALENDAR_ID_HEALTH = os.environ.get("GOOGLE_CALENDAR_ID_HEALTH", "")
GOOGLE_ASSISTANT_EMAIL = os.environ.get("GOOGLE_ASSISTANT_EMAIL", "lifeofchukwudi@gmail.com")

# Private iCalendar feed supplied by Patchwork. This is a bearer-style URL:
# keep it in the deployment EnvironmentFile, never in source code or logs.
PATCHWORK_CALENDAR_URL = os.environ.get("PATCHWORK_CALENDAR_URL", "")
PATCHWORK_CALENDAR_TIMEOUT_SECONDS = int(os.environ.get("PATCHWORK_CALENDAR_TIMEOUT_SECONDS", "20"))

AUTHORISED_EMAIL_IKE = os.environ.get("AUTHORISED_EMAIL_IKE", "")
AUTHORISED_EMAIL_WIFE = os.environ.get("AUTHORISED_EMAIL_WIFE", "")

GMAIL_PROCESSED_LABEL = os.environ.get("GMAIL_PROCESSED_LABEL", "LifeAssistant/Processed")
GMAIL_PENDING_LABEL = os.environ.get("GMAIL_PENDING_LABEL", "LifeAssistant/Pending")
GMAIL_FAILED_LABEL = os.environ.get("GMAIL_FAILED_LABEL", "LifeAssistant/Failed")
GMAIL_UNAUTHORISED_LABEL = os.environ.get("GMAIL_UNAUTHORISED_LABEL", "LifeAssistant/Unauthorised")

AUTOMATIC_ACTION_CONFIDENCE_THRESHOLD = float(
    os.environ.get("AUTOMATIC_ACTION_CONFIDENCE_THRESHOLD", "0.85")
)

GMAIL_POLL_MAX_MESSAGES = 25
GMAIL_POLL_QUERY_NEWER_THAN = "7d"

# Shown in the web UI footer / used to build absolute links where needed
# (e.g. in emails generated from the web app in a future phase). Never
# required for the app to function locally.
APP_BASE_URL = os.environ.get("APP_BASE_URL", "")

# Telegram is an optional, isolated two-way input channel. Leaving these
# unset keeps the existing email-only application behaviour unchanged.
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
TELEGRAM_IKE_USER_ID = _int_env("TELEGRAM_IKE_USER_ID")
TELEGRAM_WIFE_USER_ID = _int_env("TELEGRAM_WIFE_USER_ID")
TELEGRAM_ALLOWED_GROUP_CHAT_IDS = _int_list_env("TELEGRAM_ALLOWED_GROUP_CHAT_IDS")
TELEGRAM_MAX_CLARIFICATIONS = _int_env("TELEGRAM_MAX_CLARIFICATIONS", 4)

# The Claude agent answers free-text Telegram messages from a background
# worker (run_agent_worker). Off by default: when disabled, Telegram keeps the
# original extraction flow exactly as before.
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
AGENT_ENABLED = _bool_env("AGENT_ENABLED", False)
AGENT_PROPOSALS_ENABLED = _bool_env("AGENT_PROPOSALS_ENABLED", False)
AGENT_EMAIL_ENABLED = _bool_env("AGENT_EMAIL_ENABLED", False)
AGENT_DOCUMENTS_ENABLED = _bool_env("AGENT_DOCUMENTS_ENABLED", False)
# Photos sent on Telegram (letters, appointment cards) go to the agent.
AGENT_PHOTOS_ENABLED = _bool_env("AGENT_PHOTOS_ENABLED", False)
# Server tools are selected once at worker startup; restart to change this.
AGENT_WEB_ENABLED = _bool_env("AGENT_WEB_ENABLED", False)
# Web chat screen ("Ask") inside the LifeOS web app.
AGENT_WEB_CHAT_ENABLED = _bool_env("AGENT_WEB_CHAT_ENABLED", False)
# Read-only access to each person's own Gmail (signed in with
# `google_auth --account <address> --readonly`). Never used for sending.
AGENT_PERSONAL_INBOX_ENABLED = _bool_env("AGENT_PERSONAL_INBOX_ENABLED", False)
# The agent writes the daily brief and Sunday week-ahead plan (template fallback).
AGENT_BRIEFINGS_ENABLED = _bool_env("AGENT_BRIEFINGS_ENABLED", False)
# Sunday 16:00 week-ahead email to each adult (replaces the Sunday Telegram plan).
WEEKLY_EMAIL_ENABLED = _bool_env("WEEKLY_EMAIL_ENABLED", False)
PERSONAL_GMAIL_IKE = os.environ.get("PERSONAL_GMAIL_IKE", "")
PERSONAL_GMAIL_WIFE = os.environ.get("PERSONAL_GMAIL_WIFE", "")
# Read-only Homebase (snags, documents, insurance, wifi) through LifeOS's own
# Homebase account; Homebase's row-level security limits what it sees.
# Chosen once at worker startup; restart to change.
AGENT_HOMEBASE_ENABLED = _bool_env("AGENT_HOMEBASE_ENABLED", False)
HOMEBASE_SUPABASE_URL = os.environ.get("HOMEBASE_SUPABASE_URL", "")
HOMEBASE_SUPABASE_ANON_KEY = os.environ.get("HOMEBASE_SUPABASE_ANON_KEY", "")
HOMEBASE_AGENT_EMAIL = os.environ.get("HOMEBASE_AGENT_EMAIL", "")
HOMEBASE_AGENT_PASSWORD = os.environ.get("HOMEBASE_AGENT_PASSWORD", "")
AGENT_MODEL = os.environ.get("AGENT_MODEL", "claude-sonnet-5-5")
AGENT_EFFORT = os.environ.get("AGENT_EFFORT", "medium")
AGENT_MAX_TOOL_ROUNDS = _int_env("AGENT_MAX_TOOL_ROUNDS", 12)
# A conversation idle for longer than this starts a fresh thread; saved
# memories and LifeOS data carry over, the chat history does not.
AGENT_THREAD_IDLE_HOURS = _int_env("AGENT_THREAD_IDLE_HOURS", 8)
# Ask chat history: after a web chat's first reply, a small model names it in
# a few words; until then (or if it fails) the first message is the title.
AGENT_CHAT_TITLES_ENABLED = _bool_env("AGENT_CHAT_TITLES_ENABLED", True)
AGENT_TITLE_MODEL = os.environ.get("AGENT_TITLE_MODEL", "claude-haiku-5-5")


# ---------------------------------------------------------------------------
# Logging — safe by default: never logs email bodies, OAuth tokens, API
# keys, extracted sensitive appointment content, or session cookies.
# Environments override the handlers/level, not what gets logged.
# ---------------------------------------------------------------------------

LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "structured": {
            "format": "%(asctime)s level=%(levelname)s logger=%(name)s %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "structured",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": LOG_LEVEL,
    },
    "loggers": {
        "django": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        "django.security": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        # Deliberately do NOT set a low level for django.db.backends /
        # django.request bodies here — leave at default WARNING to avoid
        # accidentally logging SQL parameters or request payloads.
        "assistant": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        "web": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
    },
}
