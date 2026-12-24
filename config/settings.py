import os
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

# Vercel 在建置與執行時會自動設定 VERCEL=1
ON_VERCEL = os.environ.get('VERCEL') == '1'

DEBUG = os.environ.get('DJANGO_DEBUG', '0' if ON_VERCEL else '1') == '1'

SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY', '')
if not SECRET_KEY:
    if not DEBUG:
        raise ValueError('DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is off.')
    SECRET_KEY = 'django-insecure-$w$jc1d1h!^&iv8g#kxlaboe$tn7am7tect$c=r+&na-dv60cm'

ALLOWED_HOSTS = [
    host.strip() for host in os.environ.get('DJANGO_ALLOWED_HOSTS', '').split(',') if host.strip()
] if not DEBUG else []

if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

if ON_VERCEL:
    # 這些標頭由 Vercel 覆寫，只有在它後面才能信任
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    ALLAUTH_TRUSTED_CLIENT_IP_HEADER = 'X-Real-IP'
    # Vercel 會同時開多台伺服器，記憶體不共用；登入次數限制要存在資料庫才算得準
    # 資料表由 vercel.json 的 createcachetable 建立
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
            'LOCATION': 'cache_table',
            'OPTIONS': {'MAX_ENTRIES': 10000},
        }
    }

INSTALLED_APPS = [
    'schedule',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.sites',
    'allauth',
    'allauth.account',
    'allauth.socialaccount',
    'allauth.socialaccount.providers.line',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'allauth.account.middleware.AccountMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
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

WSGI_APPLICATION = 'config.wsgi.application'

DATABASE_URL = os.environ.get('DATABASE_URL', '')
DB_ENGINE = os.environ.get('DB_ENGINE', 'sqlite').lower()

if DATABASE_URL:
    db_url = urlsplit(DATABASE_URL)
    if db_url.scheme not in ('postgres', 'postgresql'):
        raise ValueError('DATABASE_URL must be a postgresql:// URL.')

    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': unquote(db_url.path.lstrip('/')),
            'USER': unquote(db_url.username or ''),
            'PASSWORD': unquote(db_url.password or ''),
            'HOST': db_url.hostname or '',
            'PORT': db_url.port or 5432,
            'OPTIONS': dict(parse_qsl(db_url.query)),
            # 雲端連線池（PgBouncer）不支援 server-side cursor
            'DISABLE_SERVER_SIDE_CURSORS': True,
        }
    }
elif DB_ENGINE == 'postgresql':
    required_db_settings = ('DB_NAME', 'DB_USER', 'DB_PASSWORD', 'DB_HOST')
    missing_db_settings = [name for name in required_db_settings if not os.environ.get(name)]
    if missing_db_settings:
        raise ValueError(f"Missing PostgreSQL settings: {', '.join(missing_db_settings)}")

    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': os.environ.get('DB_NAME', ''),
            'USER': os.environ.get('DB_USER', ''),
            'PASSWORD': os.environ.get('DB_PASSWORD', ''),
            'HOST': os.environ.get('DB_HOST', ''),
            'PORT': os.environ.get('DB_PORT', '5432'),
        }
    }
elif DB_ENGINE == 'sqlite':
    if ON_VERCEL:
        raise ValueError('Vercel cannot store SQLite data. Set DATABASE_URL to a PostgreSQL database.')

    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }
else:
    raise ValueError("DB_ENGINE must be either 'sqlite' or 'postgresql'.")

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'zh-hant'

TIME_ZONE = 'Asia/Taipei'

USE_I18N = True

USE_TZ = True

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

SITE_ID = 1

AUTHENTICATION_BACKENDS = [
    'django.contrib.auth.backends.ModelBackend',
    'allauth.account.auth_backends.AuthenticationBackend',
]

LOGIN_URL = 'account_login'
LOGIN_REDIRECT_URL = 'my_timetable'
ACCOUNT_LOGOUT_REDIRECT_URL = 'my_timetable'

ACCOUNT_LOGIN_METHODS = {'email'}
ACCOUNT_SIGNUP_FIELDS = ['email*', 'password1*', 'password2*']
ACCOUNT_EMAIL_VERIFICATION = 'mandatory'
ACCOUNT_UNIQUE_EMAIL = True
# 註冊後在網頁輸入 6 位數驗證碼。不加連字號，使用者才能整組選取複製
ACCOUNT_EMAIL_VERIFICATION_BY_CODE_ENABLED = True
ACCOUNT_EMAIL_VERIFICATION_BY_CODE_FORMAT = {'numeric': True, 'length': 6, 'dashed': False}
ACCOUNT_EMAIL_VERIFICATION_BY_CODE_MAX_ATTEMPTS = 3
ACCOUNT_EMAIL_VERIFICATION_BY_CODE_TIMEOUT = 15 * 60
ACCOUNT_EMAIL_VERIFICATION_SUPPORTS_RESEND = 2
ACCOUNT_EMAIL_VERIFICATION_SUPPORTS_CHANGE = 5
ACCOUNT_FORMS = {
    'signup': 'schedule.forms.EmailSignupForm',
    'change_email': 'schedule.forms.ChangeEmailForm',
    'confirm_email_verification_code': 'schedule.forms.EmailCodeForm',
}
SOCIALACCOUNT_FORMS = {'signup': 'schedule.forms.LineSignupForm'}
# 各信件主旨已包含系統名稱，不再加上「[網站名稱]」
ACCOUNT_EMAIL_SUBJECT_PREFIX = ''
# 同一間教室的人共用一個 IP，所以 IP 的上限要容得下整班；猜密碼由每個信箱的上限（key）擋下
ACCOUNT_RATE_LIMITS = {
    'login': '100/m/ip',
    'login_failed': '5/5m/key,60/5m/ip',
    'signup': '200/h/ip',
    'request_login_code': '5/h',
}

SOCIALACCOUNT_LOGIN_ON_GET = False
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False
SOCIALACCOUNT_PROVIDERS = {
    'line': {
        'APP': {
            'client_id': os.environ.get('LINE_CHANNEL_ID', ''),
            'secret': os.environ.get('LINE_CHANNEL_SECRET', ''),
        },
        'SCOPE': ['profile', 'openid'],
    },
}

EMAIL_HOST = os.environ.get('EMAIL_HOST', '')
EMAIL_BACKEND = os.environ.get(
    'DJANGO_EMAIL_BACKEND',
    'django.core.mail.backends.smtp.EmailBackend'
    if EMAIL_HOST
    else 'django.core.mail.backends.console.EmailBackend',
)
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '587'))
EMAIL_USE_TLS = os.environ.get('EMAIL_USE_TLS', '1') == '1'
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = (
    os.environ.get('DJANGO_FROM_EMAIL') or EMAIL_HOST_USER or 'noreply@localhost'
)

LOGIN_REDIRECT_URL = 'onboarding'