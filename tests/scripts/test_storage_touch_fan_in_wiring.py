# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-abcqb; scripts/ci_gate_fan_in.py,tests/_storage_touch_fan_in.py
# class: A
"""nexus-abcqb: the tenant-saving ratchet is called where its verdict can reach CI.

``tests/_storage_touch_fan_in.py`` sums ``provisioned`` over every shard's
``nx-storage-touch-report.json`` and checks the run's total against
``tests/storage_touch_ceiling.toml``. These checks parse ``ci.yml`` and fail when the wiring
rots: the ``test`` shards write the report beside the DDL report and the one per-shard artifact
carries both; ``pytest-gate`` checks out the fan-in and its ceilings and runs it over every
downloaded shard with ``--shards`` equal to the matrix length, after the verdict step and only
when the shards ran. The fan-in step is ``continue-on-error`` exactly while ``[python_unit]
measured_on`` is absent from the ceiling file (the DDL ratchet's arming rule): a ceiling measured
off CI must not be able to turn develop red, and an armed one must not be swallowed. The mutation
cases prove each check is caught, not merely that today's file is consistent.
"""
from __future__ import annotations

import importlib.util
import re
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.lint

REPO = Path(__file__).resolve().parents[2]
CI_YML = REPO / ".github" / "workflows" / "ci.yml"
CEILINGS = REPO / "tests" / "storage_touch_ceiling.toml"

_FAN_IN = "scripts/ci_gate_fan_in.py"
_GATE_STEP = ("      - name: Whole-run gate (DDL/bytes fan-in, storage-touch fan-in, shard collection; every one evaluated)\n"
              "        if: needs.changes.outputs.code == 'true'\n")
_REPORT = "nx-storage-touch-report.json"
_RED_IF = "        if: ${{ failure() && steps.verdict.outcome == 'failure' && needs.changes.outputs.code == 'true' }}\n"
_CHECKOUT_PATHS = ("scripts/ci_gate_fan_in.py", "tests/__init__.py", "tests/_storage_touch_fan_in.py", "tests/storage_touch_ceiling.toml")


def _steps(doc: dict, job: str) -> list[dict]:
    return doc["jobs"][job]["steps"]


def _armed(ceilings_text: str) -> bool:
    marker = tomllib.loads(ceilings_text).get("python_unit", {}).get("measured_on")
    return isinstance(marker, str) and bool(marker.strip())


def red_run_problems(doc: dict, n: int) -> list[str]:
    """nexus-2jomg.2: a red run's storage-touch value is reported by one step that runs only when the verdict step failed,
    reads the reports the red shards uploaded, writes no history and cannot fail the job."""
    problems: list[str] = []
    upload = [s for s in _steps(doc, "test") if str(s.get("with", {}).get("name", "")).startswith("ddl-report-shard-")]
    if len(upload) == 1 and "!cancelled()" not in str(upload[0].get("if", "")):
        problems.append("test: the report upload skips a red shard (no !cancelled()), so a red run has no report to read")
    steps = _steps(doc, "pytest-gate")
    verdict = [s for s in steps if 'echo "pytest-gate: PASS"' in str(s.get("run", ""))]
    if len(verdict) != 1 or verdict[0].get("id") != "verdict":
        problems.append("pytest-gate: the verdict step has no `id: verdict`, so the red-run report cannot tell its failure")
    red = [s for s in steps if "--red-run" in str(s.get("run", ""))]
    if len(red) != 1:
        problems.append(f"pytest-gate: expected one red-run report step (--red-run), found {len(red)}")
        return problems
    step = red[0]
    cond, run = str(step.get("if", "")), str(step["run"])
    for needle in ("failure()", "steps.verdict.outcome == 'failure'", "code == 'true'"):
        if needle not in cond:
            problems.append(f"pytest-gate: the red-run report's condition lacks {needle!r}, so it can run on a green run or one that never ran shards ({cond!r})")
    if step.get("continue-on-error") is not True:
        problems.append("pytest-gate: the red-run report is not continue-on-error: its own failure could change a job that is red already")
    if "--history" in run:
        problems.append("pytest-gate: the red-run report passes --history: a red run's count would enter the trunk's trend")
    m = re.search(r"--shards\s+(\d+)", run)
    if not m or int(m.group(1)) != n:
        problems.append(f"pytest-gate: the red-run report's --shards is {m.group(1) if m else 'missing'} but the matrix has {n} shards")
    if not re.search(r"\bddl-reports\b", run) or "--suite python_unit" not in run:
        problems.append("pytest-gate: the red-run report does not read the downloaded shard reports for --suite python_unit")
    if verdict and steps.index(step) < steps.index(verdict[0]):
        problems.append("pytest-gate: the red-run report runs before the verdict step")
    return problems


