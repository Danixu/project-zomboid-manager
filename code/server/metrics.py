"""System performance metrics: CPU, RAM, disk, network.

Reads Linux ``/proc`` + cgroup (v1 & v2) files with the **standard library
only** (no third-party deps). Works BOTH:

- **inside a container** (Docker / Podman / Kubernetes / LXC): prefer
  *cgroup-scoped* numbers — only this container's CPU time and memory usage,
  measured against the container's own limits (memory limit, CPU quota,
  cpuset). Network counters come from the container's own network namespace
  (``/proc/net/dev``). Disk usage is ``statvfs`` of the filesystem backing
  the given path (mounted volumes included if you point at them).
- **natively on a Linux server**: whole-system numbers from ``/proc/stat``
  + ``/proc/meminfo`` + ``/proc/net/dev`` + ``statvfs``.

Whenever cgroup files are missing or unreadable it silently falls back to
host-wide ``/proc`` data, so collection never crashes the app.

CPU% is a *rate*: successive samples are required. Use :class:`MetricsCollector`
(it keeps the previous sample) or call :func:`cpu_percent` with two samples.

Pure read-only; no Django imports.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Low-level helpers (all defensive: never raise on missing/unreadable files)
# ---------------------------------------------------------------------------

PROC = Path('/proc')
SYS_CGROUP = Path('/sys/fs/cgroup')

CGROUP_V1_UNLIMITED_MEM = 1 << 50  # cgroup v1 "unlimited" sentinel is larger than this


def _read_text(path: Path | str) -> str | None:
    try:
        return Path(path).read_text(encoding='utf-8', errors='replace')
    except (OSError, ValueError):
        return None


def _read_int(path: Path | str) -> int | None:
    text = _read_text(path)
    if text is None:
        return None
    text = text.strip()
    if not text or text.lower() in ('max', 'infinity', '-1'):
        return None
    try:
        return int(text.split()[0])
    except (ValueError, IndexError):
        return None


# ---------------------------------------------------------------------------
# Container detection
# ---------------------------------------------------------------------------

_CONTAINER_MARKERS = ('docker', 'kubepods', 'containerd', 'libpod', 'lxc', 'podman')

_container_cache: bool | None = None

def _root_fs_type() -> str | None:
    """Filesystem type of the root mount, parsed from /proc/self/mountinfo."""
    mountinfo = _read_text(PROC / 'self' / 'mountinfo') or ''
    for line in mountinfo.splitlines():
        left, sep, right = line.partition(' - ')
        if not sep:
            continue
        fields = left.split()
        if len(fields) >= 5 and fields[4] == '/':
            rest = right.split()
            if rest:
                return rest[0]
    return None


def in_container() -> bool:
    """Best-effort: are we running inside a container?

    Checks well-known marker files, ``$container``, the cgroup hierarchy of
    PID 1 / this process, and an overlay root filesystem. Only *our own*
    files are inspected — a host that merely runs Docker is NOT a container.
    Result is cached for the process lifetime.
    """
    global _container_cache
    if _container_cache is not None:
        return _container_cache
    detected = False

    # Explicit environment (systemd-nspawn, Podman, LXC, ...).
    if os.environ.get('container'):
        detected = True
    # Marker files created by Docker / Podman inside the container.
    elif Path('/.dockerenv').exists() or Path('/run/.containerenv').exists():
        detected = True
    else:
        # Container runtimes place PID 1 / us inside a named cgroup.
        for probe in (PROC / '1' / 'cgroup', PROC / 'self' / 'cgroup'):
            text = _read_text(probe)
            if text and any(marker in text.lower() for marker in _CONTAINER_MARKERS):
                detected = True
                break
        if not detected:
            # Overlay root filesystem is a strong container signal.
            detected = _root_fs_type() == 'overlay'

    _container_cache = detected
    return detected


# ---------------------------------------------------------------------------
# cgroup (v1 & v2) discovery
# ---------------------------------------------------------------------------

def _cgroup_self_path(names: tuple[str, ...]) -> str:
    """Relative cgroup path of this process for the given controller(s)."""
    text = _read_text(PROC / 'self' / 'cgroup') or ''
    for line in text.splitlines():
        parts = line.split(':')
        if len(parts) != 3:
            continue
        # v2 unified hierarchy: "0::/path"
        if parts[0] == '0' and parts[1] == '':
            return parts[2] or '/'
        controllers = parts[1].split(',')
        if any(n in controllers for n in names):
            return parts[2] or '/'
    return '/'


def cgroup_v2_root() -> Path | None:
    """Unified cgroup v2 mount root, or None if not using cgroup v2."""
    # Pure v2: /sys/fs/cgroup. Hybrid v1+v2: v2 is mounted at .../unified.
    for base in (SYS_CGROUP, SYS_CGROUP / 'unified'):
        if (base / 'cgroup.controllers').exists():
            return base
    return None


def cgroup_v2_dir() -> Path | None:
    """This process's cgroup v2 directory (falls back to the root)."""
    base = cgroup_v2_root()
    if base is None:
        return None
    candidate = base / _cgroup_self_path(()).lstrip('/')
    return candidate if candidate.exists() else base


