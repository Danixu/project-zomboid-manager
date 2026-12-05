"""Background sampler for Project Zomboid's native RCON statistics.

The system-metrics sampler stores container CPU/RAM/disk; this one stores
game-world numbers from PZ itself (players, zombies, loaded cells, FPS, heap,
network, daily counters) so the PZ Status page can render history.

Only runs while PZ is alive. If RCON is disabled/offline the tick is skipped;
it never starts the server and never writes PZ's database.

Settings (environment variable wins, then Django setting, then default):
- ``PZ_STATS_ENABLED``: 0/false/no/off disables sampling.
- ``PZ_STATS_SAMPLE_INTERVAL``: seconds between samples (default 10).
- ``PZ_STATS_RETENTION``: seconds of history to keep (default 86400 = 24h).
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from . import pz_config, pz_server, pz_stats

logger = logging.getLogger(__name__)

DEFAULT_SAMPLE_INTERVAL = 10.0
DEFAULT_RETENTION = 86400.0
_FALSY = {'0', 'false', 'no', 'off'}

_thread: threading.Thread | None = None
_stop = threading.Event()
_lock = threading.Lock()
_lock_fd = None


def _setting(name: str, default):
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
    return _float_setting('PZ_STATS_SAMPLE_INTERVAL', DEFAULT_SAMPLE_INTERVAL, 5.0)


def retention_seconds() -> float:
    raw_hours = pz_config.app_setting('PZ_STATS_RETENTION_HOURS', '')
    if raw_hours not in (None, ''):
        try:
            return max(3600.0, float(raw_hours) * 3600.0)
        except (TypeError, ValueError):
            pass
    return _float_setting('PZ_STATS_RETENTION', DEFAULT_RETENTION, 60.0)


def sampling_enabled() -> bool:
    if str(_setting('PZ_STATS_ENABLED', '1')).strip().lower() in _FALSY:
        return False
    argv = sys.argv or []
    if 'test' in argv or 'testserver' in argv:
        return False
    try:
        if pz_server.NON_SERVER_COMMANDS.intersection(argv[1:]):
            return False
        if pz_server._is_dev_reloader_parent():
            return False
    except Exception:  # noqa: BLE001 - never block startup
        logger.debug(
            'Could not determine the PZ stats sampler command context',
            exc_info=True,
        )
    return True


def _acquire_process_lock():
    try:
        import fcntl
    except ImportError:  # non-Unix
        return os.open(os.devnull, os.O_RDONLY)
    try:
        run_dir = pz_server._run_dir()
    except Exception:  # noqa: BLE001
        from django.conf import settings as _s
        run_dir = _s.BASE_DIR / 'run'
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    try:
        fd = os.open(
            os.fspath(run_dir / 'pz-stats-sampler.lock'),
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
    global _thread, _lock_fd
    if not sampling_enabled():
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
            target=_run, name='pz-stats-sampler', daemon=True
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
    interval = sample_interval()
    while not _stop.is_set():
        try:
            record_once()
        except Exception:  # noqa: BLE001 - sampling must never kill the thread
            logger.exception('PZ stats sampler tick failed')
        if _stop.wait(interval):
            break
        interval = sample_interval()


def record_once() -> bool:
    """Poll PZ and store one PzMetricSample. Returns True when stored."""
    from django.db import close_old_connections, transaction

    from .models import PzMetricSample

    if not pz_server.is_running():
        return False

    close_old_connections()
    try:
        stats = pz_stats.collect(timeout=2.0, include_worldgen=True)
    except pz_stats.PzStatsError as exc:
        logger.debug('PZ stats not collected: %s', exc)
        return False

    pz_stats.cache_stats(stats)
    summary = stats.summary()
    now = timezone.now()
    try:
        with transaction.atomic():
            PzMetricSample.objects.create(
                timestamp=now,
                servername=stats.servername or '',
                players=summary['players'],
                zombies_total=summary['zombies_total'],
                zombies_simulated=summary['zombies_simulated'],
                zombies_loaded=summary['zombies_loaded'],
                loaded_cells=summary['loaded_cells'],
                animals_instances=summary['animals_instances'],
                fps=summary['fps'],
                memory_used_mb=summary['memory_used_mb'],
                memory_max_mb=summary['memory_max_mb'],
                update_period_ms=summary['update_period_ms'],
                net_tx_bps=summary['net_tx_bps'],
                net_rx_bps=summary['net_rx_bps'],
                packet_loss=summary['packet_loss'],
                kills_today=summary['kills_today'],
                player_deaths_today=summary['player_deaths_today'],
                zombified_today=summary['zombified_today'],
                burned_corpses_today=summary['burned_corpses_today'],
            )
            cutoff = now - timedelta(seconds=retention_seconds())
            PzMetricSample.objects.filter(timestamp__lt=cutoff).delete()
    except Exception:  # noqa: BLE001 - e.g. table not migrated yet
        logger.debug('PZ metrics sample not stored', exc_info=True)
        return False
    return True
