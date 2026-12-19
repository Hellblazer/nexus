# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gate equivalence compares committed endpoints for the engine legs (nexus-zzbtl.16)."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import gate_equivalence as ge

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "gate_equivalence.py"
# No ambient git config, hooks or system settings reach the fixture repos.
ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True, env=ENV).strip()


def commit(repo: Path, path: str, content: str = "changed") -> str:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    git(repo, "add", "--", path)
    git(repo, "commit", "-qm", "change an input")
    return git(repo, "rev-parse", "HEAD^{tree}")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Gate Tests")
    git(tmp_path, "config", "user.email", "gate@example.invalid")
    git(tmp_path, "config", "commit.gpgsign", "false")
    git(tmp_path, "config", "core.hooksPath", os.devnull)
    return tmp_path


def report(repo: Path, leg: str, before: str, after: str = "HEAD") -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), "--leg", leg, before, after], cwd=repo,
                          capture_output=True, text=True, check=False, env=ENV)


def test_engine_compares_endpoints_and_ignores_working_copy(repo: Path) -> None:
    tree = commit(repo, "service/A.java", "green")
    commit(repo, "service/A.java", "red")
    commit(repo, "service/A.java", "green")
    commit(repo, "docs/notes.md")
    (repo / "service/A.java").write_text("dirty")
    result = report(repo, "engine", tree)
    assert result.returncode == 0 and "EQUIVALENT" in result.stdout, result


@pytest.mark.parametrize(("leg", "path"), [
    ("engine", "service/src/main/A.java"),
    ("engine-java", ".github/workflows/service-ci.yml"),
    ("engine-native", "scripts/check_native_embedded_resources.py"),
    ("engine-3h", "scripts/upgrade_boot_seed.py"),
    ("engine-3h", "scripts/build-gate-jar.sh"),
    ("engine-3j", "tests/e2e/lib/cloud_leg.py"),
    ("engine-3j", "tests/_engine_substrate.py"),
    ("engine-java", "tests/_quarantine_registry.py"),
    ("engine-3j", "docs/wire-contract-pending.md"),
    ("engine-3j", "src/nexus/engine_version.py"),
    # 3h boots the checkout's client, so any client source is an input.
    ("engine-3h", "src/nexus/daemon/service_registry.py"),
    ("engine-3h", "src/nexus/db/t2/__init__.py"),
    ("engine-3h", "uv.lock"),
    ("engine", "src/nexus/catalog/client.py"),
    # Every wheel input reaches the legs that boot the client.
    *[(leg, path) for leg in ("engine-3h", "engine-3j")
      for path in ("pyproject.toml", "conexus/plans/x.yaml", "conexus/daemon/x.py", "dt/scripts/x.scpt", "README.md", "LICENSE")],
])
def test_changed_input_is_named_but_report_does_not_block(repo: Path, leg: str, path: str) -> None:
    tree = commit(repo, "service/A.java")
    commit(repo, "other.txt")
    commit(repo, path)
    result = report(repo, leg, tree)
    assert result.returncode == 0 and "DIFFERS" in result.stdout, result
    assert path in result.stdout and "other.txt" not in result.stdout


def test_rename_out_of_scope_is_a_deletion(repo: Path) -> None:
    tree = commit(repo, "service/A.java")
    git(repo, "mv", "service/A.java", "A.java")
    git(repo, "commit", "-qm", "move")
    result = report(repo, "engine", tree)
    assert "DIFFERS" in result.stdout and "service/A.java" in result.stdout


def test_no_service_inputs_is_not_equivalence_even_with_a_script(repo: Path) -> None:
    tree = commit(repo, "scripts/build-gate-jar.sh")
    commit(repo, "notes")
    result = report(repo, "engine", tree)
    assert result.returncode == 2 and "empty" in result.stderr.lower(), result
    assert "EQUIVALENT" not in result.stdout


def test_unreadable_tree_is_not_equivalence(repo: Path) -> None:
    commit(repo, "service/A.java")
    result = report(repo, "engine", "b" * 40)
    assert result.returncode == 2 and "UNVERIFIED" in result.stderr and "EQUIVALENT" not in result.stdout