def _cgroup_v1_mount_name(controller: str) -> str | None:
    """Directory name in /sys/fs/cgroup backing `controller` (v1), or None."""
    try:
        entries = sorted(os.listdir(SYS_CGROUP))
    except OSError:
        return None
    for name in entries:
        # v1 mounts are named 'cpu', 'cpuacct', 'cpu,cpuacct', 'memory', ...
        if controller in name.split(',') and (SYS_CGROUP / name).is_dir():
            return name
    return None


def cgroup_v1_dir(controller: str) -> Path | None:
    """This process's cgroup v1 directory for `controller`, or None."""
    mount_name = _cgroup_v1_mount_name(controller)
    if mount_name is None:
        return None
    base = SYS_CGROUP / mount_name
    names = tuple(set(mount_name.split(',')) | {controller})
    candidate = base / _cgroup_self_path(names).lstrip('/')
    return candidate if candidate.exists() else base


# ---------------------------------------------------------------------------
# CPU
# ---------------------------------------------------------------------------

def cpu_count() -> int:
    """Logical CPUs actually usable by this process (affinity-aware)."""
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return max(1, os.cpu_count() or 1)


def cpu_limit() -> float:
    """Effective number of CPUs available (container quota/cpuset aware).

    Inside a container: min(host affinity, cpuset, quota). Native: affinity.
    """
    cpus = float(cpu_count())

    # cpuset narrowing (v2 `cpuset.cpus.effective`, v1 `cpuset.cpus`).
    for d, name in ((cgroup_v2_dir(), 'cpuset.cpus.effective'), (cgroup_v1_dir('cpuset'), 'cpuset.cpus')):
        if d is None:
            continue
        text = _read_text(d / name)
        if text and text.strip():
            count = _count_cpuset(text.strip())
            if count:
                cpus = min(cpus, float(count))
                break

    # CPU bandwidth quota (v2 `cpu.max`, v1 `cpu.cfs_quota_us`/`cpu.cfs_period_us`).
    quota_us: int | None = None
    period_us: int | None = None
    d2 = cgroup_v2_dir()
    if d2 is not None:
        text = _read_text(d2 / 'cpu.max')
        if text:
            parts = text.split()
            if len(parts) >= 2 and parts[0].lower() != 'max':
                try:
                    quota_us = int(parts[0])
                    period_us = int(parts[1])
                except ValueError:
                    quota_us = period_us = None
    if quota_us is None:
        d1 = cgroup_v1_dir('cpu')
        if d1 is not None:
            quota_us = _read_int(d1 / 'cpu.cfs_quota_us')
            period_us = _read_int(d1 / 'cpu.cfs_period_us') or 100000
            if quota_us is not None and quota_us <= 0:
                quota_us = None  # -1 = unlimited in cgroup v1
    if quota_us and period_us and period_us > 0:
        cpus = min(cpus, quota_us / period_us)

    return max(0.01, cpus)


