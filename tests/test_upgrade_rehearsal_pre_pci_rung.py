# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pre-PCI rung of release Step 6e is read on its own, in report mode (nexus-518aj).

Sam's 2026-12-07 ruling put every ``nx upgrade`` ceiling at 600 s for engine 0.1.208's boot-floor wait, which no
longer sits below the 460-662 s the rung scan took before the nexus-mjmjl fix. The 7.76.0 start therefore reads
the one step the regression lived in, ``nx upgrade``'s "Run the upgrade ladder's data steps", from the step
durations ``nx upgrade`` prints itself, and records it against Sam's 420 s line. RDR-258 rule (h): a new
accounting check lands in report mode, so the reading goes to the verdict and the table and fails nothing.
The tests render those durations with the real ``StepReporter`` so a change to its wording breaks here, not
silently in a release run.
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
    failed = f"Summary: 1 step(s) in 5 m 00 s, 1 failed\n   1. {ur.PRE_PCI_RUNG_STEP}  5 m 00 s  (failed)"
    assert ur.rung_seconds(failed) == 300.0


def test_sams_line_is_420_and_there_is_no_alarm_constant() -> None:
    # Sam set 420 s on 2026-12-10 (nexus-518aj); it stays a report-only line, and no alarm
    # value is invented for it. A change to either goes red here so the SKILL text and the verdict move with it.
    assert ur.PRE_PCI_RUNG_CEILING_S == 420.0
    assert not hasattr(ur, "PRE_PCI_RUNG_ALARM_S")


@pytest.mark.parametrize(
    ("seconds", "state"),
    [(103.0, "within"), (420.0, "within"), (470.0, "over"), (None, "unreadable")],
)
def test_the_report_names_within_over_or_unreadable(
    seconds: float | None, state: str
) -> None:
    text = (
        "no summary here"
        if seconds is None
        else _summary({ur.PRE_PCI_RUNG_STEP: seconds})
    )
    rung = ur.pre_pci_rung_report("7.76.0", text, upgrade_ok=True)
    assert rung is not None
    assert rung["state"] == state and rung["step"] == LADDER
    assert rung["ceiling_s"] == ur.PRE_PCI_RUNG_CEILING_S
    assert rung["seconds"] == (
        None if seconds is None else pytest.approx(seconds, abs=0.6)
    )


@pytest.mark.parametrize("version", ["8.0.0", "8.6.0", "7.99.0", "8.2.0+engine-first"])
def test_only_the_pre_pci_start_is_reported(version: str) -> None:
    text = _summary({ur.PRE_PCI_RUNG_STEP: 500.0})
    assert ur.pre_pci_rung_report(version, text, upgrade_ok=True) is None


def test_a_failed_upgrade_has_no_rung_report() -> None:
    assert ur.pre_pci_rung_report("7.76.0", "", upgrade_ok=False) is None


@pytest.mark.parametrize("seconds", [470.0, None])
def test_the_report_goes_to_the_verdict_and_the_table_and_fails_nothing(
    seconds: float | None,
) -> None:
    text = "garbled" if seconds is None else _summary({ur.PRE_PCI_RUNG_STEP: seconds})
    rung = ur.pre_pci_rung_report("7.76.0", text, upgrade_ok=True)
    v = ur.build_verdict(
        from_version="7.76.0",
        target="wheel w",
        steps=_steps(),
        findings=[],
        prepare=PREPARED,
        floor=50_000,
        pre_pci_rung=rung,
    )
    assert v["state"] == "PASSED" and v["passed"] and v["findings"] == []
    assert v["pre_pci_rung"] == rung
    table = ur.format_table(v)
    assert "pre-PCI rung (report only)" in table and "finding:" not in table
    if seconds is None:
        assert "not readable" in table
    else:
        assert "470 s, OVER the 420 s ceiling" in table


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


# --- the data-move wait runs inside the ladder step; the reading is the rung scan alone (nexus-zzbtl, 6e A3) -----------------------


