"""Persistent WebP tile pyramid for the live map.

The map is generated once per map version into ``MAP_TILES_DIR``. A version
key is derived from the map name, image/XML paths, mtime_ns, sizes and tile
configuration; no content hash is computed. Generation happens in a daemon
thread with low priority and writes to a temporary directory before atomically
publishing ``current.json``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import shutil
import sys
import threading
import time
from pathlib import Path

from django.conf import settings

from . import pz_config, pz_server

logger = logging.getLogger(__name__)

DEFAULT_TILE_SIZE = 256
DEFAULT_MAX_WIDTH = 10240
DEFAULT_MAX_ZOOM = 12
_FALSY = {'0', 'false', 'no', 'off'}
_LOCK = threading.Lock()
_THREAD: threading.Thread | None = None
_STATE = {
    'status': 'pending',
    'version': '',
    'error': '',
    'started_at': None,
    'finished_at': None,
}


def tiles_root() -> Path:
    return Path(getattr(settings, 'MAP_TILES_DIR', settings.MEDIA_ROOT / 'map-tiles'))


def _setting(name: str, default):
    raw = os.environ.get(name)
    if raw is not None and raw != '':
        return raw
    return getattr(settings, name, default)


def _app_text(key: str, default) -> str:
    try:
        return pz_config.app_setting(key, str(default))
    except Exception:  # noqa: BLE001 - settings may not be migrated yet
        return str(default)


def tile_size() -> int:
    try:
        value = int(_app_text(
            'MAP_TILES_TILE_SIZE',
            _setting('MAP_TILES_TILE_SIZE', DEFAULT_TILE_SIZE),
        ))
    except (TypeError, ValueError):
        value = DEFAULT_TILE_SIZE
    return value if value in (256, 512) else DEFAULT_TILE_SIZE


def max_width() -> int:
    try:
        return max(512, int(_app_text(
            'MAP_TILES_MAX_WIDTH',
            _setting('MAP_TILES_MAX_WIDTH', DEFAULT_MAX_WIDTH),
        )))
    except (TypeError, ValueError):
        return DEFAULT_MAX_WIDTH


def max_zoom() -> int:
    try:
        return max(1, min(50, int(_app_text(
            'MAP_TILES_MAX_ZOOM',
            _setting('MAP_TILES_MAX_ZOOM', DEFAULT_MAX_ZOOM),
        ))))
    except (TypeError, ValueError):
        return DEFAULT_MAX_ZOOM


def enabled() -> bool:
    default = str(_setting('MAP_TILES_ENABLED', '1')).strip().lower() not in _FALSY
    return pz_config.app_flag('MAP_TILES_ENABLED', default=default)


def status() -> dict:
    with _LOCK:
        return dict(_STATE)


def _set_state(**values) -> None:
    with _LOCK:
        _STATE.update(values)


def current_version() -> str:
    try:
        data = json.loads((tiles_root() / 'current.json').read_text(encoding='utf-8'))
        return str(data.get('version') or '')
    except (OSError, ValueError):
        return ''


def manifest(version: str | None = None) -> dict | None:
    version = version or current_version()
    if not version:
        return None
    try:
        return json.loads(
            (tiles_root() / version / 'manifest.json').read_text(encoding='utf-8')
        )
    except (OSError, ValueError):
        return None


def tile_path(version: str, z: int, x: int, y: int) -> Path | None:
    if not version or version.startswith('.') or '/' in version or '\\' in version:
        return None
    path = tiles_root() / version / str(z) / str(x) / f'{y}.webp'
    try:
        path.resolve().relative_to((tiles_root() / version).resolve())
    except (OSError, ValueError):
        return None
    return path if path.is_file() else None


def _version_key(name: str, source: Path, xml: Path | None) -> str:
    parts = [name, str(source), str(source.stat().st_mtime_ns), str(source.stat().st_size)]
    if xml is not None and xml.is_file():
        stat = xml.stat()
        parts.extend([str(xml), str(stat.st_mtime_ns), str(stat.st_size)])
    parts.extend([str(tile_size()), str(max_width())])
    return hashlib.sha1('|'.join(parts).encode('utf-8')).hexdigest()[:20]


def _generate(name: str, source: Path, xml: Path | None, version: str) -> None:
    from PIL import Image

    root = tiles_root()
    root.mkdir(parents=True, exist_ok=True)
    temp = root / f'.tmp-{version}'
    if temp.exists():
        shutil.rmtree(temp, ignore_errors=True)
    temp.mkdir(parents=True)

    try:
        with Image.open(source) as original:
            target_width = min(int(original.width), max_width())
            target_height = round(original.height * target_width / original.width)
            image = original.convert('RGBA')
        if image.width != target_width:
            image = image.resize((target_width, target_height), Image.Resampling.LANCZOS)
        background = Image.new('RGB', image.size, (12, 16, 14))
        if image.mode == 'RGBA':
            background.paste(image, mask=image.getchannel('A'))
        else:
            background = image.convert('RGB')

        size = tile_size()
        base_cols = max(1, math.ceil(target_width / size))
        base_rows = max(1, math.ceil(target_height / size))
        max_level = max(0, max(base_cols, base_rows).bit_length() - 1)
        levels = []
        for z in range(max_level + 1):
            factor = 2 ** (max_level - z)
            cols = max(1, math.ceil(base_cols / factor))
            rows = max(1, math.ceil(base_rows / factor))
            level_image = background.resize(
                (cols * size, rows * size), Image.Resampling.LANCZOS
            )
            level_dir = temp / str(z)
            for x in range(cols):
                column_dir = level_dir / str(x)
                column_dir.mkdir(parents=True, exist_ok=True)
                for y in range(rows):
                    tile = level_image.crop((
                        x * size, y * size, (x + 1) * size, (y + 1) * size,
                    ))
                    tile.save(column_dir / f'{y}.webp', 'WEBP', quality=80, method=4)
            levels.append({
                'z': z,
                'cols': cols,
                'rows': rows,
                'width': cols * size,
                'height': rows * size,
            })
            logger.info('Map tiles: generated level %s/%s', z, max_level)

        manifest_data = {
            'version': version,
            'map_name': name,
            'tile_size': size,
            'max_level': max_level,
            'width': target_width,
            'height': target_height,
            'levels': levels,
        }
        (temp / 'manifest.json').write_text(
            json.dumps(manifest_data, indent=2), encoding='utf-8'
        )
        destination = root / version
        if destination.exists():
            shutil.rmtree(destination, ignore_errors=True)
        os.replace(temp, destination)

        pointer = root / 'current.json'
        pointer_temp = root / f'.current-{version}.tmp'
        pointer_temp.write_text(
            json.dumps({'version': version}), encoding='utf-8'
        )
        os.replace(pointer_temp, pointer)
        _prune(root, version)
        _set_state(
            status='ready',
            version=version,
            error='',
            finished_at=time.time(),
        )
        logger.info('Map tiles ready: %s', version)
    except Exception as exc:  # noqa: BLE001 - background generation must not crash
        logger.exception('Map tile generation failed')
        shutil.rmtree(temp, ignore_errors=True)
        _set_state(
            status='error',
            error=str(exc),
            finished_at=time.time(),
        )


def _prune(root: Path, keep: str) -> None:
    try:
        for path in root.iterdir():
            if path.name == keep or path.name.startswith('.'):
                continue
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _run() -> None:
    # Do not compete with PZ while it is starting or stopping.
    while pz_server.is_starting() or pz_server.is_stopping():
        time.sleep(5)
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass
    name = pz_map_name()
    if not name:
        _set_state(status='error', error='map-not-found', finished_at=time.time())
        return
    source = pz_map_source(name)
    if source is None:
        _set_state(status='error', error='map-not-found', finished_at=time.time())
        return
    xml = None
    try:
        xml = source.parent / 'worldmap.xml'
    except Exception:  # noqa: BLE001
        xml = None
    version = _version_key(name, source, xml)
    _set_state(status='generating', version=version, error='', started_at=time.time())
    _generate(name, source, xml, version)


def pz_map_name() -> str:
    from . import pz_map

    return pz_map.map_name()


def pz_map_source(name: str) -> Path | None:
    from . import pz_map

    return pz_map.map_image_path(name)


def ensure_async() -> None:
    """Start generation if enabled, needed and not already running."""
    global _THREAD
    if not enabled():
        _set_state(status='disabled')
        return
    argv = sys.argv or []
    if 'test' in argv or 'testserver' in argv:
        return
    if pz_server.NON_SERVER_COMMANDS.intersection(argv[1:]):
        return
    if pz_server._is_dev_reloader_parent():
        return
    name = pz_map_name()
    source = pz_map_source(name) if name else None
    if not name or source is None:
        _set_state(status='error', error='map-not-found')
        return
    xml = source.parent / 'worldmap.xml'
    version = _version_key(name, source, xml)
    if manifest(version) and (tiles_root() / version / 'manifest.json').is_file():
        _set_state(status='ready', version=version, error='')
        return
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return
        _THREAD = threading.Thread(target=_run, name='map-tiles', daemon=True)
        _THREAD.start()


def stop() -> None:
    """No-op: generation is a one-shot daemon thread."""
