# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""scripts/claude-restart-sessions: restarts from a verified continuation (nexus-7t5q1).

The grey pane lines are ``tmux capture-pane -e`` captures from Claude Code 2.1.358 (2026-12-24): the light themes draw
the suggested next prompt in grey, not dim, and the script read it as an unsent draft, which left fresh restarts to be
resumed instead.
"""
from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import json
import os
import shutil
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests._module_seam import setattr_in
from tests._restart_fake_clock import fake_clock
from tests._restart_identity import continuation_doc

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "claude-restart-sessions"
RULE = "\x1b[38;5;245m" + "─" * 40


def _load():
    loader = importlib.machinery.SourceFileLoader("claude_restart_sessions_continuation", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.fixture
def held() -> dict:
    """What `nx identity show --session` answers; a test changes it to change the session's identity."""
    return {"id": "i7", "kind": "seat", "name": "wren", "generation": 3}


@pytest.fixture
def crs(monkeypatch, tmp_path, held):
    module = _load()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # transcripts
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(module, "LOG", tmp_path / "restart.log")
    monkeypatch.setattr(module, "PLAN_DIR", tmp_path / "plans")
    monkeypatch.setattr(module, "SESSIONS", tmp_path / "sessions")
    (tmp_path / "sessions").mkdir()
    # Never this machine's managed settings, user settings or installed plugins.
    monkeypatch.setattr(module, "MANAGED_SETTINGS", (tmp_path / "managed-settings.json",))
    monkeypatch.setattr(module, "USER_SETTINGS", tmp_path / "user-settings.json")
    monkeypatch.setattr(module, "INSTALLED", tmp_path / "installed_plugins.json")
    monkeypatch.setattr(module, "_nx_identity", lambda *a, **_k: subprocess.CompletedProcess(
        a, 0 if held else 1, json.dumps(held) if held else "", "" if held else "unknown_session"))
    monkeypatch.setattr(module, "ensure_seat", lambda _s: "")
    monkeypatch.setattr(module, "wake_resumed", lambda: None)
    monkeypatch.setattr(module, "ASK_DIR", tmp_path)  # a typed ask writes its instructions here
    monkeypatch.setattr(module, "typed_ask", lambda *_a: pytest.fail("the script typed an ask into a pane"))
    return module


def _log(tmp_path: Path) -> str:
    path = tmp_path / "restart.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _session(tmp_path: Path, **extra) -> dict:
    return {"sessionId": "old-sid", "name": "wren", "pid": 111, "pane": "%1", "cwd": str(tmp_path),
            "argv": "claude -n wren", "tmux": "x:@1.%1", **extra}


def _accepted(crs, s: dict) -> str:
    """The session has written its handoff and the script has accepted it; returns its path."""
    path = crs.handoff_path(s)
    crs._cont().ensure_dir(Path(path).parent)
    Path(path).write_text(continuation_doc(crs, s), encoding="utf-8")
    s["continuation"]["sha256"] = crs._cont().file_sha256(path)
    s["handoff_prompts"] = 1
    return path


# ── F2: a grey suggestion is not a draft ──────────────────────────────────────


def _pane(prompt_line: str) -> str:
    return "\n".join(["some transcript text", RULE, prompt_line, RULE, "  footer"])


@pytest.mark.parametrize(("line", "draft"), [
    ("\x1b[39m❯\xa0\x1b[38;5;240mcreate the test file\x1b[39m", False),
    ("\x1b[39m❯\xa0\x1b[90mcreate test_mathx.py with that test and run it\x1b[39m", False),
    ("\x1b[39m❯\xa0\x1b[38;2;95;95;95mcreate test_mathx.py with that test\x1b[39m", False),
    ("\x1b[39m❯\xa0\x1b[2mcreate the test file\x1b[0m", False),
    ("\x1b[39m❯\xa0zebra typed by hand \x1b[38;5;63m/help \x1b[39m@x `code` !bash", True),
    ("\x1b[39m❯\xa0\x1b[38;5;63m/help\x1b[39m", True),
    ("\x1b[39m❯\xa0typed \x1b[38;5;240mand a grey tail\x1b[39m", True),
    ("\x1b[39m❯\xa0\x1b[38;5;240m❯ a suggestion that opens with the mark\x1b[39m", False),
    ("\x1b[39m❯\xa0\x1b[38;5;16mblack text set explicitly\x1b[39m", True),
    ("\x1b[39m❯\xa0\x1b[38;2;20;200;20mgreen text\x1b[39m", True),
], ids=["light-256", "light-ansi", "light-truecolour", "dark-dim", "typed-with-slash", "slash-only",
        "typed-grey-tail", "ghost-with-mark", "explicit-black", "rgb-not-grey"])
def test_only_text_the_user_typed_counts_as_a_draft(crs, line: str, draft: bool) -> None:
    assert crs.has_draft(_pane(line)) is draft
    assert bool(crs.draft_text(_pane(line))) is draft


# ── the handoff's path, ask and records ───────────────────────────────────────


def test_the_handoff_goes_under_the_nexus_config_dir_named_for_the_identity(crs, tmp_path) -> None:
    s = _session(tmp_path)
    path = Path(crs.handoff_path(s))
    plan = s["continuation"]
    assert path == tmp_path / "cfg" / "continuations" / "i7" / f"{plan['nonce']}.md"
    assert (plan["identity"], plan["generation"]) == ("i7", 3)
    assert crs.handoff_path(s) == str(path), "one path per session and run"
    assert crs.handoff_marker(s) == f"HANDOFF-COMPLETE i7 {plan['nonce']}"


def test_the_ask_gives_the_header_the_sections_and_the_last_line_and_fits_a_tuple(crs, tmp_path) -> None:
    s = _session(tmp_path)
    path = crs.handoff_path(s)
    ask = crs.handoff_prompt(s, path, mailed=True)
    nonce = s["continuation"]["nonce"]
    for line in ("Continuation-Identity: i7", "Continuation-Generation: 3", f"Continuation-Nonce: {nonce}",
                 "Continuation-Expires: ", f"HANDOFF-COMPLETE i7 {nonce}",
                 f"nx command-context continuation --target {path}", "under 8500 characters",
                 "do not invoke the conexus:continuation skill", "if nx refuses --target, run it without that flag"):
        assert line in ask
    assert "chmod" not in ask, "the script sets the mode; a chmod in the ask can stop a session on a permission prompt"
    assert all(h in ask for h in crs._cont().HEADINGS)
    assert len(ask.encode()) <= 4096


def test_a_session_with_no_identity_writes_under_its_session_name(crs, tmp_path, held) -> None:
    held.clear()
    s = _session(tmp_path)
    assert Path(crs.handoff_path(s)).parent.name == "session-old-sid"
    path = _accepted(crs, s)
    assert crs.arm_continuation(s, path, "") == (f"cat {path}", "")
    assert "no restart record (it holds no identity)" in _log(tmp_path)


