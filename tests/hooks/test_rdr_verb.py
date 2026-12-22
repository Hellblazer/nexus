# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the ``rdr`` SessionStart hook verb (RDR-215 bead nexus-q02nx.21),
ported from ``tests/hooks/test_rdr_hook.py``.

Most of the original suite drove ``conexus/hooks/scripts/rdr_hook.py`` by
importing it fresh per test via ``importlib.util.spec_from_file_location``
(a NEW module object each time, so module-level mutable state --
``_RESOLUTION_FAILURES``, ``_T2_ROWS_CACHE`` -- started empty for every
test) and calling its helpers or ``main()`` (which ``print()``ed to stdout
and raised ``SystemExit``). ``nexus.hooks.rdr_verb`` is a real package
module, imported ONCE and shared across the whole test session, so this
file adds an autouse fixture that resets that state between tests
(:func:`_reset_module_state`) -- the one adaptation the module-vs-script
import model requires; every assertion below is otherwise the original
pinned behaviour, with ``main()`` calls replaced by ``run(None)`` calls and
``capsys``-captured stdout replaced by ``HookResult.stdout``.

The script and its own test file were deleted at nexus-z9cz2 once nothing
shipped executed it; this file is the only suite for the hook.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from nexus.hooks import rdr_verb as rdr_hook_module
from tests._child_encoding import PYTHON_CHILD_ENCODING

# RDR-109 Phase 2: this file asserts cloud-mode canonical behavior
# (voyage-* embedder names, canonical-set defaults). The cloud_mode
# fixture sets credentials and forces ``is_local_mode()`` to False so
# the assertions hold regardless of the host environment.
pytestmark = pytest.mark.usefixtures("cloud_mode")

REPO_ROOT = Path(__file__).resolve().parents[2]
#: ``docs/rdr`` as the hook prints it: relative, with the platform separator.
_RDR_REL = os.path.join("docs", "rdr")
PACKAGE_TABLE_PATH = REPO_ROOT / "src" / "nexus" / "tables" / "rdr-lifecycle.toml"


@pytest.fixture()
def rdr_hook_mod():
    """The ported verb module, exactly as :func:`run` and its helpers are
    imported everywhere else -- no per-test reimport, unlike the retired
    script-loading fixture (see the module docstring for why that is safe
    here)."""
    return rdr_hook_module


@pytest.fixture(autouse=True)
def _reset_module_state():
    """``rdr_verb`` is one shared module across the whole test session, so
    its two module-level mutable globals must not leak between tests the
    way a fresh ``spec_from_file_location`` import used to prevent for
    free."""
    rdr_hook_module._RESOLUTION_FAILURES.clear()
    rdr_hook_module._T2_ROWS_CACHE.clear()
    rdr_hook_module._T2_LATE.clear()
    rdr_hook_module._T2_PENDING.clear()
    yield
    rdr_hook_module._RESOLUTION_FAILURES.clear()
    rdr_hook_module._T2_ROWS_CACHE.clear()
    rdr_hook_module._T2_LATE.clear()
    rdr_hook_module._T2_PENDING.clear()


@pytest.mark.t2_tenant
def test_resolve_rdr_collection_synthesises_conformant_when_catalog_absent(
    rdr_hook_mod, tmp_path, monkeypatch,
):
    """No catalog at the configured path: helper falls back to the
    indexer's path-derived conformant synthesis. Keeps SessionStart
    functional on workstations that have not initialized the catalog
    while still emitting a 4-segment name that satisfies T3's
    strict-naming guard (RDR-103 Phase 5).
    """
    repo = tmp_path / "isolated"
    repo.mkdir()
    monkeypatch.setattr(
        "nexus.config.catalog_path",
        lambda: tmp_path / "no_such_catalog",
    )
    monkeypatch.setattr(
        "nexus.repo_identity._repo_identity",
        lambda r: ("isolated", "abcdef12"),
    )
    name = rdr_hook_mod._resolve_rdr_collection(repo)
    assert name == "rdr__isolated-abcdef12__voyage-context-3__v1"


# ── nexus-e19sa (Sam's ruling, 2026-09-02): the reconcile half is gone,
# the summary must actually print ──────────────────────────────────────────
#
# The file filter used to be ``re.match(r"\d+", p.stem)`` against stems shaped
# ``rdr-201-...``: zero matches, ``sys.exit(0)`` before any logic, on every
# session since the hook was written. Nobody noticed the silence. The
# reconcile tests that lived here exercised ``_reconcile`` directly and so
# never saw that ``main`` could not reach it; they went with the code they
# pinned. What replaces them pins the two things that matter now: the filter
# selects this repo's real files, and the summary prints for the real tree.


@pytest.mark.parametrize(
    "stem,expected",
    [
        ("rdr-201-closed-vocabularies-as-checked-tables", "201"),
        ("rdr137-test-fixture-partition-deliverable", "137"),
        ("001-legacy-shape", "001"),
        ("RDR-005-upper-case", "005"),
        ("status-census-2026-09-01", None),
        ("README", None),
        ("rdr-", None),
    ],
)
def test_extract_rdr_id_matches_this_repos_filename_shapes(rdr_hook_mod, stem, expected) -> None:
    assert rdr_hook_mod._extract_rdr_id(Path(f"/x/{stem}.md")) == expected


def test_rdr_files_selects_every_rdr_in_a_fixture_tree_and_nothing_else(
    rdr_hook_mod, tmp_path,
) -> None:
    rdr_dir = tmp_path / "docs" / "rdr"
    (rdr_dir / "post-mortem").mkdir(parents=True)
    for name in (
        "rdr-201-thing.md", "rdr137-legacy.md", "001-older.md",
        "README.md", "AGENTS.md", "template.md", "status-census-2026-09-01.md",
    ):
        (rdr_dir / name).write_text("---\nstatus: draft\n---\n", encoding="utf-8")
    (rdr_dir / "post-mortem" / "rdr-191-postmortem.md").write_text("---\nstatus: closed\n---\n", encoding="utf-8")

    selected = sorted(p.name for p in rdr_hook_mod._rdr_files(rdr_dir))
    assert selected == ["001-older.md", "rdr-201-thing.md", "rdr137-legacy.md"]


def test_rdr_files_on_the_real_tree_is_not_vacuous(rdr_hook_mod) -> None:
    """The filter that selected nothing for the life of this hook must select
    this repo's own RDRs (nexus-moht0 vacuous-gate doctrine: a sweep that
    examined nothing is a failure, not a pass)."""
    files = rdr_hook_mod._rdr_files(REPO_ROOT / "docs" / "rdr")
    assert len(files) > 200, len(files)
    assert all(rdr_hook_mod._extract_rdr_id(p) for p in files)
    assert "AGENTS.md" not in {p.name for p in files}


