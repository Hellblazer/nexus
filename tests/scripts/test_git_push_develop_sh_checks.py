# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/git-push-develop.sh's check gate (nexus-igea9, Sam 2026-11-22), end to end on fixture repositories.

Five develop reds in one day came from a check that was not run, or was run on the working tree: a write-seam 422 on the
-r12 cut, the wire ledger on the revert 4402201ede, the cloud-leg routes on de7e88cbf4, the plugin ledger on c88f51e49c and the
context-size ceiling (scripts/context_budgets.py: a skill 6 bytes over its ceiling, on 91715b4733). The push now runs the checks its diff selects against the TIP's tree and refuses a red (PUSH_REFUSED_<CHECK>,
exit 14), a heavy leg with no proof, and a gate that cannot start (PUSH_REFUSED_CHECK_GATE_ERROR, exit 15).

What the fixtures are, per replay (the real history is not replayed, so a shallow clone runs these too):

* the context budget, the wire ledger, the file-size ratchet and the changelog run the REAL scripts, copied into the fixture
  repository; each red is the condition itself (the nexus skill at 8810 bytes against its 8804 ceiling; a commit touching the
  engine tree and an ``http_*`` client together with no ledger line; a 1001-line test file with no exceptions entry);
* the cloud-leg routes and the plugin ledger are small STAND-IN test files carrying the failing condition of the real tests
  (an unmapped ledger route; a changed plugin file the pending ledger does not name), because the real ones need this
  repository's whole test tree; the gate's part, selecting them, running them against the tip and refusing, is the real code;
* the write-seam 422 is a behavioural failure no static check sees, so what is pinned is the gate's rule: a diff that reaches
  ci.yml's write-seam path filter is refused without a proof of a green run on the same tree.
The replays against the real commits (4402201ede, de7e88cbf4, c88f51e49c) were run by hand and are in the bead.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests._tmp_root import child_env_with_tmpdir

_REC_NAME = "_git_push_develop_record_helpers"
if _REC_NAME not in sys.modules:
    _spec = importlib.util.spec_from_file_location(_REC_NAME, Path(__file__).with_name("test_git_push_develop_sh_record.py"))
    assert _spec and _spec.loader
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_REC_NAME] = _mod
    _spec.loader.exec_module(_mod)
_rec = sys.modules[_REC_NAME]

repos = _rec.repos  # fixtures, re-exposed
fake_nx = _rec.fake_nx
REPO_ROOT = _rec.REPO_ROOT
_git, _env, _calls, _records, _opt = _rec._git, _rec._env, _rec._calls, _rec._records, _rec._opt

REAL_SCRIPTS = ("_push_check_plan.py", "file_size_ratchet.py", "changelog_fold.py", "changelog_coverage.py", "check_wire_contract_pairing.py", "select_docs_reader_tests.py",
                "context_budgets.py", "ledger_mode.py", "_push_check_stress.py", "stress_new_tests.py")
NEXUS_SKILL = "conexus/skills/nexus/SKILL.md"
SCRIPT = REPO_ROOT / "scripts" / "git-push-develop.sh"
EMPTY_LEDGER = "## Unshipped\n\n(none)\n\n## Shipped\n"
UNMAPPED = "/v1/brand-new-route"

STUB_CLOUD_LEG = '''\
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAPPED = {"/v1/a", "/v1/b"}


@pytest.mark.parametrize("i", range(85))
def test_filler(i):
    assert i >= 0


@pytest.mark.skip(reason="set NX_CLOUDLEG_REAL_RUN=1 (needs the gate jar, uv and the network): a real local-vs-local --keep run")
def test_the_real_run():
    raise AssertionError("opt-in only")


def test_every_route_in_the_live_ledger_maps():
    text = (ROOT / "docs" / "wire-contract-pending.md").read_text()
    routes = set(re.findall(r"route (/\\S+)", text))
    assert routes <= MAPPED, f"unmapped ledger routes: {sorted(routes - MAPPED)}"
'''

STUB_PLUGIN_LEDGER = '''\
import os
import pathlib
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("i", range(22))
def test_filler(i):
    assert i >= 0


def test_every_drifted_file_is_declared_in_the_ledger():
    if not subprocess.run(["git", "tag", "-l"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip():
        if os.environ.get("NX_REQUIRE_PLUGIN_DRIFT_CHECK") == "1":
            raise AssertionError("NX_REQUIRE_PLUGIN_DRIFT_CHECK=1 but this checkout has NO tags, so drift is UNKNOWN")
        pytest.skip("no tags in this checkout (shallow clone) -- drift unresolvable")
    drifted = subprocess.run(["git", "diff", "--name-only", "v1.0.0", "HEAD", "--", "conexus/"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout.split()
    ledger = (ROOT / "conexus" / "PENDING_RELEASE.md").read_text()
    undeclared = [f for f in drifted if f != "conexus/PENDING_RELEASE.md" and f not in ledger]
    assert not undeclared, f"plugin files differ from the pinned tag and are not declared: {undeclared}"
'''

STUB_ALL_SKIPPED = '''\
import pytest


@pytest.mark.parametrize("i", range(85))
def test_filler(i):
    pytest.skip("a prerequisite is absent")
'''


STUB_PLUGIN_ALWAYS_SKIPS = STUB_PLUGIN_LEDGER.replace(
    '        if os.environ.get("NX_REQUIRE_PLUGIN_DRIFT_CHECK") == "1":\n            raise AssertionError("NX_REQUIRE_PLUGIN_DRIFT_CHECK=1 but this checkout has NO tags, so drift is UNKNOWN")\n', "")

