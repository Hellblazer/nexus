# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gate equivalence compares committed endpoints for the engine legs (nexus-zzbtl.16)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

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
