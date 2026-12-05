"""Test suite split by domain.

Django discovers the imported classes through this module, preserving
``manage.py test server.tests``.
"""

from .tests_core import *  # noqa: F401,F403
from .tests_misc import *  # noqa: F401,F403
from .tests_pz import *  # noqa: F401,F403
from .tests_server import *  # noqa: F401,F403
