"""Scan payload rules and the scan job state machine."""
from datetime import datetime, timedelta, timezone

import pytest

from api import scan_job, scan_service
from api.config_service import getProperty, setProperty
from api.models import ApiKey, Citation, Competitor, Keyword, ScanJob, Score, Task
from api.scan_payload import applyScanPayload, validateScanPayload

BRAND = 'example.com'


def utcIso(**offset):
    return (datetime.now(timezone.utc) + timedelta(**offset)).strftime('%Y-%m-%dT%H:%M:%SZ')


def validPayload(**overrides):
    payload = {
        'scan_id': 'scan-1',
        'brand_domain': BRAND,
        'scan_date': utcIso(),
        'scores': {'overall': 70, 'seo': 60, 'aio': 80, 'trend': 'stable'},
        'citations': [{'ai_engine': 'gemini', 'cited_url': 'https://a.example/x', 'query': 'q'}],
        'keywords': [{'keyword': 'kw', 'rank_position': 3, 'aio_presence': True}],
        'tasks': [{'task_type': 'content_update', 'recommendation': 'Write more'}],
        'keyword_history': [{'keyword': 'kw', 'brand_citation_count': 1, 'aio_present': True}],
    }
    payload.update(overrides)
    return payload


def test_valid_payload_has_no_errors():
    assert validateScanPayload(validPayload()) == []


@pytest.mark.parametrize('overrides,expected', [
    ({'scores': {'overall': 9999, 'seo': 1, 'aio': 1}}, 'scores.overall'),
    ({'scores': {'overall': True, 'seo': 1, 'aio': 1}}, 'scores.overall'),
    ({'scores': {'overall': 1, 'seo': 1, 'aio': 1, 'trend': 'improvinggg'}}, 'scores.trend'),
    ({'scan_date': '2001-01-01T00:00:00Z'}, 'scan_date'),
    ({'citations': [{'ai_engine': 'bing'}]}, 'ai_engine'),
    ({'citations': [{'ai_engine': 'claude', 'cited_url': 'javascript:alert(1)'}]}, 'cited_url'),
    ({'citations': [{'ai_engine': 'claude', 'competitor_id': 'nope'}]}, 'competitor_id'),
    ({'tasks': [{'task_type': 'content_update'}]}, 'recommendation'),
    ({'keywords': 'not a list'}, 'keywords must be an array'),
    ({'scan_health': {'warnings': ['ok', 5]}}, 'scan_health.warnings'),
    ({'license_tier': 'gold'}, 'license_tier'),
])
def test_invalid_payloads_name_the_failing_field(overrides, expected):
    assert any(expected in error for error in validateScanPayload(validPayload(**overrides)))


def test_apply_stores_rows_and_maps_the_engine_alias():
    assert applyScanPayload(validPayload())['status'] == 201
    assert Citation.objects.get().ai_engine == 'google_ai_mode'
    assert Keyword.objects.get().aio_presence is True
    assert Task.objects.get().state == 'open'


def test_dates_are_stored_as_utc_whatever_offset_they_arrive_with():
    now = datetime.now(timezone(timedelta(hours=-6))).replace(microsecond=0)
    applyScanPayload(validPayload(scan_date=now.isoformat()))
    assert Score.objects.get().scan_date == now


def test_replay_of_a_scan_id_is_ignored():
    applyScanPayload(validPayload())
    assert applyScanPayload(validPayload())['body']['duplicate'] is True
    assert Score.objects.count() == 1


def test_citations_are_replaced_per_brand_and_later_pages_only_add():
    Citation.objects.create(ai_engine='claude', brand_domain='other.com')
    applyScanPayload(validPayload())
    applyScanPayload(validPayload(scan_id='scan-2'))
    applyScanPayload({'brand_domain': BRAND, 'page_index': 1, 'citations': [{'ai_engine': 'claude'}]})
    assert Citation.objects.filter(brand_domain='other.com').count() == 1
    assert Citation.objects.filter(brand_domain=BRAND).count() == 2


def test_citation_keeps_its_competitor_and_skips_one_removed_during_the_scan():
    rival = Competitor.objects.create(name='Rival', brand_domain=BRAND)
    applyScanPayload({'brand_domain': BRAND, 'citations': [
        {'ai_engine': 'claude', 'competitor_id': str(rival.pk)},
        {'ai_engine': 'claude', 'competitor_id': str(rival.pk + 1)},
    ]})
    assert [citation.competitor_id for citation in Citation.objects.all()] == [rival.pk]


def test_keyword_upsert_keeps_the_user_priority():
    Keyword.objects.create(keyword='kw', status='active', priority='critical', brand_domain=BRAND)
    applyScanPayload(validPayload())
    keyword = Keyword.objects.get()
    assert keyword.priority == 'critical'
    assert keyword.rank_position == 3


def test_rejected_keyword_is_not_suggested_again():
    Keyword.objects.create(keyword='kw', status='rejected', brand_domain=BRAND)
    applyScanPayload({'brand_domain': BRAND, 'suggested_keywords': [{'keyword': 'kw'}, {'keyword': 'new'}]})
    assert sorted(Keyword.objects.values_list('keyword', flat=True)) == ['kw', 'new']


def test_partial_scan_warning_is_set_then_cleared():
    applyScanPayload(validPayload(scan_health={'partial': True, 'warnings': ['ChatGPT failed.']}))
    assert getProperty('scan_warnings') == 'ChatGPT failed.'
    applyScanPayload(validPayload(scan_id='scan-2'))
    assert getProperty('scan_warnings') == ''


