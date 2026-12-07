# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-p2m1x.35 (fix round 1): the engine's 503 ``boot_floor`` reads the same on every surface a user meets it.

The CLI boundary already renders ``EngineBootFloorError`` for a verb that lets it through. These tests pin the surfaces that
used to bypass it: ``nx store put`` and MCP ``store_put`` (a catalog failure inside ``put_note``), every MCP tool that ends in
``_mcp_tool_error``, the MCP catalog tools, and the CLI verbs that catch ``VectorServiceError`` and re-raise
``click.ClickException(str(exc))`` (``nx search`` is the one driven here). An agent on MCP is told to call the TOOL again;
a person at the CLI is told to run the COMMAND again; neither surface says the other's verb.
"""
from __future__ import annotations

import click
import httpx
import pytest
from click.testing import CliRunner

import nexus.catalog.note_write as nw
import nexus.commands.search_cmd as search_cmd
import nexus.mcp.catalog as mcp_catalog
from nexus.cli import main
from nexus.collection_errors import EngineBootFloorError, boot_floor_error_from_exception
from nexus.db.http_vector_client import VectorServiceError
from nexus.mcp.core import _mcp_tool_error, store_put

pytestmark = pytest.mark.usefixtures("t2_service_env")  # a failed registration records a catalog-hook failure (a T2 write)

_COLLECTION = "knowledge__boot-floor-surfaces__bge-base-en-v15-768__v1"
_CLI_VERB = "Running the command again will not get through sooner"
_MCP_VERB = "Calling this tool again will not get through sooner"


def _body(*missing: str, reason: str = "boot_floor") -> dict:
    return {"error": "the engine is serving migration-only", "reason": reason, "missing": list(missing)}


def _floor_http(*missing: str, reason: str = "boot_floor") -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://engine.invalid/v1/catalog/documents/register")
    return httpx.HTTPStatusError(
        "Server error '503 Service Unavailable' for url 'http://engine.invalid/v1/catalog/documents/register'",
        request=request, response=httpx.Response(503, request=request, json=_body(*missing, reason=reason)))


def _floor_vec(*missing: str) -> VectorServiceError:
    return VectorServiceError("HTTP 503: boot_floor", code=503, reason="boot_floor", engine_body=_body(*missing))


def _flat(text: str) -> str:
    return " ".join(text.split())


def _assert_cli_text(text: str) -> None:
    text = _flat(text)
    assert "migration-only" in text and "name-key drop move" in text and _CLI_VERB in text and "nx doctor" in text, text
    for wrong in ("Call this tool", "HTTPStatusError", "Server error", "HTTP 503"):
        assert wrong not in text, (wrong, text)


def _assert_mcp_text(text: str) -> None:
    text = _flat(text)
    assert "migration-only" in text and "name-key drop move" in text and _MCP_VERB in text, text
    for wrong in ("Run the command", "HTTPStatusError", "Server error", "HTTP 503", "not answering"):
        assert wrong not in text, (wrong, text)


# ── the error: one wording per surface ───────────────────────────────────────────────────────────────────────────────


def test_each_surface_names_its_own_verb_and_never_the_others() -> None:
    cli = _flat(str(EngineBootFloorError(("gate3_latch", "name_key_drop_move"))))
    mcp = _flat(str(EngineBootFloorError(("gate3_latch", "name_key_drop_move"), surface="mcp")))
    assert _CLI_VERB in cli and "Call this tool" not in cli
    assert _MCP_VERB in mcp and "Run the command" not in mcp
    assert cli.replace(_CLI_VERB, "X") == mcp.replace(_MCP_VERB, "X"), "the two differ in the verb alone"


@pytest.mark.parametrize("missing", [("gate3_latch",), ("name_key_drop_move",), ("gate3_latch", "name_key_drop_move"), ("restart", "gate3_latch")])
def test_a_floor_that_waits_on_the_collection_id_moves_says_hours_not_a_minute(missing) -> None:
    """nexus-p2m1x.35: the stamp moves run at 100 chunks and a 20 s pause, about 12 hours for 215,000 chunks. 'Again in a minute or
    two' sent the user to retry a command that cannot succeed for hours."""
    for surface in ("cli", "mcp"):
        text = _flat(str(EngineBootFloorError(missing, surface=surface)))
        assert "minute or two" not in text, text
        assert "hours" in text and "large store" in text, text
        assert "Memory, plans and tuples keep working" in text, text
        assert "nx daemon service status" in text and "nx doctor" in text, "both answer in seconds while the collection routes are closed"
        assert "Waiting does not lift this" not in text, "this wait does lift: it is not the permanent kind"


