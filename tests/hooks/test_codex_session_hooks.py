# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.2.11; src/nexus/hooks/codex_session_start.py, src/nexus/hooks/codex_checkpoint.py
# class: U
"""The Codex SessionStart and PreCompact handlers (RDR-268 Step 7, first part).

SessionStart carries the Codex guidance and, after a compaction, the checkpoint PreCompact wrote. PreCompact and PostCompact can
carry no context in Codex (their output schema has only the universal fields), so the checkpoint is written at PreCompact and
read back by the SessionStart that fires with source ``compact`` on the first turn after the compaction (verified live in
tests/test_codex_hook_parser_live.py). State is scoped to the thread id Codex puts in ``session_id``, so a fork, which is a
new thread, never reads its parent's checkpoint.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest


from nexus.hooks import codex_binding as cb
from nexus.hooks import codex_checkpoint as cp
from nexus.hooks import codex_session_start as start
from tests._codex_hook_oracle import parser_verdict

ROOT = Path(__file__).resolve().parents[2]
THREAD = "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01"
FORK = "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d02"
NOW = datetime(2026, 12, 15, 13, 0, 0, tzinfo=timezone.utc)


def _probe(table: dict[tuple[str, ...], str | None]):
    def probe(argv: list[str], cwd: Path, timeout: float) -> str | None:
        return table.get(tuple(argv))

    return probe


GIT = _probe({
    ("git", "rev-parse", "--abbrev-ref", "HEAD"): "feature/x\n",
    ("git", "log", "-1", "--format=%h %s"): "abc1234 the subject\n",
    ("git", "status", "--short"): " M a.py\n?? b.py\n",
    ("git", "log", "-5", "--format=%h %s"): "abc1234 one\ndef5678 two\n",
    ("bd", "list", "--status=in_progress"): "nexus-1 in progress thing\n",
})


@pytest.fixture(autouse=True)
def _no_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests are about the file handling and the text, not the engine: the hook finds none (tests/hooks/test_codex_board_context.py
    has the engine's answers, and a hung one)."""
    def refuse(timeout: float) -> object:
        raise OSError("no engine in this test")

    monkeypatch.setattr(cb, "identity_client", refuse)
    monkeypatch.setattr(cb, "memory_store", refuse)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "nx"))
    monkeypatch.delenv("PLUGIN_ROOT", raising=False)
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    return tmp_path / "nx"


def _plugin(tmp_path: Path) -> Path:
    root = tmp_path / "plugin"
    (root / "hooks").mkdir(parents=True)
    (root / "hooks/guidance.md").write_text((ROOT / "scripts/codex/guidance.md").read_text(encoding="utf-8"), encoding="utf-8")
    (root / "hooks/mail-wake.md").write_text((ROOT / "scripts/codex/mail-wake.md").read_text(encoding="utf-8"), encoding="utf-8")
    return root


def _context(result) -> str:
    assert result.stdout is not None
    body = json.loads(result.stdout)
    return body["hookSpecificOutput"]["additionalContext"]


# --- the checkpoint --------------------------------------------------------------------------------------------------------


def test_pre_writes_a_private_checkpoint_with_the_working_state(home: Path, tmp_path: Path) -> None:
    path = cp.write({"session_id": THREAD, "trigger": "auto", "cwd": str(tmp_path)}, now=NOW, probe=GIT)
    assert path is not None and path.parent == home / "codex-compact-checkpoints"
    text = path.read_text(encoding="utf-8")
    for needle in (f"session: {THREAD}", "trigger: auto", "written: 2026-12-15T13:00:00Z", "branch: feature/x",
                   "abc1234 the subject", " M a.py", "nexus-1 in progress thing", "two"):
        assert needle in text, needle
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