# The ruff check reads the pin from the tip's ci.yml; the stand-in holds the pin line of the real ci.yml, so a bump there is followed here.
RUFF_PIN = re.search(r"uvx ruff@(\d+\.\d+\.\d+) check src/", (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")).group(1)
RUFF_CI_STUB = f"jobs:\n  lint:\n    steps:\n      - run: uvx ruff@{RUFF_PIN} check src/\n"
# The armed tree's pyproject also names its one dependency: the gate refuses a tip that declares none (its pytest checks could
# otherwise run under an interpreter that holds pytest and nothing the tests import).
PROJECT_TABLE = '[project]\nname = "x"\nversion = "0"\ndependencies = ["pytest"]\n\n'
RUFF_PYPROJECT = '[tool.ruff]\ntarget-version = "py312"\n\n[tool.ruff.lint]\nselect = ["PLC0415"]\n'
LAZY_IMPORT = "def run():\n    import json\n    return json.dumps({})\n"
# RDR-258 Phase 3: each entry is the file's size at the last review (the stand-in tree's own), and the alarm line is large.
CEILINGS = "@alarm_total_bytes 1000000\nconexus/skills/catalog/SKILL.md 8\nconexus/skills/nexus/SKILL.md 8600\n"


# Spelled in two pieces: tests/test_integration_pg_cluster.py's census counts every `pg_data_tempdir(` call in any test file
# and wants a conf call beside it, and this string is a stand-in file's content, not a call.
CLUSTER_MAKER = "from tests._child_process import pg_data_" + "tempdir\nd = pg_data_" + "tempdir('x')\n"
CONF = "fsync = off\nsynchronous_commit = off\nfull_page_writes = off\n"
SUBSTRATE_STUB = 'THROWAWAY_FSYNC_CONF = """' + CONF + '"""\n'
CLUSTER_STUB = '''\
import pathlib

import pytest

SRC = (pathlib.Path(__file__).resolve().parent / "_engine_substrate.py").read_text()
PINNED = ["fsync = off", "synchronous_commit = off", "full_page_writes = off"]


@pytest.mark.parametrize("i", range(85))
def test_filler(i):
    assert i >= 0


def test_a_disk_cluster_keeps_the_fsync_lines_but_not_the_wal_cap_or_mmap():
    body = SRC.split('"""')[1].split()
    lines = [ln.strip() for ln in SRC.split('"""')[1].splitlines() if ln.strip()]
    assert lines == PINNED, f"the conf lines are pinned exactly: {lines}"
'''


def _commit_paths(work: Path, message: str, files: dict[str, str]) -> str:
    for name, text in files.items():
        target = work / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    _git("add", *files, cwd=work)
    _git("commit", "-q", "-m", message, cwd=work)
    return _git("rev-parse", "HEAD", cwd=work)


@pytest.fixture()
def armed(repos) -> tuple[Path, Path]:
    """origin and work, both holding the check gate's scripts, an empty wire ledger, a pending-release ledger, stand-ins for
    the two pytest-based checks, and the twenty-odd docs-reading tests the docs-readers selector wants; tagged v1.0.0."""
    origin, work = repos
    files: dict[str, str] = {name: (REPO_ROOT / "scripts" / name).read_text() for name in REAL_SCRIPTS}
    files = {f"scripts/{name}": text for name, text in files.items()}
    files["docs/wire-contract-pending.md"] = EMPTY_LEDGER
    # RDR-258 Phase 3: the size and context ratchets import tests/_report_mode.py (stdlib only), and the size ratchet needs its
    # alarm line in the exceptions file (a missing one is an error); a large one leaves these cases to their own subject.
    files["tests/__init__.py"] = ""
    files["tests/_report_mode.py"] = (REPO_ROOT / "tests" / "_report_mode.py").read_text()
    files["scripts/file-size-exceptions.txt"] = "@alarm_excess_lines 1000000\n"
    files["src/nexus/__init__.py"] = ""                    # the size ratchet refuses a tree with no source or no test files
    files["service/src/main/java/dev/nexus/service/Main.java"] = "class Main {}\n"
    files[".github/workflows/ci.yml"] = RUFF_CI_STUB                 # the ruff job: the check reads its pin from the tip's copy
    files["pyproject.toml"] = PROJECT_TABLE + RUFF_PYPROJECT
    files["tests/_engine_substrate.py"] = SUBSTRATE_STUB
    files["tests/test_integration_pg_cluster.py"] = CLUSTER_STUB
    files["CHANGELOG.md"] = "# Changelog\n\n## [Unreleased]\n\n## [1.0.0]\n"
    files["changelog/unreleased/README.md"] = "Fragments: one per bead.\n"
    files["conexus/PENDING_RELEASE.md"] = "# Pending\n"
    files["conexus/skills/catalog/SKILL.md"] = "catalog\n"
    files[NEXUS_SKILL] = "n" * 8599 + "\n"                         # 8600 bytes, ceiling 8804: the numbers of 91715b4733
    files["tests/fixtures/context-budgets.txt"] = CEILINGS
    files["tests/scripts/test_cloud_leg.py"] = STUB_CLOUD_LEG
    files["tests/test_plugin_release_drift_ledger.py"] = STUB_PLUGIN_LEDGER
    for i in range(22):
        files[f"tests/test_reader_{i:02d}.py"] = 'from pathlib import Path\nREPO_ROOT = Path(__file__).parents[1]\n\ndef test_r():\n    assert (REPO_ROOT / "docs").is_dir()\n'
    _commit_paths(work, "arm the check gate", files)
    _git("tag", "v1.0.0", cwd=work)
    _git("push", "-q", "origin", "develop", cwd=work)
    return origin, work


def _path_with_uvx(work: Path, nx_dir: Path) -> str:
    """The record helper's PATH (the stand-in nx first, no directory holding a real nx) plus a directory holding only uvx: the
    ruff check runs `uvx ruff@<pin>`, and uv lives beside nx on a developer's box, so the helper's filter would hide it."""
    uvx = shutil.which("uvx")
    path = f"{nx_dir}{os.pathsep}{_rec._clean_path()}"
    if uvx is None:
        # Every push here may select the ruff check (any src .py, pyproject.toml or ci.yml), which runs uvx: say what is missing
        # instead of letting a push refuse on ruff and a test fail on the text of that refusal.
        pytest.fail("uvx is required (CI's ruff job uses it): install uv, https://docs.astral.sh/uv/")
    bindir = work.parent / "uvx-bin"
    bindir.mkdir(exist_ok=True)
    for tool in ("uvx", "uv"):                       # uvx execs the uv beside it
        if not (bindir / tool).exists() and (Path(uvx).parent / tool).exists():
            (bindir / tool).symlink_to(Path(uvx).parent / tool)
    return f"{path}{os.pathsep}{bindir}"


def _push(work: Path, fake: tuple[Path, Path], *argv: str, env: dict | None = None) -> subprocess.CompletedProcess:
    nx_dir, log = fake
    tmp = work.parent / "gate-tmp"
    tmp.mkdir(exist_ok=True)
    merged = {"NX_PUSH_CHECK_PYTHON": sys.executable, "TMPDIR": str(tmp), "PATH": _path_with_uvx(work, nx_dir), **(env or {})}
    return _rec._run(work, *argv, nx_dir=nx_dir, log=log, env=merged)


def _tip_tree(work: Path, sha: str) -> str:
    return _git("rev-parse", f"{sha}^{{tree}}", cwd=work)


def _worktrees(work: Path) -> list[str]:
    return [ln for ln in _git("worktree", "list", "--porcelain", cwd=work).splitlines() if ln.startswith("worktree ")]


def _tmp_left(work: Path) -> list[str]:
    return sorted(p.name for p in (work.parent / "gate-tmp").iterdir())


def _proof_file(path: Path, *, tree: str, command: list[str], summary: str, **over: object) -> Path:
    body = {"state": "passed", "exit_code": 0, "command": command, "tree": tree, "tree_dirty": False, "summary": summary, **over}
    path.write_text(json.dumps(body))
    return path


SEAM_COMMAND = ["uv", "run", "pytest", "-o", "addopts=", "-m", "integration", "tests/db/test_write_seam_gate_integration.py",
                "tests/db/test_http_combined_query_integration.py", "-v", "-o", "faulthandler_timeout=180"]
DOCS_COMMAND = ["uv", "run", "pytest", "-o", "addopts=", "-m", "not integration and not slow and not class_a", "tests/scripts/test_cloud_leg.py",
                *[f"tests/test_reader_{i:02d}.py" for i in range(22)], "-v"]
SEAM_PATH = "service/src/main/java/dev/nexus/service/http/CatalogHandler.java"


# ── the happy path and what it leaves behind ─────────────────────────────────

def test_a_diff_that_selects_nothing_still_runs_the_always_on_checks_and_pushes(armed, fake_nx) -> None:
    origin, work = armed
    sha = _commit_paths(work, "note", {"README.md": "hello\n"})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha
    passed = [ln for ln in proc.stderr.splitlines() if ln.startswith("PUSH_CHECKS_PASSED")]
    assert len(passed) == 1 and "file-size(" in passed[0] and "changelog(" in passed[0], proc.stderr
    assert "wire-ledger" not in passed[0] and "cloud-leg" not in passed[0] and "skipped=none" in passed[0]


def test_the_tips_tree_is_removed_on_success_and_on_refusal(armed, fake_nx) -> None:
    _origin, work = armed
    before = _worktrees(work)
    ok = _push(work, fake_nx, _commit_paths(work, "note", {"README.md": "hello\n"}))
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert _worktrees(work) == before and _tmp_left(work) == []
    bad = _commit_paths(work, "big", {"tests/test_big.py": "x = 1\n" * 1001})
    refused = _push(work, fake_nx, bad)
    assert refused.returncode == 14, refused.stdout + refused.stderr
    assert _worktrees(work) == before and _tmp_left(work) == [], "a refusal leaves no worktree entry and no temp directory"


def test_the_checks_read_the_tips_tree_never_the_working_tree(armed, fake_nx) -> None:
    """A clean working tree over a red tip is still refused; a dirty one over a clean tip is still pushed."""
    origin, work = armed
    sha = _commit_paths(work, "big", {"tests/test_big.py": "x = 1\n" * 1001})
    (work / "tests" / "test_big.py").write_text("x = 1\n")            # the working tree is fixed, the tip is not
    refused = _push(work, fake_nx, sha)
    assert refused.returncode == 14 and "PUSH_REFUSED_FILE_SIZE" in refused.stdout, refused.stdout + refused.stderr
    _git("checkout", "-q", "--", "tests/test_big.py", cwd=work)
    _git("reset", "-q", "--hard", "HEAD~1", cwd=work)
    clean = _commit_paths(work, "note", {"README.md": "hello\n"})
    (work / "tests" / "test_huge.py").write_text("x = 1\n" * 2000)    # untracked and big: not in the tip
    (work / "changelog").mkdir(exist_ok=True)
    (work / "changelog" / "unreleased").mkdir(exist_ok=True)
    (work / "changelog" / "unreleased" / "Bad Name.md").write_text("nonsense\n")
    ok = _push(work, fake_nx, clean)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == clean


def test_a_gate_stopped_mid_run_removes_the_tree_and_stops_the_checks(armed, tmp_path: Path) -> None:
    """TERM to the gate while a check runs: the check (and what it started) is killed, the tip's worktree entry and the
    temp directory are gone, and the exit is the gate-error code, never a pass."""
    _origin, work = armed
    marker = tmp_path / "stub-started"
    slow = "import os, pathlib, time\npathlib.Path(os.environ['GATE_STUB_MARKER']).write_text('up')\ntime.sleep(120)\n"
    sha = _commit_paths(work, "slow changelog check", {"scripts/changelog_fold.py": slow})
    tmp = tmp_path / "gate-term-tmp"
    tmp.mkdir()
    before = _worktrees(work)
    proc = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "scripts" / "push_check_gate.py"), "--repo", str(work), "--base", "refs/remotes/origin/develop",
         "--tip", sha, "--python", sys.executable],
        env=child_env_with_tmpdir({**os.environ, "GATE_STUB_MARKER": str(marker)}, tmp), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 60
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert marker.exists(), "the slow check never started"
        assert _worktrees(work) != before, "the tip's tree was materialised while the check ran"
        proc.terminate()
        proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    assert proc.returncode == 15
    assert _worktrees(work) == before and list(tmp.iterdir()) == []