def test_the_record_and_the_plan_carry_identity_generation_sha_nonce_and_expiry(crs, monkeypatch, tmp_path) -> None:
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    path = _accepted(crs, s)
    now = fake_clock(crs, monkeypatch)[0]

    prompt, refused = crs.arm_continuation(s, path, "")

    assert refused == ""
    nonce, sha = s["continuation"]["nonce"], crs._cont().file_sha256(path)
    assert prompt == crs._cont().first_prompt(nonce) and path not in prompt
    record = json.loads((tmp_path / "cfg" / "continuations" / "i7" / "expected.json").read_text())
    assert {k: record[k] for k in ("identity", "generation", "nonce", "path", "sha256", "seat", "old_session_id")} == {
        "identity": "i7", "generation": 3, "nonce": nonce, "path": path, "sha256": sha, "seat": "wren",
        "old_session_id": "old-sid"}
    assert record["expires_at"] == pytest.approx(now + 30 * 60)
    entry = json.loads(plan_file.read_text())["sessions"][0]
    assert entry["continuation"] == {"identity": "i7", "generation": 3, "nonce": nonce, "path": path, "sha256": sha,
                                     "expires_at": record["expires_at"], "armed": True}
    assert (entry["nx_seat"], entry["handoff_prompts"]) == ("wren", 1)
    assert plan_file.stat().st_mode & 0o777 == 0o600


def test_a_session_with_no_seat_is_handed_over_unverified(crs, tmp_path, held) -> None:
    held.update({"kind": "ephemeral", "name": None})
    s = _session(tmp_path)
    path = _accepted(crs, s)
    assert crs.arm_continuation(s, path, "/d.txt") == (f"cat {path} /d.txt", "")
    assert "no restart record (it holds no seat" in _log(tmp_path)
    assert not (tmp_path / "cfg" / "continuations" / "i7" / "expected.json").exists()


def _show_fails(crs, monkeypatch) -> None:
    monkeypatch.setattr(crs, "_nx_identity", lambda *a, **_k: subprocess.CompletedProcess(
        a, 1, "", "Error: the engine is not answering (connection refused)"))
    crs.VIEWS.clear()


def _write_fails(crs, monkeypatch) -> None:
    def no(*_a, **_k):
        raise PermissionError("read-only")

    monkeypatch.setattr(crs._cont(), "write_record", no)


@pytest.mark.parametrize(("spoil", "why"), [
    (lambda crs, mp, held: held.update({"id": "i8"}), "it holds i8 now, not i7"),
    (lambda crs, mp, held: held.clear(), "it holds no identity now, not i7"),
    (lambda crs, mp, held: held.update({"generation": None}), "its identity's generation is unknown"),
    (lambda crs, mp, held: _show_fails(crs, mp), "nx identity show failed: Error: the engine is not answering"),
    (lambda crs, mp, held: _write_fails(crs, mp), "the record could not be written (PermissionError"),
], ids=["identity-changed", "identity-gone", "no-generation", "show-fails", "write-fails"])
def test_a_continuation_that_should_verify_and_cannot_is_refused_never_handed_over_unverified(
        crs, monkeypatch, tmp_path, held, spoil, why) -> None:
    typed = _restart_env(crs, monkeypatch, tmp_path)
    monkeypatch.setattr(crs, "FALLBACK_RESUME", False)
    s = _session(tmp_path)
    path = _accepted(crs, s)
    spoil(crs, monkeypatch, held)
    assert crs.restart(s, path) is False
    assert typed == [], "the old session is not exited and nothing is typed"
    assert f"SKIP wren: REFUSED: {why}" in _log(tmp_path) and "left running, not restarted" in _log(tmp_path)


def test_a_failed_lookup_at_ask_time_refuses_even_when_it_answers_later(crs, monkeypatch, tmp_path) -> None:
    good = crs._nx_identity
    _show_fails(crs, monkeypatch)
    s = _session(tmp_path)
    path = _accepted(crs, s)
    monkeypatch.setattr(crs, "_nx_identity", good)
    prompt, refused = crs.arm_continuation(s, path, "")
    assert prompt == "" and "nx identity show failed" in refused and "when it was asked" in refused


def test_a_refused_continuation_is_resumed_under_fallback_resume(crs, monkeypatch, tmp_path, held) -> None:
    typed = _restart_env(crs, monkeypatch, tmp_path)
    monkeypatch.setattr(crs, "FALLBACK_RESUME", True)
    monkeypatch.setattr(crs, "NO_SLASH", True)
    s = _session(tmp_path)
    path = _accepted(crs, s)
    held.update({"id": "i8"})
    try:
        crs.restart(s, path)
    except crs.RelaunchStalled:
        pass  # the fake only registers a fresh session; the line typed is what is asserted
    args = shlex.split(typed[0].split(" && ", 1)[1])
    assert args[args.index("--resume") + 1] == "old-sid" and path not in typed[0]
    assert "REFUSED: it holds i8 now, not i7; falling back to --resume" in _log(tmp_path)


def test_an_in_place_restart_records_the_takeover_in_the_plan_like_any_resume(crs, monkeypatch, tmp_path, held) -> None:
    """A refused handoff falls back to resume, and /restart is the resume taken first: without the entry the plan
    says nothing of who works on."""
    _restart_env(crs, monkeypatch, tmp_path)
    monkeypatch.setattr(crs, "FALLBACK_RESUME", True)
    monkeypatch.setattr(crs, "slash_restart", lambda _s: (True, ""))
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    path = _accepted(crs, s)
    held.update({"id": "i8"})  # refused: the identity is not the one asked

    assert crs.restart(s, path) is True
    assert _entry(plan_file)["successor"] == {"sessionId": "old-sid", "generation": 4}


def test_a_run_that_wrote_a_continuation_keeps_its_plan(crs, monkeypatch, tmp_path) -> None:
    s = _session(tmp_path)
    plain, kept = crs.write_plan([dict(s)], ("/sock", 1)), crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(kept))
    crs.arm_continuation(s, _accepted(crs, s), "")
    crs.finish_plan(str(plain))
    crs.finish_plan(str(kept))
    assert not plain.exists() and kept.exists()
    assert f"--from-plan {kept}" in _log(tmp_path)


def _accepting(crs, monkeypatch, tmp_path, *, body=None, writes=None, told=None) -> tuple[dict, str, dict]:
    """Run the script's handoff wait for one session whose ask writes *body* (default: a whole continuation);
    *writes* replaces what each write does, and *told* is called with each rejection notice the script sends.
    Returns (session, handoff path, what was accepted)."""
    s = _session(tmp_path, pid=os.getpid(), pane="%9", file=tmp_path / "s.json")
    path = crs.handoff_path(s)
    crs._cont().ensure_dir(Path(path).parent)
    text = continuation_doc(crs, s) if body is None else body(s)
    now = [1_000_000.0]

    def write() -> bool:
        Path(path).write_text(text, encoding="utf-8")
        os.utime(path, (now[0], now[0]))
        return True

    monkeypatch.setattr(crs, "has_channel", lambda _s: True)
    def mail(*_a, body: str | None = None, **_k) -> bool:
        if body is None:
            return (writes or write)()
        if told is not None:
            told(body, path, write)
        return True

    monkeypatch.setattr(crs, "mail_ask", mail)
    monkeypatch.setattr(crs, "went_busy", lambda *_a, **_k: True)
    monkeypatch.setattr(crs, "prompt_count", lambda _sid: 1)
    monkeypatch.setattr(crs, "status", lambda _s: "idle")
    setattr_in(monkeypatch, crs, "time.sleep", lambda _s: None)

    def tick() -> float:
        now[0] += 7
        return now[0]

    setattr_in(monkeypatch, crs, "time.time", tick)
    return s, path, crs.write_handoffs([s], {"idle"}, wait=60, timeout=200)


