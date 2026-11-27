# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-3ceda.11; scripts/sleep_ratchet.py
# class: A
"""nexus-3ceda.11: the sleep-count ratchet fails a test tree with more ``time.sleep`` calls than its
ceiling, fails a ceiling left far above the count, and ``update`` lowers the ceiling but refuses to
raise it without ``--allow-raise``.

The unit cases run the script against a throwaway git repo; the lint case runs it against this repo,
so the committed ceiling is what CI's lint bucket enforces.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests import _report_mode as rm

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "sleep_ratchet.py"
_spec = importlib.util.spec_from_file_location("sleep_ratchet", _SCRIPT)
assert _spec and _spec.loader
sr = importlib.util.module_from_spec(_spec)
sys.modules["sleep_ratchet"] = sr  # dataclass resolution looks the module up
_spec.loader.exec_module(sr)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _sleeps(root: Path, rel: str, n: int) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        "import time\n" + "".join("time.sleep(0.01)\n" for _ in range(n)),
        encoding="utf-8",
    )


def _track(root: Path) -> None:
    _git(root, "add", "-A")


def _ceiling(root: Path, value: int, alarm: int | None = None) -> None:
    """A ceiling file: baseline *value*, alarm line *alarm* (default: the baseline plus 15, an arbitrary small margin;
    ``alarm=0`` writes no alarm line)."""
    (root / sr.CEILING_FILE).parent.mkdir(parents=True, exist_ok=True)
    line = f"alarm_line {value + 15 if alarm is None else alarm}\n" if alarm != 0 else ""
    (root / sr.CEILING_FILE).write_text(f"{sr.HEADER}tests {value}\n{line}", encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _sleeps(tmp_path, "tests/test_a.py", 20)
    _track(tmp_path)
    return tmp_path


def test_counts_time_sleep_calls_and_a_bare_sleep_from_time_not_strings_or_other_sleeps(
    repo: Path,
) -> None:
    (repo / "tests/test_b.py").write_text(
        "from time import sleep\nimport asyncio\n"
        "sleep(1)\n"
        "asyncio.sleep(1)\n"  # not a blocking wall-clock wait
        "CHILD = 'import time; time.sleep(120)'\n"  # a child process's payload, not a wait here
        "def f(clock):\n    clock.sleep(1)\n",  # a virtual clock's sleep
        encoding="utf-8",
    )
    _track(repo)
    assert sr.count_sleeps(repo) == {"tests/test_a.py": 20, "tests/test_b.py": 1}


def test_up_to_the_baseline_is_ok_above_it_reports_and_only_above_the_alarm_line_fails(repo: Path) -> None:
    _ceiling(repo, 20, alarm=30)
    f = sr.check(repo)
    assert f.errors == [] and f.verdict == "ok"
    _sleeps(repo, "tests/test_c.py", 5)  # 25: above the baseline, within the line
    _track(repo)
    f = sr.check(repo)
    assert f.errors == [] and f.verdict == "report" and (f.count, f.ceiling, f.alarm) == (25, 20, 30)
    _sleeps(repo, "tests/test_c.py", 10)  # 30: exactly on the line passes
    _track(repo)
    assert sr.check(repo).errors == [] and sr.check(repo).verdict == "report"
    _sleeps(repo, "tests/test_c.py", 11)  # 31
    _track(repo)
    f = sr.check(repo)
    assert f.verdict == "fail"
    assert any("31 time.sleep calls" in e and "alarm line 30" in e and "baseline 20" in e for e in f.errors), f.errors


def test_a_baseline_above_the_count_is_a_note_not_an_error(repo: Path) -> None:
    """The old rule failed a ceiling more than two slacks above the count; in report mode lowering it is a note."""
    _ceiling(repo, 60, alarm=70)
    f = sr.check(repo)
    assert f.errors == [] and any("could be lowered to 20" in n for n in f.notes), f.notes
    _ceiling(repo, 20, alarm=30)
    assert sr.check(repo).notes == []


def test_the_alarm_line_is_required_and_may_not_sit_below_the_baseline(repo: Path) -> None:
    _ceiling(repo, 20, alarm=0)  # no alarm line at all
    assert any("no alarm line" in e for e in sr.check(repo).errors)
    _ceiling(repo, 20, alarm=19)
    assert any("below the baseline" in e for e in sr.check(repo).errors)


def test_update_writes_the_count_as_the_baseline_keeps_the_alarm_line_and_refuses_a_raise(repo: Path) -> None:
    _ceiling(repo, 40, alarm=45)
    assert sr.update(repo, allow_raise=False) == sr.EXIT_OK
    assert (sr.read_ceiling(repo), sr.read_alarm(repo)) == (20, 45), "the alarm line is Sam's: update never moves it"
    _sleeps(repo, "tests/test_c.py", 15)
    _track(repo)
    assert sr.update(repo, allow_raise=False) == sr.EXIT_OVER
    assert sr.read_ceiling(repo) == 20, "a refused raise writes nothing"
    assert sr.update(repo, allow_raise=True) == sr.EXIT_OK
    assert sr.read_ceiling(repo) == 35


def test_update_refuses_a_baseline_above_the_alarm_line(repo: Path) -> None:
    _ceiling(repo, 40, alarm=45)
    _sleeps(repo, "tests/test_c.py", 30)  # 50 calls
    _track(repo)
    assert sr.update(repo, allow_raise=True) == sr.EXIT_OVER
    assert sr.read_ceiling(repo) == 40


def test_a_missing_ceiling_file_and_an_empty_tree_are_errors(repo: Path) -> None:
    assert any("no baseline" in e for e in sr.check(repo).errors)
    _ceiling(repo, 30)
    _git(repo, "rm", "-qf", "tests/test_a.py")
    assert any("counted no test files" in e for e in sr.check(repo).errors)


def test_update_refuses_an_empty_tree_and_keeps_the_ceiling(repo: Path) -> None:
    _ceiling(repo, 30)
    _git(repo, "rm", "-qf", "tests/test_a.py")
    assert sr.update(repo, allow_raise=True) == sr.EXIT_OVER
    assert sr.read_ceiling(repo) == 30


def _cli(repo: Path, *args: str, capsys) -> tuple[int, str]:
    code = sr.main(["check", *args], root=repo)
    return code, capsys.readouterr().out


def test_main_prints_the_value_line_on_every_run_and_exits_10_only_past_the_alarm_line(repo: Path, capsys) -> None:
    _ceiling(repo, 19, alarm=25)  # 20 calls: above the baseline, within the line
    code, out = _cli(repo, capsys=capsys)
    line = next(ln for ln in out.splitlines() if ln.startswith("sleep value="))
    assert code == sr.EXIT_OK
    assert rm.parse_report_line(line) == {"name": "sleep", "value": 20, "baseline": 19, "alarm_line": 25, "verdict": "report"}
    assert "::warning title=sleep::" in out
    _ceiling(repo, 30, alarm=40)
    code, out = _cli(repo, capsys=capsys)
    assert code == sr.EXIT_OK and "verdict: ok" in out and "::warning" not in out
    _ceiling(repo, 10, alarm=15)
    code, out = _cli(repo, capsys=capsys)
    assert code == sr.EXIT_OVER and "verdict: fail" in out, "a failing run still prints its value line"


def test_main_keeps_a_history_and_a_summary(repo: Path, tmp_path: Path, capsys) -> None:
    _ceiling(repo, 20, alarm=30)
    history, summary = tmp_path / "h" / "sleep.json", tmp_path / "summary.md"
    for label, extra in (("a", 0), ("b", 4)):
        _sleeps(repo, "tests/test_a.py", 20 + extra)
        _track(repo)
        code, out = _cli(repo, "--history", str(history), "--label", label, "--summary", str(summary), capsys=capsys)
        assert code == sr.EXIT_OK
    assert "delta=+4 trend(10)=+4 over 2 runs" in out
    assert [(r["label"], r["sleeps"]) for r in json.loads(history.read_text())] == [("a", 20), ("b", 24)]
    assert "sleep value=24" in summary.read_text() and "20, 24" in summary.read_text()


@pytest.mark.lint
def test_repo_is_within_its_sleep_ceiling() -> None:
    counts = sr.count_sleeps(_REPO)
    # Non-vacuity: the glob must reach the real tree, or "no errors" means nothing was counted.
    assert len(counts) > 100 and sum(counts.values()) > 300, (
        len(counts),
        sum(counts.values()),
    )
    f = sr.check(_REPO)
    assert f.errors == [], "\n".join(f.errors)
