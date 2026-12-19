# SPDX-License-Identifier: AGPL-3.0-or-later
"""The class-A report's library and the gate changes that came with it (nexus-zzbtl).

``scripts/_push_check_class_a.py`` selects the class_a test files a push's diff reaches (``select_affected_tests``), reads the ``--require``
floors of ci.yml's ``test-class-a-report`` step, builds the ``scripts/class_a_report.py`` command and marks each ``CLASS_A_ITEM`` line
``[in a file you changed]`` or ``[in a file you did not change]``. The detached job that runs it after PUSH_OK is ``tests/scripts/test_class_a_bg.py``'s subject.
Here too: the push gate's timeout tail and unbuffered, faulthandler pytest children, and the proof-recipe module split out of the gate.
"""
from __future__ import annotations

import io
import os
import re
import shlex
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import pytest
import yaml

import _push_check_class_a as leg
import _push_check_plan as plan_mod
import _push_proof_recipe as recipe
import push_check_gate as gate

REPO_ROOT = Path(__file__).resolve().parents[2]
BASE = "refs/remotes/origin/develop"

import importlib.util

_NAME = "_git_push_develop_checks_helpers"
if _NAME not in sys.modules:
    _spec = importlib.util.spec_from_file_location(_NAME, Path(__file__).with_name("test_git_push_develop_sh_checks.py"))
    assert _spec and _spec.loader
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_NAME] = _mod
    _spec.loader.exec_module(_mod)
_h = sys.modules[_NAME]
repos, fake_nx, armed = _h.repos, _h.fake_nx, _h.armed
_commit_paths, _push = _h._commit_paths, _h._push


PROBE_FAILS = textwrap.dedent('''\
    import pytest

    pytestmark = [pytest.mark.lint, pytest.mark.class_a]


    def test_offenders():
        raise AssertionError("2 offenders\\nCLASS_A_ITEM mod_a.py:1\\tpatches os\\nCLASS_A_ITEM mod_b.py:2\\tpatches os")
    ''')
PROBE_PASSES = textwrap.dedent('''\
    import pytest

    pytestmark = [pytest.mark.lint, pytest.mark.class_a]


    @pytest.mark.parametrize("i", range(2))
    def test_clean(i):
        assert i >= 0
    ''')
PLAIN = "def test_plain():\n    assert True\n"

#: ci.yml's test-class-a-report step in the shape the real one has: comments (one naming `--require <node id prefix>=N`), a
#: `\`-continued run block, floors on separate lines, then the next job.
def _ci_yml(floors: tuple[tuple[str, int], ...]) -> str:
    lines = "".join(f'            --require "{prefix}={n}" \\\n' for prefix, n in floors)
    return ("jobs:\n  lint:\n    steps:\n      - run: uvx ruff@0.0.1 check src/\n"
            "  test-class-a-report:\n    name: class-A report\n    steps:\n      - name: Report\n"
            "        # Each check's floor is a `--require <node id prefix>=N` line (a comment, never a floor).\n"
            "        run: |\n          set -euo pipefail\n          uv run python scripts/class_a_report.py \\\n"
            f"{lines}            --min-tests 1 \\\n            --items-out class-a-items.json \\\n"
            "            -- uv run pytest -m class_a -q -p no:cacheprovider\n"
            "  other-job:\n    steps:\n      - run: uv run python scripts/class_a_report.py --require tests/not_this=9 -- true\n")


FLOORS = (("tests/test_probe_a", 1), ("tests/test_probe_b", 2))


def _tree(tmp_path: Path, floors: tuple[tuple[str, int], ...] = FLOORS) -> Path:
    tree = tmp_path / "tip"
    for rel, text in {
        "scripts/class_a_report.py": (REPO_ROOT / "scripts" / "class_a_report.py").read_text(encoding="utf-8"),
        ".github/workflows/ci.yml": _ci_yml(floors),
        "tests/test_probe_a.py": PROBE_FAILS,
        "tests/test_probe_b.py": PROBE_PASSES,
        "tests/test_plain.py": PLAIN,
        "README.md": "words\n",
    }.items():
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text(text, encoding="utf-8")
    return tree


def _reached(tree: Path, changed: list[str]) -> list[str]:
    return leg.reached(tree.parent / "no-such-repo", BASE, tree, set(changed))