@pytest.mark.parametrize(("skip", "counted"), [((), True), (("Active blockers",), False)],
                         ids=["every-section", "one-section-missing"])
def test_a_handoff_counts_only_with_every_section(crs, monkeypatch, tmp_path, skip: tuple, counted: bool) -> None:
    s, path, got = _accepting(crs, monkeypatch, tmp_path, body=lambda s: continuation_doc(crs, s, skip=skip))
    assert (got == {"old-sid": path}) is counted
    said = "not accepted yet: its section '## Active blockers' is missing or empty"
    assert (said in _log(tmp_path)) is not counted
    if counted and os.name != "nt":
        assert Path(path).stat().st_mode & 0o777 == 0o600


# ── the relaunch line and the count ───────────────────────────────────────────


def _restart_env(crs, monkeypatch, tmp_path) -> list[str]:
    """restart() with no tmux: returns the list the typed launch line lands in; the new session then registers."""
    typed: list[str] = []
    new = {"sessionId": "new-sid", "pid": 999, "kind": "interactive", "tmux": "x:@1.%1"}

    def fake_tmux(*a) -> None:
        if "-l" in a:
            typed.append(a[-1])
            (tmp_path / "sessions" / "new.json").write_text(json.dumps(new), encoding="utf-8")

    monkeypatch.setattr(crs, "tmux", fake_tmux)
    monkeypatch.setattr(crs, "save_draft", lambda *_a: ("", ""))
    monkeypatch.setattr(crs, "prompt_count", lambda _sid: 1)
    monkeypatch.setattr(crs, "pane_state", lambda _p: None)
    monkeypatch.setattr(crs, "alive", lambda pid: pid == 999)
    monkeypatch.setattr(crs, "last_permission_mode", lambda _sid: "auto")
    fake_clock(crs, monkeypatch)
    return typed


def test_the_relaunch_line_carries_the_seat_the_mode_and_the_nonce_prompt(crs, monkeypatch, tmp_path) -> None:
    typed = _restart_env(crs, monkeypatch, tmp_path)
    monkeypatch.setattr(crs, "started_on", lambda *_a, **_k: True)
    s = _session(tmp_path)
    path = _accepted(crs, s)

    assert crs.restart(s, path) is True

    assert len(typed) == 1
    args = shlex.split(typed[0].split(" && ", 1)[1])
    assert args[:2] == ["NX_RESTART_CONTINUATION_CHECK=1", "NX_SEAT=wren"]
    assert args[args.index("--permission-mode") + 1] == "auto" and "--resume" not in args
    assert args[-2] == "--"
    assert args[-1] == crs._cont().first_prompt(s["continuation"]["nonce"])


def test_a_handoff_changed_after_it_was_accepted_is_not_restarted_on(crs, monkeypatch, tmp_path) -> None:
    typed = _restart_env(crs, monkeypatch, tmp_path)
    monkeypatch.setattr(crs, "FALLBACK_RESUME", False)
    s = _session(tmp_path)
    path = _accepted(crs, s)
    Path(path).write_text(Path(path).read_text(encoding="utf-8").replace("something", "edited", 1), encoding="utf-8")
    assert crs.restart(s, path) is False
    assert typed == [] and "changed after it was accepted; left running, not restarted" in _log(tmp_path)


def _transcript(tmp_path: Path, sid: str, rows: list[dict]) -> None:
    project = tmp_path / "home" / ".claude" / "projects" / "p"
    project.mkdir(parents=True, exist_ok=True)
    (project / f"{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _hook_said(text: str, *, event: str = "SessionStart", as_list: bool = False) -> dict:
    content = [text] if as_list else text
    return {"type": "attachment", "attachment": {"type": "hook_success", "hookEvent": event, "content": content}}


def _verified_line(nonce: str) -> str:
    return f"continuation verified: /p.md nonce {nonce} identity i7 generation 3 -> 4\n\nYour verified continuation"


@pytest.mark.parametrize(("used", "rows", "verdict"), [
    (True, lambda n: [_hook_said("guidance"), _hook_said(_verified_line(n))], ""),
    (True, lambda n: [_hook_said(_verified_line(n), as_list=True)], ""),
    (True, lambda n: [_hook_said(_verified_line("0" * 32))], "shows no 'continuation verified'"),
    (True, lambda n: [{"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": "rm -f /p.md"}}]}}], "shows no 'continuation verified'"),
    (True, lambda n: [_hook_said(_verified_line(n), event="UserPromptSubmit")], "shows no 'continuation verified'"),
    (True, lambda n: [{"type": "user", "message": {"content": _verified_line(n)}}], "shows no 'continuation verified'"),
    (False, lambda n: [_hook_said(_verified_line(n))], "never used its record"),
    (False, lambda n: [_hook_said("continuation REFUSED (expired). Nothing")], "its start check refused it"),
    (False, lambda n: [], "never used its record"),
], ids=["verified", "additional-context", "another-nonce", "only-a-tool-call", "another-event", "a-typed-line",
        "record-not-used", "refused", "nothing"])
def test_verified_means_the_record_was_used_and_the_hook_said_so_for_that_nonce(
    crs, monkeypatch, tmp_path, used, rows, verdict,
) -> None:
    s = _session(tmp_path)
    path = _accepted(crs, s)
    crs.arm_continuation(s, path, "")
    fake_clock(crs, monkeypatch)
    directory = tmp_path / "cfg" / "continuations" / "i7"
    if used:
        os.rename(directory / "expected.json", directory / "consumed-new-sid.json")
    _transcript(tmp_path, "new-sid", rows(s["continuation"]["nonce"]))
    why = crs.verification(s["continuation"], "new-sid", wait=4)
    assert (why == "") if not verdict else (verdict in why), why
    crs.note_verification("wren", s, "new-sid")
    assert ("old-sid" in crs.VERIFIED) is (not verdict)


@pytest.mark.parametrize("seated", [True, False], ids=["verified-launch", "cat-launch"])
def test_the_fresh_start_is_recognised_by_its_nonce_or_by_the_file_it_was_told_to_cat(
    crs, monkeypatch, tmp_path, held, seated: bool,
) -> None:
    if not seated:
        held.update({"kind": "ephemeral", "name": None})
    _restart_env(crs, monkeypatch, tmp_path)
    s = _session(tmp_path)
    path = _accepted(crs, s)
    looked: list[str] = []
    monkeypatch.setattr(crs, "transcript_has", lambda _sid, text: looked.append(text) or True)
    monkeypatch.setattr(crs, "note_verification", lambda *_a: None)
    assert crs.restart(s, path) is True
    assert looked == [s["continuation"]["nonce"] if seated else path]


