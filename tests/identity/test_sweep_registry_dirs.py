# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sweep judges a holder gone only against the registry directory its own token file names, and ends quietly on a
credential that may not report gone (RDR-253 review round). Tenant-free: a recording stand-in for the engine."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from nexus.identity.bind_client import IdentityApiError
from nexus.identity.sweep import sweep_host
from nexus.identity.token_file import TokenFile, token_path, write_token_file
from tests.identity.fakes import HOST, FakeProcesses

T0 = "2026-11-17T08:00:00Z"


class _Engine:
    def __init__(self, views: list[dict[str, Any]], forbid: bool = False, fail: tuple[str, ...] = (),
                 refuse: dict[str, tuple[int, str]] | None = None) -> None:
        self.views, self.forbid, self.fail, self.gone_calls = views, forbid, fail, []
        self.refuse = refuse or {}
        self.tokens: list[Any] = []

    def bindings_by_host(self, host: str, pid: int | None = None) -> list[dict[str, Any]]:
        return self.views

    def gone(self, identity: str, generation: int, holder: dict, **kwargs: Any) -> dict:
        self.gone_calls.append(identity)
        self.tokens.append(kwargs.get("token"))
        if identity in self.refuse:
            status, code = self.refuse[identity]
            raise IdentityApiError(status, code, f"refused: {code}", {})
        if self.forbid:
            raise IdentityApiError(403, "forbidden", "a data credential may not call GONE", {})
        if identity in self.fail:
            raise IdentityApiError(500, "internal", "the engine broke on this row", {})
        return {"recorded": True}


def _view(identity: str, pid: int) -> dict:
    return {"id": identity, "kind": "seat", "state": "live", "generation": 1,
            "holder": {"host": HOST, "pid": pid, "started_at": pid * 1000, "proc_start": T0}}


def _token(directory: Path, pid: int, registry_dir: str | None) -> None:
    write_token_file(token_path(directory, pid, pid * 1000), TokenFile(
        identity=f"i{pid}", generation=1, token=None, expires_at=None, session_id="s", pid=pid, started_at=pid * 1000,
        proc_start=T0, host=HOST, registry_dir=registry_dir))


def test_a_holder_of_another_claude_config_dir_is_not_reported_gone_and_its_file_stays(tmp_path: Path) -> None:
    """The hook of a session under CLAUDE_CONFIG_DIR=A cannot see the registry files of a session under B: every live
    binding of B would look gone to it. Its own (A) crashed holder is still reported."""
    procs = FakeProcesses(tmp_path / "A-sessions")
    directory = tmp_path / "identity"
    _token(directory, 100, str(procs.sessions_dir))                        # bound under A, crashed
    _token(directory, 200, str(tmp_path / "B-sessions"))                   # bound under B, alive there
    _token(directory, 300, None)                                           # bound before the registry dir was recorded
    procs.procs[200] = T0                                                  # running, but its file is in B
    procs.procs[300] = T0
    engine = _Engine([_view("i100", 100), _view("i200", 200), _view("i300", 300)])
    report = sweep_host(engine, procs, host=HOST, own=(999, 999_000), identity_dir=directory)
    assert engine.gone_calls == ["i100"] and report.recorded_gone == ["i100"] and report.unjudged_other_registry == 2
    assert not token_path(directory, 100, 100_000).exists()
    assert token_path(directory, 200, 200_000).exists() and token_path(directory, 300, 300_000).exists()


def test_a_credential_that_may_not_report_gone_ends_the_sweep_quietly(tmp_path: Path) -> None:
    procs = FakeProcesses(tmp_path / "sessions")
    directory = tmp_path / "identity"
    _token(directory, 100, str(procs.sessions_dir))
    _token(directory, 101, str(procs.sessions_dir))
    engine = _Engine([_view("i100", 100), _view("i101", 101)], forbid=True)
    report = sweep_host(engine, procs, host=HOST, own=None, identity_dir=directory)
    assert report.forbidden and engine.gone_calls == ["i100"] and report.recorded_gone == []
    assert token_path(directory, 100, 100_000).exists(), "nothing was recorded, so nothing is deleted"


