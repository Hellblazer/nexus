# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SessionStart sweep stays fast however many bindings pile up on the host (nexus-fban1).

On the dev Mac on 2026-12-24 the engine listed 945 bindings for the host, 643 of them already recorded gone (a ``gone_at``
the engine keeps listing). A start that held a live identity token sent ``gone`` once per listed holder judged gone, 916
round trips at a median 163 ms: 87.6 s measured against the hook's 40 s timeout, so Claude Code cancelled every ``/clear``
start before its T1 handoff markers or resume line were written. These tests hold the three fixes: a holder the engine
has already recorded gone costs no ``gone`` call, the calls a start does send stop at :data:`SWEEP_BUDGET_S`, and the
handoff marker is written before the sweep starts. Tenant-free: the engine is :class:`tests.identity.fake_engine.FakeEngine`,
which lists a recorded-gone holder and answers a repeat ``gone`` with ``recorded: false`` as the real engine does.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
import structlog
from structlog.testing import capture_logs

from nexus.hooks.identity_bind import bind_at_session_start
from nexus.identity.bind_client import IdentityClient
from nexus.identity.token_file import TokenFile, token_path, write_token_file
from tests.identity.fake_engine import FakeEngine
from tests.identity.fakes import HOST, FakeProcesses

T0 = "2026-11-17T08:00:00Z"
T1 = "2026-11-17T09:00:00Z"
OWN_PID = 500
#: The median engine round trip measured from the dev Mac to the cloud endpoint (nexus-fban1).
RTT_S = 0.163


class Box:
    """This session's Claude (pid 500, registry file written) and an engine holding *n* dead holders on its host."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = [1_000.0]
        self.engine = FakeEngine()
        self.procs = FakeProcesses(tmp_path / "claude-sessions", host=HOST)
        self.config = tmp_path / "config"
        self.identity_dir = self.config / "identity"
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(self.config))
        monkeypatch.setattr(IdentityClient, "from_config", classmethod(lambda cls, **kw: self.engine))
        self.procs.start(OWN_PID, T1, session_id="sid-500", started_at=500_000)

    def dead_holders(self, n: int, *, recorded_gone: bool, first_pid: int = 10_000) -> list[str]:
        """*n* ephemeral identities whose holder process has exited (no pid, no registry file)."""
        return [self.engine.stage(kind="ephemeral", state="lapsed", generation=1,
                                  gone_at="2026-12-23T09:08:22Z" if recorded_gone else None,
                                  holder={"host": HOST, "pid": pid, "started_at": pid * 1000, "proc_start": T0,
                                          "session_id": f"sid-{pid}"})
                for pid in range(first_pid, first_pid + n)]

    def slow_gone(self) -> None:
        """Each ``gone`` costs one measured round trip on the hook's clock."""
        real = self.engine.gone

        def gone(*a: Any, **k: Any) -> Any:
            self.now[0] += RTT_S
            return real(*a, **k)

        self.engine.gone = gone  # type: ignore[method-assign]

    def start(self, source: str = "startup") -> Any:
        return bind_at_session_start("sid-500", source, env={}, claude_pid=OWN_PID, procs=self.procs, client=self.engine,
                                     config_dir=self.config, clock=lambda: self.now[0], sleep=lambda s: None)


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Box:
    return Box(tmp_path, monkeypatch)


@pytest.fixture
def info_logs():
    """The events below are info lines; the suite's structlog wrapper drops info by default."""
    old = structlog.get_config()["wrapper_class"]
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.INFO))
    try:
        yield
    finally:
        structlog.configure(wrapper_class=old)


def test_holders_the_engine_already_recorded_gone_cost_the_sweep_no_gone_call(box: Box) -> None:
    """643 of the 945 rows on the dev Mac were of this kind; each cost every later start one round trip."""
    gone = box.dead_holders(400, recorded_gone=True)
    left = token_path(box.identity_dir, 10_000, 10_000_000)       # a token file the dead holder left behind
    write_token_file(left, TokenFile(identity=gone[0], generation=1, token=None, expires_at=None, session_id="sid-10000",
                                     pid=10_000, started_at=10_000_000, proc_start=T0, host=HOST,
                                     registry_dir=str(box.procs.sessions_dir)))

    result = box.start()

    assert result.outcome is not None and result.outcome.action == "ephemeral"
    assert box.engine.ids_called("gone") == [], "a recorded-gone holder is not reported again"
    assert result.sweep.listed >= 400 and len(result.sweep.already_gone) == 400
    assert not left.exists(), "the token file of a recorded-gone holder is still removed"


