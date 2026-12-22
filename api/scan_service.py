"""Scan requests: accepts a submission, runs the scanner, and serves the result in pages.

    POST   /v1/scans                   accept a submission and start the scanner
    GET    /v1/scans/{job_id}          job state
    GET    /v1/scans/{job_id}/results  one page of the result
    DELETE /v1/scans/{job_id}          acknowledge, the result is dropped

The scan job calls these in process, so scans only ever start in the run_scan_job
process. Over HTTP there is only /api/scan/provision, which registers this
installation and returns an api_key.

The scan is the Python scanner from backend/scanner, started as a subprocess of
the venv with the settings from .env.<PALOMAR_MONITOR_ENV>.
"""
import json
import os
import re
import secrets
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone

from django.conf import settings
from django.db import connection

from api.models import ApiKey, ScanJob

PAGED_ARRAYS = ('citations', 'keywords', 'suggested_keywords', 'tasks', 'keyword_history')
RESULT_PAGE_MAX_BYTES = 400_000
RESULT_PAGE_MAX_ITEMS = 200
JOB_ROUTE_PATTERN = re.compile(r'^/v1/scans/([0-9a-f]+)(/results)?$')


def utcNow() -> datetime:
    return datetime.now(timezone.utc)


def splitPayloadIntoPages(payload: dict) -> list:
    """Same paging as scanner/scan_api.py. Scalars go on page 0."""
    scalars = {key: value for key, value in payload.items()
               if key not in PAGED_ARRAYS and not key.startswith('_')}
    pages = []
    current = {}
    current_bytes = 0
    current_items = 0

    for name in PAGED_ARRAYS:
        for item in payload.get(name) or []:
            size = len(json.dumps(item))
            would_exceed = current_items >= RESULT_PAGE_MAX_ITEMS or (
                current_items > 0 and current_bytes + size > RESULT_PAGE_MAX_BYTES)
            if would_exceed:
                pages.append(current)
                current = {}
                current_bytes = 0
                current_items = 0
            current.setdefault(name, []).append(item)
            current_bytes += size
            current_items += 1
    if current or not pages:
        pages.append(current)

    pages[0] = {**scalars, **pages[0]}
    for index, page in enumerate(pages):
        page['page_index'] = index
        page['page_count'] = len(pages)
    return pages


def newJobId() -> str:
    return secrets.token_hex(16)


def markJob(job_id: str, state: str, error: str = '') -> None:
    job = ScanJob.objects.filter(pk=job_id).first()
    if not job:
        return
    job.state = state
    job.error = error
    job.save(update_fields=['state', 'error', 'updated_at'])
    if error:
        print(f'[scan_service] scan {job_id} {state}: {error}')


def failInterruptedJobs() -> None:
    """A job that was running when the scan job process stopped can never finish."""
    for job in ScanJob.objects.filter(state__in=('queued', 'running')):
        markJob(job.job_id, 'failed', 'the scan job restarted while this scan was running')


def writeCustomerFile(submission: dict) -> str:
    """The customer record the scanner reads. Kept between scans, because the
    scanner stores the persona and its frozen questions here."""
    customer = {'customer_id': 'palomar-monitor', 'active': True, 'license_tier': 'premium'}
    if os.path.isfile(settings.CUSTOMER_FILE):
        with open(settings.CUSTOMER_FILE, encoding='utf-8') as file_handle:
            customer = json.load(file_handle)
    customer['use_stubs'] = settings.SCANNER_USE_STUBS
    customer.setdefault('brand_domain', submission.get('brand_domain') or '')
    with open(settings.CUSTOMER_FILE, 'w', encoding='utf-8') as file_handle:
        json.dump(customer, file_handle, indent=2)
    return str(settings.CUSTOMER_FILE)


def runScanner(job_id: str, command: list, result_file: str, log_file: str) -> None:
    """Runs on its own thread, so a scan of several minutes blocks nothing."""
    try:
        with open(log_file, 'w', encoding='utf-8') as log_stream:
            exit_code = subprocess.run(
                command,
                cwd=settings.SCANNER_DIR,
                env={**os.environ, 'PYTHONUNBUFFERED': '1'},
                stdout=log_stream,
                stderr=subprocess.STDOUT,
                check=False,
            ).returncode
        if exit_code != 0 or not os.path.isfile(result_file):
            markJob(job_id, 'failed', f'the scan did not complete (exit code {exit_code}, see {log_file})')
            return
        with open(result_file, encoding='utf-8') as file_handle:
            payload = json.load(file_handle)
        pages = splitPayloadIntoPages(payload)
        ScanJob.objects.filter(pk=job_id).update(pages=pages)
        markJob(job_id, 'complete')
        print(f'[scan_service] scan {job_id} complete, {len(pages)} page(s)')
    except Exception as error:
        markJob(job_id, 'failed', f'could not run the scanner: {error}')
    finally:
        connection.close()


