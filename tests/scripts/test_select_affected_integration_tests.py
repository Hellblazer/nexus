# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-rpaat; scripts/select_affected_integration_tests.py,src/nexus/db/__init__.py,.github/workflows
# class: A
"""nexus-rpaat: the affected-integration selector that ci.yml runs per push.

Default addopts deselect ``-m integration``, so before this selector the
integration-marked tests ran only in the nightly local-service gate and the
release battery. A test added in the same push as the change it proves went
unrun until the next nightly (the 7.67.0 evidence table found four).

These tests build their own tiny repo trees, so they pin the selection rule
itself rather than today's corpus.
"""
from __future__ import annotations

import ast
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest
import yaml

from tests.test_ci_release_ledger_gate import _pytest_gate_script, _run

import select_affected_integration_tests as sel

#: Roots this file's subprocesses read, which scripts/meta_tests.py's trace cannot see:
#: its child pytest collects every integration test under tests/.
META_SCANS = ("tests", "scripts/select_affected_integration_tests.py", ".github/workflows")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "select_affected_integration_tests.py"
CI_YML = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def _write(root: pathlib.Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


@pytest.fixture()
def tree(tmp_path: pathlib.Path) -> pathlib.Path:
    _write(tmp_path, "src/nexus/__init__.py", "")
    _write(tmp_path, "src/nexus/db/__init__.py", "")
    _write(tmp_path, "src/nexus/db/client.py", "X = 1\n")
    _write(tmp_path, "src/nexus/other.py", "Y = 1\n")
    _write(
        tmp_path,
        "tests/test_a_integration.py",
        "import pytest\nfrom nexus.db.client import X\n"
        "pytestmark = pytest.mark.integration\n",
    )
    _write(
        tmp_path,
        "tests/db/test_b_integration.py",
        "import pytest\nfrom nexus.db import client\n\n"
        "@pytest.mark.integration\ndef test_b():\n    pass\n",
    )
    _write(
        tmp_path,
        "tests/test_c_integration.py",
        "import pytest\n\n@pytest.mark.integration\ndef test_c():\n"
        "    import nexus.other\n",
    )
    _write(
        tmp_path,
        "tests/test_unit.py",
        "from nexus.db.client import X\n\ndef test_u():\n    pass\n",
    )
    return tmp_path


def test_unrelated_change_selects_nothing(tree: pathlib.Path) -> None:
    assert sel.select(tree, ["docs/x.md", "service/pom.xml"]) == []


def test_changed_integration_file_selects_itself(tree: pathlib.Path) -> None:
    assert sel.select(tree, ["tests/test_c_integration.py"]) == [
        "tests/test_c_integration.py"
    ]


def test_changed_unit_test_file_is_not_selected(tree: pathlib.Path) -> None:
    assert sel.select(tree, ["tests/test_unit.py"]) == []


def test_changed_src_module_selects_every_importer(tree: pathlib.Path) -> None:
    # `from nexus.db.client import X` and `from nexus.db import client` both
    # name the module; the unit-test importer is not integration-marked.
    assert sel.select(tree, ["src/nexus/db/client.py"]) == [
        "tests/db/test_b_integration.py",
        "tests/test_a_integration.py",
    ]


def test_function_local_import_counts(tree: pathlib.Path) -> None:
    assert sel.select(tree, ["src/nexus/other.py"]) == [
        "tests/test_c_integration.py"
    ]


def test_package_init_selects_every_importer_below_it(tree: pathlib.Path) -> None:
    # Importing nexus.db.client executes nexus/db/__init__.py too.
    assert sel.select(tree, ["src/nexus/db/__init__.py"]) == [
        "tests/db/test_b_integration.py",
        "tests/test_a_integration.py",
    ]


def test_transitive_import_is_not_followed(tree: pathlib.Path) -> None:
    # Documented limit: client.py importing other.py does not make other.py's
    # change select client.py's importers.
    _write(tree, "src/nexus/db/client.py", "import nexus.other\nX = 1\n")
    assert sel.select(tree, ["src/nexus/other.py"]) == ["tests/test_c_integration.py"]


def test_deleted_file_is_not_selected(tree: pathlib.Path) -> None:
    assert sel.select(tree, ["tests/test_gone_integration.py"]) == []


def test_select_all(tree: pathlib.Path) -> None:
    assert sel.select_all(tree) == [
        "tests/db/test_b_integration.py",
        "tests/test_a_integration.py",
        "tests/test_c_integration.py",
    ]


def test_covered_elsewhere_files_are_excluded(tree: pathlib.Path) -> None:
    rel = next(iter(sel.COVERED_ELSEWHERE))
    _write(tree, rel, "import pytest\npytestmark = pytest.mark.integration\n")
    assert rel not in sel.select(tree, [rel])
    assert rel not in sel.select_all(tree)


def test_covered_elsewhere_names_real_files_that_ci_runs() -> None:
    """Each exclusion must point at a real integration file that ci.yml runs.

    An exclusion whose dedicated job was deleted would hide that file from
    every per-push gate, which is the gap this selector closes.
    """
    doc = yaml.safe_load(CI_YML.read_text())
    runs = [
        step.get("run", "")
        for job in doc["jobs"].values()
        for step in job.get("steps", [])
    ]
    pytest_runs = [r for r in runs if "pytest" in r]
    assert sel.COVERED_ELSEWHERE, "exclusion table is empty; delete this test with it"
    for rel, reason in sel.COVERED_ELSEWHERE.items():
        assert (REPO_ROOT / rel).is_file(), rel
        assert reason.strip(), rel
        assert any(rel in r for r in pytest_runs), (
            f"{rel} is excluded but no ci.yml step runs it with pytest"
        )


def test_real_corpus_is_not_vacuous() -> None:
    """The live tree must yield a substantial integration-file population.

    A broken marker regex or walk would select nothing for every push and the
    CI job would report "no affected integration tests" forever.
    """
    files = sel.select_all(REPO_ROOT)
    assert len(files) >= 40, len(files)


def test_cli_reads_paths_from_stdin(tree: pathlib.Path) -> None:
    out = subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(tree)],
        input="src/nexus/other.py\n\ndocs/a.md\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.splitlines() == ["tests/test_c_integration.py"]


