"""Create, list, upload, download, restore and delete PZ backups.

PZ writes automatic ZIP backups under ``<CACHEDIR>/backups/`` (``startup``
and ``version``). The manager adds two more kinds:

- ``manual``: snapshots created from the UI while PZ is stopped;
- ``uploaded``: ZIPs uploaded from another installation/computer.

They all share the same layout (``options.ini``, ``db/``, ``Server/`` and
``Saves/``), so an uploaded backup can later be restored like an automatic
one. This module is intentionally conservative:

- only files directly under the known backup folders are served;
- creating/restoring is refused while PZ is running;
- every ZIP member is validated (no absolute paths, no ``..``, no encrypted
  entries, size/count limits);
- restoring can retarget the archive's server profile to the currently
  selected profile (useful when restoring an old backup into a new server);
- restored files are chowned back to the PZ run user.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from django.conf import settings
from django.utils.translation import gettext_lazy as _

from . import pz_config, pz_server

logger = logging.getLogger(__name__)

BACKUP_KINDS = ('manual', 'uploaded', 'startup', 'version', 'pre_restore')
AUTO_KINDS = ('startup', 'version')

# Retention for the ZIPs the manager itself creates or accepts. PZ automatic
# backups are already rotated by PZ via BackupsCount, so they are not touched.
# Pre-restore safety snapshots share the manual limit because they are also
# manager-created snapshots.
RETAINED_KINDS = {
    'manual': ('PZ_BACKUP_MANUAL_KEEP', 10),
    'uploaded': ('PZ_BACKUP_UPLOADED_KEEP', 10),
    'pre_restore': ('PZ_BACKUP_MANUAL_KEEP', 10),
}

KIND_LABELS = {
    'manual': _('Manual'),
    'uploaded': _('Uploaded'),
    'startup': _('Startup'),
    'version': _('Version'),
    'pre_restore': _('Pre-restore'),
}

# Upload/restore guards. A huge PZ world can be many GB, so keep the limits
# generous while still refusing obvious ZIP bombs.
MAX_UPLOAD_BYTES = 4 * 1024 ** 3
MAX_MEMBERS = 250_000
MAX_UNCOMPRESSED_BYTES = 50 * 1024 ** 3

_AUTO_RE = re.compile(r'^backup_[0-9]+\.zip$')
_CUSTOM_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,140}\.zip$')


class BackupError(Exception):
    """A backup operation could not be completed."""


def backups_root() -> Path:
    return pz_config._cache_dir() / 'backups'


def _kind_dir(kind: str) -> Path:
    if kind not in BACKUP_KINDS:
        raise BackupError(_('Unknown backup type.'))
    return backups_root() / kind


def _valid_name(kind: str, name: str) -> bool:
    value = name or ''
    if kind in AUTO_KINDS:
        return bool(_AUTO_RE.match(value))
    return bool(_CUSTOM_RE.match(value)) and '..' not in value


def _keep_limit(kind: str) -> int:
    setting_name, default = RETAINED_KINDS[kind]
    raw_default = getattr(settings, setting_name, default)
    try:
        default = int(raw_default)
    except (TypeError, ValueError):
        pass
    return max(0, pz_config.app_int(setting_name, default))


def prune_backups(kind: str) -> int:
    """Delete old manual/uploaded ZIPs beyond the configured keep count.

    ``PZ_BACKUP_MANUAL_KEEP`` and ``PZ_BACKUP_UPLOADED_KEEP`` default to 10
    files each; ``0`` disables retention for that kind. PZ's own automatic
    backups (``startup``/``version``) are managed by ``BackupsCount`` in the
    server INI and are never touched here.
    """
    if kind not in RETAINED_KINDS:
        return 0
    limit = _keep_limit(kind)
    if limit <= 0:
        return 0
    directory = _kind_dir(kind)
    if not directory.is_dir():
        return 0

    files: list[tuple[float, Path]] = []
    for path in directory.glob('*.zip'):
        if path.is_symlink() or not path.is_file():
            continue
        if not _valid_name(kind, path.name):
            continue
        try:
            files.append((path.stat().st_mtime, path))
        except OSError:
            continue
    files.sort(key=lambda item: (item[0], item[1].name), reverse=True)

    removed = 0
    for _mtime, path in files[limit:]:
        try:
            path.unlink()
            removed += 1
        except OSError:
            logger.warning('Could not delete old backup %s', path)
    return removed


def prune_all_backups() -> int:
    """Apply manual/uploaded retention to every managed kind."""
    removed = 0
    for kind in RETAINED_KINDS:
        try:
            removed += prune_backups(kind)
        except Exception:  # noqa: BLE001 - cleanup must not break the page
            logger.exception('Could not prune %s backups', kind)
    return removed


def backup_path(kind: str, name: str) -> Path:
    """Resolve a backup file, rejecting traversal and unknown kinds/custom names."""
    if kind not in BACKUP_KINDS:
        raise BackupError(_('Unknown backup type.'))
    if not _valid_name(kind, name):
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
    prune_all_backups()
    items: list[dict] = []
    for kind in BACKUP_KINDS:
        directory = _kind_dir(kind)
        if not directory.is_dir():
            continue
        pattern = 'backup_*.zip' if kind in AUTO_KINDS else '*.zip'
        for path in directory.glob(pattern):
            if not path.is_file() or not _valid_name(kind, path.name):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            info = _zip_info(path)
            items.append({
                'kind': kind,
                'kind_label': KIND_LABELS[kind],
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


def _validate_server_name(name: str) -> str:
    value = (name or '').strip()
    if (
        not value
        or value in ('.', '..')
        or '/' in value
        or '\\' in value
        or '\x00' in value
        or Path(value).name != value
    ):
        raise BackupError(_('Invalid server profile name.'))
    return value


def _server_busy() -> bool:
    return (
        pz_server.is_running()
        or pz_server.is_starting()
        or pz_server.is_stopping()
    )


def _iter_dir_files(directory: Path, arc_root: str) -> list[tuple[Path, str]]:
    out: list[tuple[Path, str]] = []
    if not directory.is_dir():
        return out
    for path in sorted(directory.rglob('*')):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(directory).as_posix()
        out.append((path, f'{arc_root}/{relative}'))
    return out


def _profile_entries(cache: Path, servername: str) -> list[tuple[Path, str]]:
    """Files that make up a restorable snapshot of one server profile."""
    entries: list[tuple[Path, str]] = []

    options = cache / 'options.ini'
    if options.is_file() and not options.is_symlink():
        entries.append((options, 'options.ini'))

    db_dir = cache / 'db'
    for suffix in ('', '-wal', '-shm'):
        path = db_dir / f'{servername}.db{suffix}'
        if path.is_file() and not path.is_symlink():
            entries.append((path, f'db/{path.name}'))

    server_dir = cache / 'Server'
    server_files = [server_dir / f'{servername}.ini']
    try:
        server_files.extend(sorted(server_dir.glob(f'{servername}_*')))
    except OSError:
        pass
    for path in server_files:
        if path.is_file() and not path.is_symlink():
            entries.append((path, f'Server/{path.name}'))

    world = cache / 'Saves' / 'Multiplayer' / servername
    entries.extend(_iter_dir_files(world, f'Saves/Multiplayer/{servername}'))

    # Keep archive names unique in case of overlapping patterns.
    seen: set[str] = set()
    unique: list[tuple[Path, str]] = []
    for path, arcname in entries:
        if arcname in seen:
            continue
        seen.add(arcname)
        unique.append((path, arcname))
    return unique


def _write_snapshot(
    kind: str,
    prefix: str,
    entries: list[tuple[Path, str]],
) -> tuple[str, Path]:
    """Write ``entries`` to a timestamped ZIP inside ``kind``'s directory."""
    directory = _kind_dir(kind)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    base = f'{prefix}_{stamp}'
    archive_name = f'{base}.zip'
    counter = 2
    while (directory / archive_name).exists():
        archive_name = f'{base}_{counter}.zip'
        counter += 1

    fd, temp_name = tempfile.mkstemp(
        dir=str(directory), prefix=f'.{prefix}-', suffix='.tmp'
    )
    os.close(fd)
    temp_path = Path(temp_name)
    destination = directory / archive_name
    try:
        with zipfile.ZipFile(
            temp_path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6,
        ) as archive:
            for path, arcname in entries:
                archive.write(path, arcname)
        os.replace(temp_path, destination)
    except Exception as exc:
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise BackupError(_('Could not create the backup.')) from exc
    return archive_name, destination


