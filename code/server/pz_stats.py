"""Read Project Zomboid's native RCON ``stats`` metrics.

PZ exposes a small statistics tree over RCON (Build 42):

    stats list                 -> game, performance, pool, connection, network
    stats game all             -> players, zombies, loaded cells, ...
    stats performance all      -> fps, memory, update periods, pools
    stats connection all       -> daily kill/death counters
    stats network all          -> bps, packet loss, buffers

The values come from PZ itself, so they are much more meaningful than only
container CPU/RAM. This module is deliberately read-only: it never writes the
PZ database and never starts/stops the server.
"""

from __future__ import annotations

import copy
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime

from django.utils import timezone

from . import pz_server, rcon, rcon_config

DEFAULT_TIMEOUT = 2.0
SUMMARY_CACHE_TTL = 15.0
_SUMMARY_CACHE: dict[tuple, tuple[float, dict]] = {}
_PLAYERS_CACHE: dict[str, tuple[float, tuple[str, ...]]] = {}

STATS_GROUPS = ('game', 'performance', 'connection', 'network')


class PzStatsError(Exception):
    """A native PZ statistics request could not be completed.

    ``kind`` is ``offline`` (PZ not running), ``disabled`` (no RCON password),
    ``auth`` (bad RCON password) or ``rcon`` (other transport error).
    """

    def __init__(self, message: str, kind: str = 'rcon'):
        super().__init__(message)
        self.kind = kind


@dataclass
class PzStats:
    """Parsed PZ statistics for one poll."""

    groups: dict[str, dict[str, float]] = field(default_factory=dict)
    fetched_at: datetime | None = None
    servername: str = ''
    worldgen: str = ''
    online_players: list[str] = field(default_factory=list)

    @property
    def game(self) -> dict[str, float]:
        return self.groups.get('game', {})

    @property
    def performance(self) -> dict[str, float]:
        return self.groups.get('performance', {})

    @property
    def connection(self) -> dict[str, float]:
        return self.groups.get('connection', {})

    @property
    def network(self) -> dict[str, float]:
        return self.groups.get('network', {})

    def number(self, group: str, key: str, default: float = 0.0) -> float:
        try:
            return float(self.groups.get(group, {}).get(key, default))
        except (TypeError, ValueError):
            return default

    def summary(self) -> dict:
        """Flat, UI-friendly view (subset of all native stats)."""
        game, perf = self.game, self.performance
        conn, net = self.connection, self.network
        player_deaths = sum(
            self.number('connection', key)
            for key in (
                'players-killed-by-fire-today',
                'players-killed-by-zombie-today',
                'players-killed-by-player-today',
            )
        )
        return {
            'players': int(self.number('game', 'players')),
            'zombies_total': int(self.number('game', 'zombies-total')),
            'zombies_simulated': int(self.number('game', 'zombies-simulated')),
            'zombies_loaded': int(self.number('game', 'zombies-loaded')),
            'zombies_culled': int(self.number('game', 'zombies-culled')),
            'loaded_cells': int(self.number('game', 'loaded-cells')),
            'animals_instances': int(self.number('game', 'animals-instances')),
            'fps': round(self.number('performance', 'fps'), 2),
            'memory_used_mb': round(self.number('performance', 'memory-used'), 1),
            'memory_max_mb': round(self.number('performance', 'memory-max'), 1),
            'memory_free_mb': round(self.number('performance', 'memory-free'), 1),
            'update_period_ms': round(
                self.number('performance', 'avg-update-period'), 2
            ),
            'net_tx_bps': round(self.number('network', 'sent-bps'), 1),
            'net_rx_bps': round(self.number('network', 'received-bps'), 1),
            'packet_loss': round(self.number('network', 'packet-loss-total'), 2),
            'kills_today': int(self.number('connection', 'zombies-killed-today')),
            'player_deaths_today': int(player_deaths),
            'zombified_today': int(
                self.number('connection', 'zombified-players-today')
            ),
            'burned_corpses_today': int(
                self.number('connection', 'burned-corpses-today')
            ),
            # Keep the raw groups for advanced/debug consumers.
            'raw': {
                'game': game,
                'performance': perf,
                'connection': conn,
                'network': net,
            },
        }


