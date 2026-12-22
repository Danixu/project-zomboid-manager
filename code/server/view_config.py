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

# ruff: noqa: F401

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
    loaded = dict(cfg if cfg is not None else pz_config.load(preview))
    if loaded.get('BACKUPSPERIOD') is not None:
        loaded['BACKUPSPERIOD'] = pz_config.backup_hours_from_minutes(
            loaded['BACKUPSPERIOD']
        )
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
    if cfg.get('BACKUPSPERIOD') is not None:
        cfg['BACKUPSPERIOD'] = pz_config.backup_hours_from_minutes(
            cfg['BACKUPSPERIOD']
        )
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


