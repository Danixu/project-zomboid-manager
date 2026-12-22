"""Manager (Django app) version and GitHub release check.

The installed version comes from ``ProjectZomboidManager.__version__``. The
latest published release is queried from the GitHub API, falling back to the
repository tags list when there is no published release. Results are cached so
the status stream can safely poll the cached snapshot.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote

from ProjectZomboidManager import __version__

logger = logging.getLogger(__name__)

APP_VERSION = __version__
REPO = 'Danixu/project-zomboid-manager'
RELEASES_API = f'https://api.github.com/repos/{REPO}/releases/latest'
TAGS_API = f'https://api.github.com/repos/{REPO}/tags'
RELEASES_PAGE = f'https://github.com/{REPO}/releases'
USER_AGENT = f'ProjectZomboidManager/{APP_VERSION}'

CACHE_TTL = 6 * 60 * 60.0
ERROR_CACHE_TTL = 10 * 60.0
REQUEST_TIMEOUT = 10.0

_CACHE: tuple[float, str | None, str, str] | None = None
_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_CHECKING = False


def _format_version(value: str | None) -> str:
    text = str(value or '').strip().lstrip('vV')
    if re.fullmatch(r'\d{8}', text):
        return f'{text[:4]}.{text[4:6]}.{text[6:8]}'
    return text


def _version_key(value: str | None) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r'\d+', _format_version(value)))


def current_version() -> str:
    return _format_version(APP_VERSION) or APP_VERSION


def _get_json(url: str):
    request = urllib.request.Request(
        url,
        headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': USER_AGENT,
        },
    )
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        return json.loads(response.read().decode('utf-8', errors='replace'))


def _fetch_latest() -> tuple[str | None, str, str]:
    try:
        data = _get_json(RELEASES_API)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            return None, '', 'network-error'
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, '', 'network-error'
    except ValueError:
        return None, '', 'parse-error'
    else:
        if isinstance(data, dict):
            tag = str(data.get('tag_name') or '').strip()
            url = str(data.get('html_url') or RELEASES_PAGE)
            if tag:
                return _format_version(tag), url, ''

    # No GitHub Release published yet: pick the highest repository tag.
    try:
        tags = _get_json(TAGS_API)
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, '', 'network-error'
    except ValueError:
        return None, '', 'parse-error'
    if not isinstance(tags, list):
        return None, '', 'parse-error'
    names = [
        str(item.get('name') or '').strip()
        for item in tags
        if isinstance(item, dict) and str(item.get('name') or '').strip()
    ]
    if not names:
        return None, '', 'parse-error'
    latest = max(names, key=_version_key)
    return (
        _format_version(latest),
        f'https://github.com/{REPO}/releases/tag/{quote(latest, safe="")}',
        '',
    )


def _result(latest: str | None, url: str, error: str) -> dict:
    current = current_version()
    return {
        'ok': bool(latest),
        'checking': False,
        'current': current,
        'latest': latest or '',
        'update_available': bool(
            latest and _version_key(latest) > _version_key(current)
        ),
        'url': url or RELEASES_PAGE,
        'error': error,
    }


def _cached_result() -> dict | None:
    global _CACHE
    if _CACHE is None:
        return None
    entry = _CACHE
    if time.monotonic() >= entry[0]:
        return None
    latest, url, error = entry[1], entry[2], entry[3]
    return _result(latest, url, error)


def cached_check() -> dict:
    """Current result without contacting GitHub. checking=True if cold."""
    result = _cached_result()
    if result is not None:
        return result
    return {
        'ok': False,
        'checking': True,
        'current': current_version(),
        'latest': '',
        'update_available': False,
        'url': RELEASES_PAGE,
        'error': '',
    }


def _cached_latest() -> tuple[str | None, str, str]:
    global _CACHE
    cached = _cached_result()
    if cached is not None:
        return cached['latest'] or None, cached['url'], cached['error']
    with _LOCK:
        cached = _cached_result()
        if cached is not None:
            return cached['latest'] or None, cached['url'], cached['error']
        latest, url, error = _fetch_latest()
        ttl = CACHE_TTL if latest else ERROR_CACHE_TTL
        _CACHE = (time.monotonic() + ttl, latest, url, error)
        return latest, url, error


def check() -> dict:
    """Synchronous version check (usually cached)."""
    latest, url, error = _cached_latest()
    return _result(latest, url, error)


def _warm() -> None:
    global _CHECKING
    try:
        latest, _url, _error = _cached_latest()
        if latest:
            logger.info(
                'Application version check: installed=%s latest=%s',
                current_version(), latest,
            )
    finally:
        with _STATE_LOCK:
            _CHECKING = False


def start_check_async() -> None:
    """Start a background GitHub release check when the cache is cold."""
    global _CHECKING
    if _cached_result() is not None:
        return
    with _STATE_LOCK:
        if _CHECKING:
            return
        _CHECKING = True
    threading.Thread(target=_warm, name='app-update-check', daemon=True).start()
