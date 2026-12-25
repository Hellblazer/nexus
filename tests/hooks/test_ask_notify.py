# SPDX-License-Identifier: AGPL-3.0-or-later
"""A blocking ask written to the threads board is sent to the user's ``ask_notify_url`` once per ask id and version.

Real HTTP on both sides: the real ``HttpMemoryStore`` talks to a local stand-in for the engine's three memory routes, and
the notification is received by a local server standing in for the user's sink. Only the process spawn is replaced (run
in-process, or in a child through ``audience_harness``), because a child cannot reach the account-home seam.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from structlog.testing import capture_logs

from nexus.db.t2.http_memory_store import HttpMemoryStore
from nexus.hooks import ask_notify, work_reap_child
from tests.hooks.audience_harness import SRC_SEAM_PRELUDE, src_seam_env, write_user_settings

ENTRY = "conductor"


def _ask(ask_id: str = "engine-fix", *, blocking: str = "yes", after: str = "", question: str = "Ship the engine fix?") -> str:
    lines = [
        f"ask: {ask_id}", "asked: 2026-12-24T20:00", f"question: {question}", "context: the release is held",
        "option: yes", "option: no", "reversible: yes", f"blocking: {blocking}",
    ]
    if after:
        lines.append(f"after: {after}")
    return "\n".join(lines)


def _entry(*asks: str, state: str = "waiting") -> str:
    return "\n".join(["identity: i12", "## the release", f"state: {state}", *asks])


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
    """The three memory routes the store and the notifier use, over a dict."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.server = _Server(self._handle)

    def _handle(self, method: str, path: str, query: dict, body: dict) -> tuple[int, Any]:
        if path == "/v1/memory/put":
            row = {"id": len(self.rows) + 1, **body}
            self.rows[(body["project"], body["title"])] = row
            return 200, {"id": row["id"]}
        key = (query.get("project", ""), query.get("title", ""))
        if path == "/v1/memory/get":
            return (200, self.rows[key]) if key in self.rows else (404, {"error": "not_found"})
        if path == "/v1/memory/delete":
            return 200, {"deleted": self.rows.pop(key, None) is not None}
        return 404, {"error": "no route"}

    def store(self) -> HttpMemoryStore:
        return HttpMemoryStore(base_url=self.server.url, _token="stub-token")

    def notices(self) -> list[str]:
        return sorted(t for p, t in self.rows if p == ask_notify.NOTICE_PROJECT)


class _Sink:
    def __init__(self) -> None:
        self.got: list[dict[str, Any]] = []
        self.status = 200
        self.server = _Server(self._handle)

    def _handle(self, method: str, path: str, query: dict, body: dict) -> tuple[int, Any]:
        self.got.append({"method": method, "path": path, "body": body})
        return self.status, {}

    @property
    def url(self) -> str:
        return self.server.url + "/hook"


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
def inline(monkeypatch, engine):
    """Run what the detached child would do, in this process, at the moment the parent would spawn it."""
    spawned: list[str] = []

    def spawn(title: str) -> bool:
        spawned.append(title)
        url = ask_notify.ask_notify_url()
        assert url is not None
        ask_notify.deliver(title, url=url, memory=engine.store(), sleep=lambda _s: None)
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


def test_a_changed_ask_is_a_new_version_and_is_sent_again(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    _write(engine, _entry(_ask()))
    _write(engine, _entry(_ask(question="Ship the engine fix tonight?")))
    assert len(sink.got) == 2 and len(engine.notices()) == 2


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


@pytest.mark.parametrize("content, ask_id", [
    (_entry(_ask(blocking="yes (holds the release)")), "engine-fix"),
    (_entry(_ask("Engine Fix")), "Engine Fix"),
    (_entry("ask: engine-fix\nstate: held\nquestion: Ship it?\nblocking: yes"), "engine-fix"),
], ids=["blocking-neither-yes-nor-no", "bad-id", "split-by-a-thread-field"])
def test_an_ask_the_board_cannot_read_as_written_is_logged_not_sent(engine, sink, inline, src_user_settings, content, ask_id):
    src_user_settings(ask_notify_url=sink.url)
    with capture_logs() as logs:
        assert _write(engine, content) > 0
    assert inline == [] and sink.got == []
    [line] = [e for e in logs if e["event"] == "ask_notify_unreadable"]
    assert line["log_level"] == "warning" and line["ask"] == ask_id and line["entry"] == ENTRY and line["reason"]


# ── failure never reaches the board write ──────────────────────────────────


def test_a_sink_that_refuses_is_logged_and_the_next_rewrite_tries_again(engine, sink, inline, src_user_settings):
    src_user_settings(ask_notify_url=sink.url)
    sink.status = 500
    with capture_logs() as logs:
        row_id = _write(engine, _entry(_ask()))
    assert row_id > 0 and engine.rows[("threads", ENTRY)]
    assert len(sink.got) == 3, "a 5xx is tried three times"
    assert engine.notices() == [], "an unsent ask keeps no record, so a later write can send it"
    failed = [e for e in logs if e["event"] == "ask_notify_failed"]
    assert failed and failed[0]["log_level"] == "error" and sink.url not in json.dumps(failed, default=str)
    sink.status = 200
    _write(engine, _entry(_ask()))
    assert len(sink.got) == 4 and len(engine.notices()) == 1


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


# ── the real spawn and the real child ──────────────────────────────────────


def test_the_parent_starts_the_child_module_with_the_entry_title_only(engine, src_user_settings, monkeypatch, sink):
    calls: list[tuple] = []
    monkeypatch.setattr(work_reap_child, "spawn_detached", lambda *a: calls.append(a) or True)
    src_user_settings(ask_notify_url=sink.url)
    _write(engine, _entry(_ask()))
    assert calls == [("nexus.hooks.ask_notify", ENTRY)], "the URL is never on a command line"


def test_the_child_process_reads_the_entry_and_the_setting_and_sends(engine, sink, tmp_path):
    engine.store().put(project="nexus", title="unused", content="x")
    engine.rows[("threads", ENTRY)] = {"id": 7, "project": "threads", "title": ENTRY, "content": _entry(_ask())}
    home = write_user_settings(tmp_path / "home", ask_notify_url=sink.url)
    driver = SRC_SEAM_PRELUDE + "import sys\nfrom nexus.hooks.ask_notify import main\nsys.exit(main(sys.argv[1:]))\n"
    env = {**os.environ, **src_seam_env(home), "NX_SERVICE_URL": engine.server.url, "NX_SERVICE_TOKEN": "stub-token",
           "NX_ALLOW_PROD_WRITE": "a stand-in engine inside this test"}
    done = subprocess.run(
        [sys.executable, "-c", driver, ENTRY], env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert [g["body"]["ask"] for g in sink.got] == ["engine-fix"], done.stderr
    assert len(engine.notices()) == 1
