"""Login brute-force protection backed by Django's cache.

Failures are tracked per client IP and per ``(client IP, username)`` pair:

* ``LOGIN_MAX_FAILURES`` limits attempts against the same username from the
  same IP (default 5).
* ``LOGIN_MAX_IP_FAILURES`` limits attempts from one IP across any username
  (default 20), which slows down username spraying.
* ``LOGIN_FAILURE_WINDOW`` is how long failures are counted (default 15 min).
* ``LOGIN_LOCKOUT_SECONDS`` is how long a locked identifier must wait
  (default 15 min).

The default Django cache (LocMemCache) is enough for this project because the
image runs a single Gunicorn worker with threads; restarting the app clears
the counters, which is acceptable for opportunistic brute-force protection.
Behind a reverse proxy set ``LOGIN_TRUST_X_FORWARDED_FOR=1`` so each client is
identified by the first ``X-Forwarded-For`` entry instead of the proxy IP.
"""

from __future__ import annotations

import logging
import math
import time

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

_PREFIX = 'server:login'


def client_ip(request) -> str:
    """Return the client address used to group attempts."""
    if getattr(settings, 'LOGIN_TRUST_X_FORWARDED_FOR', False):
        forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
        if forwarded:
            return forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR') or 'unknown'


def _normalise(username: str | None) -> str:
    return (username or '').strip().lower()[:150]


def _pair(request, username: str | None) -> str:
    return f'{client_ip(request)}|{_normalise(username)}'


def _pair_fail_key(request, username: str | None) -> str:
    return f'{_PREFIX}:fail:pair:{_pair(request, username)}'


def _pair_lock_key(request, username: str | None) -> str:
    return f'{_PREFIX}:lock:pair:{_pair(request, username)}'


def _ip_fail_key(request) -> str:
    return f'{_PREFIX}:fail:ip:{client_ip(request)}'


def _ip_lock_key(request) -> str:
    return f'{_PREFIX}:lock:ip:{client_ip(request)}'


def _increment(key: str, timeout: int) -> int:
    """Increment a counter, creating it with ``timeout`` when missing."""
    if cache.add(key, 1, timeout):
        return 1
    try:
        return cache.incr(key)
    except ValueError:
        # The key expired between add() and incr().
        cache.set(key, 1, timeout)
        return 1


def _lock(key: str, seconds: int) -> None:
    cache.set(key, time.time() + seconds, timeout=seconds)
    logger.warning('Login lockout triggered for %s (%ss)', key, seconds)


def lockout_seconds(request, username: str | None) -> int:
    """Seconds the identifier must wait, or ``0`` when it is not locked."""
    now = time.time()
    expires = []
    for key in (
        _pair_lock_key(request, username),
        _ip_lock_key(request),
    ):
        value = cache.get(key)
        if value and value > now:
            expires.append(value)
    if not expires:
        return 0
    return max(1, math.ceil(max(expires) - now))


def register_failure(request, username: str | None) -> int:
    """Record one failed attempt and return the current lockout, if any."""
    window = max(1, int(settings.LOGIN_FAILURE_WINDOW))
    pair_limit = max(1, int(settings.LOGIN_MAX_FAILURES))
    ip_limit = max(1, int(settings.LOGIN_MAX_IP_FAILURES))
    lockout = max(1, int(settings.LOGIN_LOCKOUT_SECONDS))

    pair_count = _increment(_pair_fail_key(request, username), window)
    ip_count = _increment(_ip_fail_key(request), window)

    if pair_count >= pair_limit:
        _lock(_pair_lock_key(request, username), lockout)
    if ip_count >= ip_limit:
        _lock(_ip_lock_key(request), lockout)

    return lockout_seconds(request, username)


def reset_failures(request, username: str | None) -> None:
    """Clear the per-pair counters after a successful login.

    The per-IP counter is intentionally kept: one successful login must not
    reset throttling earned by spraying many usernames from the same address.
    """
    cache.delete_many([
        _pair_fail_key(request, username),
        _pair_lock_key(request, username),
    ])
