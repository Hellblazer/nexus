# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
# owner: plugin
# guards: nexus-8fvp2, RDR-158; conexus/hooks/scripts,sn/hooks/scripts,src/nexus
# class: A
"""``nexus.hooks.t2_prefix_scan.scan()`` over the engine's T2 HTTP API.

nexus-8fvp2: T2 moved to Postgres (behind the engine's ``/v1/memory`` HTTP
API) at RDR-158 P4; the plugin script this module was ported from was
frozen reading a dead SQLite file for six weeks with zero signal. The
behaviour pinned here survived the port (RDR-215 bead nexus-b5ugt) and the
plugin copy's deletion (nexus-z9cz2): entries render per namespace, a
reachability failure is a visible warning and never a silent empty, a
stale freshest entry warns alongside the data, one bad namespace does not
discard the others, and the namespace count and wall-clock budget bound
the fetch loop.

Endpoint and credential resolution are not re-pinned here. The plugin
copy carried its own stdlib re-implementation of them, and its tests went
with it; the wheel module reaches the shared resolver through
``HttpMemoryStore``, which has its own suites.

``scan()`` runs in a SUBPROCESS against a mock engine on a real socket, for
the reason ``test_t2_prefix_scan_stdout.py`` gives: it configures
structlog on entry, which must not reconfigure this test process.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from nexus.hooks import t2_prefix_scan as mod
from nexus.hooks.t2_prefix_scan import _SNIPPET_LIMIT
from tests._child_encoding import PYTHON_CHILD_ENCODING

_TOKEN = "test-bearer-token"
_TS_FMT = "%Y-%m-%dT%H:%M:%SZ"

#: The probe reports how long ``scan()`` itself took on stderr, so a timing
#: assertion measures the scan and not the child's interpreter start and
#: imports, which cost about 0.7s more on the Windows runner than on a Mac
#: (nexus-3fme8: 2.21s against a 2.2s bound with the clamp working).
_SCAN_PROBE = (
    "import sys, time\n"
    "from nexus.hooks.t2_prefix_scan import scan\n"
    "t0 = time.monotonic()\n"
    "out = scan(sys.argv[1])\n"
    "sys.stderr.write('\\nSCAN_SECONDS=%.3f\\n' % (time.monotonic() - t0))\n"
    "sys.stdout.write(out)\n"
)

#: The same probe with ``HttpMemoryStore._get`` (the request layer BELOW ``get``)
#: wrapped so each ``/v1/memory/get`` request reports the ``timeout`` and
#: ``retry_read_timeout`` it was handed. Recording below ``get`` makes a ``get`` that
#: drops or rewrites the timeout visible. The clamp is a property of those
#: arguments, not of how long a loaded host takes to run the scan around them.
_SCAN_PROBE_RECORDING_GET = (
    "import sys\n"
    "from nexus.db.t2.http_memory_store import HttpMemoryStore\n"
    "_real_get = HttpMemoryStore._get\n"
    "def _get(self, path, params=None, **kw):\n"
    "    if path == '/v1/memory/get':\n"
    "        sys.stderr.write('\\nGET_CALL timeout=%r retry=%r\\n' % (\n"
    "            kw.get('timeout'), kw.get('retry_read_timeout', True)))\n"
    "    return _real_get(self, path, params, **kw)\n"
    "HttpMemoryStore._get = _get\n"
) + _SCAN_PROBE


# ── Mock engine ──────────────────────────────────────────────────────────────


class _MockMemoryEngine:
    """Minimal stand-in for the Java engine's ``/v1/memory`` HTTP surface.

    Serves the GET routes ``scan()`` calls through ``HttpMemoryStore``:
    ``/v1/memory/projects?prefix=`` (namespace discovery),
    ``/v1/memory/list?project=`` (nexus-fow78: the scoped per-namespace
    ranking — title/timestamp only, no content), and
    ``/v1/memory/get?project=&title=`` (targeted per-entry content fetch,
    issued only for the ranks that actually render a snippet).
    ``/v1/memory/all?project=`` — the retired full-content-dump route the
    fetch loop used before nexus-fow78 — is also served so a probe can
    assert it is never called. Any other path is a 404.
    """

    def __init__(
        self,
        projects: list[dict[str, str]],
        entries_by_project: dict[str, list[dict[str, str]]],
        *,
        expected_token: str = _TOKEN,
        fail_projects: set[str] | None = None,
        get_sleep_seconds: float = 0.0,
    ) -> None:
        self.projects = projects
        self.entries_by_project = entries_by_project
        self.expected_token = expected_token
        #: nexus-eg6qe: projects in this set get a 500 from /v1/memory/list,
        #: simulating a single bad/slow namespace mid-scan.
        self.fail_projects = fail_projects or set()
        #: nexus-8t9w8: deterministically reproduces a slow-but-working
        #: /v1/memory/get (the per-entry content fetch) -- mirrors
        #: the sleep_seconds idiom of the bd-close gate's fakes (deleted). Deliberately NOT applied to /v1/memory/list, so a test
        #: can isolate the get-call clamp from the list-call clamp.
        self.get_sleep_seconds = get_sleep_seconds
        self.requests: list[str] = []

        engine = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — stdlib signature
                pass  # silence request logging in test output

            def do_GET(self) -> None:  # noqa: N802 — stdlib method name
                engine.requests.append(self.path)
                if self.headers.get("Authorization") != f"Bearer {engine.expected_token}":
                    self._send_json(401, {"error": "unauthorized"})
                    return
                parsed = urlsplit(self.path)
                params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                if parsed.path == "/v1/memory/projects":
                    prefix = params.get("prefix", "")
                    rows = [p for p in engine.projects if p["project"].startswith(prefix)]
                    self._send_json(200, rows)
                elif parsed.path == "/v1/memory/list":
                    project = params.get("project", "")
                    if project in engine.fail_projects:
                        self._send_json(500, {"error": "simulated namespace failure"})
                        return
                    rows = engine.entries_by_project.get(project, [])
                    summaries = [
                        {
                            "id": idx,
                            "project": project,
                            "title": r["title"],
                            "agent": "",
                            "timestamp": r["timestamp"],
                        }
                        for idx, r in enumerate(rows)
                    ]
                    self._send_json(200, summaries)
                elif parsed.path == "/v1/memory/get":
                    if engine.get_sleep_seconds:
                        time.sleep(engine.get_sleep_seconds)
                    project = params.get("project", "")
                    title = params.get("title", "")
                    rows = engine.entries_by_project.get(project, [])
                    match = next((r for r in rows if r["title"] == title), None)
                    if match is None:
                        self._send_json(404, {"error": "not found"})
                        return
                    self._send_json(200, {**match, "project": project})
                elif parsed.path == "/v1/memory/all":
                    # Retired fetch path (pre-nexus-fow78) — served only so a
                    # test can assert it is never hit; not used by scan().
                    project = params.get("project", "")
                    if project in engine.fail_projects:
                        self._send_json(500, {"error": "simulated namespace failure"})
                        return
                    self._send_json(200, engine.entries_by_project.get(project, []))
                else:
                    self._send_json(404, {"error": "not found"})

            def _send_json(self, code: int, payload: object) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class _Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address) -> None:  # noqa: ANN001
                # A get_sleep_seconds request outlives the client that timed out on it and
                # outlives close() too (shutdown() does not join request threads), so its
                # late write hits a closed socket. The default handler prints that traceback
                # to stderr, inside whichever test runs next on this worker.
                if isinstance(sys.exc_info()[1], ConnectionError):
                    return
                super().handle_error(request, client_address)

        self._server = _Server(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def mock_engine():
    engines: list[_MockMemoryEngine] = []

    def _make(
        projects: list[dict[str, str]],
        entries_by_project: dict[str, list[dict[str, str]]] | None = None,
        **kwargs: object,
    ) -> _MockMemoryEngine:
        engine = _MockMemoryEngine(projects, entries_by_project or {}, **kwargs)  # type: ignore[arg-type]
        engines.append(engine)
        return engine

    yield _make
    for engine in engines:
        engine.close()


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(_TS_FMT)


def _entry(title: str, content: str, timestamp: datetime) -> dict[str, str]:
    return {"title": title, "content": content, "timestamp": _iso(timestamp)}


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── Invocation helper ──────────────────────────────────────────────────────


def _run(
    project_name: str,
    *,
    config_dir: Path,
    env: dict[str, str] | None = None,
    probe: str = _SCAN_PROBE,
) -> str:
    """Run ``scan(project_name)`` in a child interpreter and return what it
    returned. Isolated from any ambient ``NX_SERVICE_*`` env (the suite's
    own substrate fixtures set it) and from the real config dir and home,
    so no live engine or lease on this box can answer."""
    full_env = {k: v for k, v in os.environ.items() if not k.startswith("NX_SERVICE_")}
    full_env["NEXUS_CONFIG_DIR"] = str(config_dir)
    full_env["HOME"] = str(config_dir)
    full_env.update(env or {})
    result = subprocess.run(
        [sys.executable, "-c", probe, project_name],
        capture_output=True,
        text=True, encoding=PYTHON_CHILD_ENCODING,
        env=full_env,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, (
        f"scan exit {result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"
    )
    _last_scan_seconds[0] = float(re.findall(r"SCAN_SECONDS=([0-9.]+)", result.stderr)[-1])
    # Raw tokens, not floats: a None or non-numeric timeout must reach the
    # test as itself and fail it, not drop out of a numeric-only regex.
    _last_get_calls[:] = re.findall(r"GET_CALL timeout=(\S+) retry=(\S+)", result.stderr)
    _last_get_call_markers[0] = result.stderr.count("GET_CALL")
    return result.stdout


#: How long the last ``_run``'s ``scan()`` took inside the child.
_last_scan_seconds: list[float] = [0.0]

#: (timeout, retry_read_timeout) as the raw repr tokens the probe wrote, one per
#: /v1/memory/get request in the last _run that used _SCAN_PROBE_RECORDING_GET, plus
#: the count of GET_CALL markers on stderr (so a line the regex cannot parse is a
#: count mismatch, not a silent omission).
_last_get_calls: list[tuple[str, str]] = []
_last_get_call_markers: list[int] = [0]


def _engine_env(engine: _MockMemoryEngine, **extra: str) -> dict[str, str]:
    return {"NX_SERVICE_URL": engine.base_url, "NX_SERVICE_TOKEN": _TOKEN, **extra}


# ── Happy path ───────────────────────────────────────────────────────────────


def test_runs_over_http_and_surfaces_entries(tmp_path: Path, mock_engine) -> None:
    """Talks HTTP, never SQLite; surfaces entries under per-namespace labels."""
    now = _now()
    engine = mock_engine(
        projects=[
            {"project": "nexus", "last_updated": _iso(now)},
            {"project": "nexus_rdr", "last_updated": _iso(now - timedelta(hours=1))},
        ],
        entries_by_project={
            "nexus": [
                _entry("release-5-3-0-validation", "Validated 5.3.0 release pipeline end-to-end.", now),
                _entry("rdr-memory-audit", "Audited 17 RDR memories; 9 stale; refreshed.", now - timedelta(minutes=30)),
            ],
            "nexus_rdr": [
                _entry("rdr-129", "RDR-129 closed 2026-05-27; T2 daemon write-path hardening.", now - timedelta(hours=1)),
            ],
        },
    )
    out = _run("nexus", config_dir=tmp_path, env=_engine_env(engine))
    assert "### T2 Memory" in out
    assert "release-5-3-0-validation" in out
    assert "rdr-memory-audit" in out
    assert "### T2 Memory (rdr)" in out
    assert "rdr-129" in out
    assert "WARNING" not in out
    assert any("/v1/memory/projects" in p for p in engine.requests)
    assert any("/v1/memory/list" in p for p in engine.requests)
    assert not [r for r in engine.requests if "/v1/memory/all" in r]


def test_recency_ordering_within_namespace(tmp_path: Path, mock_engine) -> None:
    """Entries inside a namespace appear in the order the engine returns
    them (server-side DESC — MemoryRepository.getAll)."""
    now = _now()
    engine = mock_engine(
        projects=[{"project": "nexus", "last_updated": _iso(now)}],
        entries_by_project={
            "nexus": [
                _entry("release-5-3-0-validation", "newer", now),
                _entry("rdr-memory-audit", "older", now - timedelta(minutes=30)),
            ],
        },
    )
    out = _run("nexus", config_dir=tmp_path, env=_engine_env(engine))
    assert out.index("release-5-3-0-validation") < out.index("rdr-memory-audit")


# ── Two-arm freshness assert (nexus-8fvp2 enlargement (d)) ──────────────────


def test_empty_t2_is_not_confused_with_unreachable(tmp_path: Path, mock_engine) -> None:
    """nexus-8fvp2 enlargement (b): reachable engine, zero matching
    namespaces (a fresh install's genuinely empty T2) is a clean empty
    result, never rendered as (or alongside) an unreachable warning."""
    engine = mock_engine(projects=[])
    out = _run("unknown_project_xyz", config_dir=tmp_path, env=_engine_env(engine))
    assert out == ""
    assert any("/v1/memory/projects" in p for p in engine.requests), (
        "empty output proves nothing unless the engine was actually asked"
    )


@pytest.mark.t2_tenant
def test_unreachable_arm_warns_when_no_endpoint_resolvable(tmp_path: Path) -> None:
    """Arm 1: no env, a config dir that does not exist yet, no lease (fresh
    install / no supervisor running) -> a VISIBLE warning line, never the
    pre-fix silent no-op."""
    out = _run("nexus", config_dir=tmp_path / "does-not-exist-yet", env={})
    assert "WARNING" in out
    assert "unreachable" in out.lower()


def test_unreachable_arm_warns_on_connection_refused(tmp_path: Path) -> None:
    """Arm 1: endpoint resolves (env is set) but nothing is listening ->
    still a visible warning, not a silent empty result."""
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    out = _run(
        "nexus",
        config_dir=tmp_path,
        env={"NX_SERVICE_URL": f"http://127.0.0.1:{port}", "NX_SERVICE_TOKEN": _TOKEN},
    )
    assert "WARNING" in out
    assert "unreachable" in out.lower()


def test_stale_arm_warns_but_still_shows_entries(tmp_path: Path, mock_engine) -> None:
    """Arm 2: reachable, has entries, but the freshest is older than the
    threshold -> a visible warning line ALONGSIDE the (still-shown) data."""
    stale_ts = _now() - timedelta(days=40)
    engine = mock_engine(
        projects=[{"project": "nexus", "last_updated": _iso(stale_ts)}],
        entries_by_project={"nexus": [_entry("old-entry", "This is old.", stale_ts)]},
    )
    out = _run(
        "nexus", config_dir=tmp_path, env=_engine_env(engine, NX_T2_SCAN_STALE_DAYS="14")
    )
    assert "WARNING" in out
    assert "d old" in out  # the "Nd old" phrasing
    assert "old-entry" in out  # data is still surfaced, not dropped


def test_fresh_entries_produce_no_staleness_warning(tmp_path: Path, mock_engine) -> None:
    now = _now()
    engine = mock_engine(
        projects=[{"project": "nexus", "last_updated": _iso(now)}],
        entries_by_project={"nexus": [_entry("fresh-entry", "Recent.", now)]},
    )
    out = _run(
        "nexus", config_dir=tmp_path, env=_engine_env(engine, NX_T2_SCAN_STALE_DAYS="14")
    )
    assert "WARNING" not in out
    assert "fresh-entry" in out


# ── Bounded, failure-isolated fetch loop ─────────────────────────────────────


def test_one_bad_namespace_does_not_discard_others(tmp_path: Path, mock_engine) -> None:
    """A failure fetching namespace N's entries must not discard the
    already-rendered output from namespaces before it — the pre-fix outer
    try/except around the whole scan wiped everything on ANY namespace's
    failure (nexus-eg6qe). Namespace order here matters: the failing
    namespace sits BETWEEN two good ones."""
    now = _now()
    engine = mock_engine(
        projects=[
            {"project": "nexus", "last_updated": _iso(now)},
            {"project": "nexus_bad", "last_updated": _iso(now - timedelta(minutes=1))},
            {"project": "nexus_rdr", "last_updated": _iso(now - timedelta(minutes=2))},
        ],
        entries_by_project={
            "nexus": [_entry("good-entry-before", "First good namespace.", now)],
            "nexus_rdr": [
                _entry("good-entry-after", "Third namespace, still good.", now - timedelta(minutes=2)),
            ],
        },
        fail_projects={"nexus_bad"},
    )
    out = _run("nexus", config_dir=tmp_path, env=_engine_env(engine))
    assert "good-entry-before" in out
    assert "good-entry-after" in out
    assert "WARNING" in out
    assert "nexus_bad" in out


def test_namespace_count_is_capped(tmp_path: Path, mock_engine) -> None:
    """More matching namespaces than ``_MAX_NAMESPACES`` (5) — only the
    most-recent 5 get a per-namespace ``/v1/memory/list`` fetch; the rest
    are reported as skipped rather than silently driving an unbounded
    number of sequential HTTP round-trips (nexus-9xado)."""
    now = _now()
    projects = [
        {"project": f"nexus_ns{i}", "last_updated": _iso(now - timedelta(minutes=i))}
        for i in range(8)
    ]
    entries = {p["project"]: [_entry(f"entry-{p['project']}", "content", now)] for p in projects}
    engine = mock_engine(projects=projects, entries_by_project=entries)
    out = _run("nexus", config_dir=tmp_path, env=_engine_env(engine))
    list_requests = [r for r in engine.requests if "/v1/memory/list" in r]
    assert 0 < len(list_requests) <= 5
    assert "not checked" in out
    assert not [r for r in engine.requests if "/v1/memory/all" in r]


def test_scan_budget_stops_the_fetch_loop(tmp_path: Path, mock_engine) -> None:
    """A zero scan budget must stop the per-namespace loop before issuing
    any fetch and say so visibly — proves the wall-clock budget is enforced
    independent of ``_HARD_CAP`` (nexus-9xado)."""
    now = _now()
    projects = [
        {"project": f"nexus_ns{i}", "last_updated": _iso(now - timedelta(minutes=i))}
        for i in range(3)
    ]
    entries = {p["project"]: [_entry(f"entry-{p['project']}", "content", now)] for p in projects}
    engine = mock_engine(projects=projects, entries_by_project=entries)
    out = _run("nexus", config_dir=tmp_path, env=_engine_env(engine, NX_T2_SCAN_BUDGET_S="0"))
    assert "scan budget exceeded" in out
    assert not [r for r in engine.requests if "/v1/memory/list" in r]
    assert not [r for r in engine.requests if "/v1/memory/all" in r]


def test_get_call_timeout_is_clamped_to_the_remaining_scan_budget(
    tmp_path: Path, mock_engine
) -> None:
    """Critic follow-up on nexus-fow78/9b038bfae: a degraded
    ``/v1/memory/get`` must not burn the FULL configured
    ``NX_T2_SCAN_TIMEOUT_S`` ceiling once most of the whole-scan budget
    is already spent -- the same stacking-timeout defect
    a ``_stamp_ids`` fix once closed for the (deleted) bd-close gate.

    ``/v1/memory/list`` answers instantly (isolating the get-call clamp
    from the list-call clamp); ``/v1/memory/get`` sleeps 5.0s, longer
    than both the 2.5s scan budget and the 4.0s configured ceiling (2.5 s, not
    1.5 s, so the instant list call has 2 s of slack under load before the 0.5 s
    call floor would leave no get at all, nexus-dr57n). With
    the fetch clamped to what's left of the budget (and
    ``retry_read_timeout=False``, so the clamped timeout is not silently
    retried and doubled), the first snippet attempt gives up at ~2.5s
    (not the full 4.0s ceiling, and nowhere near 2x that from a retry)
    and the existing per-entry deadline gate then renders the remaining
    entries title-only rather than issuing further calls.

    The test asserts on the ``timeout`` and ``retry_read_timeout`` the
    ``get`` call RECEIVED, recorded by the probe, not on how long the scan
    took (nexus-ys8a4 / nexus-frfeh): a wall-clock bound just above the 1.5s
    budget measured 2.295s on a loaded chas run and 2.313s on Windows, while
    the clamp itself was working. The unclamped code hands ``get`` the full
    3.0s ceiling, and the default retry would double the wait; neither
    depends on host speed.
    """
    now = _now()
    engine = mock_engine(
        projects=[{"project": "nexus", "last_updated": _iso(now)}],
        entries_by_project={
            "nexus": [
                _entry(f"entry-{i}", f"Content {i}", now - timedelta(seconds=i))
                for i in range(3)
            ],
        },
        get_sleep_seconds=5.0,
    )
    t0 = time.monotonic()
    out = _run(
        "nexus",
        config_dir=tmp_path,
        env=_engine_env(
            engine,
            NX_T2_SCAN_BUDGET_S="2.5",
            NX_T2_SCAN_TIMEOUT_S="4.0",
        ),
        probe=_SCAN_PROBE_RECORDING_GET,
    )
    assert time.monotonic() - t0 < 30  # the child as a whole: a hang guard only
    assert "entry-0" in out  # the freshest entry's title still renders
    # Exactly one request: the 5.0s sleep always outlasts the 2.5s clamp, so the
    # first snippet attempt spends the whole budget and the per-entry deadline gate
    # renders the other two entries title-only. A second request means the gate is gone.
    assert _last_get_call_markers[0] == len(_last_get_calls), (
        f"{_last_get_call_markers[0]} GET_CALL lines on stderr but {len(_last_get_calls)} "
        "parsed; a timeout or retry token the probe wrote is malformed"
    )
    assert len(_last_get_calls) == 1, (
        f"expected exactly 1 /v1/memory/get request, saw {_last_get_calls}; the scan "
        "budget is spent after the first attempt, so later entries must render title-only"
    )
    ((raw_timeout, raw_retry),) = _last_get_calls
    try:
        timeout = float(raw_timeout)
    except ValueError:
        pytest.fail(f"the get request carried timeout={raw_timeout}: the clamp was dropped")
    assert timeout <= 2.5, (
        f"the get request was handed timeout={timeout}s, not clamped to the remaining "
        "scan budget (<= 2.5s) but closer to the 4.0s configured ceiling"
    )
    assert raw_retry == "False", "a clamped timeout must not be retried (it would double the wait)"


class _FakeClock:
    """A monotonic clock the test moves by hand, so a budget edge is exact."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