def create_backup(servername: str | None = None) -> dict:
    """Create a manual snapshot of the selected (or given) server profile."""
    if _server_busy():
        raise BackupError(_('Stop the Project Zomboid server before creating a backup.'))

    name = _validate_server_name(
        servername or pz_config.selected_profile_name() or 'servertest'
    )
    cache = pz_config._cache_dir()
    entries = _profile_entries(cache, name)
    if not entries:
        raise BackupError(
            _('No server files were found for profile “%(name)s”.') % {'name': name}
        )

    archive_name, destination = _write_snapshot('manual', 'manual', entries)
    return {
        'kind': 'manual',
        'name': archive_name,
        'files': len(entries),
        'size': destination.stat().st_size,
        'servername': name,
        'pruned': prune_backups('manual'),
    }


def create_pre_restore_backup(servername: str) -> dict | None:
    """Snapshot the current target profile before a restore overwrites it.

    Returns ``None`` when the profile has no files yet (restoring into a new
    profile does not need a rollback snapshot).
    """
    name = _validate_server_name(servername)
    cache = pz_config._cache_dir()
    entries = _profile_entries(cache, name)
    if not entries:
        return None

    archive_name, destination = _write_snapshot(
        'pre_restore', 'pre_restore', entries
    )
    return {
        'kind': 'pre_restore',
        'name': archive_name,
        'files': len(entries),
        'size': destination.stat().st_size,
        'servername': name,
        'pruned': prune_backups('pre_restore'),
    }


