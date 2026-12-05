"""Automatic backups of the manager database, adapted to each engine.

The manager supports SQLite, PostgreSQL and MariaDB/MySQL, so a simple file
copy only works for SQLite. This module uses the native mechanism for each
vendor:

* SQLite: Python's online backup API, which produces a consistent copy even
  with WAL enabled.
* PostgreSQL: ``pg_dump --format=custom`` (restore with ``pg_restore``).
* MariaDB/MySQL: ``mysqldump``/``mariadb-dump`` piped through gzip (restore
  with ``gunzip -c file.sql.gz | mysql ...``).

Configuration is exposed through ``DB_BACKUP_*`` environment variables (see
``settings.py``). Backups live under ``<BASE_DIR>/data/db-backups`` by default,
inside the persistent ``/app/data`` volume.
"""

from __future__ import annotations

import gzip
import logging
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from django.conf import settings
from django.db import connections

from . import pz_config

logger = logging.getLogger(__name__)

_EXTENSIONS = {
    'sqlite': '.sqlite3',
    'postgresql': '.dump',
    'mysql': '.sql.gz',
}

_FALSY = {'0', 'false', 'no', 'off'}


class DbBackupError(Exception):
    """A manager database backup could not be created."""


def backups_dir() -> Path:
    return Path(
        getattr(settings, 'DB_BACKUPS_DIR', settings.BASE_DIR / 'data' / 'db-backups')
    )


def _interval_seconds() -> int:
    default = getattr(settings, 'DB_BACKUP_INTERVAL', 86400)
    return max(60, pz_config.app_int('DB_BACKUP_INTERVAL', int(default)))


def _keep_count() -> int:
    default = getattr(settings, 'DB_BACKUP_KEEP', 7)
    return max(1, pz_config.app_int('DB_BACKUP_KEEP', int(default)))