class _EarlyTimeoutStore:
    """Stands in for ``HttpMemoryStore``: one namespace of three entries whose
    ``get`` times out and returns ``early_by`` seconds BEFORE the scan budget
    is spent, the way a socket read timeout can on Windows (``select`` waking
    a timer tick ahead of ``time.monotonic``)."""

    def __init__(self, clock: _FakeClock, budget_end: float, early_by: float) -> None:
        self._clock = clock
        self._budget_end = budget_end
        self._early_by = early_by
        self.get_timeouts: list[float] = []
        self.list_calls = 0

    def list_entries(self, **_: object) -> list[dict[str, str]]:
        self.list_calls += 1
        return [{"title": f"entry-{i}", "timestamp": "2026-01-01T00:00:00Z"} for i in range(3)]

    def get(self, *, timeout: float, **_: object) -> dict[str, str]:
        self.get_timeouts.append(timeout)
        self._clock.now = self._budget_end - self._early_by
        raise httpx.ReadTimeout("simulated early read timeout")


@pytest.mark.parametrize("early_by", [0.0, 0.002, 0.016, 0.4])
def test_a_read_timeout_that_ends_just_short_of_the_budget_issues_no_second_get(
    monkeypatch: pytest.MonkeyPatch, early_by: float
) -> None:
    """nexus-dr57n. The first ``get`` is clamped to the whole budget, so its
    timeout ends at the budget edge; a clock or socket that lets it end a few
    milliseconds early left a sliver of budget, the old gate
    (``monotonic() < deadline``) let a second ``get`` through, and the clamp
    floor handed it the 0.5s floor, outrunning the budget. A call is only
    issued when the floor still fits in what is left."""
    clock = _FakeClock()
    monkeypatch.setattr(mod, "time", SimpleNamespace(monotonic=clock.monotonic))
    budget = 1.5
    store = _EarlyTimeoutStore(clock, budget_end=clock.now + budget, early_by=early_by)
    lines = mod._build_output(
        store,  # type: ignore[arg-type]
        "nexus",
        [{"project": "nexus", "last_updated": "2026-01-01T00:00:00Z"}],
        scan_budget_s=budget,
        request_timeout_s=3.0,
    )
    assert len(store.get_timeouts) == 1, store.get_timeouts
    assert store.get_timeouts[0] == pytest.approx(budget)
    assert [ln for ln in lines if "entry-" in ln] == ["  entry-0", "  entry-1", "  entry-2"]


