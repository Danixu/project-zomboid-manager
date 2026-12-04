"""Translate PZ-generated INI/SandboxVars comments into the UI language.

PZ writes the comments in the server's ``LANG`` (e.g. Spanish), while the
Django interface can be in another language (e.g. English). The editor pages
were showing those raw comments, so a Spanish server looked Spanish even with
the UI in English.

PZ ships the same UI/Sandbox strings in every supported language. This module
builds a reverse ``source value -> target value`` map from those JSON files and
applies it to each comment line. It is read-only, cached by file mtime and
falls back to the original text when no translation is available.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from django.utils.translation import get_language

from . import pz_config

_CACHE: dict[tuple, dict[str, str] | None] = {}
_ESCAPED_PHRASE_RE = re.compile(r'\\([^\\\n]{2,120}?)\\')
_LANG_ALIASES = {
    'en': 'EN',
    'es': 'ES',
    'pt': 'PT',
    'pt-br': 'PTBR',
    'zh-hans': 'CN',
    'zh-hant': 'CH',
}


def _pz_lang_dir(install: Path, code: str) -> Path | None:
    """Resolve a Django/PZ language code to a PZ Translate/<DIR> folder."""
    raw = (code or '').strip()
    if not raw:
        return None
    key = raw.lower().replace('_', '-')
    candidates = []
    if key in _LANG_ALIASES:
        candidates.append(_LANG_ALIASES[key])
    normalized = raw.replace('-', '_').upper()
    candidates.extend([
        normalized,
        normalized.replace('_', ''),
        normalized.split('_')[0],
    ])
    root = install / 'media' / 'lua' / 'shared' / 'Translate'
    seen = set()
    for name in candidates:
        if name in seen:
            continue
        seen.add(name)
        path = root / name
        if path.is_dir():
            return path
    return None


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding='utf-8', errors='replace'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _mapping_key(source_dir: Path, target_dir: Path) -> tuple:
    pairs = []
    for name in ('UI.json', 'Sandbox.json'):
        for path in (source_dir / name, target_dir / name):
            try:
                pairs.append((str(path), path.stat().st_mtime))
            except OSError:
                pairs.append((str(path), 0))
    return tuple(pairs)


def _build_mapping(source_dir: Path, target_dir: Path) -> dict[str, str]:
    key = _mapping_key(source_dir, target_dir)
    if key in _CACHE:
        return _CACHE[key] or {}
    mapping: dict[str, str] = {}
    for name in ('UI.json', 'Sandbox.json'):
        source = _load_json(source_dir / name)
        target = _load_json(target_dir / name)
        for msgid, source_value in source.items():
            target_value = target.get(msgid)
            if not isinstance(source_value, str) or not isinstance(target_value, str):
                continue
            source_value = source_value.strip()
            target_value = target_value.strip()
            if not source_value or not target_value or source_value == target_value:
                continue
            # PZ JSON uses literal ``\n`` and <br> sequences, and sometimes
            # doubles percent signs. The generated comments use real lines,
            # spaces or single percent signs, so register all variants.
            pairs = {(source_value, target_value)}
            for old, new in (
                ('\\n', ' '), ('\\n', '\n'),
                ('<br>', ' '), ('<br>', '\n'), ('%%', '%'),
            ):
                pairs |= {
                    (src.replace(old, new), tgt.replace(old, new))
                    for src, tgt in list(pairs)
                }
            for src_variant, tgt_variant in pairs:
                src_variant = src_variant.strip()
                tgt_variant = tgt_variant.strip()
                if src_variant and tgt_variant and src_variant != tgt_variant:
                    mapping.setdefault(src_variant, tgt_variant)
                src_lines = src_variant.replace('\\n', '\n').splitlines()
                tgt_lines = tgt_variant.replace('\\n', '\n').splitlines()
                if len(src_lines) == len(tgt_lines) and len(src_lines) > 1:
                    for src_line, tgt_line in zip(src_lines, tgt_lines):
                        src_line = src_line.strip()
                        tgt_line = tgt_line.strip()
                        if src_line and tgt_line and src_line != tgt_line:
                            mapping.setdefault(src_line, tgt_line)
    # Small structural labels used by the generated sandbox comments.
    if source_dir.name.upper().startswith('ES'):
        mapping.setdefault('Por defecto=', 'Default=')
        mapping.setdefault('Por defecto:', 'Default:')
    elif source_dir.name.upper().startswith('EN'):
        mapping.setdefault('Default=', 'Por defecto=')
        mapping.setdefault('Default:', 'Por defecto:')
    _CACHE[key] = mapping
    return mapping


def _translator() -> tuple[dict[str, str], tuple[str, ...], tuple[tuple[str, str], ...]] | None:
    install = pz_config.server_install_dir()
    if install is None:
        return None
    server_lang = str(pz_config.load().get('LANG') or '').split('.')[0]
    target_lang = (get_language() or 'en').split('-')[0]
    source_dir = _pz_lang_dir(install, server_lang)
    target_dir = _pz_lang_dir(install, target_lang)
    if source_dir is None or target_dir is None or source_dir == target_dir:
        return None
    mapping = _build_mapping(source_dir, target_dir)
    if not mapping:
        return None
    ordered = tuple(sorted(mapping, key=len, reverse=True))
    if source_dir.name.upper().startswith('ES'):
        prefixes = (
            ('Por defecto=', 'Default='), ('Por defecto:', 'Default:'),
            ('Mínimo=', 'Min='), ('Máximo=', 'Max='),
        )
    elif source_dir.name.upper().startswith('EN'):
        prefixes = (
            ('Default=', 'Por defecto='), ('Default:', 'Por defecto:'),
            ('Min=', 'Mínimo='), ('Max=', 'Máximo='),
        )
    else:
        prefixes = ()
    return mapping, ordered, prefixes


def _clean_escapes(text: str) -> str:
    """Turn PZ's ``\\phrase\\`` quoting into plain text without the slashes."""
    def replace(match: re.Match) -> str:
        inner = match.group(1)
        if ' ' in inner and ':' not in inner and '/' not in inner:
            return inner
        return match.group(0)
    return _ESCAPED_PHRASE_RE.sub(replace, text)


