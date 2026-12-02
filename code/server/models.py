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
