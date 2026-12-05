"""Optional PZ Prometheus/JVM metrics client.

PZ can expose its Micrometer/Prometheus registry with JVM args:

    -DprometheusPort=9000
    -DprometheusHost=127.0.0.1

The manager adds those args when ``PZ_PROMETHEUS_ENABLED`` is set in the
application settings. This module scrapes ``/metrics`` and extracts a compact
summary; it never exposes the endpoint publicly.
"""

from __future__ import annotations

import logging
import math
import re
import urllib.error
import urllib.request

from django.utils import timezone

from . import pz_config

logger = logging.getLogger(__name__)

_LINE_RE = re.compile(r'^([A-Za-z_:][A-Za-z0-9_:]*)(?:\{(.*)\})?\s+(\S+)')
_LABEL_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)="((?:\\.|[^"])*)"')


def enabled() -> bool:
    try:
        return bool(pz_config.app_flag('PZ_PROMETHEUS_ENABLED', default=False))
    except Exception:  # noqa: BLE001 - optional feature must not break the page
        logger.debug('Could not read the Prometheus enabled flag', exc_info=True)
        return False


def port() -> int:
    try:
        value = int(str(pz_config.app_setting('PZ_PROMETHEUS_PORT', '9000') or '9000').strip())
    except (TypeError, ValueError):
        value = 9000
    return value if 0 < value < 65536 else 9000


def url() -> str:
    return f'http://127.0.0.1:{port()}/metrics'


def fetch(timeout: float = 2.0) -> str:
    request = urllib.request.Request(
        url(), headers={'User-Agent': 'ProjectZomboidManager/metrics'}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode('utf-8', errors='replace')


def parse(text: str) -> list[dict]:
    samples: list[dict] = []
    for line in (text or '').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        match = _LINE_RE.match(line)
        if not match:
            continue
        name, labels_raw, raw_value = match.groups()
        try:
            value = float(raw_value)
        except ValueError:
            continue
        if not math.isfinite(value):
            continue
        labels = {}
        if labels_raw:
            for label_key, label_value in _LABEL_RE.findall(labels_raw):
                labels[label_key] = label_value.replace('\\"', '"').replace('\\\\', '\\')
        samples.append({'name': name, 'labels': labels, 'value': value})
    return samples


def _matches(sample: dict, labels: dict[str, str]) -> bool:
    return all(sample['labels'].get(key) == value for key, value in labels.items())


def _sum(samples: list[dict], name: str, labels: dict[str, str] | None = None) -> float | None:
    values = [
        sample['value'] for sample in samples
        if sample['name'] == name and (labels is None or _matches(sample, labels))
    ]
    return sum(values) if values else None


def _first(samples: list[dict], name: str, labels: dict[str, str] | None = None) -> float | None:
    for sample in samples:
        if sample['name'] == name and (labels is None or _matches(sample, labels)):
            return sample['value']
    return None


def _labels(samples: list[dict], name: str) -> dict[str, str]:
    for sample in samples:
        if sample['name'] == name:
            return dict(sample['labels'])
    return {}


def summary() -> dict:
    if not enabled():
        return {
            'ok': False,
            'error': 'disabled',
            'url': url(),
            'fetched_at': None,
            'samples': 0,
            'metrics': {},
            'pz_info': {},
        }
    try:
        text = fetch()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {
            'ok': False,
            'error': 'unreachable',
            'message': str(exc),
            'url': url(),
            'fetched_at': None,
            'samples': 0,
            'metrics': {},
            'pz_info': {},
        }
    samples = parse(text)
    if not samples:
        return {
            'ok': False,
            'error': 'empty',
            'url': url(),
            'fetched_at': None,
            'samples': 0,
            'metrics': {},
            'pz_info': {},
        }

    heap_used = _sum(samples, 'jvm_memory_used_bytes', {'area': 'heap'})
    if heap_used is None:
        heap_used = _sum(samples, 'jvm_memory_used_bytes')
    heap_max = _sum(samples, 'jvm_memory_max_bytes', {'area': 'heap'})
    if heap_max is not None and heap_max <= 0:
        heap_max = None
    heap_committed = _sum(samples, 'jvm_memory_committed_bytes', {'area': 'heap'})

    metrics = {
        'heap_used_bytes': heap_used,
        'heap_max_bytes': heap_max,
        'heap_committed_bytes': heap_committed,
        'gc_count': _sum(samples, 'jvm_gc_collection_seconds_count'),
        'gc_seconds': _sum(samples, 'jvm_gc_collection_seconds_sum'),
        'threads': _first(samples, 'jvm_threads_current') or _first(samples, 'jvm_threads_live_threads'),
        'daemon_threads': _first(samples, 'jvm_threads_daemon') or _first(samples, 'jvm_threads_daemon_threads'),
        'classes_loaded': _first(samples, 'jvm_classes_currently_loaded') or _first(samples, 'jvm_classes_loaded_classes'),
        'process_cpu_seconds': _first(samples, 'process_cpu_seconds_total'),
        'process_rss_bytes': _first(samples, 'process_resident_memory_bytes'),
        'process_start_time': _first(samples, 'process_start_time_seconds'),
        'open_fds': _first(samples, 'process_open_fds'),
        'max_fds': _first(samples, 'process_max_fds'),
        'players': _first(samples, 'players'),
        'zombies_total': _first(samples, 'zombies_total'),
        'zombies_simulated': _first(samples, 'zombies_simulated'),
        'loaded_cells': _first(samples, 'loaded_cells'),
        'fps': _first(samples, 'fps'),
        'memory_used_mb': _first(samples, 'memory_used'),
        'memory_max_mb': _first(samples, 'memory_max'),
        'sent_bps': _first(samples, 'sent_bps'),
        'received_bps': _first(samples, 'received_bps'),
        'packet_loss_total': _first(samples, 'packet_loss_total'),
    }
    return {
        'ok': True,
        'error': None,
        'url': url(),
        'fetched_at': timezone.now().isoformat(),
        'samples': len(samples),
        'metrics': metrics,
        'pz_info': _labels(samples, 'pz_info') or _labels(samples, 'pz_info_info'),
    }
