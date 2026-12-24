# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""A reboot goes through the same continuations (nexus-7t5q1): --handoffs-only writes the records, --from-plan
starts the sessions again from the plan, and what a roll or a failed launch leaves in that plan."""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from tests._restart_fake_clock import fake_clock
from tests._restart_continuation import (
    _accepted, _entry, _from_plan, _from_plan_box, _launch_line_args, _log, _planned, _restart_env, _session,
    _show_fails, crs, held,
)


def test_handoffs_only_records_for_a_day_and_restarts_nothing(crs, monkeypatch, tmp_path) -> None:
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    now = fake_clock(crs, monkeypatch)[0]

    def handoffs(found, *_a, **_k) -> dict:
        return {x["sessionId"]: _accepted(crs, x) for x in found}

    monkeypatch.setattr(crs, "write_handoffs", handoffs)
    monkeypatch.setattr(crs, "run_when_idle", lambda *_a, **_k: pytest.fail("restarted"))
    a = argparse.Namespace(fresh=True, wait=1, handoff_timeout=1, nx=None, fallback_resume=False, handoffs_only=True,
                           repo=str(tmp_path), endpoint="")
    assert crs._roll(a, [s], [s], [], {"idle"}, None) == 0
    record = json.loads((tmp_path / "cfg" / "continuations" / "i7" / "expected.json").read_text())
    assert record["expires_at"] == pytest.approx(now + 24 * 3600)
    assert f"claude-restart-sessions --from-plan {plan_file}" in _log(tmp_path)


@pytest.mark.parametrize(("meanwhile", "expect"), [
    ("nothing", "fresh"), ("edited", "resume"), ("prompted", "resume"), ("read", "consumer"),
])
def test_from_plan_starts_fresh_only_on_an_unchanged_unread_continuation(
    crs, monkeypatch, tmp_path, meanwhile: str, expect: str,
) -> None:
    s, plan_file, path = _planned(crs, monkeypatch, tmp_path)
    monkeypatch.setattr(crs, "check_unavailable", lambda: "")
    directory = tmp_path / "cfg" / "continuations" / "i7"
    if meanwhile == "edited":
        Path(path).write_text("changed", encoding="utf-8")
    elif meanwhile == "prompted":
        monkeypatch.setattr(crs, "prompt_count", lambda _sid: 2)
    elif meanwhile == "read":
        os.rename(directory / "expected.json", directory / "consumed-reader-sid.json")
    else:
        (directory / "expected.json").unlink()  # pruned or lost over the reboot: --from-plan writes it again
    windows: list[str] = []
    registered = {"sessionId": {"fresh": "new-sid", "resume": "old-sid", "consumer": "reader-sid"}[expect],
                  "pid": 999, "kind": "interactive", "tmux": "vibes:@2.%9"}

    def tmux_run(*a) -> subprocess.CompletedProcess:
        if a[0] == "new-window":
            windows.append(a[-1])
            (tmp_path / "sessions" / "new.json").write_text(json.dumps(registered), encoding="utf-8")
        return subprocess.CompletedProcess(a, 0, "%9\n", "")

    monkeypatch.setattr(crs, "tmux_run", tmux_run)
    monkeypatch.setattr(crs, "alive", lambda pid: pid == 999)
    monkeypatch.setattr(crs, "_resumed", lambda d, _p, pane: {**d, "pane": pane})
    monkeypatch.setattr(crs, "transcript_has", lambda *_a: True)
    checked: list[str] = []
    monkeypatch.setattr(crs, "note_verification", lambda _n, _s, sid: checked.append(sid))
    fake_clock(crs, monkeypatch)

    assert crs.revive_plan(_from_plan(plan_file)) == 0

    assert len(windows) == 1
    args = shlex.split(windows[0].split(" && ", 1)[1].rsplit(";", 1)[0])
    if expect == "fresh":
        assert args[:2] == ["NX_RESTART_CONTINUATION_CHECK=1", "NX_SEAT=wren"] and "--resume" not in args
        assert args[-1] == crs._cont().first_prompt(s["continuation"]["nonce"])
        assert checked == ["new-sid"]
        assert (directory / "expected.json").exists()
        assert "(1 fresh, 0 verified, 0 resumed)" in _log(tmp_path)
    else:
        assert args[args.index("--resume") + 1] == registered["sessionId"]
        assert not any(x.startswith("NX_RESTART_CONTINUATION_CHECK") for x in args)
        assert checked == [] and "(0 fresh, 0 verified, 1 resumed)" in _log(tmp_path)


def _reboot_again(tmp_path: Path) -> None:
    for f in (tmp_path / "sessions").glob("*.json"):
        f.unlink()


def test_a_second_run_from_a_plan_resumes_the_successor_and_never_replays_the_handoff(
        crs, monkeypatch, tmp_path, held) -> None:
    """The record is not renamed in this box (the check is stubbed), so it is the plan that says who took over."""
    _s, plan_file, path = _planned(crs, monkeypatch, tmp_path)
    windows = _from_plan_box(crs, monkeypatch, tmp_path)
    assert crs.revive_plan(_from_plan(plan_file)) == 0
    assert json.loads(plan_file.read_text())["sessions"][0]["successor"] == {"sessionId": "new-sid", "generation": 4}

    assert crs.revive_plan(_from_plan(plan_file)) == 0  # still live: nothing to do, and not a failure
    assert len(windows) == 1 and "session new-sid is already live" in _log(tmp_path)

    held["generation"] = 4
    _reboot_again(tmp_path)
    assert crs.revive_plan(_from_plan(plan_file)) == 0
    args = shlex.split(windows[1].split(" && ", 1)[1].rsplit(";", 1)[0])
    assert args[args.index("--resume") + 1] == "new-sid" and path not in windows[1]

    held["generation"] = 5
    _reboot_again(tmp_path)
    assert crs.revive_plan(_from_plan(plan_file)) == 0, "a third reboot still knows the generation"
    assert len(windows) == 3 and "--resume new-sid" in windows[2]


@pytest.mark.parametrize(("spoil", "said"), [
    ("held-again", "SKIP wren: i7 was held again since the plan was written: generation 5, the plan knows of 3"),
    ("lookup-fails", "SKIP wren: could not check whether i7 was held again (nx identity show failed"),
])
def test_from_plan_leaves_a_seat_alone_that_it_cannot_say_is_still_the_planned_one(
        crs, monkeypatch, tmp_path, held, spoil: str, said: str) -> None:
    _s, plan_file, _path = _planned(crs, monkeypatch, tmp_path)
    windows = _from_plan_box(crs, monkeypatch, tmp_path)
    if spoil == "held-again":
        held["generation"] = 5
    else:
        _show_fails(crs, monkeypatch)
    assert crs.revive_plan(_from_plan(plan_file)) == 1
    assert windows == [] and said in _log(tmp_path)


def _rolled(crs, monkeypatch, tmp_path, *, why: str = "") -> tuple[dict, Path, str]:
    """One fresh restart of wren in a run with a plan; the new session's start check said *why* ("" = verified)."""
    _restart_env(crs, monkeypatch, tmp_path)
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    path = _accepted(crs, s)
    monkeypatch.setattr(crs, "transcript_has", lambda *_a: True)
    monkeypatch.setattr(crs, "verification", lambda *_a, **_k: why)
    assert crs.restart(s, path) is True
    monkeypatch.setattr(crs, "PLAN_PATH", "")
    return s, plan_file, path


