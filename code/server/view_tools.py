from __future__ import annotations

import hashlib
import json
import logging
import re
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.db import DatabaseError
from django.http import (
    FileResponse,
    Http404,
    HttpResponseNotModified,
    JsonResponse,
)
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from . import audit, pz_server
from .models import UserProfile

logger = logging.getLogger(__name__)

# Login / logout are handled by django.contrib.auth.views.LoginView /
# LogoutView (see server/urls.py).

# ruff: noqa: F401

PZ_MAP_PERM = 'server.view_live_map'
PZ_STATUS_PERM = 'server.view_server_status'

# --- RCON console ------------------------------------------------------
# Special permission `server.use_rcon`. Speaks Source RCON to the local PZ
# server (server.rcon). RCON password is NEVER sent to the client.

RCON_PERM = 'server.use_rcon'
RCON_MAX_COMMAND_LEN = 2048


@login_required
@permission_required(RCON_PERM, raise_exception=True)
def rcon_console(request):
    """RCON console page (full-height, like Server Logs)."""
    from . import rcon_config

    try:
        from . import pz_server
        cfg = rcon_config.resolve_rcon_config(servername=pz_server.active_server_name()).safe_dict()
    except Exception:  # noqa: BLE001
        logger.warning('Could not resolve RCON config for the console', exc_info=True)
        cfg = {'host': '127.0.0.1', 'port': 27015, 'endpoint': '127.0.0.1:27015', 'rcon_enabled': False}
    return render(request, 'server/rcon.html', {'rcon': cfg})


@login_required
@permission_required(RCON_PERM, raise_exception=True)
def rcon_status(request):
    """Live RCON/PZ status. GET. Never returns the password."""
    from . import rcon_config

    cfg = rcon_config.resolve_rcon_config(servername=pz_server.active_server_name())
    data = cfg.safe_dict()
    data['pz_running'] = pz_server.is_running()
    data['pz_starting'] = pz_server.is_starting()
    data['pz_stopping'] = pz_server.is_stopping()

    # Probe an actual RCON login when PZ is up + RCON configured.
    data['connected'] = False
    data['error'] = None
    if data['pz_running'] and cfg.rcon_enabled:
        try:
            from . import rcon

            with rcon.RconClient(cfg.host, cfg.port, cfg.password, timeout=cfg.timeout) as client:
                client.authenticate()
            data['connected'] = True
        except Exception as exc:  # noqa: BLE001
            data['error'] = str(exc)
    return JsonResponse(data)


@login_required
@permission_required(RCON_PERM, raise_exception=True)
@require_POST
def rcon_exec(request):
    """Run one RCON command. POST (CSRF) + `server.use_rcon`. JSON result.

    `command` -> `{ok, command, output}` or `{ok:false, error}`. The RCON
    password is never exposed. Only a single command line is sent.
    """
    from . import rcon, rcon_config

    command = (request.POST.get('command') or '').replace('\x00', '').strip()
    if not command:
        return JsonResponse({'ok': False, 'error': _('Empty command.')}, status=400)
    if len(command) > RCON_MAX_COMMAND_LEN:
        return JsonResponse({'ok': False, 'error': _('Command too long.')}, status=400)

    cfg = rcon_config.resolve_rcon_config(servername=pz_server.active_server_name())
    if not pz_server.is_running():
        return JsonResponse({'ok': False, 'error': _('Project Zomboid server is not running.')}, status=409)
    if not cfg.rcon_enabled:
        return JsonResponse(
            {'ok': False, 'error': _('RCON is not enabled: set an RCON password in the server config.')},
            status=400,
        )

    try:
        output = rcon.rcon_execute(cfg.host, cfg.port, cfg.password, command, timeout=cfg.timeout)
    except rcon.RconAuthError:
        return JsonResponse({'ok': False, 'error': _('RCON authentication failed.')}, status=401)
    except rcon.RconError as exc:
        detail = str(exc).lower()
        if 'connection refused' in detail:
            message = _('Connection refused: is Project Zomboid running and is RCONPort correct?')
        elif 'timed out' in detail:
            message = _('Timed out connecting to RCON.')
        elif 'not connected' in detail:
            message = _('RCON is not connected.')
        else:
            logger.warning('RCON command failed: %s', exc)
            message = _('RCON error.')
        return JsonResponse({'ok': False, 'error': message}, status=502)
    except Exception:  # noqa: BLE001
        logger.exception('RCON command failed')
        return JsonResponse({'ok': False, 'error': _('RCON error.')}, status=500)

    return JsonResponse({'ok': True, 'command': command, 'output': output})