@pytest.mark.parametrize("leg", ["engine-3h", "engine-3j"])
def test_unrelated_test_does_not_void_service_legs(repo: Path, leg: str) -> None:
    tree = commit(repo, "service/pom.xml")
    commit(repo, "tests/test_drive_hook.py")
    commit(repo, "tests/e2e/lib/drive_hook.sh")
    assert "EQUIVALENT" in report(repo, leg, tree).stdout




@pytest.mark.parametrize("leg", ["engine-java", "engine-native", "engine-3h", "engine-3j", "engine"])
def test_a_path_outside_every_engine_leg_stays_equivalent(repo: Path, leg: str) -> None:
    tree = commit(repo, "service/pom.xml")
    commit(repo, "docs/guide.md")
    commit(repo, "changelog/unreleased/nexus-abc.md")
    commit(repo, ".beads/issues.jsonl")
    result = report(repo, leg, tree)
    assert result.returncode == 0 and "EQUIVALENT" in result.stdout and "changed=0" in result.stdout, result


@pytest.mark.parametrize(("leg", "outside"), [
    ("engine-java", "src/nexus/catalog/client.py"),   # Service CI never runs the client
    ("engine-native", "src/nexus/catalog/client.py"),
    ("engine-3h", "tests/e2e/cloud-leg.sh"),           # only 3j drives the cloud leg
    ("engine-3j", "scripts/upgrade_boot_seed.py"),      # only 3h seeds an upgrade
])
def test_another_legs_input_does_not_void_this_leg(repo: Path, leg: str, outside: str) -> None:
    tree = commit(repo, "service/pom.xml")
    commit(repo, outside)
    assert "EQUIVALENT" in report(repo, leg, tree).stdout


def test_a_mode_only_change_differs(repo: Path) -> None:
    tree = commit(repo, "service/A.java")
    git(repo, "update-index", "--chmod=+x", "service/A.java")
    git(repo, "commit", "-qm", "mode only")
    result = report(repo, "engine", tree)
    assert "DIFFERS" in result.stdout and "service/A.java" in result.stdout, result


def test_identical_trees_are_equivalent_and_a_commit_names_its_tree(repo: Path) -> None:
    commit(repo, "service/A.java")
    head = git(repo, "rev-parse", "HEAD")
    result = report(repo, "engine", head)
    assert "EQUIVALENT" in result.stdout and "changed=0" in result.stdout, result


@pytest.mark.parametrize("leg", ["docs-readers", "write-seam"])
def test_proof_legs_belong_to_the_push_gate(repo: Path, leg: str) -> None:
    tree = commit(repo, "service/A.java")
    result = report(repo, leg, tree)
    assert result.returncode == 2 and "invalid choice" in result.stderr, result
    assert "EQUIVALENT" not in result.stdout


# ---- deep-cut follow-ups (nexus-zzbtl.16) ----------------------------------------------------------------------------------

def _concrete(entry: str) -> str:
    """A path one input entry selects: a file is itself, a directory gets a file, a prefix gets a longer name."""
    return entry + "x" if entry.endswith("/") else entry.removesuffix("*") + "x" if entry.endswith("*") else entry


def _entries() -> list[tuple[str, str]]:
    return [(leg, entry) for leg in sorted(ge._INPUTS) for entry in ge._INPUTS[leg]]


@pytest.mark.parametrize(("leg", "entry"), _entries())
def test_every_input_entry_of_every_leg_moves_that_legs_verdict(repo: Path, leg: str, entry: str) -> None:
    tree = commit(repo, "service/A.java")
    path = _concrete(entry)
    if path != "service/A.java":
        commit(repo, path)
    else:
        commit(repo, path, "changed again")
    got = ge.compare(repo, leg, tree, "HEAD")
    assert path in got.changed, f"{leg}: an edit to {path} (from {entry}) is not in its changed list {got.changed}"


def test_a_missing_git_binary_is_unverified_exit_2_not_a_traceback(repo: Path, tmp_path: Path) -> None:
    commit(repo, "service/A.java")
    empty = tmp_path / "no-git-here"
    empty.mkdir()
    result = subprocess.run([sys.executable, str(SCRIPT), "--leg", "engine", "HEAD", "HEAD"], cwd=repo, capture_output=True, text=True,
                            check=False, env={**ENV, "PATH": str(empty)})
    assert result.returncode == 2 and result.stderr.startswith("UNVERIFIED engine: git "), result
    assert "Traceback" not in result.stderr and "EQUIVALENT" not in result.stdout