@pytest.mark.t2_tenant
def test_summary_prints_for_this_repos_real_tree(rdr_hook_mod, monkeypatch) -> None:
    """The ruling's own test: run the verb against THIS checkout's real
    ``docs/rdr/`` tree, with only the substrate calls (T2, catalog, the
    ``nx collection list`` subprocess) stubbed, and require the summary
    line to appear in the returned ``HookResult.stdout`` with a document
    count that could only come from the real files. Silence is the
    failure this hook shipped with."""
    mod = rdr_hook_mod
    monkeypatch.setattr(mod, "_repo_root", lambda: REPO_ROOT)
    monkeypatch.setattr(mod, "_load_all_t2_statuses", lambda repo: {"1": "closed", "2": "closed", "3": "accepted"})
    monkeypatch.setattr(mod, "_resolve_rdr_collection", lambda root: "rdr__nexus-1-1__voyage-context-3__v1")
    monkeypatch.setattr(mod, "_collection_exists", lambda target: False)

    result = mod.run(None)
    assert not result.crashed
    out = result.stdout or ""
    # The relative path is printed with the platform separator (a backslash on Windows).
    m = re.search(
        r"^RDR: (\d+) documents \((\d+) RDRs: 2 closed, 1 accepted\) in "
        + re.escape(_RDR_REL) + r" but NOT indexed\.$", out, re.M,
    )
    assert m, out
    documents, rdrs = int(m.group(1)), int(m.group(2))
    assert rdrs > 200, out
    # nexus-owna8: the document count is the indexer's own walk (recursive,
    # joint/ and post-mortem/ included), so it reconciles with the collection.
    assert documents == sum(1 for p in (REPO_ROOT / "docs" / "rdr").rglob("*.md") if p.is_file()), out
    assert documents > rdrs, out
    assert "Run: nx index repo" in out
    # nexus-3o4lt: the old remedy minted curator-owner rows with absolute
    # paths for every RDR; the hook must never recommend it again.
    assert "nx index rdr" not in out


def test_hook_carries_no_writer(rdr_hook_mod) -> None:
    """Ruling nexus-e19sa: the reconcile half is deleted, not disabled. A
    future re-introduction has to argue with this."""
    for name in ("_reconcile", "_update_file_status", "_update_t2_status",
                 "_STATUS_ORDER", "_TERMINAL", "_derive_status_order_and_terminal"):
        assert not hasattr(rdr_hook_mod, name), name


def test_exclude_files_covers_agents_md(rdr_hook_mod) -> None:
    assert "agents.md" in rdr_hook_mod._EXCLUDE_FILES


def test_real_table_declares_a_version():
    import tomllib

    doc = tomllib.loads(PACKAGE_TABLE_PATH.read_text(encoding="utf-8"))
    assert isinstance(doc["table"].get("version"), int)


@pytest.mark.t2_tenant
def test_session_start_names_rdrs_with_unchecked_fix_edits(rdr_hook_mod, tmp_path, monkeypatch) -> None:
    """nexus-zbdm0: a draft RDR whose file moved past its gated commit gets a
    one-line pointer at /conexus:rdr-fix, so the fix step has a surface
    that fires without anyone opening the gate skill."""
    mod = rdr_hook_mod
    root = tmp_path
    (root / "docs" / "rdr").mkdir(parents=True)
    f = root / "docs" / "rdr" / "rdr-204-example.md"
    f.write_text("---\nstatus: draft\n---\n# x\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "gated"], check=True)
    gated = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%h"], capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()
    f.write_text("---\nstatus: draft\n---\n# x fixed\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-am", "fix"], check=True)

    monkeypatch.setattr(mod, "_repo_root", lambda: root)
    monkeypatch.setattr(mod, "_load_all_t2_statuses", lambda repo: {"204": "draft"})
    monkeypatch.setattr(mod, "_load_gated_commits", lambda repo: {"204": gated})
    monkeypatch.setattr(mod, "_resolve_rdr_collection", lambda r: None)
    monkeypatch.setattr(mod, "_collection_exists", lambda t: False)
    out = mod.run(None).stdout or ""
    assert f"RDR-204: edits since the gated commit {gated}" in out, out
    assert "/conexus:rdr-fix 204" in out

    # Same tree, gated commit equals the tip: no line.
    tip = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%h"], capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()
    monkeypatch.setattr(mod, "_load_gated_commits", lambda repo: {"204": tip})
    assert "rdr-fix" not in (mod.run(None).stdout or "")


def test_gated_commits_key_on_the_bare_number(rdr_hook_mod, monkeypatch) -> None:
    mod = rdr_hook_mod
    rows = [
        {"title": "RDR-105-gate-latest", "content": "commit: abc1234\n"},
        {"title": "097-gate-latest", "content": "outcome: PASSED\ncommit: \"def5678\"\n"},
        {"title": "204", "content": "status: draft\n"},
    ]
    monkeypatch.setattr(mod, "_fetch_rdr_rows", lambda repo: rows)
    assert mod._load_gated_commits("nexus") == {"105": "abc1234", "97": "def5678"}


def test_the_hook_reads_the_same_statuses_and_gates_from_the_whole_project_and_the_narrow_one(rdr_hook_mod, monkeypatch) -> None:
    """nexus-pxp44: the fetch now asks the engine for the status and gate-latest
    rows only; an older engine still answers the whole project. Same data, same
    output, either way."""
    mod = rdr_hook_mod
    status_titles = ["042", "7", "RDR-105"]
    gate_titles = ["042-gate-latest", "RDR-105-gate-latest"]
    other_titles = ["042-research", "RDR-105-notes", "42-final", "plain title", "gate-latest-not"]
    whole = [
        {"id": i, "title": t, "content": "status: accepted\n" if t in status_titles else f"commit: abc{i}\n"}
        for i, t in enumerate(status_titles + gate_titles + other_titles)
    ]
    narrow = [r for r in whole if r["title"] in status_titles + gate_titles]

    def load(rows):
        monkeypatch.setattr(mod, "_fetch_rdr_rows", lambda repo: rows)
        return mod._load_all_t2_statuses("nexus"), mod._load_gated_commits("nexus")

    assert load(whole) == load(narrow)
    statuses, gated = load(narrow)
    assert statuses == {"42": "accepted", "7": "accepted", "105": "accepted"}
    assert gated == {"42": "abc3", "105": "abc4"}


