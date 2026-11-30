# SPDX-License-Identifier: AGPL-3.0-or-later
"""SessionStart's T1 handoff marker write: a failed write is a warning, and one sibling's failure
does not stop the next sibling's marker.

On Windows a scanner briefly holding the live marker makes the write raise after its retries
(``ReplaceBlockedError``); a debug line there left the MCP server on the old session id with no trace.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import structlog.testing

from nexus.daemon.replace_guard import ReplaceBlockedError
from nexus.daemon.t1_handoff import read_handoff_marker, write_handoff_marker
from nexus.hooks import _write_t1_handoff_markers


def _blocked() -> ReplaceBlockedError:
    exc = ReplaceBlockedError("cannot replace x: it is held open. Stop the storage service ...")
    exc.__cause__ = PermissionError(13, "sharing violation")
    return exc


def test_a_failed_marker_write_is_a_warning_and_the_next_sibling_still_gets_its_marker(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))

    def _write(mcp_pid, **kw):
        if mcp_pid == 5001:
            raise _blocked()
        write_handoff_marker(mcp_pid, **kw)

    with (
        patch("nexus.session.find_immediate_claude_pid", return_value=4242),
        patch("nexus.session.find_mcp_sibling_pids", return_value=[5001, 5002]),
        patch("nexus.daemon.t1_handoff.write_handoff_marker", side_effect=_write),
        structlog.testing.capture_logs() as logs,
    ):
        _write_t1_handoff_markers("new-sess-id")

    (record,) = [e for e in logs if e["event"] == "t1_handoff_marker_write_failed"]
    assert record["log_level"] == "warning"
    assert record["mcp_pid"] == 5001
    assert record["error_class"] == "PermissionError"
    assert "storage service" not in repr(record)
    assert read_handoff_marker(5001, tmp_path) is None
    marker = read_handoff_marker(5002, tmp_path)
    assert marker is not None and marker.new_session_id == "new-sess-id"
