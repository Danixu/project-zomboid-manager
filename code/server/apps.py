from django.apps import AppConfig


class ServerConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'server'

    def ready(self) -> None:
        # First feature: launch the Project Zomboid server binary at startup.
        from . import pz_server

        pz_server.autostart()

        # Register signals (auto-create UserProfile, etc.).
        from . import signals  # noqa: F401