def test_a_value_mysql_cannot_store_rolls_the_page_back():
    too_long = 'x' * 300
    response = applyScanPayload({**validPayload(), 'scores': {'overall': 1, 'seo': 1, 'aio': 1},
                                 'keywords': [{'keyword': 'ok'}], 'tasks': [],
                                 'citations': [{'ai_engine': 'claude', 'query': 'q'}],
                                 'suggested_keywords': [{'keyword': too_long}]})
    assert response['status'] == 500
    assert Score.objects.count() == 0
    assert Keyword.objects.count() == 0


def test_page_split_keeps_every_item_and_puts_scalars_first():
    payload = {'scan_id': 'x', 'citations': [{'ai_engine': 'claude'}] * 450}
    pages = scan_service.splitPayloadIntoPages(payload)
    assert len(pages) == 3
    assert sum(len(page.get('citations', [])) for page in pages) == 450
    assert pages[0]['scan_id'] == 'x' and 'scan_id' not in pages[1]
    assert [page['page_index'] for page in pages] == [0, 1, 2]


@pytest.fixture
def connected(monkeypatch):
    """A finished setup, with the scanner subprocess replaced by nothing."""
    setProperty('setup_complete', 'true')
    setProperty('target_domain', BRAND)
    setProperty('api_key', 'pmon_test')
    ApiKey.objects.create(key='pmon_test', customer_id='test')
    Keyword.objects.create(keyword='kw', status='active', brand_domain=BRAND)
    monkeypatch.setattr(scan_service, 'startScanner', lambda job: scan_service.markJob(job.job_id, 'running'))


def finishJob(pages):
    ScanJob.objects.filter(pk=getProperty('scan_job_id')).update(pages=pages, state='complete')


def test_job_stays_idle_until_setup_is_complete():
    scan_job.runScanJob()
    assert getProperty('scan_job_state') == 'idle'
    assert getProperty('scan_job_error') == ''


def test_submission_carries_competitors_scores_and_open_tasks(connected):
    rival = Competitor.objects.create(name='Rival', domain='rival.com', brand_domain=BRAND)
    Score.objects.create(overall_score=70, scan_date=datetime.now(timezone.utc))
    Task.objects.create(task_type='content_update', recommendation='x', description='d')
    Task.objects.create(task_type='content_update', recommendation='y', state='resolved')
    submission = scan_job.buildSubmission('manual')
    assert submission['competitors'] == [{'name': 'Rival', 'id': str(rival.pk), 'domain': 'rival.com'}]
    assert submission['score_history'] == [70]
    assert submission['open_tasks'] == [{'task_type': 'content_update', 'description': 'd', 'state': 'open'}]


def test_full_cycle_submit_poll_collect(connected):
    scan_job.runScanJob()
    assert getProperty('scan_job_state') == 'queued'

    scan_job.runScanJob()
    assert getProperty('scan_job_state') == 'running'

    finishJob(scan_service.splitPayloadIntoPages(validPayload()))
    scan_job.runScanJob()
    assert getProperty('scan_job_state') == 'complete'
    assert getProperty('scan_job_id') == ''
    assert getProperty('last_scan_completed_at')
    assert Score.objects.count() == 1

    scan_job.runScanJob()
    assert getProperty('scan_job_state') == 'idle'
    assert ScanJob.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_a_bad_later_page_keeps_nothing_from_the_scan(connected):
    # transaction=True, so the rollback is MySQL's and not the test's own wrapper.
    Citation.objects.create(ai_engine='claude', brand_domain=BRAND, query='old')
    scan_job.runScanJob()
    finishJob([
        {**validPayload(), 'page_index': 0, 'page_count': 2},
        {'citations': [{'ai_engine': 'bing'}], 'page_index': 1, 'page_count': 2},
    ])
    scan_job.runScanJob()

    assert getProperty('scan_job_state') == 'failed'
    assert 'page 1' in getProperty('scan_job_error')
    assert Score.objects.count() == 0
    assert [citation.query for citation in Citation.objects.all()] == ['old']


def test_failed_scan_is_visible_and_releases_the_job(connected):
    scan_job.runScanJob()
    scan_service.markJob(getProperty('scan_job_id'), 'failed', 'engine down')
    scan_job.runScanJob()
    assert getProperty('scan_job_state') == 'failed'
    assert 'engine down' in getProperty('scan_job_error')
    assert getProperty('scan_job_id') == ''


def test_stuck_job_is_abandoned_after_an_hour(connected):
    scan_job.runScanJob()
    setProperty('scan_job_started_at', utcIso(hours=-2))
    scan_job.runScanJob()
    assert 'within an hour' in getProperty('scan_job_error')
    assert getProperty('scan_job_id') == ''


def test_manual_request_over_quota_is_cleared_and_explained(connected, settings):
    settings.MANUAL_SCAN_COOLDOWN_HOURS = 24
    setProperty('manual_scan_requested', 'true')
    scan_job.runScanJob()
    finishJob(scan_service.splitPayloadIntoPages(validPayload()))
    scan_job.runScanJob()

    setProperty('manual_scan_requested', 'true')
    scan_job.runScanJob()
    assert getProperty('manual_scan_requested') == 'false'
    assert getProperty('scan_job_state') == 'idle'
    assert 'one every 24 hours' in getProperty('scan_job_error')


def test_interrupted_job_is_marked_failed_on_restart(connected):
    scan_job.runScanJob()
    scan_service.failInterruptedJobs()
    scan_job.runScanJob()
    assert 'restarted' in getProperty('scan_job_error')


def test_a_crash_inside_a_tick_is_recorded(connected, monkeypatch):
    def boom():
        raise RuntimeError('kaboom')
    monkeypatch.setattr(scan_job, 'runScanJobInner', boom)
    scan_job.runScanJob()
    assert getProperty('scan_job_state') == 'failed'
    assert 'kaboom' in getProperty('scan_job_error')
