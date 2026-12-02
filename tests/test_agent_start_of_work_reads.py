# SPDX-License-Identifier: AGPL-3.0-or-later
"""Each conexus agent body the RDR-261 Phase 2 cut touched opens with the start-of-work reads line (nexus-y1ijm.4).

The cut removed the "Pre-flight" block and left the reads to the SubagentStart hook's Agent protocol, which arrives as a late
hook attachment. Start-of-work discovery reads then fell for every plugin agent (reviewers 27% to 15%, developer 41/144 to 1/26)
and the nexus-* copies made 0 of 21. The body line is the first thing the agent reads; this pins that it stays, in the ten
sources and the five generated copies.
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
CUT = (
    "architect-planner", "code-review-expert", "codebase-deep-analyzer", "debugger", "deep-analyst",
    "deep-research-synthesizer", "developer", "strategic-planner", "substantive-critic", "test-validator",
)
COPIED = ("code-review-expert", "substantive-critic", "deep-analyst", "codebase-deep-analyzer", "test-validator")
LINE = (
    "Before substantive work, run the Agent protocol's start-of-work reads: T3 `mcp__plugin_conexus_nexus__search`, "
    "T2 `mcp__plugin_conexus_nexus__memory_search`, and T1 `mcp__plugin_conexus_nexus__scratch` with action=\"search\". "
    "They are mandatory even when the answer feels directly available; the only skip is a tier that structurally cannot hold "
    "the answer."
)


def _body(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), path
    return text.split("\n---\n", 1)[1].lstrip("\n")


@pytest.mark.parametrize("name", CUT)
def test_a_cut_body_opens_with_the_start_of_work_reads_line(name: str) -> None:
    assert _body(REPO / "conexus" / "agents" / f"{name}.md").startswith(LINE + "\n\n## Usage Examples")


@pytest.mark.parametrize("name", COPIED)
def test_the_local_copy_carries_the_same_line(name: str) -> None:
    assert _body(REPO / ".claude" / "agents" / f"nexus-{name}.md").startswith(LINE + "\n\n## Usage Examples")
