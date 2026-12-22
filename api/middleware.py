"""Sign in for /api/*. The Django admin keeps its own login page."""
from django.http import JsonResponse

from api.servicenow_auth import API_KEY_HEADER, ServiceNowAuthError, getServiceNowUser

AUTH_EXEMPT_PATHS = ('/api/health', '/api/auth/login')


def refuse(message: str) -> JsonResponse:
    return JsonResponse({'error': {'message': message}, 'status': 'failure'}, status=401)


class DashboardAuthMiddleware:
    """Every API route needs a caller, in every environment. It is either the ServiceNow
    proxy with its API key, or a browser with the session opened by /api/auth/login."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path.startswith('/api/') or request.path in AUTH_EXEMPT_PATHS:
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
