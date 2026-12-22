"""Validate a scan result page and apply it to the dashboard tables.

Validation stays strict even though our own scanner sends the payload, because
that payload is assembled from third party responses (DataForSEO, Anthropic,
PageSpeed). A bad trend or an overall_score of 9999 must not be stored verbatim.
"""
import math
import re
from datetime import datetime, timedelta, timezone

from django.db import transaction
from django.utils import timezone as django_timezone

from api.config_service import getProperty, setProperty
from api.models import Citation, Competitor, IngestLog, Keyword, KeywordHistory, Score, Task

VALID_TRENDS = ('improving', 'stable', 'declining')
VALID_PRIORITIES = ('critical', 'high', 'medium', 'low')
VALID_SENTIMENTS = ('positive', 'neutral', 'negative')
VALID_ENGINES = ('chatgpt', 'google_ai_mode', 'claude', 'google_ai_overviews', 'google_aio')
ENGINE_ALIAS = {'google_ai_overviews': 'google_aio', 'gemini': 'google_ai_mode'}
ACCEPTED_ENGINES = VALID_ENGINES + tuple(key for key in ENGINE_ALIAS if key not in VALID_ENGINES)
VALID_CITATION_TYPES = ('direct', 'paraphrase', 'mention')
VALID_TASK_TYPES = ('seo_optimization', 'content_update', 'keyword_research', 'technical_audit', 'ai_optimization')
VALID_IMPACTS = ('high', 'medium', 'low')
VALID_STATES = ('open', 'in_progress', 'resolved')
MAX_ARRAY = 500
RECORD_ID_PATTERN = re.compile(r'^[0-9]+$')


