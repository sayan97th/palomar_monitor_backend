"""Django settings, read from backend/.env.<PALOMAR_MONITOR_ENV> by the scanner's environment loader."""
import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

# The scanner modules import each other by bare name, so that directory goes on the
# path. It also lets the settings share environment.py, which loads the .env file.
sys.path.insert(0, str(BASE_DIR / 'scanner'))

import environment  # noqa: E402


def readBool(name: str, default: str = 'false') -> bool:
    return os.environ.get(name, default).strip().lower() in ('1', 'true', 'yes')


def readInt(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        raise ImproperlyConfigured(f'{name} must be a whole number, got {os.environ.get(name)!r}')


def readList(name: str) -> list:
    return [entry.strip() for entry in os.environ.get(name, '').split(',') if entry.strip()]


CURRENT_ENVIRONMENT = environment.current_environment
IS_LOCAL = environment.isLocal()

DEBUG = IS_LOCAL

SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY', '')
if not SECRET_KEY:
    if not IS_LOCAL:
        raise ImproperlyConfigured('DJANGO_SECRET_KEY must be set in backend/.env.production.')
    SECRET_KEY = 'local-only-not-a-secret'

ALLOWED_HOSTS = readList('DJANGO_ALLOWED_HOSTS') or (['127.0.0.1', 'localhost'] if IS_LOCAL else [])
CSRF_TRUSTED_ORIGINS = readList('DJANGO_CSRF_TRUSTED_ORIGINS')

# Keys the ServiceNow proxy may send in X-API-Key. Empty means no instance can connect.
SERVICENOW_API_KEYS = readList('SERVICENOW_API_KEYS')
if not IS_LOCAL and any(len(key) < 32 for key in SERVICENOW_API_KEYS):
    raise ImproperlyConfigured('Every key in SERVICENOW_API_KEYS must have at least 32 characters.')

# false opens every /api/ route to anyone who can reach the server. Temporary use only.
API_AUTH_REQUIRED = readBool('API_AUTH_REQUIRED', 'true')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'anymail',
    'api',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'api.middleware.DashboardAuthMiddleware',
]

ROOT_URLCONF = 'palomar_monitor.urls'
WSGI_APPLICATION = 'palomar_monitor.wsgi.application'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.mysql',
        'NAME': os.environ.get('DB_NAME', 'palomar_monitor'),
        'USER': os.environ.get('DB_USER', 'palomar_monitor'),
        'PASSWORD': os.environ.get('DB_PASSWORD', ''),
        'HOST': os.environ.get('DB_HOST', '127.0.0.1'),
        'PORT': os.environ.get('DB_PORT', '3306'),
        'OPTIONS': {
            'charset': 'utf8mb4',
            # Strict, so a value that does not fit fails instead of being cut short.
            'init_command': "SET sql_mode='STRICT_TRANS_TABLES'",
        },
        'TEST': {'CHARSET': 'utf8mb4'},
    },
}

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
USE_I18N = False
USE_TZ = True
# Dates are stored in UTC. This only sets how display values are shown.
TIME_ZONE = os.environ.get('TIME_ZONE', 'UTC')

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

if not IS_LOCAL:
    # nginx terminates HTTPS, and it is the only client of the loopback port.
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

# Palomar Monitor settings.
DATA_DIR = BASE_DIR / os.environ.get('DATA_DIR', os.path.join('data', CURRENT_ENVIRONMENT))
JOBS_DIR = DATA_DIR / 'jobs'
CUSTOMER_FILE = DATA_DIR / 'customer.json'
SCANNER_DIR = BASE_DIR / 'scanner'

SCAN_JOB_SECONDS = max(2, readInt('SCAN_JOB_SECONDS', 60))
LOCAL_DEMO = readBool('LOCAL_DEMO')
SCANNER_USE_STUBS = readBool('SCANNER_USE_STUBS')

MAX_SCANS_PER_HOUR = readInt('MAX_SCANS_PER_HOUR', 6)
MANUAL_SCAN_COOLDOWN_HOURS = readInt('MANUAL_SCAN_COOLDOWN_HOURS', 24)
MAX_MANUAL_SCANS_PER_30_DAYS = readInt('MAX_MANUAL_SCANS_PER_30_DAYS', 4)

SCAN_API_BASE = '/api/scan'

# Email. Mailpit captures mail on this machine, and Mailgun delivers it for real.
MAIL_MAILER = os.environ.get('MAIL_MAILER', 'mailpit' if IS_LOCAL else 'mailgun').strip().lower()
MAIL_FROM_ADDRESS = os.environ.get('MAIL_FROM_ADDRESS', 'no-reply@localhost')
MAIL_FROM_NAME = os.environ.get('MAIL_FROM_NAME', 'Palomar Monitor')
DEFAULT_FROM_EMAIL = f'{MAIL_FROM_NAME} <{MAIL_FROM_ADDRESS}>'
SERVER_EMAIL = DEFAULT_FROM_EMAIL

if MAIL_MAILER == 'mailgun':
    EMAIL_BACKEND = 'anymail.backends.mailgun.EmailBackend'
    ANYMAIL = {
        'MAILGUN_API_KEY': os.environ.get('MAILGUN_SECRET', ''),
        'MAILGUN_SENDER_DOMAIN': os.environ.get('MAILGUN_DOMAIN', ''),
        'MAILGUN_API_URL': f"https://{os.environ.get('MAILGUN_ENDPOINT', 'api.mailgun.net')}/v3",
    }
elif MAIL_MAILER == 'mailpit':
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    EMAIL_HOST = os.environ.get('MAILPIT_SMTP_HOST', '127.0.0.1')
    EMAIL_PORT = readInt('MAILPIT_SMTP_PORT', 1025)
    EMAIL_TIMEOUT = 10
else:
    raise ImproperlyConfigured(f'MAIL_MAILER must be mailpit or mailgun, got {MAIL_MAILER!r}')