def test_uncommitted_rdr_file_is_not_reported(rdr_hook_mod, tmp_path) -> None:
    mod = rdr_hook_mod
    (tmp_path / "docs" / "rdr").mkdir(parents=True)
    f = tmp_path / "docs" / "rdr" / "rdr-204-example.md"
    f.write_text("---\nstatus: draft\n---\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert mod._unchecked_fix_edits(tmp_path, [f], {"204": "draft"}, {"204": "abc1234"}) == []


def test_collection_exists_asks_the_store_not_the_listing(rdr_hook_mod, monkeypatch) -> None:
    """nexus-owna8: existence comes from the T3 client's own answer."""
    mod = rdr_hook_mod

    class _T3:
        def collection_info(self, name):
            if name != "rdr__1-1__voyage-context-3__v1":
                raise KeyError(name)
            return {"count": 1, "metadata": {}}
    monkeypatch.setattr("nexus.db.make_t3", lambda: _T3())
    assert mod._collection_exists("rdr__1-1__voyage-context-3__v1")
    assert not mod._collection_exists("rdr__other__voyage-context-3__v1")


def test_resolution_failure_is_logged_not_swallowed(rdr_hook_mod, monkeypatch, tmp_path) -> None:
    """nexus-ujdha: this used to replace structlog.get_logger globally with a
    fake that had only .warning(). Run alone, nexus.indexer was first imported
    inside the hook's path-derived fallback, AFTER the patch, so its
    module-level logger became the fake and the fallback's .debug() raised:
    the test failed in isolation and passed in the full suite, where
    nexus.indexer was already imported. capture_logs() records the real event
    and leaks nothing into modules imported during the test."""
    mod = rdr_hook_mod

    def boom():
        raise ConnectionError("engine down")
    monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", boom)
    monkeypatch.setattr("nexus.repo_identity._repo_identity", lambda r: ("isolated", "abcdef12"))
    with capture_logs() as logged:
        name = mod._resolve_rdr_collection(tmp_path)
    assert name == "rdr__isolated-abcdef12__voyage-context-3__v1"
    assert any(
        e["event"] == "rdr_hook_collection_resolution_failed" and e.get("source") == "catalog"
        for e in logged
    ), logged


def test_unparseable_resolver_name_falls_back_to_the_path_derived_guess(
    rdr_hook_mod, monkeypatch, tmp_path,
) -> None:
    """nexus-n9xjy: the resolver's ValueError (the catalog returned a
    quarantine- sibling the client cannot parse) is loud for every writer,
    but this read-only hook keeps its best-effort guess: the ValueError is
    logged under source=catalog and the path-derived name comes back."""
    from nexus.catalog.collection_name import CollectionName

    mod = rdr_hook_mod

    class _Cat:
        def collection_for_repo(self, repo, content_type, *, bump=False):
            return CollectionName.parse("quarantine-rdr__1-1__voyage-context-3__v1")

    monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", lambda: _Cat())
    monkeypatch.setattr("nexus.repo_identity._repo_identity", lambda r: ("isolated", "abcdef12"))
    with capture_logs() as logged:
        name = mod._resolve_rdr_collection(tmp_path)
    assert name == "rdr__isolated-abcdef12__voyage-context-3__v1"
    assert any(
        e["event"] == "rdr_hook_collection_resolution_failed"
        and e.get("source") == "catalog"
        and "quarantine-rdr" in str(e)
        for e in logged
    ), logged


def test_indexed_document_count_matches_the_indexer_walk(rdr_hook_mod, tmp_path) -> None:
    rdr_dir = tmp_path / "docs" / "rdr"
    (rdr_dir / "post-mortem").mkdir(parents=True)
    (rdr_dir / "joint").mkdir()
    for name in ("rdr-201-thing.md", "README.md", "AGENTS.md"):
        (rdr_dir / name).write_text("x", encoding="utf-8")
    (rdr_dir / "post-mortem" / "rdr-191-postmortem.md").write_text("x", encoding="utf-8")
    (rdr_dir / "joint" / "JDR-001.md").write_text("x", encoding="utf-8")
    (rdr_dir / "notes.txt").write_text("x", encoding="utf-8")
    assert rdr_hook_mod._indexed_document_count(rdr_dir) == 5
    assert len(rdr_hook_mod._rdr_files(rdr_dir)) == 1


def test_slow_t3_answer_falls_back_to_the_listing_within_the_hook_budget(
    rdr_hook_mod, monkeypatch,
) -> None:
    """Review of a71c93e92: the T3 client's request timeout (30s) exceeds
    the hook's 10s cap, so a slow store had the harness kill the hook before
    the fallback ran. The T3 call now has its own deadline."""
    import time

    mod = rdr_hook_mod
    monkeypatch.setattr(mod, "_T3_DEADLINE_S", 0.2)

    class _SlowT3:
        def collection_info(self, name):
            time.sleep(2)
            return {"count": 1, "metadata": {}}
    monkeypatch.setattr("nexus.db.make_t3", lambda: _SlowT3())

    class _Done:
        returncode = 0
        stdout = "rdr__1-1__voyage-context-3__v1\n"
    monkeypatch.setattr("nexus.bounded_subprocess.run_bounded", lambda *a, **k: _Done())

    started = time.monotonic()
    assert mod._collection_exists("rdr__1-1__voyage-context-3__v1")
    assert not mod._collection_exists("rdr__other__voyage-context-3__v1")
    assert time.monotonic() - started < 1.5


def test_slow_t3_worker_cannot_hold_the_process_past_the_deadline(
    rdr_hook_mod, monkeypatch,
) -> None:
    """nexus-r8643 (intrastate review [26115] #3): the sibling test above
    pins that a slow T3 answer falls back to the listing WITHIN budget, but
    not that the process can actually exit once it does. The pre-fix code
    handed the T3 call to a ``ThreadPoolExecutor`` and called
    ``pool.shutdown(wait=False)`` on timeout -- that neither cancels nor
    interrupts the already-running worker, and ``ThreadPoolExecutor``
    threads are NON-daemon (``concurrent.futures`` installs an ``atexit``
    handler that joins every active worker before interpreter exit), so a
    genuinely hung T3 client left a thread the SessionStart hook process
    could not exit past -- it would outlive ``_T3_DEADLINE_S`` and get
    killed by the harness's 10s cap instead of falling back cleanly.

    This pins the property that closes the gap: whatever thread a timed-out
    call leaves running is a DAEMON thread (``threading.Thread(daemon=True)``
    has no such atexit handler), so a real process hosting this hook can
    exit immediately after the fallback runs, with the stalled T3 call
    still in flight in the background."""
    import threading
    import time

    mod = rdr_hook_mod
    monkeypatch.setattr(mod, "_T3_DEADLINE_S", 0.2)

    release = threading.Event()

    class _HangingT3:
        def collection_info(self, name):
            # Never returns within the hook's own budget -- release() lets
            # it finish at teardown so it does not leak across tests.
            release.wait(timeout=5)
            return {"count": 1, "metadata": {}}
    monkeypatch.setattr("nexus.db.make_t3", lambda: _HangingT3())

    class _Done:
        returncode = 0
        stdout = ""
    monkeypatch.setattr("nexus.bounded_subprocess.run_bounded", lambda *a, **k: _Done())

    before = {t.ident for t in threading.enumerate()}
    started = time.monotonic()
    try:
        assert mod._collection_exists("rdr__1-1__voyage-context-3__v1") is False
        assert time.monotonic() - started < 1.0

        leftover = [
            t for t in threading.enumerate()
            if t.ident not in before and t.is_alive()
        ]
        assert leftover, "expected the still-running T3 worker thread to be observable"
        assert all(t.daemon for t in leftover), (
            "a NON-daemon thread survived the T3 timeout -- it would block "
            f"process exit past the hook's deadline: {leftover}"
        )
    finally:
        release.set()


def test_resolution_failure_reaches_stderr_without_structlog(rdr_hook_mod, monkeypatch, capsys):
    """nexus-4ti7e: the failure line must not depend on structlog, which the
    interpreter that ran this hook on 2026-09-08 did not have either."""
    import builtins

    real_import = builtins.__import__

    def no_structlog(name, *a, **k):
        if name == "structlog":
            raise ModuleNotFoundError("No module named 'structlog'")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_structlog)
    rdr_hook_mod._log_resolution_error("catalog", ModuleNotFoundError("No module named 'nexus'"))
    err = capsys.readouterr().err
    assert "collection resolution failed (catalog)" in err
    assert "No module named 'nexus'" in err and "[python " in err