# ── what is reached ─────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_changed_test_without_the_class_a_mark_reaches_nothing(tmp_path: Path) -> None:
    assert _reached(_tree(tmp_path), ["tests/test_plain.py", "README.md"]) == []


def test_the_class_a_files_among_the_selected_paths_are_reached_and_a_docstring_mention_is_not_a_mark(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    (tree / "tests" / "test_mentions.py").write_text('"""Says pytest.mark.class_a in a sentence."""\n\ndef test_x():\n    assert True\n', encoding="utf-8")
    assert _reached(tree, ["tests/test_probe_a.py", "tests/test_probe_b.py", "tests/test_mentions.py", "tests/test_plain.py"]) == [
        "tests/test_probe_a.py", "tests/test_probe_b.py"]


@pytest.mark.parametrize(("source", "marked"), [
    ("import pytest\npytestmark = pytest.mark.class_a\n", True),
    ("import pytest\npytestmark = [pytest.mark.lint, pytest.mark.class_a]\n", True),
    ("import pytest\n@pytest.mark.class_a\ndef test_x():\n    pass\n", True),
    ("import pytest\nclass TestX:\n    @pytest.mark.lint\n    @pytest.mark.class_a\n    def test_x(self):\n        pass\n", True),
    ("import pytest\nparam = pytest.param(1, marks=pytest.mark.class_a)\n", True),
    ('"""pytest.mark.class_a"""\nx = "class_a"\n', False),
    ("import pytest\n@pytest.mark.lint\ndef test_x():\n    pass\n", False),
    ("def broken(:\n", False),
], ids=["module", "list", "decorator", "class-method", "param", "text-only", "lint-only", "syntax-error"])
def test_the_marker_is_found_as_pytest_finds_it(source: str, marked: bool) -> None:
    assert leg.has_class_a_mark(source) is marked


def test_a_run_everything_change_reaches_every_class_a_file(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    (tree / "tests" / "conftest.py").write_text("", encoding="utf-8")
    got = _reached(tree, ["tests/conftest.py"])
    assert got == ["tests/test_probe_a.py", "tests/test_probe_b.py"]


# ── what is said about an item ──────────────────────────────────────────────────────────────────────────────────────────────

def test_an_item_is_marked_in_your_diff_when_its_file_is_in_the_outbound_paths_and_already_at_base_when_it_is_not() -> None:
    items = ["CLASS_A_ITEM test_probe_a mod_a.py:1\tpatches os", "CLASS_A_ITEM test_probe_a mod_b.py:2\tpatches os", "CLASS_A_ITEM chk tests/x.py::TestX::t"]
    assert leg.marked_items(items, {"mod_b.py", "tests/x.py"}) == [
        "CLASS_A_ITEM test_probe_a mod_a.py:1\tpatches os  [in a file you did not change]", "CLASS_A_ITEM test_probe_a mod_b.py:2\tpatches os  [in a file you changed]",
        "CLASS_A_ITEM chk tests/x.py::TestX::t  [in a file you changed]"]


def test_the_label_is_path_based_and_says_so_in_its_wording() -> None:
    assert leg.IN_DIFF == "[in a file you changed]" and leg.AT_BASE == "[in a file you did not change]"
    assert leg.changed_file_item("CLASS_A_ITEM chk mod.py:3\tx", {"mod.py"}) and not leg.changed_file_item("CLASS_A_ITEM chk mod.py:3\tx", {"other.py"})


def test_an_item_that_is_a_node_id_is_in_a_changed_file_when_its_failure_text_names_a_changed_path_as_an_exact_token() -> None:
    item = "CLASS_A_ITEM test_tmp_root tests/test_tmp_root.py::TestX::test_every_override"
    node = "tests/test_tmp_root.py::TestX::test_every_override"
    texts = {node: "a TMPDIR override outside the helper:   tests/scripts/test_class_a_bg.py:117 (nx)"}
    assert leg.changed_file_item(item, {"tests/scripts/test_class_a_bg.py"}, texts), "the offender the failure names is a file the push changed"
    assert not leg.changed_file_item(item, {"tests/scripts/test_class_a_bg.py"}), "without the failure text the node id's own file decides"
    assert not leg.changed_file_item(item, {"tests/scripts/test_class_a"}, texts), "a prefix of a name is not the name"
    assert not leg.changed_file_item(item, {"scripts/test_class_a_bg.py"}, texts), "nor is a suffix of a path"
    assert not leg.changed_file_item(item, {"tests/scripts/test_class_a_bg.py.bak"}, texts)
    assert leg.changed_file_item(item, {"tests/test_tmp_root.py"}, texts), "the node id's own file, when changed, still counts"
    line, changed = leg.count_line([item], 1, {"tests/scripts/test_class_a_bg.py"}, "", texts)
    assert changed == 1 and "changed=1" in line
    assert leg.marked_items([item], {"tests/scripts/test_class_a_bg.py"}, texts) == [f"{item}  [in a file you changed]"]


def _run_reporter(tmp_path: Path, test_source: str) -> subprocess.CompletedProcess:
    probe = tmp_path / "test_planted.py"
    probe.write_text(test_source)
    return subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "class_a_report.py"), "--name", "t", "--min-tests", "1", "--", sys.executable, "-m", "pytest",
                           "-p", "no:cacheprovider", "-o", "addopts=", "-m", "class_a", "-q", str(probe)], capture_output=True, text=True, cwd=tmp_path, check=False,
                          env={**os.environ, "NX_TEST_T2_SUBSTRATE": "none"})      # the child needs no engine, so it reads no build lease


