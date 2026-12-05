"""Project Zomboid user management — read PZ SQLite read-only + RCON updates.

**Why not edit PZ's SQLite directly?** PZ keeps `whitelist` / roles / bans in
memory, reads `<CACHEDIR>/db/<SERVERNAME>.db` at startup and **rewrites it**
when it applies changes or shuts down. Direct edits are ignored AND clobbered,
and concurrent writes risk `database is locked`. `password` is bcrypt. So:

- **Read state**: open PZ's DB **read-only** (`mode=ro&immutable=1`); never
  read/expose `password`.
- **Mutate**: send **RCON** commands (`server.rcon`) so PZ applies the change
  in memory + persists it correctly. PZ RCON `adduser`, `setaccesslevel`,
  `grantadmin`, `removeadmin`, `setpassword`, `kickuser`, `banuser`,
  `unbanuser`, `banid`, `unbanid`, `banip`, `unbanip`, `addsteamid`,
  `removesteamid`, `removeuserfromwhitelist`, ...

**Profile safety** (`profile_lock`): user management is **locked** unless the
Project Zomboid server is running AND the app-selected **"Server name"
(`SERVERNAME`)** equals the server **actually in use** — the `-servername`
of the live PZ process (read from `/proc/<pid>/cmdline`, ground truth). If
the profile was changed (`Nombre del servidor`) but PZ has not been restarted
(and `-servername` still points at the old profile, reading the old ini/DB),
management stays locked; it unlocks once PZ is restarted on the new profile
and `-servername` matches. "PZ is running" (process alive) is NOT enough.

PZ DB: `<CACHEDIR>/db/<SERVERNAME>.db`; INI `<CACHEDIR>/Server/<SERVERNAME>.ini`.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import sqlite3
import time
from pathlib import Path

from . import pz_config, pz_server

logger = logging.getLogger(__name__)

# PZ built-in roles (role table; ids stable).
DEFAULT_SERVERNAME = 'servertest'

# PZ native RCON access levels (setaccesslevel), Build 41/42.
ACCESS_LEVELS = ('banned', 'user', 'priority', 'observer', 'gm', 'moderator', 'admin')


class PzDbError(Exception):
    """PZ database could not be read."""


class PzUserCommandError(Exception):
    """A user-management command could not be delivered.

    ``kind`` is one of ``auth`` (RCON authentication failed), ``rcon``
    (other RCON failure) or ``unavailable`` (neither RCON nor the console
    FIFO is available).
    """

    def __init__(self, message: str, kind: str = 'unavailable'):
        super().__init__(message)
        self.kind = kind


# ---------------------------------------------------------------------------
# Profile / locking
# ---------------------------------------------------------------------------

def active_server_name() -> str | None:
    """SERVERNAME the *running* PZ uses (-servername on /proc argv)."""
    return pz_server.active_server_name()


def selected_server_name() -> str:
    """SERVERNAME the app currently *selects* / would launch with."""
    try:
        merged = pz_config.load()
    except Exception:  # noqa: BLE001
        logger.warning('Could not load server config for selection', exc_info=True)
        merged = {}
    name = (merged.get('SERVERNAME') or '').strip()
    if name:
        return name
    try:
        saved = pz_config.selected_profile_name()
    except Exception:  # noqa: BLE001
        logger.warning('Could not read the selected server profile', exc_info=True)
        saved = None
    return (saved or DEFAULT_SERVERNAME).strip() or DEFAULT_SERVERNAME


def pz_db_path(servername: str | None = None) -> Path:
    """`<CACHEDIR>/db/<SERVERNAME>.db` for `servername` (or active/selected)."""
    name = (servername or active_server_name() or selected_server_name() or DEFAULT_SERVERNAME).strip()
    return pz_config._cache_dir() / 'db' / f'{name}.db'


def profile_lock() -> dict:
    """Whether PZ user management is locked + why. See module docstring.

    Returns {'locked', 'reason', 'selected', 'active', 'running', 'db', 'db_available'}.
    `reason` in {'', 'pz-not-running', 'unknown-active-profile', 'profile-not-in-use'}.
    """
    selected = selected_server_name()
    running = pz_server.is_running()
    starting = pz_server.is_starting()
    stopping = pz_server.is_stopping()
    active = active_server_name()

    locked = True
    reason = ''
    if not running:
        reason = 'pz-not-running'
    elif not active:
        reason = 'unknown-active-profile'
    elif active != selected:
        reason = 'profile-not-in-use'
    else:
        locked = False

    db = pz_db_path(active or selected)
    return {
        'locked': locked,
        'reason': reason,
        'selected': selected,
        'active': active,
        'running': running,
        'starting': starting,
        'stopping': stopping,
        'db': str(db),
        'db_available': db.is_file(),
    }


# ---------------------------------------------------------------------------
# Read-only PZ database access
# ---------------------------------------------------------------------------

def _readonly_conn(db_path: Path) -> sqlite3.Connection:
    """Open PZ's DB strictly read-only; never writes. `immutable=1` avoids locks."""
    if not db_path.is_file():
        raise PzDbError(f'PZ database not found: {db_path}')
    try:
        conn = sqlite3.connect(f'file:{db_path}?mode=ro&immutable=1', uri=True, timeout=2.0)
    except sqlite3.Error as exc:
        raise PzDbError(f'cannot open PZ database read-only: {exc}') from exc
    conn.row_factory = sqlite3.Row
    return conn


