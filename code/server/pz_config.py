"""Structured PZ server configuration (persisted in app DB + PZ INI), applied on restart.

Django-app layer ON TOP of the base image. `_ENV_NAMES` options are app-level
`ServerProfile`/`AppSetting`, NOT read from `.env`. Applied on restart via
`_config_env()` (env; `_ENV_NAMES` popped + re-injected), `cli_args()` (CLI),
AND known `INI_KEYS` written to `<cache>/Server/<NAME>.ini`
(`write_server_ini` + `_ensure_server_ini`). PZ reads own `*.ini`. NOT base
`entry.sh` (`ENTRYPOINT []`). Empty string = unset (PZ default / keep file).
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import string
import sys
from pathlib import Path

from django.conf import settings
from django.db import DatabaseError

logger = logging.getLogger(__name__)

_DB_NOT_MIGRATED_MARKERS = (
    'no such table',
    'does not exist',
    "doesn't exist",
    'unknown table',
)


def _log_db_read_error(message: str, exc: DatabaseError, *args) -> None:
    """Missing tables before migrate are expected; other DB errors are not."""
    text = str(exc).lower()
    level = (
        logging.DEBUG
        if any(marker in text for marker in _DB_NOT_MIGRATED_MARKERS)
        else logging.WARNING
    )
    logger.log(level, message, *args, exc_info=True)


# field: (label, section, kind, env_name, cli_arg, help)
# kind in {text,number,bool,select,ip,locale}
SECTIONS: list[tuple[str, list[dict]]] = [('Public access',
  [{'name': 'PUBLIC',
    'label': 'Public server',
    'kind': 'bool',
    'help': 'Show this server in the public in-game server list.'},
   {'name': 'DISPLAYNAME',
    'label': 'Public name',
    'kind': 'text',
    'help': 'Name shown publicly in the in-game server list (PublicName in server.ini). Not the server profile name.'},
   {'name': 'PUBLICDESCRIPTION',
    'label': 'Public description',
    'kind': 'text',
    'help': 'Description shown publicly in the in-game server list (PublicDescription in server.ini). Newlines are '
            'allowed.'}]),
 ('Memory',
  [{'name': 'MIN_MEMORY', 'label': 'Min memory', 'kind': 'text', 'help': '-Xms initial heap, e.g. 2048m.'},
   {'name': 'MAX_MEMORY', 'label': 'Max memory', 'kind': 'text', 'help': '-Xmx max heap, e.g. 4096m.'}]),
 ('Server & network',
  [{'name': 'SERVERNAME',
    'label': 'Server profile',
    'kind': 'text',
    'help': 'Server profile name used as the PZ server name. Lowercase letters, numbers, dashes or underscores; no '
            'spaces or special characters.'},
   {'name': 'IP',
    'label': 'Listen interface',
    'kind': 'ip',
    'help': 'Network interface to listen on; "all interfaces" listens on every address.'},
   {'name': 'PORT',
    'label': 'Game port',
    'kind': 'number',
    'help': 'Main UDP port players connect to (DefaultPort in server.ini). Default 16261.'},
   {'name': 'UDPPORT',
    'label': 'UDP port',
    'kind': 'number',
    'help': 'Second UDP port (UDPPort in server.ini). Default 16262.'},
   {'name': 'STEAMPORT1',
    'label': 'Steam port 1',
    'kind': 'number',
    'help': 'First Steam port (SteamPort1 in server.ini); UDP/TCP. Used by Steam networking. Empty = default.'},
   {'name': 'STEAMPORT2',
    'label': 'Steam port 2',
    'kind': 'number',
    'help': 'Second Steam port (SteamPort2 in server.ini); UDP/TCP. Used by Steam networking. Empty = default.'}]),
 ('Admin & access',
  [{'name': 'ADMINUSERNAME',
    'label': 'Admin username',
    'kind': 'text',
    'help': 'Username of the server admin (applied on first start).'},
   {'name': 'ADMINPASSWORD',
    'label': 'Admin password',
    'kind': 'text',
    'help': 'Admin password for the first start; keep it safe.'},
   {'name': 'PASSWORD',
    'label': 'Server password',
    'kind': 'text',
    'help': 'Password players need to join the server; empty = open access.'},
   {'name': 'RCONPASSWORD',
    'label': 'RCON password',
    'kind': 'text',
    'help': 'Remote console (RCON) password; use a strong value.'}]),
 ('Presets',
  [{'name': 'SERVERPRESETREPLACE',
    'label': 'Replace preset',
    'kind': 'bool',
    'help': 'Replace the world with this preset instead of adding it.'},
   {'name': 'SERVERPRESET',
    'label': 'Server preset',
    'kind': 'text',
    'help': 'World preset to copy into this profile.'}]),
 ('Mods',
  [{'name': 'SELF_MANAGED_MODS',
    'label': 'Self-managed mods',
    'kind': 'bool',
    'help': 'Load mods from the server mods folder without Steam Workshop.'},
   {'name': 'MODFOLDERS',
    'label': 'Mod folders',
    'kind': 'text',
    'help': 'Mod folders to load, e.g. workshop,steam,mods.'},
   {'name': 'WORKSHOP_IDS',
    'label': 'Workshop IDs',
    'kind': 'text',
    'help': ';-separated Steam Workshop item IDs; empty clears.'},
   {'name': 'MOD_IDS',
    'label': 'Mod IDs',
    'kind': 'text',
    'help': ';-separated mod IDs; B42 backslashes are added automatically; empty clears.'}]),
 ('Updates',
  [{'name': 'STEAMAPPBRANCH',
    'label': 'Update branch',
    'kind': 'select',
    'choices': [{'value': 'public', 'label': 'Public'}, {'value': 'pre-release', 'label': 'pre-release'}],
    'help': 'Steam update branch; empty = public, or a pre-release branch (e.g. pre-release).'},
   {'name': 'FORCEUPDATE',
    'label': 'Force update',
    'kind': 'bool',
    'help': 'Force Steam update of the server on start.'},
   {'name': 'FORCESTEAMCLIENTSOUPDATE',
    'label': 'Force steamclient update',
    'kind': 'bool',
    'help': 'Force a Steam client update on start.'}]),
 ('Language',
  [{'name': 'LANG',
    'label': 'Language',
    'kind': 'locale',
    'help': 'Server language. Lists the languages supported by Project Zomboid whose locale is generated in this image/container.'}]),
 ('Other settings',
  [{'name': 'STEAMVAC',
    'label': 'Steam VAC',
    'kind': 'bool',
    'help': 'Enable Steam VAC anti-cheat (SteamVAC in server.ini).'},
   {'name': 'NOSTEAM', 'label': 'No Steam', 'kind': 'bool', 'help': 'Allow non-Steam clients.'},
   {'name': 'COOP', 'label': 'Coop', 'kind': 'bool', 'help': 'Run a cooperative server instead of a dedicated one.'},
   {'name': 'DEBUG', 'label': 'Debug', 'kind': 'bool', 'help': 'Enable debug logging for the server.'},
   {'name': 'SOFTRESET', 'label': 'Soft reset', 'kind': 'bool', 'help': 'Reset world items and zombies on start.'}])]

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
    'STEAMAPPBRANCH': 'public',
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

# Fields that must always have a value. Optional by design:
# DISPLAYNAME/PUBLICDESCRIPTION (only relevant for public servers),
# PASSWORD (open server), IP (all interfaces), STEAMPORT1/2, SERVERPRESET,
# MODFOLDERS, WORKSHOP_IDS and MOD_IDS.
REQUIRED_FIELDS = frozenset({
    'SERVERNAME',
    'ADMINUSERNAME',
    'ADMINPASSWORD',
    'RCONPASSWORD',
    'PORT',
    'UDPPORT',
    'MIN_MEMORY',
    'MAX_MEMORY',
    'LANG',
})

_PORT_FIELDS = ('PORT', 'UDPPORT')
_MEMORY_FIELDS = ('MIN_MEMORY', 'MAX_MEMORY')
_SERVERNAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')


class ConfigValidationError(Exception):
    """Raised by ``save()`` when one or more required values are invalid."""

    def __init__(self, errors: dict[str, str]):
        super().__init__('; '.join(f'{name}: {message}' for name, message in errors.items()))
        self.errors = dict(errors)


def _memory_mb(value: str) -> int | None:
    match = re.fullmatch(r'(\d+)([mMgG])', value or '')
    if not match:
        return None
    amount = int(match.group(1))
    return amount * (1024 if match.group(2).lower() == 'g' else 1)


def validate(post) -> dict[str, str]:
    """Return ``{field: message}`` for required/invalid settings."""
    errors: dict[str, str] = {}
    values: dict[str, str] = {}
    for name in REQUIRED_FIELDS:
        raw = (post.get(name) or '').strip()
        values[name] = raw
        if not raw:
            errors[name] = 'This field is required.'

    server = values.get('SERVERNAME', '')
    if server and ('..' in server or not _SERVERNAME_RE.fullmatch(server)):
        errors['SERVERNAME'] = 'Enter a valid server profile name.'

    for name in _PORT_FIELDS:
        raw = values.get(name, '')
        if not raw or name in errors:
            continue
        if not raw.isdigit() or not (1 <= int(raw) <= 65535):
            errors[name] = 'Enter a valid port (1-65535).'

    memory_mb: dict[str, int] = {}
    for name in _MEMORY_FIELDS:
        raw = values.get(name, '')
        if not raw or name in errors:
            continue
        parsed = _memory_mb(raw)
        if parsed is None:
            errors[name] = 'Use a value like 2048m or 2g.'
        else:
            memory_mb[name] = parsed
    if (
        'MIN_MEMORY' in memory_mb and 'MAX_MEMORY' in memory_mb
        and memory_mb['MIN_MEMORY'] > memory_mb['MAX_MEMORY']
    ):
        errors['MAX_MEMORY'] = 'Max memory must be greater than or equal to min memory.'

    return errors


def defaults() -> dict[str, str]:
    """Factory defaults so the page shows sensible values, not empty boxes.

    `load()` order: DEFAULTS <- saved app-DB (`ServerProfile`) <- PZ INI.
    `os.environ` is NOT merged for `_ENV_NAMES`; `_setting` (app-level
    `PZ_*`) is separate. No `MEMORY`.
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


