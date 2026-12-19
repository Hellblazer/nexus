# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
# owner: engine
# guards: nexus-1vogq; scripts/check_wire_contract_pairing.py,src/nexus/catalog/http_catalog_client.py,service/src/main/java/dev/nexus/service/http
# class: U
"""Both-halves wire-contract tripwire (nexus-1vogq).

THE BUG CLASS this guards. ``498c92953`` changed the engine's manifest-write
request validation AND the client's wire callers in the same commit, but a
hand-built raw ``_post("/import/chunk", ...)`` test envelope two functions
away carried no client-method signature for that change to reconcile against
-- structurally invisible to a signature-diff review. The engine tag deployed
before any client release carried the fix; every released client 400'd on
manifest writes for 34+ hours (T2
``nexus/rdr-191-manifest-400-caller-trace-2026-08-14`` [22490]).

THIS LINT is the production gate: it runs
:func:`scripts.check_wire_contract_pairing.check` against the LIVE repo state
and fails if a both-halves commit lands undeclared, or a declared entry goes
stale without being cleared. The remaining tests are the non-vacuity
scaffolding proving the detector actually detects, and kill-controls.

WHERE IT BLOCKS (RDR-258 Phase 2, nexus-2jomg.3). ``NX_WIRE_PAIRING_MODE=report``
turns the check's exit 1 (undeclared or stale) into a pytest warning and a
job-summary entry instead of a failure; develop CI sets it (``ci.yml``'s
``test-lint`` job, for everything but a pull request into main). Unset or any
other value blocks, so the release PR into main, a hand run and every other
caller keep the failing behaviour. Only exit 1 is demoted: exit 2 ("could not
read git") fails in every mode. The engine release blocks through
``scripts/check_engine_release_pairing.py``.
"""
from __future__ import annotations

import contextlib
import io
import os
import pathlib
import re
import subprocess
import sys
import warnings

import pytest
import yaml

import check_wire_contract_pairing as wctp

pytestmark = pytest.mark.lint

_REPO_ROOT = pathlib.Path(__file__).parent.parent
_LEDGER = wctp.DEFAULT_LEDGER_PATH
_CI_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "ci.yml"

#: ``report`` makes the live gate report an undeclared or stale finding instead of failing.
_MODE_ENV = "NX_WIRE_PAIRING_MODE"
#: The header ``_format_report`` writes for each finding; the push gate's wire-ledger spec uses the same pattern.
_FINDING_HEADER = re.compile(r"^(UNDECLARED|STALE) \(\d+\)", re.MULTILINE)


