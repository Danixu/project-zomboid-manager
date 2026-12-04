"""Translate and describe Project Zomboid world presets.

PZ ships preset names/descriptions in ``Translate/<LANG>/UI.json`` under
``UI_NewGame_<name>`` and ``UI_NewGame_<name>_desc``. The Sandbox Lua filenames
are used as the values, so the settings page can keep using the real preset
names while showing localized labels/descriptions.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from django.utils.translation import get_language

from . import pz_config, pz_option_help

_CACHE: dict[tuple, dict[str, str]] = {}
_ALIASES = {
    'SixMonthsLater': 'SixMonths',
    'SandboxVars': 'Sandbox',
}
_TAG_RE = re.compile(r'<[^>]+>')


def _load_translations(path: Path) -> dict[str, str]:
    try:
        stat = path.stat()
    except OSError:
        return {}
    key = (str(path), stat.st_mtime)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    try:
        data = json.loads(path.read_text(encoding='utf-8', errors='replace'))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    _CACHE[key] = data
    return data


def _translations() -> dict[str, str]:
    install = pz_config.server_install_dir()
    if install is None:
        return {}
    lang = (get_language() or 'en').split('-')[0]
    directory = pz_option_help._pz_lang_dir(install, lang)
    if directory is None:
        directory = pz_option_help._pz_lang_dir(install, 'en')
    if directory is None:
        return {}
    data = _load_translations(directory / 'UI.json')
    if not data and directory.name != 'EN':
        fallback = pz_option_help._pz_lang_dir(install, 'en')
        if fallback is not None:
            data = _load_translations(fallback / 'UI.json')
    return data


def _label_key(name: str) -> str:
    return f"UI_NewGame_{_ALIASES.get(name, name)}"


def _humanize(name: str) -> str:
    text = re.sub(r'(?<!^)(?=[A-Z])', ' ', name or '')
    return text.replace('_', ' ').strip() or name


def _description(text: str) -> str:
    if not text:
        return ''
    # PZ uses <LINE> as a line break; other tags are styling and are not
    # useful inside a plain settings description.
    text = re.sub(r'<\s*LINE\s*>', '\n', text, flags=re.I)
    text = _TAG_RE.sub('', text)
    return text.strip()


def list_presets(servername: str | None = None) -> list[dict]:
    """Return ``[{value, label, description}]`` for local PZ presets."""
    translations = _translations()
    out: list[dict] = []
    for name in pz_config.list_server_presets(servername):
        key = _label_key(name)
        out.append({
            'value': name,
            'label': translations.get(key) or _humanize(name),
            'description': _description(translations.get(f'{key}_desc', '')),
        })
    return out
