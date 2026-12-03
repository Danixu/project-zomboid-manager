"""Locate and read Project Zomboid's per-run log files.

PZ writes one directory per server run under ``<CACHEDIR>/Logs/logs_*`` and
inside it several logger files:

- ``*_DebugLog-server.txt``: engine/mod/Lua diagnostics
- ``*_admin.txt``: admin actions
- ``*_chat.txt``: chat server events
- ``*_cmd.txt``: filtered client commands
- ``*_ClientActionLogs.txt``: enabled client actions
- ``*_PerkLog.txt``: perk/skill changes
- ``*_pvp.txt``: PvP hits/kills/safety changes

The manager log (``run/pz-server.log``) is exposed as the ``console`` source.
Only these known sources can be read/downloaded; arbitrary paths are rejected.
"""

from __future__ import annotations

from pathlib import Path

from . import pz_config, pz_server

# source key -> glob pattern(s) inside each run directory
LOG_PATTERNS = {
    'debug': ('*_DebugLog-server.txt',),
    'admin': ('*_admin.txt',),
    'chat': ('*_chat.txt',),
    'cmd': ('*_cmd.txt',),
    # PZ's Lua logger is "ClientActionLog" (singular); some docs say
    # ClientActionLogs.txt. Accept both.
    'client_actions': ('*_ClientActionLogs.txt', '*_ClientActionLog.txt'),
    'perk': ('*_PerkLog.txt',),
    'pvp': ('*_pvp.txt', '*_PVP.txt'),
}

SOURCE_ORDER = ('console', 'debug', 'admin', 'chat', 'cmd', 'client_actions', 'perk', 'pvp')
DEFAULT_SOURCE = 'console'


class LogSourceError(Exception):
    """An unknown or unavailable log source was requested."""


def logs_root() -> Path:
    return pz_config._cache_dir() / 'Logs'


def _run_dirs() -> list[Path]:
    def mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    try:
        return sorted(
            (path for path in logs_root().glob('logs_*') if path.is_dir()),
            key=mtime,
            reverse=True,
        )
    except OSError:
        return []


def latest_file(source: str) -> Path | None:
    """Newest file for a logger source across all runs, or None."""
    if source == 'console':
        path = pz_server.log_file()
        return path if path.is_file() else None
    patterns = LOG_PATTERNS.get(source)
    if patterns is None:
        raise LogSourceError('Unknown log source.')
    newest: Path | None = None
    newest_mtime = -1.0
    for run_dir in _run_dirs():
        for pattern in patterns:
            try:
                matches = list(run_dir.glob(pattern))
            except OSError:
                continue
            for path in matches:
                if not path.is_file():
                    continue
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                if mtime > newest_mtime:
                    newest = path
                    newest_mtime = mtime
    return newest


def source_file(source: str) -> Path:
    """Resolved file for a source; raises LogSourceError if unavailable."""
    if source not in SOURCE_ORDER:
        raise LogSourceError('Unknown log source.')
    path = latest_file(source)
    if path is None:
        raise LogSourceError('No log file for this source.')
    return path


def normalize_source(source: str | None) -> str:
    source = (source or '').strip().lower()
    return source if source in SOURCE_ORDER else DEFAULT_SOURCE


def list_sources() -> list[dict]:
    """Describe every known source (available or not)."""
    out: list[dict] = []
    for source in SOURCE_ORDER:
        try:
            path = latest_file(source)
        except LogSourceError:
            path = None
        size = 0
        mtime = None
        if path is not None:
            try:
                stat = path.stat()
                size = stat.st_size
                mtime = stat.st_mtime
            except OSError:
                path = None
        out.append({
            'key': source,
            'available': path is not None,
            'path': str(path) if path else '',
            'size': size,
            'mtime': mtime,
        })
    return out


def read_tail(source: str, max_lines: int = 300) -> tuple[int, list[str]]:
    path = source_file(source)
    return pz_server.read_log_tail(max_lines, log_path=path)
