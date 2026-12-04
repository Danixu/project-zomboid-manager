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


def _script_roots() -> list[Path]:
    roots: list[Path] = []
    install = pz_config.server_install_dir()
    if install is not None:
        scripts = install / 'media' / 'scripts'
        if scripts.is_dir():
            roots.append(scripts)
    content = pz_config.workshop_content_dir()
    if content is not None and content.is_dir():
        try:
            for item in sorted(content.iterdir()):
                mods = item / 'mods'
                if not mods.is_dir():
                    continue
                for mod in sorted(mods.iterdir()):
                    scripts = mod / 'media' / 'scripts'
                    if scripts.is_dir():
                        roots.append(scripts)
        except OSError:
            pass
    return roots


def recipe_tags() -> dict[str, list[str]]:
    """Map recipe name -> Tags from PZ/workshop recipe scripts."""
    for key, value in _CACHE.items():
        if key[2] == 'recipe_tags':
            return value  # type: ignore[return-value]
    mapping: dict[str, list[str]] = {}
    for root in _script_roots():
        try:
            files = sorted(root.rglob('*.txt'))
        except OSError:
            continue
        for path in files:
            try:
                lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
            except OSError:
                continue
            current = None
            for line in lines:
                match = re.match(r'\s*(?:craftRecipe|evolvedrecipe)\s+([A-Za-z0-9_]+)', line)
                if match:
                    current = match.group(1)
                    continue
                if current:
                    tags_match = re.search(r'\bTags\s*=\s*([^,\n]+)', line)
                    if tags_match:
                        tags = [part.strip() for part in tags_match.group(1).split(';') if part.strip()]
                        if tags:
                            mapping[current] = tags
                        current = None
    _CACHE[('recipe_tags', 0.0, 'recipe_tags')] = mapping
    return mapping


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
    mapping = recipe_tags()
    used = {tag.casefold() for values in mapping.values() for tag in values}
    tag_by_key = {tag.casefold(): tag for tag in tags}
    for values in mapping.values():
        for tag in values:
            tag_by_key.setdefault(tag.casefold(), tag)
    tags = sorted(
        (tag for key, tag in tag_by_key.items() if key in used),
        key=str.lower,
    )
    result = {'recipes': names, 'tags': tags, 'recipe_tags': mapping}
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


def search_recipes(query: str = '', limit: int = 100, offset: int = 0, tag: str = '') -> dict:
    query = (query or '').strip().lower()
    tag = (tag or '').strip()
    data = recipes()
    mapping = data.get('recipe_tags', {})
    rows = data['recipes']
    if query:
        rows = [name for name in rows if query in name.lower()]
    if tag:
        wanted = tag.casefold()
        if wanted == 'untagged':
            rows = [name for name in rows if not mapping.get(name)]
        else:
            rows = [
                name for name in rows
                if any(t.casefold() == wanted for t in mapping.get(name, []))
            ]
    total = len(rows)
    limit = max(1, min(int(limit or 100), 500))
    offset = max(0, int(offset or 0))
    page = rows[offset:offset + limit]
    return {
        'kind': 'recipes',
        'total': total,
        'limit': limit,
        'offset': offset,
        'rows': [
            {'name': name, 'tags': mapping.get(name, [])}
            for name in page
        ],
        'tags': data['tags'] if offset == 0 and not query else [],
        'tag': tag,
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
