"""Steam Workshop search + Mod ID detection for Project Zomboid (app 108600).

Steam exposes Workshop metadata by ID without an API key. Name search uses the
public Workshop browse HTML (the official QueryFiles API requires a key).
Mod IDs are not part of the Workshop metadata: the reliable source is each
mod's ``mod.info`` (``id=...``). We read it when the item is already
downloaded and can download it on demand with SteamCMD. Parsing the item
description is a best-effort fallback.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

from . import pz_config

logger = logging.getLogger(__name__)

APP_ID = '108600'
DETAILS_URL = 'https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/'
COLLECTION_URL = 'https://api.steampowered.com/ISteamRemoteStorage/GetCollectionDetails/v1/'
BROWSE_URL = 'https://steamcommunity.com/workshop/browse/'
USER_AGENT = 'ProjectZomboidManager/1.0'

HTTP_TIMEOUT = 15
DOWNLOAD_TIMEOUT = 300
MAX_RESULTS = 40

_ID_RE = re.compile(r'^\d{5,20}$')
_URL_ID_RE = re.compile(r'[?&]id=(\d{5,20})')
_MOD_ID_LINE_RE = re.compile(
    r'(?im)\bmod\s*ids?\s*(?::|=|\bis\b)\s*([^\s,;]+)'
)
_VALID_MOD_ID_RE = re.compile(r'[A-Za-z0-9_.\-]{1,80}')
_MOD_ID_STOPWORDS = {
    'id', 'none', 'required', 'needed', 'used', 'the', 'a', 'an',
    'this', 'that', 'same', 'not', 'unknown', 'optional',
}


class WorkshopError(Exception):
    """A Workshop search/download failed in a way the UI can show."""


def _http_get(url: str) -> str:
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
        return response.read().decode('utf-8', 'replace')


def _http_post(url: str, fields: dict) -> dict:
    data = urllib.parse.urlencode(fields).encode('utf-8')
    request = urllib.request.Request(
        url, data=data, headers={'User-Agent': USER_AGENT}
    )
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
        return json.loads(response.read().decode('utf-8', 'replace'))


def parse_workshop_id(query: str) -> str | None:
    """Return an item ID from a numeric string or a Workshop URL."""
    text = (query or '').strip()
    if _ID_RE.fullmatch(text):
        return text
    match = _URL_ID_RE.search(text)
    return match.group(1) if match else None


def _detail_dict(raw: dict) -> dict:
    tags = []
    for tag in raw.get('tags') or []:
        name = (tag or {}).get('tag')
        if name:
            tags.append(name)
    return {
        'id': str(raw.get('publishedfileid') or ''),
        'title': raw.get('title') or '',
        'description': raw.get('description') or '',
        'creator': str(raw.get('creator') or ''),
        'preview_url': raw.get('preview_url') or '',
        'file_size': int(raw.get('file_size') or 0),
        'subscriptions': int(raw.get('subscriptions') or 0),
        'favorited': int(raw.get('favorited') or 0),
        'views': int(raw.get('views') or 0),
        'time_created': int(raw.get('time_created') or 0),
        'time_updated': int(raw.get('time_updated') or 0),
        'tags': tags,
    }


def get_details(ids: list[str]) -> list[dict]:
    """Fetch Workshop metadata for item IDs (no API key required)."""
    clean = [str(i) for i in ids if str(i).isdigit()]
    if not clean:
        return []
    fields = {'itemcount': len(clean)}
    for index, item_id in enumerate(clean):
        fields[f'publishedfileids[{index}]'] = item_id
    payload = _http_post(DETAILS_URL, fields)
    details = (payload.get('response') or {}).get('publishedfiledetails') or []
    return [
        _detail_dict(raw) for raw in details
        if str(raw.get('result')) == '1'
    ]


def get_collections(ids: list[str]) -> dict[str, list[str]]:
    """Return ``{collection_id: [child_id, ...]}`` for the given IDs."""
    clean = [str(i) for i in ids if str(i).isdigit()]
    if not clean:
        return {}
    fields = {'collectioncount': len(clean)}
    for index, item_id in enumerate(clean):
        fields[f'publishedfileids[{index}]'] = item_id
    payload = _http_post(COLLECTION_URL, fields)
    details = (payload.get('response') or {}).get('collectiondetails') or []
    out: dict[str, list[str]] = {}
    for raw in details:
        if str(raw.get('result')) != '1':
            continue
        children = [
            str(child.get('publishedfileid'))
            for child in (raw.get('children') or [])
            if str(child.get('publishedfileid') or '').isdigit()
        ]
        out[str(raw.get('publishedfileid'))] = children
    return out


def search_by_name(query: str, limit: int = 20) -> list[str]:
    """Search the public Workshop page and return item IDs in display order."""
    url = BROWSE_URL + '?' + urllib.parse.urlencode({
        'appid': APP_ID,
        'searchtext': query,
        'browsesort': 'textsearch',
        'section': 'readonly',
    })
    try:
        text = _http_get(url)
    except Exception as exc:  # noqa: BLE001 - urllib raises several types
        raise WorkshopError(f'Could not reach the Steam Workshop: {exc}') from exc
    ids: list[str] = []
    for match in re.finditer(r'sharedfiles/filedetails/\?id=(\d{5,20})', text):
        item_id = match.group(1)
        if item_id not in ids:
            ids.append(item_id)
        if len(ids) >= limit:
            break
    return ids


def expand_collections(items: list[dict]) -> list[dict]:
    """Replace Workshop collections with their child mods."""
    ids = [item['id'] for item in items]
    try:
        collections = get_collections(ids)
    except Exception as exc:  # noqa: BLE001 - collection metadata is optional
        logger.warning('Could not resolve Workshop collections: %s', exc)
        return items
    if not collections:
        return items

    child_ids: list[str] = []
    for item in items:
        children = collections.get(item['id'])
        if children:
            item['is_collection'] = True
            item['children'] = children
            child_ids.extend(children)

    child_ids = [i for i in dict.fromkeys(child_ids) if i not in ids]
    try:
        children = get_details(child_ids[:MAX_RESULTS]) if child_ids else []
    except Exception as exc:  # noqa: BLE001
        logger.warning('Could not fetch collection children: %s', exc)
        children = []

    # Collections themselves are not downloadable PZ items; show their mods.
    return [item for item in items if not item.get('is_collection')] + children


def _plain_text(text: str) -> str:
    """Strip HTML/BBCode tags and normalise whitespace for matching."""
    plain = html.unescape(text or '')
    plain = plain.replace('\xa0', ' ')
    plain = re.sub(r'<[^>]+>', ' ', plain)
    plain = re.sub(r'\[/?[^\]]+\]', ' ', plain)
    return plain


def _short_description(text: str, limit: int = 280) -> str:
    plain = _plain_text(text)
    plain = re.sub(r'\s+', ' ', plain).strip()
    return plain[:limit] + ('…' if len(plain) > limit else '')


def extract_mod_ids_from_description(description: str) -> list[str]:
    """Best-effort Mod ID extraction from the Workshop description."""
    text = _plain_text(description)
    ids: list[str] = []
    for match in _MOD_ID_LINE_RE.finditer(text):
        token = match.group(1).strip(' `"\'.')
        token = token.rstrip('.,;:')
        if (
            token and token.lower() not in _MOD_ID_STOPWORDS
            and _VALID_MOD_ID_RE.fullmatch(token)
            and token not in ids
        ):
            ids.append(token)
    return ids


def _read_mod_info(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding='utf-8-sig', errors='replace')
    except OSError:
        return {}
    data: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(('#', ';')) or '=' not in line:
            continue
        key, _, value = line.partition('=')
        key = key.strip().lower()
        value = value.strip()
        if key and value:
            data[key] = value
    return data


def parse_mod_infos(item_dir: Path) -> list[dict[str, str]]:
    """Read every ``mod.info`` under a downloaded Workshop item."""
    mods: list[dict[str, str]] = []
    seen: set[str] = set()
    try:
        paths = sorted(item_dir.rglob('mod.info'))
    except OSError:
        return mods
    for path in paths:
        info = _read_mod_info(path)
        mod_id = info.get('id', '').strip()
        if not mod_id or mod_id in seen:
            continue
        seen.add(mod_id)
        mods.append({'id': mod_id, 'name': info.get('name', '')})
    return mods


def workshop_roots() -> list[Path]:
    """Directories where SteamCMD/PZ may have downloaded Workshop items."""
    roots: list[Path] = []
    try:
        content = pz_config.workshop_content_dir()
        if content is not None:
            roots.append(content)
    except Exception:  # noqa: BLE001 - install dir may be unknown
        logger.debug('Could not resolve the Workshop content directory', exc_info=True)
    home = os.environ.get('HOME') or str(Path.home())
    roots.append(Path(home) / 'Steam' / 'steamapps' / 'workshop' / 'content' / APP_ID)
    steamcmd = os.environ.get('STEAMCMDDIR')
    if steamcmd:
        roots.append(Path(steamcmd) / 'steamapps' / 'workshop' / 'content' / APP_ID)
    return list(dict.fromkeys(roots))


def local_mod_info(workshop_id: str) -> list[dict[str, str]]:
    """Mod IDs from a Workshop item already present on disk."""
    for root in workshop_roots():
        item_dir = root / str(workshop_id)
        if not item_dir.is_dir():
            continue
        mods = parse_mod_infos(item_dir)
        if mods:
            return mods
    return []


def detect_mod_ids(workshop_id: str, description: str = '') -> tuple[list[dict], str]:
    """Return ``(mods, source)`` where source is local/description/none."""
    mods = local_mod_info(workshop_id)
    if mods:
        return mods, 'local'
    from_description = [
        {'id': mod_id, 'name': ''}
        for mod_id in extract_mod_ids_from_description(description)
    ]
    if from_description:
        return from_description, 'description'
    return [], 'none'


def search(query: str) -> dict:
    """Search by ID/URL or name; return metadata + detected Mod IDs."""
    text = (query or '').strip()
    if not text:
        raise WorkshopError('Enter a name, Workshop ID or URL.')

    item_id = parse_workshop_id(text)
    if item_id:
        ids = [item_id]
    else:
        ids = search_by_name(text)
        if not ids:
            return {'query': text, 'results': []}

    items = get_details(ids)
    if not items:
        return {'query': text, 'results': []}
    items = expand_collections(items)[:MAX_RESULTS]

    results = []
    for item in items:
        mods, source = detect_mod_ids(item['id'], item.get('description', ''))
        item = dict(item)
        item['mod_ids'] = mods
        item['mod_ids_source'] = source
        item['description_short'] = _short_description(item.pop('description', ''))
        results.append(item)
    return {'query': text, 'results': results}


def _steamcmd() -> Path | None:
    cmd_dir = os.environ.get('STEAMCMDDIR') or ''
    if cmd_dir:
        candidate = Path(cmd_dir) / 'steamcmd.sh'
        if candidate.is_file():
            return candidate
    found = shutil.which('steamcmd')
    return Path(found) if found else None


def _find_downloaded_dir(workshop_id: str) -> Path | None:
    home = os.environ.get('HOME') or str(Path.home())
    candidates = [
        Path(home) / 'Steam' / 'steamapps' / 'workshop' / 'content' / APP_ID / workshop_id,
        Path(home) / '.steam' / 'steam' / 'steamapps' / 'workshop' / 'content' / APP_ID / workshop_id,
    ]
    steamcmd = os.environ.get('STEAMCMDDIR')
    if steamcmd:
        candidates.append(
            Path(steamcmd) / 'steamapps' / 'workshop' / 'content' / APP_ID / workshop_id
        )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def _install_into_pz(workshop_id: str, source: Path) -> Path:
    """Move a downloaded item into the PZ workshop folder (best effort)."""
    try:
        content = pz_config.workshop_content_dir()
        if content is None:
            return source
        destination = content / workshop_id
        if destination.exists():
            shutil.rmtree(source, ignore_errors=True)
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        return destination
    except OSError as exc:
        logger.warning('Could not move Workshop item %s into PZ: %s', workshop_id, exc)
        return source


def download_and_inspect(workshop_id: str) -> dict:
    """Download an item with SteamCMD and read its ``mod.info`` files."""
    item_id = str(workshop_id or '').strip()
    if not item_id.isdigit():
        raise WorkshopError('Invalid Workshop ID.')

    steamcmd = _steamcmd()
    if steamcmd is None:
        raise WorkshopError('SteamCMD is not available in this image.')

    command = [
        str(steamcmd), '+login', 'anonymous',
        '+workshop_download_item', APP_ID, item_id, '+quit',
    ]
    try:
        process = subprocess.run(
            command, capture_output=True, text=True,
            timeout=DOWNLOAD_TIMEOUT, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise WorkshopError(
            'SteamCMD download timed out. Try again or add the ID manually.'
        ) from exc
    except OSError as exc:
        raise WorkshopError(f'Could not run SteamCMD: {exc}') from exc

    output = (process.stdout or '') + (process.stderr or '')
    if process.returncode != 0 or 'Success. Downloaded item' not in output:
        tail = ' / '.join(output.strip().splitlines()[-4:])
        raise WorkshopError(
            f'SteamCMD could not download item {item_id}. {tail}'.strip()
        )

    source = _find_downloaded_dir(item_id)
    if source is None:
        raise WorkshopError('SteamCMD finished but the item directory was not found.')

    item_dir = _install_into_pz(item_id, source)
    mods = parse_mod_infos(item_dir)
    return {
        'id': item_id,
        'mod_ids': mods,
        'source': 'local' if mods else 'none',
        'path': str(item_dir),
    }
