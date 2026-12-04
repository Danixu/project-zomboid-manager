"""URLs for the production image.

It reuses the normal URLconf and adds the media route, which Django only
mounts automatically when ``DEBUG`` is enabled.
"""

from __future__ import annotations

from django.conf import settings
from django.urls import re_path
from django.views.static import serve

from .urls import urlpatterns as base_urlpatterns

urlpatterns = list(base_urlpatterns)

urlpatterns += [
    re_path(
        r'^media/(?P<path>.*)$',
        serve,
        {'document_root': settings.MEDIA_ROOT},
        name='media',
    ),
]