def test_resolution_failure_is_named_on_the_verdict_line_and_in_the_log(rdr_hook_mod, tmp_path, monkeypatch):
    """nexus-4ti7e: an exit-0 SessionStart hook shows only stdout, so the
    NOT-indexed verdict itself names the failure; a durable log keeps it."""
    log = tmp_path / "rdr_hook.log"
    monkeypatch.setenv("NX_RDR_HOOK_LOG", str(log))
    rdr_hook_mod._RESOLUTION_FAILURES.clear()
    rdr_hook_mod._log_resolution_error("catalog", ModuleNotFoundError("No module named 'nexus'"))
    assert rdr_hook_mod._RESOLUTION_FAILURES == [
        f"catalog: ModuleNotFoundError: No module named 'nexus' [python {sys.executable}]"
    ]
    assert "resolution failed catalog: ModuleNotFoundError" in log.read_text(encoding="utf-8")
    rdr_hook_mod._RESOLUTION_FAILURES.clear()


@pytest.mark.t2_tenant
def test_main_prints_the_resolution_failure_on_the_verdict_line(rdr_hook_mod, tmp_path, monkeypatch):
    """Reverting the verdict-line print leaves this red (nexus-4ti7e)."""
    root = tmp_path / "repo"
    (root / "docs" / "rdr").mkdir(parents=True)
    (root / "docs" / "rdr" / "rdr-001-x.md").write_text("# x\n", encoding="utf-8")
    monkeypatch.setenv("NX_RDR_HOOK_LOG", str(tmp_path / "rdr_hook.log"))
    monkeypatch.setattr(rdr_hook_mod, "_repo_root", lambda: root)
    monkeypatch.setattr(rdr_hook_mod, "_rdr_files", lambda d: [root / "docs" / "rdr" / "rdr-001-x.md"])
    monkeypatch.setattr(rdr_hook_mod, "_load_all_t2_statuses", lambda name: {})
    monkeypatch.setattr(rdr_hook_mod, "_load_gated_commits", lambda name: {})
    monkeypatch.setattr(rdr_hook_mod, "_unchecked_fix_edits", lambda *a, **k: [])

    def failing_resolve(repo_root):
        rdr_hook_mod._log_resolution_error("catalog", ModuleNotFoundError("No module named 'nexus'"))
        return None

    monkeypatch.setattr(rdr_hook_mod, "_resolve_rdr_collection", failing_resolve)
    rdr_hook_mod._RESOLUTION_FAILURES.clear()
    result = rdr_hook_mod.run(None)
    out = result.stdout or ""
    assert "but NOT indexed." in out
    assert "(resolution failed: catalog: ModuleNotFoundError: No module named 'nexus'" in out


def test_status_loader_keeps_rdr_prefixed_titles_and_counts_each_rdr_once(rdr_hook_mod, monkeypatch) -> None:
    """Intrastate [26115] #4 (nexus-nc08w.1): ``if "-" in title: continue``
    dropped every ``RDR-NNN``-titled status record, undercounting and
    mis-flagging an accepted RDR as draft for the rdr-fix line. Keeping
    them naively double-counts an RDR recorded under both shapes, so the
    loader keys on the bare number and counts each RDR once."""
    mod = rdr_hook_mod
    rows = [
        {"title": "RDR-105", "content": "status: accepted\n"},
        {"title": "097", "content": "status: draft\n"},
        {"title": "97", "content": "status: draft\n"},
        {"title": "RDR-105-gate-latest", "content": "commit: abc1234\n"},
        {"title": "204-research-1", "content": "status: draft\n"},
    ]
    monkeypatch.setattr(mod, "_fetch_rdr_rows", lambda repo: rows)
    statuses = mod._load_all_t2_statuses("nexus")
    assert statuses == {"105": "accepted", "97": "draft"}
    assert mod._rdr_status_counts("nexus", statuses) == {"accepted": 1, "draft": 1}


@pytest.mark.parametrize("order", ["bare-first", "prefixed-first"])
def test_status_loader_leaves_out_an_rdr_whose_title_shapes_disagree(rdr_hook_mod, monkeypatch, order) -> None:
    """Two shapes with two statuses are the census's `ambiguous` case; the
    loader picks neither, in either row order (critique of nexus-nc08w.1:
    a bare-wins rule was a silent choice between ledgers, nexus-e19sa)."""
    mod = rdr_hook_mod
    rows = [
        {"title": "42", "content": "status: accepted\n"},
        {"title": "RDR-42", "content": "status: draft\n"},
        {"title": "7", "content": "status: closed\n"},
    ]
    if order == "prefixed-first":
        rows[0], rows[1] = rows[1], rows[0]
    monkeypatch.setattr(mod, "_fetch_rdr_rows", lambda repo: rows)
    assert mod._load_all_t2_statuses("nexus") == {"7": "closed"}


