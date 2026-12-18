"""Compatibility shim: the post-close backend import moved to
:mod:`alt_agi.services.post_close_import` (it is a data import, not agent work).

The module object is aliased, so ``monkeypatch.setattr`` / attribute reads through this
import path act on the real module.
"""

import sys

from alt_agi.services import post_close_import as _impl

sys.modules[__name__] = _impl
