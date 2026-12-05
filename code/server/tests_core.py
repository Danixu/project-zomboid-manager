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
from django.core.cache import cache as django_cache
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from ProjectZomboidManager.database import build_databases

from . import (
    audit,
    backups,
    dashboard,
    db_backup,
    logging_setup,
    metrics,
    metrics_sampler,
    pz_config,
    pz_content,
    pz_ini_editor,
    pz_logs,
    pz_map,
    pz_mods,
    pz_profiles,
    pz_prometheus,
    pz_sandbox,
    pz_server,
    pz_stats,
    pz_stats_sampler,
    pz_users,
    rcon,
    rcon_config,
    workshop,
)
from .models import AppSetting, AuditLog, PzMetricSample, SystemMetricSample

# ruff: noqa: F401,F403
# Shared test imports; split modules live under server/.

"""Tests for the system-performance metrics feature."""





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
        django_cache.clear()
        self.addCleanup(django_cache.clear)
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
        django_cache.clear()
        self.addCleanup(django_cache.clear)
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
        ), self.assertLogs('server.app_settings', level='WARNING') as logs:
            self.assertEqual(
                pz_config.app_setting('LOGIN_MAX_FAILURES', 'fallback'),
                'fallback',
            )
        self.assertIn('LOGIN_MAX_FAILURES', '\n'.join(logs.output))

    def test_set_app_setting_logs_database_errors_without_raising(self):
        with mock.patch(
            'server.models.AppSetting.objects.get_or_create',
            side_effect=DatabaseError('db down'),
        ), self.assertLogs('server.app_settings', level='ERROR') as logs:
            pz_config.set_app_setting('SOME_KEY', 'value')
        self.assertIn('SOME_KEY', '\n'.join(logs.output))

    def test_selected_profile_falls_back_and_logs_database_errors(self):
        with mock.patch(
            'server.models.ServerProfile.objects.filter',
            side_effect=DatabaseError('db down'),
        ), self.assertLogs('server.pz_config', level='WARNING') as logs:
            self.assertIsNone(pz_config.selected_profile_name())
        self.assertIn('selected server profile', '\n'.join(logs.output))


class StreamViewTests(TestCase):
    def _user(self, name, codename='view_server_status'):
        user = get_user_model().objects.create_user(username=name, password='x')
        user.user_permissions.add(Permission.objects.get(codename=codename))
        return user

    def test_status_stream_emits_event(self):
        self.client.force_login(self._user('stream-status'))
        response = self.client.get(reverse('server:events-status'), {'once': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/event-stream')
        chunk = next(iter(response.streaming_content)).decode()
        self.assertIn('event: status', chunk)
        self.assertIn('pz_running', chunk)

    def test_dashboard_stream_requires_login(self):
        response = self.client.get(reverse('server:events-dashboard'))
        self.assertIn(response.status_code, (302, 403))

    def test_metrics_stream_emits_current_and_history(self):
        self.client.force_login(self._user('stream-metrics'))
        current = mock.Mock(content=b'{"ok": true, "kind": "current"}')
        history = mock.Mock(content=b'{"ok": true, "kind": "history"}')
        with mock.patch('server.stream_views.system_metrics', return_value=current), \
             mock.patch('server.stream_views.system_metrics_history', return_value=history):
            response = self.client.get(reverse('server:events-metrics'), {'once': '1'})
            chunks = b''.join(response.streaming_content).decode()
        self.assertIn('event: current', chunks)
        self.assertIn('event: history', chunks)

    def test_logs_stream_emits_initial_tail(self):
        self.client.force_login(self._user('stream-logs', 'view_server_logs'))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'pz-server.log'
            path.write_text('stream line\n', encoding='utf-8')
            with mock.patch('server.pz_logs.source_file', return_value=path):
                response = self.client.get(
                    reverse('server:logs-stream'),
                    {'source': 'console', 'once': '1'},
                )
                self.assertEqual(response.status_code, 200)
                chunk = next(iter(response.streaming_content)).decode()
        self.assertIn('event: init', chunk)
        self.assertIn('stream line', chunk)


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
        self.assertContains(res, 'rcon-favorites-list')
        self.assertContains(res, 'rcon-history-list')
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



