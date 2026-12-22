from __future__ import annotations

import importlib
import json
import os
import signal
import sqlite3
import stat
import tempfile
import time
import urllib.error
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

class PzUpdateCheckTests(TestCase):
    def setUp(self):
        from . import pz_updates
        pz_updates._CACHE.clear()
        pz_updates._UPDATE_STATE = {
            'running': False,
            'ok': False,
            'error': '',
            'output': '',
            'started_at': None,
            'finished_at': None,
        }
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

    def test_update_runner_uses_steamcmd_and_updates_state(self):
        from . import pz_updates
        completed = mock.Mock(returncode=0, stdout='Success! App installed', stderr='')
        with mock.patch('server.pz_updates._steamcmd', return_value=Path('/bin/true')), \
             mock.patch('server.pz_config.server_install_dir', return_value=self.install), \
             mock.patch('server.pz_updates.subprocess.run', return_value=completed) as run, \
             self.assertLogs('server.pz_updates', level='INFO') as logs:
            pz_updates._run_update('public')

        command = run.call_args.args[0]
        self.assertIn('+force_install_dir', command)
        self.assertEqual(command[command.index('+force_install_dir') + 1], str(self.install))
        self.assertIn('+app_update', command)
        self.assertIn('380870', command)
        self.assertIn('validate', command)
        state = pz_updates.update_status()
        self.assertFalse(state['running'])
        self.assertTrue(state['ok'])
        self.assertIn('Success! App installed', state['output'])
        joined_logs = '\n'.join(logs.output)
        self.assertIn('Starting PZ server update', joined_logs)
        self.assertIn('Success! App installed', joined_logs)
        self.assertIn('finished successfully', joined_logs)

    def test_update_runner_fails_without_install_dir(self):
        from . import pz_updates
        with mock.patch('server.pz_updates._steamcmd', return_value=Path('/bin/true')), \
             mock.patch('server.pz_config.server_install_dir', return_value=None), \
             mock.patch('server.pz_updates.subprocess.run') as run, \
             self.assertLogs('server.pz_updates', level='ERROR'):
            pz_updates._run_update('public')
        run.assert_not_called()
        state = pz_updates.update_status()
        self.assertFalse(state['running'])
        self.assertFalse(state['ok'])
        self.assertEqual(state['error'], 'install-dir-missing')

    def test_install_update_requires_stopped_server(self):
        user = get_user_model().objects.create_user(username='upd-install', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_config'))
        self.client.force_login(user)
        with mock.patch('server.view_metrics.pz_server.is_running', return_value=True):
            response = self.client.post(reverse('server:pz-status-install-update'))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['error'], 'server-running')

    def test_header_status_includes_update(self):
        user = get_user_model().objects.create_user(username='upd2', password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_server_status'))
        self.client.force_login(user)
        payload = {'ok': True, 'checking': False, 'branch': 'public',
                   'installed': '1', 'published': '2',
                   'update_available': True, 'error': ''}
        app_payload = {'ok': True, 'checking': False, 'current': '2026.12.05',
                       'latest': '2026.12.06', 'update_available': True,
                       'url': 'https://example.test/release', 'error': ''}
        with mock.patch('server.pz_updates.start_check_async'), \
             mock.patch('server.pz_updates.cached_check', return_value=payload), \
             mock.patch('server.app_updates.start_check_async'), \
             mock.patch('server.app_updates.cached_check', return_value=app_payload):
            response = self.client.get(reverse('server:pz-server-status'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['update']['update_available'])
        self.assertTrue(response.json()['app_update']['update_available'])

    def test_server_controls_blocked_while_update_running(self):
        user = get_user_model().objects.create_user(username='upd-controls', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_server_status'))
        self.client.force_login(user)
        with mock.patch('server.pz_updates.update_status', return_value={'running': True}), \
             mock.patch('server.pz_server.start_server_async') as start, \
             mock.patch('server.pz_server.restart_server_async') as restart:
            res_start = self.client.post(
                reverse('server:pz-start'), HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
            res_restart = self.client.post(
                reverse('server:pz-restart'), HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
        self.assertEqual(res_start.json()['level'], 'error')
        self.assertEqual(res_restart.json()['level'], 'error')
        start.assert_not_called()
        restart.assert_not_called()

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


class PreStartUpdateTests(TestCase):
    def test_force_update_runs_steamcmd_with_install_dir(self):
        from . import pz_server
        completed = mock.Mock(returncode=0, stdout='Success!', stderr='')
        with tempfile.TemporaryDirectory() as tmp:
            install = Path(tmp)
            with mock.patch(
                'server.pz_config.load',
                return_value={
                    'FORCEUPDATE': '1',
                    'FORCESTEAMCLIENTSOUPDATE': '0',
                    'STEAMAPPBRANCH': 'pre-release',
                },
            ), mock.patch(
                'server.pz_config.server_install_dir', return_value=install,
            ), mock.patch(
                'server.pz_updates.steamcmd_path',
                return_value=Path('/home/steam/steamcmd/steamcmd.sh'),
            ), mock.patch(
                'server.pz_server.subprocess.run', return_value=completed,
            ) as run, mock.patch(
                'server.pz_updates.invalidate_cache',
            ) as invalidate, mock.patch.dict(
                os.environ, {'STEAMAPPID': ''}, clear=False,
            ), self.assertLogs('server.pz_server', level='INFO') as logs:
                pz_server._apply_pre_start_actions()

        command = run.call_args.args[0]
        self.assertEqual(command[0], '/home/steam/steamcmd/steamcmd.sh')
        self.assertIn('+force_install_dir', command)
        self.assertEqual(
            command[command.index('+force_install_dir') + 1], str(install)
        )
        self.assertIn('+app_update', command)
        self.assertEqual(
            command[command.index('+app_update') + 1], '380870'
        )
        self.assertIn('-beta', command)
        self.assertEqual(
            command[command.index('-beta') + 1], 'pre-release'
        )
        self.assertIn('validate', command)
        self.assertEqual(run.call_args.kwargs['timeout'], 900)
        invalidate.assert_called_once_with()
        joined_logs = '\n'.join(logs.output)
        self.assertIn('Running SteamCMD', joined_logs)
        self.assertIn('Success!', joined_logs)
        self.assertIn('finished successfully', joined_logs)

    def test_force_update_skips_when_disabled(self):
        from . import pz_server
        with mock.patch(
            'server.pz_config.load',
            return_value={
                'FORCEUPDATE': '0',
                'FORCESTEAMCLIENTSOUPDATE': '0',
                'STEAMAPPBRANCH': 'public',
            },
        ), mock.patch('server.pz_server.subprocess.run') as run:
            pz_server._apply_pre_start_actions()
        run.assert_not_called()

    def test_force_update_logs_missing_steamcmd(self):
        from . import pz_server
        with mock.patch(
            'server.pz_config.load',
            return_value={'FORCEUPDATE': '1', 'FORCESTEAMCLIENTSOUPDATE': '0'},
        ), mock.patch(
            'server.pz_config.server_install_dir', return_value=Path('/pz'),
        ), mock.patch(
            'server.pz_updates.steamcmd_path', return_value=None,
        ), mock.patch('server.pz_server.subprocess.run') as run, \
                self.assertLogs('server.pz_server', level='ERROR') as logs:
            pz_server._apply_pre_start_actions()
        run.assert_not_called()
        self.assertIn('SteamCMD was not found', '\n'.join(logs.output))


class AppUpdateCheckTests(TestCase):
    def setUp(self):
        from . import app_updates
        app_updates._CACHE = None
        app_updates._CHECKING = False

    def test_version_format_and_comparison(self):
        from . import app_updates
        self.assertEqual(app_updates._format_version('V20261206'), '2026.12.06')
        self.assertEqual(app_updates._format_version('2026.12.06'), '2026.12.06')
        self.assertGreater(
            app_updates._version_key('V20261207'),
            app_updates._version_key('2026.12.06'),
        )

    def test_release_update_available(self):
        from . import app_updates
        release = {
            'tag_name': 'V20261207',
            'html_url': 'https://github.com/Danixu/project-zomboid-manager/releases/tag/V20261207',
        }
        with mock.patch.object(app_updates, 'APP_VERSION', '2026.12.06'), \
             mock.patch.object(app_updates, '_get_json', return_value=release):
            result = app_updates.check()
        self.assertTrue(result['ok'])
        self.assertEqual(result['current'], '2026.12.06')
        self.assertEqual(result['latest'], '2026.12.07')
        self.assertTrue(result['update_available'])
        self.assertIn('V20261207', result['url'])

    def test_falls_back_to_tags_without_release(self):
        from . import app_updates
        not_found = urllib.error.HTTPError(
            app_updates.RELEASES_API, 404, 'Not Found', None, None,
        )
        tags = [{'name': 'v20261204'}, {'name': 'V20261206'}, {'name': 'v20261205'}]
        with mock.patch.object(app_updates, 'APP_VERSION', '2026.12.06'), \
             mock.patch.object(app_updates, '_get_json', side_effect=[not_found, tags]):
            result = app_updates.check()
        self.assertTrue(result['ok'])
        self.assertEqual(result['latest'], '2026.12.06')
        self.assertFalse(result['update_available'])
        self.assertIn('V20261206', result['url'])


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

    def test_map_page_renders_enhanced_controls(self):
        user = get_user_model().objects.create_user(username='map-ui', password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_live_map'))
        self.client.force_login(user)
        with mock.patch('server.pz_map.map_name', return_value='Muldraugh, KY'), \
             mock.patch('server.pz_map.map_image_path', return_value=None):
            response = self.client.get(reverse('server:pz-map'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'pz-map-minimap')
        self.assertContains(response, 'pz-map-search')
        self.assertContains(response, 'pz-map-vehicle-labels')
        self.assertContains(response, 'pz-map-measure')
        self.assertContains(response, 'pz-map-measure-hint')
        self.assertContains(response, 'pz-map-export-png')
        self.assertContains(response, 'data-legend="in_meta"')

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

    def test_tile_pyramid_generation(self):
        from PIL import Image

        from . import pz_tiles

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'worldmap.png'
            Image.new('RGB', (600, 400), (10, 20, 30)).save(source)
            tiles = Path(tmp) / 'tiles'
            with override_settings(
                MAP_TILES_DIR=tiles,
                MAP_TILES_MAX_WIDTH=512,
                MAP_TILES_TILE_SIZE=256,
            ):
                name = 'Muldraugh, KY'
                version = pz_tiles._version_key(name, source, None)
                pz_tiles._generate(name, source, None, version)
                manifest = pz_tiles.manifest(name, version)
                key = pz_tiles.map_key(name)
                tile = pz_tiles.tile_path(
                    key, version, manifest['max_level'], 0, 0,
                )
                tile_x = pz_tiles.tile_path(
                    key, version, manifest['max_level'], 1, 0,
                )
                current = pz_tiles.current_version(name)

        self.assertEqual(current, version)
        self.assertGreaterEqual(manifest['max_level'], 1)
        self.assertTrue(tile is not None)
        self.assertTrue(tile_x is not None)

    def test_configured_maps_covers_all_profiles(self):
        from . import pz_tiles

        def ini(profile):
            return {'Map': 'Muldraugh, KY' if profile == 'p1' else 'Raven Creek'}

        with mock.patch('server.pz_map.map_name', return_value='Muldraugh, KY'), \
             mock.patch('server.pz_config.list_server_inis', return_value=['p1', 'p2']), \
             mock.patch('server.pz_config.read_server_ini', side_effect=ini), \
             mock.patch('server.pz_map.map_image_path', return_value=Path('/tmp/worldmap.png')):
            maps = pz_tiles.configured_maps()
        self.assertEqual(maps, ['Muldraugh, KY', 'Raven Creek'])

    def test_generate_map_tiles_command(self):
        from . import pz_tiles

        result = {'map': 'Muldraugh, KY', 'status': 'ready', 'version': 'v1', 'error': ''}
        with mock.patch('server.pz_tiles.configured_maps', return_value=['Muldraugh, KY']), \
             mock.patch('server.pz_tiles.generate_sync', return_value=[result]) as generate:
            call_command('generate_map_tiles', '--map', 'Muldraugh, KY', verbosity=0)
        generate.assert_called_once_with(['Muldraugh, KY'], force=False)

    def test_tile_endpoint_serves_immutable_tile(self):
        user = get_user_model().objects.create_user(username='maptile', password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_live_map'))
        self.client.force_login(user)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'maps' / 'abcdef012345' / 'version' / '1' / '0'
            path.mkdir(parents=True)
            (path / '0.webp').write_bytes(b'webp')
            with override_settings(MAP_TILES_DIR=Path(tmp)):
                response = self.client.get(reverse(
                    'server:pz-map-tile',
                    args=['abcdef012345', 'version', 1, 0, 0],
                ))
        self.assertEqual(response.status_code, 200)
        self.assertIn('immutable', response['Cache-Control'])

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

    def test_map_preview_widths_and_immutable_cache(self):
        user = get_user_model().objects.create_user(username='mapprev', password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_live_map'))
        self.client.force_login(user)
        with tempfile.TemporaryDirectory() as tmp:
            preview = Path(tmp) / 'preview.webp'
            preview.write_bytes(b'webp')
            with mock.patch('server.pz_map.preview_path', return_value=preview) as path:
                response = self.client.get(reverse('server:pz-map-image'))
                self.assertEqual(response.status_code, 200)
                path.assert_called_with(max_width=768)
                self.assertIn('immutable', response['Cache-Control'])
                self.client.get(reverse('server:pz-map-image'), {'w': '9999'})
                path.assert_called_with(max_width=768)

    def test_map_data_supports_etag(self):
        user = get_user_model().objects.create_user(username='mapetag', password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_live_map'))
        self.client.force_login(user)
        data = {
            'map_name': 'Muldraugh, KY', 'map_available': False,
            'image_size': None, 'bounds': {},
            'players': [], 'player_count': 0, 'vehicles': [],
            'vehicle_count': 0, 'vehicles_truncated': False,
            'running': False, 'servername': 'servertest',
        }
        with mock.patch('server.pz_map.snapshot', return_value=data), \
             mock.patch('server.pz_map.map_image_path', return_value=None):
            first = self.client.get(reverse('server:pz-map-data'))
            etag = first['ETag']
            second = self.client.get(
                reverse('server:pz-map-data'),
                HTTP_IF_NONE_MATCH=etag,
            )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 304)

    def test_map_image_is_emitted_before_ajax_data(self):
        user = get_user_model().objects.create_user(username='mapimg', password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_server_status'))
        user.user_permissions.add(Permission.objects.get(codename='view_live_map'))
        self.client.force_login(user)
        with mock.patch('server.pz_map.map_image_path', return_value=Path('/tmp/worldmap.png')):
            response = self.client.get(reverse('server:pz-map'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'src="/pz-map/image/?v=0-webp&w=768"')

    def test_map_requires_live_map_permission(self):
        user = get_user_model().objects.create_user(username='map2', password='x')
        user.user_permissions.add(Permission.objects.get(codename='view_server_status'))
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('server:pz-map')).status_code, 403)
        self.assertEqual(self.client.get(reverse('server:pz-map-data')).status_code, 403)
        self.assertEqual(self.client.get(reverse('server:pz-map-image')).status_code, 403)


class StorageSetupTests(TestCase):
    def test_creates_media_directories(self):
        from . import storage_setup

        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / 'media'
            with override_settings(
                MEDIA_ROOT=media,
                MAP_TILES_DIR=media / 'map-tiles',
            ):
                created = storage_setup.ensure_directories()

            expected = [
                media,
                media / 'avatars',
                media / 'map-previews',
                media / 'map-tiles',
                media / 'map-tiles' / 'maps',
            ]
            self.assertEqual(created, expected)
            for directory in expected:
                self.assertTrue(directory.is_dir())

    def test_read_only_media_does_not_raise(self):
        from . import storage_setup

        with tempfile.TemporaryDirectory() as tmp, \
             override_settings(
                 MEDIA_ROOT=Path(tmp) / 'media',
                 MAP_TILES_DIR=Path(tmp) / 'map-tiles',
             ), \
             mock.patch('pathlib.Path.mkdir', side_effect=PermissionError), \
             self.assertLogs('server.storage_setup', level='WARNING'):
            self.assertEqual(storage_setup.ensure_directories(), [])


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
