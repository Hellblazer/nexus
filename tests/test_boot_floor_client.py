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

from nexus.cli import main
from nexus.collection_errors import EngineBootFloorError, boot_floor_error_from_body
from nexus.db import gateway_hold
from nexus.db.engine_reasons import BOOT_FLOOR_REASON
from nexus.db.http_vector_client import VectorServiceError
from tests._cli_tree import missing_commands, named_commands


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