def test_cli_all(tree: pathlib.Path) -> None:
    out = subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(tree), "--all"],
        input="",
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert len(out.splitlines()) == 3


def test_the_script_runs_under_a_bare_interpreter_with_no_site_packages(tree: pathlib.Path) -> None:
    """ci.yml runs it under the runner's bare python3, before any uv sync: ``-I -S`` leaves no site-packages
    and no current directory on sys.path, so a third-party (or nexus) import on the path the run takes would raise."""
    for args, stdin, expected in (
        (["--all"], "", 3),
        ([], "src/nexus/other.py\n", 1),
    ):
        done = subprocess.run(
            [sys.executable, "-I", "-S", str(SCRIPT), "--repo", str(tree), *args],
            input=stdin, capture_output=True, text=True, cwd=tree,
        )
        assert done.returncode == 0, done.stderr
        assert len(done.stdout.splitlines()) == expected, done.stdout


def test_ci_mark_expression_matches_the_nightly_gate() -> None:
    """The per-push job and the nightly gate must select the same family."""
    # local-service-gate.sh sources the expression from this shared lib.
    lib = (REPO_ROOT / "tests" / "e2e" / "lib" / "mandatory_pins.sh").read_text()
    m = re.search(r'^LSG_PYTEST_MARK_EXPR="([^"]+)"', lib, re.M)
    assert m, "LSG_PYTEST_MARK_EXPR not found in tests/e2e/lib/mandatory_pins.sh"
    ci = CI_YML.read_text()
    c = re.search(r'INTEGRATION_MARK_EXPR: "([^"]+)"', ci)
    assert c, "INTEGRATION_MARK_EXPR not found in ci.yml"
    assert c.group(1) == m.group(1)


