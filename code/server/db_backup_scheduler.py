"""Background scheduler for automatic manager database backups.

A daemon thread started from ``ServerConfig.ready``. Every minute it checks
whether ``DB_BACKUP_INTERVAL`` has elapsed since the newest backup and, if so,
creates a new one using :mod:`server.db_backup`.

The call is skipped for tests and one-shot management commands, and a lock
file keeps a single process in charge even if several workers are started.
Failures are logged and retried with a backoff; they never stop the web app.
"""

from __future__ import annotations

import logging
import os
import sys
import threading

from django.conf import settings

from . import db_backup

logger = logging.getLogger(__name__)

INITIAL_DELAY = 60.0       # let migrations/startup finish first
CHECK_INTERVAL = 60.0
FAILURE_RETRY = 300.0

_thread: threading.Thread | None = None
_stop = threading.Event()
_lock = threading.Lock()
_lock_fd = None


def _enabled() -> bool:
    argv = sys.argv or []
    if 'test' in argv or 'testserver' in argv:
        return False
    try:
        from . import pz_server

        if pz_server.NON_SERVER_COMMANDS.intersection(argv[1:]):
            return False
        if pz_server._is_dev_reloader_parent():
            return False
    except Exception:  # noqa: BLE001 - never block startup
        logger.debug(
            'Could not determine the DB backup scheduler command context',
            exc_info=True,
        )
    return True


def _acquire_process_lock():
    try:
        import fcntl
    except ImportError:  # non-Unix
        return os.open(os.devnull, os.O_RDONLY)
    try:
        from .pz_server import _run_dir

        run_dir = _run_dir()
    except Exception:  # noqa: BLE001
        run_dir = settings.BASE_DIR / 'run'
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    try:
        fd = os.open(
            os.fspath(run_dir / 'db-backup-scheduler.lock'),
            os.O_RDWR | os.O_CREAT,
            0o644,
        )
    except OSError:
        return os.open(os.devnull, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def start() -> None:
    """Start the daemon scheduler (idempotent)."""
    global _thread, _lock_fd
    if not _enabled():
        return
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        lock_fd = _acquire_process_lock()
        if lock_fd is None:
            return
        _lock_fd = lock_fd
        _stop.clear()
        _thread = threading.Thread(
            target=_run, name='db-backup-scheduler', daemon=True
        )
        _thread.start()


def stop() -> None:
    _stop.set()
    global _lock_fd
    if _lock_fd is not None:
        try:
            os.close(_lock_fd)
        except OSError:
            pass
        _lock_fd = None


def _run() -> None:
    if _stop.wait(INITIAL_DELAY):
        return
    while not _stop.is_set():
        try:
            if db_backup.backup_enabled() and db_backup.is_due():
                result = db_backup.create_backup()
                logger.info(
                    'Manager DB backup created: %s (%s bytes)',
                    result['name'],
                    result['size'],
                )
            delay = CHECK_INTERVAL
        except Exception:  # noqa: BLE001 - backups must never kill the app
            logger.exception('Manager DB backup failed')
            delay = FAILURE_RETRY
        if _stop.wait(delay):
            break
