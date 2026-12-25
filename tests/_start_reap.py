# SPDX-License-Identifier: AGPL-3.0-or-later
"""The START pass of the session reaper fixture (moved out of ``tests/conftest.py``, nexus-zzbtl).

``tests/conftest.py`` keeps ``_drain_stale_roots_at_start`` as a thin name that passes in its own
``stale_pytest_roots``, ``_ps_all`` and ``reap_leaked_test_daemons``, so a test that patches those on the
conftest module still steers the drain.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from tests import _bounded_ps, _signal_fence


def drain_stale_roots_at_start(
    basetemp: Path,
    *,
    stale_roots_of: Callable[..., Sequence[Path]],
    list_procs: Callable[[], list[tuple[int, str]]],
    reap: Callable[..., list[tuple[str, int]]],
) -> list[tuple[str, int]]:
    """Reap what earlier, dead runs left under their pytest roots; returns ``(label, pid)`` per signal sent.

    One process listing serves every stale root. An empty listing (a probe that gave up) skips the
    reap and says so in the terminal summary, with the number of roots left undrained.

    Windows has no listing to give (no POSIX ``ps``, and the reap matches command lines, which
    ``tasklist`` does not print), so nothing is probed there and the summary says the roots are unchecked.
    """
    orig_tmp = os.environ.get("NX_TEST_TMP_ORIG")  # tests/_tmp_root.py moved TMPDIR (nexus-kyujr)
    stale_roots = stale_roots_of(basetemp, extra_tempdirs=[Path(orig_tmp)] if orig_tmp else [])
    drained: list[tuple[str, int]] = []
    if stale_roots and sys.platform == "win32":
        _bounded_ps.add_notice(
            f"process listing is not available on Windows, so this run's START reap was skipped for "
            f"{len(stale_roots)} stale pytest root(s); whether any of their daemons is still running is unchecked"
        )
    elif stale_roots:
        try:
            snapshot = list_procs()
        except Exception:  # noqa: BLE001 -- a startup probe is never a verdict
            snapshot = []
        if not snapshot:
            _bounded_ps.add_notice(
                f"the process listing came back empty, so this run's START reap skipped "
                f"{len(stale_roots)} stale pytest root(s); their daemons stay running"
            )
        # nexus-xzorj: these kills target an earlier, dead session's daemons on purpose; the signal fence counts
        # them sanctioned, not foreign.
        with _signal_fence.sanctioned("conftest START stale-daemon reaper"):
            for stale in stale_roots:
                drained.extend(reap(tmp_root=stale, _list_procs=lambda: snapshot))
    return drained
