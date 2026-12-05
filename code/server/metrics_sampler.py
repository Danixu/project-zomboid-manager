"""Background sampler: periodically collect system metrics into the DB.

A daemon thread started once per process from ``ServerConfig.ready`` (see
``server/apps.py``). Every ``SAMPLE_INTERVAL_SECONDS`` it collects a
:class:`server.metrics.Sample`, stores a ``SystemMetricSample`` row and
prunes rows older than ``RETENTION_SECONDS``. Everything is wrapped in
try/except — sampling must NEVER crash the web app, and a missing table
(e.g. before ``migrate``) just skips that tick.

Mirrors ``pz_server`` conventions: skipped for one-shot management commands
and during tests; only the real server process samples (not the autoreload
reloader parent).

Settings (environment variable wins, then Django setting, then default):
- ``PZ_METRICS_ENABLED``: set to 0/false/no/off to disable sampling.
- ``PZ_METRICS_SAMPLE_INTERVAL``: seconds between samples (default 10).
- ``PZ_METRICS_RETENTION``: seconds of history to keep (default 86400 = 24h).
- ``PZ_METRICS_DISK_PATH``: filesystem path to measure (default ``/``).
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from . import metrics, pz_config

logger = logging.getLogger(__name__)

DEFAULT_SAMPLE_INTERVAL = 10.0   # seconds
DEFAULT_RETENTION = 86400.0      # keep 24h so the dashboard can show 24h graphs

_FALSY = {'0', 'false', 'no', 'off'}

_thread: threading.Thread | None = None
_stop = threading.Event()
_lock = threading.Lock()
_lock_fd = None  # OS file descriptor for the cross-process lock, held while sampling

# Collector used by the background sampler thread.
collector = metrics.MetricsCollector()
# Separate collector for on-demand (view) snapshots so it never disturbs
# the sampler's rate baseline.
live_collector = metrics.MetricsCollector()


def _setting(name: str, default):
    """env wins, then Django setting, then default."""
    env = os.environ.get(name)
    if env is not None and env != '':
        return env
    value = getattr(settings, name, None)
    if value not in (None, ''):
        return value
    return default


def _float_setting(name: str, default: float, minimum: float) -> float:
    try:
        return max(minimum, float(_setting(name, default)))
    except (TypeError, ValueError):
        return default


def sample_interval() -> float:
    return _float_setting('PZ_METRICS_SAMPLE_INTERVAL', DEFAULT_SAMPLE_INTERVAL, 1.0)


def retention_seconds() -> float:
    raw_hours = pz_config.app_setting('PZ_METRICS_RETENTION_HOURS', '')
    if raw_hours not in (None, ''):
        try:
            return max(3600.0, float(raw_hours) * 3600.0)
        except (TypeError, ValueError):
            pass
    return _float_setting('PZ_METRICS_RETENTION', DEFAULT_RETENTION, 60.0)


def disk_path() -> str:
    return str(_setting('PZ_METRICS_DISK_PATH', '/') or '/')


def sampling_enabled() -> bool:
    """Whether the background sampler should run in this process."""
    if str(_setting('PZ_METRICS_ENABLED', '1')).strip().lower() in _FALSY:
        return False
    # Point the collectors at the configured disk path.
    collector.disk_path = disk_path()
    live_collector.disk_path = disk_path()
    argv = sys.argv or []
    # Never sample during the test suite.
    if 'test' in argv or 'testserver' in argv:
        return False
    # Skip one-shot management commands that aren't starting a server.
    try:
        from . import pz_server
        if pz_server.NON_SERVER_COMMANDS.intersection(argv[1:]):
            return False
        # `runserver` autoreload runs ready() in parent + child; sample in child only.
        if pz_server._is_dev_reloader_parent():
            return False
    except Exception:  # noqa: BLE001 - never block startup
        logger.debug(
            'Could not determine the metrics sampler command context',
            exc_info=True,
        )
    return True


def start() -> None:
    """Start the daemon sampler thread (idempotent).

    Cross-process safe: an exclusive lock file ensures only ONE process
    samples (e.g. multiple gunicorn workers / runserver children).
    """
    global _thread, _lock_fd
    if not sampling_enabled():
        return
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        lock_fd = _acquire_process_lock()
        if lock_fd is None:
            return  # another process is already sampling
        _lock_fd = lock_fd
        _stop.clear()
        _thread = threading.Thread(target=_run, name='system-metrics-sampler', daemon=True)
        _thread.start()


def _acquire_process_lock():
    """Hold an exclusive flock for our lifetime; None if another process has it."""
    try:
        import fcntl
    except ImportError:  # non-Unix
        return os.open(os.devnull, os.O_RDONLY)
    try:
        from .pz_server import _run_dir
        run_dir = _run_dir()
    except Exception:  # noqa: BLE001
        from django.conf import settings as _s
        run_dir = _s.BASE_DIR / 'run'
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    try:
        fd = os.open(os.fspath(run_dir / 'metrics-sampler.lock'), os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        return os.open(os.devnull, os.O_RDONLY)  # can't lock -> sample anyway
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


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
    # Wait one interval before first sample so rates have a baseline.
    interval = sample_interval()
    while not _stop.wait(interval):
        interval = sample_interval()
        try:
            record_once()
        except Exception:  # noqa: BLE001 - sampling must never kill the thread
            logger.exception('metrics sampler tick failed')


def record_once() -> None:
    """Collect one sample, store it, prune old rows. Safe to call directly."""
    from django.db import close_old_connections, transaction

    close_old_connections()
    sample = collector.collect()

    from .models import SystemMetricSample

    now = timezone.now()
    try:
        with transaction.atomic():
            SystemMetricSample.objects.create(
                timestamp=now,
                container=sample.container,
                cpu_percent=sample.cpu_percent,
                cpu_count=sample.cpu_count,
                cpu_effective=sample.cpu_effective,
                mem_percent=sample.mem_percent,
                mem_used_bytes=sample.mem_used_bytes,
                mem_total_bytes=sample.mem_total_bytes,
                mem_available_bytes=sample.mem_available_bytes,
                mem_source=sample.mem_source,
                disk_percent=sample.disk_percent,
                disk_used_bytes=sample.disk_used_bytes,
                disk_total_bytes=sample.disk_total_bytes,
                disk_free_bytes=sample.disk_free_bytes,
                disk_path=sample.disk_path,
                net_rx_bytes_per_sec=sample.net_rx_bytes_per_sec,
                net_tx_bytes_per_sec=sample.net_tx_bytes_per_sec,
                net_rx_total_bytes=sample.net_rx_total_bytes,
                net_tx_total_bytes=sample.net_tx_total_bytes,
            )
            cutoff = now - timedelta(seconds=retention_seconds())
            SystemMetricSample.objects.filter(timestamp__lt=cutoff).delete()
    except Exception:  # noqa: BLE001 - e.g. table not migrated yet
        logger.debug('metrics sample not stored', exc_info=True)
