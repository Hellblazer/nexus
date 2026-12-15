# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-hxa24; src/nexus/mcp/client_workspace.py
"""A Codex tool call is read in the project of its thread (RDR-268, code review S2).

Codex starts a plugin server in the plugin's directory and advertises no MCP roots, so ``nx_answer``'s project cannot come
from the working directory. Codex does send ``_meta["x-codex-turn-metadata"]["workspaces"]`` on each call, keyed by the git
repository root of the thread's directory. A real ``MCPServer`` is driven through the SDK client path; the tools call the
same two functions ``nx_answer`` does.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from mcp.server.mcpserver import MCPServer

from nexus.mcp import client_workspace
from nexus.mcp.core import _nx_answer_session_project, _nx_answer_session_project_aliases
from tests._mcp_inproc import call_tool

THREAD = "019e0000-cccc-7000-8000-000000000003"
OTHER = "019e0000-dddd-7000-8000-000000000004"


def _meta(thread: str | None, *roots: Path, empty: bool = False) -> dict:
    meta: dict = {"callId": "call-1"}
    if thread:
        meta.update(threadId=thread, sessionId=thread)
    if roots or empty:
        meta["x-codex-turn-metadata"] = {"turn_id": "t1", "workspaces": {str(r): {"has_changes": False} for r in roots}}
    return meta


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MCPServer:
    plugin_dir = tmp_path / "plugin-root"
    plugin_dir.mkdir()
    monkeypatch.chdir(plugin_dir)  # where Codex starts a plugin server
    monkeypatch.setattr(client_workspace, "_LAST", client_workspace.OrderedDict())
    server = MCPServer("probe")

    @server.tool()
    def where() -> str:
        return json.dumps({"project": _nx_answer_session_project(), "aliases": list(_nx_answer_session_project_aliases())})

    client_workspace.install(server)
    return server


def _where(server: MCPServer, meta: dict | None) -> dict:
    result = call_tool(server, "where", meta=meta)
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd, check=True,
                   capture_output=True)


def test_the_project_is_the_threads_repository_not_the_servers_directory(server: MCPServer, tmp_path: Path) -> None:
    repo = tmp_path / "my-repo"
    repo.mkdir()
    assert _where(server, _meta(THREAD, repo))["project"] == "my-repo"


def test_a_call_with_no_workspace_keeps_the_servers_directory(server: MCPServer) -> None:
    assert _where(server, _meta(THREAD))["project"] == "plugin-root"
    assert _where(server, None)["project"] == "plugin-root"


def test_a_linked_worktree_names_its_primary_checkout_as_the_alias(server: MCPServer, tmp_path: Path) -> None:
    primary = tmp_path / "primary"
    primary.mkdir()
    _git("init", "-q", cwd=primary)
    _git("commit", "-q", "--allow-empty", "-m", "x", cwd=primary)
    linked = tmp_path / "wt" / "session-1"
    linked.parent.mkdir()
    _git("worktree", "add", "-q", "-b", "feature/x", str(linked), cwd=primary)
    seen = _where(server, _meta(THREAD, linked))
    assert seen == {"project": "session-1", "aliases": ["primary"]}


def test_the_last_root_of_a_thread_serves_a_call_sent_before_git_was_read(server: MCPServer, tmp_path: Path) -> None:
    repo = tmp_path / "late-repo"
    repo.mkdir()
    assert _where(server, _meta(THREAD, repo))["project"] == "late-repo"
    assert _where(server, _meta(THREAD, empty=True))["project"] == "late-repo", "workspaces still empty: the thread's root"
    assert _where(server, _meta(OTHER, empty=True))["project"] == "plugin-root", "another thread has none"


def test_each_thread_reads_its_own_project(server: MCPServer, tmp_path: Path) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir(), two.mkdir()
    assert _where(server, _meta(THREAD, one))["project"] == "one"
    assert _where(server, _meta(OTHER, two))["project"] == "two"
    assert _where(server, _meta(THREAD, empty=True))["project"] == "one"


@pytest.mark.parametrize("bad", ["relative/path", "/no/such/dir/at/all", "", 7])
def test_a_workspace_that_is_not_an_existing_absolute_directory_is_ignored(server: MCPServer, bad: object) -> None:
    meta = {"threadId": THREAD, "x-codex-turn-metadata": {"workspaces": {bad: {}}}}
    assert _where(server, meta)["project"] == "plugin-root"


def _probe_server(monkeypatch: pytest.MonkeyPatch, host: str, plugin_dir: Path) -> tuple[MCPServer, bool]:
    monkeypatch.setenv("NX_MCP_HOST", host)
    monkeypatch.chdir(plugin_dir)
    monkeypatch.setattr(client_workspace, "_LAST", client_workspace.OrderedDict())
    server = MCPServer("probe")

    @server.tool()
    def where() -> str:
        return json.dumps({"project": _nx_answer_session_project()})

    before = len(server.middleware)
    installed = client_workspace.install_if_codex(server)
    assert len(server.middleware) == before + (1 if installed else 0), "the return value and the middleware disagree"
    return server, installed


@pytest.mark.parametrize(("host", "expected"), [("", False), ("claude", False), ("codex", True)])
def test_the_workspace_is_installed_only_under_the_codex_host(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, expected: bool) -> None:
    plugin_dir, repo = tmp_path / "plugin-root", tmp_path / "the-repo"
    plugin_dir.mkdir()
    repo.mkdir()
    server, installed = _probe_server(monkeypatch, host, plugin_dir)
    assert installed is expected
    # what the install does to a call: under Codex the thread's repository is the project, anywhere else the directory is
    assert _where(server, _meta(THREAD, repo))["project"] == ("the-repo" if expected else "plugin-root")


@pytest.mark.parametrize("workspaces", [None, [], "/a/path", 7, {}])
def test_turn_metadata_that_names_no_workspace_map_is_ignored(server: MCPServer, workspaces: object) -> None:
    meta = {"threadId": THREAD, "x-codex-turn-metadata": {"workspaces": workspaces}}
    assert _where(server, meta)["project"] == "plugin-root"
    assert client_workspace.workspace_of({"_meta": {"x-codex-turn-metadata": "not a map"}}) is None
    assert client_workspace.workspace_of({"_meta": "not a map"}) is None
    assert client_workspace.workspace_of(None) is None


def test_only_the_most_recent_threads_are_remembered(server: MCPServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_workspace, "MAX_THREADS", 2)
    threads = [f"019e0000-{n:04x}-7000-8000-{n:012x}" for n in (1, 2, 3)]
    roots = [tmp_path / name for name in ("r1", "r2", "r3")]
    for thread, root in zip(threads, roots):
        root.mkdir()
        assert _where(server, _meta(thread, root))["project"] == root.name
    assert _where(server, _meta(threads[2], empty=True))["project"] == "r3"
    assert _where(server, _meta(threads[1], empty=True))["project"] == "r2"
    assert _where(server, _meta(threads[0], empty=True))["project"] == "plugin-root", "the oldest thread was forgotten"
    assert len(client_workspace._LAST) <= 2  # noqa: SLF001


def test_the_workspace_root_is_readable_during_a_call_and_gone_after_it(server: MCPServer, tmp_path: Path) -> None:
    repo = tmp_path / "my-repo"
    repo.mkdir()
    seen: list[Path | None] = []

    @server.tool()
    def root() -> str:
        seen.append(client_workspace.current_root())
        return "ok"

    assert client_workspace.current_root() is None
    call_tool(server, "root", meta=_meta(THREAD, repo))
    call_tool(server, "root", meta=None)
    assert seen == [repo, None], "the call's own root, and none for a call that names no workspace"
    assert client_workspace.current_root() is None