def list_users(servername: str | None = None) -> list[dict]:
    """Whitelist users (NO `password`; only `has_password`)."""
    db = pz_db_path(servername)
    conn = _readonly_conn(db)
    try:
        roles = _role_map(conn)
        rows = conn.execute(
            'SELECT id, world, username, role, authType, steamid, ownerid, '
            'googleKey, displayName, lastConnection, '
            '(password IS NOT NULL AND password <> \'\') AS has_password '
            'FROM whitelist ORDER BY username'
        ).fetchall()
    except sqlite3.Error as exc:
        raise PzDbError(f'cannot read whitelist: {exc}') from exc
    finally:
        conn.close()
    users = []
    for r in rows:
        d = {k: r[k] for k in r.keys() if k != 'password'}
        d['role'] = r['role']
        d['role_name'] = roles.get(r['role'], str(r['role']))
        d['has_password'] = bool(r['has_password'])
        users.append(d)
    return users


def _role_map(conn: sqlite3.Connection) -> dict[int, str]:
    try:
        return {row['id']: row['name'] for row in conn.execute('SELECT id, name FROM role')}
    except sqlite3.Error:
        return {}


def _color_hex(red, green, blue) -> str:
    values = []
    for value in (red, green, blue):
        try:
            number = round(float(value) * 255)
        except (TypeError, ValueError):
            number = 0
        values.append(max(0, min(255, number)))
    return '#%02x%02x%02x' % tuple(values)


def list_roles(servername: str | None = None) -> list[dict]:
    """Roles (id, name, description, color, readonly, position)."""
    conn = _readonly_conn(pz_db_path(servername))
    try:
        rows = conn.execute(
            'SELECT id, name, description, colorR, colorG, colorB, readonly, position '
            'FROM role ORDER BY position'
        ).fetchall()
    except sqlite3.Error as exc:
        raise PzDbError(f'cannot read roles: {exc}') from exc
    finally:
        conn.close()
    return [
        {
            'id': r['id'],
            'name': r['name'],
            'description': r['description'] or '',
            'color': _color_hex(r['colorR'], r['colorG'], r['colorB']),
            'readonly': bool(r['readonly']),
            'position': r['position'],
        }
        for r in rows
    ]