def test_an_oversized_handoff_is_accepted_and_its_launch_says_to_read_the_rest(crs, monkeypatch, tmp_path) -> None:
    def long(s: dict) -> str:
        return continuation_doc(crs, s).replace("something", "something\n" + "y" * 12_000, 1)

    s, path, got = _accepting(crs, monkeypatch, tmp_path, body=long)
    assert got == {"old-sid": path}, "size is never a reason to refuse"
    setattr_in(monkeypatch, crs, "time.time", time.time)  # the accepting run counted from a fake epoch
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    s["handoff_prompts"] = 1
    prompt, refused = crs.arm_continuation(s, path, "")
    assert refused == "" and f"read the remaining sections from {path}" in prompt
    assert "If you cannot read the rest, report that and stop" in prompt
    assert s["continuation"]["partial"] is True

    monkeypatch.setattr(crs, "prompt_count", lambda _sid: 1)
    monkeypatch.setattr(crs, "last_permission_mode", lambda _sid: "")
    windows = _from_plan_box(crs, monkeypatch, tmp_path)
    assert crs.revive_plan(_from_plan(plan_file)) == 0
    assert f"read the remaining sections from {path}" in windows[0]


def test_the_record_names_the_saved_draft_and_a_relaunch_from_the_plan_keeps_it(crs, monkeypatch, tmp_path) -> None:
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    path = _accepted(crs, s)
    draft = Path(path).with_suffix(".draft.txt")
    draft.write_text("half a thought", encoding="utf-8")
    crs.arm_continuation(s, path, str(draft))
    pending = tmp_path / "cfg" / "continuations" / "i7" / "expected.json"
    assert json.loads(pending.read_text())["draft"] == str(draft)

    pending.unlink()
    monkeypatch.setattr(crs, "last_permission_mode", lambda _sid: "")
    _from_plan_box(crs, monkeypatch, tmp_path)
    assert crs.revive_plan(_from_plan(plan_file)) == 0
    record = json.loads(pending.read_text())
    assert (record["draft"], record["draft_sha256"]) == (str(draft), crs._cont().file_sha256(draft))


def test_the_done_line_counts_fresh_and_verified_and_names_who_was_resumed_instead(crs, monkeypatch, tmp_path) -> None:
    found = [{"sessionId": sid, "name": name} for sid, name in (("a", "alpha"), ("b", "beta"), ("c", "gamma"))]
    monkeypatch.setattr(crs, "_prune_handoffs_at_write", lambda: None)
    monkeypatch.setattr(crs, "write_handoffs", lambda *_a, **_k: {"a": "/a.md", "b": "/b.md"})

    def run(pending, *_a, **_k) -> int:
        for s in pending:
            crs.RESULTS[s["sessionId"]] = "resumed" if s["sessionId"] == "c" else "fresh"
            if s["sessionId"] == "a":
                crs.VERIFIED.add("a")
        return len(pending)

    monkeypatch.setattr(crs, "run_when_idle", run)
    a = argparse.Namespace(fresh=True, wait=1, handoff_timeout=1, nx=None, fallback_resume=True, handoffs_only=False,
                           repo=str(tmp_path), endpoint="")
    assert crs._roll(a, found, found, [], {"idle"}, None) == 0
    done = [ln for ln in _log(tmp_path).splitlines() if "=== done" in ln][0]
    assert "3 of 3 restarted (2 fresh, 1 verified, 1 resumed)" in done
    assert "asked --fresh but resumed: gamma" in done and "fresh but not verified: beta" in done


# ── a reboot: --handoffs-only, then --from-plan ───────────────────────────────


def test_handoffs_only_records_for_a_day_and_restarts_nothing(crs, monkeypatch, tmp_path) -> None:
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    now = fake_clock(crs, monkeypatch)[0]

    def handoffs(found, *_a, **_k) -> dict:
        return {x["sessionId"]: _accepted(crs, x) for x in found}

    monkeypatch.setattr(crs, "write_handoffs", handoffs)
    monkeypatch.setattr(crs, "run_when_idle", lambda *_a, **_k: pytest.fail("restarted"))
    a = argparse.Namespace(fresh=True, wait=1, handoff_timeout=1, nx=None, fallback_resume=False, handoffs_only=True,
                           repo=str(tmp_path), endpoint="")
    assert crs._roll(a, [s], [s], [], {"idle"}, None) == 0
    record = json.loads((tmp_path / "cfg" / "continuations" / "i7" / "expected.json").read_text())
    assert record["expires_at"] == pytest.approx(now + 24 * 3600)
    assert f"claude-restart-sessions --from-plan {plan_file}" in _log(tmp_path)


def _planned(crs, monkeypatch, tmp_path) -> tuple[dict, Path, str]:
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    path = _accepted(crs, s)
    crs.arm_continuation(s, path, "")
    monkeypatch.setattr(crs, "PLAN_PATH", "")
    monkeypatch.setattr(crs, "prompt_count", lambda _sid: 1)
    monkeypatch.setattr(crs, "last_permission_mode", lambda _sid: "")
    return s, plan_file, path


def _from_plan(plan_file: Path, **extra) -> argparse.Namespace:
    return argparse.Namespace(from_plan=str(plan_file), only=[], skip=[], dry_run=False, tmux_session="vibes",
                              verify_timeout=5, **extra)


