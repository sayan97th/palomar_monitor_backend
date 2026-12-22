from django.core.management.base import BaseCommand

from api import seed


class Command(BaseCommand):
    help = 'Create the default admin in the database. Safe to repeat.'

    def handle(self, *args, **options):
        outcome = seed.seedDefaultUser()
        self.stdout.write(f"Default user {seed.DEFAULT_USER['email']}: {outcome}.")
