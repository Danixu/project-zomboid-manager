"""Build Django's ``DATABASES`` setting from environment variables.

SQLite is the default and lives in ``<BASE_DIR>/data/db.sqlite3`` so the
whole directory can be mounted as a persistent volume. PostgreSQL and
MariaDB/MySQL are enabled with ``DB_ENGINE`` plus the usual connection
variables.

Supported engines (``DB_ENGINE``):

- ``sqlite`` (default) / ``sqlite3``
- ``postgresql`` / ``postgres``
- ``mariadb`` / ``mysql``

Environment variables:

- ``DB_ENGINE``        sqlite | postgresql | mariadb (default ``sqlite``)
- ``DB_NAME``          database name (required for network engines)
- ``DB_USER``          database user
- ``DB_PASSWORD``      database password
- ``DB_HOST``          database host (default ``127.0.0.1``)
- ``DB_PORT``          database port (default ``5432`` / ``3306``)
- ``DB_CONN_MAX_AGE``  persistent connection age in seconds (default ``0``)
- ``DB_CHARSET``       MariaDB/MySQL charset (default ``utf8mb4``)
- ``SQLITE_PATH``      SQLite file, absolute or relative to ``BASE_DIR``
- ``SQLITE_TIMEOUT``   SQLite busy timeout in seconds (default ``20``)
"""

from __future__ import annotations

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

SQLITE_ENGINES = frozenset({'sqlite', 'sqlite3'})
POSTGRES_ENGINES = frozenset({'postgres', 'postgresql', 'psql'})
MYSQL_ENGINES = frozenset({'mariadb', 'mysql'})


def _text(env: dict[str, str], name: str, default: str = '') -> str:
    value = env.get(name)
    if value is None or not str(value).strip():
        return default
    return str(value).strip()


def _integer(env: dict[str, str], name: str, default: int) -> int:
    raw = _text(env, name, str(default))
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ImproperlyConfigured(
            f'{name} must be an integer, got {raw!r}.'
        ) from exc


def _sqlite_path(base_dir: Path, env: dict[str, str]) -> str | Path:
    raw = _text(env, 'SQLITE_PATH')
    if not raw:
        return Path(base_dir) / 'data' / 'db.sqlite3'
    if raw == ':memory:':
        return raw
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path(base_dir) / path
    return path


def build_databases(
    base_dir: str | Path,
    env: dict[str, str] | None = None,
) -> dict:
    """Return a valid Django ``DATABASES`` dict for the selected engine."""
    env = os.environ if env is None else env
    base_dir = Path(base_dir)
    engine = _text(env, 'DB_ENGINE', 'sqlite').lower()

    if engine in SQLITE_ENGINES:
        path = _sqlite_path(base_dir, env)
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        return {
            'default': {
                'ENGINE': 'django.db.backends.sqlite3',
                'NAME': path,
                'OPTIONS': {
                    'timeout': _integer(env, 'SQLITE_TIMEOUT', 20),
                },
            }
        }

    if engine not in POSTGRES_ENGINES | MYSQL_ENGINES:
        raise ImproperlyConfigured(
            f'Unsupported DB_ENGINE {engine!r}. Use sqlite, postgresql or mariadb.'
        )

    name = _text(env, 'DB_NAME')
    if not name:
        raise ImproperlyConfigured(
            'DB_NAME is required when DB_ENGINE is postgresql or mariadb.'
        )

    config = {
        'NAME': name,
        'USER': _text(env, 'DB_USER'),
        'PASSWORD': env.get('DB_PASSWORD', ''),
        'HOST': _text(env, 'DB_HOST', '127.0.0.1'),
        'PORT': _text(
            env,
            'DB_PORT',
            '5432' if engine in POSTGRES_ENGINES else '3306',
        ),
        'CONN_MAX_AGE': _integer(env, 'DB_CONN_MAX_AGE', 0),
    }

    if engine in POSTGRES_ENGINES:
        config['ENGINE'] = 'django.db.backends.postgresql'
    else:
        config['ENGINE'] = 'django.db.backends.mysql'
        config['OPTIONS'] = {
            'charset': _text(env, 'DB_CHARSET', 'utf8mb4'),
            'init_command': "SET sql_mode='STRICT_TRANS_TABLES'",
        }

    return {'default': config}
