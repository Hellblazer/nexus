# SPDX-License-Identifier: AGPL-3.0-or-later
"""A blocking ask written to the threads board is sent to the user's ``ask_notify_url`` once per asker, ask id and question.

Real HTTP on both sides: the real ``HttpMemoryStore`` talks to a local stand-in for the engine's memory routes, and the
notification is received by a local server standing in for the user's sink. Only the process spawn is replaced (run
in-process, or in a child through ``audience_harness``), because a child cannot reach the account-home seam. The child's
waits run on an injected clock.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from structlog.testing import capture_logs

from nexus.db.t2.http_memory_store import HttpMemoryStore
from nexus.hooks import ask_notify, work_reap_child
from tests._module_seam import setattr_in
from tests.hooks.audience_harness import SRC_SEAM_PRELUDE, src_seam_env, write_user_settings

ENTRY = "conductor"


def _ask(
    ask_id: str = "engine-fix", *, blocking: str = "yes", after: str = "", question: str = "Ship the engine fix?",
    context: str = "the release is held",
) -> str:
    lines = [
        f"ask: {ask_id}", "asked: 2026-12-24T20:00", f"question: {question}", f"context: {context}",
        "option: yes", "option: no", "reversible: yes", f"blocking: {blocking}",
    ]
    if after:
        lines.append(f"after: {after}")
    return "\n".join(lines)


def _entry(*asks: str, state: str = "waiting", identity: str = "i12") -> str:
    return "\n".join([f"identity: {identity}", "## the release", f"state: {state}", *asks])


class _Server:
    """A local HTTP server on port 0 running *handle(method, path, query, body) -> (status, json)*."""

    def __init__(self, handle) -> None:
        class Handler(BaseHTTPRequestHandler):
            def _serve(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                status, body = handle(
                    self.command, parsed.path, dict(urllib.parse.parse_qsl(parsed.query)),
                    json.loads(raw or b"{}"),
                )
                payload = json.dumps(body).encode()
                self.send_response(status)
                if 300 <= status < 400:
                    self.send_header("Location", "/elsewhere")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_DELETE = _serve  # noqa: N815 — http.server's names

            def log_message(self, *_a: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


class _Engine:
    """The memory routes the store and the notifier use, over a dict."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.ids = 0
        self.merge_into = ""  #: the title ``put_or_merge`` appends to; empty inserts
        self.by_id_reads = 0
        self.server = _Server(self._handle)

    def add(self, project: str, title: str, content: str, **fields: Any) -> dict[str, Any]:
        self.ids += 1
        row = {**fields, "id": self.ids, "project": project, "title": title, "content": content}
        self.rows[(project, title)] = row
        return row

    def _by_id(self, row_id: int) -> "dict[str, Any] | None":
        return next((r for r in list(self.rows.values()) if r["id"] == row_id), None)

    def _handle(self, method: str, path: str, query: dict, body: dict) -> tuple[int, Any]:
        if path == "/v1/memory/put":
            row = self.add(**{k: v for k, v in body.items()})
            return 200, {"id": row["id"]}
        if path == "/v1/memory/put_or_merge":
            target = self.rows.get((body["project"], self.merge_into))
            if target is None:
                row = self.add(body["project"], body["title"], body["content"])
                return 200, {"id": row["id"], "action": "inserted"}
            target["content"] += "\n" + body["content"]
            return 200, {"id": target["id"], "action": "merged"}
        if path == "/v1/memory/merge":
            keep = self._by_id(body["keep_id"])
            assert keep is not None
            keep["content"] = body["merged_content"]
            return 200, {}
        key = (query.get("project", ""), query.get("title", ""))
        if path == "/v1/memory/get":
            if "id" in query:
                self.by_id_reads += 1
                found = self._by_id(int(query["id"]))
            else:
                found = self.rows.get(key)
            return (200, found) if found is not None else (404, {"error": "not_found"})
        if path == "/v1/memory/delete":
            return 200, {"deleted": self.rows.pop(key, None) is not None}
        return 404, {"error": "no route"}

    def store(self) -> HttpMemoryStore:
        return HttpMemoryStore(base_url=self.server.url, _token="stub-token")

    def notices(self) -> list[str]:
        return sorted(t for p, t in list(self.rows) if p == ask_notify.NOTICE_PROJECT)

    def notice(self) -> dict[str, Any]:
        [title] = self.notices()
        return json.loads(self.rows[(ask_notify.NOTICE_PROJECT, title)]["content"])


