"""Delete a PZ server profile and every file that belongs to it.

A server profile is not only the ``ServerProfile`` row in the app DB: PZ also
stores a config INI, SandboxVars/spawn files, its user database and the
multiplayer world save. Deleting a profile must remove all of them so no
orphan files are left behind (or silently reused by a future profile with the
same name).

Safety rules:

- the name is validated before touching the filesystem (no traversal);
- every resolved path must stay inside the PZ cache directory;
- a profile currently used by the running PZ process cannot be deleted;
- the DB row is only removed after every file operation succeeds, so a
  permissions error can be fixed and the deletion retried.

Global artifacts such as ``backups/`` and ``Logs/`` are shared by all
profiles and are intentionally left untouched.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from django.utils.translation import gettext_lazy as _

from . import pz_config, pz_server


class ProfileDeleteError(Exception):
    """A server profile could not be deleted safely."""


def _validate_name(name: str) -> str:
    value = (name or '').strip()
    if (
        not value
        or value in ('.', '..')
        or '/' in value
        or '\\' in value
        or '\x00' in value
        or Path(value).name != value
    ):
        raise ProfileDeleteError(_('Invalid server profile name.'))
    return value


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def related_paths(name: str) -> list[Path]:
    """Every existing file/directory owned by ``name`` (safe, de-duplicated)."""
    name = _validate_name(name)
    cache = pz_config._cache_dir()
    candidates: list[Path] = []

    server_dir = cache / 'Server'
    candidates.append(server_dir / f'{name}.ini')
    # SandboxVars, spawnpoints, spawnregions and any future per-profile file.
    try:
        candidates.extend(server_dir.glob(f'{name}_*'))
    except OSError:
        pass

    db_dir = cache / 'db'
    candidates.append(db_dir / f'{name}.db')
    # SQLite journal/WAL/SHM sidecars, if present.
    try:
        candidates.extend(db_dir.glob(f'{name}.db-*'))
    except OSError:
        pass

    # The server world (players.db, vehicles.db, map data, ...).
    candidates.append(cache / 'Saves' / 'Multiplayer' / name)

    out: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        try:
            if not (path.exists() or path.is_symlink()):
                continue
        except OSError:
            continue
        if not _inside(path, cache):
            continue
        out.append(path)
    return out


def delete_profile(name: str) -> dict:
    """Delete a profile's files + DB row and return a summary.

    Raises :class:`ProfileDeleteError` (with a user-facing message) when the
    profile is in use, the name is invalid, or any file cannot be removed.
    """
    name = _validate_name(name)

    if pz_server.is_running():
        active = pz_server.active_server_name()
        selected = pz_config.selected_profile_name()
        if active is None:
            raise ProfileDeleteError(
                _('The server is running and its profile could not be determined. '
                  'Stop it before deleting.')
            )
        if name == selected:
            raise ProfileDeleteError(
                _('The server is running. Stop it before deleting the current profile.')
            )
        if name == active:
            raise ProfileDeleteError(
                _('The server is running with this profile. Stop it before deleting.')
            )

    paths = related_paths(name)
    removed: list[str] = []
    files = 0
    directories = 0
    errors: list[str] = []
    for path in paths:
        is_dir = path.is_dir() and not path.is_symlink()
        try:
            if is_dir:
                shutil.rmtree(path)
                directories += 1
            else:
                path.unlink()
                files += 1
            removed.append(str(path))
        except OSError as exc:
            errors.append(f'{path}: {exc}')

    if errors:
        raise ProfileDeleteError(
            _('Could not delete some files; the profile was kept so you can retry: ')
            + '; '.join(errors)
        )

    from .models import ServerProfile

    row = ServerProfile.objects.filter(name=name).first()
    was_selected = bool(row and row.is_selected)
    if row is not None:
        row.delete()
        if was_selected:
            replacement = ServerProfile.objects.order_by('id').first()
            if replacement is not None:
                replacement.is_selected = True
                replacement.save(update_fields=['is_selected', 'updated_at'])

    return {
        'name': name,
        'removed': removed,
        'files': files,
        'directories': directories,
    }