# ── the five replays of 2026-11-22 ───────────────────────────────────────────

def test_file_size_ratchet_refuses_a_test_file_over_its_cap_with_its_reproduction(armed, fake_nx) -> None:
    """The file-size ratchet (src, service and test files by line count) on the tip. Not a replay of a red of 2026-11-22: the
    size red on 91715b4733 was the context budget, replayed by test_replay_context_budget_..."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "big", {"tests/test_big.py": "x = 1\n" * 1001})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_FILE_SIZE" in proc.stdout and "tests/test_big.py" in proc.stdout
    assert "reproduce: uv run python scripts/file_size_ratchet.py check" in proc.stdout
    assert "--skip-file-size '<reason>'" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before
    assert [c[:2] for c in _calls(fake_nx[1])] == [["ci", "check-hold"]], "refused before the lock and the record"


def test_replay_wire_ledger_a_both_halves_commit_with_no_ledger_line_is_reported_not_refused(armed, fake_nx) -> None:
    """4402201ede's class: a commit touching the engine tree and a client http_* module together, undeclared. On develop
    it is a report (RDR-258 Phase 2): the push lands, the red names the commit and how to reproduce it."""
    origin, work = armed
    sha = _commit_paths(work, "both halves", {"service/src/main/java/A.java": "class A {}\n", "src/nexus/db/http_x_client.py": "X = 1\n"})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_CHECK_REPORT wire-ledger is red at the tip's tree" in proc.stdout and "PUSH_REFUSED_WIRE_LEDGER" not in proc.stdout
    assert sha in proc.stdout, "the report names the undeclared commit"
    assert "not refused" in proc.stdout and "release PR into main" in proc.stdout and "engine release" in proc.stdout
    assert "reproduce: uv run python scripts/check_wire_contract_pairing.py" in proc.stdout
    passed = [ln for ln in proc.stderr.splitlines() if ln.startswith("PUSH_CHECKS_PASSED")]
    assert len(passed) == 1, proc.stderr
    reported = next(w for w in passed[0].split() if w.startswith("reported=")).removeprefix("reported=").split(",")
    assert "wire-ledger" in reported, passed[0]
    # The commit names no bead, so the missing-fragment listing reports it too (RDR-258 Phase 4 step 2).
    assert "changelog-coverage" in reported, passed[0]
    assert "PUSH_CHECK_REPORT changelog-coverage: LEDGER-FINDING changelog-coverage:" in proc.stderr, proc.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


def test_replay_wire_ledger_a_declared_pair_pushes_clean_and_a_dirty_tree_declaration_does_not_count(armed, fake_nx) -> None:
    origin, work = armed
    pair = _commit_paths(work, "both halves", {"service/src/main/java/A.java": "class A {}\n", "src/nexus/db/http_x_client.py": "X = 1\n"})
    entry = f"## Unshipped\n\n- `{pair}` -- bead nexus-x -- engine tag `engine-service-v9.9.9` -- the pair [additive]\n\n## Shipped\n"
    (work / "docs" / "wire-contract-pending.md").write_text(entry)           # declared in the working tree only
    reported = _push(work, fake_nx, pair)
    assert reported.returncode == 0 and "PUSH_CHECK_REPORT wire-ledger" in reported.stdout, reported.stdout + reported.stderr
    declared = _commit_paths(work, "declare it", {"docs/wire-contract-pending.md": entry})
    docs = _proof_file(work.parent / "docs.json", tree=_tip_tree(work, declared), command=DOCS_COMMAND, summary="1600 passed in 99s")
    ok = _push(work, fake_nx, "--proof", str(docs), declared)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "PUSH_CHECK_REPORT" not in ok.stdout and "reported=none" in ok.stderr, "a declared pair is clean, not reported"
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == declared


def test_a_wire_check_that_cannot_verify_is_still_refused_only_a_finding_is_reported(armed, fake_nx) -> None:
    """The check's exit 1 is a finding (undeclared or stale); its exit 2 is 'could not read the history', never 'fine'. A ledger
    entry whose sha the history cannot resolve makes the staleness check unanswerable, which the script reports as exit 2."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    entry = "## Unshipped\n\n- `" + "1" * 40 + "` -- bead nexus-x -- engine tag `engine-service-v9.9.9` -- no such commit [additive]\n\n## Shipped\n"
    sha = _commit_paths(work, "an unresolvable entry", {"docs/wire-contract-pending.md": entry})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14 and "PUSH_REFUSED_WIRE_LEDGER" in proc.stdout, proc.stdout + proc.stderr
    assert "PUSH_CHECK_REPORT" not in proc.stdout and "could not verify" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_a_wire_check_that_crashes_with_exit_one_is_refused_not_reported(armed, fake_nx) -> None:
    """An uncaught exception exits 1 too (a ledger decode error, an import error, the script's own git timeout). Only the check's
    own finding header (UNDECLARED (n) or STALE (n)) makes an exit 1 a report; a traceback refuses. The tip's script is the real
    one with its entry point replaced, so the gate can still read the wire predicates from it."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    real = (REPO_ROOT / "scripts" / "check_wire_contract_pairing.py").read_text()
    entry = "    sys.exit(main())\n"
    assert real.endswith(entry), "the script's entry point moved; update this test"
    crashing = real[: -len(entry)] + '    raise RuntimeError("ledger decode boom")\n'
    sha = _commit_paths(work, "a wire check that crashes", {"scripts/check_wire_contract_pairing.py": crashing,
                                                              "service/src/main/java/A.java": "class A {}\n"})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14 and "PUSH_REFUSED_WIRE_LEDGER" in proc.stdout, proc.stdout + proc.stderr
    assert "Traceback" in proc.stdout and "ledger decode boom" in proc.stdout
    assert "PUSH_CHECK_REPORT" not in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_a_stale_ledger_entry_is_reported_like_an_undeclared_commit(armed, fake_nx) -> None:
    """An Unshipped entry whose commit is already an ancestor of the newest v* tag (the arming commit, tagged v1.0.0) is the
    check's other exit-1 finding."""
    origin, work = armed
    shipped = _git("rev-parse", "v1.0.0", cwd=work)
    entry = f"## Unshipped\n\n- `{shipped}` -- bead nexus-x -- engine tag `engine-service-v9.9.9` -- already shipped [additive]\n\n## Shipped\n"
    sha = _commit_paths(work, "a stale entry", {"docs/wire-contract-pending.md": entry})
    docs = _proof_file(work.parent / "docs.json", tree=_tip_tree(work, sha), command=DOCS_COMMAND, summary="1600 passed in 99s")
    proc = _push(work, fake_nx, "--proof", str(docs), sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_CHECK_REPORT wire-ledger" in proc.stdout and "STALE (1)" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


def test_replay_cloud_leg_an_unmapped_ledger_route_is_refused(armed, fake_nx) -> None:
    """de7e88cbf4's class: a docs/ change (the wire ledger) the cloud-leg test cannot map. The stand-in test carries the condition."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    ledger = f"## Unshipped\n\n- route {UNMAPPED} is not in the leg's map\n\n## Shipped\n"
    sha = _commit_paths(work, "ledger", {"docs/wire-contract-pending.md": ledger})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_CLOUD_LEG" in proc.stdout and UNMAPPED in proc.stdout
    assert "reproduce: uv run pytest -o addopts= -m 'not integration and not slow' tests/scripts/test_cloud_leg.py" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_replay_plugin_ledger_a_changed_skill_not_in_the_pending_ledger_is_refused(armed, fake_nx) -> None:
    """c88f51e49c's class: plugin files that differ from the pinned tag and are not declared. The stand-in reads the tag."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "skill text", {"conexus/skills/catalog/SKILL.md": "catalog, reworded\n"})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_PLUGIN_LEDGER" in proc.stdout and "conexus/skills/catalog/SKILL.md" in proc.stdout
    assert "PENDING_RELEASE.md" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before
    declared = _commit_paths(work, "declare", {"conexus/PENDING_RELEASE.md": "# Pending\n- conexus/skills/catalog/SKILL.md\n"})
    ok = _push(work, fake_nx, sha, declared)
    assert ok.returncode == 0, ok.stdout + ok.stderr


def test_replay_write_seam_a_seam_diff_is_refused_without_a_proof_of_the_same_tree(armed, fake_nx, tmp_path: Path) -> None:
    """The -r12 cut's 422 came from the behavioural write-seam gate: no static check sees it, so the push needs a proof."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "catalog handler", {SEAM_PATH: "class CatalogHandler {}\n"})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_WRITE_SEAM" in proc.stdout and SEAM_PATH in proc.stdout
    assert "watched_pytest.py --status seam.json" in proc.stdout and "--proof seam.json" in proc.stdout
    assert "--skip-write-seam '<reason>'" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before
    good = _proof_file(tmp_path / "seam.json", tree=_tip_tree(work, sha), command=SEAM_COMMAND, summary="8 passed in 80.1s")
    ok = _push(work, fake_nx, "--proof", str(good), sha)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


@pytest.mark.parametrize(("why", "over"), [
    ("another tree", {"tree": "f" * 40}),
    ("a dirty checkout", {"tree_dirty": True}),
    ("a failed run", {"state": "failed", "exit_code": 1}),
    ("a skipped prerequisite", {"summary": "7 passed, 1 skipped in 3.0s"}),
    ("a status with no tree stamp", {"tree": None}),
])
def test_a_proof_that_does_not_prove_the_tip_is_refused_and_says_why(armed, fake_nx, tmp_path: Path, why: str, over: dict) -> None:
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "catalog handler", {SEAM_PATH: "class CatalogHandler {}\n"})
    params = {"tree": _tip_tree(work, sha), "command": SEAM_COMMAND, "summary": "8 passed in 80.1s", **over}
    bad = _proof_file(tmp_path / "bad.json", **params)
    proc = _push(work, fake_nx, "--proof", str(bad), sha)
    assert proc.returncode == 14, f"{why}: {proc.stdout}{proc.stderr}"
    assert "PUSH_REFUSED_WRITE_SEAM" in proc.stdout and "rejected proof bad.json:" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_a_proof_for_the_wrong_leg_does_not_satisfy_this_one_and_an_unreadable_one_is_named(armed, fake_nx, tmp_path: Path) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "catalog handler", {SEAM_PATH: "class CatalogHandler {}\n"})
    docs_proof = _proof_file(tmp_path / "docs.json", tree=_tip_tree(work, sha), command=DOCS_COMMAND, summary="1600 passed in 9s")
    junk = tmp_path / "junk.json"
    junk.write_text("{not json")
    proc = _push(work, fake_nx, "--proof", str(docs_proof), "--proof", str(junk), sha)
    assert proc.returncode == 14 and "rejected proof docs.json: its command does not name" in proc.stdout
    assert "rejected proof junk.json: cannot read it as JSON" in proc.stdout


def test_a_docs_change_needs_the_docs_readers_proof_and_runs_the_cloud_leg_check(armed, fake_nx, tmp_path: Path) -> None:
    origin, work = armed
    sha = _commit_paths(work, "a doc", {"docs/notes.md": "words\n"})
    refused = _push(work, fake_nx, sha)
    assert refused.returncode == 14, refused.stdout + refused.stderr
    assert "PUSH_REFUSED_DOCS_READERS" in proc_text(refused) and "PUSH_REFUSED_CLOUD_LEG" not in refused.stdout, "the cloud-leg stand-in passes"
    assert "tests/test_reader_00.py" in refused.stdout and "--proof docs.json" in refused.stdout
    proof = _proof_file(tmp_path / "docs.json", tree=_tip_tree(work, sha), command=DOCS_COMMAND, summary="1600 passed in 99s")
    ok = _push(work, fake_nx, "--proof", str(proof), sha)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "cloud-leg(" in ok.stderr and "docs-readers(proof)" in ok.stderr


def proc_text(proc: subprocess.CompletedProcess) -> str:
    return proc.stdout + proc.stderr


# ── non-vacuity: missing and vacuous checks refuse ───────────────────────────

def test_a_selected_check_whose_script_is_missing_from_the_tip_is_refused_not_skipped(armed, fake_nx) -> None:
    _origin, work = armed
    _git("rm", "-q", "scripts/check_wire_contract_pairing.py", cwd=work)
    _git("commit", "-q", "-m", "drop the wire check", cwd=work)
    sha = _commit_paths(work, "engine", {"service/src/main/java/A.java": "class A {}\n"})
    proc = _push(work, fake_nx, _git("rev-parse", "HEAD~1", cwd=work), sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_WIRE_LEDGER" in proc.stdout and "scripts/check_wire_contract_pairing.py" in proc.stdout
    assert "a selected check that is missing is a refusal, not a skip" in proc.stdout


def test_an_always_on_script_deleted_by_the_push_is_a_refusal_because_the_remote_arms_the_gate(armed, fake_nx) -> None:
    _origin, work = armed
    _git("rm", "-q", "scripts/changelog_fold.py", cwd=work)
    _git("commit", "-q", "-m", "drop it", cwd=work)
    proc = _push(work, fake_nx, _git("rev-parse", "HEAD", cwd=work))
    assert proc.returncode == 14 and "PUSH_REFUSED_CHANGELOG" in proc.stdout, proc.stdout + proc.stderr


def test_a_check_that_passes_without_examining_anything_is_refused_as_vacuous(armed, fake_nx) -> None:
    _origin, work = armed
    stub = "import sys\nsys.exit(0)\n"                                       # exits 0, prints nothing
    sha = _commit_paths(work, "hollow the changelog check", {"scripts/changelog_fold.py": stub})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_CHANGELOG" in proc.stdout and "vacuous" in proc.stdout


def test_a_pytest_check_whose_tests_all_skip_is_refused_as_vacuous(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "all skipped", {"tests/scripts/test_cloud_leg.py": STUB_ALL_SKIPPED, "docs/notes.md": "x\n"})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_CLOUD_LEG" in proc.stdout and "only 0 test(s) passed" in proc.stdout


# ── overrides ────────────────────────────────────────────────────────────────

def test_a_skip_overrides_one_check_and_its_reason_is_in_the_summary_and_the_record(armed, fake_nx) -> None:
    origin, work = armed
    sha = _commit_paths(work, "big", {"tests/test_big.py": "x = 1\n" * 1001})
    proc = _push(work, fake_nx, "--skip-file-size", "split lands in the next push, nexus-xyz", sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    assert "PUSH_CHECK_SKIPPED file-size reason=split lands in the next push, nexus-xyz" in lines
    assert lines.index("PUSH_CHECK_SKIPPED file-size reason=split lands in the next push, nexus-xyz") < next(
        i for i, ln in enumerate(lines) if ln.startswith("PUSH_OK"))
    (record,) = _records(fake_nx[1])
    assert _opt(record, "--skip") == ["file-size=split lands in the next push, nexus-xyz"]
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


def test_ledger_report_is_the_default_and_the_flag_is_on_the_record_and_the_environment_stands_in_for_neither(
        armed, fake_nx, monkeypatch: pytest.MonkeyPatch) -> None:
    """RDR-258 Phase 4 step 2: the changelog, cloud-leg and plugin-ledger checks list a finding by default (``Spec.default_mode``),
    which is not an override and records nothing; --ledger-report asks for the same mode on the record, like a skip;
    NX_LEDGER_MODE in the environment moves neither."""
    origin, work = armed
    sha = _commit_paths(work, "bad fragment", {"changelog/unreleased/nexus-xyz.md": "### Nonsense\n\n- a bullet\n"})
    monkeypatch.setenv("NX_LEDGER_MODE", "block")
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_CHECK_LEDGER_MODE changelog mode=report source=default" in proc.stdout
    assert "NX_LEDGER_MODE='block' in the environment is ignored" in proc.stderr
    assert "PUSH_CHECK_REPORT changelog: LEDGER-FINDING changelog:" in proc.stderr
    assert "reported=changelog" in proc.stderr, "one report path: a ledger finding is named on PUSH_CHECKS_PASSED like the wire-ledger's"
    (record,) = _records(fake_nx[1])
    assert not _opt(record, "--skip"), "report as the spec's default is not an override, so nothing is recorded"
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha
    monkeypatch.delenv("NX_LEDGER_MODE")
    again = _commit_paths(work, "another bad fragment", {"changelog/unreleased/nexus-xyw.md": "### Nonsense\n\n- a bullet\n"})
    proc = _push(work, fake_nx, "--ledger-report", "the fragments are being rewritten, nexus-xyz", again)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_CHECK_LEDGER_MODE changelog mode=report source=flag reason=the fragments are being rewritten, nexus-xyz" in proc.stdout
    first, second = _records(fake_nx[1])
    reason = "the fragments are being rewritten, nexus-xyz"
    # --ledger-report records every selected ledger check; changelog-coverage is always selected (RDR-258 Phase 4 step 2)
    assert set(_opt(second, "--skip")) == {f"changelog-report={reason}", f"changelog-coverage-report={reason}"}
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == again


def test_a_skip_does_not_cover_another_red_check(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "both", {"tests/test_big.py": "x = 1\n" * 1001, "scripts/changelog_fold.py": "import sys\nsys.exit(0)\n"})
    proc = _push(work, fake_nx, "--skip-file-size", "why", sha)
    assert proc.returncode == 14 and "PUSH_REFUSED_CHANGELOG" in proc.stdout and "PUSH_REFUSED_FILE_SIZE" not in proc.stdout


def test_a_skip_of_a_check_nothing_selected_is_not_written_into_the_record(armed, fake_nx) -> None:
    _origin, work = armed
    proc = _push(work, fake_nx, "--skip-write-seam", "not needed", _commit_paths(work, "note", {"README.md": "hi\n"}))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_CHECK_SKIPPED" not in proc.stdout
    (record,) = _records(fake_nx[1])
    assert "--skip" not in record


def test_a_blank_or_unknown_skip_flag_is_a_usage_error_before_anything_is_fetched(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "note", {"README.md": "hi\n"})
    assert _push(work, fake_nx, "--skip-nonsense", "why", sha).returncode == 64
    assert _push(work, fake_nx, "--skip-file-size").returncode == 64
    assert _push(work, fake_nx, "--proof", "/no/such/file", sha).returncode == 64


def test_the_check_skips_have_no_environment_twin(armed, fake_nx) -> None:
    """Sam's ruling asked for flags. An exported NX_PUSH_SKIP_<CHECK> from an earlier session overrides nothing."""
    _origin, work = armed
    sha = _commit_paths(work, "big", {"tests/test_big.py": "x = 1\n" * 1001})
    for name in ("NX_PUSH_SKIP_FILE_SIZE", "NX_PUSH_SKIP_CHECK_GATE"):
        proc = _push(work, fake_nx, sha, env={name: "env twin"})
        assert proc.returncode == 14 and "PUSH_REFUSED_FILE_SIZE" in proc.stdout, (name, proc.stdout + proc.stderr)
        assert "PUSH_CHECK_SKIPPED" not in proc.stdout


# ── a gate that cannot start refuses ─────────────────────────────────────────

def test_no_usable_python_is_a_gate_error_with_the_skip_escape_never_a_pass(armed, fake_nx) -> None:
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "note", {"README.md": "hi\n"})
    proc = _push(work, fake_nx, sha, env={"NX_PUSH_CHECK_PYTHON": "/no/such/python"})
    assert proc.returncode == 15, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_CHECK_GATE_ERROR" in proc.stdout and "--skip-check-gate '<reason>'" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before
    skipped = _push(work, fake_nx, "--skip-check-gate", "no python on this host", sha, env={"NX_PUSH_CHECK_PYTHON": "/no/such/python"})
    assert skipped.returncode == 0, skipped.stdout + skipped.stderr
    assert "PUSH_CHECK_SKIPPED check-gate reason=no python on this host" in skipped.stdout
    (record,) = _records(fake_nx[1])
    assert _opt(record, "--skip") == ["check-gate=no python on this host"]


