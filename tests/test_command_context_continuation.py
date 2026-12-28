# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx command-context continuation`` and the ``/conexus:continuation`` command that reads it.

Split out of ``tests/test_command_context_command.py``, which is over its file-size cap. The runner-faked tests replace
the preamble's subprocess calls; the cloud-copy tests pin the service endpoint through the environment.
"""
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner


# ---------------------------------------------------------------------------
# P2.4: stub fixture for continuation subprocess calls
# ---------------------------------------------------------------------------


@pytest.fixture
def stub_continuation_subprocess(monkeypatch) -> None:
    """Stub subprocess calls in command_context so continuation tests are fast.

    The continuation subcommand shells to git, gh, bd, and nx -- all of
    which are absent or slow in tmp_path.  This fixture stubs
    ``_check_output`` (git, gh and nx) and ``run_bounded`` (bd) to return fast fallbacks,
    exercising the render structure without the live toolchain.
    """
    import subprocess as _sp

    from nexus.commands import command_context as cc

    def _fake_check_output(cmd, *args, **kwargs):  # noqa: ANN001
        # Return plausible output for each known command pattern
        cmd_str = " ".join(str(c) for c in cmd)
        if "git" in cmd_str and "branch" in cmd_str:
            return "no-branch\n"
        if "git" in cmd_str and "log" in cmd_str:
            return "abc1234 feat: stub commit\n"
        if "git" in cmd_str and "status" in cmd_str:
            return ""
        if "git" in cmd_str and "rev-parse" in cmd_str and "abbrev-ref" in cmd_str:
            return "(no upstream)\n"
        if "git" in cmd_str and "rev-list" in cmd_str:
            return "0\n"
        if "nx" in cmd_str and "memory" in cmd_str:
            return "(no active-project memory)\n"
        if "gh" in cmd_str:
            return ""
        return ""

    def _fake_run(cmd, *args, **kwargs):  # noqa: ANN001
        return _sp.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(cc, "_check_output", _fake_check_output)
    monkeypatch.setattr(cc, "run_bounded", _fake_run)


# ---------------------------------------------------------------------------
# P2.4: continuation subcommand -- structural contract
# ---------------------------------------------------------------------------


def test_continuation_registered_as_subcommand() -> None:
    """continuation must be registered on the command_context group."""
    from nexus.commands.command_context import command_context

    assert "continuation" in command_context.commands


def test_continuation_exits_zero(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """continuation subcommand exits 0 in a non-git tmp_path."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(main, ["command-context", "continuation"])
    assert result.exit_code == 0, result.output


