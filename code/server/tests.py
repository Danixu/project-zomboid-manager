"""Tests for the system-performance metrics feature."""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import metrics, metrics_sampler
from .models import SystemMetricSample

# ---------------------------------------------------------------------------
# Pure metric helpers
# ---------------------------------------------------------------------------


class CpuPercentTests(TestCase):
    def _proc(self, total, idle, ns=1_000_000_000):
        return metrics.CpuSample(monotonic_ns=ns, mode='proc', total=total, idle=idle, cpus=1.0)

    def _cgroup(self, usage_us, ns, cpus=1.0):
        return metrics.CpuSample(monotonic_ns=ns, mode='cgroup', usage_us=usage_us, cpus=cpus)

    def test_no_previous_returns_zero(self):
        self.assertEqual(metrics.cpu_percent(None, self._proc(100, 10)), 0.0)

    def test_non_advancing_clock_returns_zero(self):
        prev = self._proc(100, 10, ns=5)
        cur = self._proc(200, 20, ns=5)
        self.assertEqual(metrics.cpu_percent(prev, cur), 0.0)

    def test_proc_mode_busy_fraction(self):
        # 1000 jiffies elapsed, 250 idle -> 75% busy
        prev = self._proc(10_000, 5_000, ns=0)
        cur = self._proc(11_000, 5_250, ns=1_000_000)
        self.assertEqual(metrics.cpu_percent(prev, cur), 75.0)

    def test_proc_mode_clamped(self):
        prev = self._proc(10_000, 5_000, ns=0)
        cur = self._proc(11_000, 4_000, ns=1_000_000)  # idle went down -> >100 raw
        self.assertLessEqual(metrics.cpu_percent(prev, cur), 100.0)

    def test_cgroup_mode_wall_clock_and_cpus(self):
        # 1s wall, 1_000_000us busy, 1 cpu -> 100%
        prev = self._cgroup(0, ns=0, cpus=1.0)
        cur = self._cgroup(1_000_000, ns=1_000_000_000, cpus=1.0)
        self.assertEqual(metrics.cpu_percent(prev, cur), 100.0)
        # same usage on 4 cpus -> 25%
        cur4 = self._cgroup(1_000_000, ns=1_000_000_000, cpus=4.0)
        self.assertEqual(metrics.cpu_percent(prev, cur4), 25.0)

    def test_mixed_modes_return_zero(self):
        prev = self._proc(100, 10, ns=0)
        cur = self._cgroup(100, ns=1_000_000_000)
        self.assertEqual(metrics.cpu_percent(prev, cur), 0.0)


class NetRatesTests(TestCase):
    def test_rates(self):
        prev = metrics.NetCounters(rx_bytes=1000, tx_bytes=2000, monotonic_ns=0)
        cur = metrics.NetCounters(rx_bytes=3000, tx_bytes=4000, monotonic_ns=1_000_000_000)
        self.assertEqual(metrics.net_rates(prev, cur), (2000.0, 2000.0))

    def test_no_previous(self):
        cur = metrics.NetCounters(rx_bytes=5, tx_bytes=5, monotonic_ns=1)
        self.assertEqual(metrics.net_rates(None, cur), (0.0, 0.0))

    def test_counter_reset_never_negative(self):
        prev = metrics.NetCounters(rx_bytes=9999, tx_bytes=9999, monotonic_ns=0)
        cur = metrics.NetCounters(rx_bytes=10, tx_bytes=10, monotonic_ns=1_000_000_000)
        rx, tx = metrics.net_rates(prev, cur)
        self.assertGreaterEqual(rx, 0.0)
        self.assertGreaterEqual(tx, 0.0)


class CpusetTests(TestCase):
    def test_ranges(self):
        self.assertEqual(metrics._count_cpuset('0-3'), 4)
        self.assertEqual(metrics._count_cpuset('0-3,7,9-11'), 4 + 1 + 3)
        self.assertEqual(metrics._count_cpuset('2'), 1)
        self.assertIsNone(metrics._count_cpuset('garbage'))
        self.assertIsNone(metrics._count_cpuset(''))