def _safe_member(member: str) -> str | None:
    """Validate a ZIP member name; return None for directories."""
    raw = member or ''
    if raw.startswith(('/', '\\')):
        raise BackupError(_('Backup contains an unsafe path.'))
    normalized = raw.replace('\\', '/')
    if not normalized or normalized.endswith('/'):
        return None
    pure = PurePosixPath(normalized)
    if pure.is_absolute() or '..' in pure.parts:
        raise BackupError(_('Backup contains an unsafe path.'))
    return normalized


def _validate_archive(archive: zipfile.ZipFile) -> list[str]:
    """Check member paths, encryption and resource limits."""
    infos = archive.infolist()
    if len(infos) > MAX_MEMBERS:
        raise BackupError(_('The backup contains too many files.'))
    names: list[str] = []
    total = 0
    meaningful = False
    for info in infos:
        if info.is_dir():
            continue
        if info.flag_bits & 0x1:
            raise BackupError(_('Encrypted backups are not supported.'))
        normalized = _safe_member(info.filename)
        if normalized is None:
            continue
        names.append(normalized)
        total += max(0, info.file_size)
        if total > MAX_UNCOMPRESSED_BYTES:
            raise BackupError(_('The backup is too large to restore safely.'))
        if (
            normalized == 'options.ini'
            or normalized.startswith(('db/', 'Server/', 'Saves/'))
        ):
            meaningful = True
    if not meaningful:
        raise BackupError(_('The ZIP does not contain a Project Zomboid backup.'))
    if archive.testzip() is not None:
        raise BackupError(_('The backup ZIP is invalid.'))
    return names


def save_uploaded_backup(uploaded) -> dict:
    """Store and validate a ZIP uploaded from another installation."""
    filename = Path(getattr(uploaded, 'name', '') or '').name
    if not filename.lower().endswith('.zip'):
        raise BackupError(_('Upload a .zip backup file.'))
    size = int(getattr(uploaded, 'size', 0) or 0)
    if size <= 0:
        raise BackupError(_('The uploaded file is empty.'))
    if size > MAX_UPLOAD_BYTES:
        raise BackupError(_('The uploaded backup is too large.'))

    directory = _kind_dir('uploaded')
    directory.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r'[^A-Za-z0-9._-]+', '_', Path(filename).stem).strip('._-')
    stem = stem[:60] or 'backup'
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    base = f'upload_{stamp}_{stem}'
    archive_name = f'{base}.zip'
    counter = 2
    while (directory / archive_name).exists():
        archive_name = f'{base}_{counter}.zip'
        counter += 1

    fd, temp_name = tempfile.mkstemp(dir=str(directory), prefix='.upload-', suffix='.tmp')
    temp_path = Path(temp_name)
    destination = directory / archive_name
    try:
        with os.fdopen(fd, 'wb') as output:
            for chunk in uploaded.chunks():
                output.write(chunk)
        try:
            with zipfile.ZipFile(temp_path) as archive:
                _validate_archive(archive)
        except (OSError, zipfile.BadZipFile) as exc:
            raise BackupError(_('The uploaded file is not a valid backup ZIP.')) from exc
        os.replace(temp_path, destination)
    except BackupError:
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise
    except Exception as exc:
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise BackupError(_('Could not upload the backup.')) from exc

    return {
        'kind': 'uploaded',
        'name': archive_name,
        'files': _zip_info(destination)['files'],
        'size': destination.stat().st_size,
        'pruned': prune_backups('uploaded'),
    }


def delete_backup(kind: str, name: str) -> dict:
    """Delete one stored backup file (automatic, manual or uploaded)."""
    path = backup_path(kind, name)
    try:
        path.unlink()
    except OSError as exc:
        raise BackupError(_('Could not delete the backup.')) from exc
    return {'kind': kind, 'name': name}


