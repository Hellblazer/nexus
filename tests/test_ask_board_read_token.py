# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx ask`` on a machine that holds only a ``board-read`` service token (nexus-kp0xx).

The lab panel on chas runs ``nx ask list --json`` with a credential that can read the threads board and the
ask answer records and nothing else. This runs the real command against the engine substrate (the PG and jar
every substrate test uses): the token is the only credential in the environment (``NX_SERVICE_URL`` and
``NX_SERVICE_TOKEN``, the same two variables any nx credential uses; no new setting), the listing comes back,
and a write command is refused with a message that names the scope, not a generic "check the service".
"""
from __future__ import annotations

import contextlib
import json
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from nexus.commands.ask import Seams, ask_group
from nexus.identity.bind_client import IdentityClient
from nexus.commands.service_cmd import service
from nexus.console.threads import BeadsResult
from nexus.db.t2.http_token_store import HttpTokenStore
from tests import _tenant_pool
from tests._engine_substrate import ensure_engine, minted_test_tenant

FIXTURES = Path(__file__).parent / "fixtures" / "asks"
ASK_ID = "d1105-k9kr9-keying"
REF = f"halcyon/{ASK_ID}"


@pytest.fixture
def engine() -> dict:
    return ensure_engine()


def _put(engine: dict, token: str, project: str, title: str, content: str) -> None:
    resp = httpx.post(
        f"{engine['base_url']}/v1/memory/put", json={"project": project, "title": title, "content": content},
        headers={"Authorization": f"Bearer {token}"}, timeout=60,
    )
    assert resp.status_code == 200, resp.text


@pytest.fixture
def board_read_only(engine: dict, monkeypatch: pytest.MonkeyPatch):
    """A tenant with one ask on its threads board and one answer record, and an environment whose only credential
    is the tenant's board-read token. Yields ``(tenant, board_read_token, tenant_token)``."""
    with minted_test_tenant(engine) as (tenant, tenant_token):
        # The engine fences a threads entry that carries an identity: line (RDR-253): the identity must exist.
        seat = IdentityClient(engine["base_url"], tenant_token).create_seat("lab-panel-asker")["id"]
        # A seat nobody holds still wants its owner's token for a write; a lease of "unleased" is the engine's own
        # tokenless case (an attested write), so staging the row needs no identity token. The same psql the identity
        # journeys use to backdate a renewal sets it.
        staged = _tenant_pool.psql(
            engine, "UPDATE nexus.identity_records SET lease = 'unleased' WHERE tenant_id = :'tenant' AND id = :'id' RETURNING id;",
            tenant=tenant, id=seat)
        assert staged.returncode == 0 and seat in staged.stdout, f"could not stage {seat}: {staged.stderr} {staged.stdout}"
        board_text = (FIXTURES / "halcyon.txt").read_text(encoding="utf-8").replace("identity: i12", f"identity: {seat}", 1)
        _put(engine, tenant_token, "threads", "halcyon", board_text)
        _put(engine, tenant_token, "private", "not-the-board", "a project the board-read token must not see")
        with HttpTokenStore(base_url=engine["base_url"], _token=engine["bearer"]) as admin:
            issued = admin.issue_token(tenant, label="lab-panel", scope="board-read")
        assert issued["scope"] == "board-read"
        board_read = issued["token"]
        monkeypatch.setenv("NX_STORAGE_BACKEND", "service")
        monkeypatch.setenv("NX_SERVICE_URL", engine["base_url"])
        monkeypatch.setenv("NX_SERVICE_TOKEN", board_read)
        for name in ("NX_SERVICE_HOST", "NX_SERVICE_PORT", "NX_MINT_TOKEN"):
            monkeypatch.delenv(name, raising=False)
        yield tenant, board_read, tenant_token


def _seams(**over) -> Seams:
    # bd is not on the lab host and is no part of this test: its reader is the one seam replaced.
    base = {"beads": lambda: BeadsResult((), error="bd is not installed here")}
    base.update(over)
    return Seams(**base)


def test_ask_list_json_runs_with_only_a_board_read_token(board_read_only) -> None:
    result = CliRunner().invoke(ask_group, ["list", "--json"], obj=_seams())
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    refs = [a["ref"] for name in ("interrupt", "batch", "quiet", "conditional", "answered") for a in data[name]]
    assert REF in refs, data
    assert data["unreadable"] == []


def test_ask_list_json_reads_the_answer_records_project_with_only_a_board_read_token(board_read_only, engine: dict) -> None:
    """The ``asks`` project is the second project the token may read: an answer record put there moves the ask to the
    answered group, which only happens when ``nx ask list`` read it back through the board-read token."""
    _tenant, _board_read, tenant_token = board_read_only
    first = json.loads(CliRunner().invoke(ask_group, ["list", "--json"], obj=_seams()).stdout)
    ask = next(a for a in first["batch"] if a["ref"] == REF)
    assert first["answered"] == []
    _put(engine, tenant_token, "asks", f"{ask['identity']}/{ASK_ID}/{ask['version']}",
         (FIXTURES / "answer_record_v1.json").read_text(encoding="utf-8"))
    again = json.loads(CliRunner().invoke(ask_group, ["list", "--json"], obj=_seams()).stdout)
    assert [a["ref"] for a in again["answered"]] == [REF], again


