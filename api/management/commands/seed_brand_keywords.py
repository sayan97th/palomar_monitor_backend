from django.core.management.base import BaseCommand, CommandError

from api import seed


class Command(BaseCommand):
    help = 'Load the 97th Floor brand and keywords. Existing rows are kept, but a deleted keyword comes back.'

    def handle(self, *args, **options):
        try:
            counts = seed.seedBrandKeywords()
        except ValueError as error:
            raise CommandError(str(error))
        self.stdout.write(
            f"Keywords for {seed.BRAND_DOMAIN}: {counts['active']} active, {counts['suggested']} suggested, "
            f"{counts['existing']} already there.")