def test_the_sweep_stops_at_its_budget_however_many_holders_wait_for_a_verdict(box: Box, info_logs: None) -> None:
    from nexus.identity.sweep import SWEEP_BUDGET_S  # noqa: PLC0415 — the product's bound, named by the assertion

    box.dead_holders(600, recorded_gone=False)
    box.slow_gone()
    ceiling = int(SWEEP_BUDGET_S / RTT_S) + 1

    with capture_logs() as logs:
        first = box.start()
    sent = [c[0] for c in box.engine.ids_called("gone")]

    assert 0 < len(sent) <= ceiling, f"{len(sent)} gone calls in one start; the budget allows {ceiling}"
    assert first.sweep.budget_exhausted
    done = [e for e in logs if e.get("event") == "identity_sweep_done"]
    assert len(done) == 1 and done[0]["budget_exhausted"] is True and done[0]["gone_calls"] == len(sent)

    box.start()                                                    # the next start picks up where this one stopped
    again = [c[0] for c in box.engine.ids_called("gone")]
    assert len(again) > len(sent) and len(set(again)) == len(again), "no holder is reported twice"


# ── the hook: order and trace ───────────────────────────────────────────────


@pytest.fixture
def hook(box: Box, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``nexus.hooks.session_start`` with the identity leg on *box* and its other machine-touching legs stubbed; returns
    the order in which the T1 handoff marker write and the sweep ran."""
    from nexus import hooks  # noqa: PLC0415
    from nexus.identity import sweep as sweep_module  # noqa: PLC0415

    order: list[str] = []
    for name in ("NX_SESSION_ID", "NX_IDENTITY_TOKEN", "NX_IDENTITY_BIND", "NX_SEAT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NX_WORK_REAP_DISABLED", "1")
    monkeypatch.setattr("nexus.session.find_immediate_claude_pid", lambda *a, **k: OWN_PID)
    monkeypatch.setattr("nexus.session._command_name_of", lambda pid: "claude")
    monkeypatch.setattr("nexus.hooks.identity_bind.Processes", lambda *a, **k: box.procs)
    monkeypatch.setattr(hooks, "_write_t1_handoff_markers", lambda sid, fields=None: order.append("marker"))
    monkeypatch.setattr(hooks, "_write_tuple_watch_session_marker", lambda sid: None)
    monkeypatch.setattr(hooks, "_stale_mcp_host_warning", lambda: "")
    monkeypatch.setattr(hooks, "_mailbox_arm_block", lambda sid, bound=True: "")
    real_sweep = sweep_module.sweep_host

    def sweep(*a: Any, **k: Any) -> Any:
        order.append("sweep")
        return real_sweep(*a, **k)

    monkeypatch.setattr(sweep_module, "sweep_host", sweep)
    box.dead_holders(3, recorded_gone=False)
    return order


def test_the_handoff_marker_is_written_before_the_sweep_starts(hook: list[str]) -> None:
    """The marker carries the bind's result, never the sweep's, so it does not wait for the sweep."""
    from nexus import hooks  # noqa: PLC0415

    hooks.session_start(claude_session_id="sid-500", source="clear")

    assert hook == ["marker", "sweep"]


def test_a_session_start_logs_its_start_and_its_finish_with_the_time_each_stage_took(hook: list[str], info_logs: None) -> None:
    """A start Claude Code killed at its timeout leaves a started event with no finished event after it in hook.log."""
    from nexus import hooks  # noqa: PLC0415

    with capture_logs() as logs:
        hooks.session_start(claude_session_id="sid-500", source="clear")

    events = [e["event"] for e in logs]
    started = next(e for e in logs if e["event"] == "session_start_started")
    finished = next(e for e in logs if e["event"] == "session_start_finished")
    assert events.index("session_start_started") < events.index("session_start_finished")
    assert (started["session_id"], started["source"]) == ("sid-500", "clear")
    assert finished["session_id"] == "sid-500" and isinstance(finished["elapsed_ms"], int)
    assert {"bind_ms", "markers_ms", "sweep_ms", "render_ms"} <= set(finished)