def test_a_token_file_is_deleted_only_after_this_runs_sweep_dealt_with_its_holder(tmp_path: Path) -> None:
    """clean_local_files deletes a gone process's token file only when the sweep recorded the gone with the engine, or the
    engine no longer lists that process as the holder of the file's identity. No sweep, a sweep the credential could not
    finish, or a holder the engine still lists and the sweep did not record: the file stays."""
    from nexus.identity.sweep import SweepReport, clean_local_files

    procs = FakeProcesses(tmp_path / "sessions")
    directory = tmp_path / "identity"
    for pid in (100, 101, 102):
        _token(directory, pid, str(procs.sessions_dir))                    # three crashed holders (no process, no file)
    assert clean_local_files(directory, procs, host=HOST).token_files_removed == []          # no sweep ran
    forbidden = SweepReport(swept=True, forbidden=True)
    assert clean_local_files(directory, procs, host=HOST, report=forbidden).token_files_removed == []
    # i100: the sweep recorded it; i101: still listed, not recorded (a repeat verdict); i102: not listed (taken over)
    report = SweepReport(swept=True, recorded_gone=["i100"], holders={"i100": (100, 100_000), "i101": (101, 101_000)})
    removed = clean_local_files(directory, procs, host=HOST, report=report).token_files_removed
    assert sorted(removed) == ["100.100000.token", "102.102000.token"]
    assert token_path(directory, 101, 101_000).exists()


def test_one_row_the_engine_refuses_does_not_stop_the_rest_and_keeps_its_token_file(tmp_path: Path) -> None:
    """RDR-253 Test Plan: one failing row does not stop the sweep. Three crashed holders; the engine fails the first."""
    procs = FakeProcesses(tmp_path / "sessions")
    directory = tmp_path / "identity"
    for pid in (100, 200, 300):
        _token(directory, pid, str(procs.sessions_dir))                    # all three crashed under this config dir
    engine = _Engine([_view("i100", 100), _view("i200", 200), _view("i300", 300)], fail=("i100",))
    report = sweep_host(engine, procs, host=HOST, own=None, identity_dir=directory)
    assert engine.gone_calls == ["i100", "i200", "i300"], "the sweep went on past the failing row"
    assert report.failed == ["i100"] and report.recorded_gone == ["i200", "i300"]
    assert token_path(directory, 100, 100_000).exists(), "the failed row's holder is not recorded gone, so its file stays"
    assert not token_path(directory, 200, 200_000).exists() and not token_path(directory, 300, 300_000).exists()


# ── a data credential's gone (RDR-253 amendment, Sam 2026-12-08, ask i256-gone-scope option 1) ──────────────────────


def _crashed(tmp_path: Path, *pids: int) -> tuple[FakeProcesses, Path]:
    procs = FakeProcesses(tmp_path / "sessions")
    directory = tmp_path / "identity"
    for pid in pids:
        _token(directory, pid, str(procs.sessions_dir))
    return procs, directory


def test_the_sweep_sends_the_sessions_token_on_every_gone_and_none_when_it_has_none(tmp_path: Path) -> None:
    procs, directory = _crashed(tmp_path, 100, 200)
    engine = _Engine([_view("i100", 100), _view("i200", 200)])
    sweep_host(engine, procs, host=HOST, own=None, identity_dir=directory, token="tok-own")
    assert engine.tokens == ["tok-own", "tok-own"]
    engine.gone_calls.clear(), engine.tokens.clear()
    sweep_host(engine, procs, host=HOST, own=None, identity_dir=directory)
    assert engine.tokens == [None, None], "no token: the call is made as it always was"


