# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``Unfinished session starts`` row of ``nx doctor`` (nexus-fban1), in its own module because ``nexus.health`` is over
the file-size cap. Reads what :mod:`nexus.hooks.session_start_runs` leaves and changes nothing."""
from __future__ import annotations

import os
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nexus.health import HealthResult

_LABEL = "Unfinished session starts"
_DAYS = 7


def _unreadable(directory: Path) -> str | None:
    """Why *directory* cannot be listed; None when it can, or is not there yet."""
    try:
        os.listdir(directory)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"cannot read {directory}: {exc.strerror or type(exc).__name__}"
    return None


def _when(at: float) -> str:
    return datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M")


def check_unfinished_session_starts(*, now: float | None = None) -> list[HealthResult]:
    """Warn when a ``session-start`` hook did not finish (stopped at its limit, or crashed) in the last seven days, reported
    or not yet, and when the detector itself cannot work."""
    from nexus.config import nexus_config_dir  # noqa: PLC0415 -- deferred, as the other rows
    from nexus.health import HealthResult  # noqa: PLC0415 -- nexus.health imports this module
    from nexus.hooks.session_start_runs import (  # noqa: PLC0415
        HISTORY_DIR_NAME, HISTORY_LIMIT, last_start, one_line_fields, reported_runs, runs_dir, unfinished_runs,
    )

    def warn(detail: str, fix: str) -> list[HealthResult]:
        return [HealthResult(label=_LABEL, ok=False, warn=True, detail=detail, fix_suggestions=[fix])]

    config_dir = nexus_config_dir()
    directory = runs_dir(config_dir)
    for path in (directory, directory / HISTORY_DIR_NAME):
        if (why := _unreadable(path)) is not None:
            return warn(why, "A session start that does not finish is not noticed while this lasts: make it a directory "
                             "you can read and write.")
    stamp = last_start(config_dir)
    if stamp is not None and stamp[1] is not None:
        return warn(
            f"the last session start ({_when(stamp[0])}) could not write its marker: {stamp[1]}",
            f"A session start that does not finish is not noticed while this lasts: check that {directory} can be written.",
        )
    now = time.time() if now is None else now
    since = now - _DAYS * 86400
    reported = reported_runs(config_dir)
    runs = sorted((r for r in [*reported, *unfinished_runs(config_dir, now=now)] if r.started_at >= since),
                  key=lambda r: r.started_at)
    if not runs:
        detail = ("no session start recorded" if stamp is None
                  else f"none in the last {_DAYS} days; last session start recorded {_when(stamp[0])}")
        return [HealthResult(label=_LABEL, ok=True, detail=detail)]
    # A full history whose oldest entry is inside the window has dropped some of the window's.
    floor = "at least " if len(reported) >= HISTORY_LIMIT and reported[0].started_at >= since else ""
    source, session, when = one_line_fields(runs[-1])
    return warn(
        f"{floor}{len(runs)} in the last {_DAYS} days; latest {source}, session {session}, {when}",
        f"Each started without its session guidance. In {config_dir / 'logs' / 'hook.log'}, a session_start_started line "
        "with no session_start_finished after it names the start.",
    )