def load(servername: str | None = None) -> dict[str, str]:
    """Defaults <- saved (DB, persisted independently of env; saved wins).

    Environment variables are NOT merged for these options: they are set in the
    control panel and persisted in the DB (per server profile / app-level).

    `servername` allows previewing a profile in the settings page without
    making it the selected one. Only saving the form changes the selection.
    """
    merged = defaults()
    # server selection: SAVED choice, or the profile being previewed
    saved = _saved(servername)
    sel = (servername or saved.get('SERVERNAME') or selected_profile_name() or '').strip()
    if sel:
        merged['SERVERNAME'] = sel
    # app-saved values that are NOT represented in the INI still apply:
    ini_fields = set(_INI_TO_FIELD.values())
    for k, v in saved.items():
        if k == 'SERVERNAME' or k not in ini_fields:
            merged[k] = v
    merged.update(_from_ini(sel))  # ...but the actual INI wins for INI keys
    # per-profile saved app-level options (not INI keys) for the shown server
    if sel:
        prof = profile(sel)
        for k, v in prof.items():
            if k not in ini_fields or k not in merged or not merged.get(k):
                merged[k] = v
        merged.update(_from_ini(sel))  # INI still wins for INI keys
    merged.update({k: _norm_bool(v) if _is_bool_field(k) else v for k, v in merged.items()})
    return merged


def save(post) -> dict[str, str]:
    """Persist known fields from POST; checkbox bools default false."""
    errors = validate(post)
    if errors:
        raise ConfigValidationError(errors)
    out: dict[str, str] = {}
    for _sec, fields in SECTIONS:
        for f in fields:
            name = f['name']
            if f['kind'] == 'bool':
                out[name] = '1' if (post.get(name) in ('1', 'on', 'true', 'True')) else '0'
            else:
                val = (post.get(name) or '').strip()
                if name == 'MOD_IDS' and val:
                    val = ';'.join(normalize_mod_ids(val))
                if val:
                    out[name] = val
    # All options are tied to this server profile (keyed by SERVERNAME).
    name = out.get('SERVERNAME') or _saved().get('SERVERNAME') or 'servertest'
    _write_profile(name, out)
    # Also persist INI-related keys to the PZ server INI (create it if missing).
    try:
        ini_source = {k: v for k, v in out.items() if k in INI_KEYS}
        write_server_ini(ini_source, servername=name)
    except OSError:
        pass
    # mark this profile as the selected one
    _select_only(name)
    # A profile is not usable without admin/RCON credentials. Generate them
    # if the form left those fields empty (or for a brand-new profile).
    try:
        ensure_profile_secrets(name)
    except Exception:  # noqa: BLE001 - saving the rest must still succeed
        logger.exception('Could not ensure secrets for server profile %s', name)
    return out


def env() -> dict[str, str]:
    """Env overrides for the PZ subprocess (only set keys)."""
    data = load()
    # booleans: pass explicit 1/0 only if user set them; '0' still meaningful
    out = {k: v for k, v in data.items() if v != ''}
    if out.get('MOD_IDS'):
        out['MOD_IDS'] = format_mod_ids(out['MOD_IDS'])
    return out


def jvm_args(servername: str | None = None) -> list[str]:
    """JVM arguments; they MUST appear before the ``--`` separator.

    Mirrors the JVM section of the base image's entry.sh: memory and
    ``-Dsoftreset``.
    """
    data = load(servername)
    args: list[str] = []
    xms, xmx = data.get('MIN_MEMORY'), data.get('MAX_MEMORY')
    if xms and xmx:
        args.extend([f'-Xms{xms}', f'-Xmx{xmx}'])
    elif xmx:
        args.append(f'-Xmx{xmx}')
    elif xms:
        args.append(f'-Xms{xms}')
    if data.get('SOFTRESET', '').lower() in ('1', 'true'):
        args.append('-Dsoftreset')
    try:
        if app_flag('PZ_PROMETHEUS_ENABLED', default=False):
            port = str(app_setting('PZ_PROMETHEUS_PORT', '9000') or '9000').strip()
            host = str(app_setting('PZ_PROMETHEUS_HOST', '127.0.0.1') or '127.0.0.1').strip()
            if not port.isdigit() or not (0 < int(port) < 65536):
                port = '9000'
            if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,64}', host or ''):
                host = '127.0.0.1'
            args.extend([
                f'-DprometheusPort={port}',
                f'-DprometheusHost={host}',
            ])
    except (TypeError, ValueError) as exc:
        logger.warning('Ignoring invalid Prometheus JVM options: %s', exc)
    return args


