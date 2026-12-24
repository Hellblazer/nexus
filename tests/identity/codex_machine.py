# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-hxa24
"""The in-memory Codex server of ``test_codex_thread_identity.py`` and ``test_codex_tree_scratch.py``: one fake engine, one
process table, a probe server that ``thread_identity.install`` wires, and a fake T1 store. Tenant-free."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from nexus.identity import token_header
from nexus.mcp import identity_lease, thread_identity
from nexus.mcp.identity_lease import IdentityLease, ProcessSession
from tests.identity.fake_engine import FakeEngine
from tests.identity.fakes import HOST, FakeProcesses

T0 = "2026-11-17T08:00:00Z"
THREAD_A = "019e0000-aaaa-7000-8000-000000000001"
THREAD_B = "019e0000-bbbb-7000-8000-000000000002"
THREAD_C = "019e0000-cccc-7000-8000-000000000003"


#: The body the engine answers a refused token with, on every route but the bind ones: ``AuthFilter.reject`` sends
#: ``{"error":"unauthorized"}`` (service/.../http/AuthFilter.java; IdentityFence.requireCaller names it too). A fake 401
#: carries the same body, so a test cannot pass on a refusal shape the engine never sends.
ENGINE_401_BODY: dict[str, str] = {"error": "unauthorized"}

class FakeScratch:
    """A T1 store of one session: the session id it scopes by, its flagged rows, and whether it was closed."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.closed = False
        self.flagged: list[str] = []

    def flagged_entries(self) -> list[dict]:
        return []

    def close(self) -> None:
        self.closed = True


