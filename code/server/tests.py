"""Tests for the system-performance metrics feature."""

from __future__ import annotations

import importlib
import json
import os
import signal
import sqlite3
import stat
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from ProjectZomboidManager.database import build_databases

from . import (
    audit,
    db_backup,
    logging_setup,
    metrics,
    metrics_sampler,
    pz_config,
    pz_profiles,
    pz_server,
)
from .models import AppSetting, AuditLog, SystemMetricSample

# ---------------------------------------------------------------------------
# Database configuration
# ---------------------------------------------------------------------------


class DatabaseSettingsTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_default_is_sqlite_in_data_subdirectory(self):
        config = build_databases(self.base, {})['default']
        self.assertEqual(config['ENGINE'], 'django.db.backends.sqlite3')
        self.assertEqual(config['NAME'], self.base / 'data' / 'db.sqlite3')
        self.assertEqual(config['OPTIONS']['timeout'], 20)
        self.assertTrue((self.base / 'data').is_dir())

    def test_sqlite_path_can_be_overridden(self):
        config = build_databases(self.base, {
            'SQLITE_PATH': 'storage/app.sqlite3',
            'SQLITE_TIMEOUT': '5',
        })['default']
        self.assertEqual(config['NAME'], self.base / 'storage' / 'app.sqlite3')
        self.assertEqual(config['OPTIONS']['timeout'], 5)
        self.assertTrue((self.base / 'storage').is_dir())

    def test_sqlite_memory_path_is_kept(self):
        config = build_databases(self.base, {'SQLITE_PATH': ':memory:'})['default']
        self.assertEqual(config['NAME'], ':memory:')

    def test_postgresql_from_env(self):
        config = build_databases(self.base, {
            'DB_ENGINE': 'postgresql',
            'DB_NAME': 'pzmanager',
            'DB_USER': 'pz',
            'DB_PASSWORD': 'secret',
            'DB_HOST': 'db',
            'DB_PORT': '5433',
            'DB_CONN_MAX_AGE': '60',
        })['default']
        self.assertEqual(config['ENGINE'], 'django.db.backends.postgresql')
        self.assertEqual(config['NAME'], 'pzmanager')
        self.assertEqual(config['USER'], 'pz')
        self.assertEqual(config['PASSWORD'], 'secret')
        self.assertEqual(config['HOST'], 'db')
        self.assertEqual(config['PORT'], '5433')
        self.assertEqual(config['CONN_MAX_AGE'], 60)

    def test_mariadb_from_env(self):
        config = build_databases(self.base, {
            'DB_ENGINE': 'mariadb',
            'DB_NAME': 'pzmanager',
            'DB_USER': 'pz',
            'DB_PASSWORD': 'secret',
            'DB_HOST': 'db',
        })['default']
        self.assertEqual(config['ENGINE'], 'django.db.backends.mysql')
        self.assertEqual(config['PORT'], '3306')
        self.assertEqual(config['OPTIONS']['charset'], 'utf8mb4')

    def test_network_engine_requires_name(self):
        with self.assertRaises(ImproperlyConfigured):
            build_databases(self.base, {'DB_ENGINE': 'postgresql'})

    def test_unknown_engine_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            build_databases(self.base, {'DB_ENGINE': 'oracle'})

    def test_invalid_numeric_values_are_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            build_databases(self.base, {
                'DB_ENGINE': 'postgresql',
                'DB_NAME': 'pzmanager',
                'DB_CONN_MAX_AGE': 'forever',
            })
        with self.assertRaises(ImproperlyConfigured):
            build_databases(self.base, {'SQLITE_TIMEOUT': 'nope'})


# ---------------------------------------------------------------------------
# Manager database backups
# ---------------------------------------------------------------------------


class _FakeDbConnection:
    def __init__(self, vendor, settings_dict):
        self.vendor = vendor
        self.settings_dict = settings_dict


class DbBackupTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name) / 'db-backups'
        self.settings_override = override_settings(
            DB_BACKUPS_DIR=self.directory,
            DB_BACKUP_KEEP=2,
            DB_BACKUP_INTERVAL=3600,
        )
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)

    def _sqlite_source(self) -> Path:
        path = Path(self.tmp.name) / 'source.sqlite3'
        connection = sqlite3.connect(path)
        try:
            connection.execute('CREATE TABLE samples (value TEXT)')
            connection.execute("INSERT INTO samples VALUES ('kept')")
            connection.commit()
        finally:
            connection.close()
        return path

    def test_sqlite_backup_is_a_readable_database(self):
        source = self._sqlite_source()
        fake = _FakeDbConnection('sqlite', {'NAME': str(source)})
        with mock.patch.object(db_backup, 'connections', {'default': fake}):
            result = db_backup.create_backup()

        self.assertEqual(result['engine'], 'sqlite')
        destination = Path(result['path'])
        self.assertTrue(destination.name.startswith('manager_db_'))
        self.assertEqual(destination.suffix, '.sqlite3')
        copy = sqlite3.connect(destination)
        try:
            value = copy.execute('SELECT value FROM samples').fetchone()[0]
        finally:
            copy.close()
        self.assertEqual(value, 'kept')

    def test_retention_keeps_newest_backups(self):
        self.directory.mkdir(parents=True)
        now = time.time()
        for index in range(4):
            path = self.directory / f'manager_db_{index}.sqlite3'
            path.write_bytes(b'x')
            os.utime(path, (now - index * 10, now - index * 10))

        self.assertEqual(db_backup.prune(), 2)
        remaining = {path.name for path in db_backup.backup_files()}
        self.assertEqual(
            remaining, {'manager_db_0.sqlite3', 'manager_db_1.sqlite3'}
        )

    def test_is_due_uses_newest_backup_age(self):
        self.assertTrue(db_backup.is_due())
        self.directory.mkdir(parents=True)
        path = self.directory / 'manager_db_now.sqlite3'
        path.write_bytes(b'x')
        now = time.time()
        os.utime(path, (now, now))
        self.assertFalse(db_backup.is_due())
        os.utime(path, (now - 7200, now - 7200))
        self.assertTrue(db_backup.is_due())

    def test_postgresql_command_uses_pg_dump_and_env(self):
        command, env = db_backup._postgresql_command({
            'NAME': 'pzmanager',
            'USER': 'pz',
            'PASSWORD': 'secret',
            'HOST': 'db',
            'PORT': '5433',
        })
        self.assertEqual(command[0], 'pg_dump')
        self.assertIn('--format=custom', command)
        self.assertIn('--dbname=pzmanager', command)
        self.assertEqual(env['PGHOST'], 'db')
        self.assertEqual(env['PGPORT'], '5433')
        self.assertEqual(env['PGUSER'], 'pz')
        self.assertEqual(env['PGPASSWORD'], 'secret')

    def test_mysql_command_uses_mysqldump_and_env(self):
        with override_settings(DB_BACKUP_MYSQL_DUMP='mysqldump'):
            command, env = db_backup._mysql_command({
                'NAME': 'pzmanager',
                'USER': 'pz',
                'PASSWORD': 'secret',
                'HOST': 'db',
                'PORT': '3307',
                'OPTIONS': {'charset': 'utf8mb4'},
            })
        self.assertEqual(command[0], 'mysqldump')
        self.assertIn('--single-transaction', command)
        self.assertIn('--no-tablespaces', command)
        self.assertIn('--host', command)
        self.assertIn('--port', command)
        self.assertEqual(command[-1], 'pzmanager')
        self.assertEqual(env['MYSQL_PWD'], 'secret')

    def test_unsupported_engine_is_rejected(self):
        fake = _FakeDbConnection('oracle', {'NAME': 'x'})
        with mock.patch.object(db_backup, 'connections', {'default': fake}):
            with self.assertRaises(db_backup.DbBackupError):
                db_backup.create_backup()

    def test_settings_come_from_application_settings(self):
        AppSetting.objects.update_or_create(
            key='DB_BACKUP_ENABLED', defaults={'value': '0'}
        )
        AppSetting.objects.update_or_create(
            key='DB_BACKUP_INTERVAL', defaults={'value': '120'}
        )
        AppSetting.objects.update_or_create(
            key='DB_BACKUP_KEEP', defaults={'value': '3'}
        )
        self.assertFalse(db_backup.backup_enabled())
        self.assertEqual(db_backup._interval_seconds(), 120)
        self.assertEqual(db_backup._keep_count(), 3)

    def test_management_command_is_registered(self):
        with mock.patch.object(
            db_backup,
            'create_backup',
            return_value={
                'name': 'manager_db_test.sqlite3',
                'size': 123,
                'engine': 'sqlite',
                'pruned': 0,
            },
        ):
            call_command('backup_manager_db', verbosity=0)


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------


class AuditLogTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_user(
            username='auditor', password='x'
        )

    def _request(self, ip='203.0.113.5'):
        from django.test import RequestFactory

        request = RequestFactory().post('/audit-test/')
        request.user = self.user
        request.META['REMOTE_ADDR'] = ip
        return request

    def test_record_stores_user_action_target_ip_and_details(self):
        audit.record(
            self._request(),
            'backup.delete',
            target='manual/old.zip',
            details='deleted from the UI',
        )
        entry = AuditLog.objects.get()
        self.assertEqual(entry.user, self.user)
        self.assertEqual(entry.username, 'auditor')
        self.assertEqual(entry.action, 'backup.delete')
        self.assertEqual(entry.target, 'manual/old.zip')
        self.assertEqual(entry.details, 'deleted from the UI')
        self.assertEqual(entry.ip_address, '203.0.113.5')
        self.assertTrue(entry.success)

    def test_retention_days_comes_from_application_settings(self):
        AppSetting.objects.update_or_create(
            key='AUDIT_LOG_RETENTION_DAYS', defaults={'value': '30'}
        )
        self.assertEqual(audit.retention_days(), 30)
        AppSetting.objects.update_or_create(
            key='AUDIT_LOG_RETENTION_DAYS', defaults={'value': '0'}
        )
        self.assertEqual(audit.retention_days(), 1)

    def test_prune_removes_only_expired_entries(self):
        AppSetting.objects.update_or_create(
            key='AUDIT_LOG_RETENTION_DAYS', defaults={'value': '30'}
        )
        old = AuditLog.objects.create(action='server.start', username='auditor')
        fresh = AuditLog.objects.create(action='server.stop', username='auditor')
        AuditLog.objects.filter(pk=old.pk).update(
            timestamp=timezone.now() - timedelta(days=31)
        )

        self.assertEqual(audit.prune(), 1)
        self.assertFalse(AuditLog.objects.filter(pk=old.pk).exists())
        self.assertTrue(AuditLog.objects.filter(pk=fresh.pk).exists())

    def test_record_prunes_expired_entries(self):
        AppSetting.objects.update_or_create(
            key='AUDIT_LOG_RETENTION_DAYS', defaults={'value': '30'}
        )
        old = AuditLog.objects.create(action='server.start', username='auditor')
        AuditLog.objects.filter(pk=old.pk).update(
            timestamp=timezone.now() - timedelta(days=31)
        )
        audit.record(self._request(), 'server.stop')
        self.assertFalse(AuditLog.objects.filter(pk=old.pk).exists())

    def test_audit_page_renders_and_requires_permission(self):
        AuditLog.objects.create(
            action='server.start', username='auditor', target='Project Zomboid'
        )
        allowed = get_user_model().objects.create_user(
            username='audit-viewer', password='x'
        )
        allowed.user_permissions.add(
            Permission.objects.get(codename='view_audit_log')
        )
        self.client.force_login(allowed)
        response = self.client.get(reverse('server:audit-log'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Project Zomboid')

        denied = get_user_model().objects.create_user(
            username='audit-denied', password='x'
        )
        self.client.force_login(denied)
        self.assertEqual(
            self.client.get(reverse('server:audit-log')).status_code, 403
        )


# ---------------------------------------------------------------------------
# Production settings hardening
# ---------------------------------------------------------------------------


class ProductionSettingsTests(TestCase):
    """production_settings must fail closed instead of using insecure defaults."""

    _VALID_ENV = {
        'DJANGO_SECRET_KEY': 'test-secret-key-0123456789-0123456789-0123456789',
        'DJANGO_ALLOWED_HOSTS': 'localhost,example.com',
    }

    def _load(self, env):
        with mock.patch.dict(os.environ, env, clear=True):
            module = importlib.import_module(
                'ProjectZomboidManager.production_settings'
            )
            return importlib.reload(module)

    def tearDown(self):
        # Leave the module importable for any later test or reload.
        self._load(self._VALID_ENV)

    def test_missing_secret_key_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            self._load({'DJANGO_ALLOWED_HOSTS': 'localhost'})

    def test_blank_secret_key_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            self._load({
                'DJANGO_SECRET_KEY': '   ',
                'DJANGO_ALLOWED_HOSTS': 'localhost',
            })

    def test_missing_allowed_hosts_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            self._load({
                'DJANGO_SECRET_KEY': self._VALID_ENV['DJANGO_SECRET_KEY'],
            })

    def test_valid_values_are_used_without_wildcard_fallback(self):
        module = self._load(self._VALID_ENV)
        self.assertEqual(
            module.SECRET_KEY, self._VALID_ENV['DJANGO_SECRET_KEY']
        )
        self.assertEqual(module.ALLOWED_HOSTS, ['localhost', 'example.com'])

    def test_staticfiles_use_manifest_storage(self):
        module = self._load(self._VALID_ENV)
        self.assertEqual(
            module.STORAGES['staticfiles']['BACKEND'],
            'whitenoise.storage.CompressedManifestStaticFilesStorage',
        )

    def test_security_defaults_keep_plain_http_working(self):
        module = self._load(self._VALID_ENV)
        self.assertFalse(module.SESSION_COOKIE_SECURE)
        self.assertFalse(module.CSRF_COOKIE_SECURE)
        self.assertFalse(module.SECURE_SSL_REDIRECT)
        self.assertEqual(module.SECURE_HSTS_SECONDS, 0)
        self.assertTrue(module.SECURE_CONTENT_TYPE_NOSNIFF)
        self.assertEqual(module.X_FRAME_OPTIONS, 'DENY')

    def test_https_proxy_enables_secure_defaults(self):
        module = self._load({
            **self._VALID_ENV,
            'DJANGO_USE_X_FORWARDED_PROTO': '1',
        })
        self.assertTrue(module.SESSION_COOKIE_SECURE)
        self.assertTrue(module.CSRF_COOKIE_SECURE)
        self.assertTrue(module.SECURE_SSL_REDIRECT)
        self.assertEqual(
            module.SECURE_PROXY_SSL_HEADER,
            ('HTTP_X_FORWARDED_PROTO', 'https'),
        )

    def test_security_flags_can_be_overridden(self):
        module = self._load({
            **self._VALID_ENV,
            'DJANGO_SESSION_COOKIE_SECURE': '1',
            'DJANGO_CSRF_COOKIE_SECURE': '1',
            'DJANGO_SECURE_SSL_REDIRECT': '1',
            'DJANGO_SECURE_HSTS_SECONDS': '31536000',
            'DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS': '1',
            'DJANGO_SECURE_HSTS_PRELOAD': '1',
            'DJANGO_SECURE_CONTENT_TYPE_NOSNIFF': '0',
            'DJANGO_X_FRAME_OPTIONS': 'sameorigin',
        })
        self.assertTrue(module.SESSION_COOKIE_SECURE)
        self.assertTrue(module.CSRF_COOKIE_SECURE)
        self.assertTrue(module.SECURE_SSL_REDIRECT)
        self.assertEqual(module.SECURE_HSTS_SECONDS, 31536000)
        self.assertTrue(module.SECURE_HSTS_INCLUDE_SUBDOMAINS)
        self.assertTrue(module.SECURE_HSTS_PRELOAD)
        self.assertFalse(module.SECURE_CONTENT_TYPE_NOSNIFF)
        self.assertEqual(module.X_FRAME_OPTIONS, 'SAMEORIGIN')

    def test_invalid_security_values_are_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            self._load({
                **self._VALID_ENV,
                'DJANGO_SECURE_HSTS_SECONDS': 'forever',
            })
        with self.assertRaises(ImproperlyConfigured):
            self._load({
                **self._VALID_ENV,
                'DJANGO_X_FRAME_OPTIONS': 'ALLOW',
            })


# ---------------------------------------------------------------------------
# Login brute-force protection
# ---------------------------------------------------------------------------


class LoginBruteForceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse('server:login')
        self.user = get_user_model().objects.create_user(
            username='alice', password='correct-horse'
        )

    def _post(self, username='alice', password='wrong', **extra):
        return self.client.post(
            self.url,
            {'username': username, 'password': password},
            **extra,
        )

    def _lockout_message(self, response):
        return str(response.context['lockout_message'])

    def test_lockout_replaces_generic_invalid_credentials_message(self):
        for _ in range(settings.LOGIN_MAX_FAILURES - 1):
            self._post()
        response = self._post()

        self.assertEqual(response.status_code, 429)
        message = self._lockout_message(response)
        self.assertIn('Demasiados intentos', message)
        self.assertNotIn('Por favor, introduzca', message)

    def test_locked_response_is_identical_for_correct_and_wrong_password(self):
        for _ in range(settings.LOGIN_MAX_FAILURES - 1):
            self._post()
        threshold = self._post()

        wrong = self._post(password='still-wrong')
        correct = self._post(password='correct-horse')

        self.assertEqual(wrong.status_code, 429)
        self.assertEqual(correct.status_code, 429)
        self.assertEqual(
            self._lockout_message(wrong),
            self._lockout_message(threshold),
        )
        self.assertEqual(
            self._lockout_message(correct),
            self._lockout_message(threshold),
        )

    def test_failed_logins_lock_the_pair_and_return_429(self):
        for _ in range(settings.LOGIN_MAX_FAILURES - 1):
            self.assertEqual(self._post().status_code, 200)
        response = self._post()
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response)
        # Even the right password is rejected while locked.
        self.assertEqual(
            self._post(password='correct-horse').status_code, 429
        )

    def test_successful_login_resets_pair_failures(self):
        for _ in range(settings.LOGIN_MAX_FAILURES - 1):
            self._post()
        response = self._post(password='correct-horse')
        self.assertEqual(response.status_code, 302)
        self.client.logout()
        for _ in range(settings.LOGIN_MAX_FAILURES - 1):
            self.assertEqual(self._post().status_code, 200)

    @override_settings(LOGIN_MAX_FAILURES=99, LOGIN_MAX_IP_FAILURES=3)
    def test_ip_limit_catches_username_spraying(self):
        for index in range(2):
            response = self._post(username=f'user{index}')
            self.assertEqual(response.status_code, 200)
        response = self._post(username='user2')
        self.assertEqual(response.status_code, 429)

    @override_settings(LOGIN_MAX_FAILURES=2, LOGIN_TRUST_X_FORWARDED_FOR=True)
    def test_forwarded_for_is_used_when_enabled(self):
        response = self._post(
            username='bob',
            HTTP_X_FORWARDED_FOR='203.0.113.9, 10.0.0.1',
        )
        self.assertEqual(response.status_code, 200)
        response = self._post(
            username='bob',
            HTTP_X_FORWARDED_FOR='203.0.113.9, 10.0.0.1',
        )
        self.assertEqual(response.status_code, 429)
        # A different client IP is not affected by the first lockout.
        response = self._post(
            username='bob',
            HTTP_X_FORWARDED_FOR='198.51.100.4',
        )
        self.assertEqual(response.status_code, 200)


class PzConfigErrorLoggingTests(TestCase):
    def test_app_setting_falls_back_and_logs_database_errors(self):
        with mock.patch(
            'server.models.AppSetting.objects.filter',
            side_effect=DatabaseError('db down'),
        ), self.assertLogs('server.pz_config', level='WARNING') as logs:
            self.assertEqual(
                pz_config.app_setting('LOGIN_MAX_FAILURES', 'fallback'),
                'fallback',
            )
        self.assertIn('LOGIN_MAX_FAILURES', '\n'.join(logs.output))

    def test_set_app_setting_logs_database_errors_without_raising(self):
        with mock.patch(
            'server.models.AppSetting.objects.get_or_create',
            side_effect=DatabaseError('db down'),
        ), self.assertLogs('server.pz_config', level='ERROR') as logs:
            pz_config.set_app_setting('SOME_KEY', 'value')
        self.assertIn('SOME_KEY', '\n'.join(logs.output))

    def test_selected_profile_falls_back_and_logs_database_errors(self):
        with mock.patch(
            'server.models.ServerProfile.objects.filter',
            side_effect=DatabaseError('db down'),
        ), self.assertLogs('server.pz_config', level='WARNING') as logs:
            self.assertIsNone(pz_config.selected_profile_name())
        self.assertIn('selected server profile', '\n'.join(logs.output))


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
        old = timezone.now() - timedelta(hours=25)
        SystemMetricSample.objects.create(timestamp=old, cpu_percent=1.0)
        before = SystemMetricSample.objects.count()

        metrics_sampler.record_once()

        after = SystemMetricSample.objects.count()
        self.assertEqual(after, before)  # +1 new, -1 pruned old
        self.assertFalse(SystemMetricSample.objects.filter(timestamp=old).exists())
        latest = SystemMetricSample.objects.order_by('-timestamp').first()
        self.assertIsNotNone(latest)
        self.assertGreaterEqual(latest.mem_total_bytes, 0)

    def test_retention_hours_can_be_changed_from_application_settings(self):
        AppSetting.objects.update_or_create(
            key='PZ_METRICS_RETENTION_HOURS', defaults={'value': '2'}
        )
        self.assertEqual(metrics_sampler.retention_seconds(), 7200.0)

    def test_retention_hours_prunes_old_samples(self):
        AppSetting.objects.update_or_create(
            key='PZ_METRICS_RETENTION_HOURS', defaults={'value': '2'}
        )
        old = timezone.now() - timedelta(hours=3)
        SystemMetricSample.objects.create(timestamp=old, cpu_percent=1.0)
        metrics_sampler.record_once()
        self.assertFalse(SystemMetricSample.objects.filter(timestamp=old).exists())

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
        self.assertEqual(d['samples'], 2)
        self.assertEqual(d['stats']['cpu']['min'], 10.0)
        self.assertEqual(d['stats']['cpu']['max'], 20.0)
        self.assertEqual(d['stats']['cpu']['avg'], 15.0)

    def test_history_downsamples_and_keeps_stats(self):
        self.client.force_login(_user_with_status_perm('viewer4'))
        now = timezone.now()
        rows = [
            SystemMetricSample(
                timestamp=now - timedelta(seconds=10 * (399 - i)),
                cpu_percent=float(i),
                mem_percent=50.0,
                disk_percent=40.0,
                net_rx_bytes_per_sec=float(i * 100),
                net_tx_bytes_per_sec=float(i * 50),
            )
            for i in range(400)
        ]
        SystemMetricSample.objects.bulk_create(rows)
        d = self.client.get(
            reverse('server:system-metrics-history') + '?minutes=1440&points=50'
        ).json()
        self.assertEqual(d['samples'], 400)
        self.assertLessEqual(len(d['series']), 50)
        self.assertEqual(d['stats']['cpu']['min'], 0.0)
        self.assertEqual(d['stats']['cpu']['max'], 399.0)
        self.assertAlmostEqual(d['stats']['cpu']['avg'], 199.5, places=1)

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


# ---------------------------------------------------------------------------
# RCON
# ---------------------------------------------------------------------------

from . import rcon, rcon_config  # noqa: E402


class SourceRconProtocolTests(TestCase):
    """Source RCON wire protocol against a live in-process mock server."""

    def _start_mock(self, password='secret', response=None):
        import socket
        import threading

        def recv_exactly(conn, n):
            b = bytearray()
            while len(b) < n:
                c = conn.recv(n - len(b))
                if not c:
                    raise ConnectionError
                b.extend(c)
            return bytes(b)

        def recv_pkt(conn):
            import struct as _s
            (size,) = _s.unpack('<i', recv_exactly(conn, 4))
            data = recv_exactly(conn, size)
            pid, pt = _s.unpack('<ii', data[:8])
            return pid, pt, data[8:].rstrip(b'\x00').decode('utf-8', 'replace')

        def send_pkt(conn, pid, pt, body=''):
            import struct as _s
            payload = _s.pack('<ii', pid, pt) + body.encode() + b'\x00\x00'
            conn.sendall(_s.pack('<i', len(payload)) + payload)

        received = []
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(('127.0.0.1', 0)); srv.listen(5)
        port = srv.getsockname()[1]

        def handle(conn):
            authed = False
            try:
                while True:
                    try:
                        pid, pt, body = recv_pkt(conn)
                    except (ConnectionError, OSError):
                        break
                    if pt == rcon.SERVERDATA_AUTH:
                        if body == password:
                            authed = True
                            send_pkt(conn, pid, rcon.SERVERDATA_RESPONSE_VALUE, '')
                            send_pkt(conn, pid, rcon.SERVERDATA_AUTH_RESPONSE, '')
                        else:
                            send_pkt(conn, pid, rcon.SERVERDATA_RESPONSE_VALUE, '')
                            send_pkt(conn, rcon.AUTH_FAILED_ID, rcon.SERVERDATA_AUTH_RESPONSE, '')
                    elif pt == rcon.SERVERDATA_EXECCOMMAND and authed:
                        received.append(body)
                        send_pkt(conn, pid, rcon.SERVERDATA_RESPONSE_VALUE, (response if response is not None else 'ok: ' + body))
            finally:
                conn.close()

        def serve():
            while True:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                threading.Thread(target=handle, args=(conn,), daemon=True).start()

        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(srv.close)
        return port, received

    def test_exec_roundtrip(self):
        port, received = self._start_mock()
        out = rcon.rcon_execute('127.0.0.1', port, 'secret', '  players  ', timeout=2)
        self.assertEqual(out, 'ok: players')
        self.assertEqual(received, ['players'])

    def test_bad_password_raises_auth_error(self):
        port, _ = self._start_mock(password='secret')
        with self.assertRaises(rcon.RconAuthError):
            rcon.rcon_execute('127.0.0.1', port, 'nope', 'players', timeout=2)

    def test_empty_password_raises_auth_error(self):
        port, _ = self._start_mock()
        with self.assertRaises(rcon.RconAuthError):
            rcon.rcon_execute('127.0.0.1', port, '', 'players', timeout=2)

    def test_connection_refused_raises_rcon_error(self):
        with self.assertRaises(rcon.RconError):
            rcon.rcon_execute('127.0.0.1', 1, 'x', 'players', timeout=1)

    def test_command_batch_roundtrip(self):
        port, received = self._start_mock()
        with rcon.RconClient('127.0.0.1', port, 'secret', timeout=2) as c:
            c.authenticate()
            outputs = c.command_batch(['stats game all', 'stats performance all'])
        self.assertEqual(outputs, ['ok: stats game all', 'ok: stats performance all'])
        self.assertEqual(received, ['stats game all', 'stats performance all'])

    def test_empty_command_rejected(self):
        port, _ = self._start_mock()
        with rcon.RconClient('127.0.0.1', port, 'secret', timeout=2) as c:
            c.authenticate()
            with self.assertRaises(rcon.RconError):
                c.command('   ')

    def test_nul_stripped_from_command(self):
        port, received = self._start_mock()
        rcon.rcon_execute('127.0.0.1', port, 'secret', 'save\x00evil', timeout=2)
        self.assertEqual(received, ['saveevil'])

    def test_send_command_does_not_wait_for_response(self):
        port, received = self._start_mock()
        with rcon.RconClient('127.0.0.1', port, 'secret', timeout=2) as c:
            c.authenticate()
            c.send_command('quit')
        for _ in range(50):
            if received:
                break
            time.sleep(0.01)
        self.assertEqual(received, ['quit'])

    def test_send_command_rejects_empty(self):
        port, _ = self._start_mock()
        with rcon.RconClient('127.0.0.1', port, 'secret', timeout=2) as c:
            c.authenticate()
            with self.assertRaises(rcon.RconError):
                c.send_command('   ')


class RconConfigTests(TestCase):
    def test_defaults_localhost_27015(self):
        with mock.patch.object(rcon_config.pz_config, 'read_server_ini', return_value={}), \
             mock.patch.object(rcon_config.pz_config, 'load', return_value={}):
            cfg = rcon_config.resolve_rcon_config()
        self.assertEqual(cfg.host, '127.0.0.1')
        self.assertEqual(cfg.port, 27015)
        self.assertFalse(cfg.rcon_enabled)
        self.assertEqual(cfg.endpoint, '127.0.0.1:27015')

    def test_reads_ini_rconport_password_and_ip(self):
        ini = {'RCONPort': '27999', 'RCONPassword': 'pw', 'IP': '192.168.1.5'}
        with mock.patch.object(rcon_config.pz_config, 'read_server_ini', return_value=ini), \
             mock.patch.object(rcon_config.pz_config, 'load', return_value={}):
            cfg = rcon_config.resolve_rcon_config()
        self.assertEqual(cfg.port, 27999)
        self.assertEqual(cfg.password, 'pw')
        self.assertEqual(cfg.host, '192.168.1.5')
        self.assertTrue(cfg.rcon_enabled)

    def test_wildcard_ip_uses_loopback(self):
        with mock.patch.object(rcon_config.pz_config, 'read_server_ini', return_value={'IP': '0.0.0.0'}), \
             mock.patch.object(rcon_config.pz_config, 'load', return_value={}):
            self.assertEqual(rcon_config.resolve_rcon_config().host, '127.0.0.1')

    def test_env_overrides(self):
        env = {'PZ_RCON_HOST': '10.0.0.1', 'PZ_RCON_PORT': '1111', 'PZ_RCON_PASSWORD': 'secret'}
        with mock.patch.dict('os.environ', env), \
             mock.patch.object(rcon_config.pz_config, 'read_server_ini', return_value={}), \
             mock.patch.object(rcon_config.pz_config, 'load', return_value={}):
            cfg = rcon_config.resolve_rcon_config()
        self.assertEqual((cfg.host, cfg.port, cfg.password), ('10.0.0.1', 1111, 'secret'))

    def test_safe_dict_has_no_password(self):
        cfg = rcon_config.RconConfig(host='h', port=1, password='topsecret', timeout=1.0)
        d = cfg.safe_dict()
        self.assertNotIn('password', d)
        self.assertNotIn('topsecret', str(d))


class RconViewTests(TestCase):
    def _perm_user(self, username):
        u = get_user_model().objects.create_user(username=username, password='x')
        u.user_permissions.add(Permission.objects.get(codename='use_rcon'))
        return u

    def _cfg(self):
        return rcon_config.RconConfig(host='127.0.0.1', port=27015, password='pw', timeout=1.0)

    def test_page_requires_permission(self):
        self.client.force_login(get_user_model().objects.create_user(username='norcon', password='x'))
        self.assertEqual(self.client.get(reverse('server:rcon')).status_code, 403)

    def test_page_renders_for_permitted_user(self):
        self.client.force_login(self._perm_user('rconuser'))
        res = self.client.get(reverse('server:rcon'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'rcon-console')
        self.assertContains(res, 'server/js/rcon.js')

    def test_exec_requires_permission(self):
        self.client.force_login(get_user_model().objects.create_user(username='norcon2', password='x'))
        res = self.client.post(reverse('server:rcon-exec'), {'command': 'players'})
        self.assertEqual(res.status_code, 403)

    def test_exec_requires_post(self):
        self.client.force_login(self._perm_user('rconuser2'))
        self.assertEqual(self.client.get(reverse('server:rcon-exec')).status_code, 405)

    def test_exec_runs_command(self):
        self.client.force_login(self._perm_user('rconuser3'))
        with mock.patch('server.pz_server.is_running', return_value=True), \
             mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg()), \
             mock.patch('server.rcon.rcon_execute', return_value='Players connected (0):') as ex:
            res = self.client.post(reverse('server:rcon-exec'), {'command': 'players'})
        self.assertEqual(res.status_code, 200)
        d = res.json()
        self.assertTrue(d['ok']); self.assertEqual(d['output'], 'Players connected (0):'); self.assertEqual(d['command'], 'players')
        ex.assert_called_once()
        # never returns the password
        self.assertNotIn('pw', str(d))

    def test_exec_empty_command_400(self):
        self.client.force_login(self._perm_user('rconuser4'))
        res = self.client.post(reverse('server:rcon-exec'), {'command': '   '})
        self.assertEqual(res.status_code, 400)

    def test_exec_pz_not_running_409(self):
        self.client.force_login(self._perm_user('rconuser5'))
        with mock.patch('server.pz_server.is_running', return_value=False), \
             mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg()):
            res = self.client.post(reverse('server:rcon-exec'), {'command': 'players'})
        self.assertEqual(res.status_code, 409)

    def test_exec_rcon_disabled_400(self):
        self.client.force_login(self._perm_user('rconuser6'))
        cfg = rcon_config.RconConfig(host='127.0.0.1', port=27015, password='', timeout=1.0)
        with mock.patch('server.pz_server.is_running', return_value=True), \
             mock.patch('server.rcon_config.resolve_rcon_config', return_value=cfg):
            res = self.client.post(reverse('server:rcon-exec'), {'command': 'players'})
        self.assertEqual(res.status_code, 400)

    def test_exec_auth_error_401(self):
        self.client.force_login(self._perm_user('rconuser7'))
        with mock.patch('server.pz_server.is_running', return_value=True), \
             mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg()), \
             mock.patch('server.rcon.rcon_execute', side_effect=rcon.RconAuthError('bad password')):
            res = self.client.post(reverse('server:rcon-exec'), {'command': 'players'})
        self.assertEqual(res.status_code, 401)

    def test_exec_rcon_error_502(self):
        self.client.force_login(self._perm_user('rconuser8'))
        with mock.patch('server.pz_server.is_running', return_value=True), \
             mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg()), \
             mock.patch('server.rcon.rcon_execute', side_effect=rcon.RconError('conn refused')):
            res = self.client.post(reverse('server:rcon-exec'), {'command': 'players'})
        self.assertEqual(res.status_code, 502)

    def test_status_no_password_leak(self):
        self.client.force_login(self._perm_user('rconuser9'))
        with mock.patch('server.pz_server.is_running', return_value=False), \
             mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg()):
            d = self.client.get(reverse('server:rcon-status')).json()
        self.assertNotIn('password', d); self.assertNotIn('pw', str(d)); self.assertFalse(d['connected'])


