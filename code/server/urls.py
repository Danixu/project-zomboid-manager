"""URLconf for the `server` app."""
from django.contrib.auth.views import LogoutView
from django.urls import path

from . import accounts_views, auth_views, stream_views, views

app_name = 'server'

urlpatterns = [
    # Public: log in with a Django user. LoginView handles auth + redirect.
    path(
        'login/',
        auth_views.RateLimitedLoginView.as_view(),
        name='login',
    ),
    # Django 5.x: LogoutView only accepts POST (CSRF-protected).
    path('logout/', LogoutView.as_view(), name='logout'),
    # Protected frontend.
    path('', views.home, name='home'),
    path('home/stats/', views.home_stats, name='home-stats'),
    # --- User & group management (no Django admin) ----------------------
    path('users/', accounts_views.users, name='users'),
    path('users/create/', accounts_views.user_create, name='user-create'),
    path('users/<int:pk>/update/', accounts_views.user_update, name='user-update'),
    path('users/<int:pk>/delete/', accounts_views.user_delete, name='user-delete'),
    path('users/delete-many/', accounts_views.user_delete_many, name='user-delete-many'),
    path('users/groups/create/', accounts_views.group_create, name='group-create'),
    path('users/groups/<int:pk>/delete/', accounts_views.group_delete, name='group-delete'),
    path('users/groups/delete-many/', accounts_views.group_delete_many, name='group-delete-many'),
    path('users/groups/<int:pk>/update/', accounts_views.group_update, name='group-update'),
    path('users/groups/<int:pk>/permissions/', accounts_views.group_permissions_update, name='group-permissions-update'),
    # Own profile.
    path('profile/', views.profile, name='profile'),
    path('profile/update/', views.profile_update, name='profile-update'),
    # Per-user UI theme toggle (POST).
    path('users/theme/', views.user_theme, name='user-theme'),
    # PZ server configuration.
    path('server-config/', views.server_config, name='server-config'),
    path('server-config/update/', views.server_config_update, name='server-config-update'),
    path('app-settings/', views.app_settings, name='app-settings'),
    path('app-settings/update/', views.app_settings_update, name='app-settings-update'),
    path('audit/', views.audit_log_page, name='audit-log'),
    path('server-config/ini/create/', views.server_config_ini_create, name='server-config-ini-create'),
    path('server-config/delete/', views.server_config_ini_delete, name='server-config-ini-delete'),
    # Full INI editor + SandboxVars editor.
    path('advanced-options/', views.advanced_options, name='advanced-options'),
    path('advanced-options/update/', views.advanced_options_update, name='advanced-options-update'),
    path('sandbox/', views.sandbox_editor, name='sandbox'),
    path('sandbox/update/', views.sandbox_update, name='sandbox-update'),
    # Content browser (world item registry + recipes).
    path('pz-content/', views.pz_content, name='pz-content'),
    path('pz-content/data/', views.pz_content_data, name='pz-content-data'),
    path('pz-status/prometheus/', views.pz_prometheus, name='pz-prometheus'),
    # Mod health (configured vs installed, world registry, log errors).
    path('pz-mods/', views.pz_mods, name='pz-mods'),
    path('pz-mods/check/', views.pz_mods_check, name='pz-mods-check'),
    # Steam Workshop search + Mod ID detection.
    path('workshop/', views.workshop_page, name='workshop'),
    path('workshop/search/', views.workshop_search, name='workshop-search'),
    path('workshop/download/', views.workshop_download, name='workshop-download'),
    path('workshop/add/', views.workshop_add, name='workshop-add'),
    path('workshop/remove/', views.workshop_remove, name='workshop-remove'),
    # PZ subprocess log viewer (GET).
    path('logs/', views.pz_logs, name='pz-logs'),
    path('logs/feed/', views.pz_logs_feed, name='pz-logs-feed'),
    path('logs/download/', views.pz_logs_download, name='pz-logs-download'),
    path('app-logs/', views.app_logs, name='app-logs'),
    path('app-logs/feed/', views.app_logs_feed, name='app-logs-feed'),
    path('app-logs/stream/', stream_views.app_logs_stream, name='app-logs-stream'),
    path('app-logs/download/', views.app_logs_download, name='app-logs-download'),
    # Server-Sent Events: status, dashboard, metrics and log streams.
    path('events/status/', stream_views.status_stream, name='events-status'),
    path('events/dashboard/', stream_views.dashboard_stream, name='events-dashboard'),
    path('events/metrics/', stream_views.metrics_stream, name='events-metrics'),
    path('events/pz-status/', stream_views.pz_status_stream, name='events-pz-status'),
    path('events/map/', stream_views.map_stream, name='events-map'),
    path('events/rcon-status/', stream_views.rcon_status_stream, name='events-rcon-status'),
    path('events/prometheus/', stream_views.prometheus_stream, name='events-prometheus'),
    path('logs/stream/', stream_views.logs_stream, name='logs-stream'),
    # PZ live statistics + runtime options.
    path('pz-status/', views.pz_status, name='pz-status'),
    path('pz-status/data/', views.pz_status_data, name='pz-status-data'),
    path('pz-status/history/', views.pz_status_history, name='pz-status-history'),
    path('pz-status/options/', views.pz_status_options, name='pz-status-options'),
    path('pz-status/compare/', views.pz_status_compare, name='pz-status-compare'),
    path('pz-status/update/', views.pz_status_update, name='pz-status-update'),
    path('pz-status/install-update/', views.pz_status_install_update, name='pz-status-install-update'),
    path('pz-status/update-progress/', views.pz_status_update_progress, name='pz-status-update-progress'),
    path('pz-status/check-mods/', views.pz_status_check_mods, name='pz-status-check-mods'),
    # Live player/vehicle map.
    path('pz-map/', views.pz_map, name='pz-map'),
    path('pz-map/data/', views.pz_map_data, name='pz-map-data'),
    path('pz-map/image/', views.pz_map_image, name='pz-map-image'),
    path('pz-map/tiles/', views.pz_map_tiles_status, name='pz-map-tiles-status'),
    path(
        'pz-map/tiles/<str:key>/<str:version>/<int:z>/<int:x>/<int:y>.webp',
        views.pz_map_tile,
        name='pz-map-tile',
    ),
    # PZ moderation / anti-cheat / tickets.
    path('pz-moderation/', views.pz_moderation, name='pz-moderation'),
    path('pz-players/<str:username>/', views.pz_player, name='pz-player'),
    # PZ backups (automatic, manual and uploaded).
    path('backups/', views.backups_page, name='backups'),
    path('backups/create/', views.backups_create, name='backups-create'),
    path('backups/upload/', views.backups_upload, name='backups-upload'),
    path('backups/delete/<str:kind>/<str:name>/', views.backups_delete, name='backups-delete'),
    path('backups/download/<str:kind>/<str:name>/', views.backups_download, name='backups-download'),
    path('backups/restore/<str:kind>/<str:name>/', views.backups_restore, name='backups-restore'),
    path('server-status/', views.pz_server_status, name='pz-server-status'),
    # System performance metrics (CPU/RAM/disk/network; JSON).
    path('server-metrics/', views.system_metrics, name='system-metrics'),
    path('server-metrics/history/', views.system_metrics_history, name='system-metrics-history'),
    # RCON console (special permission server.use_rcon).
    path('rcon/', views.rcon_console, name='rcon'),
    path('rcon/status/', views.rcon_status, name='rcon-status'),
    path('rcon/exec/', views.rcon_exec, name='rcon-exec'),
    # Project Zomboid user management (read-only PZ DB + RCON; permission server.manage_pz_users).
    path('pz-users/', views.pz_users_page, name='pz-users'),
    path('pz-users/data/', views.pz_users_data, name='pz-users-data'),
    path('pz-users/action/', views.pz_user_action, name='pz-user-action'),
    # Project Zomboid process control (POST-only, CSRF, login-required).
    path('server/start/', views.pz_start, name='pz-start'),
    path('server/stop/', views.pz_stop, name='pz-stop'),
    path('server/restart/', views.pz_restart, name='pz-restart'),
]
