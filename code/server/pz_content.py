"""Read-only content browser: server item registry and crafting recipes.

Items come from ``WorldDictionaryReadable.lua`` (every item known to the
current world, including mod IDs and removed/obsolete flags). Recipes/tags
come from PZ's generated ``Crafting/AllRecipes.txt``.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import pz_config, pz_map

_CACHE: dict[tuple[str, float, str], object] = {}


def _items_path(servername: str | None = None) -> Path:
    return pz_map.world_dir(servername) / 'WorldDictionaryReadable.lua'


def _recipes_path() -> Path:
    return pz_config._cache_dir() / 'Crafting' / 'AllRecipes.txt'


def items(servername: str | None = None) -> list[dict]:
    path = _items_path(servername)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    key = (str(path), mtime, 'items')
    cached = _CACHE.get(key)
    if cached is not None:
        return cached  # type: ignore[return-value]
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return []
    out: list[dict] = []
    for block in re.finditer(r'\{([^{}]*?fulltype[^{}]*?)\}', text, re.S):
        body = block.group(1)
        fulltype = re.search(r'fulltype\s*=\s*"([^"]+)"', body)
        if not fulltype:
            continue
        registry = re.search(r'registryID\s*=\s*(\d+)', body)
        mod_id = re.search(r'modID\s*=\s*"([^"]+)"', body)
        out.append({
            'fulltype': fulltype.group(1),
            'registry_id': int(registry.group(1)) if registry else None,
            'mod_id': mod_id.group(1) if mod_id else 'unknown',
            'obsolete': bool(re.search(r'obsolete\s*=\s*true', body)),
            'removed': bool(re.search(r'removed\s*=\s*true', body)),
        })
    out.sort(key=lambda item: item['fulltype'].lower())
    _CACHE[key] = out
    return out


def recipes() -> dict:
    path = _recipes_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {'recipes': [], 'tags': []}
    key = (str(path), mtime, 'recipes')
    cached = _CACHE.get(key)
    if cached is not None:
        return cached  # type: ignore[return-value]
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return {'recipes': [], 'tags': []}
    tags: list[str] = []
    names: list[str] = []
    section = ''
    for line in lines:
        stripped = line.strip()
        if stripped == 'Available Tags:':
            section = 'tags'
            continue
        if stripped == 'All Recipes:':
            section = 'recipes'
            continue
        match = re.match(r'^\d+:\s*(.+)$', stripped)
        if not match:
            continue
        value = match.group(1).strip()
        if not value:
            continue
        if section == 'tags':
            tags.append(value)
        elif section == 'recipes':
            names.append(value)
    names.sort(key=str.lower)
    result = {'recipes': names, 'tags': tags}
    _CACHE[key] = result
    return result


def search_items(query: str = '', limit: int = 100, offset: int = 0) -> dict:
    query = (query or '').strip().lower()
    rows = items()
    if query:
        rows = [
            row for row in rows
            if query in row['fulltype'].lower() or query in row['mod_id'].lower()
        ]
    total = len(rows)
    limit = max(1, min(int(limit or 100), 500))
    offset = max(0, int(offset or 0))
    return {
        'kind': 'items',
        'total': total,
        'limit': limit,
        'offset': offset,
        'rows': rows[offset:offset + limit],
        'tags': [],
    }


def search_recipes(query: str = '', limit: int = 100, offset: int = 0) -> dict:
    query = (query or '').strip().lower()
    data = recipes()
    rows = data['recipes']
    if query:
        rows = [name for name in rows if query in name.lower()]
    total = len(rows)
    limit = max(1, min(int(limit or 100), 500))
    offset = max(0, int(offset or 0))
    return {
        'kind': 'recipes',
        'total': total,
        'limit': limit,
        'offset': offset,
        'rows': [{'name': name} for name in rows[offset:offset + limit]],
        'tags': data['tags'] if offset == 0 and not query else [],
    }


def stats(servername: str | None = None) -> dict:
    item_rows = items(servername)
    recipe_data = recipes()
    return {
        'items': len(item_rows),
        'mods': len({row['mod_id'] for row in item_rows}),
        'recipes': len(recipe_data['recipes']),
        'tags': len(recipe_data['tags']),
        'removed': sum(1 for row in item_rows if row['removed']),
        'obsolete': sum(1 for row in item_rows if row['obsolete']),
    }