def game_args(servername: str | None = None) -> list[str]:
    """Game/server arguments; they MUST appear after the ``--`` separator."""
    data = load(servername)
    args: list[str] = []
    # command-line-capable keys (ProjectZomboid64 / PZ dedicated server)
    def add(flag, key):
        if data.get(key):
            args.extend([flag, data[key]])
    add('-port', 'PORT')
    add('-servername', 'SERVERNAME')
    add('-adminusername', 'ADMINUSERNAME')
    add('-adminpassword', 'ADMINPASSWORD')
    cache_dir = app_setting('CACHEDIR', '').strip()
    if cache_dir:
        args.extend(['-cachedir', cache_dir])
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
    return args


def cli_args(servername: str | None = None, extra: list[str] | None = None) -> list[str]:
    """Full PZ argv: JVM args, ``--``, extra game args, configured game args.

    ``extra`` is typically ``PZ_SERVER_ARGS``; it is treated as game arguments
    (after ``--``). The separator is critical: everything before it is parsed
    by the JVM, everything after it by Project Zomboid.
    """
    return jvm_args(servername) + ['--'] + list(extra or []) + game_args(servername)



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


def _from_ini(servername: str | None = None) -> dict[str, str]:
    """Read existing PZ server INI -> our field names (for prefilling)."""
    ini = read_server_ini(servername)
    out: dict[str, str] = {}
    for key, value in ini.items():
        field = _INI_TO_FIELD.get(key)
        if not field:
            continue
        if key in _INI_BOOL_KEYS:
            out[field] = '1' if value.strip().lower() == 'true' else '0'
        elif field == 'PUBLICDESCRIPTION':
            out[field] = value.replace('\\n', '\n')  # PZ `\n` -> show as multi-line in UI
        elif field == 'MOD_IDS':
            out[field] = ';'.join(normalize_mod_ids(value))
        else:
            out[field] = value
    return out


def _cache_dir() -> Path:
    cache = app_setting('CACHEDIR', '') or ''
    if cache:
        return Path(cache).expanduser()
    home = os.environ.get('HOMEDIR') or os.environ.get('HOME') or str(Path.home())
    return Path(home) / 'Zomboid'


def _saved(servername: str | None = None) -> dict[str, str]:
    """Saved app-level prefs for a server profile (from DB).

    Defaults to the SELECTED profile. Pass `servername` to read another
    profile for preview purposes without changing the selection.

    DB-backed (not disk JSON) so it persists across containers / read-only
    filesystems / HA. Falls back to {} before migration / on error.
    """
    try:
        from django.db import transaction

        from .models import ServerProfile
        with transaction.atomic():
            if servername:
                prof = ServerProfile.objects.filter(name=servername).first()
            else:
                prof = _selected_profile()
            if prof is None:
                return {}
            data = dict(prof.settings or {})
    except DatabaseError as exc:
        _log_db_read_error(
            'Could not load saved settings for profile %s',
            exc,
            servername or '(selected)',
        )
        return {}
    out = {k: str(v) for k, v in data.items() if k in _ENV_NAMES}
    out['SERVERNAME'] = prof.name
    return out




def list_server_inis(current: str | None = None) -> list[str]:
    """Names of PZ server INIs available in `<cache>/Server/` (+ current)."""
    server_dir = _cache_dir() / 'Server'
    names: list[str] = []
    try:
        for path in sorted(server_dir.glob('*.ini')):
            names.append(path.stem)
    except OSError:
        pass
    preview = (current or '').strip()
    selected = (_saved().get('SERVERNAME') or '').strip()
    # Keep both the previewed and the saved profile selectable.
    for name in (preview or selected or 'servertest', selected):
        if name and name not in names:
            names.append(name)
    return names


def server_install_dir() -> Path | None:
    """PZ install directory used for presets, or None if unknown.

    Mirrors the lookup used by the launcher: ``STEAMAPPDIR`` first, then the
    app-level ``PZ_SERVER_DIR`` setting / environment variable.
    """
    base = (
        os.environ.get('STEAMAPPDIR')
        or os.environ.get('PZ_SERVER_DIR')
        or app_setting('PZ_SERVER_DIR', '')
        or ''
    )
    return Path(base).expanduser() if base else None


def list_server_presets(servername: str | None = None) -> list[str]:
    """Names of PZ world presets available locally.

    Scans `<install>/media/lua/shared/Sandbox/*.lua` (same dir the base
    image's bash uses) and returns the file stems as preset names.
    """
    install = server_install_dir()
    sandbox_dir = install / 'media' / 'lua' / 'shared' / 'Sandbox' if install else None
    names: list[str] = []
    if sandbox_dir is not None:
        try:
            for path in sorted(sandbox_dir.glob('*.lua')):
                names.append(path.stem)
        except OSError:
            pass
    current = _saved(servername).get('SERVERPRESET') or ''
    if current and current not in names:
        names.append(current)
    return names


_PRESET_NAME_RE = re.compile(r'[A-Za-z0-9_. -]+')


def apply_server_preset(servername: str | None = None) -> bool:
    """Copy the selected Sandbox preset into the server profile.

    Mirrors the base image's ``entry.sh``: the preset is copied to
    ``<cache>/Server/<name>_SandboxVars.lua`` when that file does not exist or
    when ``SERVERPRESETREPLACE`` is armed. The first ``return`` line is
    rewritten to ``SandboxVars = {``, line endings are normalised to LF and
    the file mode is set to 644 — all with Python, no external tools.

    Returns False when a configured preset is invalid/missing or cannot be
    written, so the caller can abort the start (as ``entry.sh`` does).
    """
    data = load(servername)
    preset = str(data.get('SERVERPRESET') or '').strip()
    if not preset:
        return True
    if not _PRESET_NAME_RE.fullmatch(preset) or preset in ('.', '..'):
        logger.error('Invalid SERVERPRESET %r; refusing to copy it.', preset)
        return False

    name = (servername or data.get('SERVERNAME') or 'servertest').strip() or 'servertest'
    dest = _cache_dir() / 'Server' / f'{name}_SandboxVars.lua'
    replace = str(data.get('SERVERPRESETREPLACE') or '').strip().lower() in ('1', 'true')

    install = server_install_dir()
    source = (
        install / 'media' / 'lua' / 'shared' / 'Sandbox' / f'{preset}.lua'
        if install is not None else None
    )
    # Validate the configured preset even when the world already exists.
    if source is not None and not source.is_file():
        logger.error(
            'SERVERPRESET=%s does not exist at %s; aborting PZ start.', preset, source
        )
        return False

    if dest.exists() and not replace:
        return True
    if source is None:
        logger.error('SERVERPRESET=%s is set but the PZ install dir is unknown.', preset)
        return False

    try:
        raw = source.read_bytes()
        # dos2unix equivalent: CRLF and lone CR -> LF.
        raw = raw.replace(b'\r\n', b'\n').replace(b'\r', b'\n')
        lines = raw.split(b'\n')
        if lines and lines[0].lstrip().startswith(b'return'):
            indent = lines[0][:len(lines[0]) - len(lines[0].lstrip())]
            lines[0] = indent + b'SandboxVars = {'
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b'\n'.join(lines))
        dest.chmod(0o644)
    except OSError as exc:
        logger.error('Could not apply SERVERPRESET=%s to %s: %s', preset, dest, exc)
        return False

    logger.info('Applied world preset %s -> %s', preset, dest)
    return True