class _Sink:
    def __init__(self) -> None:
        self.got: list[dict[str, Any]] = []
        self.status = 200
        self.fail_first = 0  #: this many requests answer 500 before ``status`` applies
        self.on_request: Any = None
        self.server = _Server(self._handle)

    def _handle(self, method: str, path: str, query: dict, body: dict) -> tuple[int, Any]:
        self.got.append({"method": method, "path": path, "body": body})
        if self.on_request is not None:
            self.on_request()
        if len(self.got) <= self.fail_first:
            return 500, {}
        return self.status, {}

    @property
    def url(self) -> str:
        return self.server.url + "/hook"


class _Clock:
    """The child's waits, on a clock that moves only when the child sleeps."""

    def __init__(self, start: float = 1000.0) -> None:
        self.t = start
        self.slept: list[float] = []
        self.on_sleep: Any = None

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.t += seconds
        if self.on_sleep is not None:
            self.on_sleep(seconds)


def _deliver(engine: _Engine, url: str, clock: _Clock, *, title: str = ENTRY, memory: Any = None) -> None:
    ask_notify.deliver(title, url=url, memory=memory or engine.store(), sleep=clock.sleep, now=clock.now)


@pytest.fixture
def engine():
    e = _Engine()
    yield e
    e.server.close()


@pytest.fixture
def sink():
    s = _Sink()
    yield s
    s.server.close()


@pytest.fixture
def clock():
    return _Clock()


@pytest.fixture
def inline(monkeypatch, engine, clock):
    """Run what the detached child would do, in this process, at the moment the parent would spawn it."""
    spawned: list[str] = []

    def spawn(title: str) -> bool:
        spawned.append(title)
        url = ask_notify.ask_notify_url()
        assert url is not None
        _deliver(engine, url, clock, title=title)
        return True

    monkeypatch.setattr(ask_notify, "_spawn", spawn)
    return spawned


def _write(engine: _Engine, content: str, *, project: str = "threads", title: str = ENTRY) -> int:
    return engine.store().put(project=project, title=title, content=content)


# ── which writes notify ────────────────────────────────────────────────────


def test_a_plain_account_sends_nothing(engine, sink, inline):
    _write(engine, _entry(_ask()))
    assert inline == [] and sink.got == [] and engine.notices() == []