def _count_cpuset(text: str) -> int | None:
    """Count CPUs in a cpuset list like '0-3,7,9-11'."""
    count = 0
    for part in text.split(','):
        part = part.strip()
        if not part:
            continue
        try:
            if '-' in part:
                lo, hi = part.split('-', 1)
                count += max(0, int(hi) - int(lo) + 1)
            else:
                int(part)  # validate; raises ValueError -> None
                count += 1
        except ValueError:
            return None
    return count or None


def _proc_stat_totals() -> tuple[int, int] | None:
    """(total_jiffies, idle_jiffies) of the aggregate `cpu` line of /proc/stat."""
    text = _read_text(PROC / 'stat')
    if not text:
        return None
    for line in text.splitlines():
        if line.startswith('cpu '):
            fields = line.split()[1:]
            try:
                numbers = [int(x) for x in fields]
            except ValueError:
                return None
            if len(numbers) < 4:
                return None
            # Sum only real time fields; `guest`/`guest_nice` are already
            # counted inside `user`/`nice` on Linux and must not be added again.
            total = sum(numbers[:8])
            idle = numbers[3] + (numbers[4] if len(numbers) > 4 else 0)  # idle + iowait
            return total, idle
    return None


def _cgroup_cpu_usage_us() -> int | None:
    """Cumulative CPU time used by this container, in microseconds."""
    if not in_container():
        return None
    d2 = cgroup_v2_dir()
    if d2 is not None:
        text = _read_text(d2 / 'cpu.stat')
        if text:
            for line in text.splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[0] == 'usage_usec':
                    try:
                        return int(parts[1])
                    except ValueError:
                        break
    d1 = cgroup_v1_dir('cpuacct')
    if d1 is not None:
        ns = _read_int(d1 / 'cpuacct.usage')  # nanoseconds
        if ns is not None:
            return ns // 1000
    return None


@dataclass
class CpuSample:
    """One cumulative CPU reading; feed two into :func:`cpu_percent`."""

    monotonic_ns: int
    mode: str                    # 'cgroup' (container-scoped) | 'proc' (host-wide)
    usage_us: int | None = None  # cumulative busy µs (cgroup mode)
    total: int | None = None     # cumulative total jiffies (proc mode)
    idle: int | None = None      # cumulative idle jiffies (proc mode)
    cpus: float = 1.0


def read_cpu_sample() -> CpuSample:
    """Cumulative CPU counters. Container cgroup usage preferred in containers."""
    now = time.monotonic_ns()
    cpus = cpu_limit()
    if in_container():
        usage_us = _cgroup_cpu_usage_us()
        if usage_us is not None:
            return CpuSample(monotonic_ns=now, mode='cgroup', usage_us=usage_us, cpus=cpus)
    totals = _proc_stat_totals()
    if totals is not None:
        return CpuSample(monotonic_ns=now, mode='proc', total=totals[0], idle=totals[1], cpus=cpus)
    return CpuSample(monotonic_ns=now, mode='proc', cpus=cpus)