def test_the_reporter_prints_each_failing_tests_text_and_path_tokens_on_one_line_after_a_block_marker(tmp_path: Path) -> None:
    done = _run_reporter(tmp_path, 'import pytest\n\n@pytest.mark.class_a\ndef test_bare():\n    assert False, "offenders:\\n  docs/a.md:3 (bad)\\n  docs/b.md:9 (bad)"\n')
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    block = [i for i, ln in enumerate(lines) if ln.startswith(leg.FAIL_BLOCK_PREFIX)]
    assert len(block) == 1 and lines[block[0]] == f"{leg.FAIL_BLOCK_PREFIX}1"
    fail = [ln for ln in lines if ln.startswith(leg.FAIL_PREFIX)]
    assert len(fail) == 1 and lines.index(fail[0]) == block[0] + 1 and fail[0].count("\t") == 2
    node, text, tokens = fail[0][len(leg.FAIL_PREFIX):].split("\t")
    assert node.endswith("test_planted.py::test_bare") and "docs/a.md:3 (bad) docs/b.md:9 (bad)" in text
    assert tokens.split() == ["docs/a.md", "docs/b.md"] or {"docs/a.md", "docs/b.md"} <= set(tokens.split())
    assert leg.fail_texts(done.stdout) == {node: tokens}


def test_a_path_past_the_clip_is_still_found_and_tabs_newlines_and_control_characters_cannot_break_the_line(tmp_path: Path) -> None:
    source = ('import pytest\n\n@pytest.mark.class_a\ndef test_long():\n'
              '    assert False, "offenders:\\n" + "padding words " * 400 + "\\t\\x00\\x1b[31m\\r\\n  tests/late.py:7 (bad)\\x07"\n')
    done = _run_reporter(tmp_path, source)
    assert done.returncode == 0, done.stdout + done.stderr
    (fail,) = [ln for ln in done.stdout.splitlines() if ln.startswith(leg.FAIL_PREFIX)]
    assert fail.count("\t") == 2 and not any(ord(c) < 32 and c != "\t" for c in fail) and "\x7f" not in fail
    node, text, tokens = fail[len(leg.FAIL_PREFIX):].split("\t")
    assert len(text) <= 4000 and "tests/late.py" not in text, "the human text is clipped before the late path"
    assert "tests/late.py" in tokens.split(), "the tokens read the whole text"
    item = f"CLASS_A_ITEM test_planted {node}"
    assert leg.changed_file_item(item, {"tests/late.py"}, leg.fail_texts(done.stdout))
    assert not leg.changed_file_item(item, {"tests/other.py"}, leg.fail_texts(done.stdout))