@pytest.mark.t2_tenant
def test_closed_rdr_with_no_t2_status_row_is_not_told_to_run_rdr_fix(rdr_hook_mod, tmp_path, monkeypatch) -> None:
    """nexus-u1jxt.7: an RDR absent from the T2 status map (no row, or two
    disagreeing shapes the loader drops) defaulted to draft and was told to
    run rdr-fix even when its own frontmatter says closed. The file is the
    fallback. Reproduced pre-fix: the line printed."""
    mod = rdr_hook_mod
    root = tmp_path
    (root / "docs" / "rdr").mkdir(parents=True)
    f = root / "docs" / "rdr" / "rdr-204-example.md"
    f.write_text("---\nstatus: closed\n---\n# x\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "gated"], check=True)
    gated = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%h"], capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()
    f.write_text("---\nstatus: closed\n---\n# x edited after the gate\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-am", "edit"], check=True)

    monkeypatch.setattr(mod, "_repo_root", lambda: root)
    monkeypatch.setattr(mod, "_load_all_t2_statuses", lambda repo: {})
    monkeypatch.setattr(mod, "_load_gated_commits", lambda repo: {"204": gated})
    monkeypatch.setattr(mod, "_resolve_rdr_collection", lambda r: None)
    monkeypatch.setattr(mod, "_collection_exists", lambda t: False)
    assert "rdr-fix" not in (mod.run(None).stdout or "")


def test_companion_notes_are_not_rdrs(rdr_hook_mod, tmp_path) -> None:
    """nexus-u1jxt.7 sibling: a companion note (``kind: companion`` or the
    older ``id: companion-note``) shares the RDR's number and carries no
    status; it was counted as an RDR and walked against the gate record."""
    mod = rdr_hook_mod
    rdr_dir = tmp_path / "docs" / "rdr"
    rdr_dir.mkdir(parents=True)
    (rdr_dir / "rdr-204-example.md").write_text("---\nid: RDR-204\nstatus: draft\n---\n", encoding="utf-8")
    (rdr_dir / "rdr-204-consolidation-plan.md").write_text("---\nkind: companion\n---\n", encoding="utf-8")
    (rdr_dir / "rdr-079-calibration.md").write_text("---\nid: companion-note\n---\n", encoding="utf-8")
    names = sorted(p.name for p in mod._rdr_files(rdr_dir))
    assert names == ["rdr-204-example.md"], names


def test_repo_name_reads_the_git_common_dir_in_a_linked_worktree(rdr_hook_mod, tmp_path) -> None:
    """nexus-u1jxt.7 sibling: ``root.name`` was the worktree directory's
    basename in a linked worktree, so the hook read a T2 project nobody
    writes to."""
    mod = rdr_hook_mod
    repo = tmp_path / "myrepo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "a").write_text("a", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "one"], check=True)
    wt = tmp_path / "agent-a1b2c3"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(wt), "-b", "wt"], check=True)
    assert mod._repo_name(wt) == "myrepo"
    assert mod._repo_name(repo) == "myrepo"


# ── nexus-cnzei.2 (S2): no structlog leak on the hook's stdout ──
#
# A genuine SUBPROCESS run, not an in-process module import. This matters:
# tests/conftest.py's own ``pytest_configure`` calls
# ``structlog.configure(wrapper_class=...)`` at session start, which changes
# the log-LEVEL filter but never the ``logger_factory`` -- so an in-process
# ``rdr_hook_mod.run(None)`` call still runs under whatever logger_factory
# some EARLIER test in the same pytest worker happened to leave behind
# (often already bridged to stdlib logging by an unrelated
# ``configure_logging()`` call), which can mask exactly the leak this test
# exists to catch. A real subprocess starts with structlog's untouched,
# unconfigured default (``PrintLoggerFactory`` -> STDOUT) and shows what an
# actual invocation would print for real.

_PY_DRIVER = """
import sys
from nexus._hook_runtime._io import never_fail
from nexus.hooks import rdr_verb as _hook

result = never_fail(lambda: _hook.run(None), "rdr")
if result.stdout is not None:
    sys.stdout.write(result.stdout + "\\n")
sys.exit(0)
"""


def _run_hook(cwd: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", _PY_DRIVER],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True, encoding=PYTHON_CHILD_ENCODING,
        timeout=30,
    )


@pytest.mark.t2_tenant
def test_subprocess_run_leaks_no_structlog_debug_lines_to_stdout(tmp_path) -> None:
    """Before this fix: a bare interpreter (no ``configure_logging`` call
    ahead of the ``nexus.catalog``/``nexus.db`` imports triggered by
    ``_resolve_rdr_collection``) let structlog's DEFAULT logger_factory
    print bracketed ``[debug ]``/``[warning ]`` lines -- and even a
    Rich-rendered traceback -- straight to STDOUT, the exact channel a
    SessionStart hook's output reaches the model's context on. Confirmed
    by hand against a pre-fix copy of this script: real output included
    lines like ``2026-09-13 09:01:23 [debug    ] catalog_reader_service_mode``.
    After the fix, that structlog output is bridged to stderr (and
    ``<config>/logs/hook.log``) via ``configure_logging(mode="hook")``, and
    stdout carries only this hook's own ``RDR: ...`` lines.
    """
    root = tmp_path / "repo"
    rdr_dir = root / "docs" / "rdr"
    rdr_dir.mkdir(parents=True)
    (rdr_dir / "rdr-204-example.md").write_text("---\nstatus: draft\n---\n# x\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-q", "-m", "init"],
        check=True,
    )

    home = tmp_path / "home"
    config_dir = home / ".config" / "nexus"
    config_dir.mkdir(parents=True)

    env = dict(os.environ)
    env["HOME"] = str(home)
    env["NEXUS_CONFIG_DIR"] = str(config_dir)
    env.pop("NX_SESSION_ID", None)
    # No live engine at this scratch config dir: `_resolve_rdr_collection`
    # is EXPECTED to fail resolution here (asserted below as "NOT indexed")
    # -- that failure path is exactly the one that used to print a
    # traceback and debug lines straight to stdout.

    proc = _run_hook(cwd=str(root), env=env)
    assert proc.returncode == 0, proc.stderr

    for leaked_marker in ("[debug", "[warning", "[info", "catalog_reader_service_mode"):
        assert leaked_marker not in proc.stdout, (
            f"structlog debug output leaked to stdout: {leaked_marker!r} found\n"
            f"stdout:\n{proc.stdout}"
        )
    # Every non-empty stdout line is this hook's own output, never a bare
    # structlog/traceback line sitting alongside it.
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert lines, "expected at least the RDR: verdict line"
    assert lines[0].startswith("RDR:")
    for ln in lines[1:]:
        assert ln.strip().startswith(
            ("(resolution failed:", "Run:", "RDR-", rdr_hook_module._T2_LATE_NOTE)
        ), (
            f"unexpected stdout line, possible leak: {ln!r}"
        )


