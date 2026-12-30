from django.urls import path

from api import views

urlpatterns = [
    path('health', views.getHealth),
    path('auth/login', views.signIn),
    path('auth/logout', views.signOut),
    path('auth/me', views.getCurrentUser),
    path('config', views.handleConfig),
    path('users', views.getUsers),
    path('public/dashboard', views.getPublicDashboard),
    path('scan/provision', views.provisionScanner),
    path('tables/<str:table>', views.handleTable),
    path('tables/<str:table>/<int:record_id>', views.handleTable),
]
