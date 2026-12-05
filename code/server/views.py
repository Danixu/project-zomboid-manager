from __future__ import annotations

import logging
import re
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.db import DatabaseError
from django.http import FileResponse, Http404, JsonResponse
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


@login_required
def home(request):
    """Landing dashboard: server status, players, users, mods and metrics."""
    from . import dashboard

    can_status = request.user.has_perm('server.view_server_status')
    can_users = request.user.has_perm('server.manage_pz_users')
    can_config = request.user.has_perm('server.change_server_config')
    data = dashboard.snapshot(
        include_status=can_status,
        include_users=can_users,
        include_config=can_config,
        query_rcon=False,
    )
    return render(request, 'server/home.html', {
        'dashboard': data,
        'can_status': can_status,
        'can_users': can_users,
        'can_config': can_config,
    })


@login_required
def home_stats(request):
    """Live JSON snapshot for the home dashboard (permission-filtered)."""
    from . import dashboard

    return JsonResponse(dashboard.snapshot(
        include_status=request.user.has_perm('server.view_server_status'),
        include_users=request.user.has_perm('server.manage_pz_users'),
        include_config=request.user.has_perm('server.change_server_config'),
        query_rcon=True,
    ))


# --- Project Zomboid process control -----------------------------------
# All state-changing actions are POST-only, CSRF-protected, login-required.

def _redirect_after(request):
    """Return to a safe `next` (same-host) page, else the home page."""
    next_url = request.POST.get('next') or ''
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect(reverse('server:home'))


def _is_ajax(request) -> bool:
    """True for the header controls' fetch() requests (JSON response)."""
    return request.headers.get('X-Requested-With') == 'XMLHttpRequest'


def _action_response(request, message: str, level: str = 'info'):
    """Return JSON for AJAX controls, or the normal message + redirect."""
    if _is_ajax(request):
        return JsonResponse({'ok': True, 'message': str(message), 'level': level})
    if level == 'success':
        messages.success(request, message)
    elif level == 'error':
        messages.error(request, message)
    else:
        messages.info(request, message)
    return _redirect_after(request)


@login_required
@permission_required('server.change_server_status', raise_exception=True)
@require_POST
def pz_start(request):
    if pz_server.is_running():
        message = _('The server is already running.')
        level = 'info'
    elif pz_server.is_starting():
        message = _('The server is already starting.')
        level = 'info'
    else:
        # Non-blocking: kick off start_server (with retries) in the background.
        pz_server.start_server_async()
        message = _('Starting server...')
        level = 'success'
        audit.record(request, 'server.start', target='Project Zomboid')
    return _action_response(request, message, level)


@login_required
@permission_required('server.change_server_status', raise_exception=True)
@require_POST
def pz_stop(request):
    # Graceful stop can wait up to 60s for the world save; do it in the
    # background so the HTTP request returns immediately.
    if pz_server.is_stopping():
        message = _('The server is already stopping.')
        level = 'info'
    elif not (pz_server.is_running() or pz_server.is_starting()):
        message = _('The server was not running.')
        level = 'info'
    else:
        pz_server.stop_server_async()
        message = _('Stopping server (saving world)...')
        level = 'success'
        audit.record(request, 'server.stop', target='Project Zomboid')
    return _action_response(request, message, level)


@login_required
@permission_required('server.change_server_status', raise_exception=True)
@require_POST
def pz_restart(request):
    if pz_server.is_stopping():
        message = _('The server is already stopping.')
        level = 'info'
    else:
        pz_server.restart_server_async()
        message = _('Restarting server...')
        level = 'success'
        audit.record(request, 'server.restart', target='Project Zomboid')
    return _action_response(request, message, level)


_LOG_SOURCE_LABELS = {
    'console': _('Manager log'),
    'debug': _('Diagnostics'),
    'admin': _('Admin actions'),
    'chat': _('Chat'),
    'cmd': _('Client commands'),
    'client_actions': _('Client actions'),
    'perk': _('Perks'),
    'pvp': _('PvP'),
}


def _log_sources():
    from . import pz_logs

    sources = []
    for item in pz_logs.list_sources():
        item = dict(item)
        item['label'] = _LOG_SOURCE_LABELS.get(item['key'], item['key'])
        sources.append(item)
    return sources


def _read_log_source(source: str, lines: int):
    from . import pz_logs

    try:
        path = pz_logs.source_file(source)
        total, log_lines, cursor = pz_logs.read_tail_with_cursor(source, lines)
        return path, total, log_lines, cursor
    except pz_logs.LogSourceError:
        return None, 0, [], ''


@login_required
@permission_required('server.view_server_logs', raise_exception=False)
def pz_logs(request):
    """Show the tail of a PZ log source.

    ``?source=console|debug|admin|...`` selects the logger (default manager
    console log). ``?lines=N`` selects how many trailing lines to start with.
    The page polls ``pz_logs_feed`` for live updates and can load more.
    """
    from . import pz_logs

    source = pz_logs.normalize_source(request.GET.get('source'))
    try:
        lines = int(request.GET.get('lines', pz_server.DEFAULT_LOG_LINES))
    except (TypeError, ValueError):
        lines = pz_server.DEFAULT_LOG_LINES
    lines = max(1, min(lines, pz_server.MAX_LOG_LINES))

    path, total, log_lines, _cursor = _read_log_source(source, lines)
    context = {
        'log_lines': log_lines,
        'lines': lines,
        'total': total,
        'shown': len(log_lines),
        'has_more': total > lines,
        'next_lines': min(lines + pz_server.LOG_STEP, pz_server.MAX_LOG_LINES),
        'step': pz_server.LOG_STEP,
        'max_lines': pz_server.MAX_LOG_LINES,
        'log_path': str(path) if path else '',
        'source': source,
        'sources': _log_sources(),
        'page_title': _('Server Logs'),
        'log_description': _('Project Zomboid log output, appended to'),
        'feed_url': reverse('server:pz-logs-feed'),
        'download_url': reverse('server:pz-logs-download'),
    }
    return render(request, 'server/logs.html', context)


