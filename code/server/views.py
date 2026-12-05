"""View modules split by domain.

The URLconf and tests import ``views`` as before; this module re-exports the
domain modules.
"""

from .view_backups import *  # noqa: F401,F403
from .view_config import *  # noqa: F401,F403
from .view_core import *  # noqa: F401,F403
from .view_logs import *  # noqa: F401,F403
from .view_metrics import *  # noqa: F401,F403
from .view_tools import *  # noqa: F401,F403
