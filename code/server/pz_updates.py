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
UPDATE_TIMEOUT = 30 * 60.0

_CACHE: dict[str, tuple[float, str | None, str]] = {}
_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_UPDATE_LOCK = threading.Lock()
_CHECKING = False
_UPDATE_STATE: dict = {
    'running': False,
    'ok': False,
    'error': '',
    'output': '',
    'started_at': None,
    'finished_at': None,
}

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


def steamcmd_path() -> Path | None:
    """Locate the SteamCMD launcher script, or None if it is unavailable."""
    cmd_dir = os.environ.get('STEAMCMDDIR') or ''
    for candidate in (
        Path(cmd_dir) / 'steamcmd.sh' if cmd_dir else None,
        Path('/home/steam/steamcmd/steamcmd.sh'),
    ):
        if candidate is not None and candidate.is_file():
            return candidate
    found = shutil.which('steamcmd')
    return Path(found) if found else None


def _steamcmd() -> Path | None:
    return steamcmd_path()


def invalidate_cache() -> None:
    """Drop cached Steam build info (e.g. after a forced update on start)."""
    with _LOCK:
        _CACHE.clear()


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


def update_status() -> dict:
    """Current background update state (safe snapshot)."""
    with _UPDATE_LOCK:
        return dict(_UPDATE_STATE)


def _output_text(raw) -> str:
    if raw is None:
        return ''
    if isinstance(raw, bytes):
        return raw.decode('utf-8', errors='replace')
    return str(raw)


def _log_steamcmd_output(output: str) -> None:
    for line in re.sub(r'\x1b\[[0-9;]*m', '', output or '').splitlines():
        line = line.rstrip()
        if line:
            logger.info('SteamCMD: %s', line)


def _run_update(branch: str) -> None:
    global _UPDATE_STATE
    steamcmd = _steamcmd()
    install = _install_dir()
    branch_label = branch or 'public'
    with _UPDATE_LOCK:
        _UPDATE_STATE['started_at'] = _UPDATE_STATE.get('started_at') or time.time()
        _UPDATE_STATE['finished_at'] = None
        _UPDATE_STATE['output'] = ''
        _UPDATE_STATE['error'] = ''
        _UPDATE_STATE['ok'] = False

    if steamcmd is None:
        logger.error('PZ server update failed: SteamCMD was not found.')
        with _UPDATE_LOCK:
            _UPDATE_STATE.update({
                'running': False,
                'error': 'steamcmd-missing',
                'finished_at': time.time(),
            })
        return
    if install is None:
        logger.error(
            'PZ server update failed: the server install directory is not configured.'
        )
        with _UPDATE_LOCK:
            _UPDATE_STATE.update({
                'running': False,
                'error': 'install-dir-missing',
                'finished_at': time.time(),
            })
        return

    command = [
        str(steamcmd),
        '+force_install_dir', str(install),
        '+login', 'anonymous',
        '+app_update', APP_ID,
    ]
    if branch and branch != 'public':
        command.extend(['-beta', branch])
    command.extend(['validate', '+quit'])
    logger.info(
        'Starting PZ server update (branch=%s, install=%s)',
        branch_label, install,
    )
    logger.info('Running SteamCMD: %s', ' '.join(command))
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=UPDATE_TIMEOUT,
            check=False,
        )
        raw_output = (
            _output_text(result.stdout) + '\n' + _output_text(result.stderr)
        ).strip()
        error = '' if result.returncode == 0 else 'steamcmd-error'
        ok = result.returncode == 0
    except subprocess.TimeoutExpired as exc:
        raw_output = (
            _output_text(exc.stdout) + '\n' + _output_text(exc.stderr)
        ).strip()
        logger.error(
            'PZ server update timed out after %.0f seconds.', UPDATE_TIMEOUT
        )
        error = 'timeout'
        ok = False
    except OSError as exc:
        raw_output = ''
        logger.error('Could not run SteamCMD for the PZ server update: %s', exc)
        error = 'steamcmd-error'
        ok = False
    except Exception:  # noqa: BLE001 - never leave the update stuck in running
        raw_output = ''
        logger.exception('Unexpected error during the PZ server update')
        error = 'steamcmd-error'
        ok = False

    if raw_output:
        _log_steamcmd_output(raw_output)
    output = raw_output[-4000:]

    if ok:
        with _LOCK:
            _CACHE.clear()
        logger.info(
            'PZ server update finished successfully (branch=%s, build=%s).',
            branch_label, installed_build() or 'unknown',
        )
    else:
        logger.error(
            'PZ server update failed (branch=%s, error=%s).',
            branch_label, error,
        )
    with _UPDATE_LOCK:
        _UPDATE_STATE.update({
            'running': False,
            'ok': ok,
            'error': error,
            'output': output,
            'finished_at': time.time(),
        })


def start_update_async(servername: str | None = None) -> dict:
    """Start the SteamCMD app update in the background."""
    global _UPDATE_STATE
    with _UPDATE_LOCK:
        if _UPDATE_STATE['running']:
            return dict(_UPDATE_STATE)
        _UPDATE_STATE = {
            'running': True,
            'ok': False,
            'error': '',
            'output': '',
            'started_at': time.time(),
            'finished_at': None,
        }
        state = dict(_UPDATE_STATE)
    branch = _branch(servername)
    logger.info(
        'PZ server update requested (branch=%s, install=%s).',
        branch or 'public', _install_dir() or 'unknown',
    )
    threading.Thread(
        target=_run_update, args=(branch,), name='pz-update', daemon=True
    ).start()
    return state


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