# ---------------------------------------------------------------------------
# Workshop maps + spawn regions (equivalent of the base image's search_folder.sh)
# ---------------------------------------------------------------------------

WORKSHOP_APP_ID = '108600'
BASE_MAP = 'Muldraugh, KY'
_MAP_NAME_RE = re.compile(r'[^;\r\n"\\]+')


def workshop_content_dir() -> Path | None:
    """Workshop content directory to scan for maps, or None if unknown."""
    install = server_install_dir()
    if install is None:
        return None
    return install / 'steamapps' / 'workshop' / 'content' / WORKSHOP_APP_ID


def _iter_mod_map_dirs(content_dir: Path):
    """Yield ``(map_name, source_dir)`` for every map shipped by workshop mods.

    Mirrors ``search_folder.sh``: ``<content>/<item>/mods/<mod>/media/maps/*``.
    Directories are scanned in sorted order for deterministic results.
    """
    try:
        items = sorted(p for p in content_dir.iterdir() if p.is_dir())
    except OSError:
        return
    for item in items:
        mods_dir = item / 'mods'
        if not mods_dir.is_dir():
            continue
        try:
            mods = sorted(p for p in mods_dir.iterdir() if p.is_dir())
        except OSError:
            continue
        for mod in mods:
            maps_dir = mod / 'media' / 'maps'
            if not maps_dir.is_dir():
                continue
            try:
                map_dirs = sorted(p for p in maps_dir.iterdir() if p.is_dir())
            except OSError:
                continue
            for source in map_dirs:
                yield source.name, source


def _is_safe_map_name(name: str) -> bool:
    """Whether a map directory name can be used in ``Map=`` / a Lua string."""
    return bool(name) and name not in ('.', '..') and bool(_MAP_NAME_RE.fullmatch(name))


def merge_map_entries(current: str, found: list[str]) -> str:
    """Merge detected maps into an existing ``Map=`` value.

    Keeps the current order, appends newly found maps, removes duplicates and
    always leaves ``Muldraugh, KY`` last (where PZ expects the base map).
    """
    merged: list[str] = []
    seen: set[str] = set()

    def add(entry: str) -> None:
        entry = (entry or '').strip()
        if not entry or entry == BASE_MAP or entry in seen:
            return
        seen.add(entry)
        merged.append(entry)

    for entry in (current or '').split(';'):
        add(entry)
    for entry in found:
        add(entry)
    return ';'.join(merged + [BASE_MAP])


def _spawnregions_path(servername: str | None = None) -> Path:
    name = servername or _saved().get('SERVERNAME') or 'servertest'
    return _cache_dir() / 'Server' / f'{name}_spawnregions.lua'


def _add_spawn_regions(maps: list[str], servername: str | None = None) -> list[str]:
    """Add spawn regions for ``maps`` to the server's spawnregions Lua file.

    Only maps that ship a ``spawnpoints.lua`` are added. The file is created by
    PZ on its first run, so a missing file is not an error (same as entry.sh).
    """
    install = server_install_dir()
    if install is None:
        return []
    path = _spawnregions_path(servername)
    if not path.is_file():
        logger.info('Spawn regions file %s does not exist yet; skipping.', path)
        return []
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError as exc:
        logger.warning('Could not read spawn regions file %s: %s', path, exc)
        return []

    # Find the `return {` that follows `function SpawnRegions()`.
    insert_at = None
    in_function = False
    for index, line in enumerate(lines):
        if 'function SpawnRegions' in line:
            in_function = True
            continue
        if in_function and 'return' in line and '{' in line:
            insert_at = index + 1
            break
    if insert_at is None:
        logger.warning('Could not find the SpawnRegions() table in %s.', path)
        return []

    text = '\n'.join(lines)
    added: list[str] = []
    for map_name in maps:
        if f'"{map_name}"' in text:
            continue
        spawn = install / 'media' / 'maps' / map_name / 'spawnpoints.lua'
        if not spawn.is_file():
            continue
        entry = (
            f'\t\t{{ name = "{map_name}", '
            f'file = "media/maps/{map_name}/spawnpoints.lua" }},'
        )
        lines.insert(insert_at, entry)
        insert_at += 1
        text = '\n'.join(lines)
        added.append(map_name)

    if added:
        try:
            path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        except OSError as exc:
            logger.warning('Could not write spawn regions file %s: %s', path, exc)
            return []
        logger.info('Added spawn regions for %s', ', '.join(added))
    return added


def install_mod_maps(servername: str | None = None) -> dict:
    """Copy workshop maps and merge ``Map=`` / spawn regions before PZ starts.

    Equivalent to ``search_folder.sh`` + the merge logic in ``entry.sh``:
    only maps missing from ``<install>/media/maps`` are copied, the existing
    ``Map=`` order is preserved, duplicates are dropped and ``Muldraugh, KY``
    stays last. Never raises; returns a summary dict for tests/logging.
    """
    result: dict = {'maps': [], 'copied': [], 'map_line': None, 'spawn_regions': []}
    install = server_install_dir()
    content = workshop_content_dir()
    if install is None or content is None or not content.is_dir():
        return result

    maps_dest = install / 'media' / 'maps'
    found: list[str] = []
    for name, source in _iter_mod_map_dirs(content):
        if not _is_safe_map_name(name):
            logger.warning('Skipping map with unsafe name %r from %s', name, source)
            continue
        found.append(name)
        dest = maps_dest / name
        if dest.exists():
            continue
        try:
            maps_dest.mkdir(parents=True, exist_ok=True)
            shutil.copytree(source, dest)
        except OSError as exc:
            logger.warning('Could not copy mod map %s -> %s: %s', source, dest, exc)
            continue
        result['copied'].append(name)
        logger.info('Copied mod map %s -> %s', source, dest)

    result['maps'] = list(dict.fromkeys(found))
    if not result['maps']:
        return result

    current = read_server_ini(servername).get('Map', '')
    result['map_line'] = merge_map_entries(current, result['maps'])
    try:
        set_server_ini_value('Map', result['map_line'], servername=servername)
    except OSError as exc:
        logger.warning('Could not write Map= to the server INI: %s', exc)
        return result

    result['spawn_regions'] = _add_spawn_regions(result['maps'], servername=servername)
    return result