def wiring_problems(ci_text: str, ceilings_text: str) -> list[str]:
    doc = yaml.safe_load(ci_text)
    armed = _armed(ceilings_text)
    problems: list[str] = []
    n = len(doc["jobs"]["test"]["strategy"]["matrix"]["shard"])

    runner = [s for s in _steps(doc, "test") if str(s.get("name", "")).startswith("Run tests")]
    if not runner or 'NX_STORAGE_TOUCH_REPORT_DIR="$NX_DDL_REPORT_DIR"' not in str(runner[0].get("run", "")):
        problems.append("test: the 'Run tests' step does not point NX_STORAGE_TOUCH_REPORT_DIR at the DDL report directory")
    # One top-level export (not inside the self-hosted branch, where hosted shards would skip it) and
    # no other mention (an unset or a reassignment after it).
    script = str(runner[0].get("run", "")) if runner else ""
    mentions = [ln for ln in script.splitlines() if "NX_STORAGE_TOUCH_SWEEP" in ln and not ln.lstrip().startswith("#")]
    if mentions != ["export NX_STORAGE_TOUCH_SWEEP=1"]:
        problems.append("test: the 'Run tests' step does not export NX_STORAGE_TOUCH_SWEEP=1 once at its top level, so "
                        f"the shards' whole-run checks are advice only (nexus-ey246): {mentions}")
    uploads = [s for s in _steps(doc, "test") if str(s.get("with", {}).get("name", "")).startswith("ddl-report-shard-")]
    if len(uploads) != 1 or _REPORT not in str(uploads[0]["with"].get("path", "")):
        problems.append(f"test: the per-shard report artifact does not carry {_REPORT}")

    problems += red_run_problems(doc, n)
    gate = [s for s in _steps(doc, "pytest-gate") if _FAN_IN in str(s.get("run", ""))]
    if len(gate) != 1:
        problems.append(f"pytest-gate: expected one storage-touch fan-in step, found {len(gate)}")
        return problems
    step = gate[0]
    run = str(step["run"])
    if not re.search(r"\bddl-reports\b", run) or "--suite python_unit" not in run:
        problems.append("pytest-gate: the fan-in does not read the downloaded shard reports for --suite python_unit")
    m = re.search(r"--shards\s+(\d+)", run)
    if not m or int(m.group(1)) != n:
        problems.append(f"pytest-gate: fan-in --shards is {m.group(1) if m else 'missing'} but the matrix has {n} shards")
    cond = str(step.get("if", ""))
    if "code == 'true'" not in cond:
        problems.append("pytest-gate: the fan-in is not limited to runs whose shards ran (code == 'true')")
    if re.search(r"\b(always|failure|cancelled)\(\)", cond):
        problems.append(f"pytest-gate: the fan-in can run after a failed verdict ({cond!r})")
    steps = _steps(doc, "pytest-gate")
    verdict = [i for i, s in enumerate(steps) if 'echo "pytest-gate: PASS"' in str(s.get("run", ""))]
    if len(verdict) != 1 or steps.index(step) < verdict[0]:
        problems.append("pytest-gate: the fan-in does not run after the one verdict step")
    if armed and step.get("continue-on-error"):
        problems.append("pytest-gate: [python_unit] measured_on is set but the fan-in is continue-on-error: the gate is switched off")
    if not armed and not step.get("continue-on-error"):
        problems.append("pytest-gate: the fan-in is enforced but [python_unit] measured_on is absent: the ceiling was not "
                        "measured on CI, so it could turn develop red on a chas number")
    checkouts = [s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@")]
    sparse = "\n".join(str(s.get("with", {}).get("sparse-checkout", "")) for s in checkouts)
    for path in _CHECKOUT_PATHS:
        if path not in sparse:
            problems.append(f"pytest-gate: the checkout does not bring {path}, so the fan-in cannot run")
    return problems


def test_ci_wires_the_storage_touch_fan_in() -> None:
    assert wiring_problems(CI_YML.read_text(encoding="utf-8"), CEILINGS.read_text(encoding="utf-8")) == []


def test_the_gate_script_runs_the_storage_touch_fan_in_for_the_workflows_suite_and_shards() -> None:
    """The step above is the script; the script must still run the storage-touch fan-in, over the same
    directory, suite and shard count the step names (the other half of the guarantee the old step carried)."""
    spec = importlib.util.spec_from_file_location("ci_gate_fan_in", REPO / "scripts" / "ci_gate_fan_in.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["ci_gate_fan_in"] = module  # the script's dataclass looks its module up here
    spec.loader.exec_module(module)
    doc = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))
    run = str(next(s for s in _steps(doc, "pytest-gate") if _FAN_IN in str(s.get("run", "")))["run"])
    # the arguments around the one `${{ ... }}` expression (the --bytes-advisory switch): before it, and after its closing braces
    tail = run.split("ci_gate_fan_in.py", 1)[1]
    args = module.parse_args(tail.split("${{", 1)[0].split() + tail.rsplit("}}", 1)[1].split())
    touch = [c for c in module.build_checks(args) if "tests._storage_touch_fan_in" in c.argv]
    assert len(touch) == 1, [c.name for c in module.build_checks(args)]
    # the history and summary flags (RDR-258 Phase 1) ride after the arguments the step has always passed
    assert touch[0].argv[3:8] == [args.reports_dir, "--suite", "python_unit", "--shards", str(args.shards)], touch[0].argv
    assert touch[0].argv[8:] == ["--history", args.storage_touch_history, "--summary", args.storage_touch_summary], touch[0].argv