# ── nexus-wozn6: the hook finishes inside its own SessionStart budget ───────
#
# Measured 2026-10-05 against the cloud tenant (98 collections, 1527 rows in
# nexus_rdr): ``collection_exists`` took 3.3 s because the HTTP client answers
# it by listing every collection's live stats, and the T2 ``get_all`` took
# 1.7 to 8.9 s. Together they exceeded hooks.json's 10 s cap on 295 of 447
# SessionStart firings since 2026-09-30, and a cancelled hook prints nothing.


class _ListingT3:
    """Mirrors HttpVectorClient: ``collection_exists`` is a tenant-wide
    listing, ``collection_info`` reads one collection and raises KeyError
    for an absent one."""

    def __init__(self) -> None:
        self.listings = 0

    def list_collections(self):
        self.listings += 1
        return [{"name": "rdr__1-1__voyage-context-3__v1", "count": 3}]

    def collection_exists(self, name):
        return any(c["name"] == name for c in self.list_collections())

    def collection_info(self, name):
        if name != "rdr__1-1__voyage-context-3__v1":
            raise KeyError(name)
        return {"count": 3, "metadata": {}}


def test_collection_exists_reads_one_collection_not_the_tenant_listing(
    rdr_hook_mod, monkeypatch,
) -> None:
    """The tenant-wide listing costs 3.3 s on a 98-collection tenant against
    0.31 s for the one-collection count, inside a 10 s hook."""
    t3 = _ListingT3()
    monkeypatch.setattr("nexus.db.make_t3", lambda: t3)
    assert rdr_hook_mod._collection_exists("rdr__1-1__voyage-context-3__v1") is True
    assert rdr_hook_mod._collection_exists("rdr__other__voyage-context-3__v1") is False
    assert t3.listings == 0, "the probe listed every collection to answer for one"


def _rdr_tree(tmp_path):
    root = tmp_path / "repo"
    (root / "docs" / "rdr").mkdir(parents=True)
    (root / "docs" / "rdr" / "rdr-001-x.md").write_text("---\nstatus: draft\n---\n# x\n", encoding="utf-8")
    return root


def test_run_returns_inside_its_budget_when_every_network_leg_hangs(
    rdr_hook_mod, tmp_path, monkeypatch,
) -> None:
    """Catalog, T3 and T2 all hang: run() still returns at the budget with
    the summary line, instead of the harness killing it with nothing said."""
    mod = rdr_hook_mod
    root = _rdr_tree(tmp_path)
    release = threading.Event()

    def hang(*_a, **_k):
        release.wait(timeout=10)
        raise ConnectionError("released at teardown")

    class _HangingT3:
        def collection_info(self, name):
            return hang()

    monkeypatch.setenv("NX_RDR_HOOK_LOG", str(tmp_path / "rdr_hook.log"))
    monkeypatch.setattr(mod, "_repo_root", lambda: root)
    monkeypatch.setattr(mod, "_repo_name", lambda r: "repo")
    monkeypatch.setattr(mod, "_HOOK_BUDGET_S", 1.0)
    monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", hang)
    monkeypatch.setattr(
        "nexus.indexer._conformant_name_for_repo",
        lambda r, t: "rdr__repo-1__voyage-context-3__v1",
    )
    monkeypatch.setattr("nexus.db.make_t3", lambda: _HangingT3())
    monkeypatch.setattr("nexus.db.t2_reads.rdr_rows", hang)

    def listing(argv, *, timeout, **_k):
        time.sleep(timeout)
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr("nexus.bounded_subprocess.run_bounded", listing)
    started = time.monotonic()
    try:
        out = mod.run(None).stdout or ""
        elapsed = time.monotonic() - started
    finally:
        release.set()
    assert elapsed < 1.8, f"run() took {elapsed:.2f}s against a 1.0s budget"
    assert out.startswith("RDR: 1 documents (1 RDRs)"), out
    assert rdr_hook_module._T2_LATE_NOTE in out, out


def test_t2_rows_that_arrive_in_time_still_give_the_breakdown(
    rdr_hook_mod, tmp_path, monkeypatch,
) -> None:
    """The bound must not cost the ordinary path its status breakdown."""
    mod = rdr_hook_mod
    root = _rdr_tree(tmp_path)
    monkeypatch.setattr(mod, "_repo_root", lambda: root)
    monkeypatch.setattr(mod, "_repo_name", lambda r: "repo")
    monkeypatch.setattr(mod, "_resolve_rdr_collection", lambda r: "rdr__1-1__voyage-context-3__v1")
    monkeypatch.setattr("nexus.db.make_t3", lambda: _ListingT3())
    monkeypatch.setattr(
        "nexus.db.t2_reads.rdr_rows",
        lambda project: [{"title": "001", "content": "status: draft\n"}],
    )
    # A healthy tree is silent at session start (SessionStart progressive disclosure): the count line is built and not
    # printed, so the summary is read directly.
    assert (mod.run(None).stdout or "") == ""
    monkeypatch.setattr(mod, "configure_hook_logging", lambda: None)
    lines = mod._summary().lines
    assert lines[0].startswith("RDR: 1 documents (1 RDRs: 1 draft), indexed in rdr__1-1__"), lines
    assert rdr_hook_module._T2_LATE_NOTE not in "\n".join(lines)


# ── nexus-wozn6 fix round: a budget cut is said, never silent ───────────────


def _gated_draft(tmp_path):
    root = _rdr_tree(tmp_path)
    return root, [root / "docs" / "rdr" / "rdr-001-x.md"], {"1": "draft"}, {"1": "abc1234"}


def test_fix_check_says_so_when_the_budget_ran_out_before_it_started(
    rdr_hook_mod, tmp_path, monkeypatch,
) -> None:
    """A budget spent before the rdr-fix check used to end its walk with no
    mark, so the output read as a tree with no unchecked edits (the
    nexus-e19sa failure). It now adds a note line, and runs no git probe."""
    mod = rdr_hook_mod
    root, files, statuses, gated = _gated_draft(tmp_path)
    probes: list[object] = []
    monkeypatch.setattr(
        "nexus.bounded_subprocess.run_bounded", lambda *a, **k: probes.append(a),
    )
    monkeypatch.setattr(mod, "_run_deadline", time.monotonic() - 1.0)
    out = mod._unchecked_fix_edits(root, files, statuses, gated)
    assert out == [mod._FIX_CHECK_CUT_SHORT_NOTE]
    assert probes == [], "no git probe may start with the budget spent"


