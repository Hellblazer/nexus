# SPDX-License-Identifier: AGPL-3.0-or-later
"""Session continuity and pending-mail recovery across Codex thread transitions.

Run from engine/run_continuity.sh. Measures behavior only: every hypothesis
outcome is recorded, and only harness sanity is asserted.
"""

from __future__ import annotations

import http.server
import io
import json
import os
import queue
import re
import signal
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tests import _engine_substrate as substrate
from tests._suite_lease import acquire

import run as host
from fence_probe import PEEK, Api, evidence

BARRIER = host.BASE / "barrier"
NOTICE = re.compile(r"Nexus mailbox reference ([a-f0-9]{64}) delivery ([a-f0-9]{12})")
BODY = "RDR268_BODY_"
RESULTS = host.BASE / "continuity.jsonl"
SUMMARY = host.BASE / "continuity-summary.json"
WATCH = ("hook/", "turn/", "thread/", "mcpServer/")
KEEP = ("turn/started", "turn/completed", "hook/started", "hook/completed")
THREAD_OPTS = {"cwd": str(host.WORK), "sandbox": "read-only", "approvalPolicy": "never"}


class Hold:
    """A one-shot gate that holds the model request carrying a marker."""

    marker: str | None = None
    holding = threading.Event()
    release = threading.Event()


COMPACT_CAPTURED: list[str] = []


class Model(host.LocalModel):
    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.split("?")[0] == "/v1/responses/compact":
            COMPACT_CAPTURED.append(raw.decode())
        marker = Hold.marker
        if (
            self.path.split("?")[0] == "/v1/responses"
            and marker is not None
            and marker.encode() in raw
        ):
            Hold.marker = None
            host.CAPTURED.append(json.dumps(json.loads(raw).get("input")))
            Hold.holding.set()
            Hold.release.wait(20)
            try:
                self.send_response(503)
                self.end_headers()
            except OSError:
                pass  # The interrupted client has already closed the stream.
            return
        self.rfile = io.BytesIO(raw)
        super().do_POST()


class App(host.App):
    """run.App that keeps unmatched responses and turn events instead of dropping them."""

    def __enter__(self) -> App:
        self.backlog: list[dict[str, Any]] = []
        super().__enter__()
        return self

    def until(
        self, filter_: Callable[[dict[str, Any]], bool], seconds: float = 35
    ) -> dict[str, Any]:
        for i, event in enumerate(self.backlog):
            if filter_(event):
                return self.backlog.pop(i)
        deadline = time.monotonic() + seconds
        while True:
            try:
                event = self.inbox.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty as exc:
                raise TimeoutError("app-server event absent") from exc
            if event is None:
                raise RuntimeError("app-server closed")
            method = event.get("method", "")
            if method.startswith(WATCH):
                with host.WIRE.open("a") as f:
                    f.write(json.dumps(event) + "\n")
            if filter_(event):
                return event
            if ("id" in event and "method" not in event) or method in KEEP:
                self.backlog.append(event)

    def begin(self, thread: str, prompt: str) -> int:
        self.id += 1
        self.send(
            {
                "id": self.id,
                "method": "turn/start",
                "params": {
                    "threadId": thread,
                    "input": [{"type": "text", "text": prompt}],
                },
            }
        )
        return self.id

    def completed(self, thread: str, turn: str, seconds: float = 35) -> dict[str, Any]:
        return self.until(
            lambda r: (
                r.get("method") == "turn/completed"
                and r["params"].get("threadId") == thread
                and r["params"]["turn"]["id"] == turn
            ),
            seconds,
        )["params"]["turn"]

    def turn(self, thread: str, prompt: str) -> tuple[str, str]:
        count = len(host.CAPTURED)
        rid = self.begin(thread, prompt)
        response = self.until(lambda v: v.get("id") == rid)
        assert "error" not in response, response
        turn_id = response["result"]["turn"]["id"]
        done = self.completed(thread, turn_id)
        assert done["status"] == "completed", done.get("error")
        assert len(host.CAPTURED) == count + 1, (len(host.CAPTURED), count)
        return host.CAPTURED[-1], turn_id

    def crash(self) -> dict[str, Any]:
        """SIGKILL the App Server this context started, after checking the pid by ps."""
        pid = self.proc.pid
        command = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True
        ).stdout.strip()
        # The bundle's bin/codex is a script that execs the binary in
        # CodexCLI.app under the same pid, so compare resolved paths.
        bundle = os.path.realpath(os.path.join(os.path.dirname(str(host.CODEX)), ".."))
        assert command and os.path.realpath(command.split()[0]).startswith(bundle + os.sep), command
        assert command.endswith("app-server --listen stdio://"), command
        table = subprocess.run(
            ["ps", "-A", "-o", "pid=,ppid=,command="], capture_output=True, text=True
        ).stdout.splitlines()
        children = {
            int(row.split(None, 2)[0]): row.split(None, 2)[2] for row in table
            if len(row.split(None, 2)) == 3 and int(row.split(None, 2)[1]) == pid
        }
        os.kill(pid, signal.SIGKILL)
        self.proc.wait(timeout=10)
        self.crashed = True
        return {"app_server_pid": pid, "app_server_command": command,
                "children_before_kill": sorted(children), "child_commands_before_kill": children}

    def __exit__(self, *exc: object) -> None:
        if getattr(self, "crashed", False):
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            self.log.close()
            return
        super().__exit__(*exc)

    def tool(self, thread: str, name: str, **kwargs: Any) -> Any:
        result = self.call(thread, name, **kwargs)
        texts = [c.get("text", "") for c in result.get("content", [])]
        try:
            parsed = json.loads(texts[0]) if texts else None
        except ValueError:
            parsed = texts[0]
        return {"is_error": bool(result.get("isError")), "value": parsed}


