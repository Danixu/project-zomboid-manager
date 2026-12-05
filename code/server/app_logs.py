"""Read the manager's rotating application log file.

The file is configured in Django ``LOGGING`` (``APP_LOG_DIR/manager.log``).
Reading, tailing and cursor handling reuse :mod:`server.pz_logs` so the log
viewer only has one implementation.
"""

from __future__ import annotations

from pathlib import Path

from django.conf import settings

from . import pz_logs

LOG_FILENAME = 'manager.log'


def log_file() -> Path:
    directory = Path(
        getattr(settings, 'APP_LOG_DIR', settings.BASE_DIR / 'data' / 'logs')
    )
    return directory / LOG_FILENAME


def available() -> bool:
    return log_file().is_file()


def read_tail(max_lines: int = 300) -> tuple[int, list[str], str]:
    return pz_logs.read_tail_with_cursor_path(log_file(), max_lines)


def read_since(cursor: str) -> dict | None:
    return pz_logs.read_since_path(log_file(), cursor)
