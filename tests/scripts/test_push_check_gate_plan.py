# SPDX-License-Identifier: AGPL-3.0-or-later
"""The push gate's printed proof recipes and per-check time limits (nexus-zzbtl).

A printed recipe and the rule that accepts its output are two texts that drift apart: the docs-readers recipe gained ``-n auto`` and
the stress recipe names flags only ``stress_new_tests.py`` knows. Each recipe is therefore read back here the way the shell would
read it, its pytest or stress command is made into the status file a run of it leaves, and the gate's own acceptance is asked about
that file. The per-check limit is pinned the same way: a check that carries its own limit gets it, the others keep the default.
``--plan`` end to end is ``test_git_push_develop_sh_plan.py``.
"""
from __future__ import annotations

import io
import shlex
import subprocess

import pytest

import _push_check_stress as stress_leg
import push_check_gate as gate
import stress_new_tests as stress

TIP = "a" * 40
TREE = "t" * 40
DOCS_FILES = ["tests/test_a.py", "tests/test_b.py"]


def _files(leg: str) -> list[str]:
    return DOCS_FILES if leg == "docs-readers" else list(gate.WRITE_SEAM_TESTS)


def _pytest_command(leg: str) -> list[str]:
    """The argv the printed step (c) hands to watched_pytest.py: everything after its own ``--``, as the shell splits it, which
    is what ``watched_pytest.py`` records as the proof's ``command``."""
    steps = gate.proof_steps(leg, _files(leg), TIP)
    assert len(steps) == 3, steps
    words = shlex.split(steps[2][1])
    assert words[words.index("scripts/watched_pytest.py") - 1] in ("python3", "env"), words
    status = words[words.index("--status") + 1]
    assert status == {"docs-readers": "docs.json", "write-seam": "seam.json"}[leg], "the --status file is the one the re-push line passes"
    return words[words.index("--", words.index("--status")) + 1:]


def _status(leg: str) -> dict:
    """What watched_pytest.py leaves for a green run of the printed command on the tip's tree: the command with the ``-v`` and the
    ``-o faulthandler_timeout`` it appends, the tree, a clean checkout, a pytest summary above the leg's floor."""
    summary = "1600 passed in 100.0s" if leg == "docs-readers" else "8 passed in 90.0s"
    return {"state": "passed", "exit_code": 0, "command": [*_pytest_command(leg), "-v", "-o", "faulthandler_timeout=180"], "tree": TREE,
            "tree_dirty": False, "summary": summary}


# ── the printed recipe and its acceptance ────────────────────────────────────

def test_the_docs_readers_recipe_runs_the_selection_in_parallel() -> None:
    command = _pytest_command("docs-readers")
    assert command[:5] == ["uv", "run", "pytest", "-n", "auto"], "-n auto goes straight after `uv run pytest`"
    assert command.count("-n") == 1


def test_the_write_seam_recipe_stays_serial() -> None:
    assert "-n" not in _pytest_command("write-seam"), "the seam boots one engine: parallel workers would each boot theirs"


@pytest.mark.parametrize("leg", ["docs-readers", "write-seam"])
def test_a_green_run_of_the_printed_recipe_is_accepted_for_the_tip_s_tree(leg: str) -> None:
    assert gate.proof_problem(_status(leg), leg, TREE, _files(leg)) is None


@pytest.mark.parametrize("leg", ["docs-readers", "write-seam"])
def test_the_printed_recipe_passes_the_same_rules_a_status_file_is_held_to(leg: str) -> None:
    """The recipe, filled in, is a whole-leg run: no narrowing option, exactly one -m, -o addopts= and nothing that swaps the
    configuration. The acceptance names each of these, so a flag added to the recipe that it refuses fails here."""
    args = gate._pytest_args(_pytest_command(leg))
    assert gate._narrowing(args) is None and gate._config_problem(args) is None
    assert [a for a in args if a.startswith("-m")] == ["-m"] and "addopts=" in args


def test_the_recipe_text_is_the_three_steps_the_proof_commands_text_prints() -> None:
    for leg in ("docs-readers", "write-seam"):
        text = gate.proof_commands(leg, _files(leg), TIP)
        for _where, command, _note in gate.proof_steps(leg, _files(leg), TIP):
            assert command in text, f"{leg}: proof_commands and proof_steps are one recipe"


def test_the_stress_recipe_names_only_flags_the_script_takes_and_none_that_would_lower_its_floors() -> None:
    steps = stress_leg.produce_commands("origin/develop", TIP)
    words = shlex.split(steps[2].split("#")[0])
    run = words[words.index("--") + 1:]
    assert run[:4] == ["uv", "run", "python", "scripts/stress_new_tests.py"], run
    args = run[4:]
    assert not {"--runs", "--burners", "--max-minutes", "--allow-dirty", "--allow-non-linux", "--strip-tool"} & set(args), args
    proof_name = args[args.index("--proof") + 1]
    assert proof_name == stress_leg.PROOF_NAME, "the re-push line passes the file the recipe writes"
    # The script's own parser accepts the printed arguments (an unknown flag exits 2 from argparse before anything else; a host
    # that is not Linux is the script's next answer, returned and not raised).
    out = io.StringIO()
    assert stress.main(args, platform="darwin", stdout=out) == 2 and "not Linux" in out.getvalue()


