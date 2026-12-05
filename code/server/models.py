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
            ('view_live_map', 'Can view the live player map'),
            ('view_audit_log', 'Can view the audit log'),
            ('view_application_logs', 'Can view application logs'),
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


class PzMetricSample(models.Model):
    """One Project Zomboid RCON statistics sample.

    Written by ``server.pz_stats_sampler`` from the native RCON ``stats``
    command. Kept separate from container/system metrics because these are
    game-world numbers (players, zombies, cells, FPS, heap, network) and only
    exist while the PZ server is running.
    """

    timestamp = models.DateTimeField(db_index=True)
    servername = models.CharField(max_length=64, blank=True, default='')

    players = models.IntegerField(default=0)
    zombies_total = models.IntegerField(default=0)
    zombies_simulated = models.IntegerField(default=0)
    zombies_loaded = models.IntegerField(default=0)
    loaded_cells = models.IntegerField(default=0)
    animals_instances = models.IntegerField(default=0)

    fps = models.FloatField(default=0.0)
    memory_used_mb = models.FloatField(default=0.0)
    memory_max_mb = models.FloatField(default=0.0)
    update_period_ms = models.FloatField(default=0.0)

    net_tx_bps = models.FloatField(default=0.0)
    net_rx_bps = models.FloatField(default=0.0)
    packet_loss = models.FloatField(default=0.0)

    kills_today = models.IntegerField(default=0)
    player_deaths_today = models.IntegerField(default=0)
    zombified_today = models.IntegerField(default=0)
    burned_corpses_today = models.IntegerField(default=0)

    class Meta:
        ordering = ['timestamp']
        indexes = [
            models.Index(fields=['servername', 'timestamp']),
        ]

    def __str__(self) -> str:
        return f'pz metrics @ {self.timestamp.isoformat()}'


class AuditLog(models.Model):
    """One audited manager action, kept for a bounded retention period."""

    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='audit_entries',
    )
    username = models.CharField(max_length=150, blank=True, default='')
    action = models.CharField(max_length=64, db_index=True)
    target = models.CharField(max_length=255, blank=True, default='')
    details = models.CharField(max_length=500, blank=True, default='')
    ip_address = models.CharField(max_length=45, blank=True, default='')
    success = models.BooleanField(default=True)

    class Meta:
        ordering = ['-timestamp']
        verbose_name = 'audit entry'
        verbose_name_plural = 'audit entries'

    def __str__(self) -> str:
        return f'{self.timestamp.isoformat()} {self.username or "-"} {self.action}'
