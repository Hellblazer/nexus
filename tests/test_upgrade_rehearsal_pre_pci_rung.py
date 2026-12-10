# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pre-PCI rung of release Step 6e is timed on its own, with its own ceiling (nexus-518aj).

Sam's 2026-12-07 ruling put every ``nx upgrade`` ceiling at 600 s for engine 0.1.208's boot-floor wait, which no
longer sits below the 460-662 s the rung scan took before the nexus-mjmjl fix. The 7.76.0 start therefore has a
second, tighter ceiling on the one step the regression lived in: ``nx upgrade``'s "Run the upgrade ladder's data
steps", read from the step durations ``nx upgrade`` prints itself. The tests render those durations with the real
``StepReporter`` so a change to its wording breaks here, not silently in a release run.
"""

from __future__ import annotations

import contextlib

import pytest

from nexus.progress.step_report import StepReporter, format_duration
from tests.test_upgrade_rehearsal_gate import PREPARED, _steps, ur

LADDER = "Run the upgrade ladder's data steps"


def _summary(durations: dict[str, float]) -> str:
    """The text a real ``nx upgrade`` prints: each step's announce, its end line and the summary."""
    now = [0.0]
    out: list[str] = []
    reporter = StepReporter(
        len(durations),
        echo=out.append,
        tty=False,
        clock=lambda: now[0],
        ticker=lambda _s: contextlib.nullcontext(),
    )
    for what, seconds in durations.items():
        with reporter.step(what):
            now[0] += seconds
    reporter.summary()
    return "\n".join(out)


def test_the_rung_step_name_is_the_one_nx_upgrade_announces() -> None:
    from nexus.commands.upgrade import _upgrade_steps  # noqa: PLC0415 — the owner of the step titles

    titles = [
        what
        for what, _detail, _run in _upgrade_steps(
            dry_run=False,
            auto_mode=False,
            skip_t3=False,
            assume_yes=True,
            no_beads_prime=True,
        )
    ]
    assert ur.PRE_PCI_RUNG_STEP in titles


@pytest.mark.parametrize("seconds", [0.4, 12.0, 59.9, 195.0, 441.0, 3725.0])
def test_the_rung_seconds_are_read_from_nx_upgrades_own_summary(seconds: float) -> None:
    text = _summary(
        {
            "Check for client-side migrations": 1.0,
            ur.PRE_PCI_RUNG_STEP: seconds,
            "Update the plugins": 2.0,
        }
    )
    read = ur.rung_seconds(text)
    assert read is not None
    # the reporter rounds to the second from 60 s up, to a tenth below, and to the minute from an hour up
    assert read == pytest.approx(
        seconds, abs=0.06 if seconds < 60 else (0.6 if seconds < 3600 else 31)
    )
    assert format_duration(read) == format_duration(seconds)


def test_a_summary_with_no_rung_row_reads_as_none() -> None:
    assert ur.rung_seconds(_summary({"Update the plugins": 3.0})) is None
    assert ur.rung_seconds("") is None
    # a failed rung still reports its time
    assert (
        ur.rung_seconds(
            f"Summary: 1 step(s) in 5 m 00 s, 1 failed\n   1. {ur.PRE_PCI_RUNG_STEP}  5 m 00 s  (failed)"
        )
        == 300.0
    )


def test_the_ceiling_is_below_the_pre_fix_scan_and_below_the_whole_upgrade_ceiling() -> (
    None
):
    # nexus-mjmjl: 460-662 s before the rung-scan fix. The rung ceiling must still fail the 460.
    assert ur.PRE_PCI_RUNG_CEILING_S < 460.0
    assert ur.PRE_PCI_RUNG_CEILING_S < ur.UPGRADE_CEILINGS_S["pre-pci"]


def test_the_pre_fix_scan_fails_though_the_whole_upgrade_is_inside_600() -> None:
    # a rung of 470 s plus 20 s of other steps is a 490 s upgrade: under Sam's 600 s, over the rung's ceiling
    text = _summary(
        {
            "Check for client-side migrations": 5.0,
            ur.PRE_PCI_RUNG_STEP: 470.0,
            "Update the plugins": 15.0,
        }
    )
    findings = ur.pre_pci_rung_findings("7.76.0", text, upgrade_ok=True)
    assert len(findings) == 1
    assert (
        "470" in findings[0]
        and "nexus-mjmjl" in findings[0]
        and f"{ur.PRE_PCI_RUNG_CEILING_S:g}" in findings[0]
    )


def test_a_rung_inside_the_ceiling_passes() -> None:
    text = _summary({ur.PRE_PCI_RUNG_STEP: ur.PRE_PCI_RUNG_CEILING_S - 30.0})
    assert ur.pre_pci_rung_findings("7.76.0", text, upgrade_ok=True) == []


@pytest.mark.parametrize("version", ["8.0.0", "8.6.0", "7.99.0", "8.2.0+engine-first"])
def test_only_the_pre_pci_start_is_judged(version: str) -> None:
    text = _summary({ur.PRE_PCI_RUNG_STEP: 500.0})
    assert ur.pre_pci_rung_findings(version, text, upgrade_ok=True) == []


def test_an_unreadable_rung_is_a_finding_not_a_pass() -> None:
    # a run that timed nothing proves nothing (the vacuous-gate doctrine)
    findings = ur.pre_pci_rung_findings("7.76.0", "no summary here", upgrade_ok=True)
    assert len(findings) == 1 and "could not be read" in findings[0]


def test_a_failed_upgrade_adds_no_rung_finding() -> None:
    assert ur.pre_pci_rung_findings("7.76.0", "", upgrade_ok=False) == []


def test_the_verdict_carries_the_rung_and_fails_on_its_finding() -> None:
    text = _summary({ur.PRE_PCI_RUNG_STEP: 470.0})
    findings = ur.pre_pci_rung_findings("7.76.0", text, upgrade_ok=True)
    rung = ur.pre_pci_rung_record(text)
    v = ur.build_verdict(
        from_version="7.76.0",
        target="wheel w",
        steps=_steps(),
        findings=findings,
        prepare=PREPARED,
        floor=50_000,
        pre_pci_rung=rung,
    )
    assert v["state"] == "FAILED" and v["pre_pci_rung"] == {
        "step": LADDER,
        "seconds": 470.0,
        "ceiling_s": ur.PRE_PCI_RUNG_CEILING_S,
    }
    assert (
        f"pre-PCI rung: 470 s (ceiling {ur.PRE_PCI_RUNG_CEILING_S:g} s)"
        in ur.format_table(v)
    )


def test_a_verdict_without_a_rung_has_none_and_prints_no_line() -> None:
    v = ur.build_verdict(
        from_version="8.0.0",
        target="wheel w",
        steps=_steps(),
        findings=[],
        prepare=PREPARED,
        floor=50_000,
    )
    assert v["pre_pci_rung"] is None and "pre-PCI rung" not in ur.format_table(v)
