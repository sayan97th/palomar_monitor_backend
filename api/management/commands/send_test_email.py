from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Send one test email through the configured service. A failure is raised, not hidden.'

    def add_arguments(self, parser):
        parser.add_argument('recipient')

    def handle(self, *args, **options):
        recipient = options['recipient']
        send_mail(
            'Palomar Monitor test email',
            f'This test email was sent through {settings.MAIL_MAILER}.',
            None,
            [recipient],
        )
        self.stdout.write(f'Sent a test email to {recipient} through {settings.MAIL_MAILER}.')
