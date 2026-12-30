"""The HTTP routes the React dashboard calls.

The API is csrf_exempt because writes must carry a JSON body or be a DELETE, and the
session cookie is SameSite=Lax, so a cross-site page cannot reach a write route with
the browser's credentials. Calls from the ServiceNow proxy carry an API key that no
browser holds. Signing out has no body, but a cross-site POST arrives
without the session cookie, so it has nothing to end.
"""
import json

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET

from api import config_service, public_service, scan_service, table_service
from api.servicenow_auth import USERNAME_PREFIX


def errorResponse(status: int, message: str) -> JsonResponse:
    return JsonResponse({'error': {'message': message}, 'status': 'failure'}, status=status)


def handleNotFound(request, exception=None):
    return errorResponse(404, 'Not found')


def handleServerError(request):
    return errorResponse(500, 'The server could not complete the request')


class BadBody(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def readJsonBody(request):
    """An empty body reads as None. Any other body must be JSON."""
    if not request.body:
        return None
    if request.content_type != 'application/json':
        raise BadBody(415, 'The request body must be JSON')
    try:
        return json.loads(request.body)
    except ValueError:
        raise BadBody(400, 'The request body is not valid JSON')


@require_GET
def getHealth(request):
    return JsonResponse({'ok': True, 'environment': settings.CURRENT_ENVIRONMENT})


def describeUser(user) -> dict:
    return {'email': user.email, 'name': user.get_full_name() or user.username, 'is_admin': user.is_staff}


@csrf_exempt
def signIn(request):
    if request.method != 'POST':
        return errorResponse(405, 'Method not allowed')
    try:
        body = readJsonBody(request)
    except BadBody as error:
        return errorResponse(error.status, str(error))
    email = body.get('email') if isinstance(body, dict) else None
    password = body.get('password') if isinstance(body, dict) else None
    if not isinstance(email, str) or not isinstance(password, str) or not email.strip() or not password:
        return errorResponse(400, 'Email and password are required')

    # An unknown email still goes through authenticate() with a blank username, so
    # the password hash runs and the response time does not reveal which emails exist.
    # ServiceNow users have no password, so one sharing this email must not be picked.
    match = get_user_model().objects.filter(email__iexact=email.strip(), is_active=True).exclude(
        username__startswith=USERNAME_PREFIX).order_by('pk').first()
    user = authenticate(request, username=match.username if match else '', password=password)
    if user is None:
        return errorResponse(401, 'Incorrect email or password')
    login(request, user)
    return JsonResponse({'result': describeUser(user)})


@csrf_exempt
def signOut(request):
    if request.method != 'POST':
        return errorResponse(405, 'Method not allowed')
    logout(request)
    return HttpResponse(status=204)


@require_GET
def getCurrentUser(request):
    return JsonResponse({'result': describeUser(request.user)})


@csrf_exempt
def handleTable(request, table, record_id=None):
    try:
        body = None if request.method in ('GET', 'DELETE') else readJsonBody(request)
    except BadBody as error:
        return errorResponse(error.status, str(error))

    try:
        result, status, headers = table_service.handleTableRequest(
            request.method, table, record_id, request.GET, body)
    except table_service.TableError as error:
        return errorResponse(error.status, str(error))
    if result is None:
        return HttpResponse(status=status)
    return JsonResponse({'result': result}, status=status, headers=headers)


@csrf_exempt
def handleConfig(request):
    if request.method == 'GET':
        return JsonResponse({'result': config_service.readConfig(request.user)})
    if request.method != 'PATCH':
        return errorResponse(405, 'Method not allowed')
    if not request.user.is_staff:
        return errorResponse(403, 'Changing the configuration needs a staff user')
    try:
        body = readJsonBody(request)
    except BadBody as error:
        return errorResponse(error.status, str(error))
    result, status = config_service.patchConfig(body)
    return JsonResponse({'result': result}, status=status)


@require_GET
def getUsers(request):
    return JsonResponse({'result': config_service.getUsers(request.GET.get('q', ''))})


@require_GET
def getPublicDashboard(request):
    """No user here, only the instance's key. See DashboardAuthMiddleware."""
    return JsonResponse({'result': public_service.readPublicDashboard()})


@csrf_exempt
def provisionScanner(request):
    if request.method != 'POST':
        return errorResponse(405, 'Method not allowed')
    if not request.user.is_staff:
        return errorResponse(403, 'Connecting the scanner needs a staff user')
    try:
        body = readJsonBody(request)
    except BadBody as error:
        return errorResponse(error.status, str(error))
    status, result = scan_service.provision(body)
    return JsonResponse(result, status=status)
