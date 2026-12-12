"""
ChainSight Django Settings
AI-powered supply chain risk dashboard.
"""

import os
import secrets
import tempfile
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / '.env')

SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY', 'django-insecure-dev-only-key')

ON_VERCEL = os.getenv('VERCEL') == '1'
PUBLIC_PREVIEW = os.getenv('CHAINSIGHT_MODE', 'preview' if ON_VERCEL else 'local') == 'preview'
DEBUG = not (PUBLIC_PREVIEW or ON_VERCEL) and os.getenv('DJANGO_DEBUG', 'True') == 'True'
if PUBLIC_PREVIEW:
    # One private demo database and signing key per temporary Python process.
    SECRET_KEY = secrets.token_urlsafe(64)
    PREVIEW_DIR = Path(tempfile.mkdtemp(prefix='chainsight-'))

ALLOWED_HOSTS = ['localhost', '127.0.0.1', '[::1]']
if not DEBUG and not PUBLIC_PREVIEW and not os.getenv('DJANGO_SECRET_KEY'):
    raise RuntimeError('Set DJANGO_SECRET_KEY for production.')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.humanize',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'corsheaders',
    'django.contrib.staticfiles',
    'django.contrib.sites',
    # Third-party
    'rest_framework',
    'allauth',
    'allauth.account',
    'allauth.socialaccount',
    'allauth.socialaccount.providers.google',
    'allauth.socialaccount.providers.microsoft',
    # Local
    'core',
]

SITE_ID = 1

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'allauth.account.middleware.AccountMiddleware',
]

ROOT_URLCONF = 'chainsight.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'builtins': ['core.templatetags.ui'],
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.alert_count',
            ],
        },
    },
]

WSGI_APPLICATION = 'chainsight.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATICFILES_DIRS = [BASE_DIR / 'static']

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

LOGIN_REDIRECT_URL = '/dashboard/'
LOGOUT_REDIRECT_URL = '/accounts/login/'
LOGIN_URL = '/accounts/login/'

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': ['rest_framework.authentication.SessionAuthentication'],
    'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.IsAuthenticated'],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 20,
}

AUTHENTICATION_BACKENDS = [
    'django.contrib.auth.backends.ModelBackend',
    'allauth.account.auth_backends.AuthenticationBackend',
]

# Allauth Settings
ACCOUNT_LOGIN_METHODS = {'email'}
ACCOUNT_EMAIL_VERIFICATION = 'mandatory' if not DEBUG or os.getenv('VERIFY_EMAIL') == 'True' else 'none'
ACCOUNT_LOGIN_ON_EMAIL_CONFIRMATION = False
ACCOUNT_EMAIL_SUBJECT_PREFIX = '[ChainSight] '
ACCOUNT_EMAIL_CONFIRMATION_ANONYMOUS_REDIRECT_URL = LOGIN_URL
SOCIALACCOUNT_QUERY_EMAIL = True
ACCOUNT_SESSION_REMEMBER = True
SOCIALACCOUNT_LOGIN_ON_GET = False
ACCOUNT_LOGOUT_ON_GET = False
ACCOUNT_SIGNUP_FIELDS = ['email*', 'password1*', 'password2*']
ACCOUNT_UNIQUE_EMAIL = True
EMAIL_BACKEND = os.getenv('EMAIL_BACKEND', 'django.core.mail.backends.console.EmailBackend'
                          if DEBUG else 'django.core.mail.backends.smtp.EmailBackend')
EMAIL_HOST = os.getenv('EMAIL_HOST', 'localhost')
EMAIL_PORT = int(os.getenv('EMAIL_PORT', '587'))
EMAIL_USE_TLS = os.getenv('EMAIL_USE_TLS', 'True') == 'True'
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', 'webmaster@localhost')
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = not DEBUG

CORS_ALLOWED_ORIGINS = ['http://localhost:3000'] if DEBUG else []
CORS_ALLOW_CREDENTIALS = True

# ── Production / cloud deployment (Render, etc.) ─────────────────────────
RENDER_EXTERNAL_HOSTNAME = os.environ.get('RENDER_EXTERNAL_HOSTNAME')
DATABASE_URL = None if PUBLIC_PREVIEW else os.environ.get('DATABASE_URL')