# --- Project Zomboid user management -----------------------------------
# Special permission `server.manage_pz_users`. State from PZ SQLite
# (read-only); mutations via RCON (server.rcon). Locked unless the app-
# selected "Server name" (SERVERNAME) == the running PZ `-servername`.

PZU_PERM = 'server.manage_pz_users'


@login_required
@permission_required(PZU_PERM, raise_exception=True)
def pz_users_page(request):
    """PZ user-management page (menu)."""
    return render(request, 'server/pz_users.html')


@login_required
@permission_required(PZU_PERM, raise_exception=True)
def pz_users_data(request):
    """Current lock + read-only users/roles/bans from PZ SQLite. GET."""
    from . import pz_steam, pz_users

    lock = pz_users.user_management_lock()
    servername = lock['active'] or lock['selected']
    data = {
        'lock': lock, 'users': [], 'roles': [], 'bans': None,
        'allowed_steamids': [], 'role_matrix': None, 'steam': {},
        'steam_configured': pz_steam.configured(),
        'access_levels': list(pz_users.ACCESS_LEVELS), 'error': None,
        'transport': (lock.get('rcon') or {}).get('transport', ''),
    }
    if lock['locked']:
        return JsonResponse(data)
    try:
        data['users'] = pz_users.list_users(servername=servername)
        data['roles'] = pz_users.list_roles(servername=servername)
        data['bans'] = pz_users.list_bans(servername=servername)
        data['allowed_steamids'] = pz_users.list_allowed_steamids(servername=servername)
        data['role_matrix'] = pz_users.role_matrix(servername=servername)
        data['steam'] = pz_steam.lookup_many([
            user.get('steamid') for user in data['users']
        ])
    except pz_users.PzDbError as exc:
        data['error'] = str(exc)
    return JsonResponse(data)


@login_required
@permission_required(PZU_PERM, raise_exception=True)
@require_POST
def pz_user_action(request):
    """Apply a user-management action via RCON or the console FIFO.

    POST (CSRF), re-checks the profile lock. Never writes PZ SQLite; PZ
    applies + persists. Passwords are not echoed.
    """
    from . import pz_users

    # Re-evaluate lock server-side (never trust client state).
    lock = pz_users.user_management_lock()
    if lock['locked']:
        reason = lock.get('reason') or ''
        if reason == 'rcon-not-ready':
            message = _('RCON is not ready yet. Wait for the server to finish starting; this page will unlock automatically.')
        elif reason == 'rcon-auth':
            message = _('RCON authentication failed. Check the RCON password.')
        elif reason == 'console-unavailable':
            message = _('RCON is disabled and the PZ console is unavailable.')
        else:
            message = _('User management is locked: server profile changed; restart the server.')
        return JsonResponse({'ok': False, 'locked': True, 'lock': lock,
                             'error': message}, status=403)
    servername = lock['active'] or lock['selected']

    action = (request.POST.get('action') or '').strip()
    try:
        valid_roles = [r['name'] for r in pz_users.list_roles(servername=servername)] or list(pz_users.ACCESS_LEVELS)
    except pz_users.PzDbError:
        valid_roles = list(pz_users.ACCESS_LEVELS)

    try:
        command = pz_users.build_rcon_command(
            action,
            username=(request.POST.get('username') or '').strip() or None,
            password=request.POST.get('password') or None,
            role=(request.POST.get('role') or '').strip() or None,
            reason=(request.POST.get('reason') or '').strip() or None,
            steamid=(request.POST.get('steamid') or '').strip() or None,
            ip=(request.POST.get('ip') or '').strip() or None,
            ban_ip=request.POST.get('ban_ip') in ('1', 'on', 'true', 'True'),
            valid_roles=valid_roles,
        )
    except ValueError as exc:
        logger.warning('Invalid PZ user action: %s', exc)
        return JsonResponse({'ok': False, 'error': _('Invalid user-management request.')}, status=400)

    if not lock['running']:
        return JsonResponse({'ok': False, 'error': _('Project Zomboid server is not running.')}, status=409)

    try:
        result = pz_users.execute_command(command, servername=servername)
    except pz_users.PzUserCommandError as exc:
        status = {'auth': 401, 'rcon': 502}.get(exc.kind, 400)
        if exc.kind == 'auth':
            message = _('RCON authentication failed.')
        elif exc.kind == 'rcon':
            message = _('RCON error.')
        else:
            message = _('RCON is not enabled and the PZ console is unavailable. Set an RCON password or restart PZ from the manager.')
        logger.warning('Could not apply PZ user action: %s', exc)
        return JsonResponse({'ok': False, 'error': message}, status=status)

    # Re-read state from PZ SQLite (PZ has applied + persisted; small race tolerated).
    try:
        users = pz_users.list_users(servername=servername)
    except pz_users.PzDbError:
        users = None
    try:
        bans = pz_users.list_bans(servername=servername)
    except pz_users.PzDbError:
        bans = None
    try:
        allowed_steamids = pz_users.list_allowed_steamids(servername=servername)
    except pz_users.PzDbError:
        allowed_steamids = None
    # NOTE: `command` is intentionally NOT returned (adduser/setpassword carry secrets).
    return JsonResponse({
        'ok': True, 'action': action, 'output': result['output'],
        'transport': result['transport'], 'confirmed': result['confirmed'],
        'users': users, 'bans': bans, 'allowed_steamids': allowed_steamids,
        'lock': lock,
    })


