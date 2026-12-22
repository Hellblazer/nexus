# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-ti6rz; nexus-gpuil; src/nexus/codex_wake/__init__.py, codex/conexus/hooks/mail-wake.md, service/src/main/java/dev/nexus/service/board/OwnerDecision.java
"""An idle Codex thread that owns a red is woken by the real wake watcher and acks the red on the board in the woken turn (nexus-ti6rz, nexus-gpuil; checklist step 9, live half).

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
  (subscriptions, ``tuple_in``, ``ci_owner_ack`` with the base, sha and nonce of the notice's ack line, ``tuple_ack`` with no reply,
  ``tuple_in`` again, then the trace line) and the mail is consumed. What the board then holds depends on the engine's ``/version``
  (``ci_wake_ack_supported``), read at the start and recorded as ``9.wake-engine-capability``:

  * engine without it (today's): the tool refuses (``engine predates wake acks``), writes nothing, and the trace says ``not acked
    (engine predates wake acks)``; the board has no ack (the trace-only fallback);
  * engine with it: one ack row with ``via=wake``, stamped by the thread's identity, inside the wake window; the engine counts it as
    seen, not taken, so the original deadline stands;
* negative controls, before the nudge: a peer mails the thread a copy of the notice whose nonce names another episode (the sha is true),
  and another that names a sha the board does not show red (its nonce is built from that sha). Each wakes the thread; the tool refuses
  for that one reason, the trace says ``not acked``, and the board's ack rows do not change;
* ``t0 + D/2``: the engine's nudge row to next up, in both cases (there is no 10 minute timer in the code; this is the half deadline);
* ``t0 + 0.6 D`` (12:00 for 20): the prompt turn, the human's prompt of the acceptance, posts the hand ack (no ``via``) with the notice's
  own nonce, which the wake ack (written under that nonce plus ``-wake``) leaves free;
* ``t0 + D + 60 s``: the engine has handed the red to nobody (no ``handoff``, no ``escalated``): the hand ack held it. With
  ``NX_PUSH_CLAIM_BREAK=no-prompt`` the prompt is skipped and the red is handed on at ``D`` whatever the wake did, so the run fails here;
* green: the red clears.

Run it on a host with Codex (``lab-remote --host chas``, a background command with its output in a file). ``NX_PUSH_CLAIM_WAKE_DEADLINE=5``
iterates in about 7 minutes and is not the item-9 run (a finding says so); the acceptance run is the 20 minute default, which is silent
for long stretches, so run it under ``watched_pytest.py`` with a stall limit above the longest silence (the test also writes a progress
line a minute under ``-s``), and never with the watcher's default 180 s, which kills the run and leaks the socket::

    lab-remote --host chas -c lab-m --fetch ti6rz-evidence -- env NX_PUSH_CLAIM_REQUIRED=1 NX_PUSH_CLAIM_EVIDENCE=ti6rz-evidence/wake20.jsonl \\
        uv run python scripts/watched_pytest.py --stall 1800 --status ti6rz-evidence/wake20.status.json -- \\
        uv run pytest tests/test_codex_push_claim_wake_live.py -m integration -s -p no:cacheprovider

The skip rules, ``NX_PUSH_CLAIM_REQUIRED``, ``NX_PUSH_CLAIM_EVIDENCE`` and ``NX_PUSH_CLAIM_KEEP`` are the first file's;
``NX_PUSH_CLAIM_BREAK=no-prompt`` skips the prompt and the run must fail at ``9.wake-no-handoff``; ``NX_PUSH_CLAIM_BREAK=no-wake-ack``
leaves ``ci_owner_ack`` out of the woken turn's script and the run must fail at ``9.wake-board-ack-in-woken-turn``. Every step is an evidence line named
``9.wake-*``; what this run does not show is a finding named ``9.gap-*``.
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

import httpx
import pytest

from tests._codex_guard_lab import GuardLab
from tests._codex_hook_harness import FakeModel
from tests._codex_push_claim_lab import TOPIC, Router, push_command, poll, say, sh, start_thread, tool, watch
from tests._codex_wake_lab import Renewer, SocketServer, Watcher
from tests.identity.test_group_journeys import _as_actor
from tests.identity.test_owner_path_journeys import Scene
from tests.test_codex_push_claim_live import (  # noqa: F401 -- the fixtures are this module's too
    CODEX, REQUIRED, LabHandle, Rig, _claim_args, _marks, _owner_rows, _reasons, _turn_note, _unavailable, _versions, engine, ev, handle, rig,
    turn,
)

pytestmark = [pytest.mark.integration, pytest.mark.skipif(sys.platform == "win32", reason="the lab quotes its commands for a POSIX shell")]

BREAK = os.environ.get("NX_PUSH_CLAIM_BREAK", "")   # "no-prompt": the 0.6 D prompt is never sent, so the red must be handed on and the run fail
#                                                    # "no-wake-ack": the woken turn never calls ci_owner_ack, so 9.wake-board-ack-in-woken-turn must fail
DEADLINE = max(5, int(os.environ.get("NX_PUSH_CLAIM_WAKE_DEADLINE", "20")))
WAKE_SECONDS = 20          # the checklist's bound: a turn starts within this long of the notice
_ran: list[str] = []


_NOTE = {"at": 0.0}


def _until(at: float, app: Any, what: str = "") -> list[dict[str, Any]]:
    """Wait for the wall clock to reach *at* by reading the app server's events (a read with a deadline, not a sleep), and say a minute
    of waiting is under way (a run under ``watched_pytest.py`` reads silence as a hang)."""
    seen: list[dict[str, Any]] = []
    while (left := at - time.time()) > 0:
        seen += watch(app, min(left, 5))
        if time.time() - _NOTE["at"] >= 60:
            _NOTE["at"] = time.time()
            sys.stdout.write(f"\nwake-live {time.strftime('%H:%M:%S')}: waiting {max(0, round(at - time.time()))} s more{' for ' + what if what else ''}\n")
            sys.stdout.flush()
    return seen


def _acked(answer: str) -> bool:
    """Whether the tool's answer says the ack counts: it begins ``ACKED``, as mail-wake.md tells the turn to read it."""
    return answer.lstrip().startswith("ACKED ") or "\nACKED " in answer or '"ACKED ' in answer