@pytest.mark.parametrize("missing", [("restart",), ("readiness_unreadable",), ("p35c_readers_absent",), ("p35b_list_missing",), ()])
def test_the_other_floors_keep_their_short_wait_wording(missing) -> None:
    cli = _flat(str(EngineBootFloorError(missing)))
    mcp = _flat(str(EngineBootFloorError(missing, surface="mcp")))
    assert "Run the command again in a minute or two" in cli and "hours" not in cli, cli
    assert "Call this tool again in a minute or two" in mcp and "hours" not in mcp, mcp


@pytest.mark.parametrize("missing", [("pg_background",), ("data_move_libraries",)])
def test_a_permanent_floor_says_waiting_does_not_help_on_every_surface(missing) -> None:
    for surface in ("cli", "mcp"):
        text = _flat(str(EngineBootFloorError(missing, surface=surface)))
        assert "Waiting does not lift this" in text and "in a minute or two" not in text and "hours" not in text, text
        assert "Run the command" not in text and "Call this tool" not in text, text


def test_the_error_is_found_behind_a_wrapper_by_cause_or_context() -> None:
    inner = _floor_http("name_key_drop_move")
    try:
        try:
            raise inner
        except httpx.HTTPStatusError as exc:
            raise RuntimeError("could not register") from exc
    except RuntimeError as caused:
        assert boot_floor_error_from_exception(caused).missing == ("name_key_drop_move",)
    try:
        try:
            raise inner
        except httpx.HTTPStatusError:
            raise RuntimeError("raised while handling it")  # noqa: B904 — the implicit __context__ is the case under test
    except RuntimeError as contextual:
        assert boot_floor_error_from_exception(contextual).missing == ("name_key_drop_move",)


def test_a_wrapper_around_a_non_floor_error_is_not_the_floor() -> None:
    try:
        try:
            raise _floor_http("gate3_latch", reason="tenant_creation_busy")
        except httpx.HTTPStatusError as exc:
            raise RuntimeError("wrapped") from exc
    except RuntimeError as wrapped:
        assert boot_floor_error_from_exception(wrapped) is None
    assert boot_floor_error_from_exception(_floor_http("gate3_latch", reason="tenant_creation_busy")) is None, "the httpx shape keys on the reason too"


def test_a_cause_cycle_ends() -> None:
    a, b = RuntimeError("a"), RuntimeError("b")
    a.__cause__, b.__cause__ = b, a
    assert boot_floor_error_from_exception(a) is None


# ── MCP: every tool that ends in _mcp_tool_error ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("make", [lambda: _floor_http("name_key_drop_move"), lambda: _floor_vec("name_key_drop_move")])
def test_an_mcp_read_tool_answers_a_floor_in_the_mcp_wording(make) -> None:
    reply = _mcp_tool_error("store_get", make())
    assert reply.startswith("Error: ")
    _assert_mcp_text(reply)


def test_an_mcp_tool_error_behind_a_wrapper_is_still_the_floor() -> None:
    try:
        try:
            raise _floor_http("name_key_drop_move")
        except httpx.HTTPStatusError as exc:
            raise RuntimeError("wrapped") from exc
    except RuntimeError as wrapped:
        _assert_mcp_text(_mcp_tool_error("query", wrapped))


