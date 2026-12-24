# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``Killed session starts`` row of ``nx doctor`` (nexus-fban1), in its own module because ``nexus.health`` is over
the file-size cap. Reads the markers :mod:`nexus.hooks.session_start_runs` leaves and changes nothing."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nexus.health import HealthResult

_LABEL = "Killed session starts"
_DAYS = 7


def check_killed_session_starts(*, now: float | None = None) -> list[HealthResult]:
    """Warn when Claude Code killed a ``session-start`` hook in the last seven days, reported to a session or not yet."""
    from nexus.config import nexus_config_dir  # noqa: PLC0415 -- deferred, as the other rows
    from nexus.health import HealthResult  # noqa: PLC0415 -- nexus.health imports this module
    from nexus.hooks.session_start_runs import (  # noqa: PLC0415
        HISTORY_LIMIT, killed_runs, one_line_fields, reported_runs,
    )

    config_dir = nexus_config_dir()
    now = time.time() if now is None else now
    since = now - _DAYS * 86400
    reported = reported_runs(config_dir)
    runs = sorted((r for r in [*reported, *killed_runs(config_dir, now=now)] if r.started_at >= since),
                  key=lambda r: r.started_at)
    if not runs:
        return [HealthResult(label=_LABEL, ok=True, detail=f"none in the last {_DAYS} days")]
    # A full history whose oldest entry is inside the window has dropped kills of the window.
    floor = "at least " if len(reported) >= HISTORY_LIMIT and reported[0].started_at >= since else ""
    source, session, when = one_line_fields(runs[-1])
    return [HealthResult(
        label=_LABEL, ok=False, warn=True,
        detail=f"{floor}{len(runs)} in the last {_DAYS} days; latest {source}, session {session}, {when}",
        fix_suggestions=[
            f"Each started without its session guidance. In {config_dir / 'logs' / 'hook.log'}, a session_start_started "
            "line with no session_start_finished after it names the start and its last stage.",
        ],
    )]
