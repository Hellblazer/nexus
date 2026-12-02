# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every conexus agent body opens with the start-of-work reads, and no text that mandates a T1 search drops the reviewer exception.

The RDR-261 Phase 2 cut left the tier reads to the SubagentStart hook's late attachment. Start-of-work discovery reads then fell
for every plugin agent (reviewers 27% to 15%, developer 41/144 to 1/26) and the nexus-* copies made 0 of 21 (nexus-y1ijm.4). A
line at the top of each body is the lever. A T1 search returns sibling findings, so an independent reviewer (a fix-check or
confirmation critic whose brief says so) must be exempt wherever a text tells it to search T1 (nexus-mtheb). This pins both as
behaviour: the globbed bodies and copies, not a sentence.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from nexus.hooks import subagent_start

REPO = Path(__file__).resolve().parent.parent
SOURCES = sorted((REPO / "conexus" / "agents").glob("*.md"))
COPIES = sorted((REPO / ".claude" / "agents").glob("nexus-*.md"))
REVIEWERS = ("code-review-expert", "substantive-critic", "test-validator")
TOOLS = (
    "mcp__plugin_conexus_nexus__search",
    "mcp__plugin_conexus_nexus__memory_search",
    "mcp__plugin_conexus_nexus__scratch",
)
EXCEPTION = "independent reviewer"


def _opening(path: Path) -> str:
    """The body text before its first ``##`` section."""
    body = path.read_text(encoding="utf-8").split("\n---\n", 1)[1]
    return body.split("\n## ", 1)[0]


def _sections(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").split("\n## ")


def test_the_globs_are_not_vacuous() -> None:
    assert len(SOURCES) >= 10 and len(COPIES) >= 5


@pytest.mark.parametrize("path", SOURCES + COPIES, ids=lambda p: p.name)
def test_a_body_opens_with_the_three_start_of_work_reads(path: Path) -> None:
    opening = _opening(path)
    for tool in TOOLS:
        assert tool in opening, f"{path.name}: {tool} does not appear before the first section"
    assert 'action="search"' in opening
    assert "Agent protocol" in opening


@pytest.mark.parametrize("path", SOURCES + COPIES, ids=lambda p: p.name)
def test_a_body_that_mandates_a_t1_search_carries_the_reviewer_exception(path: Path) -> None:
    """The opening line, and for a reviewer every section that runs a scratch search, exempts an independent reviewer."""
    assert EXCEPTION in _opening(path), f"{path.name}: the opening line mandates a T1 search with no exception"
    if any(r in path.name for r in REVIEWERS):
        offenders = [s.split("\n", 1)[0] for s in _sections(path)[1:] if re.search(r'scratch\(action="search"', s) and EXCEPTION not in s]
        assert not offenders, f"{path.name}: a section searches scratch with no independent-reviewer exception: {offenders}"


def test_the_agent_protocol_and_the_t1_contract_carry_the_exception() -> None:
    for protocol in (subagent_start._AGENT_PROTOCOL, subagent_start._AGENT_PROTOCOL_BEADS):
        scratch_item = protocol.split('action="search"', 1)[1].split(" and ", 1)[0]
        assert EXCEPTION in scratch_item, "the protocol's scratch-search item has no exception"
    contract = subagent_start._NX_T1
    assert EXCEPTION in contract and "search T1" in contract
    assert contract.index(EXCEPTION) < contract.index("search T1"), "the T1 contract searches before it exempts"
    assert "independent" in subagent_start._NX_TIERS.split("T1 scratch", 1)[1].split("\n", 1)[0]