def cpu_percent(prev: CpuSample | None, cur: CpuSample) -> float:
    """CPU usage % between two samples (0-100). 0.0 if not enough data."""
    if prev is None or cur.monotonic_ns <= prev.monotonic_ns:
        return 0.0

    # Container cgroup mode: busy µs vs wall-clock µs across available CPUs.
    if (
        cur.mode == 'cgroup' and prev.mode == 'cgroup'
        and cur.usage_us is not None and prev.usage_us is not None
    ):
        wall_us = (cur.monotonic_ns - prev.monotonic_ns) / 1000.0
        used_us = cur.usage_us - prev.usage_us
        if wall_us <= 0 or used_us < 0:
            return 0.0
        cpus = cur.cpus or 1.0
        return _clamp_percent(100.0 * used_us / (wall_us * cpus))

    # Host-wide /proc/stat mode.
    if (
        cur.mode == 'proc' and prev.mode == 'proc'
        and cur.total is not None and prev.total is not None
        and cur.idle is not None and prev.idle is not None
    ):
        d_total = cur.total - prev.total
        d_idle = cur.idle - prev.idle
        if d_total <= 0:
            return 0.0
        return _clamp_percent(100.0 * (d_total - d_idle) / d_total)

    return 0.0


def load_average() -> tuple[float, float, float] | None:
    """1/5/15-minute load average, or None if unsupported.

    NOTE: inside a container this reflects the *host* (``/proc/loadavg``
    is not namespaced); only report it for native deployments.
    """
    if in_container():
        return None
    try:
        return os.getloadavg()
    except (OSError, AttributeError):
        return None


def _clamp_percent(value: float) -> float:
    if value != value:  # NaN
        return 0.0
    return max(0.0, min(100.0, round(value, 2)))


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------

@dataclass
class MemoryInfo:
    total_bytes: int
    used_bytes: int
    available_bytes: int
    percent: float
    source: str  # 'cgroup' (container limit) | 'host'


def read_memory() -> MemoryInfo:
    """Memory usage. Container: cgroup usage vs container limit. Else /proc/meminfo."""
    host_total, host_available = _host_mem()
    total = host_total
    available = host_available
    source = 'host'

    if in_container():
        cg_total, cg_used = _cgroup_memory()
        if cg_total is not None and cg_used is not None:
            total = cg_total
            used = min(cg_used, total)
            available = max(0, total - used)
            source = 'cgroup'
            return MemoryInfo(
                total_bytes=total,
                used_bytes=used,
                available_bytes=available,
                percent=_clamp_percent(100.0 * used / total) if total > 0 else 0.0,
                source=source,
            )

    used = max(0, total - available)
    return MemoryInfo(
        total_bytes=total,
        used_bytes=used,
        available_bytes=available,
        percent=_clamp_percent(100.0 * used / total) if total > 0 else 0.0,
        source=source,
    )


def _host_mem() -> tuple[int, int]:
    """(MemTotal, MemAvailable) bytes from /proc/meminfo; (0,0) if unknown."""
    text = _read_text(PROC / 'meminfo') or ''
    values: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            key = parts[0].rstrip(':')
            try:
                values[key] = int(parts[1]) * 1024  # kB -> bytes
            except ValueError:
                continue
    total = values.get('MemTotal', 0)
    available = values.get('MemAvailable', values.get('MemFree', 0))
    return total, available


def _cgroup_memory() -> tuple[int | None, int | None]:
    """(limit_bytes, used_bytes) inside a container; None entries if unknown.

    'used' subtracts reclaimable page cache (inactive_file), like `docker stats`.
    """
    host_total, _ = _host_mem()

    # ---- cgroup v2 ----
    d2 = cgroup_v2_dir()
    if d2 is not None:
        current = _read_int(d2 / 'memory.current')
        if current is not None:
            limit = _read_int(d2 / 'memory.max')  # None = 'max'
            stat = _read_text(d2 / 'memory.stat') or ''
            inactive_file = _stat_value(stat, 'inactive_file') or 0
            used = max(0, current - inactive_file)
            total = _clamp_limit(limit, host_total) or host_total or used
            return total, used

    # ---- cgroup v1 ----
    d1 = cgroup_v1_dir('memory')
    if d1 is not None:
        current = _read_int(d1 / 'memory.usage_in_bytes')
        if current is not None:
            limit = _read_int(d1 / 'memory.limit_in_bytes')
            stat = _read_text(d1 / 'memory.stat') or ''
            inactive_file = _stat_value(stat, 'total_inactive_file') or _stat_value(stat, 'inactive_file') or 0
            used = max(0, current - inactive_file)
            total = _clamp_limit(limit, host_total) or host_total or used
            return total, used

    return None, None