def test_a_temp_directory_that_cannot_be_made_is_a_gate_error(armed, fake_nx) -> None:
    _origin, work = armed
    proc = _push(work, fake_nx, _commit_paths(work, "note", {"README.md": "hi\n"}), env={"TMPDIR": "/no/such/tmp"})
    assert proc.returncode == 15 and "PUSH_REFUSED_CHECK_GATE_ERROR" in proc.stdout and "no temp directory" in proc.stdout


def test_a_pytest_check_with_no_pytest_in_the_interpreter_and_no_uv_is_a_gate_error(armed, fake_nx, tmp_path: Path) -> None:
    _origin, work = armed
    bare = tmp_path / "bare-python"                                      # a python that cannot import pytest
    bare.write_text('#!/bin/sh\nif [ "$1" = "-c" ] && echo "$2" | grep -q "import pytest"; then echo "NX-MISSING: pytest" >&2; exit 1; fi\nexec ' + sys.executable + ' "$@"\n')
    bare.chmod(0o755)
    sha = _commit_paths(work, "a doc", {"docs/notes.md": "words\n"})
    no_uv = os.pathsep.join(p for p in os.environ["PATH"].split(os.pathsep) if not (Path(p) / "uv").exists())
    proc = _push(work, fake_nx, sha, env={"NX_PUSH_CHECK_PYTHON": str(bare), "PATH": f"{fake_nx[0]}{os.pathsep}{no_uv}"})
    assert proc.returncode == 15, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_CHECK_GATE_ERROR" in proc.stdout and "no pytest" in proc.stdout


