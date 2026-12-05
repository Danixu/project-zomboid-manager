"""Server-Sent Events endpoints for live status, metrics and logs.

The app is single-process and small, so SSE keeps the implementation simple:
each authenticated client holds one streaming response while Django/gunicorn
threads handle the rest. The existing JSON endpoints remain available as
fallbacks (and for initial/load-more queries).
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator

from django.contrib.auth.decorators import login_required, permission_required
from django.http import StreamingHttpResponse

from . import app_logs, pz_logs, pz_server
from .view_core import home_stats, pz_server_status
from .view_logs import (
    _app_log_lines,
    _read_log_source,
)
from .view_metrics import (
    pz_prometheus,
    pz_status_data,
    pz_status_history,
    system_metrics,
    system_metrics_history,
)
from .view_tools import pz_map_data, rcon_status

KEEPALIVE_SECONDS = 15.0


def _event(name: str, payload) -> str:
    return f'event: {name}\ndata: {json.dumps(payload)}\n\n'


def _json_payload(response) -> dict:
    return json.loads(response.content.decode('utf-8'))


def _stream(request, generator: Iterator[str]) -> StreamingHttpResponse:
    response = StreamingHttpResponse(generator, content_type='text/event-stream')
    response['Cache-Control'] = 'no-cache'
    response['X-Accel-Buffering'] = 'no'
    return response


def _once(request) -> bool:
    return request.GET.get('once') == '1'


@login_required
@permission_required('server.view_server_status', raise_exception=True)
def status_stream(request):
    """Push the header status payload every 2 seconds."""
    def events():
        while True:
            yield _event('status', _json_payload(pz_server_status(request)))
            if _once(request):
                return
            yield ': keepalive\n\n'
            time.sleep(2.0)

    return _stream(request, events())


@login_required
def dashboard_stream(request):
    """Push the permission-filtered home dashboard every 5 seconds."""
    def events():
        while True:
            yield _event('dashboard', _json_payload(home_stats(request)))
            if _once(request):
                return
            yield ': keepalive\n\n'
            time.sleep(5.0)

    return _stream(request, events())


@login_required
@permission_required('server.view_server_status', raise_exception=True)
def metrics_stream(request):
    """Push current system metrics every 5s and history every 30s."""
    def events():
        last_history = 0.0
        while True:
            yield _event('current', _json_payload(system_metrics(request)))
            now = time.monotonic()
            if now - last_history >= 30.0:
                yield _event('history', _json_payload(system_metrics_history(request)))
                last_history = now
            if _once(request):
                return
            yield ': keepalive\n\n'
            time.sleep(5.0)

    return _stream(request, events())


@login_required
@permission_required('server.view_live_map', raise_exception=True)
def map_stream(request):
    """Push live player/vehicle positions every 5 seconds."""
    def events():
        while True:
            yield _event('map', _json_payload(pz_map_data(request)))
            if _once(request):
                return
            yield ': keepalive\n\n'
            time.sleep(5.0)

    return _stream(request, events())


@login_required
@permission_required('server.use_rcon', raise_exception=True)
def rcon_status_stream(request):
    """Push RCON/PZ connection status every 5 seconds."""
    def events():
        while True:
            yield _event('rcon', _json_payload(rcon_status(request)))
            if _once(request):
                return
            yield ': keepalive\n\n'
            time.sleep(5.0)

    return _stream(request, events())


@login_required
@permission_required('server.view_server_status', raise_exception=True)
def prometheus_stream(request):
    """Push the optional Prometheus/JVM summary every 10 seconds."""
    def events():
        while True:
            yield _event('prometheus', _json_payload(pz_prometheus(request)))
            if _once(request):
                return
            yield ': keepalive\n\n'
            time.sleep(10.0)

    return _stream(request, events())


@login_required
@permission_required('server.view_server_status', raise_exception=True)
def pz_status_stream(request):
    """Push current PZ stats every 10s and history every 30s."""
    def events():
        last_history = 0.0
        while True:
            yield _event('current', _json_payload(pz_status_data(request)))
            now = time.monotonic()
            if now - last_history >= 30.0:
                yield _event('history', _json_payload(pz_status_history(request)))
                last_history = now
            if _once(request):
                return
            yield ': keepalive\n\n'
            time.sleep(10.0)

    return _stream(request, events())


def _log_events(path_func, initial, source: str, lines: int, once: bool = False):
    total, tail, cursor = initial
    path = path_func(source) if path_func is not None else None
    yield _event('init', {
        'lines': tail,
        'total': total,
        'cursor': cursor,
        'log_path': str(path) if path else '',
        'source': source,
    })
    if once:
        return
    while True:
        time.sleep(1.0)
        path = path_func(source) if path_func is not None else None
        if path is None:
            yield ': keepalive\n\n'
            continue
        incremental = pz_logs.read_since_path(path, cursor)
        if incremental is None:
            total, tail, cursor = pz_logs.read_tail_with_cursor_path(path, lines)
            yield _event('init', {
                'lines': tail,
                'total': total,
                'cursor': cursor,
                'log_path': str(path),
                'source': source,
            })
            continue
        if not incremental.get('lines'):
            yield ': keepalive\n\n'
            continue
        cursor = incremental['cursor']
        yield _event('append', {
            'lines': incremental['lines'],
            'cursor': cursor,
            'log_path': str(path),
            'source': source,
        })


@login_required
@permission_required('server.view_server_logs', raise_exception=True)
def logs_stream(request):
    source = pz_logs.normalize_source(request.GET.get('source'))
    try:
        lines = max(1, min(int(request.GET.get('lines', pz_server.DEFAULT_LOG_LINES)), pz_server.MAX_LOG_LINES))
    except (TypeError, ValueError):
        lines = pz_server.DEFAULT_LOG_LINES

    def path_func(s):
        try:
            return pz_logs.source_file(s)
        except pz_logs.LogSourceError:
            return None

    def events():
        _path, total, tail, cursor = _read_log_source(source, lines)
        yield from _log_events(
            path_func, (total, tail, cursor), source, lines, _once(request)
        )

    return _stream(request, events())


@login_required
@permission_required('server.view_application_logs', raise_exception=True)
def app_logs_stream(request):
    lines = _app_log_lines(request)

    def path_func(_source):
        path = app_logs.log_file()
        return path if path.is_file() else None

    def events():
        initial = app_logs.read_tail(lines)
        yield from _log_events(
            path_func, initial, 'manager', lines, _once(request)
        )

    return _stream(request, events())