# --- Content browser: items and recipes --------------------------------

@login_required
@permission_required(PZ_STATUS_PERM, raise_exception=True)
def pz_content(request):
    from . import pz_content as pz_content_module

    return render(request, 'server/pz_content.html', {
        'stats': pz_content_module.stats(),
    })


@login_required
@permission_required(PZ_STATUS_PERM, raise_exception=True)
def pz_content_data(request):
    from . import pz_content as pz_content_module

    kind = (request.GET.get('kind') or 'items').strip().lower()
    query = (request.GET.get('q') or '').strip()
    tag = (request.GET.get('tag') or '').strip()
    try:
        limit = int(request.GET.get('limit', 100))
    except (TypeError, ValueError):
        limit = 100
    try:
        offset = int(request.GET.get('offset', 0))
    except (TypeError, ValueError):
        offset = 0
    if kind == 'recipes':
        payload = pz_content_module.search_recipes(
            query, limit=limit, offset=offset, tag=tag
        )
    else:
        payload = pz_content_module.search_items(query, limit=limit, offset=offset)
    return JsonResponse({'ok': True, **payload})


# --- Live world map -----------------------------------------------------

@login_required
@permission_required(PZ_MAP_PERM, raise_exception=True)
def pz_map(request):
    """Live player/vehicle map."""
    from . import pz_map as pz_map_module

    name = pz_map_module.map_name()
    source = pz_map_module.map_image_path(name)
    try:
        image_mtime = f'{int(source.stat().st_mtime)}-webp' if source else '0-webp'
    except OSError:
        image_mtime = '0-webp'
    return render(request, 'server/pz_map.html', {
        'map_name': name,
        'image_available': source is not None,
        'image_mtime': image_mtime,
        'can_manage_users': request.user.has_perm(PZU_PERM),
    })


@login_required
@permission_required(PZ_MAP_PERM, raise_exception=True)
def pz_map_data(request):
    """JSON snapshot of player/vehicle positions and map metadata."""
    from . import pz_map as pz_map_module

    data = pz_map_module.snapshot()
    source = pz_map_module.map_image_path(data['map_name'])
    try:
        mtime = f'{int(source.stat().st_mtime)}-webp' if source else '0-webp'
    except OSError:
        mtime = '0-webp'
    from . import pz_tiles

    tile_state = pz_tiles.status(data['map_name'])
    data['tiles'] = {
        **tile_state,
        'tile_size': pz_tiles.tile_size(),
        'max_zoom': pz_tiles.max_zoom(),
        'base_url': reverse('server:pz-map-tiles-status'),
        'manifest': pz_tiles.manifest(
            data['map_name'], tile_state.get('version')
        ),
    }
    data['image_url'] = reverse('server:pz-map-image')
    data['image_mtime'] = mtime
    payload = json.dumps(data, sort_keys=True, default=str)
    etag = '"' + hashlib.sha1(payload.encode('utf-8')).hexdigest() + '"'
    if request.headers.get('If-None-Match') == etag:
        response = HttpResponseNotModified()
        response['ETag'] = etag
        response['Cache-Control'] = 'private, max-age=2'
        return response
    response = JsonResponse(data, json_dumps_params={'sort_keys': True})
    response['ETag'] = etag
    response['Cache-Control'] = 'private, max-age=2'
    return response


