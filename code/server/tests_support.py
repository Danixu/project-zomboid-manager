"""Shared helpers for the split test modules."""

from __future__ import annotations

import os
import time
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission

from . import rcon_config


def make_user(username: str, *, permissions=(), **extra):
    user = get_user_model().objects.create_user(
        username=username, password='x', **extra,
    )
    for codename in permissions:
        user.user_permissions.add(Permission.objects.get(codename=codename))
    return user


def make_perm_user(username: str, codename: str, **extra):
    return make_user(username, permissions=(codename,), **extra)


def make_rcon_config(
    password: str = 'pw',
    host: str = '127.0.0.1',
    port: int = 27015,
    timeout: float = 1.0,
):
    return rcon_config.RconConfig(
        host=host, port=port, password=password, timeout=timeout,
    )


def make_backup_files(
    cache: Path,
    kind: str,
    count: int,
    *,
    prefix: str | None = None,
    start_time: float | None = None,
) -> list[Path]:
    """Create deterministic backup ZIP placeholders for retention tests."""
    directory = cache / 'backups' / kind
    directory.mkdir(parents=True, exist_ok=True)
    prefix = prefix or {'manual': 'manual', 'uploaded': 'upload'}.get(kind, 'backup')
    base_time = time.time() if start_time is None else start_time
    paths = []
    for index in range(count):
        path = directory / f'{prefix}_2026010{index}_000000.zip'
        path.write_bytes(b'x')
        os.utime(path, (base_time + index, base_time + index))
        paths.append(path)
    return paths
