"""List, download and restore Project Zomboid's automatic backups.

PZ writes ZIP backups under ``<CACHEDIR>/backups/`` (``startup`` and
``version``). They contain ``options.ini``, ``db/``, ``Server/`` and
``Saves/``. This module is intentionally conservative:

- only files directly under the known backup folders are served;
- restore is refused while PZ is running;
- every ZIP member is validated (no absolute paths, no ``..``);
- restored files are chowned back to the PZ run user.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from django.utils.translation import gettext_lazy as _

from . import pz_config, pz_server

BACKUP_KINDS = ('startup', 'version')
_BACKUP_RE = re.compile(r'^backup_[0-9]+\.zip$')


class BackupError(Exception):
    """A backup operation could not be completed."""


def backups_root() -> Path:
    return pz_config._cache_dir() / 'backups'


def _kind_dir(kind: str) -> Path:
    if kind not in BACKUP_KINDS:
        raise BackupError(_('Unknown backup type.'))
    return backups_root() / kind


def backup_path(kind: str, name: str) -> Path:
    """Resolve a backup file, rejecting traversal and unknown kinds."""
    if kind not in BACKUP_KINDS:
        raise BackupError(_('Unknown backup type.'))
    if not _BACKUP_RE.match(name or ''):
        raise BackupError(_('Invalid backup name.'))
    directory = _kind_dir(kind).resolve()
    path = (directory / name).resolve()
    if path.parent != directory:
        raise BackupError(_('Invalid backup path.'))
    if not path.is_file():
        raise BackupError(_('Backup not found.'))
    return path


def _zip_info(path: Path) -> dict:
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            has_db = any(name.startswith('db/') for name in names)
            has_saves = any(name.startswith('Saves/') for name in names)
            has_server = any(name.startswith('Server/') for name in names)
            return {
                'files': len([name for name in names if not name.endswith('/')]),
                'has_db': has_db,
                'has_saves': has_saves,
                'has_server': has_server,
            }
    except (OSError, zipfile.BadZipFile):
        return {
            'files': 0, 'has_db': False, 'has_saves': False,
            'has_server': False,
        }


def list_backups() -> list[dict]:
    """Return metadata for every PZ backup, newest first."""
    items: list[dict] = []
    for kind in BACKUP_KINDS:
        directory = _kind_dir(kind)
        if not directory.is_dir():
            continue
        for path in directory.glob('backup_*.zip'):
            if not path.is_file() or not _BACKUP_RE.match(path.name):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            info = _zip_info(path)
            items.append({
                'kind': kind,
                'name': path.name,
                'size': stat.st_size,
                'mtime': stat.st_mtime,
                'updated': datetime.fromtimestamp(stat.st_mtime).strftime(
                    '%Y-%m-%d %H:%M'
                ),
                **info,
            })
    items.sort(key=lambda item: item['mtime'], reverse=True)
    return items


def _member_target(target: Path, member: str) -> Path | None:
    """Return a safe destination path for a ZIP member, or None to skip."""
    normalized = (member or '').replace('\\', '/').lstrip('/')
    if not normalized or normalized.endswith('/'):
        return None
    pure = PurePosixPath(normalized)
    if pure.is_absolute() or '..' in pure.parts:
        raise BackupError(_('Backup contains an unsafe path.'))
    destination = target.joinpath(*pure.parts).resolve()
    try:
        destination.relative_to(target.resolve())
    except ValueError as exc:
        raise BackupError(_('Backup contains an unsafe path.')) from exc
    return destination


def restore_backup(kind: str, name: str) -> dict:
    """Safely restore a backup into ``<CACHEDIR>``.

    Refuses while PZ is running. Existing files are replaced atomically one by
    one; a malformed archive is rejected before any write starts.
    """
    if pz_server.is_running() or pz_server.is_starting() or pz_server.is_stopping():
        raise BackupError(_('Stop the Project Zomboid server before restoring a backup.'))

    path = backup_path(kind, name)
    target = pz_config._cache_dir()
    target.mkdir(parents=True, exist_ok=True)

    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise BackupError(_('The backup ZIP is invalid.')) from exc

    restored = 0
    try:
        with archive:
            # Verify the compressed data before deleting the current world.
            if archive.testzip() is not None:
                raise BackupError(_('The backup ZIP is invalid.'))

            # Validate every member before touching the current world.
            members = []
            world_dirs: set[str] = set()
            for info in archive.infolist():
                normalized = (info.filename or '').replace('\\', '/').lstrip('/')
                parts = PurePosixPath(normalized).parts
                if len(parts) >= 3 and parts[0] == 'Saves' and parts[1] == 'Multiplayer':
                    world_dirs.add(parts[2])
                if info.is_dir():
                    continue
                destination = _member_target(target, info.filename)
                if destination is not None:
                    members.append((info, destination))

            # Replace the complete save directory represented by the backup so
            # stale chunks/files from the current (newer) world cannot survive
            # a restore. Other profiles are left untouched.
            for name in world_dirs:
                if name in ('', '.', '..') or '/' in name or '\\' in name:
                    continue
                world_dir = (target / 'Saves' / 'Multiplayer' / name)
                try:
                    resolved = world_dir.resolve()
                    resolved.relative_to(target.resolve())
                except (OSError, ValueError):
                    continue
                if world_dir.is_symlink():
                    world_dir.unlink()
                elif world_dir.is_dir():
                    shutil.rmtree(world_dir)

            for info, destination in members:
                destination.parent.mkdir(parents=True, exist_ok=True)
                fd, temp_name = tempfile.mkstemp(
                    dir=str(destination.parent), prefix='.pz-restore-'
                )
                try:
                    with os.fdopen(fd, 'wb') as output:
                        with archive.open(info, 'r') as source:
                            shutil.copyfileobj(source, output, length=1024 * 1024)
                    os.replace(temp_name, destination)
                    restored += 1
                except Exception:
                    try:
                        os.unlink(temp_name)
                    except OSError:
                        pass
                    raise
    except BackupError:
        raise
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise BackupError(_('Could not restore the backup.')) from exc
    finally:
        # PZ runs as `steam`; files written by the web process are root-owned.
        try:
            pz_server.chown_cache_to_run_user()
        except Exception:  # noqa: BLE001 - restore already succeeded
            pass

    return {'restored': restored, 'name': name, 'kind': kind}