class CgroupLimitTests(TestCase):
    def test_unlimited(self):
        self.assertIsNone(metrics._clamp_limit(None, 1000))
        self.assertIsNone(metrics._clamp_limit(0, 1000))
        self.assertIsNone(metrics._clamp_limit(-1, 1000))

    def test_v1_huge_sentinel_maps_to_host_total(self):
        self.assertEqual(metrics._clamp_limit(9223372036854771712, 1_000_000), 1_000_000)

    def test_limit_larger_than_host_maps_to_host_total(self):
        self.assertEqual(metrics._clamp_limit(8_000_000_000, 4_000_000_000), 4_000_000_000)

    def test_normal_limit_kept(self):
        self.assertEqual(metrics._clamp_limit(268_435_456, 32_000_000_000), 268_435_456)


class DiskTests(TestCase):
    def test_read_disk_root(self):
        d = metrics.read_disk('/')
        self.assertGreaterEqual(d.total_bytes, 0)
        self.assertGreaterEqual(d.used_bytes, 0)
        self.assertGreaterEqual(d.free_bytes, 0)
        self.assertTrue(0.0 <= d.percent <= 100.0)

    def test_read_disk_missing_path_does_not_raise(self):
        d = metrics.read_disk('/nonexistent-path-xyz')
        self.assertEqual(d.total_bytes, 0)

    def test_statvfs_used_math(self):
        fake = mock.Mock(f_frsize=4096, f_bsize=4096, f_blocks=1000, f_bfree=400, f_bavail=300)
        with mock.patch('os.statvfs', return_value=fake):
            d = metrics.read_disk('/x')
        self.assertEqual(d.total_bytes, 1000 * 4096)
        self.assertEqual(d.used_bytes, 600 * 4096)   # total - bfree
        self.assertEqual(d.free_bytes, 300 * 4096)   # bavail
        self.assertAlmostEqual(d.percent, 60.0)


class MemoryTests(TestCase):
    def test_native_uses_meminfo(self):
        meminfo = 'MemTotal:       1000 kB\nMemAvailable:    250 kB\nMemFree: 100 kB\n'
        with mock.patch.object(metrics, 'in_container', return_value=False), \
             mock.patch.object(metrics, '_read_text', return_value=meminfo):
            mem = metrics.read_memory()
        self.assertEqual(mem.total_bytes, 1000 * 1024)
        self.assertEqual(mem.available_bytes, 250 * 1024)
        self.assertEqual(mem.used_bytes, 750 * 1024)
        self.assertEqual(mem.percent, 75.0)
        self.assertEqual(mem.source, 'host')


class ContainerDetectionTests(TestCase):
    def setUp(self):
        self._saved = metrics._container_cache
        metrics._container_cache = None

    def tearDown(self):
        metrics._container_cache = self._saved

    def test_env_container(self):
        with mock.patch.dict('os.environ', {'container': 'podman'}):
            self.assertTrue(metrics.in_container())

    def test_marker_file_dockerenv(self):
        with mock.patch('pathlib.Path.exists', return_value=True):
            self.assertTrue(metrics.in_container())

    def test_native_host_false(self):
        with mock.patch.dict('os.environ', {}, clear=True), \
             mock.patch('pathlib.Path.exists', return_value=False), \
             mock.patch.object(metrics, '_read_text', return_value='0::/init.scope'), \
             mock.patch.object(metrics, '_root_fs_type', return_value='btrfs'):
            self.assertFalse(metrics.in_container())

    def test_overlay_root_true(self):
        with mock.patch.dict('os.environ', {}, clear=True), \
             mock.patch('pathlib.Path.exists', return_value=False), \
             mock.patch.object(metrics, '_read_text', return_value='0::/'), \
             mock.patch.object(metrics, '_root_fs_type', return_value='overlay'):
            self.assertTrue(metrics.in_container())