@pytest.mark.parametrize(("meanwhile", "expect"), [
    ("nothing", "fresh"), ("edited", "resume"), ("prompted", "resume"), ("read", "consumer"),
])
def test_from_plan_starts_fresh_only_on_an_unchanged_unread_continuation(
    crs, monkeypatch, tmp_path, meanwhile: str, expect: str,
) -> None:
    s, plan_file, path = _planned(crs, monkeypatch, tmp_path)
    monkeypatch.setattr(crs, "check_unavailable", lambda: "")
    directory = tmp_path / "cfg" / "continuations" / "i7"
    if meanwhile == "edited":
        Path(path).write_text("changed", encoding="utf-8")
    elif meanwhile == "prompted":
        monkeypatch.setattr(crs, "prompt_count", lambda _sid: 2)
    elif meanwhile == "read":
        os.rename(directory / "expected.json", directory / "consumed-reader-sid.json")
    else:
        (directory / "expected.json").unlink()  # pruned or lost over the reboot: --from-plan writes it again
    windows: list[str] = []
    registered = {"sessionId": {"fresh": "new-sid", "resume": "old-sid", "consumer": "reader-sid"}[expect],
                  "pid": 999, "kind": "interactive", "tmux": "vibes:@2.%9"}

    def tmux_run(*a) -> subprocess.CompletedProcess:
        if a[0] == "new-window":
            windows.append(a[-1])
            (tmp_path / "sessions" / "new.json").write_text(json.dumps(registered), encoding="utf-8")
        return subprocess.CompletedProcess(a, 0, "%9\n", "")

    monkeypatch.setattr(crs, "tmux_run", tmux_run)
    monkeypatch.setattr(crs, "alive", lambda pid: pid == 999)
    monkeypatch.setattr(crs, "_resumed", lambda d, _p, pane: {**d, "pane": pane})
    monkeypatch.setattr(crs, "transcript_has", lambda *_a: True)
    checked: list[str] = []
    monkeypatch.setattr(crs, "note_verification", lambda _n, _s, sid: checked.append(sid))
    fake_clock(crs, monkeypatch)

    assert crs.revive_plan(_from_plan(plan_file)) == 0

    assert len(windows) == 1
    args = shlex.split(windows[0].split(" && ", 1)[1].rsplit(";", 1)[0])
    if expect == "fresh":
        assert args[:2] == ["NX_RESTART_CONTINUATION_CHECK=1", "NX_SEAT=wren"] and "--resume" not in args
        assert args[-1] == crs._cont().first_prompt(s["continuation"]["nonce"])
        assert checked == ["new-sid"]
        assert (directory / "expected.json").exists()
        assert "(1 fresh, 0 verified, 0 resumed)" in _log(tmp_path)
    else:
        assert args[args.index("--resume") + 1] == registered["sessionId"]
        assert not any(x.startswith("NX_RESTART_CONTINUATION_CHECK") for x in args)
        assert checked == [] and "(0 fresh, 0 verified, 1 resumed)" in _log(tmp_path)


def _from_plan_box(crs, monkeypatch, tmp_path, sid: str = "new-sid", why: str = "") -> list[str]:
    """revive_plan() with no tmux: returns the launch lines; each launch registers session *sid*, whose start check
    said *why* it did not verify ("" for verified)."""
    monkeypatch.setattr(crs, "check_unavailable", lambda: "")
    windows: list[str] = []
    registered = {"sessionId": sid, "pid": 999, "kind": "interactive", "tmux": "vibes:@2.%9"}

    def tmux_run(*a) -> subprocess.CompletedProcess:
        if a[0] == "new-window":
            windows.append(a[-1])
            (tmp_path / "sessions" / f"new{len(windows)}.json").write_text(json.dumps(registered), encoding="utf-8")
        return subprocess.CompletedProcess(a, 0, "%9\n", "")

    monkeypatch.setattr(crs, "tmux_run", tmux_run)
    monkeypatch.setattr(crs, "alive", lambda pid: pid == 999)
    monkeypatch.setattr(crs, "_resumed", lambda d, _p, pane: {**d, "pane": pane})
    monkeypatch.setattr(crs, "transcript_has", lambda *_a: True)
    monkeypatch.setattr(crs, "verification", lambda *_a, **_k: why)
    fake_clock(crs, monkeypatch)
    return windows


def _launch_line_args(window: str) -> list[str]:
    return shlex.split(window.split(" && ", 1)[1].rsplit(";", 1)[0])


def _entry(plan_file: Path) -> dict:
    return json.loads(plan_file.read_text())["sessions"][0]


def _reboot_again(tmp_path: Path) -> None:
    for f in (tmp_path / "sessions").glob("*.json"):
        f.unlink()


def test_a_second_run_from_a_plan_resumes_the_successor_and_never_replays_the_handoff(
        crs, monkeypatch, tmp_path, held) -> None:
    """The record is not renamed in this box (the check is stubbed), so it is the plan that says who took over."""
    _s, plan_file, path = _planned(crs, monkeypatch, tmp_path)
    windows = _from_plan_box(crs, monkeypatch, tmp_path)
    assert crs.revive_plan(_from_plan(plan_file)) == 0
    assert json.loads(plan_file.read_text())["sessions"][0]["successor"] == {"sessionId": "new-sid", "generation": 4}

    assert crs.revive_plan(_from_plan(plan_file)) == 0  # still live: nothing to do, and not a failure
    assert len(windows) == 1 and "session new-sid is already live" in _log(tmp_path)

    held["generation"] = 4
    _reboot_again(tmp_path)
    assert crs.revive_plan(_from_plan(plan_file)) == 0
    args = shlex.split(windows[1].split(" && ", 1)[1].rsplit(";", 1)[0])
    assert args[args.index("--resume") + 1] == "new-sid" and path not in windows[1]

    held["generation"] = 5
    _reboot_again(tmp_path)
    assert crs.revive_plan(_from_plan(plan_file)) == 0, "a third reboot still knows the generation"
    assert len(windows) == 3 and "--resume new-sid" in windows[2]


@pytest.mark.parametrize(("spoil", "said"), [
    ("held-again", "SKIP wren: i7 was held again since the plan was written: generation 5, the plan knows of 3"),
    ("lookup-fails", "SKIP wren: could not check whether i7 was held again (nx identity show failed"),
])
def test_from_plan_leaves_a_seat_alone_that_it_cannot_say_is_still_the_planned_one(
        crs, monkeypatch, tmp_path, held, spoil: str, said: str) -> None:
    _s, plan_file, _path = _planned(crs, monkeypatch, tmp_path)
    windows = _from_plan_box(crs, monkeypatch, tmp_path)
    if spoil == "held-again":
        held["generation"] = 5
    else:
        _show_fails(crs, monkeypatch)
    assert crs.revive_plan(_from_plan(plan_file)) == 1
    assert windows == [] and said in _log(tmp_path)


def _rolled(crs, monkeypatch, tmp_path, *, why: str = "") -> tuple[dict, Path, str]:
    """One fresh restart of wren in a run with a plan; the new session's start check said *why* ("" = verified)."""
    _restart_env(crs, monkeypatch, tmp_path)
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    path = _accepted(crs, s)
    monkeypatch.setattr(crs, "transcript_has", lambda *_a: True)
    monkeypatch.setattr(crs, "verification", lambda *_a, **_k: why)
    assert crs.restart(s, path) is True
    monkeypatch.setattr(crs, "PLAN_PATH", "")
    return s, plan_file, path


def test_a_roll_records_the_successor_in_its_plan_once_its_start_check_verified(crs, monkeypatch, tmp_path) -> None:
    _s, plan_file, _path = _rolled(crs, monkeypatch, tmp_path)
    assert _entry(plan_file)["successor"] == {"sessionId": "new-sid", "generation": 4}