def parse_players_output(output: str) -> list[str]:
    """Parse PZ RCON ``players`` output (names, one per line)."""
    names: list[str] = []
    for raw_line in (output or '').splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith('players connected'):
            continue
        name = line.lstrip('-* ').strip()
        if not name or name.lower().startswith(('players connected', 'no players')):
            continue
        names.append(name)
    return names


def parse_stats_output(output: str) -> dict[str, float]:
    """Parse PZ ``stats <group> all`` output into ``{name: value}``.

    Lines look like ``zombies-total: 123.0``. Keys may contain spaces/dashes
    (pool counters); values are floats. Non-numeric lines are ignored.
    """
    parsed: dict[str, float] = {}
    for raw_line in (output or '').splitlines():
        line = raw_line.strip()
        if not line or ':' not in line:
            continue
        key, _, value = line.partition(':')
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        try:
            number = float(value)
        except ValueError:
            continue
        if math.isfinite(number):
            parsed[key] = number
    return parsed


def _resolve_config(servername: str | None):
    active = pz_server.active_server_name()
    return rcon_config.resolve_rcon_config(
        servername=servername or active
    )


def collect(
    *,
    servername: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    include_worldgen: bool = False,
) -> PzStats:
    """Poll PZ's native stats over one authenticated RCON connection.

    Raises :class:`PzStatsError` when PZ is offline, RCON is disabled, auth
    fails or the transport fails. The caller decides whether to show that as
    an empty card or an error badge.
    """
    if not pz_server.is_running():
        raise PzStatsError('Project Zomboid server is not running.', kind='offline')

    cfg = _resolve_config(servername)
    if not cfg.rcon_enabled:
        raise PzStatsError('RCON is disabled for this server.', kind='disabled')

    try:
        from . import pz_config

        fallback_name = pz_config.selected_profile_name() or ''
    except Exception:  # noqa: BLE001 - profile name is best-effort
        logging.getLogger(__name__).debug(
            'Could not read the fallback profile name', exc_info=True
        )
        fallback_name = ''
    result = PzStats(
        servername=servername or pz_server.active_server_name() or fallback_name
    )
    try:
        commands = [f'stats {group} all' for group in STATS_GROUPS]
        if include_worldgen:
            commands.append('worldgen status')
        commands.append('players')
        with rcon.RconClient(cfg.host, cfg.port, cfg.password, timeout=timeout) as client:
            client.authenticate()
            outputs = client.command_batch(commands)
        for group, output in zip(STATS_GROUPS, outputs):
            result.groups[group] = parse_stats_output(output)
        worldgen_index = len(STATS_GROUPS) if include_worldgen else None
        if worldgen_index is not None and len(outputs) > worldgen_index:
            worldgen = outputs[worldgen_index].strip()
            # PZ returns "Generating map: 0/0 ..." when idle.
            if '0/0' in worldgen or 'not running' in worldgen.lower():
                worldgen = ''
            result.worldgen = worldgen
        if outputs:
            result.online_players = parse_players_output(outputs[-1])
    except rcon.RconAuthError as exc:
        raise PzStatsError(str(exc), kind='auth') from exc
    except rcon.RconError as exc:
        raise PzStatsError(str(exc), kind='rcon') from exc

    result.fetched_at = timezone.now()
    return result


def _cache_key(kwargs: dict) -> tuple:
    include_worldgen = bool(kwargs.get('include_worldgen'))
    servername = kwargs.get('servername') or pz_server.active_server_name() or ''
    return (servername, include_worldgen)


def _summary_payload(stats: PzStats, error: PzStatsError | None = None) -> dict:
    if error is not None:
        return {
            'ok': False,
            'error': error.kind,
            'message': str(error),
            'summary': None,
            'worldgen': '',
            'fetched_at': None,
            'servername': stats.servername if stats else '',
        }
    return {
        'ok': True,
        'error': None,
        'message': '',
        'summary': stats.summary(),
        'worldgen': stats.worldgen,
        'fetched_at': stats.fetched_at.isoformat() if stats.fetched_at else None,
        'servername': stats.servername,
    }


