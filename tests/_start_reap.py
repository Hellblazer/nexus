# SPDX-License-Identifier: AGPL-3.0-or-later
"""The reaper passes that need a process listing: the reaper fixture's START and END passes and the crashed-run
tmp tree drain (moved out of ``tests/conftest.py``, nexus-zzbtl).

``tests/conftest.py`` keeps ``_drain_stale_roots_at_start`` and ``_drain_stale_tmp_run`` as thin names that
pass in its own ``stale_pytest_roots``, ``_ps_all`` and ``reap_leaked_test_daemons``, so a test that patches
those on the conftest module still steers the drain.

Windows has no process listing to give any of them (no POSIX ``ps``, and the reap matches command lines,
which ``tasklist`` does not print), so nothing is probed there and the summary says the daemons are unchecked.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from tests import _bounded_ps, _signal_fence


def _note_skipped_on_windows(what: str) -> None:
    _bounded_ps.add_notice(
        f"process listing is not available on Windows, so {what}; "
        f"whether any of their daemons is still running is unchecked"
    )


def reap_own_root_at_end(basetemp: Path, *, reap: Callable[..., list[tuple[str, int]]]) -> list[tuple[str, int]]:
    """The END pass: this run's own leaks under *basetemp*; returns ``(label, pid)`` per signal sent."""
    if sys.platform == "win32":
        # No path in the line: each xdist worker has its own basetemp, and identical lines print once with a count.
        _note_skipped_on_windows("this run's END reap was skipped for its own pytest root")
        return []
    return reap(tmp_root=basetemp)


def drain_stale_tmp_run(
    pytest_root: Path,
    *,
    list_procs: Callable[[], list[tuple[int, str]]],
    reap: Callable[..., list[tuple[str, int]]],
    kill: Callable[[int, str], None] | None = None,
) -> None:
    """The drain for a crashed run's private pytest tree (``tests/_tmp_root.py``, nexus-kyujr): its basetemp is
    no sibling of ours, so the START pass never sees it. Same scoped reaper, one listing. *kill* is the reaper's
    test seam (``(pid, signal_name)``)."""
    if sys.platform == "win32":
        _note_skipped_on_windows(f"the stale tmp-run drain was skipped for {pytest_root}")
        return
    snapshot = list_procs()
    with _signal_fence.sanctioned("stale tmp-run drain"):  # an earlier, dead run's daemons (nexus-xzorj)
        reap(tmp_root=pytest_root, _list_procs=lambda: snapshot, _kill=kill)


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
    """
    orig_tmp = os.environ.get("NX_TEST_TMP_ORIG")  # tests/_tmp_root.py moved TMPDIR (nexus-kyujr)
    stale_roots = stale_roots_of(basetemp, extra_tempdirs=[Path(orig_tmp)] if orig_tmp else [])
    drained: list[tuple[str, int]] = []
    if stale_roots and sys.platform == "win32":
        _note_skipped_on_windows(f"this run's START reap was skipped for {len(stale_roots)} stale pytest root(s)")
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
