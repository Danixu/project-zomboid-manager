from django.conf import settings
from django.db import models


class UserProfile(models.Model):
    """Per-user preferences. Auto-created alongside every User."""

    THEME_DARK = 'dark'
    THEME_LIGHT = 'light'
    THEME_CHOICES = [
        (THEME_DARK, 'Dark'),
        (THEME_LIGHT, 'Light'),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='profile'
    )
    theme = models.CharField(
        max_length=16, choices=THEME_CHOICES, default=THEME_DARK
    )
    language = models.CharField(
        max_length=16, blank=True, default='',
        help_text='Default UI language code; empty = follow browser.',
    )
    avatar = models.ImageField(
        upload_to='avatars/', blank=True, null=True, default=None,
    )

    def __str__(self) -> str:
        return f'{self.user.username} profile'

    class Meta:
        permissions = [
            ('view_server_status', 'Can view server status'),
            ('change_server_status', 'Can change server status'),
            ('view_server_logs', 'Can view server logs'),
            ('change_server_config', 'Can change server config'),
            ('use_rcon', 'Can use RCON console'),
            ('manage_pz_users', 'Can manage Project Zomboid users'),
        ]


class ServerProfile(models.Model):
    """A named PZ server profile. ALL app-level options are stored in the DB
    (not on disk) so it survives containers / read-only filesystems / HA."""

    name = models.CharField(max_length=64, unique=True)
    # All exposed options for this profile (keys = pz_config field names).
    settings = models.JSONField(default=dict, blank=True)
    is_selected = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return self.name


class AppSetting(models.Model):
    """App-level key/value persisted in DB, independent of any server profile."""

    key = models.CharField(max_length=64, unique=True)
    value = models.CharField(max_length=255, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return self.key


class SystemMetricSample(models.Model):
    """One system-performance sample (CPU / RAM / disk / network).

    Written periodically by the in-process metrics sampler
    (``server.metrics_sampler``); read by the home-page performance card to
    render current values + last-hour graphs. Old rows are pruned by the
    sampler (retention window), so the table stays small.
    """

    timestamp = models.DateTimeField(db_index=True)          # wall-clock UTC
    container = models.BooleanField(default=False)           # running inside a container?

    cpu_percent = models.FloatField(default=0.0)
    cpu_count = models.IntegerField(default=0)
    cpu_effective = models.FloatField(default=0.0)

    mem_percent = models.FloatField(default=0.0)
    mem_used_bytes = models.BigIntegerField(default=0)
    mem_total_bytes = models.BigIntegerField(default=0)
    mem_available_bytes = models.BigIntegerField(default=0)
    mem_source = models.CharField(max_length=16, blank=True, default='')  # 'cgroup' | 'host'

    disk_percent = models.FloatField(default=0.0)
    disk_used_bytes = models.BigIntegerField(default=0)
    disk_total_bytes = models.BigIntegerField(default=0)
    disk_free_bytes = models.BigIntegerField(default=0)
    disk_path = models.CharField(max_length=255, blank=True, default='')

    net_rx_bytes_per_sec = models.FloatField(default=0.0)
    net_tx_bytes_per_sec = models.FloatField(default=0.0)
    net_rx_total_bytes = models.BigIntegerField(default=0)
    net_tx_total_bytes = models.BigIntegerField(default=0)

    class Meta:
        ordering = ['timestamp']

    def __str__(self) -> str:
        return f'metrics @ {self.timestamp.isoformat()}'