def select_server(name: str) -> None:
    """Remember which server profile to use (DB, selected)."""
    safe = ''.join(ch for ch in name if ch.isalnum() or ch in ('-', '_', '.')).strip('.-_') or 'servertest'
    try:
        _select_only(safe)
    except DatabaseError as exc:
        _log_db_read_error(
            'Could not select server profile %s', exc, safe
        )


def list_network_ips() -> list[str]:
    """Best-effort list of local IPv4 addresses for the listen-IP combobox.

    Always includes `0.0.0.0` (all interfaces) + `127.0.0.1` (localhost).
    """
    import socket
    ips: set[str] = set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_STREAM):
            ips.add(str(info[4][0]))
    except OSError:
        pass
    # also pull from interface names where supported (no external deps)
    try:
        for _idx, name in socket.if_nameindex():
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                import fcntl
                import struct
                packed = fcntl.ioctl(sock.fileno(), 0x8915, struct.pack('256s', name[:15].encode()))
                ips.add(socket.inet_ntoa(packed[20:24]))
                sock.close()
            except OSError:
                continue
    except (OSError, AttributeError):
        pass
    result = sorted(ip for ip in ips if not ip.startswith('127.'))
    return ['127.0.0.1', *result]


def _selected_profile():
    from .models import ServerProfile
    return ServerProfile.objects.filter(is_selected=True).first() or ServerProfile.objects.order_by('id').first()


def _write_profile(name: str, values: dict[str, str]) -> None:
    """Persist ALL options for this profile in the DB (not disk JSON)."""
    from .models import ServerProfile
    obj, _ = ServerProfile.objects.get_or_create(name=name)
    obj.settings = dict(values)
    obj.save(update_fields=['settings', 'updated_at'])


def _merge_profile_settings(name: str, updates: dict[str, str]) -> None:
    """Merge a few values into a profile without dropping the other settings."""
    from .models import ServerProfile
    obj, _ = ServerProfile.objects.get_or_create(name=name)
    settings = dict(obj.settings or {})
    settings.update(updates)
    obj.settings = settings
    obj.save(update_fields=['settings', 'updated_at'])


def _clean_id_list(values) -> list[str]:
    out: list[str] = []
    for value in values:
        text = str(value or '').strip()
        if not text or any(ch in text for ch in (';', '\r', '\n')):
            continue
        if text not in out:
            out.append(text)
    return out


def normalize_mod_ids(values) -> list[str]:
    """Normalize mod IDs for storage/display (no ``;`` or B42 ``\\`` prefix).

    B42 requires ``Mods=\\ModA;\\ModB`` in the server INI, but the backslash is
    only a serialization detail: profiles, comparisons and the UI keep the
    plain mod ID.
    """
    if isinstance(values, str):
        values = values.split(';')
    out: list[str] = []
    for value in values or []:
        for item in str(value or '').split(';'):
            text = item.strip().lstrip('\\').strip()
            if not text or any(ch in text for ch in (';', '\r', '\n')):
                continue
            if text not in out:
                out.append(text)
    return out


def format_mod_ids(values) -> str:
    """Serialize mod IDs in the B42 INI format: ``\\ModA;\\ModB``."""
    return ';'.join(f'\\{item}' for item in normalize_mod_ids(values))


def _mod_list_state(name: str) -> tuple[list[str], list[str]]:
    """Current Workshop/mod IDs from the profile and its INI (merged)."""
    data = load(name)
    if str(data.get('SELF_MANAGED_MODS') or '').strip().lower() in ('1', 'true'):
        raise ValueError(
            'Self-managed mods is enabled; disable it to manage Workshop items from the app.'
        )
    profile_data = profile(name)
    current_workshop = _clean_id_list(
        (data.get('WORKSHOP_IDS') or '').split(';')
        + (profile_data.get('WORKSHOP_IDS') or '').split(';')
    )
    current_mods = _clean_id_list(
        normalize_mod_ids(data.get('MOD_IDS'))
        + normalize_mod_ids(profile_data.get('MOD_IDS'))
    )
    return current_workshop, current_mods


def _save_mod_ids(
    name: str, workshop_ids: list[str], mod_ids: list[str]
) -> dict:
    workshop_ids = _clean_id_list(workshop_ids)
    mod_ids = normalize_mod_ids(mod_ids)
    updates = {
        'WORKSHOP_IDS': ';'.join(workshop_ids),
        'MOD_IDS': ';'.join(mod_ids),
    }
    _merge_profile_settings(name, updates)
    try:
        write_server_ini(updates, servername=name)
    except OSError:
        pass
    return {
        'servername': name,
        'workshop_ids': workshop_ids,
        'mod_ids': mod_ids,
    }


def add_mods(workshop_ids, mod_ids, servername: str | None = None) -> dict:
    """Append workshop/mod IDs to a profile and its PZ INI (deduplicated)."""
    name = servername or selected_profile_name() or 'servertest'
    current_workshop, current_mods = _mod_list_state(name)
    new_workshop = current_workshop + [
        item for item in _clean_id_list(workshop_ids) if item not in current_workshop
    ]
    new_mods = current_mods + [
        item for item in normalize_mod_ids(mod_ids) if item not in current_mods
    ]
    return _save_mod_ids(name, new_workshop, new_mods)


def remove_mods(workshop_ids, mod_ids, servername: str | None = None) -> dict:
    """Remove workshop/mod IDs from a profile and its PZ INI."""
    name = servername or selected_profile_name() or 'servertest'
    current_workshop, current_mods = _mod_list_state(name)
    drop_workshop = set(_clean_id_list(workshop_ids))
    drop_mods = set(normalize_mod_ids(mod_ids))
    return _save_mod_ids(
        name,
        [item for item in current_workshop if item not in drop_workshop],
        [item for item in current_mods if item not in drop_mods],
    )


def _select_only(name: str) -> None:
    """Mark `name` as the selected profile (exactly one)."""
    from .models import ServerProfile
    obj, _ = ServerProfile.objects.get_or_create(name=name)
    ServerProfile.objects.exclude(pk=obj.pk).update(is_selected=False)
    obj.is_selected = True
    obj.save(update_fields=['is_selected', 'updated_at'])


_PASSWORD_ALPHABET = string.ascii_letters + string.digits


def generate_password(length: int = 24) -> str:
    """Generate a strong alphanumeric password safe for INI/CLI/RCON."""
    length = max(16, int(length))
    return ''.join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(length))