def backup_files() -> list[Path]:
    """Existing backups, newest first."""
    try:
        return sorted(
            (
                path
                for path in backups_dir().glob('manager_db_*')
                if path.is_file() and not path.is_symlink()
            ),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return []


def list_backups() -> list[dict]:
    items = []
    for path in backup_files():
        try:
            stat = path.stat()
        except OSError:
            continue
        items.append({
            'name': path.name,
            'path': str(path),
            'size': stat.st_size,
            'mtime': stat.st_mtime,
            'updated': datetime.fromtimestamp(stat.st_mtime).strftime(
                '%Y-%m-%d %H:%M'
            ),
        })
    return items


def is_due() -> bool:
    """Whether a scheduled backup should run now."""
    files = backup_files()
    if not files:
        return True
    try:
        return time.time() - files[0].stat().st_mtime >= _interval_seconds()
    except OSError:
        return True


def prune() -> int:
    """Delete old backups beyond ``DB_BACKUP_KEEP``. Returns deleted count."""
    removed = 0
    for path in backup_files()[_keep_count():]:
        try:
            path.unlink()
            removed += 1
        except OSError:
            logger.warning('Could not delete old DB backup %s', path)
    return removed


def _tool(name: str, default: str = '') -> str:
    value = str(getattr(settings, name, default) or default).strip()
    return value


def _postgresql_command(settings_dict: dict) -> tuple[list[str], dict[str, str]]:
    name = str(settings_dict.get('NAME') or '')
    if not name:
        raise DbBackupError('The PostgreSQL database name is empty.')
    tool = _tool('DB_BACKUP_PG_DUMP', 'pg_dump') or 'pg_dump'
    command = [
        tool,
        '--format=custom',
        '--no-owner',
        '--no-privileges',
        f'--dbname={name}',
    ]
    env = os.environ.copy()
    for env_name, key in (
        ('PGHOST', 'HOST'),
        ('PGPORT', 'PORT'),
        ('PGUSER', 'USER'),
        ('PGPASSWORD', 'PASSWORD'),
    ):
        value = settings_dict.get(key)
        if value not in (None, ''):
            env[env_name] = str(value)
    env.setdefault('PGCONNECT_TIMEOUT', '15')
    return command, env


def _mysql_command(settings_dict: dict) -> tuple[list[str], dict[str, str]]:
    name = str(settings_dict.get('NAME') or '')
    if not name:
        raise DbBackupError('The MariaDB/MySQL database name is empty.')
    tool = _tool('DB_BACKUP_MYSQL_DUMP')
    if not tool:
        tool = shutil.which('mysqldump') or shutil.which('mariadb-dump') or ''
    if not tool:
        raise DbBackupError(
            'mysqldump or mariadb-dump was not found. Install a MySQL/MariaDB '
            'client or set DB_BACKUP_MYSQL_DUMP to its path.'
        )
    charset = (settings_dict.get('OPTIONS') or {}).get('charset') or 'utf8mb4'
    command = [
        tool,
        '--single-transaction',
        '--quick',
        '--skip-lock-tables',
        '--no-tablespaces',
        '--default-character-set',
        str(charset),
    ]
    if settings_dict.get('HOST'):
        command.extend(['--host', str(settings_dict['HOST'])])
    if settings_dict.get('PORT'):
        command.extend(['--port', str(settings_dict['PORT'])])
    if settings_dict.get('USER'):
        command.extend(['--user', str(settings_dict['USER'])])
    command.append(name)
    env = os.environ.copy()
    if settings_dict.get('PASSWORD'):
        env['MYSQL_PWD'] = str(settings_dict['PASSWORD'])
    return command, env


def _run_to_file(command: list[str], env: dict[str, str], destination: Path) -> None:
    try:
        with destination.open('wb') as output:
            result = subprocess.run(
                command,
                stdout=output,
                stderr=subprocess.PIPE,
                env=env,
                check=False,
            )
    except FileNotFoundError as exc:
        raise DbBackupError(
            f'Backup tool not found: {Path(command[0]).name}.'
        ) from exc
    except OSError as exc:
        raise DbBackupError(f'Could not run the backup tool: {exc}') from exc
    if result.returncode != 0:
        detail = result.stderr.decode('utf-8', errors='replace').strip()
        detail = detail.splitlines()[-1] if detail else 'unknown error'
        raise DbBackupError(f'The backup tool failed: {detail}')


def _backup_sqlite(connection, destination: Path) -> None:
    name = str(connection.settings_dict.get('NAME') or '')
    if not name or name == ':memory:' or name.startswith('file:'):
        raise DbBackupError(
            'SQLite in-memory databases cannot be backed up to a file.'
        )
    source_path = Path(name)
    if not source_path.is_file():
        raise DbBackupError(f'SQLite database not found: {source_path}')
    uri = f'file:{quote(source_path.resolve().as_posix(), safe="/")}?mode=ro'
    source = sqlite3.connect(uri, uri=True, timeout=20)
    try:
        target = sqlite3.connect(str(destination))
        try:
            source.backup(target)
        finally:
            target.close()
    except sqlite3.Error as exc:
        raise DbBackupError(f'Could not copy the SQLite database: {exc}') from exc
    finally:
        source.close()


def _backup_postgresql(connection, destination: Path) -> None:
    command, env = _postgresql_command(connection.settings_dict)
    _run_to_file(command, env, destination)


def _backup_mysql(connection, destination: Path) -> None:
    command, env = _mysql_command(connection.settings_dict)
    fd, raw_name = tempfile.mkstemp(
        dir=str(destination.parent), prefix='.db-backup-', suffix='.sql'
    )
    os.close(fd)
    raw_path = Path(raw_name)
    try:
        _run_to_file(command, env, raw_path)
        with raw_path.open('rb') as source, gzip.open(destination, 'wb') as target:
            shutil.copyfileobj(source, target, length=1024 * 1024)
    finally:
        try:
            raw_path.unlink()
        except OSError:
            pass


def _unique_destination(directory: Path, stem: str, extension: str) -> Path:
    destination = directory / f'{stem}{extension}'
    counter = 2
    while destination.exists():
        destination = directory / f'{stem}_{counter}{extension}'
        counter += 1
    return destination


def create_backup(using: str = 'default') -> dict:
    """Create a consistent backup of the manager database."""
    connection = connections[using]
    vendor = connection.vendor
    if vendor not in _EXTENSIONS:
        raise DbBackupError(f'Unsupported database engine: {vendor}')

    directory = backups_dir()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    destination = _unique_destination(
        directory, f'manager_db_{stamp}', _EXTENSIONS[vendor]
    )

    fd, temp_name = tempfile.mkstemp(
        dir=str(directory), prefix='.manager-db-', suffix='.tmp'
    )
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        if vendor == 'sqlite':
            _backup_sqlite(connection, temp_path)
        elif vendor == 'postgresql':
            _backup_postgresql(connection, temp_path)
        else:
            _backup_mysql(connection, temp_path)
        if not temp_path.is_file() or temp_path.stat().st_size == 0:
            raise DbBackupError('The backup file is empty.')
        os.replace(temp_path, destination)
    except DbBackupError:
        _unlink(temp_path)
        raise
    except Exception as exc:  # noqa: BLE001 - report a single actionable error
        _unlink(temp_path)
        raise DbBackupError(f'Could not create the database backup: {exc}') from exc

    pruned = prune()
    stat = destination.stat()
    return {
        'name': destination.name,
        'path': str(destination),
        'engine': vendor,
        'size': stat.st_size,
        'mtime': stat.st_mtime,
        'pruned': pruned,
    }


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def backup_enabled() -> bool:
    raw = getattr(settings, 'DB_BACKUP_ENABLED', True)
    if isinstance(raw, bool):
        default = raw
    else:
        default = str(raw).strip().lower() not in _FALSY
    return pz_config.app_flag('DB_BACKUP_ENABLED', default=default)