def role_matrix(servername: str | None = None) -> dict:
    """Read-only roles, default roles and role/capability matrix."""
    conn = _readonly_conn(pz_db_path(servername))
    try:
        role_rows = conn.execute(
            'SELECT id, name, description, colorR, colorG, colorB, readonly, position '
            'FROM role ORDER BY position'
        ).fetchall()
        try:
            cap_rows = conn.execute(
                'SELECT name, role FROM capabilities'
            ).fetchall()
        except sqlite3.Error:
            cap_rows = []
        try:
            default_rows = conn.execute(
                'SELECT name, role FROM defaultRoles ORDER BY name'
            ).fetchall()
        except sqlite3.Error:
            default_rows = []
    except sqlite3.Error as exc:
        raise PzDbError(f'cannot read role matrix: {exc}') from exc
    finally:
        conn.close()

    roles = [
        {
            'id': r['id'],
            'name': r['name'],
            'description': r['description'] or '',
            'color': _color_hex(r['colorR'], r['colorG'], r['colorB']),
            'readonly': bool(r['readonly']),
            'position': r['position'],
        }
        for r in role_rows
    ]
    role_by_id = {r['id']: r for r in roles}
    caps: dict[str, set[int]] = {}
    for row in cap_rows:
        role_id = row['role']
        if role_id not in role_by_id:
            continue
        caps.setdefault(row['name'], set()).add(role_id)
    capabilities = [
        {'name': name, 'roles': sorted(role_ids)}
        for name, role_ids in sorted(caps.items(), key=lambda item: item[0].lower())
    ]
    for role in roles:
        role['capability_count'] = sum(
            1 for cap in capabilities if role['id'] in cap['roles']
        )
    defaults = []
    for row in default_rows:
        role = role_by_id.get(row['role'])
        if role is None:
            continue
        defaults.append({
            'name': row['name'],
            'role': role['id'],
            'role_name': role['name'],
            'color': role['color'],
        })
    return {
        'roles': roles,
        'capabilities': capabilities,
        'defaults': defaults,
    }


def list_allowed_steamids(servername: str | None = None) -> list[dict]:
    """SteamIDs explicitly allowed by PZ (`allowedsteamid` table)."""
    conn = _readonly_conn(pz_db_path(servername))
    try:
        rows = conn.execute(
            'SELECT steamid FROM allowedsteamid ORDER BY steamid'
        ).fetchall()
        steam_to_user = {}
        try:
            for r in conn.execute('SELECT username, steamid FROM whitelist'):
                sid = (r['steamid'] or '').strip()
                if sid:
                    steam_to_user[sid] = r['username']
        except sqlite3.Error:
            pass
    except sqlite3.Error as exc:
        raise PzDbError(f'cannot read allowed SteamIDs: {exc}') from exc
    finally:
        conn.close()
    return [
        {
            'steamid': (r['steamid'] or '').strip(),
            'username': steam_to_user.get((r['steamid'] or '').strip(), ''),
        }
        for r in rows
        if (r['steamid'] or '').strip()
    ]