def test_a_failing_tests_own_output_cannot_inject_a_failure_line() -> None:
    real = f"{leg.FAIL_PREFIX}tests/t.py::test_real\tthe real text\tdocs/real.md"
    out = "\n".join([
        f"{leg.FAIL_PREFIX}tests/t.py::test_fake\tinjected\ttests/inj.py",           # the test's own output, before the block
        f"{leg.FAIL_BLOCK_PREFIX}1",                                                  # a forged block marker in the test's output
        f"{leg.FAIL_PREFIX}tests/t.py::test_fake2\tinjected\ttests/inj2.py",
        "class-A report [t]: 0 passed, 1 failed, 0 skipped",
        "CLASS_A_ITEM t tests/t.py::test_real",
        f"{leg.FAIL_BLOCK_PREFIX}1", real,
        f"{leg.FAIL_PREFIX}tests/t.py::test_after\tafter the block\ttests/after.py",    # nothing the reporter wrote follows its block, but if it did it is not counted
    ])
    assert leg.fail_texts(out) == {"tests/t.py::test_real": "docs/real.md"}
    assert leg.fail_texts(f"{leg.FAIL_PREFIX}tests/t.py::x\tt\tp") == {}, "no block, nothing"
    assert leg.fail_texts(f"{leg.FAIL_BLOCK_PREFIX}many\n{real}") == {}
    assert leg.fail_texts(f"{leg.FAIL_BLOCK_PREFIX}1\n{leg.FAIL_PREFIX}old\tonly two fields") == {"old": "only two fields"}, "an older two-field line still reads"


def test_the_count_line_names_the_counts_and_up_to_three_ids_in_the_diff_first() -> None:
    line, in_diff = leg.count_line(["CLASS_A_ITEM c mod_a.py:1\td", "CLASS_A_ITEM c mod_b.py:2\td"], 1, {"mod_b.py"}, "no-floors")
    assert (line, in_diff) == (f"{leg.COUNT_TOKEN} items=2 changed=1 files=1 ids=mod_b.py:2,mod_a.py:1 note=no-floors", 1)


def test_the_count_line_holds_three_ids_at_most_each_cut_and_a_node_id_item_names_its_file() -> None:
    items = [f"CLASS_A_ITEM chk tests/sub/test_{i}.py::TestX::{'t' * 80}{i}\tdetail" for i in range(5)]
    line, in_diff = leg.count_line(items, 7, {"tests/sub/test_4.py"})
    assert in_diff == 1 and line.startswith(f"{leg.COUNT_TOKEN} items=5 changed=1 files=7 ids=tests/sub/test_4.py::TestX::")
    ids = line.split("ids=", 1)[1].split(",")
    assert len(ids) == 3 and all(len(i) <= leg.MAX_ID_CHARS for i in ids) and len(line.split("ids=", 1)[1]) <= leg.MAX_IDS_CHARS


# ── the floors and the command ──────────────────────────────────────────────────────────────────────────────────────────────

def test_floors_keep_a_prefix_only_for_a_file_exactly_in_the_run() -> None:
    floors = [("tests/test_a", 5), ("tests/test_b::Cls::test_x", 1), ("tests/sub/test_c", 2), ("tests/scripts/", 1)]
    assert leg.floors_for(floors, ["tests/test_b.py"]) == [("tests/test_b::Cls::test_x", 1)]
    assert leg.floors_for(floors, ["tests/test_a.py", "tests/sub/test_c.py"]) == [("tests/test_a", 5), ("tests/sub/test_c", 2)]
    assert leg.floors_for(floors, ["tests/scripts/test_q.py"]) == [("tests/scripts/", 1)]
    assert leg.floors_for(floors, []) == []
    # A sibling whose name starts with a floor's file is not that file: `test_llm_backend` and `test_llm_backend_contract` were the collision.
    siblings = [("tests/test_llm_backend::TestProbeSites::test_x", 1), ("tests/test_mode_report", 3)]
    assert leg.floors_for(siblings, ["tests/test_llm_backend_contract.py", "tests/test_mode_report_mode.py"]) == []
    assert leg.floors_for(siblings, ["tests/test_llm_backend.py"]) == [siblings[0]]


def test_floors_read_from_the_real_ci_yml_are_the_real_require_values_and_not_empty() -> None:
    got = leg.floors(REPO_ROOT)
    doc = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    step = next(s for s in doc["jobs"][leg.JOB]["steps"] if "class_a_report.py" in s.get("run", ""))
    flat = " ".join(step["run"].replace("\\\n", " ").split()).split(" -- ", 1)[0]
    expect = [(v.strip('"').rpartition("=")[0], int(v.strip('"').rpartition("=")[2])) for v in re.findall(r'--require\s+("[^"]+"|\S+)', flat)]
    assert got == expect and len(got) >= 20, got
    assert ("tests/test_docs_reference_rot", 5) in got and ("tests/test_module_seam", 2) in got


