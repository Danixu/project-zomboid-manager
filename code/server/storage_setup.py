"""Create the persistent media directories at application startup."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)


def directories() -> list[Path]:
    media_root = Path(settings.MEDIA_ROOT)
    tiles_root = Path(settings.MAP_TILES_DIR)
    return [
        media_root,
        media_root / 'avatars',
        media_root / 'map-previews',
        tiles_root,
        tiles_root / 'maps',
    ]


def ensure_directories() -> list[Path]:
    """Create media directories with predictable modes.

    Failures are logged instead of raised so a read-only or incorrectly
    mounted volume cannot stop the application from starting.
    """
    created: list[Path] = []
    for directory in directories():
        try:
            directory.mkdir(parents=True, exist_ok=True)
            os.chmod(directory, 0o755)
            created.append(directory)
        except OSError:
            logger.warning(
                'Could not create or chmod media directory %s',
                directory,
                exc_info=True,
            )
    return created