class CollectorTests(TestCase):
    def test_collect_shape(self):
        c = metrics.MetricsCollector(disk_path='/')
        s1 = c.collect()
        s2 = c.collect()
        for attr in ('cpu_percent', 'mem_percent', 'disk_percent', 'net_rx_bytes_per_sec', 'net_tx_bytes_per_sec'):
            self.assertIsInstance(getattr(s2, attr), float)
        d = metrics.sample_to_dict(s2)
        self.assertIn('cpu', d)
        self.assertIn('memory', d)
        self.assertIn('disk', d)
        self.assertIn('network', d)
        self.assertIn('container', d)
        self.assertGreaterEqual(d['memory']['total_bytes'], 0)
        self.assertTrue(0.0 <= d['cpu']['percent'] <= 100.0)
        self.assertGreaterEqual(s2.monotonic_ns, s1.monotonic_ns)


# ---------------------------------------------------------------------------
# Sampler persistence
# ---------------------------------------------------------------------------


class SamplerTests(TestCase):
    def test_record_once_creates_row_and_prunes(self):
        old = timezone.now() - timedelta(hours=5)
        SystemMetricSample.objects.create(timestamp=old, cpu_percent=1.0)
        before = SystemMetricSample.objects.count()

        metrics_sampler.record_once()

        after = SystemMetricSample.objects.count()
        self.assertEqual(after, before)  # +1 new, -1 pruned old
        self.assertFalse(SystemMetricSample.objects.filter(timestamp=old).exists())
        latest = SystemMetricSample.objects.order_by('-timestamp').first()
        self.assertIsNotNone(latest)
        self.assertGreaterEqual(latest.mem_total_bytes, 0)

    def test_sampling_disabled_during_tests(self):
        self.assertFalse(metrics_sampler.sampling_enabled())

    def test_sampling_disabled_env(self):
        with mock.patch.dict('os.environ', {'PZ_METRICS_ENABLED': '0'}), \
             mock.patch.object(metrics_sampler.sys, 'argv', ['manage.py', 'runserver']):
            self.assertFalse(metrics_sampler.sampling_enabled())


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------


def _user_with_status_perm(username='viewer'):
    user = get_user_model().objects.create_user(username=username, password='x')
    perm = Permission.objects.get(codename='view_server_status')
    user.user_permissions.add(perm)
    return user


