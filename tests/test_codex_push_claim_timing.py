# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-ti6rz; tests/test_codex_push_claim_live.py
"""Replay the shell outputs through the actual router without starting Codex or an engine."""
import json
import runpy
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import test_codex_push_claim_live as live


@pytest.mark.parametrize(("long", "seconds", "bad_poll", "expected"), [
    (False, 0, None, 0),
    (True, 30, None, 1230),
    (True, 1, None, None),
    (True, 30, "Process exited with code 1", None),
    (True, 30, "no shell status", None),
    (True, 30, "Process running with session ID 28", None),
])
def test_wait_schedule(long: bool, seconds: int, bad_poll: str | None, expected: int | None) -> None:
    now = 500
    reds: list[int] = []
    renewals: list[int] = []
    steps = live._wait_steps(
        "abc", Path("/tmp"), lambda ctx: reds.append(now - 500), long,
        clock=lambda: now, renew_seats=lambda: renewals.append(now - 500),
    )
    router = live.Router({"P": steps}, {"P": "start"})
    inputs = [{"type": "message", "role": "user", "content": "start"}]

    def reply(output: str) -> dict:
        inputs.append({"type": "function_call_output", "output": output})
        return router({"input": inputs})[0]

    assert router({"input": inputs})[0]["name"] == "exec_command"
    running = "Process running with session ID 27"
    request = reply(running)
    for i in range(41 if long else 0):
        assert not reds
        assert request["name"] == "write_stdin"
        assert json.loads(request["arguments"]) == {"session_id": 27, "chars": "", "yield_time_ms": 30000}
        now += seconds
        request = reply(bad_poll if i == 4 and bad_poll is not None else running)
        if router.errors:
            break
    if expected is None:
        assert not reds and router.errors
        if bad_poll is not None:
            assert renewals == [120]
            assert request["type"] == "message"
    else:
        assert reds == [expected] and not router.errors
        if not long:
            assert renewals == []
        assert json.loads(request["arguments"])["yield_time_ms"] == 15000
        reply("Process exited with code 1")
        assert router.ctx["wait-poll"] == "Process exited with code 1"
        assert reds == [expected]


@pytest.mark.parametrize("renew_fails", [False, True])
def test_long_wait_renews_seats_before_expiry(renew_fails: bool, capsys: pytest.CaptureFixture[str]) -> None:
    now = 0
    renewals: list[int] = []
    reds: list[int] = []

    def renew() -> None:
        renewals.append(now)
        if renew_fails:
            raise RuntimeError("test seat renewal failed")

    steps = live._wait_steps(
        "abc", Path("/tmp"), lambda ctx: reds.append(now), True, clock=lambda: now, renew_seats=renew,
    )
    router = live.Router({"P": steps}, {"P": "start"})
    inputs = [{"type": "message", "role": "user", "content": "start"}]
    for _ in range(42):
        inputs.append({"type": "function_call_output", "output": "Process running with session ID 27"})
        router({"input": inputs})
        if router.errors:
            break
        now += 30
    heartbeats = capsys.readouterr().err.splitlines()
    if renew_fails:
        assert renewals == [120] and not reds and not heartbeats
        assert router.errors == ["progress-4: RuntimeError: test seat renewal failed"]
    else:
        assert not router.errors and reds == [1230]
        assert renewals == list(range(120, 1201, 120))
        assert heartbeats == [f"Scenario A: nx ci wait still running after {elapsed}s" for elapsed in renewals]


