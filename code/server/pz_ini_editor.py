"""Full server-INI editor.

The curated settings page only exposes a subset of PZ's ~180 server options.
This module reads the complete ``<cache>/Server/<name>.ini`` with its comments
and writes individual values while preserving order, comments and unrelated
keys.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import pz_config

_OPTION_RE = re.compile(r'^(\s*)([A-Za-z0-9_]+)(\s*=\s*)(.*)$')
_SENSITIVE = {'RCONPassword', 'Password', 'DiscordToken', 'WebhookAddress'}
_TEXTAREA = {
    'ServerWelcomeMessage', 'PublicDescription', 'SpawnItems', 'Mods',
    'WorkshopItems', 'ClientActionLogs', 'ClientCommandFilter',
}
_TEXT_KEYS = {'SteamScoreboard'}


def _kind(key: str, value: str) -> str:
    if key in _SENSITIVE:
        return 'password'
    if key in _TEXTAREA or len(value or '') > 100:
        return 'textarea'
    if key not in _TEXT_KEYS and (value or '').strip().lower() in ('true', 'false'):
        return 'bool'
    return 'text'


def options(servername: str | None = None) -> list[dict]:
    """Parse every ``key=value`` option with its preceding comment block."""
    path = pz_config.server_ini_path(servername)
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return []
    out: list[dict] = []
    comments: list[str] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            comments = []
            continue
        if stripped.startswith(('#', ';')):
            text = stripped.lstrip('#;').strip()
            if text:
                comments.append(text)
            continue
        match = _OPTION_RE.match(line)
        if not match:
            comments = []
            continue
        key = match.group(2)
        value = match.group(4).strip()
        out.append({
            'key': key,
            'value': value,
            'help': '\n'.join(comments),
            'kind': _kind(key, value),
            'row': index,
        })
        comments = []
    return out


def write_values(
    updates: dict[str, str],
    servername: str | None = None,
    *,
    self_managed: bool = False,
) -> Path:
    """Update values in place, preserving comments and unknown lines."""
    path = pz_config.server_ini_path(servername)
    lines = path.read_text(encoding='utf-8', errors='replace').splitlines() if path.exists() else []
    cleaned: dict[str, str] = {}
    for key, value in updates.items():
        if not key:
            continue
        if self_managed and key in ('Mods', 'WorkshopItems'):
            continue
        value = (value or '').replace('\r\n', '\n').replace('\r', '\n')
        if key == 'Mods':
            # B42 wants a backslash before every mod ID: Mods=\ModA;\ModB.
            value = pz_config.format_mod_ids(value)
        value = value.replace('\n', '\\n')
        cleaned[key] = value

    out: list[str] = []
    seen: set[str] = set()
    for line in lines:
        match = _OPTION_RE.match(line)
        if match:
            key = match.group(2)
            if key in cleaned:
                seen.add(key)
                out.append(f'{match.group(1)}{key}{match.group(3)}{cleaned[key]}')
                continue
        out.append(line)
    for key, value in cleaned.items():
        if key not in seen:
            out.append(f'{key}={value}')

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(out).rstrip('\n') + '\n', encoding='utf-8')
    return path