def translate_help(text: str) -> str:
    """Translate a comment block using the PZ catalogs, preserving line breaks."""
    if not text:
        return text
    translator = _translator()
    if translator is None:
        return _clean_escapes(text)
    mapping, ordered, prefixes = translator

    def translate_line(line: str) -> str:
        indent = line[:len(line) - len(line.lstrip())]
        body = line.strip()
        if not body:
            return line
        if body in mapping:
            return indent + mapping[body]

        match = re.match(r'^(\d+)(\s*=\s*)(.+)$', body)
        if match:
            value = match.group(3).strip()
            return indent + match.group(1) + match.group(2) + mapping.get(value, value)

        # Default/option labels such as "Mínimo=0 Máximo=1000 Por defecto=2".
        if prefixes:
            prefix_map = dict(prefixes)
            labels = '|'.join(re.escape(source) for source, _target in prefixes)
            parts = re.split(f'({labels})', body)
            for index in range(1, len(parts), 2):
                label = parts[index]
                raw_value = parts[index + 1] if index + 1 < len(parts) else ''
                leading = raw_value[:len(raw_value) - len(raw_value.lstrip())]
                trailing = raw_value[len(raw_value.rstrip()):]
                core = raw_value.strip()
                parts[index] = prefix_map[label]
                if core in mapping:
                    parts[index + 1] = leading + mapping[core] + trailing
            body = ''.join(parts)

        # Tooltips are usually followed by a default/option suffix. Match the
        # longest known source string as a prefix and translate the remainder.
        for source in ordered:
            if len(source) >= 4 and body.startswith(source):
                rest = body[len(source):].strip()
                translated = mapping[source]
                if rest:
                    translated += ' ' + translate_line(rest).strip()
                return indent + translated

        # Last resort: translate a long phrase embedded in the line. Only
        # long strings are replaced to avoid touching already-English text.
        for source in ordered:
            if len(source) >= 12 and source in body:
                body = body.replace(source, mapping[source])

        return indent + body

    return _clean_escapes('\n'.join(translate_line(line) for line in text.splitlines()))


def localize_options(options: list[dict]) -> list[dict]:
    """Return copies of editor options with translated ``help`` blocks."""
    if not options:
        return options
    out = []
    for option in options:
        item = dict(option)
        if item.get('help'):
            item['help'] = translate_help(item['help'])
        out.append(item)
    return out
