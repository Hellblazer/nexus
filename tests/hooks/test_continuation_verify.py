# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SessionStart hook that gives a restarted session its verified continuation (nexus-7t5q1). The rules themselves
are tests/test_restart_continuation.py and, for a resume, tests/identity/test_continuation_resume.py; here: the setting,
the start source, the wait for the identity bind, the registration. The runs of the real hook entry point
with nothing stubbed are POSIX-only and live in tests/hooks/test_continuation_verify_posix.py."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from nexus import config
from nexus._hook_runtime import entry
from nexus.hooks import continuation_verify as leg
from nexus.hooks import session_start_verb
from nexus.identity import continuation as c
from tests.hooks.test_identity_launch_command_line import _launched

NONCE = "0123456789abcdef0123456789abcdef"
REPO = Path(__file__).resolve().parents[2]


def _armed(root: Path, identity: str = "i5") -> Path:
    """A continuation for *identity* at generation 3, and its pending record."""
    path = c.continuation_path(root, identity, NONCE)
    c.ensure_dir(path.parent)
    body = c.header_lines(identity, 3, NONCE, time.time() + 60) + ["# Continuation: t"]
    for heading in c.HEADINGS:
        body += [f"## {heading}", "something"]
    path.write_text("\n".join([*body, c.completion_line(identity, NONCE)]) + "\n", encoding="utf-8")
    c.write_record(root, c.new_record(identity=identity, generation=3, nonce=NONCE, path=path,
                                      expires_at=time.time() + 600, written_at=time.time(), old_session_id="old"))
    return path


