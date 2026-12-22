"""HTTP behaviour the dashboard depends on."""
import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import identify_hasher, make_password

from api.config_service import getProperty, setProperty
from api.models import Citation, Competitor, Keyword
from api.seed import BRAND_DOMAIN, BRAND_KEYWORDS, DEFAULT_USER, seedBrandKeywords, seedDefaultUser, seedLocal

KEYWORDS = '/api/tables/keywords'
TASKS = '/api/tables/tasks'
CITATIONS = '/api/tables/citations'
COMPETITORS = '/api/tables/competitors'
CONFIG = '/api/config'
PROVISION = '/api/scan/provision'


def postJson(client, url, body):
    return client.post(url, body, content_type='application/json')


def patchJson(client, url, body):
    return client.patch(url, body, content_type='application/json')


def test_brand_keywords_are_seeded_valid_and_editable_without_connecting_the_scanner(client):
    assert len({row[0] for row in BRAND_KEYWORDS}) == len(BRAND_KEYWORDS)
    assert seedBrandKeywords() == {'active': len(BRAND_KEYWORDS), 'suggested': 0, 'existing': 0}
    for keyword in Keyword.objects.all():
        keyword.full_clean()
    assert getProperty('target_domain') == BRAND_DOMAIN
    assert getProperty('brand_type') == 'agency'
    assert getProperty('setup_complete') == 'true'
    assert getProperty('api_key') == ''

    listed = client.get(f'{KEYWORDS}?brand_domain={BRAND_DOMAIN}&limit=1&order=priority').json()['result'][0]
    assert patchJson(client, f"{KEYWORDS}/{listed['id']['value']}", {'priority': 'low'}).status_code == 200


def test_seeding_brand_keywords_again_keeps_edits(client):
    seedBrandKeywords()
    edited = Keyword.objects.get(keyword='seo agency')
    edited.priority = 'low'
    edited.status = 'rejected'
    edited.save()
    setProperty('brand_name', 'Edited')

    assert seedBrandKeywords() == {'active': 0, 'suggested': 0, 'existing': len(BRAND_KEYWORDS)}
    edited.refresh_from_db()
    assert (edited.priority, edited.status) == ('low', 'rejected')
    assert getProperty('brand_name') == 'Edited'


def test_seeding_brand_keywords_respects_the_active_limit(client):
    setProperty('license_tier', 'free')
    counts = seedBrandKeywords()
    assert counts['active'] == 5
    assert counts['suggested'] == len(BRAND_KEYWORDS) - 5


def test_seeding_brand_keywords_refuses_another_brand(client):
    setProperty('target_domain', 'other.com')
    with pytest.raises(ValueError):
        seedBrandKeywords()
    assert Keyword.objects.count() == 0
    assert getProperty('setup_complete') != 'true'


def test_table_round_trip_with_display_values(client):
    created = postJson(client, TASKS, {
        'task_type': 'ai_optimization', 'recommendation': 'Do it', 'impact_estimate': 'high'})
    assert created.status_code == 201
    result = created.json()['result']
    assert result['state'] == {'display_value': 'Open', 'value': 'open'}
    record_id = result['id']['value']

    patched = patchJson(client, f'{TASKS}/{record_id}', {'state': {'value': 'resolved'}})
    assert patched.json()['result']['state']['value'] == 'resolved'

    assert client.delete(f'{TASKS}/{record_id}').status_code == 204
    assert client.get(f'{TASKS}/{record_id}').status_code == 404


def test_filters_order_by_choice_sequence(client):
    for keyword, priority, status in (('a', 'low', 'active'), ('b', 'critical', 'active'), ('c', 'high', 'suggested')):
        postJson(client, KEYWORDS, {'keyword': keyword, 'priority': priority, 'status': status})
    rows = client.get(KEYWORDS, {'status': 'active', 'order': 'priority'}).json()['result']
    assert [row['keyword']['value'] for row in rows] == ['b', 'a']
    rows = client.get(KEYWORDS, {'status': 'active', 'order': '-priority'}).json()['result']
    assert [row['keyword']['value'] for row in rows] == ['a', 'b']


