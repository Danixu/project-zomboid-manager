"""Launcher for the Project Zomboid server binary.

First, intentionally small feature of the manager: when Django starts, launch
the PZ server executable in the background. Nothing is hard-coded; everything
is configurable through environment variables or Django settings.

Settings (environment variable wins, then Django setting, then default):

- ``PZ_SERVER_BINARY``: path to the PZ server executable.
  Linux dedicated server: ``ProjectZomboidServer`` (or ``ProjectZomboidServer64``).
  If unset, ``PZ_SERVER_DIR`` is searched, then ``PATH``.
- ``PZ_SERVER_DIR``: directory where the PZ server is installed.
- ``PZ_SERVER_ARGS``: extra arguments for the binary (shell-style, e.g.
  ``-servername myserver``). Split with :func:`shlex.split`.
- ``PZ_AUTOSTART``: app-level DB key (set in the server-config UI); launch PZ
  at Django startup. **Default: disabled**; independent of the selected
  server profile.
- ``PZ_RUN_DIR``: directory for the pid file and the captured PZ output log.
  Default: ``<project>/run``.

The child is started detached (``start_new_session``) with its own session so
Ctrl+C on Django does not kill it, and its output is captured in
``pz-server.log``. The log is TRUNCATED each time PZ is (re)started, then
appended within a run, so it only ever contains the current run. A pid file
plus a liveness check prevents launching a second PZ instance when Django
reloads (e.g. the ``runserver`` autoreloader).

The child's stdin is wired to a FIFO (like the base image's ``entry.sh``) so
the manager can send ``quit`` to the server console. ``quit`` makes PZ save
the world and exit on its own; :func:`stop_server` waits up to 60 seconds for
that before falling back to SIGKILL.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

# Reference to the launched child. Kept so it is not garbage-collected (which
# would make Python try to reap it) and so callers can inspect it later.
process: subprocess.Popen[bytes] | None = None

# True while start_server() is running (e.g. in a background thread) and has
# not yet confirmed PZ is up / given up. Surfaced as `pz_starting`.
_starting: bool = False

# True while stop_server() is waiting for PZ to save + exit. Surfaced as
# `pz_stopping` so the UI can show progress instead of looking stuck.
_stopping: bool = False

# Set by stop_server() to cancel an in-progress start + its retry loop.
_cancel_start: threading.Event = threading.Event()

# Guard so a second SIGTERM/SIGINT does not start another shutdown while the
# world is still being saved.
_shutdown_started: bool = False

# Names of the PZ server launcher on Linux, in order of preference.
# - `ProjectZomboidServer`(/64): the Steam "Project Zomboid Dedicated Server" tool.
# - `start-server.sh`: ships inside the main game dir `ProjectZomboid/projectzomboid/`.
DEFAULT_BINARY_NAMES = ('ProjectZomboidServer', 'ProjectZomboidServer64', 'start-server.sh')

PIDFILE_NAME = 'pz-server.pid'
LOGFILE_NAME = 'pz-server.log'

# PZ subprocess output -> run/pz-server.log (stdout+stderr); truncated on each start.
DEFAULT_LOG_LINES = 300  # lines shown initially in the UI
LOG_STEP = 50            # how many more each "load more" adds
DEFAULT_RETRIES = 5      # extra attempts after the first
DEFAULT_RETRY_DELAY = 5.0  # seconds between attempts
SETTLE_TIME = 0.5        # window to detect an immediate child exit
MAX_LOG_LINES = 10000    # safety cap for ?lines=

# Graceful shutdown: `quit` saves the world, which can take a long time.
DEFAULT_STOP_TIMEOUT = 60.0
CONSOLE_FIFO_NAME = 'pz-console.fifo'

_FALSY = {'0', 'false', 'no', 'off'}

# Project Zomboid prints its version at startup in several shapes, e.g.
#   version=41.78.16 demo=false
#   versionNumber=41.64 - IWBUMS demo=false
#   ZNet: SetKeyValue key='version' value='41.78.16'
#   Version 41.78.16 / Build 41.78.16
_VERSION_NUM = r'(\d+\.\d+(?:\.\d+)?)'
_VERSION_PATTERNS = (
    # Project Zomboid prints its OWN version as version=X.Y.Z (not java.version,
    # java.specification.version, java.vm.version, os.version, OS ... version: ...).
    re.compile(r'(?<![\w.])version\s*=\s*[\'"]?' + _VERSION_NUM, re.IGNORECASE),
    re.compile(r'(?<![\w.])versionNumber\s*=\s*[\'"]?' + _VERSION_NUM, re.IGNORECASE),
    re.compile(r"key='version'\s+value=['\"]" + _VERSION_NUM, re.IGNORECASE),
    re.compile(r'(?<![\w.])version\s+' + _VERSION_NUM, re.IGNORECASE),
)
_VERSION_FILES = ('version.txt', 'media/version.txt', 'game/version.txt')
_UNKNOWN = 'unknown'


def _setting(name, default=None):
    """`_setting` order: app-level `AppSetting` (control panel) -> `os.environ`
    -> Django `settings.X` -> `default`. Called for app `PZ_*`
    (`PZ_SERVER_BINARY`,`PZ_SERVER_DIR`,`PZ_SERVER_ARGS`,`PZ_START_RETRIES`,
    `PZ_RETRY_DELAY`,`PZ_RUN_DIR`,`PZ_VERSION`); `PZ_AUTOSTART` uses
    `app_flag`, not here. `_ENV_NAMES` PZ keys come from app-DB/INI, not env;
    `_start_attempts` pops `_ENV_NAMES` + `CACHEDIR` + `PZ_*`."""
    from . import pz_config
    v = pz_config.app_setting(name, None)
    if v not in (None, ''):
        return v
    env = os.environ.get(name)
    if env is not None and env != '':
        return env
    value = getattr(settings, name, None)
    if value not in (None, ''):
        return value
    return default


# One-shot management commands that are not starting a web server; running
# `manage.py migrate`, `manage.py check`, etc. must not launch PZ.
NON_SERVER_COMMANDS = frozenset({
    'check', 'migrate', 'makemigrations', 'showmigrations', 'sqlmigrate',
    'squashmigrations', 'flush', 'loaddata', 'dumpdata', 'inspectdb',
    'collectstatic', 'shell', 'dbshell', 'createsuperuser', 'changepassword',
    'test', 'testserver', 'makemessages', 'compilemessages', 'diffsettings',
    'startproject', 'startapp', 'sendtestemail', 'clearsessions',
    'backup_manager_db', 'generate_map_tiles',
    'remove_stale_contenttypes', 'createcachetable', 'optimizemigration',
})


def autostart_enabled() -> bool:
    """Whether PZ should be launched automatically when Django starts."""
    # App-level DB setting (server-config UI), persisted independently of any
    # server profile; DEFAULT OFF (first run can configure before starting).
    from . import pz_config
    enabled = pz_config.app_flag('PZ_AUTOSTART', default=False)
    if not enabled:
        return False
    argv = sys.argv or []
    # Never launch during the test suite.
    if 'test' in argv or 'testserver' in argv:
        return False
    # Skip one-shot management commands that aren't starting a server.
    if NON_SERVER_COMMANDS.intersection(argv[1:]):
        return False
    # `runserver` with autoreload runs ready() in a reloader parent AND in a
    # child; only the child (RUN_MAIN=true) should launch PZ.
    if _is_dev_reloader_parent():
        return False
    return True


def _is_dev_reloader_parent() -> bool:
    if os.environ.get('RUN_MAIN') == 'true':
        return False
    argv = sys.argv or []
    prog = Path(argv[0]).name if argv else ''
    if prog in {'manage.py', 'django-admin'} and len(argv) >= 2 and argv[1] == 'runserver':
        return '--noreload' not in argv
    return False


def find_binary() -> Path | None:
    """Locate the PZ server executable, or None if it cannot be found."""
    explicit = _setting('PZ_SERVER_BINARY')
    if explicit:
        return Path(str(explicit)).expanduser()

    server_dir = _setting('PZ_SERVER_DIR')
    if server_dir:
        directory = Path(str(server_dir)).expanduser()
        for name in DEFAULT_BINARY_NAMES:
            candidate = directory / name
            if candidate.is_file():
                return candidate

    for name in DEFAULT_BINARY_NAMES:
        found = shutil.which(name)
        if found:
            return Path(found)

    return None


def _run_dir() -> Path:
    configured = _setting('PZ_RUN_DIR')
    directory = Path(str(configured)).expanduser() if configured else Path(settings.BASE_DIR) / 'run'
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _proc_starttime(pid: int) -> str | None:
    """Process start time from Linux /proc, or None if unavailable.

    Used to detect PID reuse: a recycled PID has a different start time.
    """
    try:
        stat = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    try:
        # Format: pid (comm) state ... ; field 22 (starttime) is index 19
        # after the comm field, which itself may contain spaces/parens.
        return stat[stat.rfind(')') + 2:].split()[19]
    except (IndexError, ValueError):
        return None


def _proc_state(pid: int) -> str | None:
    """Process state letter from Linux /proc (e.g. 'Z' for zombie), or None."""
    try:
        stat = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    try:
        return stat[stat.rfind(')') + 2:].split()[0]
    except IndexError:
        return None


def _proc_cmdline(pid: int) -> list[str]:
    """Full argv of `pid` from Linux /proc (NUL-separated), or [] if unavailable."""
    try:
        raw = Path(f'/proc/{pid}/cmdline').read_bytes()
    except OSError:
        return []
    return [part.decode('utf-8', errors='replace') for part in raw.split(b'\x00') if part]


def _pid_alive(pid: int) -> bool:
    """Best-effort check that a PID refers to a live process."""
    if pid <= 0:
        return False
    # Never treat ourselves (or our parent) as an already-running PZ.
    if pid in (os.getpid(), os.getppid()):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    except OSError:
        return False
    if _proc_state(pid) == 'Z':
        return False  # zombie: no longer running
    return True


def _already_running(pidfile: Path) -> int | None:
    """PID of an already-running PZ instance launched previously, if any.

    The pid file stores ``pid [starttime]``; if a start time was recorded and
    the live process's start time differs, the PID was reused -> not us.
    """
    try:
        parts = pidfile.read_text(encoding='utf-8').split()
    except OSError:
        return None
    if not parts:
        return None
    try:
        pid = int(parts[0])
    except ValueError:
        return None
    if not _pid_alive(pid):
        return None
    recorded_start = parts[1] if len(parts) > 1 else None
    current_start = _proc_starttime(pid)
    if recorded_start and current_start and recorded_start != current_start:
        return None  # PID reused by an unrelated process
    return pid


def start_server(
    max_retries: int | None = None,
    delay: float | None = None,
) -> subprocess.Popen[bytes] | None:
    """Launch the PZ server in the background, retrying on failure. Never raises.

    A start *attempt* fails if :class:`subprocess.Popen` raises
    :class:`OSError`, OR the child has already exited by the end of a short
    ``SETTLE_TIME`` window (e.g. non-zero exit, or a launcher that exits
    without exec'ing PZ). On failure, any half-started child is reaped, the
    pid file cleared, we wait ``delay`` seconds, and retry.

    ``max_retries`` (default 5, env ``PZ_START_RETRIES``) = extra attempts
    after the first; total attempts = 1 + max_retries. ``delay`` seconds
    between attempts (default 5.0, env ``PZ_RETRY_DELAY``), not after the
    last. Cancellable: `stop_server` sets `_cancel_start`, which breaks the
    retry loop and waits. Missing/not-executable binary and "already running" are NOT
    retried. The PZ log is truncated once; all attempts append to it.

    Returns the live :class:`subprocess.Popen`, or None if every attempt
    failed (or it wasn't started). Django itself is left running.
    """
    global process

    # --- non-retryable preconditions ----------------------------------
    binary = find_binary()
    if binary is None:
        logger.error(
            'PZ server binary not found. Set PZ_SERVER_BINARY to the path of '
            'the executable (e.g. /opt/pzserver/ProjectZomboidServer) or '
            'PZ_SERVER_DIR to its install directory.'
        )
        return None

    if not binary.is_file():
        logger.error(
            'PZ server binary not found at %s. Check PZ_SERVER_BINARY.', binary
        )
        return None

    if os.name != 'nt' and not os.access(binary, os.X_OK):
        logger.error(
            'PZ server binary %s is not executable. Run `chmod +x %s`.', binary, binary
        )
        return None

    if process is not None and process.poll() is None:
        logger.info('PZ server already running (pid=%s), not starting another.', process.pid)
        return None

    run_dir = _run_dir()
    pidfile = run_dir / PIDFILE_NAME

    existing_pid = _already_running(pidfile)
    if existing_pid is not None:
        logger.info('PZ server already running (pid=%s), not starting another.', existing_pid)
        return None

    global _starting
    _starting = True
    _cancel_start.clear()
    try:
        return _start_attempts(
            binary=binary, pidfile=pidfile, run_dir=run_dir,
            max_retries=max_retries, delay=delay,
        )
    finally:
        _starting = False


def _apply_pre_start_actions() -> None:
    """Apply persisted pre-start actions before launching the PZ server.

    - ``FORCESTEAMCLIENTSOUPDATE``: swap the bundled ``steamclient.so`` from
      SteamCMD into the PZ server dir (mirrors the base image bash logic).
    - ``FORCEUPDATE``: run a forced SteamCMD ``validate`` + ``app_update``.
    - ``STEAMAPPBRANCH``: update branch for the forced update (``public``/empty
      = default public branch, ``pre-release`` = pre-release).
    """
    try:
        from . import pz_config, pz_updates
        data = pz_config.load()
        # two checkboxes; pz_config.load() already normalizes bools to '1'/'0'
        force_steamclient = data.get('FORCESTEAMCLIENTSOUPDATE') == '1'
        force_update = data.get('FORCEUPDATE') == '1'
        if not (force_steamclient or force_update):
            return
        branch = str(data.get('STEAMAPPBRANCH') or '').strip()
        branch_label = branch or 'public'
        install = pz_config.server_install_dir()
        steamcmd = pz_updates.steamcmd_path()
        steamappid = str(
            os.environ.get('STEAMAPPID') or pz_updates.APP_ID
        ).strip()
        if force_steamclient:
            if steamcmd is None or install is None:
                logger.error(
                    'Steamclient update skipped: SteamCMD or server install '
                    'directory was not found.'
                )
            else:
                cmd_dir = steamcmd.parent
                for src_rel, dst_rel in (
                    ('linux64/steamclient.so', 'linux64/steamclient.so'),
                    ('linux32/steamclient.so', 'steamclient.so'),
                ):
                    src = cmd_dir / src_rel
                    dst = install / dst_rel
                    if src.is_file():
                        try:
                            shutil.copy(str(src), str(dst))
                            logger.info(
                                'Steamclient update: copied %s -> %s', src, dst
                            )
                        except OSError as exc:
                            logger.error(
                                'Could not copy Steamclient %s -> %s: %s',
                                src, dst, exc,
                            )
        if force_update:
            if steamcmd is None:
                logger.error(
                    'Forced Steam update skipped: SteamCMD was not found.'
                )
            elif install is None:
                logger.error(
                    'Forced Steam update skipped: the server install directory '
                    'is not configured.'
                )
            else:
                branch_args: list[str] = []
                if branch and branch != 'public':
                    branch_args = ['-beta', branch]
                command = [
                    str(steamcmd),
                    '+force_install_dir', str(install),
                    '+login', 'anonymous',
                    '+app_update', steamappid, *branch_args,
                    'validate', '+quit',
                ]
                logger.info(
                    'Starting forced Steam update on server start '
                    '(branch=%s, install=%s).', branch_label, install,
                )
                logger.info('Running SteamCMD: %s', ' '.join(command))
                result = subprocess.run(
                    command,
                    check=False, capture_output=True, text=True, timeout=900,
                )
                raw_output = (
                    str(result.stdout or '') + '\n' + str(result.stderr or '')
                )
                for line in re.sub(
                    r'\x1b\[[0-9;]*m', '', raw_output
                ).splitlines():
                    if line.strip():
                        logger.info('SteamCMD: %s', line.rstrip())
                if result.returncode == 0:
                    pz_updates.invalidate_cache()
                    logger.info(
                        'Forced Steam update finished successfully '
                        '(branch=%s).', branch_label,
                    )
                else:
                    logger.error(
                        'Forced Steam update failed (branch=%s, exit=%s).',
                        branch_label, result.returncode,
                    )
    except Exception as exc:  # noqa: BLE001 - pre-start must never crash the launcher
        logger.warning('Pre-start action (force update) failed: %s', exc)


def _start_attempts(*, binary, pidfile, run_dir, max_retries, delay):
    """Resolve knobs + retry loop. Sets `process` + pid file on success."""
    global process

    # --- resolve knobs -------------------------------------------------
    max_retries = _resolve_retries(max_retries)
    delay = _resolve_delay(delay)
    attempts = max_retries + 1

    extra_args = shlex.split(str(_setting('PZ_SERVER_ARGS', '') or ''))
    args = _config_args(extra_args)        # JVM args, --, extra + game args
    cmd_display = format_command([str(binary), *args])
    logger.info('Launching PZ: %s', cmd_display)
    cwd = binary.parent
    env = os.environ.copy()
    run_as = _resolve_pz_user()
    if run_as is not None:
        # Keep PZ's own home/user env consistent with the uid it runs as.
        env['HOME'] = run_as.pw_dir
        env['HOMEDIR'] = run_as.pw_dir
        env['USER'] = run_as.pw_name
        env['LOGNAME'] = run_as.pw_name
    # page-configured options come only from the DB (panel); don't leak env
    from . import pz_config as _cfg
    for _k in (
        _cfg.page_keys()
        | {'CACHEDIR', 'PZ_SERVER_BINARY', 'PZ_SERVER_DIR',
           'PZ_SERVER_ARGS', 'PZ_AUTOSTART'}
    ):
        env.pop(_k, None)
    env.update(_config_env())              # structured config -> env (wins)
    # app-level data dir (not env): re-apply from DB + match CLI -cachedir
    cache = _cfg.app_setting('CACHEDIR', '').strip()
    if cache:
        env['CACHEDIR'] = cache
    if os.name != 'nt':
        # PZ ships native libraries next to the binary + bundled JRE; help the
        # loader find them. Preserve any inherited LD_LIBRARY_PATH.
        # Equivalent to: export LD_LIBRARY_PATH="<PZ>/jre64/lib:$LD_LIBRARY_PATH"
        libdirs = [
            str(cwd),
            str(cwd / 'jre64' / 'lib'),
            str(cwd / 'jre64' / 'lib' / 'amd64'),
            str(cwd / 'linux64'),
        ]
        steam_app_dir = os.environ.get('STEAMAPPDIR') or env.get('STEAMAPPDIR')
        if steam_app_dir:
            libdirs += [str(Path(steam_app_dir) / 'jre64' / 'lib'),
                        str(Path(steam_app_dir) / 'jre64' / 'lib' / 'amd64')]
        current = env.get('LD_LIBRARY_PATH')
        if current:
            libdirs.append(current)
        # de-dup, preserve order
        env['LD_LIBRARY_PATH'] = os.pathsep.join(dict.fromkeys(libdirs))

    log_path = run_dir / LOGFILE_NAME
    # Truncate the log ONCE; every attempt appends to it. (Skipped above if
    # we returned early because PZ was already running.)
    try:
        open(log_path, 'wb').close()
    except OSError as exc:
        logger.error('Could not open PZ log file %s: %s', log_path, exc)
        return None
    # Make the exact (redacted) command visible in the Live Logs page.
    try:
        with open(log_path, 'a', encoding='utf-8') as fh:
            fh.write(f'[manager] Launching: {cmd_display}\n')
    except OSError as exc:
        logger.warning('Could not write the launch command to %s: %s', log_path, exc)

    # Apply the selected Sandbox preset before PZ reads it. Abort the start
    # when a configured preset is invalid/missing (same as the base entry.sh).
    try:
        from . import pz_config as _pz_config_preset
        if not _pz_config_preset.apply_server_preset():
            logger.error('Aborting PZ start: the configured server preset could not be applied.')
            return None
    except Exception as exc:  # noqa: BLE001 - never crash the launcher
        logger.warning('Could not apply the PZ server preset: %s', exc)

    _ensure_server_ini()
    # Copy workshop maps and merge Map= / spawn regions before launching PZ
    # (equivalent to the base image's search_folder.sh). Never aborts a start.
    try:
        from . import pz_config as _pz_config_maps
        _pz_config_maps.install_mod_maps()
    except Exception as exc:  # noqa: BLE001 - map scanning must not crash the launcher
        logger.warning('Could not install workshop maps: %s', exc)
    # Apply persisted pre-start actions (forced Steam updates / client swap).
    _apply_pre_start_actions()

    # Drop privileges: chown what PZ needs, then launch it as `steam`.
    if run_as is not None:
        _prepare_runtime_permissions(run_as)

    # --- retry loop ----------------------------------------------------
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        if _cancel_start.is_set():
            logger.info('PZ start cancelled before attempt %d/%d.', attempt, attempts)
            return None
        try:
            child = _launch_once(
                binary, args, cwd, env, log_path, _console_path(), run_as=run_as,
            )
        except OSError as exc:
            child = None
            last_error = exc
            logger.warning(
                'PZ start attempt %d/%d failed (could not launch %s): %s',
                attempt, attempts, binary, exc,
            )
        else:
            last_error = None
            if _cancel_start.is_set():
                logger.info('PZ start cancelled; stopping child pid=%s.', child.pid)
                _terminate_quietly(child)
                _clear_pidfile()
                return None
            if _process_survives(child, SETTLE_TIME):
                process = child
                _write_pidfile(pidfile, child.pid)
                # A successful start with an armed preset replace consumes it:
                # disarm so the world is not overwritten on every subsequent start.
                from . import pz_config as _pz_config
                _pz_config.disarm_server_preset()
                logger.info(
                    'Started PZ server (pid=%s, binary=%s, log=%s, attempt=%d/%d)',
                    child.pid, binary, log_path, attempt, attempts,
                )
                return child
            # child exited within the settle window -> failed start
            logger.warning(
                'PZ start attempt %d/%d failed: process exited early (returncode=%s); see %s',
                attempt, attempts, child.returncode, log_path,
            )
            _terminate_quietly(child)

        _clear_pidfile()
        if attempt < attempts and not _cancel_start.is_set():
            logger.warning('Retrying PZ start in %.1fs...', delay)
            # Event.wait -> returns early if stop_server() cancels.
            if _cancel_start.wait(delay):
                logger.info('PZ start cancelled during backoff.')
                return None

    logger.error(
        'PZ server failed to start after %d attempt(s)%s',
        attempts, f': {last_error}' if last_error else '',
    )
    return None


def _resolve_retries(value: int | None) -> int:
    if value is None:
        value = _setting('PZ_START_RETRIES', DEFAULT_RETRIES)
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return DEFAULT_RETRIES


def _resolve_delay(value: float | None) -> float:
    if value is None:
        value = _setting('PZ_RETRY_DELAY', DEFAULT_RETRY_DELAY)
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return DEFAULT_RETRY_DELAY


def _console_path() -> Path:
    """Path of the FIFO used as the PZ server's stdin (console)."""
    return _run_dir() / CONSOLE_FIFO_NAME


def _open_console_fifo(path: Path) -> int | None:
    """Create (if needed) and open the console FIFO read-write.

    Opening ``O_RDWR`` gives the child both ends of the FIFO, so its stdin
    never reaches EOF (which would make PZ stop reading console commands).
    The manager can later open the same FIFO for writing and send ``quit``,
    even from a different process (e.g. after Django restarts).

    Returns the fd, or ``None`` when FIFOs are unavailable.
    """
    if not hasattr(os, 'mkfifo'):
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.mkfifo(path, 0o600)
        except FileExistsError:
            if not stat.S_ISFIFO(os.stat(path).st_mode):
                logger.warning(
                    'PZ console path %s exists but is not a FIFO; console commands '
                    'will be unavailable.', path,
                )
                return None
        return os.open(path, os.O_RDWR)
    except OSError as exc:
        logger.warning('Could not create/open PZ console FIFO %s: %s', path, exc)
        return None


def send_console_command(command: str) -> bool:
    """Write one console command to the PZ stdin FIFO.

    Returns True when the command was written to a FIFO that has a reader
    (the running PZ process). Never raises.
    """
    text = (command or '').strip()
    if not text:
        return False
    if '\n' in text or '\r' in text:
        # A newline would be parsed by PZ as a second console command.
        logger.warning('Refusing PZ console command containing a newline.')
        return False
    path = _console_path()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
    except OSError as exc:
        logger.warning('Could not open PZ console FIFO %s: %s', path, exc)
        return False
    try:
        os.write(fd, (text + '\n').encode('utf-8'))
    except OSError as exc:
        logger.warning('Could not write to PZ console FIFO %s: %s', path, exc)
        return False
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    logger.info('Sent %r to the PZ console.', text)
    return True


def console_available() -> bool:
    """Whether a live PZ process is reading from the console FIFO.

    Opening the FIFO write-only without blocking only succeeds when a reader
    is present, so a stale FIFO left by a dead process returns False.
    """
    try:
        fd = os.open(_console_path(), os.O_WRONLY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        os.close(fd)
    except OSError:
        pass
    return True


PZ_RUN_USER_DEFAULT = 'steam'


def _resolve_pz_user():
    """Return the passwd entry PZ should run as, or None for the current user.

    Controlled by ``PZ_RUN_USER`` (app setting / env; default ``steam``).
    Privileges are only dropped when the manager runs as root on POSIX and
    the configured user exists. ``PZ_RUN_USER=root`` (or empty) keeps the
    current user, which preserves the old behaviour.
    """
    if os.name == 'nt' or not hasattr(os, 'geteuid') or os.geteuid() != 0:
        return None
    wanted = str(_setting('PZ_RUN_USER', PZ_RUN_USER_DEFAULT) or '').strip()
    if not wanted or wanted.lower() in {'0', 'root', 'current', 'none'}:
        return None
    try:
        import pwd
        return pwd.getpwnam(wanted)
    except (ImportError, KeyError):
        logger.warning(
            'PZ_RUN_USER=%r not found; PZ will run as the current user.', wanted
        )
        return None


def _ensure_traversable(path: Path) -> None:
    """Add other-execute to ancestors so the PZ user can reach ``path``.

    Needed when the cache lives under a private directory (for example a
    custom path under another user's home). Only traversal is granted; read
    or list access is not.
    """
    try:
        parents = list(path.resolve().parents)
    except OSError:
        return
    for parent in reversed(parents):  # / first, then downwards
        try:
            mode = parent.stat().st_mode
        except OSError:
            continue
        if mode & 0o001:
            continue
        try:
            os.chmod(parent, stat.S_IMODE(mode) | 0o001)
            logger.info('Granted traverse permission on %s for the PZ user.', parent)
        except OSError as exc:
            logger.warning('Could not make %s traversable: %s', parent, exc)


def _chown_tree(path: Path, uid: int, gid: int) -> None:
    """Recursively chown ``path`` to uid:gid, changing only what differs."""
    chown = getattr(os, 'lchown', os.chown)

    def one(target: str) -> None:
        try:
            st = os.lstat(target)
            if st.st_uid == uid and st.st_gid == gid:
                return
            chown(target, uid, gid)
        except OSError as exc:
            logger.warning('Could not chown %s: %s', target, exc)

    one(str(path))
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        for name in dirnames + filenames:
            one(os.path.join(dirpath, name))


def _prepare_runtime_permissions(user) -> None:
    """Mirror entry.sh's chown/chmod so the unprivileged PZ user can write.

    ``chown -R <user> <workshop> <Zomboid>`` + ``chmod 755 <Zomboid>``, but
    only paths whose owner/group differ are touched.
    """
    if os.name == 'nt' or not hasattr(os, 'geteuid') or os.geteuid() != 0:
        return
    try:
        from . import pz_config
        cache_dir = pz_config._cache_dir()
        install = pz_config.server_install_dir()
    except Exception as exc:  # noqa: BLE001 - permissions must never block a start
        logger.warning('Could not resolve PZ directories for permissions: %s', exc)
        return

    try:
        _ensure_traversable(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning('Could not prepare the PZ cache dir %s: %s', cache_dir, exc)

    targets = [cache_dir]
    if install is not None:
        targets.append(install / 'steamapps' / 'workshop')
    for target in targets:
        if not target.exists():
            continue
        _chown_tree(target, user.pw_uid, user.pw_gid)
        if target == cache_dir:
            try:
                os.chmod(target, 0o755)
            except OSError as exc:
                logger.warning('Could not chmod %s: %s', target, exc)
    logger.info('PZ will run as %s (uid=%s gid=%s).',
                user.pw_name, user.pw_uid, user.pw_gid)


def chown_cache_to_run_user() -> None:
    """Restore cache ownership after the manager writes files as root.

    Used after backup restoration: extracted files are created by the web
    process (normally root) and PZ (running as ``steam``) must be able to
    read/write them. No-op when not root or when PZ runs as the current user.
    """
    user = _resolve_pz_user()
    if user is not None:
        _prepare_runtime_permissions(user)


def _launch_once(
    binary: Path,
    args: list[str],
    cwd: Path,
    env: dict[str, str],
    log_path: Path,
    console_path: Path | None = None,
    run_as=None,
) -> subprocess.Popen[bytes]:
    """One Popen attempt, appending child output to ``log_path``.

    stdin is the console FIFO when available, so the server can receive
    ``quit`` (save + exit) instead of being killed outright. When ``run_as``
    is a passwd entry, the PZ/Java process is launched with that uid/gid
    (the manager stays root so it can signal/chown/create the FIFO).
    """
    log_file = open(log_path, 'ab')  # noqa: SIM115 - handed to the child
    console_fd: int | None = None
    stdin: int = subprocess.DEVNULL
    try:
        if console_path is not None:
            console_fd = _open_console_fifo(console_path)
            if console_fd is not None:
                stdin = console_fd
        popen_kwargs: dict = {}
        if run_as is not None:
            popen_kwargs = {
                'user': run_as.pw_uid,
                'group': run_as.pw_gid,
                'extra_groups': [],
            }
        return subprocess.Popen(  # noqa: S603 - trusted configured binary
            [str(binary), *args],
            cwd=str(cwd),
            stdin=stdin,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            env=env,
            start_new_session=True,  # detach: Ctrl+C on Django won't kill PZ
            **popen_kwargs,
        )
    finally:
        log_file.close()  # the child has its own copy of the fd
        if console_fd is not None:
            try:
                os.close(console_fd)  # the child keeps its own dup
            except OSError:
                pass


def _process_survives(child: subprocess.Popen[bytes], settle: float) -> bool:
    """True if the child is still running after a short ``settle`` wait."""
    try:
        child.wait(timeout=settle)
        return False  # exited (any code) within the window -> failed start
    except subprocess.TimeoutExpired:
        return child.poll() is None


def _terminate_quietly(child: subprocess.Popen[bytes]) -> None:
    """Best-effort kill + reap of a half-started child. Never raises."""
    try:
        if child.poll() is None:
            _signal_process(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                _signal_process(child.pid, getattr(signal, 'SIGKILL', signal.SIGTERM))
                child.wait(timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        logger.debug('Could not fully clean up a half-started PZ child', exc_info=True)


def _write_pidfile(pidfile: Path, pid: int) -> None:
    try:
        start = _proc_starttime(pid)
        pidfile.write_text(f'{pid} {start or ""}'.rstrip(), encoding='utf-8')
    except OSError as exc:
        logger.warning('Could not write pid file %s: %s', pidfile, exc)


def _pidfile() -> Path:
    return _run_dir() / PIDFILE_NAME


def log_file() -> Path:
    """Path to the PZ subprocess stdout/stderr log (truncated on each start)."""
    return _run_dir() / LOGFILE_NAME


def read_log_tail(max_lines: int = DEFAULT_LOG_LINES, log_path: Path | None = None) -> tuple[int, list[str]]:
    """Return ``(total_lines, last ``max_lines`` lines)`` from the PZ log.

    Streaming read with ``deque(maxlen=...)`` -> O(max_lines) memory, never
    loads the whole file. Missing file -> ``(0, [])``. Undecodable bytes are
    replaced. Trailing newlines stripped. ``max_lines`` is clamped to >= 1.
    """
    path = log_path if log_path is not None else log_file()
    try:
        max_lines = max(1, int(max_lines))
    except (TypeError, ValueError):
        max_lines = DEFAULT_LOG_LINES

    total = 0
    tail: deque[str] = deque(maxlen=max_lines)
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            for line in fh:
                total += 1
                tail.append(line.rstrip('\r\n'))
    except OSError:
        return (0, [])
    return total, list(tail)


def _current_pid() -> int | None:
    """PID of the running PZ instance (in-memory handle or pid file), if any."""
    if process is not None and process.poll() is None:
        return process.pid
    return _already_running(_pidfile())


def active_server_name() -> str | None:
    """SERVERNAME the *running* PZ process was started with (`-servername`).

    Ground truth read from `/proc/<pid>/cmdline` of the live PZ process (not
    what the app currently *selects*). Returns None if PZ isn't running or no
    `-servername` is present. The last occurrence wins (PZ reads last).
    `PZ_SERVER_ARGS` may also carry `-servername`, which is why we read the
    actual argv rather than reconstructing it.
    """
    pid = _current_pid()
    if pid is None:
        return None
    argv = _proc_cmdline(pid)
    name: str | None = None
    for i, arg in enumerate(argv):
        if arg == '-servername' and i + 1 < len(argv):
            name = argv[i + 1]
        elif arg.startswith('-servername='):
            name = arg.split('=', 1)[1]
    return name or None


def process_uptime_seconds() -> int | None:
    """Seconds since the running PZ process started, or None if unknown."""
    pid = _current_pid()
    if pid is None:
        return None
    start_ticks = _proc_starttime(pid)
    if not start_ticks:
        return None
    try:
        boot_time = None
        with open('/proc/stat', encoding='utf-8', errors='replace') as fh:
            for line in fh:
                if line.startswith('btime '):
                    boot_time = int(line.split()[1])
                    break
        if boot_time is None:
            return None
        hz = os.sysconf('SC_CLK_TCK')
        started = boot_time + int(start_ticks) / hz
        return max(0, int(time.time() - started))
    except (OSError, ValueError, IndexError, AttributeError):
        return None


def is_running() -> bool:
    """Whether a PZ server process we started is currently alive.

    This is process-level liveness, not a guarantee that PZ has finished
    loading / is accepting players.
    """
    return _current_pid() is not None


def is_starting() -> bool:
    """Whether a PZ start is currently in progress (start_server running)."""
    return _starting


def start_server_async(
    max_retries: int | None = None, delay: float | None = None
) -> threading.Thread:
    """Start PZ in a daemon thread; return immediately.

    Lets a web request return while `is_starting()` is true; watch
    `is_running()`/`is_starting()` (e.g. /pz-server-status) for the result.
    """
    thread = threading.Thread(
        target=start_server,
        kwargs={'max_retries': max_retries, 'delay': delay},
        daemon=True,
        name='pz-start',
    )
    thread.start()
    return thread


def get_pz_version() -> str:
    """Best-effort Project Zomboid server version, or ``'unknown'``.

    Sources, in order (never starts the PZ server):
      1. ``PZ_VERSION`` env var / Django setting (explicit override).
      2. a version file shipped with PZ (``version.txt`` etc.).
      3. parsed from the captured subprocess output ``pz-server.log``.
    """
    explicit = _setting('PZ_VERSION')
    if explicit:
        return str(explicit).strip() or _UNKNOWN

    version = _read_version_file()
    if version:
        return version

    version = _parse_version_from_log()
    if version:
        return version

    return _UNKNOWN


def _read_version_file() -> str | None:
    """Find a version string in a PZ-shipped version file, if any."""
    binary = find_binary()
    roots = []
    if binary is not None:
        roots.append(binary.parent)
    server_dir = _setting('PZ_SERVER_DIR')
    if server_dir:
        roots.append(Path(str(server_dir)).expanduser())
    for root in roots:
        for rel in _VERSION_FILES:
            try:
                text = (root / rel).read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            match = re.search(_VERSION_NUM, text)
            if match:
                return match.group(1)
    return None


def _parse_version_from_log() -> str | None:
    """Scan the captured PZ output (current run only) for a version string, latest first."""
    _total, lines = read_log_tail(MAX_LOG_LINES, log_file())
    for line in reversed(lines):
        for pattern in _VERSION_PATTERNS:
            match = pattern.search(line)
            if match:
                return match.group(1)
    return None


def _signal_process(pid: int, sig: int) -> None:
    """Signal PZ, preferring its process group.

    PZ is launched with ``start_new_session``, so ``start-server.sh`` is a
    session leader and its PID is also its PGID. Signalling the group reaches
    both the shell wrapper and the JVM it spawned (a plain ``os.kill(pid)``
    would only hit the wrapper and could leave PZ orphaned).
    """
    try:
        pgid = os.getpgid(pid)
    except OSError:
        pgid = None
    try:
        if pgid is not None and pgid == pid:
            os.killpg(pgid, sig)
        else:
            os.kill(pid, sig)
    except (ProcessLookupError, OSError):
        pass


def _resolve_stop_timeout(value: float | None) -> float:
    if value is None:
        value = _setting('PZ_STOP_TIMEOUT', DEFAULT_STOP_TIMEOUT)
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return DEFAULT_STOP_TIMEOUT


def _send_quit_via_rcon() -> bool:
    """Fallback: send ``quit`` over RCON when the console FIFO is unavailable.

    RCON is the same console command set over TCP. This lets an older PZ
    process (started before the FIFO existed) save before exiting, as long as
    ``RCONPassword`` is configured. Never raises.
    """
    try:
        from . import rcon, rcon_config

        cfg = rcon_config.resolve_rcon_config(servername=active_server_name())
        if not cfg.rcon_enabled:
            return False
        with rcon.RconClient(
            cfg.host, cfg.port, cfg.password, timeout=cfg.timeout
        ) as client:
            client.authenticate()
            # `quit` closes the connection; don't wait for a response.
            client.send_command('quit')
        logger.info('Sent quit to PZ via RCON (%s).', cfg.endpoint)
        return True
    except Exception as exc:  # noqa: BLE001 - fallback must never raise
        logger.info('RCON quit fallback unavailable: %s', exc)
        return False


def stop_server(timeout: float | None = None) -> bool:
    """Stop PZ gracefully: send ``quit`` to its console, then wait.

    ``quit`` tells PZ to save the world and exit on its own. We wait up to
    ``timeout`` seconds (default 60, override with ``PZ_STOP_TIMEOUT``) before
    resorting to SIGKILL, because saving a large world can take a long time.
    If the console FIFO is unavailable (e.g. PZ was started by an older
    version), SIGTERM is sent as a fallback. Never raises.

    Returns True if a running server was found.
    """
    global process, _stopping

    _cancel_start.set()  # cancel any in-progress start / retry loop
    pid = _current_pid()
    if pid is None:
        _clear_pidfile()
        return False

    _stopping = True
    timeout = _resolve_stop_timeout(timeout)
    try:
        if send_console_command('quit'):
            logger.info(
                'Sent quit to PZ (pid=%s); waiting up to %.0fs for it to save and exit.',
                pid, timeout,
            )
        elif _send_quit_via_rcon():
            logger.info(
                'Sent quit to PZ via RCON (pid=%s); waiting up to %.0fs for it to '
                'save and exit.', pid, timeout,
            )
        else:
            logger.warning(
                'Could not send quit to the PZ console or RCON; falling back to '
                'SIGTERM (pid=%s).', pid,
            )
            _signal_process(pid, signal.SIGTERM)

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and _pid_alive(pid):
            time.sleep(0.2)

        if _pid_alive(pid):
            logger.warning(
                'PZ did not exit %.0fs after quit; sending SIGKILL (pid=%s).',
                timeout, pid,
            )
            sigkill = getattr(signal, 'SIGKILL', signal.SIGTERM)
            _signal_process(pid, sigkill)
            kill_deadline = time.monotonic() + 2.0
            while time.monotonic() < kill_deadline and _pid_alive(pid):
                time.sleep(0.1)
        else:
            logger.info('PZ saved and exited after quit (pid=%s).', pid)

        # Reap our own child if we still hold a handle.
        if process is not None:
            try:
                process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                logger.debug('PZ child did not exit after SIGKILL', exc_info=True)
        process = None
        _clear_pidfile()
        logger.info('Stopped PZ server (pid=%s).', pid)
        return True
    finally:
        _stopping = False


def stop_server_async(timeout: float | None = None) -> threading.Thread:
    """Stop PZ in a daemon thread so a web request returns immediately."""
    thread = threading.Thread(
        target=stop_server,
        kwargs={'timeout': timeout},
        daemon=True,
        name='pz-stop',
    )
    thread.start()
    return thread


def restart_server(timeout: float | None = None) -> subprocess.Popen[bytes] | None:
    """Stop the PZ server (if running) and start it again."""
    stop_server(timeout=timeout)
    return start_server()


def restart_server_async(timeout: float | None = None) -> threading.Thread:
    """Stop + start PZ in a daemon thread (stop can wait for a world save)."""

    def _worker() -> None:
        stop_server(timeout=timeout)
        start_server()

    thread = threading.Thread(target=_worker, daemon=True, name='pz-restart')
    thread.start()
    return thread


def is_stopping() -> bool:
    """Whether a graceful stop (world save) is currently in progress."""
    return _stopping


def install_shutdown_handlers() -> None:
    """Install SIGTERM/SIGINT handlers that stop PZ gracefully.

    Docker sends SIGTERM to PID 1. Without a handler the JVM would be killed
    without saving. The handler sends ``quit`` through the console FIFO and
    waits (up to the stop timeout) before letting Django exit.

    Skipped for management commands and the test runner. Only the main thread
    may install signal handlers.
    """
    if os.name == 'nt':
        return
    if threading.current_thread() is not threading.main_thread():
        return
    argv = sys.argv or []
    if 'test' in argv or 'testserver' in argv:
        return
    if NON_SERVER_COMMANDS.intersection(argv[1:]):
        return
    for signum in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(signum, _handle_shutdown_signal)
        except (ValueError, OSError):
            pass


def _handle_shutdown_signal(signum, _frame) -> None:
    """Stop PZ cleanly, then re-raise the signal so Django exits normally."""
    global _shutdown_started
    if _shutdown_started:
        return
    _shutdown_started = True
    logger.info('Received signal %s; stopping PZ gracefully.', signum)
    try:
        stop_server()
    finally:
        # Restore the default action and re-raise so the process exits with
        # the conventional 128+signal status instead of hanging.
        try:
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)
        except (OSError, ValueError):
            logger.debug(
                'Could not restore signal %s before exiting', signum,
                exc_info=True,
            )


def _clear_pidfile() -> None:
    try:
        _pidfile().unlink(missing_ok=True)
    except OSError:
        pass


def autostart() -> None:
    """Entry point called from ``AppConfig.ready``."""
    if not autostart_enabled():
        return
    start_server()


def _config_args(extra: list[str] | None = None, servername: str | None = None) -> list[str]:
    """Full argv from server.pz_config (JVM, ``--``, extra, game args)."""
    try:
        from . import pz_config
        return pz_config.cli_args(servername=servername, extra=extra)
    except Exception:
        logger.exception('Could not build the PZ launch arguments')
        return []


_SECRET_FLAGS = frozenset({'-adminpassword'})


def _redact_argv(argv: list[str]) -> list[str]:
    """Hide secret flag values (admin password) from logs/UI."""
    out: list[str] = []
    redact_next = False
    for token in argv:
        if redact_next:
            out.append('***')
            redact_next = False
            continue
        if token in _SECRET_FLAGS:
            out.append(token)
            redact_next = True
            continue
        for flag in _SECRET_FLAGS:
            if token.startswith(flag + '='):
                out.append(flag + '=***')
                break
        else:
            out.append(token)
    return out


def format_command(argv: list[str], redact: bool = True) -> str:
    """Shell-like rendering of an argv for logs/UI (admin password hidden)."""
    return shlex.join(_redact_argv(argv) if redact else argv)


def launch_command(servername: str | None = None, redact: bool = True) -> str:
    """The PZ command line the manager would run right now (for display)."""
    try:
        binary = find_binary()
    except Exception:  # noqa: BLE001 - display must never break the page
        logger.debug('Could not resolve the PZ binary for display', exc_info=True)
        binary = None
    try:
        extra = shlex.split(str(_setting('PZ_SERVER_ARGS', '') or ''))
    except ValueError:
        extra = []
    args = _config_args(extra, servername=servername)
    cmd = [str(binary) if binary is not None else '<ProjectZomboidServer>', *args]
    return format_command(cmd, redact=redact)


def _ensure_server_ini() -> None:
    """Create `<cache>/Server/<name>.ini` (if missing) + apply INI keys BEFORE
    launching PZ, so PZ starts ready without needing a second restart."""
    try:
        from . import pz_config
        data = pz_config.load()
        ini_source = {k: v for k, v in data.items() if k in pz_config.INI_KEYS}
        pz_config.write_server_ini(ini_source)
    except Exception as exc:
        logger.warning('Could not prepare PZ server INI: %s', exc)


def _config_env() -> dict[str, str]:
    """Env overrides from server.pz_config for the PZ subprocess."""
    try:
        from . import pz_config
        return pz_config.env()
    except Exception:
        logger.warning('Could not build PZ environment overrides', exc_info=True)
        return {}
