"""The contract with the ServiceNow proxy, src/server/palomar-proxy.ts in the frontend project."""
import pytest
from django.contrib.auth import get_user_model

from api.models import Task

CONFIG = '/api/config'
KEY = 'test-key'


@pytest.fixture(autouse=True)
def servicenow_keys(settings):
    settings.SERVICENOW_API_KEYS = ['old-key', KEY]


def proxyHeaders(**overrides):
    headers = {
        'X-API-Key': KEY,
        'X-Palomar-Instance': 'dev123',
        'X-Palomar-User-Id': 'a' * 32,
        'X-Palomar-User-Login': 'jose.nunez',
        'X-Palomar-User-Name': 'Jos%C3%A9%20N%C3%BA%C3%B1ez',
        'X-Palomar-User-Email': 'jose%40example.com',
        'X-Palomar-User-Is-Admin': 'false',
    }
    headers.update(overrides)
    return headers


def getProxyUser():
    return get_user_model().objects.get(username__startswith='servicenow.')


def test_the_proxy_headers_identify_the_user(anonymous_client):
    for _ in range(2):
        response = anonymous_client.get(CONFIG, headers=proxyHeaders())
        assert response.status_code == 200
    result = response.json()['result']
    assert (result['user_name'], result['user_email']) == ('José Núñez', 'jose@example.com')
    assert result['is_admin'] is False
    assert not getProxyUser().has_usable_password()


def test_any_configured_key_works_so_keys_can_rotate(anonymous_client):
    assert anonymous_client.get(CONFIG, headers=proxyHeaders(**{'X-API-Key': 'old-key'})).status_code == 200


@pytest.mark.parametrize('key', ['', 'wrong', 'clé'])
def test_a_bad_key_is_refused_even_with_a_session(client, key):
    assert client.get(CONFIG, headers=proxyHeaders(**{'X-API-Key': key})).status_code == 401
    assert not get_user_model().objects.filter(username__startswith='servicenow.').exists()


def test_no_configured_key_refuses_every_proxy_call(anonymous_client, settings):
    settings.SERVICENOW_API_KEYS = []
    for key in ('', KEY):
        assert anonymous_client.get(CONFIG, headers=proxyHeaders(**{'X-API-Key': key})).status_code == 401


def test_user_headers_without_a_key_are_ignored(anonymous_client):
    headers = proxyHeaders(**{'X-Palomar-User-Is-Admin': 'true'})
    del headers['X-API-Key']
    assert anonymous_client.get(CONFIG, headers=headers).status_code == 401


@pytest.mark.parametrize('missing', ['X-Palomar-Instance', 'X-Palomar-User-Id'])
def test_an_unidentified_user_is_refused(anonymous_client, missing):
    assert anonymous_client.get(CONFIG, headers=proxyHeaders(**{missing: ''})).status_code == 401


def test_the_admin_role_is_read_on_every_call_and_never_stored(anonymous_client):
    def rename(is_admin):
        return anonymous_client.patch(CONFIG, {'brand_name': 'x'}, content_type='application/json',
                                      headers=proxyHeaders(**{'X-Palomar-User-Is-Admin': is_admin})).status_code
    assert rename('true') == 200
    assert getProxyUser().is_staff is False
    assert rename('false') == 403


def test_a_changed_profile_is_updated_and_a_deactivated_user_is_refused(anonymous_client):
    anonymous_client.get(CONFIG, headers=proxyHeaders())
    anonymous_client.get(CONFIG, headers=proxyHeaders(**{'X-Palomar-User-Name': 'New%20Name'}))
    user = getProxyUser()
    assert user.get_full_name() == 'New Name'
    user.is_active = False
    user.save()
    assert anonymous_client.get(CONFIG, headers=proxyHeaders()).status_code == 401


def test_a_task_can_be_assigned_to_a_servicenow_user(anonymous_client):
    listed = anonymous_client.get('/api/users', headers=proxyHeaders()).json()['result']
    user_id = next(row['id']['value'] for row in listed if row['name']['value'] == 'José Núñez')
    task = Task.objects.create(task_type='content_update', recommendation='x')
    response = anonymous_client.patch(f'/api/tables/tasks/{task.pk}', {'assigned_to': user_id},
                                      content_type='application/json', headers=proxyHeaders())
    assert response.json()['result']['assigned_to']['display_value'] == 'José Núñez'


def test_a_servicenow_user_does_not_block_password_sign_in_with_the_same_email(anonymous_client):
    anonymous_client.get(CONFIG, headers=proxyHeaders())
    get_user_model().objects.create_user('jose', email='jose@example.com', password='correct')
    response = anonymous_client.post('/api/auth/login', {'email': 'jose@example.com', 'password': 'correct'},
                                     content_type='application/json')
    assert response.status_code == 200
