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

# ruff: noqa: F401,F403
# Shared test imports; split modules live under server/.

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



