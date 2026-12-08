# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P4.0 stage A (nexus-p2m1x.34): the engine's boot floor, as the client reads it.

Until gate 3 has latched, the name-key drop move has completed and every P3.5b changeset has applied, the engine serves
migration-only: every collection-scoped route answers 503 with ``reason`` ``boot_floor`` and ``missing``, the conditions it
waits for (``gate3_latch`` plus the values of the 409 ``rename_refused``). The 503 rides the clients' gateway retry, so a
window of seconds is invisible; one that outlasts it reaches the CLI boundary as ONE message that names what the engine
waits for and what to do, never a traceback. The refusal is about the route class, not the edge, so it records no shared hold.
"""
from __future__ import annotations

import click
import httpx
import pytest
from click.testing import CliRunner

import io
import urllib.error

import nexus.db.http_vector_client as hv
from nexus.cli import main
from nexus.collection_errors import EngineBootFloorError, boot_floor_error_from_body, boot_floor_error_from_exception
from nexus.db import gateway_hold
from nexus.db.gateway_backoff import _GATEWAY_RETRY_SLEEPS, BOOT_FLOOR_WAIT_S, boot_floor_is_permanent, boot_floor_schedule
from nexus.db.t2 import _refreshable_client as mod
from nexus.db.engine_reasons import BOOT_FLOOR_REASON
from nexus.db.http_vector_client import VectorServiceError
from tests._cli_tree import missing_commands, named_commands
from tests._module_seam import module_time


def _body(*missing: str) -> dict:
    return {"error": "the engine is serving migration-only", "reason": "boot_floor", "missing": list(missing)}


def test_the_reason_is_the_engines_spelling_and_records_no_shared_hold() -> None:
    assert BOOT_FLOOR_REASON == "boot_floor"
    assert BOOT_FLOOR_REASON in gateway_hold.ENGINE_BUSY_REASONS, (
        "non-collection routes keep serving, so one client's refusal must not hold every client's requests"
    )


def test_only_a_503_with_the_floor_reason_is_the_typed_error() -> None:
    err = boot_floor_error_from_body(503, _body("gate3_latch", "name_key_drop_move"))
    assert isinstance(err, EngineBootFloorError)
    assert err.missing == ("gate3_latch", "name_key_drop_move")
    assert boot_floor_error_from_body(409, _body("gate3_latch")) is None, "the floor is a 503"
    assert boot_floor_error_from_body(503, {"error": "overloaded"}) is None, "an edge 503 has no reason"
    assert boot_floor_error_from_body(503, {"reason": "tenant_creation_busy"}) is None
    assert boot_floor_error_from_body(503, "not a dict") is None
    assert boot_floor_error_from_body(None, _body()) is None


def test_a_body_with_no_missing_list_is_still_the_floor() -> None:
    err = boot_floor_error_from_body(503, {"reason": "boot_floor", "error": "x"})
    assert err is not None and err.missing == ()


@pytest.mark.parametrize("missing,words", [
    ("gate3_latch", "has not finished moving collections to ids"),
    ("name_key_drop_move", "last background step"),
    ("restart", "one restart"),
    ("p35b_list_missing", "does not name its pending changes"),
    ("readiness_unreadable", "has not read its own migration state"),
    ("p35c_readers_absent", "id readers"),
])
def test_the_message_says_what_each_condition_waits_for(missing: str, words: str) -> None:
    text = " ".join(str(EngineBootFloorError((missing,))).split())
    assert words in text, text
    assert "migration-only" in text
    assert "Traceback" not in text
    assert named_commands(text) and missing_commands(text) == [], "a command the message names exists"


def test_an_unknown_condition_is_named_as_the_engine_sent_it() -> None:
    assert "some_future_value" in str(EngineBootFloorError(("some_future_value",)))


@pytest.mark.parametrize("raiser", [
    lambda: (_ for _ in ()).throw(EngineBootFloorError(("gate3_latch",))),
    lambda: (_ for _ in ()).throw(VectorServiceError("HTTP 503", code=503, reason="boot_floor", engine_body=_body("name_key_drop_move"))),
    lambda: (_ for _ in ()).throw(httpx.HTTPStatusError(
        "HTTP 503", request=httpx.Request("GET", "http://x/v1/catalog/list"),
        response=httpx.Response(503, json=_body("restart")))),
])
def test_the_cli_boundary_renders_the_floor_as_one_message_not_a_traceback(raiser) -> None:
    @click.command("zz-floor")
    def zz_floor() -> None:
        raiser()

    main.add_command(zz_floor)
    try:
        result = CliRunner().invoke(main, ["zz-floor"])
    finally:
        main.commands.pop("zz-floor", None)
    assert result.exit_code == 1, result.output
    assert "migration-only" in " ".join(result.output.split()), result.output
    assert "Traceback" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)


def test_another_503_keeps_its_own_error() -> None:
    @click.command("zz-other")
    def zz_other() -> None:
        raise VectorServiceError("HTTP 503", code=503, reason="tenant_creation_busy", engine_body={"reason": "tenant_creation_busy"})

    main.add_command(zz_other)
    try:
        result = CliRunner().invoke(main, ["zz-other"])
    finally:
        main.commands.pop("zz-other", None)
    assert "migration-only" not in result.output


# ── RDR-229 P4.0 (nexus-p2m1x.34): the client waits out the floor ───────────────────────────────────────────────────
#
# A fresh install lifts the floor within seconds of ready, but a client that arrives first meets 503 boot_floor. The
# gateway schedule alone (2 + 5 + 10 s) gave up after about 17 s; a 503 with this reason is a known, bounded wait, so the
# client keeps asking at the engine's Retry-After for up to BOOT_FLOOR_WAIT_S in total, then raises the typed error.

_FLOOR_BODY = b'{"error":"the engine is serving migration-only","reason":"boot_floor","missing":["gate3_latch"]}'


def _floor_503_then_ok(floor_503s: int, raise_exc, ok: object = None):
    calls: list[int] = []

    def fake_once(*_a, **_k):
        calls.append(1)
        if len(calls) <= floor_503s:
            raise raise_exc()
        return ok if ok is not None else {"ok": True}

    return calls, fake_once


def test_the_wait_is_bounded_at_about_a_minute_and_paced_by_the_engines_retry_after() -> None:
    assert 55.0 <= BOOT_FLOOR_WAIT_S <= 65.0
    schedule = boot_floor_schedule(5.0)
    assert schedule[-1] is None
    assert all(s == 5.0 for s in schedule[:-1])
    assert BOOT_FLOOR_WAIT_S - 5.0 < sum(s for s in schedule if s is not None) <= BOOT_FLOOR_WAIT_S
    assert boot_floor_schedule(None)[0] == 5.0, "no Retry-After: the engine's own default"
    assert boot_floor_schedule(0.0)[0] >= 1.0, "never a busy loop"
    assert boot_floor_schedule(600.0)[0] <= 30.0, "never longer than the whole bound allows a retry for"


def test_the_t2_client_keeps_asking_through_a_floor_that_lifts_after_half_a_minute(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    sleeps: list[float] = []
    module_time(monkeypatch, mod).sleep = sleeps.append
    store = mod.RefreshableHttpStoreMixin(base_url="http://127.0.0.1:9", _token="t")
    request = httpx.Request("GET", "http://127.0.0.1:9/v1/catalog/collections/list")
    calls, fake_once = _floor_503_then_ok(7, lambda: httpx.HTTPStatusError(
        "503", request=request,
        response=httpx.Response(503, headers={"Retry-After": "5"}, content=_FLOOR_BODY, request=request)))
    monkeypatch.setattr(store, "_request_once", fake_once)
    assert store._once_with_gateway_retry("GET", "/v1/catalog/collections/list") == {"ok": True}
    assert len(calls) == 8, "seven refusals and the answer: past the 3 retries the ordinary schedule allows"
    assert sleeps == [5.0] * 7
    assert not (tmp_path / "gateway_hold.json").exists() and not list(tmp_path.glob("*hold*")), "the floor holds no other client"


def test_the_t2_client_gives_up_after_about_a_minute_and_the_boundary_names_the_floor(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    sleeps: list[float] = []
    module_time(monkeypatch, mod).sleep = sleeps.append
    store = mod.RefreshableHttpStoreMixin(base_url="http://127.0.0.1:9", _token="t")
    request = httpx.Request("GET", "http://127.0.0.1:9/v1/catalog/collections/list")
    calls, fake_once = _floor_503_then_ok(10_000, lambda: httpx.HTTPStatusError(
        "503", request=request,
        response=httpx.Response(503, headers={"Retry-After": "5"}, content=_FLOOR_BODY, request=request)))
    monkeypatch.setattr(store, "_request_once", fake_once)
    with pytest.raises(httpx.HTTPStatusError) as caught:
        store._once_with_gateway_retry("GET", "/v1/catalog/collections/list")
    assert 55.0 <= sum(sleeps) <= 65.0, sum(sleeps)
    assert len(calls) == len(sleeps) + 1
    err = boot_floor_error_from_body(503, {"reason": "boot_floor", "missing": ["gate3_latch"]})
    assert err is not None and "migration-only" in str(err), "what the CLI boundary then says"
    assert caught.value.response.status_code == 503


def test_a_plain_edge_503_keeps_the_short_schedule(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    sleeps: list[float] = []
    module_time(monkeypatch, mod).sleep = sleeps.append
    store = mod.RefreshableHttpStoreMixin(base_url="http://127.0.0.1:9", _token="t")
    request = httpx.Request("GET", "http://127.0.0.1:9/v1/x")
    calls, fake_once = _floor_503_then_ok(10_000, lambda: httpx.HTTPStatusError(
        "503", request=request, response=httpx.Response(503, content=b"<html>503</html>", request=request)))
    monkeypatch.setattr(store, "_request_once", fake_once)
    with pytest.raises(httpx.HTTPStatusError):
        store._once_with_gateway_retry("GET", "/v1/x")
    assert len(calls) == len(_GATEWAY_RETRY_SLEEPS) + 1, "an overloaded edge is not given the floor's minute"


def test_the_t3_client_keeps_asking_through_a_floor_that_lifts_after_half_a_minute(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    sleeps: list[float] = []
    module_time(monkeypatch, hv).sleep = sleeps.append
    calls, fake_once = _floor_503_then_ok(7, lambda: urllib.error.HTTPError(
        url="http://svc/v1/vectors/x", code=503, msg="err", hdrs={"Retry-After": "5"}, fp=io.BytesIO(_FLOOR_BODY)))
    monkeypatch.setattr(hv, "_request_once", fake_once)
    assert hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=5, body=None) == {"ok": True}
    assert len(calls) == 8
    assert sleeps == [5.0] * 7


def test_the_t3_client_gives_up_after_about_a_minute(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    sleeps: list[float] = []
    module_time(monkeypatch, hv).sleep = sleeps.append
    calls, fake_once = _floor_503_then_ok(10_000, lambda: urllib.error.HTTPError(
        url="http://svc/v1/vectors/x", code=503, msg="err", hdrs={"Retry-After": "5"}, fp=io.BytesIO(_FLOOR_BODY)))
    monkeypatch.setattr(hv, "_request_once", fake_once)
    with pytest.raises(Exception) as caught:
        hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=5, body=None)
    assert 55.0 <= sum(sleeps) <= 65.0, sum(sleeps)
    assert getattr(caught.value, "code", None) == 503
    assert caught.value.read() == _FLOOR_BODY, "the raised error still carries the engine's body, which names what the floor waits for"


# ── RDR-229 P4.0 (nexus-p2m1x.34): a floor that no wait lifts fails fast and says how to fix it ──────────────────────
#
# On a store with rows and no pg_background the engine's moves cannot run (Sam 2026-12-05, ask rdr229-p40-noworker): its 503
# names the cause in ``missing``. Waiting out the minute is no use, so both clients raise at the first answer, and the message
# says to refresh the bundle with ``nx upgrade``.

_PG_BG_BODY = (b'{"error":"the engine is serving migration-only","reason":"boot_floor",'
               b'"missing":["gate3_latch","name_key_drop_move","pg_background"]}')


def test_the_message_for_a_missing_pg_background_says_to_refresh_the_bundle_not_to_wait() -> None:
    err = EngineBootFloorError(("gate3_latch", "pg_background"))
    text = " ".join(str(err).split())
    assert err.needs_bundle is True
    assert "pg_background" in text and "nx upgrade" in text
    assert "again in a minute" not in text, "waiting does not lift it"
    assert named_commands(text) and missing_commands(text) == [], "the command it names exists"
    assert EngineBootFloorError(("gate3_latch",)).needs_bundle is False


def test_the_body_is_permanent_only_when_it_names_a_worker_library() -> None:
    assert boot_floor_is_permanent(_PG_BG_BODY) is True
    assert boot_floor_is_permanent(b'{"reason":"boot_floor","missing":["data_move_libraries"]}') is True
    assert boot_floor_is_permanent(_FLOOR_BODY) is False
    assert boot_floor_is_permanent(b"") is False and boot_floor_is_permanent(None) is False
    assert boot_floor_is_permanent(b"<html>503</html>") is False


def test_the_t2_client_raises_at_the_first_answer_when_the_floor_names_pg_background(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    sleeps: list[float] = []
    module_time(monkeypatch, mod).sleep = sleeps.append
    store = mod.RefreshableHttpStoreMixin(base_url="http://127.0.0.1:9", _token="t")
    request = httpx.Request("GET", "http://127.0.0.1:9/v1/catalog/collections/list")
    calls, fake_once = _floor_503_then_ok(10_000, lambda: httpx.HTTPStatusError(
        "503", request=request,
        response=httpx.Response(503, headers={"Retry-After": "5"}, content=_PG_BG_BODY, request=request)))
    monkeypatch.setattr(store, "_request_once", fake_once)
    with pytest.raises(httpx.HTTPStatusError) as caught:
        store._once_with_gateway_retry("GET", "/v1/catalog/collections/list")
    assert len(calls) == 1 and sleeps == [], "one request, no wait"
    err = boot_floor_error_from_exception(caught.value)
    assert err is not None and err.needs_bundle


def test_the_t3_client_raises_at_the_first_answer_when_the_floor_names_pg_background(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    sleeps: list[float] = []
    module_time(monkeypatch, hv).sleep = sleeps.append
    calls, fake_once = _floor_503_then_ok(10_000, lambda: urllib.error.HTTPError(
        url="http://svc/v1/vectors/x", code=503, msg="err", hdrs={"Retry-After": "5"}, fp=io.BytesIO(_PG_BG_BODY)))
    monkeypatch.setattr(hv, "_request_once", fake_once)
    with pytest.raises(Exception) as caught:
        hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=5, body=None)
    assert len(calls) == 1 and sleeps == [], "one request, no wait"
    assert getattr(caught.value, "code", None) == 503
    assert caught.value.read() == _PG_BG_BODY, "the raised error still carries the body that names the cause"


def test_the_message_for_data_move_libraries_covers_a_lock_timeout_install_with_a_restart() -> None:
    err = EngineBootFloorError(("gate3_latch", "data_move_libraries"))
    text = " ".join(str(err).split())
    assert err.needs_bundle is False
    assert "lock timeout" in text and "restart the engine" in text and "nx doctor" in text
    assert "separate admin role" in text, "a one-role install is told what to give the engine"
    assert all(name in text for name in ("NX_DB_ADMIN_URL", "NX_DB_ADMIN_USER", "NX_DB_ADMIN_PASS")), "all three variables the engine reads, as it reads them"
    assert "NX_DB_ADMIN_PASSWORD" not in text, "the engine has no such variable"
    assert "again in a minute" not in text, "waiting does not lift it"
    assert named_commands(text) and missing_commands(text) == [], "the command it names exists"


def _floor_answers(*bodies: bytes):
    """A fake ``_request_once`` that answers each call with the next floor body (the last one repeats) as a 503, by call order."""
    calls: list[int] = []

    def answer() -> bytes:
        return bodies[min(len(calls), len(bodies)) - 1]

    return calls, answer


def test_the_t2_client_waits_on_a_transient_floor_then_raises_at_once_when_the_next_answer_names_pg_background(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    sleeps: list[float] = []
    module_time(monkeypatch, mod).sleep = sleeps.append
    store = mod.RefreshableHttpStoreMixin(base_url="http://127.0.0.1:9", _token="t")
    request = httpx.Request("GET", "http://127.0.0.1:9/v1/catalog/collections/list")
    calls, answer = _floor_answers(_FLOOR_BODY, _PG_BG_BODY)

    def fake_once(*_a, **_k):
        calls.append(1)
        raise httpx.HTTPStatusError("503", request=request, response=httpx.Response(
            503, headers={"Retry-After": "5"}, content=answer(), request=request))

    monkeypatch.setattr(store, "_request_once", fake_once)
    with pytest.raises(httpx.HTTPStatusError) as caught:
        store._once_with_gateway_retry("GET", "/v1/catalog/collections/list")
    assert len(calls) == 2 and sleeps == [5.0], "one wait for the transient answer, then the permanent one ends it"
    err = boot_floor_error_from_exception(caught.value)
    assert err is not None and err.needs_bundle


def test_the_t3_client_waits_on_a_transient_floor_then_raises_at_once_when_the_next_answer_names_pg_background(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    sleeps: list[float] = []
    module_time(monkeypatch, hv).sleep = sleeps.append
    calls, answer = _floor_answers(_FLOOR_BODY, _PG_BG_BODY)

    def fake_once(*_a, **_k):
        calls.append(1)
        raise urllib.error.HTTPError(url="http://svc/v1/vectors/x", code=503, msg="err", hdrs={"Retry-After": "5"}, fp=io.BytesIO(answer()))

    monkeypatch.setattr(hv, "_request_once", fake_once)
    with pytest.raises(Exception) as caught:
        hv._request("GET", "/v1/vectors/store-get", tenant="default", timeout=5, body=None)
    assert len(calls) == 2 and sleeps == [5.0], "one wait for the transient answer, then the permanent one ends it"
    assert caught.value.read() == _PG_BG_BODY


def test_the_cli_boundary_renders_a_missing_pg_background_with_the_upgrade_command() -> None:
    @click.command("zz-pgbg")
    def zz_pgbg() -> None:
        raise VectorServiceError("HTTP 503", code=503, reason="boot_floor",
                                 engine_body=_body("gate3_latch", "pg_background"))

    main.add_command(zz_pgbg)
    try:
        result = CliRunner().invoke(main, ["zz-pgbg"])
    finally:
        main.commands.pop("zz-pgbg", None)
    assert result.exit_code == 1, result.output
    out = " ".join(result.output.split())
    assert "nx upgrade" in out and "Traceback" not in out