@login_required
@permission_required(PZ_MAP_PERM, raise_exception=True)
def pz_map_image(request):
    """Cached WebP preview of the configured map (generated on first use)."""
    from . import pz_map as pz_map_module

    width = pz_map_module.preview_width(request.GET.get('w'))
    path = pz_map_module.preview_path(max_width=width)
    if path is None:
        raise Http404(_('Map preview not available.'))
    try:
        handle = open(path, 'rb')
    except OSError:
        raise Http404(_('Map preview not available.'))
    response = FileResponse(handle, content_type='image/webp')
    # The URL carries the map version and the width, so the content is immutable.
    response['Cache-Control'] = 'public, max-age=315360000, immutable'
    return response


@login_required
@permission_required(PZ_MAP_PERM, raise_exception=True)
def pz_map_tiles_status(request):
    """Current map tile generation state and manifest."""
    from . import pz_map as pz_map_module
    from . import pz_tiles

    name = (request.GET.get('map') or pz_map_module.map_name()).strip()
    state = pz_tiles.status(name)
    return JsonResponse({
        **state,
        'tile_size': pz_tiles.tile_size(),
        'max_zoom': pz_tiles.max_zoom(),
        'manifest': pz_tiles.manifest(name, state.get('version')),
        'maps': pz_tiles.configured_maps(),
    })


@login_required
@permission_required(PZ_MAP_PERM, raise_exception=True)
def pz_map_tile(request, key: str, version: str, z: int, x: int, y: int):
    """Serve one immutable WebP tile."""
    from . import pz_tiles

    path = pz_tiles.tile_path(key, version, z, x, y)
    if path is None:
        raise Http404(_('Map tile not found.'))
    try:
        handle = open(path, 'rb')
    except OSError:
        raise Http404(_('Map tile not found.'))
    response = FileResponse(handle, content_type='image/webp')
    response['Cache-Control'] = 'public, max-age=315360000, immutable'
    return response


# --- PZ moderation / anti-cheat ----------------------------------------

@login_required
@permission_required(PZU_PERM, raise_exception=True)
def pz_moderation(request):
    """Read-only moderation, anti-cheat history and help tickets."""
    from . import pz_users

    lock = pz_users.profile_lock()
    servername = lock['active'] or lock['selected']
    summary = tickets = bans = None
    error = None
    try:
        summary = pz_users.moderation_summary(servername=servername)
        tickets = pz_users.list_tickets(servername=servername)
        bans = pz_users.list_bans(servername=servername)
    except pz_users.PzDbError as exc:
        error = str(exc)

    if request.GET.get('refreshed'):
        if error:
            messages.error(
                request,
                _('Could not refresh moderation: %(error)s') % {'error': error},
            )
        else:
            messages.success(request, _('Moderation refreshed.'))

    if summary:
        labels = {
            'AdminLog': _('Admin note'),
            'Kicked': _('Kicked'),
            'Banned': _('Banned'),
            'DupeItem': _('Duplicated item'),
            'LuaChecksum': _('Lua checksum'),
            'WarningPoint': _('Warning point'),
            'UnauthorizedPacket': _('Unauthorized packet'),
            'SuspiciousActivity': _('Suspicious activity'),
        }
        for event in summary['events']:
            event['type_label'] = labels.get(event['type'], event['type'] or '—')
    return render(request, 'server/pz_moderation.html', {
        'lock': lock,
        'servername': servername,
        'summary': summary,
        'tickets': tickets,
        'bans': bans,
        'error': error,
    })


# --- Single PZ player profile ------------------------------------------

