"""App-level settings persisted in the database.

Split out of :mod:`server.pz_config` so configuration parsing and the settings
catalog can evolve independently.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.db import DatabaseError

logger = logging.getLogger(__name__)


def _log_db_read_error(message: str, exc: DatabaseError, *args) -> None:
    """Missing tables before migrate are expected; other DB errors are not."""
    text = str(exc).lower()
    level = (
        logging.DEBUG
        if any(marker in text for marker in (
            'no such table', 'does not exist', "doesn't exist", 'unknown table',
        ))
        else logging.WARNING
    )
    logger.log(level, message, *args, exc_info=True)


# --- App-level (NOT per-server-profile) persisted settings -----------------

def app_setting(key: str, default=None):
    """Read an app-level string setting from `AppSetting` (DB), not env."""
    try:
        from .models import AppSetting
        obj = AppSetting.objects.filter(key=key).first()
    except DatabaseError as exc:
        _log_db_read_error(
            'Could not read app setting %s from the database', exc, key
        )
        return default
    if obj is None:
        return default
    v = obj.value
    return v if v not in (None, '') else default


def set_app_setting(key: str, value: str) -> None:
    """Persist an app-level string setting in `AppSetting` (DB)."""
    try:
        from .models import AppSetting
        obj, _ = AppSetting.objects.get_or_create(key=key)
        obj.value = value
        obj.save(update_fields=['value', 'updated_at'])
    except DatabaseError:
        logger.exception('Could not persist app setting %s', key)


def app_int(key: str, default: int) -> int:
    """Read an app-level integer setting from `AppSetting` (DB)."""
    try:
        return int(app_setting(key, str(default)))
    except (TypeError, ValueError):
        return default


def app_flag(key: str, default: bool = False) -> bool:
    """Read an app-level boolean from `AppSetting` (DB), independent of profile."""
    try:
        from .models import AppSetting
        obj = AppSetting.objects.filter(key=key).first()
    except DatabaseError as exc:
        _log_db_read_error(
            'Could not read app flag %s from the database', exc, key
        )
        return default
    if obj is None:
        return default
    return str(obj.value or '').strip().lower() in ('1', 'true', 'yes', 'on')


def app_flag_set(key: str) -> bool:
    """True if an app-level `AppSetting` row exists for `key`."""
    try:
        from .models import AppSetting
        return AppSetting.objects.filter(key=key).exists()
    except DatabaseError as exc:
        _log_db_read_error(
            'Could not check whether app flag %s exists', exc, key
        )
        return False


def set_app_flag(key: str, value: bool) -> None:
    """Persist an app-level boolean in `AppSetting` (DB)."""
    try:
        from .models import AppSetting
        obj, _ = AppSetting.objects.get_or_create(key=key)
        obj.value = '1' if value else '0'
        obj.save(update_fields=['value', 'updated_at'])
    except DatabaseError:
        logger.exception('Could not persist app flag %s', key)


# --- App-level (NOT per-server-profile) section ----------------------------

APP_DEFAULTS: dict[str, str] = {
    'PZ_SERVER_BINARY': '/home/steam/pz-dedicated/start-server.sh',
    'PZ_SERVER_DIR': '/home/steam/pz-dedicated',
    'PZ_SERVER_ARGS': '',
    'CACHEDIR': '/home/steam/Zomboid',
    'PZ_RUN_DIR': '',
    'PZ_START_RETRIES': '5',
    'PZ_RETRY_DELAY': '5',
    'PZ_AUTOSTART': '0',
    'PZ_PROMETHEUS_ENABLED': '0',
    'PZ_PROMETHEUS_PORT': '9000',
    'PZ_PROMETHEUS_HOST': '127.0.0.1',
    'PZ_METRICS_RETENTION_HOURS': '24',
    'PZ_STATS_RETENTION_HOURS': '24',
    'APP_LOG_MAX_MB': str(settings.APP_LOG_MAX_MB),
    'APP_LOG_BACKUP_COUNT': str(settings.APP_LOG_BACKUP_COUNT),
    'STEAM_API_KEY': '',
    'DB_BACKUP_ENABLED': '1' if settings.DB_BACKUP_ENABLED else '0',
    'DB_BACKUP_INTERVAL': str(settings.DB_BACKUP_INTERVAL),
    'DB_BACKUP_KEEP': str(settings.DB_BACKUP_KEEP),
    'PZ_BACKUP_MANUAL_KEEP': str(settings.PZ_BACKUP_MANUAL_KEEP),
    'PZ_BACKUP_UPLOADED_KEEP': str(settings.PZ_BACKUP_UPLOADED_KEEP),
    'AUDIT_LOG_RETENTION_DAYS': str(settings.AUDIT_LOG_RETENTION_DAYS),
    'MAP_TILES_ENABLED': '1' if settings.MAP_TILES_ENABLED else '0',
    'MAP_TILES_TILE_SIZE': str(settings.MAP_TILES_TILE_SIZE),
    'MAP_TILES_MAX_WIDTH': str(settings.MAP_TILES_MAX_WIDTH),
    'MAP_TILES_MAX_ZOOM': str(settings.MAP_TILES_MAX_ZOOM),
}


APP_SECTIONS: list[tuple[str, list[dict]]] = [('Startup',
  [{'name': 'PZ_AUTOSTART',
    'label': 'Start Project Zomboid server at startup',
    'kind': 'bool',
    'help': 'Automatically start the Project Zomboid server when the application starts.'},
   {'name': 'PZ_START_RETRIES',
    'label': 'Start retries',
    'kind': 'text',
    'help': 'Extra attempts after the first if starting fails. Default: 5.'},
   {'name': 'PZ_RETRY_DELAY',
    'label': 'Retry delay (seconds)',
    'kind': 'text',
    'help': 'Seconds between start attempts. Default: 5.'}]),
 ('Application',
  [{'name': 'PZ_SERVER_BINARY',
    'label': 'Server binary',
    'kind': 'text',
    'help': 'Path to the PZ launcher/binary (e.g. start-server.sh or ProjectZomboid64). Empty = auto-detect.'},
   {'name': 'PZ_SERVER_DIR',
    'label': 'Server directory',
    'kind': 'text',
    'help': 'Directory where Project Zomboid is installed; used to find the launcher.'},
   {'name': 'PZ_SERVER_ARGS',
    'label': 'Server arguments',
    'kind': 'text',
    'help': 'Extra arguments passed to the PZ launcher (shell-style).'},
   {'name': 'CACHEDIR',
    'label': 'Cache directory',
    'kind': 'text',
    'help': 'PZ server data/cache directory (-cachedir). Default: ~/Zomboid.'},
   {'name': 'PZ_RUN_DIR',
    'label': 'Run directory',
    'kind': 'text',
    'help': 'Directory for the pid file and captured server log. Default: <project>/run.'}]),
 ('Steam',
  [{'name': 'STEAM_API_KEY',
    'label': 'Steam API key',
    'kind': 'password',
    'help': 'Optional. Required for VAC/game ban details. Public avatars, names and profile state are read without a key. Get one at https://steamcommunity.com/dev/apikey.'}]),
 ('Metrics',
  [{'name': 'PZ_METRICS_RETENTION_HOURS',
    'label': 'System metrics retention (hours)',
    'kind': 'text',
    'help': 'Hours of CPU, RAM, disk and network samples to keep. Default: 24.'},
   {'name': 'PZ_STATS_RETENTION_HOURS',
    'label': 'PZ stats retention (hours)',
    'kind': 'text',
    'help': 'Hours of Project Zomboid player, zombie, FPS and network samples to keep. Default: 24.'},
   {'name': 'PZ_PROMETHEUS_ENABLED',
    'label': 'Enable Prometheus/JVM metrics',
    'kind': 'bool',
    'help': 'Expose PZ JVM/game metrics on the local Prometheus endpoint. Requires restarting Project Zomboid.'},
   {'name': 'PZ_PROMETHEUS_PORT',
    'label': 'Prometheus port',
    'kind': 'text',
    'help': 'Local port used by PZ for /metrics. Default: 9000.'},
   {'name': 'PZ_PROMETHEUS_HOST',
    'label': 'Prometheus bind host',
    'kind': 'text',
    'help': 'Host PZ binds the Prometheus endpoint to. Default: 127.0.0.1 (local only).'}]),
 ('Backups',
  [{'name': 'DB_BACKUP_ENABLED',
    'label': 'Enable automatic manager database backups',
    'kind': 'bool',
    'help': 'Create scheduled backups of the manager database (users, groups, profiles and settings) with the native tool for SQLite, PostgreSQL or MariaDB/MySQL.'},
   {'name': 'DB_BACKUP_INTERVAL',
    'label': 'Database backup interval (seconds)',
    'kind': 'text',
    'help': 'Seconds between automatic database backups. Default: 86400 (daily). Changing it takes effect without restarting the app.'},
   {'name': 'DB_BACKUP_KEEP',
    'label': 'Database backups to keep',
    'kind': 'text',
    'help': 'Number of manager database backups to keep. Older ones are deleted after a new backup is created. Minimum: 1.'},
   {'name': 'PZ_BACKUP_MANUAL_KEEP',
    'label': 'Manual PZ backups to keep',
    'kind': 'text',
    'help': 'Number of manual Project Zomboid ZIP backups created from this page to keep. Pre-restore snapshots share this limit. 0 keeps all of them.'},
   {'name': 'PZ_BACKUP_UPLOADED_KEEP',
    'label': 'Uploaded PZ backups to keep',
    'kind': 'text',
    'help': 'Number of uploaded Project Zomboid ZIP backups to keep. 0 keeps all of them.'}]),
 ('Map',
  [{'name': 'MAP_TILES_ENABLED',
    'label': 'Enable generated map tiles',
    'kind': 'bool',
    'help': 'Generate the persistent WebP tile pyramid used by the live map. Requires restarting the app to start or stop generation.'},
   {'name': 'MAP_TILES_TILE_SIZE',
    'label': 'Map tile size',
    'kind': 'text',
    'help': 'Tile size in pixels: 256 or 512. Changing it regenerates the pyramid on the next app start.'},
   {'name': 'MAP_TILES_MAX_WIDTH',
    'label': 'Maximum map tile width',
    'kind': 'text',
    'help': 'Maximum generated pyramid width in pixels. Higher values add detail and levels but take more CPU/disk. Default: 10240. Requires app restart to regenerate.'},
   {'name': 'MAP_TILES_MAX_ZOOM',
    'label': 'Maximum map zoom',
    'kind': 'text',
    'help': 'Maximum client zoom multiplier. Default: 12. Higher values may look blurry beyond the generated tile resolution.'}]),
 ('Logs',
  [{'name': 'APP_LOG_MAX_MB',
    'label': 'Application log size (MB)',
    'kind': 'text',
    'help': 'Maximum size of manager.log before it rotates. Default: 5.'},
   {'name': 'APP_LOG_BACKUP_COUNT',
    'label': 'Application log files to keep',
    'kind': 'text',
    'help': 'Number of rotated manager.log files to keep. Default: 5.'}]),
 ('Audit',
  [{'name': 'AUDIT_LOG_RETENTION_DAYS',
    'label': 'Audit log retention (days)',
    'kind': 'text',
    'help': 'Number of days to keep audit entries. Older entries are deleted automatically. Minimum: 1.'}])]


def app_keys() -> set[str]:
    """Names of app-level (not per-profile) options in APP_SECTIONS."""
    return {f['name'] for _sec, fields in APP_SECTIONS for f in fields}


def app_cfg() -> dict[str, str]:
    """Current app-level values for APP_SECTIONS (from DB)."""
    out: dict[str, str] = {}
    for _sec, fields in APP_SECTIONS:
        for f in fields:
            name = f['name']
            if f['kind'] == 'bool':
                out[name] = '1' if app_flag(name, default=APP_DEFAULTS.get(name, '0') == '1') else '0'
            else:
                out[name] = app_setting(name, APP_DEFAULTS.get(name, '')) or APP_DEFAULTS.get(name, '')
    return out