@login_required
@permission_required('server.view_server_logs', raise_exception=True)
def pz_logs_download(request):
    """Download the raw selected PZ log as a file."""
    from . import pz_logs

    source = pz_logs.normalize_source(request.GET.get('source'))
    try:
        path = pz_logs.source_file(source)
        handle = open(path, 'rb')
    except (pz_logs.LogSourceError, OSError):
        raise Http404(_('No log file yet.'))
    return FileResponse(
        handle, as_attachment=True, filename=path.name,
    )


@login_required
@permission_required('server.view_server_logs', raise_exception=False)
def pz_logs_feed(request):
    """JSON feed of the current PZ log.

    Without ``cursor`` it returns the last N lines plus an opaque cursor.
    With ``cursor`` it returns only the lines appended since then. If the
    cursor is stale (log rotated/truncated) the response falls back to a tail
    with ``reset=true`` so the client can replace its buffer.
    """
    from . import pz_logs

    source = pz_logs.normalize_source(request.GET.get('source'))
    try:
        lines = int(request.GET.get('lines', pz_server.DEFAULT_LOG_LINES))
    except (TypeError, ValueError):
        lines = pz_server.DEFAULT_LOG_LINES
    lines = max(1, min(lines, pz_server.MAX_LOG_LINES))

    cursor = (request.GET.get('cursor') or '').strip()
    if cursor:
        try:
            incremental = pz_logs.read_since(source, cursor)
            log_path = str(pz_logs.source_file(source))
        except pz_logs.LogSourceError:
            incremental = None
            log_path = ''
        if incremental is not None:
            return JsonResponse({
                'lines': incremental['lines'],
                'cursor': incremental['cursor'],
                'reset': False,
                'total': None,
                'shown': len(incremental['lines']),
                'log_path': log_path,
                'source': source,
                'available': bool(log_path),
                'pz_running': pz_server.is_running(),
                'pz_version': pz_server.get_pz_version(),
            })

    path, total, log_lines, cursor = _read_log_source(source, lines)
    return JsonResponse({
        'lines': log_lines,
        'total': total,
        'shown': len(log_lines),
        'has_more': total > lines,
        'next_lines': min(lines + pz_server.LOG_STEP, pz_server.MAX_LOG_LINES),
        'cursor': cursor,
        'reset': True,
        'log_path': str(path) if path else '',
        'source': source,
        'available': path is not None,
        'pz_running': pz_server.is_running(),
        'pz_version': pz_server.get_pz_version(),
    })


APP_LOG_PERM = 'server.view_application_logs'


def _app_log_lines(request) -> int:
    try:
        lines = int(request.GET.get('lines', pz_server.DEFAULT_LOG_LINES))
    except (TypeError, ValueError):
        lines = pz_server.DEFAULT_LOG_LINES
    return max(1, min(lines, pz_server.MAX_LOG_LINES))


@login_required
@permission_required(APP_LOG_PERM, raise_exception=True)
def app_logs(request):
    """Show the rotating log file written by the manager's Python logger."""
    from . import app_logs as app_logs_module

    lines = _app_log_lines(request)
    total, log_lines, _cursor = app_logs_module.read_tail(lines)
    path = app_logs_module.log_file()
    return render(request, 'server/logs.html', {
        'log_lines': log_lines,
        'lines': lines,
        'total': total,
        'shown': len(log_lines),
        'has_more': total > lines,
        'next_lines': min(lines + pz_server.LOG_STEP, pz_server.MAX_LOG_LINES),
        'step': pz_server.LOG_STEP,
        'max_lines': pz_server.MAX_LOG_LINES,
        'log_path': str(path) if path.is_file() else '',
        'source': 'manager',
        'sources': [],
        'page_title': _('Application logs'),
        'log_description': _('Application log output, appended to'),
        'feed_url': reverse('server:app-logs-feed'),
        'download_url': reverse('server:app-logs-download'),
    })


@login_required
@permission_required(APP_LOG_PERM, raise_exception=True)
def app_logs_download(request):
    from . import app_logs as app_logs_module

    path = app_logs_module.log_file()
    if not path.is_file():
        raise Http404(_('No log file yet.'))
    return FileResponse(
        open(path, 'rb'), as_attachment=True, filename=path.name,
    )


