# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-3ceda.12; conexus/agents,conexus/commands,conexus/resources
# class: A
"""nexus-3ceda.12: every plugin skill, agent and command file has a byte baseline; RDR-258 Phase 3 made the check report
mode (tests/scripts/test_context_budgets_report_mode.py pins the verdicts), so what is pinned here is scope, parsing and the
new-file rule.

Unit cases run the script on a throwaway git repo; the lint case checks this repo, which is how
CI's lint bucket enforces the table.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("context_budgets", _REPO / "scripts" / "context_budgets.py")
assert _spec and _spec.loader
cb = importlib.util.module_from_spec(_spec)
sys.modules["context_budgets"] = cb
_spec.loader.exec_module(cb)


def _write(root: Path, rel: str, size: int) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    (tmp_path / "tests" / "fixtures").mkdir(parents=True)
    _write(tmp_path, "conexus/skills/a/SKILL.md", 1000)
    _write(tmp_path, "conexus/agents/dev.md", 2000)
    _write(tmp_path, "sn/commands/c.md", 500)
    _write(tmp_path, "prose-edit/agents/e.md", 300)
    _write(tmp_path, "tool-spill/skills/t/SKILL.md", 200)
    _write(tmp_path, "conexus/resources/shared/P.md", 400)
    _write(tmp_path, "conexus/hooks/notes.md", 9999)  # not a context file
    _write(tmp_path, "conexus/skills/a/run.py", 9999)  # not markdown
    _track(tmp_path)
    return tmp_path


def _track(root: Path) -> None:
    subprocess.run(["git", "-C", str(root), "add", "--", "conexus", "sn", "prose-edit", "tool-spill"], check=True)


def _ceil(root: Path, text: str, alarm: int | None = 10_000_000) -> None:
    """A ceilings file; RDR-258 Phase 3 requires its alarm line (``alarm=None`` writes none)."""
    head = f"@alarm_total_bytes {alarm}\n" if alarm is not None else ""
    (root / cb.CEILINGS).write_text(head + text)


_EXACT = (
    "conexus/agents/dev.md 2000\nconexus/resources/shared/P.md 400\nconexus/skills/a/SKILL.md 1000\n"
    "prose-edit/agents/e.md 300\n"
    "sn/commands/c.md 500\ntool-spill/skills/t/SKILL.md 200\n"
)


def test_scope_is_plugin_skills_agents_commands_markdown(repo: Path) -> None:
    assert cb.measure(repo) == {
        "conexus/agents/dev.md": 2000,
        "conexus/resources/shared/P.md": 400,
        "conexus/skills/a/SKILL.md": 1000,
        "prose-edit/agents/e.md": 300,
        "sn/commands/c.md": 500,
        "tool-spill/skills/t/SKILL.md": 200,
    }


def test_crlf_checkout_measures_like_lf(repo: Path) -> None:
    (repo / "sn/commands/c.md").write_bytes(b"line\r\n" * 100)  # 600 bytes on disk, 500 as stored
    assert cb.measure(repo)["sn/commands/c.md"] == 500


def test_exact_ceilings_pass(repo: Path) -> None:
    _ceil(repo, _EXACT)
    assert cb.check(repo).errors == []


def test_a_file_with_no_ceiling_fails(repo: Path) -> None:
    _ceil(repo, _EXACT)
    _write(repo, "conexus/skills/b/SKILL.md", 10)
    _track(repo)
    assert any("skills/b/SKILL.md: 10 bytes and no entry" in e for e in cb.check(repo).errors)


def test_counting_nothing_is_an_error(tmp_path: Path) -> None:
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    assert any("counted no skill" in e for e in cb.check(tmp_path).errors)


def test_the_ceilings_file_is_fast_lane_eligible() -> None:
    """A plugin growth commit raises its ceiling in the same commit, so the table must be a path
    the plugin-only lane's own classifier accepts (scripts/ and the lane's harness are refused)."""
    spec = importlib.util.spec_from_file_location("elig", _REPO / "scripts" / "check_plugin_only_eligibility.py")
    assert spec and spec.loader
    elig = importlib.util.module_from_spec(spec)
    sys.modules["elig"] = elig
    spec.loader.exec_module(elig)
    for path in (cb.CEILINGS, "conexus/skills/x/SKILL.md"):
        category, reason = elig.classify(elig.Change("M", path, "100644", "100644"), "base", "head", _REPO)
        assert reason is None, (path, category, reason)
    assert elig.classify(elig.Change("M", "scripts/context-budgets.txt", "100644", "100644"), "b", "h", _REPO)[1]


def test_malformed_and_duplicate_lines_are_refused(repo: Path) -> None:
    _ceil(repo, "conexus/agents/dev.md lots\n")
    with pytest.raises(SystemExit, match="expected '<path> <bytes>'"):
        cb.read_ceilings(repo / cb.CEILINGS)
    _ceil(repo, "conexus/agents/dev.md 1\nconexus/agents/dev.md 2\n")
    with pytest.raises(SystemExit, match="listed twice"):
        cb.read_ceilings(repo / cb.CEILINGS)


def test_main_exit_codes(repo: Path) -> None:
    _ceil(repo, _EXACT)
    assert cb.main(["--root", str(repo), "check"]) == cb.EXIT_OK
    _write(repo, "sn/commands/c.md", 501)
    assert cb.main(["--root", str(repo), "check"]) == cb.EXIT_OK, "growth of a listed file is a report, not a failure"
    assert cb.main(["--root", str(repo), "check", "--report-exit"]) == cb.EXIT_REPORT
    _write(repo, "conexus/skills/b/SKILL.md", 10)
    _track(repo)
    assert cb.main(["--root", str(repo), "check"]) == cb.EXIT_OVER, "a new context file with no entry fails"
    assert cb.main(["--root", str(repo), "update-exceptions"]) == cb.EXIT_OVER
    assert cb.main(["--root", str(repo), "update-exceptions", "--allow-raise"]) == cb.EXIT_OK
    assert cb.check(repo).errors == []
    assert b"\r\n" not in (repo / cb.CEILINGS).read_bytes()


@pytest.mark.lint
def test_repo_context_files_are_within_their_ceilings() -> None:
    sizes = cb.measure(_REPO)
    # Non-vacuity: the globs must reach the skills, agents and commands trees.
    for kind in ("conexus/skills/", "conexus/agents/", "conexus/commands/", "conexus/resources/", "prose-edit/"):
        assert any(p.startswith(kind) for p in sizes), kind
    errors = cb.check(_REPO).errors
    assert errors == [], "\n".join(errors)