def list_bans(servername: str | None = None) -> dict:
    """Banned users + SteamIDs + IPs + reasons.

    Reads PZ **read-only**. PZ `banuser` sets access level `banned` on the
    user (NOT `bannedid`/`bannedip`); `banid`/`banip` add `bannedid`/`bannedip`.
    PZ stores the **ban reason** in `userlog` (`type='Banned'`, `text`) AND in
    `bannedid.reason` / `bannedip.reason`. `bannedid` has no username; we
    cross-reference `whitelist.steamid`. Returns legacy keys + `entries`
    (unified `{kind, username, steamid, ip, reason}`).
    """
    conn = _readonly_conn(pz_db_path(servername))
    try:
        banned_id = [dict(r) for r in conn.execute('SELECT steamid, reason FROM bannedid')]
        banned_ip = [dict(r) for r in conn.execute('SELECT ip, username, reason FROM bannedip')]
        try:
            row = conn.execute("SELECT id FROM role WHERE name = ?", ('banned',)).fetchone()
            banned_role_id = row[0] if row else None
            if banned_role_id is None:
                banned_users = []
            else:
                banned_users = [
                    {'username': r['username'], 'steamid': r['steamid']}
                    for r in conn.execute(
                        'SELECT username, steamid FROM whitelist WHERE role = ? ORDER BY username',
                        (banned_role_id,),
                    ) if r['username']
                ]
        except sqlite3.Error:
            banned_users = []
        # ban reason history in userlog (PZ logs type='Banned', text=reason)
        reason_by_user = {}
        try:
            for r in conn.execute(
                "SELECT username, text FROM userlog WHERE type = 'Banned' ORDER BY id"
            ):
                name = (r['username'] or '').strip()
                if name:
                    reason_by_user[name] = (r['text'] or '').strip()  # latest wins
        except sqlite3.Error:
            reason_by_user = {}
        # steamid -> username cross-ref
        steam_to_user = {}
        try:
            for r in conn.execute('SELECT username, steamid FROM whitelist'):
                sid = (r['steamid'] or '').strip()
                if sid:
                    steam_to_user[sid] = r['username']
        except sqlite3.Error:
            steam_to_user = {}
    except sqlite3.Error as exc:
        raise PzDbError(f'cannot read bans: {exc}') from exc
    finally:
        conn.close()

    entries = []
    banned_usernames = []
    for u in banned_users:
        name = u['username']
        banned_usernames.append(name)
        entries.append({
            'kind': 'user', 'username': name, 'steamid': u.get('steamid') or '',
            'ip': '', 'reason': reason_by_user.get(name, ''),
        })
    for b in banned_id:
        sid = (b.get('steamid') or '').strip()
        entries.append({
            'kind': 'steamid', 'username': steam_to_user.get(sid, ''), 'steamid': sid,
            'ip': '', 'reason': (b.get('reason') or '').strip(),
        })
    for b in banned_ip:
        uname = (b.get('username') or '').strip()
        entries.append({
            'kind': 'ip', 'username': uname, 'steamid': '',
            'ip': (b.get('ip') or '').strip(), 'reason': (b.get('reason') or '').strip(),
        })
    # PZ `banuser` sets access level `banned` (NOT bannedid/bannedip); count all 3.
    return {
        'bannedid': banned_id,
        'bannedip': banned_ip,
        'banned_users': len(banned_usernames),
        'banned_usernames': banned_usernames,
        'entries': entries,
    }


def user_state(username: str, servername: str | None = None) -> dict | None:
    """Single user's read-only state, or None if absent."""
    for u in list_users(servername):
        if u['username'] == username:
            return u
    return None


# ---------------------------------------------------------------------------
# RCON-backed mutations
# ---------------------------------------------------------------------------

def pz_quote(value: str) -> str:
    """Quote a PZ console argument; strip NUL, quotes and line breaks."""
    cleaned = (
        (value or '')
        .replace('\x00', '')
        .replace('"', '')
        .replace('\r', ' ')
        .replace('\n', ' ')
        .strip()
    )
    return '"' + cleaned + '"'


def _req(value, name):
    if value is None or not str(value).strip():
        raise ValueError(f'missing required field: {name}')
    text = str(value).strip()
    if any(ch in text for ch in ('\x00', '\r', '\n')):
        raise ValueError(f'invalid characters in {name}')
    return text


def _steamid(value) -> str:
    text = _req(value, 'steamid')
    if not re.fullmatch(r'[0-9]{17}', text):
        raise ValueError('invalid SteamID64')
    return text


def _ip(value) -> str:
    text = _req(value, 'ip')
    try:
        return str(ipaddress.ip_address(text))
    except ValueError as exc:
        raise ValueError('invalid IP address') from exc


# Supported management actions -> native PZ RCON command.
USER_ACTIONS = (
    'adduser', 'removeuserfromwhitelist', 'setaccesslevel',
    'grantadmin', 'removeadmin', 'setpassword',
    'kickuser', 'banuser', 'unbanuser',
    'addsteamid', 'removesteamid', 'banid', 'unbanid', 'banip', 'unbanip',
)