def test_a_long_differs_list_names_a_bounded_number_of_paths_and_the_full_count(repo: Path) -> None:
    tree = commit(repo, "service/A.java")
    total = ge.MAX_LISTED + 25
    for i in range(total):
        (repo / "service" / f"F{i:03d}.java").write_text("x")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "many")
    result = report(repo, "engine", tree)
    assert result.returncode == 0 and result.stdout.startswith("DIFFERS engine "), result
    assert f"changed={total} " in result.stdout, "the count is the full count"
    assert result.stdout.count('"service/F') == ge.MAX_LISTED and result.stdout.rstrip().endswith("+25 more"), result.stdout[-200:]


_DIRECT_READS = (
    # Always repo reads (the test's cwd is service/): Path.of / Paths.get of ("..", "a", "b") or of "../a/b".
    (re.compile(r'(?:Path\.of|Paths\.get)\(\s*"\.\."((?:\s*,\s*"[^"]+")+)\s*\)'), lambda m: "/".join(re.findall(r'"([^"]+)"', m.group(1)))),
    (re.compile(r'(?:Path\.of|Paths\.get)\(\s*"\.\./([^"]+)"\s*\)'), lambda m: m.group(1)),
)
_BASED_READS = (
    # Below a repo-root variable. `root.resolve(...)` also names other roots (a model directory), so these need a top-level repo directory.
    (re.compile(r'REPO_SCRIPTS\s*\.resolve\("([^"]+)"\)'), lambda m: "scripts/" + m.group(1)),
    (re.compile(r'\b(?:repoRoot\(\)|repoRoot|root)\s*\.resolve\("([^"]+)"\)'), lambda m: m.group(1)),
)
_TOP = {"src", "docs", "tests", "scripts", "changelog", "conexus", ".github"}


def _repo_reads(text: str) -> set[str]:
    reads = {name(m).strip("/") for pattern, name in _DIRECT_READS for m in pattern.finditer(text)}
    for pattern, name in _BASED_READS:
        reads.update(r for r in (name(m) for m in pattern.finditer(text)) if "/" in r and r.split("/", 1)[0] in _TOP)
    return reads


def test_the_java_read_scan_sees_root_files_any_top_directory_and_both_path_forms() -> None:
    text = """
        Path.of("..", "pyproject.toml"); Paths.get("..", "web", "a", "b.json"); Path.of("../uv.lock");
        Paths.get("../codex/x.txt"); Path.of(
            "..", "mcpb", "m.json");
        repoRoot().resolve("docs/rdr/x.md"); root.resolve("bge/model.onnx"); REPO_SCRIPTS.resolve("s.sh");
    """
    assert _repo_reads(text) == {"pyproject.toml", "web/a/b.json", "uv.lock", "codex/x.txt", "mcpb/m.json", "docs/rdr/x.md", "scripts/s.sh"}


def test_the_java_leg_covers_every_repo_file_outside_service_the_java_tests_read() -> None:
    """The engine-java inputs were hand-copied; a Java test that starts reading another repo file would leave them short. Scan the tests' reads
    (see :func:`_repo_reads`) and require each to be covered by an input entry."""
    root = Path(__file__).resolve().parents[2]
    reads: set[str] = set()
    for java in (root / "service" / "src" / "test").rglob("*.java"):
        reads |= _repo_reads(java.read_text(encoding="utf-8"))
    # service/ is an input; a bare repo directory is the base the resolve() forms read below, not a read.
    reads = {r for r in reads if not r.startswith("service/") and not ("/" not in r and (root / r).is_dir())}
    assert len(reads) >= 14, f"the scan found only {sorted(reads)}: the census is vacuous"
    entries = ge._INPUTS["engine-java"]

    def covered(read: str) -> bool:
        return any(read == e or (e.endswith("/") and read.startswith(e)) or (e.endswith("/") and read.rstrip("/") == e.rstrip("/")) for e in entries)

    assert [r for r in sorted(reads) if not covered(r)] == []
    assert "scripts/build_pg_bundle.sh" in reads and "docs/agents/engine-service-release.md" in reads, "the resolve() forms were read"
