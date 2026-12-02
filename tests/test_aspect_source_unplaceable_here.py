# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Which aspect tasks a host hands back because their source is on another host.

The engine journey is ``test_a_task_whose_file_is_on_another_host_is_handed_back_not_counted`` in
tests/test_aspect_worker_tuples.py; this is its tenant-free table and the drain loop's pause.
"""
from __future__ import annotations

import os

import pytest

from nexus import aspect_worker_tuples as wt
from nexus.aspect_worker import AspectExtractionWorker
from nexus.aspect_worker_tuples import placed_on_another_host, source_unplaceable_here


@pytest.mark.parametrize(
    "source_path",
    [
        "D:\\repo\\docs\\rdr\\RDR-001-title.md",  # another OS's absolute path
        "D:/repo/docs/rdr/RDR-001.md",
        "\\\\fileserver\\share\\docs\\x.md",
    ],
)
def test_another_oss_absolute_form_on_a_posix_host_is_unplaceable(source_path: str) -> None:
    assert source_unplaceable_here(source_path, windows=False) is True


@pytest.mark.parametrize(
    "source_path",
    [
        "",
        "docs/rdr/RDR-002.md",  # relative: nothing says another host could place it
        "README.md",
        "Notes v1.2",  # a title with a dot
        "ab" * 32,  # an MCP store_put chunk hash (64 hex)
        "ab" * 16,  # the historical 32-hex form
        "/repo/docs/a.md",  # this host's own absolute form
    ],
)
def test_everything_else_keeps_the_dead_letter_route_on_a_posix_host(source_path: str) -> None:
    assert source_unplaceable_here(source_path, windows=False) is False


@pytest.mark.parametrize(
    ("source_path", "expected"),
    [("/home/u/repo/docs/a.md", True), ("D:\\repo\\a.md", False), ("docs/a.md", False), ("ab" * 32, False)],
)
def test_on_a_windows_host_the_posix_absolute_form_is_the_other_oss(source_path: str, expected: bool) -> None:
    assert source_unplaceable_here(source_path, windows=True) is expected


@pytest.mark.skipif(os.name == "nt", reason="a drive-letter path is this host's own absolute form on Windows")
def test_a_placement_needs_every_input_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shape alone never hands a task back: the catalog row's ``source_uri`` and the collection's
    routing are the other inputs ``_attributed`` uses."""
    foreign = "D:\\repo\\docs\\a.md"
    catalog = {"uri": ""}
    monkeypatch.setattr("nexus.aspect_worker._resolve_source_uri_from_doc_id", lambda coll, doc: catalog["uri"])
    # routing by name prefix: the catalog row lookup behind the real one needs a tenant, and is not the subject here
    monkeypatch.setattr("nexus.aspect_readers.is_file_routed_collection", lambda coll, **kw: coll.startswith("rdr__"))
    assert placed_on_another_host("rdr__x", foreign, "1.1.1") is True
    catalog["uri"] = "file://D:\\repo\\docs\\a.md"
    assert placed_on_another_host("rdr__x", foreign, "1.1.1") is False, "the catalog row names a source_uri"
    catalog["uri"] = ""
    assert placed_on_another_host("knowledge__x", foreign, "1.1.1") is False, "not file-routed"
    assert placed_on_another_host("rdr__x", "/repo/docs/a.md", "1.1.1") is False, "this host's own form"
    assert placed_on_another_host("rdr__x", "docs/a.md", "1.1.1") is False, "relative"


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
            if claimed >= 2:
                worker._stop_event.set()

        def handback_pause_s(self) -> float:
            return next(pauses)

    monkeypatch.setattr(worker, "_tuple_side", Side())
    monkeypatch.setattr(worker, "_wait_for_wake_or_timeout", waits.append)
    worker._run_loop()

    assert claimed == 2
    assert waits == [30.0], "the all-handback batch waited its pause; the batch that did other work did not"
    assert (wt.HANDBACK_BACKOFF_BASE_S, wt.HANDBACK_BACKOFF_CAP_S) == (30.0, 300.0)