def _assert_pairing_clean(repo_root: pathlib.Path, ledger_path: pathlib.Path | None = None) -> None:
    """Run the pairing check; fail on any finding, except that ``NX_WIRE_PAIRING_MODE=report`` reports an exit-1 finding
    (a pytest warning, plus the job summary when ``GITHUB_STEP_SUMMARY`` names a file) and passes. Exit 2 always fails. A finding is an exit 1 whose report starts with the check's own
    header (``UNDECLARED (n)`` or ``STALE (n)``), the rule the push gate applies to the same script; an exception in the check
    propagates and fails the test."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = wctp.check(ledger_path=ledger_path, repo_root=repo_root)
    report = err.getvalue().strip()
    if code == 1 and os.environ.get(_MODE_ENV) == "report" and _FINDING_HEADER.search(report):
        warnings.warn(f"wire pairing, reported and not failed on develop:\n{report}", UserWarning, stacklevel=2)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with contextlib.suppress(OSError), open(summary, "a", encoding="utf-8") as fh:
                fh.write("### Wire pairing: reported, not failed\n\nDevelop reports an undeclared both-halves change or a stale "
                         "ledger entry. The release PR into main and the engine release block on it.\n\n"
                         f"```\n{report}\n```\n")
        return
    assert code == 0, (
        f"the wire-contract ledger and the repo state disagree (exit {code}):\n{report}\n"
        f"run `uv run python scripts/check_wire_contract_pairing.py` and update {_LEDGER if ledger_path is None else ledger_path}"
    )


#: The three known both-halves commits from the RDR-191 GATE-2 incident
#: (T2 [22490] Q3b census). Fixed, permanent identifiers.
_KNOWN_MEMBERS = {
    "498c92953ea3ad60a75389aea53a9f501d8b126a",
    "b361a8106953c0bb586ab3aac969f904d3dff9df",
    "8c75a61a3fd1d65f61695263ea1b0961377c358d",
}


def test_the_live_ledger_is_well_formed() -> None:
    """The file exists, keeps its seeded history, and every bullet parses: a malformed line is
    silently DROPPED by parse_ledger (the nexus-o8dil.33 line once vanished with zero signal).
    The [additive] token must LEAD the note and carry direction-safety prose naming both
    directions (nexus-1emxn, T2 [23828]), and every in-scope Shipped entry names its engine tag
    once as `engine half <tag>` and leads a ` -- ` segment with the token (a mention is not a
    statement)."""
    assert _LEDGER.is_file(), f"{_LEDGER} is missing"
    ledger = wctp.parse_ledger(_LEDGER)
    assert set(ledger.shipped) >= _KNOWN_MEMBERS, "do not delete the historical record"
    for sha in _KNOWN_MEMBERS:
        assert ledger.shipped[sha].shipped_in == "v7.7.0"

    section, bad = None, []
    for line in _LEDGER.read_text(encoding="utf-8").splitlines():
        if line.startswith("## Unshipped"):
            section = wctp._UNSHIPPED_RE
        elif line.startswith("## Shipped"):
            section = wctp._SHIPPED_RE
        elif line.startswith("## "):
            section = None
        elif section is not None and line.startswith("- `") and not section.match(line):
            bad.append(line)
    assert not bad, f"bullets that parse_ledger would silently drop: {bad}"

    problems: list[str] = []
    for e in ledger.unshipped.values():
        for token in ("[additive]", "[not-additive]"):
            if token in e.note and not e.note.startswith(token):
                problems.append(f"{e.sha[:9]} ({e.bead}): {token} appears mid-note; lead the note with it or drop it")
        if e.additive is True and not ("old client" in e.note.lower() and "new engine" in e.note.lower()):
            problems.append(f"{e.sha[:9]} ({e.bead}): [additive] with no 'old client' + 'new engine' reasoning")
    assert not problems, "\n".join(problems)

    in_scope = [(sha, e) for sha, e in ledger.shipped.items() if wctp.shipped_is_in_convention_scope(e.note)]
    assert len(in_scope) >= 20, f"only {len(in_scope)} in-scope shipped entries; the scan is broken"
    floor = wctp.SHIPPED_CONVENTION_FLOOR
    assert not [s for s, e in in_scope if len(wctp._SHIPPED_ENGINE_TAG_RE.findall(e.note)) != 1], (
        f"shipped entries at or above {floor} must name their engine tag exactly once as `engine half <tag>`"
    )
    assert not [s for s, e in in_scope if wctp._shipped_additive_token(e.note) is None], (
        f"shipped entries at or above {floor} must carry [additive] or [not-additive] LEADING a ` -- ` segment"
    )


def test_live_repo_ledger_is_clean() -> None:
    """The actual gate: a both-halves commit landing without a ledger entry, or an entry going
    stale without being cleared, fails HERE (nexus-1vogq), except where develop CI sets
    ``NX_WIRE_PAIRING_MODE=report`` (nexus-2jomg.3)."""
    _assert_pairing_clean(_REPO_ROOT)


def test_the_detector_finds_the_known_historical_members() -> None:
    """Non-vacuity on a fixed range (these tags are immutable): the real detector finds all
    three RDR-191 GATE-2 members in v7.6.1..HEAD; 8c75a61a3's only engine touch is a test file,
    so the engine side must be the FULL service/ tree; and a raw _post("/import/...") test
    envelope counts as a client-side touch (the 2026-08-14 blind spot)."""
    found = {c.sha for c in wctp.flagged_commits("v7.6.1..HEAD", repo_root=_REPO_ROOT)}
    assert not (_KNOWN_MEMBERS - found), f"detector missed {_KNOWN_MEMBERS - found}"
    paths = wctp._touched_paths("8c75a61a3fd1d65f61695263ea1b0961377c358d", repo_root=_REPO_ROOT)
    assert [p for p in paths if wctp._is_engine_path(p)] == [
        "service/src/test/java/dev/nexus/service/RdrO8dil7GlobalManifestAntiJoinTest.java"
    ]
    assert wctp._is_client_test_envelope(
        "498c92953ea3ad60a75389aea53a9f501d8b126a",
        "tests/db/test_http_catalog_integration.py",
        repo_root=_REPO_ROOT,
    )


@pytest.mark.parametrize(
    ("classifier", "path", "expected"),
    [
        ("client", "src/nexus/catalog/http_catalog_client.py", True),
        ("client", "src/nexus/catalog/store_hook.py", True),
        ("client", "src/nexus/mcp_infra.py", True),
        ("client", "src/nexus/indexer.py", True),
        ("client", "src/nexus/doc_indexer.py", True),
        ("client", "src/nexus/db/http_vector_client.py", True),
        # covered only by the structural http_ naming rule, not _CLIENT_FILE_SUBSTRINGS (T2 [22513])
        ("client", "src/nexus/db/t2/http_aspect_queue.py", True),
        ("client", "src/nexus/db/t2/http_taxonomy_store.py", True),
        # nexus-p2m1x.39: the chunk-key plan's key table and the nx t3 verbs that send it are client halves too
        ("client", "src/nexus/tables/chunk_metadata_keys.py", True),
        ("client", "src/nexus/tables/chunk-metadata-keys.toml", True),
        ("client", "src/nexus/commands/t3_cmds/quarantine.py", True),
        ("client", "src/nexus/tables/review_rounds.py", False),  # a table the engine never sees
        ("client", "src/nexus/commands/rdr.py", False),
        ("client", "src/nexus/cli.py", False),
        ("client", "docs/architecture.md", False),
        ("client", "tests/test_indexer.py", False),  # tests/ is content-based
        ("engine", "service/src/main/java/dev/nexus/service/http/CatalogHandler.java", True),
        ("engine", "service/src/main/resources/db/changelog/catalog-025-collection-not-null.xml", True),
        ("engine", "service/src/test/java/dev/nexus/service/CatalogRepositoryTest.java", True),
        ("engine", "src/nexus/catalog/http_catalog_client.py", False),
        ("engine", "docs/architecture.md", False),
    ],
)
def test_path_classification(classifier: str, path: str, expected: bool) -> None:
    fn = wctp._is_client_module_path if classifier == "client" else wctp._is_engine_path
    assert fn(path) is expected


def test_a_commit_that_changes_the_engines_accepted_plan_and_the_clients_rendered_one_is_both_halves() -> None:
    """nexus-p2m1x.39: the commit that dropped the taxonomy prefix from the engine's bypass set touched the engine, the
    client's key table and the verb that prints the engine's reasons. Before the table and the t3 verbs counted as client
    files it was classified engine-only and the ledger check reported 'clean' over a change that made both directions 400."""
    paths = [
        "service/src/main/java/dev/nexus/service/vectors/ChunkKeyPlan.java",
        "src/nexus/tables/chunk-metadata-keys.toml",
        "src/nexus/tables/chunk_metadata_keys.py",
        "src/nexus/commands/t3_cmds/quarantine.py",
        "docs/cli-reference.md",
    ]
    assert _is_both_halves(paths)
    assert not _is_both_halves([p for p in paths if wctp._is_engine_path(p)] + ["src/nexus/tables/review_rounds.py"])


def test_the_client_coverage_drift_guard_detects_a_real_gap(tmp_path: pathlib.Path) -> None:
    """Every live module issuing a raw manifest/import _post is covered by
    _is_client_module_path; a synthetic uncovered module IS caught, and one matching the http_
    rule is NOT (kill controls: the guard is not vacuous)."""
    assert wctp.live_client_modules_missing_coverage(_REPO_ROOT) == []
    src = tmp_path / "src" / "nexus"
    src.mkdir(parents=True)
    call = 'class C:\n    def write(self):\n        return self._post("/manifest/write", {"collection": "x"})\n'
    (src / "fake_wire_caller.py").write_text(call)
    (src / "http_fake_store.py").write_text(call)
    assert wctp.live_client_modules_missing_coverage(tmp_path) == ["src/nexus/fake_wire_caller.py"]


# ---------------------------------------------------------------------------
# Merge commits: a real two-parent fixture repo, never a mock of git's output.
# ---------------------------------------------------------------------------


def _git_in(repo: pathlib.Path, *args: str) -> str:
    env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
        "PATH": os.environ["PATH"],
    }
    proc = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=env
    )
    return proc.stdout.strip()


def _edit_line(repo: pathlib.Path, rel: str, line_no: int, text: str, message: str) -> str:
    path = repo / rel
    lines = path.read_text().splitlines()
    lines[line_no - 1] = text
    path.write_text("\n".join(lines) + "\n")
    _git_in(repo, "add", rel)
    _git_in(repo, "commit", "-q", "-m", message)
    return _git_in(repo, "rev-parse", "HEAD")


_ENGINE_FILE = "service/Engine.java"
_CLIENT_FILE = "src/nexus/db/http_fake_client.py"


def _both_halves_merge_repo(tmp_path: pathlib.Path) -> tuple[pathlib.Path, str, list[str]]:
    """A repo whose ONLY engine+client pairing is a merge: one line of history edits the engine file
    then the client file in two commits, the other does the same in different hunks, and the second
    merges into the first with no conflict. Returns (repo, merge sha, the four constituent shas)."""
    repo = tmp_path / "repo"
    (repo / "service").mkdir(parents=True)
    (repo / "src" / "nexus" / "db").mkdir(parents=True)
    body = "".join(f"line {i}\n" for i in range(1, 41))
    (repo / _ENGINE_FILE).write_text(body)
    (repo / _CLIENT_FILE).write_text(body)
    _git_in(repo, "init", "-q", "-b", "main")
    # One commit per half: a single base commit adding both would itself be a both-halves commit.
    _git_in(repo, "add", _ENGINE_FILE)
    _git_in(repo, "commit", "-q", "-m", "base: engine")
    _git_in(repo, "add", _CLIENT_FILE)
    _git_in(repo, "commit", "-q", "-m", "base: client")
    _git_in(repo, "checkout", "-q", "-b", "side")
    side = [
        _edit_line(repo, _ENGINE_FILE, 40, "side engine", "side: engine only"),
        _edit_line(repo, _CLIENT_FILE, 40, "side client", "side: client only"),
    ]
    _git_in(repo, "checkout", "-q", "main")
    main = [
        _edit_line(repo, _ENGINE_FILE, 1, "main engine", "main: engine only"),
        _edit_line(repo, _CLIENT_FILE, 1, "main client", "main: client only"),
    ]
    _git_in(repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    return repo, _git_in(repo, "rev-parse", "HEAD"), main + side


def _is_both_halves(paths: list[str]) -> bool:
    return any(wctp._is_engine_path(p) for p in paths) and any(
        wctp._is_client_module_path(p) for p in paths
    )


def test_merge_commits_are_not_both_halves_unless_a_commit_in_them_is(tmp_path: pathlib.Path) -> None:
    """`git show --name-only` of a merge is the COMBINED diff, so a merge of two lines that each
    touched one half used to be flagged. It is not; and skipping merges must not hide a genuine
    pairing, which is flagged by its own sha."""
    repo, merge, constituents = _both_halves_merge_repo(tmp_path)
    # Non-vacuity: a two-parent commit whose combined-diff name list holds both halves.
    assert len(_git_in(repo, "rev-list", "--parents", "-n1", merge).split()) == 3
    assert _is_both_halves(wctp._touched_paths(merge, repo_root=repo))
    for sha in constituents:
        assert not _is_both_halves(wctp._touched_paths(sha, repo_root=repo)), f"{sha} must change only one half"
    assert wctp.flagged_commits("main", repo_root=repo) == []

    _git_in(repo, "checkout", "-q", "-b", "paired")
    for rel in (_ENGINE_FILE, _CLIENT_FILE):
        path = repo / rel
        lines = path.read_text().splitlines()
        lines[19] = "paired edit"
        path.write_text("\n".join(lines) + "\n")
    _git_in(repo, "add", "-A")
    _git_in(repo, "commit", "-q", "-m", "paired: both halves")
    paired = _git_in(repo, "rev-parse", "HEAD")
    _git_in(repo, "checkout", "-q", "main")
    _git_in(repo, "merge", "-q", "--no-ff", "-m", "merge paired", "paired")
    assert [f.sha for f in wctp.flagged_commits("main", repo_root=repo)] == [paired]


# ---------------------------------------------------------------------------
# Verdicts and token parsing.
# ---------------------------------------------------------------------------

_SYNTHETIC = wctp.FlaggedCommit(
    sha="deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
    subject="synthetic both-halves commit",
    engine_paths=("service/src/main/java/dev/nexus/service/http/FakeHandler.java",),
    client_paths=("src/nexus/catalog/http_catalog_client.py",),
)


def test_evaluate_verdicts() -> None:
    """Undeclared fails; declared passes whether Unshipped or already moved to Shipped (the
    release-PR window moves an entry before the tag exists: nexus-55r6o); an Unshipped entry
    whose commit is an ancestor of the newest published tag is STALE (a real, permanently
    shipped commit, so is_ancestor has real git state to answer against)."""
    undeclared = wctp.evaluate([_SYNTHETIC], wctp.Ledger(), newest_tag=None)
    assert undeclared is not wctp.GIT_UNAVAILABLE and not undeclared.ok
    assert _SYNTHETIC in undeclared.undeclared and not undeclared.stale

    unshipped = wctp.Ledger(unshipped={"deadbeef": wctp.LedgerEntry(
        sha="deadbeef", bead="nexus-fake", note="fixture", engine_tag="engine-service-v9.9.9")})
    assert wctp.evaluate([_SYNTHETIC], unshipped, newest_tag=None).ok

    shipped = wctp.Ledger(shipped={"deadbeef": wctp.LedgerEntry(
        sha="deadbeef", bead="nexus-fake", note="fixture", shipped_in="v9.9.9")})
    assert wctp.evaluate([_SYNTHETIC], shipped, newest_tag=None).ok

    sha = "498c92953ea3ad60a75389aea53a9f501d8b126a"
    stale_ledger = wctp.Ledger(unshipped={sha: wctp.LedgerEntry(
        sha=sha, bead="nexus-sh9v2", note="already shipped in v7.7.0", engine_tag="engine-service-v0.1.73")})
    stale = wctp.evaluate([], stale_ledger, newest_tag="v7.7.0", repo_root=_REPO_ROOT)
    assert stale is not wctp.GIT_UNAVAILABLE and not stale.ok
    assert [e.sha for e in stale.stale] == [sha]


def test_direction_safety_token_is_a_statement_only_where_it_leads(tmp_path: pathlib.Path) -> None:
    """Prose that MENTIONS [additive] mid-note authorizes nothing (T2 [23829]); a Shipped token
    must lead a ` -- ` segment, [not-additive] anywhere wins (fail-safe), entries below
    SHIPPED_CONVENTION_FLOOR are out of scope by declaration rather than read as answers, and
    the engine tag is the one `engine half` names, not the first one mentioned."""
    ledger_file = tmp_path / "ledger.md"
    ledger_file.write_text(
        "## Unshipped\n\n"
        "- `abcdefabcdefabcdefabcdefabcdefabcdefabcd` -- bead nexus-prose -- "
        "engine tag `engine-service-v9.9.9` -- unlike the sibling marked "
        "[additive], this one changes the wire\n"
        "## Shipped\n"
    )
    assert next(iter(wctp.parse_ledger(ledger_file).unshipped.values())).additive is None

    for note, in_scope, token, tag in (
        ("engine half engine-service-v0.1.116 (deployed BEFORE the client tag). [additive] one NEW route.",
         True, None, "engine-service-v0.1.116"),
        ("engine half engine-service-v0.1.112 (tagged on 9f0a5397c) -- [additive] no shape change.",
         True, True, "engine-service-v0.1.112"),
        ("engine half engine-service-v0.1.109 -- [additive] but actually [not-additive]",
         True, False, "engine-service-v0.1.109"),
        ("engine half engine-service-v0.1.88 (deployed 2026-08-27), client half in the same commit",
         False, None, "engine-service-v0.1.88"),
        ("engine half engine-service-v0.1.112 (supersedes the engine-service-v0.1.109 behaviour) -- [additive] no shape change.",
         True, True, "engine-service-v0.1.112"),
    ):
        assert wctp.shipped_is_in_convention_scope(note) is in_scope, note
        assert wctp._shipped_additive_token(note) is token, note
        assert wctp.shipped_engine_tag(note) == tag, note


# ---------------------------------------------------------------------------
# --release-tree: the release preflight's wire-ledger-shipped leg (nexus-mm3u5).
# Real fixture git repos: the leg's whole job is answering "is this sha an ancestor of HEAD" and
# "is pyproject newer than the newest v* tag", and a mock of either answers whatever it was told.
# ---------------------------------------------------------------------------

_LEDGER_ENTRY = (
    "- `{sha}` -- bead {bead} -- engine tag `engine-service-v9.9.9` -- "
    "[additive] old client + new engine is safe, fixture entry\n"
)


def _release_repo(
    tmp_path: pathlib.Path, *, tags: tuple[str, ...], version: str
) -> tuple[pathlib.Path, str, str]:
    """A repo with pyproject ``version``; every tag in ``tags`` sits on the first commit.
    Returns (repo, first commit sha, an ancestor-of-HEAD sha: the second commit).
    The second commit is the one a ledger entry names."""
    repo = tmp_path / "relrepo"
    repo.mkdir()
    _git_in(repo, "init", "-q", "-b", "main")
    (repo / "pyproject.toml").write_text('[project]\nname = "fixture"\nversion = "0.0.1"\n')
    _git_in(repo, "add", "pyproject.toml")
    _git_in(repo, "commit", "-q", "-m", "first")
    first = _git_in(repo, "rev-parse", "HEAD")
    for tag in tags:
        _git_in(repo, "tag", tag)
    (repo / "feature.txt").write_text("wire change\n")
    _git_in(repo, "add", "feature.txt")
    _git_in(repo, "commit", "-q", "-m", "second: the commit a ledger entry names")
    second = _git_in(repo, "rev-parse", "HEAD")
    (repo / "pyproject.toml").write_text(f'[project]\nname = "fixture"\nversion = "{version}"\n')
    _git_in(repo, "add", "pyproject.toml")
    _git_in(repo, "commit", "-q", "-m", "release commit")
    return repo, first, second


def _write_unshipped(tmp_path: pathlib.Path, *entries: tuple[str, str]) -> pathlib.Path:
    ledger = tmp_path / "ledger.md"
    ledger.write_text(
        "# ledger\n\n## Unshipped\n\n"
        + "".join(_LEDGER_ENTRY.format(sha=sha, bead=bead) for sha, bead in entries)
        + "\n## Shipped\n"
    )
    return ledger


def test_release_tree_fails_naming_each_unshipped_entry_that_ships(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The 7.74.2 shape: pyproject is newer than the newest tag, and an Unshipped entry's commit is
    an ancestor of HEAD. It must fail, naming sha and bead, with the Step 4b remedy."""
    repo, _first, second = _release_repo(tmp_path, tags=("v0.0.1",), version="0.0.2")
    ledger = _write_unshipped(tmp_path, (second, "nexus-shipsnow"))
    assert wctp.check_release_tree(ledger_path=ledger, repo_root=repo) == 1
    err = capsys.readouterr().err
    assert second in err and "nexus-shipsnow" in err
    assert "Step 4b" in err and "## Shipped" in err


