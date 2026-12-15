# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drive the mailbox fence experiment through real loopback HTTP and PostgreSQL."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from tests import _engine_substrate as substrate
from tests._suite_lease import acquire

ROOT = Path(__file__).resolve().parent
PEEK = "/v1/tuples/mailbox_peek"


def report(message: str) -> None:
    sys.stdout.write(message + "\n")
    sys.stdout.flush()


@dataclass(frozen=True)
class Seat:
    owner: str
    token: str = field(repr=False)
    generation: int
    process: dict[str, Any]


class Api:
    def __init__(self, url: str, bearer: str) -> None:
        assert urlparse(url).hostname == "127.0.0.1"
        self.url = url
        self.bearer = bearer

    def post(
        self, route: str, data: dict[str, Any], token: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        headers = {
            "Authorization": "Bearer " + self.bearer,
            "Content-Type": "application/json",
        }
        if token is not None:
            headers["X-Nexus-Identity-Token"] = token
        req = Request(
            self.url + route,
            data=json.dumps(data).encode(),
            headers=headers,
            method="POST",
        )
        try:
            with urlopen(req, timeout=20) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def ok(
        self, route: str, data: dict[str, Any], token: str | None = None
    ) -> dict[str, Any]:
        status, response = self.post(route, data, token)
        assert status == 200, (
            route,
            status,
            response.get("error"),
            response.get("message"),
        )
        return response

    def bind(self, pid: int, *, lease: str | None = "leased") -> Seat:
        name = f"peek-{uuid.uuid4().hex[:10]}"
        owner = self.ok(
            "/v1/identity", {"kind": "seat", "name": name, "created_by": "sam"}
        )["id"]
        return self.event(owner, "start", evidence(pid, lease=lease), 0)

    def event(
        self,
        owner: str,
        event: str,
        process: dict[str, Any],
        generation: int,
        **extra: Any,
    ) -> Seat:
        result = self.ok(
            f"/v1/identity/{owner}/bind",
            {
                **process,
                "event": event,
                "expected_generation": generation,
                **extra,
            },
        )
        return Seat(
            owner, result.get("identity_token", ""), result["generation"], process
        )

    def rebind(self, seat: Seat, pid: int) -> Seat:
        verdict = {
            key: seat.process[key]
            for key in ("host", "pid", "started_at", "proc_start")
        }
        newer = self.event(
            seat.owner, "resume", evidence(pid), seat.generation, holder_gone=verdict
        )
        assert newer.generation == seat.generation + 1 and newer.token
        return newer

    def seed(self, owner: str, message: str) -> str:
        return self.ok(
            "/v1/tuples/out",
            {
                "subspace": f"mailbox/{owner}",
                "keys": {"to": owner},
                "dims": {"from": "fixture"},
                "body": message,
                "nonce": uuid.uuid4().hex,
            },
        )["id"]

    def peek(self, seat: Seat) -> dict[str, Any]:
        return self.ok(PEEK, {}, seat.token)


def evidence(pid: int, *, lease: str | None = "leased") -> dict[str, Any]:
    info = {
        "session_id": str(uuid.uuid4()),
        "host": "fixture",
        "pid": pid,
        "started_at": 1000 + pid,
        "proc_start": f"2026-12-13T00:00:{pid % 60:02}Z",
        "client_version": "7.99.0",
    }
    if lease is not None:
        info["lease"] = lease
    return info


def denied(
    response: tuple[int, dict[str, Any]], code: int, reason: str, *ids: str
) -> None:
    status, body = response
    assert (status, body.get("error")) == (code, reason), (status, body)
    assert set(body) <= {"error", "message"} and "rdr268-" not in json.dumps(body), body
    assert all(item not in json.dumps(body) for item in ids), body


def expiry(state: dict[str, Any], tenant: str, token: str) -> None:
    """Expire exactly one fixture token relative to the database clock."""
    assert re.fullmatch(r"[\w-]+", tenant)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    substrate._psql_command(
        state["pg_bin"],
        state["pg_port"],
        state["pg_user"],
        "DO $$ BEGIN UPDATE nexus.identity_tokens "
        "SET created_at=now()-interval '2 hours', expires_at=now()-interval '1 second' "
        f"WHERE tenant_id='{tenant}' AND token_hash='{token_hash}'; "
        "IF NOT FOUND THEN RAISE EXCEPTION 'expected one fixture token'; END IF; END $$;",
    )


def race(
    api: Api, barrier: Path, seat: Seat, body: str, transition: Callable[[], Any]
) -> tuple:
    return during_fetch(
        barrier, body, lambda: api.post(PEEK, {}, seat.token), transition
    )


def during_fetch(
    barrier: Path, body: str, read: Callable[[], Any], transition: Callable[[], Any]
) -> tuple[Any, Any]:
    """Wait until the real query has fetched a canary, change state, then release it."""
    armed, fetched, release = (
        barrier / name for name in ("armed", "fetched", "release")
    )
    for path in (armed, fetched, release):
        path.unlink(missing_ok=True)
    armed.write_text(body)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(read)
        try:
            deadline = time.monotonic() + 8
            while not fetched.is_file() or fetched.read_text() != body:
                if pending.done():
                    pending.result()  # Surface any failure from the waiting reader.
                    raise AssertionError("read finished before fetch barrier")
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "canary was not observed in the live PostgreSQL query"
                    )
                time.sleep(0.005)
            changed = transition()
            assert not pending.done(), "read escaped before the committed transition"
        finally:
            release.touch()
        response = pending.result(timeout=12)
    armed.unlink()
    return response, changed


