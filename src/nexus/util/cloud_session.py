# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether this process runs in a cloud session (``CLAUDE_CODE_REMOTE``). Standard library only: a hook imports it."""
from __future__ import annotations

import os


def is_cloud_session() -> bool:
    """True when ``CLAUDE_CODE_REMOTE`` is ``true`` or ``1``, in any case."""
    return (os.environ.get("CLAUDE_CODE_REMOTE") or "").strip().lower() in ("true", "1")