def test_fix_check_says_so_when_a_git_probe_times_out(
    rdr_hook_mod, tmp_path, monkeypatch,
) -> None:
    mod = rdr_hook_mod
    root, files, statuses, gated = _gated_draft(tmp_path)

    def slow(argv, *, timeout, **_k):
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr("nexus.bounded_subprocess.run_bounded", slow)
    out = mod._unchecked_fix_edits(root, files, statuses, gated)
    assert out == [mod._FIX_CHECK_CUT_SHORT_NOTE]


def test_fix_check_adds_no_note_when_every_file_was_checked(
    rdr_hook_mod, tmp_path, monkeypatch,
) -> None:
    mod = rdr_hook_mod
    root, files, statuses, gated = _gated_draft(tmp_path)

    class _Tip:
        stdout = "abc1234\n"

    monkeypatch.setattr("nexus.bounded_subprocess.run_bounded", lambda *a, **k: _Tip())
    assert mod._unchecked_fix_edits(root, files, statuses, gated) == []


def test_skipped_listing_fallback_reads_as_unknown_not_absent(
    rdr_hook_mod, monkeypatch,
) -> None:
    """The T3 probe failed and under _LISTING_MIN_S of budget is left, so the
    listing is skipped. The hook does not know whether the tree is indexed,
    and must not answer False (which prints "NOT indexed. Run: nx index
    repo")."""
    mod = rdr_hook_mod

    def broken_t3():
        raise ConnectionError("engine unreachable")

    listings: list[tuple] = []

    def no_listing(*a, **_k):
        # Recorded, not raised: _collection_exists swallows exceptions from
        # the listing, so a raise here could not tell started from skipped.
        listings.append(a)
        raise ConnectionError("listing must not run")

    monkeypatch.setattr("nexus.db.make_t3", broken_t3)
    monkeypatch.setattr("nexus.bounded_subprocess.run_bounded", no_listing)
    monkeypatch.setattr(mod, "_run_deadline", time.monotonic() + mod._LISTING_MIN_S / 2)
    assert mod._collection_exists("rdr__1-1__voyage-context-3__v1") is None
    assert listings == [], "the listing must be skipped, not started"


def test_run_does_not_say_not_indexed_when_the_index_state_is_unknown(
    rdr_hook_mod, tmp_path, monkeypatch,
) -> None:
    mod = rdr_hook_mod
    root = _rdr_tree(tmp_path)

    def broken_t3():
        raise ConnectionError("engine unreachable")

    monkeypatch.setenv("NX_RDR_HOOK_LOG", str(tmp_path / "rdr_hook.log"))
    monkeypatch.setattr(mod, "_repo_root", lambda: root)
    monkeypatch.setattr(mod, "_repo_name", lambda r: "repo")
    monkeypatch.setattr(mod, "_HOOK_BUDGET_S", 0.5)  # under _LISTING_MIN_S: the listing is skipped
    monkeypatch.setattr(mod, "_resolve_rdr_collection", lambda r: "rdr__1-1__voyage-context-3__v1")
    monkeypatch.setattr("nexus.db.make_t3", broken_t3)
    monkeypatch.setattr("nexus.db.t2_reads.rdr_rows", lambda project: [])
    out = mod.run(None).stdout or ""
    assert "unknown" in out, out
    assert "NOT indexed" not in out, out
    assert "Run: nx index repo" not in out, out
    assert out.startswith(f"RDR: 1 documents (1 RDRs) in {_RDR_REL}"), out


def test_a_t2_fetch_that_cannot_start_still_prints_the_summary(
    rdr_hook_mod, tmp_path, monkeypatch,
) -> None:
    """Starting the T2 worker sits outside _fetch_rdr_rows' guard in run();
    an import error there must cost the breakdown, not the whole summary."""
    mod = rdr_hook_mod
    root = _rdr_tree(tmp_path)

    def cannot_start(_repo_name):
        raise ImportError("t2_reads unavailable")

    monkeypatch.setenv("NX_RDR_HOOK_LOG", str(tmp_path / "rdr_hook.log"))
    monkeypatch.setattr(mod, "_repo_root", lambda: root)
    monkeypatch.setattr(mod, "_repo_name", lambda r: "repo")
    monkeypatch.setattr(mod, "_resolve_rdr_collection", lambda r: None)
    monkeypatch.setattr(mod, "_start_t2_fetch", cannot_start)
    out = mod.run(None).stdout or ""
    assert out.startswith(f"RDR: 1 documents (1 RDRs) in {_RDR_REL}"), out


def test_a_listing_that_answers_absent_still_says_not_indexed(
    rdr_hook_mod, tmp_path, monkeypatch,
) -> None:
    """The unknown path must not swallow a real answer: the listing ran and
    the collection is not in it."""
    mod = rdr_hook_mod
    root = _rdr_tree(tmp_path)

    class _Listing:
        returncode = 0
        stdout = "some__other__collection\n"

    monkeypatch.setenv("NX_RDR_HOOK_LOG", str(tmp_path / "rdr_hook.log"))
    monkeypatch.setattr(mod, "_repo_root", lambda: root)
    monkeypatch.setattr(mod, "_repo_name", lambda r: "repo")
    monkeypatch.setattr(mod, "_resolve_rdr_collection", lambda r: "rdr__1-1__voyage-context-3__v1")
    monkeypatch.setattr("nexus.db.make_t3", lambda: (_ for _ in ()).throw(ConnectionError("down")))
    monkeypatch.setattr("nexus.db.t2_reads.rdr_rows", lambda project: [])
    monkeypatch.setattr("nexus.bounded_subprocess.run_bounded", lambda *a, **k: _Listing())
    out = mod.run(None).stdout or ""
    assert "but NOT indexed." in out, out
    assert "unknown" not in out, out


# ── nexus-wozn6 fix round: budget allocation and visibility ─────────────────


def test_the_t2_fetch_starts_before_the_catalog_and_t3_legs(
    rdr_hook_mod, tmp_path, monkeypatch,
) -> None:
    """The T2 fetch is the slowest leg. Started after the catalog and T3
    legs it got what they left over (about 6 of 7 s); started first it runs
    beside them and has the whole budget."""
    mod = rdr_hook_mod
    root = _rdr_tree(tmp_path)
    t2_started = threading.Event()
    seen: dict[str, bool] = {}

    def rows(project):
        t2_started.set()
        return [{"title": "001", "content": "status: draft\n"}]

    def resolve(_root):
        seen["t2_running_before_catalog"] = t2_started.wait(timeout=2.0)
        return "rdr__1-1__voyage-context-3__v1"

    monkeypatch.setattr(mod, "_repo_root", lambda: root)
    monkeypatch.setattr(mod, "_repo_name", lambda r: "repo")
    monkeypatch.setattr(mod, "_resolve_rdr_collection", resolve)
    monkeypatch.setattr("nexus.db.make_t3", lambda: _ListingT3())
    monkeypatch.setattr("nexus.db.t2_reads.rdr_rows", rows)
    monkeypatch.setattr(mod, "configure_hook_logging", lambda: None)
    out = "\n".join(mod._summary().lines)  # a healthy start prints nothing; the count line is read from the summary
    assert seen["t2_running_before_catalog"] is True
    assert "1 draft" in out, out


