# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Codex harness's telemetry opt-out, for the test labs (nexus-c6t9v).

``scripts/codex/phase3_appserver.py`` owns :func:`opt_out_of_telemetry`; the labs under ``tests/`` build their own throwaway homes and
need the same thing, so they take it from here instead of each writing a copy.
"""
from __future__ import annotations

import sys
from pathlib import Path

_CODEX_SCRIPTS = Path(__file__).resolve().parent.parent / "scripts" / "codex"
if str(_CODEX_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_CODEX_SCRIPTS))

from phase3_appserver import opt_out_of_telemetry  # noqa: E402

__all__ = ["opt_out_of_telemetry"]
