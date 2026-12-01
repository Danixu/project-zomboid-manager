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
        {'name': 'PUBLIC', 'label': 'Public server', 'kind': 'bool', 'help': 'Publish this server in the public in-game server list.'},
        {'name': 'DISPLAYNAME', 'label': 'Public name', 'kind': 'text',
         'help': 'Name shown publicly in the in-game server list (PublicName in server.ini). Not the server profile name.'},
        {'name': 'PUBLICDESCRIPTION', 'label': 'Public description', 'kind': 'text',
         'help': 'Description shown publicly in the in-game server list (PublicDescription in server.ini).'},
        {'name': 'IP', 'label': 'Listen interface', 'kind': 'ip', 'help': 'Network interface to listen on; "all interfaces" listens on every address.'},
        {'name': 'PORT', 'label': 'Game port', 'kind': 'number',
         'help': 'Main UDP port players connect to (DefaultPort in server.ini). Default 16261.'},
        {'name': 'UDPPORT', 'label': 'UDP port', 'kind': 'number',
         'help': 'Second UDP port (UDPPort in server.ini). Default 16262.'},
        {'name': 'STEAMPORT1', 'label': 'Steam port 1', 'kind': 'number',
         'help': 'First Steam port (SteamPort1 in server.ini); UDP/TCP. Used by Steam networking. Empty = default.'},
        {'name': 'STEAMPORT2', 'label': 'Steam port 2', 'kind': 'number',
         'help': 'Second Steam port (SteamPort2 in server.ini); UDP/TCP. Used by Steam networking. Empty = default.'},
        {'name': 'STEAMVAC', 'label': 'Steam VAC', 'kind': 'bool', 'help': 'Enable Steam VAC anti-cheat (SteamVAC in server.ini).'},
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
    'DISPLAYNAME': 'My PZ Server',
    'PUBLICDESCRIPTION': '',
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

# INI-only defaults aligned to a stock PZ `server.ini.example` (servertest.ini).
INI_DEFAULTS: dict[str, str] = {
    'PublicName': 'My PZ Server',
    'DefaultPort': '16261',
    'UDPPort': '16262',
    'Password': '',
    'RCONPassword': '',
    'Public': 'false',
    'SteamVAC': 'true',
    'Mods': '',
    'WorkshopItems': '',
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
    # server selection: SAVED choice (select_server / created profile) beats env
    saved_sel = _saved().get('SERVERNAME')
    if saved_sel:
        merged['SERVERNAME'] = saved_sel
    saved = _saved()
    # app-saved values that are NOT represented in the INI still apply:
    ini_fields = set(_INI_TO_FIELD.values())
    for k, v in saved.items():
        if k == 'SERVERNAME' or k not in ini_fields:
            merged[k] = v
    merged.update(_from_ini())  # ...but the actual INI wins for INI keys
    merged.update({k: _norm_bool(v) if _is_bool_field(k) else v for k, v in merged.items()})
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
    # Also persist INI-related keys to the PZ server INI (create it if missing).
    try:
        ini_source = {k: v for k, v in out.items() if k in INI_KEYS}
        write_server_ini(ini_source, servername=out.get('SERVERNAME') or None)
    except OSError:
        pass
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


# ---------------------------------------------------------------------------
# PZ server INI (e.g. <cache>/Server/<SERVERNAME>.ini)
# ---------------------------------------------------------------------------

# Our exposed field -> PZ INI key (only keys that live in the INI file).
INI_KEYS = {
    # Only keys that actually exist in a PZ server INI (see server.ini.example).
    'DISPLAYNAME': 'PublicName',
    'PORT': 'DefaultPort',
    'UDPPORT': 'UDPPort',
    'PASSWORD': 'Password',
    'RCONPASSWORD': 'RCONPassword',
    'PUBLIC': 'Public',
    'PUBLICDESCRIPTION': 'PublicDescription',
    'STEAMVAC': 'SteamVAC',
    'MOD_IDS': 'Mods',
    'WORKSHOP_IDS': 'WorkshopItems',
}
# PZ boolean INI keys are lowercase true/false
_INI_BOOL_KEYS = {'Public', 'SteamVAC'}
_INI_TO_FIELD = {v: k for k, v in INI_KEYS.items()}

# NOT in the PZ server INI; these are passed as CLI args / env instead:
#   SERVERNAME(-servername), STEAMVAC(-steamvac), COOP(-coop),
#   MODFOLDERS(-modfolders), NOSTEAM(-nosteam), SOFTRESET(-Dsoftreset)


def _from_ini() -> dict[str, str]:
    """Read existing PZ server INI -> our field names (for prefilling)."""
    ini = read_server_ini()
    out: dict[str, str] = {}
    for key, value in ini.items():
        field = _INI_TO_FIELD.get(key)
        if not field:
            continue
        if key in _INI_BOOL_KEYS:
            out[field] = '1' if value.strip().lower() == 'true' else '0'
        elif field == 'PUBLICDESCRIPTION':
            out[field] = value.replace('\\n', '\n')  # PZ `\n` -> show as multi-line in UI
        else:
            out[field] = value
    return out


def _cache_dir() -> Path:
    cache = os.environ.get('CACHEDIR') or _saved().get('CACHEDIR') or ''
    if cache:
        return Path(cache).expanduser()
    home = os.environ.get('HOMEDIR') or os.environ.get('HOME') or str(Path.home())
    return Path(home) / 'Zomboid'


def _saved() -> dict[str, str]:
    try:
        return {k: str(v) for k, v in json.loads(_path().read_text(encoding='utf-8')).items() if k in _ENV_NAMES}
    except (OSError, ValueError):
        return {}


def _app_overrides() -> dict[str, str]:
    """App-only saved prefs that are NOT PZ-INI keys (e.g. selection)."""
    try:
        return {k: str(v) for k, v in json.loads(_path().read_text(encoding='utf-8')).items() if k not in _ENV_NAMES}
    except (OSError, ValueError):
        return {}


def server_ini_path(servername: str | None = None) -> Path:
    name = (servername or _saved().get('SERVERNAME') or os.environ.get('SERVERNAME') or 'servertest')
    return _cache_dir() / 'Server' / f'{name}.ini'


def read_server_ini(servername: str | None = None) -> dict[str, str]:
    """Parse `key=value` lines from the PZ server INI (if it exists)."""
    path = server_ini_path(servername)
    data: dict[str, str] = {}
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return _factory_ini_example()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(('#', ';')) or '=' not in line:
            continue
        key, _, value = line.partition('=')
        data[key.strip()] = value.strip()
    return data


def _ini_bool(field: str, value: str) -> str:
    return 'true' if str(value).strip().lower() in ('1', 'true', 'yes', 'on') else 'false'


def write_server_ini(values: dict[str, str], servername: str | None = None) -> Path:
    """Create `<cache>/Server/<name>.ini` if needed + write our keys.

    Preserves unknown lines; updates known keys; appends missing ones.
    Empty string value -> key removed (PZ then uses its own default).
    """
    name = servername or values.get('SERVERNAME') or os.environ.get('SERVERNAME') or _saved().get('SERVERNAME') or 'servertest'
    path = server_ini_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)

    existing = read_server_ini(name)
    # map field -> ini key
    updates: dict[str, str] = {}
    for field, key in INI_KEYS.items():
        if field not in values:
            continue
        raw = (values.get(field) or '').strip()
        if raw == '':
            updates[key] = None  # remove key -> PZ default
            continue
        # INI is line-based: a literal newline would break it. PZ's
        # PublicDescription uses the two-character escape `\n` for line breaks
        # (ServerWelcomeMessage instead uses `<LINE>`); normalize newlines.
        raw = raw.replace('\r\n', '\n').replace('\r', '\n').replace('\n', '\\n')
        updates[key] = _ini_bool(field, raw) if key in _INI_BOOL_KEYS else raw

    # rewrite preserving order; remove keys marked None
    lines = path.read_text(encoding='utf-8', errors='replace').splitlines() if path.exists() else []
    out = []
    seen = set()
    for line in lines:
        s = line.strip()
        if s and not s.startswith(('#', ';')) and '=' in s:
            k = s.partition('=')[0].strip()
            if k in updates:
                seen.add(k)
                if updates[k] is None:
                    continue
                out.append(f'{k}={updates[k]}')
                continue
        out.append(line)
    for k, v in updates.items():
        if k not in seen and v is not None:
            out.append(f'{k}={v}')

    if not path.exists() and not lines:
        header = '# Project Zomboid server config (created by Project Zomboid Manager)\n'
    else:
        header = ''
    path.write_text(header + '\n'.join(out).rstrip('\n') + '\n', encoding='utf-8')
    return path