@login_required
@permission_required(APP_LOG_PERM, raise_exception=True)
def app_logs_feed(request):
    """Incremental JSON feed for the manager application log."""
    from . import app_logs as app_logs_module

    lines = _app_log_lines(request)
    cursor = (request.GET.get('cursor') or '').strip()
    path = app_logs_module.log_file()
    available = path.is_file()
    if cursor:
        incremental = app_logs_module.read_since(cursor)
        if incremental is not None:
            return JsonResponse({
                'lines': incremental['lines'],
                'cursor': incremental['cursor'],
                'reset': False,
                'total': None,
                'shown': len(incremental['lines']),
                'log_path': str(path) if available else '',
                'source': 'manager',
                'available': available,
            })

    total, log_lines, cursor = app_logs_module.read_tail(lines)
    return JsonResponse({
        'lines': log_lines,
        'total': total,
        'shown': len(log_lines),
        'has_more': total > lines,
        'next_lines': min(lines + pz_server.LOG_STEP, pz_server.MAX_LOG_LINES),
        'cursor': cursor,
        'reset': True,
        'log_path': str(path) if available else '',
        'source': 'manager',
        'available': available,
    })


@login_required
@permission_required('server.view_server_status', raise_exception=True)
def pz_server_status(request):
    """Real-time server status for the header (JSON, GET, login-required)."""
    from . import pz_updates

    pz_updates.start_check_async()
    return JsonResponse({
        'pz_running': pz_server.is_running(),
        'pz_starting': pz_server.is_starting(),
        'pz_stopping': pz_server.is_stopping(),
        'pz_version': pz_server.get_pz_version(),
        'update': pz_updates.cached_check(),
    })


@login_required
@require_POST
def user_theme(request):
    """Toggle / set the per-user UI theme (persisted on UserProfile)."""
    theme = request.POST.get('theme')
    if theme in (UserProfile.THEME_DARK, UserProfile.THEME_LIGHT):
        profile, _created = UserProfile.objects.get_or_create(user=request.user)
        profile.theme = theme
        profile.save(update_fields=['theme'])
    return _redirect_after(request)


@login_required
def profile(request):
    """Current user's profile page."""
    profile, _created = UserProfile.objects.get_or_create(user=request.user)
    return render(request, 'server/profile.html', {
        'profile': profile,
        'available_languages': settings.LANGUAGES,
    })


@login_required
@require_POST
def profile_update(request):
    """Update own profile: name/email/username, avatar, theme, language."""
    user = request.user
    profile, _created = UserProfile.objects.get_or_create(user=user)

    # account basics
    user.first_name = (request.POST.get('first_name') or '').strip()
    user.last_name = (request.POST.get('last_name') or '').strip()
    email = (request.POST.get('email') or '').strip()
    user.email = email
    username = (request.POST.get('username') or '').strip()
    if username:
        user.username = username
    user.save()

    # avatar
    if request.POST.get('clear_avatar') and profile.avatar:
        profile.avatar.delete(save=False)
        profile.avatar = None
    if request.FILES.get('avatar'):
        profile.avatar = request.FILES['avatar']

    # theme
    theme = request.POST.get('theme')
    if theme in (UserProfile.THEME_DARK, UserProfile.THEME_LIGHT):
        profile.theme = theme

    # default language ('' = follow browser); persist + mirror to cookie
    language = request.POST.get('language', '')
    valid_codes = {code for code, _name in settings.LANGUAGES}
    if language == '' or language in valid_codes:
        profile.language = language

    profile.save()
    audit.record(request, 'profile.update', target=user.get_username())
    messages.success(request, _('Profile updated.'))

    response = redirect(reverse('server:profile'))
    if profile.language:
        response.set_cookie('django_language', profile.language, max_age=365 * 24 * 3600, samesite='Lax')
    else:
        response.delete_cookie('django_language')
    return response


# --- PZ server configuration -------------------------------------------
# Settings here are persisted (server.pzconfig) and applied to the PZ
# subprocess. `_ENV_NAMES` app + `_config_env` + `cli_args`, app-level `PZ_*`;
# app writes known PZ `*.ini` keys (`pz_config.write_server_ini`,
# `_ensure_server_ini`, `INI_KEYS`); `_start_attempts` pops `_ENV_NAMES`;
# base `entry.sh` not run (`ENTRYPOINT []`). Restart PZ to apply.

def _safe_server_name(value) -> str | None:
    """Restrict profile names used in filesystem paths (preview/save)."""
    name = (value or '').strip()
    if (
        not name
        or '..' in name
        or '/' in name
        or '\\' in name
        or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', name)
    ):
        return None
    return name


def _server_config_context(pz_config, preview=None, cfg=None, errors=None) -> dict:
    from . import pz_presets

    locale_options = pz_config.list_locale_options()
    loaded = cfg if cfg is not None else pz_config.load(preview)
    presets = pz_presets.list_presets(preview)
    selected_preset = loaded.get('SERVERPRESET', '')
    preset_description = next(
        (item['description'] for item in presets if item['value'] == selected_preset),
        '',
    )
    return {
        'cfg': loaded,
        'sections': pz_config.SECTIONS,
        'available_inis': pz_config.list_server_inis(preview),
        'available_ips': pz_config.list_network_ips(),
        'available_locales': locale_options,
        'available_locale_values': [option['value'] for option in locale_options],
        'available_presets': presets,
        'preset_description': preset_description,
        'launch_command': pz_server.launch_command(servername=preview),
        'preview': preview,
        'selected_name': pz_config.selected_profile_name(),
        'required_fields': pz_config.REQUIRED_FIELDS,
        'errors': errors or {},
        'restart_needed': True,
    }