def _tree_with_an_absent_dependency(work: Path) -> tuple[str, str]:
    """A commit whose pyproject declares a dependency no interpreter has and whose conftest imports it, then the WORKING checkout's
    pyproject (uncommitted) put back to a pytest-only list: what the tip declares and what the checkout declares differ, so a
    gate that read the checkout's pyproject would accept an interpreter the tip's tests cannot import under. Returns
    (the absent distribution's name, the commit's sha)."""
    absent = "nexus-push-gate-absent-dist"
    declared = f'[project]\nname = "x"\nversion = "0"\ndependencies = ["pytest", "{absent}>=1"]\n\n[tool.ruff]'
    sha = _commit_paths(work, "a doc and a dependency", {
        "docs/notes.md": "words\n",
        "pyproject.toml": RUFF_PYPROJECT.replace("[tool.ruff]", declared, 1),
        "tests/conftest.py": f"import {absent.replace('-', '_')}  # a conftest that dies on the dependency the interpreter lacks\n",
    })
    (work / "pyproject.toml").write_text(PROJECT_TABLE + RUFF_PYPROJECT)
    return absent, sha


def test_a_python_without_the_trees_declared_dependencies_is_a_gate_error_never_a_red_check(armed, fake_nx) -> None:
    """The 8.5.13 and 8.5.14 back-merges: a release worktree with no .venv fell back to a system python3.13 that had pytest and
    not structlog, and the cloud-leg and plugin-ledger checks reported red ("ModuleNotFoundError: No module named 'structlog'"
    while loading tests/conftest.py). The tip's pyproject names the dependency; the interpreter lacks it: the gate cannot run
    the checks, which is a gate error with its escapes, not a verdict on the tree. The tip's pyproject is the one read, not the
    working checkout's (which here declares pytest alone)."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    absent, sha = _tree_with_an_absent_dependency(work)
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 15, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_CHECK_GATE_ERROR" in proc.stdout and absent in proc.stdout, proc.stdout
    assert "--skip-cloud-leg" in proc.stdout and "--skip-check-gate" in proc.stdout, "the narrow and the whole escapes are named"
    assert "PUSH_REFUSED_CLOUD_LEG" not in proc.stdout and "ModuleNotFoundError" not in proc.stdout + proc.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before
    retried = _push(work, fake_nx, "--skip-check-gate", "no interpreter with the tip's dependencies on this host", sha)
    assert retried.returncode == 0, retried.stdout + retried.stderr
    assert "PUSH_CHECK_SKIPPED check-gate reason=no interpreter with the tip's dependencies on this host" in retried.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


def test_a_tip_that_declares_no_dependencies_is_a_gate_error_not_a_pytest_only_probe(armed, fake_nx) -> None:
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "a doc and no dependency list", {"docs/notes.md": "words\n", "pyproject.toml": RUFF_PYPROJECT})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 15, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_CHECK_GATE_ERROR" in proc.stdout and "declares no [project].dependencies" in proc.stdout, proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


# ── where it sits ────────────────────────────────────────────────────────────

def test_a_remote_branch_with_no_gate_script_is_not_armed_and_says_so(repos, fake_nx) -> None:
    origin, work = repos
    sha = _commit_paths(work, "note", {"note.txt": "hi\n"})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_CHECKS_SKIPPED reason=the remote branch has no scripts/file_size_ratchet.py" in proc.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


def test_the_gate_runs_after_the_hold_and_before_the_lock(armed, fake_nx) -> None:
    """A red check refuses before the lock is claimed; the hold's nx call is made first (a held push never pays for the checks)."""
    _origin, work = armed
    sha = _commit_paths(work, "big", {"tests/test_big.py": "x = 1\n" * 1001})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14
    kinds = [c[:2] for c in _calls(fake_nx[1])]
    assert ["ci", "check-hold"] in kinds and ["tuple", "in"] not in kinds and ["tuple", "out"] not in kinds
    held = _push(work, fake_nx, sha, env={"FAKE_NX_GATE_EXIT": "13", "FAKE_NX_GATE_OUT": "PUSH_REFUSED_DEVELOP_RED held"})
    assert held.returncode == 13 and "PUSH_REFUSED_FILE_SIZE" not in held.stdout, "the hold answers first; the checks never ran"


