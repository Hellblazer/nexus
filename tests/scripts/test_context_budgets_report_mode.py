# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-3ceda.12, nexus-2jomg.4; conexus/agents,conexus/commands,conexus/resources
# class: A
"""RDR-258 Phase 3 (nexus-2jomg.4): the context budgets are report mode with one alarm line on the TOTAL bytes.

Sam's ruling, 2026-11-28: the check fails only above 850,000 total bytes (810,501 today) or for a NEW context file with
no entry; each file's growth is listed. Each ``tests/fixtures/context-budgets.txt`` entry is the file's size at the last
review and ``@alarm_total_bytes`` is Sam's line. A shrink and an entry whose file is gone are report items, not errors.
The unit cases run the script against a throwaway git repo; the last case runs it against this repo.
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
_spec = importlib.util.spec_from_file_location("context_budgets_rm", _REPO / "scripts" / "context_budgets.py")
assert _spec and _spec.loader
cb = importlib.util.module_from_spec(_spec)
sys.modules["context_budgets_rm"] = cb
_spec.loader.exec_module(cb)

EXACT = {"conexus/agents/dev.md": 2000, "conexus/skills/a/SKILL.md": 1000, "sn/commands/c.md": 500}


def _write(root: Path, rel: str, size: int) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)


def _track(root: Path) -> None:
    subprocess.run(["git", "-C", str(root), "add", "--", "conexus", "sn"], check=True)


def _ceilings(root: Path, entries: dict[str, int] | None = None, alarm: int | None = 5000) -> None:
    entries = EXACT if entries is None else entries
    head = f"@alarm_total_bytes {alarm}\n" if alarm is not None else ""
    (root / cb.CEILINGS).write_text(head + "".join(f"{p} {n}\n" for p, n in entries.items()))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    (tmp_path / "tests" / "fixtures").mkdir(parents=True)
    for rel, n in EXACT.items():
        _write(tmp_path, rel, n)
    _track(tmp_path)
    _ceilings(tmp_path)
    return tmp_path


def _main(repo: Path, *args: str, capsys) -> tuple[int, str, str]:
    code = cb.main(["--root", str(repo), "check", *args])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_value_is_the_total_bytes_and_the_baseline_is_what_the_entries_sum_to(repo: Path) -> None:
    f = cb.check(repo)
    assert f.errors == [] and f.reports == []
    assert (f.value, f.baseline, f.alarm, f.verdict, f.files) == (3500, 3500, 5000, "ok", 3)


def test_a_files_growth_is_listed_and_the_total_reports_without_failing(repo: Path) -> None:
    _write(repo, "conexus/agents/dev.md", 2300)
    f = cb.check(repo)
    assert f.errors == [] and f.verdict == "report" and (f.value, f.baseline) == (3800, 3500)
    assert any("conexus/agents/dev.md: 2300 bytes, +300 since the last review (baseline 2000)" in r for r in f.reports), f.reports


def test_the_total_above_the_alarm_line_fails_and_exactly_on_it_passes(repo: Path) -> None:
    _ceilings(repo, alarm=3800)
    _write(repo, "conexus/agents/dev.md", 2300)  # total 3800: on the line
    assert cb.check(repo).errors == [] and cb.check(repo).verdict == "report"
    _write(repo, "conexus/agents/dev.md", 2301)
    f = cb.check(repo)
    assert f.verdict == "fail"
    assert any("total 3801 bytes is above the alarm line 3800 (baseline 3500, +301)" in e for e in f.errors), f.errors
    assert any("dev.md" in r for r in f.reports), "the files that grew are still listed"


def test_a_new_context_file_with_no_entry_fails_even_far_below_the_alarm_line(repo: Path) -> None:
    _write(repo, "conexus/skills/b/SKILL.md", 10)
    _track(repo)
    f = cb.check(repo)
    assert any("skills/b/SKILL.md: 10 bytes and no entry; a NEW context file is the one growth that fails" in e for e in f.errors), f.errors
    assert f.value == 3510


def test_a_shrink_and_an_entry_whose_file_is_gone_are_report_items_not_errors(repo: Path) -> None:
    _ceilings(repo, {**EXACT, "conexus/agents/dev.md": 2600, "conexus/skills/gone/SKILL.md": 400})
    f = cb.check(repo)
    assert f.errors == []
    joined = "\n".join(f.reports)
    assert "conexus/agents/dev.md: 2000 bytes, 600 below its baseline 2600" in joined
    assert "conexus/skills/gone/SKILL.md: listed with baseline 400 but not a tracked context file" in joined
    assert f.baseline == 3500 + 600 + 400


def test_the_alarm_line_is_required_and_may_not_sit_below_the_baseline(repo: Path) -> None:
    _ceilings(repo, alarm=None)
    assert any("no alarm line" in e for e in cb.check(repo).errors)
    _ceilings(repo, alarm=3499)
    assert any("alarm line 3499 is below the baseline 3500" in e for e in cb.check(repo).errors)


def test_main_prints_the_value_line_on_every_run_and_exits_by_the_state(repo: Path, capsys) -> None:
    _ceilings(repo, alarm=3700)
    code, out, _ = _main(repo, capsys=capsys)
    line = next(ln for ln in out.splitlines() if ln.startswith("context_budget value="))
    assert code == cb.EXIT_OK and rm.parse_report_line(line) == {
        "name": "context_budget", "value": 3500, "baseline": 3500, "alarm_line": 3700, "verdict": "ok"}
    assert out.splitlines()[-1].startswith("context_budgets: 3 files, 3500 bytes, 0 errors"), "the push gate's marker"
    _write(repo, "conexus/agents/dev.md", 2150)
    code, out, _ = _main(repo, capsys=capsys)
    assert code == cb.EXIT_OK and any(ln.startswith("CONTEXT_BUDGET_REPORT (1)") for ln in out.splitlines())
    code, _, _ = _main(repo, "--report-exit", capsys=capsys)
    assert code == cb.EXIT_REPORT == 1, "the push gate's reading: exit 1 and the header, which the gate demotes only together"
    assert "verdict: report" in out and "::warning title=context-budgets::" in out
    _write(repo, "conexus/agents/dev.md", 2300)
    code, out, err = _main(repo, "--report-exit", capsys=capsys)
    assert code == cb.EXIT_OVER == 10 and "verdict: fail" in out and "above the alarm line" in err
    assert out.splitlines()[-1].startswith("context_budgets: 3 files, 3800 bytes, 1 errors")


def test_the_history_and_the_summary(repo: Path, tmp_path: Path, capsys) -> None:
    history, summary = tmp_path / "h" / "context.json", tmp_path / "s.md"
    for label, size in (("a", 2000), ("b", 2100)):
        _write(repo, "conexus/agents/dev.md", size)
        _main(repo, "--history", str(history), "--label", label, "--summary", str(summary), capsys=capsys)
    _code, out, _ = _main(repo, "--history", str(history), "--label", "b", capsys=capsys)
    assert "delta=+100 trend(10)=+100 over 2 runs" in out
    assert [(r["label"], r["bytes"]) for r in json.loads(history.read_text())] == [("a", 3500), ("b", 3600)]
    assert "context_budget value=3600" in summary.read_text()


def test_update_writes_exact_sizes_keeps_the_alarm_line_drops_stale_entries_and_allows_growth_without_a_flag(repo: Path) -> None:
    _ceilings(repo, {**EXACT, "conexus/skills/gone/SKILL.md": 400}, alarm=9000)
    _write(repo, "conexus/agents/dev.md", 2300)
    assert cb.update_exceptions(repo, allow_raise=False) == []
    assert cb.read_ceilings(repo / cb.CEILINGS) == {**EXACT, "conexus/agents/dev.md": 2300}
    assert cb.read_alarm(repo) == 9000, "the alarm line is Sam's: update never moves it"
    assert cb.check(repo).reports == []


def test_adding_a_new_file_with_allow_raise_adds_only_its_entry_and_keeps_every_growth_signal(repo: Path) -> None:
    _write(repo, "conexus/agents/dev.md", 2300)  # grew 300 past its baseline
    _write(repo, "conexus/skills/b/SKILL.md", 10)
    _track(repo)
    _ceilings(repo, {**EXACT, "conexus/skills/gone/SKILL.md": 400}, alarm=9000)
    assert cb.update_exceptions(repo, allow_raise=True) == []
    assert cb.read_ceilings(repo / cb.CEILINGS) == {**EXACT, "conexus/skills/gone/SKILL.md": 400, "conexus/skills/b/SKILL.md": 10}
    assert cb.read_alarm(repo) == 9000
    f = cb.check(repo)
    assert f.errors == []
    joined = "\n".join(f.reports)
    assert "conexus/agents/dev.md: 2300 bytes, +300 since the last review" in joined and "gone/SKILL.md: listed with baseline 400" in joined
    assert "skills/b/SKILL.md" not in joined


def test_update_refuses_a_new_file_without_allow_raise_and_a_total_above_the_alarm_line(repo: Path) -> None:
    _write(repo, "conexus/skills/b/SKILL.md", 10)
    _track(repo)
    before = (repo / cb.CEILINGS).read_text()
    assert "skills/b/SKILL.md: new entry at 10 bytes" in "\n".join(cb.update_exceptions(repo, allow_raise=False))
    assert (repo / cb.CEILINGS).read_text() == before, "a refused update writes nothing"
    assert cb.update_exceptions(repo, allow_raise=True) == []
    _ceilings(repo, alarm=3000)
    over = "\n".join(cb.update_exceptions(repo, allow_raise=True))
    assert "above the alarm line 3000" in over and "Sam's" in over


def test_the_committed_ceilings_file_carries_sams_alarm_line() -> None:
    assert cb.read_alarm(_REPO) == 850_000, "Sam's line (2026-11-28); moving it is a reviewed commit"
    f = cb.check(_REPO)
    assert f.errors == [] and f.baseline <= f.alarm, f.errors


@pytest.mark.lint
def test_the_repo_value_line_is_machine_readable() -> None:
    f = cb.check(_REPO)
    assert f.files > 60 and f.value > 700_000, (f.files, f.value)
    assert f.verdict in ("ok", "report")