def _cfg_from_post(pz_config, preview, post) -> dict:
    """Load saved config and overlay the submitted values (for error rendering)."""
    cfg = pz_config.load(preview)
    for _section, fields in pz_config.SECTIONS:
        for field in fields:
            name = field['name']
            if field['kind'] == 'bool':
                cfg[name] = '1' if post.get(name) in ('1', 'on', 'true', 'True') else '0'
            elif name == 'SERVERNAME':
                cfg[name] = preview or cfg.get(name, '')
            elif name in post:
                cfg[name] = (post.get(name) or '').strip()
    return cfg


@login_required
@permission_required('server.change_server_config', raise_exception=True)
def server_config(request):
    from . import pz_config
    # allow previewing another server INI via ?servername= WITHOUT changing the
    # saved selection (only saving the form selects a profile). This keeps
    # PZ Users unlocked if the user merely browses other profiles.
    preview = _safe_server_name(request.GET.get('servername'))
    return render(
        request,
        'server/server_config.html',
        _server_config_context(pz_config, preview=preview),
    )


@login_required
@permission_required('server.change_server_config', raise_exception=True)
@require_POST
def server_config_update(request):
    from . import pz_config

    errors = pz_config.validate(request.POST)
    if errors:
        from django.utils.translation import gettext

        preview = _safe_server_name(request.POST.get('SERVERNAME'))
        cfg = _cfg_from_post(pz_config, preview, request.POST)
        context = _server_config_context(
            pz_config,
            preview=preview,
            cfg=cfg,
            errors={name: gettext(message) for name, message in errors.items()},
        )
        return render(request, 'server/server_config.html', context)

    pz_config.save(request.POST)
    audit.record(
        request,
        'settings.server_update',
        target=pz_config.selected_profile_name() or '',
    )
    messages.success(request, _('Server settings saved. Restart the server to apply.'))
    return redirect(reverse('server:server-config'))


@login_required
@permission_required('server.change_server_config', raise_exception=True)
def advanced_options(request):
    """Edit the complete PZ server INI, preserving comments and order."""
    from . import pz_config, pz_ini_editor, pz_option_help, pz_users

    cfg = pz_config.load()
    self_managed = str(cfg.get('SELF_MANAGED_MODS') or '').lower() in ('1', 'true')
    options = pz_option_help.localize_options(pz_ini_editor.options())
    if self_managed:
        for option in options:
            if option['key'] in ('Mods', 'WorkshopItems'):
                option['disabled'] = True
    return render(request, 'server/advanced_options.html', {
        'options': options,
        'self_managed': self_managed,
        'servername': pz_config.selected_profile_name() or pz_users.DEFAULT_SERVERNAME,
        'ini_path': str(pz_config.server_ini_path()),
    })


@login_required
@permission_required('server.change_server_config', raise_exception=True)
@require_POST
def advanced_options_update(request):
    from . import pz_config, pz_ini_editor, pz_server, rcon, rcon_config

    options = pz_ini_editor.options()
    cfg = pz_config.load()
    self_managed = str(cfg.get('SELF_MANAGED_MODS') or '').lower() in ('1', 'true')
    updates = {}
    for option in options:
        value = request.POST.get(f"ini_{option['key']}")
        if value is not None:
            updates[option['key']] = value
    pz_ini_editor.write_values(updates, self_managed=self_managed)
    audit.record(
        request,
        'settings.advanced_update',
        target=pz_config.selected_profile_name() or '',
        details=f'{len(updates)} option(s)',
    )
    messages.success(request, _('Advanced server options saved. Some changes require a restart.'))

    if request.POST.get('save_reload') and pz_server.is_running():
        try:
            cfg_rcon = rcon_config.resolve_rcon_config(servername=pz_server.active_server_name())
            if cfg_rcon.rcon_enabled:
                rcon.rcon_execute(
                    cfg_rcon.host, cfg_rcon.port, cfg_rcon.password,
                    'reloadoptions', timeout=cfg_rcon.timeout,
                )
                messages.success(request, _('PZ reloaded the options it supports without restart.'))
            else:
                messages.warning(request, _('RCON is disabled; options were saved but not reloaded.'))
        except Exception:  # noqa: BLE001 - save already succeeded
            logger.warning('Could not reload PZ options', exc_info=True)
            messages.warning(request, _('Options were saved, but PZ could not reload them.'))
    return redirect(reverse('server:advanced-options'))


@login_required
@permission_required('server.change_server_config', raise_exception=True)
def sandbox_editor(request):
    """Edit ``<server>_SandboxVars.lua`` without touching comments/structure."""
    from . import pz_config, pz_option_help, pz_sandbox, pz_users

    return render(request, 'server/sandbox_editor.html', {
        'options': pz_option_help.localize_options(pz_sandbox.options()),
        'servername': pz_config.selected_profile_name() or pz_users.DEFAULT_SERVERNAME,
        'sandbox_path': str(pz_sandbox.sandbox_path()),
    })


@login_required
@permission_required('server.change_server_config', raise_exception=True)
@require_POST
def sandbox_update(request):
    from . import pz_sandbox

    updates = {}
    for key, value in request.POST.items():
        if not key.startswith('sbx_'):
            continue
        try:
            row = int(key[4:])
        except ValueError:
            continue
        updates[row] = value
    pz_sandbox.write_values(updates)
    audit.record(
        request,
        'settings.sandbox_update',
        target='SandboxVars.lua',
        details=f'{len(updates)} option(s)',
    )
    messages.success(request, _('Sandbox settings saved. Restart the server to apply them.'))
    return redirect(reverse('server:sandbox'))


