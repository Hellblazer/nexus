# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-3ceda.1, nexus-2jomg.4; scripts/file_size_ratchet.py
# class: A
"""RDR-258 Phase 3 (nexus-2jomg.4): the file-size ratchet is report mode with one alarm line on the TOTAL excess.

Sam's ruling, 2026-11-28: the check fails only above 318,000 total lines over cap (314,445 today) or for a NEW file
crossing its cap; every listed file's growth is reported and listed. Each ``scripts/file-size-exceptions.txt`` entry is
the file's size at the last review, so growth is a real number; ``@alarm_excess_lines`` is Sam's line. A shrink, a stale
entry and a file back under its cap are report items, not errors. The unit cases run the script against a throwaway git
repo with small caps; the lint case runs it against this repo.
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
_spec = importlib.util.spec_from_file_location("file_size_ratchet_rm", _REPO / "scripts" / "file_size_ratchet.py")
assert _spec and _spec.loader
fsr = importlib.util.module_from_spec(_spec)
sys.modules["file_size_ratchet_rm"] = fsr
_spec.loader.exec_module(fsr)


def _write(root: Path, rel: str, lines: int) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(f"x = {i}\n" for i in range(lines)))


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(fsr, "SOURCE_SOFT_CAP", 8)
    monkeypatch.setattr(fsr, "SOURCE_HARD_CAP", 15)
    monkeypatch.setattr(fsr, "TEST_CAP", 10)
    monkeypatch.setattr(fsr, "DIR_MODULE_CAP", 3)
    _git(tmp_path, "init", "-q")
    (tmp_path / "scripts").mkdir()
    _write(tmp_path, "tests/test_seed.py", 1)
    return tmp_path


def _track(root: Path) -> None:
    _git(root, "add", "--", *[d for d in ("src", "tests") if (root / d).exists()])


def _exceptions(root: Path, entries: dict[str, int], alarm: int | None = 100) -> None:
    body = "".join(f"{p} {n}\n" for p, n in entries.items())
    head = f"@alarm_excess_lines {alarm}\n" if alarm is not None else ""
    (root / fsr.SIZE_EXCEPTIONS).write_text(head + body)


def _main(repo: Path, *args: str, capsys) -> tuple[int, str, str]:
    code = fsr.main(["--root", str(repo), "check", *args])
    out = capsys.readouterr()
    return code, out.out, out.err


# ── the verdicts ─────────────────────────────────────────────────────────────────


def test_the_total_excess_is_the_sum_over_cap_and_the_baseline_is_the_sum_of_the_entries(repo: Path) -> None:
    _write(repo, "src/nexus/big.py", 20)  # 5 over 15
    _write(repo, "tests/test_big.py", 14)  # 4 over 10
    _write(repo, "src/nexus/ok.py", 15)
    _track(repo)
    _exceptions(repo, {"src/nexus/big.py": 20, "tests/test_big.py": 14})
    f = fsr.check(repo)
    assert f.errors == [] and f.reports == []
    assert (f.value, f.baseline, f.alarm, f.over_cap_files, f.verdict) == (9, 9, 100, 2, "ok")


def test_a_listed_files_growth_is_reported_and_listed_not_failed(repo: Path) -> None:
    _write(repo, "src/nexus/big.py", 20)
    _track(repo)
    _exceptions(repo, {"src/nexus/big.py": 20})
    _write(repo, "src/nexus/big.py", 27)
    f = fsr.check(repo)
    assert f.errors == [] and f.verdict == "report" and (f.value, f.baseline) == (12, 5)
    assert any("src/nexus/big.py: 27 lines, +7 since the last review (baseline 20" in r for r in f.reports), f.reports


def test_the_total_above_the_alarm_line_fails_and_exactly_on_it_passes(repo: Path) -> None:
    _write(repo, "src/nexus/big.py", 20)
    _track(repo)
    _exceptions(repo, {"src/nexus/big.py": 20}, alarm=12)
    _write(repo, "src/nexus/big.py", 27)  # excess 12: on the line
    assert fsr.check(repo).errors == [] and fsr.check(repo).verdict == "report"
    _write(repo, "src/nexus/big.py", 28)  # 13
    f = fsr.check(repo)
    assert f.verdict == "fail"
    assert any("total excess 13 lines over cap is above the alarm line 12 (baseline 5, +8)" in e for e in f.errors), f.errors
    assert any("src/nexus/big.py" in r for r in f.reports), "the files that grew are still listed"


def test_a_new_file_crossing_its_cap_fails_even_far_below_the_alarm_line(repo: Path) -> None:
    _write(repo, "src/nexus/big.py", 20)
    _write(repo, "src/nexus/new.py", 16)  # 1 over cap, not listed
    _track(repo)
    _exceptions(repo, {"src/nexus/big.py": 20}, alarm=10_000)
    f = fsr.check(repo)
    assert any("src/nexus/new.py: 16 lines, over the source cap of 15; a NEW file over its cap" in e for e in f.errors), f.errors
    assert not any("big.py" in e for e in f.errors)


def test_a_shrink_a_stale_entry_and_a_file_back_under_its_cap_are_report_items_not_errors(repo: Path) -> None:
    _write(repo, "src/nexus/shrunk.py", 18)
    _write(repo, "src/nexus/under.py", 5)
    _track(repo)
    _exceptions(repo, {"src/nexus/shrunk.py": 30, "src/nexus/under.py": 30, "src/nexus/gone.py": 40})
    f = fsr.check(repo)
    assert f.errors == []
    joined = "\n".join(f.reports)
    assert "src/nexus/shrunk.py: 18 lines, 12 below its baseline 30" in joined
    assert "src/nexus/under.py: now within its cap" in joined
    assert "src/nexus/gone.py: listed with baseline 40 but not a tracked" in joined
    assert f.value == 3 and f.baseline == 15 + 15 + 25, "the baseline is what the entries said, the value is what is there"


def test_a_file_that_recrosses_its_cap_with_a_stale_entry_is_a_new_file(repo: Path) -> None:
    """An entry at or under the cap is not a baseline for an over-cap file: it is stale (the file was split under its cap and the
    entry never removed), and a file that crosses the cap again with it is a new over-cap file, not growth."""
    _write(repo, "src/nexus/regrown.py", 16)  # 1 over the cap of 15
    _write(repo, "tests/test_regrown.py", 11)  # 1 over the cap of 10
    _track(repo)
    _exceptions(repo, {"src/nexus/regrown.py": 12, "tests/test_regrown.py": 10}, alarm=10_000)  # stale: 12 < 15, and 10 == 10
    f = fsr.check(repo)
    assert any("src/nexus/regrown.py: 16 lines, over the source cap of 15" in e and "NEW file" in e and "stale entry 12" in e for e in f.errors), f.errors
    assert any("tests/test_regrown.py: 11 lines, over the test cap of 10" in e and "NEW file" in e and "stale entry 10" in e for e in f.errors), f.errors
    assert not any("since the last review" in r for r in f.reports), "a stale entry is not a growth baseline"


def test_update_counts_an_over_cap_file_with_a_stale_entry_as_a_new_exception(repo: Path) -> None:
    _write(repo, "src/nexus/regrown.py", 16)
    _track(repo)
    _exceptions(repo, {"src/nexus/regrown.py": 12}, alarm=100)
    before = (repo / fsr.SIZE_EXCEPTIONS).read_text()
    assert "regrown.py: new exception at 16 lines" in "\n".join(fsr.update_exceptions(repo, allow_raise=False))
    assert (repo / fsr.SIZE_EXCEPTIONS).read_text() == before
    assert fsr.update_exceptions(repo, allow_raise=True) == []
    assert fsr._read_pairs(repo / fsr.SIZE_EXCEPTIONS) == {"src/nexus/regrown.py": 16}


def test_the_alarm_line_is_required_and_may_not_sit_below_the_baseline(repo: Path) -> None:
    _write(repo, "src/nexus/big.py", 20)
    _track(repo)
    _exceptions(repo, {"src/nexus/big.py": 20}, alarm=None)
    assert any("no alarm line" in e for e in fsr.check(repo).errors)
    _exceptions(repo, {"src/nexus/big.py": 20}, alarm=4)
    assert any("alarm line 4 is below the baseline 5" in e for e in fsr.check(repo).errors)


# ── the value line, the report block and the exit codes ──────────────────────────


def test_main_prints_the_value_line_on_every_run_and_exits_by_the_state(repo: Path, capsys) -> None:
    _write(repo, "src/nexus/big.py", 20)
    _track(repo)
    _exceptions(repo, {"src/nexus/big.py": 20}, alarm=12)
    code, out, _err = _main(repo, capsys=capsys)
    line = next(ln for ln in out.splitlines() if ln.startswith("file_size value="))
    assert code == fsr.EXIT_OK and rm.parse_report_line(line) == {
        "name": "file_size", "value": 5, "baseline": 5, "alarm_line": 12, "verdict": "ok"}
    assert out.splitlines()[-1].startswith("file_size_ratchet: 0 errors"), "the push gate's marker stays the last line"
    _write(repo, "src/nexus/big.py", 24)  # a report: exit 0, the header and the warning in the output
    code, out, _err = _main(repo, capsys=capsys)
    assert code == fsr.EXIT_OK
    assert any(ln.startswith("FILE_SIZE_REPORT (1)") for ln in out.splitlines()) and "verdict: report" in out
    code, out, _err = _main(repo, "--report-exit", capsys=capsys)
    assert code == fsr.EXIT_REPORT == 1, "the push gate's reading: exit 1 and the header, which the gate demotes only together"
    assert "::warning title=file-size::" in out
    _write(repo, "src/nexus/big.py", 40)  # fail
    code, out, err = _main(repo, "--report-exit", capsys=capsys)
    assert code == fsr.EXIT_OVER == 10 and "verdict: fail" in out and "above the alarm line" in err, "a failure is 10 either way"
    assert out.splitlines()[-1].startswith("file_size_ratchet: 1 errors")


def test_the_soft_cap_warnings_come_before_the_value_line_and_the_report_block(repo: Path, capsys) -> None:
    """The push gate shows the tail of the output (40 lines), and this repo prints about 100 soft-cap warnings: the part that
    matters (the value line, the report block, the count line) must come after them."""
    _write(repo, "src/nexus/big.py", 20)
    _write(repo, "src/nexus/mid.py", 9)  # over the soft cap of 8: a warning
    _track(repo)
    _exceptions(repo, {"src/nexus/big.py": 20}, alarm=50)
    _write(repo, "src/nexus/big.py", 24)
    _code, out, _err = _main(repo, capsys=capsys)
    lines = out.splitlines()
    warning = next(i for i, ln in enumerate(lines) if ln.startswith("warning: src/nexus/mid.py"))
    value = next(i for i, ln in enumerate(lines) if ln.startswith("file_size value="))
    header = next(i for i, ln in enumerate(lines) if ln.startswith("FILE_SIZE_REPORT"))
    assert warning < value < header < len(lines) - 1


def test_the_history_and_the_summary(repo: Path, tmp_path: Path, capsys) -> None:
    _write(repo, "src/nexus/big.py", 20)
    _track(repo)
    _exceptions(repo, {"src/nexus/big.py": 20}, alarm=50)
    history, summary = tmp_path / "h" / "file-size.json", tmp_path / "s.md"
    for label, size in (("a", 20), ("b", 24)):
        _write(repo, "src/nexus/big.py", size)
        _main(repo, "--history", str(history), "--label", label, "--summary", str(summary), capsys=capsys)
    _code, out, _err = _main(repo, "--history", str(history), "--label", "b", capsys=capsys)
    assert "delta=+4 trend(10)=+4 over 2 runs" in out
    rows = json.loads(history.read_text())
    assert [(r["label"], r["excess"]) for r in rows] == [("a", 5), ("b", 9)]
    assert "file_size value=9" in summary.read_text()


# ── update-exceptions ────────────────────────────────────────────────────────────


def test_update_writes_exact_sizes_keeps_the_alarm_line_drops_stale_entries_and_allows_growth_without_a_flag(repo: Path) -> None:
    _write(repo, "src/nexus/big.py", 27)
    _write(repo, "src/nexus/under.py", 5)
    _track(repo)
    _exceptions(repo, {"src/nexus/big.py": 20, "src/nexus/under.py": 30, "src/nexus/gone.py": 40}, alarm=40)
    assert fsr.update_exceptions(repo, allow_raise=False) == []
    assert fsr._read_pairs(repo / fsr.SIZE_EXCEPTIONS) == {"src/nexus/big.py": 27}
    assert fsr.read_alarm(repo) == 40, "the alarm line is Sam's: update never moves it"
    f = fsr.check(repo)
    assert f.errors == [] and f.reports == [] and f.verdict == "ok"


def test_adding_a_new_file_with_allow_raise_adds_only_its_entry_and_keeps_every_growth_signal(repo: Path) -> None:
    """--allow-raise records a new over-cap file; it must not re-baseline the others, or one new exception would wipe the report of
    every file that grew since the last review."""
    _write(repo, "src/nexus/big.py", 27)  # grew 7 past its baseline of 20
    _write(repo, "src/nexus/shrunk.py", 18)  # baseline 30: a shrink item
    _write(repo, "src/nexus/new.py", 16)
    _track(repo)
    _exceptions(repo, {"src/nexus/big.py": 20, "src/nexus/shrunk.py": 30, "src/nexus/gone.py": 40}, alarm=1000)
    assert fsr.update_exceptions(repo, allow_raise=True) == []
    assert fsr._read_pairs(repo / fsr.SIZE_EXCEPTIONS) == {
        "src/nexus/big.py": 20, "src/nexus/shrunk.py": 30, "src/nexus/gone.py": 40, "src/nexus/new.py": 16}
    assert fsr.read_alarm(repo) == 1000
    f = fsr.check(repo)
    assert f.errors == []
    joined = "\n".join(f.reports)
    assert "big.py: 27 lines, +7 since the last review" in joined and "shrunk.py: 18 lines, 12 below" in joined
    assert "gone.py: listed with baseline 40" in joined and "new.py" not in joined


def test_update_refuses_a_new_exception_without_allow_raise_and_a_baseline_above_the_alarm_line(repo: Path) -> None:
    _write(repo, "src/nexus/big.py", 20)
    _write(repo, "src/nexus/new.py", 16)
    _track(repo)
    _exceptions(repo, {"src/nexus/big.py": 20}, alarm=100)
    before = (repo / fsr.SIZE_EXCEPTIONS).read_text()
    refusals = "\n".join(fsr.update_exceptions(repo, allow_raise=False))
    assert "new.py: new exception at 16 lines" in refusals
    assert (repo / fsr.SIZE_EXCEPTIONS).read_text() == before, "a refused update writes nothing"
    assert fsr.update_exceptions(repo, allow_raise=True) == []
    assert fsr._read_pairs(repo / fsr.SIZE_EXCEPTIONS) == {"src/nexus/big.py": 20, "src/nexus/new.py": 16}
    _exceptions(repo, {"src/nexus/big.py": 20}, alarm=5)
    _write(repo, "src/nexus/big.py", 40)
    over = "\n".join(fsr.update_exceptions(repo, allow_raise=True))
    assert "above the alarm line 5" in over and "Sam's" in over


# ── the committed file and the repo ───────────────────────────────────────────────


def test_the_committed_exceptions_file_carries_sams_alarm_line_and_exact_baselines() -> None:
    assert fsr.read_alarm(_REPO) == 318_000, "Sam's line (2026-11-28); moving it is a reviewed commit"
    source, tests = fsr.measure_sizes(_REPO)
    entries = fsr._read_pairs(_REPO / fsr.SIZE_EXCEPTIONS)
    assert len(entries) > 200
    # exact baselines: the committed file was written at the sizes then on disk, so the lines still in the tree have not drifted far
    f = fsr.check(_REPO)
    assert f.baseline <= f.alarm and f.errors == [], f.errors


@pytest.mark.lint
def test_the_repo_value_line_is_machine_readable() -> None:
    f = fsr.check(_REPO)
    assert f.over_cap_files > 200 and f.value > 300_000, (f.over_cap_files, f.value)
    assert f.verdict in ("ok", "report")