@pytest.mark.parametrize("why", [
    "its start check refused it", "the start check never used its record (it is off, or did not run)",
], ids=["refused", "never-ran"])
def test_an_unverified_fresh_launch_is_started_fresh_again_from_the_plan_never_resumed(
        crs, monkeypatch, tmp_path, held, why: str) -> None:
    """The session that was launched took over nothing: resuming it would put an empty conversation on the seat and
    leave the handoff unused."""
    s, plan_file, _path = _rolled(crs, monkeypatch, tmp_path, why=why)
    entry = _entry(plan_file)
    assert "successor" not in entry and entry["launched"] == {"sessionId": "new-sid", "generation": 4}

    held["generation"] = 4  # the launched process had bound the seat
    _reboot_again(tmp_path)
    windows = _from_plan_box(crs, monkeypatch, tmp_path, sid="third-sid")
    assert crs.revive_plan(_from_plan(plan_file)) == 0

    args = _launch_line_args(windows[0])
    assert "--resume" not in args and args[-1] == crs._cont().first_prompt(s["continuation"]["nonce"])
    record = json.loads((tmp_path / "cfg" / "continuations" / "i7" / "expected.json").read_text())
    assert record["generation"] == 4, "the check wants the launch to hold the next generation after this one"
    assert "session new-sid was launched from its handoff and not verified; starting fresh on it again" in _log(tmp_path)
    assert _entry(plan_file)["successor"] == {"sessionId": "third-sid", "generation": 5}


@pytest.mark.parametrize("seatless", [
    {"kind": "ephemeral", "name": None}, {},
], ids=["no-seat", "no-identity"])
def test_a_cat_launch_is_resumed_from_the_plan_and_said_to_have_started_unverified(
        crs, monkeypatch, tmp_path, held, seatless: dict) -> None:
    """No start check runs for it, so it can never verify; it is still the session that did the work since the roll."""
    held.update(seatless) if seatless else held.clear()
    _s, plan_file, path = _rolled(crs, monkeypatch, tmp_path, why="never asked")
    successor = _entry(plan_file)["successor"]
    assert (successor["sessionId"], successor["unverified"]) == ("new-sid", True)

    for reboot in (1, 2):  # the mark survives the resume that the first one records
        _reboot_again(tmp_path)
        windows = _from_plan_box(crs, monkeypatch, tmp_path)
        assert crs.revive_plan(_from_plan(plan_file)) == 0, reboot
        args = _launch_line_args(windows[0])
        assert args[args.index("--resume") + 1] == "new-sid" and path not in windows[0]
    said = _log(tmp_path)
    assert said.count("wren: resuming new-sid (started unverified: no identity/seat)") == 2
    assert said.count("(0 fresh, 0 verified, 1 resumed); started unverified: wren") == 2


def test_an_unverified_launch_with_no_good_handoff_left_resumes_the_old_session_and_says_so(
        crs, monkeypatch, tmp_path, held) -> None:
    _s, plan_file, path = _rolled(crs, monkeypatch, tmp_path, why="its start check refused it")
    Path(path).write_text("changed", encoding="utf-8")
    held["generation"] = 4
    _reboot_again(tmp_path)
    windows = _from_plan_box(crs, monkeypatch, tmp_path, sid="old-sid")
    assert crs.revive_plan(_from_plan(plan_file)) == 0
    args = _launch_line_args(windows[0])
    assert args[args.index("--resume") + 1] == "old-sid"
    said = _log(tmp_path)
    assert "resuming, not fresh: its continuation file changed" in said
    assert "session new-sid was launched from its handoff and not verified" in said


def test_an_unverified_launch_that_is_still_running_is_left_for_the_operator(crs, monkeypatch, tmp_path, held) -> None:
    _s, plan_file, _path = _rolled(crs, monkeypatch, tmp_path, why="its start check refused it")
    held["generation"] = 4
    windows = _from_plan_box(crs, monkeypatch, tmp_path)
    assert crs.revive_plan(_from_plan(plan_file)) == 1
    assert windows == [] and "session new-sid, launched from its handoff and not verified, is still running" in _log(tmp_path)


def test_a_launch_that_never_registers_is_still_counted_as_having_held_the_seat(
        crs, monkeypatch, tmp_path, held) -> None:
    _restart_env(crs, monkeypatch, tmp_path)
    monkeypatch.setattr(crs, "tmux", lambda *_a: None)
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    with pytest.raises(crs.RelaunchStalled):
        crs.restart(s, _accepted(crs, s))
    assert _entry(plan_file)["launched"] == {"sessionId": "", "generation": 4}
    said = _log(tmp_path)
    assert f"claude-restart-sessions --from-plan {plan_file} --only wren" in said and "give it `cat" not in said


def test_a_fresh_session_that_never_took_its_prompt_is_relaunched_through_the_check_not_by_hand(
        crs, monkeypatch, tmp_path, held) -> None:
    _restart_env(crs, monkeypatch, tmp_path)
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    monkeypatch.setattr(crs, "transcript_has", lambda *_a: False)
    assert crs.restart(s, _accepted(crs, s)) is False
    said = _log(tmp_path)
    assert f"exit what runs in %1, then run: claude-restart-sessions --from-plan {plan_file} --only wren" in said
    assert "give it `cat" not in said


def test_an_unverified_launch_that_stalls_points_back_at_the_old_session(crs, monkeypatch, tmp_path, held) -> None:
    """No identity or seat: there is no check to relaunch it through."""
    held.clear()
    _restart_env(crs, monkeypatch, tmp_path)
    monkeypatch.setattr(crs, "tmux", lambda *_a: None)
    s = _session(tmp_path)
    with pytest.raises(crs.RelaunchStalled):
        crs.restart(s, _accepted(crs, s))
    said = _log(tmp_path)
    assert "claude --resume old-sid" in said and "give it `cat" not in said and "--from-plan" not in said


def _installation(crs, monkeypatch, tmp_path, *, plugin: str = "both", nx: str = "has-verb") -> None:
    """An installed conexus plugin and an nx beside a fake nx-hook, as :func:`check_unavailable` reads them."""
    installed = tmp_path / "installed_plugins.json"
    monkeypatch.setattr(crs, "INSTALLED", installed)
    if plugin != "none":
        root = tmp_path / "plugin" / "conexus" / "9.9.9"
        (root / "hooks").mkdir(parents=True)
        verb = "continuation-check" if plugin == "both" else "session-start"
        (root / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"SessionStart": [{"args": [verb]}]}}))
        installed.write_text(json.dumps({"plugins": {"conexus@nexus-plugins": [{"installPath": str(root)}]}}))
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    body = "#!/bin/sh\nexit 0\n" if nx == "has-verb" else (
        "#!/bin/sh\necho \"nx-hook: unknown verb 'continuation-check' -- no hook\" >&2\nexit 0\n")
    for name, text in (("nx", "#!/bin/sh\necho nx, version 9.9.9\n"), ("nx-hook", body)):
        if not (name == "nx-hook" and nx == "no-nx-hook"):
            (bindir / name).write_text(text)
            (bindir / name).chmod(0o755)
    monkeypatch.setenv("NX_RESTART_NX", str(bindir / "nx"))