# ---------------------------------------------------------------------------
# Project Zomboid user management
# ---------------------------------------------------------------------------

from . import pz_users  # noqa: E402


class ProfileLockTests(TestCase):
    def _setup(self, selected='servertest', active='servertest', running=True):
        return mock.patch.multiple(
            pz_users.pz_server, is_running=mock.Mock(return_value=running), active_server_name=mock.Mock(return_value=active)
        ), mock.patch.object(pz_users, 'selected_server_name', return_value=selected)

    def test_unlocked_when_selected_matches_active_and_running(self):
        m1, m2 = self._setup('servertest', 'servertest', True)
        with m1, m2:
            lock = pz_users.profile_lock()
        self.assertFalse(lock['locked']); self.assertEqual(lock['reason'], '')
        self.assertEqual(lock['active'], 'servertest'); self.assertEqual(lock['selected'], 'servertest')

    def test_locked_when_pz_not_running(self):
        m1, m2 = self._setup('servertest', 'servertest', False)
        with m1, m2:
            lock = pz_users.profile_lock()
        self.assertTrue(lock['locked']); self.assertEqual(lock['reason'], 'pz-not-running')

    def test_locked_when_active_unknown(self):
        m1, m2 = self._setup('servertest', None, True)
        with m1, m2:
            lock = pz_users.profile_lock()
        self.assertTrue(lock['locked']); self.assertEqual(lock['reason'], 'unknown-active-profile')

    def test_locked_when_profile_changed_not_restarted(self):
        # app now selects "newworld" but running PZ still uses "servertest"
        m1, m2 = self._setup('newworld', 'servertest', True)
        with m1, m2:
            lock = pz_users.profile_lock()
        self.assertTrue(lock['locked'])
        self.assertEqual(lock['reason'], 'profile-not-in-use')
        self.assertEqual(lock['selected'], 'newworld'); self.assertEqual(lock['active'], 'servertest')

    def test_unlocked_after_restart_on_new_profile(self):
        # restart -> running PZ now uses "newworld" == selected
        m1, m2 = self._setup('newworld', 'newworld', True)
        with m1, m2:
            lock = pz_users.profile_lock()
        self.assertFalse(lock['locked'])