@login_required
@permission_required('server.change_server_config', raise_exception=True)
@require_POST
def server_config_ini_create(request):
    """Create a new (empty/defaults) PZ server INI for `name`, then preview it."""
    from . import pz_config
    name = (request.POST.get('name') or request.POST.get('SERVERNAME') or '').strip()
    safe = ''.join(ch for ch in name if ch.isalnum() or ch in ('-', '_', '.')).strip('.-_') or 'servertest'
    try:
        pz_config.write_server_ini({'SERVERNAME': safe}, servername=safe)
    except OSError:
        pass
    try:
        info = pz_config.ensure_profile_secrets(safe)
    except Exception:  # noqa: BLE001 - profile creation must still succeed
        logger.exception('Could not generate secrets for server profile %s', safe)
        info = None
    if info and info.get('generated'):
        messages.success(
            request,
            _('Server profile created. Secure admin and RCON passwords were generated.'),
        )
    else:
        messages.success(request, _('Server profile created.'))
    # Preview the new profile; it is only selected when the form is saved.
    return redirect(reverse('server:server-config') + '?servername=' + safe)


@login_required
@permission_required('server.change_server_config', raise_exception=True)
@require_POST
def server_config_ini_delete(request):
    """Delete a server profile plus its INI, SandboxVars, DB and world save."""
    from . import pz_profiles

    name = (request.POST.get('name') or '').strip()
    try:
        result = pz_profiles.delete_profile(name)
    except pz_profiles.ProfileDeleteError as exc:
        messages.error(request, str(exc))
        target = reverse('server:server-config')
        if name:
            target += '?servername=' + quote(name)
        return redirect(target)

    messages.success(
        request,
        _('Server profile “%(name)s” deleted (%(files)s files, %(folders)s folders).')
        % {
            'name': result['name'],
            'files': result['files'],
            'folders': result['directories'],
        },
    )
    return redirect(reverse('server:server-config'))


@login_required
@permission_required('server.change_server_config', raise_exception=True)
def app_settings(request):
    from . import pz_config
    return render(request, 'server/app_settings.html', {
        'app_sections': pz_config.APP_SECTIONS,
        'app_cfg': pz_config.app_cfg(),
    })


@login_required
@permission_required('server.change_server_config', raise_exception=True)
@require_POST
def app_settings_update(request):
    from . import pz_config
    # app-level (NOT per-server-profile); persisted independently in DB
    for _sec, fields in pz_config.APP_SECTIONS:
        for f in fields:
            name = f['name']
            if f['kind'] == 'bool':
                pz_config.set_app_flag(name, request.POST.get(name) in ('1', 'on', 'true', 'True'))
            else:
                pz_config.set_app_setting(name, (request.POST.get(name) or '').strip())
    from . import logging_setup

    logging_setup.configure()
    audit.record(request, 'settings.app_update', target='Application settings')
    messages.success(request, _('Application settings saved.'))
    return redirect(reverse('server:app-settings'))


@login_required
@permission_required('server.view_audit_log', raise_exception=True)
def audit_log_page(request):
    """Paginated, filterable audit trail with automatic retention."""
    from django.core.paginator import Paginator

    from .models import AuditLog

    audit.prune_if_needed()
    entries = AuditLog.objects.select_related('user').order_by('-timestamp')
    action = (request.GET.get('action') or '').strip()
    username = (request.GET.get('user') or '').strip()
    if action:
        entries = entries.filter(action=action)
    if username:
        entries = entries.filter(username__icontains=username)

    page = Paginator(entries, 100).get_page(request.GET.get('page'))
    for entry in page.object_list:
        entry.action_label = audit.action_label(entry.action)
    return render(request, 'server/audit.html', {
        'page_obj': page,
        'entries': page.object_list,
        'action': action,
        'username': username,
        'actions': audit.action_choices(),
        'retention_days': audit.retention_days(),
    })


# --- System performance metrics (home-page card) -----------------------
# Source: server.metrics + background sampler server.metrics_sampler.

def _metric_row_to_dict(row) -> dict:
    """DB `SystemMetricSample` -> same shape as `metrics.sample_to_dict`."""
    return {
        'timestamp': row.timestamp.timestamp(),
        'container': row.container,
        'cpu': {
            'percent': row.cpu_percent,
            'count': row.cpu_count,
            'effective': row.cpu_effective,
            'load_average': None,
        },
        'memory': {
            'percent': row.mem_percent,
            'used_bytes': row.mem_used_bytes,
            'total_bytes': row.mem_total_bytes,
            'available_bytes': row.mem_available_bytes,
            'source': row.mem_source,
        },
        'disk': {
            'percent': row.disk_percent,
            'used_bytes': row.disk_used_bytes,
            'total_bytes': row.disk_total_bytes,
            'free_bytes': row.disk_free_bytes,
            'path': row.disk_path,
        },
        'network': {
            'rx_bytes_per_sec': row.net_rx_bytes_per_sec,
            'tx_bytes_per_sec': row.net_tx_bytes_per_sec,
            'rx_total_bytes': row.net_rx_total_bytes,
            'tx_total_bytes': row.net_tx_total_bytes,
        },
    }


_METRIC_KEYS = ('cpu', 'mem', 'disk', 'rx', 'tx')


def _series_average(chunk: list[dict], key: str):
    values = [row[key] for row in chunk if row.get(key) is not None]
    if not values:
        return None
    return round(sum(values) / len(values), 3)


