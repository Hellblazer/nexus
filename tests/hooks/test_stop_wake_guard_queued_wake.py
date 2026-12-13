# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Stop wake guard and a task notification already queued when the turn ends (colophon 2026-12-12).

Incident: session 75a2171a started a background Bash (bvbo81bi0) at 22:35:21, the command failed
at 22:35:28.961 and its ``<task-notification>`` was enqueued, and the Stop hook ran at 22:35:29.055.
``background_tasks`` was ``[]``, correctly: nothing was in flight. The guard blocked with "nothing is
armed to wake this session", and the queued notification started the next turn 1.7 s later. In one
replay (2026-12-13), of 773 guard blocks in this project's transcripts, 28 had a task notification enqueued in their own turn
and not yet consumed, and every one was delivered 1.4-6 s after the Stop. The guard keeps the block (a queued
notification is not shown to wake a session that stopped) and changes its text: a task finished, read
its result.

The records below copy the shapes Claude Code writes to the transcript (keys and ``operation`` /
``reason`` values from the incident file; text shortened). Split from test_stop_wake_guard.py, which is
over its file-size ceiling; the guard module, payload builder, subprocess runner and log reader are
that file's.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.hooks.test_stop_wake_guard import _log, _payload, _run, swg

_SID = "75a2171a-c3c4-437d-962c-8baf9c3a79c7"
# The incident's closing text (shortened ahead of the clause the guard quoted).
_INCIDENT_TEXT = (
    "The log-fetch fix is rebased onto develop and pushed, and the affected tests passed on chas.\n\n"
    "Still running: the lint and census tests that the affected-test selection leaves out are running on the lab now."
)
# The 2026-12-13 block, which was correct: nothing armed, nothing queued.
_CORRECT_BLOCK_TEXT = "If it moves to implementation, I'll review changes that touch those five checks."
_NOTIFICATION = (
    "<task-notification>\n<task-id>bvbo81bi0</task-id>\n<tool-use-id>toolu_01</tool-use-id>\n"
    "<output-file>/tmp/tasks/bvbo81bi0.output</output-file>\n<status>failed</status>\n"
    '<summary>Background command "lab-remote ..." failed with exit code 2</summary>\n</task-notification>'
)
_PEER_MESSAGE = '<cross-session-message from="i12">queue line acknowledged</cross-session-message>'


def _turn_end(ts: str) -> dict:
    return {"parentUuid": "p", "isSidechain": False, "type": "system", "subtype": "turn_duration", "durationMs": 1000,
            "messageCount": 4, "timestamp": ts, "uuid": "u", "isMeta": False, "sessionId": _SID}


def _enqueue(ts: str, content: str = _NOTIFICATION) -> dict:
    return {"type": "queue-operation", "operation": "enqueue", "timestamp": ts, "sessionId": _SID, "content": content}


def _dequeue(ts: str) -> dict:
    return {"type": "queue-operation", "operation": "dequeue", "timestamp": ts, "sessionId": _SID}


def _remove(ts: str, content: str = _NOTIFICATION, reason: str = "absorbed_mid_turn") -> dict:
    return {"type": "queue-operation", "operation": "remove", "timestamp": ts, "sessionId": _SID, "content": content,
            "reason": reason, "commandUuid": "c", "deliveryId": "d"}


def _user(ts: str, text: str) -> dict:
    return {"parentUuid": "p", "isSidechain": False, "type": "user", "message": {"role": "user", "content": text},
            "uuid": "u", "timestamp": ts, "sessionId": _SID}


def _assistant(ts: str, text: str) -> dict:
    return {"parentUuid": "p", "isSidechain": False, "type": "assistant", "uuid": "u", "timestamp": ts, "sessionId": _SID,
            "message": {"role": "assistant", "type": "message", "content": [{"type": "text", "text": text}]}}


def _incident_turn() -> list[dict]:
    """The incident's turn: it starts from a delivered message, starts the background run, and its notification is
    enqueued before the closing text is written."""
    return [
        _turn_end("2026-12-12T22:34:40.000Z"),
        _dequeue("2026-12-12T22:34:59.763Z"),
        _user("2026-12-12T22:34:59.770Z", "Another Claude session sent a message: the branch is pushed."),
        _user("2026-12-12T22:35:21.150Z", "Command running in background with ID: bvbo81bi0."),
        _enqueue("2026-12-12T22:35:28.961Z"),
        _assistant("2026-12-12T22:35:28.986Z", _INCIDENT_TEXT),
    ]