def build_rcon_command(
    action: str,
    *,
    username: str | None = None,
    password: str | None = None,
    role: str | None = None,
    reason: str | None = None,
    steamid: str | None = None,
    ip: str | None = None,
    ban_ip: bool = False,
    valid_roles: tuple[str, ...] | list[str] | None = None,
) -> str:
    """Translate a management action into a native PZ RCON command string.

    Never touches SQLite; PZ applies + persists. Unknown action -> ValueError.
    """
    if action not in USER_ACTIONS:
        raise ValueError(f'unknown action: {action!r}')

    if action == 'adduser':
        return f'adduser {pz_quote(_req(username, "username"))} {pz_quote(_req(password, "password"))}'
    if action == 'removeuserfromwhitelist':
        return f'removeuserfromwhitelist {pz_quote(_req(username, "username"))}'
    if action == 'setaccesslevel':
        role_name = _req(role, 'role').strip()
        if valid_roles is not None and role_name not in valid_roles:
            raise ValueError(f'invalid role {role_name!r}; valid: {", ".join(valid_roles)}')
        return f'setaccesslevel {pz_quote(_req(username, "username"))} {role_name}'
    if action == 'grantadmin':
        return f'grantadmin {pz_quote(_req(username, "username"))}'
    if action == 'removeadmin':
        # NOTE: PZ native `removeadmin` is broken/no-op in Build 42 (sends empty
        # role -> "Access Level '' unknown"); demote with setaccesslevel -> user.
        return f'setaccesslevel {pz_quote(_req(username, "username"))} user'
    if action == 'setpassword':
        return f'setpassword {pz_quote(_req(username, "username"))} {pz_quote(_req(password, "password"))}'
    if action == 'kickuser':
        cmd = f'kickuser {pz_quote(_req(username, "username"))}'
        if reason:
            cmd += f' -r {pz_quote(reason)}'
        return cmd
    if action == 'banuser':
        cmd = f'banuser {pz_quote(_req(username, "username"))}'
        if ban_ip:
            cmd += ' -ip'
        if reason:
            cmd += f' -r {pz_quote(reason)}'
        return cmd
    if action == 'unbanuser':
        return f'unbanuser {pz_quote(_req(username, "username"))}'
    if action == 'addsteamid':
        return f'addsteamid {_steamid(steamid)}'
    if action == 'removesteamid':
        return f'removesteamid {_steamid(steamid)}'
    if action == 'banid':
        return f'banid {_steamid(steamid)}'
    if action == 'unbanid':
        return f'unbanid {_steamid(steamid)}'
    if action == 'banip':
        return f'banip {_ip(ip)}'
    if action == 'unbanip':
        return f'unbanip {_ip(ip)}'
    raise ValueError(f'unknown action: {action!r}')  # pragma: no cover


# ---------------------------------------------------------------------------
# Command transport: RCON first, console FIFO fallback
# ---------------------------------------------------------------------------

CONSOLE_SETTLE_SECONDS = 0.2
RCON_PROBE_TIMEOUT = 0.75
RCON_STATUS_TTL = 2.0
_RCON_STATUS_CACHE: dict[tuple, tuple[float, dict]] = {}