def _stat_value(stat_text: str, key: str) -> int | None:
    for line in stat_text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == key:
            try:
                return int(parts[1])
            except ValueError:
                return None
    return None


def _clamp_limit(limit: int | None, host_total: int) -> int | None:
    """Sanitize a cgroup limit: None/'max' -> None; huge v1 sentinel -> host total."""
    if limit is None or limit <= 0:
        return None
    # A cgroup limit above real host memory is effectively host-limited;
    # cgroup v1 "unlimited" uses a giant sentinel (e.g. 9223372036854771712).
    if host_total and limit > host_total:
        return host_total
    if not host_total and limit > CGROUP_V1_UNLIMITED_MEM:
        return None
    return limit


# ---------------------------------------------------------------------------
# Disk
# ---------------------------------------------------------------------------

@dataclass
class DiskInfo:
    path: str
    total_bytes: int
    used_bytes: int
    free_bytes: int     # available to unprivileged users
    percent: float


def read_disk(path: str | os.PathLike = '/') -> DiskInfo:
    """Filesystem usage for `path` via statvfs. Returns zeros on error."""
    try:
        st = os.statvfs(os.fspath(path))
        frsize = st.f_frsize or st.f_bsize or 1
        total = st.f_blocks * frsize
        free_root = st.f_bfree * frsize
        free = st.f_bavail * frsize
        used = max(0, total - free_root)
        percent = _clamp_percent(100.0 * used / total) if total > 0 else 0.0
        return DiskInfo(
            path=os.fspath(path),
            total_bytes=total,
            used_bytes=used,
            free_bytes=free,
            percent=percent,
        )
    except OSError:
        return DiskInfo(path=os.fspath(path), total_bytes=0, used_bytes=0, free_bytes=0, percent=0.0)


# ---------------------------------------------------------------------------
# Network
# ---------------------------------------------------------------------------

@dataclass
class NetCounters:
    """Cumulative bytes across all non-loopback interfaces."""

    rx_bytes: int = 0
    tx_bytes: int = 0
    monotonic_ns: int = 0
    interfaces: tuple[str, ...] = field(default_factory=tuple)


_SKIP_IFACES = {'lo', 'lo0'}


def read_net_counters() -> NetCounters:
    """Sum rx/tx bytes over non-loopback interfaces (/proc/net/dev).

    Inside a container this reads the container's own network namespace.
    """
    rx = tx = 0
    names: list[str] = []
    text = _read_text(PROC / 'net' / 'dev') or ''
    for line in text.splitlines():
        if ':' not in line:
            continue
        name, _, rest = line.partition(':')
        name = name.strip()
        if name in _SKIP_IFACES:
            continue
        fields = rest.split()
        if len(fields) < 9:
            continue
        try:
            rx += int(fields[0])   # receive bytes
            tx += int(fields[8])   # transmit bytes
        except ValueError:
            continue
        names.append(name)
    return NetCounters(rx_bytes=rx, tx_bytes=tx, monotonic_ns=time.monotonic_ns(), interfaces=tuple(names))


def net_rates(prev: NetCounters | None, cur: NetCounters) -> tuple[float, float]:
    """(rx_bytes_per_sec, tx_bytes_per_sec) between two counters; 0 if n/a.

    Counter resets / interface changes yield 0 for that direction.
    """
    if prev is None or cur.monotonic_ns <= prev.monotonic_ns:
        return 0.0, 0.0
    dt = (cur.monotonic_ns - prev.monotonic_ns) / 1e9
    if dt <= 0:
        return 0.0, 0.0
    rx = (cur.rx_bytes - prev.rx_bytes) / dt
    tx = (cur.tx_bytes - prev.tx_bytes) / dt
    return (max(0.0, rx), max(0.0, tx))


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------

