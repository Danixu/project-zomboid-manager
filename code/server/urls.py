"""URLconf for the `server` app."""
from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path

from . import views

app_name = 'server'

urlpatterns = [
    # Public: log in with a Django user. LoginView handles auth + redirect.
    path(
        'login/',
        LoginView.as_view(template_name='server/login.html'),
        name='login',
    ),
    # Django 5.x: LogoutView only accepts POST (CSRF-protected).
    path('logout/', LogoutView.as_view(), name='logout'),
    # Protected frontend.
    path('', views.home, name='home'),
    # PZ subprocess log viewer (GET).
    path('logs/', views.pz_logs, name='pz-logs'),
    path('logs/feed/', views.pz_logs_feed, name='pz-logs-feed'),
    path('server-status/', views.pz_server_status, name='pz-server-status'),
    # Project Zomboid process control (POST-only, CSRF, login-required).
    path('server/start/', views.pz_start, name='pz-start'),
    path('server/stop/', views.pz_stop, name='pz-stop'),
    path('server/restart/', views.pz_restart, name='pz-restart'),
]
