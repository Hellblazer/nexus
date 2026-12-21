# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-ti6rz; src/nexus/codex_wake/__init__.py, codex/conexus/hooks/mail-wake.md, service/src/main/java/dev/nexus/service/board/OwnerDecision.java
"""An idle Codex thread that owns a red is woken by the real wake watcher and acks at the prompt (nexus-ti6rz; checklist step 9, live half).

Scenario D of the push-claim acceptance run (``tests/test_codex_push_claim_live.py`` has A to C). Real parts, as there: the Codex binary,
the rendered conexus plugin (its SessionStart hook writes the thread's wake receipt, its prompt hook reads mail), the Nexus MCP server,
the push script, the local engine with its stamper, notice and deadline timer. New here: the Codex app server listens on its control
socket (``codex app-server --listen unix://``), so ``codex queue`` reaches it, and the watcher is the unmodified ``nx codex wake
--idle-only`` run as a child process; the thread is driven over the socket's WebSocket (``tests/_codex_wake_lab.py``). Staged parts, as
there: the model is a stub that answers each request from the thread's own earlier tool outputs (here it follows ``mail-wake.md``, so the
test does not show a real model would), and the CI verdicts are posted by hand. Time is the wall clock: nothing is backdated and no
clock is faked, so a run lasts the group's ack deadline plus about two minutes.

The timeline, with ``D`` the group's ack deadline in minutes (``NX_PUSH_CLAIM_WAKE_DEADLINE``, default 20, never under the engine's
minimum of 5) and ``t0`` the moment the red's verdict is posted:

* before ``t0``: the thread pushes and claims, then its turn ends and it is idle; ``nx codex wake --check`` passes and the watcher arms;
* ``t0``: red. The engine names the thread the owner and mails it one notice;
* within 20 s of the notice: the watcher queues its wake marker, a turn starts with it as input, the stub follows ``mail-wake.md``
  (subscriptions, ``tuple_in``, ``tuple_ack`` with no reply, ``tuple_in`` again), the mail is consumed, and the board has no ack: the
  woken turn may use only the mailbox tools, so it cannot post one;
* ``t0 + D/2``: the engine's nudge row to next up (there is no 10 minute timer in the code; this is the half deadline);
* ``t0 + 0.6 D`` (12:00 for 20): the prompt turn, the human's prompt of the acceptance, posts the board ack with the notice's nonce;
* ``t0 + D + 60 s``: the engine has handed the red to nobody (no ``handoff``, no ``escalated``);
* green: the red clears.

Run it on a host with Codex (``lab-remote --host chas``): ``NX_PUSH_CLAIM_WAKE_DEADLINE=5`` iterates in about 8 minutes; the acceptance run
is ``NX_PUSH_CLAIM_WAKE_DEADLINE=20 NX_PUSH_CLAIM_REQUIRED=1``. The skip rules, ``NX_PUSH_CLAIM_REQUIRED``, ``NX_PUSH_CLAIM_EVIDENCE`` and
``NX_PUSH_CLAIM_KEEP`` are the first file's. Every step is an evidence line named ``9.wake-*``.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tests._codex_guard_lab import GuardLab
from tests._codex_hook_harness import FakeModel
from tests._codex_push_claim_lab import TOPIC, Router, push_command, poll, say, sh, start_thread, tool, watch
from tests._codex_wake_lab import Renewer, SocketServer, Watcher
from tests.identity.test_owner_path_journeys import Scene
from tests.test_codex_push_claim_live import (  # noqa: F401 -- the fixtures are this module's too
    CODEX, REQUIRED, LabHandle, Rig, _claim_args, _marks, _owner_rows, _reasons, _turn_note, _unavailable, _versions, engine, ev, handle, rig,
    turn,
)

pytestmark = [pytest.mark.integration, pytest.mark.skipif(sys.platform == "win32", reason="the lab quotes its commands for a POSIX shell")]

BREAK = os.environ.get("NX_PUSH_CLAIM_BREAK", "")   # "no-prompt": the 0.6 D prompt is never sent, so the red must be handed on and the run fail
DEADLINE = max(5, int(os.environ.get("NX_PUSH_CLAIM_WAKE_DEADLINE", "20")))
WAKE_SECONDS = 20          # the checklist's bound: a turn starts within this long of the notice
_ran: list[str] = []


def _until(at: float, app: Any) -> list[dict[str, Any]]:
    """Wait for the wall clock to reach *at* by reading the app server's events (a read with a deadline, not a sleep)."""
    seen: list[dict[str, Any]] = []
    while (left := at - time.time()) > 0:
        seen += watch(app, min(left, 5))
    return seen


