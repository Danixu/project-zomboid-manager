"""Optional public Steam data for PZ users.

The Steam Web API key is stored as an application setting and is only required
for VAC/game ban details. Without a key, public avatars, names and profile state
are read from Steam Community's public profile XML.

Two calls are batched per lookup:

- ``GetPlayerSummaries``: public name, avatar, profile state and visibility.
- ``GetPlayerBans``: VAC bans, game bans and community/economy bans.

Results are cached briefly to avoid hitting rate limits. This module is
best-effort; a Steam outage must never break the PZ pages.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

from . import pz_config

logger = logging.getLogger(__name__)

SUMMARY_URL = 'https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v2/'
BANS_URL = 'https://api.steampowered.com/ISteamUser/GetPlayerBans/v1/'
CACHE_TTL = 300.0
ERROR_TTL = 60.0
REQUEST_TIMEOUT = 4.0
MAX_IDS_PER_REQUEST = 100

XML_STATES = {
    'offline': (0, 'Offline'),
    'online': (1, 'Online'),
    'in-game': (1, 'In game'),
}
PERSONA_STATES = {
    0: 'Offline',
    1: 'Online',
    2: 'Busy',
    3: 'Away',
    4: 'Snooze',
    5: 'Looking to trade',
    6: 'Looking to play',
}
VISIBILITY = {
    1: 'Private',
    2: 'Friends only',
    3: 'Public',
}
ECONOMY_BANS = {
    'none': 'None',
    'probation': 'Probation',
    'banned': 'Banned',
}

_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}


def api_key() -> str:
    return str(pz_config.app_setting('STEAM_API_KEY', '') or '').strip()


def configured() -> bool:
    return bool(api_key())


def _clean_id(value) -> str:
    text = str(value or '').strip()
    return text if text.isdigit() and len(text) == 17 else ''


def _get_json(url: str, params: dict) -> dict:
    try:
        query = urllib.parse.urlencode(params)
        request = urllib.request.Request(
            f'{url}?{query}',
            headers={'User-Agent': 'ProjectZomboidManager/1.0'},
        )
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            payload = json.loads(response.read().decode('utf-8', errors='replace'))
    except Exception as exc:  # noqa: BLE001 - optional external service
        logger.debug('Steam API request failed (%s)', type(exc).__name__)
        return {}
    return payload if isinstance(payload, dict) else {}


def _empty_profile(steamid: str) -> dict:
    return {
        'steamid': steamid,
        'persona_name': '',
        'avatar_url': '',
        'profile_url': f'https://steamcommunity.com/profiles/{steamid}',
        'state': 0,
        'state_label': PERSONA_STATES[0],
        'visibility': 0,
        'visibility_label': '',
        'vac_banned': False,
        'vac_count': 0,
        'vac_days': 0,
        'game_bans': 0,
        'community_banned': False,
        'economy_ban': '',
        'economy_label': '',
        'bans_available': False,
    }


def _decorate(base: dict, summary: dict, bans: dict) -> dict:
    out = dict(base)
    out.update({
        'persona_name': str(summary.get('personaname') or '').strip(),
        'avatar_url': str(
            summary.get('avatarfull')
            or summary.get('avatarmedium')
            or summary.get('avatar')
            or ''
        ).strip(),
        'profile_url': str(summary.get('profileurl') or base['profile_url']).strip(),
        'state': int(summary.get('personastate') or 0),
        'visibility': int(summary.get('communityvisibilitystate') or 0),
        'last_logoff': summary.get('lastlogoff'),
        'time_created': summary.get('timecreated'),
    })
    out['state_label'] = PERSONA_STATES.get(out['state'], PERSONA_STATES[0])
    out['visibility_label'] = VISIBILITY.get(out['visibility'], '')
    if bans:
        out.update({
            'vac_banned': bool(bans.get('VACBanned')),
            'vac_count': int(bans.get('NumberOfVACBans') or 0),
            'vac_days': int(bans.get('DaysSinceLastBan') or 0),
            'game_bans': int(bans.get('NumberOfGameBans') or 0),
            'community_banned': bool(bans.get('CommunityBanned')),
            'economy_ban': str(bans.get('EconomyBan') or '').lower(),
            'bans_available': True,
        })
        out['economy_label'] = ECONOMY_BANS.get(out['economy_ban'], out['economy_ban'])
    return out


def _get_xml(steamid: str) -> dict:
    """Public Steam Community profile XML (no API key needed)."""
    url = f'https://steamcommunity.com/profiles/{steamid}/?xml=1'
    try:
        request = urllib.request.Request(
            url, headers={'User-Agent': 'ProjectZomboidManager/1.0'},
        )
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            root = ET.fromstring(response.read())
    except Exception as exc:  # noqa: BLE001 - optional external service
        logger.debug('Steam profile XML failed (%s)', type(exc).__name__)
        return {}

    def text(tag: str) -> str:
        node = root.find(tag)
        return (node.text or '').strip() if node is not None else ''

    state = XML_STATES.get(text('onlineState').lower(), (0, PERSONA_STATES[0]))
    visibility = int(text('visibilityState') or 0)
    data = _empty_profile(steamid)
    data.update({
        'persona_name': text('steamID'),
        'avatar_url': text('avatarFull') or text('avatarMedium') or text('avatarIcon'),
        'state': state[0],
        'state_label': state[1],
        'visibility': visibility,
        'visibility_label': VISIBILITY.get(visibility, ''),
        # VAC/game ban details require the Web API; the public XML only has a
        # coarse flag, so we keep those fields unavailable without a key.
        'bans_available': False,
    })
    return data


def _fetch_xml_cached(steamid: str) -> tuple[str, dict]:
    data = _get_xml(steamid)
    if not data:
        data = _empty_profile(steamid)
        data['error'] = 'unavailable'
        ttl = ERROR_TTL
    else:
        ttl = CACHE_TTL
    _CACHE[('', steamid)] = (time.monotonic() + ttl, data)
    return steamid, data


def _cached(key: str, steamid: str) -> dict | None:
    entry = _CACHE.get((key, steamid))
    if entry is None:
        return None
    expires, data = entry
    if time.monotonic() >= expires:
        _CACHE.pop((key, steamid), None)
        return None
    return data


def lookup_many(steamids) -> dict[str, dict]:
    """Return public Steam data for the given SteamID64 values."""
    key = api_key()

    wanted: list[str] = []
    for value in steamids or []:
        steamid = _clean_id(value)
        if steamid and steamid not in wanted:
            wanted.append(steamid)
    if not wanted:
        return {}

    if not key:
        result: dict[str, dict] = {}
        missing: list[str] = []
        for steamid in wanted:
            cached = _cached('', steamid)
            if cached is not None:
                result[steamid] = cached
            else:
                missing.append(steamid)
        if missing:
            with ThreadPoolExecutor(max_workers=min(6, len(missing))) as pool:
                for steamid, data in pool.map(_fetch_xml_cached, missing):
                    result[steamid] = data
        return result

    result: dict[str, dict] = {}
    missing: list[str] = []
    for steamid in wanted:
        cached = _cached(key, steamid)
        if cached is not None:
            result[steamid] = cached
        else:
            missing.append(steamid)

    for offset in range(0, len(missing), MAX_IDS_PER_REQUEST):
        chunk = missing[offset:offset + MAX_IDS_PER_REQUEST]
        ids = ','.join(chunk)
        summaries = _get_json(SUMMARY_URL, {'key': key, 'steamids': ids})
        bans = _get_json(BANS_URL, {'key': key, 'steamids': ids})
        players = {
            str(item.get('steamid') or ''): item
            for item in (summaries.get('response', {}).get('players') or [])
        }
        ban_rows = {
            str(item.get('SteamId') or ''): item
            for item in (bans.get('players') or [])
        }
        now = time.monotonic()
        for steamid in chunk:
            data = _decorate(
                _empty_profile(steamid),
                players.get(steamid, {}),
                ban_rows.get(steamid, {}),
            )
            found = steamid in players or steamid in ban_rows
            if not found:
                data['error'] = 'unavailable'
            ttl = CACHE_TTL if found else ERROR_TTL
            _CACHE[(key, steamid)] = (now + ttl, data)
            result[steamid] = data
    return result


def lookup(steamid) -> dict:
    return lookup_many([steamid]).get(_clean_id(steamid), {})
