# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SessionStart hook's whole identity leg (``nexus.hooks.identity_bind``), against a real engine: facts from the
process, the policy table, the sweep, the local cleanup and the fields the T1 handoff marker carries. The rows of
the table have their own tests (test_session_start_bind.py); this one checks they are wired together.

The one row runs on a scoped world inside the shared tenant of tests/identity/test_identity_engine_journeys.py (this
module holds no test of its own)."""
from __future__ import annotations

import pytest

from nexus.hooks.identity_bind import bind_at_session_start, handoff_fields
from nexus.hooks.identity_sweep_child import run_sweep
from tests.identity.conftest import World

T1 = "2026-11-17T09:00:00Z"


class _Time:
    """A clock that only moves when the code sleeps, so a 5-second wait costs no time."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _leg(world: World, pid: int, source: str, sid: str, *, env: dict | None = None, clock: _Time | None = None,
         client=None):
    """The hook's identity leg; *sid* and the seat and session names in *env* are given plain and sent as the row's own."""
    clock = clock or _Time()
    env = {k: (world.q(v) if k in ("NX_SEAT", "NX_SESSION_ID") else v) for k, v in (env or {}).items()}
    return bind_at_session_start(world.q(sid), source, env=env, claude_pid=pid, procs=world.procs,
                                 client=client if client is not None else world.client, config_dir=world.config_dir, clock=clock, sleep=clock.sleep)


def _sweep(world: World, started, client=None):
    """The sweep the hook starts detached for *started*, run here as its child runs it, on the leg's clock (the bind
    dated the token file's expiry by it)."""
    assert started.sweep_request is not None, "the leg asked for a sweep"
    return run_sweep(client if client is not None else world.client, world.procs, started.sweep_request, now=_Time())


def row_the_hook_leg_binds_sweeps_hands_the_marker_the_identity_and_skips_children(world: World) -> None:
    alpha, crashed = world.seat("alpha"), world.seat("crashed")
    world.process(300, name="crashed", os_start=T1, session_id="c-sid")
    _leg(world, 300, "startup", "c-sid")
    world.procs.stop(300, keep_registry=True)                       # crashed: the sweep reports it

    world.process(100, name="alpha-renamed", entrypoint="cli", session_id="sid-1")
    started = _leg(world, 100, "startup", "sid-1", env={"NX_SEAT": "alpha"})
    assert (started.outcome.identity, started.outcome.action, started.outcome.generation) == (alpha, "bound", 1)
    assert any(f"display name is '{world.q('alpha-renamed')}' but the seat is '{world.q('alpha')}'" in n for n in started.notices)
    assert _sweep(world, started).recorded_gone == [crashed], "the sweep, after the bind, reported the crashed holder"
    assert handoff_fields(started, "startup") == {}, "a startup spawns a new MCP server: no marker fields"
    assert world.identity(crashed)["state"] == "lapsed"

    world.procs.set_session(100, world.q("sid-2"))
    cleared = _leg(world, 100, "clear", "sid-2")
    fields = handoff_fields(cleared, "clear")
    assert fields["identity"] == alpha and fields["generation"] == 1
    assert fields["token_file"] == str(world.identity_dir / "100.100000.token") and "token" not in fields
    assert handoff_fields(cleared, "compact") == {}

    # a delegated child and a nested subprocess that inherited its parent's session id bind nothing
    assert _leg(world, 100, "startup", "child-sid", env={"NX_IDENTITY_TOKEN": "/x/y.token"}).outcome is None
    inherited = _leg(world, 100, "startup", "parent-sid", env={"NX_SESSION_ID": "parent-sid"})
    assert inherited.outcome is None and inherited.notices == ["identity: this process inherited NX_SESSION_ID (a nested subprocess), so it binds nothing"]
    assert world.indexed("sid-2")["identity"] == alpha
    with pytest.raises(Exception):
        world.indexed("child-sid")


