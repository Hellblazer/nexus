# SPDX-License-Identifier: AGPL-3.0-or-later
"""The commit-scope audit command is a project text, not plugin text (nexus-sby49, RDR-259 Decision 3).

``conexus/commands/continuation.md`` ships to every user, so it names no script of nexus's own. A project that has an audit
script says so in its tracked ``.nexus/project.json`` (``commit_scope_audit``); ``nx command-context continuation`` prints that
value under its provenance label and never runs it. Pure functions and the settings reader: no engine, no T2 tenant.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from nexus.commands.commit_scope_block import commit_scope_audit_block
from tests._audience_fixtures import broken_audience_import

ROOT = Path(__file__).resolve().parents[1]
CONTINUATION = ROOT / "conexus" / "commands" / "continuation.md"
PROJECT_FILE = ROOT / ".nexus" / "project.json"
COMMAND = "bash tools/audit.sh <session-start-ref>.. <intended pathspecs...>"


@pytest.fixture
def pinned_home(src_user_settings, monkeypatch):
    """The src settings reader sees an account with no settings, and no ``CLAUDE_PROJECT_DIR``."""
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    return src_user_settings()


def test_the_command_text_names_no_nexus_script_and_no_nexus_url() -> None:
    text = CONTINUATION.read_text(encoding="utf-8")
    assert "commit_scope_audit.sh" not in text
    assert "github.com/Hellblazer/nexus" not in text


def test_the_command_text_keeps_the_by_hand_comparison_for_a_project_with_no_audit() -> None:
    text = CONTINUATION.read_text(encoding="utf-8")
    assert "git diff --name-only <session-start-ref>.." in text
    assert "FOREIGN FILE" not in text, "that string is one project's script output, not plugin text"
    assert "file the audit command reports as outside the intended scope" in text


def test_the_block_prints_the_projects_command_under_its_label(pinned_home, project_settings_repo) -> None:
    repo = project_settings_repo(commit_scope_audit=COMMAND)
    text = "\n".join(commit_scope_audit_block(repo))
    assert "This project's `.nexus/project.json` names its commit-scope audit command: `" + COMMAND + "`." in text


def test_the_block_prints_nothing_when_the_project_sets_no_command(pinned_home, project_settings_repo) -> None:
    assert commit_scope_audit_block(project_settings_repo()) == []


def test_the_block_prints_nothing_outside_a_project(pinned_home, tmp_path) -> None:
    assert commit_scope_audit_block(tmp_path) == []


def test_a_user_file_cannot_supply_the_command(src_user_settings, project_settings_repo, monkeypatch) -> None:
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    src_user_settings(commit_scope_audit=COMMAND)
    assert commit_scope_audit_block(project_settings_repo()) == []


def test_the_block_shows_a_project_text_and_never_runs_it(pinned_home, project_settings_repo) -> None:
    from nexus.commands import commit_scope_block

    tree = ast.parse(Path(commit_scope_block.__file__).read_text(encoding="utf-8"))
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not imported & {"subprocess", "os", "shlex", "pty", "asyncio"}, "the block shows a project text; it has no way to run one"
    repo = project_settings_repo(commit_scope_audit="touch pwned #\x07")  # a control character makes the value invalid
    assert commit_scope_audit_block(repo) == []
    repo = project_settings_repo(commit_scope_audit="echo ok")
    assert "`echo ok`" in "\n".join(commit_scope_audit_block(repo))


def test_an_unimportable_settings_reader_gives_no_block(pinned_home, project_settings_repo) -> None:
    from nexus.commands import commit_scope_block

    repo = project_settings_repo(commit_scope_audit=COMMAND)
    with broken_audience_import(commit_scope_block) as reloaded:
        assert reloaded.commit_scope_audit_block(repo) == []


# --- nexus's own file names its own script ---------------------------------------------------------------------------


def test_the_nexus_project_file_names_the_audit_script_nexus_keeps() -> None:
    command = json.loads(PROJECT_FILE.read_text(encoding="utf-8"))["commit_scope_audit"]
    assert len(command.encode("utf-8")) <= 200 and "\n" not in command
    words = command.split()
    assert words[0] == "bash" and (ROOT / words[1]).is_file(), command
    assert "<session-start-ref>.." in words and "<intended pathspecs...>" in command


def test_a_nexus_session_gets_the_command_in_the_continuation_preamble(pinned_home) -> None:
    text = "\n".join(commit_scope_audit_block(ROOT))
    command = json.loads(PROJECT_FILE.read_text(encoding="utf-8"))["commit_scope_audit"]
    assert f"`{command}`" in text


# --- the compaction checkpoint shapes this output (nexus-sby49, fix round 1) ----------------------------------------------


def _real_continuation_output(project, monkeypatch) -> str:
    """The text ``nx command-context continuation`` prints in *project*, with the toolchain stubbed so it is fast."""
    import subprocess

    from click.testing import CliRunner

    from nexus.cli import main
    from nexus.commands import command_context as cc
    from tests._module_seam import setattr_in

    def check_output(cmd, *a, **k):  # noqa: ANN001
        text = " ".join(str(c) for c in cmd)
        if "git" in text and "branch" in text:
            return "feature-x\n"
        if "git" in text and "log" in text:
            return "abc1234 feat: a commit\n"
        return ""

    setattr_in(monkeypatch, cc, "subprocess.check_output", check_output)
    setattr_in(monkeypatch, cc, "subprocess.run", lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""))
    monkeypatch.chdir(project)
    return CliRunner().invoke(main, ["command-context", "continuation"]).output


def _checkpoint_module():
    import importlib.util

    path = ROOT / "conexus" / "hooks" / "scripts" / "compact_checkpoint.py"
    spec = importlib.util.spec_from_file_location("compact_checkpoint_shape_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_checkpoint_keeps_the_working_state_lines_first_when_the_block_is_present(
        pinned_home, project_settings_repo, monkeypatch) -> None:
    """``_shape_state`` splits on ``### `` and keeps the lines before the first heading (cwd, branch, HEAD) first. The block's
    own heading must neither push them to the tail nor ride into the checkpoint, which is not a handoff."""
    project = project_settings_repo(commit_scope_audit=COMMAND)
    out = _real_continuation_output(project, monkeypatch)
    assert "### Commit-scope audit" in out and "- **cwd:**" in out, out
    shaped = _checkpoint_module()._shape_state(out)
    assert shaped.splitlines()[0].startswith("- **cwd:**"), shaped[:200]
    assert shaped.index("- **branch:**") < shaped.index("### "), "the branch line stays in the preamble"
    assert "Commit-scope audit" not in shaped
    plain = _real_continuation_output(project_settings_repo(), monkeypatch)
    assert "Commit-scope audit" not in plain
    assert _checkpoint_module()._shape_state(plain).splitlines()[0].startswith("- **cwd:**")
