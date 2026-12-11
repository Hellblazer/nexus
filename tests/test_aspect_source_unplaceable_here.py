# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Which aspect tasks a host hands back because their source is on another host.

The engine journey is ``test_a_task_whose_file_is_on_another_host_is_handed_back_not_counted`` in
tests/test_aspect_worker_tuples.py; this is its tenant-free table and the drain loop's pause.
"""
from __future__ import annotations

import json
import ntpath
import os
import re
from types import SimpleNamespace

import pytest

from nexus import aspect_worker_tuples as wt
from nexus.aspect_worker import AspectExtractionWorker, DrainTimeoutError, drain_worker
from nexus.aspect_worker_tuples import placed_on_another_host, source_unplaceable_here
from nexus.db.t2 import http_tuple_store as tmod
from nexus.db.t2.records import SubspaceCensus
from tests._module_seam import setattr_in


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
    [
        ("/home/u/repo/docs/a.md", True),
        ("//srv/share/a.md", False),  # a UNC path is this host's own form on Windows
        ("D:\\repo\\a.md", False),
        ("docs/a.md", False),
        ("ab" * 32, False),
    ],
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


# What ``ntpath.isabs`` says of a root-only path differs by interpreter: True on 3.12, False from 3.13.
_ISABS_VARIANTS = {
    "this interpreter": ntpath.isabs,
    "3.12": lambda p: p.replace("/", "\\").startswith("\\") or ntpath.isabs(p),
    "3.13": lambda p: bool(re.match(r"^(?:[A-Za-z]:[\\/]|[\\/]{2})", p)),
}


@pytest.mark.parametrize("variant", list(_ISABS_VARIANTS))
@pytest.mark.parametrize(
    ("source_path", "expected"),
    [
        ("/home/u/a.md", True),  # the other OS's absolute form
        ("//srv/share/a.md", False),  # UNC with forward slashes
        ("C:/x", False),
        ("\\\\srv\\s\\a", False),  # UNC, this host's own form
    ],
)
def test_on_a_windows_host_placement_does_not_depend_on_what_isabs_says_of_a_root_only_path(
    monkeypatch: pytest.MonkeyPatch, variant: str, source_path: str, expected: bool,
) -> None:
    """The whole predicate on a Windows host, on both interpreters' ``isabs``: a POSIX absolute path
    is handed back (3.12's ``isabs('/x')`` is True, and anything that asked it would call the path
    this host's own)."""
    monkeypatch.setattr("nexus.aspect_worker._resolve_source_uri_from_doc_id", lambda coll, doc: "")
    monkeypatch.setattr("nexus.aspect_readers.is_file_routed_collection", lambda coll, **kw: coll.startswith("rdr__"))
    monkeypatch.setattr(ntpath, "isabs", _ISABS_VARIANTS[variant])
    setattr_in(monkeypatch, wt, "os.name", "nt")
    setattr_in(monkeypatch, wt, "os.path", ntpath)
    assert placed_on_another_host("rdr__x", source_path, "1.1.1") is expected


def _task(idx: int, source_path: str, *, claim_state: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"{idx:04x}", created_at=f"2026-12-01T00:00:{idx:02d}Z", claim_state=claim_state,
        body=json.dumps({"collection": "rdr__x", "source_path": source_path, "doc_id": f"1.1.{idx}"}),
    )


class _Rows:
    """An ``rd`` that pages two rows at a time by ``since=(created_at, id)``, whatever ``n`` is asked."""

    def __init__(self, rows: list[SimpleNamespace]) -> None:
        self.rows = rows
        self.reads = 0

    def rd(self, subspace, keys, *, n=1, since=None, **_kw):
        self.reads += 1
        rest = [r for r in self.rows if since is None or (r.created_at, r.id) > since]
        return rest[:2]


_MIXED = [
    _task(1, "D:\\repo\\a.md"),
    _task(2, "docs/b.md"),  # relative: this host dead-letters it, so a drain waits on it
    _task(3, "\\\\srv\\s\\c.md"),
    _task(4, "D:\\repo\\d.md", claim_state="claimed"),  # claimed: the census counts it, not this scan
    _task(5, "D:/repo/e.md"),
]
_POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="the shape test names the other OS's form from this host's side")


@_POSIX_ONLY
def test_the_other_host_scan_counts_only_available_tasks_of_the_other_oss_form_across_pages() -> None:
    assert wt.other_host_available_tasks(_Rows(_MIXED)) == 3


def test_the_other_host_scan_counts_none_when_the_read_fails() -> None:
    class Broken:
        def rd(self, *a, **k):
            raise RuntimeError("503")

    assert wt.other_host_available_tasks(Broken()) == 0


@_POSIX_ONLY
def test_the_other_host_count_is_rescanned_on_an_interval_and_only_while_a_task_is_available() -> None:
    now = [0.0]
    rows = _Rows(_MIXED)
    others = wt.OtherHostTasks(rescan_s=5.0, clock=lambda: now[0])
    assert others.not_awaited(rows, 4) == 3
    reads = rows.reads
    assert others.not_awaited(rows, 4) == 3 and rows.reads == reads, "within the interval: no rescan"
    now[0] = 6.0
    assert others.not_awaited(rows, 2) == 2, "never more than the census says is available"
    assert rows.reads > reads
    assert others.not_awaited(rows, 0) == 0 and others.count == 0, "nothing available: nothing held aside"


def _drain_with(monkeypatch: pytest.MonkeyPatch, tmp_path, *, available: int, claimed: int = 0, rows) -> None:
    class Side:
        def __init__(self, *a, **k) -> None:
            pass

        def subspace_stats(self, subspace, **_kw):
            return SubspaceCensus(
                subspace="aspects", total=available + claimed, available=available, claimed=claimed, dead=0,
                consumed=0, expired_unpurged=0, oldest_created_at=None, newest_created_at=None, lapsed=0,
            )

        def rd(self, *a, **k):
            return rows.rd(*a, **k)

        def close(self) -> None:
            pass

    monkeypatch.setattr(tmod, "HttpTupleStore", Side)
    drain_worker(tmp_path / "unused.db", timeout=0.2, poll_interval=0.02)


@_POSIX_ONLY
def test_a_drain_does_not_wait_on_tasks_only_another_hosts_worker_can_serve(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """An other-host task is handed back, not dead-lettered, so it stays available while no worker here
    will take it; waiting on it would end every drain in ``DrainTimeoutError``."""
    rows = _Rows([_task(1, "D:\\repo\\a.md"), _task(3, "D:/repo/c.md")])
    _drain_with(monkeypatch, tmp_path, available=2, rows=rows)


@_POSIX_ONLY
def test_a_drain_still_waits_on_the_tasks_this_host_serves_and_the_timeout_names_the_others(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    rows = _Rows([_task(1, "D:\\repo\\a.md"), _task(2, "docs/b.md"), _task(3, "D:/repo/c.md")])
    with pytest.raises(DrainTimeoutError) as exc:
        _drain_with(monkeypatch, tmp_path, available=3, claimed=1, rows=rows)
    assert exc.value.stuck_count == 2, "one available task here plus the claimed one"
    assert "2 name a file on another host" in str(exc.value)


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
        stopped_before_request = False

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
