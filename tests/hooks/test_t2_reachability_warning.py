# SPDX-License-Identifier: AGPL-3.0-or-later
"""``t2_prefix_scan.reachability_warning``: the fire-only SessionStart line that survives the removal of the T2 scan from SessionStart.

The scan carried the nexus-8fvp2 contract: a T2 that cannot be reached, or whose freshest entry is stale, is never silent. With
the scan no longer injected, this probe (one namespace listing, nothing rendered) keeps that signal at session start. It
returns ``""`` when T2 is healthy, which is the common case, so it costs a start nothing in bytes.
"""
from __future__ import annotations

import gc
import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from nexus.db.t2.http_memory_store import HttpMemoryStore
from nexus.hooks import t2_prefix_scan


def _stamp(days_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Store:
    closed = False

    def __init__(self, rows=None, error: BaseException | None = None) -> None:
        self.rows, self.error, self.asked = rows or [], error, []

    def get_projects_with_prefix(self, prefix):
        self.asked.append(prefix)
        if self.error:
            raise self.error
        return self.rows

    def close(self) -> None:
        self.closed = True


def _patch(monkeypatch, store=None, construct_error: BaseException | None = None) -> list:
    calls: list = []
    monkeypatch.setattr(t2_prefix_scan, "configure_hook_logging", lambda: calls.append("configured"))

    def make(**kw):
        if construct_error:
            raise construct_error
        return store

    monkeypatch.setattr(t2_prefix_scan, "HttpMemoryStore", make)
    return calls


def test_healthy_and_fresh_is_silent_and_the_store_is_closed(monkeypatch) -> None:
    store = _Store([{"project": "nexus", "last_updated": _stamp(1)}])
    _patch(monkeypatch, store)
    assert t2_prefix_scan.reachability_warning("nexus") == ""
    assert store.asked == ["nexus"] and store.closed


def test_no_namespaces_is_a_genuinely_empty_t2_and_silent(monkeypatch) -> None:
    _patch(monkeypatch, _Store([]))
    assert t2_prefix_scan.reachability_warning("nexus") == ""


def test_an_unreachable_engine_at_construction_is_a_visible_line(monkeypatch) -> None:
    _patch(monkeypatch, construct_error=RuntimeError("nexus-service endpoint is not resolvable"))
    out = t2_prefix_scan.reachability_warning("nexus")
    assert out.startswith("WARNING: T2 memory unreachable: ") and "not resolvable" in out


def test_an_unreachable_engine_at_the_listing_is_a_visible_line_and_the_store_closes(monkeypatch) -> None:
    store = _Store(error=httpx.ConnectError("refused"))
    _patch(monkeypatch, store)
    assert t2_prefix_scan.reachability_warning("nexus").startswith("WARNING: T2 memory unreachable: ")
    assert store.closed


def test_a_stale_freshest_entry_warns_with_the_scans_own_wording(monkeypatch) -> None:
    _patch(monkeypatch, _Store([{"project": "nexus", "last_updated": _stamp(60)}]))
    out = t2_prefix_scan.reachability_warning("nexus")
    assert out.startswith("WARNING: T2 memory freshest entry is 60d old")


def test_the_line_is_one_capped_line_whatever_the_exception_says(monkeypatch) -> None:
    _patch(monkeypatch, construct_error=RuntimeError("boom\n" + "x" * 5000))
    out = t2_prefix_scan.reachability_warning("nexus")
    assert "\n" not in out and len(out.encode("utf-8")) <= t2_prefix_scan.REACHABILITY_LINE_MAX


def test_an_empty_project_asks_nothing(monkeypatch) -> None:
    store = _Store([])
    _patch(monkeypatch, store)
    assert t2_prefix_scan.reachability_warning("") == "" and store.asked == []


def test_logging_is_configured_before_the_store_is_touched(monkeypatch) -> None:
    """A hook process only: the probe imports the T2 client, whose ambient structlog lines would otherwise reach stdout."""
    order: list[str] = []
    monkeypatch.setattr(t2_prefix_scan, "configure_hook_logging", lambda: order.append("log"))
    monkeypatch.setattr(t2_prefix_scan, "HttpMemoryStore", lambda **k: order.append("store") or _Store([]))
    t2_prefix_scan.reachability_warning("nexus")
    assert order == ["log", "store"]


def test_a_connect_that_times_out_once_during_an_endpoint_restart_is_re_sent_and_the_line_stays_silent(
        monkeypatch) -> None:
    """The probe's deadline (two request timeouts plus the re-resolve margin) has to hold the client's self-heal re-send of an
    attempt that timed out, now that the client does not send a timed-out read past the deadline: a restarting engine whose
    first connect times out and whose second answers is a healthy T2, not 'unreachable' (nexus-c6t9v.1.12). Real store, real
    engine on port 0, one stalled attempt as a dead endpoint gives it."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            pass

        def do_GET(self) -> None:  # noqa: N802
            raw = json.dumps([{"project": "nexus", "last_updated": _stamp(1)}]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    monkeypatch.setenv("NX_SERVICE_URL", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setenv("NX_SERVICE_TOKEN", "test-service-token")
    # The request timeout, which the stalled attempt spends whole. The gate's slack is the deadline's margin whatever this is
    # (the deadline is 2t + margin and the stall is t), so a deadline without the margin fails here at any t; t sizes only the
    # re-send's own wait for a loopback GET, which takes milliseconds.
    attempt_s = 1.0
    monkeypatch.setenv("NX_T2_SCAN_TIMEOUT_S", str(attempt_s))
    monkeypatch.setattr(t2_prefix_scan, "configure_hook_logging", lambda: None)
    attempts: list[int] = []

    def make(**kw):
        store = HttpMemoryStore(**kw)
        real = store._request_once

        def once(method, path, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                threading.Event().wait(attempt_s)           # the attempt spends its whole timeout, then fails to connect
                raise httpx.ConnectTimeout("timed out")
            return real(method, path, **kwargs)

        store._request_once = once
        return store

    monkeypatch.setattr(t2_prefix_scan, "HttpMemoryStore", make)
    # No collection while the deadline runs. In an xdist worker that has run thousands of tests (about 1.2M live objects) a
    # gen-2 collection stops every thread for 0.4 to 1.4 s (measured on a 2-core lab grant). One landing before the gate eats
    # the 1.0 s margin and the re-send is skipped; one landing in the re-send times out its GET. Both print "timed out"
    # (develop run 51199938931, shard 3/6). The hook runs in a fresh process with a small heap, where the probe spends 20-60 ms
    # outside the stalled attempt, so the pause is the worker's and not the product's.
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        out = t2_prefix_scan.reachability_warning("nexus")
    finally:
        if gc_was_enabled:
            gc.enable()
        server.shutdown()
        server.server_close()
        thread.join(5.0)
    assert len(attempts) == 2, f"the re-send was skipped ({len(attempts)} attempt): {out!r}"
    assert out == "", f"the re-send was sent and failed: {out!r}"