def isNumber(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def isInRange(value, minimum, maximum) -> bool:
    return isNumber(value) and minimum <= value <= maximum


def isNonNegative(value) -> bool:
    return isNumber(value) and value >= 0


def isValidScanDate(value) -> bool:
    """An ISO 8601 datetime from the last 30 days up to 1 day ahead."""
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    return now - timedelta(days=30) <= parsed <= now + timedelta(days=1)


def parseDateTime(iso_value: str) -> datetime:
    parsed = datetime.fromisoformat(iso_value.replace('Z', '+00:00'))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def isSafeUrl(value) -> bool:
    """Only http and https, which keeps javascript: links out of cited_url."""
    return isinstance(value, str) and value.startswith(('http://', 'https://'))


def isOptionalString(item: dict, field: str, max_length: int) -> bool:
    value = item.get(field)
    return value is None or (isinstance(value, str) and len(value) <= max_length)


def validateScores(scores, payload: dict, errors: list) -> None:
    for field in ('overall', 'seo', 'aio'):
        if not isInRange(scores.get(field), 0, 100):
            errors.append(f'scores.{field} must be a number 0-100')
    if 'trend' in scores and scores['trend'] not in VALID_TRENDS:
        errors.append('scores.trend must be one of: ' + ', '.join(VALID_TRENDS))
    for field in ('page_speed_score', 'seo_audit_score', 'domain_rating'):
        if field in scores and not isInRange(scores[field], 0, 100):
            errors.append(f'scores.{field} must be a number 0-100')
    if 'page_speed_note' in scores and (
            not isinstance(scores['page_speed_note'], str) or len(scores['page_speed_note']) > 255):
        errors.append('scores.page_speed_note must be a string up to 255 characters')
    if 'scan_date' in payload and not isValidScanDate(payload['scan_date']):
        errors.append('scan_date must be a valid ISO 8601 datetime within the last 30 days')


def validateScanHealth(health, errors: list) -> None:
    if not isinstance(health, dict):
        errors.append('scan_health must be an object')
        return
    if 'partial' in health and not isinstance(health['partial'], bool):
        errors.append('scan_health.partial must be a boolean')
    if 'warnings' in health:
        warnings = health['warnings']
        if not isinstance(warnings, list):
            errors.append('scan_health.warnings must be an array of strings')
        elif len(warnings) > 10:
            errors.append('scan_health.warnings must contain at most 10 entries')
        elif any(not isinstance(warning, str) or not warning or len(warning) > 500 for warning in warnings):
            errors.append('scan_health.warnings entries must be strings up to 500 characters')


def validateKeywordText(item: dict, label: str, errors: list) -> None:
    keyword = item.get('keyword')
    if not isinstance(keyword, str) or not keyword:
        errors.append(f'{label}.keyword is required')
    elif len(keyword) > 255:
        errors.append(f'{label}.keyword must be 255 characters or fewer')


def validateKeyword(item: dict, label: str, errors: list) -> None:
    validateKeywordText(item, label, errors)
    if 'rank_position' in item and not isNonNegative(item['rank_position']):
        errors.append(f'{label}.rank_position must be a non-negative number')
    if 'keyword_difficulty' in item and not isInRange(item['keyword_difficulty'], 0, 100):
        errors.append(f'{label}.keyword_difficulty must be a number between 0 and 100')
    if 'priority' in item and item['priority'] not in VALID_PRIORITIES:
        errors.append(f'{label}.priority must be one of: ' + ', '.join(VALID_PRIORITIES))
    if 'aio_sentiment' in item and item['aio_sentiment'] not in VALID_SENTIMENTS:
        errors.append(f'{label}.aio_sentiment must be one of: ' + ', '.join(VALID_SENTIMENTS))
    if 'monthly_volume' in item and not isNonNegative(item['monthly_volume']):
        errors.append(f'{label}.monthly_volume must be a non-negative number')
    if 'custom_query' in item and (
            not isinstance(item['custom_query'], str) or len(item['custom_query']) > 500):
        errors.append(f'{label}.custom_query must be a string up to 500 characters')


def validateSuggestedKeyword(item: dict, label: str, errors: list) -> None:
    validateKeywordText(item, label, errors)
    if 'monthly_volume' in item and not isNonNegative(item['monthly_volume']):
        errors.append(f'{label}.monthly_volume must be a non-negative number')


def validateKeywordHistory(item: dict, label: str, errors: list) -> None:
    validateKeywordText(item, label, errors)
    if 'brand_citation_count' in item and not isNonNegative(item['brand_citation_count']):
        errors.append(f'{label}.brand_citation_count must be a non-negative number')
    if item.get('search_rank') is not None and not isNonNegative(item['search_rank']):
        errors.append(f'{label}.search_rank must be a non-negative number')
    if 'aio_present' in item and not isinstance(item['aio_present'], bool):
        errors.append(f'{label}.aio_present must be a boolean')


def validateCitation(item: dict, label: str, errors: list) -> None:
    if item.get('ai_engine') not in ACCEPTED_ENGINES:
        errors.append(f'{label}.ai_engine must be one of: ' + ', '.join(ACCEPTED_ENGINES))
    if 'citation_type' in item and item['citation_type'] not in VALID_CITATION_TYPES:
        errors.append(f'{label}.citation_type must be one of: ' + ', '.join(VALID_CITATION_TYPES))
    competitor = item.get('competitor_id')
    if competitor not in (None, '') and not (isinstance(competitor, str) and RECORD_ID_PATTERN.match(competitor)):
        errors.append(f'{label}.competitor_id must be the numeric id of a competitor record')
    cited_url = item.get('cited_url')
    if cited_url is not None and not isSafeUrl(cited_url):
        errors.append(f'{label}.cited_url must be a valid http:// or https:// URL')
    elif isinstance(cited_url, str) and len(cited_url) > 1024:
        errors.append(f'{label}.cited_url must be 1024 characters or fewer')
    if not isOptionalString(item, 'query', 500):
        errors.append(f'{label}.query must be a string up to 500 characters')
    if 'captured_date' in item and not isValidScanDate(item['captured_date']):
        errors.append(f'{label}.captured_date must be a valid ISO 8601 datetime within the last 30 days')
    if not isOptionalString(item, 'market_segment', 100):
        errors.append(f'{label}.market_segment must be a string up to 100 characters')
    if not isOptionalString(item, 'response_excerpt', 3000):
        errors.append(f'{label}.response_excerpt must be a string up to 3000 characters')
    if not isOptionalString(item, 'related_queries', 500):
        errors.append(f'{label}.related_queries must be a pipe-delimited string up to 500 characters')


def validateTask(item: dict, label: str, errors: list) -> None:
    if item.get('task_type') not in VALID_TASK_TYPES:
        errors.append(f'{label}.task_type must be one of: ' + ', '.join(VALID_TASK_TYPES))
    if 'impact_estimate' in item and item['impact_estimate'] not in VALID_IMPACTS:
        errors.append(f'{label}.impact_estimate must be one of: ' + ', '.join(VALID_IMPACTS))
    recommendation = item.get('recommendation')
    if not isinstance(recommendation, str) or not recommendation:
        errors.append(f'{label}.recommendation is required')
    elif len(recommendation) > 1000:
        errors.append(f'{label}.recommendation must be 1000 characters or fewer')
    if 'state' in item and item['state'] not in VALID_STATES:
        errors.append(f'{label}.state must be one of: ' + ', '.join(VALID_STATES))
    assigned_to = item.get('assigned_to')
    if 'assigned_to' in item and not (isinstance(assigned_to, str) and RECORD_ID_PATTERN.match(assigned_to)):
        errors.append(f'{label}.assigned_to must be the numeric id of a user')


ARRAY_VALIDATORS = (
    ('keywords', validateKeyword),
    ('suggested_keywords', validateSuggestedKeyword),
    ('keyword_history', validateKeywordHistory),
    ('citations', validateCitation),
    ('tasks', validateTask),
)


def validateScanPayload(payload) -> list:
    """A list of readable errors. An empty list means the payload is safe to apply."""
    if not isinstance(payload, dict):
        return ['Payload must be a JSON object']

    errors = []
    if not any(payload.get(field) for field in ('scores', 'keywords', 'suggested_keywords', 'citations', 'tasks')):
        errors.append('Payload must include at least one of: scores, keywords, suggested_keywords, citations, tasks')

    if payload.get('scores'):
        if isinstance(payload['scores'], dict):
            validateScores(payload['scores'], payload, errors)
        else:
            errors.append('scores must be an object')

    if 'scan_id' in payload and not (
            isinstance(payload['scan_id'], str) and 0 < len(payload['scan_id']) <= 64):
        errors.append('scan_id must be a non-empty string up to 64 characters')
    if 'scan_health' in payload:
        validateScanHealth(payload['scan_health'], errors)
    if 'brand_domain' in payload and not (
            isinstance(payload['brand_domain'], str) and 0 < len(payload['brand_domain']) <= 255):
        errors.append('brand_domain must be a non-empty string up to 255 characters')
    if 'license_tier' in payload and payload['license_tier'] not in ('free', 'premium'):
        errors.append("license_tier must be 'free' or 'premium'")

    for name, validator in ARRAY_VALIDATORS:
        items = payload.get(name)
        if not items:
            continue
        if not isinstance(items, list):
            errors.append(f'{name} must be an array')
            continue
        if len(items) > MAX_ARRAY and name != 'keyword_history':
            errors.append(f'{name} array must not exceed {MAX_ARRAY} items per request')
        for index, item in enumerate(items):
            if isinstance(item, dict):
                validator(item, f'{name}[{index}]', errors)
            else:
                errors.append(f'{name}[{index}] must be an object')
    return errors


def setIfChanged(name: str, value: str) -> None:
    if getProperty(name) != value:
        setProperty(name, value)


def logIngest(scan_id, outcome: str, detail: str) -> None:
    """Audit trail. Best effort, a logging failure must not change the result.

    The savepoint keeps a failed insert from breaking an outer scan transaction."""
    try:
        with transaction.atomic():
            IngestLog.objects.create(
                scan_id=scan_id if isinstance(scan_id, str) else '', outcome=outcome, detail=detail[:255])
    except Exception as error:
        print(f'[scan_payload] could not write the ingest log: {error}')


def insertScore(payload: dict, brand_domain: str, scan_date: datetime) -> None:
    scores = payload['scores']
    values = {
        'overall_score': scores['overall'],
        'seo_score': scores['seo'],
        'aio_score': scores['aio'],
        'scan_date': scan_date,
        'brand_domain': brand_domain,
        'scan_id': payload.get('scan_id') or '',
        'trend': scores.get('trend') or '',
    }
    for field in ('page_speed_score', 'seo_audit_score', 'domain_rating', 'page_speed_note'):
        if field in scores:
            values[field] = scores[field]
    Score.objects.create(**values)


def upsertKeyword(item: dict, brand_domain: str) -> None:
    """Upsert by keyword text and brand, so a user-set priority survives every scan."""
    values = {}
    for field in ('rank_position', 'keyword_difficulty', 'monthly_volume', 'custom_query'):
        if field in item:
            values[field] = item[field]
    if 'aio_presence' in item:
        values['aio_presence'] = bool(item['aio_presence'])
    if item.get('aio_sentiment'):
        values['aio_sentiment'] = item['aio_sentiment']

    existing = Keyword.objects.filter(
        keyword=item['keyword'], status='active', brand_domain=brand_domain).order_by('pk').first()
    if existing:
        for field, value in values.items():
            setattr(existing, field, value)
        existing.save()
        return
    Keyword.objects.create(
        keyword=item['keyword'], status='active', brand_domain=brand_domain,
        priority=item.get('priority') or '', **values)


def insertSuggestedKeyword(item: dict, brand_domain: str) -> None:
    """Skipped when any row has this text, so rejected keywords are not suggested again."""
    if Keyword.objects.filter(keyword=item['keyword'], brand_domain=brand_domain).exists():
        return
    Keyword.objects.create(
        keyword=item['keyword'], status='suggested', brand_domain=brand_domain,
        monthly_volume=item.get('monthly_volume'))


def insertCitation(item: dict, brand_domain: str) -> None:
    competitor_id = item.get('competitor_id') or None
    # Removed while the scan ran. Keeping it would credit the citation to the brand.
    if competitor_id and not Competitor.objects.filter(pk=competitor_id).exists():
        return
    captured_date = item.get('captured_date')
    values = {
        'ai_engine': ENGINE_ALIAS.get(item['ai_engine'], item['ai_engine']),
        'captured_date': parseDateTime(captured_date) if captured_date else django_timezone.now(),
        'brand_domain': brand_domain,
        'competitor_id': competitor_id,
    }
    for field in ('citation_type', 'query', 'cited_url', 'market_segment', 'response_excerpt',
                  'related_queries', 'source_keyword'):
        if item.get(field):
            values[field] = item[field]
    Citation.objects.create(**values)


def insertTask(item: dict, brand_domain: str) -> None:
    values = {
        'task_type': item['task_type'],
        'recommendation': item['recommendation'],
        'state': item.get('state') or 'open',
        'brand_domain': brand_domain,
    }
    for field in ('impact_estimate', 'description'):
        if item.get(field):
            values[field] = item[field]
    if item.get('assigned_to'):
        values['assigned_to_id'] = item['assigned_to']
    Task.objects.create(**values)


def insertKeywordHistory(item: dict, brand_domain: str, scan_date: datetime) -> None:
    values = {'keyword': item['keyword'], 'scan_date': scan_date, 'brand_domain': brand_domain}
    if 'brand_citation_count' in item:
        values['brand_citation_count'] = item['brand_citation_count']
    if 'aio_present' in item:
        values['aio_present'] = bool(item['aio_present'])
    if item.get('search_rank') is not None:
        values['search_rank'] = item['search_rank']
    KeywordHistory.objects.create(**values)


def applyScanPayload(payload: dict) -> dict:
    """Apply one validated page. Returns {status, body}.

    The scan job wraps all pages of a scan in one outer transaction, so a failure
    on any page leaves the previous data untouched. Citations are replaced per
    brand: page 0 removes the old set, and later pages only add to the new one.
    """
    scan_id = payload.get('scan_id')
    if scan_id and payload.get('scores') and Score.objects.filter(scan_id=scan_id).exists():
        logIngest(scan_id, 'duplicate', 'scan_id already ingested')
        return {'status': 200, 'body': {'ok': True, 'duplicate': True, 'scan_id': scan_id}}

    brand_domain = payload.get('brand_domain') or ''
    scan_date = parseDateTime(payload['scan_date']) if payload.get('scan_date') else django_timezone.now()
    try:
        with transaction.atomic():
            if payload.get('license_tier') in ('free', 'premium'):
                setIfChanged('license_tier', payload['license_tier'])

            if payload.get('scores'):
                insertScore(payload, brand_domain, scan_date)

            # Scalars live on page 0. A clean scan clears the warning from the last one.
            if payload.get('page_index', 0) == 0:
                health = payload.get('scan_health') or {}
                warnings = health.get('warnings') or []
                setIfChanged('scan_warnings',
                             ' '.join(warnings) if health.get('partial') and warnings else '')

            for item in payload.get('keywords') or []:
                upsertKeyword(item, brand_domain)
            for item in payload.get('suggested_keywords') or []:
                insertSuggestedKeyword(item, brand_domain)

            if payload.get('citations'):
                if not payload.get('page_index'):
                    Citation.objects.filter(brand_domain=brand_domain).delete()
                for item in payload['citations']:
                    insertCitation(item, brand_domain)

            for item in payload.get('tasks') or []:
                insertTask(item, brand_domain)
            for item in payload.get('keyword_history') or []:
                insertKeywordHistory(item, brand_domain, scan_date)
    except Exception as error:
        print(f'[scan_payload] ingestion failed and was rolled back: {error}')
        logIngest(scan_id, 'error', f'rolled back: {error}')
        return {'status': 500, 'body': {'error': 'The scan result could not be stored.'}}

    logIngest(scan_id, 'accepted', f"page {payload.get('page_index', 0)}")
    return {'status': 201, 'body': {'ok': True, 'timestamp': django_timezone.now().isoformat()}}
