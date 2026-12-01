"""Structured PZ server configuration (persisted JSON), applied on restart.

Django-app layer ON TOP of the base image. Values map to the base-image env
vars (read by danixu86 `entry.sh`) AND/OR `start-server.sh` CLI args. We do
NOT rewrite PZ's own `*.ini`. Empty string = unset (PZ default / keep file).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from django.conf import settings

CONFIG_PATH = 'pz-server-config.json'

# field: (label, section, kind, env_name, cli_arg, help)
# kind in {text,number,bool,select}
SECTIONS: list[tuple[str, list[dict]]] = [
    ('Server & network', [
        {'name': 'SERVERNAME', 'label': 'Server name', 'kind': 'text',
         'help': 'Multiple instances; NOT for display. No spaces/special chars; admin may fail.'},
        {'name': 'DISPLAYNAME', 'label': 'Display name', 'kind': 'text',
         'help': 'Name shown in the server browser.'},
        {'name': 'IP', 'label': 'Listen IP', 'kind': 'text', 'help': 'Interface IP; empty = all.'},
        {'name': 'PORT', 'label': 'Game port', 'kind': 'number', 'help': 'DefaultPort UDP; default 16261.'},
        {'name': 'UDPPORT', 'label': 'UDP port 2', 'kind': 'number', 'help': 'Direct-connection UDPPort; default 16262 (INI).'},
        {'name': 'STEAMPORT1', 'label': 'Steam port 1', 'kind': 'number'},
        {'name': 'STEAMPORT2', 'label': 'Steam port 2', 'kind': 'number'},
        {'name': 'PUBLIC', 'label': 'Public listing', 'kind': 'bool', 'help': 'Show on in-game browser.'},
        {'name': 'STEAMVAC', 'label': 'Steam VAC', 'kind': 'bool'},
        {'name': 'NOSTEAM', 'label': 'No Steam', 'kind': 'bool', 'help': 'Allow non-Steam clients.'},
        {'name': 'COOP', 'label': 'Coop', 'kind': 'bool', 'help': 'Coop instead of dedicated.'},
    ]),
    ('Admin & access', [
        {'name': 'ADMINUSERNAME', 'label': 'Admin username', 'kind': 'text', 'help': 'Default admin.'},
        {'name': 'ADMINPASSWORD', 'label': 'Admin password', 'kind': 'text', 'help': 'Mandatory first start; avoid logging.'},
        {'name': 'PASSWORD', 'label': 'Server password', 'kind': 'text', 'help': 'Join password.'},
        {'name': 'RCONPASSWORD', 'label': 'RCON password', 'kind': 'text', 'help': 'Must be secure.'},
    ]),
    ('Memory', [
        {'name': 'MIN_MEMORY', 'label': 'Min memory', 'kind': 'text', 'help': '-Xms, e.g. 2048m.'},
        {'name': 'MAX_MEMORY', 'label': 'Max memory', 'kind': 'text', 'help': '-Xmx, e.g. 4096m.'},
    ]),
    ('Preset & mods', [
        {'name': 'SERVERPRESET', 'label': 'Server preset', 'kind': 'text',
         'help': 'Apocalypse, Beginner, Builder, FirstWeek, SixMonthsLater, Survival, Survivor.'},
        {'name': 'SERVERPRESETREPLACE', 'label': 'Replace preset', 'kind': 'bool'},
        {'name': 'MODFOLDERS', 'label': 'Mod folders', 'kind': 'text', 'help': 'workshop,steam,mods.'},
        {'name': 'WORKSHOP_IDS', 'label': 'Workshop IDs', 'kind': 'text', 'help': ';-separated. Empty clears.'},
        {'name': 'MOD_IDS', 'label': 'Mod IDs', 'kind': 'text', 'help': ';-separated. B42 prepend with backslashes. Empty clears.'},
        {'name': 'SELF_MANAGED_MODS', 'label': 'Self-managed mods', 'kind': 'bool'},
    ]),
    ('Data & misc', [
        {'name': 'CACHEDIR', 'label': 'Cache dir', 'kind': 'text', 'help': 'Data folder; persist!'},
        {'name': 'LANG', 'label': 'Language', 'kind': 'text', 'help': 'e.g. en_US.UTF-8, es_ES.UTF-8.'},
        {'name': 'DEBUG', 'label': 'Debug', 'kind': 'bool'},
        {'name': 'FORCEUPDATE', 'label': 'Force update', 'kind': 'bool'},
        {'name': 'FORCESTEAMCLIENTSOUPDATE', 'label': 'Force steamclient update', 'kind': 'bool'},
        {'name': 'SOFTRESET', 'label': 'Soft reset', 'kind': 'bool', 'help': 'Reset world items/zombies on start.'},
    ]),
]

# Factory defaults (used when neither saved JSON nor environment set a key).
# Mirrors the danixu86 .env.template / `entry.sh` defaults for our exposed keys.
DEFAULTS: dict[str, str] = {
    # Server & network
    'SERVERNAME': 'servertest',
    'DISPLAYNAME': '',
    'IP': '',
    'PORT': '16261',
    'UDPPORT': '16262',
    'STEAMPORT1': '',
    'STEAMPORT2': '',
    'PUBLIC': '0',
    'STEAMVAC': '1',
    'NOSTEAM': '0',
    'COOP': '0',
    # Admin & access
    'ADMINUSERNAME': 'admin',
    'ADMINPASSWORD': '',
    'PASSWORD': '',
    'RCONPASSWORD': '',
    # Memory
    'MIN_MEMORY': '2048m',
    'MAX_MEMORY': '2048m',
    # Preset & mods
    'SERVERPRESET': '',
    'SERVERPRESETREPLACE': '0',
    'MODFOLDERS': 'workshop,steam,mods',
    'WORKSHOP_IDS': '',
    'MOD_IDS': '',
    'SELF_MANAGED_MODS': '0',
    # Data & misc
    'CACHEDIR': '',
    'LANG': 'en_US.UTF-8',
    'DEBUG': '0',
    'FORCEUPDATE': '0',
    'FORCESTEAMCLIENTSOUPDATE': '0',
    'SOFTRESET': '0',
}


# Env names consumed by danixu86 `entry.sh` (subset that we expose + relevant).
_ENV_NAMES = {f['name'] for _sec, fields in SECTIONS for f in fields}


def _path() -> Path:
    base = Path(getattr(settings, 'PZ_RUN_DIR', None) or Path(settings.BASE_DIR) / 'run')
    base.mkdir(parents=True, exist_ok=True)
    return base / CONFIG_PATH


def defaults() -> dict[str, str]:
    """Factory defaults so the page shows sensible values, not empty boxes.

    Priority in `load`: saved JSON > environment (.env / `os.environ`,
    e.g. danixu86 `PORT`/`MEMORY`/`SERVERNAME`...) > these defaults.
    """
    return dict(DEFAULTS)


def _is_bool_field(name: str) -> bool:
    for _sec, fields in SECTIONS:
        for f in fields:
            if f['name'] == name:
                return f['kind'] == 'bool'
    return False


def _norm_bool(v: str) -> str:
    """Normalize truthy/falsy env strings to '1'/'0' for checkboxes."""
    return '1' if str(v).strip().lower() in ('1', 'true', 'yes', 'on') else '0'


def _from_env() -> dict[str, str]:
    out = {}
    for name in _ENV_NAMES:
        val = os.environ.get(name)
        if val is not None and val != '':
            out[name] = val
    return out


def load() -> dict[str, str]:
    """Defaults <- env <- saved JSON (saved wins)."""
    merged = defaults()
    merged.update(_from_env())
    merged.update({k: _norm_bool(v) if _is_bool_field(k) else v for k, v in merged.items()})
    try:
        data = json.loads(_path().read_text(encoding='utf-8'))
        merged.update({k: str(v) for k, v in data.items() if k in _ENV_NAMES})
    except (OSError, ValueError):
        pass
    return merged


def save(post) -> dict[str, str]:
    """Persist known fields from POST; checkbox bools default false."""
    current = load()
    out: dict[str, str] = {}
    for _sec, fields in SECTIONS:
        for f in fields:
            name = f['name']
            if f['kind'] == 'bool':
                out[name] = '1' if (post.get(name) in ('1', 'on', 'true', 'True')) else '0'
            else:
                val = (post.get(name) or '').strip()
                if val:
                    out[name] = val
    path = _path()
    path.write_text(json.dumps(out, indent=2, sort_keys=True), encoding='utf-8')
    return out


def env() -> dict[str, str]:
    """Env overrides for the PZ subprocess (only set keys)."""
    data = load()
    # booleans: pass explicit 1/0 only if user set them; '0' still meaningful
    return {k: v for k, v in data.items() if v != ''}


def cli_args() -> list[str]:
    """CLI args appended to the PZ launcher.

    Best path is env + danixu86 `entry.sh`; but the image's real
    `start-server.sh` execs `ProjectZomboid64 "$@"` and does NOT read these
    envs, so we ALSO emit the matching CLI args for those keys. This makes
    the settings work with a plain `start-server.sh`, an `entry.sh`, or a
    custom wrapper (extra args are harmless duplicates where env is used).
    """
    data = load()
    args: list[str] = []
    # command-line-capable keys (ProjectZomboid64 / PZ dedicated server)
    def add(flag, key):
        if data.get(key):
            args.extend([flag, data[key]])
    add('-port', 'PORT')
    add('-servername', 'SERVERNAME')
    add('-adminusername', 'ADMINUSERNAME')
    add('-adminpassword', 'ADMINPASSWORD')
    add('-cachedir', 'CACHEDIR')
    add('-modfolders', 'MODFOLDERS')
    add('-steamport1', 'STEAMPORT1')
    add('-steamport2', 'STEAMPORT2')
    if data.get('IP'):
        args.extend([data['IP'], '-ip', data['IP']])
    if data.get('STEAMVAC', '').lower() in ('0', '1', 'true', 'false'):
        args.extend(['-steamvac', data['STEAMVAC'].lower() in ('1', 'true') and 'true' or 'false'])
    # boolean flags
    def flag(flagname, key, truthy=('1', 'true')):
        if data.get(key, '').lower() in truthy:
            args.append(flagname)
    flag('-nosteam', 'NOSTEAM')
    flag('-coop', 'COOP')
    flag('-debug', 'DEBUG')
    flag('-Dsoftreset', 'SOFTRESET')
    # memory -> -Xms (MIN_MEMORY) + -Xmx (MAX_MEMORY); also mirrored in env
    # for `entry.sh`. Keep them equal if you prefer no heap-resize stutter.
    xms, xmx = data.get('MIN_MEMORY'), data.get('MAX_MEMORY')
    if xms and xmx:
        args.extend([f'-Xms{xms}', f'-Xmx{xmx}'])
    elif xmx:
        args.append(f'-Xmx{xmx}')
    elif xms:
        args.append(f'-Xms{xms}')
    return args