def _downsample_series(rows: list[dict], max_points: int) -> list[dict]:
    """Average bucket ``rows`` down to at most ``max_points`` points."""
    total = len(rows)
    if total <= max_points:
        return rows
    bucket = total / float(max_points)
    out: list[dict] = []
    for index in range(max_points):
        start = int(index * bucket)
        end = max(start + 1, int((index + 1) * bucket))
        chunk = rows[start:end]
        if not chunk:
            continue
        out.append({
            't': chunk[-1]['t'],
            **{key: _series_average(chunk, key) for key in _METRIC_KEYS},
        })
    return out


def _series_stats(rows: list[dict]) -> dict:
    """Min / average / max per series (computed from raw rows)."""
    stats = {}
    for key in _METRIC_KEYS:
        values = [row[key] for row in rows if row.get(key) is not None]
        if not values:
            stats[key] = None
            continue
        stats[key] = {
            'min': round(min(values), 3),
            'avg': round(sum(values) / len(values), 3),
            'max': round(max(values), 3),
        }
    return stats


@login_required
@permission_required('server.view_server_status', raise_exception=True)
def system_metrics(request):
    """Current system performance snapshot (CPU / RAM / disk / network), JSON.

    GET + login + `server.view_server_status`. Returns the latest stored
    sample (kept fresh by the background sampler); if none is fresh enough,
    collects one on the fly. `sample_interval_seconds` tells the UI polling
    cadence; `container` says whether numbers are container-scoped (cgroup).
    """
    from django.utils import timezone

    from . import metrics, metrics_sampler
    from .models import SystemMetricSample

    interval = metrics_sampler.sample_interval()
    now = timezone.now()
    latest = None
    try:
        latest = SystemMetricSample.objects.order_by('-timestamp').first()
    except DatabaseError:  # e.g. table not migrated yet
        logger.debug('Could not read the latest system metric', exc_info=True)
        latest = None
    fresh = latest is not None and (now - latest.timestamp).total_seconds() <= max(2 * interval + 5, 15)

    if latest is not None and fresh:
        payload = _metric_row_to_dict(latest)
    else:
        payload = metrics.sample_to_dict(metrics_sampler.live_collector.collect())

    # Load average isn't persisted; attach a fresh reading (native only;
    # inside containers /proc/loadavg reflects the host -> null).
    load = metrics.load_average()
    payload.setdefault('cpu', {})['load_average'] = list(load) if load else None
    payload['sample_interval_seconds'] = interval
    return JsonResponse(payload)


@login_required
@permission_required('server.view_server_status', raise_exception=True)
def system_metrics_history(request):
    """Time series + statistics for the dashboard graphs.

    ``?minutes=60`` (clamped 1..1440) selects the window and ``?points=180``
    (clamped 20..1000) caps the number of plotted points. The raw rows are
    still used to compute min/avg/max, so downsampling does not hide spikes.
    """
    from datetime import timedelta

    from django.utils import timezone

    from . import metrics, metrics_sampler
    from .models import SystemMetricSample

    try:
        minutes = int(request.GET.get('minutes', 60))
    except (TypeError, ValueError):
        minutes = 60
    minutes = max(1, min(minutes, 1440))
    try:
        points = int(request.GET.get('points', 180))
    except (TypeError, ValueError):
        points = 180
    points = max(20, min(points, 1000))

    since = timezone.now() - timedelta(minutes=minutes)
    raw = []
    try:
        qs = SystemMetricSample.objects.filter(timestamp__gte=since).order_by('timestamp')
        raw = [
            {
                't': row.timestamp.timestamp(),
                'cpu': row.cpu_percent,
                'mem': row.mem_percent,
                'disk': row.disk_percent,
                'rx': row.net_rx_bytes_per_sec,
                'tx': row.net_tx_bytes_per_sec,
            }
            for row in qs.iterator()
        ]
    except DatabaseError:  # e.g. table not migrated yet
        logger.debug('Could not read system metric history', exc_info=True)
        raw = []
    return JsonResponse({
        'minutes': minutes,
        'interval_seconds': metrics_sampler.sample_interval(),
        'container': metrics.in_container(),
        'series': _downsample_series(raw, points),
        'stats': _series_stats(raw),
        'samples': len(raw),
        'points': points,
    })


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
    from . import pz_server, rcon_config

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
    from . import pz_server, rcon, rcon_config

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


# --- PZ live statistics (RCON stats) ------------------------------------

PZ_STATUS_PERM = 'server.view_server_status'
PZ_MAP_PERM = 'server.view_live_map'


@login_required
@permission_required(PZ_STATUS_PERM, raise_exception=True)
def pz_status(request):
    """Live Project Zomboid metrics and runtime controls."""
    return render(request, 'server/pz_status.html', {
        'pz_version': pz_server.get_pz_version(),
        'can_config': request.user.has_perm('server.change_server_config'),
    })


@login_required
@permission_required(PZ_STATUS_PERM, raise_exception=True)
def pz_status_data(request):
    """JSON snapshot of PZ's native RCON statistics."""
    from . import pz_stats

    payload = pz_stats.collect_summary(include_worldgen=True)
    if not payload.get('ok'):
        if pz_server.is_starting():
            payload['error'] = 'starting'
        elif pz_server.is_stopping():
            payload['error'] = 'stopping'
    payload['running'] = pz_server.is_running()
    payload['version'] = pz_server.get_pz_version()
    return JsonResponse(payload)