def test_exactly_the_call_floor_left_still_issues_a_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gate is ``>= floor``: with exactly the floor left a call still goes,
    at the floor's timeout (pins the boundary against a ``>`` slip)."""
    clock = _FakeClock()
    monkeypatch.setattr(mod, "time", SimpleNamespace(monotonic=clock.monotonic))
    budget = 1.5
    store = _EarlyTimeoutStore(clock, budget_end=clock.now + budget, early_by=mod._HTTP_TIMEOUT_FLOOR)
    mod._build_output(
        store,  # type: ignore[arg-type]
        "nexus",
        [{"project": "nexus", "last_updated": "2026-01-01T00:00:00Z"}],
        scan_budget_s=budget,
        request_timeout_s=3.0,
    )
    assert len(store.get_timeouts) >= 2, store.get_timeouts
    assert store.get_timeouts[1] == pytest.approx(mod._HTTP_TIMEOUT_FLOOR)


def test_a_namespace_is_not_started_with_less_than_a_call_floor_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The namespace gate follows the same rule: a list fetch the budget cannot
    cover at the floor is not issued, and the skip is reported."""
    clock = _FakeClock()
    monkeypatch.setattr(mod, "time", SimpleNamespace(monotonic=clock.monotonic))
    store = _EarlyTimeoutStore(clock, budget_end=clock.now, early_by=0.0)
    lines = mod._build_output(
        store,  # type: ignore[arg-type]
        "nexus",
        [{"project": "nexus", "last_updated": "2026-01-01T00:00:00Z"}],
        scan_budget_s=mod._HTTP_TIMEOUT_FLOOR / 2,
        request_timeout_s=3.0,
    )
    assert store.list_calls == 0
    assert store.get_timeouts == []
    assert any("scan budget exceeded" in ln for ln in lines), lines


# ── Scoped to what is rendered (nexus-fow78) ─────────────────────────────────


def test_data_access_is_bounded_by_what_is_rendered(tmp_path: Path, mock_engine) -> None:
    """The live defect (T2 nexus/shakeout-7.64.1-hooks-2026-09-28 F1):
    ``get_all('nexus')`` against production pulled 3840 rows / ~20.9MB of
    content in ~15s to render 8 entries. A namespace with thousands of
    large entries must never drive a full-content fetch — the ranked list
    comes from ``/v1/memory/list`` (no content column) and content is
    fetched with a targeted ``/v1/memory/get`` ONLY for the
    ``_SNIPPET_LIMIT`` ranks that actually render a snippet, so the scan
    completes in a small fraction of a second regardless of namespace
    size or per-entry content size."""
    now = _now()
    n = 5000
    big_content = "x" * 4000  # ~4KB/entry — ~20MB if the namespace were pulled whole
    engine = mock_engine(
        projects=[{"project": "nexus", "last_updated": _iso(now)}],
        entries_by_project={
            "nexus": [
                _entry(f"entry-{i}", big_content, now - timedelta(seconds=i))
                for i in range(n)
            ],
        },
    )
    out = _run("nexus", config_dir=tmp_path, env=_engine_env(engine))
    elapsed = _last_scan_seconds[0]

    assert "entry-0" in out  # the freshest entry (rank 1) still renders
    assert not [r for r in engine.requests if "/v1/memory/all" in r], (
        "the full-content /v1/memory/all route was called against a "
        f"{n}-entry namespace — the fetch must be scoped to /v1/memory/list "
        "+ targeted /v1/memory/get, never a whole-namespace content dump"
    )
    assert any("/v1/memory/list" in r for r in engine.requests)
    get_requests = [r for r in engine.requests if "/v1/memory/get" in r]
    assert 0 < len(get_requests) <= _SNIPPET_LIMIT, (
        f"expected at most {_SNIPPET_LIMIT} targeted content fetches "
        f"(one per rendered snippet), got {len(get_requests)}"
    )
    assert elapsed < 5.0, (
        f"scan of a {n}-entry namespace took {elapsed:.2f}s -- data access "
        "is not bounded by what is rendered"
    )


# ── NO-SQLITE lint (nexus-8fvp2 enlargement (a); de-vacuated nexus-ozfct) ────
#
# nexus-ozfct (code-review-expert, 2026-08-16): the original regex lint
# (``\bimport\s+sqlite3\b`` + the exact literal ``"memory.db"``) was
# concretely defeated by a probe doing ``from sqlite3 import connect;
# connect("t2_local_cache.db")`` — a different import FORM and a
# differently-spelled ``*.db`` filename both sailed through clean. This is
# a mechanized guard for health.py's stranded-install "frozen rollback
# artifact, not live data" advisory (``_check_stranded_install`` /
# ``LAST_MIGRATION_CAPABLE``): the advisory's ``ok=True`` claim is a lie if
# a shipped hook actually opens SQLite. Scoped to the shipped-hook surface,
# which is WHERE THE HOOKS LIVE, not one directory (nexus-44812): it scanned
# only ``conexus/hooks/scripts/`` while RDR-215 and nexus-t9klx moved every
# hook but a handful into ``src/nexus/hooks/``, so its coverage shrank to
# "the hooks not yet ported" with its green unchanged. A hypothetical live
# SQLite read elsewhere in ``src/nexus/`` is still NOT caught here.


#: Stdlib modules that back an embedded/local-file database — the
#: "retired persistence substrate" class, not just the literal name
#: ``sqlite3``. ``shelve``/``dbm`` are stdlib wrappers around the same
#: kind of on-disk file store T2 retired away from (RDR-158 P4).
_BANNED_DB_MODULES = frozenset({"sqlite3", "shelve", "dbm"})

_REPO_ROOT = Path(__file__).resolve().parents[2]

#: Every directory a shipped hook's code lives in, each with the number of
#: ``.py`` files measured there (2026-09-23, nexus-44812). A floor, not an
#: exact count: raise it when a root grows, and read a drop as the walk
#: going blind before reading it as a deletion. A root emptied on purpose
#: is REMOVED from this map, never left at zero, because a floor of zero is
#: satisfied by a walk that sees nothing. There is no ``.sh`` arm: RDR-215
#: deleted every plugin shell script, and a scan over a directory with none
#: in it is the vacuous half this lint used to have. ``conexus/hooks/scripts``
#: dropped 12 -> 1 at nexus-z9cz2, which deleted the eleven plugin copies
#: nothing shipped executed.
#: ``src/nexus/hooks`` dropped 32 -> 23 at cleanup step A1 (nexus-0r1uz),
#: which deleted the nine ledger, projector and census modules, and 23 -> 15 at
#: cleanup steps A2 and A3, which deleted eight more (the bd-close gate, Stop
#: verification, the phase-review close gate, the three small hooks, the
#: verification config reader and ``_plugin``); ``_hook_runtime`` 4 -> 3 with
#: ``_config``. ``src/nexus/hooks`` 15 -> 14 at cleanup step A4, which deleted the
#: unwired subagent git-write verb, and 14 -> 13 at cleanup step A5, which deleted
#: ``_routing_lib``. ``conexus/hooks/scripts`` is re-measured at 11 (its
#: ``routing/`` subdirectory counts, and the mailbox and version-lockstep
#: scripts live there); the earlier floor of 1 was loose.
_HOOK_CODE_ROOTS: dict[str, int] = {
    "conexus/hooks/scripts": 11,
    "sn/hooks/scripts": 5,
    "src/nexus/hooks": 13,
    "src/nexus/_hook_runtime": 3,
}


def _module_root(dotted: str) -> str:
    return dotted.split(".", 1)[0]


def _python_offenders(path: Path) -> list[str]:
    """AST-based scan of one ``.py`` hook script (nexus-ozfct).

    Walks the parsed AST rather than regexing source text, so import
    aliasing/whitespace/form cannot evade it. Flags, each with its line
    number for a debuggable failure message:

      - ``import sqlite3`` / ``import shelve`` / ``import dbm`` (and any
        dotted submodule, e.g. ``dbm.gnu``) in EITHER ``import`` or
        ``from ... import`` form
      - ``importlib.import_module("sqlite3")`` (or shelve/dbm) by string
        literal argument
      - any string literal ending in ``.db`` — not just the exact
        spelling ``"memory.db"`` the original regex matched

    A file this cannot parse (SyntaxError) is itself reported as an
    offender — a parse failure must never look like a clean pass.
    """
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        return [f"could not parse as Python (SyntaxError: {exc})"]

    reasons: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _module_root(alias.name) in _BANNED_DB_MODULES:
                    reasons.append(f"line {node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.module and _module_root(node.module) in _BANNED_DB_MODULES:
                reasons.append(f"line {node.lineno}: from {node.module} import ...")
        elif isinstance(node, ast.Call):
            func = node.func
            is_import_module = (
                isinstance(func, ast.Attribute) and func.attr == "import_module"
            ) or (isinstance(func, ast.Name) and func.id == "import_module")
            if is_import_module and node.args:
                arg0 = node.args[0]
                if (
                    isinstance(arg0, ast.Constant)
                    and isinstance(arg0.value, str)
                    and _module_root(arg0.value) in _BANNED_DB_MODULES
                ):
                    reasons.append(
                        f"line {node.lineno}: importlib.import_module({arg0.value!r})"
                    )
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.endswith(".db"):
                reasons.append(f"line {node.lineno}: string literal {node.value!r}")
    return reasons


@pytest.mark.lint
def test_no_hook_script_reads_memory_db_or_sqlite() -> None:
    """Cheap mechanization for health.py's ``memory.db`` advisory (a
    "frozen rollback artifact, not live data" claim): no shipped hook
    script may open a SQLite/shelve/dbm file as a literal ``*.db`` path or
    import one of those modules in any form — if one ever did again, the
    advisory's ``ok=True`` would be a lie exactly as it silently was for
    six weeks pre-nexus-8fvp2. Rewritten AST-based at nexus-ozfct after a
    regex-import-form + exact-literal-filename gap was concretely
    demonstrated (see module comment above).
    """
    offenders: dict[str, list[str]] = {}
    scanned: dict[str, int] = {}
    for root, floor in _HOOK_CODE_ROOTS.items():
        files = sorted(p for p in (_REPO_ROOT / root).rglob("*.py") if p.is_file())
        scanned[root] = len(files)
        for path in files:
            reasons = _python_offenders(path)
            if reasons:
                offenders[str(path.relative_to(_REPO_ROOT))] = reasons
    short = {r: n for r, n in scanned.items() if n < _HOOK_CODE_ROOTS[r]}
    assert not short, (
        f"scanned fewer hook files than measured: {short} against floors "
        f"{_HOOK_CODE_ROOTS}. A clean result over less than was measured "
        "is not a clean result; rule out the walk going blind first."
    )
    assert not offenders, (
        f"hook script(s) reference a banned db module or *.db literal: "
        f"{offenders} — T2 is Postgres via the engine's HTTP API in every "
        "mode since RDR-158 P4 (nexus-8fvp2); a hook reading a local db "
        "file reintroduces the six-week silent-freeze regression this "
        "lint exists to catch."
    )


def test_strengthened_lint_catches_the_reviewer_probe(tmp_path: Path) -> None:
    """nexus-ozfct regression fixture: pin the EXACT probe shape the
    code-review-expert used to demonstrate the pre-fix regex lint's gap
    (``from sqlite3 import connect; connect("t2_local_cache.db")``) against
    the strengthened AST scanner directly — proves the gap is closed
    without needing a live offending file under ``conexus/hooks/scripts``.
    """
    probe = tmp_path / "probe_hook.py"
    probe.write_text(
        'from sqlite3 import connect\n'
        'conn = connect("t2_local_cache.db")\n', encoding="utf-8"
    )
    reasons = _python_offenders(probe)
    assert any("from sqlite3 import" in r for r in reasons), reasons
    assert any("t2_local_cache.db" in r for r in reasons), reasons


def test_the_store_is_built_and_read_inside_the_mint_deadline_of_the_scan_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """nexus-3zreb: the hook has a hard timeout above the scan budget, and the store mints its data
    token (at construction and per request) through bearer_for. No sleep of that mint may outlast the
    budget, so the scan runs inside a mint deadline of the budget, and the deadline ends with it."""
    from nexus.db import data_token

    seen: list[float | None] = []

    class _Store:
        def __init__(self, *, timeout: float) -> None:
            seen.append(data_token._mint_deadline.get())

        def get_projects_with_prefix(self, project: str) -> list[dict]:
            seen.append(data_token._mint_deadline.get())
            return []

        def close(self) -> None:
            pass

    monkeypatch.setattr(mod, "HttpMemoryStore", _Store)
    monkeypatch.setenv("NX_T2_SCAN_BUDGET_S", "6")
    assert data_token._mint_deadline.get() is None
    assert mod.scan("proj") == ""
    assert len(seen) == 2 and all(d is not None for d in seen)
    now = time.monotonic()
    assert all(now < d <= now + 6.0 for d in seen if d is not None)  # a deadline of 6 s from the scan's start
    assert data_token._mint_deadline.get() is None