def test_numbers_order_numerically_and_read_as_strings(client):
    for keyword, rank in (('a', 10), ('b', 9.5), ('c', 100)):
        postJson(client, KEYWORDS, {'keyword': keyword, 'rank_position': rank})
    rows = client.get(KEYWORDS, {'order': 'rank_position'}).json()['result']
    assert [row['rank_position']['value'] for row in rows] == ['9.5', '10', '100']


def test_limit_offset_fields_and_total_count(client):
    for keyword in ('alpha', 'beta', 'gamma'):
        postJson(client, KEYWORDS, {'keyword': keyword})
    response = client.get(KEYWORDS, {'limit': '1', 'offset': '1', 'fields': 'id,keyword'})
    rows = response.json()['result']
    assert [row['keyword']['value'] for row in rows] == ['beta']
    assert set(rows[0]) == {'id', 'keyword'}
    assert response.headers['X-Total-Count'] == '3'


def test_unknown_table_and_field_are_refused(client):
    assert client.get('/api/tables/auth_user').status_code == 400
    assert client.get(KEYWORDS, {'password': 'x'}).status_code == 400
    assert client.get(KEYWORDS, {'order': 'nope'}).status_code == 400
    assert postJson(client, KEYWORDS, {'keyword': 'x', 'nope': 1}).status_code == 400


def test_invalid_values_are_refused_with_the_field_named(client):
    response = postJson(client, TASKS, {'task_type': 'made_up', 'recommendation': 'x'})
    assert response.status_code == 400
    assert 'task_type' in response.json()['error']['message']


def test_id_and_timestamps_cannot_be_written(client):
    record_id = postJson(client, KEYWORDS, {'keyword': 'a'}).json()['result']['id']['value']
    patchJson(client, f'{KEYWORDS}/{record_id}', {'id': '999', 'created_at': '2001-01-01 00:00:00'})
    row = client.get(f'{KEYWORDS}/{record_id}').json()['result']
    assert row['id']['value'] == record_id
    assert not row['created_at']['value'].startswith('2001')


def test_write_requires_a_json_content_type(client):
    response = client.post(TASKS, data='{"task_type":"x"}', content_type='text/plain')
    assert response.status_code == 415


def test_keyword_limit_by_license_tier(client):
    setProperty('license_tier', 'free')
    for index in range(5):
        assert postJson(client, KEYWORDS, {'keyword': f'k{index}', 'status': 'active'}).status_code == 201
    assert postJson(client, KEYWORDS, {'keyword': 'k5', 'status': 'active'}).status_code == 403
    assert postJson(client, KEYWORDS, {'keyword': 'k6', 'status': 'suggested'}).status_code == 201


def test_reference_display_values_and_clearing_a_reference(client):
    seedLocal(with_demo=False)
    avery = get_user_model().objects.get(username='avery.chen')
    task_id = postJson(client, TASKS, {
        'task_type': 'content_update', 'recommendation': 'x', 'assigned_to': str(avery.pk)}).json()['result']['id']['value']
    assigned = client.get(f'{TASKS}/{task_id}').json()['result']['assigned_to']
    assert assigned == {'value': str(avery.pk), 'display_value': 'Avery Chen'}

    cleared = patchJson(client, f'{TASKS}/{task_id}', {'assigned_to': ''}).json()['result']['assigned_to']
    assert cleared == {'value': '', 'display_value': ''}
    assert postJson(client, TASKS, {
        'task_type': 'content_update', 'recommendation': 'x', 'assigned_to': '999999'}).status_code == 400

    competitor = Competitor.objects.create(name='Rival', brand_domain='example.com')
    Citation.objects.create(ai_engine='claude', competitor=competitor)
    rows = client.get(CITATIONS).json()['result']
    assert rows[0]['competitor']['display_value'] == 'Rival'
    assert rows[0]['ai_engine']['display_value'] == 'Claude'


