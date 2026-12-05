"""Create or list automatic manager database backups."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from server import db_backup


class Command(BaseCommand):
    help = (
        'Back up the manager database using the native tool for the '
        'configured engine (SQLite backup API, pg_dump or mysqldump).'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--list',
            action='store_true',
            help='List existing backups instead of creating a new one.',
        )
        parser.add_argument(
            '--if-due',
            action='store_true',
            help='Only create a backup when DB_BACKUP_INTERVAL has elapsed.',
        )

    def handle(self, *args, **options):
        if options['list']:
            backups = db_backup.list_backups()
            if not backups:
                self.stdout.write('No manager database backups found.')
                return
            for item in backups:
                self.stdout.write(
                    f"{item['updated']}  {item['size']:>12}  {item['name']}"
                )
            return

        if options['if_due'] and not db_backup.is_due():
            self.stdout.write('No backup needed yet.')
            return

        try:
            result = db_backup.create_backup()
        except db_backup.DbBackupError as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            self.style.SUCCESS(
                f"Backup created: {result['name']} "
                f"({result['size']} bytes, engine={result['engine']})"
            )
        )
        if result['pruned']:
            self.stdout.write(
                f"Removed {result['pruned']} old backup(s) beyond DB_BACKUP_KEEP."
            )
