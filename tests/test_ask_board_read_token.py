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

import click
import httpx
import pytest
from click.testing import CliRunner

from nexus.commands.ask import Seams, ask_group
from nexus.commands.service_cmd import service
from nexus.console.threads import BeadsResult
from nexus.db.t2.http_token_store import HttpTokenStore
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
        _put(engine, tenant_token, "threads", "halcyon", (FIXTURES / "halcyon.txt").read_text(encoding="utf-8"))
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
    assert "board-read" in result.output and "read-only" in result.output, result.output
    assert "nx doctor" not in result.output, result.output


def test_the_cli_offers_board_read_to_issue_and_rotate() -> None:
    for verb in ("issue", "rotate"):
        out = CliRunner().invoke(service, ["token", verb, "--help"]).output
        assert "board-read" in out, (verb, out)