def test_an_armed_ceiling_is_a_number() -> None:
    section = tomllib.loads(CEILINGS.read_text(encoding="utf-8"))["python_unit"]
    if _armed(CEILINGS.read_text(encoding="utf-8")):
        assert isinstance(section["provisioned_tests"], int), section


@pytest.mark.parametrize(
    ("old", "new", "expect"),
    [
        ('export NX_STORAGE_TOUCH_REPORT_DIR="$NX_DDL_REPORT_DIR"', "echo no-dir", "NX_STORAGE_TOUCH_REPORT_DIR"),
        ("          export NX_STORAGE_TOUCH_SWEEP=1\n", "          # export NX_STORAGE_TOUCH_SWEEP=1\n",
         "does not export NX_STORAGE_TOUCH_SWEEP=1"),
        ("          export NX_STORAGE_TOUCH_SWEEP=1\n", "          export NX_STORAGE_TOUCH_SWEEP=0\n",
         "does not export NX_STORAGE_TOUCH_SWEEP=1"),
        ("          export NX_STORAGE_TOUCH_SWEEP=1\n",
         "          export NX_STORAGE_TOUCH_SWEEP=1\n          unset NX_STORAGE_TOUCH_SWEEP\n",
         "does not export NX_STORAGE_TOUCH_SWEEP=1"),
        ("          export NX_STORAGE_TOUCH_SWEEP=1\n          if [ \"${{ runner.environment }}\" = \"self-hosted\" ]; then\n",
         "          if [ \"${{ runner.environment }}\" = \"self-hosted\" ]; then\n            export NX_STORAGE_TOUCH_SWEEP=1\n",
         "does not export NX_STORAGE_TOUCH_SWEEP=1"),
        ("${{ runner.temp }}/ddl-report/nx-storage-touch-report.json", "${{ runner.temp }}/ddl-report/other.json",
         "does not carry nx-storage-touch-report.json"),
        ("python3 scripts/ci_gate_fan_in.py", "python3 scripts/ci_gate_other.py", "found 0"),
        ("--reports-dir ddl-reports --suite python_unit --shards 6",
         "--reports-dir ddl-reports --suite python_unit --shards 5", "but the matrix has"),
        ("--reports-dir ddl-reports --suite python_unit", "--reports-dir elsewhere --suite python_unit", "does not read the downloaded"),
        ("--reports-dir ddl-reports --suite python_unit", "--reports-dir ddl-reports --suite docs_readers", "for --suite python_unit"),
        ("            tests/_storage_touch_fan_in.py\n", "", "does not bring tests/_storage_touch_fan_in.py"),
        ("            scripts/ci_gate_fan_in.py\n", "", "does not bring scripts/ci_gate_fan_in.py"),
        ("        id: verdict\n", "", "no `id: verdict`"),
        (_RED_IF, "        if: ${{ needs.changes.outputs.code == 'true' }}\n", "can run on a green run"),
        (_RED_IF, "        if: ${{ failure() && needs.changes.outputs.code == 'true' }}\n", "steps.verdict.outcome == 'failure'"),
        ("        continue-on-error: true\n        run: python3 -m tests._storage_touch_fan_in", "        run: python3 -m tests._storage_touch_fan_in",
         "red-run report is not continue-on-error"),
        ("--shards 6 --red-run --summary", "--shards 6 --red-run --history storage-touch-history/history.json --summary", "passes --history"),
        ("--shards 6 --red-run --summary", "--shards 5 --red-run --summary", "red-run report's --shards is 5"),
        ("python3 -m tests._storage_touch_fan_in ddl-reports --suite python_unit --shards 6 --red-run",
         "python3 -m tests._storage_touch_fan_in ddl-reports --suite python_unit --shards 6", "expected one red-run report step"),
        ("        if: ${{ !cancelled() && matrix.python-version == '3.12' }}\n", "        if: success() && matrix.python-version == '3.12'\n",
         "skips a red shard"),
        (_GATE_STEP, _GATE_STEP.replace("if: needs.changes.outputs.code == 'true'", "if: always()"),
         "not limited to runs whose shards ran"),
        (_GATE_STEP, _GATE_STEP.replace("if: needs.changes.outputs.code == 'true'", "if: always() && needs.changes.outputs.code == 'true'"),
         "after a failed verdict"),
    ],
)
def test_each_rot_is_caught(old: str, new: str, expect: str) -> None:
    text = CI_YML.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    problems = wiring_problems(text.replace(old, new), CEILINGS.read_text(encoding="utf-8"))
    assert any(expect in p for p in problems), problems


def test_arming_and_continue_on_error_move_together() -> None:
    text = CI_YML.read_text(encoding="utf-8")
    ceilings = CEILINGS.read_text(encoding="utf-8")
    armed = _armed(ceilings)
    flipped = (ceilings.replace("measured_on", "# measured_on") if armed
               else ceilings.replace("[python_unit]\n", '[python_unit]\nmeasured_on = "test"\n', 1))
    assert _armed(flipped) is not armed
    assert any("continue-on-error" in p or "measured_on" in p for p in wiring_problems(text, flipped))


def test_a_fan_in_moved_before_the_verdict_is_caught() -> None:
    doc = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))
    steps = doc["jobs"]["pytest-gate"]["steps"]
    fan_in = next(s for s in steps if _FAN_IN in str(s.get("run", "")))
    steps.remove(fan_in)
    steps.insert(0, fan_in)
    problems = wiring_problems(yaml.safe_dump(doc), CEILINGS.read_text(encoding="utf-8"))
    assert any("after the one verdict step" in p for p in problems), problems
