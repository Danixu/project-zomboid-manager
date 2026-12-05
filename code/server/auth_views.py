"""Authentication views with brute-force protection."""

from __future__ import annotations

import math

from django.contrib.auth.views import LoginView
from django.utils.translation import gettext as _

from . import audit, brute_force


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
        # Pass the lockout message as a separate context variable instead of
        # adding it to the form: calling Form.add_error() on a bound form
        # validates it, and AuthenticationForm.clean() would authenticate the
        # submitted password. That would make the response depend on whether
        # the password was correct even while the IP/user is locked.
        context = self.get_context_data(form=form)
        context['lockout_message'] = self._lockout_message(seconds)
        response = self.render_to_response(context, status=429)
        response['Retry-After'] = str(seconds)
        return response

    def post(self, request, *args, **kwargs):
        username = request.POST.get('username')
        seconds = brute_force.lockout_seconds(request, username)
        if seconds:
            return self._locked_response(seconds, self.get_form())
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        username = form.cleaned_data.get('username') or form.data.get('username')
        brute_force.reset_failures(self.request, username)
        response = super().form_valid(form)
        audit.record(self.request, 'auth.login', target=username)
        return response

    def form_invalid(self, form):
        seconds = brute_force.register_failure(
            self.request,
            form.data.get('username'),
        )
        if seconds:
            return self._locked_response(seconds, form)
        return super().form_invalid(form)