def test_the_scope_audit_and_the_scrub_gate_still_come_first(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "big", {"tests/test_big.py": "x = 1\n" * 1001})
    scope = _push(work, fake_nx, sha, env={"NX_PUSH_SKIP_SCOPE_AUDIT": "", "NX_PUSH_ALLOWED_PATHS": "docs/"})
    assert scope.returncode == 7 and "PUSH_REFUSED_FILE_SIZE" not in scope.stdout


def test_the_light_path_is_fast(armed, fake_nx) -> None:
    """The always-on checks and the wire pairing on a small fixture: seconds. (The measurement on the real repository is in the bead.)"""
    _origin, work = armed
    sha = _commit_paths(work, "engine only", {"service/src/main/java/A.java": "class A {}\n"})
    started = time.monotonic()
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert time.monotonic() - started < 30
    assert "wire-ledger(" in proc.stderr


# ── review round 1 (2026-11-22) ──────────────────────────────────────────────

PENDING_NEXUS = f"# Pending\n- {NEXUS_SKILL}\n"
PENDING_CATALOG = "# Pending\n- conexus/skills/catalog/SKILL.md\n"


def _nexus_skill_over_its_ceiling(work: Path) -> str:
    """The nexus skill at 8810 bytes, 210 past its baseline, with the alarm line at 8700 (RDR-258 Phase 3: only a total above the
    line fails; the stand-in's own line is a million), declared in the pending ledger: only the budget is red."""
    return _commit_paths(work, "skill grows", {
        NEXUS_SKILL: "n" * 8809 + "\n", "conexus/PENDING_RELEASE.md": PENDING_NEXUS,
        "tests/fixtures/context-budgets.txt": CEILINGS.replace("1000000", "8700"),
    })