def test_a_roll_records_the_successor_in_its_plan_once_its_start_check_verified(crs, monkeypatch, tmp_path) -> None:
    _s, plan_file, _path = _rolled(crs, monkeypatch, tmp_path)
    assert _entry(plan_file)["successor"] == {"sessionId": "new-sid", "generation": 4}


@pytest.mark.parametrize("why", [
    "its start check refused it", "the start check never used its record (it is off, or did not run)",
], ids=["refused", "never-ran"])
def test_an_unverified_fresh_launch_is_started_fresh_again_from_the_plan_never_resumed(
        crs, monkeypatch, tmp_path, held, why: str) -> None:
    """The session that was launched took over nothing: resuming it would put an empty conversation on the seat and
    leave the handoff unused."""
    s, plan_file, _path = _rolled(crs, monkeypatch, tmp_path, why=why)
    entry = _entry(plan_file)
    assert "successor" not in entry and entry["launched"] == {"sessionId": "new-sid", "generation": 4}

    held["generation"] = 4  # the launched process had bound the seat
    _reboot_again(tmp_path)
    windows = _from_plan_box(crs, monkeypatch, tmp_path, sid="third-sid")
    assert crs.revive_plan(_from_plan(plan_file)) == 0

    args = _launch_line_args(windows[0])
    assert "--resume" not in args and args[-1] == crs._cont().first_prompt(s["continuation"]["nonce"])
    record = json.loads((tmp_path / "cfg" / "continuations" / "i7" / "expected.json").read_text())
    assert record["generation"] == 4, "the check wants the launch to hold the next generation after this one"
    assert "session new-sid was launched from its handoff and not verified; starting fresh on it again" in _log(tmp_path)
    assert _entry(plan_file)["successor"] == {"sessionId": "third-sid", "generation": 5}


