"""The test runner swaps the email backend for an in-memory outbox, so nothing is sent."""
from django.conf import settings
from django.core import mail
from django.core.management import call_command


def test_send_test_email_uses_the_configured_sender():
    call_command('send_test_email', 'someone@example.com')

    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ['someone@example.com']
    assert mail.outbox[0].from_email == settings.DEFAULT_FROM_EMAIL
