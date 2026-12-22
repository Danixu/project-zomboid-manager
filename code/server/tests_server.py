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
from .tests_support import make_perm_user

# ruff: noqa: F401,F403
# Shared test imports; split modules live under server/.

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
        with mock.patch('server.pz_config._cache_dir', return_value=self.cache):
            return pz_config.ensure_profile_secrets(name)

    def test_generate_password_is_strong_and_alphanumeric(self):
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
        from .models import ServerProfile
        with mock.patch('server.pz_config.sys.argv', ['manage.py', 'test']):
            self.assertIsNone(pz_config.ensure_default_profile())
        self.assertFalse(ServerProfile.objects.exists())

    def test_default_profile_created_on_app_startup(self):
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
        errors = pz_config.validate(self._post(ADMINPASSWORD='', RCONPASSWORD=''))
        self.assertIn('ADMINPASSWORD', errors)
        self.assertIn('RCONPASSWORD', errors)

    def test_valid_values_have_no_errors(self):
        self.assertEqual(pz_config.validate(self._post()), {})

    def test_invalid_name_ports_and_memory_are_rejected(self):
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

    def test_backup_schedule_values_are_validated(self):
        errors = pz_config.validate(self._post(
            BACKUPSPERIOD='25',
            BACKUPSCOUNT='0',
        ))
        self.assertIn('BACKUPSPERIOD', errors)
        self.assertIn('BACKUPSCOUNT', errors)
        self.assertNotIn(
            'BACKUPSPERIOD',
            pz_config.validate(self._post(BACKUPSPERIOD='0', BACKUPSCOUNT='300')),
        )
        self.assertNotIn(
            'BACKUPSPERIOD',
            pz_config.validate(self._post(BACKUPSPERIOD='1.5')),
        )

    def test_backup_period_is_converted_between_hours_and_minutes(self):
        self.assertEqual(pz_config.backup_minutes_from_hours('2'), '120')
        self.assertEqual(pz_config.backup_minutes_from_hours('0.5'), '30')
        self.assertEqual(pz_config.backup_minutes_from_hours('1.5'), '90')
        self.assertEqual(pz_config.backup_hours_from_minutes('120'), '2')
        self.assertEqual(pz_config.backup_hours_from_minutes('90'), '1.5')
        self.assertEqual(pz_config.backup_hours_from_minutes('0'), '0')
        with mock.patch.object(pz_config, '_write_profile') as write_profile, \
             mock.patch.object(pz_config, 'write_server_ini') as write_ini, \
             mock.patch.object(pz_config, '_select_only'), \
             mock.patch.object(pz_config, 'ensure_profile_secrets'):
            pz_config.save(self._post(BACKUPSPERIOD='1.5'))
        saved = write_profile.call_args.args[1]
        self.assertEqual(saved['BACKUPSPERIOD'], '90')
        self.assertEqual(
            write_ini.call_args.args[0]['BACKUPSPERIOD'], '90'
        )

    def test_backup_schedule_is_written_to_the_server_ini(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch('server.pz_config._cache_dir', return_value=Path(tmp)):
            pz_config.write_server_ini({
                'BACKUPSONSTART': '1',
                'BACKUPSONVERSIONCHANGE': '0',
                'BACKUPSPERIOD': '60',
                'BACKUPSCOUNT': '7',
            }, servername='test')
            ini = pz_config.read_server_ini('test')
        self.assertEqual(ini['BackupsOnStart'], 'true')
        self.assertEqual(ini['BackupsOnVersionChange'], 'false')
        self.assertEqual(ini['BackupsPeriod'], '60')
        self.assertEqual(ini['BackupsCount'], '7')

    def test_save_raises_validation_error(self):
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
        with mock.patch.object(pz_config, 'list_locales',
                               return_value=['en_US.UTF-8', 'es_ES.UTF-8']), \
             mock.patch.object(pz_config, 'list_pz_languages',
                               return_value=['EN', 'ES', 'DE']):
            options = pz_config.list_locale_options()
        self.assertEqual([o['code'] for o in options], ['EN', 'ES'])
        self.assertEqual([o['value'] for o in options],
                         ['en_US.UTF-8', 'es_ES.UTF-8'])
        self.assertEqual([o['label'] for o in options], ['English', 'Español'])

    def test_argentina_spanish_is_exposed(self):
        with mock.patch.object(
            pz_config, 'list_locales',
            return_value=['en_US.UTF-8', 'es_AR.UTF-8'],
        ), mock.patch.object(
            pz_config, 'list_pz_languages', return_value=['AR', 'EN'],
        ):
            options = pz_config.list_locale_options()
        ar = next(item for item in options if item['code'] == 'AR')
        self.assertEqual(ar['value'], 'es_AR.UTF-8')
        self.assertEqual(ar['label'], 'Español (Argentina)')

    def test_generated_locale_not_shipped_by_pz_is_omitted(self):
        with mock.patch.object(pz_config, 'list_locales',
                               return_value=['en_US.UTF-8', 'fr_FR.UTF-8']), \
             mock.patch.object(pz_config, 'list_pz_languages', return_value=['EN']):
            options = pz_config.list_locale_options()
        self.assertEqual([o['value'] for o in options], ['en_US.UTF-8'])

    def test_falls_back_to_english_when_language_scan_is_empty(self):
        with mock.patch.object(pz_config, 'list_locales', return_value=['en_US.UTF-8']), \
             mock.patch.object(pz_config, 'list_pz_languages', return_value=[]):
            options = pz_config.list_locale_options()
        self.assertEqual([o['value'] for o in options], ['en_US.UTF-8'])

    def test_list_pz_languages_scans_translate_dirs(self):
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
        return make_perm_user(name, 'change_server_status')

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

    def test_ajax_control_returns_json_without_redirect(self):
        self.client.force_login(self._user('ajaxcontrol'))
        with self.subTest('start'):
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

        with self.subTest('stop'):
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

        with self.subTest('restart'):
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
        self.assertEqual(pz_config.normalize_mod_ids('\\A;B;\\A'), ['A', 'B'])
        self.assertEqual(pz_config.format_mod_ids(['A', '\\B']), '\\A;\\B')

    def test_env_uses_b42_prefix(self):
        with mock.patch(
            'server.pz_config.load',
            return_value={'MOD_IDS': 'A;B', 'WORKSHOP_IDS': '1'},
        ):
            env = pz_config.env()
        self.assertEqual(env['MOD_IDS'], '\\A;\\B')
        self.assertEqual(env['WORKSHOP_IDS'], '1')

    def test_write_server_ini_prefixes_every_mod_once(self):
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
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / 'cache'
            (cache / 'Server').mkdir(parents=True)
            (cache / 'Server' / 'servertest.ini').write_text(
                'Mods=\\A;\\B\n', encoding='utf-8',
            )
            with mock.patch('server.pz_config._cache_dir', return_value=cache):
                self.assertEqual(pz_config._from_ini('servertest')['MOD_IDS'], 'A;B')

    def test_remove_mods_matches_legacy_prefixed_ids(self):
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
        self.assertContains(response, 'sse_lifecycle.js')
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
        self.assertContains(response, 'id="cfg-map"')
        self.assertContains(response, 'cfg-section map')
        self.assertContains(response, 'MAP_TILES_MAX_ZOOM')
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