def ensure_profile_secrets(servername: str = 'servertest') -> dict:
    """Ensure a profile has secure admin/RCON passwords.

    Existing values are respected. Missing values are generated and persisted
    in the profile settings and, for RCON, also in the PZ server INI. This is
    idempotent, so it is safe to call on every startup/save/profile creation.
    """
    from .models import ServerProfile

    name = (servername or 'servertest').strip() or 'servertest'
    obj, created = ServerProfile.objects.get_or_create(name=name)
    original = dict(obj.settings or {})
    settings_map = dict(original)
    generated: list[str] = []

    ini_path = server_ini_path(name)
    ini = read_server_ini(name) if ini_path.is_file() else {}

    rcon = str(settings_map.get('RCONPASSWORD') or '').strip()
    if not rcon:
        ini_rcon = str(ini.get('RCONPassword') or '').strip()
        if ini_rcon:
            rcon = ini_rcon
            settings_map['RCONPASSWORD'] = rcon
        else:
            rcon = generate_password()
            settings_map['RCONPASSWORD'] = rcon
            generated.append('rcon')

    admin = str(settings_map.get('ADMINPASSWORD') or '').strip()
    if not admin:
        admin = generate_password()
        settings_map['ADMINPASSWORD'] = admin
        generated.append('admin')

    changed = created or settings_map != original
    fields: list[str] = []
    if changed:
        obj.settings = settings_map
        fields.append('settings')
    if created and not ServerProfile.objects.exclude(pk=obj.pk).filter(is_selected=True).exists():
        obj.is_selected = True
        fields.append('is_selected')
    if fields:
        fields.append('updated_at')
        obj.save(update_fields=fields)

    # Keep the PZ INI in sync: RCONPassword is an INI key, while the admin
    # password is passed to PZ as `-adminpassword` from the profile settings.
    if str(ini.get('RCONPassword') or '').strip() != rcon:
        try:
            write_server_ini({'RCONPASSWORD': rcon}, servername=name)
        except OSError:
            logger.warning('Could not write the RCON password to %s', ini_path)

    return {
        'created': created,
        'generated': generated,
        'servername': name,
    }


def ensure_default_profile() -> dict | None:
    """Ensure the default profile exists with secrets on first app startup.

    Skipped for one-shot management commands (migrate, test, collectstatic,
    shell, …). If profiles already exist, only the selected one is ensured so
    adding this feature does not create an unused ``servertest`` profile.
    """
    from . import pz_server

    argv = sys.argv or []
    if pz_server.NON_SERVER_COMMANDS.intersection(argv[1:]):
        return None

    try:
        from .models import ServerProfile
        prof = (
            ServerProfile.objects.filter(is_selected=True).first()
            or ServerProfile.objects.order_by('id').first()
        )
        return ensure_profile_secrets(prof.name if prof else 'servertest')
    except Exception:  # noqa: BLE001 - startup must never depend on this
        logger.exception('Could not ensure the default server profile secrets')
        return None


def profile(name: str) -> dict[str, str]:
    """Saved app-level options for a named server profile (from DB)."""
    try:
        from .models import ServerProfile
        obj = ServerProfile.objects.filter(name=name).first()
        return dict(obj.settings or {}) if obj else {}
    except DatabaseError as exc:
        _log_db_read_error(
            'Could not read profile %s from the database', exc, name
        )
        return {}


def selected_profile_name() -> str | None:
    try:
        prof = _selected_profile()
        return prof.name if prof else None
    except DatabaseError as exc:
        _log_db_read_error(
            'Could not read the selected server profile', exc
        )
        return None


def disarm_server_preset() -> None:
    """Consume the armed 'replace preset' flag after a successful server start.

    Picking a preset from the combobox arms `SERVERPRESETREPLACE` (the replace
    happens at next start, per the base image bash). Once the start succeeds we
    disarm it so the same world is not overwritten on every subsequent start.
    To replace again, pick another preset (or re-arm the checkbox) explicitly.
    """
    try:
        from django.db import transaction

        with transaction.atomic():
            prof = _selected_profile()
            if prof is None:
                return
            settings_map = dict(prof.settings or {})
            settings_map['SERVERPRESETREPLACE'] = '0'
            prof.settings = settings_map
            prof.save(update_fields=['settings', 'updated_at'])
    except DatabaseError as exc:
        _log_db_read_error(
            'Could not disarm the server preset replacement flag', exc
        )


def server_ini_path(servername: str | None = None) -> Path:
    name = (servername or _saved().get('SERVERNAME') or 'servertest')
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
    """Create `<cache>/Server/<name>.ini` if needed + write our known INI keys.

    Preserves unknown lines; updates known keys; appends missing ones.
    INI-related keys are applied before PZ starts. App-level profile data
    lives in the DB (ServerProfile), not on disk.

    When ``SELF_MANAGED_MODS`` is enabled, ``Mods``/``WorkshopItems`` are left
    untouched (same as the base image's entry.sh) so manual mod lists survive.
    """
    name = servername or values.get('SERVERNAME') or _saved().get('SERVERNAME') or 'servertest'
    path = server_ini_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)

    self_managed_flag = values.get('SELF_MANAGED_MODS')
    if self_managed_flag is None:
        self_managed_flag = _saved(servername).get('SELF_MANAGED_MODS', '0')
    self_managed = _norm_bool(self_managed_flag) == '1'

    updates: dict[str, str | None] = {}
    for field, key in INI_KEYS.items():
        if field not in values:
            continue
        if self_managed and field in ('MOD_IDS', 'WORKSHOP_IDS'):
            continue
        raw = (values.get(field) or '').strip()
        if raw == '':
            updates[key] = None
            continue
        if field == 'MOD_IDS':
            # B42 wants a backslash before every mod ID: Mods=\ModA;\ModB.
            raw = format_mod_ids(raw)
        raw = raw.replace('\r\n', '\n').replace('\r', '\n').replace('\n', '\\n')
        updates[key] = _ini_bool(field, raw) if key in _INI_BOOL_KEYS else raw

    lines = path.read_text(encoding='utf-8', errors='replace').splitlines() if path.exists() else []
    out = []
    seen = set()
    for line in lines:
        st = line.strip()
        if st and not st.startswith(('#', ';')) and '=' in st:
            k = st.partition('=')[0].strip()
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

    header = '# Project Zomboid server config (created by Project Zomboid Manager)\n' if not path.exists() and not lines else ''
    path.write_text(header + '\n'.join(out).rstrip('\n') + '\n', encoding='utf-8')
    return path


def set_server_ini_value(key: str, value: str, servername: str | None = None) -> Path:
    """Set one raw INI key (e.g. ``Map``), preserving every other line.

    Replacement never duplicates the key: the first matching line is rewritten
    and later duplicates are removed; a missing key is appended.
    """
    name = servername or _saved().get('SERVERNAME') or 'servertest'
    path = server_ini_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    existed = path.exists()
    lines = path.read_text(encoding='utf-8', errors='replace').splitlines() if existed else []
    out: list[str] = []
    written = False
    for line in lines:
        st = line.strip()
        if (
            st and not st.startswith(('#', ';')) and '=' in st
            and st.partition('=')[0].strip() == key
        ):
            if not written:
                out.append(f'{key}={value}')
                written = True
            continue
        out.append(line)
    if not written:
        out.append(f'{key}={value}')

    header = '' if existed or lines else (
        '# Project Zomboid server config (created by Project Zomboid Manager)\n'
    )
    path.write_text(header + '\n'.join(out).rstrip('\n') + '\n', encoding='utf-8')
    return path


