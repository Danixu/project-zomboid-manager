"""URLs for the production image.

The base URLconf already serves public media and the rest of the routes, so
this module simply re-exports it. It is kept because
``production_settings.ROOT_URLCONF`` points at this module.
"""

from __future__ import annotations

from .urls import urlpatterns  # noqa: F401
