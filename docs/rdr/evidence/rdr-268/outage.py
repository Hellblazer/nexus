# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cold start, engine outage, retry budget and credential refresh for the prompt hook.

Run from engine/run_outage.sh. Reuses the continuity driver's App Server
client, recorder and model fixture. Every verdict goes through gates that can
go red, and the driver exits 1 on any red gate.
"""

from __future__ import annotations

import http.server
import json
import os
import queue
import re
import shutil
import signal
import statistics
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from tests import _engine_substrate as substrate
from tests._suite_lease import acquire

import continuity as cont
import run as host
from continuity import BODY, NOTICE, THREAD_OPTS, Model, Recorder, lines, pending
from fence_probe import Api

cont.RESULTS = host.BASE / "outage.jsonl"
SUMMARY = host.BASE / "outage-summary.json"
BUDGET_MS = 3000
COLD_RUNS = 4
REFRESH_WAIT_S = 840
SLEEP_STEP_S = 4000   # past the one-hour token life: the lease's wall clock after a sleep that outlived its token
C1S_RUNS = 4          # run 0 with an empty uv cache, then warm


class App(cont.App):
    """continuity.App with a receive timestamp on every logged notification."""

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
            if method.startswith(cont.WATCH):
                event["_rx_ms"] = round(time.time() * 1000)
                with host.WIRE.open("a") as f:
                    f.write(json.dumps(event) + "\n")
            if filter_(event):
                return event
            if ("id" in event and "method" not in event) or method in cont.KEEP:
                self.backlog.append(event)


def ps_command(pid: int) -> str:
    return subprocess.run(
        ["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True
    ).stdout.strip()


def safe_identity(rec: Recorder, owner: str) -> dict[str, Any]:
    try:
        return rec.identity(owner)
    except OSError as error:
        return {"unreachable": type(error).__name__}


def wait_events(ev0: int, seconds: float) -> list[dict[str, Any]]:
    deadline = time.monotonic() + seconds
    while len(lines(host.EVENTS)) == ev0 and time.monotonic() < deadline:
        time.sleep(0.05)
    return [json.loads(x) for x in lines(host.EVENTS)[ev0:]]


def observe(
    app: App, rec: Recorder, label: str, thread: str, *, event_wait: float = 25.0,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One prompt that tolerates a failed or timed-out hook. Waits for the MCP read to finish."""
    ev0, w0, c0 = len(lines(host.EVENTS)), len(lines(host.WIRE)), len(host.CAPTURED)
    nonce = uuid.uuid4().hex
    t_send = time.time()
    rid = app.begin(thread, f"continue {label} {nonce}")
    response = app.until(lambda v: v.get("id") == rid, 15)
    assert "error" not in response, response
    turn_id = response["result"]["turn"]["id"]
    done = app.completed(thread, turn_id, 60)
    t_done = time.time()
    events = wait_events(ev0, event_wait)
    inputs = host.CAPTURED[c0:]
    model_input = inputs[-1] if inputs else ""
    wire = [json.loads(x) for x in lines(host.WIRE)[w0:]]
    hooks = []
    for e in wire:
        if e["method"].startswith("hook/") and e["params"].get("threadId") == thread:
            run_ = e["params"]["run"]
            hooks.append({
                "method": e["method"], "status": run_["status"], "duration_ms": run_.get("durationMs"),
                "rx_ms": e.get("_rx_ms"), "emitted_ms": e.get("emittedAtMs"),
            })
    completed = [h for h in hooks if h["method"] == "hook/completed"]
    event = events[0] if events else {}
    refs = NOTICE.findall(model_input)
    # The model input carries the thread's history, so notices from earlier turns reappear. A notice counts for this
    # turn only when no earlier captured request carried it (the first run counted history and went red on that).
    prior = {x for earlier in host.CAPTURED[:c0] for x in NOTICE.findall(earlier)}
    fresh = [x for x in refs if x not in prior]
    new = list(dict.fromkeys(r for r, t in refs if event and t == event.get("tag")))
    hook_done_ms = None
    if completed:
        stamp = completed[0]["emitted_ms"] or completed[0]["rx_ms"]
        hook_done_ms = round(stamp - t_send * 1000) if stamp else None
    record = {
        "label": label,
        "thread": thread,
        "turn": turn_id,
        "turn_status": done["status"],
        "turn_ms": round((t_done - t_send) * 1000),
        "send_to_hook_completed_ms": hook_done_ms,
        "hooks": hooks,
        "hook_status": completed[0]["status"] if completed else None,
        "hook_duration_ms": completed[0]["duration_ms"] if completed else None,
        "model_requests": len(inputs),
        "mcp_events": len(events),
        "mcp_pid": event.get("pid"),
        "token_owner": event.get("owner"),
        "token_generation": event.get("generation"),
        "mcp_result": event.get("result"),
        "mcp_bound": event.get("bound"),
        "attempts": len(event.get("requests", [])),
        "attempt_times_s": event.get("request_times", []),
        "statuses": event.get("statuses", []),
        "mcp_read_ms": round((event["finished"] - event["started"]) * 1000) if event else None,
        "mcp_start_after_send_ms": round((event["started"] - t_send) * 1000) if event else None,
        "mcp_started_at": event.get("started"),
        "hook_returned": event.get("ids", []),
        "model_new": new,
        "notices_in_input": len(refs),
        "notices_this_turn": len(fresh),
        "notices_in_history": len(refs) - len(fresh),
        "body_in_input": BODY in model_input,
        **(extra or {}),
    }
    rec.log(record)
    host.report(
        "observe", label, record["turn_status"], "hook", record["hook_status"], record["hook_duration_ms"],
        "ms attempts", record["attempts"], record["mcp_result"], "new", len(new),
    )
    return record


