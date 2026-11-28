# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``nx command-context pdf-process`` preamble: the PDF list and the knowledge subjects.

The PDF scan tests run on real tmp_path trees (a real ``git init`` for the git branch).  The
subject tests use a plain T3 stand-in and a plain catalog-reader stand-in, because a real read
needs an engine tenant and a preamble unit test must not mint one; the 500 case runs the real
``HttpVectorClient.list_collections`` with its HTTP call failing, so the strict flag is exercised
and not assumed.
"""
from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

import nexus.catalog.factory as catalog_factory
import nexus.commands.pdf_process_preamble as pp
import nexus.db as nexus_db
from nexus.bounded_subprocess import run_bounded as real_run_bounded
from nexus.cli import main
from nexus.corpus import PLACEHOLDER_SUBJECTS
from nexus.db.http_vector_client import HttpVectorClient, VectorServiceError

HEADER = "### PDF Files in Current Directory"


@pytest.fixture(autouse=True)
def _cli_reads_no_subjects_by_default(request, monkeypatch) -> None:
    """The CliRunner tests would reach the catalog and the vector listing, which a test without a tenant
    must not touch (the storage-touch guard).  Tests that pin the listing patch the same seam and override this."""
    if request.node.name.startswith("test_pdf_process"):
        monkeypatch.setattr(pp, "_knowledge_subjects", lambda: [])


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _touch(root: Path, rel: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def _layout_deep_before_shallow(root: Path) -> None:
    """25 PDFs under a/deep/er/ and one at b/y.pdf: a depth-first walk fills the cap from a/ and never
    reaches b/y.pdf; a breadth-first, shallowest-first listing puts b/y.pdf first."""
    for i in range(25):
        _touch(root, f"a/deep/er/f{i:02d}.pdf")
    _touch(root, "b/y.pdf")


# -- PDF list: no git ---------------------------------------------------------------------------------------


def test_pdf_files_skip_worktree_copies_and_dependency_trees(tmp_path: Path) -> None:
    """The cap must not be spent on `.claude/worktrees/agent-*` copies of the checkout, `.venv` or `node_modules`."""
    for i in range(25):
        _touch(tmp_path, f".claude/worktrees/agent-{i}/docs/dup.pdf")
    for skipped in (".venv/lib", "node_modules/pkg", "venv/lib", ".git/objects"):
        _touch(tmp_path, f"{skipped}/x.pdf")
    _touch(tmp_path, "papers/real.pdf")

    assert pp.pdf_files_block(tmp_path) == [HEADER, "papers/real.pdf"]


def test_pdf_files_walk_lists_the_shallowest_first_under_the_cap(tmp_path: Path) -> None:
    _layout_deep_before_shallow(tmp_path)

    lines = pp.pdf_files_block(tmp_path)[1:]
    assert len(lines) == 20
    assert lines[0] == "b/y.pdf"


def test_pdf_files_walk_matches_the_suffix_in_any_case(tmp_path: Path) -> None:
    _touch(tmp_path, "node_modules/x.pdf")
    _touch(tmp_path, "sub/b.pdf")
    _touch(tmp_path, "A.PDF")

    assert pp.pdf_files_block(tmp_path) == [HEADER, "A.PDF", "sub/b.pdf"]


def test_pdf_walk_stops_at_its_deadline(tmp_path: Path, monkeypatch) -> None:
    """A tree the walk cannot finish costs the deadline, not the tree: with no time left it returns what it has."""
    _touch(tmp_path, "z/late.pdf")
    assert pp._walked_pdfs(tmp_path) == ["z/late.pdf"]  # control: the default budget finds it

    monkeypatch.setattr(pp, "_PDF_WALK_DEADLINE_S", 0.0)
    assert pp._walked_pdfs(tmp_path) == []


def test_pdf_walk_stops_at_its_entry_cap(tmp_path: Path, monkeypatch) -> None:
    for i in range(10):
        _touch(tmp_path, f"a{i}.txt")
    _touch(tmp_path, "z.pdf")
    assert pp._walked_pdfs(tmp_path) == ["z.pdf"]  # control

    monkeypatch.setattr(pp, "_PDF_WALK_ENTRY_CAP", 5)
    assert pp._walked_pdfs(tmp_path) == []


# -- PDF list: git ------------------------------------------------------------------------------------------


def test_pdf_files_git_skip_ignored_directories(tmp_path: Path) -> None:
    """Inside a git work tree a directory `.gitignore` names is skipped; an untracked, non-ignored PDF is listed."""
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("build/\n")
    _touch(tmp_path, "build/generated.pdf")
    _touch(tmp_path, "new.pdf")
    _touch(tmp_path, "UPPER.PDF")  # the suffix match is case-insensitive in git mode too

    assert pp.pdf_files_block(tmp_path) == [HEADER, "UPPER.PDF", "new.pdf"]


def test_pdf_files_git_sorts_shallowest_first(tmp_path: Path) -> None:
    """The git branch applies the same depth-first-then-name key before the cap."""
    _git(tmp_path, "init", "-q")
    _layout_deep_before_shallow(tmp_path)

    lines = pp.pdf_files_block(tmp_path)[1:]
    assert len(lines) == 20
    assert lines[0] == "b/y.pdf"


def test_pdf_files_git_skips_venv_and_worktree_copies_tracked_or_not(tmp_path: Path) -> None:
    """Git lists an untracked `.venv` PDF (it is not ignored here) and a tracked worktree copy; both are filtered."""
    _git(tmp_path, "init", "-q")
    _touch(tmp_path, ".venv/lib/untracked.pdf")
    _touch(tmp_path, ".claude/worktrees/agent-1/tracked.pdf")
    _git(tmp_path, "add", "-f", ".claude/worktrees/agent-1/tracked.pdf")
    _touch(tmp_path, "real.pdf")

    assert pp.pdf_files_block(tmp_path) == [HEADER, "real.pdf"]


def test_pdf_files_git_skips_a_tracked_file_deleted_from_the_work_tree(tmp_path: Path) -> None:
    """Git still lists it; sorting first and stat-ing lazily must skip it and still fill from the next entries."""
    _git(tmp_path, "init", "-q")
    _touch(tmp_path, "gone.pdf")
    _git(tmp_path, "add", "gone.pdf")
    (tmp_path / "gone.pdf").unlink()
    for i in range(25):
        _touch(tmp_path, f"d/f{i:02d}.pdf")

    lines = pp.pdf_files_block(tmp_path)[1:]
    assert len(lines) == 20
    assert "gone.pdf" not in lines
    assert lines[0] == "d/f00.pdf"


def _a_git_ls_files_that_never_returns(argv, *, timeout, **kwargs):
    """The real bounded runner, handed a child that outlives the timeout instead of `git ls-files`."""
    return real_run_bounded([sys.executable, "-c", "import time; time.sleep(60)"], timeout=timeout, **kwargs)


def test_a_git_ls_files_timeout_falls_through_to_the_bounded_walk(tmp_path: Path, monkeypatch) -> None:
    """`git ls-files` outlasting its budget (a huge repo, a wedged index lock) must cost the budget, not the
    command: the real `run_bounded` times the child out and the block still lists the PDFs, from the walk."""
    _touch(tmp_path, "papers/a.pdf")
    monkeypatch.setattr(pp, "_GIT_LS_TIMEOUT", 0.3)
    monkeypatch.setattr(pp, "run_bounded", _a_git_ls_files_that_never_returns)

    started = time.monotonic()
    lines = pp.pdf_files_block(tmp_path)
    elapsed = time.monotonic() - started

    assert lines == [HEADER, "papers/a.pdf"]
    assert elapsed < 0.3 + pp._PDF_WALK_DEADLINE_S + 3, f"the preamble took {elapsed:.1f}s"


def test_a_git_ls_files_that_cannot_start_falls_through_to_the_walk(tmp_path: Path, monkeypatch) -> None:
    def _no_git(*_a, **_kw):
        raise FileNotFoundError("git")

    _touch(tmp_path, "a.pdf")
    monkeypatch.setattr(pp, "run_bounded", _no_git)

    assert pp.pdf_files_block(tmp_path) == [HEADER, "a.pdf"]


# -- Knowledge subjects -------------------------------------------------------------------------------------


class _FakeT3:
    """Stand-in for the vector client: answers ``list_collections`` and records how it was called."""

    def __init__(self, rows):
        self._rows = rows
        self.calls: list[tuple] = []

    def list_collections(self, lifecycle_state=None, *, strict=False, routing=False):
        self.calls.append((lifecycle_state, strict, routing))
        return list(self._rows)


class _FakeCatalogReader:
    def __init__(self, counts, *, fail: bool = False):
        self._counts, self._fail = counts, fail

    def collection_doc_counts(self):
        if self._fail:
            raise RuntimeError("catalog down")
        return dict(self._counts)


def _row(name: str, owner: str, *, content_type: str = "knowledge", state: str = "live") -> dict:
    return {"name": name, "content_type": content_type, "owner_id": owner, "lifecycle_state": state}


def _patch_sources(monkeypatch, t3, reader) -> None:
    monkeypatch.setattr(nexus_db, "make_t3", lambda: t3)
    monkeypatch.setattr(catalog_factory, "make_catalog_reader", lambda **_kw: reader)


FALLBACK_BLOCK = ["### Existing Indexed Collections", "", pp._SUBJECTS_FALLBACK]


def test_knowledge_subjects_are_owner_names_with_document_counts(monkeypatch) -> None:
    """The subject is the row's owner (a minted `c<id>` label is not); counts come from the catalog and add up
    across a subject's collections; code rows and non-live rows are not subjects; the listing is the strict,
    live, routing one."""
    t3 = _FakeT3([
        _row("c402", "distributed-systems"),
        _row("knowledge__distributed-systems__bge-768__v1", "distributed-systems"),
        _row("c427", "windows-testing"),
        _row("code__1-1__bge-768__v1", "1-1", content_type="code"),
        _row("c9", "retired", state="quarantine"),
    ])
    counts = {"c402": 12, "knowledge__distributed-systems__bge-768__v1": 3, "c427": 40, "code__1-1__bge-768__v1": 900}
    _patch_sources(monkeypatch, t3, _FakeCatalogReader(counts))

    assert pp._knowledge_subjects() == [("windows-testing", 40), ("distributed-systems", 15)]
    assert pp.knowledge_subjects_block() == [
        "### Existing Indexed Collections",
        "",
        "Knowledge subjects (reuse one when it fits):",
        "- windows-testing (40 documents)",
        "- distributed-systems (15 documents)",
    ]
    assert t3.calls and all(call == ("live", True, True) for call in t3.calls)


def test_knowledge_subjects_leave_out_the_placeholders_a_write_refuses(monkeypatch) -> None:
    """`nx index pdf --collection default` is refused, so the preamble must not offer `default` as a subject to reuse."""
    placeholders = sorted(PLACEHOLDER_SUBJECTS)
    assert placeholders, "the placeholder list the write path refuses must not be empty"
    rows = [_row(f"c{i}", name) for i, name in enumerate(placeholders)] + [_row("c900", "distributed-systems")]
    _patch_sources(monkeypatch, _FakeT3(rows), _FakeCatalogReader({}))

    assert pp._knowledge_subjects() == [("distributed-systems", 0)]


def test_the_placeholder_filter_agrees_with_the_write_refusal() -> None:
    """The preamble leaves out exactly the subjects `nx index pdf --collection` refuses."""
    from nexus.corpus import PlaceholderCollectionError, _refuse_placeholder_subject  # noqa: PLC0415 — private name, test-local

    for subject in sorted(PLACEHOLDER_SUBJECTS):
        assert pp._is_placeholder_subject(subject)
        with pytest.raises(PlaceholderCollectionError):
            _refuse_placeholder_subject(subject)
    assert not pp._is_placeholder_subject("distributed-systems")
    _refuse_placeholder_subject("distributed-systems")  # does not raise


def test_knowledge_subjects_block_is_bounded(monkeypatch) -> None:
    rows = [_row(f"c{i}", f"subject-{i:03d}") for i in range(pp._SUBJECTS_LISTED + 7)]
    _patch_sources(monkeypatch, _FakeT3(rows), _FakeCatalogReader({}))

    lines = pp.knowledge_subjects_block()
    assert len([ln for ln in lines if ln.startswith("- subject-")]) == pp._SUBJECTS_LISTED
    assert lines[-1] == "- ... and 7 more (`nx collection list`)"


def test_a_service_500_prints_the_fallback_not_no_subjects(monkeypatch) -> None:
    """The non-strict listing turns a 500 or 401 into [], which printed "no knowledge subjects yet" as fact.
    Real `HttpVectorClient.list_collections`, its HTTP call failing: the strict read must raise into the fallback."""
    client = HttpVectorClient(tenant="pdf-process-preamble-test")

    def _boom(*_a, **_kw):
        raise VectorServiceError("engine error", code=500)

    monkeypatch.setattr(client, "collection_stats", _boom)
    assert client.list_collections("live", routing=True) == []  # control: the non-strict read hides the 500
    _patch_sources(monkeypatch, client, _FakeCatalogReader({}))

    assert pp.knowledge_subjects_block() == FALLBACK_BLOCK


def test_an_unavailable_catalog_reader_prints_the_fallback_not_zero_documents(monkeypatch) -> None:
    _patch_sources(monkeypatch, _FakeT3([_row("c1", "papers")]), None)

    assert pp.knowledge_subjects_block() == FALLBACK_BLOCK


@pytest.mark.parametrize("which", ["t3", "catalog"])
def test_knowledge_subjects_block_falls_back_on_failure(monkeypatch, which) -> None:
    _patch_sources(monkeypatch, _FakeT3([_row("c1", "papers")]), _FakeCatalogReader({}, fail=(which == "catalog")))
    if which == "t3":
        monkeypatch.setattr(nexus_db, "make_t3", lambda: (_ for _ in ()).throw(RuntimeError("engine down")))

    assert pp.knowledge_subjects_block() == FALLBACK_BLOCK


def test_knowledge_subjects_block_prints_no_subjects_only_for_a_successful_empty_read(monkeypatch) -> None:
    _patch_sources(monkeypatch, _FakeT3([]), _FakeCatalogReader({}))

    lines = pp.knowledge_subjects_block()
    assert lines[2].startswith("(no knowledge subjects yet")


def test_knowledge_subjects_block_falls_back_on_timeout(monkeypatch) -> None:
    """A read that never returns costs the timeout, not the command."""
    release = threading.Event()
    monkeypatch.setattr(pp, "_SUBJECTS_TIMEOUT", 0.2)
    monkeypatch.setattr(pp, "_knowledge_subjects", lambda: release.wait(30) and [])
    try:
        assert pp.knowledge_subjects_block() == FALLBACK_BLOCK
    finally:
        release.set()


def test_the_preamble_budgets_add_up_to_about_ten_seconds() -> None:
    """git 3 s, then the walk 2 s when git failed, then the subject read 5 s."""
    assert pp._GIT_LS_TIMEOUT + pp._PDF_WALK_DEADLINE_S + pp._SUBJECTS_TIMEOUT <= 10


# -- The command --------------------------------------------------------------------------------------------


def _run(monkeypatch, tmp_path: Path, *args: str):
    monkeypatch.chdir(tmp_path)
    return CliRunner().invoke(main, ["command-context", "pdf-process", *args])


def test_pdf_process_exits_zero(tmp_path: Path, monkeypatch) -> None:
    assert _run(monkeypatch, tmp_path).exit_code == 0


def test_pdf_process_has_context_header(tmp_path: Path, monkeypatch) -> None:
    assert "## Context" in _run(monkeypatch, tmp_path).output


def test_pdf_process_has_pdf_files_heading(tmp_path: Path, monkeypatch) -> None:
    assert HEADER in _run(monkeypatch, tmp_path).output


def test_pdf_process_lists_pdf_files(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "paper.pdf").touch()
    assert "paper.pdf" in _run(monkeypatch, tmp_path).output


def test_pdf_process_no_pdfs_fallback(tmp_path: Path, monkeypatch) -> None:
    assert "No PDF files found" in _run(monkeypatch, tmp_path).output


def test_pdf_process_has_indexed_collections(tmp_path: Path, monkeypatch) -> None:
    assert "### Existing Indexed Collections" in _run(monkeypatch, tmp_path).output


def test_pdf_process_has_tip(tmp_path: Path, monkeypatch) -> None:
    assert "### Tip" in _run(monkeypatch, tmp_path).output


def test_pdf_process_double_dash_terminator(tmp_path: Path, monkeypatch) -> None:
    result = _run(monkeypatch, tmp_path, "--", "file.pdf")
    assert result.exit_code == 0, result.output


def test_pdf_process_output_lists_subjects_not_the_store_list_hint(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pp, "_knowledge_subjects", lambda: [("consensus-papers", 7)])
    result = _run(monkeypatch, tmp_path)

    assert result.exit_code == 0, result.output
    assert "- consensus-papers (7 documents)" in result.output
    assert "store_list" not in result.output


def test_pdf_process_exits_zero_when_the_subject_read_raises(tmp_path: Path, monkeypatch) -> None:
    def _boom():
        raise RuntimeError("engine down")

    monkeypatch.setattr(pp, "_knowledge_subjects", _boom)
    result = _run(monkeypatch, tmp_path)

    assert result.exit_code == 0, result.output
    assert pp._SUBJECTS_FALLBACK in result.output