# -- the ci.yml selection step, executed verbatim -----------------------------

_GH_EXPR = re.compile(r"\$\{\{\s*(.+?)\s*\}\}")


def _selection_step_script() -> str:
    doc = yaml.safe_load(CI_YML.read_text())
    steps = doc["jobs"]["changes"]["steps"]
    (step,) = [s for s in steps if s.get("id") == "integration"]
    return step["run"]


def _render(values: dict[str, str]) -> str:
    def repl(m: re.Match[str]) -> str:
        expr = m.group(1).strip()
        assert expr in values, f"step references {expr!r}; update this test"
        return values[expr]

    return _GH_EXPR.sub(repl, _selection_step_script())


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def _commit_all(repo: pathlib.Path, msg: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tree: pathlib.Path) -> pathlib.Path:
    (tree / "scripts").mkdir()
    for name in ("select_affected_integration_tests.py", "assert_integration_affected_ran.py"):
        shutil.copy(REPO_ROOT / "scripts" / name, tree / "scripts" / name)
    _git(tree, "init", "-q")
    _git(tree, "config", "user.email", "t@example.com")
    _git(tree, "config", "user.name", "Test")
    _commit_all(tree, "seed")
    return tree


def _run_step(repo: pathlib.Path, event: str, base: str, base_ref: str = "develop") -> dict[str, str]:
    script = _render(
        {
            "github.event_name": event,
            "github.event.pull_request.base.sha": base,
            "github.event.before": base,
            "github.base_ref": base_ref if event == "pull_request" else "",
        }
    )
    out = repo / ".gh_output"
    env = dict(os.environ, GITHUB_OUTPUT=str(out))
    subprocess.run(["bash", "-c", script], cwd=repo, env=env, check=True, capture_output=True)
    pairs = [line.split("=", 1) for line in out.read_text().splitlines() if "=" in line]
    out.unlink()
    return dict(pairs)


def test_step_push_selects_importers(repo: pathlib.Path) -> None:
    before = _git(repo, "rev-parse", "HEAD")
    (repo / "src/nexus/other.py").write_text("Y = 2\n")
    _commit_all(repo, "change")
    assert _run_step(repo, "push", before) == {
        "integration_shards": "[1]",
        "integration_files": "tests/test_c_integration.py",
        "integration_any": "true",
    }


def test_step_pr_uses_three_dot_base(repo: pathlib.Path) -> None:
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "tests/test_a_integration.py").write_text(
        "import pytest\npytestmark = pytest.mark.integration\n"
    )
    _commit_all(repo, "change")
    assert _run_step(repo, "pull_request", base)["integration_files"] == (
        "tests/test_a_integration.py"
    )


def test_step_doc_change_selects_nothing(repo: pathlib.Path) -> None:
    before = _git(repo, "rev-parse", "HEAD")
    (repo / "docs").mkdir()
    (repo / "docs/x.md").write_text("x\n")
    _commit_all(repo, "docs")
    assert _run_step(repo, "push", before) == {
        "integration_shards": "[1]",
        "integration_files": "",
        "integration_any": "false",
    }


@pytest.mark.parametrize("base", ["", "0" * 40, "deadbeef" * 5])
def test_step_unusable_base_selects_everything(repo: pathlib.Path, base: str) -> None:
    out = _run_step(repo, "push", base)
    assert out["integration_any"] == "true"
    assert out["integration_files"].split() == sel.select_all(repo)


def test_step_a_release_pr_selects_everything_in_three_shards(repo: pathlib.Path) -> None:
    """nexus-jh1f2 cut 4: a pull request into main runs the whole family, even for a doc-only diff."""
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "docs").mkdir()
    (repo / "docs/x.md").write_text("x\n")
    _commit_all(repo, "docs")
    out = _run_step(repo, "pull_request", base, base_ref="main")
    assert out["integration_shards"] == "[1,2,3]"
    assert out["integration_any"] == "true"
    assert out["integration_files"].split() == sel.select_all(repo)


