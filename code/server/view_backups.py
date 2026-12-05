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