def test_long_wait_requires_prerequisites(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NX_PUSH_CLAIM_REQUIRED", raising=False)
    monkeypatch.delenv("NX_CODEX_GATE_REQUIRED", raising=False)
    monkeypatch.setenv("NX_PUSH_CLAIM_LONG_WAIT", "1")
    harness = runpy.run_path(live.__file__)
    assert harness["REQUIRED"]
    with pytest.raises(pytest.fail.Exception, match="missing Codex"):
        harness["_unavailable"]("missing Codex")


@pytest.mark.parametrize("verdict", ["pass", "finding", None])
def test_long_wait_completion_requires_passing_scenario_a_evidence(
    verdict: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(live, "CODEX", Path("/tmp/codex"))
    monkeypatch.setattr(live, "LONG_WAIT", True)
    monkeypatch.setattr(live, "jar_freshness_skip_reason", lambda: None)
    monkeypatch.setattr(live, "_ran", ["A", "B", "C", "6", "8"])
    request = SimpleNamespace(session=SimpleNamespace(items=[
        SimpleNamespace(path=Path(live.__file__), name=f"scenario-{scenario}") for scenario in ("A", "B", "C")
    ]))
    evidence = live.Evidence(tmp_path / "evidence.jsonl", live.Redactor())
    if verdict is not None:
        evidence.record("A", "9.real-wait", verdict)
    if verdict == "pass":
        live.test_the_live_cases_ran(request, evidence)
        assert evidence.steps[-1] == ("-", "summary", "pass")
    else:
        with pytest.raises(AssertionError, match=r"A/9\.real-wait"):
            live.test_the_live_cases_ran(request, evidence)
        assert evidence.steps[-1] == ("-", "summary", "fail")


@pytest.mark.parametrize(("hold_text", "exit_text", "failure"), [
    ("abc failure: early", "Process exited with code 1", None),
    ("abc failure: early", "Process exited with code 1\nxyz failure: wrong tip", None),
    ("", "Process exited with code 0\nabc failure: wrong exit", None),
    ("abc failure: early", "Process exited with code 1\nabc failure: after red", "abc failure: after red"),
])
def test_red_output_must_follow_verdict(hold_text: str, exit_text: str, failure: str | None) -> None:
    now = 0
    boundaries: list[int] = []
    steps = live._wait_steps(
        "abc", Path("/tmp"), lambda ctx: boundaries.append(len(ctx["wait"])), True, clock=lambda: now,
    )
    router = live.Router({"P": steps}, {"P": "start"})
    inputs = [{"type": "message", "role": "user", "content": "start"}]
    running = "Process running with session ID 27"
    for output in [f"{running}\n{hold_text}", *([running] * 41), exit_text]:
        inputs.append({"type": "function_call_output", "output": output})
        router({"input": inputs})
        now += 30
    assert not router.errors
    assert router.ctx["wait-red-offset"] == boundaries[0]
    assert live._post_red_failure(router.ctx, "abc") == failure


@pytest.mark.parametrize("mode", ["healthy", "due-before-renew", "revived-inside-renew", "stale-renewal", "due-before-red"])
def test_wait_seats_remain_live_across_renewal_and_until_red(mode: str) -> None:
    calls: list[tuple[str, str]] = []
    lapse = {"event": "lapse"}
    revive = {"event": "revive"}
    check_time = "2026-12-21T12:00:00Z"
    later_time = "2026-12-21T12:05:01Z" if mode == "revived-inside-renew" else "2026-12-21T12:02:00Z"

    def view(identity: str, last_renewal: str, *, lapsed: bool = False) -> dict:
        return {"id": identity, "generation": 1, "state": "lapsed" if lapsed else "live", "lease": "leased",
                "last_renewal": last_renewal, "lapsed_at": last_renewal if lapsed else None}

    def show(identity: str) -> dict:
        calls.append(("show", identity))
        return view(identity, check_time, lapsed=identity == "i1" and mode in {"due-before-renew", "due-before-red"})

    def renew(identity: str, generation: int) -> dict:
        calls.append(("renew", identity))
        assert generation == 1
        return view(identity, check_time if mode == "stale-renewal" else later_time)

    def log(identity: str) -> list[dict]:
        calls.append(("log", identity))
        return [{"event": "start"}, *([lapse, revive] if mode == "revived-inside-renew" else [])]

    actors = {alias: SimpleNamespace(identity=identity, generation=1)
              for alias, identity in (("alpha", "i1"), ("beta", "i2"))}
    client = SimpleNamespace(show=show, renew=renew, log=log)
    scene = SimpleNamespace(actors=actors, world=SimpleNamespace(client=client))
    counts: Counter[str] = Counter()
    match mode:
        case "healthy":
            live._check_wait_seats(scene, counts, renew=True)
            live._check_wait_seats(scene, counts, renew=False)
            for identity in ("i1", "i2"):
                assert [operation for operation, target in calls if target == identity] == [
                    "show", "renew", "log", "show", "log",
                ]
            assert counts == {"seat_liveness_reads": 4, "seat_renewals": 2, "seat_binding_log_reads": 4,
                              "seat_binding_events_examined": 4, "seat_lifecycle_events": 0}
        case "due-before-renew" | "due-before-red":
            with pytest.raises(AssertionError, match="lapsed"):
                live._check_wait_seats(scene, counts, renew=mode == "due-before-renew")
            assert calls == [("show", "i1")]
        case "revived-inside-renew":
            with pytest.raises(AssertionError, match="lapse.*revive"):
                live._check_wait_seats(scene, counts, renew=True)
            assert calls == [("show", "i1"), ("renew", "i1"), ("log", "i1")]
            assert counts["seat_lifecycle_events"] == 2
        case "stale-renewal":
            with pytest.raises(AssertionError, match="renewal did not advance"):
                live._check_wait_seats(scene, counts, renew=True)
