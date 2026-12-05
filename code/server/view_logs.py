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
        'stream_url': reverse('server:logs-stream'),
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
        'stream_url': reverse('server:app-logs-stream'),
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


