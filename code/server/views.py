from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from . import pz_server

# Login / logout are handled by django.contrib.auth.views.LoginView /
# LogoutView (see server/urls.py).


@login_required
def home(request):
    """Simple frontend landing page. Requires an authenticated Django user."""
    context = {
        'pz_running': pz_server.is_running(),
        'pz_version': pz_server.get_pz_version(),
    }
    return render(request, 'server/home.html', context)


# --- Project Zomboid process control -----------------------------------
# All state-changing actions are POST-only, CSRF-protected, login-required.

@login_required
@require_POST
def pz_start(request):
    if pz_server.is_running():
        messages.info(request, _('The server is already running.'))
    elif pz_server.start_server() is not None:
        messages.success(request, _('Server started.'))
    else:
        messages.error(request, _('Could not start the server.'))
    return redirect(reverse('server:home'))


@login_required
@require_POST
def pz_stop(request):
    if pz_server.stop_server():
        messages.success(request, _('Server stopped.'))
    else:
        messages.info(request, _('The server was not running.'))
    return redirect(reverse('server:home'))


@login_required
@require_POST
def pz_restart(request):
    if pz_server.restart_server() is not None:
        messages.success(request, _('Server restarted.'))
    else:
        messages.error(request, _('Could not restart the server.'))
    return redirect(reverse('server:home'))


@login_required
def pz_logs(request):
    """Show the tail of the PZ subprocess log (run/pz-server.log).

    ``?lines=N`` -> show the last N lines (default 50). ``has_more`` + a
    "load more" link let the user page back through older output.
    """
    try:
        lines = int(request.GET.get('lines', pz_server.DEFAULT_LOG_LINES))
    except (TypeError, ValueError):
        lines = pz_server.DEFAULT_LOG_LINES
    lines = max(1, min(lines, pz_server.MAX_LOG_LINES))

    total, log_lines = pz_server.read_log_tail(lines)
    context = {
        'log_lines': log_lines,
        'lines': lines,
        'total': total,
        'shown': len(log_lines),
        'has_more': total > lines,
        'next_lines': min(lines + pz_server.LOG_STEP, pz_server.MAX_LOG_LINES),
        'step': pz_server.LOG_STEP,
        'log_path': str(pz_server.log_file()),
    }
    return render(request, 'server/logs.html', context)