def test_replay_context_budget_a_skill_over_its_ceiling_is_refused(armed, fake_nx) -> None:
    """91715b4733's red, from c88f51e49c: conexus/skills/nexus/SKILL.md at 8810 bytes against 8804 in
    tests/fixtures/context-budgets.txt. The real scripts/context_budgets.py runs against the tip."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _nexus_skill_over_its_ceiling(work)
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_CONTEXT_BUDGET" in proc.stdout and "PUSH_REFUSED_PLUGIN_LEDGER" not in proc.stdout
    assert NEXUS_SKILL in proc.stdout and "total 8818 bytes is above the alarm line 8700" in proc.stdout
    assert "reproduce: uv run python scripts/context_budgets.py check" in proc.stdout
    assert "--skip-context-budget '<reason>'" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_the_context_budget_check_runs_for_the_ceilings_file_and_passes_when_within(armed, fake_nx) -> None:
    origin, work = armed
    ok = _push(work, fake_nx, _commit_paths(work, "skill edit", {NEXUS_SKILL: "n" * 8700 + "\n", "conexus/PENDING_RELEASE.md": PENDING_NEXUS}))
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "context-budget(" in ok.stderr
    lowered = _commit_paths(work, "lower the line", {"tests/fixtures/context-budgets.txt": CEILINGS.replace("1000000", "100")})
    refused = _push(work, fake_nx, lowered)
    assert refused.returncode == 14 and "PUSH_REFUSED_CONTEXT_BUDGET" in refused.stdout, "a ceilings-file-only diff selects it"


def test_a_context_budget_skip_is_a_flag_recorded_in_the_summary_and_the_record(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _nexus_skill_over_its_ceiling(work)
    proc = _push(work, fake_nx, "--skip-context-budget", "raise approved, nexus-xyz", sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_CHECK_SKIPPED context-budget reason=raise approved, nexus-xyz" in proc.stdout.splitlines()
    (record,) = _records(fake_nx[1])
    assert _opt(record, "--skip") == ["context-budget=raise approved, nexus-xyz"]


def test_a_context_budget_script_that_passes_without_examining_files_is_vacuous(armed, fake_nx) -> None:
    _origin, work = armed
    stub = ("PLUGINS = ('conexus',)\nKINDS = ('skills',)\nCEILINGS = 'tests/fixtures/context-budgets.txt'\nimport sys\n"
            "sys.stdout.write('context_budgets: 0 files, 0 bytes, 0 errors\\n')\n")
    sha = _commit_paths(work, "hollow", {"scripts/context_budgets.py": stub, "conexus/PENDING_RELEASE.md": "# Pending\n"})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14 and "PUSH_REFUSED_CONTEXT_BUDGET" in proc.stdout and "vacuous" in proc.stdout


def test_a_push_that_deletes_the_arming_script_is_still_refused_because_the_base_arms_the_gate(armed, fake_nx) -> None:
    """If the gate armed on the tip, deleting scripts/file_size_ratchet.py would disarm it and this would push."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    _git("rm", "-q", "scripts/file_size_ratchet.py", cwd=work)
    _git("commit", "-q", "-m", "drop the ratchet", cwd=work)
    proc = _push(work, fake_nx, _git("rev-parse", "HEAD", cwd=work))
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_FILE_SIZE" in proc.stdout and "scripts/file_size_ratchet.py" in proc.stdout
    assert "PUSH_CHECKS_SKIPPED" not in proc.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_a_tagless_tree_is_a_refusal_for_the_plugin_ledger_not_a_skip(armed, fake_nx) -> None:
    """The real drift test skips 9 tests on a tagless checkout unless NX_REQUIRE_PLUGIN_DRIFT_CHECK=1: the gate sets it."""
    _origin, work = armed
    _git("tag", "-d", "v1.0.0", cwd=work)
    sha = _commit_paths(work, "skill text", {"conexus/skills/catalog/SKILL.md": "catalog, reworded\n", "conexus/PENDING_RELEASE.md": PENDING_CATALOG})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_PLUGIN_LEDGER" in proc.stdout and "NO tags" in proc.stdout


def test_a_pytest_check_that_skips_anything_but_the_named_cloud_leg_test_is_refused(armed, fake_nx) -> None:
    _origin, work = armed
    ok = _push(work, fake_nx, "--skip-docs-readers", "proof not needed here", _commit_paths(work, "a doc", {"docs/notes.md": "words\n"}))
    assert ok.returncode == 0, "the stand-in's one NX_CLOUDLEG_REAL_RUN skip is the known legitimate one: " + ok.stdout + ok.stderr
    other = STUB_CLOUD_LEG.replace("set NX_CLOUDLEG_REAL_RUN=1 (needs the gate jar, uv and the network): a real local-vs-local --keep run", "the jar is absent")
    sha = _commit_paths(work, "another skip", {"tests/scripts/test_cloud_leg.py": other, "docs/notes.md": "more words\n"})
    refused = _push(work, fake_nx, "--skip-docs-readers", "proof not needed here", sha)
    assert refused.returncode == 14 and "PUSH_REFUSED_CLOUD_LEG" in refused.stdout and "skip" in refused.stdout, refused.stdout + refused.stderr


def test_a_plugin_ledger_test_that_skips_regardless_of_the_environment_is_refused(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "regressed test", {"tests/test_plugin_release_drift_ledger.py": STUB_PLUGIN_ALWAYS_SKIPS,
                                                  "conexus/skills/catalog/SKILL.md": "c, reworded\n", "conexus/PENDING_RELEASE.md": PENDING_CATALOG})
    _git("tag", "-d", "v1.0.0", cwd=work)
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14 and "PUSH_REFUSED_PLUGIN_LEDGER" in proc.stdout and "skip" in proc.stdout, proc.stdout + proc.stderr