if RENDER_EXTERNAL_HOSTNAME or DATABASE_URL or os.getenv('ALLOWED_HOSTS'):
    _hosts = ['localhost', '127.0.0.1']
    if RENDER_EXTERNAL_HOSTNAME:
        _hosts.append(RENDER_EXTERNAL_HOSTNAME)
    _hosts.extend(
        h.strip() for h in os.environ.get('ALLOWED_HOSTS', '').split(',') if h.strip()
    )
    ALLOWED_HOSTS = list(dict.fromkeys(_hosts))

    if RENDER_EXTERNAL_HOSTNAME:
        CSRF_TRUSTED_ORIGINS = [f'https://{RENDER_EXTERNAL_HOSTNAME}']

if DATABASE_URL:
    import dj_database_url
    DATABASES['default'] = dj_database_url.config(
        default=DATABASE_URL,
        conn_max_age=60,
        conn_health_checks=True,
        ssl_require=not DEBUG and not DATABASE_URL.startswith('sqlite:'),
    )

if not DEBUG and not PUBLIC_PREVIEW:
    if not DATABASE_URL or DATABASES['default']['ENGINE'] != 'django.db.backends.postgresql':
        raise RuntimeError('Production requires a PostgreSQL DATABASE_URL.')
    if not RENDER_EXTERNAL_HOSTNAME and not os.getenv('ALLOWED_HOSTS'):
        raise RuntimeError('Set the production hostname in ALLOWED_HOSTS.')
    if not os.getenv('EMAIL_HOST') or not os.getenv('DEFAULT_FROM_EMAIL'):
        raise RuntimeError('Set EMAIL_HOST and DEFAULT_FROM_EMAIL for account verification.')
if PUBLIC_PREVIEW:
    DATABASES['default'].update(NAME=PREVIEW_DIR / 'sample.sqlite3',
                                OPTIONS={'timeout': 15, 'transaction_mode': 'IMMEDIATE'})
    MIDDLEWARE.insert(2, 'chainsight.preview.SampleOnly')
    LOGIN_URL = '/'
    SESSION_COOKIE_NAME = 'chainsight_preview'
    EMAIL_BACKEND = 'django.core.mail.backends.dummy.EmailBackend'

if ON_VERCEL:
    ALLOWED_HOSTS.extend(host for host in [
        'chain-sight-one.vercel.app', os.getenv('VERCEL_URL'), os.getenv('VERCEL_BRANCH_URL'),
        os.getenv('VERCEL_PROJECT_PRODUCTION_URL'),
    ] if host)
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_INCLUDE_SUBDOMAINS = os.getenv('SECURE_HSTS_INCLUDE_SUBDOMAINS') == 'True'
    SECURE_HSTS_PRELOAD = os.getenv('SECURE_HSTS_PRELOAD') == 'True'
    SECURE_HSTS_SECONDS = int(os.environ.get('SECURE_HSTS_SECONDS', '3600'))
    if RENDER_EXTERNAL_HOSTNAME:
        SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    # WhiteNoise follows SecurityMiddleware.
    MIDDLEWARE.insert(2, 'whitenoise.middleware.WhiteNoiseMiddleware')
    STATIC_ROOT = BASE_DIR / 'staticfiles'
    STORAGES = {
        'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
        'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage'},
    }

EMAIL_TIMEOUT = 12
SUPPLIER_EMAIL_ENABLED = not PUBLIC_PREVIEW and os.getenv('SUPPLIER_EMAIL_ENABLED') == 'True'
TRACK_ACTIVITY = not PUBLIC_PREVIEW and os.getenv('TRACK_ACTIVITY') == 'True'
SECURE_REFERRER_POLICY = 'same-origin'
DATA_UPLOAD_MAX_NUMBER_FIELDS = 200

if ON_VERCEL:
    STORAGES['staticfiles'] = {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}
    if not PUBLIC_PREVIEW:
        DATABASES['default'].update(CONN_MAX_AGE=0, DISABLE_SERVER_SIDE_CURSORS=True)
