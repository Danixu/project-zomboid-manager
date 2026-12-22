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


def _pz_update_running() -> bool:
    from . import pz_updates

    return bool(pz_updates.update_status().get('running'))


@login_required
@permission_required('server.change_server_status', raise_exception=True)
@require_POST
def pz_start(request):
    if _pz_update_running():
        message = _('Cannot change the server state while an update is in progress.')
        level = 'error'
    elif pz_server.is_running():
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
    if _pz_update_running():
        message = _('Cannot change the server state while an update is in progress.')
        level = 'error'
    elif pz_server.is_stopping():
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
    if _pz_update_running():
        message = _('Cannot change the server state while an update is in progress.')
        level = 'error'
    elif pz_server.is_stopping():
        message = _('The server is already stopping.')
        level = 'info'
    else:
        pz_server.restart_server_async()
        message = _('Restarting server...')
        level = 'success'
        audit.record(request, 'server.restart', target='Project Zomboid')
    return _action_response(request, message, level)

@login_required
@permission_required('server.view_server_status', raise_exception=True)
def pz_server_status(request):
    """Real-time server status for the header (JSON, GET, login-required)."""
    from . import app_updates, pz_updates

    pz_updates.start_check_async()
    app_updates.start_check_async()
    update = pz_updates.cached_check()
    update['updating'] = bool(pz_updates.update_status().get('running'))
    return JsonResponse({
        'pz_running': pz_server.is_running(),
        'pz_starting': pz_server.is_starting(),
        'pz_stopping': pz_server.is_stopping(),
        'pz_version': pz_server.get_pz_version(),
        'update': update,
        'app_update': app_updates.cached_check(),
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


