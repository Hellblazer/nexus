# SPDX-License-Identifier: AGPL-3.0-or-later
"""The continuation check on a resumed session (nexus-tkk8s.3): a handoff that no restart consumed is applied on
``resume`` after the checks a fresh restart makes plus a transcript check, and reported once when it is not. A fresh
start without a restart nonce only says the file is there.

Real files and real transcript lines in the shapes Claude Code writes; only the Claude process, the token record and
the clock are stood in for, in the hook tests."""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import structlog
from structlog.testing import capture_logs

from nexus import config, hooks
from nexus.daemon.service_registry import service_identity
from nexus.hooks import continuation_verify as leg
from nexus.hooks import session_start_verb
from nexus.hooks.identity_bind import bind_at_session_start
from nexus.identity import continuation as c
from nexus.identity.token_file import TokenFile, identity_dir, read_token_file, token_files
from tests.identity.fake_engine import FakeEngine
from tests.identity.fakes import FakeProcesses

NONCE = "0123456789abcdef0123456789abcdef"
OTHER = "fedcba9876543210fedcba9876543210"
THIRD = "00112233445566778899aabbccddeeff"
NOW = 1_800_000_000.0
#: When the handoff was written, an hour before the resume.
WRITTEN = NOW - 3600
#: Before every handoff file's time: when the writing session named the files it was about to write.
NAMED = 1_000_000_000.0
REPO = Path(__file__).resolve().parents[2]
#: This user's uid as the hook passes it; None on Windows, where a file has none.
OWNER = None if os.name == "nt" else service_identity()


@pytest.fixture
def info_events():
    """The suite filters structlog at WARNING; the hook logs at INFO (into hook.log)."""
    was = structlog.get_config().get("wrapper_class")
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.INFO))
    try:
        yield
    finally:
        structlog.configure(wrapper_class=was)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "continuations"


def document(identity: str, generation: int, nonce: str, expires_at: float, *, complete: bool = True) -> str:
    lines = [*c.header_lines(identity, generation, nonce, expires_at), "", "# Continuation: the work", ""]
    for heading in c.HEADINGS:
        lines += [f"## {heading}", f"- about {heading}", ""]
    if complete:
        lines.append(c.completion_line(identity, nonce))
    return "\n".join(lines) + "\n"


def handoff(root: Path, identity: str = "i5", *, generation: int = 3, nonce: str = NONCE, written: float = WRITTEN,
            expires_at: float = NOW + 3600, text: str | None = None) -> Path:
    """A header-only handoff, as ``/conexus:continuation`` leaves one: no restart record."""
    path = c.continuation_path(root, identity, nonce)
    c.ensure_dir(path.parent)
    path.write_text(document(identity, generation, nonce, expires_at) if text is None else text, encoding="utf-8")
    os.utime(path, (written, written))
    return path


def recorded(root: Path, identity: str = "i5", *, generation: int = 3, nonce: str = NONCE, written: float = WRITTEN,
             expires_at: float = NOW + 3600) -> Path:
    """A handoff with the pending record a restart writes for it."""
    path = handoff(root, identity, generation=generation, nonce=nonce, written=written, expires_at=expires_at)
    c.write_record(root, c.new_record(identity=identity, generation=generation, nonce=nonce, path=path,
                                      expires_at=expires_at, written_at=written, old_session_id="old-sid"))
    return path


# transcript rows, in the shapes of the three sessions resumed on 2026-12-27 -----------------------