@login_required
@permission_required(PZU_PERM, raise_exception=True)
def pz_player(request, username: str):
    """Read-only profile for one PZ whitelist user."""
    from . import pz_logs, pz_map, pz_steam, pz_users

    lock = pz_users.profile_lock()
    servername = lock['active'] or lock['selected']
    try:
        profile = pz_users.user_profile(username, servername=servername)
    except pz_users.PzDbError:
        raise Http404(_('Project Zomboid user not found.'))
    if profile is None:
        raise Http404(_('Project Zomboid user not found.'))

    profile_steamid = str((profile.get('user') or {}).get('steamid') or '').strip()
    steam = pz_steam.lookup(profile_steamid) if profile_steamid else {}
    player = next(
        (
            p for p in pz_map.players(servername)
            if (p.get('username') or '').casefold() == username.casefold()
            or (p.get('name') or '').casefold() == username.casefold()
            or (profile_steamid and (p.get('steamid') or '') == profile_steamid)
        ),
        None,
    )
    if player is not None:
        player['position'] = pz_map._percent(
            player['x'], player['y'], pz_map.map_bounds(pz_map.map_name(servername))
        )
    perk_lines = []
    try:
        _total, lines = pz_logs.read_tail('perk', 5000)
        wanted = f'[{username}]'.casefold()
        perk_lines = [
            line for line in lines
            if wanted in line.casefold()
        ][-100:]
    except pz_logs.LogSourceError:
        pass

    auth_labels = {
        1: _('Username & password'),
        2: _('Google Auth'),
        3: _('Two-factor'),
    }
    type_labels = {
        'AdminLog': _('Admin note'),
        'Kicked': _('Kicked'),
        'Banned': _('Banned'),
        'DupeItem': _('Duplicated item'),
        'LuaChecksum': _('Lua checksum'),
        'WarningPoint': _('Warning point'),
        'UnauthorizedPacket': _('Unauthorized packet'),
        'SuspiciousActivity': _('Suspicious activity'),
    }
    for event in profile['events']:
        event['type_label'] = type_labels.get(event['type'], event['type'] or '—')
    for ban in profile['bans']:
        ban['kind_label'] = {
            'user': _('User'), 'steamid': 'SteamID', 'ip': 'IP',
        }.get(ban.get('kind'), ban.get('kind') or '—')
    return render(request, 'server/pz_player.html', {
        'profile': profile,
        'user': profile['user'],
        'auth_label': auth_labels.get(profile['auth_type'], profile['auth_type_name']),
        'player': player,
        'perk_lines': perk_lines,
        'steam': steam,
        'lock': lock,
        'servername': servername,
        'can_view_map': request.user.has_perm(PZ_MAP_PERM),
    })


# --- Mod health ---------------------------------------------------------

@login_required
@permission_required('server.change_server_config', raise_exception=True)
def pz_mods(request):
    """Configured vs installed mods, world item registry and log health."""
    from . import pz_mods as pz_mods_module

    data = pz_mods_module.health()
    return render(request, 'server/pz_mods.html', {'mods': data})


@login_required
@permission_required('server.change_server_config', raise_exception=True)
@require_POST
def pz_mods_check(request):
    from . import pz_stats

    try:
        pz_stats.check_mods_update()
    except pz_stats.PzStatsError as exc:
        message = {
            'offline': _('Project Zomboid server is not running.'),
            'disabled': _('RCON is disabled.'),
            'auth': _('RCON authentication failed.'),
            'rcon': _('RCON error.'),
        }.get(exc.kind, _('RCON error.'))
        messages.error(request, message)
    else:
        messages.success(
            request,
            _('Mod update check started. The result is written to the Chat/Diagnostics logs.'),
        )
    return redirect(reverse('server:pz-mods'))


# --- Steam Workshop search ------------------------------------------------
# Search by name/ID, download an item with SteamCMD to read mod.info, and
# append the Workshop/mod IDs to the selected profile. Permission: the same
# as editing the server configuration.

WORKSHOP_PERM = 'server.change_server_config'


def _split_ids(value: str) -> list[str]:
    # Accept both legacy (`Mod`) and B42 (`\Mod`) entries.
    return [
        item.strip().lstrip('\\')
        for item in (value or '').split(';')
        if item.strip()
    ]


def _merged_ids(*values: str) -> list[str]:
    out: list[str] = []
    for value in values:
        for item in _split_ids(value):
            if item not in out:
                out.append(item)
    return out


