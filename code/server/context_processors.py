"""Template context available on every page."""
from . import app_updates, pz_server, pz_updates


def pz_status(request):
    """Expose Project Zomboid status for the header server-status block.

    Process-level liveness (not a guarantee PZ has finished loading) +
    whether a start is in progress + best-effort version (``unknown``).
    """
    return {
        'pz_running': pz_server.is_running(),
        'pz_starting': pz_server.is_starting(),
        'pz_stopping': pz_server.is_stopping(),
        'pz_updating': bool(pz_updates.update_status().get('running')),
        'pz_version': pz_server.get_pz_version(),
        'app_version': app_updates.current_version(),
        'app_update': app_updates.cached_check(),
    }