def _with_wait(step_s: float, wait_s: float, phases: dict[str, float] | None = None) -> str:
    """What ``nx upgrade`` prints when its data-move wait runs inside the ladder step: the wait's phase lines, then the summary."""
    phases = phases if phases is not None else {"rdr229-stamp-chunks": wait_s - 20.0, "unsplit": 20.0}
    lines = [f"  {ur.DATA_MOVE_WAIT_OPENING}; waiting for it, then restarting it once."]
    lines += [f"data-move phase {n}: {s:.1f}s" for n, s in phases.items()] + [f"data-move wait total: {wait_s:.1f}s"]
    return "\n".join(lines + [_summary({"Check for client-side migrations": 1.0, ur.PRE_PCI_RUNG_STEP: step_s})])


def test_a_long_data_move_wait_inside_a_short_rung_scan_reads_as_the_rung_scan() -> None:
    # tonight's 7.76.0 shape: the step took 826 s, 700 s of it the data-move wait; the rung scan was 126 s
    rung = ur.pre_pci_rung_report("7.76.0", _with_wait(826.0, 700.0), upgrade_ok=True)
    assert rung is not None
    assert rung["seconds"] == pytest.approx(126.0, abs=1.0)
    assert rung["state"] == "within", "a 126 s scan is within 420 s however long the moves ran"
    assert rung["step_seconds"] == pytest.approx(826.0, abs=1.0) and rung["data_move_wait_s"] == 700.0
    assert rung["reason"] is None


def test_a_slow_rung_scan_is_still_over_the_line_with_a_wait_inside_the_step() -> None:
    rung = ur.pre_pci_rung_report("7.76.0", _with_wait(1300.0, 700.0), upgrade_ok=True)
    assert rung is not None and rung["seconds"] == pytest.approx(600.0, abs=1.0) and rung["state"] == "over"


def test_without_a_wait_the_reading_is_the_whole_step() -> None:
    rung = ur.pre_pci_rung_report("7.76.0", _summary({ur.PRE_PCI_RUNG_STEP: 195.0}), upgrade_ok=True)
    assert rung is not None and rung["seconds"] == pytest.approx(195.0, abs=0.6)
    assert rung["data_move_wait_s"] is None, "no wait printed is not a wait of zero seconds"


def test_a_wait_longer_than_the_steps_own_rounding_is_unreadable_and_says_why() -> None:
    # the wait outside the step, a foreign or stale log: a wait of 900 s cannot sit inside a step of 13 m 46 s
    rung = ur.pre_pci_rung_report("7.76.0", _with_wait(826.0, 900.0), upgrade_ok=True)
    assert rung is not None and rung["state"] == "unreadable" and rung["seconds"] is None
    assert "900" in rung["reason"] and "826" in rung["reason"]
    assert "not readable" in ur.format_pre_pci_rung(rung) and "900" in ur.format_pre_pci_rung(rung)


@pytest.mark.parametrize(
    ("step_s", "wait_s", "state"),
    [(100.0, 100.4, "within"), (100.0, 100.6, "unreadable"),   # "1 m 40 s": rounded to the second, so half a second
     (30.0, 30.04, "within"), (30.0, 30.2, "unreadable"),       # "30.0 s": rounded to a tenth
     (3720.0, 3775.0, "within"), (3720.0, 3790.0, "unreadable")],   # "1 h 02 m": seconds dropped, so up to 59.5 s under
)
def test_the_clamp_allows_only_the_rounding_of_the_form_the_step_was_printed_in(step_s: float, wait_s: float, state: str) -> None:
    rung = ur.pre_pci_rung_report("7.76.0", _with_wait(step_s, wait_s), upgrade_ok=True)
    assert rung is not None and rung["state"] == ("within" if state == "within" else "unreadable")
    assert (rung["seconds"] == 0.0) if state == "within" else (rung["seconds"] is None)