class SystemMetricsViewTests(TestCase):
    def test_requires_login(self):
        res = self.client.get(reverse('server:system-metrics'))
        self.assertIn(res.status_code, (302, 403))

    def test_requires_permission(self):
        self.client.force_login(get_user_model().objects.create_user(username='nobody', password='x'))
        res = self.client.get(reverse('server:system-metrics'))
        self.assertEqual(res.status_code, 403)

    def test_current_json_shape(self):
        self.client.force_login(_user_with_status_perm())
        res = self.client.get(reverse('server:system-metrics'))
        self.assertEqual(res.status_code, 200)
        d = res.json()
        for key in ('timestamp', 'container', 'cpu', 'memory', 'disk', 'network', 'sample_interval_seconds'):
            self.assertIn(key, d)
        self.assertIn('percent', d['cpu'])
        self.assertIn('used_bytes', d['memory'])
        self.assertIn('total_bytes', d['disk'])
        self.assertIn('rx_bytes_per_sec', d['network'])

    def test_current_uses_fresh_stored_sample(self):
        self.client.force_login(_user_with_status_perm())
        SystemMetricSample.objects.create(timestamp=timezone.now(), cpu_percent=42.5, mem_total_bytes=123)
        d = self.client.get(reverse('server:system-metrics')).json()
        self.assertEqual(d['cpu']['percent'], 42.5)
        self.assertEqual(d['memory']['total_bytes'], 123)

    def test_history_requires_permission(self):
        self.client.force_login(get_user_model().objects.create_user(username='nobody2', password='x'))
        res = self.client.get(reverse('server:system-metrics-history'))
        self.assertEqual(res.status_code, 403)

    def test_history_series(self):
        self.client.force_login(_user_with_status_perm('viewer2'))
        now = timezone.now()
        SystemMetricSample.objects.create(timestamp=now - timedelta(minutes=5), cpu_percent=10.0, net_rx_bytes_per_sec=100.0)
        SystemMetricSample.objects.create(timestamp=now, cpu_percent=20.0, net_tx_bytes_per_sec=200.0)
        # outside window
        SystemMetricSample.objects.create(timestamp=now - timedelta(minutes=120), cpu_percent=99.0)

        d = self.client.get(reverse('server:system-metrics-history') + '?minutes=60').json()
        self.assertEqual(d['minutes'], 60)
        self.assertEqual(len(d['series']), 2)
        self.assertEqual([s['cpu'] for s in d['series']], [10.0, 20.0])
        self.assertEqual(d['series'][0]['rx'], 100.0)
        self.assertEqual(d['series'][1]['tx'], 200.0)
        self.assertTrue(all(set(s) >= {'t', 'cpu', 'mem', 'disk', 'rx', 'tx'} for s in d['series']))

    def test_history_minutes_clamped(self):
        self.client.force_login(_user_with_status_perm('viewer3'))
        d = self.client.get(reverse('server:system-metrics-history') + '?minutes=99999').json()
        self.assertEqual(d['minutes'], 1440)
        d = self.client.get(reverse('server:system-metrics-history') + '?minutes=abc').json()
        self.assertEqual(d['minutes'], 60)


class CgroupV1Tests(TestCase):
    """cgroup v1 layout (mounted controllers + per-controller files)."""

    def test_v1_dir_matches_controller_in_combined_mount(self):
        # v1 mounts e.g. /sys/fs/cgroup/cpu,cpuacct and /sys/fs/cgroup/memory
        names = ['cpu,cpuacct', 'memory', 'cpuset', 'blkio', 'devices']
        with mock.patch('os.listdir', return_value=names), \
             mock.patch('pathlib.Path.is_dir', return_value=True), \
             mock.patch('pathlib.Path.exists', return_value=True), \
             mock.patch.object(metrics, '_read_text', return_value='3:cpu,cpuacct:/docker/abc\n'):
            d = metrics.cgroup_v1_dir('cpuacct')
            self.assertIsNotNone(d)
            self.assertTrue(str(d).endswith('cpu,cpuacct') or 'cpu' in str(d))

    def test_v1_memory_unlimited_sentinel(self):
        sentinel = '9223372036854771712'
        def fake_read(path):
            path = str(path)
            if path.endswith('memory.usage_in_bytes'):
                return '1048576'
            if path.endswith('memory.limit_in_bytes'):
                return sentinel
            if path.endswith('memory.stat'):
                return 'total_inactive_file 0\ninactive_file 0\n'
            return None
        d1 = metrics.Path('/sys/fs/cgroup/memory')
        with mock.patch.object(metrics, 'in_container', return_value=True), \
             mock.patch.object(metrics, 'cgroup_v2_dir', return_value=None), \
             mock.patch.object(metrics, 'cgroup_v1_dir', return_value=d1), \
             mock.patch.object(metrics, '_read_int', side_effect=lambda p: int(fake_read(p)) if fake_read(p) and fake_read(p).isdigit() else None), \
             mock.patch.object(metrics, '_read_text', side_effect=fake_read), \
             mock.patch.object(metrics, '_host_mem', return_value=(8 * 1024**3, 4 * 1024**3)):
            mem = metrics.read_memory()
        # unlimited -> total = host total; used = 1 MiB container usage
        self.assertEqual(mem.total_bytes, 8 * 1024**3)
        self.assertEqual(mem.used_bytes, 1048576)
        self.assertEqual(mem.source, 'cgroup')
