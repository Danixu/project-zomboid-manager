"""Line-preserving editor for PZ's ``<name>_SandboxVars.lua``.

SandboxVars is a Lua table with comments and nested tables (skills, etc.).
Rather than trying to serialize it from scratch, this module edits the value
part of each scalar assignment in place, preserving indentation, comments,
nested table structure and order.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import pz_config, pz_users

_LINE_RE = re.compile(
    r'^(\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)(.*?)(,?)(\s*)$'
)
_NUMBER_RE = re.compile(r'^-?(?:\d+(?:\.\d*)?|\.\d+)$')


def sandbox_path(servername: str | None = None) -> Path:
    name = (
        servername
        or pz_config.selected_profile_name()
        or pz_users.DEFAULT_SERVERNAME
    )
    return pz_config._cache_dir() / 'Server' / f'{name}_SandboxVars.lua'


def _kind(value: str) -> str:
    raw = (value or '').strip()
    if raw in ('true', 'false'):
        return 'bool'
    if _NUMBER_RE.match(raw):
        return 'number'
    if raw.startswith('"') and raw.endswith('"'):
        return 'string'
    return 'text'


def options(servername: str | None = None) -> list[dict]:
    """Parse scalar assignments (top-level and nested) with their comments."""
    path = sandbox_path(servername)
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
        if stripped.startswith('--'):
            text = stripped[2:].strip()
            if text:
                comments.append(text)
            continue
        match = _LINE_RE.match(line)
        if not match:
            comments = []
            continue
        key = match.group(2)
        raw = match.group(4).strip()
        if key == 'VERSION':
            comments = []
            continue
        if not raw or raw in ('{', '}') or raw.endswith('{'):
            comments = []
            continue
        kind = _kind(raw)
        value = raw
        if kind == 'string':
            value = raw[1:-1].replace('\\"', '"').replace('\\\\', '\\')
        out.append({
            'row': index,
            'key': key,
            'value': value,
            'raw': raw,
            'kind': kind,
            'help': '\n'.join(comments),
            'indent': len(match.group(1)),
            'prefix': match.group(1) + key + match.group(3),
            'suffix': match.group(5) + match.group(6),
        })
        comments = []
    return out


def _format(kind: str, value: str, old_raw: str) -> str:
    value = (value or '').strip()
    if kind == 'bool':
        return 'true' if value.lower() in ('true', '1', 'on', 'yes') else 'false'
    if kind == 'number':
        return value if _NUMBER_RE.match(value) else old_raw
    if kind == 'string':
        escaped = value.replace('\\', '\\\\').replace('"', '\\"')
        escaped = escaped.replace('\r', ' ').replace('\n', ' ')
        return f'"{escaped}"'
    return value.replace('\r', ' ').replace('\n', ' ')


def write_values(
    updates: dict[int, str],
    servername: str | None = None,
) -> Path:
    """Update scalar values by source row; comments/structure are untouched."""
    path = sandbox_path(servername)
    lines = path.read_text(encoding='utf-8', errors='replace').splitlines() if path.exists() else []
    parsed = {item['row']: item for item in options(servername)}
    for row, value in updates.items():
        item = parsed.get(row)
        if item is None or row < 0 or row >= len(lines):
            continue
        formatted = _format(item['kind'], value, item['raw'])
        lines[row] = f"{item['prefix']}{formatted}{item['suffix']}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(lines).rstrip('\n') + '\n', encoding='utf-8')
    return path
