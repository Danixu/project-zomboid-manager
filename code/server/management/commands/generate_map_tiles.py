"""Generate persistent WebP map tiles for one or all configured maps."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from server import pz_tiles


class Command(BaseCommand):
    help = (
        'Generate the persistent map tile pyramid for the configured maps '
        '(or only the maps passed with --map).'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--map',
            action='append',
            dest='maps',
            default=None,
            help='Map name to generate. Repeatable. Default: all configured maps.',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Regenerate even when the current version already exists.',
        )

    def handle(self, *args, **options):
        names = options['maps'] or pz_tiles.configured_maps()
        if not names:
            raise CommandError('No configured maps with a worldmap image were found.')
        results = pz_tiles.generate_sync(names, force=options['force'])
        for result in results:
            self.stdout.write(
                f"{result['map']}: {result['status']} "
                f"({result.get('version') or '—'})"
            )
            if result.get('error'):
                self.stderr.write(f"  {result['error']}")
        failed = [item for item in results if item['status'] != 'ready']
        if failed:
            raise CommandError(f'{len(failed)} map(s) could not be generated.')
