from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from api import seed


class Command(BaseCommand):
    help = 'Create the local users, plus the demo brand when LOCAL_DEMO is on. Safe to repeat.'

    def handle(self, *args, **options):
        if not settings.IS_LOCAL:
            raise CommandError('seed_local only runs with PALOMAR_MONITOR_ENV=local.')
        seed.seedLocal(with_demo=settings.LOCAL_DEMO)
