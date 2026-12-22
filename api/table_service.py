"""REST access to the dashboard tables at /api/tables/{table}[/{id}].

Reads take any model field as an exact filter, plus limit, offset, fields and
order (a comma separated list, with a leading - for descending). Each field in a
response is {value, display_value}, with every value a string.
"""
from datetime import datetime, timezone

from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db.models import BooleanField, Case, ForeignKey, IntegerField, Value, When
from django.utils import timezone as django_timezone

from api import models
from api.config_service import getLicenseTier

TABLES = {
    'scores': models.Score,
    'keywords': models.Keyword,
    'citations': models.Citation,
    'tasks': models.Task,
    'keyword_history': models.KeywordHistory,
    'ingest_log': models.IngestLog,
    'competitors': models.Competitor,
}

ACTIVE_KEYWORD_LIMITS = {'free': 5, 'premium': 50}
PREMIUM_COMPETITOR_LIMIT = 10
DEFAULT_LIMIT = 10000
RESERVED_PARAMS = ('limit', 'offset', 'fields', 'order')
READ_ONLY_FIELDS = ('id', 'created_at', 'updated_at')
DATETIME_FORMAT = '%Y-%m-%d %H:%M:%S'


class TableError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def getField(model, name: str):
    try:
        return model._meta.get_field(name)
    except FieldDoesNotExist:
        raise TableError(400, f'Unknown field {name}')


def serializeValue(raw) -> str:
    if raw is None:
        return ''
    if isinstance(raw, bool):
        return 'true' if raw else 'false'
    if isinstance(raw, float) and raw.is_integer():
        return str(int(raw))
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc).strftime(DATETIME_FORMAT)
    return str(raw)


def displayValue(record, field) -> str:
    raw = getattr(record, field.attname)
    if raw is None or raw == '':
        return ''
    if field.choices:
        return getattr(record, f'get_{field.name}_display')()
    if isinstance(field, ForeignKey):
        target = getattr(record, field.name)
        return target.get_full_name() or target.username if hasattr(target, 'username') else target.name
    if isinstance(raw, datetime):
        return django_timezone.localtime(raw).strftime(DATETIME_FORMAT)
    return serializeValue(raw)


def serializeRecord(record, fields=None) -> dict:
    return {
        field.name: {'value': serializeValue(getattr(record, field.attname)), 'display_value': displayValue(record, field)}
        for field in record._meta.concrete_fields
        if not fields or field.name in fields
    }


def applyOrder(queryset, order_param: str):
    """Choice columns order by their declared sequence rather than alphabetically."""
    ordering = []
    for entry in filter(None, (part.strip() for part in order_param.split(','))):
        descending = entry.startswith('-')
        name = entry.lstrip('-')
        field = getField(queryset.model, name)
        target = name
        if field.choices:
            target = f'{name}_sequence'
            queryset = queryset.annotate(**{target: Case(
                *[When(**{name: choice}, then=Value(index)) for index, (choice, _) in enumerate(field.choices)],
                default=Value(-1),
                output_field=IntegerField(),
            )})
        ordering.append(f'-{target}' if descending else target)
    return queryset.order_by(*ordering, 'pk')


def readPositiveInt(raw, default: int) -> int:
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return default


def listRecords(model, params, fields):
    filters = {}
    for name, raw in params.items():
        if name in RESERVED_PARAMS:
            continue
        field = getField(model, name)
        filters[field.attname if isinstance(field, ForeignKey) else name] = raw
    try:
        related = [field.name for field in model._meta.concrete_fields if isinstance(field, ForeignKey)]
        queryset = applyOrder(model.objects.select_related(*related).filter(**filters), params.get('order', ''))
    except (ValueError, ValidationError) as error:
        raise TableError(400, f'Invalid filter value: {error}')

    offset = readPositiveInt(params.get('offset'), 0)
    limit = readPositiveInt(params.get('limit'), DEFAULT_LIMIT) or DEFAULT_LIMIT
    records = [serializeRecord(record, fields) for record in queryset[offset:offset + limit]]
    return records, 200, {'X-Total-Count': str(queryset.count())}


def unwrapBody(body) -> dict:
    """Accept both plain values and the {value, display_value} shape reads return."""
    if body is not None and not isinstance(body, dict):
        raise TableError(400, 'The request body must be a JSON object')
    return {name: raw['value'] if isinstance(raw, dict) and 'value' in raw else raw
            for name, raw in (body or {}).items()}


def assignValues(record, values: dict) -> None:
    for name, raw in values.items():
        field = getField(record, name)
        if name in READ_ONLY_FIELDS:
            continue
        if raw in ('', None) and field.null:
            setattr(record, field.attname, None)
        elif isinstance(field, BooleanField):
            setattr(record, name, str(raw).lower() in ('true', '1'))
        else:
            setattr(record, field.attname, '' if raw is None else raw)


def saveRecord(record) -> None:
    try:
        record.full_clean()
    except ValidationError as error:
        raise TableError(400, '; '.join(f'{name}: {" ".join(texts)}' for name, texts in error.message_dict.items()))
    record.save()


def licenseLimitError(model, values: dict) -> str:
    """Why this insert exceeds the license tier, or an empty string when it does not."""
    tier = getLicenseTier()
    if model is models.Keyword and values.get('status', 'active') == 'active':
        limit = ACTIVE_KEYWORD_LIMITS[tier]
        active_count = models.Keyword.objects.filter(status='active').count()
        if active_count >= limit:
            return f'Palomar Monitor keyword limit reached ({active_count}/{limit} on the {tier} plan).'
    if model is models.Competitor:
        if tier != 'premium':
            return 'Competitor tracking is a Palomar Monitor Premium feature.'
        competitor_count = models.Competitor.objects.count()
        if competitor_count >= PREMIUM_COMPETITOR_LIMIT:
            return (f'Palomar Monitor competitor limit reached ({competitor_count}/{PREMIUM_COMPETITOR_LIMIT}). '
                    'Remove an existing competitor to add a new one.')
    return ''


def handleTableRequest(method: str, table: str, record_id, params, body):
    """Returns (result, status, headers). A result of None means no content."""
    model = TABLES.get(table)
    if model is None:
        raise TableError(400, f'Invalid table {table}')
    if method not in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE'):
        raise TableError(405, 'Method not allowed')

    fields_param = params.get('fields')
    fields = [field.strip() for field in fields_param.split(',')] if fields_param else None

    if record_id is None:
        if method == 'GET':
            return listRecords(model, params, fields)
        if method != 'POST':
            raise TableError(405, 'Method not allowed')
        values = unwrapBody(body)
        limit_error = licenseLimitError(model, values)
        if limit_error:
            raise TableError(403, limit_error)
        record = model()
        assignValues(record, values)
        saveRecord(record)
        return serializeRecord(record, fields), 201, {}

    if method == 'POST':
        raise TableError(405, 'Method not allowed')
    record = model.objects.filter(pk=record_id).first()
    if record is None:
        raise TableError(404, 'No record found')
    if method == 'DELETE':
        record.delete()
        return None, 204, {}
    if method in ('PUT', 'PATCH'):
        assignValues(record, unwrapBody(body))
        saveRecord(record)
    return serializeRecord(record, fields), 200, {}