def rcon_status(servername: str | None = None) -> dict:
    """Whether mutations can be delivered right now.

    RCON enabled: probe a real TCP connect + auth. Until PZ accepts RCON the
    result is ``ready=False`` / ``reason='rcon-not-ready'``. RCON disabled:
    fall back to the console FIFO, as before. Results are cached briefly so a
    page render does not open several probe connections.
    """
    try:
        from . import rcon_config

        cfg = rcon_config.resolve_rcon_config(servername=servername)
    except Exception:  # noqa: BLE001 - status display must never break
        logger.debug('Could not resolve RCON config for status', exc_info=True)
        return {'configured': False, 'ready': False, 'transport': '',
                'reason': 'rcon-config'}

    if not pz_server.is_running():
        return {'configured': bool(cfg.rcon_enabled), 'ready': False,
                'transport': '', 'reason': 'pz-not-running'}
    if pz_server.is_starting() or pz_server.is_stopping():
        return {'configured': bool(cfg.rcon_enabled), 'ready': False,
                'transport': '', 'reason': 'rcon-not-ready'}

    if not cfg.rcon_enabled:
        if pz_server.console_available():
            return {'configured': False, 'ready': True,
                    'transport': 'console', 'reason': ''}
        return {'configured': False, 'ready': False, 'transport': '',
                'reason': 'console-unavailable'}

    key = (
        servername or '',
        str(cfg.host),
        int(cfg.port),
        hash(str(cfg.password or '')),
    )
    now = time.monotonic()
    cached = _RCON_STATUS_CACHE.get(key)
    if cached is not None and now - cached[0] < RCON_STATUS_TTL:
        return dict(cached[1])

    reason = ''
    ready = False
    try:
        from . import rcon

        timeout = min(RCON_PROBE_TIMEOUT, float(cfg.timeout or RCON_PROBE_TIMEOUT))
        with rcon.RconClient(cfg.host, cfg.port, cfg.password, timeout=timeout) as client:
            client.authenticate()
        ready = True
    except Exception as exc:  # noqa: BLE001 - classify for the UI
        from . import rcon

        if isinstance(exc, rcon.RconAuthError):
            reason = 'rcon-auth'
        else:
            reason = 'rcon-not-ready'

    result = {
        'configured': True,
        'ready': ready,
        'transport': 'rcon' if ready else ('waiting' if reason == 'rcon-not-ready' else ''),
        'reason': reason,
    }
    _RCON_STATUS_CACHE[key] = (now, dict(result))
    return result


def user_management_lock() -> dict:
    """Profile lock + RCON readiness; blocks mutations until RCON answers."""
    lock = profile_lock()
    status = rcon_status(lock['active'] or lock['selected'])
    lock['rcon'] = status
    if lock.get('starting') and lock.get('reason') == 'pz-not-running':
        lock['reason'] = 'rcon-not-ready'
    if not lock['locked'] and not status['ready']:
        lock['locked'] = True
        lock['reason'] = status.get('reason') or 'rcon-not-ready'
    return lock


def available_transport(servername: str | None = None) -> str:
    """Preferred transport: ``'rcon'``, ``'console'``, ``'waiting'`` or ``''``."""
    return rcon_status(servername).get('transport', '')


# ---------------------------------------------------------------------------
# Moderation / anti-cheat read-only views
# ---------------------------------------------------------------------------

# PZ `userlog.type` values (zombie.network.Userlog$UserlogType).
USERLOG_TYPES = (
    'AdminLog', 'Kicked', 'Banned', 'DupeItem', 'LuaChecksum',
    'WarningPoint', 'UnauthorizedPacket', 'SuspiciousActivity',
)


def list_userlog(servername: str | None = None, limit: int = 500) -> list[dict]:
    """Read the PZ moderation/anti-cheat audit log (newest first).

    `amount` is PZ's warning/suspicion-point quantity for `WarningPoint` and
    `SuspiciousActivity`; for other types it is usually a counter.
    """
    try:
        limit = max(1, min(int(limit), 5000))
    except (TypeError, ValueError):
        limit = 500
    conn = _readonly_conn(pz_db_path(servername))
    try:
        rows = conn.execute(
            'SELECT id, username, type, text, issuedBy, amount, lastUpdate '
            'FROM userlog ORDER BY id DESC LIMIT ?',
            (limit,),
        ).fetchall()
    except sqlite3.Error as exc:
        raise PzDbError(f'cannot read userlog: {exc}') from exc
    finally:
        conn.close()
    return [
        {
            'id': r['id'],
            'username': (r['username'] or '').strip(),
            'type': (r['type'] or '').strip(),
            'text': (r['text'] or '').strip(),
            'issued_by': (r['issuedBy'] or '').strip(),
            'amount': int(r['amount'] or 0),
            'last_update': (r['lastUpdate'] or '').strip(),
        }
        for r in rows
    ]