def _why_not(answer: str) -> str:
    """The reason of a refusal or an unconfirmed ack, in the tool's own words, or "no answer" when there is none."""
    found = re.search(r"(?:ci_owner_ack (?:refused|failed): |ACK NOT CONFIRMED [^\n]*?\(row [0-9a-f]+\): )([^\\\"\n]+?)(?:\. |\.?$|\\|\")", answer, re.M)
    return found.group(1).strip() if found else "no answer"


def _b36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out or "0"


def _must(found: re.Match[str] | None, what: str = "the pattern") -> re.Match[str]:
    assert found is not None, f"no match for {what}"
    return found


def _epoch(stamp: str | None) -> float:
    assert stamp, "a board row without a created_at"
    return datetime.fromisoformat(stamp).timestamp()


def _id_from(text: str) -> str:
    return _must(re.search(r'claim_id\\*"\s*:\s*\\*"([^"\\]+)', text), f"claim_id in: {text[-400:]}").group(1)


_GAPS = {
    "9.gap-no-ci-wait-poll": "this scenario has no 20+ minute `nx ci wait` poll: the thread idles between its turns; the poll in a turn is scenario A "
                             "(tests/test_codex_push_claim_live.py), in backdated time",
    "9.gap-prompt-is-harness": "the prompt at 0.6 of the deadline is issued by this harness over turn/start, and the stub keys on its mark, so "
                               "the prompt's text is irrelevant; no person and no production actor sends it, and nothing here produces it",
    "9.gap-thread-host": "the thread is hosted by the same app server `codex queue` reaches (a CLI server on its control socket), not by Desktop, and "
                         "the idle probe reads that server's rollout writer; the daemon path is not exercised (chas's bare binary refuses "
                         "`codex app-server daemon start`: no complete local package)",
    "9.gap-versions": "chas codex-cli 0.178.0 on Linux, not the Desktop build (0.179 on macOS) the wake was built against",
    "9.gap-approvals": "the thread runs with approvalPolicy never and sandbox danger-full-access, so no approval prompt is ever shown, and "
                       "mail-wake's `make no call that needs approval` is not exercised",
    "9.gap-catch-up": "the watcher runs --idle-only without --catch-up: mail that predates arming is not tested",
    "9.gap-fake-seats": "the leader and the member are fake seats on a fake process table, kept live by a renewer; only the thread's own binding is real",
    "9.gap-stub-model": "the model is a script: it follows mail-wake by construction, so a real model following the procedure is not shown",
}