@pytest.mark.parametrize("seatless", [
    {"kind": "ephemeral", "name": None}, {},
], ids=["no-seat", "no-identity"])
def test_a_cat_launch_is_resumed_from_the_plan_and_said_to_have_started_unverified(
        crs, monkeypatch, tmp_path, held, seatless: dict) -> None:
    """No start check runs for it, so it can never verify; it is still the session that did the work since the roll."""
    held.update(seatless) if seatless else held.clear()
    _s, plan_file, path = _rolled(crs, monkeypatch, tmp_path, why="never asked")
    successor = _entry(plan_file)["successor"]
    assert (successor["sessionId"], successor["unverified"]) == ("new-sid", True)

    for reboot in (1, 2):  # the mark survives the resume that the first one records
        _reboot_again(tmp_path)
        windows = _from_plan_box(crs, monkeypatch, tmp_path)
        assert crs.revive_plan(_from_plan(plan_file)) == 0, reboot
        args = _launch_line_args(windows[0])
        assert args[args.index("--resume") + 1] == "new-sid" and path not in windows[0]
    said = _log(tmp_path)
    assert said.count("wren: resuming new-sid (started unverified: no identity/seat)") == 2
    assert said.count("(0 fresh, 0 verified, 1 resumed); started unverified: wren") == 2


def test_an_unverified_launch_with_no_good_handoff_left_resumes_the_old_session_and_says_so(
        crs, monkeypatch, tmp_path, held) -> None:
    _s, plan_file, path = _rolled(crs, monkeypatch, tmp_path, why="its start check refused it")
    Path(path).write_text("changed", encoding="utf-8")
    held["generation"] = 4
    _reboot_again(tmp_path)
    windows = _from_plan_box(crs, monkeypatch, tmp_path, sid="old-sid")
    assert crs.revive_plan(_from_plan(plan_file)) == 0
    args = _launch_line_args(windows[0])
    assert args[args.index("--resume") + 1] == "old-sid"
    said = _log(tmp_path)
    assert "resuming, not fresh: its continuation file changed" in said
    assert "session new-sid was launched from its handoff and not verified" in said


def test_an_unverified_launch_that_is_still_running_is_left_for_the_operator(crs, monkeypatch, tmp_path, held) -> None:
    _s, plan_file, _path = _rolled(crs, monkeypatch, tmp_path, why="its start check refused it")
    held["generation"] = 4
    windows = _from_plan_box(crs, monkeypatch, tmp_path)
    assert crs.revive_plan(_from_plan(plan_file)) == 1
    assert windows == [] and "session new-sid, launched from its handoff and not verified, is still running" in _log(tmp_path)


def test_a_launch_that_never_registers_is_still_counted_as_having_held_the_seat(
        crs, monkeypatch, tmp_path, held) -> None:
    _restart_env(crs, monkeypatch, tmp_path)
    monkeypatch.setattr(crs, "tmux", lambda *_a: None)
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    with pytest.raises(crs.RelaunchStalled):
        crs.restart(s, _accepted(crs, s))
    assert _entry(plan_file)["launched"] == {"sessionId": "", "generation": 4}
    said = _log(tmp_path)
    assert f"claude-restart-sessions --from-plan {plan_file} --only wren" in said and "give it `cat" not in said


def test_a_fresh_session_that_never_took_its_prompt_is_relaunched_through_the_check_not_by_hand(
        crs, monkeypatch, tmp_path, held) -> None:
    _restart_env(crs, monkeypatch, tmp_path)
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    monkeypatch.setattr(crs, "transcript_has", lambda *_a: False)
    assert crs.restart(s, _accepted(crs, s)) is False
    said = _log(tmp_path)
    assert f"exit what runs in %1, then run: claude-restart-sessions --from-plan {plan_file} --only wren" in said
    assert "give it `cat" not in said


def test_an_unverified_launch_that_stalls_points_back_at_the_old_session(crs, monkeypatch, tmp_path, held) -> None:
    """No identity or seat: there is no check to relaunch it through."""
    held.clear()
    _restart_env(crs, monkeypatch, tmp_path)
    monkeypatch.setattr(crs, "tmux", lambda *_a: None)
    s = _session(tmp_path)
    with pytest.raises(crs.RelaunchStalled):
        crs.restart(s, _accepted(crs, s))
    said = _log(tmp_path)
    assert "claude --resume old-sid" in said and "give it `cat" not in said and "--from-plan" not in said
