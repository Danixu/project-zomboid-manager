"""Authentication views with brute-force protection."""

from __future__ import annotations

import math

from django.contrib.auth.views import LoginView
from django.utils.translation import gettext as _

from . import brute_force


class RateLimitedLoginView(LoginView):
    """``LoginView`` that locks an IP/username pair after repeated failures."""

    template_name = 'server/login.html'

    @staticmethod
    def _lockout_message(seconds: int) -> str:
        minutes = max(1, math.ceil(seconds / 60))
        return _(
            'Too many failed login attempts. Try again in %(minutes)s minute(s).'
        ) % {'minutes': minutes}

    def _locked_response(self, seconds: int, form):
        response = self.render_to_response(
            self.get_context_data(form=form),
            status=429,
        )
        response['Retry-After'] = str(seconds)
        return response

    def post(self, request, *args, **kwargs):
        username = request.POST.get('username')
        seconds = brute_force.lockout_seconds(request, username)
        if seconds:
            form = self.get_form()
            form.add_error(None, self._lockout_message(seconds))
            return self._locked_response(seconds, form)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        brute_force.reset_failures(
            self.request,
            form.cleaned_data.get('username') or form.data.get('username'),
        )
        return super().form_valid(form)

    def form_invalid(self, form):
        seconds = brute_force.register_failure(
            self.request,
            form.data.get('username'),
        )
        if seconds:
            form.add_error(None, self._lockout_message(seconds))
        response = super().form_invalid(form)
        if seconds:
            response.status_code = 429
            response['Retry-After'] = str(seconds)
        return response
