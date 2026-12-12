# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``gh api`` call ``scripts/check_review.py`` fetches GitHub Actions data through (RDR-258 Phase 1, nexus-2jomg.2).

Read-only: one GET per call, the caller pages. gh 2.102 refuses a response that holds terminal escape sequences (every job
log does) unless it is given ``--allow-escape-sequences``, and an older gh rejects that flag as unknown. ``supports_escape_flag``
reads ``gh api --help`` once for the flag and the log fetch adds it only where it is listed, so neither gh generation loses
the log. The alternative, retrying a refused call with the flag, costs a second API call per log and keys on message text.
"""
from __future__ import annotations

import functools
import json
import subprocess
from typing import Any

ESCAPE_FLAG = "--allow-escape-sequences"


class ReviewError(Exception):
    """A failure of the tool's input or the repository, not a refusal of a plan."""


@functools.cache
def supports_escape_flag() -> bool:
    """Whether the installed gh lists ``--allow-escape-sequences`` in ``gh api --help`` (False when gh cannot be run)."""
    try:
        done = subprocess.run(["gh", "api", "--help"], capture_output=True, check=False)
    except OSError:
        return False
    return ESCAPE_FLAG.encode() in done.stdout + done.stderr


def run_gh(endpoint: str, binary: bool = False) -> Any:
    """``gh api --method GET <endpoint>``: JSON, or raw bytes. A job log is fetched with the escape flag where gh knows it."""
    flag = [ESCAPE_FLAG] if endpoint.endswith("/logs") and supports_escape_flag() else []
    done = subprocess.run(["gh", "api", "--method", "GET", *flag, endpoint], capture_output=True, check=False)
    if done.returncode != 0:
        raise ReviewError(f"gh api {endpoint}: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout if binary else json.loads(done.stdout)