def _transcript(tmp_path: Path, records: list[dict], *, pad: int = 0) -> Path:
    path = tmp_path / f"{_SID}.jsonl"
    lines = [json.dumps({"type": "progress", "pad": "x" * 200}) for _ in range(pad)]
    lines += [json.dumps(r) for r in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _incident_payload(transcript: Path, text: str = _INCIDENT_TEXT) -> dict:
    return _payload(text, session_id=_SID, transcript_path=str(transcript))


class TestTheIncident:
    def test_the_incident_text_blocks_when_nothing_is_queued(self) -> None:
        decision = swg.decide(_payload(_INCIDENT_TEXT, session_id=_SID), {})
        assert decision.block and decision.reason == swg.CLASS_CI_WAIT, decision

    def test_a_task_notification_queued_this_turn_says_the_task_finished(self, tmp_path: Path) -> None:
        """The incident, run as hooks.json runs it: the turn still continues once, and the block says the task finished
        instead of claiming nothing is armed."""
        proc = _run(_incident_payload(_transcript(tmp_path, _incident_turn())), tmp_path)
        assert proc.returncode == 0, proc.stderr
        context = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
        assert "nothing is armed" not in context, context
        assert "a background task has already finished: a task notification is queued" in context
        assert "do not report it as still running" in context
        assert "Never start work the user held back" in context, "the standing guidance stays"
        log = _log(tmp_path)
        assert "block class=ci-wait session=75a2171a" in log and "queued=1" in log, log


class TestNothingQueued:
    """Only a notification enqueued in this turn and not consumed yet changes the block's text."""

    @pytest.mark.parametrize(
        ("name", "records"),
        [
            ("absorbed mid-turn", [*_incident_turn()[:-1], _remove("2026-12-12T22:35:29.000Z"),
                                   _assistant("2026-12-12T22:35:29.010Z", _INCIDENT_TEXT)]),
            ("delivered to an agent", [*_incident_turn()[:-1],
                                       _remove("2026-12-12T22:35:29.000Z", reason="delivered_to_agent"),
                                       _assistant("2026-12-12T22:35:29.010Z", _INCIDENT_TEXT)]),
            ("enqueued in an earlier turn", [_enqueue("2026-12-12T22:30:00.000Z"),
                                             _turn_end("2026-12-12T22:31:00.000Z"),
                                             _assistant("2026-12-12T22:35:28.986Z", _INCIDENT_TEXT)]),
            ("a peer message, not a task notification", [*_incident_turn()[:-2],
                                                         _enqueue("2026-12-12T22:35:28.961Z", _PEER_MESSAGE),
                                                         _assistant("2026-12-12T22:35:28.986Z", _INCIDENT_TEXT)]),
            ("nothing queued", [*_incident_turn()[:-2], _assistant("2026-12-12T22:35:28.986Z", _INCIDENT_TEXT)]),
        ],
    )
    def test_no_pending_notification_says_nothing_is_armed(self, tmp_path: Path, name: str, records: list[dict]) -> None:
        decision = swg.decide(_incident_payload(_transcript(tmp_path, records)), {})
        assert decision.block and decision.reason == swg.CLASS_CI_WAIT and decision.queued == 0, (name, decision)
        assert "nothing is armed" in swg.block_reason(decision.reason, decision.clause, queued=decision.queued)

    def test_the_2026_12_13_block_still_fires(self, tmp_path: Path) -> None:
        records = [_turn_end("2026-12-13T16:34:00.000Z"), _dequeue("2026-12-13T16:34:01.000Z"),
                   _user("2026-12-13T16:34:01.010Z", "review the plan"),
                   _assistant("2026-12-13T16:34:51.000Z", _CORRECT_BLOCK_TEXT)]
        proc = _run(_incident_payload(_transcript(tmp_path, records), _CORRECT_BLOCK_TEXT), tmp_path)
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        assert "nothing is armed to wake this session" in out["hookSpecificOutput"]["additionalContext"]
        assert "block class=promise" in _log(tmp_path)

    @pytest.mark.parametrize("transcript_path", [None, 7, "", "relative/missing.jsonl"])
    def test_no_readable_transcript_counts_nothing(self, tmp_path: Path, transcript_path: object) -> None:
        payload = _payload(_INCIDENT_TEXT, session_id=_SID, transcript_path=transcript_path)
        decision = swg.decide(payload, {})
        assert decision.block and decision.reason == swg.CLASS_CI_WAIT and decision.queued == 0, decision

    def test_a_transcript_that_is_a_directory_counts_nothing(self, tmp_path: Path) -> None:
        decision = swg.decide(_incident_payload(tmp_path), {})
        assert decision.block and decision.queued == 0, decision


class TestTheTail:
    def test_a_long_transcript_is_read_from_its_tail(self, tmp_path: Path) -> None:
        """Only the tail is read: a transcript far past the window still finds this turn's notification, and an older
        turn's unconsumed enqueue that the window cuts off does not count."""
        pad = (swg.QUEUE_TAIL_BYTES // 200) * 3
        records = _incident_turn()
        path = _transcript(tmp_path, records, pad=pad)
        assert path.stat().st_size > 2 * swg.QUEUE_TAIL_BYTES
        decision = swg.decide(_incident_payload(path), {})
        assert decision.block and decision.queued == 1, decision

    def test_a_torn_last_line_is_skipped(self, tmp_path: Path) -> None:
        records = _incident_turn()
        path = _transcript(tmp_path, records)
        with path.open("a", encoding="utf-8") as fh:
            fh.write('{"type": "queue-operation", "operation": "deq')  # a line still being written
        decision = swg.decide(_incident_payload(path), {})
        assert decision.block and decision.queued == 1, decision

    def test_two_queued_and_one_absorbed_counts_one(self, tmp_path: Path) -> None:
        records = [*_incident_turn()[:-1], _enqueue("2026-12-12T22:35:28.970Z"), _remove("2026-12-12T22:35:28.980Z"),
                   _assistant("2026-12-12T22:35:28.986Z", _INCIDENT_TEXT)]
        decision = swg.decide(_incident_payload(_transcript(tmp_path, records)), {})
        assert decision.block and decision.queued == 1 and decision.detail.endswith(" queued=1"), decision

    def test_the_line_the_window_cuts_is_not_read(self, tmp_path: Path) -> None:
        """The window's first line is cut, so it is never parsed, even when what is left of it is valid JSON: here the
        window starts inside the leading blanks of an enqueue line, whose rest parses as a whole record."""
        cut_line = " " * 100 + json.dumps(_enqueue("2026-12-12T22:35:28.961Z"))
        closing = json.dumps(_assistant("2026-12-12T22:35:28.986Z", _INCIDENT_TEXT))
        filler_len = swg.QUEUE_TAIL_BYTES - len(cut_line) - 1 + 50 - len(closing) - 2  # window starts 50 bytes in
        empty = json.dumps({"type": "progress", "pad": ""})
        filler = json.dumps({"type": "progress", "pad": "x" * (filler_len - len(empty))})
        path = tmp_path / f"{_SID}.jsonl"
        path.write_text(f"{cut_line}\n{filler}\n{closing}\n", encoding="utf-8")
        start = path.stat().st_size - swg.QUEUE_TAIL_BYTES
        assert 0 < start < 100 and path.read_bytes()[start:start + 1] == b" ", start
        assert swg.queued_task_notifications(str(path)) == 0

    def test_a_dequeue_consumes_a_queued_notification(self, tmp_path: Path) -> None:
        """A dequeue names no item, so it counts as consuming one: a notification enqueued and then dequeued (it started
        this very turn, with no turn end in the window) is not queued."""
        records = [_enqueue("2026-12-12T22:35:28.961Z"), _dequeue("2026-12-12T22:35:28.970Z"),
                   _user("2026-12-12T22:35:28.975Z", _NOTIFICATION), _assistant("2026-12-12T22:35:28.986Z", _INCIDENT_TEXT)]
        assert swg.queued_task_notifications(str(_transcript(tmp_path, records))) == 0

    def test_absorbing_a_peer_message_does_not_consume_a_task_notification(self, tmp_path: Path) -> None:
        records = [*_incident_turn()[:-1], _enqueue("2026-12-12T22:35:28.965Z", _PEER_MESSAGE),
                   _remove("2026-12-12T22:35:28.970Z", _PEER_MESSAGE), _assistant("2026-12-12T22:35:28.986Z", _INCIDENT_TEXT)]
        assert swg.queued_task_notifications(str(_transcript(tmp_path, records))) == 1