def test_step_a_pr_into_develop_keeps_the_diff_and_one_shard(repo: pathlib.Path) -> None:
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "docs").mkdir()
    (repo / "docs/x.md").write_text("x\n")
    _commit_all(repo, "docs")
    out = _run_step(repo, "pull_request", base, base_ref="develop")
    assert out == {"integration_shards": "[1]", "integration_files": "", "integration_any": "false"}


def test_step_selector_change_selects_everything(repo: pathlib.Path) -> None:
    before = _git(repo, "rev-parse", "HEAD")
    with (repo / "scripts/select_affected_integration_tests.py").open("a") as f:
        f.write("# touched\n")
    _commit_all(repo, "touch selector")
    assert _run_step(repo, "push", before)["integration_files"].split() == sel.select_all(repo)


# -- pytest-gate requires the job exactly when something was selected --------


@pytest.mark.parametrize("result", ["skipped", "failure", "cancelled"])
def test_fanin_fails_when_selected_job_did_not_succeed(result: str) -> None:
    proc = _run(_pytest_gate_script(**{
        "needs.changes.outputs.integration_any": "true",
        "needs.test-integration-affected.result": result,
    }))
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "test-integration-affected" in proc.stdout + proc.stderr


def test_fanin_passes_when_selected_job_succeeded() -> None:
    proc = _run(_pytest_gate_script(**{
        "needs.changes.outputs.integration_any": "true",
        "needs.test-integration-affected.result": "success",
    }))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


@pytest.mark.parametrize("result", ["skipped", "success"])
def test_fanin_tolerates_skip_when_nothing_selected(result: str) -> None:
    proc = _run(_pytest_gate_script(**{
        "needs.test-integration-affected.result": result,
    }))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


@pytest.mark.parametrize("floor", ["failure", "skipped", "cancelled"])
def test_fanin_fails_a_release_pr_whose_floor_did_not_pass(floor: str) -> None:
    """nexus-jh1f2 cut 4 review r1: three shards need integration-release-floor green."""
    proc = _run(_pytest_gate_script(**{
        "needs.changes.outputs.integration_any": "true",
        "needs.test-integration-affected.result": "success",
        "needs.changes.outputs.integration_shards": "[1,2,3]",
        "needs.integration-release-floor.result": floor,
    }))
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "integration-release-floor" in proc.stdout + proc.stderr


def test_fanin_passes_a_release_pr_whose_floor_passed() -> None:
    proc = _run(_pytest_gate_script(**{
        "needs.changes.outputs.integration_any": "true",
        "needs.test-integration-affected.result": "success",
        "needs.changes.outputs.integration_shards": "[1,2,3]",
        "needs.integration-release-floor.result": "success",
    }))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


@pytest.mark.parametrize("shards", ["", "[1,2]", "maybe"])
def test_fanin_fails_on_an_unrecognised_shard_list(shards: str) -> None:
    proc = _run(_pytest_gate_script(**{"needs.changes.outputs.integration_shards": shards}))
    assert proc.returncode == 1, (proc.stdout, proc.stderr)


def test_the_floor_job_is_wired_into_pytest_gate() -> None:
    doc = yaml.safe_load(CI_YML.read_text())
    assert "integration-release-floor" in doc["jobs"]["pytest-gate"]["needs"]
    floor = doc["jobs"]["integration-release-floor"]
    assert floor["needs"] == ["changes", "test-integration-affected"]
    assert "!cancelled()" in floor["if"] and "'[1]'" in floor["if"]
    # The shard upload and the floor's download agree on names, and a re-run can re-upload.
    (upload,) = [s for s in doc["jobs"]["test-integration-affected"]["steps"]
                 if "upload-artifact" in str(s.get("uses", ""))]
    assert upload["with"]["name"] == "integration-shard-${{ matrix.shard }}"
    assert upload["with"]["overwrite"] is True
    assert {"integration-selected.txt", "integration-affected.xml", "integration-all.txt"} <= set(upload["with"]["path"].split())
    (download,) = [s for s in floor["steps"] if "download-artifact" in str(s.get("uses", ""))]
    assert download["with"]["pattern"] == "integration-shard-*" and "merge-multiple" not in download["with"]
    run = next(s["run"] for s in floor["steps"] if "run" in s and "--aggregate" in s["run"])
    assert "--min-executed 1100" in run and "--max-skipped 40" in run


