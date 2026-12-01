"""Locale middleware that honours per-user default language."""
from django.conf import settings
from django.middleware.locale import LocaleMiddleware
from django.utils import translation


class UserLocaleMiddleware(LocaleMiddleware):
    """Use UserProfile.language as fallback when no explicit cookie is set.

    Priority remains: explicit `django_language` cookie / session (set by the
    language switcher) > per-user default (profile.language) > HTTP
    Accept-Language > settings.LANGUAGE_CODE. Empty profile.language ->
    follow the browser as before.
    """

    def process_request(self, request):
        super().process_request(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        # process_view runs AFTER AuthenticationMiddleware -> request.user ready.
        user = getattr(request, 'user', None)
        if not (user and user.is_authenticated):
            return None
        if request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME):
            return None  # explicit choice wins
        profile = getattr(user, 'profile', None)
        lang = getattr(profile, 'language', '') or ''
        valid = {code for code, _name in settings.LANGUAGES}
        if lang and lang in valid and lang != request.LANGUAGE_CODE:
            translation.activate(lang)
            request.LANGUAGE_CODE = lang
        return None
