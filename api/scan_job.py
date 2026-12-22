"""The background scan job. Each tick does exactly one of three things:

    nothing in flight, scan not due   -> idle
    nothing in flight, scan due       -> submit, remember the job id
    something in flight               -> poll it, collect it if it is ready

A failure must always be visible. Anything that stops a scan leaves scan_job_state
and scan_job_error set to words an admin can act on, because a failed scan that
looks like "no data yet" is the most expensive bug shape this application has had.
"""
from datetime import datetime, timedelta, timezone

from django.db import transaction

from api import scan_service
from api.config_service import getProperty, setProperty
from api.models import Competitor, Keyword, Score, Task
from api.scan_payload import applyScanPayload, validateScanPayload

JOB_TIMEOUT = timedelta(hours=1)
MAX_PAGES_PER_RUN = 25


class CollectionError(Exception):
    """Raised inside the collection transaction, so nothing from the scan is kept."""


def getProp(short_name: str, default: str = '') -> str:
    return getProperty(short_name, default)


def setProp(short_name: str, value: str) -> None:
    if getProp(short_name) != value:
        setProperty(short_name, value)


def utcNow() -> datetime:
    return datetime.now(timezone.utc)


def parseIso(value: str):
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (AttributeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def nowIso() -> str:
    return utcNow().strftime('%Y-%m-%dT%H:%M:%SZ')


def fail(state: str, message: str) -> None:
    setProp('scan_job_state', state)
    setProp('scan_job_error', message)
    print(f'[scan_job] {message}')


def clearInFlight() -> None:
    setProp('scan_job_id', '')
    setProp('scan_job_started_at', '')


def buildSubmission(trigger: str) -> dict:
    submission = {
        'trigger': trigger,
        'brand_domain': getProp('target_domain'),
        'site_url': getProp('target_url'),
        'brand_name': getProp('brand_name'),
        'brand_type': getProp('brand_type', 'general'),
        'scan_mode': getProp('scan_mode', 'track'),
        'persona_role': getProp('persona_role'),
        'persona_problem': getProp('persona_problem'),
        'persona_segment': getProp('persona_segment'),
        'keywords': [],
        'competitors': [],
        'score_history': [],
        'open_tasks': [],
    }

    for row in Keyword.objects.filter(status='active').order_by('pk'):
        keyword = row.keyword.strip()
        if keyword and len(submission['keywords']) < 500:
            submission['keywords'].append({'keyword': keyword, 'custom_query': row.custom_query.strip()})

    for row in Competitor.objects.order_by('pk')[:200]:
        name = row.name.strip()
        if name:
            # The id is required, because citation rows reference the competitor record.
            submission['competitors'].append({'name': name, 'id': str(row.pk), 'domain': row.domain.strip()})

    for row in Score.objects.exclude(overall_score=None).order_by('-scan_date')[:10]:
        submission['score_history'].append(int(row.overall_score))

    # Open tasks travel so the scanner can skip a recommendation that is already open.
    submission['open_tasks'] = [{
        'task_type': row.task_type,
        'description': row.description,
        'state': row.state,
    } for row in Task.objects.exclude(state='resolved').order_by('pk')[:200]]
    return submission


def whyNotReady() -> str:
    if getProp('setup_complete') != 'true':
        return 'setup is not complete'
    if not getProp('api_key'):
        return 'the scanner is not connected'
    if not getProp('target_domain'):
        return 'no brand domain is configured'
    return ''


def dueReason() -> str:
    if getProp('manual_scan_requested') == 'true':
        return 'manual'
    last_completed = parseIso(getProp('last_scan_completed_at'))
    if not last_completed:
        return 'first_scan'
    try:
        interval_days = int(getProp('scan_interval_days', '7'))
    except ValueError:
        interval_days = 7
    if interval_days < 1:
        interval_days = 7
    return 'scheduled' if utcNow() - last_completed >= timedelta(days=interval_days) else ''


def submit(api_key: str, trigger: str) -> None:
    submission = buildSubmission(trigger)
    if not submission['keywords']:
        fail('idle', 'No active keywords, so there is nothing to scan. Add keywords in the Keywords tab.')
        # Without this a manual request would stay pending and fire whenever a keyword appears.
        if trigger == 'manual':
            setProp('manual_scan_requested', 'false')
        return

    status, body = scan_service.handleScanRequest('POST', '/v1/scans', api_key, submission)
    # Cleared only now, so the customer's click is never dropped without a reason shown.
    if trigger == 'manual':
        setProp('manual_scan_requested', 'false')
    if status == 202:
        setProp('scan_job_id', body['job_id'])
        setProp('scan_job_started_at', nowIso())
        setProp('scan_job_state', 'queued')
        setProp('scan_job_error', '')
        print(f"[scan_job] submitted {body['job_id']} ({trigger})")
    elif status == 429:
        # Quota, not breakage, so the state stays idle and the next tick may try again.
        fail('idle', 'A new scan was declined for now. ' + body.get('error', ''))
    elif status == 401:
        fail('failed', 'The scan API rejected the stored API key. Run Connect Scanner again in Scan Settings.')
    else:
        fail('failed', f"The scan could not start ({status}). {body.get('error', '')}")


def collect(api_key: str, job_id: str, pages: int) -> None:
    setProp('scan_job_state', 'collecting')
    if pages < 1:
        fail('failed', 'The scan finished but returned no results.')
        clearInFlight()
        return
    if pages > MAX_PAGES_PER_RUN:
        # Stated rather than truncated, because a partial scan that looks complete is worse.
        fail('failed', f'The scan returned {pages} result pages, more than one run collects ({MAX_PAGES_PER_RUN}).')
        clearInFlight()
        return

    try:
        with transaction.atomic():
            for page_index in range(pages):
                status, page = scan_service.handleScanRequest(
                    'GET', f'/v1/scans/{job_id}/results', api_key, page=str(page_index))
                if status != 200:
                    raise CollectionError(f'Could not read result page {page_index} of {pages}.')
                errors = validateScanPayload(page)
                if errors:
                    raise CollectionError(
                        f'The scanner sent a result page that could not be accepted (page {page_index}): '
                        + '; '.join(errors[:3]))
                applied = applyScanPayload(page)
                if applied['status'] not in (200, 201):
                    raise CollectionError(f'Result page {page_index} of the scan could not be stored.')
    except CollectionError as error:
        fail('failed', str(error))
        clearInFlight()
        return

    scan_service.handleScanRequest('DELETE', f'/v1/scans/{job_id}', api_key)
    setProp('last_scan_completed_at', nowIso())
    setProp('scan_job_state', 'complete')
    setProp('scan_job_error', '')
    clearInFlight()
    print(f'[scan_job] ingested {pages} page(s) for {job_id}')


def poll(api_key: str, job_id: str) -> None:
    started_at = parseIso(getProp('scan_job_started_at'))
    if started_at and utcNow() - started_at > JOB_TIMEOUT:
        # Giving up matters, because only one scan runs at a time.
        fail('failed', 'The last scan did not finish within an hour and has been abandoned. '
                       'The next scheduled run will start a new one.')
        clearInFlight()
        return

    status, body = scan_service.handleScanRequest('GET', f'/v1/scans/{job_id}', api_key)
    if status != 200:
        fail('failed', 'The last scan is no longer available. The next scheduled run will start a new one.')
        clearInFlight()
        return

    state = body.get('state', '')
    if state in ('queued', 'running'):
        setProp('scan_job_state', state)
        setProp('scan_job_error', '')
    elif state == 'complete':
        collect(api_key, job_id, int(body.get('pages') or 0))
    elif state == 'failed':
        fail('failed', 'The scan did not complete. ' + (body.get('error') or 'The scanner reported a failure.'))
        clearInFlight()
    else:
        fail('failed', 'The scanner reported an unexpected scan state: ' + (state or 'none'))
        clearInFlight()


def runScanJobInner() -> None:
    api_key = getProp('api_key')
    job_id = getProp('scan_job_id')
    if job_id:
        # Checked before readiness, so a job in flight is collected even if the brand changed.
        if not api_key:
            fail('failed', 'A scan is in flight but the scanner is no longer connected.')
            clearInFlight()
            return
        poll(api_key, job_id)
        return

    # Not an error: a fresh install sits here until the wizard is done.
    if whyNotReady():
        setProp('scan_job_state', 'idle')
        return
    trigger = dueReason()
    if not trigger:
        setProp('scan_job_state', 'idle')
        return
    submit(api_key, trigger)


def runScanJob() -> None:
    """One tick. Never raises, and a crash is recorded where the admin already looks."""
    try:
        runScanJobInner()
    except Exception as error:
        print(f'[scan_job] tick failed: {error}')
        try:
            fail('failed', f'The scan job stopped unexpectedly and could not complete. Details: {error}')
        except Exception as record_error:
            # The database itself is unreachable. The next tick reconnects and tries again.
            print(f'[scan_job] could not record the failure: {record_error}')