def test_removing_a_competitor_removes_its_citations(client):
    competitor = Competitor.objects.create(name='Rival')
    Citation.objects.create(ai_engine='claude', competitor=competitor)
    Citation.objects.create(ai_engine='claude')
    assert client.delete(f'{COMPETITORS}/{competitor.pk}').status_code == 204
    assert [row.competitor_id for row in Citation.objects.all()] == [None]


def test_config_blanks_the_api_key_and_blocks_the_license_tier(client):
    response = patchJson(client, CONFIG, {'api_key': 'secret'})
    assert response.json()['result']['updated'] == ['api_key']
    assert client.get(CONFIG).json()['result']['properties']['api_key'] == ''
    assert getProperty('api_key') == 'secret'

    blocked = patchJson(client, CONFIG, {'license_tier': 'free'})
    assert blocked.status_code == 400
    assert getProperty('license_tier') == 'premium'


@pytest.mark.parametrize('key,value', [
    ('setup_complete', 'maybe'),
    ('brand_type', 'nope'),
    ('baseline_reset', 'not json'),
    ('invented', 'x'),
])
def test_config_rejects_bad_values(client, key, value):
    assert patchJson(client, CONFIG, {key: value}).status_code == 400


def test_users_are_filtered_and_expose_no_email(client):
    seedLocal(with_demo=False)
    users = client.get('/api/users?q=avery').json()['result']
    assert [set(user) for user in users] == [{'id', 'name'}]
    assert users[0]['name']['display_value'] == 'Avery Chen'


def test_provision_returns_a_key_the_scan_job_can_use(client):
    response = postJson(client, PROVISION, {'customer_id': 'acme', 'brand_domain': 'example.com'})
    assert response.status_code == 201
    assert response.json()['api_key'].startswith('pmon_')
    assert response.json()['api_base'] == '/api/scan'
    assert postJson(client, PROVISION, {}).status_code == 400


def test_unknown_routes_answer_with_json(client):
    response = client.get('/api/nope')
    assert response.status_code == 404
    assert response.json()['status'] == 'failure'


LOGIN = '/api/auth/login'
LOGOUT = '/api/auth/logout'
ME = '/api/auth/me'


def createUser(username='admin', email='admin@example.com', **extra):
    return get_user_model().objects.create_user(username, email=email, password='correct', **extra)


def test_every_route_needs_a_session_except_health_and_login(anonymous_client):
    for url in (CONFIG, KEYWORDS, ME, '/api/users'):
        response = anonymous_client.get(url)
        assert response.status_code == 401
        # A Basic challenge would open the browser's own dialog over the login page.
        assert 'WWW-Authenticate' not in response
    assert postJson(anonymous_client, PROVISION, {}).status_code == 401
    assert anonymous_client.get('/api/health').status_code == 200


def test_a_good_password_opens_a_session(anonymous_client):
    createUser(first_name='Ada', last_name='Admin', is_staff=True)
    response = postJson(anonymous_client, LOGIN, {'email': 'ADMIN@example.com', 'password': 'correct'})
    assert response.status_code == 200
    assert response.json()['result'] == {'email': 'admin@example.com', 'name': 'Ada Admin', 'is_admin': True}
    assert anonymous_client.get(CONFIG).status_code == 200
    assert anonymous_client.get(ME).json()['result']['email'] == 'admin@example.com'


def test_signing_in_replaces_the_session_key(anonymous_client):
    createUser()
    session = anonymous_client.session
    session['before'] = True
    session.save()
    before = session.session_key
    postJson(anonymous_client, LOGIN, {'email': 'admin@example.com', 'password': 'correct'})
    assert anonymous_client.session.session_key != before