def _member_target(target: Path, member: str) -> Path | None:
    """Return a safe destination path for a ZIP member, or None to skip."""
    normalized = _safe_member(member)
    if normalized is None:
        return None
    pure = PurePosixPath(normalized)
    destination = target.joinpath(*pure.parts).resolve()
    try:
        destination.relative_to(target.resolve())
    except ValueError as exc:
        raise BackupError(_('Backup contains an unsafe path.')) from exc
    return destination


def _profile_from_names(names: list[str]) -> str | None:
    dbs: set[str] = set()
    worlds: set[str] = set()
    for name in names:
        parts = PurePosixPath(name).parts
        if len(parts) >= 2 and parts[0] == 'db' and parts[1].endswith('.db'):
            dbs.add(parts[1][:-3])
        if len(parts) >= 3 and parts[0] == 'Saves' and parts[1] == 'Multiplayer':
            worlds.add(parts[2])
    candidates = dbs or worlds
    if len(candidates) == 1:
        return next(iter(candidates))
    return None


def _retarget(name: str, source: str, target: str) -> str:
    """Rename a member's source profile paths to the target profile."""
    parts = list(PurePosixPath(name).parts)
    changed = False
    if len(parts) >= 2 and parts[0] == 'db':
        filename = parts[1]
        if filename == f'{source}.db' or filename.startswith(f'{source}.db-'):
            parts[1] = target + filename[len(source):]
            changed = True
    elif len(parts) >= 2 and parts[0] == 'Server':
        filename = parts[1]
        if filename == f'{source}.ini' or filename.startswith(f'{source}_'):
            parts[1] = target + filename[len(source):]
            changed = True
    elif (
        len(parts) >= 3
        and parts[0] == 'Saves'
        and parts[1] == 'Multiplayer'
        and parts[2] == source
    ):
        parts[2] = target
        changed = True
    return '/'.join(parts) if changed else name


def restore_backup(
    kind: str,
    name: str,
    target_servername: str | None = None,
) -> dict:
    """Safely restore a backup into ``<CACHEDIR>``.

    ``target_servername`` maps the archive's profile (detected from
    ``db/<name>.db`` or ``Saves/Multiplayer/<name>``) to the selected server
    profile, so an old backup can be restored into a newly-created server.
    """
    if _server_busy():
        raise BackupError(_('Stop the Project Zomboid server before restoring a backup.'))

    path = backup_path(kind, name)
    target = pz_config._cache_dir()
    target.mkdir(parents=True, exist_ok=True)
    target_profile = (
        _validate_server_name(target_servername)
        if target_servername
        else None
    )

    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise BackupError(_('The backup ZIP is invalid.')) from exc

    restored = 0
    source_profile = None
    pre_restore = None
    try:
        with archive:
            names = _validate_archive(archive)
            source_profile = _profile_from_names(names)
            snapshot_profile = target_profile or source_profile
            if snapshot_profile:
                try:
                    snapshot = create_pre_restore_backup(snapshot_profile)
                except BackupError as exc:
                    raise BackupError(
                        _(
                            'Could not create the pre-restore snapshot: '
                            '%(error)s'
                        ) % {'error': exc}
                    ) from exc
                if snapshot:
                    pre_restore = snapshot['name']

            members: list[tuple[zipfile.ZipInfo, str, Path]] = []
            world_dirs: set[str] = set()
            for info in archive.infolist():
                if info.is_dir():
                    continue
                original = _safe_member(info.filename)
                if original is None:
                    continue
                mapped = original
                if target_profile and source_profile and source_profile != target_profile:
                    mapped = _retarget(original, source_profile, target_profile)
                parts = PurePosixPath(mapped).parts
                if len(parts) >= 3 and parts[0] == 'Saves' and parts[1] == 'Multiplayer':
                    world_dirs.add(parts[2])
                destination = _member_target(target, mapped)
                if destination is not None:
                    members.append((info, mapped, destination))

            # Replace the complete save directory represented by the backup so
            # stale chunks/files from the current (newer) world cannot survive
            # a restore. Other profiles are left untouched.
            for world_name in world_dirs:
                if world_name in ('', '.', '..') or '/' in world_name or '\\' in world_name:
                    continue
                world_dir = target / 'Saves' / 'Multiplayer' / world_name
                try:
                    resolved = world_dir.resolve()
                    resolved.relative_to(target.resolve())
                except (OSError, ValueError):
                    continue
                if world_dir.is_symlink():
                    world_dir.unlink()
                elif world_dir.is_dir():
                    shutil.rmtree(world_dir)

            for info, _mapped, destination in members:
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
            logger.warning(
                'Restored backup but could not chown PZ files', exc_info=True
            )

    return {
        'restored': restored,
        'name': name,
        'kind': kind,
        'source_profile': source_profile,
        'target_profile': target_profile or source_profile,
        'pre_restore': pre_restore,
    }