def test_continuation_has_target_file_line(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """continuation output contains '**Target file:**'."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(main, ["command-context", "continuation"])
    assert "**Target file:**" in result.output


def test_continuation_target_is_under_the_nexus_config_dir_named_for_the_identity(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """nexus-7t5q1: never a temp directory; the header and last line a restart's start check reads."""
    from nexus.cli import main
    from nexus.identity import token_header

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(token_header, "recorded", lambda: SimpleNamespace(identity="i12", generation=4))
    result = CliRunner().invoke(main, ["command-context", "continuation"])
    assert result.exit_code == 0, result.output
    [line] = [ln for ln in result.output.splitlines() if ln.startswith("**Target file:**")]
    target = Path(line.split("`")[1])
    assert target.parent == tmp_path / "cfg" / "continuations" / "i12"
    assert re.fullmatch(r"[0-9a-f]{32}\.md", target.name)
    block = result.output.split("### Continuation file", 1)[1]
    for wanted in ("Continuation-Identity: i12", "Continuation-Generation: 4", f"Continuation-Nonce: {target.stem}",
                   "Continuation-Expires: ", f"`HANDOFF-COMPLETE i12 {target.stem}`", f"chmod 600 {shlex.quote(str(target))}"):
        assert wanted in block
    if os.name != "nt":
        assert target.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(("sid", "directory"), [
    ("aaaaaaaa-1111-2222-3333-444444444444", "session-aaaaaaaa"), ("", "unbound"), ("../../x", "unbound"),
], ids=["session", "no-session", "unsafe-session"])
def test_continuation_target_without_an_identity(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess, sid: str, directory: str
) -> None:
    from nexus.cli import main
    from nexus.identity import token_header

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.delenv("NX_SESSION_ID", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
    monkeypatch.setattr(token_header, "recorded", lambda: None)
    out = CliRunner().invoke(main, ["command-context", "continuation"]).output
    [line] = [ln for ln in out.splitlines() if ln.startswith("**Target file:**")]
    assert Path(line.split("`")[1]).parent == tmp_path / "cfg" / "continuations" / directory


#: A service another session can reach. No test here opens a connection to it.
_SHARED_SERVICE = "https://memory.example.test"


def _continuation_output(
    monkeypatch, tmp_path: Path, *args: str, service: str | None = _SHARED_SERVICE, config: str = "cfg"
) -> str:
    """The preamble's output in a repository named ``my repo``, with the memory service at *service* (``None``: no
    service is configured)."""
    from nexus.cli import main

    repo = tmp_path / "my repo"
    repo.mkdir(exist_ok=True)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / config))
    for name in ("NX_SERVICE_URL", "NX_SERVICE_TOKEN", "NX_SERVICE_HOST", "NX_SERVICE_PORT", "NX_MINT_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    if service is not None:
        monkeypatch.setenv("NX_SERVICE_URL", service)
        monkeypatch.setenv("NX_SERVICE_TOKEN", "test-token")
    result = CliRunner().invoke(main, ["command-context", "continuation", *args])
    assert result.exit_code == 0, result.output
    return result.output


@pytest.mark.parametrize("remote", [None, "", "false"])
@pytest.mark.parametrize("service", [_SHARED_SERVICE, "http://127.0.0.1:8765", None], ids=["shared", "loopback", "none"])
def test_a_local_continuation_names_no_cloud_copy(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess, remote: str | None, service: str | None
) -> None:
    """A local session gets neither the Cloud copy block nor the No cloud copy fallback, whatever service it has."""
    monkeypatch.delenv("CLAUDE_CODE_REMOTE", raising=False)
    if remote is not None:
        monkeypatch.setenv("CLAUDE_CODE_REMOTE", remote)
    assert "cloud copy" not in _continuation_output(monkeypatch, tmp_path, service=service).lower()


def test_a_cloud_continuation_gives_the_commands_that_store_the_file_and_read_it_back(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """The two commands must parse as `nx memory` calls and name one entry, and the stored text is the target file."""
    from nexus.commands.memory import memory

    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    out = _continuation_output(monkeypatch, tmp_path)
    target = next(ln for ln in out.splitlines() if ln.startswith("**Target file:**")).split("`")[1]
    commands = [shlex.split(ln) for ln in out.split("**Cloud copy**", 1)[1].splitlines() if ln.startswith("    nx ")]
    [put, get] = commands
    assert put[-2:] == ["<", target]
    parsed = [
        memory.commands[argv[2]].make_context(argv[2], argv[3:]).params for argv in (put[:-2], get)
    ]
    assert [p["project"] for p in parsed] == ["my repo_active"] * 2
    assert parsed[0]["title"] == parsed[1]["title"] and parsed[0]["title"].startswith("continuation-")
    assert parsed[0]["ttl"] == "7d" and parsed[0]["content"] == "-"


def test_two_cloud_handoffs_of_one_day_get_two_titles(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """A put to an existing title overwrites it, so each handoff needs its own."""
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    titles = [
        next(ln for ln in _continuation_output(monkeypatch, tmp_path).splitlines() if ln.startswith("    nx memory get"))
        for _ in range(2)
    ]
    assert titles[0] != titles[1]


def test_the_other_true_spelling_of_the_cloud_flag_names_a_cloud_copy(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "1")
    assert "**Cloud copy**" in _continuation_output(monkeypatch, tmp_path)


def test_a_config_directory_with_a_space_is_quoted_in_the_printed_commands(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    out = _continuation_output(monkeypatch, tmp_path, config="my cfg")
    target = next(ln for ln in out.splitlines() if ln.startswith("**Target file:**")).split("`")[1]
    put = next(shlex.split(ln) for ln in out.splitlines() if ln.startswith("    nx memory put"))
    assert put[-2:] == ["<", target]
    chmod = next(ln for ln in out.splitlines() if "chmod 600" in ln).split("`")[1]
    assert shlex.split(chmod) == ["chmod", "600", target]


@pytest.mark.parametrize(
    "service", ["http://127.0.0.1:8765", "http://localhost:8765", "http://[::1]:8765", None]
)
def test_a_cloud_session_without_a_shared_service_promises_no_copy(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess, service: str | None
) -> None:
    """A service inside the container, or none at all, is one no other session can read."""
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    out = _continuation_output(monkeypatch, tmp_path, service=service)
    assert "**Cloud copy**" not in out
    assert "nx memory put" not in out and "nx memory get" not in out
    assert "**No cloud copy**" in out and "whole handoff" in out


def test_the_command_takes_the_topic_inline_so_codex_keeps_the_branch_default() -> None:
    """Codex has no skill arguments: a ``$ARGUMENTS`` on its own line renders as an order to ask for them."""
    import sys

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "scripts"))
    import build_codex_plugins as builder

    source = (root / "conexus/commands/continuation.md").read_text(encoding="utf-8")
    committed = (root / "codex/conexus/skills/continuation/full-skill-1.md").read_text(encoding="utf-8")
    for rendered in (builder._adapt(source), committed):
        assert "Topic given (empty when none): the user's request text\n" in rendered
        assert "ask for them" not in rendered


def test_a_restart_request_names_no_cloud_copy(tmp_path: Path, monkeypatch, stub_continuation_subprocess) -> None:
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    wanted = tmp_path / "cfg" / "continuations" / "i12" / f"{'a' * 32}.md"
    assert "Cloud copy" not in _continuation_output(monkeypatch, tmp_path, "--target", str(wanted))


def test_a_restart_request_target_is_the_only_header_and_last_line(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """The restart request gives the file, its header and its last line; the command must not give a second set."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
    wanted = tmp_path / "cfg" / "continuations" / "i12" / f"{'a' * 32}.md"
    from nexus.cli import main

    result = CliRunner().invoke(main, ["command-context", "continuation", "--target", str(wanted)])
    assert result.exit_code == 0, result.output
    assert f"**Target file:** `{wanted}`" in result.output
    block = result.output.split("### Continuation file", 1)[1]
    assert "use those exactly" in block
    for second in ("Continuation-Nonce", "Continuation-Identity", "HANDOFF-COMPLETE", "chmod"):
        assert second not in block
    assert wanted.parent.is_dir()


def test_the_continuation_command_removes_week_old_continuations_and_survives_a_failing_prune(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    from nexus.cli import main
    from nexus.identity import continuation as cont

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
    directory = tmp_path / "cfg" / "continuations" / "i1"
    directory.mkdir(parents=True)
    old = directory / f"{'a' * 32}.md"
    old.write_text("x", encoding="utf-8")
    os.utime(old, (1_000_000, 1_000_000))
    assert CliRunner().invoke(main, ["command-context", "continuation"]).exit_code == 0
    assert not old.exists()

    def boom(*_a, **_k):
        raise OSError("disk on fire")

    monkeypatch.setattr(cont, "prune", boom)
    result = CliRunner().invoke(main, ["command-context", "continuation"])
    assert result.exit_code == 0 and "**Target file:**" in result.output


def test_continuation_has_topic_line(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """continuation output contains '**Topic:**'."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(main, ["command-context", "continuation"])
    assert "**Topic:**" in result.output


def test_continuation_has_working_state_header(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """continuation output contains '## Working state'."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(main, ["command-context", "continuation"])
    assert "## Working state" in result.output


def test_continuation_has_uncommitted_section(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """continuation output contains '### Uncommitted'."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(main, ["command-context", "continuation"])
    assert "### Uncommitted" in result.output


def test_continuation_has_recent_commits_section(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """continuation output contains '### Recent commits (last 10 on this branch)'."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(main, ["command-context", "continuation"])
    assert "### Recent commits (last 10 on this branch)" in result.output


def test_continuation_has_open_prs_section(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """continuation output contains '### Open PRs from this branch'."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(main, ["command-context", "continuation"])
    assert "### Open PRs from this branch" in result.output


def test_continuation_has_in_progress_beads_section(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """continuation output contains '### In-progress beads'."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(main, ["command-context", "continuation"])
    assert "### In-progress beads" in result.output


def test_continuation_has_ready_beads_section(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """continuation output contains '### Ready beads (top 10)'."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(main, ["command-context", "continuation"])
    assert "### Ready beads (top 10)" in result.output


def test_continuation_has_feedback_memories_section(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """continuation output contains '### Feedback memories'."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(main, ["command-context", "continuation"])
    assert "### Feedback memories" in result.output


def test_continuation_topic_passthrough(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """Passing topic args emits '**Topic:** my topic' in output."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(
        main, ["command-context", "continuation", "--", "my topic"]
    )
    assert result.exit_code == 0, result.output
    assert "**Topic:** my topic" in result.output


def test_continuation_non_git_dir_does_not_crash(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """continuation in a non-git directory exits 0 (git fallbacks fire)."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(main, ["command-context", "continuation"])
    assert result.exit_code == 0, result.output


def test_continuation_nx_memory_uses_raw_basename(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """The <repo>_active memory project uses the RAW cwd basename, not the
    sanitized slug (matches session_start_hook's basename convention)."""
    named = tmp_path / "MyRepo"
    named.mkdir()
    monkeypatch.chdir(named)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(main, ["command-context", "continuation"])
    assert result.exit_code == 0, result.output
    # Raw "MyRepo", not the sanitized slug "myrepo".
    assert "### nx memory (MyRepo_active) titles" in result.output


def test_continuation_double_dash_terminator(
    tmp_path: Path, monkeypatch, stub_continuation_subprocess
) -> None:
    """continuation with -- terminator exits 0."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    from nexus.cli import main

    result = runner.invoke(
        main, ["command-context", "continuation", "--", "some topic"]
    )
    assert result.exit_code == 0, result.output


def test_continuation_prints_the_projects_commit_scope_audit_under_its_label(
    monkeypatch, stub_continuation_subprocess, src_user_settings, project_settings_repo
) -> None:
    """nexus-sby49: the command comes from the project's tracked settings, under the provenance label."""
    from nexus.cli import main

    src_user_settings()
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    repo = project_settings_repo(commit_scope_audit="bash tools/audit.sh <session-start-ref>.. <intended pathspecs...>")
    monkeypatch.chdir(repo)
    out = CliRunner().invoke(main, ["command-context", "continuation"]).output
    assert "names its commit-scope audit command: `bash tools/audit.sh <session-start-ref>.. <intended pathspecs...>`" in out


def test_continuation_prints_no_commit_scope_audit_when_the_project_sets_none(
    monkeypatch, stub_continuation_subprocess, src_user_settings, project_settings_repo
) -> None:
    from nexus.cli import main

    src_user_settings()
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(project_settings_repo())
    out = CliRunner().invoke(main, ["command-context", "continuation"]).output
    assert "commit-scope audit" not in out
