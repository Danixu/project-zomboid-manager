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
@require_POST
def pz_status_install_update(request):
    """Start a one-click SteamCMD update of the PZ dedicated server."""
    from . import pz_updates

    if (
        pz_server.is_running()
        or pz_server.is_starting()
        or pz_server.is_stopping()
    ):
        return JsonResponse(
            {'ok': False, 'error': 'server-running'},
            status=409,
        )
    state = pz_updates.start_update_async()
    if state.get('running'):
        audit.record(request, 'server.update', target='Project Zomboid')
    return JsonResponse({'ok': True, 'update': state})


@login_required
@permission_required('server.change_server_config', raise_exception=True)
def pz_status_update_progress(request):
    """Return the state of the background PZ app update."""
    from . import pz_updates

    return JsonResponse({'ok': True, 'update': pz_updates.update_status()})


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