class ServerConfigSelectionTests(TestCase):
    """Browsing profiles must not change the selected one (PZ Users lock)."""

    def _perm_user(self, name):
        u = get_user_model().objects.create_user(username=name, password='x')
        u.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        return u

    def setUp(self):
        from .models import ServerProfile
        self.prod = ServerProfile.objects.create(
            name='prod', is_selected=True, settings={'MIN_MEMORY': '9876m'},
        )
        self.test = ServerProfile.objects.create(
            name='test', is_selected=False, settings={'MIN_MEMORY': '1234m'},
        )

    def test_preview_get_does_not_change_selected_profile(self):
        from .models import ServerProfile
        self.client.force_login(self._perm_user('cfg1'))
        with mock.patch('server.pz_config.read_server_ini', return_value={}):
            res = self.client.get(reverse('server:server-config'), {'servername': 'test'})
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, '1234m')
        self.assertTrue(ServerProfile.objects.get(name='prod').is_selected)
        self.assertFalse(ServerProfile.objects.get(name='test').is_selected)
        # Returning to the page (no preview) shows the saved/original profile.
        res = self.client.get(reverse('server:server-config'))
        self.assertContains(res, '9876m')
        self.assertNotContains(res, '1234m')

    def test_load_preview_keeps_selected_profile(self):
        from . import pz_config
        with mock.patch('server.pz_config.read_server_ini', return_value={}):
            cfg = pz_config.load('test')
        self.assertEqual(cfg['SERVERNAME'], 'test')
        self.assertEqual(cfg['MIN_MEMORY'], '1234m')
        self.assertEqual(pz_config.selected_profile_name(), 'prod')

    def test_saving_the_form_selects_the_profile(self):
        from .models import ServerProfile
        self.client.force_login(self._perm_user('cfg2'))
        with mock.patch('server.pz_config.write_server_ini'):
            res = self.client.post(reverse('server:server-config-update'), {
                'SERVERNAME': 'test',
                'ADMINUSERNAME': 'admin',
                'ADMINPASSWORD': 'TestAdmin123',
                'RCONPASSWORD': 'TestRcon123',
                'PORT': '16261',
                'UDPPORT': '16262',
                'MIN_MEMORY': '1234m',
                'MAX_MEMORY': '2048m',
                'LANG': 'en_US.UTF-8',
            })
        self.assertEqual(res.status_code, 302)
        self.assertFalse(ServerProfile.objects.get(name='prod').is_selected)
        self.assertTrue(ServerProfile.objects.get(name='test').is_selected)

    def test_self_managed_mods_lock_hint_is_rendered(self):
        self.client.force_login(self._perm_user('cfg3'))
        with mock.patch('server.pz_config.read_server_ini', return_value={}):
            res = self.client.get(reverse('server:server-config'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'mods_lock.js')
        self.assertContains(res, 'cfg-locked-hint')

    def test_server_config_shows_launch_command_and_pz_languages(self):
        self.client.force_login(self._perm_user('cfg4'))
        options = [{'value': 'en_US.UTF-8', 'label': 'English', 'code': 'EN'}]
        with mock.patch('server.pz_config.read_server_ini', return_value={}), \
             mock.patch('server.pz_config.list_locale_options', return_value=options), \
             mock.patch(
                 'server.pz_server.launch_command',
                 return_value='/pz/start-server.sh -Xmx1g -- -port 16261',
             ):
            res = self.client.get(reverse('server:server-config'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'cfg-command')
        self.assertContains(res, '/pz/start-server.sh -Xmx1g -- -port 16261')
        self.assertContains(res, 'English (en_US.UTF-8)')

    def test_settings_layout_and_sections_are_rendered(self):
        self.client.force_login(self._perm_user('cfg5'))
        with mock.patch('server.pz_config.read_server_ini', return_value={}):
            res = self.client.get(reverse('server:server-config'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'settings-layout')
        self.assertContains(res, 'settings-nav')
        self.assertContains(res, 'settings-savebar')
        self.assertContains(res, 'settings_dirty.js')
        self.assertContains(res, 'id="cfg-public-access"')
        self.assertContains(res, 'id="cfg-mods"')


class ServerProfileDeleteTests(TestCase):
    """Deleting a server profile must remove its DB row and all owned files."""

    def setUp(self):
        from .models import ServerProfile
        self.prod = ServerProfile.objects.create(name='prod', is_selected=True)
        self.test = ServerProfile.objects.create(name='test', is_selected=False)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name) / 'cache'

    def _seed(self, name):
        targets = [
            self.cache / 'Server' / f'{name}.ini',
            self.cache / 'Server' / f'{name}_SandboxVars.lua',
            self.cache / 'Server' / f'{name}_spawnpoints.lua',
            self.cache / 'Server' / f'{name}_spawnregions.lua',
            self.cache / 'db' / f'{name}.db',
            self.cache / 'db' / f'{name}.db-wal',
            self.cache / 'Saves' / 'Multiplayer' / name / 'world.bin',
        ]
        for path in targets:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('x', encoding='utf-8')

    def _delete(self, name, running=False, active='servertest'):
        with mock.patch('server.pz_config._cache_dir', return_value=self.cache), \
             mock.patch('server.pz_server.is_running', return_value=running), \
             mock.patch('server.pz_server.active_server_name', return_value=active):
            return pz_profiles.delete_profile(name)

    def test_deletes_all_related_files_and_row(self):
        self._seed('test')
        self._seed('prod')
        result = self._delete('test')
        self.assertEqual(result['name'], 'test')
        self.assertEqual(result['files'], 6)
        self.assertEqual(result['directories'], 1)
        from .models import ServerProfile
        self.assertFalse(ServerProfile.objects.filter(name='test').exists())
        self.assertTrue(ServerProfile.objects.get(name='prod').is_selected)
        self.assertFalse((self.cache / 'Server' / 'test.ini').exists())
        self.assertFalse((self.cache / 'Server' / 'test_SandboxVars.lua').exists())
        self.assertFalse((self.cache / 'db' / 'test.db').exists())
        self.assertFalse((self.cache / 'db' / 'test.db-wal').exists())
        self.assertFalse((self.cache / 'Saves' / 'Multiplayer' / 'test').exists())
        # Other profiles are untouched.
        self.assertTrue((self.cache / 'Server' / 'prod.ini').is_file())
        self.assertTrue((self.cache / 'db' / 'prod.db').is_file())
        self.assertTrue((self.cache / 'Saves' / 'Multiplayer' / 'prod' / 'world.bin').is_file())

    def test_deleting_selected_profile_selects_replacement(self):
        self._delete('prod')
        from .models import ServerProfile
        self.assertFalse(ServerProfile.objects.filter(name='prod').exists())
        self.assertTrue(ServerProfile.objects.get(name='test').is_selected)

    def test_refuses_profile_used_by_running_server(self):
        self._seed('test')
        with self.assertRaises(pz_profiles.ProfileDeleteError):
            self._delete('test', running=True, active='test')
        from .models import ServerProfile
        self.assertTrue(ServerProfile.objects.filter(name='test').exists())
        self.assertTrue((self.cache / 'Server' / 'test.ini').is_file())

    def test_refuses_current_profile_even_if_another_one_is_running(self):
        self._seed('prod')
        # 'prod' is the app-selected (current) profile, but PZ still runs
        # with 'test' (e.g. changed in the UI without restarting).
        with self.assertRaises(pz_profiles.ProfileDeleteError):
            self._delete('prod', running=True, active='test')
        from .models import ServerProfile
        self.assertTrue(ServerProfile.objects.filter(name='prod').exists())
        self.assertTrue((self.cache / 'Server' / 'prod.ini').is_file())

    def test_allows_deleting_non_current_profile_while_server_runs(self):
        self._seed('test')
        self._delete('test', running=True, active='prod')
        from .models import ServerProfile
        self.assertFalse(ServerProfile.objects.filter(name='test').exists())
        self.assertFalse((self.cache / 'Server' / 'test.ini').exists())

    def test_rejects_path_traversal(self):
        with self.assertRaises(pz_profiles.ProfileDeleteError):
            pz_profiles.delete_profile('../prod')

    def test_refuses_deletion_when_active_profile_is_unknown(self):
        self._seed('test')
        with self.assertRaises(pz_profiles.ProfileDeleteError):
            self._delete('test', running=True, active=None)
        self.assertTrue((self.cache / 'Server' / 'test.ini').is_file())

    def test_profile_row_without_files_is_still_deleted(self):
        result = self._delete('test')
        self.assertEqual(result['files'], 0)
        self.assertEqual(result['directories'], 0)
        from .models import ServerProfile
        self.assertFalse(ServerProfile.objects.filter(name='test').exists())

    def test_view_deletes_and_redirects(self):
        user = get_user_model().objects.create_user(username='cfgdel', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        self.client.force_login(user)
        self._seed('test')
        with mock.patch('server.pz_config._cache_dir', return_value=self.cache), \
             mock.patch('server.pz_server.is_running', return_value=False):
            res = self.client.post(
                reverse('server:server-config-ini-delete'), {'name': 'test'},
            )
        self.assertRedirects(res, reverse('server:server-config'))
        from .models import ServerProfile
        self.assertFalse(ServerProfile.objects.filter(name='test').exists())

    def test_view_requires_post(self):
        user = get_user_model().objects.create_user(username='cfgdel2', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        self.client.force_login(user)
        res = self.client.get(reverse('server:server-config-ini-delete'))
        self.assertEqual(res.status_code, 405)


class ProfileSecretsTests(TestCase):
    """Secure admin/RCON passwords for new and default profiles."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name)

    def _ensure(self, name='servertest'):
        from . import pz_config
        with mock.patch('server.pz_config._cache_dir', return_value=self.cache):
            return pz_config.ensure_profile_secrets(name)

    def test_generate_password_is_strong_and_alphanumeric(self):
        from . import pz_config
        passwords = {pz_config.generate_password() for _ in range(20)}
        self.assertEqual(len(passwords), 20)
        for password in passwords:
            self.assertGreaterEqual(len(password), 24)
            self.assertTrue(password.isalnum())

    def test_ensure_creates_selected_profile_and_ini(self):
        from .models import ServerProfile
        result = self._ensure('servertest')
        self.assertTrue(result['created'])
        self.assertEqual(set(result['generated']), {'admin', 'rcon'})
        profile = ServerProfile.objects.get(name='servertest')
        self.assertTrue(profile.is_selected)
        self.assertGreaterEqual(len(profile.settings['ADMINPASSWORD']), 24)
        self.assertGreaterEqual(len(profile.settings['RCONPASSWORD']), 24)
        ini = (self.cache / 'Server' / 'servertest.ini').read_text()
        self.assertIn(f"RCONPassword={profile.settings['RCONPASSWORD']}", ini)

    def test_ensure_keeps_existing_passwords(self):
        from . import pz_config
        from .models import ServerProfile
        with mock.patch('server.pz_config._cache_dir', return_value=self.cache):
            ServerProfile.objects.create(
                name='servertest', is_selected=True,
                settings={'ADMINPASSWORD': 'ExistingAdmin1', 'RCONPASSWORD': 'ExistingRcon1'},
            )
            (self.cache / 'Server').mkdir(parents=True)
            (self.cache / 'Server' / 'servertest.ini').write_text(
                'RCONPassword=ExistingRcon1\n', encoding='utf-8',
            )
            result = pz_config.ensure_profile_secrets('servertest')
        self.assertEqual(result['generated'], [])
        profile = ServerProfile.objects.get(name='servertest')
        self.assertEqual(profile.settings['ADMINPASSWORD'], 'ExistingAdmin1')
        self.assertEqual(profile.settings['RCONPASSWORD'], 'ExistingRcon1')

    def test_ensure_imports_rcon_from_existing_ini(self):
        from . import pz_config
        from .models import ServerProfile
        with mock.patch('server.pz_config._cache_dir', return_value=self.cache):
            (self.cache / 'Server').mkdir(parents=True)
            (self.cache / 'Server' / 'servertest.ini').write_text(
                'RCONPassword=FromIniPass1\n', encoding='utf-8',
            )
            result = pz_config.ensure_profile_secrets('servertest')
        self.assertEqual(result['generated'], ['admin'])
        profile = ServerProfile.objects.get(name='servertest')
        self.assertEqual(profile.settings['RCONPASSWORD'], 'FromIniPass1')

    def test_default_profile_is_skipped_for_management_commands(self):
        from . import pz_config
        from .models import ServerProfile
        with mock.patch('server.pz_config.sys.argv', ['manage.py', 'test']):
            self.assertIsNone(pz_config.ensure_default_profile())
        self.assertFalse(ServerProfile.objects.exists())

    def test_default_profile_created_on_app_startup(self):
        from . import pz_config
        from .models import ServerProfile
        with mock.patch('server.pz_config.sys.argv', ['gunicorn', 'wsgi:application']), \
             mock.patch('server.pz_config._cache_dir', return_value=self.cache):
            result = pz_config.ensure_default_profile()
        self.assertIsNotNone(result)
        self.assertTrue(ServerProfile.objects.filter(name='servertest', is_selected=True).exists())

    def test_server_config_create_generates_secrets(self):
        from .models import ServerProfile
        user = get_user_model().objects.create_user(username='newprof', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        self.client.force_login(user)
        with mock.patch('server.pz_config._cache_dir', return_value=self.cache):
            response = self.client.post(
                reverse('server:server-config-ini-create'), {'name': 'newserver'},
            )
        self.assertEqual(response.status_code, 302)
        profile = ServerProfile.objects.get(name='newserver')
        self.assertTrue(profile.settings.get('ADMINPASSWORD'))
        self.assertTrue(profile.settings.get('RCONPASSWORD'))
        self.assertTrue((self.cache / 'Server' / 'newserver.ini').is_file())


class ServerConfigValidationTests(TestCase):
    def _user(self):
        user = get_user_model().objects.create_user(username='cfgval', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        return user

    def _post(self, **overrides):
        data = {
            'SERVERNAME': 'test',
            'ADMINUSERNAME': 'admin',
            'ADMINPASSWORD': 'TestAdmin123',
            'RCONPASSWORD': 'TestRcon123',
            'PORT': '16261',
            'UDPPORT': '16262',
            'MIN_MEMORY': '1024m',
            'MAX_MEMORY': '2048m',
            'LANG': 'en_US.UTF-8',
        }
        data.update(overrides)
        return data

    def test_passwords_are_required(self):
        from . import pz_config
        errors = pz_config.validate(self._post(ADMINPASSWORD='', RCONPASSWORD=''))
        self.assertIn('ADMINPASSWORD', errors)
        self.assertIn('RCONPASSWORD', errors)

    def test_valid_values_have_no_errors(self):
        from . import pz_config
        self.assertEqual(pz_config.validate(self._post()), {})

    def test_invalid_name_ports_and_memory_are_rejected(self):
        from . import pz_config
        errors = pz_config.validate(self._post(
            SERVERNAME='../evil',
            PORT='0',
            UDPPORT='not-a-port',
            MIN_MEMORY='4096m',
            MAX_MEMORY='1024m',
        ))
        self.assertIn('SERVERNAME', errors)
        self.assertIn('PORT', errors)
        self.assertIn('UDPPORT', errors)
        self.assertIn('MAX_MEMORY', errors)

    def test_save_raises_validation_error(self):
        from . import pz_config
        with self.assertRaises(pz_config.ConfigValidationError):
            pz_config.save(self._post(ADMINPASSWORD=''))

    def test_view_rerenders_with_error_and_does_not_save(self):
        from .models import ServerProfile
        self.client.force_login(self._user())
        with mock.patch('server.pz_config.read_server_ini', return_value={}):
            response = self.client.post(
                reverse('server:server-config-update'),
                self._post(ADMINPASSWORD='', RCONPASSWORD=''),
            )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Este campo es obligatorio.')
        self.assertFalse(ServerProfile.objects.filter(name='test').exists())

    def test_save_accepts_valid_payload(self):
        from .models import ServerProfile
        self.client.force_login(self._user())
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch('server.pz_config._cache_dir', return_value=Path(tmp)):
            response = self.client.post(
                reverse('server:server-config-update'), self._post(),
            )
        self.assertRedirects(response, reverse('server:server-config'))
        profile = ServerProfile.objects.get(name='test')
        self.assertEqual(profile.settings['ADMINPASSWORD'], 'TestAdmin123')
        self.assertEqual(profile.settings['RCONPASSWORD'], 'TestRcon123')


class HeaderRestartButtonTests(TestCase):
    def _user(self, name):
        user = get_user_model().objects.create_user(username=name, password='x')
        for codename in ('view_server_status', 'change_server_status'):
            user.user_permissions.add(Permission.objects.get(codename=codename))
        return user

    def test_restart_is_disabled_when_server_is_stopped(self):
        self.client.force_login(self._user('header1'))
        with mock.patch('server.pz_server.is_running', return_value=False), \
             mock.patch('server.pz_server.is_starting', return_value=False), \
             mock.patch('server.pz_server.is_stopping', return_value=False), \
             mock.patch('server.pz_server.get_pz_version', return_value='unknown'):
            response = self.client.get(reverse('server:profile'))
        self.assertContains(response, 'id="pz-restart-btn" disabled')

    def test_restart_is_enabled_when_server_is_running(self):
        self.client.force_login(self._user('header2'))
        with mock.patch('server.pz_server.is_running', return_value=True), \
             mock.patch('server.pz_server.is_starting', return_value=False), \
             mock.patch('server.pz_server.is_stopping', return_value=False), \
             mock.patch('server.pz_server.get_pz_version', return_value='42.22.2'):
            response = self.client.get(reverse('server:profile'))
        self.assertNotContains(response, 'id="pz-restart-btn" disabled')

    def test_restart_is_disabled_while_stopping(self):
        self.client.force_login(self._user('header3'))
        with mock.patch('server.pz_server.is_running', return_value=True), \
             mock.patch('server.pz_server.is_starting', return_value=False), \
             mock.patch('server.pz_server.is_stopping', return_value=True), \
             mock.patch('server.pz_server.get_pz_version', return_value='42.22.2'):
            response = self.client.get(reverse('server:profile'))
        self.assertContains(response, 'id="pz-restart-btn" disabled')


class ToastMessageTests(TestCase):
    def test_django_messages_render_as_toast(self):
        user = get_user_model().objects.create_user(username='toast1', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_status'))
        self.client.force_login(user)
        with mock.patch('server.pz_server.is_running', return_value=True):
            response = self.client.post(reverse('server:pz-start'), follow=True)
        self.assertContains(response, 'id="toast-stack"')
        self.assertContains(response, 'toast toast-info')
        self.assertContains(response, 'toast-msg')
        self.assertContains(response, 'data-toast-close')


class PresetTranslationTests(TestCase):
    def setUp(self):
        from . import pz_presets
        pz_presets._CACHE.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.install = Path(self.tmp.name)
        root = self.install / 'media' / 'lua' / 'shared' / 'Translate'
        for lang, data in {
            'ES': {
                'UI_NewGame_Apocalypse': 'Apocalipsis',
                'UI_NewGame_Apocalypse_desc': 'Descripción apocalíptica.<LINE>Segunda línea.',
                'UI_NewGame_SixMonths': '6 meses después',
                'UI_NewGame_SixMonths_desc': 'Seis meses.',
                'UI_NewGame_Sandbox': 'Mundo abierto',
                'UI_NewGame_Sandbox_desc': 'Personalizado.',
            },
            'EN': {
                'UI_NewGame_Apocalypse': 'Apocalypse',
                'UI_NewGame_Apocalypse_desc': 'Apocalypse description.',
                'UI_NewGame_SixMonths': 'Six Months Later',
                'UI_NewGame_SixMonths_desc': 'Six months.',
                'UI_NewGame_Sandbox': 'Custom Sandbox',
                'UI_NewGame_Sandbox_desc': 'Custom.',
            },
        }.items():
            directory = root / lang
            directory.mkdir(parents=True)
            (directory / 'UI.json').write_text(json.dumps(data), encoding='utf-8')

    def _list(self, lang):
        from . import pz_presets
        with mock.patch('server.pz_config.server_install_dir', return_value=self.install), \
             mock.patch('server.pz_config.list_server_presets', return_value=[
                 'Apocalypse', 'SixMonthsLater', 'SandboxVars', 'UnknownPreset',
             ]), \
             mock.patch('server.pz_presets.get_language', return_value=lang):
            return {p['value']: p for p in pz_presets.list_presets()}

    def test_spanish_labels_and_descriptions(self):
        presets = self._list('es')
        self.assertEqual(presets['Apocalypse']['label'], 'Apocalipsis')
        self.assertEqual(
            presets['Apocalypse']['description'],
            'Descripción apocalíptica.\nSegunda línea.',
        )
        self.assertEqual(presets['SixMonthsLater']['label'], '6 meses después')
        self.assertEqual(presets['SandboxVars']['label'], 'Mundo abierto')
        self.assertEqual(presets['UnknownPreset']['label'], 'Unknown Preset')
        self.assertEqual(presets['UnknownPreset']['description'], '')

    def test_english_labels(self):
        presets = self._list('en')
        self.assertEqual(presets['Apocalypse']['label'], 'Apocalypse')
        self.assertEqual(presets['SixMonthsLater']['label'], 'Six Months Later')
        self.assertEqual(presets['SandboxVars']['label'], 'Custom Sandbox')


class ServerPresetApplicationTests(TestCase):
    """`apply_server_preset()` mirrors entry.sh's Sandbox preset copy (in Python)."""

    def setUp(self):
        from . import pz_config
        self.pz_config = pz_config
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.cache = self.base / 'cache'
        self.install = self.base / 'install'
        self.sandbox = self.install / 'media' / 'lua' / 'shared' / 'Sandbox'
        self.sandbox.mkdir(parents=True)
        self.dest = self.cache / 'Server' / 'servertest_SandboxVars.lua'

    def _preset(self, name='Apocalypse', content='return {\n    Version = 6,\n}\n'):
        (self.sandbox / f'{name}.lua').write_bytes(content.encode())

    def _run(self, **overrides):
        data = {'SERVERPRESET': 'Apocalypse', 'SERVERNAME': 'servertest',
                'SERVERPRESETREPLACE': '0'}
        data.update(overrides)
        with mock.patch('server.pz_config.load', return_value=data), \
             mock.patch('server.pz_config._cache_dir', return_value=self.cache), \
             mock.patch('server.pz_config.server_install_dir', return_value=self.install):
            return self.pz_config.apply_server_preset()

    def test_no_preset_is_noop(self):
        self.assertTrue(self._run(SERVERPRESET=''))
        self.assertFalse(self.dest.exists())

    def test_copies_preset_and_rewrites_return_line(self):
        self._preset(content='return {\r\n    Version = 6,\r\n}\r\n')
        self.assertTrue(self._run())
        raw = self.dest.read_bytes()
        self.assertTrue(raw.startswith(b'SandboxVars = {'))
        self.assertNotIn(b'\r', raw)
        self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o644)

    def test_existing_world_is_not_overwritten_by_default(self):
        self._preset()
        self.dest.parent.mkdir(parents=True)
        self.dest.write_text('KEEP')
        self.assertTrue(self._run())
        self.assertEqual(self.dest.read_text(), 'KEEP')

    def test_replace_flag_overwrites_existing_world(self):
        self._preset()
        self.dest.parent.mkdir(parents=True)
        self.dest.write_text('OLD')
        self.assertTrue(self._run(SERVERPRESETREPLACE='1'))
        self.assertTrue(self.dest.read_text().startswith('SandboxVars = {'))

    def test_replace_accepts_true(self):
        self._preset()
        self.dest.parent.mkdir(parents=True)
        self.dest.write_text('OLD')
        self.assertTrue(self._run(SERVERPRESETREPLACE='true'))
        self.assertTrue(self.dest.read_text().startswith('SandboxVars = {'))

    def test_missing_preset_aborts(self):
        self.assertFalse(self._run())

    def test_missing_preset_aborts_even_when_world_exists(self):
        self.dest.parent.mkdir(parents=True)
        self.dest.write_text('KEEP')
        self.assertFalse(self._run())

    def test_invalid_preset_name_is_rejected(self):
        self.assertFalse(self._run(SERVERPRESET='../evil'))

    def test_unknown_install_dir_aborts(self):
        data = {'SERVERPRESET': 'Apocalypse', 'SERVERNAME': 'servertest',
                'SERVERPRESETREPLACE': '0'}
        with mock.patch('server.pz_config.load', return_value=data), \
             mock.patch('server.pz_config._cache_dir', return_value=self.cache), \
             mock.patch('server.pz_config.server_install_dir', return_value=None):
            self.assertFalse(self.pz_config.apply_server_preset())

    def test_list_server_presets_scans_install_and_includes_current(self):
        self._preset('Apocalypse')
        self._preset('Rising')
        with mock.patch('server.pz_config.server_install_dir', return_value=self.install), \
             mock.patch('server.pz_config._saved', return_value={'SERVERPRESET': 'Current'}):
            self.assertEqual(
                self.pz_config.list_server_presets(),
                ['Apocalypse', 'Rising', 'Current'],
            )


class PresetStartIntegrationTests(TestCase):
    def test_start_aborts_when_preset_cannot_be_applied(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            binary = base / 'start-server.sh'
            binary.write_text('')
            run_dir = base / 'run'
            run_dir.mkdir()
            with mock.patch.object(pz_server, '_config_args', return_value=[]), \
                 mock.patch.object(pz_server, '_config_env', return_value={}), \
                 mock.patch.object(pz_server, '_ensure_server_ini'), \
                 mock.patch.object(pz_server, '_apply_pre_start_actions'), \
                 mock.patch('server.pz_config.apply_server_preset', return_value=False), \
                 mock.patch.object(pz_server, '_launch_once') as launch:
                result = pz_server._start_attempts(
                    binary=binary, pidfile=run_dir / 'pz.pid', run_dir=run_dir,
                    max_retries=0, delay=0,
                )
        self.assertIsNone(result)
        launch.assert_not_called()


class ModMapInstallTests(TestCase):
    """`install_mod_maps()` mirrors search_folder.sh + entry.sh Map= merge."""

    def setUp(self):
        from . import pz_config
        self.pz_config = pz_config
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.install = self.base / 'install'
        self.cache = self.base / 'cache'
        self.content = self.install / 'steamapps' / 'workshop' / 'content' / '108600'
        (self.install / 'media' / 'maps').mkdir(parents=True)
        self.content.mkdir(parents=True)
        self.ini = self.cache / 'Server' / 'servertest.ini'
        self.spawn = self.cache / 'Server' / 'servertest_spawnregions.lua'

    def _add_mod_map(self, workshop_id, mod, map_name, spawnpoints=False):
        root = self.content / workshop_id / 'mods' / mod / 'media' / 'maps' / map_name
        root.mkdir(parents=True)
        (root / 'map.info').write_text('x')
        if spawnpoints:
            (root / 'spawnpoints.lua').write_text('return {}')
        return root

    def _run(self):
        with mock.patch('server.pz_config.server_install_dir', return_value=self.install), \
             mock.patch('server.pz_config._cache_dir', return_value=self.cache), \
             mock.patch('server.pz_config._saved', return_value={'SERVERNAME': 'servertest'}):
            return self.pz_config.install_mod_maps()

    def _write_ini(self, text):
        self.ini.parent.mkdir(parents=True, exist_ok=True)
        self.ini.write_text(text)

    def _map_line(self):
        for line in self.ini.read_text().splitlines():
            if line.startswith('Map='):
                return line[len('Map='):]
        return None

    def test_copies_missing_map_and_merges_into_existing_ini(self):
        self._add_mod_map('111', 'AZSpawnMod', 'AZSpawn')
        self._write_ini('Map=Custom;Muldraugh, KY\nOther=1\n')
        result = self._run()

        dest = self.install / 'media' / 'maps' / 'AZSpawn'
        self.assertTrue((dest / 'map.info').is_file())
        self.assertEqual(result['copied'], ['AZSpawn'])
        self.assertEqual(result['maps'], ['AZSpawn'])
        self.assertEqual(self._map_line(), 'Custom;AZSpawn;Muldraugh, KY')
        self.assertIn('Other=1', self.ini.read_text())

    def test_duplicate_maps_are_copied_and_merged_once(self):
        self._add_mod_map('111', 'ModA', 'AZSpawn')
        self._add_mod_map('222', 'ModB', 'AZSpawn')
        self._add_mod_map('222', 'ModB', 'OtherMap')
        self._write_ini('Map=Muldraugh, KY\n')
        result = self._run()

        self.assertEqual(result['copied'], ['AZSpawn', 'OtherMap'])
        self.assertEqual(result['maps'], ['AZSpawn', 'OtherMap'])
        self.assertEqual(self._map_line(), 'AZSpawn;OtherMap;Muldraugh, KY')

    def test_existing_map_directory_is_not_overwritten(self):
        existing = self.install / 'media' / 'maps' / 'AZSpawn'
        existing.mkdir(parents=True)
        (existing / 'keep.txt').write_text('keep')
        self._add_mod_map('111', 'ModA', 'AZSpawn')
        self._write_ini('Map=Muldraugh, KY\n')
        result = self._run()

        self.assertEqual(result['copied'], [])
        self.assertTrue((existing / 'keep.txt').is_file())
        self.assertFalse((existing / 'map.info').exists())

    def test_base_map_stays_last_and_is_not_duplicated(self):
        self._add_mod_map('111', 'ModA', 'A')
        self._add_mod_map('111', 'ModA', 'B')
        self._write_ini('Map=Muldraugh, KY;A;A\n')
        self._run()
        self.assertEqual(self._map_line(), 'A;B;Muldraugh, KY')

    def test_no_detected_maps_leaves_ini_untouched(self):
        self._write_ini('Map=Custom;Muldraugh, KY\n')
        result = self._run()
        self.assertEqual(result['maps'], [])
        self.assertEqual(self._map_line(), 'Custom;Muldraugh, KY')

    def test_unsafe_map_names_are_skipped(self):
        self._add_mod_map('111', 'ModA', 'bad;name')
        self._write_ini('Map=Muldraugh, KY\n')
        result = self._run()
        self.assertEqual(result['maps'], [])
        self.assertFalse((self.install / 'media' / 'maps' / 'bad;name').exists())

    def test_missing_workshop_dir_is_not_an_error(self):
        self.content.rmdir()
        self._write_ini('Map=Custom\n')
        result = self._run()
        self.assertEqual(result['maps'], [])
        self.assertEqual(self._map_line(), 'Custom')

    def test_spawn_regions_added_once_for_maps_with_spawnpoints(self):
        self._add_mod_map('111', 'ModA', 'AZSpawn', spawnpoints=True)
        self._write_ini('Map=Muldraugh, KY\n')
        self.spawn.parent.mkdir(parents=True, exist_ok=True)
        self.spawn.write_text(
            'function SpawnRegions()\n'
            '\treturn {\n'
            '\t\t{ name = "Muldraugh, KY", file = "media/maps/Muldraugh, KY/spawnpoints.lua" },\n'
            '\t}\n'
            'end\n'
        )
        result = self._run()
        self.assertEqual(result['spawn_regions'], ['AZSpawn'])
        text = self.spawn.read_text()
        self.assertIn(
            '{ name = "AZSpawn", file = "media/maps/AZSpawn/spawnpoints.lua" },',
            text,
        )
        self.assertEqual(text.count('"AZSpawn"'), 1)

        # A second run must not duplicate the entry.
        self._run()
        self.assertEqual(self.spawn.read_text().count('"AZSpawn"'), 1)

    def test_spawn_regions_skipped_without_spawnpoints_file(self):
        self._add_mod_map('111', 'ModA', 'NoSpawn')
        self._write_ini('Map=Muldraugh, KY\n')
        self.spawn.parent.mkdir(parents=True, exist_ok=True)
        original = (
            'function SpawnRegions()\n'
            '\treturn {\n'
            '\t}\n'
            'end\n'
        )
        self.spawn.write_text(original)
        result = self._run()
        self.assertEqual(result['spawn_regions'], [])
        self.assertEqual(self.spawn.read_text(), original)

    def test_missing_spawnregions_file_is_not_an_error(self):
        self._add_mod_map('111', 'ModA', 'AZSpawn', spawnpoints=True)
        self._write_ini('Map=Muldraugh, KY\n')
        result = self._run()
        self.assertEqual(result['spawn_regions'], [])


class SelfManagedModsIniTests(TestCase):
    """SELF_MANAGED_MODS must leave Mods/WorkshopItems untouched in the INI."""

    def setUp(self):
        from . import pz_config
        from .models import ServerProfile
        self.pz_config = pz_config
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name) / 'cache'
        self.prof = ServerProfile.objects.create(
            name='servertest', is_selected=True,
            settings={'SELF_MANAGED_MODS': '1'},
        )

    def _seed(self, text):
        path = self.cache / 'Server' / 'servertest.ini'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def _write(self, values):
        with mock.patch('server.pz_config._cache_dir', return_value=self.cache):
            return self.pz_config.write_server_ini(values, servername='servertest')

    def test_self_managed_leaves_existing_mod_lines_untouched(self):
        path = self._seed('Mods=ManualMod\nWorkshopItems=999\nOther=1\n')
        self._write({'SELF_MANAGED_MODS': '1', 'MOD_IDS': 'newmod', 'WORKSHOP_IDS': '123'})
        text = path.read_text()
        self.assertIn('Mods=ManualMod', text)
        self.assertIn('WorkshopItems=999', text)
        self.assertNotIn('newmod', text)
        self.assertIn('Other=1', text)

    def test_self_managed_does_not_clear_empty_mods(self):
        path = self._seed('Mods=ManualMod\nWorkshopItems=999\n')
        self._write({'SELF_MANAGED_MODS': '1', 'MOD_IDS': '', 'WORKSHOP_IDS': ''})
        text = path.read_text()
        self.assertIn('Mods=ManualMod', text)
        self.assertIn('WorkshopItems=999', text)

    def test_flag_read_from_profile_when_not_in_values(self):
        path = self._seed('Mods=ManualMod\nWorkshopItems=999\n')
        self._write({'MOD_IDS': 'newmod', 'WORKSHOP_IDS': '123'})
        text = path.read_text()
        self.assertIn('Mods=ManualMod', text)
        self.assertIn('WorkshopItems=999', text)
        self.assertNotIn('newmod', text)

    def test_disabled_updates_mod_lines(self):
        self.prof.settings = {'SELF_MANAGED_MODS': '0'}
        self.prof.save(update_fields=['settings'])
        path = self._seed('Mods=Old\nWorkshopItems=111\n')
        self._write({'SELF_MANAGED_MODS': '0', 'MOD_IDS': 'newmod', 'WORKSHOP_IDS': '222'})
        text = path.read_text()
        self.assertIn('Mods=\\newmod', text)
        self.assertIn('WorkshopItems=222', text)
        self.assertNotIn('Mods=Old', text)

    def test_disabled_empty_values_remove_lines(self):
        self.prof.settings = {'SELF_MANAGED_MODS': '0'}
        self.prof.save(update_fields=['settings'])
        path = self._seed('Mods=Old\nWorkshopItems=111\nOther=1\n')
        self._write({'SELF_MANAGED_MODS': '0', 'MOD_IDS': '', 'WORKSHOP_IDS': ''})
        text = path.read_text()
        self.assertNotIn('Mods=', text)
        self.assertNotIn('WorkshopItems=', text)
        self.assertIn('Other=1', text)


class ActiveServerNameTests(TestCase):
    def test_servername_from_proc_cmdline(self):
        argv = ['/bin/bash', 'start-server.sh', '-port', '16261', '-servername', 'myworld', '-x']
        with mock.patch.object(pz_users.pz_server, '_current_pid', return_value=123), \
             mock.patch.object(pz_users.pz_server, '_proc_cmdline', return_value=argv):
            self.assertEqual(pz_users.pz_server.active_server_name(), 'myworld')

    def test_servername_equals_form(self):
        argv = ['ProjectZomboid64', '-servername=myworld']
        with mock.patch.object(pz_users.pz_server, '_current_pid', return_value=123), \
             mock.patch.object(pz_users.pz_server, '_proc_cmdline', return_value=argv):
            self.assertEqual(pz_users.pz_server.active_server_name(), 'myworld')

    def test_none_when_not_running(self):
        with mock.patch.object(pz_users.pz_server, '_current_pid', return_value=None):
            self.assertIsNone(pz_users.pz_server.active_server_name())

    def test_last_occurrence_wins(self):
        argv = ['x', '-servername', 'first', '-servername', 'second']
        with mock.patch.object(pz_users.pz_server, '_current_pid', return_value=1), \
             mock.patch.object(pz_users.pz_server, '_proc_cmdline', return_value=argv):
            self.assertEqual(pz_users.pz_server.active_server_name(), 'second')


class BuildRconCommandTests(TestCase):
    def test_adduser_quotes_and_requires_password(self):
        self.assertEqual(pz_users.build_rcon_command('adduser', username='John Doe', password='p w'), 'adduser "John Doe" "p w"')
        with self.assertRaises(ValueError):
            pz_users.build_rcon_command('adduser', username='x', password='')
        with self.assertRaises(ValueError):
            pz_users.build_rcon_command('adduser', username='x')

    def test_setaccesslevel_validates_role(self):
        self.assertEqual(pz_users.build_rcon_command('setaccesslevel', username='x', role='admin', valid_roles=['user', 'admin']), 'setaccesslevel "x" admin')
        with self.assertRaises(ValueError):
            pz_users.build_rcon_command('setaccesslevel', username='x', role='root', valid_roles=['user', 'admin'])
        with self.assertRaises(ValueError):
            pz_users.build_rcon_command('setaccesslevel', username='x', role='')

    def test_admin_and_password_and_remove(self):
        self.assertEqual(pz_users.build_rcon_command('grantadmin', username='x'), 'grantadmin "x"')
        self.assertEqual(pz_users.build_rcon_command('removeadmin', username='x'), 'setaccesslevel "x" user')  # PZ B42 removeadmin is broken
        self.assertEqual(pz_users.build_rcon_command('setpassword', username='x', password='n'), 'setpassword "x" "n"')
        self.assertEqual(pz_users.build_rcon_command('removeuserfromwhitelist', username='x'), 'removeuserfromwhitelist "x"')

    def test_kick_ban_reasons_and_flags(self):
        self.assertEqual(pz_users.build_rcon_command('kickuser', username='x', reason='r'), 'kickuser "x" -r "r"')
        self.assertEqual(pz_users.build_rcon_command('kickuser', username='x'), 'kickuser "x"')
        self.assertEqual(pz_users.build_rcon_command('banuser', username='x', ban_ip=True, reason='r'), 'banuser "x" -ip -r "r"')
        self.assertEqual(pz_users.build_rcon_command('unbanuser', username='x'), 'unbanuser "x"')

    def test_steamid_ip(self):
        sid = '76561198000000000'
        self.assertEqual(pz_users.build_rcon_command('addsteamid', steamid=sid), f'addsteamid {sid}')
        self.assertEqual(pz_users.build_rcon_command('removesteamid', steamid=sid), f'removesteamid {sid}')
        self.assertEqual(pz_users.build_rcon_command('banid', steamid=sid), f'banid {sid}')
        self.assertEqual(pz_users.build_rcon_command('unbanid', steamid=sid), f'unbanid {sid}')
        self.assertEqual(pz_users.build_rcon_command('banip', ip='1.2.3.4'), 'banip 1.2.3.4')
        self.assertEqual(pz_users.build_rcon_command('unbanip', ip='1.2.3.4'), 'unbanip 1.2.3.4')

    def test_invalid_steamid_and_ip_are_rejected(self):
        with self.assertRaises(ValueError):
            pz_users.build_rcon_command('addsteamid', steamid='7656')
        with self.assertRaises(ValueError):
            pz_users.build_rcon_command('banid', steamid='not-a-steamid')
        with self.assertRaises(ValueError):
            pz_users.build_rcon_command('banip', ip='not-an-ip')
        with self.assertRaises(ValueError):
            pz_users.build_rcon_command('unbanip', ip='999.1.1.1')

    def test_unknown_action_rejected(self):
        with self.assertRaises(ValueError):
            pz_users.build_rcon_command('nuke')
        with self.assertRaises(ValueError):
            pz_users.build_rcon_command('DROP TABLE whitelist')

    def test_quote_strips_doublequote_and_nul(self):
        self.assertEqual(pz_users.pz_quote('a"b\x00c'), '"abc"')


class ListBansTests(TestCase):
    def _mk_db(self):
        import sqlite3
        import tempfile
        d = tempfile.mkdtemp(); db = os.path.join(d, 'x.db')
        c = sqlite3.connect(db)
        c.executescript("""
        CREATE TABLE role(id INTEGER PRIMARY KEY,name TEXT,description TEXT,colorR REAL,colorG REAL,colorB REAL,readonly BOOLEAN,position INTEGER);
        CREATE TABLE whitelist(id INTEGER PRIMARY KEY,world TEXT,username TEXT,password TEXT,lastConnection TEXT,role INTEGER,authType INTEGER,googleKey TEXT,steamid TEXT,ownerid TEXT,displayName TEXT);
        CREATE TABLE bannedid(steamid TEXT NOT NULL,reason TEXT);
        CREATE TABLE bannedip(ip TEXT NOT NULL,username TEXT,reason TEXT);
        CREATE TABLE allowedsteamid(steamid TEXT NOT NULL);
        CREATE TABLE capabilities(name TEXT NOT NULL, role INTEGER);
        CREATE TABLE defaultRoles(name TEXT NOT NULL, role INTEGER);
        INSERT INTO role VALUES(1,'banned','',0.5,0.5,0.5,1,1000),(2,'user','',0.9,0.9,0.9,1,2000);
        INSERT INTO whitelist(id,world,username,role,steamid) VALUES(1,'w','alice',1,'76561198000000001'),(2,'w','carol',2,'76561198000000002');
        INSERT INTO bannedid VALUES('76561198000000000','cheating');
        INSERT INTO bannedip VALUES('1.2.3.4','eve','spam');
        INSERT INTO allowedsteamid VALUES('76561198000000002'),('76561198000000003');
        INSERT INTO capabilities VALUES('LoginOnServer',2),('SeeWorldMap',2);
        INSERT INTO defaultRoles VALUES('defaultForBanned',1),('defaultForNewUser',2);
        """)
        c.commit(); c.close(); return db

    def test_list_bans_three_sources(self):
        from pathlib import Path
        db = self._mk_db()
        with mock.patch('server.pz_users.pz_db_path', return_value=Path(db)):
            b = pz_users.list_bans()
        # PZ `banuser` sets role=banned (NOT bannedid); bannedid + bannedip separate
        self.assertEqual(b['banned_usernames'], ['alice'])
        self.assertEqual(b['banned_users'], 1)
        self.assertEqual(b['bannedid'], [{'steamid': '76561198000000000', 'reason': 'cheating'}])
        self.assertEqual(b['bannedip'], [{'ip': '1.2.3.4', 'username': 'eve', 'reason': 'spam'}])

    def test_list_allowed_steamids(self):
        from pathlib import Path
        db = self._mk_db()
        with mock.patch('server.pz_users.pz_db_path', return_value=Path(db)):
            allowed = pz_users.list_allowed_steamids()
        self.assertEqual(
            allowed,
            [
                {'steamid': '76561198000000002', 'username': 'carol'},
                {'steamid': '76561198000000003', 'username': ''},
            ],
        )

    def test_role_matrix_includes_colors_capabilities_and_defaults(self):
        from pathlib import Path
        db = self._mk_db()
        with mock.patch('server.pz_users.pz_db_path', return_value=Path(db)):
            matrix = pz_users.role_matrix()
        self.assertEqual([r['name'] for r in matrix['roles']], ['banned', 'user'])
        self.assertEqual(matrix['roles'][0]['color'], '#808080')
        self.assertEqual(
            matrix['capabilities'],
            [
                {'name': 'LoginOnServer', 'roles': [2]},
                {'name': 'SeeWorldMap', 'roles': [2]},
            ],
        )
        self.assertEqual(matrix['roles'][1]['capability_count'], 2)
        self.assertEqual(
            matrix['defaults'],
            [
                {'name': 'defaultForBanned', 'role': 1, 'role_name': 'banned', 'color': '#808080'},
                {'name': 'defaultForNewUser', 'role': 2, 'role_name': 'user', 'color': '#e6e6e6'},
            ],
        )

    def test_action_returns_bans(self):
        self.client.force_login(get_user_model().objects.create_user(username='pzuB', password='x'))
        # grant permission
        from django.contrib.auth.models import Permission
        u = get_user_model().objects.get(username='pzuB'); u.user_permissions.add(Permission.objects.get(codename='manage_pz_users'))
        lock = {'locked': False, 'reason': '', 'selected': 'servertest', 'active': 'servertest', 'running': True, 'db': 'x', 'db_available': True}
        cfg = rcon_config.RconConfig(host='127.0.0.1', port=27015, password='pw', timeout=1.0)
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.pz_users.rcon_status', return_value={
                 'configured': True, 'ready': True, 'transport': 'rcon', 'reason': '',
             }), \
             mock.patch('server.pz_users.list_roles', return_value=[{'name': 'user'}]), \
             mock.patch('server.pz_users.list_users', return_value=[]), \
             mock.patch('server.pz_users.list_bans', return_value={'bannedid': [], 'bannedip': [], 'banned_users': 1, 'banned_usernames': ['x']}), \
             mock.patch('server.rcon_config.resolve_rcon_config', return_value=cfg), \
             mock.patch('server.rcon.rcon_execute', return_value='System banned user x'):
            res = self.client.post(reverse('server:pz-user-action'), {'action': 'banuser', 'username': 'x'})
        self.assertEqual(res.status_code, 200); d = res.json()
        self.assertTrue(d['ok']); self.assertEqual(d['bans']['banned_users'], 1); self.assertEqual(d['bans']['banned_usernames'], ['x'])


class PzUsersViewTests(TestCase):
    def _perm_user(self, name):
        u = get_user_model().objects.create_user(username=name, password='x')
        u.user_permissions.add(Permission.objects.get(codename='manage_pz_users'))
        return u

    def _rcon_ready(self, transport='rcon'):
        return {'configured': transport == 'rcon', 'ready': True,
                'transport': transport, 'reason': ''}

    def test_page_requires_permission(self):
        self.client.force_login(get_user_model().objects.create_user(username='nopzu', password='x'))
        self.assertEqual(self.client.get(reverse('server:pz-users')).status_code, 403)

    def test_page_renders(self):
        self.client.force_login(self._perm_user('pzu'))
        res = self.client.get(reverse('server:pz-users'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'pz-users')
        self.assertContains(res, 'pzu-stats')
        self.assertContains(res, 'pzu-filter')
        self.assertContains(res, 'pzu-count')
        self.assertContains(res, 'pzu-banned-count')
        self.assertContains(res, 'pzu-bans-count')
        self.assertContains(res, 'pzu-allowed-count')
        self.assertContains(res, 'id="pzu-add-steamid"')
        self.assertContains(res, 'id="pzu-ban-steamid"')
        self.assertContains(res, 'id="pzu-ban-ip"')
        self.assertContains(res, 'id="pzu-roles"')
        self.assertContains(res, 'pzu-role-matrix')
        self.assertContains(res, 'pzu-default-roles')
        self.assertContains(res, 'id="pzu-dialog"')
        self.assertContains(res, 'pzu-dialog-fields')
        self.assertContains(res, 'pzu-dialog-confirm')
        self.assertContains(res, 'pz_users.js')

    def test_data_locked_when_profile_changed(self):
        self.client.force_login(self._perm_user('pzu2'))
        lock = {'locked': True, 'reason': 'profile-not-in-use', 'selected': 'new', 'active': 'old', 'running': True, 'db': 'x', 'db_available': True}
        with mock.patch('server.pz_users.profile_lock', return_value=lock):
            d = self.client.get(reverse('server:pz-users-data')).json()
        self.assertTrue(d['lock']['locked']); self.assertEqual(d['users'], []); self.assertEqual(d['lock']['reason'], 'profile-not-in-use')

    def test_data_includes_allowed_steamids(self):
        self.client.force_login(self._perm_user('pzu2b'))
        lock = {'locked': False, 'reason': '', 'selected': 'servertest', 'active': 'servertest', 'running': True, 'db': 'x', 'db_available': True}
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.pz_users.rcon_status', return_value=self._rcon_ready()), \
             mock.patch('server.pz_users.list_users', return_value=[]), \
             mock.patch('server.pz_users.list_roles', return_value=[]), \
             mock.patch('server.pz_users.list_bans', return_value={'entries': []}), \
             mock.patch('server.pz_users.list_allowed_steamids', return_value=[{'steamid': '76561198000000000', 'username': 'alice'}]), \
             mock.patch('server.pz_users.role_matrix', return_value={'roles': [], 'capabilities': [], 'defaults': []}):
            d = self.client.get(reverse('server:pz-users-data')).json()
        self.assertEqual(d['allowed_steamids'], [{'steamid': '76561198000000000', 'username': 'alice'}])

    def test_action_blocked_when_locked(self):
        self.client.force_login(self._perm_user('pzu3'))
        lock = {'locked': True, 'reason': 'profile-not-in-use', 'selected': 'new', 'active': 'old', 'running': True, 'db': 'x', 'db_available': True}
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.rcon.rcon_execute') as ex:
            res = self.client.post(reverse('server:pz-user-action'), {'action': 'grantadmin', 'username': 'x'})
        self.assertEqual(res.status_code, 403); ex.assert_not_called()

    def test_action_requires_permission(self):
        self.client.force_login(get_user_model().objects.create_user(username='nopzu2', password='x'))
        res = self.client.post(reverse('server:pz-user-action'), {'action': 'grantadmin', 'username': 'x'})
        self.assertEqual(res.status_code, 403)

    def test_action_requires_post(self):
        self.client.force_login(self._perm_user('pzu4'))
        self.assertEqual(self.client.get(reverse('server:pz-user-action')).status_code, 405)

    def test_action_applies_via_rcon_when_unlocked(self):
        self.client.force_login(self._perm_user('pzu5'))
        lock = {'locked': False, 'reason': '', 'selected': 'servertest', 'active': 'servertest', 'running': True, 'db': 'x', 'db_available': True}
        cfg = rcon_config.RconConfig(host='127.0.0.1', port=27015, password='pw', timeout=1.0)
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.pz_users.rcon_status', return_value=self._rcon_ready()), \
             mock.patch('server.pz_users.list_roles', return_value=[{'name': 'admin'}, {'name': 'user'}]), \
             mock.patch('server.pz_users.list_users', return_value=[]), \
             mock.patch('server.rcon_config.resolve_rcon_config', return_value=cfg), \
             mock.patch('server.rcon.rcon_execute', return_value='ok') as ex:
            res = self.client.post(reverse('server:pz-user-action'), {'action': 'setaccesslevel', 'username': 'x', 'role': 'admin'})
        self.assertEqual(res.status_code, 200); d = res.json(); self.assertTrue(d['ok'])
        # correct native PZ RCON command built
        args = ex.call_args.args; self.assertEqual(args[3], 'setaccesslevel "x" admin')
        # password not leaked
        self.assertNotIn('pw', str(d)); self.assertNotIn('password', d)

    def test_action_invalid_role_400(self):
        self.client.force_login(self._perm_user('pzu6'))
        lock = {'locked': False, 'reason': '', 'selected': 'servertest', 'active': 'servertest', 'running': True, 'db': 'x', 'db_available': True}
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.pz_users.rcon_status', return_value=self._rcon_ready()), \
             mock.patch('server.pz_users.list_roles', return_value=[{'name': 'admin'}]):
            res = self.client.post(reverse('server:pz-user-action'), {'action': 'setaccesslevel', 'username': 'x', 'role': 'root'})
        self.assertEqual(res.status_code, 400)

    def test_action_blocked_when_console_is_unavailable(self):
        self.client.force_login(self._perm_user('pzu7'))
        lock = {'locked': False, 'reason': '', 'selected': 'servertest', 'active': 'servertest', 'running': True, 'db': 'x', 'db_available': True}
        status = {'configured': False, 'ready': False, 'transport': '',
                  'reason': 'console-unavailable'}
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.pz_users.rcon_status', return_value=status), \
             mock.patch('server.rcon.rcon_execute') as ex:
            res = self.client.post(reverse('server:pz-user-action'), {'action': 'grantadmin', 'username': 'x'})
        self.assertEqual(res.status_code, 403)
        self.assertIn('consola', res.json()['error'])
        ex.assert_not_called()

    def test_action_uses_console_when_rcon_disabled(self):
        self.client.force_login(self._perm_user('pzu9'))
        lock = {'locked': False, 'reason': '', 'selected': 'servertest', 'active': 'servertest', 'running': True, 'db': 'x', 'db_available': True}
        cfg = rcon_config.RconConfig(host='127.0.0.1', port=27015, password='', timeout=1.0)
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.pz_users.rcon_status', return_value=self._rcon_ready('console')), \
             mock.patch('server.pz_users.list_roles', return_value=[]), \
             mock.patch('server.pz_users.list_users', return_value=[]), \
             mock.patch('server.pz_users.list_bans', return_value={'entries': []}), \
             mock.patch('server.rcon_config.resolve_rcon_config', return_value=cfg), \
             mock.patch('server.pz_server.send_console_command', return_value=True) as send, \
             mock.patch('server.pz_users.time.sleep'):
            res = self.client.post(reverse('server:pz-user-action'), {'action': 'grantadmin', 'username': 'x'})
        self.assertEqual(res.status_code, 200); d = res.json()
        self.assertTrue(d['ok']); self.assertEqual(d['transport'], 'console')
        self.assertFalse(d['confirmed']); send.assert_called_once_with('grantadmin "x"')

    def test_setpassword_not_echoed(self):
        self.client.force_login(self._perm_user('pzu8'))
        lock = {'locked': False, 'reason': '', 'selected': 'servertest', 'active': 'servertest', 'running': True, 'db': 'x', 'db_available': True}
        cfg = rcon_config.RconConfig(host='127.0.0.1', port=27015, password='rconpw', timeout=1.0)
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.pz_users.rcon_status', return_value=self._rcon_ready()), \
             mock.patch('server.pz_users.list_users', return_value=[]), \
             mock.patch('server.rcon_config.resolve_rcon_config', return_value=cfg), \
             mock.patch('server.rcon.rcon_execute', return_value=''):
            d = self.client.post(reverse('server:pz-user-action'), {'action': 'setpassword', 'username': 'x', 'password': 'S3CRET'}).json()
        self.assertNotIn('S3CRET', str(d)); self.assertNotIn('command', d)


# ---------------------------------------------------------------------------
# Graceful shutdown (quit on the PZ console, then wait before SIGKILL)
# ---------------------------------------------------------------------------


class PzRunAsUserTests(TestCase):
    """PZ is launched with the configured unprivileged user (default steam)."""

    def _entry(self, uid=1000, gid=1000):
        from types import SimpleNamespace
        return SimpleNamespace(
            pw_uid=uid, pw_gid=gid, pw_name='steam', pw_dir='/home/steam',
        )

    def test_resolve_none_when_not_root(self):
        with mock.patch.object(pz_server.os, 'geteuid', return_value=1000):
            self.assertIsNone(pz_server._resolve_pz_user())

    def test_resolve_none_when_disabled(self):
        with mock.patch.object(pz_server.os, 'geteuid', return_value=0), \
             mock.patch.object(pz_server, '_setting', return_value='root'):
            self.assertIsNone(pz_server._resolve_pz_user())

    def test_resolve_returns_passwd_entry(self):
        entry = self._entry()
        with mock.patch.object(pz_server.os, 'geteuid', return_value=0), \
             mock.patch.object(pz_server, '_setting', return_value='steam'), \
             mock.patch('pwd.getpwnam', return_value=entry):
            self.assertIs(pz_server._resolve_pz_user(), entry)

    def test_resolve_none_for_unknown_user(self):
        with mock.patch.object(pz_server.os, 'geteuid', return_value=0), \
             mock.patch.object(pz_server, '_setting', return_value='ghost'), \
             mock.patch('pwd.getpwnam', side_effect=KeyError):
            self.assertIsNone(pz_server._resolve_pz_user())

    def test_launch_passes_user_and_group(self):
        entry = self._entry()
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'pz.log'
            with mock.patch.object(pz_server.subprocess, 'Popen') as popen, \
                 mock.patch.object(pz_server, '_open_console_fifo', return_value=None):
                pz_server._launch_once(
                    Path('/bin/true'), [], Path(tmp), {}, log, run_as=entry,
                )
        kwargs = popen.call_args.kwargs
        self.assertEqual(kwargs['user'], 1000)
        self.assertEqual(kwargs['group'], 1000)
        self.assertEqual(kwargs['extra_groups'], [])

    def test_launch_without_run_as_keeps_current_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'pz.log'
            with mock.patch.object(pz_server.subprocess, 'Popen') as popen, \
                 mock.patch.object(pz_server, '_open_console_fifo', return_value=None):
                pz_server._launch_once(Path('/bin/true'), [], Path(tmp), {}, log)
        kwargs = popen.call_args.kwargs
        self.assertNotIn('user', kwargs)
        self.assertNotIn('group', kwargs)

    def test_prepare_permissions_chowns_cache_and_workshop(self):
        entry = self._entry()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / 'Zomboid'
            cache.mkdir()
            (cache / 'Server').mkdir()
            install = base / 'install'
            workshop = install / 'steamapps' / 'workshop'
            workshop.mkdir(parents=True)
            with mock.patch.object(pz_server.os, 'geteuid', return_value=0), \
                 mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 mock.patch('server.pz_config.server_install_dir', return_value=install), \
                 mock.patch.object(pz_server.os, 'lchown') as lchown, \
                 mock.patch.object(pz_server.os, 'chmod') as chmod:
                pz_server._prepare_runtime_permissions(entry)
        chowned = {call.args[0] for call in lchown.call_args_list}
        self.assertIn(str(cache), chowned)
        self.assertIn(str(cache / 'Server'), chowned)
        self.assertIn(str(workshop), chowned)
        chmod.assert_any_call(cache, 0o755)

    def test_prepare_permissions_skips_when_not_root(self):
        entry = self._entry()
        with mock.patch.object(pz_server.os, 'geteuid', return_value=1000), \
             mock.patch.object(pz_server, '_chown_tree') as chown_tree:
            pz_server._prepare_runtime_permissions(entry)
        chown_tree.assert_not_called()

    def test_start_attempts_passes_run_as_to_launcher(self):
        entry = self._entry()
        child = mock.Mock(pid=4242)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            binary = base / 'start-server.sh'
            binary.write_text('')
            run_dir = base / 'run'
            run_dir.mkdir()
            with mock.patch.object(pz_server, 'process', None), \
                 mock.patch.object(pz_server, '_cancel_start', mock.Mock(is_set=lambda: False)), \
                 mock.patch.object(pz_server, '_config_args', return_value=[]), \
                 mock.patch.object(pz_server, '_config_env', return_value={}), \
                 mock.patch.object(pz_server, '_ensure_server_ini'), \
                 mock.patch.object(pz_server, '_apply_pre_start_actions'), \
                 mock.patch('server.pz_config.apply_server_preset', return_value=True), \
                 mock.patch('server.pz_config.install_mod_maps', return_value={}), \
                 mock.patch.object(pz_server, '_resolve_pz_user', return_value=entry), \
                 mock.patch.object(pz_server, '_prepare_runtime_permissions') as prep, \
                 mock.patch.object(pz_server, '_process_survives', return_value=True), \
                 mock.patch.object(pz_server, '_write_pidfile'), \
                 mock.patch('server.pz_config.disarm_server_preset'), \
                 mock.patch.object(pz_server, '_launch_once', return_value=child) as launch:
                result = pz_server._start_attempts(
                    binary=binary, pidfile=run_dir / 'pz.pid', run_dir=run_dir,
                    max_retries=0, delay=0,
                )
                log_text = (run_dir / pz_server.LOGFILE_NAME).read_text(encoding='utf-8')
        self.assertIs(result, child)
        prep.assert_called_once_with(entry)
        self.assertIs(launch.call_args.kwargs['run_as'], entry)
        self.assertIn('[manager] Launching:', log_text)


class PzCommandLineTests(TestCase):
    """JVM/game argument separation and safe command display."""

    def _data(self, **overrides):
        data = {
            'MIN_MEMORY': '1g', 'MAX_MEMORY': '2g', 'SOFTRESET': '1',
            'PORT': '16261', 'SERVERNAME': 'servertest',
            'ADMINUSERNAME': 'admin', 'ADMINPASSWORD': 'secret',
            'MODFOLDERS': 'workshop,steam,mods',
            'STEAMPORT1': '8766', 'STEAMPORT2': '8767', 'IP': '0.0.0.0',
            'STEAMVAC': '1', 'NOSTEAM': '1', 'COOP': '1', 'DEBUG': '1',
        }
        data.update(overrides)
        return data

    def _args(self, extra=None, data=None):
        from . import pz_config
        data = data or self._data()
        with mock.patch.object(pz_config, 'load', return_value=data), \
             mock.patch.object(pz_config, 'app_setting', return_value='/tmp/Zomboid'):
            return pz_config.cli_args(extra=extra)

    def test_separator_splits_jvm_and_game_args(self):
        args = self._args(extra=['-custom'])
        self.assertEqual(args.count('--'), 1)
        split = args.index('--')
        jvm, game = args[:split], args[split + 1:]
        self.assertIn('-Xms1g', jvm)
        self.assertIn('-Xmx2g', jvm)
        self.assertIn('-Dsoftreset', jvm)
        self.assertIn('-custom', game)
        self.assertIn('-port', game)
        self.assertNotIn('-port', jvm)
        self.assertNotIn('-Xms1g', game)
        self.assertNotIn('-Dsoftreset', game)

    def test_memory_and_softreset_appear_once(self):
        args = self._args()
        self.assertEqual(args.count('-Xms1g'), 1)
        self.assertEqual(args.count('-Xmx2g'), 1)
        self.assertEqual(args.count('-Dsoftreset'), 1)

    def test_softreset_disabled_emits_no_jvm_flag(self):
        args = self._args(data=self._data(SOFTRESET='0'))
        self.assertNotIn('-Dsoftreset', args)

    def test_format_command_redacts_admin_password(self):
        cmd = [
            '/pz/start-server.sh', '-adminusername', 'admin',
            '-adminpassword', 'secret', '--', '-port', '16261',
        ]
        text = pz_server.format_command(cmd)
        self.assertNotIn('secret', text)
        self.assertIn('-adminpassword', text)
        self.assertIn('***', text)
        self.assertIn('secret', pz_server.format_command(cmd, redact=False))

    def test_launch_command_shows_binary_and_hides_password(self):
        with mock.patch.object(pz_server, 'find_binary', return_value=Path('/pz/start-server.sh')), \
             mock.patch.object(pz_server, '_setting', return_value=''), \
             mock.patch.object(
                 pz_server, '_config_args',
                 return_value=['-Xmx1g', '--', '-adminpassword', 'secret'],
             ):
            text = pz_server.launch_command()
        self.assertIn('/pz/start-server.sh', text)
        self.assertIn('--', text)
        self.assertNotIn('secret', text)


class PzLocaleOptionsTests(TestCase):
    """LANG options are PZ languages whose locale exists in the image."""

    def test_intersection_of_pz_languages_and_generated_locales(self):
        from . import pz_config
        with mock.patch.object(pz_config, 'list_locales',
                               return_value=['en_US.UTF-8', 'es_ES.UTF-8']), \
             mock.patch.object(pz_config, 'list_pz_languages',
                               return_value=['EN', 'ES', 'DE']):
            options = pz_config.list_locale_options()
        self.assertEqual([o['code'] for o in options], ['EN', 'ES'])
        self.assertEqual([o['value'] for o in options],
                         ['en_US.UTF-8', 'es_ES.UTF-8'])
        self.assertEqual([o['label'] for o in options], ['English', 'Español'])

    def test_generated_locale_not_shipped_by_pz_is_omitted(self):
        from . import pz_config
        with mock.patch.object(pz_config, 'list_locales',
                               return_value=['en_US.UTF-8', 'fr_FR.UTF-8']), \
             mock.patch.object(pz_config, 'list_pz_languages', return_value=['EN']):
            options = pz_config.list_locale_options()
        self.assertEqual([o['value'] for o in options], ['en_US.UTF-8'])

    def test_falls_back_to_english_when_language_scan_is_empty(self):
        from . import pz_config
        with mock.patch.object(pz_config, 'list_locales', return_value=['en_US.UTF-8']), \
             mock.patch.object(pz_config, 'list_pz_languages', return_value=[]):
            options = pz_config.list_locale_options()
        self.assertEqual([o['value'] for o in options], ['en_US.UTF-8'])

    def test_list_pz_languages_scans_translate_dirs(self):
        from . import pz_config
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / 'media' / 'lua' / 'shared' / 'Translate'
            (base / 'EN').mkdir(parents=True)
            (base / 'ES').mkdir()
            with mock.patch('server.pz_config.server_install_dir', return_value=Path(tmp)):
                self.assertEqual(pz_config.list_pz_languages(), ['EN', 'ES'])


class PzServerGracefulStopTests(TestCase):
    def test_default_stop_timeout_is_60_seconds(self):
        self.assertEqual(pz_server.DEFAULT_STOP_TIMEOUT, 60.0)

    def test_console_fifo_is_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / pz_server.CONSOLE_FIFO_NAME
            fd = pz_server._open_console_fifo(path)
            self.assertIsNotNone(fd)
            try:
                self.assertTrue(stat.S_ISFIFO(os.stat(path).st_mode))
            finally:
                os.close(fd)

    def test_send_console_command_writes_to_fifo(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / pz_server.CONSOLE_FIFO_NAME
            os.mkfifo(path)
            # O_RDWR gives us a reader that never blocks and keeps the FIFO open.
            rfd = os.open(path, os.O_RDWR)
            try:
                with mock.patch.object(pz_server, '_run_dir', return_value=Path(tmp)):
                    self.assertTrue(pz_server.send_console_command('quit'))
                self.assertEqual(os.read(rfd, 16), b'quit\n')
            finally:
                os.close(rfd)

    def test_send_console_command_rejects_newlines(self):
        self.assertFalse(pz_server.send_console_command('quit\nshutdown'))

    def test_stop_sends_quit_and_waits_for_exit(self):
        with mock.patch.object(pz_server, 'process', None), \
             mock.patch.object(pz_server, '_current_pid', return_value=123), \
             mock.patch.object(pz_server, 'send_console_command', return_value=True) as send, \
             mock.patch.object(pz_server, '_pid_alive', side_effect=[True, True, False, False]), \
             mock.patch.object(pz_server.time, 'sleep'), \
             mock.patch.object(pz_server, '_clear_pidfile'), \
             mock.patch.object(pz_server, '_signal_process') as signal_process:
            self.assertTrue(pz_server.stop_server(timeout=60))

        send.assert_called_once_with('quit')
        signal_process.assert_not_called()
        self.assertFalse(pz_server.is_stopping())

    def test_stop_sigkills_after_timeout(self):
        with mock.patch.object(pz_server, 'process', None), \
             mock.patch.object(pz_server, '_current_pid', return_value=123), \
             mock.patch.object(pz_server, 'send_console_command', return_value=True), \
             mock.patch.object(pz_server, '_pid_alive', side_effect=[True, False]), \
             mock.patch.object(pz_server.time, 'sleep'), \
             mock.patch.object(pz_server, '_clear_pidfile'), \
             mock.patch.object(pz_server, '_signal_process') as signal_process:
            self.assertTrue(pz_server.stop_server(timeout=0))

        signal_process.assert_called_once_with(123, getattr(signal, 'SIGKILL', signal.SIGTERM))

    def test_stop_uses_rcon_when_console_unavailable(self):
        with mock.patch.object(pz_server, 'process', None), \
             mock.patch.object(pz_server, '_current_pid', return_value=123), \
             mock.patch.object(pz_server, 'send_console_command', return_value=False), \
             mock.patch.object(pz_server, '_send_quit_via_rcon', return_value=True) as rcon_quit, \
             mock.patch.object(pz_server, '_pid_alive', side_effect=[True, False, False]), \
             mock.patch.object(pz_server.time, 'sleep'), \
             mock.patch.object(pz_server, '_clear_pidfile'), \
             mock.patch.object(pz_server, '_signal_process') as signal_process:
            self.assertTrue(pz_server.stop_server(timeout=60))

        rcon_quit.assert_called_once()
        signal_process.assert_not_called()

    def test_stop_falls_back_to_sigterm_without_console_or_rcon(self):
        with mock.patch.object(pz_server, 'process', None), \
             mock.patch.object(pz_server, '_current_pid', return_value=123), \
             mock.patch.object(pz_server, 'send_console_command', return_value=False), \
             mock.patch.object(pz_server, '_send_quit_via_rcon', return_value=False), \
             mock.patch.object(pz_server, '_pid_alive', side_effect=[True, False, False]), \
             mock.patch.object(pz_server.time, 'sleep'), \
             mock.patch.object(pz_server, '_clear_pidfile'), \
             mock.patch.object(pz_server, '_signal_process') as signal_process:
            self.assertTrue(pz_server.stop_server(timeout=60))

        signal_process.assert_called_once_with(123, signal.SIGTERM)

    def test_stop_does_nothing_when_not_running(self):
        with mock.patch.object(pz_server, 'process', None), \
             mock.patch.object(pz_server, '_current_pid', return_value=None), \
             mock.patch.object(pz_server, 'send_console_command') as send, \
             mock.patch.object(pz_server, '_clear_pidfile'):
            self.assertFalse(pz_server.stop_server())

        send.assert_not_called()


class PzStopViewTests(TestCase):
    def _user(self, name='stopper'):
        u = get_user_model().objects.create_user(username=name, password='x')
        u.user_permissions.add(Permission.objects.get(codename='change_server_status'))
        return u

    def test_stop_is_background_and_reports_saving(self):
        self.client.force_login(self._user())
        with mock.patch('server.pz_server.is_running', return_value=True), \
             mock.patch('server.pz_server.is_stopping', return_value=False), \
             mock.patch('server.pz_server.stop_server_async') as stop:
            res = self.client.post(reverse('server:pz-stop'), follow=True)
        self.assertEqual(res.status_code, 200)
        stop.assert_called_once()

    def test_stop_when_not_running_does_not_spawn_thread(self):
        self.client.force_login(self._user('stopper2'))
        with mock.patch('server.pz_server.is_running', return_value=False), \
             mock.patch('server.pz_server.is_starting', return_value=False), \
             mock.patch('server.pz_server.is_stopping', return_value=False), \
             mock.patch('server.pz_server.stop_server_async') as stop:
            self.client.post(reverse('server:pz-stop'))
        stop.assert_not_called()

    def test_restart_is_background(self):
        self.client.force_login(self._user('restarter'))
        with mock.patch('server.pz_server.is_stopping', return_value=False), \
             mock.patch('server.pz_server.restart_server_async') as restart:
            res = self.client.post(reverse('server:pz-restart'), follow=True)
        self.assertEqual(res.status_code, 200)
        restart.assert_called_once()

    def test_ajax_start_returns_json_without_redirect(self):
        self.client.force_login(self._user('ajaxstart'))
        with mock.patch('server.pz_server.is_running', return_value=False), \
             mock.patch('server.pz_server.is_starting', return_value=False), \
             mock.patch('server.pz_server.start_server_async') as start:
            res = self.client.post(
                reverse('server:pz-start'),
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Content-Type'], 'application/json')
        self.assertTrue(res.json()['ok'])
        self.assertTrue(res.json()['message'])
        self.assertEqual(res.json()['level'], 'success')
        start.assert_called_once()

    def test_ajax_stop_returns_json_without_redirect(self):
        self.client.force_login(self._user('ajaxstop'))
        with mock.patch('server.pz_server.is_running', return_value=True), \
             mock.patch('server.pz_server.is_starting', return_value=False), \
             mock.patch('server.pz_server.is_stopping', return_value=False), \
             mock.patch('server.pz_server.stop_server_async') as stop:
            res = self.client.post(
                reverse('server:pz-stop'),
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['ok'])
        self.assertEqual(res.json()['level'], 'success')
        stop.assert_called_once()

    def test_ajax_restart_returns_json_without_redirect(self):
        self.client.force_login(self._user('ajaxrestart'))
        with mock.patch('server.pz_server.is_stopping', return_value=False), \
             mock.patch('server.pz_server.restart_server_async') as restart:
            res = self.client.post(
                reverse('server:pz-restart'),
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['ok'])
        self.assertEqual(res.json()['level'], 'success')
        restart.assert_called_once()


class PzUserTransportTests(TestCase):
    def setUp(self):
        pz_users._RCON_STATUS_CACHE.clear()

    def _cfg(self, password=''):
        return rcon_config.RconConfig(host='127.0.0.1', port=27015, password=password, timeout=1.0)

    def test_rcon_preferred_when_enabled(self):
        with mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg('pw')), \
             mock.patch('server.rcon.rcon_execute', return_value='ok') as execute:
            result = pz_users.execute_command('players', servername='s')

        self.assertEqual(result['transport'], 'rcon')
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['output'], 'ok')
        execute.assert_called_once()

    def test_console_fallback_when_rcon_disabled(self):
        with mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg('')), \
             mock.patch('server.pz_server.send_console_command', return_value=True) as send, \
             mock.patch('server.pz_users.time.sleep') as sleep:
            result = pz_users.execute_command('grantadmin "x"', servername='s')

        self.assertEqual(result['transport'], 'console')
        self.assertFalse(result['confirmed'])
        self.assertEqual(result['output'], '')
        send.assert_called_once_with('grantadmin "x"')
        sleep.assert_called_once()

    def test_unavailable_when_no_rcon_or_console(self):
        with mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg('')), \
             mock.patch('server.pz_server.send_console_command', return_value=False):
            with self.assertRaises(pz_users.PzUserCommandError) as ctx:
                pz_users.execute_command('players')

        self.assertEqual(ctx.exception.kind, 'unavailable')

    def test_rcon_auth_error_is_tagged(self):
        with mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg('pw')), \
             mock.patch('server.rcon.rcon_execute', side_effect=rcon.RconAuthError('bad password')):
            with self.assertRaises(pz_users.PzUserCommandError) as ctx:
                pz_users.execute_command('players')

        self.assertEqual(ctx.exception.kind, 'auth')

    def test_available_transport_uses_cached_status(self):
        with mock.patch('server.pz_users.rcon_status',
                        return_value={'ready': True, 'transport': 'rcon', 'reason': ''}):
            self.assertEqual(pz_users.available_transport(), 'rcon')
        with mock.patch('server.pz_users.rcon_status',
                        return_value={'ready': True, 'transport': 'console', 'reason': ''}):
            self.assertEqual(pz_users.available_transport(), 'console')
        with mock.patch('server.pz_users.rcon_status',
                        return_value={'ready': False, 'transport': 'waiting', 'reason': 'rcon-not-ready'}):
            self.assertEqual(pz_users.available_transport(), 'waiting')

    def _running(self):
        return (
            mock.patch('server.pz_users.pz_server.is_running', return_value=True),
            mock.patch('server.pz_users.pz_server.is_starting', return_value=False),
            mock.patch('server.pz_users.pz_server.is_stopping', return_value=False),
        )

    def test_rcon_status_ready_after_successful_probe(self):
        p1, p2, p3 = self._running()
        with mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg('pw')), \
             p1, p2, p3, mock.patch('server.rcon.RconClient') as client:
            status = pz_users.rcon_status()
        self.assertTrue(status['ready'])
        self.assertEqual(status['transport'], 'rcon')
        client.return_value.__enter__.return_value.authenticate.assert_called_once()

    def test_rcon_status_waits_until_reachable(self):
        p1, p2, p3 = self._running()
        with mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg('pw')), \
             p1, p2, p3, mock.patch('server.rcon.RconClient', side_effect=rcon.RconError('refused')):
            status = pz_users.rcon_status()
        self.assertFalse(status['ready'])
        self.assertEqual(status['reason'], 'rcon-not-ready')
        self.assertEqual(status['transport'], 'waiting')

    def test_rcon_status_reports_auth_failure(self):
        p1, p2, p3 = self._running()
        with mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg('bad')), \
             p1, p2, p3, mock.patch('server.rcon.RconClient', side_effect=rcon.RconAuthError('bad')):
            status = pz_users.rcon_status()
        self.assertFalse(status['ready'])
        self.assertEqual(status['reason'], 'rcon-auth')
        self.assertEqual(status['transport'], '')

    def test_rcon_status_console_fallback_when_disabled(self):
        p1, p2, p3 = self._running()
        with mock.patch('server.rcon_config.resolve_rcon_config', return_value=self._cfg('')), \
             p1, p2, p3, mock.patch('server.pz_server.console_available', return_value=True):
            status = pz_users.rcon_status()
        self.assertTrue(status['ready'])
        self.assertEqual(status['transport'], 'console')

    def test_user_management_lock_waits_for_rcon(self):
        lock = {'locked': False, 'reason': '', 'selected': 'servertest',
                'active': 'servertest', 'running': True, 'db': 'x', 'db_available': True}
        status = {'configured': True, 'ready': False,
                  'transport': 'waiting', 'reason': 'rcon-not-ready'}
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.pz_users.rcon_status', return_value=status):
            result = pz_users.user_management_lock()
        self.assertTrue(result['locked'])
        self.assertEqual(result['reason'], 'rcon-not-ready')
        self.assertEqual(result['rcon'], status)

    def test_user_management_lock_waits_while_starting(self):
        lock = {'locked': True, 'reason': 'pz-not-running', 'selected': 'servertest',
                'active': None, 'running': False, 'starting': True, 'stopping': False,
                'db': 'x', 'db_available': True}
        status = {'configured': True, 'ready': False,
                  'transport': '', 'reason': 'rcon-not-ready'}
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.pz_users.rcon_status', return_value=status):
            result = pz_users.user_management_lock()
        self.assertTrue(result['locked'])
        self.assertEqual(result['reason'], 'rcon-not-ready')