def test_a_blocking_ask_is_sent_once_however_often_the_entry_is_rewritten(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    _write(engine, _entry(_ask()))
    _write(engine, _entry(_ask()))
    _write(engine, _entry(_ask(), state="still waiting"))
    assert len(sink.got) == 1
    body = sink.got[0]["body"]
    assert body["ask"] == "engine-fix" and body["entry"] == ENTRY
    assert "engine-fix" in body["title"] and ENTRY in body["title"]
    assert "Ship the engine fix?" in body["message"]


def test_one_decision_rewritten_with_new_wording_around_the_question_is_one_push(engine, sink, inline, src_user_settings):
    """The incident: one ask written three times in four minutes, three versions, the question unchanged."""
    src_user_settings(ask_notify_url=sink.url)
    for context in ("the release is held", "the release is held since 01:49", "still held"):
        _write(engine, _entry(_ask(context=context)))
    assert len(sink.got) == 1 and len(engine.notices()) == 1


def test_a_changed_question_is_sent_again(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    _write(engine, _entry(_ask()))
    _write(engine, _entry(_ask(question="Ship the engine fix tonight?")))
    assert len(sink.got) == 2 and len(engine.notices()) == 2


def test_two_askers_with_the_same_id_and_question_are_both_sent(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    _write(engine, _entry(_ask()))
    _write(engine, _entry(_ask(), identity="i13"), title="halcyon")
    assert [g["body"]["entry"] for g in sink.got] == [ENTRY, "halcyon"]


def test_an_answered_ask_raised_again_with_the_same_question_is_sent_again(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    first = _entry(_ask())
    _write(engine, first)
    [ask] = ask_notify.blocking_asks(ENTRY, first)
    engine.add("asks", f"i12/{ask.id}/{ask.version}", json.dumps({"status": "sent"}))
    _write(engine, first)
    assert len(sink.got) == 1, "the answered ask still on the entry is not news"
    _write(engine, _entry(_ask(context="it broke again")))
    assert len(sink.got) == 2


def test_a_second_ask_added_later_is_the_only_one_sent(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    _write(engine, _entry(_ask()))
    _write(engine, _entry(_ask(), _ask("tag-name")))
    assert [g["body"]["ask"] for g in sink.got] == ["engine-fix", "tag-name"]


@pytest.mark.parametrize("content", [
    _entry(_ask(blocking="no")),
    _entry(_ask(after="the gate is green")),
    _entry("needs_sam: none"),
], ids=["blocking-no", "after-line", "no-ask"])
def test_a_write_with_no_unconditional_blocking_ask_spawns_nothing(engine, sink, inline, src_user_settings, content):
    src_user_settings(ask_notify_url=sink.url)
    _write(engine, content)
    assert inline == [] and sink.got == []


def test_an_after_line_reading_none_is_no_condition(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    _write(engine, _entry(_ask(after="none")))
    assert len(sink.got) == 1


def test_another_project_is_not_a_board(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    _write(engine, _entry(_ask()), project="nexus")
    assert inline == [] and sink.got == []


def test_an_answered_ask_is_not_sent(engine, sink, inline, src_user_settings):
    content = _entry(_ask())
    [ask] = ask_notify.blocking_asks(ENTRY, content)
    engine.store().put(project="asks", title=f"i12/{ask.id}/{ask.version}", content=json.dumps({"status": "sent"}))
    src_user_settings(ask_notify_url=sink.url)
    _write(engine, content)
    assert sink.got == []


def _answer(engine: _Engine, content: str) -> None:
    """``nx ask answer`` on the one ask of *content*: a sent record under that wording's version."""
    [ask] = ask_notify.blocking_asks(ENTRY, content)
    engine.add("asks", f"i12/{ask.id}/{ask.version}", json.dumps({"status": "sent"}))


@pytest.mark.parametrize("answered", ["after-the-rewording-is-read", "before-the-rewording-is-read"])
def test_an_ask_reworded_then_answered_then_raised_again_is_sent_again(engine, sink, inline, src_user_settings, answered):
    src_user_settings(ask_notify_url=sink.url)
    _write(engine, _entry(_ask()))
    reworded = _entry(_ask(context="the release is held since 01:49"))
    if answered == "before-the-rewording-is-read":
        _answer(engine, reworded)
    _write(engine, reworded)
    assert len(sink.got) == 1, "rewording is not a new push"
    if answered == "after-the-rewording-is-read":
        _answer(engine, reworded)
    _write(engine, _entry("needs_sam: none"))
    _write(engine, _entry(_ask(context="it broke again")))
    assert len(sink.got) == 2


def test_a_rewording_made_while_the_send_was_out_is_recorded_once_it_lands(engine, sink, clock):
    title = _pending(engine, _entry(_ask()), lease_until=clock.now() + 100)
    reworded = _entry(_ask(context="the release is held since 01:49"))
    engine.add("threads", ENTRY, reworded)

    def holder_finishes(seconds: float) -> None:
        if seconds > ask_notify.SETTLE_S:
            row = engine.rows[(ask_notify.NOTICE_PROJECT, title)]
            row["content"] = json.dumps({**json.loads(row["content"]), "state": "sent"})

    clock.on_sleep = holder_finishes
    _deliver(engine, sink.url, clock)
    [ask] = ask_notify.blocking_asks(ENTRY, reworded)
    assert sink.got == [] and engine.notice()["version"] == ask.version


# S1: no identity line

def test_two_entries_without_an_identity_line_are_two_askers(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    content = "\n".join(["## the release", "state: waiting", _ask()])
    _write(engine, content)
    _write(engine, content, title="halcyon")
    assert [g["body"]["entry"] for g in sink.got] == [ENTRY, "halcyon"]


@pytest.mark.parametrize("content, ask_id", [
    (_entry(_ask(blocking="yes (holds the release)")), "engine-fix"),
    (_entry(_ask("Engine Fix")), "Engine Fix"),
    (_entry("ask: engine-fix\nstate: held\nquestion: Ship it?\nblocking: yes"), "engine-fix"),
    (_entry(_ask(blocking="perhaps\nblocking: yes")), "engine-fix"),
    (_entry(_ask().replace("\nblocking: yes", "")), "engine-fix"),
], ids=["blocking-neither-yes-nor-no", "bad-id", "split-by-a-thread-field", "repeated-with-a-bad-first", "no-blocking-line"])
def test_an_ask_the_board_cannot_read_as_written_is_logged_not_sent(engine, sink, inline, src_user_settings, content, ask_id):
    src_user_settings(ask_notify_url=sink.url)
    with capture_logs() as logs:
        assert _write(engine, content) > 0
    assert inline == [] and sink.got == []
    [line] = [e for e in logs if e["event"] == "ask_notify_unreadable"]
    assert line["log_level"] == "warning" and line["ask"] == ask_id and line["entry"] == ENTRY and line["reason"]


# ── failure never reaches the board write ──────────────────────────────────


def test_the_backoff_runs_about_half_an_hour():
    assert 25 * 60 <= sum(ask_notify.RETRY_DELAYS_S) <= 35 * 60
    assert ask_notify.DEADLINE_S > sum(ask_notify.RETRY_DELAYS_S) + ask_notify.SETTLE_S


def test_a_sink_that_fails_for_a_while_gets_the_ask_without_another_write(engine, sink, inline, clock, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    sink.fail_first = 5
    _write(engine, _entry(_ask()))
    assert len(sink.got) == 6 and engine.notice()["state"] == "sent"
    assert clock.now() - 1000.0 >= sum(ask_notify.RETRY_DELAYS_S[:5])


def test_a_sink_that_refuses_is_logged_and_the_next_rewrite_tries_again(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    sink.status = 500
    with capture_logs() as logs:
        row_id = _write(engine, _entry(_ask()))
    assert row_id > 0 and engine.rows[("threads", ENTRY)]
    assert len(sink.got) == 1 + len(ask_notify.RETRY_DELAYS_S)
    assert engine.notices() == [], "an unsent ask keeps no record, so a later write can send it"
    failed = [e for e in logs if e["event"] == "ask_notify_failed"]
    assert len(failed) == 1 and failed[0]["log_level"] == "error" and sink.url not in json.dumps(logs, default=str)
    attempts = len(sink.got)
    sink.status = 200
    _write(engine, _entry(_ask()))
    assert len(sink.got) == attempts + 1 and engine.notice()["state"] == "sent"


def test_the_record_is_pending_while_the_send_is_out_and_sent_after_it(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    seen: list[str] = []
    sink.on_request = lambda: seen.append(engine.notice()["state"])
    _write(engine, _entry(_ask()))
    assert seen == ["pending"] and engine.notice()["state"] == "sent"


def _pending(engine: _Engine, content: str, *, lease_until: float) -> str:
    """A claim another child left on the entry's one ask."""
    engine.add("threads", ENTRY, content)
    [ask] = ask_notify.blocking_asks(ENTRY, content)
    title = ask_notify.record_title(ask)
    record = {"state": "pending", "owner": "another-child", "lease_until": lease_until, "version": ask.version}
    engine.add(ask_notify.NOTICE_PROJECT, title, json.dumps(record))
    return title


def test_a_claim_whose_lease_ran_out_is_taken_over(engine, sink, clock):
    _pending(engine, _entry(_ask()), lease_until=clock.now() - 1)
    _deliver(engine, sink.url, clock)
    assert len(sink.got) == 1 and engine.notice()["state"] == "sent"


def test_a_child_that_dies_holding_a_claim_is_covered_by_the_child_of_a_later_write(engine, sink, clock):
    _pending(engine, _entry(_ask()), lease_until=clock.now() + 100)
    _deliver(engine, sink.url, clock)
    assert len(sink.got) == 1 and engine.notice()["state"] == "sent"
    assert clock.now() > 1100, "it sent only after the dead child's lease had passed"


def test_a_claim_its_holder_keeps_renewing_is_left_alone(engine, sink, clock):
    title = _pending(engine, _entry(_ask()), lease_until=clock.now() + 100)

    def renew(seconds: float) -> None:
        row = engine.rows[(ask_notify.NOTICE_PROJECT, title)]
        row["content"] = json.dumps({**json.loads(row["content"]), "lease_until": clock.now() + 100})

    clock.on_sleep = renew
    _deliver(engine, sink.url, clock)
    assert sink.got == [] and engine.notice()["owner"] == "another-child"


def test_the_holders_lease_outlasts_each_of_its_waits(engine, sink, clock):
    engine.add("threads", ENTRY, _entry(_ask()))
    sink.status = 500
    left_at_waking: list[float] = []

    def look(seconds: float) -> None:
        if seconds in ask_notify.RETRY_DELAYS_S:
            left_at_waking.append(engine.notice()["lease_until"] - clock.now())

    clock.on_sleep = look
    _deliver(engine, sink.url, clock)
    assert len(left_at_waking) == len(ask_notify.RETRY_DELAYS_S) and min(left_at_waking) > 0, left_at_waking


@pytest.mark.parametrize("when", ["during-a-send", "during-a-wait"])
def test_a_claim_taken_over_is_left_to_its_new_holder(engine, sink, clock, when):
    """A stalled holder, a suspended laptop say: it sends nothing more and writes nothing over the new claim."""
    engine.add("threads", ENTRY, _entry(_ask()))
    sink.status = 500

    def take_over() -> None:
        [title] = engine.notices()
        row = engine.rows[(ask_notify.NOTICE_PROJECT, title)]
        row["content"] = json.dumps({**json.loads(row["content"]), "owner": "another-child"})

    if when == "during-a-send":
        sink.on_request = take_over
    else:
        clock.on_sleep = lambda seconds: take_over() if seconds == ask_notify.RETRY_DELAYS_S[0] else None
    _deliver(engine, sink.url, clock)
    assert len(sink.got) == 1 and engine.notice()["owner"] == "another-child"


def test_a_write_during_the_retry_window_does_not_stop_the_retry(engine, sink, clock):
    engine.add("threads", ENTRY, _entry(_ask()))
    sink.fail_first = 1
    later: list[_Clock] = []

    def write_again(seconds: float) -> None:
        if seconds == ask_notify.RETRY_DELAYS_S[0] and not later:
            child = _Clock(clock.now() - seconds)  # its own waits, which the holder's lease outlasts
            later.append(child)
            child.on_sleep = lambda _s: setattr(child, "t", clock.now() - seconds)
            _deliver(engine, sink.url, child)

    clock.on_sleep = write_again
    _deliver(engine, sink.url, clock)
    assert later and len(sink.got) == 2 and engine.notice()["state"] == "sent"


@pytest.mark.parametrize("change", ["removed", "answered", "blocking-no"])
def test_retries_stop_when_the_ask_no_longer_waits_on_the_user(engine, sink, clock, change):
    content = _entry(_ask())
    engine.add("threads", ENTRY, content)
    sink.status = 500

    def settle_it(seconds: float) -> None:
        if seconds != ask_notify.RETRY_DELAYS_S[0]:
            return
        if change == "answered":
            [ask] = ask_notify.blocking_asks(ENTRY, content)
            engine.add("asks", f"i12/{ask.id}/{ask.version}", json.dumps({"status": "sent"}))
        else:
            engine.add("threads", ENTRY, _entry("needs_sam: none") if change == "removed" else _entry(_ask(blocking="no")))

    clock.on_sleep = settle_it
    with capture_logs() as logs:
        _deliver(engine, sink.url, clock)
    assert len(sink.got) == 1 and engine.notices() == []
    assert not [e for e in logs if e["event"] == "ask_notify_failed"]


def test_the_retries_end_at_the_childs_deadline(engine, sink, clock, monkeypatch):
    monkeypatch.setattr(ask_notify, "DEADLINE_S", 100.0)
    engine.add("threads", ENTRY, _entry(_ask()))
    sink.status = 500
    _deliver(engine, sink.url, clock)
    assert 1 < len(sink.got) < 1 + len(ask_notify.RETRY_DELAYS_S)
    assert clock.now() - 1000.0 < 100.0 and engine.notices() == []


@pytest.mark.skipif(not hasattr(signal, "alarm"), reason="Windows has no alarm: the loop's deadline and socket timeouts bound it")
def test_the_child_sets_an_alarm_for_its_whole_life(monkeypatch):
    armed: list[int] = []
    setattr_in(monkeypatch, ask_notify, "signal.alarm", armed.append)
    monkeypatch.setattr("nexus._hook_runtime._io.configure_hook_logging", lambda: None)
    assert ask_notify.main([ENTRY]) == 0
    assert armed == [int(ask_notify.DEADLINE_S)]


# ── close writes ───────────────────────────────────────────────────────────


def test_the_child_waits_before_it_reads_so_it_sends_the_latest_wording(engine, sink, clock):
    engine.add("threads", ENTRY, _entry(_ask(question="Shp the engine fix?")))

    def fix_the_typo(seconds: float) -> None:
        if seconds == ask_notify.SETTLE_S:
            engine.add("threads", ENTRY, _entry(_ask()))

    clock.on_sleep = fix_the_typo
    _deliver(engine, sink.url, clock)
    assert clock.slept[0] == ask_notify.SETTLE_S
    assert [g["body"]["message"].splitlines()[0] for g in sink.got] == ["Ship the engine fix?"]


def test_five_children_that_wake_together_send_one(engine, sink):
    engine.add("threads", ENTRY, _entry(_ask()))
    all_read, all_claimed, sent = threading.Barrier(5), threading.Barrier(5), threading.Event()

    class Memory:
        """Every child reads "no record" before any child writes one: the worst case for the claim."""

        def __init__(self) -> None:
            self.store, self.read = engine.store(), False

        def get(self, **kw: Any) -> Any:
            row = self.store.get(**kw)
            if kw["project"] == ask_notify.NOTICE_PROJECT and not self.read:
                self.read = True
                all_read.wait(timeout=20)
            return row

        def put(self, **kw: Any) -> Any:
            row_id = self.store.put(**kw)
            if '"sent"' in kw["content"]:
                sent.set()
            return row_id

        def delete(self, **kw: Any) -> Any:
            return self.store.delete(**kw)

    def sleep(seconds: float) -> None:
        if seconds == ask_notify.CONFIRM_S:
            all_claimed.wait(timeout=20)
        elif seconds > ask_notify.SETTLE_S:
            assert sent.wait(timeout=20)

    failures: list[BaseException] = []

    def child() -> None:
        try:
            ask_notify.deliver(ENTRY, url=sink.url, memory=Memory(), sleep=sleep, now=time.time)
        except BaseException as exc:  # noqa: BLE001 -- reported by the assert below
            failures.append(exc)

    threads = [threading.Thread(target=child) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not failures and not any(t.is_alive() for t in threads)
    assert len(sink.got) == 1 and engine.notice()["state"] == "sent"


def test_an_entry_the_child_cannot_read_at_first_is_read_again(engine, sink, clock):
    engine.add("threads", ENTRY, _entry(_ask()))
    store = engine.store()
    calls: list[int] = []

    class Flaky:
        def get(self, **kw: Any) -> Any:
            calls.append(1)
            if len(calls) == 1:
                raise ConnectionError("engine restarting")
            return store.get(**kw)

        put, delete = store.put, store.delete

    _deliver(engine, sink.url, clock, memory=Flaky())
    assert len(sink.got) == 1


def test_an_entry_the_child_never_manages_to_read_is_logged_as_a_failure(engine, sink, clock):
    class Down:
        def get(self, **_kw: Any) -> Any:
            raise ConnectionError("engine down")

    with capture_logs() as logs:
        _deliver(engine, sink.url, clock, memory=Down())
    [line] = [e for e in logs if e["event"] == "ask_notify_failed"]
    assert line["log_level"] == "error" and line["entry"] == ENTRY and sink.got == []


# ── the other writes that land on the board ────────────────────────────────


def test_a_merging_write_into_another_title_announces_that_entry(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    engine.add("threads", "conductor-old", _entry("needs_sam: none"))
    engine.merge_into = "conductor-old"
    row_id, action = engine.store().put_or_merge("threads", ENTRY, _entry(_ask()))
    assert action == "merged" and row_id > 0 and inline == ["conductor-old"] and len(sink.got) == 1


def test_a_merging_write_that_inserts_announces_its_own_title(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    _, action = engine.store().put_or_merge("threads", ENTRY, _entry(_ask()))
    assert action == "inserted" and inline == [ENTRY] and len(sink.got) == 1


def test_a_consolidating_merge_announces_the_entry_it_kept(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    keep = engine.add("threads", ENTRY, _entry("needs_sam: none"))
    engine.store().merge_memories(keep["id"], [999], _entry(_ask()))
    assert inline == [ENTRY] and len(sink.got) == 1


@pytest.mark.parametrize("content", ["a longer note", "Task: ship it", "the ask: was withdrawn"])
def test_a_merge_with_no_ask_line_reads_nothing_back(engine, sink, inline, src_user_settings, content):
    src_user_settings(ask_notify_url=sink.url)
    keep = engine.add("nexus", "note", "a note")
    engine.store().merge_memories(keep["id"], [999], content)
    assert engine.by_id_reads == 0 and inline == []


def test_a_merge_reads_nothing_back_when_the_setting_is_unset(engine, inline):
    keep = engine.add("threads", ENTRY, _entry("needs_sam: none"))
    engine.store().merge_memories(keep["id"], [999], _entry(_ask()))
    engine.merge_into = ENTRY
    engine.store().put_or_merge("threads", "other", _entry(_ask()))
    assert engine.by_id_reads == 0 and inline == []


@pytest.mark.parametrize("status", [403, 302], ids=["refused", "redirected"])
def test_an_answer_that_is_not_success_is_a_failure_and_is_not_retried(engine, sink, inline, src_user_settings, status):
    src_user_settings(ask_notify_url=sink.url)
    sink.status = status
    with capture_logs() as logs:
        _write(engine, _entry(_ask()))
    assert len(sink.got) == 1 and engine.notices() == []
    assert any(e["event"] == "ask_notify_failed" for e in logs)


def test_a_notifier_that_raises_does_not_fail_the_board_write(engine, monkeypatch, src_user_settings, sink):
    src_user_settings(ask_notify_url=sink.url)
    monkeypatch.setattr(ask_notify, "_spawn", lambda _t: (_ for _ in ()).throw(RuntimeError("boom")))
    with capture_logs() as logs:
        assert _write(engine, _entry(_ask())) > 0
    assert any(e["event"] == "ask_notify_hook_failed" for e in logs)


def test_a_replacing_write_announces_too_and_a_retitle_does_not_send_twice(sink, engine, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    store = engine.store()
    _write(engine, _entry(_ask()))

    def post(path: str, payload: dict, **_kw: Any) -> dict:
        engine.rows[(payload["project"], payload["title"])] = {"id": 9, **payload}
        return {"id": 9, "replaced_id": 1, "replaced_title": ENTRY, "replaced_content": "x"}

    store._post = post  # type: ignore[method-assign]  # the stand-in engine has no replaces echo of its own
    store.put_replacing("threads", "conductor-2", _entry(_ask()), ENTRY)
    assert inline == [ENTRY, "conductor-2"] and len(sink.got) == 1


# ── the sink's request ─────────────────────────────────────────────────────


def test_an_ntfy_url_publishes_text_over_https_with_headers():
    [ask] = ask_notify.blocking_asks("séance", _entry(_ask()))
    req = ask_notify.build_request("ntfy://ntfy.example/topic?title=lab&click=https://x.example/b", "séance", ask)
    assert req.full_url == "https://ntfy.example/topic" and req.get_method() == "POST"
    assert req.get_header("Title") == "lab: Blocking ask from s?ance: engine-fix"
    assert req.get_header("Priority") == "4" and req.get_header("Click") == "https://x.example/b"
    assert req.data is not None and "Ship the engine fix?" in req.data.decode()


def test_plain_http_to_this_machine_never_goes_through_a_proxy(sink, monkeypatch):
    seen: list[str] = []
    proxy = _Server(lambda method, path, _q, _b: (seen.append(path) or (200, {})))
    try:
        for name in ("http_proxy", "HTTP_PROXY"):
            monkeypatch.setenv(name, proxy.url)
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)
        [ask] = ask_notify.blocking_asks(ENTRY, _entry(_ask()))
        assert ask_notify._post(ask_notify.build_request(sink.url, ENTRY, ask)) is None
    finally:
        proxy.close()
    assert seen == [] and len(sink.got) == 1


# ── the real spawn and the real child ──────────────────────────────────────


def test_the_parent_starts_the_child_module_with_the_entry_title_only(engine, src_user_settings, monkeypatch, sink):
    calls: list[tuple] = []
    monkeypatch.setattr(work_reap_child, "spawn_detached", lambda *a: calls.append(a) or True)
    src_user_settings(ask_notify_url=sink.url)
    _write(engine, _entry(_ask()))
    assert calls == [("nexus.hooks.ask_notify", ENTRY)], "the URL is never on a command line"


def _child(engine: _Engine, sink: _Sink, tmp_path) -> "tuple[subprocess.CompletedProcess[str], str]":
    """``python -m nexus.hooks.ask_notify <entry>`` as the parent starts it, its waits cut to nothing."""
    engine.add("threads", ENTRY, _entry(_ask()))
    home = write_user_settings(tmp_path / "home", ask_notify_url=sink.url)
    driver = SRC_SEAM_PRELUDE + (
        "import runpy, time\ntime.sleep = lambda _s: None\n"
        "runpy.run_module('nexus.hooks.ask_notify', run_name='__main__', alter_sys=True)\n"
    )
    env = {**os.environ, **src_seam_env(home), "NX_SERVICE_URL": engine.server.url, "NX_SERVICE_TOKEN": "stub-token",
           "NEXUS_CONFIG_DIR": str(tmp_path / "config"),
           "NX_ALLOW_PROD_WRITE": "a stand-in engine inside this test"}
    done = subprocess.run(
        [sys.executable, "-c", driver, ENTRY], env=env, capture_output=True, text=True, encoding="utf-8", timeout=90,
    )
    log = tmp_path / "config" / "logs" / "hook.log"
    return done, log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""


def test_the_child_process_reads_the_entry_and_the_setting_and_sends(engine, sink, tmp_path):
    done, _log = _child(engine, sink, tmp_path)
    assert done.returncode == 0, done.stderr
    assert [g["body"]["ask"] for g in sink.got] == ["engine-fix"], done.stderr
    assert engine.notice()["state"] == "sent"


def test_the_child_logs_a_failure_to_hook_log_without_the_url(engine, sink, tmp_path):
    sink.status = 403
    done, log = _child(engine, sink, tmp_path)
    assert done.returncode == 0, done.stderr
    assert "ask_notify_failed" in log and "HTTP 403" in log, (log, done.stderr)
    assert sink.url not in log and "/hook" not in log.replace("hook.log", "")
