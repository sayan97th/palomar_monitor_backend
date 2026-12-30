"""Identity for calls that arrive through the ServiceNow proxy.

The dashboard runs inside ServiceNow, and the instance forwards each call with a shared
key plus headers that say who the user is. The headers are only believed once the key
matches, because anyone can send them. The other side of this contract is
src/server/palomar-proxy.ts in the frontend project.
"""
from urllib.parse import unquote

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils.crypto import constant_time_compare

API_KEY_HEADER = 'X-API-Key'
# Marks the users this module creates, so password sign in can leave them out.
USERNAME_PREFIX = 'servicenow.'


class ServiceNowAuthError(Exception):
    """The call claims to come from ServiceNow but cannot be trusted."""


def isKnownKey(api_key: str) -> bool:
    # Several keys can be active, so one can be rotated without downtime.
    return any(constant_time_compare(api_key, known) for known in settings.SERVICENOW_API_KEYS)


def readHeader(request, name: str) -> str:
    """User values are percent-encoded, because an HTTP header cannot carry accents safely."""
    return unquote(request.headers.get(name, '')).strip()


def getServiceNowUser(request):
    """The Django user for this ServiceNow user, created on their first call.

    A user row is needed because tasks are assigned to users. It has no usable password.
    is_staff comes from the ServiceNow role and is set on this request only, so the stored
    row never grants access to /admin/.
    """
    if settings.API_AUTH_REQUIRED and not isKnownKey(request.headers.get(API_KEY_HEADER, '')):
        raise ServiceNowAuthError('The backend API key is not valid')
    instance = readHeader(request, 'X-Palomar-Instance')
    user_id = readHeader(request, 'X-Palomar-User-Id')
    if not instance or not user_id:
        raise ServiceNowAuthError('The ServiceNow user could not be identified')

    username = f'{USERNAME_PREFIX}{instance}.{user_id}'
    if len(username) > 150:
        raise ServiceNowAuthError('The ServiceNow user could not be identified')
    login = readHeader(request, 'X-Palomar-User-Login')
    profile = {
        'first_name': (readHeader(request, 'X-Palomar-User-Name') or login)[:150],
        'email': readHeader(request, 'X-Palomar-User-Email')[:254],
    }

    # Never matched to an existing user by email, since that would hand over their account.
    # password='!' is what Django stores for a password that can never match.
    user, _ = get_user_model().objects.get_or_create(username=username, defaults={**profile, 'password': '!'})
    if not user.is_active:
        raise ServiceNowAuthError('This user has been deactivated')
    changed = [name for name, value in profile.items() if getattr(user, name) != value]
    if changed:
        for name in changed:
            setattr(user, name, profile[name])
        user.save(update_fields=changed)

    user.is_staff = readHeader(request, 'X-Palomar-User-Is-Admin').lower() == 'true'
    return user