@dataclass
class Sample:
    """One full reading of every metric."""

    timestamp: float                 # wall-clock (time.time())
    monotonic_ns: int
    container: bool
    cpu_percent: float
    cpu_count: int
    cpu_effective: float
    mem_total_bytes: int
    mem_used_bytes: int
    mem_available_bytes: int
    mem_percent: float
    mem_source: str
    disk_path: str
    disk_total_bytes: int
    disk_used_bytes: int
    disk_free_bytes: int
    disk_percent: float
    net_rx_bytes_per_sec: float
    net_tx_bytes_per_sec: float
    net_rx_total_bytes: int
    net_tx_total_bytes: int
    load_average: tuple[float, float, float] | None = None


class MetricsCollector:
    """Stateful collector: keeps previous samples to compute rates."""

    def __init__(self, disk_path: str | os.PathLike = '/') -> None:
        self.disk_path = os.fspath(disk_path)
        self._lock = threading.Lock()
        self._prev_cpu: CpuSample | None = None
        self._prev_net: NetCounters | None = None

    def collect(self) -> Sample:
        with self._lock:
            now_wall = time.time()
            cpu_cur = read_cpu_sample()
            net_cur = read_net_counters()

            cpu_pct = cpu_percent(self._prev_cpu, cpu_cur)
            rx_rate, tx_rate = net_rates(self._prev_net, net_cur)

            self._prev_cpu = cpu_cur
            self._prev_net = net_cur

            mem = read_memory()
            disk = read_disk(self.disk_path)

            return Sample(
                timestamp=now_wall,
                monotonic_ns=cpu_cur.monotonic_ns,
                container=in_container(),
                cpu_percent=cpu_pct,
                cpu_count=cpu_count(),
                cpu_effective=round(cpu_limit(), 2),
                mem_total_bytes=mem.total_bytes,
                mem_used_bytes=mem.used_bytes,
                mem_available_bytes=mem.available_bytes,
                mem_percent=mem.percent,
                mem_source=mem.source,
                disk_path=disk.path,
                disk_total_bytes=disk.total_bytes,
                disk_used_bytes=disk.used_bytes,
                disk_free_bytes=disk.free_bytes,
                disk_percent=disk.percent,
                net_rx_bytes_per_sec=round(rx_rate, 1),
                net_tx_bytes_per_sec=round(tx_rate, 1),
                net_rx_total_bytes=net_cur.rx_bytes,
                net_tx_total_bytes=net_cur.tx_bytes,
                load_average=load_average(),
            )


def sample_to_dict(sample: Sample) -> dict:
    """JSON-friendly view of a :class:`Sample`."""
    return {
        'timestamp': sample.timestamp,
        'container': sample.container,
        'cpu': {
            'percent': sample.cpu_percent,
            'count': sample.cpu_count,
            'effective': sample.cpu_effective,
            'load_average': list(sample.load_average) if sample.load_average else None,
        },
        'memory': {
            'percent': sample.mem_percent,
            'used_bytes': sample.mem_used_bytes,
            'total_bytes': sample.mem_total_bytes,
            'available_bytes': sample.mem_available_bytes,
            'source': sample.mem_source,
        },
        'disk': {
            'percent': sample.disk_percent,
            'used_bytes': sample.disk_used_bytes,
            'total_bytes': sample.disk_total_bytes,
            'free_bytes': sample.disk_free_bytes,
            'path': sample.disk_path,
        },
        'network': {
            'rx_bytes_per_sec': sample.net_rx_bytes_per_sec,
            'tx_bytes_per_sec': sample.net_tx_bytes_per_sec,
            'rx_total_bytes': sample.net_rx_total_bytes,
            'tx_total_bytes': sample.net_tx_total_bytes,
        },
    }