@pytest.mark.parametrize('email, password', [
    ('admin@example.com', 'wrong'),
    ('nobody@example.com', 'correct'),
    # The username is not an email, even though the user exists.
    ('admin', 'correct'),
])
def test_bad_credentials_are_refused_with_one_message(anonymous_client, email, password):
    createUser()
    response = postJson(anonymous_client, LOGIN, {'email': email, 'password': password})
    assert response.status_code == 401
    assert response.json()['error']['message'] == 'Incorrect email or password'
    assert anonymous_client.get(CONFIG).status_code == 401


@pytest.mark.parametrize('body', [{}, {'email': 'a@example.com'}, {'email': 1, 'password': 2}, ['x'], {'email': ' ', 'password': 'x'}])
def test_a_malformed_sign_in_is_refused(anonymous_client, body):
    assert postJson(anonymous_client, LOGIN, body).status_code == 400


def test_sign_in_only_accepts_a_json_post(anonymous_client):
    assert anonymous_client.get(LOGIN).status_code == 405
    assert anonymous_client.post(LOGIN, {'email': 'a', 'password': 'b'}).status_code == 415


def test_an_inactive_user_cannot_sign_in(anonymous_client):
    createUser(is_active=False)
    assert postJson(anonymous_client, LOGIN, {'email': 'admin@example.com', 'password': 'correct'}).status_code == 401


def test_a_deactivated_user_loses_their_session(anonymous_client):
    user = createUser()
    postJson(anonymous_client, LOGIN, {'email': 'admin@example.com', 'password': 'correct'})
    user.is_active = False
    user.save()
    assert anonymous_client.get(CONFIG).status_code == 401


def test_signing_out_ends_the_session(anonymous_client):
    createUser()
    postJson(anonymous_client, LOGIN, {'email': 'admin@example.com', 'password': 'correct'})
    assert anonymous_client.get(LOGOUT).status_code == 405
    assert anonymous_client.post(LOGOUT).status_code == 204
    assert anonymous_client.get(CONFIG).status_code == 401


def test_the_default_user_is_seeded_once_and_can_sign_in(anonymous_client, monkeypatch):
    monkeypatch.setitem(DEFAULT_USER, 'password_hash', make_password('first-password'))
    assert seedDefaultUser() == 'created'
    response = postJson(anonymous_client, LOGIN, {'email': DEFAULT_USER['email'], 'password': 'first-password'})
    assert response.status_code == 200
    assert anonymous_client.get(CONFIG).json()['result']['is_admin'] is True

    monkeypatch.setitem(DEFAULT_USER, 'password_hash', make_password('second-password'))
    assert seedDefaultUser() == 'exists'
    assert get_user_model().objects.get(email=DEFAULT_USER['email']).check_password('first-password')


def test_the_seeder_holds_a_real_password_hash():
    assert identify_hasher(DEFAULT_USER['password_hash']).algorithm == 'pbkdf2_sha256'


def test_only_staff_can_change_config_or_connect_the_scanner(anonymous_client):
    createUser('viewer', 'viewer@example.com')
    postJson(anonymous_client, LOGIN, {'email': 'viewer@example.com', 'password': 'correct'})

    assert anonymous_client.get(CONFIG).json()['result']['is_admin'] is False
    assert patchJson(anonymous_client, CONFIG, {'brand_name': 'x'}).status_code == 403
    assert postJson(anonymous_client, PROVISION, {'customer_id': 'a', 'brand_domain': 'b'}).status_code == 403


def test_the_scan_routes_are_not_reachable_over_http(client):
    # Scans must only ever start in the run_scan_job process.
    assert client.post('/api/scan/v1/scans', {'keywords': []}, content_type='application/json').status_code == 404


def test_keyword_rows_are_real_columns():
    keyword = Keyword.objects.create(keyword='kw', rank_position=3, aio_presence=True)
    keyword.refresh_from_db()
    assert keyword.rank_position == 3
    assert keyword.aio_presence is True