def test_a_sweep_with_no_token_against_a_data_engine_ends_quietly_on_identity_token_required(tmp_path: Path) -> None:
    procs, directory = _crashed(tmp_path, 100, 101)
    engine = _Engine([_view("i100", 100), _view("i101", 101)], refuse={"i100": (403, "identity_token_required")})
    report = sweep_host(engine, procs, host=HOST, own=None, identity_dir=directory)
    assert report.forbidden and engine.gone_calls == ["i100"]
    assert token_path(directory, 100, 100_000).exists()


def test_a_holder_still_inside_its_reservation_is_counted_and_left_for_a_later_sweep(tmp_path: Path) -> None:
    procs, directory = _crashed(tmp_path, 100, 200, 300)
    engine = _Engine([_view("i100", 100), _view("i200", 200), _view("i300", 300)],
                     refuse={"i100": (409, "still_reserved"), "i200": (409, "not_lapsed")})
    report = sweep_host(engine, procs, host=HOST, own=None, identity_dir=directory, token="tok-own")
    assert engine.gone_calls == ["i100", "i200", "i300"], "the sweep went on past both"
    assert (report.skipped_reserved, report.skipped_not_lapsed) == (1, 1)
    assert report.recorded_gone == ["i300"] and not report.forbidden
    assert token_path(directory, 100, 100_000).exists() and token_path(directory, 200, 200_000).exists()
    assert not token_path(directory, 300, 300_000).exists()


def test_another_hosts_holder_skips_one_row_and_a_stale_own_token_ends_the_sweep(tmp_path: Path) -> None:
    procs, directory = _crashed(tmp_path, 100, 200)
    other = _Engine([_view("i100", 100), _view("i200", 200)], refuse={"i100": (403, "other_host")})
    report = sweep_host(other, procs, host=HOST, own=None, identity_dir=directory, token="tok-own")
    assert other.gone_calls == ["i100", "i200"] and report.skipped_rebound == 1 and report.recorded_gone == ["i200"]
    assert not report.forbidden
    for code in ("generation_superseded", "identity_not_held"):
        stale = _Engine([_view("i100", 100), _view("i200", 200)], refuse={"i100": (409, code)})
        stopped = sweep_host(stale, procs, host=HOST, own=None, identity_dir=directory, token="tok-own")
        assert stopped.forbidden and stale.gone_calls == ["i100"], code
    rebound = _Engine([_view("i100", 100), _view("i200", 200)], refuse={"i100": (409, "generation_conflict")})
    assert sweep_host(rebound, procs, host=HOST, own=None, identity_dir=directory).skipped_rebound == 1


def test_the_delegated_sweep_sends_the_token_and_reads_the_same_refusals(tmp_path: Path) -> None:
    from nexus.identity.delegated import sweep_delegated

    procs = FakeProcesses(tmp_path / "sessions")
    views = [{**_view(f"i{n}", n), "kind": "delegated"} for n in (100, 200, 300)]
    engine = _Engine(views, refuse={"i100": (409, "still_reserved"), "i200": (403, "identity_token_required")})
    report = SweepReportStub()
    recorded = sweep_delegated(engine, procs, views, host=HOST, report=report, identity_dir=tmp_path / "identity", token="tok-own")
    assert engine.tokens[:2] == ["tok-own", "tok-own"]
    assert recorded == [] and report.forbidden and engine.gone_calls == ["i100", "i200"], "the second refusal ends it"
    quiet = _Engine(views, refuse={"i100": (409, "still_reserved")})
    assert sweep_delegated(quiet, procs, views, host=HOST, identity_dir=tmp_path / "identity", token="tok-own") == ["i200", "i300"]


class SweepReportStub:
    forbidden = False
    stale_token = False
    skipped_reserved = 0
    skipped_not_lapsed = 0


