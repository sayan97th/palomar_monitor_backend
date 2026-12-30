"""Sign in for /api/*. The Django admin keeps its own login page."""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import JsonResponse

from api.servicenow_auth import API_KEY_HEADER, ServiceNowAuthError, getServiceNowUser

AUTH_EXEMPT_PATHS = ('/api/health', '/api/auth/login')


def refuse(message: str) -> JsonResponse:
    return JsonResponse({'error': {'message': message}, 'status': 'failure'}, status=401)


class DashboardAuthMiddleware:
    """Every API route needs a caller, in every environment. It is either the ServiceNow
    proxy with its API key, or a browser with the session opened by /api/auth/login.

    API_AUTH_REQUIRED=false turns this off: no call is refused, and no key is checked."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path.startswith('/api/') or request.path in AUTH_EXEMPT_PATHS:
            return self.get_response(request)
        if not settings.API_AUTH_REQUIRED:
            request.user = self.getOpenUser(request)
            return self.get_response(request)
        if API_KEY_HEADER in request.headers:
            # A bad key is refused outright and never falls back to a session.
            try:
                request.user = getServiceNowUser(request)
            except ServiceNowAuthError as error:
                return refuse(str(error))
            return self.get_response(request)
        if request.user.is_authenticated:
            return self.get_response(request)
        return refuse('Sign in required')

    @staticmethod
    def getOpenUser(request):
        """The user the proxy headers name, unverified, so the dashboard keeps names and roles.
        Without those headers, the session user or an unsaved stand-in that is not staff."""
        try:
            return getServiceNowUser(request)
        except ServiceNowAuthError:
            if request.user.is_authenticated:
                return request.user
            return get_user_model()(username='anonymous')