def test_a_wait_that_opened_and_printed_no_total_is_unreadable_and_not_zero() -> None:
    cut = _with_wait(826.0, 700.0).replace("data-move wait total: 700.0s\n", "")
    assert ur.data_move_wait_seconds(cut) is None and ur.data_move_wait_opened(cut)
    rung = ur.pre_pci_rung_report("7.76.0", cut, upgrade_ok=True)
    assert rung is not None and rung["state"] == "unreadable" and rung["seconds"] is None
    assert "total" in rung["reason"]
    assert not ur.data_move_wait_opened(_summary({ur.PRE_PCI_RUNG_STEP: 5.0}))


def test_the_table_line_keeps_its_form_and_says_what_was_taken_out() -> None:
    rung = ur.pre_pci_rung_report("7.76.0", _with_wait(826.0, 700.0), upgrade_ok=True)
    line = ur.format_pre_pci_rung(rung)
    assert line.startswith("pre-PCI rung (report only): 126 s, within the 420 s ceiling")
    assert "826 s" in line and "700 s" in line, "the step and the wait it excludes are named"
    plain = ur.format_pre_pci_rung(ur.pre_pci_rung_report("7.76.0", _summary({ur.PRE_PCI_RUNG_STEP: 470.0}), upgrade_ok=True))
    assert plain == "pre-PCI rung (report only): 470 s, OVER the 420 s ceiling"


def test_the_phase_lines_are_read_into_the_start_record() -> None:
    text = _with_wait(826.0, 700.0, {"rdr229-stamp-chunks": 534.2, "engine-restart": 6.0, "pci-reconcile": 101.8, "unsplit": 58.0})
    assert ur.data_move_phases(text) == {
        "rdr229-stamp-chunks": 534.2, "engine-restart": 6.0, "pci-reconcile": 101.8, "unsplit": 58.0,
    }
    assert ur.data_move_wait_seconds(text) == 700.0
    assert ur.data_move_phases(_summary({ur.PRE_PCI_RUNG_STEP: 5.0})) == {}
    assert ur.data_move_wait_seconds("") is None


def test_the_verdict_carries_the_phases_and_they_fail_nothing() -> None:
    phases = {"rdr229-stamp-chunks": 600.0, "unsplit": 100.0}
    v = ur.build_verdict(
        from_version="7.76.0", target="wheel w", steps=_steps(), findings=[], prepare=PREPARED, floor=50_000,
        data_move_phases=phases,
    )
    assert v["state"] == "PASSED" and v["data_move_phases"] == phases
    assert ur.build_verdict(
        from_version="8.0.0", target="wheel w", steps=_steps(), findings=[], prepare=PREPARED, floor=50_000,
    )["data_move_phases"] == {}


def test_the_opening_line_constant_is_the_one_the_wait_prints() -> None:
    from nexus.upgrade_data_move_wait import ENGAGED_OPENING  # noqa: PLC0415 — the owner of the line

    assert ur.DATA_MOVE_WAIT_OPENING == ENGAGED_OPENING


def test_every_row_of_the_step_summary_is_read_with_its_seconds() -> None:
    text = _summary({"Check for client-side migrations": 1.0, ur.PRE_PCI_RUNG_STEP: 826.0, "Update the plugins": 3725.0})
    rows = ur.step_rows(text)
    assert list(rows) == ["Check for client-side migrations", ur.PRE_PCI_RUNG_STEP, "Update the plugins"]
    assert rows["Check for client-side migrations"] == 1.0 and rows[ur.PRE_PCI_RUNG_STEP] == 826.0
    assert rows["Update the plugins"] == 3720.0
    assert ur.step_rows("") == {} and ur.step_rows("no summary") == {}


def test_a_phase_name_with_spaces_and_colons_is_kept_and_duplicates_add_up() -> None:
    text = "\n".join([
        "data-move phase rdr229-fkvalidate-chunks-leaf-*:blocked: 10.0s",
        "data-move phase a b c : d: 2.5s",
        "data-move phase a b c : d: 1.5s",
        "data-move wait total: 14.0s",
    ])
    assert ur.data_move_phases(text) == {"rdr229-fkvalidate-chunks-leaf-*:blocked": 10.0, "a b c : d": 4.0}