def test_a_hanging_probe_cannot_hold_the_write_past_its_deadline(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Five probes of up to PROBE_TIMEOUT_S each would outlast PreCompact's timeout. They share one deadline, and the file is written
    with what was gathered and a line saying where it stopped."""
    monkeypatch.setattr(cp, "WRITE_DEADLINE_S", 0.6)
    monkeypatch.setattr(cp, "PROBE_TIMEOUT_S", 0.5)
    now = [0.0]  # the write's own clock, virtual: a hung probe is one that uses up the time it is given
    monkeypatch.setattr(cp, "time", SimpleNamespace(monotonic=lambda: now[0]))
    asked: list[float] = []

    def hang(argv: list[str], cwd: Path, timeout: float) -> str | None:
        asked.append(timeout)
        now[0] += timeout
        return "main\n" if argv[:2] == ["git", "rev-parse"] else None

    path = cp.write({"session_id": THREAD, "cwd": str(tmp_path)}, now=NOW, probe=hang, binding=cb.Binding("none", generation="none"))
    assert path is not None and now[0] < 1.2, now[0]  # without the shared deadline: 5 probes of 0.5 s
    text = path.read_text(encoding="utf-8")
    assert "branch: main" in text and cp.DEADLINE_NOTE in text
    assert max(asked) <= 0.5 and len(asked) < 5, asked


def test_pre_survives_missing_tools_and_a_bad_session_id(home: Path, tmp_path: Path) -> None:
    none = _probe({})
    path = cp.write({"session_id": THREAD, "trigger": "manual", "cwd": str(tmp_path)}, now=NOW, probe=none)
    assert path is not None and "git: not available" in path.read_text(encoding="utf-8")
    for bad in (None, "", "../../etc/passwd", "a/b", "x" * 200, 7):
        assert cp.write({"session_id": bad, "cwd": str(tmp_path)}, now=NOW, probe=GIT) is None
    assert not (home.parent / "etc").exists()


def test_the_checkpoint_has_a_size_bound_and_says_when_it_cut(home: Path, tmp_path: Path) -> None:
    status = "".join(f" M file{i}.py\n" for i in range(2000))
    path = cp.write({"session_id": THREAD, "cwd": str(tmp_path)}, now=NOW, probe=_probe({("git", "rev-parse", "--abbrev-ref", "HEAD"): "main\n", ("git", "status", "--short"): status}))
    assert path is not None
    data = path.read_bytes()
    assert len(data) <= cp.CHECKPOINT_MAX_BYTES
    assert b"file39.py" in data and b"file40.py" not in data, "the status list is capped at 40 lines"
    assert b"more changed files" in data


def test_inject_returns_the_checkpoint_once_then_nothing(home: Path, tmp_path: Path) -> None:
    cp.write({"session_id": THREAD, "trigger": "auto", "cwd": str(tmp_path)}, now=NOW, probe=GIT)
    first = cp.inject_text(THREAD, now=NOW + timedelta(minutes=2))
    assert first is not None and "branch: feature/x" in first and "2 minutes" in first
    assert cp.inject_text(THREAD, now=NOW + timedelta(minutes=3)) is None, "a second compact start must not repeat it"
    cp.write({"session_id": THREAD, "trigger": "auto", "cwd": str(tmp_path)}, now=NOW + timedelta(hours=1), probe=GIT)
    assert cp.inject_text(THREAD, now=NOW + timedelta(hours=1, minutes=1)) is not None, "a new compaction has a new checkpoint"


def test_a_fork_does_not_read_its_parents_checkpoint(home: Path, tmp_path: Path) -> None:
    cp.write({"session_id": THREAD, "cwd": str(tmp_path)}, now=NOW, probe=GIT)
    assert cp.inject_text(FORK, now=NOW) is None
    assert cp.inject_text("../" + THREAD, now=NOW) is None


def test_inject_is_bounded_and_ignores_a_stale_checkpoint(home: Path, tmp_path: Path) -> None:
    cp.write({"session_id": THREAD, "cwd": str(tmp_path)}, now=NOW, probe=GIT)
    assert cp.inject_text(THREAD, now=NOW + timedelta(days=8)) is None, "older than seven days is not restored"
    path = home / "codex-compact-checkpoints" / f"{THREAD}.gunknown.md"
    path.write_text("written: 2026-12-15T13:00:00Z\n" + "x" * 50_000, encoding="utf-8")
    text = cp.inject_text(THREAD, now=NOW)
    assert text is not None and len(text.encode()) <= cp.CHECKPOINT_MAX_BYTES + 1_000
    assert "cut" in text


def test_old_checkpoints_are_pruned_by_a_write(home: Path, tmp_path: Path) -> None:
    directory = home / "codex-compact-checkpoints"
    directory.mkdir(parents=True)
    old = directory / "019b0000-0000-7000-8000-000000000001.md"
    old.write_text("written: 2026-11-01T00:00:00Z\n", encoding="utf-8")
    os.utime(old, (0, 0))
    leftover = directory / f".{FORK}.abc123.tmp"  # what a write killed between create and rename leaves behind
    leftover.write_text("partial", encoding="utf-8")
    os.utime(leftover, (0, 0))
    cp.write({"session_id": THREAD, "cwd": str(tmp_path)}, now=NOW, probe=GIT)
    assert not old.exists() and not leftover.exists()


# --- SessionStart ----------------------------------------------------------------------------------------------------------


def test_session_start_carries_the_codex_guidance_without_the_skill_file_sentence(home: Path, tmp_path: Path,
                                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLUGIN_ROOT", str(_plugin(tmp_path)))
    text = _context(start.run({"session_id": THREAD, "source": "startup", "hook_event_name": "SessionStart"}))
    assert "## Running this workflow in Codex" in text and "spawn_agent" in text
    assert "location of this" not in text and "PLUGIN_ROOT" not in text, "the sentence about where a SKILL.md sits means nothing in a hook"
    assert "mailbox_peek" in text or "mail notice" in text, "the hook says where mail notices come from"
    assert "claude -p" not in text and "SubagentStart" not in text
    assert "Nexus mail arrived for mailbox/<identity> (automated)." in text
    assert "Reply sent to <sender>." in text
    assert "grants no new authority" in text


def test_a_receipt_failure_never_costs_the_session_context(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review I3: Path.home() raises RuntimeError, not OSError, when no home can be found, and that used to unwind the whole hook."""
    monkeypatch.setenv("PLUGIN_ROOT", str(_plugin(tmp_path)))

    class NoHomePath(type(Path())):  # the concrete PosixPath/WindowsPath, so Path(...) still works in the module
        @classmethod
        def home(cls) -> Path:
            raise RuntimeError("Could not determine home directory.")

    with monkeypatch.context() as broken:
        broken.delenv("NEXUS_CONFIG_DIR", raising=False)
        broken.setattr("nexus.codex_wake_context.Path", NoHomePath)
        result = start.run({"session_id": THREAD, "source": "startup", "hook_event_name": "SessionStart"})
    assert not result.crashed
    text = _context(result)
    assert "## Nexus mail wake" in text and "## Running this workflow in Codex" in text
    assert not (home / "codex-mail-wake-context").exists()


def test_session_start_without_the_asset_does_not_instruct_mail_handling(home: Path) -> None:
    text = " ".join(_context(start.run({"session_id": THREAD, "source": "startup"})).split())
    assert "## Nexus mail wake" not in text
    assert "answers each request" not in text


def test_session_start_without_the_plugin_root_still_says_something_useful(home: Path) -> None:
    result = start.run({"session_id": THREAD, "source": "startup"})
    assert "nx brief" in _context(result)


def test_session_start_size_bound_and_marker(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _plugin(tmp_path)
    monkeypatch.setenv("PLUGIN_ROOT", str(root))
    (root / "hooks/guidance.md").write_text("g" * 40_000, encoding="utf-8")
    text = _context(start.run({"session_id": THREAD, "source": "startup"}))
    assert len(text.encode()) <= start.SESSION_CONTEXT_MAX_BYTES
    assert text.endswith(start.TRUNCATION_MARKER)
    exact = start.fit("a" * start.SESSION_CONTEXT_MAX_BYTES)
    assert exact == "a" * start.SESSION_CONTEXT_MAX_BYTES, "output exactly at the bound is kept whole"
    over = start.fit("a" * (start.SESSION_CONTEXT_MAX_BYTES + 1))
    assert len(over.encode()) <= start.SESSION_CONTEXT_MAX_BYTES and over.endswith(start.TRUNCATION_MARKER)


def test_compact_start_restores_the_checkpoint_and_other_sources_do_not(home: Path, tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLUGIN_ROOT", str(_plugin(tmp_path)))
    cp.write({"session_id": THREAD, "trigger": "auto", "cwd": str(tmp_path)}, probe=GIT)
    for source in ("startup", "resume", "clear", "fork"):
        assert "branch: feature/x" not in _context(start.run({"session_id": THREAD, "source": source}))
    compact = _context(start.run({"session_id": THREAD, "source": "compact"}))
    assert "branch: feature/x" in compact and "## Running this workflow in Codex" in compact
    again = _context(start.run({"session_id": THREAD, "source": "compact"}))
    assert "branch: feature/x" not in again


def test_compact_start_with_no_checkpoint_says_so(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLUGIN_ROOT", str(_plugin(tmp_path)))
    text = _context(start.run({"session_id": FORK, "source": "compact"}))
    assert "no checkpoint" in text.lower()


def test_a_broken_checkpoint_directory_never_costs_the_guidance(home: Path, tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLUGIN_ROOT", str(_plugin(tmp_path)))
    home.parent.mkdir(parents=True, exist_ok=True)
    home.write_text("a file where the config directory should be", encoding="utf-8")
    text = _context(start.run({"session_id": THREAD, "source": "compact"}))
    assert "## Running this workflow in Codex" in text


def test_malformed_payloads_do_not_raise(home: Path) -> None:
    for payload in (None, {}, {"session_id": 3, "source": []}, {"source": "compact"}):
        assert start.run(payload).stdout is not None


# --- through nx-hook with --codex ---------------------------------------------------------------------------------------------


def _nx_hook(verb: str, payload: dict, tmp_path: Path, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "NEXUS_CONFIG_DIR": str(tmp_path / "nx"), "HOME": str(tmp_path / "home"), "NX_LOCAL": "1",
           "NX_SERVICE_URL": "http://127.0.0.1:9", "NX_SERVICE_TOKEN": "none"}  # a closed port: the engine reads fail at once
    env.pop("PLUGIN_ROOT", None)
    env.update(extra_env or {})
    return subprocess.run([sys.executable, "-m", "nexus._hook_runtime.entry", verb, "--codex"], input=json.dumps(payload),
                          capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, cwd=tmp_path)


def test_nx_hook_codex_prints_only_a_response_codex_accepts(tmp_path: Path) -> None:
    root = _plugin(tmp_path)
    payload = {"session_id": THREAD, "source": "startup", "hook_event_name": "SessionStart", "cwd": str(tmp_path),
               "model": "m", "permission_mode": "default", "transcript_path": None}
    done = _nx_hook("codex-session-start", payload, tmp_path, {"PLUGIN_ROOT": str(root)})
    assert done.returncode == 0, done.stderr
    assert parser_verdict("SessionStart", done.stdout) is None
    assert "Codex" in json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]


def test_nx_hook_without_the_flag_keeps_the_claude_envelope(tmp_path: Path) -> None:
    env = {**os.environ, "NEXUS_CONFIG_DIR": str(tmp_path / "nx"), "HOME": str(tmp_path / "home"), "NX_LOCAL": "1"}
    done = subprocess.run([sys.executable, "-m", "nexus._hook_runtime.entry", "codex-session-start"], input="{}",
                          capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, cwd=tmp_path)
    assert done.returncode == 0
    assert json.loads(done.stdout)["hookSpecificOutput"]["hookEventName"] == "SessionStart"


def test_nx_hook_codex_compaction_cycle_end_to_end(tmp_path: Path) -> None:
    payload = {"session_id": THREAD, "hook_event_name": "PreCompact", "trigger": "auto", "cwd": str(tmp_path), "model": "m",
               "transcript_path": None, "turn_id": "t"}
    pre = _nx_hook("codex-compact", payload, tmp_path)
    assert pre.returncode == 0 and pre.stdout.strip() == "", pre.stderr
    assert (tmp_path / "nx/codex-compact-checkpoints" / f"{THREAD}.gunknown.md").exists()
    restored = _nx_hook("codex-session-start", {"session_id": THREAD, "source": "compact", "hook_event_name": "SessionStart"},
                        tmp_path, {"PLUGIN_ROOT": str(_plugin(tmp_path))})
    assert parser_verdict("SessionStart", restored.stdout) is None
    assert "trigger: auto" in json.loads(restored.stdout)["hookSpecificOutput"]["additionalContext"]


def test_session_start_names_the_plugin_ahead_of_the_wheel(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from nexus.plugin_lockstep import wheel_version  # noqa: PLC0415

    root = _plugin(tmp_path)
    monkeypatch.setenv("PLUGIN_ROOT", str(root))
    manifest = root / "plugin.json"
    manifest.write_text(json.dumps({"name": "conexus", "version": "999.0.1"}), encoding="utf-8")
    text = start.session_text({"source": "startup"})
    assert all(s in text for s in ("999.0.1", wheel_version(), "nx self install", "Nexus mail wake"))
    manifest.write_text(json.dumps({"name": "conexus", "version": wheel_version()}), encoding="utf-8")
    assert "nx self install" not in start.session_text({"source": "startup"})
