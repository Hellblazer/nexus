# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every conexus agent body opens with the start-of-work reads, and no text that tells a reviewer to search T1 drops the reviewer exception.

The RDR-261 Phase 2 cut left the tier reads to the SubagentStart hook's late attachment. Start-of-work discovery reads then fell
for every plugin agent (reviewers 27% to 15%, developer 41/144 to 1/26) and the nexus-* copies made 0 of 21 (nexus-y1ijm.4). A
line at the top of each body is the lever. A T1 search returns sibling findings, so an independent reviewer (a fix-check or
confirmation critic whose brief says so) must be exempt wherever a text tells it to search T1 (nexus-mtheb), the RECOVER path
for a missing relay field included (nexus-y1ijm.4). This pins both as behaviour: the globbed bodies and copies, the shared
CONTEXT_PROTOCOL.md and the hook's Agent protocol, scanned for prose that tells the reader to search or read T1, not a sentence.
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
#: The HEAD wording the RECOVER sites reuse.
RECOVER_EXCEPTION = "reads only the T1 ids it names and skips the T1 search"
CONTEXT_PROTOCOL = REPO / "conexus" / "resources" / "agent-shared" / "CONTEXT_PROTOCOL.md"
#: Prose that tells the reader to search or read T1: the scratch search call, or a search/check/read verb ahead of "T1" or
#: "scratch" in one line ("and T1", "then T1 scratch", "search scratch", "Check T1 scratch"), or the relay-incomplete line's "search as
#: fallback" (RECOVER searches T1). A write ("Use T1 scratch to track")
#: and an id read ("action="get"") are not matches.
T1_SEARCH = re.compile(r'scratch\(\s*`?action="search"|\b(?:search|searches|check|read|reads)\b[^.\n]*\b(?:T1|scratch)\b|search as fallback', re.I)
FALLBACK = 'blocked: brief incomplete'


def _opening(path: Path) -> str:
    """The body text before its first ``##`` section."""
    body = path.read_text(encoding="utf-8").split("\n---\n", 1)[1]
    return body.split("\n## ", 1)[0]


