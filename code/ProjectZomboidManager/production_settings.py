"""Production settings used by the container image.

Development keeps using ``ProjectZomboidManager.settings`` (runserver, DEBUG
on). The Docker image sets ``DJANGO_SETTINGS_MODULE`` to this module, which
adds WhiteNoise for static files, disables DEBUG by default and reads the
deployment secrets/URLs from the environment.

All values can be overridden with environment variables:

- ``DJANGO_DEBUG``                  ``0`` / ``1`` (default ``0``)
- ``DJANGO_SECRET_KEY``             **required** secret key (no insecure fallback)
- ``DJANGO_ALLOWED_HOSTS``          **required** comma-separated hosts (no ``*`` fallback)
- ``DJANGO_CSRF_TRUSTED_ORIGINS``   comma-separated origins (optional)
- ``DJANGO_USE_X_FORWARDED_PROTO``  ``1`` when behind an HTTPS reverse proxy

Security flags (all optional):

- ``DJANGO_SESSION_COOKIE_SECURE``          (default: same as ``DJANGO_USE_X_FORWARDED_PROTO``)
- ``DJANGO_CSRF_COOKIE_SECURE``             (default: same as ``DJANGO_USE_X_FORWARDED_PROTO``)
- ``DJANGO_SECURE_SSL_REDIRECT``            (default: same as ``DJANGO_USE_X_FORWARDED_PROTO``)
- ``DJANGO_SECURE_HSTS_SECONDS``            (default ``0``; set e.g. ``31536000`` behind HTTPS)
- ``DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS`` (default ``0``)
- ``DJANGO_SECURE_HSTS_PRELOAD``            (default ``0``)
- ``DJANGO_SECURE_CONTENT_TYPE_NOSNIFF``    (default ``1``)
- ``DJANGO_X_FRAME_OPTIONS``                ``DENY`` / ``SAMEORIGIN`` (default ``DENY``)

When ``DJANGO_USE_X_FORWARDED_PROTO=1`` the secure cookies and the SSL
redirect default to enabled, so an HTTPS reverse proxy gets secure defaults
without extra configuration. Plain HTTP deployments keep them disabled, which
is what allows the local quick start (``http://localhost:8000``) to work.

``DJANGO_SECRET_KEY`` and ``DJANGO_ALLOWED_HOSTS`` have no defaults: the
container refuses to start if either is missing or empty, instead of silently
falling back to values that are unsafe in production.
"""

from __future__ import annotations

import os

from django.core.exceptions import ImproperlyConfigured

from .settings import *  # noqa: F401,F403


def _flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')


def _text(name: str, default: str = '') -> str:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip()


def _integer(name: str, default: int = 0) -> int:
    raw = _text(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ImproperlyConfigured(
            f'{name} must be an integer, got {raw!r}.'
        ) from exc
    if value < 0:
        raise ImproperlyConfigured(f'{name} must be zero or greater, got {value}.')
    return value


def _list(name: str, default: list[str] | None = None) -> list[str]:
    raw = _text(name)
    values = [item.strip() for item in raw.split(',') if item.strip()]
    return values or list(default or [])


def _required(name: str) -> str:
    value = _text(name)
    if not value:
        raise ImproperlyConfigured(
            f'{name} is required in production and must not be empty. '
            'Set it in the environment (for Docker Compose, in .env).'
        )
    return value


DEBUG = _flag('DJANGO_DEBUG', False)
SECRET_KEY = _required('DJANGO_SECRET_KEY')
ALLOWED_HOSTS = _list('DJANGO_ALLOWED_HOSTS')
if not ALLOWED_HOSTS:
    raise ImproperlyConfigured(
        'DJANGO_ALLOWED_HOSTS is required in production and must not be empty. '
        'Provide a comma-separated list of hostnames/IPs '
        '(for Docker Compose, set it in .env).'
    )
CSRF_TRUSTED_ORIGINS = _list('DJANGO_CSRF_TRUSTED_ORIGINS')

# Security flags exposed per environment. When the app is behind an HTTPS
# reverse proxy (`DJANGO_USE_X_FORWARDED_PROTO=1`), the cookie and redirect
# flags default to secure values. Plain HTTP deployments keep them off so the
# local quick start keeps working; enable them explicitly in production.
_HTTPS = _flag('DJANGO_USE_X_FORWARDED_PROTO', False)

SESSION_COOKIE_SECURE = _flag('DJANGO_SESSION_COOKIE_SECURE', _HTTPS)
CSRF_COOKIE_SECURE = _flag('DJANGO_CSRF_COOKIE_SECURE', _HTTPS)
SECURE_SSL_REDIRECT = _flag('DJANGO_SECURE_SSL_REDIRECT', _HTTPS)
SECURE_HSTS_SECONDS = _integer('DJANGO_SECURE_HSTS_SECONDS', 0)
SECURE_HSTS_INCLUDE_SUBDOMAINS = _flag(
    'DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS', False
)
SECURE_HSTS_PRELOAD = _flag('DJANGO_SECURE_HSTS_PRELOAD', False)
SECURE_CONTENT_TYPE_NOSNIFF = _flag('DJANGO_SECURE_CONTENT_TYPE_NOSNIFF', True)

X_FRAME_OPTIONS = _text('DJANGO_X_FRAME_OPTIONS', 'DENY').upper()
if X_FRAME_OPTIONS not in ('DENY', 'SAMEORIGIN'):
    raise ImproperlyConfigured(
        'DJANGO_X_FRAME_OPTIONS must be DENY or SAMEORIGIN, '
        f'got {X_FRAME_OPTIONS!r}.'
    )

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
        # Hashes file names and rewrites {% static %} references, so browsers
        # can cache CSS/JS forever while a new deploy gets fresh URLs.
        'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage',
    },
}

# Serve uploaded media (avatars) in production as well. The base URLconf only
# mounts it when DEBUG is on.
ROOT_URLCONF = 'ProjectZomboidManager.production_urls'

if _HTTPS:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
