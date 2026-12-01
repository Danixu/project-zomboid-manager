"""
URL configuration for ProjectZomboidManager project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.conf import settings
from django.conf.urls.static import static
from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.conf import settings
from django.conf.urls.static import static
from django.urls import include, path

urlpatterns = [
    # NOTE: Django admin (/admin/) intentionally not mounted; user/group
    # management lives in our own UI (server:users). django.contrib.admin
    # stays installed but its panel is not reachable.
    # Django's language switcher -> {% url 'set_language' %} (POST).
    path('i18n/', include('django.conf.urls.i18n')),
    path('', include('server.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
