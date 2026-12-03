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

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from . import pz_config, pz_server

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
        merged = {}
    name = (merged.get('SERVERNAME') or '').strip()
    if name:
        return name
    try:
        saved = pz_config.selected_profile_name()
    except Exception:  # noqa: BLE001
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


def list_roles(servername: str | None = None) -> list[dict]:
    """Roles (id, name, description, readonly, position)."""
    conn = _readonly_conn(pz_db_path(servername))
    try:
        rows = conn.execute(
            'SELECT id, name, description, readonly, position FROM role ORDER BY position'
        ).fetchall()
    except sqlite3.Error as exc:
        raise PzDbError(f'cannot read roles: {exc}') from exc
    finally:
        conn.close()
    return [dict(r) for r in rows]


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

    u = pz_quote(username) if username else None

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
        return f'addsteamid {_req(steamid, "steamid")}'
    if action == 'removesteamid':
        return f'removesteamid {_req(steamid, "steamid")}'
    if action == 'banid':
        return f'banid {_req(steamid, "steamid")}'
    if action == 'unbanid':
        return f'unbanid {_req(steamid, "steamid")}'
    if action == 'banip':
        return f'banip {_req(ip, "ip")}'
    if action == 'unbanip':
        return f'unbanip {_req(ip, "ip")}'
    raise ValueError(f'unknown action: {action!r}')  # pragma: no cover


# ---------------------------------------------------------------------------
# Command transport: RCON first, console FIFO fallback
# ---------------------------------------------------------------------------

CONSOLE_SETTLE_SECONDS = 0.2


def available_transport(servername: str | None = None) -> str:
    """Preferred transport for mutations: ``'rcon'``, ``'console'`` or ``''``.

    RCON is preferred because it returns command output and errors. When it is
    disabled (empty ``RCONPassword``), the stdin FIFO is used instead, which
    works without RCON but has no response channel.
    """
    try:
        from . import rcon_config

        if rcon_config.resolve_rcon_config(servername=servername).rcon_enabled:
            return 'rcon'
    except Exception:  # noqa: BLE001 - status display must never break
        pass
    if pz_server.console_available():
        return 'console'
    return ''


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