# ---------------------------------------------------------------------------
# Steam Workshop search / Mod ID detection
# ---------------------------------------------------------------------------

from . import workshop  # noqa: E402


class WorkshopModuleTests(TestCase):
    def test_parse_workshop_id(self):
        self.assertEqual(workshop.parse_workshop_id('2200148440'), '2200148440')
        self.assertEqual(
            workshop.parse_workshop_id(
                'https://steamcommunity.com/sharedfiles/filedetails/?id=2200148440'
            ),
            '2200148440',
        )
        self.assertIsNone(workshop.parse_workshop_id('brita'))

    def test_extract_mod_ids_from_description(self):
        text = 'Mod ID: Brita\nMod IDs: Other, Third\nNo mod id here'
        self.assertEqual(
            workshop.extract_mod_ids_from_description(text),
            ['Brita', 'Other'],
        )
        self.assertEqual(workshop.extract_mod_ids_from_description('nothing'), [])

    def test_extract_mod_ids_from_html_table(self):
        text = (
            '<div class="bb_table_td">\tMod ID:\t</div>'
            '<div class="bb_table_td">\tISA_41\t</div>'
        )
        self.assertEqual(
            workshop.extract_mod_ids_from_description(text), ['ISA_41'],
        )

    def test_extract_mod_ids_from_bbcode_table_with_nbsp(self):
        text = '[tr][td]\tMod\xa0ID:\t[/td][td]\tISA_41\t[/td][/tr]'
        self.assertEqual(
            workshop.extract_mod_ids_from_description(text), ['ISA_41'],
        )

    def test_extract_mod_ids_from_is_sentence(self):
        text = 'Latest mod id is "ISA_41".'
        self.assertEqual(
            workshop.extract_mod_ids_from_description(text), ['ISA_41'],
        )

    def test_parse_mod_infos_reads_all_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'mods' / 'A').mkdir(parents=True)
            (base / 'mods' / 'A' / 'mod.info').write_text('name=Alpha\nid=AlphaMod\n')
            (base / 'mods' / 'B').mkdir(parents=True)
            (base / 'mods' / 'B' / 'mod.info').write_text('name=Beta\nid=BetaMod\n')
            self.assertEqual(
                workshop.parse_mod_infos(base),
                [
                    {'id': 'AlphaMod', 'name': 'Alpha'},
                    {'id': 'BetaMod', 'name': 'Beta'},
                ],
            )

    def test_local_mod_info_uses_workshop_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            info_dir = root / '111' / 'mods' / 'M'
            info_dir.mkdir(parents=True)
            (info_dir / 'mod.info').write_text('id=LocalMod\nname=Local\n')
            with mock.patch.object(workshop, 'workshop_roots', return_value=[root]):
                self.assertEqual(
                    workshop.local_mod_info('111'),
                    [{'id': 'LocalMod', 'name': 'Local'}],
                )

    def _fake_post(self, details, collections=None):
        collections = collections or {'response': {'collectiondetails': []}}

        def fake(url, fields):
            if url == workshop.COLLECTION_URL:
                return collections
            ids = [fields[key] for key in fields if key.startswith('publishedfileids[')]
            return {'response': {'publishedfiledetails': [
                details[item] for item in ids if item in details
            ]}}
        return fake

    def test_search_by_name_parses_html_and_details(self):
        page = (
            'x sharedfiles/filedetails/?id=111111111 y '
            'sharedfiles/filedetails/?id=111111111 z '
            'sharedfiles/filedetails/?id=222222222'
        )
        details = {
            '111111111': {'publishedfileid': '111111111', 'result': 1, 'title': 'Alpha',
                    'description': 'Mod ID: AlphaMod', 'file_size': '1024'},
            '222222222': {'publishedfileid': '222222222', 'result': 1, 'title': 'Beta',
                    'description': 'no id', 'file_size': '2048'},
        }
        with mock.patch.object(workshop, '_http_get', return_value=page), \
             mock.patch.object(workshop, '_http_post',
                               side_effect=self._fake_post(details)), \
             mock.patch.object(workshop, 'local_mod_info', return_value=[]):
            result = workshop.search('alpha')
        self.assertEqual([item['id'] for item in result['results']], ['111111111', '222222222'])
        self.assertEqual(
            result['results'][0]['mod_ids'],
            [{'id': 'AlphaMod', 'name': ''}],
        )
        self.assertEqual(result['results'][0]['mod_ids_source'], 'description')
        self.assertEqual(result['results'][1]['mod_ids_source'], 'none')

    def test_search_expands_collections(self):
        page = 'sharedfiles/filedetails/?id=999999999'
        details = {
            '999999999': {'publishedfileid': '999999999', 'result': 1, 'title': 'Collection'},
            '111111111': {'publishedfileid': '111111111', 'result': 1, 'title': 'Child',
                    'description': 'Mod ID: ChildMod'},
        }
        collections = {'response': {'collectiondetails': [
            {'publishedfileid': '999999999', 'result': 1,
             'children': [{'publishedfileid': '111111111'}]},
        ]}}

        def fake_post(url, fields):
            ids = [fields[key] for key in fields if key.startswith('publishedfileids[')]
            if url == workshop.COLLECTION_URL:
                if '999999999' in ids:
                    return collections
                return {'response': {'collectiondetails': []}}
            return {'response': {'publishedfiledetails': [
                details[item] for item in ids if item in details
            ]}}

        with mock.patch.object(workshop, '_http_get', return_value=page), \
             mock.patch.object(workshop, '_http_post', side_effect=fake_post), \
             mock.patch.object(workshop, 'local_mod_info', return_value=[]):
            result = workshop.search('999999999')
        self.assertEqual([item['id'] for item in result['results']], ['111111111'])

    def test_download_and_inspect_moves_into_pz(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / 'steam' / '111'
            mod_dir = source / 'mods' / 'M'
            mod_dir.mkdir(parents=True)
            (mod_dir / 'mod.info').write_text('id=DownloadedMod\nname=Downloaded\n')
            install = base / 'install' / 'steamapps' / 'workshop' / 'content' / '108600'
            process = mock.Mock(returncode=0, stdout='Success. Downloaded item 111', stderr='')
            with mock.patch.object(workshop, '_steamcmd', return_value=Path('/fake/steamcmd')), \
                 mock.patch.object(workshop.subprocess, 'run', return_value=process), \
                 mock.patch.object(workshop, '_find_downloaded_dir', return_value=source), \
                 mock.patch('server.pz_config.workshop_content_dir', return_value=install):
                result = workshop.download_and_inspect('111')
            self.assertEqual(
                result['mod_ids'],
                [{'id': 'DownloadedMod', 'name': 'Downloaded'}],
            )
            self.assertEqual(result['source'], 'local')
            self.assertTrue((install / '111' / 'mods' / 'M' / 'mod.info').is_file())
            self.assertFalse(source.exists())

    def test_download_failure_raises(self):
        process = mock.Mock(returncode=1, stdout='boom', stderr='')
        with mock.patch.object(workshop, '_steamcmd', return_value=Path('/fake/steamcmd')), \
             mock.patch.object(workshop.subprocess, 'run', return_value=process):
            with self.assertRaises(workshop.WorkshopError):
                workshop.download_and_inspect('111')


class WorkshopViewTests(TestCase):
    def _perm_user(self, name):
        user = get_user_model().objects.create_user(username=name, password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        return user

    def test_page_renders(self):
        from .models import ServerProfile
        ServerProfile.objects.create(name='servertest', is_selected=True)
        self.client.force_login(self._perm_user('ws1'))
        with mock.patch('server.pz_config.read_server_ini', return_value={}):
            response = self.client.get(reverse('server:workshop'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'workshop.js')
        self.assertNotContains(response, '\\u003B')
        self.assertContains(
            response,
            'data-i18n-desc-source="Detectado en la descripción; verifica antes de añadir."',
        )

    def test_search_view(self):
        self.client.force_login(self._perm_user('ws2'))
        with mock.patch(
            'server.workshop.search',
            return_value={'query': 'x', 'results': []},
        ) as search:
            response = self.client.get(reverse('server:workshop-search'), {'q': 'x'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['results'], [])
        search.assert_called_once_with('x')

    def test_search_view_requires_query(self):
        self.client.force_login(self._perm_user('ws3'))
        response = self.client.get(reverse('server:workshop-search'))
        self.assertEqual(response.status_code, 400)

    def test_add_view_appends_and_dedupes(self):
        from .models import ServerProfile
        ServerProfile.objects.create(
            name='servertest', is_selected=True,
            settings={'WORKSHOP_IDS': '111', 'MOD_IDS': 'A'},
        )
        self.client.force_login(self._perm_user('ws4'))
        with mock.patch(
            'server.pz_config.load',
            return_value={'WORKSHOP_IDS': '111', 'MOD_IDS': 'A',
                          'SELF_MANAGED_MODS': '0'},
        ), mock.patch(
            'server.pz_config.profile',
            return_value={'WORKSHOP_IDS': '111', 'MOD_IDS': 'A'},
        ), mock.patch('server.pz_config.write_server_ini') as write:
            response = self.client.post(
                reverse('server:workshop-add'),
                {'id': '111', 'mod_ids': 'A;B'},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['workshop_ids'], ['111'])
        self.assertEqual(response.json()['mod_ids'], ['A', 'B'])
        write.assert_called_once()

    def test_add_view_blocks_self_managed(self):
        self.client.force_login(self._perm_user('ws5'))
        with mock.patch(
            'server.pz_config.load',
            return_value={'SELF_MANAGED_MODS': '1'},
        ), mock.patch(
            'server.pz_config.selected_profile_name',
            return_value='servertest',
        ):
            response = self.client.post(
                reverse('server:workshop-add'), {'id': '111'},
            )
        self.assertEqual(response.status_code, 409)

    def test_download_view(self):
        self.client.force_login(self._perm_user('ws6'))
        with mock.patch(
            'server.workshop.download_and_inspect',
            return_value={'id': '111', 'mod_ids': [], 'source': 'none', 'path': '/x'},
        ) as download:
            response = self.client.post(
                reverse('server:workshop-download'), {'id': '111'},
            )
        self.assertEqual(response.status_code, 200)
        download.assert_called_once_with('111')


class AddModsTests(TestCase):
    def test_add_mods_updates_profile_and_ini(self):
        from . import pz_config
        from .models import ServerProfile
        ServerProfile.objects.create(
            name='servertest', is_selected=True,
            settings={'SELF_MANAGED_MODS': '0'},
        )
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / 'cache'
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 mock.patch('server.pz_config.read_server_ini', return_value={}):
                result = pz_config.add_mods(
                    ['111'], ['A', 'B'], servername='servertest',
                )
            ini = cache / 'Server' / 'servertest.ini'
            self.assertTrue(ini.is_file())
            text = ini.read_text()
            self.assertIn('WorkshopItems=111', text)
            self.assertIn('Mods=\\A;\\B', text)
        self.assertEqual(result['workshop_ids'], ['111'])
        self.assertEqual(result['mod_ids'], ['A', 'B'])
        profile = ServerProfile.objects.get(name='servertest')
        self.assertEqual(profile.settings['WORKSHOP_IDS'], '111')
        self.assertEqual(profile.settings['MOD_IDS'], 'A;B')


class RemoveModsTests(TestCase):
    def test_remove_mods_updates_profile_and_ini(self):
        from . import pz_config
        from .models import ServerProfile
        ServerProfile.objects.create(
            name='servertest', is_selected=True,
            settings={
                'WORKSHOP_IDS': '111;222',
                'MOD_IDS': 'A;B',
                'SELF_MANAGED_MODS': '0',
            },
        )
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / 'cache'
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 mock.patch('server.pz_config.read_server_ini', return_value={}):
                result = pz_config.remove_mods(
                    ['111'], ['A'], servername='servertest',
                )
            ini = cache / 'Server' / 'servertest.ini'
            text = ini.read_text()
            self.assertIn('WorkshopItems=222', text)
            self.assertIn('Mods=\\B', text)
            self.assertNotIn('WorkshopItems=111', text)
        self.assertEqual(result['workshop_ids'], ['222'])
        self.assertEqual(result['mod_ids'], ['B'])
        profile = ServerProfile.objects.get(name='servertest')
        self.assertEqual(profile.settings['WORKSHOP_IDS'], '222')
        self.assertEqual(profile.settings['MOD_IDS'], 'B')


class ModIdFormatTests(TestCase):
    """B42 requires ``\\Mod`` entries in the INI, but stores plain IDs."""

    def test_normalize_and_format(self):
        from . import pz_config
        self.assertEqual(pz_config.normalize_mod_ids('\\A;B;\\A'), ['A', 'B'])
        self.assertEqual(pz_config.format_mod_ids(['A', '\\B']), '\\A;\\B')

    def test_env_uses_b42_prefix(self):
        from . import pz_config
        with mock.patch(
            'server.pz_config.load',
            return_value={'MOD_IDS': 'A;B', 'WORKSHOP_IDS': '1'},
        ):
            env = pz_config.env()
        self.assertEqual(env['MOD_IDS'], '\\A;\\B')
        self.assertEqual(env['WORKSHOP_IDS'], '1')

    def test_write_server_ini_prefixes_every_mod_once(self):
        from . import pz_config
        from .models import ServerProfile
        ServerProfile.objects.create(
            name='servertest', is_selected=True,
            settings={'SELF_MANAGED_MODS': '0'},
        )
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / 'cache'
            with mock.patch('server.pz_config._cache_dir', return_value=cache):
                path = pz_config.write_server_ini(
                    {'MOD_IDS': '\\A;B', 'WORKSHOP_IDS': '111'},
                    servername='servertest',
                )
            text = path.read_text()
        self.assertIn('Mods=\\A;\\B', text)
        self.assertIn('WorkshopItems=111', text)

    def test_ini_prefixed_mods_are_read_without_prefix(self):
        from . import pz_config
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / 'cache'
            (cache / 'Server').mkdir(parents=True)
            (cache / 'Server' / 'servertest.ini').write_text(
                'Mods=\\A;\\B\n', encoding='utf-8',
            )
            with mock.patch('server.pz_config._cache_dir', return_value=cache):
                self.assertEqual(pz_config._from_ini('servertest')['MOD_IDS'], 'A;B')

    def test_remove_mods_matches_legacy_prefixed_ids(self):
        from . import pz_config
        from .models import ServerProfile
        ServerProfile.objects.create(
            name='servertest', is_selected=True,
            settings={
                'WORKSHOP_IDS': '111',
                'MOD_IDS': '\\A;\\B',
                'SELF_MANAGED_MODS': '0',
            },
        )
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / 'cache'
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 mock.patch('server.pz_config.read_server_ini', return_value={}):
                result = pz_config.remove_mods(
                    [], ['A'], servername='servertest',
                )
            text = (cache / 'Server' / 'servertest.ini').read_text()
        self.assertEqual(result['mod_ids'], ['B'])
        self.assertIn('Mods=\\B', text)


class WorkshopRemoveViewTests(TestCase):
    def _perm_user(self, name):
        user = get_user_model().objects.create_user(username=name, password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        return user

    def test_remove_view(self):
        self.client.force_login(self._perm_user('ws7'))
        with mock.patch(
            'server.pz_config.load',
            return_value={'WORKSHOP_IDS': '111', 'MOD_IDS': 'A',
                          'SELF_MANAGED_MODS': '0'},
        ), mock.patch(
            'server.pz_config.profile',
            return_value={'WORKSHOP_IDS': '111', 'MOD_IDS': 'A'},
        ), mock.patch('server.pz_config.write_server_ini'):
            response = self.client.post(
                reverse('server:workshop-remove'),
                {'id': '111', 'mod_ids': 'A'},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['workshop_ids'], [])
        self.assertEqual(response.json()['mod_ids'], [])

    def test_remove_view_blocks_self_managed(self):
        self.client.force_login(self._perm_user('ws8'))
        with mock.patch(
            'server.pz_config.load',
            return_value={'SELF_MANAGED_MODS': '1'},
        ), mock.patch(
            'server.pz_config.selected_profile_name',
            return_value='servertest',
        ):
            response = self.client.post(
                reverse('server:workshop-remove'), {'id': '111'},
            )
        self.assertEqual(response.status_code, 409)


class ServerLogsViewTests(TestCase):
    def _user(self, name):
        user = get_user_model().objects.create_user(username=name, password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_server_logs'))
        return user

    def test_logs_page_renders_toolbar(self):
        self.client.force_login(self._user('logs1'))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'pz-server.log'
            path.write_text('line one\nline two\n')
            with mock.patch('server.pz_server.log_file', return_value=path):
                response = self.client.get(reverse('server:pz-logs'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'logs.js')
        self.assertContains(response, 'logs-toolbar')
        self.assertContains(response, 'line one')
        self.assertContains(response, 'line two')
        self.assertContains(response, reverse('server:pz-logs-download'))

    def test_logs_download(self):
        self.client.force_login(self._user('logs2'))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'pz-server.log'
            path.write_text('raw log content\n')
            with mock.patch('server.pz_server.log_file', return_value=path):
                response = self.client.get(reverse('server:pz-logs-download'))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                b''.join(response.streaming_content), b'raw log content\n',
            )
            self.assertIn('attachment', response['Content-Disposition'])
            self.assertIn('pz-server.log', response['Content-Disposition'])

    def test_logs_download_missing_file_is_404(self):
        self.client.force_login(self._user('logs3'))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'missing.log'
            with mock.patch('server.pz_server.log_file', return_value=path):
                response = self.client.get(reverse('server:pz-logs-download'))
        self.assertEqual(response.status_code, 404)

    def test_logs_feed_returns_tail(self):
        self.client.force_login(self._user('logs4'))
        with mock.patch(
            'server.pz_logs.source_file', return_value=Path('/tmp/pz-server.log'),
        ), mock.patch(
            'server.pz_logs.read_tail_with_cursor',
            return_value=(2, ['a', 'b'], '1:2:9'),
        ):
            response = self.client.get(reverse('server:pz-logs-feed'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['lines'], ['a', 'b'])
        self.assertEqual(data['total'], 2)
        self.assertEqual(data['cursor'], '1:2:9')
        self.assertTrue(data['reset'])

    def test_logs_feed_with_cursor_returns_only_new_lines(self):
        self.client.force_login(self._user('logs5'))
        with mock.patch(
            'server.pz_logs.source_file', return_value=Path('/tmp/pz-server.log'),
        ), mock.patch(
            'server.pz_logs.read_since',
            return_value={'lines': ['new line'], 'cursor': '1:2:20'},
        ) as read_since:
            response = self.client.get(
                reverse('server:pz-logs-feed'), {'cursor': '1:2:9'},
            )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['lines'], ['new line'])
        self.assertEqual(data['cursor'], '1:2:20')
        self.assertFalse(data['reset'])
        read_since.assert_called_once_with('console', '1:2:9')


class ApplicationLogsViewTests(TestCase):
    def _user(self, name, permission='view_application_logs'):
        user = get_user_model().objects.create_user(username=name, password='x')
        if permission:
            user.user_permissions.add(Permission.objects.get(codename=permission))
        return user

    def test_page_renders_manager_log_without_source_selector(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'manager.log'
            log.write_text('one application line\n', encoding='utf-8')
            with override_settings(APP_LOG_DIR=Path(tmp)):
                self.client.force_login(self._user('applogs1'))
                response = self.client.get(reverse('server:app-logs'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'one application line')
        self.assertContains(response, reverse('server:app-logs-download'))
        self.assertNotContains(response, 'id="logs-source"')

    def test_page_requires_its_own_permission(self):
        self.client.force_login(self._user('applogs2', permission=''))
        self.assertEqual(
            self.client.get(reverse('server:app-logs')).status_code, 403
        )

    def test_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'manager.log'
            log.write_text('raw application log\n', encoding='utf-8')
            with override_settings(APP_LOG_DIR=Path(tmp)):
                self.client.force_login(self._user('applogs3'))
                response = self.client.get(reverse('server:app-logs-download'))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                b''.join(response.streaming_content),
                b'raw application log\n',
            )
            self.assertIn('manager.log', response['Content-Disposition'])

    def test_feed_tail_and_incremental_cursor(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'manager.log'
            log.write_text('first\nsecond\n', encoding='utf-8')
            with override_settings(APP_LOG_DIR=Path(tmp)):
                self.client.force_login(self._user('applogs4'))
                first = self.client.get(reverse('server:app-logs-feed')).json()
                log.write_text('first\nsecond\nthird\n', encoding='utf-8')
                second = self.client.get(
                    reverse('server:app-logs-feed'),
                    {'cursor': first['cursor']},
                ).json()

        self.assertEqual(first['lines'], ['first', 'second'])
        self.assertTrue(first['reset'])
        self.assertEqual(second['lines'], ['third'])
        self.assertFalse(second['reset'])


class ApplicationLoggingSettingsTests(TestCase):
    def test_rotation_settings_come_from_application_settings(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(
            APP_LOG_DIR=Path(tmp),
        ):
            AppSetting.objects.update_or_create(
                key='APP_LOG_MAX_MB', defaults={'value': '2'}
            )
            AppSetting.objects.update_or_create(
                key='APP_LOG_BACKUP_COUNT', defaults={'value': '3'}
            )
            config = logging_setup.build_config()

        handler = config['handlers']['app_file']
        self.assertEqual(handler['maxBytes'], 2 * 1024 * 1024)
        self.assertEqual(handler['backupCount'], 3)


# ---------------------------------------------------------------------------
# Home dashboard
# ---------------------------------------------------------------------------

from . import dashboard  # noqa: E402


class DashboardHelperTests(TestCase):
    def test_parse_players_output(self):
        self.assertEqual(
            dashboard.parse_players_output(
                'Players connected (2):\n- Alice\n- Bob\n'
            ),
            ['Alice', 'Bob'],
        )
        self.assertEqual(
            dashboard.parse_players_output('Players connected (0):'), [],
        )
        self.assertEqual(
            dashboard.parse_players_output('Players connected (1):\nAlice'),
            ['Alice'],
        )

    def test_format_uptime(self):
        self.assertEqual(dashboard._fmt_uptime(None), '')
        self.assertEqual(dashboard._fmt_uptime(0), '0s')
        self.assertEqual(dashboard._fmt_uptime(65), '1m 5s')
        self.assertEqual(dashboard._fmt_uptime(3665), '1h 1m')
        self.assertEqual(dashboard._fmt_uptime(90000), '1d 1h')

    def test_format_bytes(self):
        self.assertEqual(dashboard._fmt_bytes(0), '0 B')
        self.assertEqual(dashboard._fmt_bytes(1024), '1.0 KB')
        self.assertEqual(dashboard._fmt_bytes(1024 * 1024), '1.0 MB')


class DashboardSnapshotTests(TestCase):
    def setUp(self):
        pz_stats.clear_summary_cache()

    def _cfg(self):
        from . import rcon_config
        return rcon_config.RconConfig(
            host='127.0.0.1', port=27015, password='secret', timeout=1.0,
        )

    def test_snapshot_with_players_and_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'pz.log'
            log.write_text('x' * 1234)
            with mock.patch.object(pz_users, 'selected_server_name', return_value='servertest'), \
                 mock.patch.object(pz_users, 'active_server_name', return_value='servertest'), \
                 mock.patch.object(pz_server, 'is_running', return_value=True), \
                 mock.patch.object(pz_server, 'is_starting', return_value=False), \
                 mock.patch.object(pz_server, 'is_stopping', return_value=False), \
                 mock.patch.object(pz_server, 'process_uptime_seconds', return_value=3665), \
                 mock.patch.object(pz_server, 'get_pz_version', return_value='42.1'), \
                 mock.patch.object(pz_server, 'log_file', return_value=log), \
                 mock.patch.object(pz_users, 'list_users', return_value=[]), \
                 mock.patch.object(
                     pz_users, 'list_bans', return_value={'entries': []},
                 ), \
                 mock.patch('server.pz_config.load', return_value={
                     'WORKSHOP_IDS': '1;2', 'MOD_IDS': 'A;B;C;D',
                 }), \
                 mock.patch('server.pz_config.read_server_ini', return_value={
                     'Map': 'A;B',
                 }), \
                 mock.patch(
                     'server.rcon_config.resolve_rcon_config',
                     return_value=self._cfg(),
                 ), \
                 mock.patch(
                     'server.rcon.rcon_execute',
                     return_value='Players connected (1):\n- Alice',
                 ):
                data = dashboard.snapshot()
        self.assertEqual(data['status'], 'running')
        self.assertEqual(data['uptime'], '1h 1m')
        self.assertEqual(data['players']['count'], 1)
        self.assertEqual(data['players']['names'], ['Alice'])
        self.assertEqual(data['users'], 0)
        self.assertEqual(data['bans'], 0)
        self.assertEqual(data['workshop'], 2)
        self.assertEqual(data['mods'], 4)
        self.assertEqual(data['maps'], 2)
        self.assertEqual(data['log']['size'], 1234)

    def test_snapshot_without_status_permissions(self):
        with mock.patch.object(pz_users, 'selected_server_name', return_value='servertest'), \
             mock.patch.object(pz_users, 'active_server_name', return_value=None), \
             mock.patch.object(pz_server, 'is_running', return_value=True):
            data = dashboard.snapshot(
                include_status=False, include_users=False, include_config=False,
                query_rcon=False,
            )
        self.assertIsNone(data['status'])
        self.assertIsNone(data['version'])
        self.assertIsNone(data['users'])
        self.assertIsNone(data['workshop'])
        self.assertEqual(data['players']['count'], None)


class HomeViewTests(TestCase):
    def _user(self, name, perms=()):
        user = get_user_model().objects.create_user(username=name, password='x')
        for codename in perms:
            user.user_permissions.add(Permission.objects.get(codename=codename))
        return user

    def _fixture(self):
        return {
            'status': 'running', 'running': True, 'starting': False,
            'stopping': False, 'version': '42.1', 'uptime': '1h 1m',
            'uptime_seconds': 3665, 'server_name': 'servertest',
            'selected_name': 'servertest', 'profile_mismatch': False,
            'players': {'count': 1, 'names': ['Alice'], 'error': None},
            'users': 3, 'bans': 1, 'workshop': 2, 'mods': 4, 'maps': 5,
            'log': {'size': 1234, 'size_text': '1.2 KB', 'mtime': 1700000000},
        }

    def test_home_renders_dashboard_cards(self):
        self.client.force_login(self._user(
            'home1',
            ['view_server_status', 'manage_pz_users', 'change_server_config'],
        ))
        with mock.patch('server.dashboard.snapshot', return_value=self._fixture()):
            response = self.client.get(reverse('server:home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="home-dashboard"')
        self.assertContains(response, 'id="home-players-count"')
        self.assertContains(response, 'id="home-users-count"')
        self.assertContains(response, 'id="home-workshop-count"')
        self.assertContains(response, 'id="home-status-badge" role="status" aria-live="polite"')
        self.assertContains(response, 'prefs.js')
        self.assertContains(response, 'dialog_focus.js')
        self.assertContains(response, 'Alice')

    def test_home_hides_cards_without_permissions(self):
        self.client.force_login(self._user('home2'))
        with mock.patch('server.dashboard.snapshot', return_value=self._fixture()) as snap:
            response = self.client.get(reverse('server:home'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="home-players-count"')
        self.assertNotContains(response, 'id="home-users-count"')
        self.assertNotContains(response, 'id="home-workshop-count"')
        snap.assert_called_once_with(
            include_status=False, include_users=False,
            include_config=False, query_rcon=False,
        )

    def test_home_stats_returns_filtered_data(self):
        self.client.force_login(self._user(
            'home3', ['view_server_status', 'manage_pz_users', 'change_server_config'],
        ))
        with mock.patch('server.dashboard.snapshot', return_value=self._fixture()) as snap:
            response = self.client.get(reverse('server:home-stats'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['players']['names'], ['Alice'])
        snap.assert_called_once_with(
            include_status=True, include_users=True,
            include_config=True, query_rcon=True,
        )

    def test_home_stats_uses_user_permissions(self):
        self.client.force_login(self._user('home4', ['view_server_status']))
        with mock.patch('server.dashboard.snapshot', return_value=self._fixture()) as snap:
            response = self.client.get(reverse('server:home-stats'))
        self.assertEqual(response.status_code, 200)
        snap.assert_called_once_with(
            include_status=True, include_users=False,
            include_config=False, query_rcon=True,
        )


class AppSettingsViewTests(TestCase):
    def _user(self, name):
        user = get_user_model().objects.create_user(username=name, password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        return user

    def test_page_renders_settings_layout(self):
        self.client.force_login(self._user('app1'))
        response = self.client.get(reverse('server:app-settings'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'settings-layout')
        self.assertContains(response, 'settings-nav')
        self.assertContains(response, 'settings-savebar')
        self.assertContains(response, 'settings_dirty.js')
        self.assertContains(response, 'id="cfg-startup"')
        self.assertContains(response, 'id="cfg-application"')
        self.assertContains(response, 'id="cfg-backups"')
        self.assertContains(response, 'cfg-section backups')
        self.assertContains(response, 'cfg-section metrics')
        self.assertContains(response, 'id="cfg-logs"')
        self.assertContains(response, 'DB_BACKUP_ENABLED')
        self.assertContains(response, 'PZ_BACKUP_MANUAL_KEEP')
        self.assertContains(response, 'PZ_METRICS_RETENTION_HOURS')
        self.assertContains(response, 'APP_LOG_MAX_MB')

    def test_backup_settings_are_persisted_from_the_page(self):
        self.client.force_login(self._user('app-backups'))
        response = self.client.post(
            reverse('server:app-settings-update'),
            {
                'DB_BACKUP_ENABLED': '1',
                'DB_BACKUP_INTERVAL': '3600',
                'DB_BACKUP_KEEP': '4',
                'PZ_BACKUP_MANUAL_KEEP': '2',
                'PZ_BACKUP_UPLOADED_KEEP': '3',
            },
        )
        self.assertEqual(response.status_code, 302)
        values = dict(
            AppSetting.objects.filter(
                key__in=[
                    'DB_BACKUP_ENABLED',
                    'DB_BACKUP_INTERVAL',
                    'DB_BACKUP_KEEP',
                    'PZ_BACKUP_MANUAL_KEEP',
                    'PZ_BACKUP_UPLOADED_KEEP',
                ]
            ).values_list('key', 'value')
        )
        self.assertEqual(values, {
            'DB_BACKUP_ENABLED': '1',
            'DB_BACKUP_INTERVAL': '3600',
            'DB_BACKUP_KEEP': '4',
            'PZ_BACKUP_MANUAL_KEEP': '2',
            'PZ_BACKUP_UPLOADED_KEEP': '3',
        })


class UsersPageTests(TestCase):
    def _admin(self, name):
        return get_user_model().objects.create_user(
            username=name, password='x', is_superuser=True,
        )

    def test_users_tab_renders_admin_layout(self):
        self.client.force_login(self._admin('admin-users'))
        response = self.client.get(reverse('server:users'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'admin-page')
        self.assertContains(response, 'users-stats')
        self.assertContains(response, 'users-toolbar')
        self.assertContains(response, 'users-filter')
        self.assertContains(response, 'users-select-all')
        self.assertContains(response, 'users-selected-count')
        self.assertContains(response, 'user-avatar')

    def test_groups_tab_renders_admin_layout(self):
        from django.contrib.auth.models import Group
        Group.objects.create(name='testgroup')
        self.client.force_login(self._admin('admin-groups'))
        response = self.client.get(reverse('server:users') + '?tab=groups')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'groups-filter')
        self.assertContains(response, 'groups-select-all')
        self.assertContains(response, 'groups-selected-count')
        self.assertContains(response, 'testgroup')


class DefaultAdminTests(TestCase):
    def test_default_admin_is_created_by_a_migration(self):
        user = get_user_model().objects.get(username='pjadmin')
        self.assertTrue(user.is_active)
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.check_password('pjadmin'))
        self.assertTrue(hasattr(user, 'profile'))


class ProfilePageTests(TestCase):
    def test_profile_page_renders_new_layout(self):
        user = get_user_model().objects.create_user(username='profile1', password='x')
        self.client.force_login(user)
        response = self.client.get(reverse('server:profile'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'profile-summary')
        self.assertContains(response, 'profile-form')
        self.assertContains(response, 'profile-avatar-row')
        self.assertContains(response, 'settings-savebar')
        self.assertContains(response, 'settings_dirty.js')
        self.assertContains(response, 'avatar-file')


# ---------------------------------------------------------------------------
# Phase 1: PZ live stats, moderation, log sources, backups
# ---------------------------------------------------------------------------

from . import backups, pz_logs, pz_stats, pz_stats_sampler  # noqa: E402
from .models import PzMetricSample  # noqa: E402


class PzStatsParsingTests(TestCase):
    def test_parse_stats_output(self):
        text = 'players: 2.0\nzombies-total: 123.0\nbroken line\nkey: nope\nname: 1.5'
        self.assertEqual(
            pz_stats.parse_stats_output(text),
            {'players': 2.0, 'zombies-total': 123.0, 'name': 1.5},
        )

    def test_summary_computes_daily_deaths(self):
        stats = pz_stats.PzStats(groups={
            'game': {'players': 2, 'zombies-total': 10, 'zombies-simulated': 4,
                     'zombies-loaded': 8, 'loaded-cells': 3, 'animals-instances': 7},
            'performance': {'fps': 100, 'memory-used': 512, 'memory-max': 2048,
                            'avg-update-period': 10},
            'connection': {'players-killed-by-fire-today': 1,
                           'players-killed-by-zombie-today': 2,
                           'players-killed-by-player-today': 3,
                           'zombies-killed-today': 9,
                           'zombified-players-today': 4,
                           'burned-corpses-today': 5},
            'network': {'sent-bps': 1000, 'received-bps': 2000,
                        'packet-loss-total': 0.5},
        })
        summary = stats.summary()
        self.assertEqual(summary['players'], 2)
        self.assertEqual(summary['zombies_total'], 10)
        self.assertEqual(summary['player_deaths_today'], 6)
        self.assertEqual(summary['kills_today'], 9)
        self.assertEqual(summary['net_tx_bps'], 1000)
        self.assertEqual(summary['packet_loss'], 0.5)

    def test_parse_options_output(self):
        text = '* PublicName=My Server\n* RCONPort=27015\nnot an option\n'
        self.assertEqual(
            pz_stats.parse_options_output(text),
            [
                {'key': 'PublicName', 'value': 'My Server'},
                {'key': 'RCONPort', 'value': '27015'},
            ],
        )


class PzStatsCacheTests(TestCase):
    def setUp(self):
        pz_stats.clear_summary_cache()

    def test_summary_is_cached_briefly(self):
        stats = pz_stats.PzStats(
            servername='servertest',
            groups={'game': {'players': 2}, 'performance': {}, 'connection': {}, 'network': {}},
        )
        with mock.patch('server.pz_stats.pz_server.active_server_name', return_value='servertest'), \
             mock.patch('server.pz_stats.collect', return_value=stats) as collect:
            first = pz_stats.collect_summary()
            second = pz_stats.collect_summary()
        self.assertTrue(first['ok'])
        self.assertEqual(first['summary']['players'], 2)
        self.assertEqual(second['summary']['players'], 2)
        collect.assert_called_once()

    def test_cache_expires(self):
        stats = pz_stats.PzStats(servername='servertest', groups={'game': {'players': 1}})
        with mock.patch('server.pz_stats.pz_server.active_server_name', return_value='servertest'), \
             mock.patch('server.pz_stats.collect', return_value=stats) as collect, \
             mock.patch('server.pz_stats.time.monotonic', side_effect=[0.0, 7.0]), \
             mock.patch('server.pz_stats.SUMMARY_CACHE_TTL', 5.0):
            pz_stats.collect_summary()
            pz_stats.collect_summary()
        self.assertEqual(collect.call_count, 2)


class PzStatsSamplerTests(TestCase):
    def test_retention_hours_can_be_changed_from_application_settings(self):
        AppSetting.objects.update_or_create(
            key='PZ_STATS_RETENTION_HOURS', defaults={'value': '6'}
        )
        self.assertEqual(pz_stats_sampler.retention_seconds(), 21600.0)

    def test_record_once_stores_summary(self):
        stats = pz_stats.PzStats(
            servername='servertest',
            groups={
                'game': {'players': 2, 'zombies-total': 10},
                'performance': {'fps': 100, 'memory-used': 512, 'memory-max': 2048},
                'connection': {'zombies-killed-today': 3},
                'network': {'sent-bps': 10, 'received-bps': 20},
            },
        )
        with mock.patch('server.pz_stats_sampler.pz_server.is_running', return_value=True), \
             mock.patch('server.pz_stats_sampler.pz_stats.collect', return_value=stats):
            self.assertTrue(pz_stats_sampler.record_once())
        row = PzMetricSample.objects.get()
        self.assertEqual(row.players, 2)
        self.assertEqual(row.zombies_total, 10)
        self.assertEqual(row.kills_today, 3)


    def test_sampler_populates_summary_cache(self):
        pz_stats.clear_summary_cache()
        stats = pz_stats.PzStats(
            servername='servertest', online_players=['alice'],
            groups={'game': {'players': 3}, 'performance': {}, 'connection': {}, 'network': {}},
        )
        with mock.patch('server.pz_stats_sampler.pz_server.is_running', return_value=True), \
             mock.patch('server.pz_stats_sampler.pz_stats.collect', return_value=stats):
            self.assertTrue(pz_stats_sampler.record_once())
        with mock.patch('server.pz_stats.pz_server.active_server_name', return_value='servertest'), \
             mock.patch('server.pz_stats.collect', side_effect=AssertionError('RCON should not be called')):
            payload = pz_stats.collect_summary(include_worldgen=True)
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['summary']['players'], 3)
        self.assertEqual(pz_stats.cached_online_players('servertest'), ['alice'])


class PzStatusViewTests(TestCase):
    def _user(self, name):
        user = get_user_model().objects.create_user(username=name, password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_server_status'))
        return user

    def test_page_and_data(self):
        self.client.force_login(self._user('pzstatus1'))
        page = self.client.get(reverse('server:pz-status'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'id="pz-live-badge" role="status" aria-live="polite"')
        payload = {'ok': True, 'error': None, 'summary': {'players': 1}, 'worldgen': '', 'fetched_at': None}
        with mock.patch('server.pz_stats.collect_summary', return_value=payload):
            response = self.client.get(reverse('server:pz-status-data'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])

    def test_history_returns_series(self):
        self.client.force_login(self._user('pzstatus2'))
        PzMetricSample.objects.create(
            timestamp=timezone.now(), servername='servertest', players=2,
            zombies_total=10, fps=100, memory_used_mb=512,
            net_tx_bps=100, net_rx_bps=200,
        )
        with mock.patch('server.pz_users.selected_server_name', return_value='servertest'), \
             mock.patch('server.pz_server.active_server_name', return_value='servertest'):
            response = self.client.get(reverse('server:pz-status-history'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['samples'], 1)
        self.assertEqual(data['series'][0]['players'], 2)

    def test_options_masks_secrets(self):
        user = get_user_model().objects.create_user(username='pzstatus3', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        self.client.force_login(user)
        options = [
            {'key': 'PublicName', 'value': 'My server'},
            {'key': 'RCONPassword', 'value': 'secret'},
            {'key': 'DiscordToken', 'value': 'token'},
        ]
        with mock.patch('server.pz_stats.effective_options', return_value=options):
            response = self.client.get(reverse('server:pz-status-options'))
        self.assertEqual(response.status_code, 200)
        values = {o['key']: o['value'] for o in response.json()['options']}
        self.assertEqual(values['PublicName'], 'My server')
        self.assertEqual(values['RCONPassword'], '••••••')
        self.assertEqual(values['DiscordToken'], '••••••')

    def test_check_mods_endpoint(self):
        user = get_user_model().objects.create_user(username='pzstatus4', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        self.client.force_login(user)
        with mock.patch('server.pz_stats.check_mods_update', return_value='Checking started.'):
            response = self.client.post(reverse('server:pz-status-check-mods'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])

    def test_compare_endpoint(self):
        user = get_user_model().objects.create_user(username='pzstatus5', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        self.client.force_login(user)
        payload = {
            'rows': [{'key': 'PublicName', 'ini': 'A', 'runtime': 'B', 'status': 'different'}],
            'counts': {'total': 1, 'different': 1, 'missing': 0, 'runtime_only': 0, 'matching': 2},
            'ini_path': '/x', 'servername': 'servertest',
        }
        with mock.patch('server.pz_options_compare.compare_configuration', return_value=payload):
            response = self.client.get(reverse('server:pz-status-compare'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        self.assertEqual(response.json()['counts']['different'], 1)

    def test_compare_endpoint_empty_ini(self):
        from . import pz_options_compare
        user = get_user_model().objects.create_user(username='pzstatus6', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        self.client.force_login(user)
        with mock.patch(
            'server.pz_options_compare.compare_configuration',
            side_effect=pz_options_compare.CompareError('empty'),
        ):
            response = self.client.get(reverse('server:pz-status-compare'))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['error'], 'ini-empty')


class OptionHelpTranslationTests(TestCase):
    def setUp(self):
        from . import pz_option_help
        pz_option_help._CACHE.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name) / 'media' / 'lua' / 'shared' / 'Translate'
        self.es = root / 'ES'
        self.en = root / 'EN'
        self.es.mkdir(parents=True)
        self.en.mkdir(parents=True)
        (self.es / 'UI.json').write_text(
            '{"UI_ServerOption_PVP_tooltip": "Los jugadores pueden herir y matar a otros jugadores.",'
            ' "UI_ServerOption_Map_tooltip": "Mapa.<br>1=Oculto 2=Todos"}',
            encoding='utf-8',
        )
        (self.en / 'UI.json').write_text(
            '{"UI_ServerOption_PVP_tooltip": "Players can hurt and kill other players.",'
            ' "UI_ServerOption_Map_tooltip": "Map.<br>1=Hidden 2=Everyone"}',
            encoding='utf-8',
        )
        (self.es / 'Sandbox.json').write_text(
            '{"Sandbox_DayLength_tooltip": "Por defecto=1 Hora, 30 Minutos\\n1 = 15 Minutos",'
            ' "Sandbox_Zombies_tooltip": "Número de zombis."}',
            encoding='utf-8',
        )
        (self.en / 'Sandbox.json').write_text(
            '{"Sandbox_DayLength_tooltip": "Default=1 Hour, 30 Minutes\\n1 = 15 Minutes",'
            ' "Sandbox_Zombies_tooltip": "Number of zombies."}',
            encoding='utf-8',
        )
        self.install = Path(self.tmp.name)
        self.help = pz_option_help

    def _translator(self, lang='en'):
        return (
            mock.patch('server.pz_option_help.pz_config.server_install_dir', return_value=self.install),
            mock.patch('server.pz_option_help.pz_config.load', return_value={'LANG': 'es_ES.UTF-8'}),
            mock.patch('server.pz_option_help.get_language', return_value=lang),
        )

    def test_translates_ini_and_sandbox_comments(self):
        p1, p2, p3 = self._translator()
        with p1, p2, p3:
            self.assertEqual(
                self.help.translate_help('Los jugadores pueden herir y matar a otros jugadores.'),
                'Players can hurt and kill other players.',
            )
            self.assertEqual(
                self.help.translate_help('Mapa.\n1=Oculto 2=Todos'),
                'Map.\n1=Hidden 2=Everyone',
            )
            self.assertEqual(
                self.help.translate_help('Por defecto=1 Hora, 30 Minutos\n1 = 15 Minutos'),
                'Default=1 Hour, 30 Minutes\n1 = 15 Minutes',
            )
            self.assertEqual(
                self.help.translate_help('Mínimo=0 Máximo=10 Por defecto=2'),
                'Min=0 Max=10 Default=2',
            )

    def test_localize_options_keeps_unknown_text(self):
        p1, p2, p3 = self._translator()
        with p1, p2, p3:
            options = self.help.localize_options([
                {'key': 'PVP', 'help': 'Los jugadores pueden herir y matar a otros jugadores.'},
                {'key': 'Other', 'help': 'Texto desconocido'},
                {'key': 'NoHelp'},
            ])
        self.assertEqual(options[0]['help'], 'Players can hurt and kill other players.')
        self.assertEqual(options[1]['help'], 'Texto desconocido')
        self.assertNotIn('help', options[2])

    def test_same_language_is_noop(self):
        p1, p2, p3 = self._translator(lang='es')
        with p1, p2, p3:
            text = 'Los jugadores pueden herir y matar a otros jugadores.'
            self.assertEqual(self.help.translate_help(text), text)

    def test_backslash_quotes_are_cleaned_without_translation(self):
        p1, p2, p3 = self._translator(lang='es')
        with p1, p2, p3:
            result = self.help.translate_help(
                r'Cambiando esto se establece la opción avanzada \Multiplicador de Población\.'
            )
        self.assertEqual(
            result,
            'Cambiando esto se establece la opción avanzada Multiplicador de Población.',
        )
        self.assertNotIn('\\', result)


class OptionsCompareTests(TestCase):
    def test_compare_differences_missing_runtime_only_and_masking(self):
        from . import pz_options_compare
        ini = [
            {'key': 'PublicName', 'value': 'Saved'},
            {'key': 'Public', 'value': 'true'},
            {'key': 'RCONPassword', 'value': 'old-secret'},
            {'key': 'OnlyIni', 'value': 'x'},
        ]
        runtime = [
            {'key': 'PublicName', 'value': 'Active'},
            {'key': 'Public', 'value': 'TRUE'},
            {'key': 'RCONPassword', 'value': 'new-secret'},
            {'key': 'OnlyRuntime', 'value': 'y'},
        ]
        with mock.patch('server.pz_options_compare.pz_ini_editor.options', return_value=ini), \
             mock.patch('server.pz_options_compare.pz_stats.effective_options', return_value=runtime), \
             mock.patch('server.pz_options_compare.pz_config.server_ini_path', return_value=Path('/x.ini')):
            result = pz_options_compare.compare_configuration('servertest')
        self.assertEqual(result['counts'], {
            'total': 4, 'different': 2, 'missing': 1,
            'runtime_only': 1, 'matching': 1,
        })
        by_key = {row['key']: row for row in result['rows']}
        self.assertEqual(by_key['PublicName']['status'], 'different')
        self.assertEqual(by_key['OnlyIni']['status'], 'missing')
        self.assertEqual(by_key['OnlyRuntime']['status'], 'runtime_only')
        self.assertEqual(by_key['RCONPassword']['ini'], '••••••')
        self.assertEqual(by_key['RCONPassword']['runtime'], '••••••')

    def test_compare_requires_ini(self):
        from . import pz_options_compare
        with mock.patch('server.pz_options_compare.pz_ini_editor.options', return_value=[]):
            with self.assertRaises(pz_options_compare.CompareError):
                pz_options_compare.compare_configuration()


class ModerationReadTests(TestCase):
    def _mk_db(self):
        import sqlite3
        directory = tempfile.mkdtemp()
        db = os.path.join(directory, 'x.db')
        conn = sqlite3.connect(db)
        conn.executescript("""
        CREATE TABLE role(id INTEGER PRIMARY KEY,name TEXT,description TEXT,colorR REAL,colorG REAL,colorB REAL,readonly BOOLEAN,position INTEGER);
        CREATE TABLE whitelist(id INTEGER PRIMARY KEY,world TEXT,username TEXT,password TEXT,lastConnection TEXT,role INTEGER,authType INTEGER,googleKey TEXT,steamid TEXT,ownerid TEXT,displayName TEXT);
        CREATE TABLE userlog(id INTEGER PRIMARY KEY,username TEXT,type TEXT,text TEXT,issuedBy TEXT,amount INTEGER,lastUpdate TEXT);
        CREATE TABLE tickets(id INTEGER PRIMARY KEY,message TEXT,author TEXT,answeredID INTEGER,viewed BOOLEAN);
        CREATE TABLE bannedid(steamid TEXT,reason TEXT);
        CREATE TABLE bannedip(ip TEXT,username TEXT,reason TEXT);
        INSERT INTO role VALUES(1,'banned','',0,0,0,1,1000),(2,'user','',0,0,0,1,2000);
        INSERT INTO whitelist(id,world,username,role,authType,steamid) VALUES(1,'w','alice',2,1,'7656'),(2,'w','bob',2,1,'7657');
        INSERT INTO userlog VALUES(1,'alice','WarningPoint','spam','admin',2,'2026-01-01 10:00:00');
        INSERT INTO userlog VALUES(2,'alice','Kicked','','admin',1,'2026-01-01 10:01:00');
        INSERT INTO userlog VALUES(3,'bob','SuspiciousActivity','aimbot','System',5,'2026-01-01 10:02:00');
        INSERT INTO tickets VALUES(1,'help me','alice',NULL,0);
        INSERT INTO tickets VALUES(2,'answer','admin',1,1);
        INSERT INTO tickets VALUES(3,'still waiting','bob',NULL,0);
        """)
        conn.commit()
        conn.close()
        return db

    def test_moderation_summary_and_tickets(self):
        from pathlib import Path
        db = Path(self._mk_db())
        with mock.patch('server.pz_users.pz_db_path', return_value=db):
            summary = pz_users.moderation_summary()
            tickets = pz_users.list_tickets()
        self.assertEqual(summary['totals']['warning_points'], 2)
        self.assertEqual(summary['totals']['suspicion_points'], 5)
        alice = next(u for u in summary['users'] if u['username'] == 'alice')
        self.assertEqual(alice['warning_points'], 2)
        self.assertEqual(alice['kicks'], 1)
        self.assertEqual(alice['last_update'], '2026-01-01 10:01:00')
        self.assertEqual(len(tickets['pending']), 1)
        root1 = next(t for t in tickets['all'] if t['id'] == 1)
        self.assertEqual(root1['answer']['message'], 'answer')

    def test_moderation_page_renders(self):
        user = get_user_model().objects.create_user(username='mod1', password='x')
        user.user_permissions.add(Permission.objects.get(codename='manage_pz_users'))
        self.client.force_login(user)
        with mock.patch('server.pz_users.moderation_summary', return_value={
                'users': [], 'events': [], 'types': {}, 'totals': {
                    'warning_points': 0, 'suspicion_points': 0,
                    'kicks': 0, 'bans': 0, 'users_at_risk': 0,
                },
             }), \
             mock.patch('server.pz_users.list_tickets', return_value={
                 'all': [], 'pending': [], 'answered': [], 'unread': 0,
             }), \
             mock.patch('server.pz_users.list_bans', return_value={'entries': []}):
            response = self.client.get(reverse('server:pz-moderation'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Moderación')

    def test_refresh_link_shows_success_toast(self):
        user = get_user_model().objects.create_user(username='mod2', password='x')
        user.user_permissions.add(Permission.objects.get(codename='manage_pz_users'))
        self.client.force_login(user)
        with mock.patch('server.pz_users.moderation_summary', return_value={
                'users': [], 'events': [], 'types': {}, 'totals': {
                    'warning_points': 0, 'suspicion_points': 0,
                    'kicks': 0, 'bans': 0, 'users_at_risk': 0,
                },
             }), \
             mock.patch('server.pz_users.list_tickets', return_value={
                 'all': [], 'pending': [], 'answered': [], 'unread': 0,
             }), \
             mock.patch('server.pz_users.list_bans', return_value={'entries': []}):
            response = self.client.get(
                reverse('server:pz-moderation'), {'refreshed': '1'},
            )
        self.assertContains(response, 'toast toast-success')
        self.assertContains(response, 'toast-msg')


class LogSourceTests(TestCase):
    def test_latest_and_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            run = cache / 'Logs' / 'logs_2026-01-01_00-00'
            run.mkdir(parents=True)
            (run / '2026-01-01_00-00_admin.txt').write_text('a\nb\n')
            with mock.patch('server.pz_config._cache_dir', return_value=cache):
                path = pz_logs.source_file('admin')
                total, lines = pz_logs.read_tail('admin', 1)
        self.assertEqual(path.name, '2026-01-01_00-00_admin.txt')
        self.assertEqual(total, 2)
        self.assertEqual(lines, ['b'])

    def test_unknown_source(self):
        with self.assertRaises(pz_logs.LogSourceError):
            pz_logs.source_file('../etc/passwd')


class LogIncrementalReadTests(TestCase):
    def _read(self, path):
        with mock.patch('server.pz_logs.source_file', return_value=path):
            return pz_logs.read_tail_with_cursor('console', 10)

    def _since(self, path, cursor):
        with mock.patch('server.pz_logs.source_file', return_value=path):
            return pz_logs.read_since('console', cursor)

    def test_reads_only_appended_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'console.txt'
            path.write_text('one\ntwo\n')
            total, lines, cursor = self._read(path)
            self.assertEqual((total, lines), (2, ['one', 'two']))

            with path.open('a') as fh:
                fh.write('three\n')
            data = self._since(path, cursor)
        self.assertIsNotNone(data)
        self.assertEqual(data['lines'], ['three'])

    def test_leaves_incomplete_last_line_for_next_poll(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'console.txt'
            path.write_text('one\n')
            _total, _lines, cursor = self._read(path)

            with path.open('a') as fh:
                fh.write('partial')
            first = self._since(path, cursor)
            self.assertEqual(first['lines'], [])

            with path.open('a') as fh:
                fh.write(' done\n')
            second = self._since(path, first['cursor'])
        self.assertEqual(second['lines'], ['partial done'])

    def test_stale_cursor_after_truncation_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'console.txt'
            path.write_text('one\ntwo\n')
            _total, _lines, cursor = self._read(path)

            path.write_text('new\n')
            self.assertIsNone(self._since(path, cursor))

    def test_stale_cursor_after_rotation_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / 'console.txt'
            old.write_text('one\n')
            _total, _lines, cursor = self._read(old)

            rotated = Path(tmp) / 'console-2026.txt'
            rotated.write_text('replaced\n')
            self.assertIsNone(self._since(rotated, cursor))

    def test_invalid_cursor_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'console.txt'
            path.write_text('one\n')
            self.assertIsNone(self._since(path, 'not-a-cursor'))

    def test_missing_file_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'missing.txt'
            self.assertEqual(self._read(path), (0, [], ''))


class BackupsTests(TestCase):
    def _zip(self, target, content='hello'):
        import zipfile
        with zipfile.ZipFile(target, 'w') as archive:
            archive.writestr('db/test.db', content)
            archive.writestr('Server/test.ini', 'x=1')
            archive.writestr('Saves/Multiplayer/servertest/world.bin', content)

    def _seed_profile(self, cache, name='servertest'):
        (cache / 'Server').mkdir(parents=True, exist_ok=True)
        (cache / 'db').mkdir(parents=True, exist_ok=True)
        (cache / 'Saves' / 'Multiplayer' / name).mkdir(parents=True, exist_ok=True)
        (cache / 'options.ini').write_text('Public=false\n', encoding='utf-8')
        (cache / 'db' / f'{name}.db').write_text('db', encoding='utf-8')
        (cache / 'Server' / f'{name}.ini').write_text('Public=false\n', encoding='utf-8')
        (cache / 'Server' / f'{name}_SandboxVars.lua').write_text('return {}\n', encoding='utf-8')
        (cache / 'Saves' / 'Multiplayer' / name / 'world.bin').write_text('world', encoding='utf-8')

    def _busy(self, cache, running=False):
        return mock.patch.multiple(
            'server.pz_server',
            is_running=mock.Mock(return_value=running),
            is_starting=mock.Mock(return_value=False),
            is_stopping=mock.Mock(return_value=False),
            chown_cache_to_run_user=mock.Mock(),
        )

    def test_create_manual_backup(self):
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            self._seed_profile(cache)
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 self._busy(cache):
                result = backups.create_backup('servertest')
            self.assertEqual(result['kind'], 'manual')
            path = cache / 'backups' / 'manual' / result['name']
            self.assertTrue(path.is_file())
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
            self.assertIn('options.ini', names)
            self.assertIn('db/servertest.db', names)
            self.assertIn('Server/servertest.ini', names)
            self.assertIn('Server/servertest_SandboxVars.lua', names)
            self.assertIn('Saves/Multiplayer/servertest/world.bin', names)

    def test_create_refused_while_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            self._seed_profile(cache)
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 self._busy(cache, running=True):
                with self.assertRaises(backups.BackupError):
                    backups.create_backup('servertest')

    def test_create_without_files_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 self._busy(cache):
                with self.assertRaises(backups.BackupError):
                    backups.create_backup('servertest')

    def test_delete_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            kind_dir = cache / 'backups' / 'manual'
            kind_dir.mkdir(parents=True)
            path = kind_dir / 'manual_20260101_000000.zip'
            path.write_bytes(b'x')
            with mock.patch('server.pz_config._cache_dir', return_value=cache):
                backups.delete_backup('manual', path.name)
            self.assertFalse(path.exists())

    def test_manual_retention_keeps_newest(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            manual = cache / 'backups' / 'manual'
            manual.mkdir(parents=True)
            now = time.time()
            for index in range(4):
                path = manual / f'manual_2026010{index}_000000.zip'
                path.write_bytes(b'x')
                os.utime(path, (now + index, now + index))

            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 override_settings(PZ_BACKUP_MANUAL_KEEP=2):
                removed = backups.prune_backups('manual')

            self.assertEqual(removed, 2)
            remaining = {path.name for path in manual.glob('*.zip')}
            self.assertEqual(
                remaining,
                {
                    'manual_20260102_000000.zip',
                    'manual_20260103_000000.zip',
                },
            )

    def test_uploaded_retention_and_startup_are_independent(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            uploaded = cache / 'backups' / 'uploaded'
            startup = cache / 'backups' / 'startup'
            uploaded.mkdir(parents=True)
            startup.mkdir(parents=True)
            for index in range(3):
                (uploaded / f'upload_2026010{index}_file.zip').write_bytes(b'x')
                (startup / f'backup_{index}.zip').write_bytes(b'x')

            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 override_settings(
                     PZ_BACKUP_UPLOADED_KEEP=1,
                     PZ_BACKUP_MANUAL_KEEP=1,
                 ):
                removed = backups.prune_all_backups()

            self.assertEqual(removed, 2)
            self.assertEqual(len(list(uploaded.glob('*.zip'))), 1)
            # PZ automatic backups are rotated by PZ itself (BackupsCount).
            self.assertEqual(len(list(startup.glob('*.zip'))), 3)

    def test_retention_zero_keeps_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            manual = cache / 'backups' / 'manual'
            manual.mkdir(parents=True)
            for index in range(3):
                (manual / f'manual_2026010{index}_000000.zip').write_bytes(b'x')

            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 override_settings(PZ_BACKUP_MANUAL_KEEP=0):
                self.assertEqual(backups.prune_backups('manual'), 0)

            self.assertEqual(len(list(manual.glob('*.zip'))), 3)

    def test_retention_comes_from_application_settings(self):
        AppSetting.objects.update_or_create(
            key='PZ_BACKUP_MANUAL_KEEP', defaults={'value': '0'}
        )
        AppSetting.objects.update_or_create(
            key='PZ_BACKUP_UPLOADED_KEEP', defaults={'value': '4'}
        )
        self.assertEqual(backups._keep_limit('manual'), 0)
        self.assertEqual(backups._keep_limit('uploaded'), 4)

    def test_list_backups_applies_manual_retention(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            manual = cache / 'backups' / 'manual'
            manual.mkdir(parents=True)
            for index in range(3):
                (manual / f'manual_2026010{index}_000000.zip').write_bytes(b'x')

            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 override_settings(PZ_BACKUP_MANUAL_KEEP=1):
                items = backups.list_backups()

            self.assertEqual(
                len([item for item in items if item['kind'] == 'manual']), 1
            )

    def test_upload_valid_backup(self):
        import io
        import zipfile

        from django.core.files.uploadedfile import SimpleUploadedFile

        payload = io.BytesIO()
        with zipfile.ZipFile(payload, 'w') as archive:
            archive.writestr('options.ini', 'Public=false\n')
            archive.writestr('db/old.db', 'db')
            archive.writestr('Server/old.ini', 'x=1')
            archive.writestr('Saves/Multiplayer/old/world.bin', 'world')
        upload = SimpleUploadedFile('my backup.zip', payload.getvalue(), content_type='application/zip')
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            with mock.patch('server.pz_config._cache_dir', return_value=cache):
                result = backups.save_uploaded_backup(upload)
            self.assertEqual(result['kind'], 'uploaded')
            self.assertTrue((cache / 'backups' / 'uploaded' / result['name']).is_file())

    def test_upload_rejects_unsafe_zip(self):
        import io
        import zipfile

        from django.core.files.uploadedfile import SimpleUploadedFile

        payload = io.BytesIO()
        with zipfile.ZipFile(payload, 'w') as archive:
            archive.writestr('../evil.txt', 'x')
        upload = SimpleUploadedFile('bad.zip', payload.getvalue(), content_type='application/zip')
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            with mock.patch('server.pz_config._cache_dir', return_value=cache):
                with self.assertRaises(backups.BackupError):
                    backups.save_uploaded_backup(upload)
            self.assertFalse(list((cache / 'backups' / 'uploaded').glob('*.zip')))

    def test_upload_rejects_non_zip(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile('bad.txt', b'not a zip', content_type='text/plain')
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            with mock.patch('server.pz_config._cache_dir', return_value=cache):
                with self.assertRaises(backups.BackupError):
                    backups.save_uploaded_backup(upload)

    def test_restore_uploaded_backup_into_new_profile(self):
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            uploaded = cache / 'backups' / 'uploaded'
            uploaded.mkdir(parents=True)
            path = uploaded / 'upload_20260101_000000_old.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('options.ini', 'Public=false\n')
                archive.writestr('db/old.db', 'db')
                archive.writestr('Server/old.ini', 'x=1')
                archive.writestr('Server/old_SandboxVars.lua', 'return {}\n')
                archive.writestr('Saves/Multiplayer/old/world.bin', 'world')
            stale = cache / 'Saves' / 'Multiplayer' / 'new' / 'stale.bin'
            stale.parent.mkdir(parents=True)
            stale.write_text('old')
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 self._busy(cache):
                result = backups.restore_backup(
                    'uploaded', path.name, target_servername='new',
                )
            self.assertEqual(result['source_profile'], 'old')
            self.assertEqual(result['target_profile'], 'new')
            self.assertTrue((cache / 'db' / 'new.db').is_file())
            self.assertTrue((cache / 'Server' / 'new.ini').is_file())
            self.assertTrue((cache / 'Server' / 'new_SandboxVars.lua').is_file())
            self.assertTrue((cache / 'Saves' / 'Multiplayer' / 'new' / 'world.bin').is_file())
            self.assertFalse(stale.exists())
            self.assertFalse((cache / 'db' / 'old.db').exists())

    def test_restore_creates_pre_restore_snapshot(self):
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            self._seed_profile(cache)
            world = cache / 'Saves' / 'Multiplayer' / 'servertest' / 'world.bin'
            world.write_text('old-world', encoding='utf-8')
            startup = cache / 'backups' / 'startup'
            startup.mkdir(parents=True)
            incoming = startup / 'backup_1.zip'
            with zipfile.ZipFile(incoming, 'w') as archive:
                archive.writestr('options.ini', 'Public=false\n')
                archive.writestr('db/servertest.db', 'new-db')
                archive.writestr('Server/servertest.ini', 'new-ini')
                archive.writestr(
                    'Saves/Multiplayer/servertest/world.bin', 'new-world'
                )

            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 self._busy(cache):
                result = backups.restore_backup(
                    'startup', 'backup_1.zip', target_servername='servertest',
                )

            self.assertIsNotNone(result['pre_restore'])
            snapshot = cache / 'backups' / 'pre_restore' / result['pre_restore']
            self.assertTrue(snapshot.is_file())
            with zipfile.ZipFile(snapshot) as archive:
                self.assertEqual(
                    archive.read(
                        'Saves/Multiplayer/servertest/world.bin'
                    ).decode(),
                    'old-world',
                )
            self.assertEqual(world.read_text(encoding='utf-8'), 'new-world')

    def test_restore_aborts_when_pre_restore_snapshot_fails(self):
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            self._seed_profile(cache)
            world = cache / 'Saves' / 'Multiplayer' / 'servertest' / 'world.bin'
            world.write_text('old-world', encoding='utf-8')
            startup = cache / 'backups' / 'startup'
            startup.mkdir(parents=True)
            incoming = startup / 'backup_1.zip'
            with zipfile.ZipFile(incoming, 'w') as archive:
                archive.writestr(
                    'Saves/Multiplayer/servertest/world.bin', 'new-world'
                )

            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 self._busy(cache), \
                 mock.patch(
                     'server.backups.create_pre_restore_backup',
                     side_effect=backups.BackupError('snapshot failed'),
                 ):
                with self.assertRaises(backups.BackupError):
                    backups.restore_backup(
                        'startup', 'backup_1.zip',
                        target_servername='servertest',
                    )

            self.assertEqual(world.read_text(encoding='utf-8'), 'old-world')

    def test_list_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            startup = cache / 'backups' / 'startup'
            startup.mkdir(parents=True)
            self._zip(startup / 'backup_1.zip')
            stale = cache / 'Saves' / 'Multiplayer' / 'servertest' / 'stale.bin'
            stale.parent.mkdir(parents=True)
            stale.write_text('old')
            with mock.patch('server.pz_config._cache_dir', return_value=cache):
                items = backups.list_backups()
                self.assertEqual(len(items), 1)
                self.assertTrue(items[0]['has_db'])
                self.assertTrue(items[0]['has_server'])
                self.assertTrue(items[0]['has_saves'])
                with mock.patch('server.pz_server.is_running', return_value=False), \
                     mock.patch('server.pz_server.is_starting', return_value=False), \
                     mock.patch('server.pz_server.is_stopping', return_value=False), \
                     mock.patch('server.pz_server.chown_cache_to_run_user'):
                    backups.restore_backup('startup', 'backup_1.zip')
            self.assertEqual((cache / 'db' / 'test.db').read_text(), 'hello')
            self.assertTrue((cache / 'Saves' / 'Multiplayer' / 'servertest' / 'world.bin').is_file())
            self.assertFalse(stale.exists())

    def test_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch('server.pz_config._cache_dir', return_value=Path(tmp)):
                with self.assertRaises(backups.BackupError):
                    backups.backup_path('startup', '../evil.zip')

    def test_restore_refused_while_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            startup = cache / 'backups' / 'startup'
            startup.mkdir(parents=True)
            self._zip(startup / 'backup_1.zip')
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 mock.patch('server.pz_server.is_running', return_value=True):
                with self.assertRaises(backups.BackupError):
                    backups.restore_backup('startup', 'backup_1.zip')


class BackupsViewTests(TestCase):
    def _user(self, name):
        user = get_user_model().objects.create_user(username=name, password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        return user

    def _seed(self, cache, name='servertest'):
        (cache / 'Server').mkdir(parents=True, exist_ok=True)
        (cache / 'db').mkdir(parents=True, exist_ok=True)
        (cache / 'Saves' / 'Multiplayer' / name).mkdir(parents=True, exist_ok=True)
        (cache / 'options.ini').write_text('Public=false\n', encoding='utf-8')
        (cache / 'db' / f'{name}.db').write_text('db', encoding='utf-8')
        (cache / 'Server' / f'{name}.ini').write_text('x=1\n', encoding='utf-8')
        (cache / 'Saves' / 'Multiplayer' / name / 'world.bin').write_text('world', encoding='utf-8')

    def test_page_and_download(self):
        self.client.force_login(self._user('backup1'))
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            startup = cache / 'backups' / 'startup'
            startup.mkdir(parents=True)
            import zipfile
            with zipfile.ZipFile(startup / 'backup_1.zip', 'w') as archive:
                archive.writestr('db/test.db', 'hello')
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 mock.patch('server.pz_server.is_running', return_value=False):
                page = self.client.get(reverse('server:backups'))
                download = self.client.get(reverse('server:backups-download', args=['startup', 'backup_1.zip']))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'backup_1.zip')
        self.assertContains(page, reverse('server:backups-create'))
        self.assertContains(page, reverse('server:backups-upload'))
        self.assertEqual(download.status_code, 200)

    def test_refresh_link_shows_success_toast(self):
        self.client.force_login(self._user('backup-refresh'))
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch('server.pz_config._cache_dir', return_value=Path(tmp)), \
             mock.patch('server.pz_server.is_running', return_value=False):
            page = self.client.get(
                reverse('server:backups'), {'refreshed': '1'},
            )
        self.assertContains(page, 'toast toast-success')
        self.assertContains(page, 'toast-msg')

    def test_create_view(self):
        self.client.force_login(self._user('backup2'))
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            self._seed(cache)
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 mock.patch('server.pz_config.selected_profile_name', return_value='servertest'), \
                 mock.patch('server.pz_server.is_running', return_value=False), \
                 mock.patch('server.pz_server.is_starting', return_value=False), \
                 mock.patch('server.pz_server.is_stopping', return_value=False):
                response = self.client.post(reverse('server:backups-create'))
            self.assertRedirects(response, reverse('server:backups'))
            self.assertTrue(list((cache / 'backups' / 'manual').glob('*.zip')))

    def test_upload_view(self):
        import io
        import zipfile

        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self._user('backup3'))
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, 'w') as archive:
            archive.writestr('db/old.db', 'db')
        upload = SimpleUploadedFile('server.zip', payload.getvalue(), content_type='application/zip')
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            with mock.patch('server.pz_config._cache_dir', return_value=cache):
                response = self.client.post(
                    reverse('server:backups-upload'), {'backup': upload},
                )
            self.assertRedirects(response, reverse('server:backups'))
            self.assertTrue(list((cache / 'backups' / 'uploaded').glob('*.zip')))

    def test_delete_view(self):
        self.client.force_login(self._user('backup4'))
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            kind_dir = cache / 'backups' / 'manual'
            kind_dir.mkdir(parents=True)
            path = kind_dir / 'manual_20260101_000000.zip'
            path.write_bytes(b'x')
            with mock.patch('server.pz_config._cache_dir', return_value=cache):
                response = self.client.post(
                    reverse('server:backups-delete', args=['manual', path.name]),
                )
            self.assertRedirects(response, reverse('server:backups'))
            self.assertFalse(path.exists())

    def test_create_view_requires_post(self):
        self.client.force_login(self._user('backup5'))
        response = self.client.get(reverse('server:backups-create'))
        self.assertEqual(response.status_code, 405)


# ---------------------------------------------------------------------------
# Phase 2: live map, player profile, mod health
# ---------------------------------------------------------------------------

from . import pz_map, pz_mods  # noqa: E402


class PzUpdateCheckTests(TestCase):
    def setUp(self):
        from . import pz_updates
        pz_updates._CACHE.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.install = Path(self.tmp.name)
        steamapps = self.install / 'steamapps'
        steamapps.mkdir(parents=True)
        (steamapps / 'appmanifest_380870.acf').write_text(
            '"AppState"\n{\n\t"buildid"\t\t"12345"\n}\n',
            encoding='utf-8',
        )

    def test_update_available(self):
        from . import pz_updates
        with mock.patch('server.pz_config.server_install_dir', return_value=self.install), \
             mock.patch('server.pz_updates._published_build', return_value=('99999', '')), \
             mock.patch('server.pz_config.load', return_value={'STEAMAPPBRANCH': 'public'}):
            result = pz_updates.check()
        self.assertTrue(result['ok'])
        self.assertEqual(result['installed'], '12345')
        self.assertEqual(result['published'], '99999')
        self.assertTrue(result['update_available'])

    def test_parse_branch_build(self):
        from . import pz_updates
        output = '''
        "branches"
        {
            "public"
            {
                "buildid" "111"
                "timeupdated" "1"
            }
            "pre-release"
            {
                "buildid" "222"
            }
        }
        "privatebranches" "1"
        '''
        self.assertEqual(pz_updates._parse_branch_build(output, 'public'), '111')
        self.assertEqual(pz_updates._parse_branch_build(output, 'pre-release'), '222')

    def test_header_status_includes_update(self):
        user = get_user_model().objects.create_user(username='upd2', password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_server_status'))
        self.client.force_login(user)
        payload = {'ok': True, 'checking': False, 'branch': 'public',
                   'installed': '1', 'published': '2',
                   'update_available': True, 'error': ''}
        with mock.patch('server.pz_updates.start_check_async'), \
             mock.patch('server.pz_updates.cached_check', return_value=payload):
            response = self.client.get(reverse('server:pz-server-status'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['update']['update_available'])

    def test_endpoint(self):
        user = get_user_model().objects.create_user(username='upd1', password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_server_status'))
        self.client.force_login(user)
        payload = {'ok': True, 'branch': 'public', 'installed': '1',
                   'published': '2', 'update_available': True, 'error': ''}
        with mock.patch('server.pz_updates.start_check_async'), \
             mock.patch('server.pz_updates.cached_check', return_value=payload):
            response = self.client.get(reverse('server:pz-status-update'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['update_available'])


class SteamProfileTests(TestCase):
    def setUp(self):
        from . import pz_steam
        pz_steam._CACHE.clear()

    def test_no_key_uses_public_xml_without_vac_details(self):
        from . import pz_steam
        steamid = '76561198000000000'
        profile = dict(pz_steam._empty_profile(steamid))
        profile.update({
            'persona_name': 'Alice',
            'avatar_url': 'https://example.test/a.jpg',
            'state_label': 'Online',
            'visibility_label': 'Public',
        })
        with mock.patch('server.pz_steam.pz_config.app_setting', return_value=''), \
             mock.patch('server.pz_steam._get_json') as get_json, \
             mock.patch('server.pz_steam._get_xml', return_value=profile) as get_xml:
            self.assertFalse(pz_steam.configured())
            data = pz_steam.lookup_many([steamid])[steamid]
        self.assertEqual(data['persona_name'], 'Alice')
        self.assertEqual(data['avatar_url'], 'https://example.test/a.jpg')
        self.assertFalse(data['bans_available'])
        get_json.assert_not_called()
        get_xml.assert_called_once_with(steamid)

    def test_public_profile_and_vac_data(self):
        from . import pz_steam
        steamid = '76561198000000000'
        summaries = {'response': {'players': [{
            'steamid': steamid,
            'personaname': 'Alice',
            'avatarfull': 'https://example.test/a.jpg',
            'profileurl': 'https://steamcommunity.com/profiles/' + steamid,
            'personastate': 1,
            'communityvisibilitystate': 3,
        }]}}
        bans = {'players': [{
            'SteamId': steamid,
            'VACBanned': True,
            'NumberOfVACBans': 2,
            'DaysSinceLastBan': 10,
            'NumberOfGameBans': 1,
            'CommunityBanned': False,
            'EconomyBan': 'none',
        }]}
        with mock.patch('server.pz_steam.pz_config.app_setting', return_value='key'), \
             mock.patch('server.pz_steam._get_json', side_effect=[summaries, bans]) as get_json:
            data = pz_steam.lookup_many([steamid])[steamid]
            cached = pz_steam.lookup_many([steamid])[steamid]
        self.assertEqual(data['persona_name'], 'Alice')
        self.assertEqual(data['avatar_url'], 'https://example.test/a.jpg')
        self.assertEqual(data['state_label'], 'Online')
        self.assertEqual(data['visibility_label'], 'Public')
        self.assertTrue(data['vac_banned'])
        self.assertEqual(data['vac_count'], 2)
        self.assertEqual(data['game_bans'], 1)
        self.assertEqual(cached['persona_name'], 'Alice')
        self.assertEqual(get_json.call_count, 2)

    def test_invalid_steamid_is_ignored(self):
        from . import pz_steam
        with mock.patch('server.pz_steam.pz_config.app_setting', return_value='key'), \
             mock.patch('server.pz_steam._get_json') as get_json:
            self.assertEqual(pz_steam.lookup_many(['not-a-steamid']), {})
        get_json.assert_not_called()


class PzMapTests(TestCase):
    def setUp(self):
        pz_stats.clear_summary_cache()

    def _mk_world(self, cache):
        import sqlite3
        world = cache / 'Saves' / 'Multiplayer' / 'servertest'
        world.mkdir(parents=True)
        conn = sqlite3.connect(world / 'players.db')
        conn.executescript("""
        CREATE TABLE networkPlayers(id INTEGER, world TEXT, username TEXT, playerIndex INTEGER,
          name TEXT, steamid TEXT, x FLOAT, y FLOAT, z FLOAT, worldversion INTEGER,
          data BLOB, isDead BOOLEAN, splitUsername TEXT);
        INSERT INTO networkPlayers VALUES(1,'w','alice',0,'Alice',76561198174368415,300,300,0,1,NULL,0,'');
        """)
        conn.commit(); conn.close()
        conn = sqlite3.connect(world / 'vehicles.db')
        conn.executescript("""
        CREATE TABLE vehicles(id INTEGER, wx INTEGER, wy INTEGER, x FLOAT, y FLOAT,
          inMeta BOOLEAN, worldversion INTEGER, data BLOB);
        INSERT INTO vehicles VALUES(1,0,0,600,600,0,1,NULL);
        """)
        conn.commit(); conn.close()

    def test_snapshot_reads_players_and_vehicles(self):
        cfg = rcon_config.RconConfig(host='127.0.0.1', port=27015, password='pw', timeout=1.0)
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            self._mk_world(cache)
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 mock.patch('server.pz_map.server_name', return_value='servertest'), \
                 mock.patch('server.pz_map.map_name', return_value='Muldraugh, KY'), \
                 mock.patch('server.pz_map.map_bounds', return_value={
                     'min_x': 0, 'max_x': 65, 'min_y': 0, 'max_y': 52,
                 }), \
                 mock.patch('server.pz_map.map_image_path', return_value=None), \
                 mock.patch('server.pz_server.is_running', return_value=True), \
                 mock.patch('server.pz_users.rcon_status', return_value={
                     'ready': True, 'transport': 'rcon', 'reason': '',
                 }), \
                 mock.patch('server.rcon_config.resolve_rcon_config', return_value=cfg), \
                 mock.patch('server.rcon.rcon_execute', return_value='Players connected (1): \n-alice\n'):
                data = pz_map.snapshot()
        self.assertEqual(data['player_count'], 1)
        self.assertTrue(data['players'][0]['online'])
        self.assertEqual(data['players'][0]['username'], 'alice')
        self.assertEqual(data['players'][0]['steamid'], '76561198174368415')
        self.assertEqual(data['players'][0]['position']['left'], 1.515)
        self.assertEqual(data['vehicle_count'], 1)

    def test_snapshot_marks_disconnected_players_as_last_known(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            self._mk_world(cache)
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 mock.patch('server.pz_map.server_name', return_value='servertest'), \
                 mock.patch('server.pz_map.map_name', return_value='Muldraugh, KY'), \
                 mock.patch('server.pz_map.map_bounds', return_value={
                     'min_x': 0, 'max_x': 65, 'min_y': 0, 'max_y': 52,
                 }), \
                 mock.patch('server.pz_map.map_image_path', return_value=None), \
                 mock.patch('server.pz_server.is_running', return_value=False):
                data = pz_map.snapshot()
        self.assertFalse(data['players'][0]['online'])
        self.assertEqual(data['player_count'], 0)

    def test_snapshot_player_is_online_only_if_rcon_lists_it(self):
        cfg = rcon_config.RconConfig(host='127.0.0.1', port=27015, password='pw', timeout=1.0)
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            self._mk_world(cache)
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 mock.patch('server.pz_map.server_name', return_value='servertest'), \
                 mock.patch('server.pz_map.map_name', return_value='Muldraugh, KY'), \
                 mock.patch('server.pz_map.map_bounds', return_value={
                     'min_x': 0, 'max_x': 65, 'min_y': 0, 'max_y': 52,
                 }), \
                 mock.patch('server.pz_map.map_image_path', return_value=None), \
                 mock.patch('server.pz_server.is_running', return_value=True), \
                 mock.patch('server.pz_users.rcon_status', return_value={
                     'ready': True, 'transport': 'rcon', 'reason': '',
                 }), \
                 mock.patch('server.rcon_config.resolve_rcon_config', return_value=cfg), \
                 mock.patch('server.rcon.rcon_execute', return_value='Players connected (0): \n'):
                data = pz_map.snapshot()
        self.assertFalse(data['players'][0]['online'])
        self.assertEqual(data['player_count'], 0)

    def test_snapshot_uses_sampler_player_cache(self):
        pz_stats.cache_stats(pz_stats.PzStats(
            servername='servertest', online_players=['alice'],
        ))
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            self._mk_world(cache)
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 mock.patch('server.pz_map.server_name', return_value='servertest'), \
                 mock.patch('server.pz_map.map_name', return_value='Muldraugh, KY'), \
                 mock.patch('server.pz_map.map_bounds', return_value={
                     'min_x': 0, 'max_x': 65, 'min_y': 0, 'max_y': 52,
                 }), \
                 mock.patch('server.pz_map.map_image_path', return_value=None), \
                 mock.patch('server.pz_server.is_running', return_value=True), \
                 mock.patch('server.pz_users.rcon_status',
                            side_effect=AssertionError('RCON should not be called')):
                data = pz_map.snapshot()
        self.assertTrue(data['players'][0]['online'])
        self.assertEqual(data['player_count'], 1)

    def test_snapshot_marks_players_unknown_without_rcon(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            self._mk_world(cache)
            with mock.patch('server.pz_config._cache_dir', return_value=cache), \
                 mock.patch('server.pz_map.server_name', return_value='servertest'), \
                 mock.patch('server.pz_map.map_name', return_value='Muldraugh, KY'), \
                 mock.patch('server.pz_map.map_bounds', return_value={
                     'min_x': 0, 'max_x': 65, 'min_y': 0, 'max_y': 52,
                 }), \
                 mock.patch('server.pz_map.map_image_path', return_value=None), \
                 mock.patch('server.pz_server.is_running', return_value=True), \
                 mock.patch('server.pz_users.rcon_status', return_value={
                     'ready': False, 'transport': 'waiting', 'reason': 'rcon-not-ready',
                 }):
                data = pz_map.snapshot()
        self.assertIsNone(data['players'][0]['online'])
        self.assertFalse(data['online_known'])

    def test_percent_outside_bounds(self):
        bounds = {'min_x': 0, 'max_x': 65, 'min_y': 0, 'max_y': 52}
        pos = pz_map._percent(-300, 300 * 100, bounds)
        self.assertFalse(pos['inside'])
        self.assertEqual(pos['left'], 0.0)
        self.assertEqual(pos['top'], 100.0)

    def test_map_views(self):
        user = get_user_model().objects.create_user(username='map1', password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_server_status'))
        user.user_permissions.add(Permission.objects.get(codename='view_live_map'))
        self.client.force_login(user)
        with mock.patch('server.pz_map.snapshot', return_value={
                'map_name': 'Muldraugh, KY', 'map_available': True,
                'image_size': [100, 80], 'bounds': {'min_x': 0, 'max_x': 65, 'min_y': 0, 'max_y': 52},
                'players': [], 'player_count': 0, 'vehicles': [], 'vehicle_count': 0,
                'vehicles_truncated': False, 'running': True, 'servername': 'servertest',
             }), \
             mock.patch('server.pz_map.map_image_path', return_value=None), \
             mock.patch('server.pz_map.preview_path', return_value=None):
            page = self.client.get(reverse('server:pz-map'))
            data = self.client.get(reverse('server:pz-map-data'))
            image = self.client.get(reverse('server:pz-map-image'))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(data.status_code, 200)
        self.assertEqual(data.json()['player_count'], 0)
        self.assertEqual(image.status_code, 404)

    def test_map_image_is_emitted_before_ajax_data(self):
        user = get_user_model().objects.create_user(username='mapimg', password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_server_status'))
        user.user_permissions.add(Permission.objects.get(codename='view_live_map'))
        self.client.force_login(user)
        with mock.patch('server.pz_map.map_image_path', return_value=Path('/tmp/worldmap.png')):
            response = self.client.get(reverse('server:pz-map'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'src="/pz-map/image/?v=0-webp"')

    def test_map_requires_live_map_permission(self):
        user = get_user_model().objects.create_user(username='map2', password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_server_status'))
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('server:pz-map')).status_code, 403)
        self.assertEqual(self.client.get(reverse('server:pz-map-data')).status_code, 403)
        self.assertEqual(self.client.get(reverse('server:pz-map-image')).status_code, 403)


class MediaServingTests(TestCase):
    """MEDIA_ROOT is data/media; the SQLite DB sits outside the public root."""

    def test_database_is_not_public_under_media(self):
        media = Path(settings.MEDIA_ROOT)
        media.mkdir(parents=True, exist_ok=True)
        db = media.parent / 'db.sqlite3'
        created = not db.exists()
        if created:
            db.write_bytes(b'not-a-real-db')
        try:
            self.assertEqual(self.client.get('/media/db.sqlite3').status_code, 404)
            self.assertIn(
                self.client.get('/media/avatars/../db.sqlite3').status_code,
                (400, 404),
            )
        finally:
            if created:
                db.unlink(missing_ok=True)

    def test_avatar_and_map_tiles_are_served(self):
        media = Path(settings.MEDIA_ROOT)
        avatar = media / 'avatars' / 'test-avatar.txt'
        tile = media / 'map-tiles' / '0' / '0' / '0.webp'
        avatar.parent.mkdir(parents=True, exist_ok=True)
        tile.parent.mkdir(parents=True, exist_ok=True)
        avatar.write_text('avatar', encoding='utf-8')
        tile.write_bytes(b'webp')
        try:
            self.assertEqual(
                self.client.get('/media/avatars/test-avatar.txt').status_code, 200
            )
            self.assertEqual(
                self.client.get('/media/map-tiles/0/0/0.webp').status_code, 200
            )
        finally:
            avatar.unlink(missing_ok=True)
            tile.unlink(missing_ok=True)


class PzPlayerProfileTests(TestCase):
    def test_page_renders(self):
        user = get_user_model().objects.create_user(username='profilepz', password='x')
        user.user_permissions.add(Permission.objects.get(codename='manage_pz_users'))
        self.client.force_login(user)
        profile = {
            'user': {'username': 'alice', 'role_name': 'user', 'steamid': '7656',
                     'lastConnection': '2026-01-01', 'displayName': 'Alice',
                     'has_password': True, 'ownerid': '', 'googleKey': ''},
            'auth_type': 1, 'auth_type_name': 'Username & password', 'has_2fa': False,
            'warning_points': 2, 'suspicion_points': 0, 'kicks': 1, 'bans_count': 0,
            'notes': 0, 'suspicious_events': 0, 'dupe_items': 0, 'lua_checksum': 0,
            'unauthorized_packets': 0, 'last_update': '2026-01-01',
            'events': [], 'bans': [], 'tickets': [],
        }
        lock = {'locked': False, 'selected': 'servertest', 'active': 'servertest', 'running': True}
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.pz_users.user_profile', return_value=profile), \
             mock.patch('server.pz_map.players', return_value=[]), \
             mock.patch('server.pz_logs.read_tail', side_effect=__import__('server.pz_logs', fromlist=['LogSourceError']).LogSourceError('none')):
            response = self.client.get(reverse('server:pz-player', args=['alice']))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'alice')

    def test_position_matches_by_steamid_when_in_game_name_differs(self):
        user = get_user_model().objects.create_user(username='profilepz3', password='x')
        user.user_permissions.add(Permission.objects.get(codename='manage_pz_users'))
        self.client.force_login(user)
        profile = {
            'user': {'username': 'alice', 'role_name': 'user', 'steamid': '76561198000000000',
                     'lastConnection': '2026-01-01', 'displayName': 'Alice',
                     'has_password': True, 'ownerid': '', 'googleKey': ''},
            'auth_type': 1, 'auth_type_name': 'Username & password', 'has_2fa': False,
            'warning_points': 0, 'suspicion_points': 0, 'kicks': 0, 'bans_count': 0,
            'notes': 0, 'suspicious_events': 0, 'dupe_items': 0, 'lua_checksum': 0,
            'unauthorized_packets': 0, 'last_update': '', 'events': [], 'bans': [], 'tickets': [],
        }
        player = {
            'id': 1, 'username': 'ingame_alice', 'name': 'Alice In Game',
            'steamid': '76561198000000000', 'x': 7500.0, 'y': 6450.0, 'z': 0.0,
            'is_dead': False, 'online': True,
            'position': {'left': 50.0, 'top': 50.0, 'inside': True, 'cell_x': 25.0, 'cell_y': 21.5},
        }
        lock = {'locked': False, 'selected': 'servertest', 'active': 'servertest', 'running': True}
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.pz_users.user_profile', return_value=profile), \
             mock.patch('server.pz_map.players', return_value=[player]), \
             mock.patch('server.pz_logs.read_tail', side_effect=__import__('server.pz_logs', fromlist=['LogSourceError']).LogSourceError('none')):
            response = self.client.get(reverse('server:pz-player', args=['alice']))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '7500, 6450, 0')
        self.assertContains(response, '25,0, 21,5')

    def test_missing_user_404(self):
        user = get_user_model().objects.create_user(username='profilepz2', password='x')
        user.user_permissions.add(Permission.objects.get(codename='manage_pz_users'))
        self.client.force_login(user)
        lock = {'locked': False, 'selected': 'servertest', 'active': 'servertest', 'running': True}
        with mock.patch('server.pz_users.profile_lock', return_value=lock), \
             mock.patch('server.pz_users.user_profile', return_value=None):
            response = self.client.get(reverse('server:pz-player', args=['nobody']))
        self.assertEqual(response.status_code, 404)


class RegistryHistoryTests(TestCase):
    def _write_log(self, directory):
        (directory / 'WorldDictionaryLog.lua').write_text('''
log = log or {};
table.insert(log, {
    -- Time: 2026/01/01 00:00:00
    { type = "info", timeStamp = "2026/01/01 00:00:00", saveWorld = "servertest", worldVersion = 1 },
    { type = "reg_item", fulltype = "Base.A", registeryID = 1, modID = "pz-vanilla", obsolete = false, removed = false, isLoaded = true }
    { type = "reg_item", fulltype = "Base.B", registeryID = 2, modID = "pz-vanilla", obsolete = false, removed = false, isLoaded = true }
    { type = "reg_script", name = "Base.S1", registeryID = 1, version = 1, isLoaded = true }
});
table.insert(log, {
    -- Time: 2026/01/02 00:00:00
    { type = "info", timeStamp = "2026/01/02 00:00:00", saveWorld = "servertest", worldVersion = 2 },
    { type = "reg_item", fulltype = "Base.A", registeryID = 1, modID = "pz-vanilla", obsolete = false, removed = true, isLoaded = true }
    { type = "reg_item", fulltype = "Base.C", registeryID = 3, modID = "MyMod", obsolete = false, removed = false, isLoaded = true }
    { type = "reg_script", name = "Base.S1", registeryID = 1, version = 2, isLoaded = true }
    { type = "reg_script", name = "Base.S2", registeryID = 2, version = 1, isLoaded = true }
});
''', encoding='utf-8')

    def test_diff_between_last_two_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self._write_log(directory)
            with mock.patch('server.pz_map.world_dir', return_value=directory):
                history = pz_mods.registry_history('servertest')
        self.assertTrue(history['available'])
        self.assertEqual(history['latest']['item_count'], 2)
        diff = history['diff']
        self.assertEqual(diff['added_items'], ['Base.C'])
        self.assertEqual(diff['removed_items'], ['Base.B'])
        self.assertEqual([item['name'] for item in diff['changed_items']], ['Base.A'])
        self.assertEqual(diff['added_scripts'], ['Base.S2'])
        self.assertEqual([item['name'] for item in diff['changed_scripts']], ['Base.S1'])
        self.assertEqual(diff['added_mods'], ['MyMod'])

    def test_no_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch('server.pz_map.world_dir', return_value=Path(tmp)):
                history = pz_mods.registry_history()
        self.assertFalse(history['available'])
        self.assertIsNone(history['diff'])


class PzModsTests(TestCase):
    def test_health_reads_installed_and_world_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            content = base / 'content'
            item = content / '111' / 'mods' / 'Alpha'
            item.mkdir(parents=True)
            (item / 'mod.info').write_text('name=Alpha\nid=AlphaMod\nversion=1.0\n')
            world = base / 'world'
            world.mkdir()
            (world / 'WorldDictionaryReadable.lua').write_text(
                '\t{ fulltype = "Alpha.Item", modID = "AlphaMod", '
                'obsolete = false, removed = false }\n'
            )
            with mock.patch('server.pz_config._cache_dir', return_value=base), \
                 mock.patch('server.pz_config.workshop_content_dir', return_value=content), \
                 mock.patch('server.pz_mods.pz_config.load', return_value={
                     'WORKSHOP_IDS': '111', 'MOD_IDS': 'AlphaMod',
                 }), \
                 mock.patch('server.pz_mods.pz_config.profile', return_value={}), \
                 mock.patch('server.pz_map.world_dir', return_value=world), \
                 mock.patch('server.pz_mods.log_health', return_value={
                     'available': True, 'path': '', 'errors': 2, 'warnings': 1,
                     'workshop_updates': 0, 'lua_errors': 0, 'recent_errors': [],
                 }), \
                 mock.patch('server.pz_server.is_running', return_value=False):
                data = pz_mods.health()
        self.assertEqual(data['totals']['installed_items'], 1)
        self.assertEqual(data['totals']['installed_mods'], 1)
        self.assertEqual(data['totals']['world_items'], 1)
        self.assertEqual(data['totals']['missing'], 0)
        self.assertEqual(data['installed'][0]['item_count'], 1)


# ---------------------------------------------------------------------------
# Phase 3: full INI editor, Sandbox editor, content browser, Prometheus
# ---------------------------------------------------------------------------

from . import pz_content, pz_ini_editor, pz_prometheus, pz_sandbox  # noqa: E402


class IniEditorTests(TestCase):
    def test_read_and_write_preserves_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'servertest.ini'
            path.write_text(
                '# comment for PVP\nPVP=true\n\n'
                '# public name\nPublicName=Old\n',
                encoding='utf-8',
            )
            with mock.patch('server.pz_config.server_ini_path', return_value=path):
                options = pz_ini_editor.options()
                pz_ini_editor.write_values({'PVP': 'false', 'PublicName': 'New'})
            text = path.read_text(encoding='utf-8')
        self.assertEqual(len(options), 2)
        self.assertEqual(options[0]['help'], 'comment for PVP')
        self.assertIn('# comment for PVP', text)
        self.assertIn('PVP=false', text)
        self.assertIn('PublicName=New', text)

    def test_self_managed_mods_are_not_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'servertest.ini'
            path.write_text('Mods=A;\nWorkshopItems=1;\n', encoding='utf-8')
            with mock.patch('server.pz_config.server_ini_path', return_value=path):
                pz_ini_editor.write_values(
                    {'Mods': 'B;', 'WorkshopItems': '2;'}, self_managed=True
                )
            text = path.read_text(encoding='utf-8')
        self.assertIn('Mods=A;', text)
        self.assertIn('WorkshopItems=1;', text)

    def test_mods_get_b42_backslash_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'servertest.ini'
            path.write_text('Mods=A;B\nWorkshopItems=1\n', encoding='utf-8')
            with mock.patch('server.pz_config.server_ini_path', return_value=path):
                pz_ini_editor.write_values({'Mods': '\\A;B'})
            text = path.read_text(encoding='utf-8')
        self.assertIn('Mods=\\A;\\B', text)
        self.assertIn('WorkshopItems=1', text)


class AdvancedOptionsViewTests(TestCase):
    def test_welcome_message_uses_rich_editor(self):
        user = get_user_model().objects.create_user(username='advrich', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        self.client.force_login(user)
        option = {
            'key': 'ServerWelcomeMessage',
            'value': 'Welcome!<LINE><RGB:1,0,0>Danger',
            'help': 'Welcome text',
            'kind': 'textarea',
            'row': 1,
        }
        with mock.patch('server.pz_config.load', return_value={}), \
             mock.patch('server.pz_ini_editor.options', return_value=[option]), \
             mock.patch('server.pz_option_help.localize_options', side_effect=lambda opts: opts), \
             mock.patch('server.pz_config.server_ini_path', return_value=Path('/tmp/servertest.ini')):
            response = self.client.get(reverse('server:advanced-options'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-rich-editor')
        self.assertContains(response, 'data-rich-surface')
        self.assertContains(response, 'adv-rich-source')
        self.assertContains(response, 'name="ini_ServerWelcomeMessage"')
        self.assertContains(response, 'Welcome!&lt;LINE&gt;&lt;RGB:1,0,0&gt;Danger')

    def test_welcome_editor_requires_permission(self):
        self.client.force_login(get_user_model().objects.create_user(username='advrich2', password='x'))
        self.assertEqual(self.client.get(reverse('server:advanced-options')).status_code, 403)


class SandboxEditorTests(TestCase):
    def test_read_and_write_nested_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'servertest_SandboxVars.lua'
            path.write_text(
                'SandboxVars = {\n'
                '    VERSION = 6,\n'
                '    -- population\n'
                '    Zombies = 4,\n'
                '    Skills = {\n'
                '        -- axe skill\n'
                '        Axe = 1.0,\n'
                '    },\n'
                '}\n',
                encoding='utf-8',
            )
            with mock.patch('server.pz_sandbox.sandbox_path', return_value=path):
                options = pz_sandbox.options()
                by_key = {item['key']: item for item in options}
                pz_sandbox.write_values({
                    by_key['Zombies']['row']: '6',
                    by_key['Axe']['row']: '2.0',
                })
            text = path.read_text(encoding='utf-8')
        self.assertNotIn('VERSION', [item['key'] for item in options])
        self.assertIn('-- population', text)
        self.assertIn('Zombies = 6,', text)
        self.assertIn('Axe = 2.0,', text)
        self.assertIn('Skills = {', text)


class ContentBrowserTests(TestCase):
    def test_items_and_recipes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            world = base / 'world'
            world.mkdir()
            (world / 'WorldDictionaryReadable.lua').write_text(
                '{\n fulltype = "Base.Axe",\n registryID = 1,\n '
                'modID = "pz-vanilla",\n obsolete = false,\n removed = false,\n}\n'
                '{\n fulltype = "Mod.Thing",\n registryID = 2,\n '
                'modID = "MyMod",\n obsolete = true,\n removed = false,\n}\n',
                encoding='utf-8',
            )
            crafting = base / 'Crafting'
            crafting.mkdir()
            (crafting / 'AllRecipes.txt').write_text(
                'Recipe and Tag reference\n\nAvailable Tags:\n0: tagone\n1: tagtwo\n\n'
                'All Recipes:\n0: MakeAxe\n1: MakeThing\n',
                encoding='utf-8',
            )
            scripts = base / 'scripts'
            scripts.mkdir()
            (scripts / 'recipes.txt').write_text(
                'craftRecipe MakeAxe\n'
                '{\n'
                '    time = 100,\n'
                '    Tags = Cooking;TestTag,\n'
                '    category = Carving,\n'
                '    xpAward = Carving:10,\n'
                '    SkillRequired = Carving:1,\n'
                '    inputs\n'
                '    {\n'
                '        item 1 [Base.Plank] flags[Prop2],\n'
                '    }\n'
                '    outputs\n'
                '    {\n'
                '        item 1 Base.Axe,\n'
                '    }\n'
                '}\n',
                encoding='utf-8',
            )
            with mock.patch('server.pz_map.world_dir', return_value=world), \
                 mock.patch('server.pz_content._recipes_path', return_value=crafting / 'AllRecipes.txt'), \
                 mock.patch('server.pz_content._script_roots', return_value=[scripts]), \
                 mock.patch('server.pz_content.ui_names', return_value={
                     'IGUI_CraftingCategories_Carving': 'Tallar',
                 }), \
                 mock.patch('server.pz_content.item_names', return_value={
                     'Base.Axe': 'Hacha',
                 }):
                pz_content._CACHE.clear()
                items = pz_content.search_items()
                recipes = pz_content.search_recipes()
                filtered = pz_content.search_items('mymod')
                by_tag = pz_content.search_recipes(tag='cooking')
                detail = pz_content.recipe_details()['MakeAxe']
        self.assertEqual(items['total'], 2)
        self.assertEqual(recipes['total'], 2)
        self.assertEqual(recipes['tags'], ['Cooking', 'TestTag'])
        self.assertEqual(filtered['total'], 1)
        self.assertEqual(by_tag['total'], 1)
        self.assertEqual(by_tag['rows'][0]['tags'], ['Cooking', 'TestTag'])
        self.assertEqual(detail['time_seconds'], 100)
        self.assertEqual(detail['category_display'], 'Tallar')
        self.assertEqual(detail['outputs'][0]['display'], 'Hacha')


class PrometheusTests(TestCase):
    SAMPLE = '''
# HELP jvm_memory_used_bytes Used bytes
jvm_memory_used_bytes{area="heap",id="eden"} 1048576
jvm_memory_used_bytes{area="heap",id="old"} 2097152
jvm_memory_max_bytes{area="heap"} 8388608
jvm_gc_collection_seconds_count{gc="g1"} 3
jvm_gc_collection_seconds_sum{gc="g1"} 0.5
jvm_threads_live_threads 42
jvm_classes_loaded_classes 1234
process_cpu_seconds_total 5.5
process_resident_memory_bytes 104857600
players 2
zombies_total 10
fps 100
pz_info{version="42.22.2",checksum="abc"} 1
'''

    def test_parse_and_summary(self):
        with mock.patch('server.pz_prometheus.enabled', return_value=True), \
             mock.patch('server.pz_prometheus.fetch', return_value=self.SAMPLE):
            data = pz_prometheus.summary()
        self.assertTrue(data['ok'])
        self.assertEqual(data['metrics']['heap_used_bytes'], 3145728)
        self.assertEqual(data['metrics']['heap_max_bytes'], 8388608)
        self.assertEqual(data['metrics']['gc_count'], 3)
        self.assertEqual(data['metrics']['threads'], 42)
        self.assertEqual(data['metrics']['players'], 2)
        self.assertEqual(data['pz_info']['version'], '42.22.2')

    def test_disabled(self):
        with mock.patch('server.pz_prometheus.enabled', return_value=False):
            data = pz_prometheus.summary()
        self.assertFalse(data['ok'])
        self.assertEqual(data['error'], 'disabled')


class PrometheusJvmArgsTests(TestCase):
    def test_jvm_args_when_enabled(self):
        values = {'PZ_PROMETHEUS_PORT': '9100', 'PZ_PROMETHEUS_HOST': '0.0.0.0'}

        def fake_setting(key, default=None):
            return values.get(key, default)

        with mock.patch('server.pz_config.load', return_value={}), \
             mock.patch('server.pz_config.app_flag', return_value=True), \
             mock.patch('server.pz_config.app_setting', side_effect=fake_setting):
            args = pz_config.jvm_args()
        self.assertIn('-DprometheusPort=9100', args)
        self.assertIn('-DprometheusHost=0.0.0.0', args)
