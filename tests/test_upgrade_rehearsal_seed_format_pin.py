# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl; scripts/upgrade_boot_writes.py,scripts/upgrade_boot_seed.py,scripts/upgrade_rehearsal_standin_prepare.py
# class: A
"""Report mode for the 6e seeder's pin (nexus-zzbtl; RDR-258 rule (h)). Keeper: marlowe (the ``release`` area).

Incident: the 8.10.2 6e seeded every start (1680 s from 8.10.1, 1656 s from 7.99.0) because the seed cache was per host and
keyed on the sha256 of the seeder's files, so a seeder edit that changed nothing the rehearsal reads missed every entry, silently.
The key now holds ``SEED_FORMAT`` (``scripts/upgrade_rehearsal_seed_format.py``) and a person bumps it when the seeder's output
changes. This check is the nudge: it hashes the seeder's files against ``SEEDER_PIN`` and, on a difference, reports

    seeder changed: bump SEED_FORMAT if its output changed, then update the pin

Value: the number of seeder files whose hash differs from the pin plus the number re-pinned without a bump (0 at rest; the history
in ``SEEDER_PIN_HISTORY`` carries the SEED_FORMAT each hash was taken at, so a file whose last two entries share a format says so).
Alarm line: twice the number of pinned files, which the value cannot pass, so this check reports and never fails on a change; a missing seeder file counts as a change, and a scan that hashed no
file at all fails, because it would have checked nothing. One line is printed on every run (``tests/_report_mode.py``), the job
summary and history are the shared ones (``tests/_count_report.py``). The line is read by ``scripts/check_review.py`` from the
``test-class-a-report`` log.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import warnings
from collections.abc import Mapping
from pathlib import Path

import pytest

from tests import _count_report as count
from tests import _report_mode as rm

pytestmark = [pytest.mark.lint, pytest.mark.class_a]

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
NAME = "upgrade_rehearsal_seed_format_pin"
KEY = "seeder_files_changed"
HISTORY_ENV = "NX_UPGRADE_REHEARSAL_SEED_PIN_HISTORY"
INSTRUCTION = "seeder changed: bump SEED_FORMAT if its output changed, then update the pin"
UNBUMPED = "pin updated without a SEED_FORMAT bump: right if the edit left the seeder's output alone, else bump and rebake"


def _load_format():
    spec = importlib.util.spec_from_file_location("_seed_format_pin_t", SCRIPTS / "upgrade_rehearsal_seed_format.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["_seed_format_pin_t"] = module
    spec.loader.exec_module(module)
    return module


fmt = _load_format()


def live_hashes(scripts: Path, names: Mapping[str, str]) -> dict[str, str | None]:
    """sha256 of each pinned file under *scripts*, None for a file that is not there."""
    out: dict[str, str | None] = {}
    for name in names:
        p = scripts / name
        out[name] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
    return out


def unbumped(history: Mapping[str, tuple[tuple[int, str], ...]]) -> list[str]:
    """Files whose newest pin was taken at the SEED_FORMAT of the one before it: re-pinned without a bump."""
    return sorted(n for n, h in history.items() if len(h) > 1 and h[-1][0] == h[-2][0] and h[-1][1] != h[-2][1])


def assess(
    live: Mapping[str, str | None], pinned: Mapping[str, str], env: count.Environment | None = None,
    history: Mapping[str, tuple[tuple[int, str], ...]] | None = None,
) -> count.Assessment:
    changed = sorted(n for n in pinned if live.get(n) != pinned[n])
    repinned = unbumped(history or {})
    notes = [f"{n}: {'missing' if live.get(n) is None else 'hash differs from the pin'}" for n in changed]
    notes += [f"{n}: pinned again at SEED_FORMAT {history[n][-1][0]}" for n in repinned]  # type: ignore[index]
    return count.assess(
        name=NAME, key=KEY, live_total=len(changed) + len(repinned), pin=0, alarm_line=2 * len(pinned),
        notes=([*([INSTRUCTION] if changed else []), *([UNBUMPED] if repinned else []), *notes]),
        previous_runs=env.previous if env else (), label=env.label if env else "",
        unit="changed seeder files", context="nexus-zzbtl; report only, the line is the file count",
        directive="Bump SEED_FORMAT in scripts/upgrade_rehearsal_seed_format.py if the seeder's output changed, then update SEEDER_PIN.",
    )


def settle(
    live: Mapping[str, str | None], pinned: Mapping[str, str],
    history: Mapping[str, tuple[tuple[int, str], ...]] | None = None,
) -> count.Assessment:
    assert pinned and any(h is not None for h in live.values()), "no seeder file was hashed: the scan is vacuous"
    env = count.environment(KEY, HISTORY_ENV)
    outcome = assess(live, pinned, env, history)
    count.publish(outcome, env, KEY, "6e seeder pin: files changed", "seed-format-pin")
    if outcome.failed:
        pytest.fail(outcome.failure())
    warnings.warn(outcome.report(), stacklevel=2)  # tests/_report_mode_plugin.py prints the line again at line start
    return outcome


@pytest.fixture(autouse=True)
def _no_ambient_report_files(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (count.SUMMARY_ENV, HISTORY_ENV, count.LABEL_ENV):
        monkeypatch.delenv(name, raising=False)


def test_the_live_seeder_is_reported_against_its_pin() -> None:
    """The pin test of the tree: a seeder edit shows here as a report item with the instruction, and never fails."""
    with pytest.warns(UserWarning) as caught:
        outcome = settle(live_hashes(SCRIPTS, fmt.SEEDER_PIN), fmt.SEEDER_PIN, fmt.SEEDER_PIN_HISTORY)
    (message,) = [str(w.message) for w in caught]
    assert rm.parse_report_line(message.splitlines()[0])["name"] == NAME
    assert outcome.verdict in (rm.OK, rm.REPORT) and (outcome.verdict == rm.OK) == (INSTRUCTION not in message)


def test_every_file_the_seeder_reads_is_pinned() -> None:
    for standin in (False, True):
        files = fmt.seeder_files(SCRIPTS, standin=standin)
        assert files and all(f.is_file() for f in files), f"a seeder file is missing: {files}"
        assert {f.name for f in files} <= set(fmt.SEEDER_PIN), "a file the cache records is not in SEEDER_PIN"


def test_the_pinned_files_are_the_two_seeders_and_the_standin() -> None:
    assert set(fmt.SEEDER_PIN) == {*fmt.REAL_SEEDER, *fmt.STANDIN_SEEDER} and isinstance(fmt.SEED_FORMAT, int)


def _pinned(tmp_path: Path) -> tuple[dict[str, str], dict[str, str | None]]:
    for name, text in (("a.py", "one"), ("b.py", "two")):
        (tmp_path / name).write_text(text)
    pinned = {n: hashlib.sha256((tmp_path / n).read_bytes()).hexdigest() for n in ("a.py", "b.py")}
    return pinned, live_hashes(tmp_path, pinned)


def test_an_unchanged_seeder_is_ok(tmp_path: Path) -> None:
    pinned, live = _pinned(tmp_path)
    with pytest.warns(UserWarning) as caught:
        out = settle(live, pinned)
    assert out.verdict == rm.OK and out.value == 0 and "verdict: ok" in str(caught[0].message)


def test_a_changed_seeder_file_is_reported_with_the_instruction_and_passes(tmp_path: Path) -> None:
    pinned, _ = _pinned(tmp_path)
    (tmp_path / "b.py").write_text("two, edited")
    with pytest.warns(UserWarning) as caught:
        out = settle(live_hashes(tmp_path, pinned), pinned)
    message = str(caught[0].message)
    assert out.verdict == rm.REPORT and out.value == 1 and "verdict: report" in message
    assert INSTRUCTION in message and "b.py: hash differs from the pin" in message and "a.py" not in message.split(INSTRUCTION)[1]


def test_every_file_changed_or_gone_still_reports_and_does_not_fail(tmp_path: Path) -> None:
    pinned, _ = _pinned(tmp_path)
    (tmp_path / "a.py").write_text("changed")
    (tmp_path / "b.py").unlink()
    with pytest.warns(UserWarning) as caught:
        out = settle(live_hashes(tmp_path, pinned), pinned)
    assert out.value == 2 and not out.failed and "b.py: missing" in str(caught[0].message)


def test_a_scan_that_hashed_nothing_fails(tmp_path: Path) -> None:
    pinned = {"a.py": "0" * 64}
    with pytest.raises(AssertionError, match="vacuous"):
        settle(live_hashes(tmp_path, pinned), pinned)


def test_a_run_appends_the_line_to_the_job_summary_and_the_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pinned, live = _pinned(tmp_path)
    summary, history = tmp_path / "summary.md", tmp_path / "history.json"
    monkeypatch.setenv(count.SUMMARY_ENV, str(summary))
    monkeypatch.setenv(HISTORY_ENV, str(history))
    monkeypatch.setenv(count.LABEL_ENV, "abc123")
    with pytest.warns(UserWarning):
        settle(live, pinned)
    assert [r["label"] for r in json.loads(history.read_text())] == ["abc123"]
    assert f"{NAME} value=" in summary.read_text()


def test_the_pin_is_derived_from_its_history_and_names_the_format_it_was_taken_at() -> None:
    assert fmt.SEEDER_PIN == {n: h[-1][1] for n, h in fmt.SEEDER_PIN_HISTORY.items()}
    assert fmt.SEEDER_PIN_FORMAT == max(h[-1][0] for h in fmt.SEEDER_PIN_HISTORY.values())
    assert fmt.SEEDER_PIN_FORMAT <= fmt.SEED_FORMAT, "a pin cannot have been taken at a format that does not exist yet"
    assert all(hist and [f for f, _ in hist] == sorted(f for f, _ in hist) for hist in fmt.SEEDER_PIN_HISTORY.values()), "oldest first"


def test_the_live_pin_history_has_no_unbumped_repin_at_rest() -> None:
    assert unbumped(fmt.SEEDER_PIN_HISTORY) == []


def test_a_pin_updated_without_a_bump_is_reported_and_one_after_a_bump_is_not(tmp_path: Path) -> None:
    pinned, live = _pinned(tmp_path)
    history = {"a.py": ((1, "x"), (1, pinned["a.py"])), "b.py": ((1, "y"), (2, pinned["b.py"]))}
    assert unbumped(history) == ["a.py"]
    with pytest.warns(UserWarning) as caught:
        out = settle(live, pinned, history)
    message = str(caught[0].message)
    assert out.verdict == rm.REPORT and out.value == 1, "the files match their pin and the re-pin is still the item"
    assert UNBUMPED in message and "a.py: pinned again at SEED_FORMAT 1" in message and "b.py" not in message
    assert INSTRUCTION not in message, "the files themselves are unchanged"
    assert not out.failed


def test_a_first_pin_and_an_unchanged_repin_are_not_reported(tmp_path: Path) -> None:
    assert unbumped({"a.py": ((1, "x"),), "b.py": ((1, "x"), (1, "x"))}) == []