def test_a_late_t2_fetch_is_logged_with_its_elapsed_time(
    rdr_hook_mod, tmp_path, monkeypatch,
) -> None:
    """So the rate of degraded sessions is countable from hook.log. The event
    goes through ``_emit``, which never writes to stdout, the hook's JSON
    channel."""
    mod = rdr_hook_mod
    root = _rdr_tree(tmp_path)
    release = threading.Event()
    events: list[tuple[str, str, dict]] = []

    def hang(project):
        release.wait(timeout=5)
        return []

    monkeypatch.setattr(mod, "_emit", lambda level, event, **f: events.append((level, event, f)))
    monkeypatch.setattr(mod, "_repo_root", lambda: root)
    monkeypatch.setattr(mod, "_repo_name", lambda r: "repo")
    monkeypatch.setattr(mod, "_HOOK_BUDGET_S", 0.4)
    monkeypatch.setattr(mod, "_resolve_rdr_collection", lambda r: "rdr__1-1__voyage-context-3__v1")
    monkeypatch.setattr("nexus.db.make_t3", lambda: _ListingT3())
    monkeypatch.setattr("nexus.db.t2_reads.rdr_rows", hang)
    try:
        out = mod.run(None).stdout or ""
    finally:
        release.set()
    late = [e for e in events if e[1] == "rdr_hook_t2_late"]
    assert len(late) == 1, events
    level, _event, fields = late[0]
    assert level == "warning"
    assert fields["project"] == "repo_rdr"
    assert 0.3 <= fields["elapsed_s"] < 1.5, fields
    assert fields["budget_s"] == 0.4
    assert "rdr_hook_t2_late" not in out, "the event is a log line, not hook output"


def test_the_two_git_probes_run_under_the_budget(
    rdr_hook_mod, monkeypatch, tmp_path,
) -> None:
    """_repo_root and _repo_name used to keep a fixed 5 s each, outside the
    budget: a hung git on a stalled filesystem could take 10 s before any
    network leg began."""
    mod = rdr_hook_mod
    timeouts: list[float] = []

    class _Done:
        returncode = 0
        stdout = str(tmp_path) + "\n"

    def probe(argv, *, timeout, **_k):
        timeouts.append(timeout)
        return _Done()

    monkeypatch.setattr("nexus.bounded_subprocess.run_bounded", probe)
    mod._repo_root()
    mod._repo_name(tmp_path)
    assert timeouts == [5, 5], "outside a run the per-call cap applies"
    timeouts.clear()
    monkeypatch.setattr(mod, "_run_deadline", time.monotonic() + 1.5)
    mod._repo_root()
    mod._repo_name(tmp_path)
    assert len(timeouts) == 2 and all(0.0 < t <= 1.5 for t in timeouts), timeouts


def test_the_t2_cap_is_the_hook_budget() -> None:
    """Derived, not a second number: raising the budget alone must raise the
    T2 cap with it."""
    assert rdr_hook_module._T2_DEADLINE_S == rdr_hook_module._HOOK_BUDGET_S


# ── nexus-3jjkg: a gate keyed to the RDR file's blob survives a rebase ──────


def _git_t(root, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout.strip()


def test_gated_blobs_key_on_the_bare_number_and_skip_commit_only_records(rdr_hook_mod, monkeypatch) -> None:
    mod = rdr_hook_mod
    rows = [
        {"title": "RDR-105-gate-latest", "content": "commit: abc1234\nblob: 0123456789ab\n"},
        {"title": "097-gate-latest", "content": "outcome: PASSED\ncommit: \"def5678\"\n"},
        {"title": "204", "content": "status: draft\n"},
    ]
    monkeypatch.setattr(mod, "_fetch_rdr_rows", lambda repo: rows)
    assert mod._load_gated_blobs("nexus") == {"105": "0123456789ab"}
    assert mod._load_gated_commits("nexus") == {"105": "abc1234", "97": "def5678"}


def test_a_rebase_that_keeps_the_text_is_silent_and_an_edit_is_not(rdr_hook_mod, tmp_path) -> None:
    mod = rdr_hook_mod
    root = tmp_path
    (root / "docs" / "rdr").mkdir(parents=True)
    f = root / "docs" / "rdr" / "rdr-204-example.md"
    f.write_text("---\nstatus: draft\n---\n# x\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    _git_t(root, "add", ".")
    _git_t(root, "commit", "-q", "-m", "gated")
    c1 = _git_t(root, "log", "-1", "--format=%h")
    blob = _git_t(root, "rev-parse", "--short=12", "HEAD:docs/rdr/rdr-204-example.md")

    _git_t(root, "commit", "-q", "--amend", "-m", "rebased")  # same tree, new commit
    assert _git_t(root, "log", "-1", "--format=%h") != c1
    # Commit key alone: the rewritten tip reads as an edit (the bug).
    assert mod._unchecked_fix_edits(root, [f], {"204": "draft"}, {"204": c1}), "control: commit key must misfire"
    # Blob key: silent.
    assert mod._unchecked_fix_edits(root, [f], {"204": "draft"}, {"204": c1}, {"204": blob}) == []

    f.write_text("---\nstatus: draft\n---\n# x fixed\n", encoding="utf-8")
    _git_t(root, "commit", "-q", "-am", "fix")
    out = mod._unchecked_fix_edits(root, [f], {"204": "draft"}, {"204": c1}, {"204": blob})
    assert len(out) == 1 and "RDR-204: edits since the gated blob " + blob in out[0], out
    assert "/conexus:rdr-fix 204" in out[0]


def test_the_hook_never_raises_when_relpath_cannot_be_computed(rdr_hook_mod, tmp_path, monkeypatch) -> None:
    """Review item 5: os.path.relpath raises ValueError across drives on
    Windows; the hook skips the file and carries on."""
    from tests._module_seam import setattr_in

    mod = rdr_hook_mod
    root = _rdr_tree(tmp_path)
    files = [root / "docs" / "rdr" / "rdr-001-x.md"]

    def cross_drive(*_a, **_k):
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    setattr_in(monkeypatch, mod, "os.path.relpath", cross_drive)
    assert mod._unchecked_fix_edits(root, files, {"1": "draft"}, {}, {"1": "0123456789ab"}) == []
