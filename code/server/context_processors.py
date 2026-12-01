"""Template context available on every page."""
from . import pz_server


def pz_status(request):
    """Expose Project Zomboid status for the header server-status block.

    Process-level liveness (not a guarantee PZ has finished loading) +
    best-effort version (``unknown`` if it can't be determined).
    """
    return {
        'pz_running': pz_server.is_running(),
        'pz_version': pz_server.get_pz_version(),
    }