class Machine:
    """One engine and one process table; each ``process()`` is a server process with its own pid and its own lease table."""

    scratch_fails = False

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.engine = FakeEngine()
        self.procs = FakeProcesses(tmp_path / "sessions")
        self.now = [time.time()]
        self._pid = 4000
        self.scratch_built: list[FakeScratch] = []
        self.drained: list[tuple[str, list[str]]] = []
        self.no_lease: set[str] = set()
        #: released by a test to let a *late* failing read of ``peek_fails`` answer
        self.gate = threading.Event()
        #: ``peek_engine``'s engine: the tokens it answers 401 to, the references it holds, and the token each read carried
        self.refused_tokens: set[str] = set()
        self.mail: list[dict] = []
        self.read_tokens: list[str | None] = []
        self.refusals: list[object] = []  # the body of each 401 the peek engine answered
        #: set when a ``peek_engine`` read is answered; ``peek_clock`` stands in for the prompt's monotonic clock when a test sets one
        self.answered = threading.Event()
        self.peek_clock = None

    def process(self) -> MCPServer:
        self._pid += 1
        pid = self._pid
        self.procs.start(pid, T0, started_at=pid * 1000, registry=False)

        def build(thread_id: str) -> IdentityLease | None:
            if thread_id in self.no_lease:
                return None  # the engine cannot hold this thread's identity
            facts = ProcessSession(session_id=thread_identity.thread_session_id(thread_id), name=f"codex-{thread_id[:8]}",
                                   host=HOST, pid=pid, started_at=identity_lease.started_at_for(thread_identity.thread_session_id(thread_id)),
                                   proc_start=T0, resumable=True)
            return IdentityLease(client_factory=lambda: self.engine, config_dir=self.tmp / "config", process_session=facts,
                                 procs=self.procs, clock=lambda: self.now[0], client_version="1", sleep=lambda s: None)

        server = MCPServer("probe")

        @server.tool()
        def whoami() -> str:
            record = token_header.current()
            return json.dumps({"identity": record.identity, "generation": record.generation, "token": record.token}
                              if record else {"identity": None})

        @server.tool()
        def scratch_scope() -> str:
            from nexus import mcp_infra  # noqa: PLC0415

            store, _ = mcp_infra.get_t1()
            return json.dumps({"session": thread_identity.call_session_id(), "tree": thread_identity.call_tree_session_id(),
                               "scratch": store.session_id, "store": id(store)})

        @server.tool()
        def peek_fails(kind: str = "http", status: int = 401, error: str = "", late: bool = False) -> str:
            """The mailbox read, with an engine that fails: an ``HTTPStatusError`` of *status* (its body names *error* when
            given), a ``TimeoutError`` or a ``ValueError``. A *late* failure waits for ``machine.gate`` first, so it arrives
            after the read deadline. What the lease is told is the production seam's."""
            import httpx  # noqa: PLC0415

            from nexus.mcp import mail_peek  # noqa: PLC0415

            def fail(payload, timeout):
                if late:
                    self.gate.wait(5)
                if kind == "timeout":
                    raise TimeoutError("the engine did not answer")
                if kind == "value":
                    raise ValueError("unreadable")
                request = httpx.Request("POST", "http://engine.test/v1/tuples/mailbox_peek")
                body = {"error": error} if error else (ENGINE_401_BODY if status == 401 else None)
                raise httpx.HTTPStatusError(str(status), request=request,
                                            response=httpx.Response(status, json=body, request=request))

            return mail_peek.peek(mail_peek.Deps(scope=lambda: "thread:t", token=token_header.verified_current,
                                                 capability=lambda timeout: True, read=fail,
                                                 identity_of=lambda: (lambda session: "")))

        def engine_read(payload, timeout):
            import httpx  # noqa: PLC0415

            record = token_header.current()
            sent = record.token if record else None
            self.read_tokens.append(sent)
            if sent in self.refused_tokens:
                request = httpx.Request("POST", "http://engine.test/v1/tuples/mailbox_peek")
                refusal = httpx.Response(401, json=ENGINE_401_BODY, request=request)
                self.refusals.append(refusal.json())
                raise httpx.HTTPStatusError("401", request=request, response=refusal)
            since = (payload.get("since") or {}).get("id")
            self.answered.set()
            return {"messages": [m for m in self.mail if since is None or m["id"] > since]}

        @server.tool()
        def mailbox_peek() -> str:
            """The product's own tool name, which the middleware tells apart from every other call (a look, not a call that
            asks for an identity), with the product's wiring for the scope, the token, the holder and "no identity"; only the
            engine side is ``machine``'s."""
            from dataclasses import replace  # noqa: PLC0415

            from nexus.mcp import mail_peek  # noqa: PLC0415

            return mail_peek.peek(replace(mail_peek.default_deps(), capability=lambda timeout: True, read=engine_read,
                                          identity_of=lambda: (lambda session: "")))

        @server.tool()
        def peek_engine() -> str:
            """The mailbox read against an engine that holds ``machine.mail`` and answers 401 to a token in
            ``machine.refused_tokens`` (what an engine-only token invalidation looks like to the read). The read sends the call's
            own token, as the production request does. Its name is not ``mailbox_peek``, so the call is an ordinary one."""
            from nexus.mcp import mail_peek  # noqa: PLC0415

            return mail_peek.peek(mail_peek.Deps(scope=lambda: "thread:t", token=token_header.verified_current,
                                                 capability=lambda timeout: True, read=engine_read,
                                                 identity_of=lambda: (lambda session: ""),
                                                 **({"clock": self.peek_clock} if self.peek_clock else {})))

        thread_identity.install(server, host="codex", build=build, build_scratch=self.scratch, drain=self.drain)
        return server

    def scratch(self, session_id: str) -> FakeScratch:
        if self.scratch_fails:
            raise RuntimeError("T1 Codex thread session token mint failed: engine down")
        store = FakeScratch(session_id)
        self.scratch_built.append(store)
        return store

    def drain(self, session_id: str, store: FakeScratch) -> None:
        """What the real drain does with a store it lets go: write its flagged rows to T2, then close it."""
        self.drained.append((session_id, list(store.flagged)))
        store.close()

    def exit(self, pid: int | None = None) -> None:
        """The process ends. A resumable lease leaves its identity open; the process table no longer has the pid."""
        thread_identity.shutdown()
        self.procs.stop(pid or self._pid)


def release(machine: Machine) -> None:
    """The fixture teardown of a ``Machine``."""
    thread_identity.shutdown()
    token_header.reset_for_tests()
