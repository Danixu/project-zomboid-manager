"""Resolve RCON connection settings for the local Project Zomboid server.

The manager runs on the same host/container as PZ, so RCON connects to
localhost by default. Values are read from the selected PZ server INI
(`RCONPort`, `RCONPassword`, `IP`) and app-level settings, with env overrides:

- ``PZ_RCON_HOST``   (default: `IP` from the PZ ini if it's a concrete
  address, else ``127.0.0.1``)
- ``PZ_RCON_PORT``   (default: `RCONPort` from the PZ ini, else ``27015``)
- ``PZ_RCON_PASSWORD`` (default: `RCONPassword` from the PZ ini / app
  ``RCONPASSWORD``; **RCON is disabled when empty**)
- ``PZ_RCON_TIMEOUT``  (seconds, default ``5``)

Nothing here is a secret log; the password is only used to authenticate the
RCON connection and is never returned to clients.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass

from . import pz_config
from .rcon import DEFAULT_RCON_PORT, DEFAULT_TIMEOUT

logger = logging.getLogger(__name__)

_LOOPBACK = {'', '0.0.0.0', '::', '*', 'any'}


@dataclass
class RconConfig:
    host: str
    port: int
    password: str
    timeout: float

    @property
    def rcon_enabled(self) -> bool:
        """RCON only works when a password is configured."""
        return bool(self.password.strip())

    @property
    def endpoint(self) -> str:
        return f'{self.host}:{self.port}'

    def safe_dict(self) -> dict:
        """Public view — NEVER exposes the password."""
        return {
            'host': self.host,
            'port': self.port,
            'endpoint': self.endpoint,
            'rcon_enabled': self.rcon_enabled,
        }


def _to_int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _to_float(value, default: float) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def resolve_rcon_config(servername: str | None = None) -> RconConfig:
    """Build RCON settings from PZ ini + app settings + env (env wins).

    `servername`: read `RCONPort`/`RCONPassword`/`IP` from `<CACHEDIR>/Server/
    <servername>.ini`. Default: the **app-selected** profile. For talking to a
    *running* PZ on a specific profile, pass `server.pz_server.active_server_name()`.
    """
    try:
        ini = pz_config.read_server_ini(servername=servername)
    except Exception:  # noqa: BLE001 - never let config reading break the page
        logger.warning(
            'Could not read RCON settings from the server INI (%s)',
            servername,
            exc_info=True,
        )
        ini = {}
    try:
        app = pz_config.load()
    except Exception:  # noqa: BLE001
        logger.warning('Could not read app settings for RCON', exc_info=True)
        app = {}

    # --- host ---
    host = os.environ.get('PZ_RCON_HOST', '').strip()
    if not host:
        bind_ip = (ini.get('IP') or '').strip()
        host = bind_ip if bind_ip and bind_ip.lower() not in _LOOPBACK else '127.0.0.1'

    # --- port ---
    port = _to_int(os.environ.get('PZ_RCON_PORT'), _to_int(ini.get('RCONPort'), DEFAULT_RCON_PORT))
    if not (0 < port < 65536):
        port = DEFAULT_RCON_PORT

    # --- password (never exposed) ---
    password = os.environ.get('PZ_RCON_PASSWORD')
    if password is None:
        password = ini.get('RCONPassword') or app.get('RCONPASSWORD') or ''

    timeout = _to_float(os.environ.get('PZ_RCON_TIMEOUT'), DEFAULT_TIMEOUT)

    return RconConfig(host=host, port=port, password=password, timeout=timeout)
