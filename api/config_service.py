"""Application configuration, served at /api/config.

Every property the application owns is declared in PROPERTY_DEFAULTS. That list
is also the write allowlist, so the endpoint cannot create arbitrary properties.
"""
import json

from django.conf import settings
from django.contrib.auth import get_user_model

from api.models import AppProperty

PROPERTY_DEFAULTS = {
    'license_tier': 'premium',
    'target_domain': '',
    'brand_name': '',
    'target_url': '',
    'setup_complete': 'false',
    'manual_scan_requested': 'false',
    'brand_type': 'general',
    'scanner_connected': 'false',
    'persona_role': '',
    'persona_problem': '',
    'persona_segment': '',
    'scan_mode': 'track',
    'baseline_reset': '',
    'api_base': settings.SCAN_API_BASE,
    'api_key': '',
    'scan_interval_days': '7',
    'scan_job_id': '',
    'scan_job_state': '',
    'scan_job_error': '',
    'scan_job_started_at': '',
    'last_scan_completed_at': '',
    'scan_warnings': '',
}

# license_tier gates paid features, so a dashboard admin must not be able to set it.
BLOCKED_KEYS = ('license_tier',)

BOOLEAN_KEYS = ('setup_complete', 'scanner_connected', 'manual_scan_requested')
VALID_BRAND_TYPES = ('general', 'agency', 'saas', 'enterprise', 'ecommerce', 'media')
SECRET_SUFFIXES = ('_token', '_secret', '_password')


def getProperty(name: str, default: str = '') -> str:
    found = AppProperty.objects.filter(name=name).values_list('value', flat=True).first()
    return found or default


def setProperty(name: str, value: str) -> None:
    AppProperty.objects.update_or_create(name=name, defaults={'value': value})


def getLicenseTier() -> str:
    return 'premium' if getProperty('license_tier', 'free') == 'premium' else 'free'


def isSecretKey(name: str) -> bool:
    return name == 'api_key' or name.endswith(SECRET_SUFFIXES)


def validateValue(key: str, value: str):
    if len(value) > 1024:
        return f"Value for '{key}' exceeds 1024 characters"
    if key in BOOLEAN_KEYS and value not in ('true', 'false'):
        return f"Value for '{key}' must be 'true' or 'false'"
    if key == 'brand_type' and value not in VALID_BRAND_TYPES:
        return f"Value for '{key}' must be one of: {', '.join(VALID_BRAND_TYPES)}"
    if key == 'scan_mode' and value not in ('track', 'explore'):
        return f"Value for '{key}' must be 'track' or 'explore'"
    if key == 'baseline_reset' and value != '':
        # The Scores chart parses this stamp, so garbage would break its baseline marker.
        try:
            parsed = json.loads(value)
        except ValueError:
            return f"Value for '{key}' must be valid JSON"
        if not isinstance(parsed, dict) or not isinstance(parsed.get('date'), str) \
                or not isinstance(parsed.get('reason'), str):
            return f"Value for '{key}' must be JSON with string 'date' and 'reason' fields"
    return None


def readConfig(user) -> dict:
    """The dashboard configuration. Secret values are always blank."""
    return {
        'properties': {name: '' if isSecretKey(name) else getProperty(name) for name in PROPERTY_DEFAULTS},
        'is_admin': user.is_staff,
        'user_email': user.email,
        'user_name': user.get_full_name() or user.username,
    }


def patchConfig(body):
    """Apply {property: value} pairs. Returns (response body, status)."""
    if not isinstance(body, dict):
        return {'error': 'Request body must be a JSON object of property names and values'}, 400

    errors = []
    updated = []
    for key, value in body.items():
        if key in BLOCKED_KEYS:
            errors.append(f"Key '{key}' cannot be set through this endpoint")
        elif key not in PROPERTY_DEFAULTS:
            errors.append(f"Property '{key}' not found")
        elif not isinstance(value, str):
            errors.append(f"Value for '{key}' must be a string")
        else:
            validation_error = validateValue(key, value)
            if validation_error:
                errors.append(validation_error)
            else:
                setProperty(key, value)
                updated.append(key)

    return {'updated': updated, 'errors': errors}, 400 if errors and not updated else 200


def getUsers(query: str) -> list:
    """Active users for the assignee picker: id and name only, capped at 100."""
    needle = (query or '').strip().lower()
    names = {str(user.pk): user.get_full_name() or user.username for user in get_user_model().objects.filter(is_active=True)}
    matches = sorted((pair for pair in names.items() if needle in pair[1].lower()), key=lambda pair: pair[1])
    return [{
        'id': {'value': user_id, 'display_value': user_id},
        'name': {'value': name, 'display_value': name},
    } for user_id, name in matches[:100]]
