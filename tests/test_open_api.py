"""API_AUTH_REQUIRED=false, which opens the API without a key."""
import pytest

CONFIG = '/api/config'
PROXY_USER = {
    'X-Palomar-Instance': 'dev123',
    'X-Palomar-User-Id': 'a' * 32,
    'X-Palomar-User-Name': 'Ana',
    'X-Palomar-User-Is-Admin': 'true',
}


@pytest.fixture(autouse=True)
def open_api(settings):
    settings.API_AUTH_REQUIRED = False
    settings.SERVICENOW_API_KEYS = []


@pytest.mark.parametrize('path', [CONFIG, '/api/auth/me', '/api/users', '/api/tables/keywords'])
@pytest.mark.parametrize('headers', [{}, {'X-API-Key': 'wrong'}, PROXY_USER])
def test_reads_need_no_key(anonymous_client, path, headers):
    assert anonymous_client.get(path, headers=headers).status_code == 200


def test_the_proxy_user_keeps_their_name_and_role(anonymous_client):
    result = anonymous_client.get(CONFIG, headers=PROXY_USER).json()['result']
    assert (result['user_name'], result['is_admin']) == ('Ana', True)
    response = anonymous_client.patch(CONFIG, {'brand_name': 'x'}, content_type='application/json', headers=PROXY_USER)
    assert response.status_code == 200


def test_a_call_that_names_no_user_is_not_staff(anonymous_client):
    response = anonymous_client.patch(CONFIG, {'brand_name': 'x'}, content_type='application/json')
    assert response.status_code == 403