def moderation_summary(servername: str | None = None) -> dict:
    """Per-user warning/suspicion/ban/kick totals plus global counters."""
    events = list_userlog(servername=servername, limit=5000)
    users = list_users(servername=servername)
    by_name: dict[str, dict] = {}
    for user in users:
        name = (user.get('username') or '').strip()
        if not name:
            continue
        by_name[name] = {
            'username': name,
            'role_name': user.get('role_name') or '',
            'steamid': user.get('steamid') or '',
            'last_connection': user.get('lastConnection') or '',
            'warning_points': 0,
            'suspicion_points': 0,
            'kicks': 0,
            'bans': 0,
            'notes': 0,
            'suspicious_events': 0,
            'dupe_items': 0,
            'lua_checksum': 0,
            'unauthorized_packets': 0,
            'total_events': 0,
            'last_update': '',
        }

    totals = {name: 0 for name in USERLOG_TYPES}
    for event in events:
        name = event['username']
        kind = event['type']
        amount = max(0, event['amount'])
        totals[kind] = totals.get(kind, 0) + 1
        if not name:
            continue
        row = by_name.setdefault(name, {
            'username': name, 'role_name': '', 'steamid': '',
            'last_connection': '', 'warning_points': 0,
            'suspicion_points': 0, 'kicks': 0, 'bans': 0, 'notes': 0,
            'suspicious_events': 0, 'dupe_items': 0, 'lua_checksum': 0,
            'unauthorized_packets': 0, 'total_events': 0, 'last_update': '',
        })
        row['total_events'] += 1
        if event['last_update'] and not row['last_update']:
            row['last_update'] = event['last_update']
        if kind == 'WarningPoint':
            row['warning_points'] += amount
        elif kind == 'SuspiciousActivity':
            row['suspicion_points'] += amount
            row['suspicious_events'] += 1
        elif kind == 'Kicked':
            row['kicks'] += 1
        elif kind == 'Banned':
            row['bans'] += 1
        elif kind == 'AdminLog':
            row['notes'] += 1
        elif kind == 'DupeItem':
            row['dupe_items'] += 1
        elif kind == 'LuaChecksum':
            row['lua_checksum'] += 1
        elif kind == 'UnauthorizedPacket':
            row['unauthorized_packets'] += 1

    ranked = sorted(
        by_name.values(),
        key=lambda r: (
            -(r['warning_points'] + r['suspicion_points']),
            -r['bans'], -r['kicks'], r['username'].lower(),
        ),
    )
    return {
        'users': ranked,
        'events': events,
        'types': totals,
        'totals': {
            'warning_points': sum(r['warning_points'] for r in ranked),
            'suspicion_points': sum(r['suspicion_points'] for r in ranked),
            'kicks': sum(r['kicks'] for r in ranked),
            'bans': sum(r['bans'] for r in ranked),
            'users_at_risk': sum(
                1 for r in ranked
                if r['warning_points'] or r['suspicion_points'] or r['bans']
            ),
        },
    }


def list_tickets(servername: str | None = None) -> dict:
    """Read PZ help tickets. Roots are rows with ``answeredID IS NULL``.

    Answers are separate rows whose ``answeredID`` points to the root ticket.
    """
    conn = _readonly_conn(pz_db_path(servername))
    try:
        rows = conn.execute(
            'SELECT id, message, author, answeredID, viewed FROM tickets ORDER BY id'
        ).fetchall()
    except sqlite3.Error as exc:
        raise PzDbError(f'cannot read tickets: {exc}') from exc
    finally:
        conn.close()

    roots: list[dict] = []
    answers: dict[int, dict] = {}
    for r in rows:
        item = {
            'id': r['id'],
            'author': (r['author'] or '').strip(),
            'message': (r['message'] or '').strip(),
            'viewed': bool(r['viewed']),
            'answered_id': r['answeredID'],
            'answer': None,
        }
        if r['answeredID'] is None:
            roots.append(item)
        else:
            answers[int(r['answeredID'])] = item
    for root in roots:
        root['answer'] = answers.get(root['id'])
    pending = [t for t in roots if not t['answer']]
    answered = [t for t in roots if t['answer']]
    return {
        'all': roots,
        'pending': pending,
        'answered': answered,
        'unread': sum(1 for t in roots if not t['viewed']),
    }


