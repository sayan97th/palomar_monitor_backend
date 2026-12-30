"""Every test runs against a real MySQL test database, in the local environment."""
import os

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

os.environ['PALOMAR_MONITOR_ENV'] = 'local'


@pytest.fixture(autouse=True)
def palomar_monitor_settings(db, settings, tmp_path):
    settings.DATA_DIR = tmp_path
    settings.JOBS_DIR = tmp_path / 'jobs'
    settings.CUSTOMER_FILE = tmp_path / 'customer.json'
    settings.IS_LOCAL = True
    settings.LOCAL_DEMO = False
    settings.API_AUTH_REQUIRED = True
    settings.SCANNER_USE_STUBS = True
    settings.MAX_SCANS_PER_HOUR = 0
    settings.MANUAL_SCAN_COOLDOWN_HOURS = 0
    settings.MAX_MANUAL_SCANS_PER_30_DAYS = 0
    from api.seed import seedProperties
    seedProperties()


@pytest.fixture
def client():
    """Signed in as a staff user. Tests of signing in itself use anonymous_client."""
    signed_in_client = Client()
    signed_in_client.force_login(get_user_model().objects.create_user('test.admin', is_staff=True))
    return signed_in_client


@pytest.fixture
def anonymous_client():
    return Client()
