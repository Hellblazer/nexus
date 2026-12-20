# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-271 chosen sites (nexus-1gdv0.4.4): MCP ``memory_get`` and a person's ``nx memory get`` count as chosen reads.

Every read counts in ``access_count``; only these two paths also raise ``chosen_count``. The counters are read with
``db.get_all``, which does not count, so a check never moves what it checks. A board-read credential cannot reach
either site today (``/resolve`` and ``/get`` by id answer it 403, ``BoardReadGuard``), so ``chosen`` adds no new refusal.
"""
from __future__ import annotations

import contextlib
from collections.abc import Iterator

import pytest
from click.testing import CliRunner

import nexus.commands.memory as memory_cmd
from nexus.cli import main
from nexus.db.t2 import T2Database
from nexus.mcp import core

PROJECT = "chosen-sites"


def _counts(db: T2Database, title: str) -> tuple[int, int]:
    row = next(r for r in db.get_all(PROJECT) if r["title"] == title)
    assert (row["chosen_at"] != "") == (row["chosen_count"] > 0), "a chosen read stamps chosen_at, and no other read does"
    return int(row["access_count"]), int(row["chosen_count"])


@pytest.fixture
def mcp_db(db: T2Database, monkeypatch: pytest.MonkeyPatch) -> T2Database:
    monkeypatch.setattr(core, "_t2_ctx", lambda: contextlib.nullcontext(db))
    return db


@pytest.fixture
def cli_db(db: T2Database, monkeypatch: pytest.MonkeyPatch) -> T2Database:
    @contextlib.contextmanager
    def handle() -> Iterator[T2Database]:
        yield db

    monkeypatch.setattr(memory_cmd, "t2_handle", handle)
    return db


def _terminals(monkeypatch: pytest.MonkeyPatch, answer: bool) -> None:
    monkeypatch.setattr(memory_cmd, "_both_streams_are_terminals", lambda: answer)


# ── MCP memory_get ───────────────────────────────────────────────────────────────

@pytest.mark.t2_tenant
def test_a_hook_read_and_one_mcp_get_raise_access_count_by_two_and_chosen_count_by_one(mcp_db: T2Database) -> None:
    """The RDR's minimum viable validation."""
    mcp_db.put(project=PROJECT, title="row.md", content="body")
    assert _counts(mcp_db, "row.md") == (0, 0)
    entry, _ = mcp_db.resolve_title(project=PROJECT, title="row.md")          # the hook path: no chosen
    assert entry is not None
    assert "body" in core.memory_get(project=PROJECT, title="row.md")
    assert _counts(mcp_db, "row.md") == (2, 1)


@pytest.mark.t2_tenant
def test_two_mcp_gets_count_two_but_an_ambiguous_prefix_and_a_search_count_none(mcp_db: T2Database) -> None:
    mcp_db.put(project=PROJECT, title="exact.md", content="needle one")
    mcp_db.put(project=PROJECT, title="twin-a.md", content="needle two")
    mcp_db.put(project=PROJECT, title="twin-b.md", content="needle three")
    core.memory_get(project=PROJECT, title="exact.md")
    core.memory_get(project=PROJECT, title="exact.md")
    assert _counts(mcp_db, "exact.md")[1] == 2

    assert "Ambiguous" in core.memory_get(project=PROJECT, title="twin")
    assert "needle" in core.memory_search(query="needle", project=PROJECT)
    core.memory_get(project=PROJECT, title="")                                # the title list is not a pick
    assert [_counts(mcp_db, t)[1] for t in ("exact.md", "twin-a.md", "twin-b.md")] == [2, 0, 0]


# ── nx memory get ────────────────────────────────────────────────────────────────

def _seed(db: T2Database) -> int:
    return db.put(project=PROJECT, title="cli.md", content="cli body")


def _by_id(row_id: int) -> list[str]:
    return ["memory", "get", str(row_id)]


def _by_title() -> list[str]:
    return ["memory", "get", "--project", PROJECT, "--title", "cli.md"]


_CASES = [
    # (both streams a terminal, flags, chosen_count change)
    (True, [], 1),                       # a person at a terminal
    (False, [], 0),                      # a pipe, a script, an agent's Bash tool
    (False, ["--chosen"], 1),            # an agent that says it is choosing
    (True, ["--not-chosen"], 0),         # a person who says it is not
]


@pytest.mark.t2_tenant
@pytest.mark.parametrize("form", ["id", "title"])
def test_nx_memory_get_counts_chosen_by_the_terminal_rule_and_the_flags(
    cli_db: T2Database, monkeypatch: pytest.MonkeyPatch, form: str,
) -> None:
    """One row, read through each case in turn: every read moves access_count, only a chosen one moves chosen_count.

    Both flags together are a usage error and make no read, so neither counter moves.
    """
    row_id = _seed(cli_db)
    base = _by_id(row_id) if form == "id" else _by_title()
    access = chosen = 0
    for terminals, flags, delta in _CASES:
        _terminals(monkeypatch, terminals)
        result = CliRunner().invoke(main, base + flags)
        assert result.exit_code == 0, result.output
        assert "cli body" in result.output
        access, chosen = access + 1, chosen + delta
        assert _counts(cli_db, "cli.md") == (access, chosen), (terminals, flags)

    result = CliRunner().invoke(main, base + ["--chosen", "--not-chosen"])
    assert result.exit_code == 2
    assert "--chosen and --not-chosen cannot be used together" in result.output
    assert _counts(cli_db, "cli.md") == (access, chosen)