def _factory_ini_example() -> dict[str, str]:
    """Bundled `server.ini.example` (project root) as INI-default source."""
    from django.conf import settings as _s
    candidates = [
        Path(_s.BASE_DIR).parent / 'server.ini.example',
        Path(_s.BASE_DIR) / 'server.ini.example',
    ]
    for path in candidates:
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        data: dict[str, str] = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith(('#', ';')) or '=' not in line:
                continue
            k, _, v = line.partition('=')
            data[k.strip()] = v.strip()
        if data:
            return data
    return {}


def list_server_inis() -> list[str]:
    """Names of PZ server INIs available in `<cache>/Server/` (+ current)."""
    server_dir = _cache_dir() / 'Server'
    names: list[str] = []
    try:
        for path in sorted(server_dir.glob('*.ini')):
            names.append(path.stem)
    except OSError:
        pass
    current = (os.environ.get('SERVERNAME') or _saved().get('SERVERNAME') or 'servertest')
    if current and current not in names:
        names.append(current)
    return names


def select_server(name: str) -> None:
    """Remember which server INI to use (saved JSON SERVERNAME)."""
    safe = ''.join(ch for ch in name if ch.isalnum() or ch in ('-', '_', '.')).strip('.-_') or 'servertest'
    saved = _saved()
    saved['SERVERNAME'] = safe
    try:
        _path().write_text(json.dumps(saved, indent=2, sort_keys=True), encoding='utf-8')
    except OSError:
        pass


def list_network_ips() -> list[str]:
    """Best-effort list of local IPv4 addresses for the listen-IP combobox.

    Always includes `0.0.0.0` (all interfaces) + `127.0.0.1` (localhost).
    """
    import socket
    ips: set[str] = set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_STREAM):
            ips.add(info[4][0])
    except OSError:
        pass
    # also pull from interface names where supported (no external deps)
    try:
        for _idx, name in socket.if_nameindex():
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                import fcntl, struct
                packed = fcntl.ioctl(sock.fileno(), 0x8915, struct.pack('256s', name[:15].encode()))
                ips.add(socket.inet_ntoa(packed[20:24]))
                sock.close()
            except OSError:
                continue
    except (OSError, AttributeError):
        pass
    result = sorted(ip for ip in ips if not ip.startswith('127.'))
    return ['127.0.0.1', *result]