_PZ_SERIES_KEYS = (
    'players', 'zombies', 'fps', 'mem', 'tx', 'rx', 'packet_loss',
)


def _downsample_pz(rows: list[dict], max_points: int) -> list[dict]:
    total = len(rows)
    if total <= max_points:
        return rows
    bucket = total / float(max_points)
    out: list[dict] = []
    for index in range(max_points):
        start = int(index * bucket)
        end = max(start + 1, int((index + 1) * bucket))
        chunk = rows[start:end]
        if not chunk:
            continue
        point = {'t': chunk[-1]['t']}
        for key in _PZ_SERIES_KEYS:
            values = [row[key] for row in chunk if row.get(key) is not None]
            point[key] = round(sum(values) / len(values), 3) if values else None
        out.append(point)
    return out


def _pz_series_stats(rows: list[dict]) -> dict:
    stats = {}
    for key in _PZ_SERIES_KEYS:
        values = [row[key] for row in rows if row.get(key) is not None]
        if not values:
            stats[key] = None
            continue
        stats[key] = {
            'min': round(min(values), 3),
            'avg': round(sum(values) / len(values), 3),
            'max': round(max(values), 3),
        }
    return stats


@login_required
@permission_required(PZ_STATUS_PERM, raise_exception=True)
def pz_status_history(request):
    """Time series for the PZ Status graphs."""
    from datetime import timedelta

    from django.utils import timezone

    from . import pz_users
    from .models import PzMetricSample

    try:
        minutes = int(request.GET.get('minutes', 60))
    except (TypeError, ValueError):
        minutes = 60
    minutes = max(1, min(minutes, 1440))
    try:
        points = int(request.GET.get('points', 180))
    except (TypeError, ValueError):
        points = 180
    points = max(20, min(points, 1000))

    servername = pz_server.active_server_name() or pz_users.selected_server_name()
    since = timezone.now() - timedelta(minutes=minutes)
    raw: list[dict] = []
    try:
        qs = PzMetricSample.objects.filter(timestamp__gte=since)
        if servername:
            qs = qs.filter(servername=servername)
        raw = [
            {
                't': row.timestamp.timestamp(),
                'players': row.players,
                'zombies': row.zombies_total,
                'fps': row.fps,
                'mem': row.memory_used_mb,
                'tx': row.net_tx_bps,
                'rx': row.net_rx_bps,
                'packet_loss': row.packet_loss,
            }
            for row in qs.order_by('timestamp').iterator()
        ]
    except DatabaseError:  # table not migrated yet
        logger.debug('Could not read PZ metric history', exc_info=True)
        raw = []
    from . import pz_stats_sampler

    return JsonResponse({
        'minutes': minutes,
        'servername': servername or '',
        'interval_seconds': pz_stats_sampler.sample_interval(),
        'series': _downsample_pz(raw, points),
        'stats': _pz_series_stats(raw),
        'samples': len(raw),
        'points': points,
    })


@login_required
@permission_required('server.change_server_config', raise_exception=True)
def pz_status_options(request):
    """PZ's effective runtime options (read-only, secrets masked)."""
    from . import pz_stats

    try:
        options = pz_stats.effective_options()
    except pz_stats.PzStatsError as exc:
        return JsonResponse(
            {'ok': False, 'error': exc.kind, 'message': str(exc)}, status=409
        )

    secret = re.compile(r'(password|token|secret|webhook)', re.IGNORECASE)
    for option in options:
        if secret.search(option['key']):
            option['value'] = '••••••'
    return JsonResponse({'ok': True, 'options': options})


@login_required
@permission_required(PZ_STATUS_PERM, raise_exception=True)
def pz_status_update(request):
    """Return the cached Steam build status, warming it in the background."""
    from . import pz_updates

    pz_updates.start_check_async()
    return JsonResponse(pz_updates.cached_check())


@login_required
@permission_required('server.change_server_config', raise_exception=True)
def pz_status_compare(request):
    """Diff the saved INI against PZ's effective runtime options (on demand)."""
    from . import pz_config, pz_options_compare, pz_stats

    servername = pz_server.active_server_name() or pz_config.selected_profile_name()
    try:
        result = pz_options_compare.compare_configuration(servername=servername)
    except pz_options_compare.CompareError as exc:
        return JsonResponse(
            {'ok': False, 'error': 'ini-empty', 'message': str(exc)}, status=409,
        )
    except pz_stats.PzStatsError as exc:
        return JsonResponse(
            {'ok': False, 'error': exc.kind, 'message': str(exc)}, status=409,
        )
    return JsonResponse({'ok': True, **result})


@login_required
@permission_required('server.change_server_config', raise_exception=True)
@require_POST
def pz_status_check_mods(request):
    """Ask PZ to check Workshop mod updates (answer is written to logs/chat)."""
    from . import pz_stats

    try:
        pz_stats.check_mods_update()
    except pz_stats.PzStatsError as exc:
        status = 409 if exc.kind in ('offline', 'disabled') else 502
        return JsonResponse(
            {'ok': False, 'error': exc.kind, 'message': str(exc)}, status=status
        )
    return JsonResponse({
        'ok': True,
        'message': _('Mod update check started. The result is written to the Chat/Diagnostics logs.'),
    })


# --- Prometheus / JVM metrics -----------------------------------------