def _factory_ini_example() -> dict[str, str]:
    """Bundled `server.ini.example` (project root / code) as INI-default source."""
    candidates = [
        Path(settings.BASE_DIR) / 'server.ini.example',
        Path(settings.BASE_DIR).parent / 'server.ini.example',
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


def list_locales() -> list[str]:
    """Locales generated in this image/container, for the language combobox.

    Runs `locale -a`, normalizes `xx_YY.utf8` -> `xx_YY.UTF-8`, always
    includes `en_US.UTF-8`, drops bare `C`/`POSIX`. Empty -> just en_US.
    """
    import shutil
    import subprocess
    locales: set[str] = {'en_US.UTF-8'}
    exe = shutil.which('locale')
    if exe:
        try:
            out = subprocess.run([exe, '-a'], capture_output=True, text=True, timeout=5, check=False).stdout
        except (OSError, subprocess.SubprocessError):
            out = ''
        for name in out.splitlines():
            name = name.strip()
            if not name or name in ('C', 'POSIX', 'C.utf8'):
                continue
            if name.endswith('.utf8'):
                name = name[:-5] + '.UTF-8'
            locales.add(name)
    return sorted(locales)


# PZ language code (media/lua/shared/Translate/<CODE>) -> (POSIX locale, label).
# Only languages PZ actually ships are offered, and only when the locale is
# generated in the image (glibc silently ignores missing locales).
PZ_LANGUAGES: dict[str, tuple[str, str]] = {
    'AR': ('ar_SA.UTF-8', 'العربية'),
    'CA': ('ca_ES.UTF-8', 'Català'),
    'CH': ('zh_TW.UTF-8', '中文（繁體）'),
    'CN': ('zh_CN.UTF-8', '中文（简体）'),
    'CS': ('cs_CZ.UTF-8', 'Čeština'),
    'DA': ('da_DK.UTF-8', 'Dansk'),
    'DE': ('de_DE.UTF-8', 'Deutsch'),
    'EN': ('en_US.UTF-8', 'English'),
    'ES': ('es_ES.UTF-8', 'Español'),
    'ES_CL': ('es_CL.UTF-8', 'Español (Chile)'),
    'ES_MX': ('es_MX.UTF-8', 'Español (México)'),
    'FI': ('fi_FI.UTF-8', 'Suomi'),
    'FR': ('fr_FR.UTF-8', 'Français'),
    'HU': ('hu_HU.UTF-8', 'Magyar'),
    'ID': ('id_ID.UTF-8', 'Bahasa Indonesia'),
    'IT': ('it_IT.UTF-8', 'Italiano'),
    'JP': ('ja_JP.UTF-8', '日本語'),
    'KO': ('ko_KR.UTF-8', '한국어'),
    'NL': ('nl_NL.UTF-8', 'Nederlands'),
    'NO': ('nb_NO.UTF-8', 'Norsk'),
    'PL': ('pl_PL.UTF-8', 'Polski'),
    'PT': ('pt_PT.UTF-8', 'Português'),
    'PTBR': ('pt_BR.UTF-8', 'Português (Brasil)'),
    'RO': ('ro_RO.UTF-8', 'Română'),
    'RU': ('ru_RU.UTF-8', 'Русский'),
    'TH': ('th_TH.UTF-8', 'ไทย'),
    'TR': ('tr_TR.UTF-8', 'Türkçe'),
    'UA': ('uk_UA.UTF-8', 'Українська'),
}


def list_pz_languages() -> list[str]:
    """Language codes shipped by the local PZ install (Translate/*)."""
    install = server_install_dir()
    if install is None:
        return []
    base = install / 'media' / 'lua' / 'shared' / 'Translate'
    try:
        return sorted(p.name for p in base.iterdir() if p.is_dir())
    except OSError:
        return []


def list_locale_options() -> list[dict[str, str]]:
    """PZ languages whose locale is generated in this image.

    Returns ``[{'value': <locale>, 'label': <native name>, 'code': <PZ>}]``.
    This is the intersection of PZ's ``Translate`` directories and
    ``locale -a``, so the dropdown only offers combinations that will work.
    """
    generated = set(list_locales())
    shipped = set(list_pz_languages())
    options: list[dict[str, str]] = []
    for code, (locale, label) in PZ_LANGUAGES.items():
        if shipped and code not in shipped:
            continue
        if locale not in generated:
            continue
        options.append({'value': locale, 'label': label, 'code': code})
    # Safety net: never offer an empty dropdown when English is available.
    if not options and 'en_US.UTF-8' in generated:
        options.append({'value': 'en_US.UTF-8', 'label': 'English', 'code': 'EN'})
    return sorted(options, key=lambda item: item['label'].lower())


# --- App-level (NOT per-server-profile) persisted settings -----------------

def app_setting(key: str, default=None):
    """Read an app-level string setting from `AppSetting` (DB), not env."""
    try:
        from .models import AppSetting
        obj = AppSetting.objects.filter(key=key).first()
    except DatabaseError as exc:
        _log_db_read_error(
            'Could not read app setting %s from the database', exc, key
        )
        return default
    if obj is None:
        return default
    v = obj.value
    return v if v not in (None, '') else default


def set_app_setting(key: str, value: str) -> None:
    """Persist an app-level string setting in `AppSetting` (DB)."""
    try:
        from .models import AppSetting
        obj, _ = AppSetting.objects.get_or_create(key=key)
        obj.value = value
        obj.save(update_fields=['value', 'updated_at'])
    except DatabaseError:
        logger.exception('Could not persist app setting %s', key)


def app_int(key: str, default: int) -> int:
    """Read an app-level integer setting from `AppSetting` (DB)."""
    try:
        return int(app_setting(key, str(default)))
    except (TypeError, ValueError):
        return default


def app_flag(key: str, default: bool = False) -> bool:
    """Read an app-level boolean from `AppSetting` (DB), independent of profile."""
    try:
        from .models import AppSetting
        obj = AppSetting.objects.filter(key=key).first()
    except DatabaseError as exc:
        _log_db_read_error(
            'Could not read app flag %s from the database', exc, key
        )
        return default
    if obj is None:
        return default
    return str(obj.value or '').strip().lower() in ('1', 'true', 'yes', 'on')


def app_flag_set(key: str) -> bool:
    """True if an app-level `AppSetting` row exists for `key`."""
    try:
        from .models import AppSetting
        return AppSetting.objects.filter(key=key).exists()
    except DatabaseError as exc:
        _log_db_read_error(
            'Could not check whether app flag %s exists', exc, key
        )
        return False


def set_app_flag(key: str, value: bool) -> None:
    """Persist an app-level boolean in `AppSetting` (DB)."""
    try:
        from .models import AppSetting
        obj, _ = AppSetting.objects.get_or_create(key=key)
        obj.value = '1' if value else '0'
        obj.save(update_fields=['value', 'updated_at'])
    except DatabaseError:
        logger.exception('Could not persist app flag %s', key)


def page_keys() -> set[str]:
    """Names of options shown on the server-config page (persisted in DB)."""
    return set(_ENV_NAMES)


# --- App-level (NOT per-server-profile) section ----------------------------

APP_DEFAULTS: dict[str, str] = {
    'PZ_SERVER_BINARY': '/home/steam/pz-dedicated/start-server.sh',
    'PZ_SERVER_DIR': '/home/steam/pz-dedicated',
    'PZ_SERVER_ARGS': '',
    'CACHEDIR': '/home/steam/Zomboid',
    'PZ_RUN_DIR': '',
    'PZ_START_RETRIES': '5',
    'PZ_RETRY_DELAY': '5',
    'PZ_AUTOSTART': '0',
    'PZ_PROMETHEUS_ENABLED': '0',
    'PZ_PROMETHEUS_PORT': '9000',
    'PZ_PROMETHEUS_HOST': '127.0.0.1',
    'PZ_METRICS_RETENTION_HOURS': '24',
    'PZ_STATS_RETENTION_HOURS': '24',
    'APP_LOG_MAX_MB': str(settings.APP_LOG_MAX_MB),
    'APP_LOG_BACKUP_COUNT': str(settings.APP_LOG_BACKUP_COUNT),
    'STEAM_API_KEY': '',
    'DB_BACKUP_ENABLED': '1' if settings.DB_BACKUP_ENABLED else '0',
    'DB_BACKUP_INTERVAL': str(settings.DB_BACKUP_INTERVAL),
    'DB_BACKUP_KEEP': str(settings.DB_BACKUP_KEEP),
    'PZ_BACKUP_MANUAL_KEEP': str(settings.PZ_BACKUP_MANUAL_KEEP),
    'PZ_BACKUP_UPLOADED_KEEP': str(settings.PZ_BACKUP_UPLOADED_KEEP),
    'AUDIT_LOG_RETENTION_DAYS': str(settings.AUDIT_LOG_RETENTION_DAYS),
}


APP_SECTIONS: list[tuple[str, list[dict]]] = [('Startup',
  [{'name': 'PZ_AUTOSTART',
    'label': 'Start Project Zomboid server at startup',
    'kind': 'bool',
    'help': 'Automatically start the Project Zomboid server when the application starts.'},
   {'name': 'PZ_START_RETRIES',
    'label': 'Start retries',
    'kind': 'text',
    'help': 'Extra attempts after the first if starting fails. Default: 5.'},
   {'name': 'PZ_RETRY_DELAY',
    'label': 'Retry delay (seconds)',
    'kind': 'text',
    'help': 'Seconds between start attempts. Default: 5.'}]),
 ('Application',
  [{'name': 'PZ_SERVER_BINARY',
    'label': 'Server binary',
    'kind': 'text',
    'help': 'Path to the PZ launcher/binary (e.g. start-server.sh or ProjectZomboid64). Empty = auto-detect.'},
   {'name': 'PZ_SERVER_DIR',
    'label': 'Server directory',
    'kind': 'text',
    'help': 'Directory where Project Zomboid is installed; used to find the launcher.'},
   {'name': 'PZ_SERVER_ARGS',
    'label': 'Server arguments',
    'kind': 'text',
    'help': 'Extra arguments passed to the PZ launcher (shell-style).'},
   {'name': 'CACHEDIR',
    'label': 'Cache directory',
    'kind': 'text',
    'help': 'PZ server data/cache directory (-cachedir). Default: ~/Zomboid.'},
   {'name': 'PZ_RUN_DIR',
    'label': 'Run directory',
    'kind': 'text',
    'help': 'Directory for the pid file and captured server log. Default: <project>/run.'}]),
 ('Steam',
  [{'name': 'STEAM_API_KEY',
    'label': 'Steam API key',
    'kind': 'password',
    'help': 'Optional. Required for VAC/game ban details. Public avatars, names and profile state are read without a key. Get one at https://steamcommunity.com/dev/apikey.'}]),
 ('Metrics',
  [{'name': 'PZ_METRICS_RETENTION_HOURS',
    'label': 'System metrics retention (hours)',
    'kind': 'text',
    'help': 'Hours of CPU, RAM, disk and network samples to keep. Default: 24.'},
   {'name': 'PZ_STATS_RETENTION_HOURS',
    'label': 'PZ stats retention (hours)',
    'kind': 'text',
    'help': 'Hours of Project Zomboid player, zombie, FPS and network samples to keep. Default: 24.'},
   {'name': 'PZ_PROMETHEUS_ENABLED',
    'label': 'Enable Prometheus/JVM metrics',
    'kind': 'bool',
    'help': 'Expose PZ JVM/game metrics on the local Prometheus endpoint. Requires restarting Project Zomboid.'},
   {'name': 'PZ_PROMETHEUS_PORT',
    'label': 'Prometheus port',
    'kind': 'text',
    'help': 'Local port used by PZ for /metrics. Default: 9000.'},
   {'name': 'PZ_PROMETHEUS_HOST',
    'label': 'Prometheus bind host',
    'kind': 'text',
    'help': 'Host PZ binds the Prometheus endpoint to. Default: 127.0.0.1 (local only).'}]),
 ('Backups',
  [{'name': 'DB_BACKUP_ENABLED',
    'label': 'Enable automatic manager database backups',
    'kind': 'bool',
    'help': 'Create scheduled backups of the manager database (users, groups, profiles and settings) with the native tool for SQLite, PostgreSQL or MariaDB/MySQL.'},
   {'name': 'DB_BACKUP_INTERVAL',
    'label': 'Database backup interval (seconds)',
    'kind': 'text',
    'help': 'Seconds between automatic database backups. Default: 86400 (daily). Changing it takes effect without restarting the app.'},
   {'name': 'DB_BACKUP_KEEP',
    'label': 'Database backups to keep',
    'kind': 'text',
    'help': 'Number of manager database backups to keep. Older ones are deleted after a new backup is created. Minimum: 1.'},
   {'name': 'PZ_BACKUP_MANUAL_KEEP',
    'label': 'Manual PZ backups to keep',
    'kind': 'text',
    'help': 'Number of manual Project Zomboid ZIP backups created from this page to keep. Pre-restore snapshots share this limit. 0 keeps all of them.'},
   {'name': 'PZ_BACKUP_UPLOADED_KEEP',
    'label': 'Uploaded PZ backups to keep',
    'kind': 'text',
    'help': 'Number of uploaded Project Zomboid ZIP backups to keep. 0 keeps all of them.'}]),
 ('Logs',
  [{'name': 'APP_LOG_MAX_MB',
    'label': 'Application log size (MB)',
    'kind': 'text',
    'help': 'Maximum size of manager.log before it rotates. Default: 5.'},
   {'name': 'APP_LOG_BACKUP_COUNT',
    'label': 'Application log files to keep',
    'kind': 'text',
    'help': 'Number of rotated manager.log files to keep. Default: 5.'}]),
 ('Audit',
  [{'name': 'AUDIT_LOG_RETENTION_DAYS',
    'label': 'Audit log retention (days)',
    'kind': 'text',
    'help': 'Number of days to keep audit entries. Older entries are deleted automatically. Minimum: 1.'}])]


def app_keys() -> set[str]:
    """Names of app-level (not per-profile) options in APP_SECTIONS."""
    return {f['name'] for _sec, fields in APP_SECTIONS for f in fields}


def app_cfg() -> dict[str, str]:
    """Current app-level values for APP_SECTIONS (from DB)."""
    out: dict[str, str] = {}
    for _sec, fields in APP_SECTIONS:
        for f in fields:
            name = f['name']
            if f['kind'] == 'bool':
                out[name] = '1' if app_flag(name, default=APP_DEFAULTS.get(name, '0') == '1') else '0'
            else:
                out[name] = app_setting(name, APP_DEFAULTS.get(name, '')) or APP_DEFAULTS.get(name, '')
    return out