def test_pytest_environment_variables_cannot_narrow_a_check(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "skill text", {"conexus/skills/catalog/SKILL.md": "catalog, reworded\n", "conexus/PENDING_RELEASE.md": PENDING_CATALOG})
    proc = _push(work, fake_nx, sha, env={"PYTEST_ADDOPTS": "-k no_such_test_name", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "plugin-ledger(" in proc.stderr


def test_a_proof_is_summarised_and_its_particulars_go_into_the_record(armed, fake_nx, tmp_path: Path) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "catalog handler", {SEAM_PATH: "class CatalogHandler {}\n"})
    good = _proof_file(tmp_path / "seam.json", tree=_tip_tree(work, sha), command=SEAM_COMMAND, summary="8 passed in 80.1s",
                       started_at=1795000000.0, elapsed_s=80.4, host="chas")
    proc = _push(work, fake_nx, "--proof", str(good), sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    tree12 = _tip_tree(work, sha)[:12]
    line = f"PUSH_PROOF_ACCEPTED write-seam tree={tree12} started_at=2026-11-18T11:06:40Z elapsed_s=80 host=chas file=seam.json"
    assert line in proc.stdout.splitlines()
    (record,) = _records(fake_nx[1])
    assert _opt(record, "--proof-info") == [f"write-seam={tree12},2026-11-18T11:06:40Z,80,chas"]


def test_a_missing_proof_refusal_prints_the_whole_repush_line_and_the_jar_build_step(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "catalog handler", {SEAM_PATH: "class CatalogHandler {}\n", "docs/notes.md": "words\n"})
    proc = _push(work, fake_nx, "--source", "HEAD", sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "scripts/build-gate-jar.sh --lab-run lab-m" in proc.stdout and "ssh nxtest@chas" in proc.stdout
    assert "lab-remote --host chas! -c lab-s -- true" in proc.stdout
    assert "lab-run -c" not in proc.stdout.replace("--lab-run", "")
    assert f"then re-push: scripts/git-push-develop.sh --source HEAD --proof docs.json --proof seam.json {sha}" in proc.stdout


def test_a_timeout_stops_only_the_check_that_ran_past_it(armed, fake_nx) -> None:
    _origin, work = armed
    slow = "import time\ntime.sleep(60)\n"
    sha = _commit_paths(work, "slow changelog check", {"scripts/changelog_fold.py": slow})
    started = time.monotonic()
    proc = _push(work, fake_nx, sha, env={"NX_PUSH_CHECK_TIMEOUT_S": "3"})
    assert proc.returncode == 14 and time.monotonic() - started < 40, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_CHANGELOG" in proc.stdout and "ran past 3s" in proc.stdout
    assert "PUSH_REFUSED_FILE_SIZE" not in proc.stdout, "the sibling check was not stopped and is not reported red"
    assert "ran=file-size(" in proc.stderr


# ── confirmation round (2026-11-22) ──────────────────────────────────────────

def test_a_tree_already_over_a_ceiling_is_caught_on_a_push_that_touches_nothing_plugin(armed, fake_nx) -> None:
    """The context budget is always on (under a second): an earlier push that let a skill past its ceiling on a skip does not
    let every later push through."""
    _origin, work = armed
    over = _nexus_skill_over_its_ceiling(work)
    assert _push(work, fake_nx, "--skip-context-budget", "raise approved", over).returncode == 0
    proc = _push(work, fake_nx, _commit_paths(work, "readme", {"README.md": "hello\n"}))
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_CONTEXT_BUDGET" in proc.stdout and "selected by always" in proc.stdout and "8818 bytes" in proc.stdout


def test_a_push_that_deletes_the_context_budget_script_is_refused_as_a_missing_check(armed, fake_nx) -> None:
    _origin, work = armed
    _git("rm", "-q", "scripts/context_budgets.py", cwd=work)
    _git("commit", "-q", "-m", "drop it", cwd=work)
    proc = _push(work, fake_nx, _git("rev-parse", "HEAD", cwd=work))
    assert proc.returncode == 14 and "PUSH_REFUSED_CONTEXT_BUDGET" in proc.stdout and "scripts/context_budgets.py" in proc.stdout, proc.stdout


# ── the throwaway-cluster conf census (halcyon, after the develop red on 2776c549e3) ──

def test_replay_pg_cluster_a_conf_line_the_census_does_not_pin_is_refused(armed, fake_nx) -> None:
    """2776c549e3's red: a push whose range added `log_autovacuum_min_duration = 0` to the throwaway cluster conf in
    tests/_engine_substrate.py, while tests/test_integration_pg_cluster.py pins the exact lines (3 failures on develop; the lint
    bucket does not run that file's 96 default-loop tests). A stand-in census carries the pin; the real file is replayed by hand."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "extra conf line", {"tests/_engine_substrate.py": SUBSTRATE_STUB.replace('full_page_writes = off\n', 'full_page_writes = off\nlog_autovacuum_min_duration = 0\n')})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_PG_CLUSTER" in proc.stdout and "selected by tests/_engine_substrate.py" in proc.stdout
    assert "log_autovacuum_min_duration = 0" in proc.stdout
    assert "reproduce: uv run pytest -o addopts= -m 'not slow' tests/test_integration_pg_cluster.py" in proc.stdout
    assert "--skip-pg-cluster '<reason>'" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_pg_cluster_passes_when_the_conf_is_unchanged_and_a_touch_of_the_helper_selects_it(armed, fake_nx) -> None:
    _origin, work = armed
    ok = _push(work, fake_nx, _commit_paths(work, "comment", {"tests/_engine_substrate.py": "# a comment\n" + SUBSTRATE_STUB}))
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "pg-cluster(" in ok.stderr


def test_a_test_that_makes_a_cluster_selects_the_census_by_its_content(armed, fake_nx) -> None:
    """A file under tests/ naming pg_data_tempdir( or integration_pg_conf( selects it even though its path is not listed."""
    _origin, work = armed
    ok = _push(work, fake_nx, _commit_paths(work, "a cluster test", {"tests/db/test_x.py": CLUSTER_MAKER}))
    assert ok.returncode == 0 and "pg-cluster(" in ok.stderr, ok.stdout + ok.stderr
    quiet = _push(work, fake_nx, _commit_paths(work, "unrelated", {"tests/db/test_y.py": "def test_y():\n    pass\n"}))
    assert quiet.returncode == 0 and "pg-cluster(" not in quiet.stderr, quiet.stdout + quiet.stderr


def test_pg_cluster_can_be_skipped_by_flag_on_the_record(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "extra conf line", {"tests/_engine_substrate.py": SUBSTRATE_STUB.replace('full_page_writes = off\n', 'full_page_writes = off\nlog_autovacuum_min_duration = 0\n')})
    proc = _push(work, fake_nx, "--skip-pg-cluster", "census updated in the next push", sha)
    assert proc.returncode == 0 and "PUSH_CHECK_SKIPPED pg-cluster reason=census updated in the next push" in proc.stdout.splitlines()
    (record,) = _records(fake_nx[1])
    assert _opt(record, "--skip") == ["pg-cluster=census updated in the next push"]


# ── stress-new-tests: report mode only (nexus-zzbtl.8) ──

def test_a_push_that_adds_a_test_file_reports_the_missing_stress_proof_and_goes_on(armed, fake_nx) -> None:
    origin, work = armed
    sha = _commit_paths(work, "a test", {"tests/test_z.py": "def test_z():\n    pass\n"})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_CHECK_REPORT stress-new-tests: 1 added or changed test file(s) (tests/test_z.py)" in proc.stdout
    assert "lab-remote --host chas! -c lab-4c8g --fetch stress.json" in proc.stdout and "scripts/build-gate-jar.sh --lab-run" in proc.stdout
    assert "reported=" in proc.stderr and "stress-new-tests" in proc.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


def test_a_stress_proof_for_the_tip_s_tree_silences_the_report(armed, fake_nx, tmp_path) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "a test", {"tests/test_z.py": "def test_z():\n    pass\n"})
    proof = tmp_path / "stress.json"
    per_file = {"tests/test_z.py": {"mode": "stress", "runs_made": 25, "executed": 25, "integration": 0, "marks": []}}
    proof.write_text(json.dumps({"kind": "stress-new-tests", "state": "passed", "platform": "linux", "substrate": "default", "tree": _tip_tree(work, sha), "tree_dirty": False,
                                 "runs": 25, "runs_made": 25, "burners": 16, "fence": "fail", "failures": 0, "files": ["tests/test_z.py"],
                                 "per_file": per_file, "ci_shape": {"state": "skipped"}, "started_at": 1795000000.0, "elapsed_s": 700.4, "host": "chas"}))
    proc = _push(work, fake_nx, "--proof", str(proof), sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_CHECK_REPORT stress-new-tests" not in proc.stdout and "PUSH_CHECK_NOTE stress-new-tests proof stress.json accepted" in proc.stderr
    tree12 = _tip_tree(work, sha)[:12]
    assert f"PUSH_PROOF_ACCEPTED stress-new-tests tree={tree12} started_at=2026-11-18T11:06:40Z elapsed_s=700 host=chas file=stress.json" in proc.stdout.splitlines()
    (record,) = _records(fake_nx[1])
    assert _opt(record, "--proof-info") == [f"stress-new-tests={tree12},2026-11-18T11:06:40Z,700,chas"]