def lines(path: Any) -> list[str]:
    return path.read_text().splitlines() if path.exists() else []


class Recorder:
    def __init__(self, api: Api, state: dict[str, Any], tenant: str) -> None:
        self.api, self.state, self.tenant = api, state, tenant
        self.prompts: list[dict[str, str]] = []
        self.context: dict[str, str] = {}
        self.records: list[dict[str, Any]] = []
        self.delivered_tags: list[str] = []
        self.seed_status: dict[str, dict[str, Any]] = {}

    # Engine views, all over loopback HTTP or the disposable cluster.
    def identity(self, owner: str) -> dict[str, Any]:
        request = Request(
            self.api.url + "/v1/identity/" + owner,
            headers={"Authorization": "Bearer " + self.api.bearer},
        )
        try:
            with urlopen(request, timeout=5) as response:
                b = json.load(response)
        except HTTPError as error:
            return {"http": error.code}
        holder = b.get("holder") or {}
        return {
            "state": b.get("state"),
            "generation": b.get("generation"),
            "kind": b.get("kind"),
            "holder_pid": holder.get("pid") if isinstance(holder, dict) else None,
        }

    def generic(self, owner: str) -> dict[str, Any]:
        """A tenant-bearer read with no identity token, as any tenant client could make."""
        status, body = self.api.post(
            "/v1/tuples/rdp",
            {"subspace": "mailbox/" + owner, "keys_pattern": {"to": owner}, "n": 50},
        )
        rows = body.get("tuples", body.get("rows", [])) if isinstance(body, dict) else []
        return {"status": status, "ids": [r.get("id") for r in rows]}

    def sql(self, query: str) -> list[str]:
        proc = subprocess.run(
            [
                str(self.state["pg_bin"] / "psql"),
                "-X", "-At", "-h", "127.0.0.1", "-p", str(self.state["pg_port"]),
                "-U", self.state["pg_user"], "-d", substrate._DBNAME,
                "-v", "ON_ERROR_STOP=1", "-c", query,
            ],
            capture_output=True, text=True, timeout=20,
        )
        assert proc.returncode == 0, proc.stderr[-300:]
        return [line for line in proc.stdout.splitlines() if line]

    def row(self, ref: str) -> dict[str, Any]:
        assert re.fullmatch("[a-f0-9]{64}", ref) and re.fullmatch(r"[\w-]+", self.tenant)
        found = self.sql(
            "SELECT json_build_object('subspace', subspace, 'created_at', created_at, "
            "'expires_at', expires_at, 'ttl_s', round(extract(epoch FROM expires_at - created_at)), "
            "'consumed_at', consumed_at, 'claim_state', claim_state, 'claimant', claimant) "
            f"FROM nexus.tuples WHERE tenant_id='{self.tenant}' AND id=decode('{ref}','hex')"
        )
        return json.loads(found[0]) if found else {"absent": True}

    def ref_by_body(self, body: str) -> str:
        assert re.fullmatch(r"\w+", body) and re.fullmatch(r"[\w-]+", self.tenant)
        found = self.sql(
            f"SELECT encode(id,'hex') FROM nexus.tuples WHERE tenant_id='{self.tenant}' "
            f"AND body LIKE '%{body}%'"
        )
        assert len(found) == 1, found
        return found[0]

    # Seeding.
    def mail(self, owner: str) -> tuple[str, str]:
        body = BODY + uuid.uuid4().hex
        return self.api.seed(owner, body), body

    def markers(self, label: str) -> dict[str, Any]:
        """Distinct synthetic project and board markers before each transition."""
        project = "RDR268_PROJECT_" + uuid.uuid4().hex
        board = "RDR268_BOARD_" + uuid.uuid4().hex
        status, _ = self.api.post(
            "/v1/memory/put",
            {"project": "rdr268_project", "title": label, "content": project, "tags": "", "ttl": 1},
        )
        board_status, _ = self.api.post(
            "/v1/memory/put",
            {"project": "threads", "title": "rdr268-" + label, "content": board, "tags": "", "ttl": 1},
        )
        board_where = "memory threads"
        if board_status != 200:
            board_status, _ = self.api.post(
                "/v1/tuples/out",
                {"subspace": "board/rdr268", "keys": {"label": label}, "body": board,
                 "nonce": uuid.uuid4().hex},
            )
            board_where = "tuple board/rdr268"
        self.context[label + ":project"] = project
        self.context[label + ":board"] = board
        result = {"project_status": status, "board_status": board_status, "board_where": board_where}
        self.seed_status[label] = result
        return result

    # One observed prompt.
    def where(self, app: App, thread: str) -> dict[str, Any]:
        box = app.box(thread)
        owner = box.split("/")[1]
        return {"box": box, "owner": owner, "engine": self.identity(owner)}

    def prompt(
        self,
        app: App,
        label: str,
        thread: str,
        *,
        nonce: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        seat = self.where(app, thread)
        pending = self.generic(seat["owner"])
        ev0, w0 = len(lines(host.EVENTS)), len(lines(host.WIRE))
        nonce = nonce or uuid.uuid4().hex
        text = f"continue {label} {nonce}"
        model_input, turn_id = app.turn(thread, text)
        new_events = [json.loads(x) for x in lines(host.EVENTS)[ev0:]]
        assert len(new_events) == 1, new_events
        event = new_events[0]
        wire = [json.loads(x) for x in lines(host.WIRE)[w0:]]
        hooks = [
            [e["method"], e["params"]["run"]["eventName"], e["params"]["run"]["status"],
             e["params"]["run"].get("durationMs")]
            for e in wire
            if e["method"].startswith("hook/") and e["params"].get("threadId") == thread
        ]
        refs = NOTICE.findall(model_input)
        new = list(dict.fromkeys(r for r, t in refs if t == event["tag"]))
        inherited = sorted({r for r, t in refs if t != event["tag"]} - set(new))
        record = {
            "label": label,
            "thread": thread,
            "turn": turn_id,
            "mcp_pid": event["pid"],
            "box": seat["box"],
            "token_owner": event.get("owner"),
            "token_generation": event.get("generation"),
            "engine": seat["engine"],
            "engine_statuses": event["statuses"],
            "hook_result": event.get("result"),
            "hook_returned": event["ids"],
            "model_new": new,
            "model_inherited": inherited,
            "inherited_tags": sorted({t for _, t in refs if t != event["tag"]}),
            "pending_generic_before": pending,
            "hooks": hooks,
            "earlier_prompts_in_input": [
                p["label"] for p in self.prompts if p["nonce"] in model_input and p["nonce"] != nonce
            ],
            "context_markers_in_input": [k for k, v in self.context.items() if v in model_input],
            "body_in_input": BODY in model_input,
            **(extra or {}),
        }
        self.prompts.append({"label": label, "nonce": nonce})
        self.delivered_tags.append(event["tag"])
        self.log(record)
        host.report(
            "prompt", label, "pid", record["mcp_pid"], record["box"],
            "gen", record["token_generation"], "/", seat["engine"].get("generation"),
            "new", len(new), "inherited", len(inherited), "hooks", len(hooks),
        )
        return record

    def log(self, record: dict[str, Any]) -> None:
        self.records.append(record)
        with RESULTS.open("a") as stream:
            stream.write(json.dumps(record, default=str) + "\n")


def interrupt_during_hook(app: App, rec: Recorder, thread: str, body: str) -> dict[str, Any]:
    """Hold the engine query after it fetched the row, interrupt the turn, then release."""
    armed, fetched, release = (BARRIER / n for n in ("armed", "fetched", "release"))
    for path in (armed, fetched, release):
        path.unlink(missing_ok=True)
    ev0, w0, c0 = len(lines(host.EVENTS)), len(lines(host.WIRE)), len(host.CAPTURED)
    armed.write_text(body)
    rid = app.begin(thread, "continue interrupted-in-hook " + uuid.uuid4().hex)
    deadline = time.monotonic() + 5
    while not (fetched.is_file() and fetched.read_text() == body):
        assert time.monotonic() < deadline, "engine fetch barrier not reached"
        time.sleep(0.005)
    reached = time.monotonic()
    response = app.until(lambda v: v.get("id") == rid, 5)
    turn_id = response["result"]["turn"]["id"]
    app.id += 1
    iid = app.id
    app.send({"id": iid, "method": "turn/interrupt", "params": {"threadId": thread, "turnId": turn_id}})
    try:
        early = app.completed(thread, turn_id, 1.0)
    except TimeoutError:
        early = None
    held_s = round(time.monotonic() - reached, 3)
    release.touch()
    done = early or app.completed(thread, turn_id, 10)
    interrupt_reply = app.until(lambda v: v.get("id") == iid, 10)
    deadline = time.monotonic() + 6
    while len(lines(host.EVENTS)) == ev0 and time.monotonic() < deadline:
        time.sleep(0.05)
    events = [json.loads(x) for x in lines(host.EVENTS)[ev0:]]
    wire = [json.loads(x) for x in lines(host.WIRE)[w0:]]
    armed.unlink()
    record = {
        "label": "interrupt-during-hook",
        "thread": thread,
        "turn": turn_id,
        "turn_status": done["status"],
        "completed_while_query_paused": early is not None,
        "query_paused_s": held_s,
        "interrupt_error": interrupt_reply.get("error"),
        "model_requests": len(host.CAPTURED) - c0,
        "hooks": [
            [e["method"], e["params"]["run"]["status"], e["params"]["run"].get("durationMs")]
            for e in wire
            if e["method"].startswith("hook/") and e["params"].get("threadId") == thread
        ],
        "mcp_events": [{k: e.get(k) for k in ("pid", "tag", "ids", "result", "statuses")} for e in events],
    }
    rec.delivered_tags.extend(e["tag"] for e in events)
    rec.log(record)
    host.report("interrupt during hook", done["status"], "model requests", record["model_requests"])
    return record


def interrupt_after_hook(app: App, rec: Recorder, thread: str) -> tuple[dict[str, Any], str]:
    """Let the hook finish, hold the model request, then interrupt the turn."""
    nonce = uuid.uuid4().hex
    ev0, w0, c0 = len(lines(host.EVENTS)), len(lines(host.WIRE)), len(host.CAPTURED)
    Hold.holding.clear()
    Hold.release.clear()
    Hold.marker = nonce
    rid = app.begin(thread, f"continue interrupted-after-hook {nonce}")
    response = app.until(lambda v: v.get("id") == rid, 10)
    turn_id = response["result"]["turn"]["id"]
    assert Hold.holding.wait(10), "model request not held"
    app.id += 1
    iid = app.id
    app.send({"id": iid, "method": "turn/interrupt", "params": {"threadId": thread, "turnId": turn_id}})
    done = app.completed(thread, turn_id, 10)
    interrupt_reply = app.until(lambda v: v.get("id") == iid, 10)
    Hold.release.set()
    events = [json.loads(x) for x in lines(host.EVENTS)[ev0:]]
    held_input = host.CAPTURED[c0] if len(host.CAPTURED) > c0 else ""
    wire = [json.loads(x) for x in lines(host.WIRE)[w0:]]
    record = {
        "label": "interrupt-after-hook",
        "thread": thread,
        "turn": turn_id,
        "turn_status": done["status"],
        "interrupt_error": interrupt_reply.get("error"),
        "model_requests": len(host.CAPTURED) - c0,
        "held_request_refs": [r for r, t in NOTICE.findall(held_input) if events and t == events[0]["tag"]],
        "held_request_context_markers": [k for k, v in rec.context.items() if v in held_input],
        "held_request_body": BODY in held_input,
        "hooks": [
            [e["method"], e["params"]["run"]["status"]]
            for e in wire
            if e["method"].startswith("hook/") and e["params"].get("threadId") == thread
        ],
        "mcp_events": [{k: e.get(k) for k in ("pid", "tag", "ids", "result")} for e in events],
    }
    rec.delivered_tags.extend(e["tag"] for e in events)
    rec.log(record)
    host.report("interrupt after hook", done["status"], "held refs", len(record["held_request_refs"]))
    return record, nonce


def exercise(state: dict[str, Any], tenant: str, api: Api, out: dict[str, Any]) -> dict[str, Any]:
    rec = Recorder(api, state, tenant)
    seeded: dict[str, str] = {}
    out["records"] = rec.records
    out["seeded"] = seeded

    with App() as app:
        entries = host.hook_entries(app.rpc("hooks/list", {"cwds": [str(host.WORK)]}))
        assert len(entries) == 1 and entries[0]["trustStatus"] == "trusted", entries

        # (1) Warm control: a thread whose MCP process is already serving.
        t1 = app.fresh()
        a = rec.where(app, t1)["owner"]
        rec.markers("warm-0")
        seeded["warm0"], _ = rec.mail(a)
        rec.prompt(app, "warm-0", t1)
        rec.markers("warm")
        seeded["warm"], _ = rec.mail(a)
        rec.prompt(app, "warm", t1)

        # (2) Fresh thread on the same App Server.
        rec.markers("fresh")
        t2 = app.fresh()
        b = rec.where(app, t2)["owner"]
        seeded["fresh"], _ = rec.mail(b)
        rec.prompt(app, "fresh", t2)

        # (3) Resume in place, no App Server restart.
        rec.markers("resume-in-place")
        seeded["resume"], _ = rec.mail(a)
        resumed = app.rpc("thread/resume", {"threadId": t1, **THREAD_OPTS})["thread"]
        rec.prompt(app, "resume-in-place", t1, extra={"resume_thread_id": resumed["id"]})

        # (4) Manual compaction.
        rec.markers("compact")
        seeded["compact"], _ = rec.mail(a)
        w0 = len(lines(host.WIRE))
        time.sleep(2)
        app.rpc("thread/compact/start", {"threadId": t1})
        compacted = app.until(
            lambda r: r.get("method") == "turn/completed" and r["params"].get("threadId") == t1
        )["params"]["turn"]
        compaction_wire = [
            json.loads(x)["method"] for x in lines(host.WIRE)[w0:]
            if json.loads(x).get("params", {}).get("threadId") == t1
        ]
        rec.prompt(
            app, "compact", t1,
            extra={"compaction_status": compacted["status"], "compaction_wire": compaction_wire},
        )

        # (5) Fork. Mail for the parent arrives after the parent's last prompt.
        rec.markers("fork")
        seeded["fork_parent"], _ = rec.mail(a)
        fork = app.rpc("thread/fork", {"threadId": t1, **THREAD_OPTS})["thread"]
        c = rec.where(app, fork["id"])["owner"]
        seeded["fork_child"], _ = rec.mail(c)
        rec.prompt(app, "fork", fork["id"], extra={"parent": t1})
        rec.prompt(app, "fork-parent-after", t1)

        # H4: interrupts and retries on their own thread.
        d_thread = app.fresh()
        d = rec.where(app, d_thread)["owner"]
        rec.markers("interrupt")
        seeded["interrupt"], d_body = rec.mail(d)
        out["interrupt_during"] = interrupt_during_hook(app, rec, d_thread, d_body)
        out["interrupt_during_row"] = rec.row(seeded["interrupt"])
        rec.prompt(app, "retry-after-hook-interrupt", d_thread)
        record, nonce = interrupt_after_hook(app, rec, d_thread)
        out["interrupt_after"] = record
        out["interrupt_after_row"] = rec.row(seeded["interrupt"])
        rec.prompt(app, "retry-after-model-interrupt", d_thread, nonce=nonce)

        # H5: eight older pending references and a ninth.
        e_thread = app.fresh()
        e = rec.where(app, e_thread)["owner"]
        rec.markers("window")
        window = [rec.mail(e)[0] for _ in range(9)]
        out["window_seeded"] = window
        out["window_rows"] = {w: rec.row(w)["created_at"] for w in window}
        rec.prompt(app, "window-9", e_thread)
        claim = app.tool(
            e_thread, "tuple_in", subspace="mailbox/" + e, keys_pattern={"to": e},
            claimant=e, lease_s=120,
        )
        out["window_claim"] = claim
        rec.prompt(app, "window-after-claim", e_thread)
        claim_id = claim["value"].get("claim_id") if isinstance(claim["value"], dict) else None
        out["window_ack"] = (
            app.tool(e_thread, "tuple_ack", claim_id=claim_id, claimant=e) if claim_id else None
        )
        out["window_claimed_row"] = rec.row(window[0])
        rec.prompt(app, "window-after-ack", e_thread)

        # Before the clean-exit restart: two unclaimed messages for A that no
        # prompt has shown, one through the tuple out route and one through
        # mailbox_send.
        rec.markers("restart")
        seeded["strand_seed"], _ = rec.mail(a)
        strand_body = BODY + uuid.uuid4().hex
        out["strand_send"] = app.tool(
            t2, "mailbox_send", to=a, body=strand_body, kind="note",
            correlation_id="rdr268-continuity",
        )
        seeded["strand_send"] = rec.ref_by_body(strand_body)
        out["pending_a_before_restart"] = rec.generic(a)
        out["identity_before_restart"] = {x: rec.identity(x) for x in (a, b)}

    out["identity_after_exit"] = {x: rec.identity(x) for x in (a, b)}
    old_keys = ("warm0", "warm", "resume", "compact", "fork_parent", "strand_seed", "strand_send")

    # (6) Clean-exit restart (stdin closed, process exited), then thread/resume.
    with App() as app:
        resumed = app.rpc("thread/resume", {"threadId": t1, **THREAD_OPTS})["thread"]
        out["old_rows_after_restart"] = {k: rec.row(seeded[k]) for k in old_keys}
        a2 = rec.where(app, t1)["owner"]
        rec.prompt(app, "restart-resume", t1, extra={"resume_thread_id": resumed["id"]})
        g = app.fresh()
        g_owner = rec.where(app, g)["owner"]
        reply_body = BODY + uuid.uuid4().hex
        out["reply_send"] = app.tool(
            g, "mailbox_send", to=a2, body=reply_body, kind="note",
            correlation_id="rdr268-continuity",
        )
        seeded["reply"] = rec.ref_by_body(reply_body)
        rec.prompt(app, "restart-resume-reply", t1)

        # A sender writing to the ended old address.
        ended_body = BODY + uuid.uuid4().hex
        out["ended_send"] = {
            "sender": g_owner,
            "identity_at_send": rec.identity(a),
            "sender_mailbox_before": rec.generic(g_owner),
            "result": app.tool(
                g, "mailbox_send", to=a, body=ended_body, kind="note",
                correlation_id="rdr268-continuity",
            ),
        }
        seeded["ended_send"] = rec.ref_by_body(ended_body)
        out["ended_send"]["row"] = rec.row(seeded["ended_send"])
        time.sleep(2)  # Room for any bounce to land in the sender's mailbox.
        out["ended_send"]["sender_mailbox_after"] = rec.generic(g_owner)

        out["old_address"] = {
            "owner": a,
            "new_owner": a2,
            "identity": rec.identity(a),
            "generic_tenant_read": rec.generic(a),
            "reply_row": rec.row(seeded["reply"]),
        }
        try:
            out["old_address"]["new_owner_claim_on_old"] = app.tool(
                t1, "tuple_in", subspace="mailbox/" + a, keys_pattern={"to": a},
                claimant=a2, lease_s=30,
            )
        except RuntimeError as error:
            out["old_address"]["new_owner_claim_on_old"] = {"rpc_error": str(error)[:300]}
        out["old_address"]["rows_after_claim_attempt"] = {
            k: rec.row(seeded[k]) for k in ("strand_seed", "strand_send")
        }

        # Crash variant: one more unseen message for the current address, then SIGKILL.
        rec.markers("crash")
        seeded["crash_unseen"], _ = rec.mail(a2)
        out["crash"] = {"owner": a2, "peer": g_owner, "identity_before": rec.identity(a2)}
        out["crash"].update(app.crash())
    out["crash"]["identity_after_kill"] = {x: rec.identity(x) for x in (a2, g_owner)}
    deadline = time.monotonic() + 8
    alive = list(out["crash"]["children_before_kill"])
    while alive and time.monotonic() < deadline:
        time.sleep(0.25)
        alive = [p for p in alive if subprocess.run(["ps", "-p", str(p)], capture_output=True).returncode == 0]
    out["crash"]["children_alive_after_8s"] = alive
    out["crash"]["identity_after_8s"] = {x: rec.identity(x) for x in (a2, g_owner)}
    out["crash"]["surviving_commands"] = {}
    out["crash"]["sigterm_sent"] = []
    for p in alive:
        # Only a child of the App Server this run started whose command names this run's directory.
        command = subprocess.run(
            ["ps", "-o", "command=", "-p", str(p)], capture_output=True, text=True
        ).stdout.strip()
        out["crash"]["surviving_commands"][p] = command
        if command and str(host.BASE) in command:
            os.kill(p, signal.SIGTERM)
            out["crash"]["sigterm_sent"].append(p)
    deadline = time.monotonic() + 8
    remaining = list(out["crash"]["sigterm_sent"])
    while remaining and time.monotonic() < deadline:
        time.sleep(0.25)
        remaining = [p for p in remaining if subprocess.run(["ps", "-p", str(p)], capture_output=True).returncode == 0]
    out["crash"]["alive_after_sigterm"] = remaining

    with App() as app:
        resumed = app.rpc("thread/resume", {"threadId": t1, **THREAD_OPTS})["thread"]
        out["crash"]["rows_after_resume"] = {k: rec.row(seeded[k]) for k in ("crash_unseen", "reply")}
        a3 = rec.where(app, t1)["owner"]
        out["crash"]["identity_after_resume"] = rec.identity(a2)
        rec.prompt(app, "crash-resume", t1, extra={"resume_thread_id": resumed["id"]})
        out["crash"]["new_owner"] = a3
        out["crash"]["generic_tenant_read"] = rec.generic(a2)
        try:
            out["crash"]["new_owner_claim_on_old"] = app.tool(
                t1, "tuple_in", subspace="mailbox/" + a2, keys_pattern={"to": a2},
                claimant=a3, lease_s=30,
            )
        except RuntimeError as error:
            out["crash"]["new_owner_claim_on_old"] = {"rpc_error": str(error)[:300]}
        out["crash"]["rows_after_claim_attempt"] = {k: rec.row(seeded[k]) for k in ("crash_unseen",)}

    # Rebind the clean-exit identity through the engine's normal bind route,
    # as a successor process would, and try to claim its old mail.
    out["rebind"] = {}
    for label, owner in (("clean_exit", a), ("crash", a2)):
        request = Request(
            api.url + "/v1/identity/" + owner, headers={"Authorization": "Bearer " + api.bearer}
        )
        with urlopen(request, timeout=5) as response:
            raw = json.load(response)
        body: dict[str, Any] = {
            **evidence(9100 + len(out["rebind"])),
            "event": "resume",
            "expected_generation": raw["generation"],
        }
        holder = raw.get("holder")
        if raw.get("state") != "ended" and isinstance(holder, dict) and holder.get("pid"):
            body["holder_gone"] = {k: holder.get(k) for k in ("host", "pid", "started_at", "proc_start")}
        status, bound = api.post(f"/v1/identity/{owner}/bind", body)
        result: dict[str, Any] = {
            "state_before": raw.get("state"),
            "generation_before": raw.get("generation"),
            "holder_gone_sent": "holder_gone" in body,
            "status": status,
            "generation_after": bound.get("generation"),
            "state_after": bound.get("state"),
            "error": bound.get("error"),
        }
        token = bound.get("identity_token")
        if status == 200 and token:
            peek_status, peek = api.post(PEEK, {}, token)
            result["peek"] = {"status": peek_status, "ids": peek.get("message_ids")}
            claim_status, claim = api.post(
                "/v1/tuples/in",
                {"subspace": "mailbox/" + owner, "keys_pattern": {"to": owner},
                 "claimant": owner, "lease_s": 30},
                token,
            )
            claimed = (claim.get("tuple") or {}).get("id") if isinstance(claim, dict) else None
            result["claim"] = {"status": claim_status, "claimed_id": claimed,
                               "error": claim.get("error") if isinstance(claim, dict) else None}
            if claimed:
                result["claimed_row"] = rec.row(claimed)
        out["rebind"][label] = result

    never_shown = ("strand_seed", "strand_send", "ended_send", "crash_unseen")
    out["raw_input_scan"] = {k: any(seeded[k] in c for c in host.CAPTURED) for k in never_shown}
    out["model_requests_captured"] = len(host.CAPTURED)
    out["compact_requests"] = {
        "count": len(COMPACT_CAPTURED),
        "body": any(BODY in c for c in COMPACT_CAPTURED),
        "markers": [k for k, m in rec.context.items() if any(m in c for c in COMPACT_CAPTURED)],
        "never_shown_refs": [k for k in never_shown if any(seeded[k] in c for c in COMPACT_CAPTURED)],
    }
    out["all_requests_body"] = any(BODY in c for c in host.CAPTURED)
    out["all_requests_markers"] = [k for k, m in rec.context.items() if any(m in c for c in host.CAPTURED)]
    out["seeded"] = seeded
    out["seed_status"] = rec.seed_status
    out["owners"] = {"t1_before": a, "t1_after_restart": a2, "t1_after_crash": a3, "fresh": b,
                     "fork": c, "interrupt": d, "window": e,
                     "threads": {"t1": t1, "t2": t2, "fork": fork["id"],
                                 "interrupt": d_thread, "window": e_thread}}
    return out


def judge(gates: dict[str, Any], refuted: bool = False) -> dict[str, Any]:
    """Confirmed only when every gate holds. A failed gate is reported, never waived."""
    failed = [k for k, ok in gates.items() if ok is not True]
    verdict = "refuted" if refuted else ("confirmed" if not failed else "gate red")
    return {"verdict": verdict, "failed": failed, "gates": gates}


def pending(row: dict[str, Any]) -> bool:
    """The row exists and is neither consumed nor claimed. An absent row fails."""
    return (
        bool(row) and not row.get("absent") and "created_at" in row
        and row.get("consumed_at") is None and row.get("claim_state") is None
    )


def ended(identity: dict[str, Any]) -> bool:
    return identity.get("state") == "ended" and identity.get("holder_pid") is None and "http" not in identity


def fenced(result: Any, owner: str) -> bool:
    if not isinstance(result, dict) or result.get("is_error") is not True:
        return False
    value = result.get("value")
    text = value.get("error", "") if isinstance(value, dict) else str(value)
    return f"fenced to identity {owner}; only its holder" in text


def verdicts(out: dict[str, Any]) -> dict[str, Any]:
    by = {r["label"]: r for r in out["records"] if "mcp_pid" in r}
    s, t1 = out["seeded"], out["owners"]["threads"]["t1"]
    raw = out["raw_input_scan"]
    v: dict[str, Any] = {}

    warm, res, cmp_ = by["warm"], by["resume-in-place"], by["compact"]
    trio = (warm, res, cmp_)
    v["H1"] = judge({
        "hook ok on all three": all(x["hook_result"] == "ok" for x in trio),
        "compaction completed": cmp_.get("compaction_status") == "completed",
        "same mcp pid": len({x["mcp_pid"] for x in trio}) == 1,
        "same mailbox": len({x["box"] for x in trio}) == 1,
        "same token generation": len({x["token_generation"] for x in trio}) == 1,
        "same engine generation": len({x["engine"].get("generation") for x in trio}) == 1,
        "engine live": all(x["engine"].get("state") == "live" for x in trio),
        "holder pid == mcp pid": all(x["engine"].get("holder_pid") == x["mcp_pid"] for x in trio),
        "resumed thread id == t1": res.get("resume_thread_id") == t1,
    })
    v["H1"]["values"] = {
        "pids": [x["mcp_pid"] for x in trio], "boxes": [x["box"] for x in trio],
        "generations": [(x["token_generation"], x["engine"].get("generation")) for x in trio],
    }

    rr, rp = by["restart-resume"], by["restart-resume-reply"]
    shown = {s[k] for k in ("warm0", "warm", "resume", "compact", "fork_parent")}
    rows = out["old_rows_after_restart"]
    old_owner = out["owners"]["t1_before"]
    v["H2"] = judge({
        "resumed thread id == t1": rr.get("resume_thread_id") == t1,
        "address changed": rr["box"] != warm["box"],
        "hook ok after restart": rr["hook_result"] == "ok" and rp["hook_result"] == "ok",
        "old identity ended, no holder": ended(out["identity_after_exit"][old_owner])
            and ended(out["old_address"]["identity"]),
        "seven old rows present, unconsumed, unclaimed": len(rows) == 7 and all(pending(r) for r in rows.values()),
        "five shown refs in inherited history on both prompts": shown <= set(rr["model_inherited"])
            and shown <= set(rp["model_inherited"]),
        "five shown refs not newly delivered": not (shown & (set(rr["model_new"]) | set(rp["model_new"]))),
        "two never-shown refs absent from all model input": raw["strand_seed"] is False
            and raw["strand_send"] is False,
        "reply delivered": s["reply"] in rp["model_new"],
        "new owner claim on old mailbox fenced": fenced(out["old_address"]["new_owner_claim_on_old"], old_owner),
        "rows unchanged after claim attempt": all(
            pending(r) for r in out["old_address"]["rows_after_claim_attempt"].values()
        ),
    })

    cr, crash = by["crash-resume"], out["crash"]
    v["H2 crash"] = judge({
        "resumed thread id == t1": cr.get("resume_thread_id") == t1,
        "address changed": cr["box"] != rp["box"],
        "hook ok": cr["hook_result"] == "ok",
        "old identity ended, no holder": ended(crash["identity_after_kill"][crash["owner"]])
            and ended(crash["identity_after_8s"][crash["owner"]]),
        "old rows present, unconsumed, unclaimed": len(crash["rows_after_resume"]) == 2
            and all(pending(r) for r in crash["rows_after_resume"].values()),
        "old refs not returned": not ({s["crash_unseen"], s["reply"]} & set(cr["model_new"])),
        "unseen ref absent from all model input": raw["crash_unseen"] is False,
        "new owner claim on old mailbox fenced": fenced(crash["new_owner_claim_on_old"], crash["owner"]),
        "row unchanged after claim attempt": all(pending(r) for r in crash["rows_after_claim_attempt"].values()),
    })
    v["H2 crash"]["recorded"] = {
        "children alive after 8 s": crash["children_alive_after_8s"],
        "surviving child commands": crash["surviving_commands"],
        "sigterm sent": crash["sigterm_sent"],
    }

    fk = by["fork"]
    v["H3"] = judge({
        "hook ok": fk["hook_result"] == "ok",
        "fork has its own mailbox": fk["box"] != warm["box"],
        "fresh read is only the fork's ref": fk["model_new"] == [s["fork_child"]],
        "no parent ref newly delivered": not (shown & set(fk["model_new"])),
        "inherited refs are parent refs": bool(fk["model_inherited"]) and set(fk["model_inherited"]) <= shown,
        "late parent mail absent": s["fork_parent"] not in fk["model_new"] + fk["model_inherited"],
        "parent reads late mail next prompt": s["fork_parent"] in by["fork-parent-after"]["model_new"],
    })

    r1, r2 = by["retry-after-hook-interrupt"], by["retry-after-model-interrupt"]
    i1, i2 = out["interrupt_during"], out["interrupt_after"]
    during_tags = {e["tag"] for e in i1["mcp_events"]}
    after_tags = {e["tag"] for e in i2["mcp_events"]}
    v["H4"] = judge({
        "during: interrupted": i1["turn_status"] == "interrupted",
        "during: completed while query paused": i1["completed_while_query_paused"] is True,
        "during: hook events started only": bool(i1["hooks"]) and all(h[0] == "hook/started" for h in i1["hooks"]),
        "during: no model request": i1["model_requests"] == 0,
        "during: hook read finished with the ref": len(i1["mcp_events"]) == 1
            and i1["mcp_events"][0]["ids"] == [s["interrupt"]],
        "after: interrupted": i2["turn_status"] == "interrupted",
        "after: one model request carrying the ref": i2["model_requests"] == 1
            and s["interrupt"] in i2["held_request_refs"],
        "after: held request has no body or marker": i2["held_request_body"] is False
            and not i2["held_request_context_markers"],
        "rows present, unconsumed, unclaimed": pending(out["interrupt_during_row"])
            and pending(out["interrupt_after_row"]),
        "retries hook ok": r1["hook_result"] == "ok" and r2["hook_result"] == "ok",
        "retries delivered": s["interrupt"] in r1["model_new"] and s["interrupt"] in r2["model_new"],
        "during-hook output absent from later history": bool(during_tags)
            and not (during_tags & set(r1["inherited_tags"] + r2["inherited_tags"])),
        "after-hook output present in retry history": bool(after_tags) and after_tags <= set(r2["inherited_tags"]),
    })

    w, wc, wa = by["window-9"], by["window-after-claim"], by["window-after-ack"]
    seeded9 = out["window_seeded"]
    claim = out["window_claim"]["value"]
    v["H5"] = judge(
        {
            "hook ok": all(x["hook_result"] == "ok" for x in (w, wc, wa)),
            "eight returned, equal to the first eight seeded": w["hook_returned"] == seeded9[:8],
            "claim succeeded on the oldest": isinstance(claim, dict) and bool(claim.get("claim_id"))
                and claim.get("tuple", {}).get("id") == seeded9[0],
            "after claim: same eight returned, claimed ref included": wc["hook_returned"] == seeded9[:8],
            "ninth absent after claim": seeded9[8] not in wc["model_new"],
            "ack succeeded": bool(out["window_ack"]) and out["window_ack"]["is_error"] is False,
            "after ack: refs two through nine returned": wa["hook_returned"] == seeded9[1:],
            "ninth present after ack": seeded9[8] in wa["model_new"],
        },
        refuted=seeded9[8] in w["model_new"],
    )

    es, rb = out["ended_send"], out["rebind"]
    send = es["result"]
    old_ids = {s[k] for k in ("warm0", "warm", "resume", "compact", "fork_parent", "strand_seed",
                              "strand_send", "ended_send")}
    crash_ids = {s["crash_unseen"], s["reply"]}

    def rebound(result: dict[str, Any], expected: set[str]) -> bool:
        peek = result.get("peek") or {}
        claim_result = result.get("claim") or {}
        ids = peek.get("ids") or []
        return (
            result.get("status") == 200 and result.get("state_before") == "ended"
            and result.get("generation_before") == 1
            and result.get("state_after") == "live" and result.get("generation_after") == 2
            and peek.get("status") == 200 and set(ids) == expected
            and claim_result.get("status") == 200 and bool(ids) and claim_result.get("claimed_id") == ids[0]
            and (result.get("claimed_row") or {}).get("claim_state") == "claimed"
        )

    v["H6"] = judge({
        "address ended at send": ended(es["identity_at_send"]),
        "send succeeded": isinstance(send, dict) and send.get("is_error") is False
            and isinstance(send.get("value"), dict) and bool(send["value"].get("tuple_id")),
        "send result carried no notice": isinstance(send.get("value"), dict) and "notice" not in send["value"],
        "send address_kind identity": isinstance(send.get("value"), dict)
            and send["value"].get("address_kind") == "identity",
        "row present, unconsumed, ttl 604800": pending(es["row"]) and es["row"].get("ttl_s") == 604800,
        "sender mailbox received no bounce": es["sender_mailbox_before"]["status"] == 200
            and es["sender_mailbox_after"]["status"] == 200
            and es["sender_mailbox_after"]["ids"] == es["sender_mailbox_before"]["ids"],
        "sent ref absent from all model input": raw["ended_send"] is False,
        "clean-exit rebind: 200, live gen 2, old IDs, claim": rebound(rb["clean_exit"], old_ids),
        "crash rebind: 200, live gen 2, old IDs, claim": rebound(rb["crash"], crash_ids),
    })
    return v


def main() -> None:
    if not __debug__ or not host.PACKAGED:
        raise SystemExit("Run the packaged fixture with assertions enabled")
    os.umask(0o077)
    BARRIER.mkdir()
    os.environ["RDR268_BARRIER_DIR"] = str(BARRIER)
    os.environ["NX_TEST_PG_ROOT"] = str(host.BASE / "pg")
    (host.BASE / "pg").mkdir()
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
    os.environ["NX_SERVICE_BIND"] = "127.0.0.1"
    os.environ.pop("NX_VOYAGE_API_KEY", None)
    original = substrate.engine_argv

    def experimental(java: str) -> list[str]:
        argv = original(java)
        assert argv[-2] == "-jar"
        argv[-1] = str(host.BASE / "engine-spike.jar")
        return argv

    substrate.engine_argv = experimental
    release = acquire(
        "RDR-268 continuity experiment", wait_seconds=1800,
        on_wait=lambda holder, waited: host.report("waiting for suite lease", holder, round(waited)),
    )
    if not callable(release):
        raise SystemExit("suite lease unavailable")
    unconfirmed: list[str] = ["not run"]
    try:
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                host.report("starting experimental engine")
                state = substrate.ensure_engine()
                with substrate.minted_test_tenant(state) as (tenant, bearer):
                    host.configure(state["base_url"], bearer, server.server_port, combined=True)
                    out: dict[str, Any] = {}
                    try:
                        exercise(state, tenant, Api(state["base_url"], bearer), out)
                        out["verdicts"] = verdicts(out)
                    finally:
                        SUMMARY.write_text(json.dumps(out, indent=1, default=str))
                    for key, result in out["verdicts"].items():
                        host.report(key, result["verdict"], "failed", result["failed"])
                    unconfirmed = [k for k, r in out["verdicts"].items() if r["verdict"] != "confirmed"]
            finally:
                Hold.release.set()
                host.cleanup_fixture()
                server.shutdown()
    finally:
        try:
            substrate._teardown()
        finally:
            substrate.engine_argv = original
            release()
    if unconfirmed:
        host.report("NOT CONFIRMED", unconfirmed)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