def _sections(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").split("\n## ")


def _t1_search_sites(text: str, needle: str = EXCEPTION) -> tuple[int, list[str]]:
    """The lines outside code fences that tell the reader to search T1 with no ``needle`` (the exception) in the line or the
    three lines above it (a bare tool-call line sits under its prose). Returns (lines examined, offenders)."""
    lines, in_fence, examined, offenders = text.split("\n"), False, 0, []
    for i, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not T1_SEARCH.search(line):
            continue
        examined += 1
        if needle not in "\n".join(lines[max(0, i - 3) : i + 1]):
            offenders.append(line.strip()[:110])
    return examined, offenders


def _recover_line(path: Path) -> str:
    return next(ln for ln in path.read_text(encoding="utf-8").split("\n") if ln.startswith("**If validation fails**"))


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
    """The opening line exempts an independent reviewer; so does every line of a reviewer body that tells it to search T1."""
    assert EXCEPTION in _opening(path), f"{path.name}: the opening line mandates a T1 search with no exception"
    if any(r in path.name for r in REVIEWERS):
        examined, offenders = _t1_search_sites(path.read_text(encoding="utf-8").split("\n---\n", 1)[1])
        assert examined >= 2, f"{path.name}: the scan found {examined} T1-search lines; the detection is vacuous"
        assert not offenders, f"{path.name}: a line tells the reviewer to search T1 with no independent-reviewer exception: {offenders}"


@pytest.mark.parametrize("path", [p for p in SOURCES + COPIES if any(r in p.name for r in REVIEWERS)], ids=lambda p: p.name)
def test_a_reviewer_recover_line_exempts_and_says_what_an_exempt_reviewer_does(path: Path) -> None:
    line = _recover_line(path)
    assert RECOVER_EXCEPTION in line, f"{path.name}: the RECOVER line searches T1 with no reviewer exception"
    assert FALLBACK in line and "NO ACCEPTANCE BAR" in line and "not from T1" in line, f"{path.name}: the RECOVER line lacks the exempt reviewer's fallback"
    assert f"first line says `{FALLBACK}`" in line, f"{path.name}: the blocked hand-back is not a first-line marker"
    if "test-validator" in path.name:
        assert "Verdict of NEEDS WORK" in line and "never PASS" in line
    else:
        assert "outcome partial, confidence low" in line and "(never justified)" in line


@pytest.mark.parametrize("path", [p for p in SOURCES + COPIES if not any(r in p.name for r in REVIEWERS)], ids=lambda p: p.name)
def test_a_non_reviewer_recover_line_carries_no_reviewer_exception(path: Path) -> None:
    assert RECOVER_EXCEPTION not in _recover_line(path)


@pytest.mark.parametrize("path", [p for p in SOURCES + COPIES if "test-validator" in p.name], ids=lambda p: p.name)
def test_the_test_validator_acceptance_bar_is_stated_in_its_own_terms(path: Path) -> None:
    """With no "Ship when" it prints the NO ACCEPTANCE BAR line first and a FAIL-level gap blocks (verdict FAIL); with a bar it
    judges PASS / NEEDS WORK / FAIL against it and prints no such line. It has no Critical or ship_blockers vocabulary."""
    section = path.read_text(encoding="utf-8").split("## The acceptance bar", 1)[1].split("\n## ", 1)[0]
    no_bar, bar = [b for b in section.split("\n- ") if b.strip()][:2]
    assert 'the first line of your response says `NO ACCEPTANCE BAR: the relay has no "Ship when <X>"`' in no_bar
    assert "FAIL-level gap" in no_bar and "blocking" in no_bar and "Verdict is FAIL" in no_bar
    assert "judge PASS, NEEDS WORK or FAIL against it" in bar and "do not print the `NO ACCEPTANCE BAR` line" in bar
    assert "ship-blocker" not in section and "Critical counts" not in section


def test_the_shared_context_protocol_exempts_the_reviewer_everywhere_it_searches_t1() -> None:
    text = CONTEXT_PROTOCOL.read_text(encoding="utf-8")
    examined, offenders = _t1_search_sites(text, RECOVER_EXCEPTION)
    assert examined >= 4, f"the scan found {examined} T1-search lines in CONTEXT_PROTOCOL.md; the detection is vacuous"
    assert not offenders, f"CONTEXT_PROTOCOL.md: lines that tell a reviewer to search T1 without the pinned exception: {offenders}"
    recover = text.split("## RECOVER", 1)[1].split("\n## ", 1)[0]
    assert RECOVER_EXCEPTION in recover and FALLBACK in recover and "NO ACCEPTANCE BAR" in recover
    assert f"first line says `{FALLBACK}`" in recover and "never reads as justified or PASS" in recover
    assert "covers T1 only" in recover and "T2 holds the durable records" in recover and "skips the gate records" in recover


def test_the_agent_protocol_and_the_t1_contract_carry_the_exception() -> None:
    for protocol in (subagent_start._AGENT_PROTOCOL, subagent_start._AGENT_PROTOCOL_BEADS):
        scratch_item = protocol.split('action="search"', 1)[1].split(" and ", 1)[0]
        assert EXCEPTION in scratch_item, "the protocol's scratch-search item has no exception"
        examined, offenders = _t1_search_sites(protocol)
        assert examined >= 2, f"the scan found {examined} T1-search lines in the Agent protocol; the detection is vacuous"
        assert not offenders, f"the Agent protocol tells an agent to search T1 with no exception: {offenders}"
        recover = protocol.split("When a field is missing", 1)[1].split("\n", 1)[0]
        assert EXCEPTION in recover, "the protocol's RECOVER sentence searches T1 with no exception"
        assert recover.index(EXCEPTION) < recover.index("for the missing context"), "the exception sits outside the T1 element"
    contract = subagent_start._NX_T1
    assert EXCEPTION in contract and "search T1" in contract
    assert contract.index(EXCEPTION) < contract.index("search T1"), "the T1 contract searches before it exempts"
    assert "independent" in subagent_start._NX_TIERS.split("T1 scratch", 1)[1].split("\n", 1)[0]
