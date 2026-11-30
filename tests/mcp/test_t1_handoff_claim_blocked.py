# SPDX-License-Identifier: AGPL-3.0-or-later
"""The handoff watcher tick when the marker file is held (Windows sharing violations).

A scanner or indexer briefly holding a marker makes ``os.replace`` (the claim) or a
read raise ``PermissionError`` on Windows. A /clear handoff must survive that:
the claim runs off the event loop, and an unreadable claimed file is kept, never
deleted as "malformed". The primitives' own behaviour is in
``tests/daemon/test_t1_handoff.py``; the full tick against real marker files is in
``tests/mcp/test_t1_handoff_release.py``.
"""
from __future__ import annotations

import asyncio
import os
import time
from unittest.mock import MagicMock

import pytest

import nexus.mcp.core as core
import nexus.mcp_infra as mcp_infra
from nexus.config import nexus_config_dir
from nexus.daemon import t1_handoff
from nexus.db import t1 as t1_mod
from nexus.daemon.t1_handoff import claimed_marker_path, handoff_marker_path, write_handoff_marker

_CLAUDE_PID = 4242
_MCP_PID = 4300


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("NX_T1_SESSION", raising=False)
    monkeypatch.delenv("NX_T1_SESSION_ID", raising=False)
    monkeypatch.setattr(core, "_T1_SESSION_REFRESH_TASK", None)
    monkeypatch.setattr(core, "_OWNED_T1_SESSION", {})
    monkeypatch.setattr(core, "_T1_SERVER_START_TIME", 0.0)
    monkeypatch.setattr(core, "_DEFERRED_T1_MINT", {})
    monkeypatch.setattr(core, "_T1_HANDOFF_CONSECUTIVE_FAILURES", 0)
    monkeypatch.setattr(core, "_T1_HANDOFF_BACKOFF_SESSION_ID", None)
    monkeypatch.setattr(core, "_T1_HANDOFF_NEXT_ATTEMPT_AT", 0.0)
    monkeypatch.setattr(core, "_T1_HANDOFF_GIVE_UP_LOGGED", False)
    monkeypatch.setattr(core, "_start_channel_waiter", lambda: None)
    monkeypatch.setattr(core, "_flush_flagged_t1_entries", lambda sid, **kw: 0)
    monkeypatch.setattr(t1_handoff, "_READ_RETRY_DELAYS_S", ())
    t1_handoff._LOGGED_ONCE.clear()
    mcp_infra.set_t1_pre_init_hook(None)
    mcp_infra.reset_t1_for_release()
    yield
    task = core._T1_SESSION_REFRESH_TASK
    if task is not None:
        task.cancel()
    core._T1_SESSION_REFRESH_TASK = None
    mcp_infra.set_t1_pre_init_hook(None)
    mcp_infra.reset_t1_for_release()


def _fake_mint(session_id_arg: str, *, context: str = "") -> dict:
    return {"session_token": f"tok-{session_id_arg}", "expires_in_seconds": 3600}


def _arm(monkeypatch) -> None:
    monkeypatch.setattr(t1_mod, "mint_t1_session_token", _fake_mint)
    monkeypatch.setattr("nexus.session.find_immediate_claude_pid", lambda start_pid=None: _CLAUDE_PID)
    write_handoff_marker(
        _MCP_PID, new_session_id="new-sess", claude_pid=_CLAUDE_PID, config_dir=nexus_config_dir(),
    )
    os.environ["NX_T1_SESSION_ID"] = "old-sess"
    os.environ["NX_T1_SESSION"] = "old-token"


@pytest.mark.asyncio
async def test_a_blocked_claim_does_not_freeze_the_event_loop(monkeypatch) -> None:
    """replace_with_retry sleeps up to ~3.9 s on Windows; the claim runs in a worker thread."""
    _arm(monkeypatch)
    finished_at: list[float] = []
    real = t1_handoff.replace_with_retry

    def _slow(src, dst, **kw):
        time.sleep(0.3)  # a blocking sleep: would freeze the loop if run on it
        real(src, dst, **kw)
        finished_at.append(time.monotonic())

    monkeypatch.setattr(t1_handoff, "replace_with_retry", _slow)
    progressed: list[float] = []

    async def _other() -> None:
        for _ in range(4):
            await asyncio.sleep(0.05)
            progressed.append(time.monotonic())

    await asyncio.gather(core._t1_handoff_tick(_MCP_PID, MagicMock()), _other())

    assert progressed[0] < finished_at[0]  # the other coroutine ran DURING the slow replace
    assert os.environ["NX_T1_SESSION_ID"] == "new-sess"


@pytest.mark.asyncio
async def test_an_unreadable_claimed_marker_is_kept_not_deleted_as_malformed(monkeypatch) -> None:
    """A read that raises PermissionError is not a malformed marker: the file stays,
    no rejection is logged, and the next tick completes the handoff."""
    _arm(monkeypatch)
    config_dir = nexus_config_dir()
    claimed = claimed_marker_path(_MCP_PID, config_dir)
    real_read = t1_handoff._read_text

    def _blocked(path):
        raise PermissionError(13, "sharing violation", str(path))

    monkeypatch.setattr(t1_handoff, "_read_text", _blocked)
    log = MagicMock()
    await core._t1_handoff_tick(_MCP_PID, log)
    await core._t1_handoff_tick(_MCP_PID, log)  # still held: still kept

    assert claimed.exists()
    assert not handoff_marker_path(_MCP_PID, config_dir).exists()
    assert os.environ["NX_T1_SESSION_ID"] == "old-sess"
    assert not any(c.args and c.args[0] == "t1_handoff_marker_rejected" for c in log.warning.call_args_list)

    monkeypatch.setattr(t1_handoff, "_read_text", real_read)
    await core._t1_handoff_tick(_MCP_PID, log)

    assert os.environ["NX_T1_SESSION_ID"] == "new-sess"
    assert not claimed.exists()