@pytest.mark.parametrize("any_", ["", "maybe"])
def test_fanin_fails_on_unrecognised_selection_flag(any_: str) -> None:
    proc = _run(_pytest_gate_script(**{
        "needs.changes.outputs.integration_any": any_,
    }))
    assert proc.returncode == 1, (proc.stdout, proc.stderr)


# -- the job's collect and run steps, executed verbatim with a stub uv --------


def _job_step(name_prefix: str) -> str:
    doc = yaml.safe_load(CI_YML.read_text())
    steps = doc["jobs"]["test-integration-affected"]["steps"]
    (step,) = [s for s in steps if s.get("name", "").startswith(name_prefix)]
    return step["run"]


def _run_job_step(
    tmp: pathlib.Path, name_prefix: str, *, stub_out: str, stub_rc: int,
    collected: str = "0", files: str = "tests/test_a.py tests/test_b.py", shard: int = 1, of: int = 1,
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    stub = bindir / "uv"
    stub.write_text(f"#!/usr/bin/env bash\ncat <<'OUT'\n{stub_out}\nOUT\nexit {stub_rc}\n")
    stub.chmod(0o755)
    values = {"steps.collect.outputs.collected": collected, "matrix.shard": str(shard), "strategy.job-total": str(of)}
    script = _GH_EXPR.sub(lambda m: values[m.group(1).strip()], _job_step(name_prefix))
    (tmp / "scripts").mkdir(exist_ok=True)
    shutil.copy(REPO_ROOT / "scripts" / "split_integration_files.py", tmp / "scripts" / "split_integration_files.py")
    out = tmp / "gh_output"
    out.write_text("")
    env = dict(
        os.environ,
        PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}",
        GITHUB_OUTPUT=str(out),
        INTEGRATION_FILES=files,
        INTEGRATION_MARK_EXPR="integration",
    )
    proc = subprocess.run(["bash", "-c", script], cwd=tmp, env=env, capture_output=True, text=True)
    outputs = dict(line.split("=", 1) for line in out.read_text().splitlines() if "=" in line)
    return proc, outputs


_COLLECT_OUT = (
    "tests/test_a.py::test_one\ntests/test_b.py::TestX::test_two[p::q]\n"
    "warning: some text with :: in it\n\n2/9 tests collected (7 deselected) in 0.1s"
)


def test_collect_step_counts_node_ids_only(tmp_path: pathlib.Path) -> None:
    proc, out = _run_job_step(tmp_path, "Collect", stub_out=_COLLECT_OUT, stub_rc=0)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out == {"empty": "false", "collected": "2"}
    assert (tmp_path / "integration-selected.txt").read_text().split() == [
        "tests/test_a.py", "tests/test_b.py",
    ]


def test_collect_step_accepts_nothing_matched(tmp_path: pathlib.Path) -> None:
    proc, out = _run_job_step(tmp_path, "Collect", stub_out="no tests ran", stub_rc=5)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out == {"empty": "false", "collected": "0"}


def test_collect_step_fails_on_collection_error(tmp_path: pathlib.Path) -> None:
    proc, _ = _run_job_step(tmp_path, "Collect", stub_out="ImportError", stub_rc=2)
    assert proc.returncode == 1


def test_collect_step_fails_on_empty_selection(tmp_path: pathlib.Path) -> None:
    proc, _ = _run_job_step(tmp_path, "Collect", stub_out="", stub_rc=0, files="")
    assert proc.returncode == 1


