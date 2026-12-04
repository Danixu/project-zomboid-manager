"""Production settings used by the container image.

Development keeps using ``ProjectZomboidManager.settings`` (runserver, DEBUG
on). The Docker image sets ``DJANGO_SETTINGS_MODULE`` to this module, which
adds WhiteNoise for static files, disables DEBUG by default and reads the
deployment secrets/URLs from the environment.

All values can be overridden with environment variables:

- ``DJANGO_DEBUG``                  ``0`` / ``1`` (default ``0``)
- ``DJANGO_SECRET_KEY``             secret key (falls back to the built-in one)
- ``DJANGO_ALLOWED_HOSTS``          comma-separated hosts (default ``*``)
- ``DJANGO_CSRF_TRUSTED_ORIGINS``   comma-separated origins (optional)
- ``DJANGO_USE_X_FORWARDED_PROTO``  ``1`` when behind an HTTPS reverse proxy
"""

from __future__ import annotations

import os

from .settings import *  # noqa: F401,F403


def _flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')


def _list(name: str, default: list[str] | None = None) -> list[str]:
    raw = os.environ.get(name, '')
    values = [item.strip() for item in raw.split(',') if item.strip()]
    return values or list(default or [])


DEBUG = _flag('DJANGO_DEBUG', False)
SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY') or SECRET_KEY
ALLOWED_HOSTS = _list('DJANGO_ALLOWED_HOSTS', ['*'])
CSRF_TRUSTED_ORIGINS = _list('DJANGO_CSRF_TRUSTED_ORIGINS')

# Static files are served by WhiteNoise instead of Django's dev server.
MIDDLEWARE = list(MIDDLEWARE)
_WHITENOISE_MIDDLEWARE = 'whitenoise.middleware.WhiteNoiseMiddleware'
if _WHITENOISE_MIDDLEWARE not in MIDDLEWARE:
    MIDDLEWARE.insert(1, _WHITENOISE_MIDDLEWARE)

STORAGES = {
    'default': {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedStaticFilesStorage',
    },
}

# Serve uploaded media (avatars) in production as well. The base URLconf only
# mounts it when DEBUG is on.
ROOT_URLCONF = 'ProjectZomboidManager.production_urls'

if _flag('DJANGO_USE_X_FORWARDED_PROTO', False):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