def test_a_report_job_with_no_reporter_does_not_borrow_the_reporter_of_the_job_after_it(tmp_path: Path) -> None:
    tree = tmp_path / "t"
    (tree / ".github" / "workflows").mkdir(parents=True)
    ci = tree / ".github" / "workflows" / "ci.yml"
    ci.write_text("jobs:\n  test-class-a-report:\n    steps:\n      - run: echo nothing here\n"
                  "  next-job:\n    steps:\n      - run: uv run python scripts/class_a_report.py --require tests/x=1 -- true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="does not call"):
        leg.floors(tree)
    ci.write_text("jobs:\n  test-class-a-report:\n    steps:\n      - run: echo first step has none\n      - run: |\n"
                  "          uv run python scripts/class_a_report.py \\\n            --require tests/y=2 \\\n            -- true\n"
                  "  next-job:\n    steps:\n      - run: uv run python scripts/class_a_report.py --require tests/x=1 -- true\n", encoding="utf-8")
    assert leg.floors(tree) == [("tests/y", 2)]
    ci.write_text("jobs:\n  test-class-a-report:\n    steps:\n      - run: uv run python scripts/class_a_report.py --require tests/z=0 -- true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not PREFIX=N"):
        leg.floors(tree)


def test_the_command_is_serial_carries_the_floors_and_is_what_the_reproduce_line_names() -> None:
    files = ["tests/test_probe_a.py", "tests/test_probe_b.py"]
    kept = [("tests/test_probe_a", 1), ("tests/test_probe_b", 2)]
    command = leg.command([sys.executable], gate.PYTEST_BASE, files, kept)
    assert "-n" not in command and "--numprocesses" not in command and not any("xdist" in c for c in command), "a parallel pytest run is heavy: serial only"
    assert command[:2] == [sys.executable, "scripts/class_a_report.py"] and command[command.index("--min-tests") + 1] == "1"
    assert command[command.index("--name") + 1] == "class-A (push)" and [command[i + 1] for i, a in enumerate(command) if a == "--require"] == ["tests/test_probe_a=1", "tests/test_probe_b=2"]
    assert command[command.index("--") + 1:] == [sys.executable, *gate.PYTEST_BASE, "-m", "class_a", *files]
    assert "faulthandler_timeout=120" in command and "addopts=" in command
    reproduce = leg.reproduce(gate.PYTEST_BASE, files, kept)
    assert reproduce.startswith("NX_TEST_T2_SUBSTRATE=none ") and shlex.split(reproduce.split(" ", 1)[1]) == leg.command(["uv", "run", "python"], gate.PYTEST_BASE, files, kept)


# ── --plan and the gate ─────────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_gate_has_no_class_a_check_and_the_plan_names_the_detached_job_only_where_it_would_arm(armed, fake_nx) -> None:
    assert "class-a" not in gate.SPECS and "class-a" not in gate.ORDER and "class-a" not in gate.SKIPPABLE
    _origin, work = armed
    _commit_paths(work, "a doc", {"docs/notes.md": "words\n"})
    unarmed = _push(work, fake_nx, "--plan")
    assert unarmed.returncode == 0 and "PUSH_PLAN class-a" not in unarmed.stdout, "the remote has no scripts/class_a_report.py: the push starts no job"
    _commit_paths(work, "the reporter", {"scripts/class_a_report.py": "# the reporter\n"})
    _h._git("push", "-q", "origin", "develop", cwd=work)
    _commit_paths(work, "another doc", {"docs/more.md": "words\n"})
    proc = _push(work, fake_nx, "--plan")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("PUSH_PLAN class-a")]
    assert "detached after PUSH_OK, report only, results to your mailbox" in line and "600 s" in line and "no push time" not in line, line
    assert "class_a_report" not in proc.stdout.replace("scripts/class_a_bg.py", "").replace("scripts/class_a_report.py", ""), "the plan runs and selects nothing"


# ── a stopped check shows what it printed, and a stall dumps its stack ──────────────────────────────────────────────────────

def test_a_child_that_prints_then_sleeps_past_its_limit_keeps_its_output_on_the_timeout(tmp_path: Path) -> None:
    code = "print('first line', flush=True)\nfor i in range(30): print(f'line {i}', flush=True)\nimport time; time.sleep(60)"
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        gate._run_child([sys.executable, "-c", code], tmp_path, dict(gate._env()), 2)
    assert time.monotonic() - started < 30
    assert "first line" in raised.value.output and "line 29" in raised.value.output


