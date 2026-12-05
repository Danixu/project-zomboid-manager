"""Live world map data: players, vehicles, bounds and a cached map preview.

PZ writes live character/vehicle positions to two SQLite databases inside the
world:

    Saves/Multiplayer/<SERVERNAME>/players.db
    Saves/Multiplayer/<SERVERNAME>/vehicles.db

Those coordinates are expressed in world units (Build 42 cells are 256x256).
The base map ships ``worldmap.png`` (very large), so this module generates a
browser-friendly WebP preview once and caches it by file mtime.

Everything is read-only and best-effort: a missing DB, missing map or a locked
file must never break the page.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
from pathlib import Path

from django.conf import settings
from PIL import Image

from . import pz_config, pz_server, pz_stats, pz_users

logger = logging.getLogger(__name__)

CELL_SIZE = 300.0  # worldmap.xml/image cell grid (PZ CellGrid300)
PREVIEW_MAX_WIDTH = 2200
PREVIEW_WIDTHS = (768, 1600, 2200)
DEFAULT_PREVIEW_WIDTH = 768
MAX_VEHICLES = 3000
DEFAULT_MAP = 'Muldraugh, KY'

_BOUNDS_CACHE: dict[tuple[str, float], dict] = {}


def server_name(servername: str | None = None) -> str:
    return (
        servername
        or pz_server.active_server_name()
        or pz_users.selected_server_name()
        or pz_users.DEFAULT_SERVERNAME
    )


def world_dir(servername: str | None = None) -> Path:
    return (
        pz_config._cache_dir()
        / 'Saves'
        / 'Multiplayer'
        / server_name(servername)
    )


def _read_db(path: Path, query: str, params: tuple = ()) -> list[sqlite3.Row]:
    if not path.is_file():
        return []
    try:
        conn = sqlite3.connect(
            f'file:{path}?mode=ro&immutable=1', uri=True, timeout=2.0
        )
        conn.row_factory = sqlite3.Row
        try:
            return list(conn.execute(query, params).fetchall())
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def _text(value) -> str:
    """SQLite columns declared TEXT may still contain ints (e.g. steamid)."""
    return '' if value is None else str(value).strip()


def _online_player_names(servername: str | None = None) -> set[str] | None:
    """Names reported by RCON ``players``; None when it cannot be determined."""
    if not pz_server.is_running():
        return set()
    cached = pz_stats.cached_online_players(servername)
    if cached is not None:
        return {name.casefold() for name in cached}
    try:
        status = pz_users.rcon_status(servername)
        if not status.get('ready') or status.get('transport') != 'rcon':
            return None
        from . import rcon, rcon_config

        cfg = rcon_config.resolve_rcon_config(servername=servername)
        output = rcon.rcon_execute(
            cfg.host, cfg.port, cfg.password, 'players',
            timeout=min(float(cfg.timeout or 2.0), 2.0),
        )
    except Exception:  # noqa: BLE001 - map must stay best-effort
        logger.debug('Could not read online players for the map', exc_info=True)
        return None
    names: set[str] = set()
    for line in (output or '').splitlines():
        line = line.strip()
        if line.startswith('-'):
            name = line[1:].strip()
            if name:
                names.add(name.casefold())
    return names


def players(
    servername: str | None = None,
    *,
    with_online: bool = False,
) -> list[dict]:
    path = world_dir(servername) / 'players.db'
    rows = _read_db(
        path,
        'SELECT id, username, name, steamid, x, y, z, isDead, playerIndex '
        'FROM networkPlayers ORDER BY id',
    )
    online_names = _online_player_names(servername or server_name(servername)) if with_online else None
    out = []
    for row in rows:
        username = _text(row['username']) or _text(row['name'])
        name = _text(row['name'])
        if online_names is None:
            online = None
        else:
            online = (username or name).casefold() in online_names
        out.append({
            'id': row['id'],
            'username': username,
            'name': name,
            'steamid': _text(row['steamid']),
            'x': float(row['x']) if row['x'] is not None else None,
            'y': float(row['y']) if row['y'] is not None else None,
            'z': float(row['z']) if row['z'] is not None else 0.0,
            'is_dead': bool(row['isDead']),
            'player_index': row['playerIndex'],
            'online': online,
        })
    return [p for p in out if p['x'] is not None and p['y'] is not None]


def vehicles(servername: str | None = None) -> tuple[list[dict], int]:
    path = world_dir(servername) / 'vehicles.db'
    total = 0
    try:
        conn = sqlite3.connect(
            f'file:{path}?mode=ro&immutable=1', uri=True, timeout=2.0
        )
        conn.row_factory = sqlite3.Row
        try:
            total = int(conn.execute('SELECT COUNT(*) FROM vehicles').fetchone()[0])
            rows = list(conn.execute(
                'SELECT id, x, y, inMeta FROM vehicles ORDER BY id LIMIT ?',
                (MAX_VEHICLES,),
            ).fetchall())
        finally:
            conn.close()
    except (OSError, sqlite3.Error):
        return [], 0
    out = []
    for row in rows:
        if row['x'] is None or row['y'] is None:
            continue
        out.append({
            'id': row['id'],
            'x': float(row['x']),
            'y': float(row['y']),
            'in_meta': bool(row['inMeta']),
        })
    return out, total


def map_name(servername: str | None = None) -> str:
    try:
        servername = servername or pz_server.active_server_name()
        ini = pz_config.read_server_ini(servername)
        maps = [part.strip() for part in (ini.get('Map') or '').split(';') if part.strip()]
        if maps:
            return maps[0]
    except Exception:  # noqa: BLE001 - map name must never break the page
        logger.debug(
            'Could not resolve the map name for %s', servername, exc_info=True
        )
    return DEFAULT_MAP


def map_dir(name: str | None = None) -> Path | None:
    install = pz_config.server_install_dir()
    if install is None:
        return None
    path = install / 'media' / 'maps' / (name or map_name())
    return path if path.is_dir() else None


def map_image_path(name: str | None = None) -> Path | None:
    directory = map_dir(name)
    if directory is None:
        return None
    for filename in ('worldmap.png', 'thumb.png'):
        path = directory / filename
        if path.is_file():
            return path
    return None


def map_bounds(name: str | None = None) -> dict:
    """Cell bounds from ``worldmap.xml`` (fallback to the Muldraugh grid)."""
    directory = map_dir(name)
    if directory is None:
        return {'min_x': 0, 'min_y': 0, 'max_x': 65, 'max_y': 52}
    xml = directory / 'worldmap.xml'
    try:
        stat = xml.stat()
    except OSError:
        return {'min_x': 0, 'min_y': 0, 'max_x': 65, 'max_y': 52}
    key = (str(xml), stat.st_mtime)
    if key in _BOUNDS_CACHE:
        return dict(_BOUNDS_CACHE[key])
    try:
        text = xml.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return {'min_x': 0, 'min_y': 0, 'max_x': 65, 'max_y': 52}
    cells = re.findall(r'<cell\s+x="(-?\d+)"\s+y="(-?\d+)"', text)
    if not cells:
        return {'min_x': 0, 'min_y': 0, 'max_x': 65, 'max_y': 52}
    xs = [int(x) for x, _y in cells]
    ys = [int(y) for _x, y in cells]
    bounds = {
        'min_x': min(xs), 'max_x': max(xs),
        'min_y': min(ys), 'max_y': max(ys),
    }
    _BOUNDS_CACHE[key] = dict(bounds)
    return bounds


def image_size(path: Path | None) -> tuple[int, int] | None:
    if path is None:
        return None
    try:
        with Image.open(path) as image:
            return image.size
    except Exception:  # noqa: BLE001 - broken/unsupported image
        logger.debug('Could not read image size for %s', path, exc_info=True)
        return None


def preview_width(value) -> int:
    """Return one of the allowed preview widths."""
    try:
        width = int(value)
    except (TypeError, ValueError):
        return DEFAULT_PREVIEW_WIDTH
    return width if width in PREVIEW_WIDTHS else DEFAULT_PREVIEW_WIDTH


def _prune_previews(cache_dir: Path, key: str, mtime: int) -> None:
    """Drop preview variants from older map versions."""
    keep_prefix = f'{key}-{mtime}-'
    try:
        for path in cache_dir.glob(f'{key}-*.webp'):
            if not path.name.startswith(keep_prefix):
                try:
                    path.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def preview_path(
    name: str | None = None,
    max_width: int = DEFAULT_PREVIEW_WIDTH,
) -> Path | None:
    source = map_image_path(name)
    if source is None:
        return None
    try:
        mtime = int(source.stat().st_mtime)
    except OSError:
        return None
    max_width = preview_width(max_width)
    cache_dir = Path(settings.MEDIA_ROOT) / 'map-previews'
    key = hashlib.sha1(str(source).encode('utf-8')).hexdigest()[:10]
    destination = cache_dir / f'{key}-{mtime}-{max_width}.webp'
    _prune_previews(cache_dir, key, mtime)
    if destination.is_file():
        return destination

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        with Image.open(source) as image:
            image.thumbnail((max_width, max_width), Image.Resampling.LANCZOS)
            if image.mode in ('RGBA', 'LA') or 'transparency' in image.info:
                rgba = image.convert('RGBA')
                background = Image.new('RGB', rgba.size, (12, 16, 14))
                background.paste(rgba, mask=rgba.getchannel('A'))
                image = background
            else:
                image = image.convert('RGB')
            image.save(
                destination, 'WEBP',
                quality=82, method=6,  # method 6 = best compression (slower)
            )
    except Exception:  # noqa: BLE001 - preview generation is optional
        logger.warning('Could not generate the map preview', exc_info=True)
        return None
    return destination


def _percent(x: float, y: float, bounds: dict) -> dict:
    width = max(1, bounds['max_x'] - bounds['min_x'] + 1)
    height = max(1, bounds['max_y'] - bounds['min_y'] + 1)
    cell_x = float(x) / CELL_SIZE
    cell_y = float(y) / CELL_SIZE
    px = (cell_x - bounds['min_x']) / width
    py = (cell_y - bounds['min_y']) / height
    return {
        'left': round(max(0.0, min(1.0, px)) * 100, 3),
        'top': round(max(0.0, min(1.0, py)) * 100, 3),
        'inside': 0.0 <= px <= 1.0 and 0.0 <= py <= 1.0,
        'cell_x': round(cell_x, 1),
        'cell_y': round(cell_y, 1),
    }


def snapshot(servername: str | None = None) -> dict:
    name = map_name(servername)
    bounds = map_bounds(name)
    source = map_image_path(name)
    size = image_size(source)
    player_rows = players(servername, with_online=True)
    vehicle_rows, vehicle_total = vehicles(servername)
    online_known = all(p['online'] is not None for p in player_rows)
    player_count = (
        sum(1 for p in player_rows if p['online'])
        if online_known and player_rows else len(player_rows)
    )
    for row in player_rows:
        row['position'] = _percent(row['x'], row['y'], bounds)
    for row in vehicle_rows:
        row['position'] = _percent(row['x'], row['y'], bounds)
    return {
        'map_name': name,
        'map_available': source is not None,
        'image_size': list(size) if size else None,
        'bounds': bounds,
        'players': player_rows,
        'player_count': player_count,
        'online_known': online_known,
        'vehicles': vehicle_rows,
        'vehicle_count': vehicle_total,
        'vehicles_truncated': vehicle_total > len(vehicle_rows),
        'running': pz_server.is_running(),
        'servername': server_name(servername),
    }
