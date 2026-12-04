"""Read-only content browser: server item registry and crafting recipes.

Items come from ``WorldDictionaryReadable.lua`` (every item known to the
current world, including mod IDs and removed/obsolete flags). Recipes/tags
come from PZ's generated ``Crafting/AllRecipes.txt`` plus the recipe scripts
in ``media/scripts``, which provide display names, ingredients, outputs,
time, skill and XP data.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from django.utils.translation import get_language

from . import pz_config, pz_map

_CACHE: dict[tuple, object] = {}


def _items_path(servername: str | None = None) -> Path:
    return pz_map.world_dir(servername) / 'WorldDictionaryReadable.lua'


def _recipes_path() -> Path:
    return pz_config._cache_dir() / 'Crafting' / 'AllRecipes.txt'


# ---------------------------------------------------------------------------
# Localised display names (PZ ships JSON translation files)
# ---------------------------------------------------------------------------

def _translation_languages() -> list[str]:
    requested = (get_language() or 'es').split('-')[0].upper()
    languages = [requested]
    if 'ES' not in languages:
        languages.append('ES')
    if 'EN' not in languages:
        languages.append('EN')
    return languages


def _translation_file(filename: str) -> dict[str, str]:
    install = pz_config.server_install_dir()
    if install is None:
        return {}
    key = ('translate', filename, tuple(_translation_languages()))
    cached = _CACHE.get(key)
    if cached is not None:
        return cached  # type: ignore[return-value]
    merged: dict[str, str] = {}
    base = install / 'media' / 'lua' / 'shared' / 'Translate'
    # Load fallbacks first, then the requested language overrides them.
    for language in reversed(_translation_languages()):
        path = base / language / filename
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            merged.update({str(k): str(v) for k, v in data.items() if v})
    _CACHE[key] = merged
    return merged


def recipe_names() -> dict[str, str]:
    return _translation_file('Recipes.json')


def item_names() -> dict[str, str]:
    return _translation_file('ItemName.json')


def ui_names() -> dict[str, str]:
    return _translation_file('IG_UI.json')


def display_recipe(name: str) -> str:
    names = recipe_names()
    return (
        names.get(name)
        or names.get('Recipe_' + name)
        or _humanize(name)
    )


def display_item(fulltype: str) -> str:
    names = item_names()
    return names.get(fulltype) or fulltype.rsplit('.', 1)[-1]


def display_category(category: str) -> str:
    if not category:
        return ''
    names = ui_names()
    return names.get('IGUI_CraftingCategories_' + category, category)


def display_skill(skill: str) -> str:
    if not skill:
        return ''
    names = ui_names()
    return names.get('IGUI_perks_' + skill, skill)


def _humanize(value: str) -> str:
    text = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', value or '')
    text = text.replace('_', ' ').strip()
    return text[:1].upper() + text[1:] if text else value


# ---------------------------------------------------------------------------
# Item registry
# ---------------------------------------------------------------------------

def items(servername: str | None = None) -> list[dict]:
    path = _items_path(servername)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    key = (str(path), mtime, 'items', tuple(_translation_languages()))
    cached = _CACHE.get(key)
    if cached is not None:
        return cached  # type: ignore[return-value]
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return []
    name_map = item_names()
    out: list[dict] = []
    for block in re.finditer(r'\{([^{}]*?fulltype[^{}]*?)\}', text, re.S):
        body = block.group(1)
        fulltype = re.search(r'fulltype\s*=\s*"([^"]+)"', body)
        if not fulltype:
            continue
        registry = re.search(r'registryID\s*=\s*(\d+)', body)
        mod_id = re.search(r'modID\s*=\s*"([^"]+)"', body)
        full = fulltype.group(1)
        out.append({
            'fulltype': full,
            'display_name': name_map.get(full) or full.rsplit('.', 1)[-1],
            'registry_id': int(registry.group(1)) if registry else None,
            'mod_id': mod_id.group(1) if mod_id else 'unknown',
            'obsolete': bool(re.search(r'obsolete\s*=\s*true', body)),
            'removed': bool(re.search(r'removed\s*=\s*true', body)),
        })
    out.sort(key=lambda item: item['display_name'].lower())
    _CACHE[key] = out
    return out


# ---------------------------------------------------------------------------
# Recipe scripts: details and tags
# ---------------------------------------------------------------------------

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


def _prop(body: str, name: str) -> str:
    match = re.search(r'(?m)^\s*' + re.escape(name) + r'\s*=\s*([^,\n]+)', body)
    return match.group(1).strip() if match else ''


def _section(body: str, name: str) -> str:
    match = re.search(
        r'\b' + re.escape(name) + r'\s*\{(.*?)\n\s*\}', body, re.S
    )
    return match.group(1) if match else ''


def _quantity(raw: str) -> str:
    value = (raw or '').strip()
    if value.startswith('variable[') and value.endswith(']'):
        return value[9:-1]
    return value


def _parse_items(section: str, item_map: dict[str, str], mappers: dict[str, list[str]] | None = None) -> list[dict]:
    out: list[dict] = []
    for line in section.splitlines():
        match = re.match(r'\s*item\s+(\S+)\s+(.*)', line)
        if not match:
            continue
        quantity = _quantity(match.group(1))
        rest = match.group(2)
        spec = re.split(r'\s+(?:mode:|flags\[|mappers\[)', rest)[0].strip().rstrip(',')
        if spec.startswith('tags['):
            inner = spec[5:].rstrip(']')
            labels = [part.strip().replace('base:', '') for part in inner.split(';') if part.strip()]
            out.append({
                'quantity': quantity,
                'kind': 'tag',
                'items': labels,
                'display': 'etiqueta: ' + ', '.join(labels),
            })
        elif spec.startswith('['):
            inner = spec[1:spec.rfind(']')] if ']' in spec else spec[1:]
            fulltypes = [part.strip() for part in inner.split(';') if part.strip()]
            out.append({
                'quantity': quantity,
                'kind': 'item',
                'items': fulltypes,
                'display': ' / '.join(
                    item_map.get(full, full.rsplit('.', 1)[-1]) for full in fulltypes
                ),
            })
        elif spec.startswith('mapper:'):
            mapper_name = spec[7:]
            mapped = (mappers or {}).get(mapper_name, [])
            if mapped:
                out.append({
                    'quantity': quantity,
                    'kind': 'mapper',
                    'items': mapped,
                    'display': ' / '.join(
                        item_map.get(full, full.rsplit('.', 1)[-1]) for full in mapped
                    ),
                })
            else:
                out.append({
                    'quantity': quantity,
                    'kind': 'mapper',
                    'items': [mapper_name],
                    'display': 'mapper: ' + mapper_name,
                })
        elif spec:
            out.append({
                'quantity': quantity,
                'kind': 'item',
                'items': [spec],
                'display': item_map.get(spec, spec.rsplit('.', 1)[-1]),
            })
    return out


def _parse_mappers(body: str) -> dict[str, list[str]]:
    mappers: dict[str, list[str]] = {}
    for block in re.finditer(r'itemMapper\s+([A-Za-z0-9_]+)\s*\{(.*?)\}', body, re.S):
        name = block.group(1)
        values: list[str] = []
        for line in block.group(2).splitlines():
            if '=' not in line:
                continue
            key, _, value = line.partition('=')
            key = key.strip().rstrip(',')
            value = value.strip().rstrip(',')
            if key == 'default' or not value:
                continue
            values.append(value)
        if values:
            mappers[name] = values
    return mappers


def recipe_details() -> dict[str, dict]:
    """Parse recipe scripts into name/display/ingredients/outputs/etc."""
    key = ('recipe_details', 0.0, tuple(_translation_languages()))
    cached = _CACHE.get(key)
    if cached is not None:
        return cached  # type: ignore[return-value]
    item_map = item_names()
    details: dict[str, dict] = {}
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
            index = 0
            while index < len(lines):
                start = re.match(
                    r'\s*(?:craftRecipe|evolvedrecipe)\s+([A-Za-z0-9_]+)', lines[index]
                )
                if not start:
                    index += 1
                    continue
                name = start.group(1)
                body_lines: list[str] = []
                depth = 0
                opened = False
                end = index
                for end in range(index, len(lines)):
                    line = lines[end]
                    depth += line.count('{') - line.count('}')
                    body_lines.append(line)
                    if '{' in line:
                        opened = True
                    if opened and depth <= 0:
                        break
                body = '\n'.join(body_lines)
                category = _prop(body, 'category')
                skill_raw = _prop(body, 'SkillRequired')
                xp_raw = _prop(body, 'xpAward')
                skill = level = ''
                if ':' in skill_raw:
                    skill, _, level = skill_raw.partition(':')
                xp_awards = []
                for part in xp_raw.split(';'):
                    award_skill, _, award_value = part.partition(':')
                    if award_skill.strip() and award_value.strip().isdigit():
                        xp_awards.append({
                            'skill': award_skill.strip(),
                            'skill_display': display_skill(award_skill.strip()),
                            'amount': int(award_value.strip()),
                        })
                mappers = _parse_mappers(body)
                inputs = _parse_items(_section(body, 'inputs'), item_map, mappers)
                outputs = _parse_items(_section(body, 'outputs'), item_map, mappers)
                if not outputs:
                    result_item = _prop(body, 'ResultItem')
                    base_item = _prop(body, 'BaseItem')
                    if result_item:
                        outputs = _parse_items(
                            f'item 1 {result_item}\n', item_map, mappers
                        )
                    elif base_item:
                        outputs = _parse_items(
                            f'item 1 {base_item}\n', item_map, mappers
                        )
                tags = [
                    part.strip() for part in _prop(body, 'Tags').split(';')
                    if part.strip()
                ]
                details[name] = {
                    'name': name,
                    'display_name': display_recipe(name),
                    'category': category,
                    'category_display': display_category(category),
                    'time_seconds': int(_prop(body, 'time') or 0),
                    'skill': skill,
                    'skill_display': display_skill(skill),
                    'level': level,
                    'xp': sum(award['amount'] for award in xp_awards),
                    'xp_awards': xp_awards,
                    'tags': tags,
                    'inputs': inputs,
                    'outputs': outputs,
                    'need_learn': _prop(body, 'NeedToBeLearn').lower() == 'true',
                }
                index = end + 1
    _CACHE[key] = details
    return details


def recipe_tags() -> dict[str, list[str]]:
    return {name: data['tags'] for name, data in recipe_details().items()}


# ---------------------------------------------------------------------------
# Generated AllRecipes index
# ---------------------------------------------------------------------------

def recipes() -> dict:
    path = _recipes_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {'recipes': [], 'tags': [], 'recipe_tags': {}}
    key = (str(path), mtime, 'recipes', tuple(_translation_languages()))
    cached = _CACHE.get(key)
    if cached is not None:
        return cached  # type: ignore[return-value]
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return {'recipes': [], 'tags': [], 'recipe_tags': {}}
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
    details = recipe_details()
    used = {tag.casefold() for data in details.values() for tag in data['tags']}
    tag_by_key = {tag.casefold(): tag for tag in tags}
    for data in details.values():
        for tag in data['tags']:
            tag_by_key.setdefault(tag.casefold(), tag)
    tags = sorted(
        (tag for tag_key, tag in tag_by_key.items() if tag_key in used),
        key=str.lower,
    )
    result = {
        'recipes': names,
        'tags': tags,
        'recipe_tags': {name: data['tags'] for name, data in details.items()},
        'details': details,
    }
    _CACHE[key] = result
    return result


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

def search_items(query: str = '', limit: int = 100, offset: int = 0) -> dict:
    query = (query or '').strip().lower()
    rows = items()
    if query:
        rows = [
            row for row in rows
            if query in row['fulltype'].lower()
            or query in row['mod_id'].lower()
            or query in row['display_name'].lower()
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
    details = data.get('details', {})
    rows = data['recipes']
    if query:
        rows = [
            name for name in rows
            if query in name.lower()
            or query in details.get(name, {}).get('display_name', '').lower()
        ]
    if tag:
        wanted = tag.casefold()
        if wanted == 'untagged':
            rows = [name for name in rows if not details.get(name, {}).get('tags')]
        else:
            rows = [
                name for name in rows
                if any(t.casefold() == wanted for t in details.get(name, {}).get('tags', []))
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
            details.get(name, {'name': name, 'display_name': name})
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
