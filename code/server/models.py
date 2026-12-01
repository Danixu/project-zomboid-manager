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