def test_collect_step_keeps_this_shards_files_and_counts_only_them(tmp_path: pathlib.Path) -> None:
    """nexus-jh1f2 cut 4: shard k of N runs its own files, and its non-vacuity count is theirs alone."""
    collect = "tests/test_a.py::t1\ntests/test_a.py::t2\ntests/test_b.py::t1\n\n3 tests collected in 0.1s"
    selections, counts = [], []
    for k in (1, 2):
        shard_dir = tmp_path / f"s{k}"
        shard_dir.mkdir()
        proc, out = _run_job_step(shard_dir, "Collect", stub_out=collect, stub_rc=0, shard=k, of=2)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        selections.append((shard_dir / "integration-selected.txt").read_text().split())
        counts.append(int(out["collected"]))
        assert out["empty"] == "false"
    assert sorted(f for s in selections for f in s) == ["tests/test_a.py", "tests/test_b.py"]
    assert sorted(counts) == [1, 2]


def test_collect_step_marks_a_shard_with_no_files_empty(tmp_path: pathlib.Path) -> None:
    proc, out = _run_job_step(tmp_path, "Collect", stub_out="tests/test_a.py::t1\n", stub_rc=0,
                              files="tests/test_a.py", shard=3, of=3)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out == {"empty": "true", "collected": "0"}
    assert (tmp_path / "integration-selected.txt").read_text() == ""


def test_the_run_step_is_skipped_for_an_empty_shard() -> None:
    doc = yaml.safe_load(CI_YML.read_text())
    (step,) = [s for s in doc["jobs"]["test-integration-affected"]["steps"]
               if s.get("name", "").startswith("Run the affected")]
    # nexus-zzbtl.9: a carried shard (release-PR carry) skips this step too.
    assert step.get("if") == "steps.collect.outputs.empty != 'true' && steps.carry.outputs.carried != 'true'"


def _seed_selection(tmp: pathlib.Path) -> None:
    (tmp / "integration-selected.txt").write_text("tests/test_a.py\n")


def test_run_step_rc5_passes_only_when_nothing_was_collected(tmp_path: pathlib.Path) -> None:
    _seed_selection(tmp_path)
    proc, _ = _run_job_step(tmp_path, "Run the affected", stub_out="", stub_rc=5, collected="0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    proc, _ = _run_job_step(tmp_path, "Run the affected", stub_out="", stub_rc=5, collected="3")
    assert proc.returncode == 5


def test_run_step_propagates_failures(tmp_path: pathlib.Path) -> None:
    _seed_selection(tmp_path)
    proc, _ = _run_job_step(tmp_path, "Run the affected", stub_out="", stub_rc=1, collected="3")
    assert proc.returncode == 1
    proc, _ = _run_job_step(tmp_path, "Run the affected", stub_out="", stub_rc=0, collected="3")
    assert proc.returncode == 0



# -- population floor: what pytest collects is what the selector can see ------

#: Floor on tests collected under the job's mark expression. Measured
#: 2026-10-04: 812 tests in 83 files. Set about 10% under, so ordinary churn
#: does not trip it but losing a large part of the family does. Lower it
#: consciously, in the change that removes tests.
COLLECT_FLOOR = 730


@pytest.mark.lint
# The child collects every integration file, and several (test_mcp_server,
# test_integration, test_check_engine_release_floor) probe whether a service is
# reachable at IMPORT time; with none configured each probe constructs the
# resolver's error and swallows it. That is the point of the skipif, and the
# storage-touch guard sees it through the child shim (nexus-j23ni).
@pytest.mark.expects_unresolvable_endpoint
def test_collected_family_meets_floor_and_is_visible_to_the_selector() -> None:
    """The selector's universe must contain every file pytest collects.

    A marker spelling the selector cannot see would drop that file from every
    per-push selection silently. A mark expression that stopped collecting
    would make every push report "nothing to run".
    """
    ci = CI_YML.read_text()
    expr = re.search(r'INTEGRATION_MARK_EXPR: "([^"]+)"', ci).group(1)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-m", expr,
         "--collect-only", "-q", "-p", "no:cacheprovider", "tests"],
        cwd=REPO_ROOT, capture_output=True, text=True,
        env=dict(os.environ, NX_TEST_T2_SUBSTRATE="none"),
    )
    if proc.returncode != 0:
        # The output's tail is pytest's warnings summary; the reason is in its ERROR lines or in a
        # conftest guard's "FAIL:" line (nexus-iox43: the real-config-dir guard, a live lock touch).
        why = [ln for ln in (proc.stdout + proc.stderr).splitlines()
               if re.match(r"(ERROR|E |FAIL|INTERNALERROR)", ln)]
        pytest.fail(f"exit {proc.returncode}\n" + "\n".join(why[:40]) + "\n...\n"
                    + proc.stdout[-500:] + proc.stderr[-1500:])
    ids = [ln for ln in proc.stdout.splitlines() if re.match(r"^[^ ]+\.py::", ln)]
    assert len(ids) >= COLLECT_FLOOR, f"collected {len(ids)}, floor {COLLECT_FLOOR}"
    collected_files = {i.split("::", 1)[0] for i in ids}
    universe = set(sel.select_all(REPO_ROOT)) | set(sel.COVERED_ELSEWHERE)
    assert collected_files <= universe, sorted(collected_files - universe)


