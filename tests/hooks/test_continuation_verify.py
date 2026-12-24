# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SessionStart leg that says whether a restarted session's continuation is verified (nexus-7t5q1). The rules
themselves are tests/test_restart_continuation.py; here: the setting, the start source, and the verb that carries it."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from nexus import config, hooks
from nexus.hooks import continuation_verify as leg
from nexus.hooks import session_start_verb
from nexus.identity import continuation as c

NONCE = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def pending(monkeypatch, tmp_path) -> Path:
    """A record for identity i5 at generation 3, and a process launched on its prompt that holds i5 at 4."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
    root = c.continuations_root(config.nexus_config_dir())
    path = c.continuation_path(root, "i5", NONCE)
    c.ensure_dir(path.parent)
    body = c.header_lines("i5", 3, NONCE, time.time() + 60) + ["# Continuation: t"]
    for heading in c.HEADINGS:
        body += [f"## {heading}", "something"]
    path.write_text("\n".join([*body, c.completion_line("i5", NONCE)]) + "\n", encoding="utf-8")
    c.write_record(root, c.new_record(identity="i5", generation=3, nonce=NONCE, path=path,
                                      expires_at=time.time() + 600, written_at=time.time(), old_session_id="old"))
    monkeypatch.setattr(leg, "_launch_args", lambda: f"claude -n wren -- {c.first_prompt(NONCE, path)}")
    monkeypatch.setattr(leg, "_held_identity", lambda: ("i5", 4))
    return root


def _payload(source: str = "startup") -> dict:
    return {"session_id": "new-sid", "source": source}


def test_with_the_setting_on_the_line_follows_the_guidance_once(pending, src_user_settings) -> None:
    src_user_settings(restart_continuation_check=True)
    out = leg.with_continuation_check("guidance", _payload())
    assert out.startswith("guidance\n\ncontinuation verified: ")
    assert (pending / "i5" / "consumed-new-sid.json").exists()
    again = leg.with_continuation_check("guidance", {"session_id": "another", "source": "startup"})
    assert "continuation REFUSED (already used: session new-sid" in again


def test_with_no_other_output_the_line_stands_alone(pending, src_user_settings) -> None:
    src_user_settings(restart_continuation_check=True)
    assert leg.with_continuation_check(None, _payload()).startswith("continuation verified: ")


def test_off_by_default_nothing_is_read_or_said(pending, monkeypatch) -> None:
    monkeypatch.setattr(leg, "continuation_line", lambda _sid: pytest.fail("checked with the setting off"))
    assert leg.with_continuation_check("guidance", _payload()) == "guidance"
    assert (pending / "i5" / c.PENDING).exists()


@pytest.mark.parametrize("payload", [_payload("resume"), _payload("clear"), _payload("compact"), None,
                                     {"source": "startup"}],
                         ids=["resume", "clear", "compact", "no-payload", "no-session-id"])
def test_only_a_startup_start_is_checked(pending, src_user_settings, payload) -> None:
    src_user_settings(restart_continuation_check=True)
    assert leg.with_continuation_check("guidance", payload) == "guidance"
    assert (pending / "i5" / c.PENDING).exists()


def test_a_session_launched_on_no_continuation_is_told_nothing(pending, src_user_settings, monkeypatch) -> None:
    src_user_settings(restart_continuation_check=True)
    monkeypatch.setattr(leg, "_launch_args", lambda: "claude -n wren")
    assert leg.with_continuation_check("guidance", _payload()) == "guidance"


def test_a_launch_by_the_restart_script_is_checked_with_the_setting_off(pending, monkeypatch) -> None:
    """The plugin default stays off; the script turns the check on for the sessions it launches."""
    monkeypatch.setenv(c.CHECK_ENV, "1")
    assert leg.with_continuation_check("guidance", _payload()).startswith("guidance\n\ncontinuation verified: ")
    assert not (pending / "i5" / c.PENDING).exists()


def test_a_check_that_raises_on_a_continuation_launch_says_refused(pending, monkeypatch) -> None:
    monkeypatch.setenv(c.CHECK_ENV, "1")

    def broken(_sid: str) -> str:
        raise PermissionError("token file")

    monkeypatch.setattr(leg, "continuation_line", broken)
    line = leg.with_continuation_check("guidance", _payload())
    assert line.startswith("guidance\n\ncontinuation REFUSED (the check itself failed: PermissionError)")
    monkeypatch.setattr(leg, "_launch_args", lambda: "claude -n wren")
    assert leg.with_continuation_check("guidance", _payload()) == "guidance"


def test_the_session_start_verb_carries_the_line_and_survives_a_broken_check(pending, src_user_settings, monkeypatch) -> None:
    src_user_settings(restart_continuation_check=True)
    monkeypatch.setattr(hooks, "session_start", lambda **_kw: "guidance")
    monkeypatch.setattr(session_start_verb, "with_curation", lambda out, _p: out)
    assert "continuation verified: " in session_start_verb.run(_payload()).stdout

    def broken(_output, _payload) -> str:
        raise RuntimeError("the leg itself")

    monkeypatch.setattr(leg, "with_continuation_check", broken)
    assert session_start_verb.run(_payload()).stdout == "guidance"
