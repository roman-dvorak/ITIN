import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

# Debug mode is opt-in: an unset DJANGO_DEBUG must never expose a debug deployment.
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set unless DJANGO_DEBUG=1.")
    SECRET_KEY = "dev-secret-key"
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sites",
    "rest_framework",
    "rest_framework.authtoken",
    "drf_spectacular",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.openid_connect",
    "django_q",
    "simple_history",
    "inventory.apps.InventoryConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "simple_history.middleware.HistoryRequestMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "itin.urls"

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
            ],
        },
    }
]

WSGI_APPLICATION = "itin.wsgi.application"
ASGI_APPLICATION = "itin.asgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "itin"),
        "USER": os.environ.get("POSTGRES_USER", "itin"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "itin"),
        "HOST": os.environ.get("POSTGRES_HOST", "db"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
    }
}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


REDIS_SCHEME = os.environ.get("REDIS_SCHEME", "redis") or "redis"
REDIS_HOST = os.environ.get("REDIS_HOST", "redis") or "redis"
REDIS_PORT = _env_int("REDIS_PORT", 6379)
REDIS_DB = _env_int("REDIS_DB", 0)
REDIS_PASSWORD = os.environ.get("REDIS_PASSWORD", "")

if REDIS_PASSWORD:
    REDIS_URL = (
        f"{REDIS_SCHEME}://:{REDIS_PASSWORD}@{REDIS_HOST}:{REDIS_PORT}/{REDIS_DB}"
    )
else:
    REDIS_URL = f"{REDIS_SCHEME}://{REDIS_HOST}:{REDIS_PORT}/{REDIS_DB}"


Q_CLUSTER = {
    "name": os.environ.get("DJANGO_Q_NAME", "itin"),
    "workers": _env_int("DJANGO_Q_WORKERS", 2),
    "timeout": _env_int("DJANGO_Q_TIMEOUT", 90),
    "retry": _env_int("DJANGO_Q_RETRY", 120),
    "queue_limit": _env_int("DJANGO_Q_QUEUE_LIMIT", 50),
    "bulk": _env_int("DJANGO_Q_BULK", 10),
    "orm": os.environ.get("DJANGO_Q_ORM", "0") == "1",
}

if not Q_CLUSTER["orm"]:
    q_redis = {
        "host": REDIS_HOST,
        "port": REDIS_PORT,
        "db": _env_int("DJANGO_Q_REDIS_DB", REDIS_DB),
    }
    if REDIS_PASSWORD:
        q_redis["password"] = REDIS_PASSWORD
    Q_CLUSTER["redis"] = q_redis

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = os.environ.get("DJANGO_LANGUAGE_CODE", "en-us")
TIME_ZONE = os.environ.get("DJANGO_TIME_ZONE", "UTC")
USE_I18N = True
USE_TZ = True

STATIC_URL = os.environ.get("DJANGO_STATIC_URL", "/static/")
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = os.environ.get("DJANGO_MEDIA_URL", "/media/")
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = os.environ.get("DJANGO_LOGIN_URL", "/accounts/login/")
LOGIN_REDIRECT_URL = os.environ.get("DJANGO_LOGIN_REDIRECT_URL", "/assets/")
LOGOUT_REDIRECT_URL = os.environ.get("DJANGO_LOGOUT_REDIRECT_URL", "/accounts/login/")

# CSRF settings. DJANGO_CSRF_TRUSTED_ORIGINS is the documented name;
# the unprefixed CSRF_TRUSTED_ORIGINS is still read for older deployments.
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in (
        os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS") or os.environ.get("CSRF_TRUSTED_ORIGINS", "")
    ).split(",")
    if origin.strip()
]

# Security settings for production
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = os.environ.get("DJANGO_SECURE_SSL_REDIRECT", "0") == "1"
    # HSTS stays off unless explicitly enabled: it locks browsers to HTTPS for the host.
    SECURE_HSTS_SECONDS = _env_int("DJANGO_SECURE_HSTS_SECONDS", 0)
    SESSION_COOKIE_SECURE = os.environ.get("DJANGO_SESSION_COOKIE_SECURE", "1") == "1"
    CSRF_COOKIE_SECURE = os.environ.get("DJANGO_CSRF_COOKIE_SECURE", "1") == "1"

SITE_ID = int(os.environ.get("DJANGO_SITE_ID", "1"))

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]

ACCOUNT_UNIQUE_EMAIL = True
ACCOUNT_EMAIL_VERIFICATION = "none"
ACCOUNT_EMAIL_REQUIRED = True
ACCOUNT_USERNAME_REQUIRED = False
ACCOUNT_LOGIN_ON_EMAIL_CONFIRMATION = True
ACCOUNT_USER_MODEL_USERNAME_FIELD = "username"
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_LOGIN_BY_CODE_ENABLED = False

SOCIALACCOUNT_LOGIN_ON_GET = True
SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_ADAPTER = "itin.adapters.CustomSocialAccountAdapter"
ACCOUNT_ADAPTER = "itin.adapters.CustomAccountAdapter"
SOCIALACCOUNT_EMAIL_AUTHENTICATION = True
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = True
SOCIALACCOUNT_QUERY_EMAIL = False
SOCIALACCOUNT_STORE_TOKENS = True

ENTRA_OIDC_PROVIDER_ID = os.environ.get("ENTRA_OIDC_PROVIDER_ID", "entra")
ENTRA_TENANT_ID = os.environ.get("ENTRA_TENANT_ID", "")
ENTRA_OIDC_CLIENT_ID = os.environ.get("ENTRA_OIDC_CLIENT_ID", "")
ENTRA_OIDC_CLIENT_SECRET = os.environ.get("ENTRA_OIDC_CLIENT_SECRET", "")

SOCIALACCOUNT_PROVIDERS = {}

if ENTRA_TENANT_ID and ENTRA_OIDC_CLIENT_ID and ENTRA_OIDC_CLIENT_SECRET:
    SOCIALACCOUNT_PROVIDERS["openid_connect"] = {
        "APPS": [
            {
                "provider_id": ENTRA_OIDC_PROVIDER_ID,
                "name": "UJF Identity",
                "client_id": ENTRA_OIDC_CLIENT_ID,
                "secret": ENTRA_OIDC_CLIENT_SECRET,
                "settings": {
                    "server_url": f"https://login.microsoftonline.com/{ENTRA_TENANT_ID}/v2.0",
                    "token_auth_method": "client_secret_post",
                },
            }
        ]
    }

REST_FRAMEWORK = {
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.TokenAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # Applied only to views that declare a throttle_scope (anonymous login and guest registration).
    "DEFAULT_THROTTLE_RATES": {
        "login": os.environ.get("DJANGO_THROTTLE_LOGIN", "10/min"),
        "guest_register": os.environ.get("DJANGO_THROTTLE_GUEST_REGISTER", "20/hour"),
    },
}

SPECTACULAR_SETTINGS = {
    "TITLE": "IT Asset Tracker API",
    "DESCRIPTION": "API documentation for IT Asset Tracker",
    "VERSION": "1.0.0",
}