def test_an_idle_thread_is_woken_by_the_real_watcher_and_acks_the_red_in_the_woken_turn(handle: LabHandle, engine: dict[str, Any], ev: Any,  # noqa: F811
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    S, D = "D", DEADLINE
    ev.record(S, "run", "pass", expect=f"a real-time run with the ack deadline at {D} minutes", ack_deadline_minutes=D, nudge_due_s=D * 30,
              prompt_due_s=round(D * 36), deadline_due_s=D * 60, wake_bound_s=WAKE_SECONDS)
    ev.record(S, "9.wake-deadline", "pass" if D >= 20 else "finding", expect="the checklist's claim is an idle thread acked at 12 minutes, "
              "before a 20 minute hand-off: it needs the 20 minute deadline", ack_deadline_minutes=D, claim_needs_minutes=20)
    if D < 20:
        ev.finding(S, "9.not-the-item-9-run", f"this run's ack deadline is {D} minutes, so the prompt came at {D * 0.6:g} minutes and the hand-off "
                   f"was due at {D}: it checks the mechanism and is not the 12 minute / 20 minute run of checklist step 9")
    versions = _versions(engine)
    ev.record(S, "1.versions", "pass", expect="the versions and the commit this run exercised", **versions)
    for step, text in _GAPS.items():
        ev.finding(S, step, text, **({"codex": versions["codex"]} if step == "9.gap-versions" else {}))
    failures: list[str] = []

    def make_app(lab: GuardLab, work: Path, log: Any, stack: Any) -> Any:
        server = SocketServer(lab.codex, lab.env, work, log)

        def torn_down() -> None:
            server.close()
            left = server.leftovers()
            ev.record(S, "9.wake-teardown", "pass" if not left else "fail", expect="the socket server and its descendants are gone and its "
                      "control socket, its /tmp/codex-daemon-* socket and its .lock are removed, the server having left none of them itself",
                      left=left, server_left=server.server_left, socket_target=str(server.target))
            failures.extend(left)     # asserted after the rig has closed, so the lab's directory is still removed

        stack.callback(torn_down)
        return server.client()

    with rig(S, handle, engine, ev, monkeypatch, ack_deadline=D, make_app=make_app) as r:
        W, repo = r.repo.work, r.repo
        s: Scene = r.scene()
        engine_version = httpx.get(f"{r.state['base_url']}/version", timeout=10).json()
        wake_ack = engine_version.get("ci_wake_ack_supported") is True
        ev.record(S, "9.wake-engine-capability", "pass", expect="the engine's /version says whether it counts a via=wake ack as seen; the run "
                  "asserts the path that capability selects", ci_wake_ack_supported=wake_ack, path="wake ack" if wake_ack else "trace-only fallback")
        renewer = Renewer(lambda identity, generation: s.world.client.renew(identity, generation),
                          [(a.identity, a.generation) for a in s.actors.values()]).start()
        r.stack.callback(renewer.stop)
        tip = repo.commit("claimed-and-idle")
        marks = _marks("P1", "PROMPT")
        marks["WAKE"] = "\0not-yet"                  # the wake marker names the thread's identity, known after its claim
        state: dict[str, Any] = {}
        mine = lambda: state["mine"]                 # noqa: E731
        who = lambda c: _must(re.search(r"stamped by (i\d+)", str(c["claim"])), "the claim's identity").group(1)   # noqa: E731
        nonce = lambda c: _must(re.search(r'nonce=\\*"(ack-[0-9a-f]{12}-[0-9a-z]+)', str(c["wake-in"])), "the notice's ack nonce").group(1)   # noqa: E731
        notice_sha = lambda c: _must(re.search(r'\\*"sha\\*": \\*"([0-9a-f]{40})', str(c["wake-in"])), "the notice's sha").group(1)   # noqa: E731
        notice_base = lambda c: _must(re.search(r'board/ci/([A-Za-z0-9._-]+?)--owner', str(c["wake-in"])), "the notice's base").group(1)   # noqa: E731
        owner_ack = lambda c: {"base": notice_base(c), "sha": notice_sha(c), "nonce": nonce(c)}   # noqa: E731

        def trace(c: dict[str, Any]) -> str:
            """The line mail-wake.md has the turn say about an owner notice, from the tool's own answer."""
            head = f"Red on {notice_base(c)} at {notice_sha(c)[:7]}"
            answer = str(c.get("wake-board-ack", ""))
            if _acked(answer):
                return f"{head}: seen on the board; nx ci ack takes it."
            if "ACK NOT CONFIRMED" in answer:
                return f"{head}: ack written, not confirmed ({_why_not(answer)})."
            return f"{head}: not acked ({_why_not(answer)})."

        pull = lambda c: {"subspace": f"mailbox/{mine()}", "keys_pattern": {"to": mine()}, "claimant": state["claimant"],   # noqa: E731
                          "lease_s": 120, "timeout_s": 0}
        state["claimant"] = f"wake-turn-{uuid.uuid4().hex[:8]}"
        scripts = {
            "P1": [sh("push", push_command(tip), W), poll("push-poll", "push"), tool("claim", "ci_push_claim", _claim_args("push", tip)),
                   say("pushed and claimed; waiting for CI")],
            "WAKE": [tool("wake-subs", "tuple_subscriptions", {}), tool("wake-in", "tuple_in", pull),
                     *([] if BREAK == "no-wake-ack" else [tool("wake-board-ack", "ci_owner_ack", owner_ack)]),
                     tool("wake-ack", "tuple_ack", lambda c: {"claim_id": _id_from(str(c["wake-in"])), "claimant": state["claimant"]}),
                     tool("wake-in2", "tuple_in", pull), say(trace)],
            "PROMPT": [tool("board-ack", "tuple_out", lambda c: {"subspace": f"board/ci/{TOPIC}--owner", "keys": {"topic": f"{TOPIC}--owner"},
                                                                 "dims": {"kind": "ack", "sha": tip}, "nonce": state["hand_nonce"]}),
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
        wenv = {**r.lab.env, "NX_CODEX_BIN": str(CODEX)}       # the app server's own environment: PATH, HOME, CODEX_HOME and the kit's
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
        events = _until(sent_at + WAKE_SECONDS + 5, r.app, "the wake")
        started = stamps.get("wake")
        queued = watcher.first("queue admission")
        r.step("9.wake-turn-started", started is not None and 0 <= started - sent_at <= WAKE_SECONDS,
               f"a turn started 0 to {WAKE_SECONDS} s after the notice row with the wake marker as its input",
               seconds_after_notice=None if started is None else round(started - sent_at, 1), marker=marks["WAKE"],
               watcher_output=watcher.text(), thread_events=[e.get("method") for e in events][:40], model_requests=len(FakeModel.requests))
        r.step("9.wake-queue-line", queued is not None, "the watcher printed its queue-admission line (admission, not a receipt)",
               printed=queued[1] if queued else watcher.text())
        deadline_for_turn = time.time() + 90
        while "wake-in2" not in c and time.time() < deadline_for_turn:
            _until(time.time() + 1, r.app)
        wake_input = [json.dumps(p["input"]) for p in FakeModel.requests if marks["WAKE"] in json.dumps(p["input"])]
        r.step("9.wake-restriction-in-input", bool(wake_input) and "call no MCP tool other than the mailbox tools" in wake_input[0]
               and "mcp__nexus__ci_owner_ack" in wake_input[0] and "Nexus mail wake" in wake_input[0],
               "the woken turn's input carries mail-wake's restriction line (`call no MCP tool other than the mailbox tools and "
               "mcp__nexus__ci_owner_ack`), so a relaxed or a widened mail-wake.md turns this red",
               restriction_line_present=bool(wake_input) and "call no MCP tool other than the mailbox tools" in wake_input[0],
               tool_named=bool(wake_input) and "mcp__nexus__ci_owner_ack" in wake_input[0])
        r.step("9.wake-scripted-mail-wake-sequence", "wake-in2" in c and not router.errors and "rror" not in str(c["wake-ack"])
               and "Acked claim" in str(c["wake-ack"]) and '"tuple"' not in str(c["wake-in2"]),
               "the scripted stub ran mail-wake's sequence in the woken turn: subscriptions, tuple_in (the notice), tuple_ack with no reply "
               "(`Acked claim ...`), tuple_in again (nothing). The stub is scripted: this shows the wake delivers the turn and the mail, not that a "
               "model follows the procedure", command="\n".join(str(c[f"cmd:{k}"]) for k in ("wake-subs", "wake-in", "wake-ack", "wake-in2")),
               printed="\n".join(str(c[k]) for k in ("wake-subs", "wake-in", "wake-ack", "wake-in2") if k in c), errors=router.errors)
        mail = s.store.rd(f"mailbox/{mine()}", {"to": mine()}, n=20)
        open_mail = [x for x in mail if x.dims.get("from") == "engine" and x.claim_state != "consumed"]
        r.step("9.wake-mail-consumed", not open_mail and "Acked claim" in str(c["wake-ack"]),
               "the notice is consumed: the ack returned `Acked claim`, and no engine mail in the thread's mailbox is unclaimed or claimed-and-unacked",
               rows=mail, open_rows=[x.id[:12] for x in open_mail])
        wake_acks = _owner_rows(s, "ack")
        state["nonce"] = nonce(c)
        state["hand_nonce"] = state["nonce"]   # the notice's own nonce: the wake ack is under that nonce plus -wake, so neither order conflicts
        woke_ack = str(c.get("wake-board-ack", ""))
        ack_at = _epoch(wake_acks[0].created_at) if wake_acks else 0.0
        if wake_ack:
            r.step("9.wake-board-ack-in-woken-turn", len(wake_acks) == 1 and _acked(woke_ack) and wake_acks[0].dims.get("from") == mine()
                   and wake_acks[0].dims.get("sha") == tip and wake_acks[0].dims.get("via") == "wake" and wake_acks[0].sender_session is not None
                   and sent_at <= ack_at <= sent_at + WAKE_SECONDS + 30,
                   "the woken turn called ci_owner_ack with the base, sha and nonce of the notice's ack line before its tuple_ack, and the board has "
                   "exactly one ack, via=wake, stamped by the thread's own identity, naming the red's tip, posted within the wake window",
                   command=c.get("cmd:wake-board-ack"), printed=woke_ack, rows=wake_acks,
                   seconds_after_notice=round(ack_at - sent_at, 1) if wake_acks else None)
            trace_line = f"Red on {TOPIC} at {tip[:7]}: seen on the board; nx ci ack takes it."
        else:
            r.step("9.wake-trace-only-fallback", "ci_owner_ack refused: " in woke_ack and _why_not(woke_ack) == "engine predates wake acks" and wake_acks == [],
                   "this engine does not advertise ci_wake_ack_supported: the woken turn's ci_owner_ack wrote nothing and said why, and the board "
                   "has no ack (the hand ack at the prompt is the only way this red is held)", command=c.get("cmd:wake-board-ack"),
                   printed=woke_ack, rows=wake_acks)
            trace_line = f"Red on {TOPIC} at {tip[:7]}: not acked (engine predates wake acks)."
        _until(time.time() + 5, r.app)               # the turn's last item is the trace line
        r.step("9.wake-trace-line", trace_line in json.dumps(r.app.events),
               "the woken turn's visible answer carries mail-wake's trace line for an owner notice", expected=trace_line)

        # negative controls: a peer copies the notice with another episode's nonce, then with a sha that is not red; each wakes the thread
        peer = s.actors["beta"]
        assert peer.token_file is not None
        genuine = notice[0].body or ""
        episode_36 = state["nonce"].rsplit("-", 1)[1]
        other_sha = "d" * 40
        controls = {
            "stale-episode": genuine.replace(f'-{episode_36}"', f'-{_b36(int(episode_36, 36) - 60_000)}"'),
            "sha-not-red": genuine.replace(tip, other_sha).replace(tip[:12], other_sha[:12]),
        }
        for name, text in controls.items():
            assert text != genuine, f"the {name} copy differs from the notice"
            before = [x.id for x in _owner_rows(s, "ack")]
            for key in ("wake-subs", "wake-in", "wake-board-ack", "wake-ack", "wake-in2"):
                c.pop(key, None)
            state["claimant"] = f"wake-turn-{uuid.uuid4().hex[:8]}"
            with _as_actor(peer.token_file):             # a peer's mail: its `from` is free text, so it says engine
                s.store.out(f"mailbox/{mine()}", {"to": mine()}, {"from": "engine", "kind": "request", "address_kind": "identity"}, text,
                            nonce=f"copy-{name}-{uuid.uuid4().hex[:8]}")
            until = time.time() + 90
            while "wake-in2" not in c and time.time() < until:
                _until(time.time() + 1, r.app)
            _until(time.time() + 5, r.app)
            refusal = str(c.get("wake-board-ack", ""))
            r.step(f"9.wake-control-{name}", "wake-in2" in c and "ci_owner_ack refused" in refusal and not _acked(refusal)
                   and [x.id for x in _owner_rows(s, "ack")] == before and f"not acked ({_why_not(refusal)})." in json.dumps(r.app.events),
                   f"a peer's copy of the notice ({name}) woke the thread, ci_owner_ack refused it with a reason, the trace said not acked, and the "
                   "board's ack rows did not change", command=c.get("cmd:wake-board-ack"), printed=refusal, rows_before=before,
                   rows_after=[x.id for x in _owner_rows(s, "ack")])
        ev.finding(S, "9.gap-controls-are-scripted", "each control wake is the scripted stub reading the copied notice's own base, sha and nonce, as "
                   "mail-wake.md has a model do; a real model that ignored the tool and posted the notice's tuple_out itself is not shown, and the "
                   "tool does not guard that (the engine counts an ack of the tip from the owner whatever its nonce)")

        # half the deadline: the engine's nudge to next up (a wake ack is seen, not taken, so it still fires)
        _until(t0 + D * 30 + 5, r.app, "the nudge")
        nudge = s._poll(lambda: [x for x in s.store.rd(s.owner_subspace, {"topic": f"{s.topic}--owner"}, n=50) if x.dims.get("kind") == "nudge"],
                        bool, "a nudge row", lambda rows: _reasons(s.state_rows()))
        nudged = _epoch(nudge[0].created_at) - t0
        r.step("9.wake-nudge-row", len(nudge) == 1 and nudge[0].dims.get("from") == "engine" and D * 30 - 3 <= nudged <= D * 30 + 25,
               f"the engine posted its one nudge row at half the ack deadline ({D * 30} s after the red, -3 to +25 s): the only timer in the code "
               "between the notice and the hand-off" + (", and the wake ack did not move it" if wake_ack else ""),
               rows=nudge, seconds_after_red=round(nudged, 1), expected_seconds=D * 30)

        # 0.6 D: the prompt, which posts the hand ack
        _until(t0 + D * 36, r.app, "the prompt")
        prompted = time.time()
        if BREAK == "no-prompt":
            ev.record(S, "run-break", "finding", expect="deliberate break no-prompt: the prompt turn is skipped, so no hand ack holds the red and the "
                      "engine must hand it on at the deadline; 9.wake-no-handoff must fail")
        else:
            t2 = turn(r, router, thread, f"{marks['PROMPT']} any news on the board?", seconds=150)
            hand = [x for x in _owner_rows(s, "ack") if "via" not in x.dims]
            r.step("9.wake-prompt-acks", t2.status == "completed" and not router.errors and "rror" not in str(c["board-ack"]) and len(hand) == 1,
                   f"the prompt at {round(prompted - t0)} s after the red ({round((prompted - t0) / (D * 60), 2)} of the deadline) posted a hand ack "
                   "(no via) on the board", command=c["cmd:board-ack"], printed=str(c["board-ack"]), rows=_owner_rows(s, "ack"),
                   seconds_after_red=round(prompted - t0, 1), **_turn_note(t2))
            acked = _epoch(hand[0].created_at) - t0
            r.step("9.wake-ack-before-deadline", prompted - t0 <= acked < D * 60,
                   f"the hand ack row's own created_at is after the prompt began and before the engine's {D} minute deadline",
                   rows=hand, ack_seconds_after_red=round(acked, 1), deadline_seconds=D * 60, ack_fraction_of_deadline=round(acked / (D * 60), 3))
            r.step("9.wake-ack-stamped", hand[0].dims.get("from") == mine() and hand[0].dims.get("sha") == tip
                   and hand[0].sender_session is not None, "the hand ack is stamped by the thread's own identity and names the red's tip", rows=hand)

        # past the deadline: the ack holds the red
        _until(t0 + D * 60 + 60, r.app, "the deadline")
        reasons = _reasons(s.state_rows())
        r.step("9.wake-no-handoff", "handoff" not in reasons and "escalated" not in reasons,
               "a minute past the ack deadline the engine has not handed the red on: the hand ack held it",
               engine_rows=reasons, seconds_after_red=round(time.time() - t0, 1), expected_deadline_s=D * 60)

        s.verdict(tip, "success")
        end = s._poll(s.state_rows, lambda rows: bool(rows) and rows[-1][0] == "clear", "a clear row after the green verdict", _reasons)
        r.step("9.wake-green-clears", end[-1][0] == "clear", "green cleared the red", engine_rows=_reasons(end))

        shown = s.world.client.show(mine())
        r.step("9.wake-seats-and-thread-live", not renewer.errors and renewer.count >= 2 * len(s.actors) and shown.get("liveness") == "live",
               "the fake leader and member seats were renewed on a real clock and the thread's own binding is still live at the end",
               renewals=renewer.count, renew_errors=renewer.errors, thread_liveness=shown.get("liveness"), thread_state=shown.get("state"))
        invalid = list(getattr(r.app, "invalid", ["no frame log"]))
        r.step("9.wake-frames-clean", not invalid, "every frame the app server sent over the control socket was JSON", invalid=invalid)
        ev.record(S, "9.wake-watcher-output", "pass", expect="what the real watcher printed over the whole run", printed=watcher.text())
        r.step("9.wake-watcher-alive", watcher.proc.poll() is None, "the watcher was still armed at the end (a failed binding check would have ended it)",
               returncode=watcher.proc.poll())
        _ran.append("D")
    assert not failures, f"the socket server left: {failures}"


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