def test_the_real_nx_entry_point_hits_no_refused_route_with_only_a_board_read_token(board_read_only, monkeypatch) -> None:
    """``nx ask list --json`` through the top-level ``nexus.cli.main`` (its startup hooks included), with only
    NX_SERVICE_URL and NX_SERVICE_TOKEN set. Every HTTP request the process makes is recorded: none may be refused
    (401 or 403), and every authenticated one is a GET of the three board-read routes."""
    from nexus.cli import main  # noqa: PLC0415 -- the entry point under test, imported after the env is set

    seen: list[tuple[str, str, int]] = []
    real_send = httpx.Client.send

    def recording_send(self, request, **kwargs):
        response = real_send(self, request, **kwargs)
        seen.append((request.method, request.url.path, response.status_code))
        return response

    monkeypatch.setattr(httpx.Client, "send", recording_send)
    result = CliRunner().invoke(main, ["ask", "list", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert REF in [a["ref"] for name in ("interrupt", "batch", "quiet", "conditional", "answered") for a in data[name]]
    assert seen, "the command made no HTTP request: the recording saw nothing"
    refused = [r for r in seen if r[2] in (401, 403)]
    assert not refused, f"a startup hook or the command hit a refused route: {refused}"
    board_routes = {"/v1/memory/all", "/v1/memory/get", "/v1/memory/list"}
    other = [r for r in seen if r[1].startswith("/v1/") and not (r[0] == "GET" and r[1] in board_routes)]
    assert not other, f"requests outside the board-read surface: {other}"


def test_ask_show_json_reads_an_answer_record_with_only_a_board_read_token(board_read_only) -> None:
    result = CliRunner().invoke(ask_group, ["show", REF, "--json"], obj=_seams())
    assert result.exit_code == 0, result.output
    shown = json.loads(result.stdout)
    assert shown["ref"] == REF and shown["answer"] is None


def test_the_board_read_token_is_refused_every_other_project_by_the_engine(board_read_only, engine: dict) -> None:
    _tenant, board_read, _tenant_token = board_read_only
    headers = {"Authorization": f"Bearer {board_read}"}
    for params in ({"project": "private"}, {"project": "threads", "id": "1"}, {}):
        resp = httpx.get(f"{engine['base_url']}/v1/memory/all", params=params, headers=headers, timeout=60)
        assert resp.status_code == 403, (params, resp.text)


def test_a_write_command_with_a_board_read_token_says_it_is_read_only(board_read_only) -> None:
    list_result = CliRunner().invoke(ask_group, ["list", "--json"], obj=_seams())
    version = next(a["version"] for a in json.loads(list_result.stdout)["batch"] if a["ref"] == REF)
    seams = _seams(tty=lambda: "/dev/ttys000", cli_sender=lambda: "c11c11c1-1c11-4c11-8c11-c11c11c11c11",
                   lock=contextlib.nullcontext)
    result = CliRunner().invoke(
        ask_group, ["answer", REF, "1", "--expect", version, "--via", "cli"], obj=seams,
    )
    assert result.exit_code != 0, result.output
    # The engine's own refusal text, then what the command needs; no advice to issue a token or to check the service.
    assert "a 'board-read' credential is read-only: it may only GET /v1/memory/list" in result.output, result.output
    assert "This command needs a read-write token; the configured token is board-read (read-only)." in result.output, result.output
    assert "nx doctor" not in result.output and "nx service token issue" not in result.output, result.output


def test_the_cli_offers_board_read_to_issue_and_rotate() -> None:
    for verb in ("issue", "rotate"):
        out = CliRunner().invoke(service, ["token", verb, "--help"]).output
        assert "board-read" in out, (verb, out)


class _Resp:
    def __init__(self, status_code: int, text: str) -> None:
        self.status_code, self.text = status_code, text


class _Exc(Exception):
    def __init__(self, response: object) -> None:
        super().__init__("boom")
        self.response = response


def test_the_refusal_message_carries_the_engine_text_and_names_what_the_command_needs() -> None:
    from nexus.commands._helpers import _board_read_refusal

    engine = "forbidden: a 'board-read' credential is read-only: it may only GET /v1/memory/list"
    msg = _board_read_refusal(_Exc(_Resp(403, json.dumps({"error": engine}))))
    assert msg == f"{engine}. This command needs a read-write token; the configured token is board-read (read-only)."
    raw = _board_read_refusal(_Exc(_Resp(403, "plain 'board-read' text")))
    assert raw is not None and raw.startswith("plain 'board-read' text.")
    assert _board_read_refusal(_Exc(_Resp(403, json.dumps({"error": "forbidden"})))) is None
    assert _board_read_refusal(_Exc(_Resp(500, engine))) is None
    assert _board_read_refusal(_Exc(None)) is None