def test_release_tree_passes_an_unshipped_entry_that_is_not_an_ancestor(tmp_path: pathlib.Path) -> None:
    """An Unshipped entry for a commit NOT in this release (a side branch never merged) stays put."""
    repo, _first, _second = _release_repo(tmp_path, tags=("v0.0.1",), version="0.0.2")
    _git_in(repo, "checkout", "-q", "-b", "elsewhere", "HEAD~2")
    (repo / "other.txt").write_text("not in the release\n")
    _git_in(repo, "add", "other.txt")
    _git_in(repo, "commit", "-q", "-m", "unmerged work")
    stranger = _git_in(repo, "rev-parse", "HEAD")
    _git_in(repo, "checkout", "-q", "main")
    # Non-vacuity: the fixture's sha really is absent from HEAD's history.
    assert wctp.is_ancestor(stranger, "HEAD", repo_root=repo) is False
    ledger = _write_unshipped(tmp_path, (stranger, "nexus-notyet"))
    assert wctp.check_release_tree(ledger_path=ledger, repo_root=repo) == 0


def test_release_tree_is_not_applicable_on_a_non_release_tree(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """pyproject equal to the newest tag is a develop tree, not a release tree: NOT-APPLICABLE and
    exit 0 even though the entry's commit is an ancestor of HEAD (the regular STALE check owns that)."""
    repo, _first, second = _release_repo(tmp_path, tags=("v0.0.2",), version="0.0.2")
    ledger = _write_unshipped(tmp_path, (second, "nexus-develop"))
    assert wctp.check_release_tree(ledger_path=ledger, repo_root=repo) == 0
    assert "NOT-APPLICABLE" in capsys.readouterr().out


def test_release_tree_detection_reads_the_real_newest_tag(tmp_path: pathlib.Path) -> None:
    """Non-vacuity of the detector: it compares against the newest tag by VERSION order (v0.10.0
    beats v0.9.0, which lexical order would get backwards), not the first or last tag listed."""
    repo, _first, second = _release_repo(tmp_path, tags=("v0.9.0", "v0.10.0", "v0.2.0"), version="0.9.5")
    # 0.9.5 is newer than v0.9.0 but older than v0.10.0: not a release tree.
    verdict = wctp.release_tree_verdict(repo_root=repo)
    assert verdict is not wctp.GIT_UNAVAILABLE
    assert verdict.applicable is False and "v0.10.0" in verdict.reason
    ledger = _write_unshipped(tmp_path, (second, "nexus-order"))
    assert wctp.check_release_tree(ledger_path=ledger, repo_root=repo) == 0

    # Bump pyproject past v0.10.0 on the same repo: now it is a release tree and the entry fails.
    (repo / "pyproject.toml").write_text('[project]\nname = "fixture"\nversion = "0.10.1"\n')
    _git_in(repo, "add", "pyproject.toml")
    _git_in(repo, "commit", "-q", "-m", "bump")
    verdict = wctp.release_tree_verdict(repo_root=repo)
    assert verdict.applicable is True
    assert wctp.check_release_tree(ledger_path=ledger, repo_root=repo) == 1


def test_release_tree_detection_on_the_live_repo_names_the_live_newest_tag() -> None:
    """The detector is wired to this repo's real tags and pyproject, not a constant."""
    newest = wctp.newest_client_tag(repo_root=_REPO_ROOT)
    assert isinstance(newest, str), "no v* tags visible: the live non-vacuity check cannot run"
    verdict = wctp.release_tree_verdict(repo_root=_REPO_ROOT)
    assert verdict is not wctp.GIT_UNAVAILABLE
    assert newest in verdict.reason


def test_release_tree_cannot_verify_without_tags_or_with_an_unresolvable_sha(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 2, never a pass: no tags means 'newest tag' is unknowable; an unresolvable sha means
    ancestry is unknowable."""
    repo, _first, second = _release_repo(tmp_path, tags=(), version="0.0.2")
    ledger = _write_unshipped(tmp_path, (second, "nexus-notags"))
    assert wctp.check_release_tree(ledger_path=ledger, repo_root=repo) == 2

    repo2 = tmp_path / "second"
    repo2.mkdir()
    repo2, _f, _s = _release_repo(repo2, tags=("v0.0.1",), version="0.0.2")
    ghost = _write_unshipped(tmp_path, ("deadbeefdeadbeef", "nexus-ghost"))
    assert wctp.check_release_tree(ledger_path=ghost, repo_root=repo2) == 2
    assert "could not" in capsys.readouterr().err.lower()


def test_release_tree_cli_mode(tmp_path: pathlib.Path) -> None:
    """`--release-tree` is the surface the preflight calls: exit code follows check_release_tree."""
    repo, _first, second = _release_repo(tmp_path, tags=("v0.0.1",), version="0.0.2")
    ledger = _write_unshipped(tmp_path, (second, "nexus-cli"))
    assert wctp.main(["--release-tree", "--ledger", str(ledger), "--repo-root", str(repo)]) == 1


# ---------------------------------------------------------------------------
# Where the live gate blocks (RDR-258 Phase 2, nexus-2jomg.3): a real repo with
# an undeclared both-halves commit after a client tag, in each mode.
# ---------------------------------------------------------------------------

_EMPTY_LEDGER = "## Unshipped\n\n(none)\n\n## Shipped\n"


def _undeclared_pair_repo(tmp_path: pathlib.Path, *, tag: bool = True) -> tuple[pathlib.Path, pathlib.Path, str]:
    """(repo, empty ledger, sha): one commit per half, tag v1.0.0 on the second, then an undeclared both-halves commit."""
    repo = tmp_path / "repo"
    (repo / "service").mkdir(parents=True)
    (repo / "src" / "nexus" / "db").mkdir(parents=True)
    _git_in(repo, "init", "-q", "-b", "main")
    (repo / _ENGINE_FILE).write_text("class E {}\n")
    _git_in(repo, "add", _ENGINE_FILE)
    _git_in(repo, "commit", "-q", "-m", "base: engine")
    (repo / _CLIENT_FILE).write_text("X = 0\n")
    _git_in(repo, "add", _CLIENT_FILE)
    _git_in(repo, "commit", "-q", "-m", "base: client")
    if tag:
        _git_in(repo, "tag", "-a", "-m", "v1.0.0", "v1.0.0")
    (repo / _ENGINE_FILE).write_text("class E { int v; }\n")
    (repo / _CLIENT_FILE).write_text("X = 1\n")
    _git_in(repo, "add", _ENGINE_FILE, _CLIENT_FILE)
    _git_in(repo, "commit", "-q", "-m", "undeclared both halves")
    ledger = tmp_path / "ledger.md"
    ledger.write_text(_EMPTY_LEDGER)
    return repo, ledger, _git_in(repo, "rev-parse", "HEAD")


@pytest.mark.parametrize("mode", [None, "block", "", "anything-else"])
def test_an_undeclared_both_halves_commit_fails_the_live_gate_unless_the_mode_is_report(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, mode: str | None,
) -> None:
    """Unset blocks, so the release PR into main, a hand run and every other caller keep the failing behaviour."""
    repo, ledger, sha = _undeclared_pair_repo(tmp_path)
    assert [c.sha for c in wctp.flagged_commits("v1.0.0..HEAD", repo_root=repo)] == [sha], "non-vacuity: the detector flags it"
    if mode is None:
        monkeypatch.delenv(_MODE_ENV, raising=False)
    else:
        monkeypatch.setenv(_MODE_ENV, mode)
    with pytest.raises(AssertionError, match=f"(?s)UNDECLARED.*{sha}"):
        _assert_pairing_clean(repo, ledger)


def test_the_report_mode_reports_an_undeclared_commit_and_passes_with_it_in_the_job_summary(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, ledger, sha = _undeclared_pair_repo(tmp_path)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv(_MODE_ENV, "report")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    with pytest.warns(UserWarning, match=f"(?s)reported and not failed on develop.*UNDECLARED.*{sha}"):
        _assert_pairing_clean(repo, ledger)
    text = summary.read_text()
    assert "Wire pairing: reported, not failed" in text and sha in text and "release PR into main" in text


def test_the_report_mode_reports_a_stale_entry_too(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, ledger, sha = _undeclared_pair_repo(tmp_path)
    base = _git_in(repo, "rev-parse", "v1.0.0")
    ledger.write_text(
        f"## Unshipped\n\n- `{sha}` -- bead nexus-x -- engine tag `engine-service-v9.9.9` -- the pair [additive]\n"
        f"- `{base}` -- bead nexus-y -- engine tag `engine-service-v9.9.8` -- shipped already [additive]\n\n## Shipped\n"
    )
    monkeypatch.setenv(_MODE_ENV, "report")
    with pytest.warns(UserWarning, match="STALE"):
        _assert_pairing_clean(repo, ledger)
    monkeypatch.delenv(_MODE_ENV)
    with pytest.raises(AssertionError, match="STALE"):
        _assert_pairing_clean(repo, ledger)


def test_the_report_mode_never_demotes_a_check_that_could_not_verify(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exit 2 (here: no v* tag visible) fails in every mode: 'could not verify' is never 'must be fine'."""
    repo, ledger, _sha = _undeclared_pair_repo(tmp_path, tag=False)
    monkeypatch.setenv(_MODE_ENV, "report")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(AssertionError, match="exit 2"):
            _assert_pairing_clean(repo, ledger)


def test_the_report_mode_does_not_demote_an_exit_one_that_is_not_a_finding(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same rule as the push gate: only the check's own finding header makes exit 1 a report. A check that returned 1 with
    anything else (a crash reported as a status) fails in report mode too."""
    monkeypatch.setenv(_MODE_ENV, "report")

    def hollow(**_kw: object) -> int:
        print("RuntimeError: ledger decode boom", file=sys.stderr)
        return 1

    monkeypatch.setattr(wctp, "check", hollow)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(AssertionError, match="ledger decode boom"):
            _assert_pairing_clean(tmp_path)


def test_the_report_mode_is_quiet_when_the_ledger_is_clean(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, ledger, sha = _undeclared_pair_repo(tmp_path)
    ledger.write_text(f"## Unshipped\n\n- `{sha}` -- bead nexus-x -- engine tag `engine-service-v9.9.9` -- the pair [additive]\n\n## Shipped\n")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv(_MODE_ENV, "report")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _assert_pairing_clean(repo, ledger)
    assert not summary.exists()


# ---------------------------------------------------------------------------
# The report-only duplicate check (RDR-258 rule (h); incident 2026-12-06, a407cbc45a
# re-added a stale copy of the 8777703c6c entry): a warning line, never an exit code.
# ---------------------------------------------------------------------------

_DUP_WARNING = "duplicate ledger entry for"


def _entry(sha: str, note: str) -> str:
    return f"- `{sha}` -- bead nexus-x -- engine tag `engine-service-v9.9.9` -- {note} [additive]\n"


def _run_check(repo: pathlib.Path, ledger: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = wctp.check(ledger_path=ledger, repo_root=repo)
    return code, capsys.readouterr().err


def test_a_duplicated_unshipped_sha_is_warned_with_its_lines_and_the_exit_status_is_unchanged(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str],
) -> None:
    repo, ledger, sha = _undeclared_pair_repo(tmp_path)
    ledger.write_text(f"## Unshipped\n\n{_entry(sha, 'the current entry')}{_entry(sha, 'a stale older copy')}\n## Shipped\n")
    code, err = _run_check(repo, ledger, capsys)
    assert code == 0
    assert f"{_DUP_WARNING} {sha} in ## Unshipped" in err and "lines 3, 4" in err
    assert not _FINDING_HEADER.search(err), "a duplicate is a warning, never an UNDECLARED/STALE finding"

    # Same exit status as the ledger without the duplicate, in a failing state too: the pair is undeclared and the
    # duplicated entry (the tagged base commit) is stale.
    stale = _git_in(repo, "rev-parse", "v1.0.0")
    ledger.write_text(f"## Unshipped\n\n{_entry(stale, 'one')}{_entry(stale, 'two')}\n## Shipped\n")
    code, err = _run_check(repo, ledger, capsys)
    assert code == 1 and f"{_DUP_WARNING} {stale}" in err and re.search(r"UNDECLARED \(1\)", err)
    ledger.write_text(f"## Unshipped\n\n{_entry(stale, 'one')}\n## Shipped\n")
    code, err = _run_check(repo, ledger, capsys)
    assert code == 1 and _DUP_WARNING not in err and re.search(r"UNDECLARED \(1\)", err)


def test_a_ledger_with_no_duplicate_is_not_warned(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, ledger, sha = _undeclared_pair_repo(tmp_path)
    ledger.write_text(f"## Unshipped\n\n{_entry(sha, 'the pair')}\n## Shipped\n")
    code, err = _run_check(repo, ledger, capsys)
    assert code == 0 and _DUP_WARNING not in err


def test_a_sha_repeated_only_under_shipped_is_not_warned(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Shipped is append-at-release and multi-bullet by design (one bullet per route of one commit)."""
    repo, ledger, sha = _undeclared_pair_repo(tmp_path)
    shipped = "- `{s}` -- bead nexus-x -- shipped in `v9.9.9` -- engine half engine-service-v9.9.9 -- [additive] {n}\n"
    ledger.write_text(
        f"## Unshipped\n\n{_entry(sha, 'the pair')}\n## Shipped\n\n{shipped.format(s='c' * 10, n='route one')}{shipped.format(s='c' * 10, n='route two')}"
    )
    assert len(wctp.parse_ledger(ledger).shipped) == 1, "non-vacuity: both Shipped bullets parse, onto one key"
    code, err = _run_check(repo, ledger, capsys)
    assert code == 0 and _DUP_WARNING not in err


def test_the_pre_push_lint_sweep_reports_like_the_push_gate() -> None:
    """scripts/meta_tests.py runs the lint bucket's meta-tests before a develop push; it agrees with the push gate (report).
    No other caller sets the mode, so unset keeps blocking everywhere else."""
    import meta_tests

    assert meta_tests.ENV["NX_WIRE_PAIRING_MODE"] == "report"
    assert meta_tests.ENV["NX_TEST_T2_SUBSTRATE"] == "none"


def test_develop_ci_reports_and_only_a_pull_request_into_main_blocks() -> None:
    """ci.yml's test-lint job sets the mode: `block` exactly for a pull request into main (the release PR), `report` for every
    other event. No other job sets it, so no other path changes."""
    jobs = yaml.safe_load(_CI_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    expected = "${{ github.event_name == 'pull_request' && github.base_ref == 'main' && 'block' || 'report' }}"
    assert jobs["test-lint"]["env"][_MODE_ENV] == expected
    assert [n for n, j in jobs.items() if _MODE_ENV in (j.get("env") or {})] == ["test-lint"]
    # The boundary it names is the one release-ledger-gate already uses.
    assert jobs["release-ledger-gate"]["if"] == "github.event_name == 'pull_request' && github.base_ref == 'main'"
    # pytest-gate still needs test-lint, and fails on it unless skipped on a docs-only diff.
    assert "test-lint" in jobs["pytest-gate"]["needs"]


_COLLECTION_SELECTORS = _REPO_ROOT / "service/src/main/java/dev/nexus/service/http/CollectionSelectors.java"
_LEDGER_ROUTE = re.compile(r"`(?:GET|POST) (/v1/[A-Za-z0-9_\-/]+)`")


def _engine_refused_routes() -> set[str]:
    """The paths in ``CollectionSelectors.RETIRED_LABEL_REFUSED``, read from the Java source."""
    match = re.search(r"RETIRED_LABEL_REFUSED\s*=\s*java\.util\.Set\.of\((.*?)\);", _COLLECTION_SELECTORS.read_text(), re.S)
    assert match, "CollectionSelectors no longer declares RETIRED_LABEL_REFUSED as a Set.of(...)"
    return set(re.findall(r'"(/v1/[^"]+)"', match.group(1)))


def _ledger_refused_routes(note: str) -> set[str]:
    """The backticked ``VERB /v1/...`` routes the label-read entry lists between its RETIRED_LABEL_REFUSED mention and
    its description of the body. A bare path (no verb) is not read, so the form ``cloud_leg._ROUTE_RE`` reads is the form checked."""
    head, sep, rest = note.partition("`CollectionSelectors.RETIRED_LABEL_REFUSED`")
    assert sep, "the entry no longer cites CollectionSelectors.RETIRED_LABEL_REFUSED"
    listed, sep, _ = rest.partition("The body is")
    assert sep, "the entry no longer says 'The body is' after its route list"
    return set(_LEDGER_ROUTE.findall(listed))


def _label_read_entry_note() -> str:
    ledger = wctp.parse_ledger(_LEDGER)
    notes = [e.note for e in [*ledger.unshipped.values(), *ledger.shipped.values()] if "RETIRED_LABEL_REFUSED" in e.note]
    assert len(notes) == 1, f"expected one ledger entry citing RETIRED_LABEL_REFUSED, found {len(notes)}"
    return notes[0]


def test_the_label_read_entry_names_exactly_the_routes_the_engine_refuses() -> None:
    """RDR-229 R7 (nexus-p2m1x.25): the ledger line lists the routes the engine refuses by label, and a route dropped from
    either side turns this red. Before it, only test_live_repo_ledger_is_clean could notice, and it is red while an entry's
    sha is a placeholder."""
    engine = _engine_refused_routes()
    assert len(engine) >= 20, f"the engine set is {len(engine)} routes: the read of the Java source is vacuous"
    assert _ledger_refused_routes(_label_read_entry_note()) == engine


def test_the_route_comparison_sees_a_dropped_route_and_a_bare_path() -> None:
    """Non-vacuity of the comparison above: an entry that drops a route, or writes one without its verb, differs from the engine's set."""
    note = _label_read_entry_note()
    full = _ledger_refused_routes(note)
    some = sorted(full)[0]
    verb_form = re.search(rf"`((?:GET|POST) {re.escape(some)})`", note)
    assert verb_form
    assert _ledger_refused_routes(note.replace(f"`{verb_form.group(1)}`", "", 1)) == full - {some}
    assert _ledger_refused_routes(note.replace(f"`{verb_form.group(1)}`", f"`{some}`", 1)) == full - {some}
