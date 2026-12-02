# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Which unattributable aspect tasks are a fact about the host, and which about the document.

The engine journey is ``test_a_task_whose_file_is_on_another_host_is_handed_back_not_counted`` in
tests/test_aspect_worker_tuples.py; this is its tenant-free classifier table.
"""
from __future__ import annotations

import pytest

from nexus.aspect_worker import AspectExtractionWorker
from nexus.aspect_worker_tuples import source_unplaceable_here


@pytest.mark.parametrize(
    "source_path",
    [
        "D:\\git\\Augur\\docs\\rdr\\RDR-001-oracle-v2-cockpit-conductor.md",  # another OS's absolute path
        "D:/git/Augur/docs/rdr/RDR-001.md",
        "\\\\qwent\\share\\docs\\x.md",
        "docs/rdr/RDR-002.md",  # relative: the repo root that anchors it is not registered here
        "README.md",  # a file at the root of a repo, no separator
    ],
)
def test_a_path_this_host_cannot_anchor_is_handed_back(source_path: str) -> None:
    assert source_unplaceable_here(source_path) is True


@pytest.mark.parametrize(
    "source_path",
    [
        "",
        "ab" * 32,  # an MCP store_put chunk hash (64 hex)
        "ab" * 16,  # the historical 32-hex form
        "a-note-title-with-no-extension",
    ],
)
def test_a_name_no_host_can_place_stays_on_the_dead_letter_path(source_path: str) -> None:
    assert source_unplaceable_here(source_path) is False


def test_the_drain_loop_pauses_after_an_all_handback_batch_instead_of_re_claiming_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``release`` has no delay and the engine hands the oldest task out first, so the loop is what
    keeps a handed-back task from being re-claimed in a hot spin: it waits ``handback_pause_s()``
    (through the wake-aware wait, so a stop or a same-box enqueue still ends it) before it claims
    again, and does not wait when the batch did other work."""
    monkeypatch.setenv("NX_ASPECT_WORKER_AUTOSTART", "0")
    monkeypatch.setattr("nexus.migration.state.is_migrating", lambda: False)
    worker = AspectExtractionWorker(poll_interval=0.1)
    pauses = iter([30.0, 0.0])
    waits: list[float] = []
    claimed = 0

    class Side:
        parked = False

        def supported(self) -> bool:
            return True

        def claim_batch(self, *, park: bool):
            nonlocal claimed
            claimed += 1
            return ([object()], False)

        def process(self, claims) -> None:
            return None

        def handback_pause_s(self) -> float:
            return next(pauses)

    def wait(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(worker, "_tuple_side", Side())
    monkeypatch.setattr(worker, "_wait_for_wake_or_timeout", wait)
    # stop once the second batch has been processed
    real_process = Side.process

    def process(self, claims) -> None:
        real_process(self, claims)
        if claimed >= 2:
            worker._stop_event.set()

    monkeypatch.setattr(Side, "process", process)
    worker._run_loop()

    assert claimed == 2
    assert waits == [30.0], "the all-handback batch waited its pause; the batch that did other work did not"
