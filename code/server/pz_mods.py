"""Read-only mod health: configured vs installed Workshop items, world items
registry and recent script/Lua errors from the PZ diagnostics log.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import pz_config, pz_logs, pz_map, pz_server

_WORKSHOP_ID_RE = re.compile(r'^\d+$')
_MOD_INFO_KEYS = ('id', 'name', 'version', 'author', 'description')


def _split_ids(value: str) -> list[str]:
    # Accept both legacy (`Mod`) and B42 (`\Mod`) entries.
    return [
        item.strip().lstrip('\\')
        for item in (value or '').split(';')
        if item.strip()
    ]


def _merge_ids(*values: str) -> list[str]:
    out: list[str] = []
    for value in values:
        for item in _split_ids(value):
            if item not in out:
                out.append(item)
    return out


def read_mod_info(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding='utf-8-sig', errors='replace')
    except OSError:
        return {}
    info: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(('#', ';')) or '=' not in line:
            continue
        key, _, value = line.partition('=')
        key = key.strip().lower()
        value = value.strip()
        if key and value:
            info[key] = value
    return info


def installed_items() -> list[dict]:
    """Every Workshop item directory with its ``mod.info`` entries."""
    content = pz_config.workshop_content_dir()
    if content is None or not content.is_dir():
        return []
    items: list[dict] = []
    try:
        directories = sorted(
            path for path in content.iterdir()
            if path.is_dir() and _WORKSHOP_ID_RE.match(path.name)
        )
    except OSError:
        return []
    for item_dir in directories:
        mods: list[dict] = []
        seen: set[str] = set()
        try:
            info_paths = sorted(item_dir.rglob('mod.info'))
        except OSError:
            info_paths = []
        for info_path in info_paths:
            info = read_mod_info(info_path)
            mod_id = (info.get('id') or '').strip()
            if not mod_id or mod_id in seen:
                continue
            seen.add(mod_id)
            mods.append({
                'id': mod_id,
                'name': info.get('name', ''),
                'version': info.get('version', ''),
                'author': info.get('author', ''),
                'path': str(info_path.parent),
            })
        if not mods and not info_paths:
            continue
        try:
            mtime = item_dir.stat().st_mtime
        except OSError:
            mtime = 0
        items.append({
            'workshop_id': item_dir.name,
            'path': str(item_dir),
            'mtime': mtime,
            'mods': mods,
        })
    return items


def world_items(servername: str | None = None) -> dict:
    """Parse the readable world item registry (mod IDs, removed/obsolete)."""
    path = pz_map.world_dir(servername) / 'WorldDictionaryReadable.lua'
    if not path.is_file():
        return {
            'total': 0, 'by_mod': [], 'removed': [], 'obsolete': [],
            'removed_count': 0, 'obsolete_count': 0,
        }
    by_mod: dict[str, dict] = {}
    removed: list[dict] = []
    obsolete: list[dict] = []
    removed_count = 0
    obsolete_count = 0
    total = 0
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        text = ''
    # Every registry entry is a flat Lua table. Non-greedy blocks avoid the
    # outer `items = { ... }` wrapper while matching each item.
    for block in re.finditer(r'\{([^{}]*?fulltype[^{}]*?)\}', text, re.S):
        body = block.group(1)
        fulltype = re.search(r'fulltype\s*=\s*"([^"]+)"', body)
        mod_id = re.search(r'modID\s*=\s*"([^"]+)"', body)
        if not fulltype:
            continue
        total += 1
        mod = mod_id.group(1) if mod_id else 'unknown'
        bucket = by_mod.setdefault(mod, {
            'mod_id': mod, 'items': 0, 'removed': 0, 'obsolete': 0,
        })
        bucket['items'] += 1
        record = {'fulltype': fulltype.group(1), 'mod_id': mod}
        if re.search(r'removed\s*=\s*true', body):
            bucket['removed'] += 1
            removed_count += 1
            if len(removed) < 300:
                removed.append(record)
        if re.search(r'obsolete\s*=\s*true', body):
            bucket['obsolete'] += 1
            obsolete_count += 1
            if len(obsolete) < 300:
                obsolete.append(record)
    return {
        'total': total,
        'by_mod': sorted(by_mod.values(), key=lambda item: (-item['items'], item['mod_id'].lower())),
        'removed': removed,
        'obsolete': obsolete,
        'removed_count': removed_count,
        'obsolete_count': obsolete_count,
    }


def _lua_fields(line: str) -> dict:
    fields = {}
    pattern = re.compile(
        r'([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:"([^"]*)"|(true|false)|(-?\d+))'
    )
    for match in pattern.finditer(line or ''):
        key = match.group(1)
        if match.group(2) is not None:
            fields[key] = match.group(2)
        elif match.group(3) is not None:
            fields[key] = match.group(3) == 'true'
        else:
            fields[key] = int(match.group(4))
    return fields


def _registry_runs(path: Path) -> list[dict]:
    runs: list[dict] = []
    current: dict | None = None
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return runs
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('table.insert(log'):
            current = {
                'time': '',
                'world_version': '',
                'save_world': '',
                'items': {},
                'scripts': {},
            }
            continue
        if current is None:
            continue
        if stripped.startswith('});'):
            runs.append(current)
            current = None
            continue
        if stripped.startswith('-- Time:'):
            current['time'] = stripped.split(':', 1)[1].strip()
            continue
        if 'type = "reg_item"' in stripped:
            fields = _lua_fields(stripped)
            fulltype = str(fields.get('fulltype') or '')
            if not fulltype:
                continue
            current['items'][fulltype] = {
                'fulltype': fulltype,
                'mod_id': str(fields.get('modID') or ''),
                'registry_id': fields.get('registeryID', fields.get('registryID', 0)),
                'exists_vanilla': bool(fields.get('existsVanilla')),
                'is_modded': bool(fields.get('isModded')),
                'obsolete': bool(fields.get('obsolete')),
                'removed': bool(fields.get('removed')),
                'loaded': bool(fields.get('isLoaded')),
            }
            continue
        if 'type = "reg_script"' in stripped:
            fields = _lua_fields(stripped)
            name = str(fields.get('name') or '')
            if not name:
                continue
            current['scripts'][name] = {
                'name': name,
                'registry_id': fields.get('registeryID', fields.get('registryID', 0)),
                'version': fields.get('version'),
                'loaded': bool(fields.get('isLoaded')),
            }
            continue
        fields = _lua_fields(stripped)
        if 'timeStamp' in fields:
            current['time'] = str(fields['timeStamp'])
        if 'worldVersion' in fields:
            current['world_version'] = fields['worldVersion']
        if 'saveWorld' in fields:
            current['save_world'] = fields['saveWorld']
    if current is not None:
        runs.append(current)
    return runs


def _item_state(item: dict) -> tuple:
    return (
        item.get('mod_id'), item.get('obsolete'), item.get('removed'),
        item.get('loaded'),
    )


def _script_state(script: dict) -> tuple:
    return (script.get('version'), script.get('loaded'))


def _diff_registry(previous: dict, latest: dict) -> dict:
    old_items, new_items = previous['items'], latest['items']
    old_scripts, new_scripts = previous['scripts'], latest['scripts']

    changed_items = []
    for name in sorted(set(old_items) & set(new_items)):
        before, after = old_items[name], new_items[name]
        if _item_state(before) != _item_state(after):
            changed_items.append({
                'name': name,
                'before': before,
                'after': after,
            })

    changed_scripts = []
    for name in sorted(set(old_scripts) & set(new_scripts)):
        before, after = old_scripts[name], new_scripts[name]
        if _script_state(before) != _script_state(after):
            changed_scripts.append({
                'name': name,
                'before': before,
                'after': after,
            })

    old_mods = {item['mod_id'] for item in old_items.values() if item['mod_id']}
    new_mods = {item['mod_id'] for item in new_items.values() if item['mod_id']}

    return {
        'added_items': sorted(set(new_items) - set(old_items)),
        'removed_items': sorted(set(old_items) - set(new_items)),
        'changed_items': changed_items,
        'added_scripts': sorted(set(new_scripts) - set(old_scripts)),
        'removed_scripts': sorted(set(old_scripts) - set(new_scripts)),
        'changed_scripts': changed_scripts,
        'added_mods': sorted(new_mods - old_mods),
        'removed_mods': sorted(old_mods - new_mods),
    }


def registry_history(servername: str | None = None) -> dict:
    """Parse ``WorldDictionaryLog.lua`` and diff the last two runs."""
    path = pz_map.world_dir(servername) / 'WorldDictionaryLog.lua'
    if not path.is_file():
        return {
            'available': False, 'path': str(path), 'runs': [],
            'latest': None, 'previous': None, 'diff': None,
        }
    runs = _registry_runs(path)
    if not runs:
        return {
            'available': False, 'path': str(path), 'runs': [],
            'latest': None, 'previous': None, 'diff': None,
        }
    for run in runs:
        run['item_count'] = len(run['items'])
        run['script_count'] = len(run['scripts'])
    latest = runs[-1]
    previous = runs[-2] if len(runs) > 1 else None
    return {
        'available': True,
        'path': str(path),
        'runs': runs[-10:],
        'latest': latest,
        'previous': previous,
        'diff': _diff_registry(previous, latest) if previous else None,
    }


def log_health() -> dict:
    """Recent errors/warnings and Workshop update hints from the debug log."""
    path = pz_logs.latest_file('debug')
    result = {
        'available': path is not None,
        'path': str(path) if path else '',
        'errors': 0,
        'warnings': 0,
        'workshop_updates': 0,
        'update_ids': [],
        'lua_errors': 0,
        'recent_errors': [],
    }
    if path is None:
        return result
    try:
        _total, lines = pz_logs.read_tail('debug', 4000)
    except pz_logs.LogSourceError:
        return result
    recent: list[str] = []
    update_ids: list[str] = []
    for line in lines:
        if 'ERROR' in line:
            result['errors'] += 1
            if 'Lua' in line:
                result['lua_errors'] += 1
            if len(recent) < 40:
                recent.append(line)
        if 'WARN' in line:
            result['warnings'] += 1
        if 'NeedsUpdate' in line or 'DownloadPending' in line:
            result['workshop_updates'] += 1
            match = re.search(r'\bID=(\d+)', line)
            if match and match.group(1) not in update_ids:
                update_ids.append(match.group(1))
    result['recent_errors'] = recent[-30:]
    result['update_ids'] = update_ids[:100]
    return result


def health(servername: str | None = None) -> dict:
    """Configured/installed mods + world item registry + diagnostics."""
    cfg = pz_config.load(servername)
    profile = pz_config.profile(servername) if servername else {}
    workshop_ids = _merge_ids(
        cfg.get('WORKSHOP_IDS', ''), profile.get('WORKSHOP_IDS', '')
    )
    mod_ids = _merge_ids(cfg.get('MOD_IDS', ''), profile.get('MOD_IDS', ''))
    self_managed = str(cfg.get('SELF_MANAGED_MODS') or '').lower() in ('1', 'true')

    installed = installed_items()
    installed_workshop = {item['workshop_id'] for item in installed}
    installed_mods: dict[str, dict] = {}
    for item in installed:
        item['configured'] = item['workshop_id'] in workshop_ids
        for mod in item['mods']:
            installed_mods[mod['id']] = {**mod, 'workshop_id': item['workshop_id']}
            if mod['id'] in mod_ids:
                item['configured'] = True

    items = world_items(servername)
    by_mod = {row['mod_id']: row for row in items['by_mod']}
    for item in installed:
        item['item_count'] = sum(
            by_mod.get(mod['id'], {}).get('items', 0) for mod in item['mods']
        )
        item['removed'] = sum(
            by_mod.get(mod['id'], {}).get('removed', 0) for mod in item['mods']
        )
        item['obsolete'] = sum(
            by_mod.get(mod['id'], {}).get('obsolete', 0) for mod in item['mods']
        )

    missing_workshop = [wid for wid in workshop_ids if wid not in installed_workshop]
    missing_mods = [mid for mid in mod_ids if mid not in installed_mods]
    unconfigured_mods = [
        mid for mid in installed_mods if mid not in mod_ids
    ]
    log = log_health()
    history = registry_history(servername)

    return {
        'servername': pz_map.server_name(servername),
        'running': pz_server.is_running(),
        'self_managed': self_managed,
        'workshop_ids': workshop_ids,
        'mod_ids': mod_ids,
        'installed': installed,
        'installed_mods': list(installed_mods.values()),
        'missing_workshop': missing_workshop,
        'missing_mods': missing_mods,
        'unconfigured_mods': unconfigured_mods,
        'items': items,
        'log': log,
        'history': history,
        'totals': {
            'configured_workshop': len(workshop_ids),
            'configured_mods': len(mod_ids),
            'installed_items': len(installed),
            'installed_mods': len(installed_mods),
            'world_items': items['total'],
            'removed': items['removed_count'],
            'obsolete': items['obsolete_count'],
            'missing': len(missing_workshop) + len(missing_mods),
            'unconfigured': len(unconfigured_mods),
            'errors': log['errors'],
        },
    }
