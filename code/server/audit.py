"""Audit trail for manager actions.

Each entry stores the acting user, action code, target, short details, client
IP and timestamp. Recording must never break the protected action, so every
database error is swallowed and logged.

Retention is finite: entries older than ``AUDIT_LOG_RETENTION_DAYS`` (default
90, editable in Application settings → Audit) are deleted opportunistically
when new entries are written (at most once per hour) and when the audit page
is opened.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from . import pz_config

logger = logging.getLogger(__name__)

_PRUNE_CACHE_KEY = 'server:audit:prune'
_PRUNE_INTERVAL = 3600

ACTION_LABELS = {
    'server.start': _('Server start'),
    'server.stop': _('Server stop'),
    'server.restart': _('Server restart'),
    'server.update': _('Server update'),
    'backup.create': _('Backup create'),
    'backup.upload': _('Backup upload'),
    'backup.delete': _('Backup delete'),
    'backup.restore': _('Backup restore'),
    'user.create': _('User create'),
    'user.update': _('User update'),
    'user.delete': _('User delete'),
    'user.delete_many': _('Users delete'),
    'group.create': _('Group create'),
    'group.update': _('Group update'),
    'group.delete': _('Group delete'),
    'group.delete_many': _('Groups delete'),
    'group.permissions': _('Group permissions update'),
    'settings.server_update': _('Server settings update'),
    'settings.advanced_update': _('Advanced server settings update'),
    'settings.sandbox_update': _('Sandbox settings update'),
    'settings.app_update': _('Application settings update'),
    'profile.update': _('Profile update'),
    'auth.login': _('Login'),
}


def action_label(action: str) -> str:
    return str(ACTION_LABELS.get(action, action))


def action_choices() -> list[tuple[str, str]]:
    return [
        (code, str(label))
        for code, label in sorted(ACTION_LABELS.items(), key=lambda item: str(item[1]))
    ]


def retention_days() -> int:
    default = getattr(settings, 'AUDIT_LOG_RETENTION_DAYS', 90)
    try:
        default = int(default)
    except (TypeError, ValueError):
        default = 90
    return max(1, pz_config.app_int('AUDIT_LOG_RETENTION_DAYS', default))


def _client_ip(request) -> str:
    try:
        from .brute_force import client_ip

        return client_ip(request)[:45]
    except Exception:  # noqa: BLE001 - audit must never fail the request
        return ''


def record(
    request,
    action: str,
    target: str = '',
    details: str = '',
    success: bool = True,
) -> None:
    """Store one audit entry. Failures are logged but never propagated."""
    try:
        from .models import AuditLog

        user = getattr(request, 'user', None)
        authenticated = bool(user and user.is_authenticated)
        AuditLog.objects.create(
            user=user if authenticated else None,
            username=user.get_username() if authenticated else '',
            action=action[:64],
            target=str(target or '')[:255],
            details=str(details or '')[:500],
            ip_address=_client_ip(request),
            success=success,
        )
        prune_if_needed()
    except Exception:  # noqa: BLE001 - auditing must never break an action
        logger.exception('Could not write audit entry %s', action)


def prune() -> int:
    """Delete entries older than the configured retention. Returns count."""
    from .models import AuditLog

    cutoff = timezone.now() - timedelta(days=retention_days())
    deleted, _details = AuditLog.objects.filter(timestamp__lt=cutoff).delete()
    return deleted


def prune_if_needed(force: bool = False) -> int:
    """Prune at most once per hour unless ``force`` is set."""
    try:
        if not force and not cache.add(_PRUNE_CACHE_KEY, 1, _PRUNE_INTERVAL):
            return 0
        return prune()
    except Exception:  # noqa: BLE001 - cleanup must never break an action
        logger.exception('Could not prune the audit log')
        return 0
