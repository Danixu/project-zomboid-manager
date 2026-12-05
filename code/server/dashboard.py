"""Small read-only dashboard snapshot for the home page.

Everything here is best-effort: a missing PZ install, database, process or
RCON endpoint must never break the home page. The JSON endpoint reuses the
same snapshot; the template renders an initial version server-side.
"""

from __future__ import annotations

import logging

from . import pz_config, pz_server, pz_stats, pz_users, rcon, rcon_config

logger = logging.getLogger(__name__)

RCON_DASHBOARD_TIMEOUT = 2.0


def _count_ids(value: str) -> int:
    return len([item for item in (value or '').split(';') if item.strip()])


def _fmt_uptime(seconds) -> str:
    if seconds is None:
        return ''
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f'{days}d {hours}h'
    if hours:
        return f'{hours}h {minutes}m'
    if minutes:
        return f'{minutes}m {secs}s'
    return f'{secs}s'


def _fmt_bytes(value) -> str:
    size = float(value or 0)
    if size <= 0:
        return '0 B'
    units = ['B', 'KB', 'MB', 'GB']
    index = 0
    while size >= 1024 and index < len(units) - 1:
        size /= 1024
        index += 1
    return (f'{size:.0f} {units[index]}' if index == 0
            else f'{size:.1f} {units[index]}')


def parse_players_output(output: str) -> list[str]:
    """Parse the names from PZ's RCON ``players`` response."""
    names: list[str] = []
    for line in (output or '').splitlines():
        line = line.strip()
        if not line or line.lower().startswith('players connected'):
            continue
        name = line.lstrip('-* ').strip()
        if not name:
            continue
        if name.lower().startswith(('players connected', 'no players')):
            continue
        names.append(name)
    return names


def _online_players(servername: str | None) -> dict:
    if pz_server.is_running():
        cached = pz_stats.cached_online_players(servername)
        if cached is not None:
            return {'count': len(cached), 'names': cached, 'error': None}
    try:
        config = rcon_config.resolve_rcon_config(servername=servername)
    except Exception:  # noqa: BLE001
        logger.debug(
            'Could not resolve RCON config for dashboard (%s)',
            servername,
            exc_info=True,
        )
        return {'count': None, 'names': [], 'error': 'rcon'}
    if not config.rcon_enabled:
        return {'count': None, 'names': [], 'error': 'disabled'}
    try:
        output = rcon.rcon_execute(
            config.host, config.port, config.password, 'players',
            timeout=min(config.timeout, RCON_DASHBOARD_TIMEOUT),
        )
    except rcon.RconAuthError:
        return {'count': None, 'names': [], 'error': 'auth'}
    except rcon.RconError:
        return {'count': None, 'names': [], 'error': 'rcon'}
    names = parse_players_output(output)
    return {'count': len(names), 'names': names, 'error': None}


def _user_counts(servername: str | None) -> tuple[int | None, int | None]:
    users = None
    bans = None
    try:
        users = len(pz_users.list_users(servername=servername))
    except pz_users.PzDbError:
        pass
    try:
        bans = len(pz_users.list_bans(servername=servername).get('entries', []))
    except pz_users.PzDbError:
        pass
    return users, bans


def _config_counts(servername: str | None) -> tuple[int | None, int | None, int | None]:
    workshop = mods = maps = None
    try:
        config = pz_config.load(servername)
        workshop = _count_ids(config.get('WORKSHOP_IDS', ''))
        mods = _count_ids(config.get('MOD_IDS', ''))
    except Exception:  # noqa: BLE001
        logger.warning(
            'Could not read Workshop/mod counts for %s',
            servername,
            exc_info=True,
        )
    try:
        ini = pz_config.read_server_ini(servername)
        maps = _count_ids(ini.get('Map', ''))
    except Exception:  # noqa: BLE001
        logger.warning(
            'Could not read map count for %s', servername, exc_info=True
        )
    return workshop, mods, maps


def _log_info() -> dict:
    try:
        stat = pz_server.log_file().stat()
        return {
            'size': stat.st_size,
            'size_text': _fmt_bytes(stat.st_size),
            'mtime': stat.st_mtime,
        }
    except OSError:
        return {'size': 0, 'size_text': '0 B', 'mtime': None}


def snapshot(
    *,
    include_status: bool = True,
    include_users: bool = True,
    include_config: bool = True,
    query_rcon: bool = True,
) -> dict:
    """Return the dashboard data the current permissions allow."""
    selected = pz_users.selected_server_name()
    active = pz_users.active_server_name()
    server_name = active or selected
    running = pz_server.is_running()
    starting = pz_server.is_starting()
    stopping = pz_server.is_stopping()
    status = (
        'stopping' if stopping else
        'starting' if starting else
        'running' if running else
        'stopped'
    )

    data = {
        'server_name': server_name,
        'selected_name': selected,
        'profile_mismatch': bool(include_status and active and selected and active != selected),
    }

    if include_status:
        if not running:
            players = {
                'count': None, 'names': [],
                'error': 'starting' if starting else ('stopping' if stopping else 'offline'),
            }
        elif not query_rcon:
            players = {'count': None, 'names': [], 'error': 'pending'}
        else:
            players = _online_players(server_name)
        uptime_seconds = pz_server.process_uptime_seconds() if running else None
        data.update({
            'status': status,
            'running': running,
            'starting': starting,
            'stopping': stopping,
            'version': pz_server.get_pz_version(),
            'uptime': _fmt_uptime(uptime_seconds),
            'uptime_seconds': uptime_seconds,
            'players': players,
            'log': _log_info(),
        })
    else:
        data.update({
            'status': None,
            'running': False,
            'starting': False,
            'stopping': False,
            'version': None,
            'uptime': '',
            'uptime_seconds': None,
            'players': {'count': None, 'names': [], 'error': None},
            'log': None,
        })

    if include_users:
        users, bans = _user_counts(server_name)
        data['users'] = users
        data['bans'] = bans
    else:
        data['users'] = None
        data['bans'] = None

    if include_config:
        workshop, mods, maps = _config_counts(server_name)
        data['workshop'] = workshop
        data['mods'] = mods
        data['maps'] = maps
    else:
        data['workshop'] = None
        data['mods'] = None
        data['maps'] = None

    return data