class _GoneSpy:
    """The engine client, recording the ``token=`` each ``gone`` was called with."""

    def __init__(self, inner, refuse: Exception | None = None) -> None:
        self._inner = inner
        self._refuse = refuse
        self.gone_tokens: list = []

    def __getattr__(self, name: str):
        return getattr(self._inner, name)

    def gone(self, identity, generation, holder, **kwargs):
        self.gone_tokens.append(kwargs.get("token"))
        if self._refuse is not None:
            raise self._refuse
        return self._inner.gone(identity, generation, holder, **kwargs)


def row_the_sweep_carries_the_token_the_binds_own_file_holds(world: World) -> None:
    """Sam 2026-12-08, ask i256-gone-scope option 1: a data credential records gone through the live token of the session
    that is sweeping. The hook hands the sweep the token its own bind just wrote to its token file (a tenant client drops it,
    which is the engine-side contract, so the spy sees what the hook handed over)."""
    from nexus.identity.token_file import read_token_file, token_path

    crashed = world.seat("crashed")
    world.process(300, name="crashed", os_start=T1, session_id="c-sid")
    _leg(world, 300, "startup", "c-sid")
    world.procs.stop(300, keep_registry=True)
    world.process(100, name="sweeper", session_id="sid-1")
    spy = _GoneSpy(world.client)
    started = _leg(world, 100, "startup", "sid-1", client=spy)
    own = read_token_file(token_path(world.identity_dir, 100, 100_000))
    assert own is not None and own.token, "the bind wrote a live token for the sweeping session"
    assert _sweep(world, started, client=spy).recorded_gone == [crashed]
    assert spy.gone_tokens == [own.token]


def row_a_sweep_that_ends_on_a_refusal_logs_why_by_the_cause_the_engine_named(world: World) -> None:
    """The hook does not end silently: ``identity_sweep_stopped`` carries the status, the code and a reason worded by cause
    (a missing token, an engine that does not admit the credential, a stale token), and the token file of the crashed
    session stays."""
    import structlog
    from structlog.testing import capture_logs

    from nexus.identity.bind_client import IdentityApiError
    from nexus.identity.token_file import token_path

    world.seat("crashed")
    world.process(300, name="crashed", os_start=T1, session_id="c-sid")
    _leg(world, 300, "startup", "c-sid")
    world.procs.stop(300, keep_registry=True)
    cases = (
        (IdentityApiError(403, "identity_token_required", "no token", {}), "sent no identity token", False),
        (IdentityApiError(403, "forbidden", "no", {}), "does not admit gone verdicts", False),
        (IdentityApiError(409, "generation_superseded", "stale", {}), "own identity token is stale", True),
    )
    for n, (exc, words, stale) in enumerate(cases):
        pid, sid = 400 + n, f"sid-{n}"
        world.process(pid, name=f"sweeper-{n}", session_id=sid)
        saved = structlog.get_config()["wrapper_class"]
        structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(0))   # the run's own level may drop info
        try:
            with capture_logs() as logs:
                spy = _GoneSpy(world.client, refuse=exc)
                report = _sweep(world, _leg(world, pid, "startup", sid, client=spy), client=spy)
        finally:
            structlog.configure(wrapper_class=saved)
        stopped = [e for e in logs if e["event"] == "identity_sweep_stopped"]
        assert len(stopped) == 1, logs
        assert stopped[0]["status"] == exc.status and stopped[0]["code"] == exc.code and words in stopped[0]["reason"], stopped
        assert stopped[0]["stale_token"] is stale and report.forbidden and report.recorded_gone == []
        assert token_path(world.identity_dir, 300, 300_000).exists(), "a stopped sweep deletes no token file"


ROWS = (
    row_the_hook_leg_binds_sweeps_hands_the_marker_the_identity_and_skips_children,
    row_the_sweep_carries_the_token_the_binds_own_file_holds,
    row_a_sweep_that_ends_on_a_refusal_logs_why_by_the_cause_the_engine_named,
)