def _at(when: float) -> str:
    return datetime.fromtimestamp(when, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _user(when: float, content, *, origin: str | None = None, meta: bool = False, **extra) -> dict:
    row = {"type": "user", "isSidechain": False, "timestamp": _at(when), "userType": "external",
           "message": {"role": "user", "content": content}, **extra}
    if origin is not None:
        row["origin"] = {"kind": origin}
    if meta:
        row["isMeta"] = True
    return row


def human(when: float, text: str, source: str = "typed") -> dict:
    return _user(when, text, origin="human", promptSource=source)


def peer(when: float) -> dict:
    return _user(when, "a message from another session: rebase before you push", origin="peer", meta=True,
                 promptSource="system")


def channel(when: float) -> dict:
    return _user(when, '<channel source="plugin:conexus:nexus">wake</channel>', origin="channel", meta=True,
                 promptSource="system")


def queued(when: float, text: str, origin: str = "human", mode: str = "prompt") -> dict:
    return {"type": "attachment", "isSidechain": False, "timestamp": _at(when),
            "attachment": {"type": "queued_command", "commandMode": mode, "origin": {"kind": origin}, "prompt": text}}


def harness_rows(when: float) -> list[dict]:
    """What the harness writes as a user row without anybody typing a prompt."""
    return [
        _user(when, [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]),
        _user(when, "<system-reminder>\n<total_tokens>1</total_tokens>\n</system-reminder>", meta=True),
        _user(when, "<task-notification>\n<task-id>x</task-id>", origin="task-notification", promptSource="system"),
        _user(when, "This session is being continued from a previous conversation.", isCompactSummary=True),
        _user(when, "<command-name>/clear</command-name>"),
        _user(when, "<local-command-stdout></local-command-stdout>"),
        _user(when, [{"type": "text", "text": "[Request interrupted by user]"}]),
        {**human(when, "a subagent's prompt"), "isSidechain": True},
        queued(when, "<task-notification>", origin="task-notification", mode="task-notification"),
        queued(when, "from a peer", origin="peer"),
        {"type": "assistant", "timestamp": _at(when), "message": {"role": "assistant", "content": []}},
    ]


def named_by_tool(when: float = NAMED, *nonces: str) -> dict:
    """A tool call naming handoff files: in a transcript before a file's time, the sign that this session wrote it."""
    paths = " ".join(f"/cfg/continuations/i5/{nonce}.md" for nonce in nonces or (NONCE, OTHER, THIRD))
    return {"type": "assistant", "isSidechain": False, "timestamp": _at(when), "message": {
        "role": "assistant", "content": [{"type": "tool_use", "id": "t0", "name": "Write", "input": {"file_path": paths}}]}}


def transcript(tmp_path: Path, *rows: dict, name: str = "t.jsonl", writer: bool = True) -> Path:
    path = tmp_path / name
    rows = (named_by_tool(), *rows) if writer else rows
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def quiet(tmp_path: Path) -> Path:
    """A transcript that took a prompt before the handoff was written and only mail after it."""
    return transcript(tmp_path, human(WRITTEN - 60, "/conexus:continuation please"), peer(WRITTEN + 10),
                      channel(WRITTEN + 20), name="quiet.jsonl")


def resume(root: Path, transcript_path: Path | None, *, identity: str = "i5", generation: int = 4,
           sid: str = "sid-a", now: float = NOW) -> c.ResumeResult:
    return c.check_resume(root, identity=identity, generation=generation, session_id=sid,
                          transcript_path=None if transcript_path is None else str(transcript_path), now=now,
                          owner=OWNER)


def files(root: Path, identity: str = "i5") -> set[str]:
    return {p.name for p in (root / identity).iterdir()}


def receipts(root: Path, identity: str = "i5") -> set[str]:
    return {name for name in files(root, identity) if name.startswith("consumed-")}


def markers(root: Path, identity: str = "i5") -> set[str]:
    return {name for name in files(root, identity) if name.startswith("unused-")}


# applied -------------------------------------------------------------------------------------


@pytest.mark.parametrize(("identity", "generation"), [("i69", 33), ("i3", 37), ("i4", 36)],
                         ids=["qwen-stack", "nexus-a", "nexus-b"])
def test_a_header_only_handoff_is_applied_once_on_resume(root: Path, tmp_path: Path, identity: str, generation: int) -> None:
    path = handoff(root, identity, generation=generation)
    seen = transcript(tmp_path, human(WRITTEN - 500, "write the continuation"), *harness_rows(WRITTEN + 5),
                      peer(WRITTEN + 10), channel(WRITTEN + 20), queued(WRITTEN + 30, "peer mail", origin="channel"))
    got = resume(root, seen, identity=identity, generation=generation + 1)
    assert got.said is not None, got
    assert got.said.splitlines()[0] == (
        f"continuation verified on resume: {path} nonce {NONCE} identity {identity} generation {generation} -> "
        f"{generation + 1} (checked against its header; no restart record)")
    assert got.said.splitlines()[1] == (
        f"written {c.local_time(WRITTEN)}; where your transcript after that differs, the transcript is right.")
    assert got.said.endswith("\n\n" + path.read_text(encoding="utf-8"))
    assert got.verified == NONCE and got.unused == ()
    assert receipts(root, identity) == {f"consumed-sid-a-{NONCE}.json"}
    receipt = json.loads((root / identity / f"consumed-sid-a-{NONCE}.json").read_text(encoding="utf-8"))
    assert receipt["session_id"] == "sid-a" and receipt["nonce"] == NONCE and receipt["via"] == "resume"
    assert receipt["sha256"] == c.file_sha256(path) and receipt["identity"] == identity
    assert c.verified(root, identity, "sid-a", NONCE)
    assert resume(root, seen, identity=identity, generation=generation + 2) == c.ResumeResult()


def test_a_pending_record_is_verified_against_it_and_becomes_the_receipt(root: Path, tmp_path: Path) -> None:
    path = recorded(root)
    got = resume(root, quiet(tmp_path))
    assert got.said.splitlines()[0] == (
        f"continuation verified on resume: {path} nonce {NONCE} identity i5 generation 3 -> 4")
    assert c.PENDING not in files(root) and receipts(root) == {f"consumed-sid-a-{NONCE}.json"}
    found, record = c.used_record(root, NONCE)
    assert c.consumed_by(found) == "sid-a" and record["session_id"] == "sid-a" and record["old_session_id"] == "old-sid"


def test_a_resume_consumed_handoff_is_read_as_consumed_by_a_reboot_plan(root: Path, tmp_path: Path) -> None:
    path = recorded(root)
    entry = {"sessionId": "old-sid", "nx_seat": "wren", "handoff_prompts": 1,
             "continuation": {"identity": "i5", "generation": 3, "nonce": NONCE, "path": str(path),
                              "sha256": c.file_sha256(path)}}
    resume(root, quiet(tmp_path), sid="4f8a2b1c-0000-4000-8000-0123456789ab")
    assert c.reboot_action(entry, root, now=NOW, plan_created=WRITTEN, prompts_now=1) == (
        "consumed", "4f8a2b1c-0000-4000-8000-0123456789ab")


def test_a_later_start_on_the_consumed_nonce_is_refused_naming_the_session(root: Path, tmp_path: Path) -> None:
    recorded(root)
    resume(root, quiet(tmp_path))
    said = c.check_start(root, identity="i5", generation=4, session_id="x", now=NOW,
                         launch_args=f"claude -- {c.first_prompt(NONCE)}")
    assert said.startswith("continuation REFUSED (already used: session sid-a verified nonce")


def test_a_session_that_verified_an_older_handoff_gets_the_next_one_and_keeps_both_receipts(
        root: Path, tmp_path: Path) -> None:
    """The three sessions resumed on 12-27 had verified a restart on 12-25, so consumed-<their id>.json existed."""
    recorded(root, nonce=OTHER, generation=1, written=WRITTEN - 7200)
    assert c.check_start(root, identity="i5", generation=2, session_id="sid-a", now=NOW,
                         launch_args=f"claude -- {c.first_prompt(OTHER)}").startswith("continuation verified: ")
    handoff(root)
    got = resume(root, quiet(tmp_path))
    assert got.verified == NONCE and got.unused == ()
    assert "not used" not in got.said
    assert receipts(root) == {"consumed-sid-a.json", f"consumed-sid-a-{NONCE}.json"}
    assert c.used_record(root, NONCE) is not None and c.used_record(root, OTHER) is not None
    assert c.verified(root, "i5", "sid-a", NONCE) and c.verified(root, "i5", "sid-a", OTHER)


def test_older_unconsumed_handoffs_are_named_once_when_the_newest_is_applied(root: Path, tmp_path: Path) -> None:
    older = handoff(root, nonce=OTHER, written=WRITTEN - 100)
    path = handoff(root)
    got = resume(root, quiet(tmp_path))
    assert got.verified == NONCE and got.unused == ((OTHER, "another handoff was applied instead"),)
    note = got.said.splitlines()[2]
    assert note.startswith(f"continuation not used: {older}, written ") and "another handoff" in note
    assert str(path) not in note
    assert markers(root) == {f"unused-{OTHER}.json"}
    assert resume(root, quiet(tmp_path), generation=4) == c.ResumeResult()


def test_a_long_handoff_and_the_note_about_older_files_fit_in_what_a_hook_may_add(root: Path, tmp_path: Path) -> None:
    for index in range(8):
        handoff(root, nonce=f"{index:032x}", written=WRITTEN - 100 - index)
    text = document("i5", 3, NONCE, NOW + 3600).replace("- about Where state lives",
                                                        "- about Where state lives\n" + "y" * 12_000)
    handoff(root, text=text)
    got = resume(root, quiet(tmp_path))
    assert c.context_chars(got.said) <= c.CONTEXT_CAP and "characters shown" in got.said
    assert "and 3 more" in got.said and len(markers(root)) == 8


# the transcript rule ---------------------------------------------------------------------------


@pytest.mark.parametrize(("rows", "count"), [
    ([human(WRITTEN + 5, "carry on")], "1 prompt"),
    ([human(WRITTEN + 5, "carry on"), human(WRITTEN + 9, "and push", "suggestion_accepted")], "2 prompts"),
    ([queued(WRITTEN + 5, "typed while it was busy")], "1 prompt"),
    ([human(WRITTEN + 5, "typed while busy", "queued"), queued(WRITTEN + 6, "typed while busy")], "1 prompt"),
    ([_user(WRITTEN + 5, "<bash-input>git status</bash-input>")], "1 prompt"),
    ([_user(WRITTEN + 5, "an older Claude Code row without an origin")], "1 prompt"),
    ([_user(WRITTEN + 5, [{"type": "text", "text": "look at this"}, {"type": "image"}], origin="human")], "1 prompt"),
], ids=["typed", "two", "queued-attachment", "queued-recorded-twice", "bash-input", "no-origin", "with-image"])
def test_a_prompt_after_the_handoff_was_written_means_it_is_not_applied(
        root: Path, tmp_path: Path, rows: list[dict], count: str) -> None:
    path = handoff(root)
    seen = transcript(tmp_path, *rows)
    got = resume(root, seen)
    assert got.said.startswith(f"continuation not used: {path}, written "), got
    assert got.said.endswith(f": the session took {count} after it was written") and "\n" not in got.said
    assert got.unused == ((NONCE, f"the session took {count} after it was written"),) and got.verified == ""
    assert markers(root) == {f"unused-{NONCE}.json"} and receipts(root) == set()
    assert resume(root, seen) == c.ResumeResult()


def test_a_prompt_that_names_the_file_read_it_so_the_receipt_is_silent(root: Path, tmp_path: Path) -> None:
    path = handoff(root)
    seen = transcript(tmp_path, human(WRITTEN + 5, f"cat {path}"), human(WRITTEN + 90, "go on"))
    got = resume(root, seen)
    assert got.said is None and got.unused == ()
    assert receipts(root) == {f"consumed-sid-a-{NONCE}.json"} and markers(root) == set()
    assert resume(root, seen, generation=5) == c.ResumeResult()


def test_an_older_file_behind_a_read_one_is_still_named_once(root: Path, tmp_path: Path) -> None:
    older = handoff(root, nonce=OTHER, written=WRITTEN - 100)
    path = handoff(root)
    got = resume(root, transcript(tmp_path, human(WRITTEN + 5, f"cat {path}")))
    assert got.said.startswith(f"continuation not used: {older}, written ") and "\n" not in got.said
    assert [n for n, _ in got.unused] == [OTHER] and receipts(root) == {f"consumed-sid-a-{NONCE}.json"}


@pytest.mark.parametrize("missing", ["none", "gone"])
def test_a_transcript_that_cannot_be_read_applies_nothing_and_marks_nothing(
        root: Path, tmp_path: Path, missing: str) -> None:
    path = handoff(root)
    got = resume(root, None if missing == "none" else tmp_path / "gone.jsonl")
    assert got.said.startswith(f"continuation not used: {path}, written ")
    assert "transcript" in got.said and "about Where state lives" not in got.said
    assert markers(root) == set() and receipts(root) == set()


# the rules a fresh restart applies -------------------------------------------------------------


@pytest.mark.parametrize(("kwargs", "generation", "why"), [
    ({"expires_at": NOW}, 4, "expired"),
    ({}, 5, "generation: expected 4, this session holds 5"),
    ({"text": document("i5", 3, NONCE, NOW + 3600, complete=False)}, 4, "HANDOFF-COMPLETE"),
    ({"text": document("i9", 3, NONCE, NOW + 3600)}, 4, "HANDOFF-COMPLETE"),
    ({"text": document("i5", 3, NONCE, NOW + 3600).replace("Continuation-Identity: i5", "Continuation-Identity: i9")},
     4, "Continuation-Identity"),
    ({"text": document("i5", 3, NONCE, NOW + 3600).replace("Generation: 3", "Generation: three")}, 4, "generation"),
], ids=["expired", "two-generations-on", "incomplete", "other-marker", "other-header", "generation-not-a-number"])
def test_a_handoff_that_fails_a_header_rule_is_reported_once_with_the_reason(
        root: Path, tmp_path: Path, kwargs: dict, generation: int, why: str) -> None:
    path = handoff(root, **kwargs)
    got = resume(root, quiet(tmp_path), generation=generation)
    assert got.said.startswith(f"continuation not used: {path}, written ") and why in got.said, got.said
    assert "about Where state lives" not in got.said
    assert markers(root) == {f"unused-{NONCE}.json"} and receipts(root) == set()
    assert resume(root, quiet(tmp_path), generation=generation) == c.ResumeResult()


def test_the_process_that_wrote_it_is_told_nothing_and_the_file_waits(root: Path, tmp_path: Path) -> None:
    """A ``/resume`` inside one process keeps its generation: nothing was restarted, so nothing is decided."""
    handoff(root)
    assert resume(root, quiet(tmp_path), generation=3) == c.ResumeResult()
    assert markers(root) == set() and receipts(root) == set()
    assert resume(root, quiet(tmp_path), generation=4).verified == NONCE


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_a_symlink_is_not_a_handoff(root: Path, tmp_path: Path) -> None:
    real = handoff(root, "i9")
    link = c.continuation_path(root, "i5", NONCE)
    c.ensure_dir(link.parent)
    link.symlink_to(real)
    assert resume(root, quiet(tmp_path)) == c.ResumeResult()
    assert files(root) == {f"{NONCE}.md"}


@pytest.mark.skipif(os.name == "nt", reason="a file has no uid on Windows")
def test_a_file_another_user_owns_is_not_a_handoff(root: Path, tmp_path: Path) -> None:
    handoff(root)
    stranger = str(int(OWNER) + 1)
    assert not c.awaiting(root, owner=stranger, now=NOW)
    assert c.report_fresh(root, identity="i5", now=NOW, owner=stranger) is None
    assert c.check_resume(root, identity="i5", generation=4, session_id="sid-a", now=NOW, owner=stranger,
                          transcript_path=str(quiet(tmp_path))) == c.ResumeResult()
    assert files(root) == {f"{NONCE}.md"}


def test_a_file_in_another_identitys_directory_is_left_alone(root: Path, tmp_path: Path) -> None:
    handoff(root, "i9")
    c.ensure_dir(root / "i5")
    assert resume(root, quiet(tmp_path)) == c.ResumeResult()
    assert files(root, "i9") == {f"{NONCE}.md"}


def test_a_newer_header_only_handoff_supersedes_an_older_pending_record(root: Path, tmp_path: Path) -> None:
    older = recorded(root)
    newer = handoff(root, nonce=OTHER, written=WRITTEN + 1)
    got = resume(root, quiet(tmp_path))
    assert got.verified == OTHER and got.said.splitlines()[0].startswith(f"continuation verified on resume: {newer} ")
    assert got.said.splitlines()[2].startswith(f"continuation not used: {older}, written ")
    assert receipts(root) == {f"consumed-sid-a-{OTHER}.json"} and markers(root) == {f"unused-{NONCE}.json"}


def test_a_newer_file_that_fails_gives_way_to_the_pending_record_and_is_named(root: Path, tmp_path: Path) -> None:
    path = recorded(root)
    half = handoff(root, nonce=OTHER, written=WRITTEN + 1, text="half written")
    got = resume(root, quiet(tmp_path))
    assert got.verified == NONCE and got.said.splitlines()[0].startswith(f"continuation verified on resume: {path} ")
    note = got.said.splitlines()[2]
    assert note.startswith(f"continuation not used: {half}, written ") and "HANDOFF-COMPLETE" in note
    assert [n for n, _why in got.unused] == [OTHER]


def _expired_record(root: Path) -> Path:
    return recorded(root, expires_at=NOW)


def _changed_record(root: Path) -> Path:
    path = recorded(root)
    with path.open("a", encoding="utf-8") as fh:
        fh.write("- push to main\n")
    os.utime(path, (WRITTEN, WRITTEN))
    return path


def _expired_header(root: Path) -> Path:
    return handoff(root, expires_at=NOW)


@pytest.mark.parametrize(("newer", "why"), [
    (_expired_record, "expired: the record"),
    (_changed_record, "changed after the restart recorded it"),
    (_expired_header, "expired: its header"),
], ids=["record-expired", "record-file-changed", "header-expired"])
def test_a_complete_newer_handoff_that_is_rejected_applies_nothing_older(
        root: Path, tmp_path: Path, newer, why: str) -> None:
    """The older file is superseded by the newer one, whatever became of it."""
    older = handoff(root, nonce=OTHER, written=WRITTEN - 100)
    path = newer(root)
    seen = transcript(tmp_path, peer(WRITTEN + 10))
    got = resume(root, seen)
    assert got.verified == "" and "about Where state lives" not in got.said and "push to main" not in got.said
    assert got.said.startswith(f"continuation not used: {path}, written ") and why in got.said, got.said
    assert f"also not used, older: {older}, written " in got.said and "\n" not in got.said
    assert markers(root) == {f"unused-{NONCE}.json", f"unused-{OTHER}.json"} and receipts(root) == set()
    assert resume(root, seen) == c.ResumeResult()


def test_a_prompt_after_a_pending_record_was_written_stops_it(root: Path, tmp_path: Path) -> None:
    recorded(root)
    got = resume(root, transcript(tmp_path, human(WRITTEN + 5, "one more thing")))
    assert got.said.endswith(": the session took 1 prompt after it was written")


def test_an_expired_record_does_not_hide_a_later_handoff(root: Path, tmp_path: Path) -> None:
    stale = recorded(root, nonce=OTHER, written=WRITTEN - 7200, expires_at=NOW - 60)
    handoff(root)
    got = resume(root, quiet(tmp_path))
    assert got.verified == NONCE and str(stale) in got.said.splitlines()[2]
    assert markers(root) == {f"unused-{OTHER}.json"}


def test_the_old_markers_are_pruned_with_the_files(root: Path, tmp_path: Path) -> None:
    handoff(root, expires_at=NOW)
    resume(root, quiet(tmp_path))
    marker = root / "i5" / f"unused-{NONCE}.json"
    os.utime(marker, (NOW, NOW))
    assert marker in c.prune(root, now=NOW + c.KEEP_S + 1)


def test_something_awaits_only_while_a_handoff_is_neither_used_nor_reported(root: Path, tmp_path: Path) -> None:
    assert not c.awaiting(root, owner=OWNER, now=NOW)
    handoff(root)
    assert c.awaiting(root, owner=OWNER, now=NOW)
    resume(root, quiet(tmp_path), generation=9)
    assert not c.awaiting(root, owner=OWNER, now=NOW)
    recorded(root, nonce=OTHER)
    assert c.awaiting(root, owner=OWNER, now=NOW)
    resume(root, quiet(tmp_path))
    assert not c.awaiting(root, owner=OWNER, now=NOW)


# a fresh start without a restart nonce --------------------------------------------------------


def test_a_fresh_start_is_told_of_a_handoff_once_and_decides_nothing(root: Path, tmp_path: Path) -> None:
    """Write, /clear, cat the file, work on, restart the seat by hand: the fresh process has no transcript to show the
    file was read, so it only says the file is there."""
    path = handoff(root)
    before = files(root)
    said = c.report_fresh(root, identity="i5", now=NOW, owner=OWNER)
    assert said.startswith(f"a handoff for i5 is at {path}, written ")
    assert said.endswith("; not applied: a fresh start cannot tell whether it was already read")
    assert "about Where state lives" not in said and "\n" not in said
    assert files(root) == before | {f"told-{NONCE}.json"}
    assert c.report_fresh(root, identity="i5", now=NOW, owner=OWNER) is None
    assert resume(root, quiet(tmp_path)).verified == NONCE, "the marker silences the fresh-start line only"


@pytest.mark.parametrize("kwargs", [{"expires_at": NOW}, {"text": "half written"}], ids=["expired", "incomplete"])
def test_a_fresh_start_is_not_told_of_a_file_no_check_would_take(root: Path, kwargs: dict) -> None:
    handoff(root, **kwargs)
    assert c.report_fresh(root, identity="i5", now=NOW, owner=OWNER) is None
    assert c.report_fresh(root, identity="i9", now=NOW, owner=OWNER) is None


def test_a_fresh_start_names_the_newest_handoff(root: Path) -> None:
    recorded(root)
    newer = handoff(root, nonce=OTHER, written=WRITTEN + 1)
    assert str(newer) in c.report_fresh(root, identity="i5", now=NOW, owner=OWNER)


# who wrote it and who read it -------------------------------------------------------------------


def test_a_session_that_did_not_write_the_handoff_is_not_given_it(root: Path, tmp_path: Path) -> None:
    """An older session of the same identity: nothing in its transcript named the file before it was written."""
    path = handoff(root)
    older = transcript(tmp_path, human(WRITTEN - 9000, "last week's work"), name="older.jsonl", writer=False)
    got = resume(root, older, sid="sid-old")
    assert got.said.startswith(f"continuation not used: {path}, written ") and "did not write it" in got.said, got.said
    assert "about Where state lives" not in got.said and got.verified == "" and got.unused == ()
    assert "cat it if this session is meant to take over" in got.said
    assert markers(root) == set() and receipts(root) == set()
    assert f"told-{NONCE}-sid-old.json" in files(root)
    assert resume(root, older, sid="sid-old", generation=5) == c.ResumeResult(), "told once"
    assert "did not write it" in resume(root, older, sid="sid-other").said, "another session is told once too"
    assert resume(root, quiet(tmp_path)).verified == NONCE, "the file waits for the session that wrote it"


def test_a_session_that_names_the_file_only_after_it_was_written_did_not_write_it(root: Path, tmp_path: Path) -> None:
    handoff(root)
    seen = transcript(tmp_path, named_by_tool(WRITTEN + 5), writer=False)
    got = resume(root, seen)
    assert "did not write it" in got.said and receipts(root) == set()


def test_the_session_a_restart_record_names_needs_no_transcript_evidence(root: Path, tmp_path: Path) -> None:
    recorded(root)
    seen = transcript(tmp_path, peer(WRITTEN + 10), writer=False)
    assert resume(root, seen, sid="old-sid").verified == NONCE


@pytest.mark.parametrize("newer", [_expired_record, _changed_record, _expired_header],
                         ids=["record-expired", "record-file-changed", "header-expired"])
def test_another_session_hearing_of_a_rejected_handoff_leaves_it_to_be_told_to_its_writer(
        root: Path, tmp_path: Path, newer) -> None:
    newer(root)
    other = transcript(tmp_path, peer(WRITTEN + 10), name="older.jsonl", writer=False)
    got = resume(root, other, sid="sid-other")
    assert got.said.startswith("continuation not used: ") and got.verified == "" and got.unused == ()
    assert resume(root, other, sid="sid-other") == c.ResumeResult(), "told once"
    assert markers(root) == set()
    writer = resume(root, transcript(tmp_path, peer(WRITTEN + 10)))
    assert writer.said.startswith("continuation not used: ") and markers(root) == {f"unused-{NONCE}.json"}


def test_the_per_session_markers_are_pruned_with_the_files(root: Path, tmp_path: Path) -> None:
    handoff(root)
    resume(root, transcript(tmp_path, writer=False), sid="4f8a2b1c-0000-4000-8000-0123456789ab")
    marker = root / "i5" / f"told-{NONCE}-4f8a2b1c-0000-4000-8000-0123456789ab.json"
    os.utime(marker, (NOW, NOW))
    assert marker in c.prune(root, now=NOW + c.KEEP_S + 1)


def _cleared(tmp_path: Path, *rows: dict) -> Path:
    """The transcript Claude Code starts at ``/clear``, in the same project directory."""
    path = transcript(tmp_path, _user(WRITTEN + 30, "<command-name>/clear</command-name>"),
                      _user(WRITTEN + 30, "<local-command-stdout></local-command-stdout>"), *rows,
                      name="0b0e6f1a-after-clear.jsonl", writer=False)
    os.utime(path, (WRITTEN + 90, WRITTEN + 90))  # the tests' clock, not this machine's
    return path


def test_a_handoff_read_by_cat_in_the_session_after_clear_is_not_given_to_the_one_before(
        root: Path, tmp_path: Path) -> None:
    path = handoff(root)
    writer = quiet(tmp_path)
    _cleared(tmp_path, human(WRITTEN + 60, f"cat {path}"), human(WRITTEN + 90, "go on"))
    got = resume(root, writer)
    assert got == c.ResumeResult()
    assert receipts(root) == {f"consumed-0b0e6f1a-after-clear-{NONCE}.json"} and markers(root) == set()
    assert c.used_record(root, NONCE)[1]["session_id"] == "0b0e6f1a-after-clear"


@pytest.mark.parametrize("prompt", [
    "cat {path}", "!cat {path}", "<bash-input>cat {path}</bash-input>", "  {path}\n", 'cat "{path}"',
    "cat {path}\nand carry on", "cat /Users/you name/continuations/i5/{name}",
    "C:\\Users\\you name\\continuations\\i5\\{name}",
], ids=["cat", "bang-cat", "bash-input", "path-alone", "quoted", "cat-then-more", "cat-spaced", "path-spaced"])
def test_a_cat_of_the_file_in_another_transcript_consumes_it(root: Path, tmp_path: Path, prompt: str) -> None:
    path = handoff(root)
    writer = quiet(tmp_path)
    _cleared(tmp_path, _user(WRITTEN + 60, prompt.format(path=path, name=path.name), origin="human"))
    assert resume(root, writer) == c.ResumeResult()
    assert receipts(root) == {f"consumed-0b0e6f1a-after-clear-{NONCE}.json"}


@pytest.mark.parametrize("prompt", [
    "review the handoff at {path}", "did you cat {path}?", "the other session wrote {path}, leave it alone",
    "/review {path}",
], ids=["review", "question", "mention", "slash-command"])
def test_a_prompt_that_only_mentions_the_file_in_another_transcript_consumes_nothing(
        root: Path, tmp_path: Path, prompt: str) -> None:
    path = recorded(root)
    writer = quiet(tmp_path)
    _cleared(tmp_path, human(WRITTEN + 60, prompt.format(path=path)))
    assert resume(root, writer, generation=3) == c.ResumeResult()
    assert receipts(root) == set() and c.PENDING in files(root)
    entry = {"sessionId": "old-sid", "nx_seat": "wren", "handoff_prompts": 1,
             "continuation": {"identity": "i5", "generation": 3, "nonce": NONCE, "path": str(path),
                              "sha256": c.file_sha256(path)}}
    assert c.reboot_action(entry, root, now=NOW, plan_created=WRITTEN, prompts_now=1) == ("fresh", "")
    assert resume(root, writer).verified == NONCE


def test_a_restarts_first_prompt_naming_a_long_file_is_no_read(root: Path, tmp_path: Path) -> None:
    """A restart on a long handoff names the file in its first prompt. A start that was REFUSED read nothing."""
    path = handoff(root)
    writer = quiet(tmp_path)
    _cleared(tmp_path, human(WRITTEN + 60, c.first_prompt(NONCE, str(path))))
    assert resume(root, writer).verified == NONCE


def test_mail_that_names_the_file_in_another_transcript_is_no_read(root: Path, tmp_path: Path) -> None:
    path = handoff(root)
    writer = quiet(tmp_path)
    mail = {**peer(WRITTEN + 60), "message": {"role": "user", "content": f"see {path}"}}
    _cleared(tmp_path, mail)
    assert resume(root, writer).verified == NONCE


def test_a_file_older_than_the_last_consumed_handoff_is_retired_without_being_named(root: Path, tmp_path: Path) -> None:
    """A restart wave wrote two files and recorded one: the other is superseded, not unread news."""
    duplicate = handoff(root, nonce=OTHER, written=WRITTEN - 10)
    recorded(root)
    assert c.check_start(root, identity="i5", generation=4, session_id="sid-new", now=NOW,
                         launch_args=f"claude -- {c.first_prompt(NONCE)}").startswith("continuation verified: ")
    assert not c.awaiting(root, owner=OWNER, now=NOW)
    assert c.report_fresh(root, identity="i5", now=NOW, owner=OWNER) is None
    got = resume(root, quiet(tmp_path))
    assert got.said is None and duplicate.exists()
    assert markers(root) == {f"unused-{OTHER}.json"}


def test_an_expired_handoff_and_a_directory_that_is_no_identity_make_nobody_wait(root: Path) -> None:
    handoff(root, "i9", expires_at=NOW)
    recorded(root, "i8", nonce=OTHER, expires_at=NOW)
    handoff(root, "session-4f8a2b1c", nonce=THIRD)
    handoff(root, "unbound", nonce=THIRD)
    assert not c.awaiting(root, owner=OWNER, now=NOW)
    handoff(root, "i5")
    assert c.awaiting(root, owner=OWNER, now=NOW)


@pytest.mark.skipif(os.name == "nt", reason="a file has no uid on Windows")
def test_another_users_restart_record_is_not_acted_on(root: Path, tmp_path: Path) -> None:
    recorded(root)
    got = c.check_resume(root, identity="i5", generation=4, session_id="sid-a", now=NOW, owner=str(int(OWNER) + 1),
                         transcript_path=str(quiet(tmp_path)))
    assert got == c.ResumeResult() and c.PENDING in files(root)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_a_recorded_file_that_is_a_symlink_is_not_acted_on(root: Path, tmp_path: Path) -> None:
    path = recorded(root)
    elsewhere = tmp_path / "elsewhere.md"
    path.rename(elsewhere)
    path.symlink_to(elsewhere)
    assert resume(root, quiet(tmp_path)) == c.ResumeResult()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_a_symlinked_restart_record_is_ignored(root: Path, tmp_path: Path) -> None:
    recorded(root)
    elsewhere = tmp_path / "expected.json"
    (root / "i5" / c.PENDING).rename(elsewhere)
    (root / "i5" / c.PENDING).symlink_to(elsewhere)
    got = resume(root, quiet(tmp_path))
    assert got.said.splitlines()[0].endswith("(checked against its header; no restart record)")


def test_a_receipt_that_cannot_be_written_spends_nothing(root: Path, tmp_path: Path, monkeypatch) -> None:
    recorded(root)
    write = c._write_json

    def full_disk(path: Path, body) -> None:
        if path.name.startswith("consumed-"):
            raise OSError("no space")
        write(path, body)

    with monkeypatch.context() as disk:
        disk.setattr(c, "_write_json", full_disk)
        got = resume(root, quiet(tmp_path))
    assert "receipt could not be written" in got.said and "about Where state lives" not in got.said
    assert c.PENDING in files(root) and receipts(root) == set() and markers(root) == set()
    assert resume(root, quiet(tmp_path)).verified == NONCE


# the hook --------------------------------------------------------------------------------------


@pytest.fixture
def hooked(monkeypatch, tmp_path: Path) -> Path:
    """The configured continuations root, and a Claude process that holds i5 at generation 4 for session sid-a."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
    for name in (c.CHECK_ENV, "NX_SESSION_ID", "NX_IDENTITY_TOKEN", "NX_IDENTITY_BIND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(leg, "_token_record", lambda: token("sid-a"))
    monkeypatch.setattr(leg, "_launch_args", lambda: "claude -n wren")
    return c.continuations_root(config.nexus_config_dir())


def token(session_id: str, *, identity: str = "i5", generation: int = 4) -> TokenFile:
    return TokenFile(identity=identity, generation=generation, token=None, expires_at=None, session_id=session_id,
                     pid=1, started_at=1, proc_start=None, session_ids=(session_id,))


def live(root: Path, *, identity: str = "i5", nonce: str = NONCE) -> Path:
    """A header-only handoff good by the real clock, which the hook reads."""
    return handoff(root, identity, nonce=nonce, written=1_700_000_000.0, expires_at=4_000_000_000.0)


def mail_only(tmp_path: Path) -> Path:
    """For a :func:`live` file: a prompt long before it was written and only mail after it."""
    return transcript(tmp_path, human(1_500_000_000.0, "earlier"), peer(1_750_000_000.0), name="mail.jsonl")


def said_at(source: str, transcript_path: Path | None = None, sid: str = "sid-a") -> str | None:
    payload = {"source": source, "session_id": sid}
    if transcript_path is not None:
        payload["transcript_path"] = str(transcript_path)
    return leg.continuation_context(payload)


def test_with_the_check_off_a_resume_reads_writes_says_and_logs_nothing(
        hooked, tmp_path: Path, monkeypatch, info_events) -> None:
    live(hooked)
    before = files(hooked)
    with monkeypatch.context() as off:
        off.setattr(c, "awaiting", lambda _root, **_kw: pytest.fail("read the directory with the check off"))
        off.setattr(leg, "_token_record", lambda: pytest.fail("waited for a bind with the check off"))
        with capture_logs() as logs:
            assert said_at("resume", mail_only(tmp_path)) is None and said_at("startup") is None
    assert logs == [] and files(hooked) == before
    monkeypatch.setenv(c.CHECK_ENV, "1")
    assert said_at("resume", mail_only(tmp_path)).startswith("continuation verified on resume: ")


def test_the_setting_turns_it_on_for_a_resume_and_the_verdict_is_logged(
        hooked, tmp_path: Path, src_user_settings, info_events) -> None:
    src_user_settings(restart_continuation_check=True)
    older = handoff(hooked, nonce=OTHER, written=1_600_000_000.0, expires_at=4_000_000_000.0)
    live(hooked)
    with capture_logs() as logs:
        said = said_at("resume", mail_only(tmp_path))
    assert said.startswith("continuation verified on resume: ") and str(older) in said
    events = {(e["event"], e["nonce"], e["identity"]) for e in logs if e["event"].startswith("continuation_")}
    assert events == {("continuation_resume_verified", NONCE, "i5"), ("continuation_unused", OTHER, "i5")}


def _fake_time(monkeypatch) -> list[float]:
    now = [0.0]
    monkeypatch.setattr(leg, "_clock", lambda: now[0])
    monkeypatch.setattr(leg, "_sleep", lambda s: now.__setitem__(0, now[0] + s))
    return now


def test_a_resume_waits_for_the_bind_of_the_resumed_session(hooked, tmp_path: Path, monkeypatch) -> None:
    """``/resume`` in a running process: the token file still names the session being left until the bind rewrites it."""
    monkeypatch.setenv(c.CHECK_ENV, "1")
    live(hooked, identity="i7")
    live(hooked, nonce=OTHER)
    now = _fake_time(monkeypatch)
    monkeypatch.setattr(leg, "_token_record",
                        lambda: token("sid-a", identity="i7") if now[0] >= 2.0 else token("sid-before"))
    said = said_at("resume", mail_only(tmp_path))
    assert said.startswith("continuation verified on resume: ") and " identity i7 " in said
    assert 2.0 <= now[0] < 2.5 and files(hooked) == {f"{OTHER}.md"}


def test_a_resume_that_is_never_bound_says_nothing_and_logs_it(hooked, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(c.CHECK_ENV, "1")
    live(hooked)
    now = _fake_time(monkeypatch)
    monkeypatch.setattr(leg, "_token_record", lambda: None)
    with capture_logs() as logs:
        assert said_at("resume", mail_only(tmp_path)) is None
    assert [e["event"] for e in logs] == ["continuation_resume_unbound"]
    assert now[0] >= leg.BIND_WAIT_S and files(hooked) == {f"{NONCE}.md"}


@pytest.mark.parametrize(("name", "value"), [("NX_SESSION_ID", "parent"), ("NX_IDENTITY_TOKEN", "/t.token"),
                                             ("NX_IDENTITY_BIND", "0")])
@pytest.mark.parametrize("source", ["resume", "startup"])
def test_a_process_that_binds_nothing_waits_for_nothing(
        hooked, tmp_path: Path, monkeypatch, name: str, value: str, source: str) -> None:
    """A nested ``claude -p`` or a delegated child: it has no identity of its own, and never the parent's handoff."""
    monkeypatch.setenv(c.CHECK_ENV, "1")
    monkeypatch.setenv(name, value)
    live(hooked)
    monkeypatch.setattr(leg, "_token_record", lambda: pytest.fail("waited for a bind that never comes"))
    assert said_at(source, mail_only(tmp_path)) is None
    assert files(hooked) == {f"{NONCE}.md"}


def test_a_resume_check_that_raises_says_so_and_logs_it(hooked, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(c.CHECK_ENV, "1")
    live(hooked)

    def broken(*_args, **_kwargs):
        raise PermissionError("receipts")

    monkeypatch.setattr(c, "check_resume", broken)
    with capture_logs() as logs:
        said = said_at("resume", mail_only(tmp_path))
    assert said == ("continuation not checked: the check itself failed (PermissionError). Nothing of a continuation "
                    "is in your context.")
    assert [(e["event"], e["error"]) for e in logs] == [("continuation_check_failed", "PermissionError")]


def started(sid: str = "sid-a", source: str = "startup") -> str:
    """What ``nx-hook session-start`` prints for a start."""
    return session_start_verb.run({"session_id": sid, "source": source}).stdout


def _slow_bind(monkeypatch) -> None:
    """``session_start`` as it is for this: the identity is there only once it has returned."""
    bound: dict = {}

    def session_start(claude_session_id=None, source=None) -> str:
        bound["record"] = token("sid-a")
        return "GUIDANCE"

    monkeypatch.setattr(hooks, "session_start", session_start)
    monkeypatch.setattr(leg, "_token_record", lambda: bound.get("record"))


def test_a_fresh_start_is_told_by_session_start_once_its_bind_has_finished(
        hooked, monkeypatch, src_user_settings) -> None:
    src_user_settings(restart_continuation_check=True)
    path = live(hooked)
    _slow_bind(monkeypatch)
    now = _fake_time(monkeypatch)
    assert said_at("startup") is None, "the check beside the bind says nothing and waits for nothing"
    assert now[0] == 0.0 and files(hooked) == {f"{NONCE}.md"}
    said = started()
    assert said.startswith("GUIDANCE\n\n") and f"a handoff for i5 is at {path}, written " in said, said
    assert files(hooked) == {f"{NONCE}.md", f"told-{NONCE}.json"}
    assert "a handoff for" not in started()


@pytest.mark.parametrize("why", ["off", "resume", "restart-launch", "binds-nothing", "not-bound"])
def test_session_start_says_nothing_of_a_handoff_it_should_not(
        hooked, monkeypatch, src_user_settings, why: str) -> None:
    src_user_settings(restart_continuation_check=why != "off")
    live(hooked)
    _slow_bind(monkeypatch)
    if why == "restart-launch":
        monkeypatch.setattr(leg, "_launch_args", lambda: f"claude -- {c.first_prompt(OTHER)}")
    if why == "binds-nothing":
        monkeypatch.setenv("NX_SESSION_ID", "parent")
    if why == "not-bound":
        monkeypatch.setattr(leg, "_token_record", lambda: None)
    assert "a handoff for" not in started(source="resume" if why == "resume" else "startup")
    assert files(hooked) == {f"{NONCE}.md"}


def test_a_broken_fresh_start_line_never_costs_the_guidance(hooked, monkeypatch, src_user_settings) -> None:
    src_user_settings(restart_continuation_check=True)
    live(hooked)
    _slow_bind(monkeypatch)

    def broken(*_args, **_kwargs):
        raise PermissionError("continuations")

    monkeypatch.setattr(c, "report_fresh", broken)
    monkeypatch.setattr(session_start_verb, "configure_hook_logging", lambda: None)  # it would replace the capture
    with capture_logs() as logs:
        assert started() == "GUIDANCE"
    assert [e["event"] for e in logs if e["event"].startswith("continuation_")] == ["continuation_check_failed"]


@pytest.mark.parametrize("where", ["expired", "session-4f8a2b1c", "unbound"])
def test_a_resume_waits_for_nothing_when_no_live_handoff_of_an_identity_waits(
        hooked, tmp_path: Path, monkeypatch, where: str) -> None:
    monkeypatch.setenv(c.CHECK_ENV, "1")
    if where == "expired":
        handoff(hooked, written=1_700_000_000.0, expires_at=1_700_000_100.0)
    else:
        live(hooked, identity=where)
    now = _fake_time(monkeypatch)
    monkeypatch.setattr(leg, "_token_record", lambda: None)
    assert said_at("resume", transcript(tmp_path, human(1_500_000_000.0, "earlier"), writer=False)) is None
    assert now[0] == 0.0


def test_a_writer_hears_once_that_its_handoff_expired(hooked, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(c.CHECK_ENV, "1")
    path = handoff(hooked, written=1_700_000_000.0, expires_at=1_700_000_100.0)
    seen = mail_only(tmp_path)
    said = said_at("resume", seen)
    assert said.startswith(f"continuation not used: {path}, written ") and ": expired: its header" in said, said
    assert markers(hooked) == {f"unused-{NONCE}.json"}
    assert said_at("resume", seen) is None


@pytest.mark.skipif(os.name == "nt", reason="a file has no uid on Windows")
def test_the_hook_passes_this_users_uid_so_another_users_file_is_no_handoff(
        hooked, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(c.CHECK_ENV, "1")
    live(hooked)
    monkeypatch.setattr("nexus.daemon.service_registry.service_identity", lambda: str(int(OWNER) + 1))
    assert said_at("resume", mail_only(tmp_path)) is None
    assert files(hooked) == {f"{NONCE}.md"}


def test_a_resume_of_a_seat_held_elsewhere_does_not_wait_for_a_bind_that_kept_this_identity(
        hooked, tmp_path: Path, monkeypatch) -> None:
    """``/resume`` in a running process of a seat live elsewhere: the bind keeps the identity it had and never writes
    the resumed session into the token file."""
    monkeypatch.setenv(c.CHECK_ENV, "1")
    live(hooked)
    engine = FakeEngine()
    mine = engine.stage(kind="seat", name="wren", state="unheld", generation=3)
    engine.stage(kind="seat", name="other", state="live", generation=2,
                 holder={"host": "elsewhere", "pid": 9, "started_at": 9, "session_id": "their-sid"})
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(700, "2026-11-17T08:00:00Z")
    cfg = config.nexus_config_dir()

    def bind(sid: str, source: str, env: dict):
        procs.set_session(700, sid)
        return bind_at_session_start(sid, source, env=env, claude_pid=700, procs=procs, client=engine, config_dir=cfg)

    assert bind("my-sid", "startup", {"NX_SEAT": "wren"}).outcome.identity == mine
    kept = bind("their-sid", "resume", {})
    assert (kept.outcome.action, kept.outcome.identity) == ("unchanged", mine), kept.notices
    [token_file] = token_files(identity_dir(cfg))
    monkeypatch.setattr(leg, "_token_record", lambda: read_token_file(token_file))
    now = _fake_time(monkeypatch)
    assert said_at("resume", mail_only(tmp_path), sid="their-sid") is None
    assert now[0] == 0.0


#: The bind as SessionStart runs it on a resume, against a stand-in engine holding the seat "wren" (identity i1) at
#: generation 3. ``indexed``: the engine has the resumed session id under i1, so the binder's resume branch runs; else
#: the id is in no index and it is bound as a start. Either way at generation 4.
_BIND = """
import os, sys
from pathlib import Path
from nexus.hooks.identity_bind import bind_at_session_start
from tests.identity.fake_engine import FakeEngine
engine = FakeEngine()
assert engine.stage(kind="seat", name="wren", state="unheld", generation=3) == "i1"
if sys.argv[2] == "indexed":
    engine.sessions["new-sid"] = ("i1", 3)
said = bind_at_session_start("new-sid", "resume", env={"NX_SEAT": "wren"}, claude_pid=int(sys.argv[1]),
                             client=engine, config_dir=Path(os.environ["NEXUS_CONFIG_DIR"]))
print("bound by row", said.outcome.row, said.notices, file=sys.stderr)
"""


@pytest.mark.skipif(os.name == "nt", reason="the fake claude is a symlink to bash, found by ps")
@pytest.mark.parametrize(("index", "row"), [("unindexed", "startup_"), ("indexed", "resume_bound")])
def test_the_real_hook_entry_point_applies_a_handoff_on_resume(tmp_path: Path, index: str, row: str) -> None:
    """``nx-hook continuation-check`` as Claude Code runs it for ``claude --resume``: the process under one named
    ``claude``, the payload on stdin, the identity from the token file the bind beside it writes, a sandbox home."""
    cfg, home = tmp_path / "cfg", tmp_path / "home"
    (home / ".claude" / "sessions").mkdir(parents=True)
    path = live(c.continuations_root(cfg), identity="i1")
    seen = mail_only(tmp_path)
    driver = tmp_path / "bind.py"
    driver.write_text(_BIND, encoding="utf-8")
    claude = tmp_path / "claude"
    claude.symlink_to("/bin/bash")
    script = (f'printf \'{{"pid": %s, "startedAt": 123000, "sessionId": "new-sid"}}\' $$ > "{home}/.claude/sessions/$$.json"\n'
              f'(sleep 1; "{sys.executable}" "{driver}" $$ {index}) &\n'
              f'"{sys.executable}" -m nexus._hook_runtime.entry continuation-check\n'
              f'rc=$?; wait; exit $rc')
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "NEXUS_CONFIG_DIR": str(cfg), c.CHECK_ENV: "1",
           "PYTHONPATH": str(REPO)}
    payload = {"session_id": "new-sid", "source": "resume", "transcript_path": str(seen)}
    done = subprocess.run([str(claude), "-c", script, "claude", "--resume", "new-sid"], input=json.dumps(payload),
                          env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith(
        f"continuation verified on resume: {path} nonce {NONCE} identity i1 generation 3 -> 4"), (
        done.stdout, done.stderr)
    assert (cfg / "continuations" / "i1" / f"consumed-new-sid-{NONCE}.json").exists()
    assert f"bound by row {row}" in done.stderr, done.stderr