def test_the_refusal_of_a_check_that_ran_past_its_limit_ends_with_the_last_twenty_lines_it_printed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = gate.SPECS["plugin-ledger"]
    for needed in spec.needs:
        (tmp_path / needed).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / needed).write_text("")
    code = "for i in range(40): print(f'progress {i}', flush=True)\nimport time; time.sleep(60)"
    monkeypatch.setattr(gate, "command_for", lambda *a, **k: [sys.executable, "-c", code])
    monkeypatch.setenv("NX_PUSH_CHECK_TIMEOUT_S", "2")
    outcome = gate.run_check(spec, tmp_path, [sys.executable], [sys.executable])
    assert outcome.ok is False and "ran past 2s and was stopped" in outcome.detail and "Its last output:" in outcome.detail
    shown = [ln for ln in outcome.detail.splitlines() if ln.startswith("progress ")]
    assert shown[0] == "progress 20" and shown[-1] == "progress 39" and len(shown) == 20


def test_a_stopped_check_that_printed_nothing_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = gate.SPECS["plugin-ledger"]
    for needed in spec.needs:
        (tmp_path / needed).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / needed).write_text("")
    monkeypatch.setattr(gate, "command_for", lambda *a, **k: [sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setenv("NX_PUSH_CHECK_TIMEOUT_S", "1")
    assert "It had printed nothing" in gate.run_check(spec, tmp_path, [sys.executable], [sys.executable]).detail


@pytest.mark.parametrize("name", ["cloud-leg", "plugin-ledger", "pg-cluster"])
def test_every_pytest_check_runs_unbuffered_with_a_faulthandler_timeout(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    command = gate.command_for(name, [sys.executable], [sys.executable])
    assert command[command.index("faulthandler_timeout=120") - 1] == "-o"
    spec = gate.SPECS[name]
    for needed in spec.needs:
        (tmp_path / needed).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / needed).write_text("")
    seen: dict[str, str] = {}
    monkeypatch.setattr(gate, "_run_child", lambda command, cwd, env, timeout=None: (seen.update(env) or (1, "")))
    gate.run_check(spec, tmp_path, [sys.executable], [sys.executable])
    assert seen["PYTHONUNBUFFERED"] == "1" and seen["NX_TEST_T2_SUBSTRATE"] == "none"


# ── the size split ──────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_proof_recipe_moved_out_of_the_gate_keeps_every_name_and_every_word() -> None:
    for name in ("proof_steps", "proof_commands", "repush_line", "proof_line", "WRITE_SEAM_TESTS", "DOCS_READERS_MARKERS", "FAST_MARKERS"):
        assert getattr(gate, name) is getattr(recipe, name), name
    assert gate._PROOF_FILES is recipe.PROOF_FILES == {"docs-readers": "docs.json", "write-seam": "seam.json", "stress-new-tests": "stress.json"}
    assert recipe.DOCS_READERS_MARKERS == "not integration and not slow and not class_a"
    steps = gate.proof_steps("docs-readers", ["tests/a.py", "tests/b.py"], "a" * 40)
    assert [s[1] for s in steps][:2] == ["lab-remote --host chas! -c lab-s -- true", "scripts/build-gate-jar.sh --lab-run lab-m"]
    assert steps[2][1] == ("lab-remote --host chas! -c lab-m --fetch docs.json -- python3 scripts/watched_pytest.py --status docs.json -- "
                           "uv run pytest -n auto -o addopts= -m \"not integration and not slow and not class_a\" tests/a.py tests/b.py")
    seam = gate.proof_steps("write-seam", [], "b" * 40)[2][1]
    assert seam.startswith("lab-remote --host chas! -c lab-m --fetch seam.json -- env NX_REQUIRE_SERVICE_JAR=1 python3 ") and seam.endswith(" ".join(gate.WRITE_SEAM_TESTS))
    assert gate.repush_line("push", "sha", ["write-seam"]) == "push --proof seam.json sha"
    assert gate.proof_line("write-seam", {"tree": "c" * 40, "started_at": 0, "elapsed_s": 3.4, "host": "a b"}, Path("/x/seam.json")) == (
        "PUSH_PROOF_ACCEPTED write-seam tree=cccccccccccc started_at=1970-01-01T00:00:00Z elapsed_s=3 host=a_b file=seam.json")
    assert (REPO_ROOT / "scripts" / "push_check_gate.py").read_text(encoding="utf-8").count("\n") <= 1500
