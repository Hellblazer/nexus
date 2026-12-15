# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/record_subagent_start_standin.py: the recorder of the eval stand-ins for the SubagentStart hook.

The after-run of RDR-261 re-records the five agent-outcome mocks from the branch tree with this script, so
the script must write what the hook sends, the same on every machine, and must say when a mock is stale."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "record_subagent_start_standin_under_test", _REPO / "scripts" / "record_subagent_start_standin.py"
)
assert _spec is not None and _spec.loader is not None
rec = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rec)


def _context(text: str) -> str:
    return json.loads(text)["hookSpecificOutput"]["additionalContext"]


@pytest.fixture
def evals(tmp_path: Path) -> Path:
    for case in (*rec.CASE_AGENTS, *rec.RDR_CASES, rec.EMPTY_CASE):
        (tmp_path / case).mkdir()
    return tmp_path


def test_a_recording_is_the_hooks_envelope_for_that_agent():
    reviewer = _context(rec.record("code-review-expert"))
    analyst = _context(rec.record("deep-analyst"))
    assert f"Claimant id: {rec.AGENT_ID}" in reviewer
    assert "## T1: this session's working layer" in reviewer
    # The hook trims a reviewer's tier docs and operators; an analyst gets them. If both held the same text the
    # recording would not depend on the agent type and the five mocks would be one.
    assert "## Analytical operators" in analyst
    assert "## Analytical operators" not in reviewer
    assert reviewer != analyst


def test_a_recording_holds_no_repository_or_session_section():
    text = _context(rec.record("deep-analyst"))
    # pytest runs in the repository checkout: the recording must not have read it.
    for section in ("## T2 Memory", "## T1 index", "## Linked RDRs", "## Knowledge Map"):
        assert section not in text
    assert "Preflight" not in text


def test_recording_leaves_the_process_cwd_and_environment_alone():
    cwd, home = os.getcwd(), os.environ.get("HOME")
    rec.record("test-validator")
    assert os.getcwd() == cwd
    assert os.environ.get("HOME") == home


def test_write_then_check_agrees_and_a_changed_mock_is_drift(evals: Path, capsys: pytest.CaptureFixture[str]):
    assert rec.main(["--evals-dir", str(evals)]) == 0
    written = {c: (evals / c / rec.MOCK_RELPATH).read_text(encoding="utf-8") for c in (*rec.CASE_AGENTS, *rec.RDR_CASES, rec.EMPTY_CASE)}
    assert len(written) == 15 and all(written.values())
    assert _context(written[rec.EMPTY_CASE]) == ""  # the control says nothing
    assert all(_context(t) for c, t in written.items() if c != rec.EMPTY_CASE)
    capsys.readouterr()
    assert rec.main(["--evals-dir", str(evals), "--check"]) == 0
    assert capsys.readouterr().out == ""

    stale = evals / "o18-agent-deep-analyst" / rec.MOCK_RELPATH
    stale.write_text(stale.read_text(encoding="utf-8") + " ", encoding="utf-8")
    assert rec.main(["--evals-dir", str(evals), "--check"]) == 1
    out = capsys.readouterr().out
    assert out.count("DRIFT") == 1 and "o18-agent-deep-analyst" in out


def test_check_writes_nothing(evals: Path):
    assert rec.main(["--evals-dir", str(evals), "--check"]) == 1  # no mock yet: every case drifts
    assert not any((evals / c / "mocks").exists() for c in (*rec.CASE_AGENTS, *rec.RDR_CASES, rec.EMPTY_CASE))


def test_a_missing_case_directory_is_exit_2(tmp_path: Path):
    assert rec.main(["--evals-dir", str(tmp_path)]) == 2