AUTH_TYPES = {
    1: 'Username & password',
    2: 'Google Auth',
    3: 'Two-factor',
}


def user_profile(username: str, servername: str | None = None) -> dict | None:
    """Everything read-only we know about one PZ whitelist user."""
    wanted = (username or '').strip().casefold()
    if not wanted:
        return None
    users = list_users(servername=servername)
    user = next(
        (u for u in users if (u.get('username') or '').strip().casefold() == wanted),
        None,
    )
    if user is None:
        return None

    summary = moderation_summary(servername=servername)
    mod_row = next(
        (r for r in summary['users'] if r['username'].casefold() == wanted),
        None,
    )
    events = [
        e for e in summary['events']
        if e['username'].casefold() == wanted
    ]
    bans = [
        e for e in list_bans(servername=servername).get('entries', [])
        if (e.get('username') or '').casefold() == wanted
        or (
            user.get('steamid')
            and (e.get('steamid') or '') == user.get('steamid')
        )
    ]
    tickets = [
        t for t in list_tickets(servername=servername).get('all', [])
        if (t.get('author') or '').casefold() == wanted
    ]

    auth_type = int(user.get('authType') or 1)
    # PZ only uses googleKey as a second factor for authType 2/3. A stale
    # key on a password-only account must not be reported as enabled 2FA.
    has_2fa = auth_type in (2, 3) and bool((user.get('googleKey') or '').strip())
    return {
        'user': user,
        'auth_type': auth_type,
        'auth_type_name': AUTH_TYPES.get(auth_type, str(auth_type)),
        'has_2fa': has_2fa,
        'warning_points': mod_row['warning_points'] if mod_row else 0,
        'suspicion_points': mod_row['suspicion_points'] if mod_row else 0,
        'kicks': mod_row['kicks'] if mod_row else 0,
        'bans_count': mod_row['bans'] if mod_row else 0,
        'notes': mod_row['notes'] if mod_row else 0,
        'suspicious_events': mod_row['suspicious_events'] if mod_row else 0,
        'dupe_items': mod_row['dupe_items'] if mod_row else 0,
        'lua_checksum': mod_row['lua_checksum'] if mod_row else 0,
        'unauthorized_packets': mod_row['unauthorized_packets'] if mod_row else 0,
        'last_update': mod_row['last_update'] if mod_row else '',
        'events': events,
        'bans': bans,
        'tickets': tickets,
    }


def execute_command(command: str, *, servername: str | None = None) -> dict:
    """Deliver one user-management command via RCON or the console FIFO.

    Returns ``{'transport': 'rcon'|'console', 'output': str,
    'confirmed': bool}``. RCON is used when configured; otherwise the command
    is written to the PZ console FIFO and a short settle delay lets PZ apply
    and persist it before the caller re-reads the database. The console has no
    response channel, so ``confirmed`` is False in that case.

    Raises :class:`PzUserCommandError` when neither transport is available or
    RCON fails.
    """
    from . import rcon, rcon_config

    try:
        cfg = rcon_config.resolve_rcon_config(servername=servername)
    except Exception as exc:  # noqa: BLE001
        raise PzUserCommandError(f'Could not resolve RCON settings: {exc}') from exc

    if cfg.rcon_enabled:
        try:
            output = rcon.rcon_execute(
                cfg.host, cfg.port, cfg.password, command, timeout=cfg.timeout
            )
        except rcon.RconAuthError as exc:
            raise PzUserCommandError(str(exc), kind='auth') from exc
        except rcon.RconError as exc:
            raise PzUserCommandError(str(exc), kind='rcon') from exc
        return {'transport': 'rcon', 'output': output, 'confirmed': True}

    if pz_server.send_console_command(command):
        time.sleep(CONSOLE_SETTLE_SECONDS)
        return {'transport': 'console', 'output': '', 'confirmed': False}

    raise PzUserCommandError(
        'RCON is not enabled and the PZ console is unavailable. '
        'Set an RCON password or restart PZ from the manager.'
    )