def check(state: dict[str, Any], tenant: str, api: Api, barrier: Path) -> None:
    owner = api.bind(101)
    peer = api.bind(102)
    assert api.peek(owner) == {"message_ids": []}
    process = evidence(103, lease=None)
    ephemeral = api.ok(
        "/v1/identity", {"kind": "ephemeral", "created_by": "session", "bind": process}
    )
    session = Seat(
        ephemeral["id"], ephemeral["identity_token"], ephemeral["generation"], process
    )
    marker = api.seed(session.owner, "rdr268-session-" + uuid.uuid4().hex)
    assert api.peek(session) == {"message_ids": [marker]}
    denied(
        api.post(PEEK, {"expected_owner": session.owner}, owner.token),
        403,
        "not_owner",
        marker,
    )
    seeded = [marker] + [api.seed(session.owner, f"rdr268-extra-{i}") for i in range(8)]
    result = api.peek(session)
    assert result == {"message_ids": seeded[:8]}, result
    report(
        "PASS empty mailbox and ephemeral owner reads with eight of nine IDs and no bodies"
    )
    owner_body, peer_body = (
        "rdr268-owner-" + uuid.uuid4().hex,
        "rdr268-peer-" + uuid.uuid4().hex,
    )
    owner_id = api.seed(owner.owner, owner_body)
    peer_id = api.seed(peer.owner, peer_body)

    assert api.peek(owner) == {"message_ids": [owner_id]}
    assert api.peek(owner) == {"message_ids": [owner_id]}
    assert api.peek(peer) == {"message_ids": [peer_id]}
    denied(
        api.post(PEEK, {"expected_owner": peer.owner}, owner.token),
        403,
        "not_owner",
        peer_id,
    )
    denied(
        api.post(PEEK, {"expected_owner": owner.owner}, peer.token),
        403,
        "not_owner",
        owner_id,
    )
    denied(
        api.post(PEEK, {"subspace": "mailbox/" + peer.owner}, owner.token),
        400,
        "mailbox peek accepts only expected_owner",
        owner_id,
        peer_id,
    )
    denied(
        api.post(PEEK, {"expected_owner": owner.owner}),
        403,
        "identity_token_required",
        owner_id,
    )
    denied(api.post(PEEK, {}, "invalid-fixture-token"), 401, "unauthorized", owner_id)
    report(
        "PASS owner-only nonconsuming reads; wrong owner, injected subspace and missing/invalid tokens refused"
    )

    unleased = api.bind(104, lease="unleased")
    unleased_id = api.seed(unleased.owner, "rdr268-unleased-" + uuid.uuid4().hex)
    assert api.peek(unleased) == {"message_ids": [unleased_id]}
    denied(
        api.post(PEEK, {"expected_owner": unleased.owner}),
        403,
        "identity_token_required",
        unleased_id,
    )
    report("PASS a live unleased owner still needs its identity token")

    with substrate.minted_test_tenant(state) as (_, other_bearer):
        other_api = Api(state["base_url"], other_bearer)
        denied(other_api.post(PEEK, {}, owner.token), 401, "unauthorized", owner_id)
    report("PASS cross-tenant identity token refused at ingress")

    control, _ = race(api, barrier, owner, owner_body, lambda: None)
    assert control == (200, {"message_ids": [owner_id]})
    report("PASS paused read succeeds with an unchanged binding")

    def replace_holder() -> Seat:
        successor = api.rebind(owner, 131)
        assert api.peek(successor) == {"message_ids": [owner_id]}
        return successor

    response, successor = race(api, barrier, owner, owner_body, replace_holder)
    denied(response, 409, "generation_superseded", owner_id, peer_id)
    denied(api.post(PEEK, {}, owner.token), 409, "generation_superseded", owner_id)
    assert api.peek(successor) == {"message_ids": [owner_id]}
    report(
        "PASS generation rebind committed after tuple fetch; in-flight and later old requests returned 409; new holder read the same message"
    )

    response, ended = race(
        api,
        barrier,
        peer,
        peer_body,
        lambda: api.event(peer.owner, "end", peer.process, peer.generation),
    )
    assert ended.generation == peer.generation
    denied(response, 409, "identity_not_held", peer_id)
    denied(api.post(PEEK, {}, peer.token), 409, "identity_not_held", peer_id)
    report(
        "PASS end during the read refused the original generation even though the number did not change"
    )

    response, _ = race(
        api,
        barrier,
        successor,
        owner_body,
        lambda: expiry(state, tenant, successor.token),
    )
    denied(response, 401, "unauthorized", owner_id)
    denied(api.post(PEEK, {}, successor.token), 401, "unauthorized", owner_id)
    assert api.peek(unleased) == {"message_ids": [unleased_id]}
    report(
        "PASS token expired after tuple fetch and before response authorization; in-flight and later requests returned 401"
    )