def test_another_mcp_failure_keeps_its_own_text() -> None:
    assert "boom" in _mcp_tool_error("store_get", RuntimeError("boom"))
    assert "migration-only" not in _mcp_tool_error("store_get", _floor_http("x", reason="tenant_creation_busy"))


def test_an_mcp_catalog_tool_answers_a_floor_in_the_mcp_wording(monkeypatch) -> None:
    class _Floored:
        def __getattr__(self, name):
            def refuse(*_a, **_k):
                raise _floor_http("name_key_drop_move")
            return refuse

    monkeypatch.setattr(mcp_catalog, "_require_catalog", lambda: (_Floored(), ""))
    reply = mcp_catalog.catalog_search(query="anything")
    assert reply and "error" in reply[0]
    _assert_mcp_text(reply[0]["error"])


def test_the_catalog_resolve_tool_answers_a_floor_in_the_mcp_wording(monkeypatch) -> None:
    """The one catalog handler whose reply is a list of ``"Error: ..."`` strings, not ``{"error": ...}`` rows."""
    class _Floored:
        def __getattr__(self, name):
            def refuse(*_a, **_k):
                raise _floor_http("name_key_drop_move")
            return refuse

    monkeypatch.setattr(mcp_catalog, "_require_catalog", lambda: (_Floored(), ""))
    reply = mcp_catalog.catalog_resolve(corpus="knowledge")
    assert reply and reply[0].startswith("Error: ")
    _assert_mcp_text(reply[0])


# ── CLI verbs that catch VectorServiceError themselves ───────────────────────────────────────────────────────────────


def test_nx_search_under_a_floor_says_what_the_engine_waits_for(monkeypatch) -> None:
    class _Db:
        def collection_exists_raw(self, name):
            raise _floor_vec("name_key_drop_move")

    monkeypatch.setattr(search_cmd, "_t3", lambda **_k: _Db())
    result = CliRunner().invoke(main, ["search", "anything", "--corpus", _COLLECTION])
    assert result.exit_code == 1, result.output
    _assert_cli_text(result.output)
    assert "Traceback" not in result.output


# ── put: nx store put and MCP store_put ──────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def floored_catalog(monkeypatch):
    """Every catalog call is refused with the floor's 503 (the clients' retry has already given up)."""
    holder: dict = {"missing": ("name_key_drop_move",)}

    def refuse(*_a, **_k):
        raise _floor_http(*holder["missing"])

    monkeypatch.setattr("nexus.db.serving_engine_version.require_note_uri_engine", lambda: None)
    monkeypatch.setattr("nexus.mcp_infra.get_collection_row", lambda name, **kw: None)
    monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", refuse)
    monkeypatch.setattr("nexus.catalog.factory.make_catalog_writer", refuse)
    return holder


def test_nx_store_put_under_a_floor_says_what_the_engine_waits_for(floored_catalog) -> None:
    result = CliRunner().invoke(
        main, ["store", "put", "-", "--title", "floor-cli", "--collection", _COLLECTION], input="a note the floor refuses\n")
    assert result.exit_code != 0, result.output
    # The CLI echoes the structured log lines of the failed hook before the verb's own message; the message is what the user acts on.
    message = result.output[result.output.index("could not catalog"):]
    _assert_cli_text(message)
    assert "Nothing was written" in _flat(message)
    assert "catalog registration failed" not in message


def test_mcp_store_put_under_a_floor_says_what_the_engine_waits_for(floored_catalog) -> None:
    reply = store_put(content="a note the floor refuses", collection=_COLLECTION, title="floor-mcp")
    assert reply.startswith("Error")
    _assert_mcp_text(reply)
    assert "Nothing was written" in _flat(reply)
    assert "catalog registration failed" not in reply