@pytest.fixture
def pending(monkeypatch, tmp_path) -> Path:
    """A pending record, and a process launched on its prompt that holds i5 at generation 4."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.delenv(c.CHECK_ENV, raising=False)
    root = c.continuations_root(config.nexus_config_dir())
    _armed(root)
    monkeypatch.setattr(leg, "_launch_args", lambda: f"claude -n wren -- {c.first_prompt(NONCE)}")
    monkeypatch.setattr(leg, "_held_identity", lambda: ("i5", 4))
    return root


@pytest.mark.parametrize(("args", "nonce"), [
    (("-n", "wren", "--", c.first_prompt(NONCE)), NONCE),
    (("-n", "wren"), None),
])
def test_the_restart_prompt_is_read_off_the_real_claude_process(monkeypatch, args: tuple[str, ...], nonce: str | None) -> None:
    with _launched(*args) as pid:
        monkeypatch.setattr("nexus.session.find_immediate_claude_pid", lambda: pid)
        line = leg._launch_args()
    assert line is not None and "-n wren" in line
    assert c.launch_nonce(line) == nonce


def _payload(source: str = "startup") -> dict:
    return {"session_id": "new-sid", "source": source}


def _said(payload: dict | None = None) -> str | None:
    return leg.run(_payload() if payload is None else payload).stdout


def test_with_the_setting_on_the_session_gets_the_verdict_and_the_text_once(pending, src_user_settings) -> None:
    src_user_settings(restart_continuation_check=True)
    said = _said()
    assert said.startswith("continuation verified: ") and "## Active blockers\nsomething" in said
    assert (pending / "i5" / "consumed-new-sid.json").exists()
    again = _said({"session_id": "another", "source": "startup"})
    assert again.startswith("continuation REFUSED (already used: session new-sid") and "Active blockers" not in again


def test_off_by_default_nothing_is_read_or_said(pending, monkeypatch) -> None:
    monkeypatch.setattr(leg, "continuation_line", lambda _sid: pytest.fail("checked with the setting off"))
    assert _said() is None
    assert (pending / "i5" / c.PENDING).exists()


@pytest.mark.parametrize("payload", [_payload("clear"), _payload("compact"), _payload("fork"), {},
                                     {"source": "startup"}, {"source": "resume"}],
                         ids=["clear", "compact", "fork", "empty", "startup-no-session-id", "resume-no-session-id"])
def test_only_a_startup_or_a_resume_is_checked(pending, src_user_settings, payload) -> None:
    src_user_settings(restart_continuation_check=True)
    assert leg.run(payload).stdout is None and leg.run(None).stdout is None
    assert (pending / "i5" / c.PENDING).exists()


@pytest.mark.parametrize("source", ["startup", "resume"])
def test_with_no_handoff_waiting_a_start_is_told_nothing_and_waits_for_nothing(
        pending, src_user_settings, monkeypatch, source: str) -> None:
    src_user_settings(restart_continuation_check=True)
    for path in (pending / "i5").iterdir():
        path.unlink()
    monkeypatch.setattr(leg, "_launch_args", lambda: "claude -n wren")
    now = _fake_time(monkeypatch)
    monkeypatch.setattr(leg, "_token_record", lambda: pytest.fail("waited for an identity nothing needs"))
    assert leg.run(_payload(source)).stdout is None
    assert now[0] == 0.0


def test_a_launch_by_the_restart_script_is_checked_with_the_setting_off(pending, monkeypatch) -> None:
    """The plugin default stays off; the script turns the check on for the sessions it launches."""
    monkeypatch.setenv(c.CHECK_ENV, "1")
    assert _said().startswith("continuation verified: ")
    assert not (pending / "i5" / c.PENDING).exists()


def _fake_time(monkeypatch) -> list[float]:
    now = [0.0]
    monkeypatch.setattr(leg, "_clock", lambda: now[0])
    monkeypatch.setattr(leg, "_sleep", lambda s: now.__setitem__(0, now[0] + s))
    return now


def test_it_waits_for_the_bind_that_runs_beside_it(pending, monkeypatch) -> None:
    monkeypatch.setenv(c.CHECK_ENV, "1")
    now = _fake_time(monkeypatch)
    monkeypatch.setattr(leg, "_held_identity", lambda: ("i5", 4) if now[0] >= 3.0 else (None, None))
    assert _said().startswith("continuation verified: ")
    assert 3.0 <= now[0] < 3.5


def test_a_bind_that_never_comes_is_a_refusal_after_the_wait(pending, monkeypatch) -> None:
    monkeypatch.setenv(c.CHECK_ENV, "1")
    now = _fake_time(monkeypatch)
    monkeypatch.setattr(leg, "_held_identity", lambda: (None, None))
    assert _said().startswith("continuation REFUSED (this session holds no identity at session start")
    assert leg.BIND_WAIT_S <= now[0] < leg.BIND_WAIT_S + 1


def test_a_check_that_raises_on_a_continuation_launch_says_refused(pending, monkeypatch) -> None:
    monkeypatch.setenv(c.CHECK_ENV, "1")

    def broken(_sid: str) -> str:
        raise PermissionError("token file")

    monkeypatch.setattr(leg, "continuation_line", broken)
    assert _said().startswith("continuation REFUSED (the check itself failed: PermissionError)")
    monkeypatch.setattr(leg, "_launch_args", lambda: "claude -n wren")
    assert _said() is None


def test_the_hook_is_its_own_startup_and_resume_entry_and_session_start_no_longer_carries_it() -> None:
    """Its own output: the file and the session guidance together would pass the cap on one hook's context."""
    groups = json.loads((REPO / "conexus" / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["SessionStart"]
    [group] = [g for g in groups for h in g["hooks"] if h["args"][-1] == "continuation-check"]
    assert group["matcher"] == "startup|resume"
    [hook] = group["hooks"]  # alone: a resume must not run the startup-only version and connect hooks
    assert hook["args"][-2].endswith("hooks/scripts/nx_hook_shim.py")
    assert hook["timeout"] >= 30 + leg.BIND_WAIT_S
    assert entry.VERB_TABLE["continuation-check"] == "nexus.hooks.continuation_verify"
    assert not hasattr(session_start_verb, "with_continuation")
