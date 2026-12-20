# SPDX-License-Identifier: AGPL-3.0-or-later
"""``open_session`` against a real streamable-HTTP MCP server (nexus-sgmyl).

mcp 2.x changed three things this client touches, and none showed in a unit test
that fakes the session: the HTTP client the transport takes is built on the SDK's
own ``httpx2`` (an ``httpx.Timeout`` is not accepted), ``streamable_http_client``
yields a pair of streams instead of a triple, and a ``CallToolResult``'s
attributes are snake_case (``structured_content``, ``is_error``). This drives the
real transport and the real result type end to end.
"""
from __future__ import annotations

import socket
import subprocess
import sys
import textwrap
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from nexus.mcp_client import core

_SERVER = textwrap.dedent(
    """
    import socket
    import sys
    from pathlib import Path

    import uvicorn
    from mcp.server.mcpserver import MCPServer

    m = MCPServer("open-session-probe")

    @m.tool()
    def add(a: int, b: int) -> dict:
        return {"sum": a + b}

    @m.tool()
    def boom() -> str:
        raise ValueError("expected failure")

    # Keep the socket bound from allocation through serving. A port probed
    # and released by the parent can be taken by another worker (nexus-6tmll).
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port_file = Path(sys.argv[1])
        pending = port_file.with_suffix(".tmp")
        pending.write_text(str(listener.getsockname()[1]), encoding="utf-8")
        pending.replace(port_file)
        uvicorn.Server(uvicorn.Config(m.streamable_http_app())).run(sockets=[listener])
    """
)


@pytest.fixture
def server_url(tmp_path: Path) -> Iterator[str]:
    port_file = tmp_path / "probe.port"
    log = tmp_path / "probe.log"
    with log.open("wb") as stderr:
        proc = subprocess.Popen(
            [sys.executable, "-c", _SERVER, str(port_file)], stdout=subprocess.DEVNULL, stderr=stderr,
        )
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"the probe server exited early with {proc.returncode}: {log.read_bytes()[-2000:]!r}")
            if port_file.exists():
                port = int(port_file.read_text(encoding="utf-8"))
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                    break
                except OSError:
                    pass  # bound, but the ASGI app may still be starting
            time.sleep(0.1)
        else:
            pytest.fail(f"the probe server never listened: {log.read_bytes()[-2000:]!r}")
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@pytest.mark.asyncio
async def test_a_call_through_open_session_returns_the_structured_payload(server_url: str) -> None:
    endpoint = core.MCPEndpoint(url=server_url, headers={"X-Probe": "1"}, timeout_s=15.0)
    async with core.open_session(endpoint) as session:
        assert await core.call_tool(session, "add", {"a": 2, "b": 3}) == {"sum": 5}


@pytest.mark.asyncio
async def test_a_failing_tool_is_none_because_the_real_result_says_is_error(server_url: str) -> None:
    """The fail-soft contract on the SDK's own result type: a camelCase read of
    ``isError`` would see ``False`` here and hand back the error text as a payload."""
    endpoint = core.MCPEndpoint(url=server_url, timeout_s=15.0)
    async with core.open_session(endpoint) as session:
        with capture_logs() as logs:
            result = await core.call_tool(session, "boom", {})
    assert result is None
    assert [row["event"] for row in logs if row.get("tool") == "boom" and row["log_level"] == "warning"] == [
        "mcp_call_tool_is_error"
    ]


@pytest.mark.asyncio
async def test_a_closed_transport_is_not_a_tool_error(server_url: str) -> None:
    """The same call after teardown also returns None, but no tool result was received."""
    endpoint = core.MCPEndpoint(url=server_url, timeout_s=15.0)
    async with core.open_session(endpoint) as session:
        pass  # Initialize the real session, then close its streams before calling.
    with capture_logs() as logs:
        result = await core.call_tool(session, "boom", {})
    assert result is None
    assert [row["event"] for row in logs if row.get("tool") == "boom" and row["log_level"] == "warning"] == [
        "mcp_call_tool_failed"
    ]