@login_required
@permission_required(WORKSHOP_PERM, raise_exception=True)
def workshop_page(request):
    from . import pz_config

    servername = pz_config.selected_profile_name()
    cfg = pz_config.load(servername)
    profile = pz_config.profile(servername) if servername else {}
    return render(request, 'server/workshop.html', {
        'servername': servername,
        'workshop_ids': _merged_ids(
            cfg.get('WORKSHOP_IDS', ''), profile.get('WORKSHOP_IDS', '')
        ),
        'mod_ids': _merged_ids(
            cfg.get('MOD_IDS', ''), profile.get('MOD_IDS', '')
        ),
        'self_managed': str(cfg.get('SELF_MANAGED_MODS') or '').lower() in ('1', 'true'),
    })


@login_required
@permission_required(WORKSHOP_PERM, raise_exception=True)
def workshop_search(request):
    from . import workshop

    query = (request.GET.get('q') or '').strip()
    if not query:
        return JsonResponse(
            {'ok': False, 'error': _('Enter a name, Workshop ID or URL.')},
            status=400,
        )
    try:
        result = workshop.search(query)
    except workshop.WorkshopError as exc:
        logger.warning('Workshop search failed: %s', exc)
        return JsonResponse({'ok': False, 'error': _('Could not reach the Steam Workshop.')}, status=502)
    except Exception:  # noqa: BLE001 - network/parse errors become a UI message
        logger.exception('Workshop search failed')
        return JsonResponse(
            {'ok': False, 'error': _('Workshop search failed.')}, status=502
        )
    return JsonResponse({'ok': True, **result})


@login_required
@permission_required(WORKSHOP_PERM, raise_exception=True)
@require_POST
def workshop_download(request):
    from . import workshop

    item_id = (request.POST.get('id') or '').strip()
    if not item_id.isdigit():
        return JsonResponse({'ok': False, 'error': _('Invalid Workshop ID.')}, status=400)
    try:
        result = workshop.download_and_inspect(item_id)
    except workshop.WorkshopError as exc:
        logger.warning('Workshop download failed: %s', exc)
        return JsonResponse(
            {'ok': False, 'error': _('Could not download the Workshop item. Check SteamCMD and the network, then try again.')},
            status=502,
        )
    except Exception:  # noqa: BLE001
        logger.exception('Workshop download failed')
        return JsonResponse(
            {'ok': False, 'error': _('Workshop download failed.')}, status=502
        )
    return JsonResponse({'ok': True, **result})


def _workshop_post_ids(request):
    """Validate the Workshop ID + mod IDs posted by the Workshop page."""
    item_id = (request.POST.get('id') or '').strip()
    if not item_id.isdigit():
        return None, None, JsonResponse(
            {'ok': False, 'error': _('Invalid Workshop ID.')}, status=400
        )
    raw_mods = (request.POST.get('mod_ids') or '').replace(',', ';')
    mod_ids = [item.strip() for item in raw_mods.split(';') if item.strip()]
    if any(not re.fullmatch(r'[A-Za-z0-9_. -]+', item) for item in mod_ids):
        return None, None, JsonResponse(
            {'ok': False, 'error': _('Invalid mod ID.')}, status=400
        )
    return item_id, mod_ids, None


def _self_managed_response():
    return JsonResponse(
        {'ok': False, 'error': _('Self-managed mods is enabled; disable it to manage Workshop items from the app.')},
        status=409,
    )


@login_required
@permission_required(WORKSHOP_PERM, raise_exception=True)
@require_POST
def workshop_add(request):
    from . import pz_config

    item_id, mod_ids, error = _workshop_post_ids(request)
    if error is not None:
        return error
    try:
        result = pz_config.add_mods([item_id], mod_ids)
    except ValueError:
        return _self_managed_response()
    except Exception:  # noqa: BLE001
        logger.exception('Could not add Workshop item')
        return JsonResponse(
            {'ok': False, 'error': _('Could not save the mod list.')}, status=500
        )
    return JsonResponse({'ok': True, **result})


@login_required
@permission_required(WORKSHOP_PERM, raise_exception=True)
@require_POST
def workshop_remove(request):
    from . import pz_config

    item_id, mod_ids, error = _workshop_post_ids(request)
    if error is not None:
        return error
    try:
        result = pz_config.remove_mods([item_id], mod_ids)
    except ValueError:
        return _self_managed_response()
    except Exception:  # noqa: BLE001
        logger.exception('Could not remove Workshop item')
        return JsonResponse(
            {'ok': False, 'error': _('Could not save the mod list.')}, status=500
        )
    return JsonResponse({'ok': True, **result})
