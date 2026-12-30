"""/api/public/dashboard, what a visitor without a ServiceNow session can see."""
import json

import pytest
from django.contrib.auth import get_user_model

from api.config_service import setProperty
from api.models import Citation, Competitor, Keyword, Score, Task

URL = '/api/public/dashboard'
KEY = 'test-key'
BRAND = 'example.com'


@pytest.fixture(autouse=True)
def configured_brand(settings, palomar_monitor_settings):
    settings.SERVICENOW_API_KEYS = [KEY]
    setProperty('target_domain', 'https://www.Example.com/')


def readDashboard(client):
    response = client.get(URL, headers={'X-API-Key': KEY})
    assert response.status_code == 200
    return response.json()['result']


@pytest.mark.parametrize('headers', [{}, {'X-API-Key': ''}, {'X-API-Key': 'wrong'}])
def test_the_key_is_required(anonymous_client, headers):
    assert anonymous_client.get(URL, headers=headers).status_code == 401


@pytest.mark.parametrize('method', ['post', 'put', 'patch', 'delete'])
def test_it_is_read_only(anonymous_client, method):
    assert getattr(anonymous_client, method)(URL, headers={'X-API-Key': KEY}).status_code in (403, 405)


def test_only_the_current_brand_is_returned(anonymous_client):
    for domain in (BRAND, 'previous-client.com'):
        Score.objects.create(brand_domain=domain, overall_score=50)
        Keyword.objects.create(brand_domain=domain, keyword=f'keyword of {domain}')
    dashboard = readDashboard(anonymous_client)
    assert len(dashboard['scores']) == 1
    assert [row['keyword']['value'] for row in dashboard['keywords']] == [f'keyword of {BRAND}']


def test_without_a_brand_no_rows_are_returned(anonymous_client):
    setProperty('target_domain', '')
    Keyword.objects.create(brand_domain='', keyword='unowned')
    assert readDashboard(anonymous_client)['keywords'] == []


def test_private_data_is_left_out(anonymous_client):
    employee = get_user_model().objects.create_user('private-login', first_name='Private Person')
    Task.objects.create(brand_domain=BRAND, task_type='technical_audit', recommendation='Fix it', assigned_to=employee)
    rival = Competitor.objects.create(brand_domain=BRAND, name='Rival', notes='private note')
    Citation.objects.create(brand_domain=BRAND, ai_engine='claude', competitor=rival)
    Keyword.objects.create(brand_domain=BRAND, keyword='shown', custom_query='private question')
    Keyword.objects.create(brand_domain=BRAND, keyword='private suggestion', status='suggested')
    for name in ('api_key', 'scan_job_error', 'scan_warnings', 'persona_problem'):
        setProperty(name, f'private {name}')

    dashboard = readDashboard(anonymous_client)
    assert 'private' not in json.dumps(dashboard).lower()
    assert dashboard['properties']['scan_warnings']
    assert dashboard['tasks'][0]['recommendation']['value'] == 'Fix it'
    assert dashboard['citations'][0]['competitor']['display_value'] == 'Rival'


def test_a_visit_creates_no_user(anonymous_client):
    readDashboard(anonymous_client)
    assert not get_user_model().objects.exists()