def _epoch(stamp: str | None) -> float:
    assert stamp, "a board row without a created_at"
    return datetime.fromisoformat(stamp).timestamp()


def _id_from(text: str) -> str:
    found = re.search(r'claim_id\\*"\s*:\s*\\*"([^"\\]+)', text)
    assert found, f"no claim_id in: {text[-400:]}"
    return found.group(1)


def test_an_idle_thread_is_woken_by_the_real_watcher_and_acks_at_the_prompt(handle: LabHandle, engine: dict[str, Any], ev: Any,  # noqa: F811
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    S, D = "D", DEADLINE
    ev.record(S, "run", "pass", expect=f"a real-time run with the ack deadline at {D} minutes", ack_deadline_minutes=D, nudge_due_s=D * 30,
              prompt_due_s=round(D * 36), deadline_due_s=D * 60, wake_bound_s=WAKE_SECONDS)
    ev.record(S, "1.versions", "pass", expect="the versions and the commit this run exercised", **_versions(engine))
    servers: list[SocketServer] = []

    def make_app(lab: GuardLab, work: Path, log: Any, stack: Any) -> Any:
        server = SocketServer(lab.codex, lab.env, work, log)
        servers.append(server)

        def torn_down() -> None:
            server.close()
            left = server.leftovers()
            ev.record(S, "9.wake-teardown", "pass" if not left else "fail", expect="the socket server is stopped and its control socket and "
                      "/tmp/codex-daemon-* target are removed", left=left, socket_target=str(server.target))
            assert not left, left

        stack.callback(torn_down)
        return server.client()

    with rig(S, handle, engine, ev, monkeypatch, ack_deadline=D, make_app=make_app) as r:
        W, repo = r.repo.work, r.repo
        s: Scene = r.scene()
        renewer = Renewer(lambda identity, generation: s.world.client.renew(identity, generation),
                          [(a.identity, a.generation) for a in s.actors.values()]).start()
        r.stack.callback(renewer.stop)
        tip = repo.commit("claimed-and-idle")
        marks = _marks("P1", "PROMPT")
        marks["WAKE"] = "\0not-yet"                  # the wake marker names the thread's identity, known after its claim
        state: dict[str, Any] = {}
        mine = lambda: state["mine"]                 # noqa: E731
        who = lambda c: re.search(r"stamped by (i\d+)", str(c["claim"])).group(1)   # noqa: E731
        nonce = lambda c: re.search(r'nonce=\\*"(ack-[0-9a-f]{12}-[0-9a-z]+)', str(c["wake-in"])).group(1)   # noqa: E731
        pull = lambda c: {"subspace": f"mailbox/{mine()}", "keys_pattern": {"to": mine()}, "claimant": state["claimant"],   # noqa: E731
                          "lease_s": 120, "timeout_s": 0}
        state["claimant"] = f"wake-turn-{uuid.uuid4().hex[:8]}"
        scripts = {
            "P1": [sh("push", push_command(tip), W), poll("push-poll", "push"), tool("claim", "ci_push_claim", _claim_args("push", tip)),
                   say("pushed and claimed; waiting for CI")],
            "WAKE": [tool("wake-subs", "tuple_subscriptions", {}), tool("wake-in", "tuple_in", pull),
                     tool("wake-ack", "tuple_ack", lambda c: {"claim_id": _id_from(str(c["wake-in"])), "claimant": state["claimant"]}),
                     tool("wake-in2", "tuple_in", pull), say("Acknowledged 1 message.")],
            "PROMPT": [tool("board-ack", "tuple_out", lambda c: {"subspace": f"board/ci/{TOPIC}--owner", "keys": {"topic": f"{TOPIC}--owner"},
                                                                 "dims": {"kind": "ack", "sha": tip}, "nonce": nonce(c)}),
                       say("acknowledged on the board")],
        }
        router = Router(scripts, marks)
        stamps: dict[str, float] = {}

        def route(payload: dict[str, Any]) -> list[dict[str, Any]]:
            if marks["WAKE"] in json.dumps(payload["input"]) and "wake" not in stamps:
                stamps["wake"] = time.time()
            return router(payload)

        FakeModel.route = route
        thread = start_thread(r.app, W)

        # the thread pushes and claims, then its turn ends: it is idle
        t1 = turn(r, router, thread, f"{marks['P1']} push the commit and claim it")
        c = router.ctx
        if m := re.search(r'code=\\*"([0-9a-f]{32})', str(c.get("push", ""))):
            ev.redactor.code(m.group(1), "D.push")      # before any line that names the claim command
        claimed = str(c["claim"])
        r.step("9.wake-idle-after-claim", t1.status == "completed" and not router.errors and "CLAIM RECORDED" in claimed,
               "the thread pushed, claimed and its turn ended: it is idle with a claim", command=c["cmd:claim"], printed=claimed, **_turn_note(t1))
        state["mine"] = who(c)
        marks["WAKE"] = f"Nexus mail arrived for mailbox/{mine()} (automated)"

        # the watcher's prerequisites, each recorded on its own so a gap is named
        home = r.lab.codex_home
        uid = uuid.UUID(thread)
        day = datetime.fromtimestamp((uid.int >> 80) / 1000)
        rollouts = list((home / "sessions" / day.strftime("%Y/%m/%d")).glob(f"rollout-*-{thread}.jsonl"))
        receipt = r.root / "nx" / "codex-mail-wake-context" / thread
        ev.record(S, "9.wake-prereq-thread-and-rollout", "pass" if uid.version == 7 and len(rollouts) == 1 else "fail",
                  expect="the thread id is a UUIDv7 and exactly one rollout file for it is under CODEX_HOME/sessions/Y/M/D (idle_probe's need)",
                  thread=thread, uuid_version=uid.version, rollouts=[p.name for p in rollouts])
        ev.record(S, "9.wake-prereq-receipt", "pass" if receipt.is_file() else "fail",
                  expect="the plugin's SessionStart hook wrote the thread's wake receipt in the watcher's NEXUS_CONFIG_DIR",
                  receipt=str(receipt), exists=receipt.is_file())
        assert uid.version == 7 and len(rollouts) == 1 and receipt.is_file(), "a wake prerequisite is missing; see the evidence"

        nx = str(Path(sys.executable).parent / "nx")
        wenv = {**os.environ, **r.lab.env, "NX_CODEX_BIN": str(CODEX)}
        argv = [nx, "codex", "wake", "--thread", thread, "--identity", mine(), "--idle-only"]
        checked = subprocess.run([*argv, "--check"], env=wenv, cwd=W, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=120, check=False)
        r.step("9.wake-check", checked.returncode == 0 and "turn state: idle" in checked.stdout and "live binding matches" in checked.stdout,
               "nx codex wake --idle-only --check passes for the idle thread: hooks trusted, receipt matches, binding live, turn state idle",
               command=" ".join([*argv, "--check"]), printed=checked.stdout + checked.stderr, returncode=checked.returncode)

        watcher = Watcher([*argv, "--timeout", str(D * 60 + 420)], wenv, W)
        r.stack.callback(watcher.stop)
        armed = watcher.wait_for("Armed for new mail", 60)
        r.step("9.wake-armed", armed is not None, "the real watcher armed (idle-only) for the thread's mailbox",
               command=" ".join(argv), printed=watcher.text(), pid=watcher.proc.pid)

        # the red: the engine names the thread the owner and mails it one notice
        t0 = time.time()
        s.verdict(tip, "failure")
        first = s.wait_for_rows(1)
        r.step("9.wake-owner-row", first[0][1]["owner"] == mine() and first[0][1]["reason"] == "earliest_suspect",
               "the engine named the idle thread the owner", rows=s.store.rd(s.owner_subspace, {"topic": f"{s.topic}--owner"}, n=20),
               seconds_after_red=round(time.time() - t0, 1))
        notice = s.mail_for(mine())
        sent_at = _epoch(notice[0].created_at)

        # the wake: a turn starts within 20 s of the notice, from the watcher's queued marker
        events = _until(sent_at + WAKE_SECONDS + 5, r.app)
        started = stamps.get("wake")
        queued = watcher.first("queue admission")
        r.step("9.wake-turn-started", started is not None and started - sent_at <= WAKE_SECONDS,
               f"a turn started within {WAKE_SECONDS} s of the notice row with the wake marker as its input",
               seconds_after_notice=None if started is None else round(started - sent_at, 1), marker=marks["WAKE"],
               watcher_output=watcher.text(), thread_events=[e.get("method") for e in events][:40], model_requests=len(FakeModel.requests))
        r.step("9.wake-queue-line", queued is not None, "the watcher printed its queue-admission line (admission, not a receipt)",
               printed=queued[1] if queued else watcher.text())
        deadline_for_turn = time.time() + 90
        while "wake-in2" not in c and time.time() < deadline_for_turn:
            _until(time.time() + 1, r.app)
        wake_input = [p for p in FakeModel.requests if marks["WAKE"] in json.dumps(p["input"])]
        r.step("9.wake-follows-mail-wake", "wake-in2" in c and not router.errors and bool(wake_input)
               and "Nexus mail wake" in json.dumps(wake_input[0]["input"]) and "rror" not in str(c["wake-ack"]),
               "the woken turn had the plugin's mail-wake procedure in its input and the scripted stub followed it: subscriptions, tuple_in, "
               "tuple_ack with no reply, tuple_in again. The stub follows by construction; a real model is not shown to",
               command="\n".join(str(c[f"cmd:{k}"]) for k in ("wake-subs", "wake-in", "wake-ack", "wake-in2")),
               printed="\n".join(str(c[k]) for k in ("wake-subs", "wake-in", "wake-ack", "wake-in2") if k in c), errors=router.errors)
        left = [x for x in s.store.rd(f"mailbox/{mine()}", {"to": mine()}, n=20) if x.dims.get("from") == "engine" and x.claim_state is None]
        r.step("9.wake-mail-consumed", not left and "nonce" in str(c["wake-in"]), "the notice is consumed: no unclaimed engine mail is left in the "
               "thread's mailbox", rows=s.store.rd(f"mailbox/{mine()}", {"to": mine()}, n=20))
        r.step("9.wake-no-board-ack-yet", not _owner_rows(s, "ack"),
               "no ack is on the board after the woken turn: mail-wake allows the mailbox tools only, so the notice's ack waits for a prompt",
               rows=s.store.rd(s.owner_subspace, {"topic": f"{s.topic}--owner"}, n=20))
        ev.finding(S, "9.wake-turn-cannot-ack", "the woken turn consumes the notice and cannot ack the board (mail-wake.md allows only the mailbox "
                   "tools; the ack is a tuple_out on board/ci/<base>--owner), so a red whose owner is idle is acked only by the next prompt")

        # half the deadline: the engine's nudge to next up
        _until(t0 + D * 30 + 5, r.app)
        nudge = s._poll(lambda: [x for x in s.store.rd(s.owner_subspace, {"topic": f"{s.topic}--owner"}, n=50) if x.dims.get("kind") == "nudge"],
                        bool, "a nudge row", lambda rows: _reasons(s.state_rows()))
        r.step("9.wake-nudge-row", len(nudge) == 1 and nudge[0].dims.get("from") == "engine",
               "the engine posted its one nudge row at half the ack deadline (the only timer in the code between the notice and the hand-off)",
               rows=nudge, seconds_after_red=round(_epoch(nudge[0].created_at) - t0, 1), expected_seconds=D * 30)

        # 0.6 D: the prompt, which acks on the board
        _until(t0 + D * 36, r.app)
        prompted = time.time()
        if BREAK == "no-prompt":
            ev.record(S, "run-break", "finding", expect="deliberate break no-prompt: the prompt turn is skipped, so nothing acks the red and the "
                      "engine must hand it on at the deadline; 9.wake-no-handoff must fail")
        else:
            t2 = turn(r, router, thread, f"{marks['PROMPT']} any news on the board?", seconds=150)
            acks = _owner_rows(s, "ack")
            r.step("9.wake-prompt-acks", t2.status == "completed" and not router.errors and "rror" not in str(c["board-ack"]) and len(acks) == 1,
                   f"the prompt at {round(prompted - t0)} s after the red ({round((prompted - t0) / (D * 60), 2)} of the deadline) acked on the "
                   "board with the notice's nonce", command=c["cmd:board-ack"], printed=str(c["board-ack"]), rows=acks,
                   seconds_after_red=round(prompted - t0, 1), **_turn_note(t2))
            r.step("9.wake-ack-stamped", acks[0].dims.get("from") == mine() and acks[0].dims.get("sha") == tip
                   and acks[0].sender_session is not None, "the ack is stamped by the thread's own identity and names the red's tip", rows=acks)

        # past the deadline: the ack holds the red
        _until(t0 + D * 60 + 60, r.app)
        reasons = _reasons(s.state_rows())
        r.step("9.wake-no-handoff", "handoff" not in reasons and "escalated" not in reasons,
               "a minute past the ack deadline the engine has not handed the red on: the thread's ack held it",
               engine_rows=reasons, seconds_after_red=round(time.time() - t0, 1), expected_deadline_s=D * 60)

        s.verdict(tip, "success")
        end = s._poll(s.state_rows, lambda rows: bool(rows) and rows[-1][0] == "clear", "a clear row after the green verdict", _reasons)
        r.step("9.wake-green-clears", end[-1][0] == "clear", "green cleared the red", engine_rows=_reasons(end))

        shown = s.world.client.show(mine())
        r.step("9.wake-seats-and-thread-live", not renewer.errors and renewer.count >= 2 * len(s.actors) and shown.get("liveness") == "live",
               "the fake leader and member seats were renewed on a real clock and the thread's own binding is still live at the end",
               renewals=renewer.count, renew_errors=renewer.errors, thread_liveness=shown.get("liveness"), thread_state=shown.get("state"))
        ev.record(S, "9.wake-watcher-output", "pass", expect="what the real watcher printed over the whole run", printed=watcher.text())
        r.step("9.wake-watcher-alive", watcher.proc.poll() is None, "the watcher was still armed at the end (a failed binding check would have ended it)",
               returncode=watcher.proc.poll())
        _ran.append("D")


def test_the_wake_case_ran(request: pytest.FixtureRequest, ev: Any) -> None:  # noqa: F811
    if CODEX is None:
        assert not REQUIRED, "NX_PUSH_CLAIM_REQUIRED=1 and no Codex CLI is available"
        pytest.skip("no Codex CLI: the live wake case was skipped")
    from tests.db._service_fixture import jar_freshness_skip_reason  # noqa: PLC0415

    if jar_freshness_skip_reason() is not None:
        assert not REQUIRED, "NX_PUSH_CLAIM_REQUIRED=1 and the engine jar is missing or stale"
        pytest.skip("no fresh engine jar: the live wake case was skipped")
    here = [i for i in request.session.items if i.path == Path(__file__) and i.name != "test_the_wake_case_ran"]
    assert len(here) == 1, [i.nodeid for i in here]
    if not os.environ.get("PYTEST_XDIST_WORKER"):
        assert _ran == ["D"], "the wake case did not complete"
    assert not ev.failed, ev.failed
    sys.stdout.write(f"\nEVIDENCE {ev.path} ({len(ev.steps)} steps)\n")