def test_live_token_reads_only_a_usable_token_from_the_file(tmp_path: Path) -> None:
    from nexus.identity.sweep import live_token

    path = token_path(tmp_path, 100, 100_000)
    assert live_token(None) is None and live_token(path) is None
    base = dict(identity="i1", generation=1, session_id="s", pid=100, started_at=100_000, proc_start=T0, host=HOST)
    write_token_file(path, TokenFile(token="tok-live", expires_at=9e9, **base))
    assert live_token(path, now=1.0) == "tok-live"
    write_token_file(path, TokenFile(token="tok-old", expires_at=10.0, **base))
    assert live_token(path, now=1_000.0) is None
    write_token_file(path, TokenFile(token=None, expires_at=None, **base))
    assert live_token(path) is None


def test_an_expired_or_unknown_own_token_ends_the_sweep_quietly_as_a_stale_token(tmp_path: Path) -> None:
    """A 401 on /gone (the engine's answer to an expired or unknown identity token; the wire body is ``unauthorized``): /gone
    does not ignore an expired token as the bind routes do. One row ends the sweep; it is not a failure counted per row."""
    procs, directory = _crashed(tmp_path, 100, 200)
    engine = _Engine([_view("i100", 100), _view("i200", 200)], refuse={"i100": (401, "unauthorized")})
    report = sweep_host(engine, procs, host=HOST, own=None, identity_dir=directory, token="tok-own")
    assert report.forbidden and report.stale_token and engine.gone_calls == ["i100"] and report.failed == []
    assert token_path(directory, 100, 100_000).exists(), "nothing was recorded, so nothing is deleted"
    other = _Engine([_view("i100", 100)], refuse={"i100": (403, "identity_token_required")})
    plain = sweep_host(other, procs, host=HOST, own=None, identity_dir=directory)
    assert plain.forbidden and not plain.stale_token
    # a 401 with no token on the wire (none given, or a tenant-scope client, which drops it) is not a stale token: a failed row
    for client_scope in ("data", "tenant"):
        tokenless = _Engine([_view("i100", 100), _view("i200", 200)], refuse={"i100": (401, "unauthorized")})
        tokenless.scope = client_scope
        report = sweep_host(tokenless, procs, host=HOST, own=None, identity_dir=directory,
                            token=None if client_scope == "data" else "tok-own")
        assert not report.forbidden and not report.stale_token and report.failed == ["i100"], client_scope
        assert report.recorded_gone == ["i200"], client_scope
    # any other status is a failed row, as before
    broken = _Engine([_view("i100", 100), _view("i200", 200)], refuse={"i100": (500, "internal")})
    again = sweep_host(broken, procs, host=HOST, own=None, identity_dir=directory, token="tok-own")
    assert not again.forbidden and again.failed == ["i100"] and again.recorded_gone == ["i200"]


def test_the_stale_token_codes_mark_the_report_stale_and_not_lapsed_is_counted_apart(tmp_path: Path) -> None:
    procs, directory = _crashed(tmp_path, 100, 200)
    for code in ("generation_superseded", "identity_not_held"):
        engine = _Engine([_view("i100", 100), _view("i200", 200)], refuse={"i100": (409, code)})
        report = sweep_host(engine, procs, host=HOST, own=None, identity_dir=directory, token="tok-own")
        assert report.forbidden and report.stale_token, code
    engine = _Engine([_view("i100", 100), _view("i200", 200)], refuse={"i100": (409, "not_lapsed")})
    report = sweep_host(engine, procs, host=HOST, own=None, identity_dir=directory, token="tok-own")
    assert not report.forbidden and report.skipped_not_lapsed == 1 and report.skipped_reserved == 0
    assert report.recorded_gone == ["i200"]