def test_a_stress_proof_with_the_defaults_the_recipe_leaves_is_accepted() -> None:
    """The recipe passes no --runs or --burners, so a run of it makes the script's defaults, and those are the floors."""
    per_file = {"tests/test_z.py": {"mode": "stress", "runs_made": stress.DEFAULT_RUNS, "executed": stress.DEFAULT_RUNS, "integration": 0, "marks": []}}
    proof = {"kind": stress.PROOF_KIND, "state": "passed", "platform": "linux", "substrate": "default", "tree": TREE, "tree_dirty": False,
             "runs": stress.DEFAULT_RUNS, "runs_made": stress.DEFAULT_RUNS, "burners": stress.DEFAULT_BURNERS, "fence": stress.FENCE_MODE,
             "failures": 0, "files": ["tests/test_z.py"], "per_file": per_file, "ci_shape": {"state": "skipped"}}
    assert stress.proof_problem(proof, TREE, ["tests/test_z.py"]) is None


# ── a check's own time limit ─────────────────────────────────────────────────

def test_every_check_keeps_the_default_limit_of_300() -> None:
    """tests/scripts/test_cloud_leg.py boots no engine and runs in 22 to 25 s warm. Its 600 s stopgap is gone: the long runs came from an
    unbounded ``ps`` wait in tests/conftest.py, which another commit bounds. The class-A report is no check of the gate (it is a detached job)."""
    assert gate.DEFAULT_CHECK_TIMEOUT_S == 300
    assert {n: s.timeout_s for n, s in gate.SPECS.items() if s.timeout_s} == {}


def test_a_check_with_its_own_limit_gets_it_and_the_others_keep_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NX_PUSH_CHECK_TIMEOUT_S", raising=False)
    assert gate.check_timeout_s() == 300
    assert gate.check_timeout_s(gate.SPECS["cloud-leg"]) == 300
    assert gate.check_timeout_s(gate.SPECS["plugin-ledger"]) == 300 and gate.check_timeout_s(gate.SPECS["file-size"]) == 300


def test_the_environment_limit_still_overrides_every_check_the_cloud_leg_included(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NX_PUSH_CHECK_TIMEOUT_S", "7")
    assert gate.check_timeout_s() == 7 and gate.check_timeout_s(gate.SPECS["cloud-leg"]) == 7


def test_run_check_hands_the_spec_s_limit_to_the_child(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """The limit that reaches the child process is the spec's, and the message of a check stopped at it names that number."""
    monkeypatch.delenv("NX_PUSH_CHECK_TIMEOUT_S", raising=False)
    seen: dict[str, int | None] = {}

    def fake_child(command, cwd, env, timeout=None):  # noqa: ANN001 -- the signature of push_check_gate._run_child
        seen[command[-1]] = timeout
        raise subprocess.TimeoutExpired(command, timeout or 300)

    monkeypatch.setattr(gate, "_run_child", fake_child)
    for name in ("cloud-leg", "plugin-ledger"):
        spec = gate.SPECS[name]
        for needed in spec.needs:
            (tmp_path / needed).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / needed).write_text("")
    cloud = gate.run_check(gate.SPECS["cloud-leg"], tmp_path, ["python"], ["python", "-m"])
    other = gate.run_check(gate.SPECS["plugin-ledger"], tmp_path, ["python"], ["python", "-m"])
    assert seen == {"tests/scripts/test_cloud_leg.py": 300, "tests/test_plugin_release_drift_ledger.py": 300}, seen
    assert "ran past 300s" in cloud.detail and "ran past 300s" in other.detail


def test_the_gate_and_the_stress_report_name_the_same_plan_command() -> None:
    assert gate.PLAN_COMMAND == stress_leg.PLAN_COMMAND == "scripts/git-push-develop.sh --plan"


# ── a check close to its limit is noted ──────────────────────────────────────

def test_a_check_above_seventy_percent_of_its_limit_is_noted_with_its_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NX_PUSH_CHECK_TIMEOUT_S", raising=False)
    cloud, other = gate.SPECS["cloud-leg"], gate.SPECS["file-size"]
    assert gate.limit_note("cloud-leg", cloud, 210.0) == ""                         # exactly 70% of 300: not above it
    note = gate.limit_note("cloud-leg", cloud, 211.0)
    assert note.startswith("cloud-leg took 211s of its 300s limit (70%)") and "slower or busier box" in note
    assert gate.limit_note("file-size", other, 210.0) == "" and "file-size took 211s of its 300s limit" in gate.limit_note("file-size", other, 211.0)
    assert gate.limit_note("file-size", other, 2.0) == ""


def test_the_note_uses_the_environment_limit_when_one_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NX_PUSH_CHECK_TIMEOUT_S", "100")
    assert "of its 100s limit" in gate.limit_note("cloud-leg", gate.SPECS["cloud-leg"], 71.0)
    assert gate.limit_note("cloud-leg", gate.SPECS["cloud-leg"], 70.0) == ""