def cold_start(
    rec: Recorder, run: int, *, prefix: str = "cold",
    inspect: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A fresh App Server, a fresh thread and an immediate first prompt. *inspect* runs while the App Server is up."""
    assert re.fullmatch(r"[\w-]+", rec.tenant)
    query = f"SELECT id FROM nexus.identity_records WHERE tenant_id='{rec.tenant}'"
    known = set(rec.sql(query))
    seeded: dict[str, Any] = {}
    stop = threading.Event()

    def poll() -> None:
        while not stop.is_set():
            new = sorted(set(rec.sql(query)) - known)
            if new:
                ref, _ = rec.mail(new[0])
                seeded.update(owner=new[0], ref=ref, seeded_at=time.time(), new_identities=new)
                return
            time.sleep(0.02)

    t_app = time.time()
    with App() as app:
        t_ready = time.time()
        w0 = len(lines(host.WIRE))
        poller = threading.Thread(target=poll, daemon=True)
        poller.start()
        t_thread = time.time()
        thread = app.rpc("thread/start", THREAD_OPTS)["thread"]["id"]
        record = observe(app, rec, f"{prefix}-{run}", thread, extra={"cold_run": run, "cold_prefix": prefix})
        poller.join(timeout=30)
        stop.set()
        status = [
            json.loads(x) for x in lines(host.WIRE)[w0:]
            if json.loads(x)["method"] == "mcpServer/startupStatus/updated"
            and json.loads(x)["params"].get("threadId") == thread
        ]
        ready = [s for s in status if s["params"]["status"] == "ready"]
        record.update(
            app_server_init_ms=round((t_ready - t_app) * 1000),
            mcp_status=[(s["params"]["status"], s["params"].get("durationMs")) for s in status],
            mcp_errors=[s["params"].get("error") for s in status if s["params"].get("error")],
            mcp_startup_ms=ready[0]["params"].get("durationMs") if ready else None,
            mcp_ready_after_thread_start_ms=(
                round((ready[0].get("emittedAtMs") or ready[0]["_rx_ms"]) - t_thread * 1000) if ready else None
            ),
            seeded=seeded,
        )
        if seeded and record["mcp_started_at"] and record["attempt_times_s"]:
            # Against the read request itself (the tool's start plus its first request's offset).
            first_request = record["mcp_started_at"] + record["attempt_times_s"][0]
            record["seeded_before_read_ms"] = round((first_request - seeded["seeded_at"]) * 1000)
        record["cold_ref_in_input"] = bool(seeded) and seeded["ref"] in record["model_new"]
        record["row_after_cold"] = rec.row(seeded["ref"]) if seeded else {"absent": True}
        if inspect is not None:
            record["inspected"] = inspect(record)
        try:
            warm = rec.prompt(app, f"{prefix}-{run}-next", thread)
        except (AssertionError, RuntimeError, TimeoutError) as error:   # an MCP that never came up: a red gate, not a crash
            record["next_prompt_error"] = f"{type(error).__name__}: {str(error)[:300]}"
            warm = {"model_new": [], "hook_result": None}
        record["next_prompt_delivered"] = bool(seeded) and seeded["ref"] in warm["model_new"]
        record["next_prompt_hook_ok"] = warm["hook_result"] == "ok"
    rec.log({**record, "label": f"{prefix}-{run}-summary"})
    return record


def lease(app: App, thread: str) -> dict[str, Any]:
    return app.tool(thread, "rdr268_lease")["value"]


def engine_pid(state: dict[str, Any]) -> tuple[int, str]:
    pid = state["svc"].pid
    command = ps_command(pid)
    assert "engine-spike.jar" in command and str(host.BASE) in command, command
    return pid, command


def expire_token(state: dict[str, Any], tenant: str, owner: str) -> None:
    """Expire one identity's token row in the engine's table; the client is not told."""
    assert re.fullmatch(r"i\d+", owner) and re.fullmatch(r"[\w-]+", tenant)
    substrate._psql_command(
        state["pg_bin"], state["pg_port"], state["pg_user"],
        "DO $$ BEGIN UPDATE nexus.identity_tokens "
        "SET created_at=now()-interval '2 hours', expires_at=now()-interval '1 second' "
        f"WHERE tenant_id='{tenant}' AND identity_id='{owner}'; "
        "IF NOT FOUND THEN RAISE EXCEPTION 'no fixture token'; END IF; END $$;",
    )


def wait_ready(app: App, thread: str, seconds: float) -> dict[str, Any] | None:
    """The next MCP ready notification for *thread*, or None."""
    try:
        return app.until(
            lambda e: e.get("method") == "mcpServer/startupStatus/updated"
            and e["params"].get("threadId") == thread and e["params"].get("status") == "ready",
            seconds,
        )
    except TimeoutError:
        return None


LAPSE_TEXT = ("identity_token_lapsed", "identity expired during sleep")


def lapse_traces() -> dict[str, Any]:
    """Where the lapse notice appeared: model inputs, App Server notifications, and files in the run directory."""
    files = []
    for path in host.BASE.rglob("*"):
        if not path.is_file() or "pg" in path.relative_to(host.BASE).parts[:1] \
                or path.suffix in (".jar", ".class", ".py", ".java"):
            continue
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        hits = [t for t in LAPSE_TEXT if t in text]
        if hits:
            found = [x for x in text.splitlines() if any(t in x for t in LAPSE_TEXT)]
            files.append({"file": str(path.relative_to(host.BASE)), "hits": hits,
                          "identities": sorted(set(re.findall(r"identity='(i\d+)'", "\n".join(found)))),
                          "lines": [x[:300] for x in found][:20]})
    return {
        "model_inputs": sum(any(t in x for t in LAPSE_TEXT) for x in host.CAPTURED),
        "wire": sum(any(t in x for t in LAPSE_TEXT) for x in lines(host.WIRE)),
        "files": files,
    }


def sleep_step(
    app: App, rec: Recorder, state: dict[str, Any], tenant: str, thread: str, owner: str, ref: str, label: str,
) -> dict[str, Any]:
    """C4s: what the lease sees after the machine slept past the token's life. The engine's row is expired (its clock
    passed the expiry during the sleep) and the lease's wall clock steps forward by SLEEP_STEP_S while its monotonic
    clock does not, which the lease reads as a wake. Then the driver polls until the lease lapses or 120 s pass."""
    s: dict[str, Any] = {"owner": owner, "thread": thread, "mail": ref}
    s["lease_before"] = lease(app, thread)
    expire_token(state, tenant, owner)
    s["stepped_at"] = time.time()
    s["step"] = app.tool(thread, "rdr268_clock", offset_s=SLEEP_STEP_S)["value"]
    polls = []
    deadline = time.time() + 120
    while time.time() < deadline:
        now = lease(app, thread)
        polls.append({"t_s": round(time.time() - s["stepped_at"], 1), **{k: v for k, v in now.items() if k != "binds"}})
        if now.get("token_lapsed"):
            break
        time.sleep(2)
    s["polls"] = polls
    s["lease_after"] = lease(app, thread)
    s["identity_at_lapse"] = safe_identity(rec, owner)
    s["dark"] = observe(app, rec, f"{label}-dark", thread)
    s["row_dark"] = rec.row(ref)
    return s


def sleep_later(app: App, rec: Recorder, s: dict[str, Any], label: str) -> None:
    """The same thread minutes later: one prompt, the lease and the engine's view of the identity."""
    s["later_at"] = time.time()
    s["later"] = observe(app, rec, f"{label}-later", s["thread"])
    s["lease_later"] = lease(app, s["thread"])
    s["identity_later"] = safe_identity(rec, s["owner"])


def c4d(state: dict[str, Any], tenant: str, rec: Recorder, out: dict[str, Any]) -> None:
    """C4d: the expired-token case under a data credential, the kind a managed install holds.

    A mint-locked credential is issued through the operator route (what ``nx service token issue --scope mint-locked``
    calls), and the MCP process gets it as NX_MINT_TOKEN and NX_MINT_TENANT in place of NX_SERVICE_TOKEN, as a managed
    install's environment or config does. The client then self-mints the data tokens it sends."""
    d: dict[str, Any] = {}
    out["c4d"] = d
    assert urlparse(state["base_url"]).hostname == "127.0.0.1", state["base_url"]
    r = httpx.post(f"{state['base_url']}/v1/service-tokens/issue",
                   json={"tenant": tenant, "scope": "mint-locked", "label": "rdr268-c4d"},
                   headers={"Authorization": f"Bearer {state['bearer']}"}, timeout=30)
    assert r.status_code == 200, (r.status_code, r.text[:200])
    issued = r.json()
    mint = issued["token"]
    d["issued"] = {"status": r.status_code, "scope": issued.get("scope"), "tenant": issued.get("tenant")}
    # The helper reads this file at process start (see outage_mcp.py); every MCP process started while it exists
    # holds the mint credential in place of the tenant token.
    credential = host.EVENTS.with_name("c4d-credential.json")
    fd = os.open(credential, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump({"mint_token": mint, "mint_tenant": tenant}, stream)
    try:
        assert "NX_SERVICE_TOKEN" not in host.ENV
        with App() as app:
            t = app.fresh()
            owner = rec.where(app, t)["owner"]
            bound_at = time.time()
            d.update(thread=t, owner=owner)
            d["lease_initial"] = lease(app, t)
            ref = rec.mail(owner)[0]
            d["mail"] = ref
            ts = app.fresh()
            s_owner = rec.where(app, ts)["owner"]
            s_ref = rec.mail(s_owner)[0]
            d["baseline"] = rec.prompt(app, "c4d-baseline", t)
            sleep_baseline = rec.prompt(app, "c4s-data-baseline", ts)
            expire_token(state, tenant, owner)
            d["expired_at"] = time.time()
            d["expired"] = observe(app, rec, "c4d-expired", t)
            d["row_dark"] = rec.row(ref)
            out["c4s_data"] = sleep_step(app, rec, state, tenant, ts, s_owner, s_ref, "c4s-data")
            out["c4s_data"]["baseline"] = sleep_baseline
            polls = []
            while time.time() < bound_at + REFRESH_WAIT_S:
                now = lease(app, t)
                polls.append({"t_s": round(time.time() - bound_at), **{k: v for k, v in now.items() if k != "binds"}})
                if now.get("token_lapsed") or now.get("token_sha") != d["lease_initial"].get("token_sha"):
                    break
                time.sleep(15)
            d["lease_polls"] = polls
            d["lease_final"] = lease(app, t)
            d["after_refresh"] = observe(app, rec, "c4d-after-refresh", t)
            d["later"] = observe(app, rec, "c4d-later", t)
            d["identity_after_lapse"] = safe_identity(rec, owner)
            sleep_later(app, rec, out["c4s_data"], "c4s-data")
            # Reconnect, first as the App Server's own MCP reload, then as a host restart with thread/resume.
            try:
                d["reload_result"] = app.rpc("config/mcpServer/reload", None)
            except RuntimeError as error:
                d["reload_result"] = {"error": str(error)[:300]}
            ready = wait_ready(app, t, 30)
            d["reload_ready"] = None if ready is None else ready["params"].get("durationMs")
            d["after_reload"] = observe(app, rec, "c4d-after-reload", t)
            out["c4s_data"]["after_reload"] = observe(app, rec, "c4s-data-after-reload", ts)
        d["identity_after_exit"] = safe_identity(rec, owner)
        with App() as app:
            app.rpc("thread/resume", {"threadId": t, **THREAD_OPTS})
            d["after_restart"] = observe(app, rec, "c4d-after-restart", t)
            new_owner = d["after_restart"].get("token_owner")
            d["new_owner"] = new_owner
            if new_owner and new_owner != owner:
                new_ref = rec.mail(new_owner)[0]
                d["new_mail"] = new_ref
                d["new_address"] = observe(app, rec, "c4d-new-address", t)
                d["new_address_delivered"] = new_ref in d["new_address"]["model_new"]
            d["old_ref_after_restart"] = ref in d["after_restart"]["model_new"]
            d["lease_after_restart"] = lease(app, t)
        d["row_final"] = rec.row(ref)
        d["identity_final"] = safe_identity(rec, owner)
    finally:
        credential.unlink()
        # The mint path's data-token lease cache in the shared config directory. No MCP process of this run is left
        # to recreate it.
        d["data_token_leases_removed"] = []
        for cached in [*(host.BASE / "nx").glob("data_token_lease.*"), *(host.BASE / "nx").glob("data_token_mint_lock.*")]:
            d["data_token_leases_removed"].append(cached.name)
            cached.unlink()


REPO = Path(substrate.__file__).resolve().parents[1]
SHIPPED_PLUGIN = REPO / "codex/conexus"
FLOOR = 'Version(installed.base_version) <= Version("8.7.1")'
PLUGIN_CACHE = host.PROFILE / "plugins/cache/rdr268-fixture/probe/0.0.1"
PLUGIN_SOURCE = host.BASE / "market/probe"


def hook_trust(app: App) -> dict[str, Any]:
    hooks = host.hook_entries(app.rpc("hooks/list", {"cwds": [str(host.WORK)]}))
    assert len(hooks) == 1, hooks
    return {"status": hooks[0]["trustStatus"], "hash": hooks[0]["currentHash"]}


def retrust(config: Path, current_hash: str) -> None:
    """Point the profile's trust entry at the hook's current hash, as configure() does after install."""
    declaration, content = current_hash.split("/")
    text = config.read_text()
    text, n1 = re.subn(r'(?m)^trusted_hash = ".*"$', f"trusted_hash = {json.dumps(declaration)}", text)
    text, n2 = re.subn(r'(?m)^trusted_content_hash = ".*"$', f"trusted_content_hash = {json.dumps(content)}", text)
    assert n1 == n2 == 1, (n1, n2)
    config.write_text(text)


def mcp_chain(record: dict[str, Any]) -> dict[str, Any]:
    """The MCP process and its parent, from ps, while the App Server is up."""
    pid = record.get("mcp_pid")
    if not pid:
        return {"pid": None}
    ppid = int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout.strip() or 0)
    return {"pid": pid, "command": ps_command(pid), "parent_pid": ppid, "parent_command": ps_command(ppid) if ppid else ""}


def c1s(rec: Recorder, out: dict[str, Any]) -> None:
    """C1s: cold starts through the shipped launcher. The plugin's MCP definition becomes the nexus entry of
    codex/conexus/mcp.json (uv run --no-config --no-project --python >=3.12 ${PLUGIN_ROOT}/launch/codex_session.py) with
    no timeout overrides, and launch/codex_session.py is the shipped file. Its nx-mcp is found on PATH: a shim dir holds
    the preview runtime's nx and an nx-mcp that runs the research helper, so the hook still has its tool."""
    c: dict[str, Any] = {"runs": []}
    out["c1s"] = c
    shipped_json = json.loads((SHIPPED_PLUGIN / "mcp.json").read_text())
    shipped_def = shipped_json["mcpServers"]["nexus"]
    shipped_launcher = (SHIPPED_PLUGIN / "launch/codex_session.py").read_text()
    assert shipped_launcher.count(FLOOR) == 1
    relaxed = shipped_launcher.replace(FLOOR, FLOOR.replace("<=", "<"))
    c["launcher_change"] = {"from": FLOOR, "to": FLOOR.replace("<=", "<"),
                            "lines_changed": sum(a != b for a, b in zip(shipped_launcher.splitlines(), relaxed.splitlines()))}
    c["shipped_args"] = shipped_def["args"]
    shim = host.BASE / "c1s-bin"
    shim.mkdir()
    (shim / "nx").symlink_to(host.RUNTIME.parent / "nx")
    (shim / "nx-mcp").write_text(f'#!/bin/sh\nexec {json.dumps(str(host.RUNTIME))} {json.dumps(str(host.BASE / "combined_mcp.py"))}\n')
    (shim / "nx-mcp").chmod(0o700)
    uv = subprocess.run(["which", "uv"], capture_output=True, text=True).stdout.strip()
    assert uv, "uv not on PATH"
    (shim / "uv").symlink_to(uv)
    python_dir = subprocess.run([uv, "python", "dir"], capture_output=True, text=True).stdout.strip()
    cache = host.BASE / "uv-cache"
    cache.mkdir()
    c["nx_version"] = subprocess.run([str(shim / "nx"), "--version"], capture_output=True, text=True).stdout.strip()
    c["uv_version"] = subprocess.run([uv, "--version"], capture_output=True, text=True).stdout.strip()
    originals = {d: (d / "mcp.json").read_text() for d in (PLUGIN_CACHE, PLUGIN_SOURCE)}
    env = dict(json.loads(originals[PLUGIN_CACHE])["mcpServers"]["nexus"]["env"])
    env.update(PATH=f"{shim}:/usr/bin:/bin", UV_CACHE_DIR=str(cache), UV_PYTHON_INSTALL_DIR=python_dir,
               UV_PYTHON_DOWNLOADS="never")
    c["env_keys"] = sorted(env)

    def install(launcher_text: str) -> None:
        definition = {"$schema": shipped_json["$schema"], "mcpServers": {"nexus": {"type": "stdio", "command": shipped_def["command"],
                                                "args": shipped_def["args"], "env": env}}}
        assert not ({"startup_timeout_sec", "tool_timeout_sec"} & set(definition["mcpServers"]["nexus"]))
        for d in (PLUGIN_CACHE, PLUGIN_SOURCE):
            (d / "launch").mkdir(exist_ok=True)
            (d / "launch/codex_session.py").write_text(launcher_text)
            (d / "mcp.json").write_text(json.dumps(definition))

    config = host.PROFILE / "config.toml"
    try:
        install(relaxed)
        with App() as app:
            c["trust_before"] = hook_trust(app)
        if c["trust_before"]["status"] != "trusted":
            retrust(config, c["trust_before"]["hash"])
            with App() as app:
                c["trust_after"] = hook_trust(app)
        else:
            c["trust_after"] = c["trust_before"]
        # A fresh, empty uv cache for run 0, whatever the trust checks above left in it.
        c["cache_entries_after_trust_check"] = len(list(cache.iterdir()))
        shutil.rmtree(cache)
        cache.mkdir()
        c["cache_empty_before_run0"] = not any(cache.iterdir())
        for i in range(C1S_RUNS):
            record = cold_start(rec, i, prefix="c1s", inspect=mcp_chain)
            record["uv_cache"] = "cold" if i == 0 else "warm"
            c["runs"].append(record)
        # The shipped launcher unchanged, with a warm cache: what it does with this commit's 8.7.1 runtime.
        install(shipped_launcher)
        with App() as app:
            w0 = len(lines(host.WIRE))
            thread = app.rpc("thread/start", THREAD_OPTS)["thread"]["id"]
            verbatim = observe(app, rec, "c1s-verbatim", thread, event_wait=3)
            status = [json.loads(x)["params"] for x in lines(host.WIRE)[w0:]
                      if json.loads(x)["method"] == "mcpServer/startupStatus/updated"
                      and json.loads(x)["params"].get("threadId") == thread]
            verbatim["mcp_status"] = [(x["status"], x.get("durationMs"), (x.get("error") or "")[:400]) for x in status]
        c["verbatim"] = verbatim
    finally:
        for d, text in originals.items():
            (d / "mcp.json").write_text(text)
            launch = d / "launch/codex_session.py"
            if launch.exists():
                launch.unlink()
                (d / "launch").rmdir()


def exercise(state: dict[str, Any], tenant: str, api: Api, out: dict[str, Any]) -> None:
    rec = Recorder(api, state, tenant)
    out["records"] = rec.records
    out["signals"] = []

    # C1: repeated cold starts.
    out["cold"] = [cold_start(rec, i) for i in range(COLD_RUNS)]

    with App() as app:
        threads = {k: app.fresh() for k in ("expire", "control", "outage", "sleep")}
        owners = {k: rec.where(app, t)["owner"] for k, t in threads.items()}
        bound_at = time.time()
        out["owners"], out["threads"] = owners, threads
        mail = {k: rec.mail(owners[k])[0] for k in threads}
        out["mail"] = mail
        out["baseline"] = {k: rec.prompt(app, f"baseline-{k}", t) for k, t in threads.items()}
        out["lease_initial"] = {k: lease(app, threads[k]) for k in ("expire", "control", "sleep")}
        o, o_owner = threads["outage"], owners["outage"]

        # C2: engine refused. stop_engine signals the engine's process group and proves it down.
        out["identity_before_refused"] = safe_identity(rec, o_owner)
        pid, command = engine_pid(state)
        out["signals"].append({"pid": pid, "command": command, "signal": "SIGTERM to its process group (stop_engine)"})
        substrate.stop_engine(state)
        out["refused"] = observe(app, rec, "refused", o)
        out["row_refused"] = None  # the database is up; read the row after the restart below
        substrate.restart_engine(state)
        out["engine_restarted_pid"] = state["svc"].pid
        out["row_refused"] = rec.row(mail["outage"])
        out["identity_after_refused"] = safe_identity(rec, o_owner)
        out["recover_refused"] = observe(app, rec, "recover-refused", o)

        # C2b: engine hung.
        out["identity_before_hung"] = safe_identity(rec, o_owner)
        pid, command = engine_pid(state)
        os.kill(pid, signal.SIGSTOP)
        out["signals"].append({"pid": pid, "command": command, "signal": "SIGSTOP"})
        try:
            # Wait, still stopped, for the MCP read to give up, so the resume cannot answer it.
            out["hung"] = observe(app, rec, "hung", o, event_wait=12.0)
        finally:
            os.kill(pid, signal.SIGCONT)
            out["signals"].append({"pid": pid, "command": command, "signal": "SIGCONT"})
        time.sleep(2)
        out["row_hung"] = rec.row(mail["outage"])
        out["identity_after_hung"] = safe_identity(rec, o_owner)
        out["recover_hung"] = observe(app, rec, "recover-hung", o)

        # C3: injected 502 and 500 below the client's retry code.
        injected = {}
        for status in (502, 500):
            app.tool(o, "rdr268_fault", status=status)
            injected[status] = observe(app, rec, f"fault-{status}", o, event_wait=30.0)
            app.tool(o, "rdr268_fault", status=0)
        out["injected"] = injected
        out["row_injected"] = rec.row(mail["outage"])
        out["recover_injected"] = observe(app, rec, "recover-injected", o)

        # C3 and C4: expire one identity's token in the database, as the combined run did.
        x = owners["expire"]
        assert re.fullmatch(r"i\d+", x)
        substrate._psql_command(
            state["pg_bin"], state["pg_port"], state["pg_user"],
            "DO $$ BEGIN UPDATE nexus.identity_tokens "
            "SET created_at=now()-interval '2 hours', expires_at=now()-interval '1 second' "
            f"WHERE tenant_id='{tenant}' AND identity_id='{x}'; "
            "IF NOT FOUND THEN RAISE EXCEPTION 'no fixture token'; END IF; END $$;",
        )
        out["expired_at"] = time.time()
        out["expired"] = observe(app, rec, "expired", threads["expire"])

        # C4s under the tenant credential: the sleep case on the fourth thread, while the C4 wait runs.
        out["c4s_tenant"] = sleep_step(
            app, rec, state, tenant, threads["sleep"], owners["sleep"], mail["sleep"], "c4s-tenant")
        out["c4s_tenant"]["baseline"] = out["baseline"]["sleep"]
        out["row_expire_dark"] = rec.row(mail["expire"])

        # C4: wait for the identity lease's own refresh (due under 50 minutes of a one-hour token, checked each minute).
        polls = []
        deadline = bound_at + REFRESH_WAIT_S
        initial = out["lease_initial"]
        while time.time() < deadline:
            now = {k: lease(app, threads[k]) for k in ("expire", "control")}
            polls.append({"t_s": round(time.time() - bound_at), **now})
            control_refreshed = now["control"].get("token_sha") != initial["control"].get("token_sha")
            expire_settled = now["expire"].get("token_lapsed") or (
                now["expire"].get("token_sha") != initial["expire"].get("token_sha")
            )
            if control_refreshed and expire_settled:
                break
            time.sleep(15)
        out["lease_polls"] = polls
        out["lease_final"] = polls[-1] if polls else {}
        out["identity_after_refresh"] = {k: safe_identity(rec, owners[k]) for k in ("expire", "control")}
        sleep_later(app, rec, out["c4s_tenant"], "c4s-tenant")
        out["after_refresh"] = {
            "control": observe(app, rec, "after-refresh-control", threads["control"]),
            "expire": observe(app, rec, "after-refresh-expire", threads["expire"]),
        }
        out["row_expire"] = rec.row(mail["expire"])
        out["refresh_wait_s"] = round(time.time() - bound_at)
        # Reconnect short of a restart, after every other main-phase measurement: the App Server's MCP reload.
        try:
            out["c4s_tenant"]["reload_result"] = app.rpc("config/mcpServer/reload", None)
        except RuntimeError as error:
            out["c4s_tenant"]["reload_result"] = {"error": str(error)[:300]}
        ready = wait_ready(app, threads["sleep"], 30)
        out["c4s_tenant"]["reload_ready"] = None if ready is None else ready["params"].get("durationMs")
        out["c4s_tenant"]["after_reload"] = observe(app, rec, "c4s-tenant-after-reload", threads["sleep"])

    try:
        c4d(state, tenant, rec, out)
        c1s(rec, out)
    finally:
        out["lapse_traces"] = lapse_traces()


def figures_of(cold: list[dict[str, Any]]) -> dict[str, Any]:
    figures = {}
    for key in ("send_to_hook_completed_ms", "hook_duration_ms", "mcp_startup_ms",
                "mcp_ready_after_thread_start_ms", "mcp_start_after_send_ms", "mcp_read_ms", "turn_ms"):
        values = [c[key] for c in cold if isinstance(c.get(key), (int, float))]
        figures[key] = {"min": min(values), "median": statistics.median(values), "max": max(values),
                        "n": len(values)} if values else None
    return figures


def cold_verdict(cold: list[dict[str, Any]], extra: dict[str, Any]) -> dict[str, Any]:
    """C1's judgment: validity gates that must hold either way, then confirmed if every cold hook missed its budget and
    no cold prompt carried a notice, refuted if one delivered."""
    over = [c for c in cold if (c["hook_duration_ms"] or 0) > BUDGET_MS or c["hook_status"] != "completed"]
    delivered_cold = [c for c in cold if c["cold_ref_in_input"]]
    validity = dict(extra) | {
        f"run {c['cold_run']}: mail seeded before the read request": c.get("seeded_before_read_ms") is not None
            and c["seeded_before_read_ms"] > 0 for c in cold
    } | {
        f"run {c['cold_run']}: turn completed with one model request": c["turn_status"] == "completed"
            and c["model_requests"] == 1 for c in cold
    } | {
        f"run {c['cold_run']}: row present and pending after the cold prompt": pending(c["row_after_cold"]) for c in cold
    } | {
        f"run {c['cold_run']}: next prompt delivered": c["next_prompt_delivered"] and c["next_prompt_hook_ok"]
        for c in cold
    }
    hypothesis = {
        "every cold hook exceeded the budget or failed": bool(cold) and len(over) == len(cold),
        "no cold prompt carried a notice": not delivered_cold,
    }
    failed = [k for k, ok in validity.items() if ok is not True]
    refuted = bool(delivered_cold) and not failed
    verdict = "gate red" if failed else ("refuted" if refuted else (
        "confirmed" if all(hypothesis.values()) else "gate red"))
    if verdict == "gate red" and not failed:
        failed = [k for k, ok in hypothesis.items() if ok is not True]
    return {"verdict": verdict, "failed": failed, "gates": validity, "hypothesis": hypothesis,
            "figures": figures_of(cold), "delivered_within_budget_runs": [c["cold_run"] for c in delivered_cold],
            "over_budget_runs": [c["cold_run"] for c in over]}


def verdicts(out: dict[str, Any]) -> dict[str, Any]:
    v: dict[str, Any] = {}
    mail, owners = out["mail"], out["owners"]

    v["C1"] = cold_verdict(out["cold"], {})
    c1s = out.get("c1s") or {"runs": []}
    c1s_runs = c1s["runs"]
    c1s_extra = {
        "launcher is the shipped file with only the version floor changed": c1s.get("launcher_change", {}).get(
            "lines_changed") == 1,
        "MCP definition is the shipped nexus entry with no timeout overrides": c1s.get("shipped_args") == [
            "run", "--no-config", "--no-project", "--python", ">=3.12", "${PLUGIN_ROOT}/launch/codex_session.py"],
        "hook trusted under the shipped definition": c1s.get("trust_after", {}).get("status") == "trusted",
        "uv cache empty before run 0": c1s.get("cache_empty_before_run0") is True,
        f"{C1S_RUNS} runs recorded": len(c1s_runs) == C1S_RUNS,
    } | {
        f"run {c['cold_run']}: MCP started by uv run of the shipped launcher": (
            "run --no-config --no-project" in (c.get("inspected") or {}).get("parent_command", "")
            and "launch/codex_session.py" in (c.get("inspected") or {}).get("parent_command", ""))
        for c in c1s_runs
    }
    v["C1s"] = cold_verdict(c1s_runs, c1s_extra)
    v["C1s"]["figures_warm"] = figures_of([c for c in c1s_runs if c.get("uv_cache") == "warm"])
    v["C1s"]["cold_uv_cache_run"] = {k: c1s_runs[0].get(k) for k in (
        "send_to_hook_completed_ms", "hook_duration_ms", "hook_status", "mcp_startup_ms", "mcp_ready_after_thread_start_ms",
        "cold_ref_in_input")} if c1s_runs else None
    verbatim = c1s.get("verbatim") or {}
    v["C1s"]["verbatim_shipped_launcher"] = {k: verbatim.get(k) for k in (
        "mcp_status", "hook_status", "hook_duration_ms", "mcp_events", "turn_status", "model_requests")}

    def dark(r: dict[str, Any]) -> bool:
        return r["turn_status"] == "completed" and r["model_requests"] == 1 and r["notices_this_turn"] == 0 \
            and not r["body_in_input"]

    def delivered(r: dict[str, Any], ref: str) -> bool:
        return r["turn_status"] == "completed" and r["mcp_result"] == "ok" and ref in r["model_new"]

    refused = out["refused"]
    v["C2"] = cont.judge({
        "prompt completed with one model request and no notice": dark(refused),
        "read failed": refused["mcp_events"] == 1 and refused["mcp_result"] not in (None, "ok"),
        "hook completed within budget": refused["hook_status"] == "completed"
            and (refused["hook_duration_ms"] or 0) <= BUDGET_MS,
        "mail kept": pending(out["row_refused"]),
    })
    hung = out["hung"]
    v["C2b"] = cont.judge({
        "SIGSTOP and SIGCONT sent to one verified engine pid": [x["signal"] for x in out["signals"]][-2:]
            == ["SIGSTOP", "SIGCONT"] and len({x["pid"] for x in out["signals"][-2:]}) == 1
            and all("engine-spike.jar" in x["command"] for x in out["signals"][-2:]),
        "prompt completed with one model request and no notice": dark(hung),
        "hook stopped near the 3 s budget": hung["hook_status"] != "completed"
            and 2500 <= (hung["hook_duration_ms"] or 0) <= 4000,
        "read finished while stopped and failed": hung["mcp_events"] == 1 and hung["mcp_result"] not in (None, "ok"),
        "mail kept": pending(out["row_hung"]),
    })

    expired = out["expired"]
    classes = {
        "refused": (refused, 2),
        "hung": (hung, 2),
        "502": (out["injected"][502], 4),
        "500": (out["injected"][500], 1),
        "expired 401": (expired, 4),
    }
    c3: dict[str, Any] = {}
    for name, (r, predicted) in classes.items():
        c3[f"{name}: attempts == {predicted} as the cited code predicts"] = r["attempts"] == predicted
        c3[f"{name}: prompt completed without a notice"] = dark(r)
        c3[f"{name}: hook status matches budget outcome"] = (
            (r["hook_status"] == "completed") == ((r["hook_duration_ms"] or 10**9) <= BUDGET_MS)
        )
    c3["mail kept after injected faults"] = pending(out["row_injected"])
    v["C3"] = cont.judge(c3)
    v["C3"]["figures"] = {
        name: {"attempts": r["attempts"], "statuses": r["statuses"], "attempt_times_s": r["attempt_times_s"],
               "hook_status": r["hook_status"], "hook_ms": r["hook_duration_ms"], "mcp_read_ms": r["mcp_read_ms"],
               "result": r["mcp_result"]}
        for name, (r, _) in classes.items()
    }

    initial, final = out["lease_initial"], out["lease_final"]
    ctrl_after, exp_after = out["after_refresh"]["control"], out["after_refresh"]["expire"]
    v["C4 live refresh"] = cont.judge({
        "lease state readable": initial["control"].get("identity") == owners["control"],
        "token refreshed by the lease": final.get("control", {}).get("token_sha") not in (None, initial["control"].get("token_sha")),
        "expiry extended": (final.get("control", {}).get("token_expires_at") or 0)
            > (initial["control"].get("token_expires_at") or 0),
        "same identity and generation": (final.get("control", {}).get("identity"),
                                         final.get("control", {}).get("generation"))
            == (initial["control"]["identity"], initial["control"]["generation"]),
        "not lapsed": final.get("control", {}).get("token_lapsed") is False,
        "next prompt delivered with the same identity and generation": delivered(ctrl_after, mail["control"])
            and ctrl_after["token_owner"] == owners["control"]
            and ctrl_after["token_generation"] == initial["control"]["generation"],
    })
    # Hypothesis (the brief's reading): a token the engine has expired has no refresh path, so the lease lapses and
    # delivery stays dark. The validity gates must hold for either outcome; a recovery with them green refutes it.
    # The first run's gate set required both "lapsed" and "recovered", which no outcome can satisfy.
    recovered = delivered(exp_after, mail["expire"])
    exp_final = final.get("expire", {})
    exp_validity = {
        "expired prompt dark with 401": dark(expired) and expired["statuses"][:1] == [401],
        "mail kept after the dark prompt": pending(out["row_expire_dark"]),
        "same MCP pid throughout": exp_after["mcp_pid"] == expired["mcp_pid"] == out["baseline"]["expire"]["mcp_pid"],
    }
    exp_hypothesis = {
        "lease lapsed": exp_final.get("token_lapsed") is True,
        "next prompt still dark": dark(exp_after),
        "mail still pending": pending(out["row_expire"]),
    }
    exp_refreshes = [b for b in exp_final.get("binds", []) if b["event"] == "refresh" and b["at"] >= out["expired_at"]]
    exp_refuted = all(v_ is True for v_ in exp_validity.values()) and recovered \
        and exp_final.get("token_lapsed") is False and any(b.get("status") == 200 for b in exp_refreshes)
    v["C4 expired recovery"] = cont.judge(exp_validity | exp_hypothesis, refuted=exp_refuted)
    v["C4 expired recovery"]["recorded"] = {
        "recovered": recovered,
        "token_sha_before": initial["expire"].get("token_sha"), "token_sha_after": exp_final.get("token_sha"),
        "identity_generation_after": (exp_final.get("identity"), exp_final.get("generation")),
        "refresh_binds_after_expiry": exp_refreshes,
        "refresh_seen_at_s": next((p["t_s"] for p in out["lease_polls"]
                                   if p["expire"].get("token_sha") != initial["expire"].get("token_sha")), None),
    }

    d = out["c4d"]
    binds = d["lease_final"].get("binds", [])
    after_expiry = [b for b in binds if b["event"] == "refresh" and b["at"] >= d["expired_at"]]
    d_validity = {
        "mint-locked credential issued through the operator route": d["issued"]["status"] == 200
            and d["issued"]["scope"] == "mint-locked",
        "MCP lease holds a data credential": d["lease_initial"].get("credential_kind") == "mint"
            and d["lease_initial"].get("scope") == "data"
            and bool(binds) and all(b.get("scope") == "data" for b in binds),
        "baseline delivered under the data credential": d["mail"] in d["baseline"]["model_new"]
            and d["baseline"]["hook_result"] == "ok",
        "expired prompt dark with 401": dark(d["expired"]) and d["expired"]["statuses"][:1] == [401],
        "mail kept after the dark prompt": pending(d["row_dark"]),
        "same MCP pid throughout": d["baseline"]["mcp_pid"] == d["expired"]["mcp_pid"]
            == d["after_refresh"]["mcp_pid"] == d["later"]["mcp_pid"],
    }
    d_final = d["lease_final"]
    d_hypothesis = {
        "refresh refused with 403 identity_token_required": any(
            b.get("status") == 403 and b.get("code") == "identity_token_required" for b in after_expiry),
        "lease lapsed": d_final.get("token_lapsed") is True,
        "token unchanged": d_final.get("token_sha") == d["lease_initial"].get("token_sha"),
        "next prompt still dark": dark(d["after_refresh"]),
        "later prompt still dark": dark(d["later"]),
    }
    d_refuted = all(x is True for x in d_validity.values()) and (
        any(b.get("status") == 200 for b in after_expiry) or d["mail"] in d["after_refresh"]["model_new"]
        or d["mail"] in d["later"]["model_new"])
    v["C4d data credential expiry"] = cont.judge(d_validity | d_hypothesis, refuted=d_refuted)
    v["C4d data credential expiry"]["recorded"] = {
        "refresh_binds_after_expiry": after_expiry,
        "lapse_seen_at_s": next((p["t_s"] for p in d["lease_polls"] if p.get("token_lapsed")), None),
        "lapse_traces": out.get("lapse_traces"),
        "reload": {"result": d.get("reload_result"), "ready_ms": d.get("reload_ready"),
                   "pid": d["after_reload"]["mcp_pid"], "owner": d["after_reload"]["token_owner"],
                   "old_ref_delivered": d["mail"] in d["after_reload"]["model_new"],
                   "result_of_read": d["after_reload"]["mcp_result"]},
        "restart": {"pid": d["after_restart"]["mcp_pid"], "owner": d.get("new_owner"),
                    "old_ref_delivered": d.get("old_ref_after_restart"),
                    "new_address_delivered": d.get("new_address_delivered"),
                    "lease": {k: d["lease_after_restart"].get(k) for k in ("identity", "generation", "scope", "token_lapsed")}},
        "old_identity": {"after_lapse": d.get("identity_after_lapse"), "after_exit": d.get("identity_after_exit"),
                         "final": d.get("identity_final")},
        "old_row_final": d.get("row_final"),
    }

    for name, key, scope in (("C4s tenant credential sleep", "c4s_tenant", "tenant"),
                             ("C4s data credential sleep", "c4s_data", "data")):
        sl = out.get(key)
        if sl is None:
            v[name] = cont.judge({"case ran": False})
            continue
        before, after = sl["lease_before"], sl["lease_after"]
        binds_after = [b for b in after.get("binds", []) if b["at"] >= sl["stepped_at"]]
        traces = out.get("lapse_traces") or {"files": [], "model_inputs": None, "wire": None}
        s_validity = {
            f"lease client holds {scope} scope": before.get("scope") == scope,
            "baseline delivered before the sleep": sl["mail"] in sl["baseline"]["model_new"]
                and sl["baseline"]["hook_result"] == "ok",
            "lease clock stepped past the token's expiry": (after.get("lease_clock") or 0)
                > (before.get("token_expires_at") or float("inf")) and sl["step"].get("monotonic_paired") is True,
            "mail kept after the dark prompt": pending(sl["row_dark"]),
            "same MCP pid throughout": sl["baseline"]["mcp_pid"] == sl["dark"]["mcp_pid"] == sl["later"]["mcp_pid"]
                == before.get("pid") == after.get("pid"),
        }
        s_hypothesis = {
            "lease lapsed on its own clock": after.get("token_lapsed") is True,
            "no refresh attempt after the clock step": not [b for b in binds_after if b["event"] == "refresh"],
            "token unchanged": after.get("token_sha") == before.get("token_sha"),
            "prompt after the lapse dark": dark(sl["dark"]),
            "later prompt still dark": dark(sl["later"]),
        }
        s_refuted = all(x is True for x in s_validity.values()) and (
            after.get("token_lapsed") is not True or sl["mail"] in sl["dark"]["model_new"]
            or sl["mail"] in sl["later"]["model_new"])
        v[name] = cont.judge(s_validity | s_hypothesis, refuted=s_refuted)
        v[name]["recorded"] = {
            "binds_after_step": binds_after,
            "lapse_seen_s_after_step": next((x["t_s"] for x in sl["polls"] if x.get("token_lapsed")), None),
            "notice_logged_for_identity": [f["file"] for f in traces["files"] if sl["owner"] in f.get("identities", [])],
            "notice_in_model_inputs": traces["model_inputs"], "notice_in_watched_notifications": traces["wire"],
            "identity_at_lapse": sl["identity_at_lapse"], "identity_later": sl["identity_later"],
            "later_s_after_step": round(sl["later_at"] - sl["stepped_at"]),
            "dark_read": {k: sl["dark"].get(k) for k in ("mcp_bound", "attempts", "statuses", "mcp_result")},
            "later_read": {k: sl["later"].get(k) for k in ("mcp_bound", "attempts", "statuses", "mcp_result")},
            "after_reload": {k: (sl.get("after_reload") or {}).get(k) for k in (
                "mcp_pid", "mcp_bound", "mcp_result", "model_new")} | {
                "reload_result": sl.get("reload_result"), "reload_ready_ms": sl.get("reload_ready"),
                "old_ref_delivered": sl["mail"] in (sl.get("after_reload") or {}).get("model_new", [])},
        }

    before_r, after_r = out["identity_before_refused"], out["identity_after_refused"]
    before_h, after_h = out["identity_before_hung"], out["identity_after_hung"]
    rr, rh, ri = out["recover_refused"], out["recover_hung"], out["recover_injected"]
    base = out["baseline"]["outage"]
    v["C5"] = cont.judge({
        "after restart: same MCP pid delivered": delivered(rr, mail["outage"]) and rr["mcp_pid"] == base["mcp_pid"],
        "after restart: identity live, same generation": after_r.get("state") == "live"
            and after_r.get("generation") == before_r.get("generation"),
        "after SIGCONT: same MCP pid delivered": delivered(rh, mail["outage"]) and rh["mcp_pid"] == base["mcp_pid"],
        "after SIGCONT: identity live, same generation": after_h.get("state") == "live"
            and after_h.get("generation") == before_h.get("generation"),
        "after injected faults: delivered": delivered(ri, mail["outage"]) and ri["mcp_pid"] == base["mcp_pid"],
        "token generation unchanged": rr["token_generation"] == rh["token_generation"] == base["token_generation"],
    })
    return v


def main() -> None:
    if not __debug__ or not host.PACKAGED:
        raise SystemExit("Run the packaged fixture with assertions enabled")
    os.umask(0o077)
    cont.BARRIER.mkdir()
    os.environ["RDR268_BARRIER_DIR"] = str(cont.BARRIER)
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
        "RDR-268 outage experiment", wait_seconds=1800,
        on_wait=lambda holder, waited: host.report("waiting for suite lease", holder, round(waited)),
    )
    if not callable(release):
        raise SystemExit("suite lease unavailable")
    red: list[str] = ["not run"]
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
                    red = [k for k, r in out["verdicts"].items() if r["verdict"] == "gate red"]
            finally:
                cont.Hold.release.set()
                host.cleanup_fixture()
                server.shutdown()
    finally:
        try:
            substrate._teardown()
        finally:
            substrate.engine_argv = original
            release()
    if red:
        host.report("GATE RED", red)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