@pytest.mark.parametrize("missing", [("pg_background",), ("data_move_libraries",)])
def test_a_put_under_a_permanent_floor_says_waiting_does_not_help(floored_catalog, missing) -> None:
    floored_catalog["missing"] = missing
    cli = CliRunner().invoke(main, ["store", "put", "-", "--title", "floor-perm", "--collection", _COLLECTION], input="note\n")
    mcp = store_put(content="note", collection=_COLLECTION, title="floor-perm")
    for text in (cli.output[cli.output.index("could not catalog"):], mcp):
        assert "Waiting does not lift this" in _flat(text), text
        assert "Nothing was written" in _flat(text)
    assert "Call this tool" not in cli.output[cli.output.index("could not catalog"):] and "Run the command" not in mcp


def test_the_outcome_words_each_surface_with_its_own_verb() -> None:
    outcome = nw.PutNoteOutcome(status=nw.NO_CATALOG, collection=_COLLECTION, boot_floor=EngineBootFloorError(("name_key_drop_move",)))
    assert _CLI_VERB in _flat(nw.failure_message(outcome, subject="'t'"))
    mcp = _flat(nw.failure_message(outcome, subject="content", check="store_get", surface="mcp"))
    assert _MCP_VERB in mcp and "Run the command" not in mcp and "Nothing was written" in mcp


# ── the CLI boundary rewrites only what is plainly a floor ───────────────────────────────────────────────────────────────


def _run_verb(raiser):
    @click.command("zz-floor-verb")
    def verb() -> None:
        raiser()

    main.add_command(verb)
    try:
        return CliRunner().invoke(main, ["zz-floor-verb"])
    finally:
        main.commands.pop("zz-floor-verb", None)


def test_a_click_error_raised_from_none_keeps_its_own_text() -> None:
    def raiser():
        try:
            raise _floor_vec("name_key_drop_move")
        except VectorServiceError:
            raise click.ClickException("collection foo not found; pass --create") from None

    result = _run_verb(raiser)
    assert result.exit_code == 1 and "pass --create" in result.output and "migration-only" not in result.output, result.output


def test_a_click_error_subclass_keeps_its_exit_code() -> None:
    class _Scripted(click.ClickException):
        exit_code = 69

    def raiser():
        try:
            raise _floor_vec("name_key_drop_move")
        except VectorServiceError as exc:
            raise _Scripted("held: scripted") from exc

    result = _run_verb(raiser)
    assert result.exit_code == 69 and "held: scripted" in result.output and "migration-only" not in result.output, result.output


def test_a_usage_error_and_a_plain_click_error_without_a_floor_pass_through() -> None:
    usage = _run_verb(lambda: (_ for _ in ()).throw(click.UsageError("bad flag")))
    assert usage.exit_code == 2 and "bad flag" in usage.output
    plain = _run_verb(lambda: (_ for _ in ()).throw(click.ClickException("nothing to store")))
    assert plain.exit_code == 1 and "nothing to store" in plain.output


def test_a_cause_that_is_not_suppressed_is_still_read() -> None:
    def raiser():
        try:
            raise _floor_vec("name_key_drop_move")
        except VectorServiceError as exc:
            raise click.ClickException(str(exc)) from exc

    result = _run_verb(raiser)
    assert result.exit_code == 1
    _assert_cli_text(result.output)


def test_suppress_context_is_honoured_by_the_walk() -> None:
    try:
        try:
            raise _floor_http("name_key_drop_move")
        except httpx.HTTPStatusError:
            raise RuntimeError("unrelated") from None
    except RuntimeError as hidden:
        assert boot_floor_error_from_exception(hidden) is None


# ── nx store put on a bare subject reads the catalog row first ───────────────────────────────────────────────────────────


def test_nx_store_put_on_a_subject_whose_row_cannot_be_read_under_a_floor_says_what_the_engine_waits_for(floored_catalog) -> None:
    result = CliRunner().invoke(main, ["store", "put", "-", "--title", "floor-row", "--collection", "boot-floor-surfaces"], input="note\n")
    assert result.exit_code != 0, result.output
    message = result.output[result.output.index("cannot read the catalog row"):]
    _assert_cli_text(message)
    assert "refusing to write" in message
