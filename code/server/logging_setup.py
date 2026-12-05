"""Apply the DB-backed application log rotation settings.

``settings.LOGGING`` provides env-based defaults. This module rebuilds the
same configuration with the values stored in ``AppSetting`` so the size and
number of rotated files can be changed from Application settings → Logs.
It is called from ``AppConfig.ready`` and after saving application settings.
"""

from __future__ import annotations

import logging
import logging.config
from pathlib import Path

from django.conf import settings

from . import pz_config


def _positive_int(key: str, default: int) -> int:
    raw = pz_config.app_setting(key, '')
    if raw in (None, ''):
        return default
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return default


def build_config() -> dict:
    log_dir = Path(getattr(settings, 'APP_LOG_DIR', settings.BASE_DIR / 'data' / 'logs'))
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = str(log_dir / 'manager.log')
    except OSError:
        log_file = None

    max_mb = _positive_int(
        'APP_LOG_MAX_MB', int(getattr(settings, 'APP_LOG_MAX_MB', 5))
    )
    backups = _positive_int(
        'APP_LOG_BACKUP_COUNT',
        int(getattr(settings, 'APP_LOG_BACKUP_COUNT', 5)),
    )
    level = str(
        getattr(settings, 'APP_LOG_LEVEL', 'INFO')
    ).upper()

    handlers = ['console']
    handler_config = {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'standard',
        },
    }
    if log_file:
        handlers.append('app_file')
        handler_config['app_file'] = {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': log_file,
            'maxBytes': max_mb * 1024 * 1024,
            'backupCount': backups,
            'encoding': 'utf-8',
            'formatter': 'standard',
        }

    return {
        'version': 1,
        'disable_existing_loggers': False,
        'formatters': {
            'standard': {
                'format': '{asctime} {levelname} {name}: {message}',
                'style': '{',
            },
        },
        'handlers': handler_config,
        'root': {'handlers': handlers, 'level': level},
    }


def configure() -> None:
    """Re-apply logging with the latest DB values. Never raises."""
    try:
        logging.config.dictConfig(build_config())
    except Exception:  # noqa: BLE001 - logging must never break the app
        logging.getLogger(__name__).exception('Could not configure application logging')
