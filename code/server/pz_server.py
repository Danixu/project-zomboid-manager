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
- ``PZ_AUTOSTART``: set to ``0``/``false``/``no``/``off`` to disable launching
  at Django startup. Default: enabled.
- ``PZ_RUN_DIR``: directory for the pid file and the captured PZ output log.
  Default: ``<project>/run``.

The child is started detached (``start_new_session``) with its own session so
Ctrl+C on Django does not kill it, and its output is captured in
``pz-server.log``. The log is TRUNCATED each time PZ is (re)started, then
appended within a run, so it only ever contains the current run. A pid file
plus a liveness check prevents launching a second PZ instance when Django
reloads (e.g. the ``runserver`` autoreloader).
"""

from __future__ import annotations

import logging
import os
import re
from collections import deque
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

# Reference to the launched child. Kept so it is not garbage-collected (which
# would make Python try to reap it) and so callers can inspect it later.
process: subprocess.Popen[bytes] | None = None

# Names of the PZ server launcher on Linux, in order of preference.
# - `ProjectZomboidServer`(/64): the Steam "Project Zomboid Dedicated Server" tool.
# - `start-server.sh`: ships inside the main game dir `ProjectZomboid/projectzomboid/`.
DEFAULT_BINARY_NAMES = ('ProjectZomboidServer', 'ProjectZomboidServer64', 'start-server.sh')

PIDFILE_NAME = 'pz-server.pid'
LOGFILE_NAME = 'pz-server.log'

# PZ subprocess output -> run/pz-server.log (stdout+stderr); truncated on each start.
DEFAULT_LOG_LINES = 50   # lines shown initially in the UI
LOG_STEP = 50            # how many more each "load more" adds
MAX_LOG_LINES = 10000    # safety cap for ?lines=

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


def _setting(name: str, default=None):
    """Environment variable wins, then Django setting, then default."""
    env = os.environ.get(name)
    if env is not None and env != '':
        return env
    value = getattr(settings, name, None)
    if value is not None and value != '':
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
    'remove_stale_contenttypes', 'createcachetable', 'optimizemigration',
})


def autostart_enabled() -> bool:
    """Whether PZ should be launched automatically when Django starts."""
    if str(_setting('PZ_AUTOSTART', '1')).strip().lower() in _FALSY:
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


def start_server() -> subprocess.Popen[bytes] | None:
    """Launch the PZ server in the background. Never raises.

    Returns the :class:`subprocess.Popen` handle, or None if PZ was not
    started (missing binary, already running, or launch error). Django itself
    is left running in all cases.
    """
    global process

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

    run_dir = _run_dir()
    pidfile = run_dir / PIDFILE_NAME

    if process is not None and process.poll() is None:
        logger.info('PZ server already running (pid=%s), not starting another.', process.pid)
        return None

    existing_pid = _already_running(pidfile)
    if existing_pid is not None:
        logger.info('PZ server already running (pid=%s), not starting another.', existing_pid)
        return None

    args = shlex.split(str(_setting('PZ_SERVER_ARGS', '') or ''))
    cwd = binary.parent
    env = os.environ.copy()
    if os.name != 'nt':
        # PZ ships native libraries next to the binary; help the loader find them.
        libdir = str(cwd)
        current = env.get('LD_LIBRARY_PATH')
        env['LD_LIBRARY_PATH'] = libdir + (os.pathsep + current if current else '')

    log_path = run_dir / LOGFILE_NAME
    try:
        # Truncate the log on each fresh start; append within the run.
        # (Opened 'wb' only now, i.e. NOT when we early-returned because PZ
        # is already running.) 'wb' then Popen writes at its own offset 0.
        log_file = open(log_path, 'wb')  # noqa: SIM115 - handed to the child
    except OSError as exc:
        logger.error('Could not open PZ log file %s: %s', log_path, exc)
        return None

    try:
        process = subprocess.Popen(  # noqa: S603 - trusted configured binary
            [str(binary), *args],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            env=env,
            start_new_session=True,  # detach: Ctrl+C on Django won't kill PZ
        )
    except OSError as exc:
        logger.error('Could not launch PZ server binary %s: %s', binary, exc)
        return None
    finally:
        log_file.close()  # the child has its own copy of the fd

    try:
        start = _proc_starttime(process.pid)
        pidfile.write_text(
            f'{process.pid} {start or ""}'.rstrip(), encoding='utf-8'
        )
    except OSError as exc:
        logger.warning('Could not write pid file %s: %s', pidfile, exc)

    logger.info(
        'Started PZ server (pid=%s, binary=%s, log=%s)',
        process.pid, binary, log_path,
    )
    return process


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


def is_running() -> bool:
    """Whether a PZ server process we started is currently alive.

    This is process-level liveness, not a guarantee that PZ has finished
    loading / is accepting players.
    """
    return _current_pid() is not None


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


def stop_server(timeout: float = 5.0) -> bool:
    """Stop the running PZ server. Returns True if it was running.

    Sends SIGTERM (PZ shuts down gracefully where supported), waits up to
    ``timeout`` seconds, then SIGKILL as a fallback. Never raises.
    """
    global process

    pid = _current_pid()
    if pid is None:
        _clear_pidfile()
        return False

    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, OSError):
        pass

    deadline = time.monotonic() + max(timeout, 0.0)
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(0.1)

    if _pid_alive(pid):
        sigkill = getattr(signal, 'SIGKILL', signal.SIGTERM)
        try:
            os.kill(pid, sigkill)
        except (ProcessLookupError, OSError):
            pass

    # Reap our own child if we still hold a handle.
    if process is not None:
        try:
            process.wait(timeout=0.2)
        except Exception:  # noqa: BLE001 - never let cleanup raise
            pass
    process = None
    _clear_pidfile()
    logger.info('Stopped PZ server (pid=%s).', pid)
    return True


def restart_server() -> subprocess.Popen[bytes] | None:
    """Stop the PZ server (if running) and start it again."""
    stop_server()
    return start_server()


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