# -- nexus-jh1f2 cut 4 review r1: the carve-out counts on a release PR's shard 1 --------------


def _run_carveout(tmp: pathlib.Path, lived: int, keyed: int, pins: int,
                  bundle: int = 19) -> subprocess.CompletedProcess[str]:
    (tmp / "tests" / "e2e" / "lib").mkdir(parents=True, exist_ok=True)
    (tmp / "tests" / "e2e" / "local-service-gate.sh").write_text(
        "LIVED_IN_EXPECTED=98  # note\nKEYED_VOYAGE_EXPECTED=3\nPG_BUNDLE_ARTIFACT_EXPECTED=19\n")
    (tmp / "tests" / "e2e" / "lib" / "mandatory_pins.sh").write_text(
        'MANDATORY_PIN_MARK_EXPR="integration and mandatory_regression_pin"\nMANDATORY_PIN_EXPECTED=4\n')
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    stub = bindir / "uv"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'case "$*" in *lived_in*) n={lived} ;; *keyed_voyage*) n={keyed} ;; *pg_bundle_artifact*) n={bundle} ;; '
        f'*mandatory*) n={pins} ;; *) n=0 ;; esac\n'
        'for i in $(seq 1 "$n"); do echo "tests/test_x.py::t$i"; done\necho "$n tests collected"\n')
    stub.chmod(0o755)
    script = _GH_EXPR.sub(lambda m: {"strategy.job-total": "3", "matrix.shard": "1"}[m.group(1).strip()],
                          _job_step("Carve-out counts"))
    env = dict(os.environ, PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return subprocess.run(["bash", "-c", script], cwd=tmp, env=env, capture_output=True, text=True)


def test_carveout_counts_pass_when_they_match(tmp_path: pathlib.Path) -> None:
    proc = _run_carveout(tmp_path, 98, 3, 4)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize(("lived", "keyed", "pins", "bundle", "named"),
                         [(99, 3, 4, 19, "lived_in"), (98, 2, 4, 19, "keyed_voyage"),
                          (98, 3, 5, 19, "mandatory_regression_pin"), (98, 3, 4, 18, "pg_bundle_artifact")])
def test_carveout_counts_fail_on_any_drift(tmp_path: pathlib.Path, lived: int, keyed: int, pins: int, bundle: int,
                                           named: str) -> None:
    proc = _run_carveout(tmp_path, lived, keyed, pins, bundle)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert f"::error::{named}" in proc.stdout
