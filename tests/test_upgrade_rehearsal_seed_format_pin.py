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

Value: the number of seeder files whose hash differs from the pin (0 at rest). Alarm line: the number of pinned files, which the value
cannot pass, so this check reports and never fails on a change; a missing seeder file counts as a change, and a scan that hashed no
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


def assess(live: Mapping[str, str | None], pinned: Mapping[str, str], env: count.Environment | None = None) -> count.Assessment:
    changed = sorted(n for n in pinned if live.get(n) != pinned[n])
    notes = [f"{n}: {'missing' if live.get(n) is None else 'hash differs from the pin'}" for n in changed]
    return count.assess(
        name=NAME, key=KEY, live_total=len(changed), pin=0, alarm_line=len(pinned),
        notes=([INSTRUCTION, *notes] if changed else []),
        previous_runs=env.previous if env else (), label=env.label if env else "",
        unit="changed seeder files", context="nexus-zzbtl; report only, the line is the file count",
        directive="Bump SEED_FORMAT in scripts/upgrade_rehearsal_seed_format.py if the seeder's output changed, then update SEEDER_PIN.",
    )


def settle(live: Mapping[str, str | None], pinned: Mapping[str, str]) -> count.Assessment:
    assert pinned and any(h is not None for h in live.values()), "no seeder file was hashed: the scan is vacuous"
    env = count.environment(KEY, HISTORY_ENV)
    outcome = assess(live, pinned, env)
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
        outcome = settle(live_hashes(SCRIPTS, fmt.SEEDER_PIN), fmt.SEEDER_PIN)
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
