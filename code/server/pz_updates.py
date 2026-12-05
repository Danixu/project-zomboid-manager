"""Check whether the PZ dedicated server is up to date with Steam.

The installed build is read from the Steam appmanifest. The published build is
queried from SteamCMD for the profile's update branch (``public`` or
``pre-release``). SteamCMD is slow, so its result is cached for several hours;
the installed manifest is cheap and is re-read every time.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import pz_config

logger = logging.getLogger(__name__)

APP_ID = '380870'
BUILD_CACHE_TTL = 6 * 60 * 60.0
ERROR_CACHE_TTL = 10 * 60.0
STEAMCMD_TIMEOUT = 60.0

_CACHE: dict[str, tuple[float, str | None, str]] = {}
_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_CHECKING = False

_BUILD_RE = re.compile(r'"buildid"\s+"(\d+)"')
_BRANCH_BLOCK_RE = re.compile(r'"branches"\s*\{(.*?)\n\s*"privatebranches"', re.S)


def _install_dir() -> Path | None:
    return pz_config.server_install_dir()


def installed_build() -> str | None:
    install = _install_dir()
    if install is None:
        return None
    manifest = install / 'steamapps' / f'appmanifest_{APP_ID}.acf'
    try:
        text = manifest.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    match = _BUILD_RE.search(text)
    return match.group(1) if match else None


def _steamcmd() -> Path | None:
    cmd_dir = os.environ.get('STEAMCMDDIR') or ''
    for candidate in (
        Path(cmd_dir) / 'steamcmd.sh' if cmd_dir else None,
        Path('/home/steam/steamcmd/steamcmd.sh'),
    ):
        if candidate is not None and candidate.is_file():
            return candidate
    found = shutil.which('steamcmd')
    return Path(found) if found else None


def _parse_branch_build(output: str, branch: str) -> str | None:
    output = re.sub(r'\x1b\[[0-9;]*m', '', output or '')
    block = _BRANCH_BLOCK_RE.search(output)
    if block is None:
        return None
    branch_block = re.search(
        rf'"{re.escape(branch)}"\s*\{{(.*?)\}}', block.group(1), re.S,
    )
    if branch_block is None:
        return None
    build = _BUILD_RE.search(branch_block.group(1))
    return build.group(1) if build else None


def _published_build(branch: str) -> tuple[str | None, str]:
    steamcmd = _steamcmd()
    if steamcmd is None:
        return None, 'steamcmd-missing'
    command = [
        str(steamcmd),
        '+login', 'anonymous',
        '+app_info_update', '1',
        '+app_info_print', APP_ID,
        '+quit',
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=STEAMCMD_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, 'timeout'
    except OSError:
        return None, 'steamcmd-error'
    output = (result.stdout or '') + '\n' + (result.stderr or '')
    build = _parse_branch_build(output, branch)
    if build is None:
        return None, 'parse-error'
    return build, ''


def _cached_published(branch: str) -> tuple[str | None, str]:
    entry = _CACHE.get(branch)
    if entry is not None and time.monotonic() < entry[0]:
        return entry[1], entry[2]
    with _LOCK:
        entry = _CACHE.get(branch)
        if entry is not None and time.monotonic() < entry[0]:
            return entry[1], entry[2]
        build, error = _published_build(branch)
        ttl = BUILD_CACHE_TTL if build else ERROR_CACHE_TTL
        _CACHE[branch] = (time.monotonic() + ttl, build, error)
        return build, error


def _branch(servername: str | None) -> str:
    try:
        return str(
            pz_config.load(servername).get('STEAMAPPBRANCH') or 'public'
        ).strip() or 'public'
    except Exception:  # noqa: BLE001 - status must never break the page
        logger.debug('Could not read the PZ update branch', exc_info=True)
        return 'public'


def _cached_result(branch: str, installed: str | None) -> dict | None:
    entry = _CACHE.get(branch)
    if entry is None or time.monotonic() >= entry[0]:
        return None
    published, error = entry[1], entry[2]
    return {
        'ok': bool(published),
        'branch': branch,
        'installed': installed or '',
        'published': published or '',
        'update_available': bool(installed and published and installed != published),
        'error': error,
    }


def cached_check(servername: str | None = None) -> dict:
    """Current result without running SteamCMD. Returns checking=True if cold."""
    branch = _branch(servername)
    installed = installed_build()
    result = _cached_result(branch, installed)
    if result is not None:
        return result
    return {
        'ok': False,
        'checking': True,
        'branch': branch,
        'installed': installed or '',
        'published': '',
        'update_available': False,
        'error': '',
    }


def _warm(branch: str) -> None:
    global _CHECKING
    try:
        _cached_published(branch)
    finally:
        with _STATE_LOCK:
            _CHECKING = False


def start_check_async(servername: str | None = None) -> None:
    """Start a background SteamCMD check when the cache is cold."""
    global _CHECKING
    branch = _branch(servername)
    if _cached_result(branch, installed_build()) is not None:
        return
    with _STATE_LOCK:
        if _CHECKING:
            return
        _CHECKING = True
    threading.Thread(target=_warm, args=(branch,), daemon=True).start()


def check(servername: str | None = None) -> dict:
    """Return installed/published build status for the selected branch."""
    branch = _branch(servername)
    installed = installed_build()
    published, error = _cached_published(branch)
    update_available = bool(
        installed and published and installed != published
    )
    return {
        'ok': bool(published),
        'branch': branch,
        'installed': installed or '',
        'published': published or '',
        'update_available': update_available,
        'error': error,
    }
