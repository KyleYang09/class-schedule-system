import os
import runpy
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

SETTINGS_PATH = Path(__file__).resolve().parent / 'settings.py'
POSTGRES_URL = 'postgresql://user:p%40ss@db.example.com:6543/app?sslmode=require'
VERCEL_ENV = {
    'VERCEL': '1',
    'DJANGO_SECRET_KEY': 'test-only-key',
    'DJANGO_ALLOWED_HOSTS': 'example.com, www.example.com',
    'DATABASE_URL': POSTGRES_URL,
}


def load_settings(**env):
    with patch.dict(os.environ, env, clear=True), patch('dotenv.load_dotenv'):
        return runpy.run_path(str(SETTINGS_PATH))


def vercel_env_without(name):
    return {key: value for key, value in VERCEL_ENV.items() if key != name}


class LocalSettingsTests(SimpleTestCase):
    def test_defaults_work_without_any_env(self):
        settings = load_settings()
        self.assertTrue(settings['DEBUG'])
        self.assertTrue(settings['SECRET_KEY'])
        self.assertEqual(settings['DATABASES']['default']['ENGINE'], 'django.db.backends.sqlite3')
        self.assertNotIn('SECURE_SSL_REDIRECT', settings)
        self.assertNotIn('SECURE_PROXY_SSL_HEADER', settings)

    def test_db_engine_postgresql_still_works(self):
        settings = load_settings(
            DB_ENGINE='postgresql', DB_NAME='app', DB_USER='user', DB_PASSWORD='pw', DB_HOST='localhost',
        )
        database = settings['DATABASES']['default']
        self.assertEqual(database['ENGINE'], 'django.db.backends.postgresql')
        self.assertEqual(database['HOST'], 'localhost')


class ProductionSettingsTests(SimpleTestCase):
    def test_vercel_turns_debug_off_and_enables_https(self):
        settings = load_settings(**VERCEL_ENV)
        self.assertFalse(settings['DEBUG'])
        self.assertTrue(settings['SECURE_SSL_REDIRECT'])
        self.assertTrue(settings['SESSION_COOKIE_SECURE'])
        self.assertTrue(settings['CSRF_COOKIE_SECURE'])
        self.assertEqual(settings['SECURE_PROXY_SSL_HEADER'], ('HTTP_X_FORWARDED_PROTO', 'https'))
        self.assertEqual(settings['ALLAUTH_TRUSTED_CLIENT_IP_HEADER'], 'X-Real-IP')
        self.assertTrue(settings['STATIC_ROOT'])

    def test_proxy_headers_are_not_trusted_outside_vercel(self):
        settings = load_settings(DJANGO_DEBUG='0', DJANGO_SECRET_KEY='test-only-key')
        self.assertNotIn('SECURE_PROXY_SSL_HEADER', settings)
        self.assertNotIn('ALLAUTH_TRUSTED_CLIENT_IP_HEADER', settings)

    def test_allowed_hosts_ignores_spaces_and_blanks(self):
        self.assertEqual(
            load_settings(**VERCEL_ENV)['ALLOWED_HOSTS'], ['example.com', 'www.example.com'],
        )
        self.assertEqual(
            load_settings(**vercel_env_without('DJANGO_ALLOWED_HOSTS'))['ALLOWED_HOSTS'], [],
        )

    def test_missing_secret_key_refuses_to_start(self):
        with self.assertRaisesMessage(ValueError, 'DJANGO_SECRET_KEY'):
            load_settings(**vercel_env_without('DJANGO_SECRET_KEY'))

    def test_vercel_without_postgresql_refuses_to_start(self):
        with self.assertRaisesMessage(ValueError, 'DATABASE_URL'):
            load_settings(**vercel_env_without('DATABASE_URL'))

    def test_database_url_is_parsed(self):
        database = load_settings(**VERCEL_ENV)['DATABASES']['default']
        self.assertEqual(database['ENGINE'], 'django.db.backends.postgresql')
        self.assertEqual(database['NAME'], 'app')
        self.assertEqual(database['USER'], 'user')
        self.assertEqual(database['PASSWORD'], 'p@ss')
        self.assertEqual(database['HOST'], 'db.example.com')
        self.assertEqual(database['PORT'], 6543)
        self.assertEqual(database['OPTIONS'], {'sslmode': 'require'})
        self.assertTrue(database['DISABLE_SERVER_SIDE_CURSORS'])

    def test_non_postgresql_url_is_rejected(self):
        with self.assertRaisesMessage(ValueError, 'DATABASE_URL'):
            load_settings(DATABASE_URL='mysql://user:pw@localhost/app')
