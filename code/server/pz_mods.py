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
    return [item.strip() for item in (value or '').split(';') if item.strip()]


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