@pytest.mark.skipif(os.name == "nt", reason="the fake nx-hook is a shell script")
@pytest.mark.parametrize(("plugin", "nx", "why"), [
    ("both", "has-verb", ""),
    ("none", "has-verb", "the conexus plugin is not installed"),
    ("old", "has-verb", "has no continuation-check hook"),
    ("both", "old", "bin/nx) has no continuation-check hook"),
    ("both", "no-nx-hook", "could not be run"),
], ids=["runnable", "no-plugin", "old-plugin", "old-nx", "no-nx-hook"])
def test_whether_the_start_check_can_run_is_read_from_what_is_installed(
        crs, monkeypatch, tmp_path, plugin: str, nx: str, why: str) -> None:
    _installation(crs, monkeypatch, tmp_path, plugin=plugin, nx=nx)
    said = crs.check_unavailable()
    assert (said == "") if not why else (why in said), said


def test_a_fresh_roll_whose_check_cannot_run_is_refused_before_anything_is_asked(
        crs, monkeypatch, tmp_path, capsys) -> None:
    _installation(crs, monkeypatch, tmp_path, plugin="none")
    monkeypatch.setattr(crs, "LAST_RUN", tmp_path / "last.json")
    monkeypatch.setattr(crs, "sessions", lambda: [_session(tmp_path)])
    monkeypatch.setattr(crs, "check_server", lambda found, quiet=False: (("/sock", 1), list(found), ""))
    monkeypatch.setattr(crs, "write_handoffs", lambda *_a, **_k: pytest.fail("a session was asked"))
    monkeypatch.setattr(crs, "tmux", lambda *a: pytest.fail(f"tmux {a}"))
    monkeypatch.setattr(sys, "argv", ["claude-restart-sessions", "--fresh", "--no-update", "--no-ready-check"])
    assert crs.main() == crs.EXIT_REFUSED
    assert "ABORT: cannot start fresh: the conexus plugin is not installed" in _log(tmp_path)


def test_with_an_install_the_check_is_looked_for_after_it_and_before_any_restart(crs, monkeypatch, tmp_path) -> None:
    order: list[str] = []
    monkeypatch.setattr(crs, "_prune_handoffs_at_write", lambda: None)
    monkeypatch.setattr(crs, "write_handoffs", lambda *_a, **_k: {"a": "/a.md"})
    monkeypatch.setattr(crs, "converge", lambda *_a, **_k: order.append("install") or True)
    monkeypatch.setattr(crs, "check_unavailable", lambda: order.append("look") or "the installed nx has no hook")
    monkeypatch.setattr(crs, "run_when_idle", lambda *_a, **_k: pytest.fail("a session was restarted"))
    a = argparse.Namespace(fresh=True, wait=1, handoff_timeout=1, nx="9.9.9", fallback_resume=True,
                           handoffs_only=False, repo=str(tmp_path), endpoint="")
    found = [{"sessionId": "a", "name": "alpha"}]
    assert crs._roll(a, found, found, [], {"idle"}, None) == 2
    assert order == ["install", "look"] and "cannot start fresh: the installed nx has no hook" in _log(tmp_path)


def test_from_plan_resumes_where_the_check_cannot_run(crs, monkeypatch, tmp_path) -> None:
    _s, plan_file, path = _planned(crs, monkeypatch, tmp_path)
    windows = _from_plan_box(crs, monkeypatch, tmp_path, sid="old-sid")
    monkeypatch.setattr(crs, "check_unavailable", lambda: "the conexus plugin is not installed")
    assert crs.revive_plan(_from_plan(plan_file)) == 0
    assert "--resume old-sid" in windows[0] and path not in windows[0]
    assert "resuming, not fresh: the conexus plugin is not installed" in _log(tmp_path)


def test_from_plan_refuses_a_plan_over_a_day_old(crs, monkeypatch, tmp_path) -> None:
    _s, plan_file, _path = _planned(crs, monkeypatch, tmp_path)
    body = json.loads(plan_file.read_text())
    body["created"] -= 25 * 3600
    plan_file.write_text(json.dumps(body))
    setattr_in(monkeypatch, crs, "subprocess.run", lambda *a, **_k: pytest.fail(f"ran {a}"))
    assert crs.revive_plan(_from_plan(plan_file)) == crs.EXIT_REFUSED


def test_an_edit_made_after_the_handoff_was_accepted_gets_no_reboot_record(crs, monkeypatch, tmp_path) -> None:
    """--handoffs-only hashes the file again when it writes the record: what was accepted is what is verified."""
    s, path, got = _accepting(crs, monkeypatch, tmp_path)
    assert got == {"old-sid": path}
    with open(path, "a", encoding="utf-8") as f:
        f.write("one more line\n")
    setattr_in(monkeypatch, crs, "time.time", time.time)
    monkeypatch.setattr(crs, "PLAN_PATH", str(crs.write_plan([dict(s)], ("/sock", 1))))
    assert crs.hold_for_reboot([s], got) == 1
    assert not (tmp_path / "cfg" / "continuations" / "i7" / "expected.json").exists()
    assert "REFUSED: no restart record (the file changed after it was accepted)" in _log(tmp_path)


def test_a_fresh_start_whose_check_verified_is_counted_and_recorded(crs, monkeypatch, tmp_path) -> None:
    """The whole road from started_on to the tally: the used record and the hook's attachment in the new transcript."""
    _restart_env(crs, monkeypatch, tmp_path)
    s = _session(tmp_path)
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    path = _accepted(crs, s)
    crs.arm_continuation(s, path, "")
    directory = tmp_path / "cfg" / "continuations" / "i7"
    os.rename(directory / "expected.json", directory / "consumed-new-sid.json")
    _transcript(tmp_path, "new-sid", [_hook_said(_verified_line(s["continuation"]["nonce"]))])
    monkeypatch.setattr(crs, "transcript_has", lambda *_a: True)
    d = {"sessionId": "new-sid", "pid": 999}

    assert crs.started_on("wren", s, d, path) is True

    assert crs.VERIFIED == {"old-sid"} and crs.verified_tally() == "1 verified"
    assert _entry(plan_file)["successor"]["sessionId"] == "new-sid"


