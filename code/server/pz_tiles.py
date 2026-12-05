"""Persistent WebP tile pyramids for every configured map.

Each map gets its own versioned directory under ``MAP_TILES_DIR/maps/<key>``.
A version key is derived from map name, image/XML paths, mtime_ns, sizes and
tile configuration; no content hash is computed. Generation happens in one
daemon thread with low priority and writes to a temporary directory before
atomically publishing ``current.json``. Unused maps and old versions are
pruned.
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
_STATES: dict[str, dict] = {}


def tiles_root() -> Path:
    return Path(getattr(settings, 'MAP_TILES_DIR', settings.MEDIA_ROOT / 'map-tiles'))


def map_key(name: str) -> str:
    return hashlib.sha1((name or '').encode('utf-8')).hexdigest()[:12]


def map_root(name: str) -> Path:
    return tiles_root() / 'maps' / map_key(name)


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


def configured_maps() -> list[str]:
    """Every first map referenced by a configured server profile."""
    from . import pz_map

    names: list[str] = []
    try:
        names.append(pz_map.map_name())
    except Exception:  # noqa: BLE001
        pass
    try:
        for profile in pz_config.list_server_inis():
            ini = pz_config.read_server_ini(profile)
            maps = [part.strip() for part in (ini.get('Map') or '').split(';') if part.strip()]
            if maps and maps[0] not in names:
                names.append(maps[0])
    except Exception:  # noqa: BLE001 - discovery is best-effort
        logger.debug('Could not enumerate configured maps', exc_info=True)
    return [name for name in names if pz_map.map_image_path(name) is not None]


def _new_state(name: str) -> dict:
    return {
        'map': name,
        'key': map_key(name),
        'status': 'pending',
        'version': '',
        'error': '',
        'started_at': None,
        'finished_at': None,
    }


def _state(name: str) -> dict:
    key = map_key(name)
    state = _STATES.get(key)
    if state is None:
        state = _new_state(name)
        _STATES[key] = state
    return state


def _set_state(name: str, **values) -> None:
    with _LOCK:
        _state(name).update(values)


def status(name: str | None = None) -> dict:
    from . import pz_map

    target = name or pz_map.map_name()
    with _LOCK:
        return dict(_state(target))


def current_version(name: str | None = None) -> str:
    from . import pz_map

    target = name or pz_map.map_name()
    try:
        data = json.loads((map_root(target) / 'current.json').read_text(encoding='utf-8'))
        return str(data.get('version') or '')
    except (OSError, ValueError):
        return ''


def manifest(
    name: str | None = None,
    version: str | None = None,
) -> dict | None:
    from . import pz_map

    target = name or pz_map.map_name()
    version = version or current_version(target)
    if not version:
        return None
    try:
        return json.loads(
            (map_root(target) / version / 'manifest.json').read_text(encoding='utf-8')
        )
    except (OSError, ValueError):
        return None


def tile_path(
    key: str,
    version: str,
    z: int,
    x: int,
    y: int,
) -> Path | None:
    if not version or version.startswith('.') or '/' in version or '\\' in version:
        return None
    if not key or any(char not in '0123456789abcdef' for char in key):
        return None
    root = tiles_root() / 'maps' / key
    path = root / version / str(z) / str(x) / f'{y}.webp'
    try:
        path.resolve().relative_to((root / version).resolve())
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

    root = map_root(name)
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
            logger.info('Map tiles [%s]: generated level %s/%s', name, z, max_level)

        manifest_data = {
            'version': version,
            'map_name': name,
            'key': map_key(name),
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
        _prune_versions(root, version)
        _set_state(
            name,
            status='ready',
            version=version,
            error='',
            finished_at=time.time(),
        )
        logger.info('Map tiles ready [%s]: %s', name, version)
    except Exception as exc:  # noqa: BLE001 - background generation must not crash
        logger.exception('Map tile generation failed [%s]', name)
        shutil.rmtree(temp, ignore_errors=True)
        _set_state(
            name,
            status='error',
            error=str(exc),
            finished_at=time.time(),
        )


def _prune_versions(root: Path, keep: str) -> None:
    try:
        for path in root.iterdir():
            if path.name == keep or path.name.startswith('.'):
                continue
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _prune_maps(keep_keys: set[str]) -> None:
    directory = tiles_root() / 'maps'
    try:
        for path in directory.iterdir():
            if path.name not in keep_keys and path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def generate_one(name: str, force: bool = False) -> dict:
    """Generate one map synchronously and return its state."""
    from . import pz_map

    source = pz_map.map_image_path(name)
    if source is None:
        _set_state(name, status='error', error='map-not-found')
        return status(name)
    xml = source.parent / 'worldmap.xml'
    version = _version_key(name, source, xml)
    if not force and manifest(name, version) is not None:
        _set_state(name, status='ready', version=version, error='')
        return status(name)
    _set_state(
        name,
        status='generating',
        version=version,
        error='',
        started_at=time.time(),
    )
    _generate(name, source, xml, version)
    return status(name)


def generate_sync(names: list[str] | None = None, force: bool = False) -> list[dict]:
    """Generate the requested maps synchronously (used by the CLI command)."""
    names = names or configured_maps()
    results = []
    for name in names:
        results.append(generate_one(name, force=force))
    keep_names = set(configured_maps()) | set(names)
    _prune_maps({map_key(name) for name in keep_names})
    return results


def _run(names: list[str]) -> None:
    # Do not compete with PZ while it is starting or stopping.
    while pz_server.is_starting() or pz_server.is_stopping():
        time.sleep(5)
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass
    for name in names:
        try:
            generate_one(name)
        except Exception:  # noqa: BLE001
            logger.exception('Map tile generation failed [%s]', name)
    _prune_maps({map_key(name) for name in names})


def ensure_async() -> None:
    """Start generation if enabled, needed and not already running."""
    global _THREAD
    if not enabled():
        with _LOCK:
            _state(pz_map_name())['status'] = 'disabled'
        return
    argv = sys.argv or []
    if 'test' in argv or 'testserver' in argv:
        return
    if pz_server.NON_SERVER_COMMANDS.intersection(argv[1:]):
        return
    if pz_server._is_dev_reloader_parent():
        return
    names = configured_maps()
    if not names:
        _set_state(pz_map_name(), status='error', error='map-not-found')
        return
    for name in names:
        source = pz_map_source(name)
        if source is None:
            _set_state(name, status='error', error='map-not-found')
            continue
        xml = source.parent / 'worldmap.xml'
        version = _version_key(name, source, xml)
        if manifest(name, version) is not None:
            _set_state(name, status='ready', version=version, error='')
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return
        _THREAD = threading.Thread(target=_run, args=(names,), name='map-tiles', daemon=True)
        _THREAD.start()


def pz_map_name() -> str:
    from . import pz_map

    return pz_map.map_name()


def pz_map_source(name: str) -> Path | None:
    from . import pz_map

    return pz_map.map_image_path(name)


def stop() -> None:
    """No-op: generation is a one-shot daemon thread."""