def test_the_delegated_sweep_counts_reserved_and_not_lapsed_rows_and_marks_a_stale_token(tmp_path: Path) -> None:
    from nexus.identity.delegated import sweep_delegated
    from nexus.identity.sweep import SweepReport

    procs = FakeProcesses(tmp_path / "sessions")
    views = [{**_view(f"i{n}", n), "kind": "delegated"} for n in (100, 200, 300)]
    engine = _Engine(views, refuse={"i100": (409, "still_reserved"), "i200": (409, "not_lapsed")})
    report = SweepReport()
    assert sweep_delegated(engine, procs, views, host=HOST, report=report, identity_dir=tmp_path / "identity",
                           token="tok-own") == ["i300"]
    assert (report.skipped_reserved, report.skipped_not_lapsed, report.forbidden) == (1, 1, False)
    stale = _Engine(views, refuse={"i100": (401, "unauthorized")})
    marked = SweepReport()
    assert sweep_delegated(stale, procs, views, host=HOST, report=marked, identity_dir=tmp_path / "identity", token="tok-own") == []
    assert marked.forbidden and marked.stale_token and stale.gone_calls == ["i100"]


def test_a_dead_unleased_holder_is_reported_to_gone_exactly_like_a_leased_one(tmp_path: Path) -> None:
    """The client never reads the lease: an unleased holder whose process is absent is judged by the same check and reported
    with the session's token (Sam 2026-12-08, ask unleased-dead-gone option 1; the engine, not this check, tells the two
    apart, and the engine tests pin that). A live one, leased or not, is left alone, and so is one whose registry file is
    missing while its process still runs (the file alone never records a live session gone)."""
    procs = FakeProcesses(tmp_path / "sessions")
    directory = tmp_path / "identity"
    for pid in (100, 101, 200, 300):
        _token(directory, pid, str(procs.sessions_dir))
    procs.start(200, T0)                                                   # running, file present
    procs.start(300, T0, registry=False)                                   # running, its registry file is missing
    views = [{**_view("i100", 100), "lease": "unleased"}, _view("i101", 101),
             {**_view("i200", 200), "lease": "unleased"}, {**_view("i300", 300), "lease": "unleased"}]
    engine = _Engine(views)
    report = sweep_host(engine, procs, host=HOST, own=None, identity_dir=directory, token="tok-own")
    assert engine.gone_calls == ["i100", "i101"] and engine.tokens == ["tok-own", "tok-own"]
    assert report.recorded_gone == ["i100", "i101"] and report.running == 1 and report.unknown == 1 and report.checked == 4
    assert not token_path(directory, 100, 100_000).exists() and token_path(directory, 200, 200_000).exists()


def test_a_self_target_refusal_is_a_failed_row_and_the_sweep_goes_on(tmp_path: Path) -> None:
    """The sweep skips its own binding, so a 409 ``self_target`` means the caller's identity was judged gone while it runs: a
    fault to log and count, not a skip."""
    procs = FakeProcesses(tmp_path / "sessions")
    directory = tmp_path / "identity"
    _token(directory, 100, str(procs.sessions_dir))
    _token(directory, 101, str(procs.sessions_dir))
    engine = _Engine([{**_view("i100", 100), "lease": "unleased"}, {**_view("i101", 101), "lease": "unleased"}],
                     refuse={"i100": (409, "self_target")})
    report = sweep_host(engine, procs, host=HOST, own=None, identity_dir=directory, token="tok-own")
    assert not report.forbidden and report.failed == ["i100"] and report.skipped_rebound == 0
    assert report.recorded_gone == ["i101"]


def test_the_delegated_sweep_reads_a_tokenless_401_as_a_failed_row_not_a_stale_token(tmp_path: Path) -> None:
    from nexus.identity.delegated import sweep_delegated
    from nexus.identity.sweep import SweepReport

    procs = FakeProcesses(tmp_path / "sessions")
    views = [{**_view("i100", 100), "kind": "delegated"}]
    for scope, token, stale in (("tenant", "tok-own", False), ("data", None, False), ("data", "tok-own", True)):
        engine = _Engine(views, refuse={"i100": (401, "unauthorized")})
        engine.scope = scope
        report = SweepReport()
        sweep_delegated(engine, procs, views, host=HOST, report=report, identity_dir=tmp_path / "identity", token=token)
        assert report.stale_token is stale and report.forbidden is stale, (scope, token)
        assert engine.gone_calls == ["i100"]