def test_a_refused_record_leaves_no_accepted_hash_in_the_plan_so_the_log_and_the_relaunch_agree(
        crs, monkeypatch, tmp_path) -> None:
    """The plan's hash is what makes --from-plan start fresh: kept after a refusal, "after a reboot it is resumed"
    would be followed by a fresh start."""
    s = _session(tmp_path, pid=os.getpid(), pane="%9", file=str(tmp_path / "s.json"))
    plan_file = crs.write_plan([dict(s)], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    path = _accepted(crs, s)
    crs.record_in_plan(s)
    assert _entry(plan_file)["continuation"]["sha256"]
    _write_fails(crs, monkeypatch)
    fake_clock(crs, monkeypatch)

    assert crs.hold_for_reboot([s], {"old-sid": path}) == 1
    assert "sha256" not in _entry(plan_file)["continuation"]
    assert "after a reboot it is resumed, not started fresh" in _log(tmp_path)

    monkeypatch.setattr(crs, "PLAN_PATH", "")
    monkeypatch.setattr(crs, "last_permission_mode", lambda _sid: "")
    windows = _from_plan_box(crs, monkeypatch, tmp_path, sid="old-sid")
    assert crs.revive_plan(_from_plan(plan_file)) == 0
    args = _launch_line_args(windows[0])
    assert args[args.index("--resume") + 1] == "old-sid"


@pytest.mark.parametrize(("partial", "tally"), [(True, "1 verified (1 partial)"), (False, "1 verified,")],
                         ids=["partial", "whole"])
def test_a_session_shown_only_part_of_its_file_is_counted_apart(crs, monkeypatch, tmp_path, partial, tally) -> None:
    """It is verified for what was shown; whether it read the rest nobody checks."""
    s, plan_file, _path = _planned(crs, monkeypatch, tmp_path)
    body = json.loads(plan_file.read_text())
    if partial:
        body["sessions"][0]["continuation"]["partial"] = True
    plan_file.write_text(json.dumps(body))
    _from_plan_box(crs, monkeypatch, tmp_path)
    assert crs.revive_plan(_from_plan(plan_file)) == 0
    assert f"(1 fresh, {tally}" in _log(tmp_path)
    if partial:
        assert "verified for the part shown" in _log(tmp_path)


@pytest.mark.parametrize("fixes", [True, False], ids=["rewrites", "does-not"])
def test_a_rejected_handoff_is_told_why_once_so_it_can_be_rewritten(crs, monkeypatch, tmp_path, fixes: bool) -> None:
    """Told nothing, the session believes it is done and the restart waits out its whole timeout."""
    notices: list[str] = []

    def told(notice: str, path: str, _write) -> None:
        notices.append(notice)
        if fixes:
            whole = Path(path).read_text(encoding="utf-8").replace(
                "## Locked contracts", "## Active blockers\nnone\n\n## Locked contracts", 1)
            Path(path).write_text(whole, encoding="utf-8")
            os.utime(path, (crs.time.time(), crs.time.time()))

    s, path, got = _accepting(crs, monkeypatch, tmp_path, told=told,
                              body=lambda s: continuation_doc(crs, s, skip=("Active blockers",)))
    assert len(notices) == 1
    assert "its section '## Active blockers' is missing or empty" in notices[0]
    assert path in notices[0] and crs.handoff_marker(s) in notices[0]
    assert (got == {"old-sid": path}) is fixes
    assert f"told wren why, by mail" in _log(tmp_path)


def test_without_the_channel_the_rejection_is_typed_and_never_over_a_draft(crs, monkeypatch, tmp_path) -> None:
    s = _session(tmp_path, pane="%1")
    path = crs.handoff_path(s)
    typed: list[tuple[str, str]] = []
    monkeypatch.setattr(crs, "TMP", tmp_path)
    monkeypatch.setattr(crs, "has_channel", lambda _s: False)
    monkeypatch.setattr(crs, "submit", lambda pane, text, _f: typed.append((pane, text)) or True)
    s["file"] = tmp_path / "s.json"

    monkeypatch.setattr(crs, "pane_has_draft", lambda _p: True)
    assert crs.tell_rejected(s, path, "it has no title", "roll", 60) == ""
    assert typed == [] and "not told" in _log(tmp_path)

    monkeypatch.setattr(crs, "pane_has_draft", lambda _p: False)
    assert crs.tell_rejected(s, path, "it has no title", "roll", 60) == "typed"
    pane, line = typed[0]
    note = Path(line.removeprefix("Do what ").removesuffix(" says"))
    assert pane == "%1" and "it has no title" in note.read_text(encoding="utf-8")


def test_a_file_still_being_written_is_not_accepted(crs, monkeypatch, tmp_path) -> None:
    """Whole, but changed in the last 10 seconds: the session may not have finished with it."""
    asked: list[tuple[Path, str]] = []

    def body(s: dict) -> str:
        asked.append((Path(crs.handoff_path(s)), continuation_doc(crs, s)))
        return asked[0][1]

    def write() -> bool:
        path, text = asked[0]
        path.write_text(text, encoding="utf-8")
        os.utime(path, (4e9, 4e9))  # its last change is never 10 seconds past
        return True

    _s, path, got = _accepting(crs, monkeypatch, tmp_path, body=body, writes=write)
    assert got == {} and Path(path).is_file() and "no handoff at" in _log(tmp_path)


def test_the_plan_holds_the_accepted_hash_before_anything_is_restarted(crs, monkeypatch, tmp_path) -> None:
    plan_file = crs.write_plan([_session(tmp_path, pid=os.getpid(), pane="%9", file=tmp_path / "s.json")], ("/sock", 1))
    monkeypatch.setattr(crs, "PLAN_PATH", str(plan_file))
    _s, path, got = _accepting(crs, monkeypatch, tmp_path)
    assert got == {"old-sid": path}
    planned = json.loads(Path(plan_file).read_text(encoding="utf-8"))["sessions"][0]["continuation"]
    assert (planned["path"], planned["sha256"], planned["identity"]) == (path, crs._cont().file_sha256(path), "i7")


@pytest.mark.parametrize(("handoffs_only", "updated"), [(False, 1), (True, 0)], ids=["a-roll", "handoffs-only"])
def test_handoffs_only_updates_no_plugin(crs, monkeypatch, tmp_path, handoffs_only: bool, updated: int) -> None:
    ran: list[str] = []
    monkeypatch.setattr(crs, "update_plugins", lambda: ran.append("update"))
    monkeypatch.setattr(crs, "_roll", lambda *_a, **_k: 0)
    monkeypatch.setattr(crs, "footprint_report", lambda *_a, **_k: [])
    monkeypatch.setattr(crs, "withdraw_ready_asks", lambda *_a, **_k: 0)
    monkeypatch.setattr(crs, "check_server", lambda found: (("/sock", 1), list(found), ""))
    monkeypatch.setattr(crs, "exit_on_stop_signals", lambda: None)
    monkeypatch.setattr(crs, "LAST_RUN", tmp_path / "last.json")
    plan = crs.write_plan([_session(tmp_path, pid=os.getpid(), pane="%9", file=str(tmp_path / "s.json"))], ("/sock", 1))
    flags = ["--handoffs-only"] if handoffs_only else []
    monkeypatch.setattr(sys, "argv", ["claude-restart-sessions", "--detached", "--plan", str(plan), "--fresh",
                                      "--force", *flags])
    assert crs.main() == 0 and len(ran) == updated


def test_no_tmux_call_from_a_restart_test_can_find_a_server_of_this_machine(crs) -> None:
    """The guard in conftest.py: with it gone, a missed stub types into whatever pane has that number. The socket
    directory is asserted first, so this fails without the guard on a machine that has no tmux server either."""
    sockets = Path(os.environ.get("TMUX_TMPDIR", ""))
    assert sockets.name.startswith("nxt-") and sockets.is_dir() and list(sockets.iterdir()) == []
    assert "TMUX" not in os.environ and "TMUX_PANE" not in os.environ
    if shutil.which("tmux"):
        found = subprocess.run(["tmux", "list-panes", "-a"], capture_output=True, text=True, encoding="utf-8",
                               check=False)
        assert found.returncode != 0 and found.stdout == ""
