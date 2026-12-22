from django.apps import AppConfig
from django.db.models.signals import post_migrate


def seedAfterMigrate(sender, **kwargs):
    from api.seed import seedProperties
    seedProperties()


class ApiConfig(AppConfig):
    name = 'api'
    verbose_name = 'Palomar Monitor'

    def ready(self):
        # After every migrate, so a property added in a new version gets its default.
        post_migrate.connect(seedAfterMigrate, sender=self)
