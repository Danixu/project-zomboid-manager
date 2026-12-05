from django.apps import AppConfig


class ServerConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'server'

    def ready(self) -> None:
        # Apply DB-backed log rotation settings before the rest of the app logs.
        from . import logging_setup

        logging_setup.configure()

        # First feature: launch the Project Zomboid server binary at startup.
        from . import pz_config, pz_server

        # Create/secure the default profile before anything tries to launch PZ.
        # Skipped automatically for migrate/test/collectstatic/shell/...
        pz_config.ensure_default_profile()

        # `docker stop` sends SIGTERM to PID 1: turn it into `quit` on the PZ
        # console so the world is saved before the container exits.
        pz_server.install_shutdown_handlers()
        pz_server.autostart()

        # Start the system-metrics sampler (CPU/RAM/disk/network history) and
        # register signals (auto-create UserProfile, etc.).
        from . import (
            metrics_sampler,
            signals,  # noqa: F401
        )

        try:
            metrics_sampler.start()
        except Exception:  # noqa: BLE001 - metrics must never block startup
            import logging

            logging.getLogger(__name__).exception('metrics sampler failed to start')

        # Make sure persistent media directories exist before the samplers and
        # the tile generator start writing to them.
        from . import storage_setup

        storage_setup.ensure_directories()

        # Generate the persistent map tile pyramid once per map version.
        from . import pz_tiles

        try:
            pz_tiles.ensure_async()
        except Exception:  # noqa: BLE001 - tile generation must never block startup
            import logging

            logging.getLogger(__name__).exception(
                'Map tile generation failed to start'
            )

        # Start automatic manager database backups (SQLite/pg_dump/mysqldump).
        from . import db_backup_scheduler

        try:
            db_backup_scheduler.start()
        except Exception:  # noqa: BLE001 - backups must never block startup
            import logging

            logging.getLogger(__name__).exception(
                'DB backup scheduler failed to start'
            )

        # Start the Project Zomboid stats sampler (players/zombies/FPS/...).
        from . import pz_stats_sampler

        try:
            pz_stats_sampler.start()
        except Exception:  # noqa: BLE001 - metrics must never block startup
            import logging

            logging.getLogger(__name__).exception('PZ stats sampler failed to start')
