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

import os
from collections import deque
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


def read_tail_path(path: Path, max_lines: int = 300) -> tuple[int, list[str]]:
    """Read the tail of an arbitrary log path using the shared reader."""
    return pz_server.read_log_tail(max_lines, log_path=path)


def read_tail(source: str, max_lines: int = 300) -> tuple[int, list[str]]:
    return read_tail_path(source_file(source), max_lines)


# Maximum bytes read per incremental poll. A burst larger than this is
# returned over several polls instead of loading the whole file at once.
LOG_READ_CHUNK = 512 * 1024


def _cursor_token(st: os.stat_result, offset: int) -> str:
    """Opaque cursor: file identity + byte offset."""
    return f'{st.st_dev:x}:{st.st_ino:x}:{offset:d}'


def _parse_cursor(value: str | None) -> tuple[int, int, int] | None:
    try:
        dev, ino, offset = str(value or '').split(':', 2)
        parsed = (int(dev, 16), int(ino, 16), int(offset))
    except (TypeError, ValueError):
        return None
    if parsed[2] < 0:
        return None
    return parsed


def read_tail_with_cursor_path(
    path: Path, max_lines: int = 300
) -> tuple[int, list[str], str]:
    """Return ``(total, tail, cursor)`` for an arbitrary log path.

    The cursor is opaque and includes the file identity (device + inode), so a
    rotated/replaced log triggers a reset on the next incremental read.
    """
    try:
        max_lines = max(1, int(max_lines))
    except (TypeError, ValueError):
        max_lines = 300
    tail: deque[str] = deque(maxlen=max_lines)
    total = 0
    offset = 0
    try:
        with open(path, 'rb') as fh:
            st = os.fstat(fh.fileno())
            for raw in fh:
                total += 1
                tail.append(raw.rstrip(b'\r\n').decode('utf-8', errors='replace'))
            offset = fh.tell()
    except OSError:
        return 0, [], ''
    return total, list(tail), _cursor_token(st, offset)


def read_tail_with_cursor(
    source: str, max_lines: int = 300
) -> tuple[int, list[str], str]:
    return read_tail_with_cursor_path(source_file(source), max_lines)


def read_since_path(path: Path, cursor: str) -> dict | None:
    """Read only the bytes appended after ``cursor`` for an arbitrary path.

    Returns ``None`` when the cursor is invalid or stale (the file was
    truncated or rotated); the caller should then fall back to a tail read.
    Lines without a trailing newline are left for the next poll so a
    half-written line is not displayed twice.
    """
    parsed = _parse_cursor(cursor)
    if parsed is None:
        return None
    dev, ino, offset = parsed
    try:
        with open(path, 'rb') as fh:
            st = os.fstat(fh.fileno())
            if (st.st_dev, st.st_ino) != (dev, ino) or st.st_size < offset:
                return None
            fh.seek(offset)
            data = fh.read(LOG_READ_CHUNK)
            if not data:
                return {'lines': [], 'cursor': _cursor_token(st, offset)}
            last_newline = data.rfind(b'\n')
            if last_newline < 0:
                return {'lines': [], 'cursor': _cursor_token(st, offset)}
            complete = data[:last_newline + 1]
            lines = complete.decode('utf-8', errors='replace').splitlines()
            return {
                'lines': lines,
                'cursor': _cursor_token(st, offset + len(complete)),
            }
    except OSError:
        return None


def read_since(source: str, cursor: str) -> dict | None:
    return read_since_path(source_file(source), cursor)