def test_the_split_check_records_the_sum_beside_the_total_and_flags_over_a_second() -> None:
    ok = ur.data_move_split_check(_with_wait(826.0, 700.0, {"a": 680.0, "unsplit": 20.4}))
    assert ok == {"phases_sum_s": 700.4, "total_s": 700.0, "mismatch": False, "unparsed": []}
    bad = ur.data_move_split_check(_with_wait(826.0, 700.0, {"a": 600.0, "unsplit": 20.0}))
    assert bad["mismatch"] is True and bad["phases_sum_s"] == 620.0
    assert ur.data_move_split_check(_summary({ur.PRE_PCI_RUNG_STEP: 5.0})) is None, "no wait, nothing to check"


def test_a_phase_line_of_the_wrong_shape_is_not_dropped_silently() -> None:
    text = "data-move phase a: 5.0s\ndata-move phase b: soon\ndata-move phase c 7s\ndata-move wait total: 5.0s"
    check = ur.data_move_split_check(text)
    assert check["mismatch"] is True
    assert check["unparsed"] == ["data-move phase b: soon", "data-move phase c 7s"]


def test_the_verdict_carries_the_wait_the_step_rows_and_the_split_check_for_any_start() -> None:
    v = ur.build_verdict(
        from_version="8.2.0", target="wheel w", steps=_steps(), findings=[], prepare=PREPARED, floor=50_000,
        data_move_phases={"a": 1.0}, data_move_wait_s=1.0, upgrade_step_seconds={"x": 2.0},
        data_move_split_check={"phases_sum_s": 1.0, "total_s": 1.0, "mismatch": False, "unparsed": []},
    )
    assert v["data_move_wait_s"] == 1.0 and v["upgrade_step_seconds"] == {"x": 2.0}
    assert v["data_move_phases_sum_s"] == 1.0 and v["data_move_phases_mismatch"] is False
    bare = ur.build_verdict(from_version="8.2.0", target="wheel w", steps=_steps(), findings=[], prepare=PREPARED, floor=50_000)
    assert bare["data_move_wait_s"] is None and bare["upgrade_step_seconds"] == {}
    assert bare["data_move_phases_sum_s"] is None and bare["data_move_phases_mismatch"] is None


def test_a_mismatched_split_shows_in_the_table_and_fails_nothing() -> None:
    v = ur.build_verdict(
        from_version="8.2.0", target="wheel w", steps=_steps(), findings=[], prepare=PREPARED, floor=50_000,
        data_move_phases={"a": 600.0}, data_move_wait_s=700.0,
        data_move_split_check={"phases_sum_s": 600.0, "total_s": 700.0, "mismatch": True, "unparsed": []},
    )
    assert v["state"] == "PASSED" and v["findings"] == []
    assert "data-move split (record only)" in ur.format_table(v) and "600" in ur.format_table(v)


def test_a_split_with_many_phases_is_judged_within_its_own_rounding_not_a_flat_second() -> None:
    phases = {f"p{i}": 10.1 for i in range(30)}
    near = ur.data_move_split_check(_with_wait(900.0, 301.5, phases))  # sum 303.0: 1.5 s off, within 30 tenths-halves (1.55 s)
    assert near["mismatch"] is False
    far = ur.data_move_split_check(_with_wait(900.0, 301.0, phases))  # 2.0 s off: over 1.55 s
    assert far["mismatch"] is True


def test_a_mismatch_with_no_total_says_so_in_the_table_and_never_prints_none() -> None:
    v = ur.build_verdict(
        from_version="8.2.0", target="wheel w", steps=_steps(), findings=[], prepare=PREPARED, floor=50_000,
        data_move_phases={"a": 600.0}, data_move_wait_s=None,
        data_move_split_check={"phases_sum_s": 600.0, "total_s": None, "mismatch": True, "unparsed": []},
    )
    table = ur.format_table(v)
    assert "the wait printed no total" in table and "None" not in table.split("data-move split", 1)[1].splitlines()[0]