def test_the_terminal_rule_reads_both_streams_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CODEX_TOOL_CALL_ID", raising=False)

    class Stream:
        def __init__(self, tty: bool) -> None:
            self.tty = tty

        def isatty(self) -> bool:
            return self.tty

    for stdin, stdout, expect in [(True, True, True), (True, False, False), (False, True, False), (False, False, False)]:
        monkeypatch.setattr(memory_cmd.sys, "stdin", Stream(stdin))
        monkeypatch.setattr(memory_cmd.sys, "stdout", Stream(stdout))
        assert memory_cmd._both_streams_are_terminals() is expect


class _Tty:
    def isatty(self) -> bool:
        return True


class _Closed:
    def isatty(self) -> bool:
        raise ValueError("I/O operation on closed file")


class _NoIsatty:
    pass


@pytest.mark.parametrize("stdin, stdout", [
    (None, _Tty()), (_Tty(), None), (None, None),                    # a detached stream
    (_Closed(), _Tty()), (_Tty(), _Closed()),                         # a closed one
    (_NoIsatty(), _Tty()), (_Tty(), _NoIsatty()),                     # an object with no isatty
])
def test_a_stream_that_is_missing_closed_or_has_no_isatty_is_not_a_terminal(
    monkeypatch: pytest.MonkeyPatch, stdin: object, stdout: object,
) -> None:
    monkeypatch.delenv("CODEX_TOOL_CALL_ID", raising=False)
    monkeypatch.setattr(memory_cmd.sys, "stdin", stdin)
    monkeypatch.setattr(memory_cmd.sys, "stdout", stdout)
    assert memory_cmd._both_streams_are_terminals() is False


def test_a_codex_tool_call_shell_is_not_a_person_even_with_a_terminal_on_both_streams(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Codex exec_command with tty=true reports a terminal on both streams (probe, 2026-12-19); its shell carries
    CODEX_TOOL_CALL_ID and a person's own terminal does not."""
    monkeypatch.setattr(memory_cmd.sys, "stdin", _Tty())
    monkeypatch.setattr(memory_cmd.sys, "stdout", _Tty())
    monkeypatch.delenv("CODEX_TOOL_CALL_ID", raising=False)
    assert memory_cmd._both_streams_are_terminals() is True
    monkeypatch.setenv("CODEX_TOOL_CALL_ID", "call_abc123")
    assert memory_cmd._both_streams_are_terminals() is False


@pytest.mark.t2_tenant
def test_in_a_codex_shell_the_read_is_not_chosen_unless_chosen_is_passed(
    cli_db: T2Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real rule with a terminal on both streams: CODEX_TOOL_CALL_ID turns it off, --chosen still turns it on."""
    row_id = _seed(cli_db)
    monkeypatch.setattr(memory_cmd, "_is_terminal", lambda stream: True)
    monkeypatch.delenv("CODEX_TOOL_CALL_ID", raising=False)
    assert CliRunner().invoke(main, _by_id(row_id)).exit_code == 0
    assert _counts(cli_db, "cli.md") == (1, 1)                        # a person at a terminal
    monkeypatch.setenv("CODEX_TOOL_CALL_ID", "call_abc123")
    assert CliRunner().invoke(main, _by_id(row_id)).exit_code == 0
    assert _counts(cli_db, "cli.md") == (2, 1)                        # the same terminals in a Codex tool call
    assert CliRunner().invoke(main, _by_id(row_id) + ["--chosen"]).exit_code == 0
    assert _counts(cli_db, "cli.md") == (3, 2)


@pytest.mark.t2_tenant
def test_the_cloud_leg_probes_prove_chosen_is_read_and_move_no_counter() -> None:
    """The release leg runs these two snippets against a hosted engine: they must pass on an engine that reads
    ``chosen``, fail on one that does not, and leave every stored row as it was."""
    import importlib.util
    from pathlib import Path

    from nexus.db.t2.http_memory_store import HttpMemoryStore

    path = Path(__file__).parent / "e2e" / "lib" / "cloud_leg_route_snippets.py"
    spec = importlib.util.spec_from_file_location("cloud_leg_route_snippets_1gdv0", path)
    snippets = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(snippets)
    probes = [s.replace("@label@", "chosen-probe") for s in (snippets.MEMORY_GET_CHOSEN, snippets.MEMORY_RESOLVE_CHOSEN)]

    store = HttpMemoryStore()
    store.put("threads", "cloudleg-chosen-probe", "a row beside the absent title")
    before = store.get_all("threads")
    for probe in probes:
        exec(compile(probe, "probe", "exec"), {})  # noqa: S102 — the leg runs the same text with python -c
    assert store.get_all("threads") == before

    real = HttpMemoryStore._get

    def ignores_chosen(self, path, params=None, **kw):
        return real(self, path, params={k: v for k, v in (params or {}).items() if k != "chosen"}, **kw)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(HttpMemoryStore, "_get", ignores_chosen)
        for probe in probes:
            with pytest.raises((SystemExit, AssertionError), match="chosen=maybe (was accepted on /resolve|answered 404)"):
                exec(compile(probe, "probe", "exec"), {})  # noqa: S102