def startScanner(job: ScanJob) -> None:
    job_id = job.job_id
    job_dir = os.path.join(settings.JOBS_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)
    submit_file = os.path.join(job_dir, 'submit.json')
    result_file = os.path.join(job_dir, 'result.json')
    log_file = os.path.join(job_dir, 'scan.log')
    with open(submit_file, 'w', encoding='utf-8') as file_handle:
        json.dump(job.submission, file_handle, indent=2)

    command = [
        sys.executable, 'run_scan.py',
        '--customer-file', writeCustomerFile(job.submission),
        '--submit', submit_file,
        '--output', result_file,
    ]
    markJob(job_id, 'running')
    print(f'[scan_service] scan {job_id} started, log: {log_file}')
    threading.Thread(target=runScanner, args=(job_id, command, result_file, log_file), daemon=True).start()


def quotaError(trigger: str) -> str:
    """Why a new scan would exceed the spend limits, or an empty string."""
    now = utcNow()
    # Failed jobs count here on purpose, so a retry loop still hits the ceiling.
    if settings.MAX_SCANS_PER_HOUR > 0:
        recent = ScanJob.objects.filter(created_at__gt=now - timedelta(hours=1)).count()
        if recent >= settings.MAX_SCANS_PER_HOUR:
            return f'No more than {settings.MAX_SCANS_PER_HOUR} scans can start per hour.'
    if trigger != 'manual':
        return ''
    manual = ScanJob.objects.filter(trigger='manual').exclude(state='failed')
    if settings.MANUAL_SCAN_COOLDOWN_HOURS > 0:
        cooldown = timedelta(hours=settings.MANUAL_SCAN_COOLDOWN_HOURS)
        if manual.filter(created_at__gt=now - cooldown).exists():
            return f'Manual scans are limited to one every {settings.MANUAL_SCAN_COOLDOWN_HOURS} hours.'
    if settings.MAX_MANUAL_SCANS_PER_30_DAYS > 0:
        if manual.filter(created_at__gt=now - timedelta(days=30)).count() >= settings.MAX_MANUAL_SCANS_PER_30_DAYS:
            return f'Manual scans are limited to {settings.MAX_MANUAL_SCANS_PER_30_DAYS} every 30 days.'
    return ''


def provision(body) -> tuple:
    body = body if isinstance(body, dict) else {}
    customer_id = str(body.get('customer_id') or '').strip()
    brand_domain = str(body.get('brand_domain') or '').strip()
    if not customer_id or not brand_domain:
        return 400, {'ok': False, 'error': 'customer_id and brand_domain are required'}
    api_key = 'pmon_' + secrets.token_hex(24)
    registerApiKey(api_key, customer_id)
    return 201, {'ok': True, 'customer_id': customer_id, 'api_key': api_key, 'api_base': settings.SCAN_API_BASE}


def registerApiKey(api_key: str, customer_id: str) -> None:
    ApiKey.objects.update_or_create(key=api_key, defaults={'customer_id': customer_id})


def handleScanRequest(method: str, route: str, api_key: str, body=None, page: str = '0') -> tuple:
    """Route one scan request. Returns (status, body)."""
    route = route.rstrip('/')
    key_record = ApiKey.objects.filter(key=api_key).first() if api_key else None
    if not key_record:
        return 401, {'error': 'Unknown API key. Connect the scanner again from Settings.'}
    customer_id = key_record.customer_id

    if route == '/v1/scans' and method == 'POST':
        if not isinstance(body, dict) or not isinstance(body.get('keywords'), list):
            return 400, {'error': 'submission must include a keywords array'}
        quota_error = quotaError(str(body.get('trigger') or ''))
        if quota_error:
            return 429, {'error': quota_error}
        job = ScanJob.objects.create(
            job_id=newJobId(),
            customer_id=customer_id,
            state='queued',
            trigger=str(body.get('trigger') or ''),
            submission=body,
        )
        startScanner(job)
        return 202, {'job_id': job.job_id, 'state': 'queued'}

    match = JOB_ROUTE_PATTERN.match(route)
    job = ScanJob.objects.filter(pk=match.group(1)).first() if match else None
    if not job or job.customer_id != customer_id:
        return 404, {'error': 'No such scan job'}

    wants_results = bool(match.group(2))
    if not wants_results and method == 'GET':
        return 200, {'job_id': job.job_id, 'state': job.state, 'pages': len(job.pages), 'error': job.error}
    if wants_results and method == 'GET':
        try:
            return 200, job.pages[int(page)]
        except (ValueError, IndexError):
            return 404, {'error': 'No such page'}
    if not wants_results and method == 'DELETE':
        job.pages = []
        job.state = 'acknowledged'
        job.save(update_fields=['pages', 'state', 'updated_at'])
        return 200, {'ok': True}
    return 405, {'error': 'Method not allowed'}