def cache_stats(stats: PzStats) -> dict:
    """Store a freshly collected snapshot for the status endpoints.

    Called by the background sampler every 10 s. It uses the same key as
    ``collect_summary(include_worldgen=True)`` so page loads never need RCON.
    It also caches the online player names for the home dashboard and map.
    """
    now = time.monotonic()
    payload = _summary_payload(stats)
    key = _cache_key({
        'servername': stats.servername,
        'include_worldgen': True,
    })
    _SUMMARY_CACHE[key] = (now, copy.deepcopy(payload))
    player_key = stats.servername or pz_server.active_server_name() or ''
    _PLAYERS_CACHE[player_key] = (now, tuple(stats.online_players))
    return payload


def cached_online_players(servername: str | None = None) -> list[str] | None:
    """Online player names from the last sampler tick, or None if stale."""
    key = servername or pz_server.active_server_name() or ''
    cached = _PLAYERS_CACHE.get(key)
    if cached is None:
        return None
    if time.monotonic() - cached[0] >= SUMMARY_CACHE_TTL:
        _PLAYERS_CACHE.pop(key, None)
        return None
    return list(cached[1])


def clear_summary_cache() -> None:
    _SUMMARY_CACHE.clear()
    _PLAYERS_CACHE.clear()


def collect_summary(**kwargs) -> dict:
    """Return ``{ok, error, summary, worldgen, fetched_at}`` and never raise.

    Results are cached for a few seconds so several page loads/tabs do not
    trigger duplicate RCON round-trips. The background sampler still records
    history independently.
    """
    key = _cache_key(kwargs)
    now = time.monotonic()
    cached = _SUMMARY_CACHE.get(key)
    if cached is not None and now - cached[0] < SUMMARY_CACHE_TTL:
        return copy.deepcopy(cached[1])

    try:
        stats = collect(**kwargs)
    except PzStatsError as exc:
        payload = _summary_payload(None, exc)
    else:
        payload = _summary_payload(stats)
    _SUMMARY_CACHE[key] = (now, copy.deepcopy(payload))
    return payload


def parse_options_output(output: str) -> list[dict[str, str]]:
    """Parse RCON ``showoptions`` (``* Key=Value`` lines) into key/value rows."""
    options: list[dict[str, str]] = []
    for raw_line in (output or '').splitlines():
        line = raw_line.strip()
        if line.startswith('*'):
            line = line[1:].strip()
        if not line or '=' not in line:
            continue
        key, _, value = line.partition('=')
        key = key.strip()
        if not key:
            continue
        options.append({'key': key, 'value': value})
    options.sort(key=lambda item: item['key'].lower())
    return options


def effective_options(*, servername: str | None = None, timeout: float = DEFAULT_TIMEOUT) -> list[dict[str, str]]:
    """Return PZ's live/effective options, sorted by key."""
    if not pz_server.is_running():
        raise PzStatsError('Project Zomboid server is not running.', kind='offline')
    cfg = _resolve_config(servername)
    if not cfg.rcon_enabled:
        raise PzStatsError('RCON is disabled for this server.', kind='disabled')
    try:
        output = rcon.rcon_execute(
            cfg.host, cfg.port, cfg.password, 'showoptions', timeout=timeout
        )
    except rcon.RconAuthError as exc:
        raise PzStatsError(str(exc), kind='auth') from exc
    except rcon.RconError as exc:
        raise PzStatsError(str(exc), kind='rcon') from exc
    return parse_options_output(output)


def check_mods_update(*, servername: str | None = None, timeout: float = 3.0) -> str:
    """Ask PZ to check Workshop updates. The answer is written to logs/chat."""
    if not pz_server.is_running():
        raise PzStatsError('Project Zomboid server is not running.', kind='offline')
    cfg = _resolve_config(servername)
    if not cfg.rcon_enabled:
        raise PzStatsError('RCON is disabled for this server.', kind='disabled')
    try:
        return rcon.rcon_execute(
            cfg.host, cfg.port, cfg.password, 'checkModsNeedUpdate', timeout=timeout
        ).strip()
    except rcon.RconAuthError as exc:
        raise PzStatsError(str(exc), kind='auth') from exc
    except rcon.RconError as exc:
        raise PzStatsError(str(exc), kind='rcon') from exc