def main() -> None:
    if not __debug__:
        raise SystemExit("Run with assertions enabled")
    if not ROOT.is_relative_to(Path("/tmp").resolve()) or not ROOT.name.startswith(
        "rdr268-engine."
    ):
        raise SystemExit("Copy the fixture into a fresh /tmp/rdr268-engine.* directory")
    os.umask(0o077)
    os.environ["NX_SERVICE_BIND"] = "127.0.0.1"
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = os.environ["NO_PROXY"]
    os.environ.pop("NX_VOYAGE_API_KEY", None)
    barrier = ROOT / "barrier"
    barrier.mkdir()
    os.environ["RDR268_BARRIER_DIR"] = str(barrier)
    os.environ["NX_TEST_PG_ROOT"] = str(ROOT / "pg")
    (ROOT / "pg").mkdir()
    original_argv = substrate.engine_argv

    def engine_argv(java: str) -> list[str]:
        argv = original_argv(java)
        assert argv[-2] == "-jar"
        argv[-1] = str(ROOT / "engine-spike.jar")
        return argv

    substrate.engine_argv = engine_argv
    release = acquire("RDR-268 isolated engine fence spike", wait_seconds=40)
    if not callable(release):
        raise RuntimeError("could not obtain local suite lease")
    try:
        report("Starting loopback engine backed by a disposable Postgres cluster")
        state = substrate.ensure_engine()
        try:
            with substrate.minted_test_tenant(state) as (tenant, bearer):
                check(state, tenant, Api(state["base_url"], bearer), barrier)
        finally:
            substrate._teardown()
    finally:
        release()


if __name__ == "__main__":
    main()
