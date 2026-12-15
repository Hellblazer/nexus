# SPDX-License-Identifier: AGPL-3.0-or-later
"""Combined packaged prompt / loopback engine experiment. Run from engine/run.sh."""

from __future__ import annotations

import http.server
import json
import os
import re
import threading
import uuid
from typing import Any
from urllib.request import Request, urlopen

from tests import _engine_substrate as substrate
from tests._suite_lease import acquire

import run as host
from fence_probe import PEEK, Api, Seat, during_fetch

BARRIER = host.BASE / "barrier"
NOTICE = "Nexus mailbox reference "
BODY = "RDR268_BODY_"


def observed(
    app: host.App, thread: str, owner: str, status: int, expected: str | None = None
) -> int:
    """Each turn must complete and reach the local model exactly once."""
    before = host.EVENTS.read_text().splitlines() if host.EVENTS.exists() else []
    wire_start = len(host.WIRE.read_text().splitlines())
    prompt = "continue " + uuid.uuid4().hex
    model_input = app.turn(thread, prompt)
    assert prompt in model_input
    lines = host.EVENTS.read_text().splitlines()[len(before) :]
    assert len(lines) == 1, len(lines)
    event = json.loads(lines[0])
    assert event["owner"] == owner, event
    assert event["requests"] and all(path == PEEK for path in event["requests"]), event
    assert event["statuses"] == [status] * len(event["requests"]), event
    assert all(event["bound"]) and all(event["empty_payload"]), event
    assert len(event["bound"]) == len(event["empty_payload"]) == len(event["requests"])
    if status == 409:
        assert event["result"] == "GenerationSupersededError", event
    if status == 200:
        assert event["result"] == "ok", event
    assert event["notices"] == int(expected is not None), event
    runs = [json.loads(row) for row in host.WIRE.read_text().splitlines()[wire_start:]]
    hooks = [e["params"]["run"] for e in runs if e["method"] == "hook/completed"]
    assert len(hooks) == 1 and hooks[0]["status"] == "completed", [
        h["status"] for h in hooks
    ]
    # A repeated positive can include earlier history. Negative cases use threads
    # that have never received a positive notice.
    assert BODY not in model_input
    refs = re.findall(NOTICE + r"([a-f0-9]{64})", model_input)
    if expected is None:
        assert NOTICE not in model_input and not refs
        assert all(
            code not in model_input
            for code in (
                "generation_superseded",
                "HTTPStatusError",
                "GenerationSupersededError",
            )
        )
    else:
        assert set(refs) == {expected}
    host.report(
        "turn",
        status,
        "attempts",
        len(event["requests"]),
        "notices",
        event["notices"],
        event.get("result"),
    )
    return event["pid"]


def exercise(state: dict[str, Any], tenant: str, api: Api, app: host.App) -> None:
    def fresh() -> tuple[str, str, str, str]:
        thread = app.fresh()
        owner = app.box(thread).split("/")[1]
        assert re.fullmatch("i[0-9]+", owner)
        body = BODY + uuid.uuid4().hex
        return thread, owner, body, api.seed(owner, body)

    t, a, body, first = fresh()
    pid = observed(app, t, a, 404)
    assert first not in host.CAPTURED[-1] and len(host.CAPTURED) == 2
    host.report("PASS stock engine lacks route, no notice or generic read")
    substrate.stop_engine(state)
    original = substrate.engine_argv

    def experimental(java: str) -> list[str]:
        argv = original(java)
        assert argv[-2] == "-jar"
        argv[-1] = str(host.BASE / "engine-spike.jar")
        return argv

    substrate.engine_argv = experimental
    try:
        substrate.restart_engine(state)
    finally:
        substrate.engine_argv = original
    host.report("experimental engine ready on same PostgreSQL and port")
    assert app.box(t) == "mailbox/" + a
    control, _ = during_fetch(
        BARRIER, body, lambda: observed(app, t, a, 200, first), lambda: None
    )
    assert control == pid
    assert observed(app, t, a, 200, first) == pid
    host.report("PASS same process recovered the queued ID twice, body absent")

    u, b, marker, second = fresh()
    assert a != b and first != second

    def peek_b() -> int:
        return observed(app, u, b, 409)

    request = Request(
        api.url + "/v1/identity/" + b, headers={"Authorization": "Bearer " + api.bearer}
    )
    with urlopen(request, timeout=5) as response:
        binding = json.load(response)
    assert binding["id"] == b and binding["state"] == "live"
    initial = Seat(b, "", binding["generation"], binding["holder"])

    def advance() -> Seat:
        successor = api.rebind(initial, 131)
        assert api.peek(successor) == {"message_ids": [second]}
        return successor

    old_pid, successor = during_fetch(BARRIER, marker, peek_b, advance)
    assert old_pid != pid and second not in host.CAPTURED[-1]
    assert observed(app, u, b, 409) == old_pid
    assert second not in host.CAPTURED[-1]
    assert api.peek(successor) == {"message_ids": [second]}
    host.report(
        "PASS rebind after fetch and stale retry gave no notice, successor saw same ID before and after release"
    )

    v, c, marker, third = fresh()
    assert c not in (a, b)

    def expire() -> None:
        # Expire only this synthetic identity in the newly minted tenant.
        assert re.fullmatch(r"[\w-]+", tenant) and re.fullmatch(r"i\d+", c)
        substrate._psql_command(
            state["pg_bin"],
            state["pg_port"],
            state["pg_user"],
            "DO $$ BEGIN UPDATE nexus.identity_tokens "
            "SET created_at=now()-interval '2 hours', expires_at=now()-interval '1 second' "
            f"WHERE tenant_id='{tenant}' AND identity_id='{c}'; "
            "IF NOT FOUND THEN RAISE EXCEPTION 'no fixture token'; END IF; END $$;",
        )

    expired_pid, _ = during_fetch(
        BARRIER, marker, lambda: observed(app, v, c, 401), expire
    )
    assert expired_pid not in (pid, old_pid)
    assert third not in host.CAPTURED[-1]
    assert observed(app, v, c, 401) == expired_pid
    assert third not in host.CAPTURED[-1]
    assert observed(app, t, a, 200, first) == pid
    assert len(host.CAPTURED) == 9
    assert all(
        second not in seen and third not in seen and BODY not in seen
        for seen in host.CAPTURED
    )
    host.report(
        "PASS expiry after fetch and stale retry gave no notice, control thread still reads"
    )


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
    release = acquire("RDR-268 combined mailbox experiment", wait_seconds=40)
    if not callable(release):
        raise SystemExit("suite lease unavailable")
    try:
        with http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), host.LocalModel
        ) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                host.report("starting baseline engine")
                state = substrate.ensure_engine()
                with substrate.minted_test_tenant(state) as (tenant, bearer):
                    host.configure(
                        state["base_url"], bearer, server.server_port, combined=True
                    )
                    with host.App() as app:
                        entries = host.hook_entries(
                            app.rpc("hooks/list", {"cwds": [str(host.WORK)]})
                        )
                        assert (
                            len(entries) == 1 and entries[0]["trustStatus"] == "trusted"
                        )
                        exercise(state, tenant, Api(state["base_url"], bearer), app)
            finally:
                host.cleanup_fixture()
                server.shutdown()
    finally:
        try:
            substrate._teardown()
        finally:
            release()


if __name__ == "__main__":
    main()