@login_required
@permission_required(PZ_STATUS_PERM, raise_exception=True)
def pz_prometheus(request):
    """Compact Prometheus/JVM summary for the PZ Status page."""
    from . import pz_prometheus as pz_prometheus_module

    return JsonResponse(pz_prometheus_module.summary())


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
    data['image_url'] = reverse('server:pz-map-image')
    data['image_mtime'] = mtime
    return JsonResponse(data)


@login_required
@permission_required(PZ_MAP_PERM, raise_exception=True)
def pz_map_image(request):
    """Cached JPEG preview of the configured map (generated on first use)."""
    from . import pz_map as pz_map_module

    path = pz_map_module.preview_path()
    if path is None:
        raise Http404(_('Map preview not available.'))
    try:
        handle = open(path, 'rb')
    except OSError:
        raise Http404(_('Map preview not available.'))
    response = FileResponse(handle, content_type='image/webp')
    response['Cache-Control'] = 'public, max-age=3600'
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


# --- Backups ------------------------------------------------------------

@login_required
@permission_required('server.change_server_config', raise_exception=True)
def backups_page(request):
    """List PZ's automatic, manual and uploaded backups."""
    from . import backups, pz_config

    error = None
    try:
        items = backups.list_backups()
    except Exception:  # noqa: BLE001 - a broken backup dir must not break the page
        logger.exception('Could not list backups')
        items = []
        error = _('Could not read the backup folder.')
    if request.GET.get('refreshed'):
        if error:
            messages.error(
                request,
                _('Could not refresh backups: %(error)s') % {'error': error},
            )
        else:
            messages.success(request, _('Backups refreshed.'))
    return render(request, 'server/backups.html', {
        'backups': items,
        'error': error,
        'backups_root': str(backups.backups_root()),
        'selected_name': pz_config.selected_profile_name() or 'servertest',
        'server_busy': (
            pz_server.is_running() or pz_server.is_starting()
            or pz_server.is_stopping()
        ),
    })


@login_required
@permission_required('server.change_server_config', raise_exception=True)
@require_POST
def backups_create(request):
    """Create a manual snapshot of the selected server profile."""
    from . import backups

    try:
        result = backups.create_backup()
    except backups.BackupError as exc:
        messages.error(request, str(exc))
    else:
        audit.record(
            request,
            'backup.create',
            target=result['name'],
            details=f"{result['files']} file(s)",
        )
        messages.success(
            request,
            _('Backup created: %(name)s (%(files)s files).')
            % {'name': result['name'], 'files': result['files']},
        )
    return redirect(reverse('server:backups'))


@login_required
@permission_required('server.change_server_config', raise_exception=True)
@require_POST
def backups_upload(request):
    """Store a ZIP backup uploaded from another installation."""
    from . import backups

    upload = request.FILES.get('backup')
    if upload is None:
        messages.error(request, _('Choose a .zip backup file to upload.'))
        return redirect(reverse('server:backups'))
    try:
        result = backups.save_uploaded_backup(upload)
    except backups.BackupError as exc:
        messages.error(request, str(exc))
    else:
        audit.record(
            request,
            'backup.upload',
            target=result['name'],
            details=f"{result['files']} file(s)",
        )
        messages.success(
            request,
            _('Backup uploaded: %(name)s (%(files)s files).')
            % {'name': result['name'], 'files': result['files']},
        )
    return redirect(reverse('server:backups'))


@login_required
@permission_required('server.change_server_config', raise_exception=True)
@require_POST
def backups_delete(request, kind: str, name: str):
    """Delete one stored backup (automatic, manual or uploaded)."""
    from . import backups

    try:
        backups.delete_backup(kind, name)
    except backups.BackupError as exc:
        messages.error(request, str(exc))
    else:
        audit.record(request, 'backup.delete', target=f'{kind}/{name}')
        messages.success(request, _('Backup deleted: %(name)s.') % {'name': name})
    return redirect(reverse('server:backups'))


@login_required
@permission_required('server.change_server_config', raise_exception=True)
def backups_download(request, kind: str, name: str):
    from . import backups

    try:
        path = backups.backup_path(kind, name)
        handle = open(path, 'rb')
    except (backups.BackupError, OSError):
        raise Http404(_('Backup not found.'))
    return FileResponse(
        handle, as_attachment=True, filename=path.name,
    )


@login_required
@permission_required('server.change_server_config', raise_exception=True)
@require_POST
def backups_restore(request, kind: str, name: str):
    from . import backups, pz_config

    target = (request.POST.get('target') or '').strip()
    if not target:
        target = pz_config.selected_profile_name() or 'servertest'
    try:
        result = backups.restore_backup(kind, name, target_servername=target)
    except backups.BackupError as exc:
        messages.error(request, str(exc))
    else:
        from django.utils.translation import gettext

        messages.success(
            request,
            gettext(
                'Backup restored (%(count)s files) into profile “%(profile)s”. '
                'Restart the server to load it.'
            )
            % {'count': result['restored'], 'profile': result['target_profile'] or target},
        )
        audit.record(
            request,
            'backup.restore',
            target=f'{kind}/{name}',
            details=f"profile {result['target_profile'] or target}",
        )
        if result.get('pre_restore'):
            messages.info(
                request,
                gettext('Pre-restore snapshot created: %(name)s.')
                % {'name': result['pre_restore']},
            )
    return redirect(reverse('server:backups'))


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
