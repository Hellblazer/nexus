# SPDX-License-Identifier: AGPL-3.0-or-later
"""A gate round opened to review a design change Sam ruled resets the round count.

RDR-244 passed round 3, then a ruling changed the design and round 4 reviewed
the new design; the audit counted it as a fourth round and flagged an overrun.
The gate record marks such a round with a ``ruling: <ref>`` line; the verdict
preamble writes it from ``--ruling <ref>``, the next record's ``prior:`` chain
entry carries it as ``ruling <ref>``, and the audit lists those rounds
separately and counts rounds only from the last one.
"""
from __future__ import annotations

from nexus.commands._rdr_gate_loop_health import gate_loop_health_lines
from nexus.commands._rdr_gate_ruling import rounds_since_ruling, ruling_refs

import nexus.commands.rdr as rdr_mod
from nexus.commands.rdr import rdr
from tests.test_rdr_preamble import (  # noqa: F401 — rdr_env and _rdr_git_template are fixtures
    _FakeT2ResearchClient,
    _rdr_git_template,
    _runner,
    _write_rdr,
    rdr_env,
)
import pytest

_BODY = "## Problem Statement\n\n#### Gap 1: a\n\ntext\n\n### Approach\n\n1. **A**: one\n\n## Revision History\n\n"
_CHAIN_3 = "[8] (PASSED 0C 1S), [7] (BLOCKED 1C 0S), [6] (BLOCKED 2C 0S)"


def _record(prior: str = "", ruling: str = "") -> str:
    out = 'outcome: "PASSED"\ndate: "2026-12-01"\ncritical_count: 0\n'
    if ruling:
        out += f"ruling: {ruling}\n"
    if prior:
        out += f"prior: {prior}\n"
    return out


# ------------------------------------------------------------------ the marks


def test_no_mark_means_no_reset():
    assert rounds_since_ruling(_record(_CHAIN_3)) is None
    assert ruling_refs(_record(_CHAIN_3)) == []


def test_the_latest_record_carrying_a_ruling_is_round_one_of_the_new_count():
    content = _record(_CHAIN_3, ruling="nexus-2k66t.8")
    assert rounds_since_ruling(content) == 1
    assert ruling_refs(content) == ["nexus-2k66t.8"]


def test_a_marked_chain_entry_counts_the_rounds_since_it_inclusive():
    # newest first: [8] is the round before this record, [7] opened by the ruling.
    chain = "[8] (PASSED 0C 1S), [7] (BLOCKED 1C 0S ruling nexus-2k66t.8), [6] (BLOCKED 2C 0S)"
    content = _record(chain)
    assert rounds_since_ruling(content) == 3  # [7], [8], this record
    assert ruling_refs(content) == ["nexus-2k66t.8"]


def test_the_next_gate_round_number_restarts_after_a_ruling_round():
    assert rdr_mod._gate_round_number(_record(_CHAIN_3), 0) == 5  # unmarked: unchanged
    assert rdr_mod._gate_round_number(_record(_CHAIN_3, ruling="r-1"), 0) == 2
    chain = "[8] (PASSED 0C 1S), [7] (BLOCKED 1C 0S ruling r-1), [6] (BLOCKED 2C 0S)"
    assert rdr_mod._gate_round_number(_record(chain), 9) == 4  # critique records before the ruling do not count


# ------------------------------------------------------------- the audit lines


def _rows(content: str, num: int = 244) -> list[dict]:
    return [{"title": f"{num}-gate-latest", "content": content}]


def test_a_ruling_round_is_listed_and_not_flagged_as_an_overrun():
    chain = "[8] (PASSED 0C 1S), [7] (BLOCKED 1C 0S ruling nexus-2k66t.8), [6] (BLOCKED 2C 0S), [5] (BLOCKED 1C 0S), [4] (BLOCKED 1C 0S)"
    line = gate_loop_health_lines(_rows(_record(chain)))[0]
    assert "RDR-244: 6 rounds" in line, line
    assert "1 ruling round (nexus-2k66t.8)" in line, line
    assert "3 rounds since" in line, line
    assert "more than one ruling round" not in line, line
    assert "cap did not end the loop" not in line, line


def test_more_than_one_ruling_round_in_a_loop_is_flagged():
    chain = "[8] (PASSED 0C 1S ruling r-2), [7] (BLOCKED 1C 0S ruling r-1), [6] (BLOCKED 2C 0S)"
    line = gate_loop_health_lines(_rows(_record(chain)))[0]
    assert "2 ruling rounds (r-1, r-2)" in line, line
    assert "more than one ruling round" in line, line


def test_a_ref_with_parentheses_survives_the_chain():
    from nexus.commands._rdr_gate_ruling import chain_entry_mark

    mark = chain_entry_mark(_record(ruling="nexus-x(1) b"))
    assert ")" not in mark and "(" not in mark and " b" not in mark, mark
    chain = f"[8] (PASSED 0C 1S{mark}), [7] (BLOCKED 2C 0S)"
    content = _record(chain)
    assert ruling_refs(content) == ["nexus-x(1) b"]
    assert rounds_since_ruling(content) == 2


def test_the_same_loop_without_a_mark_is_still_flagged():
    chain = "[8] (PASSED 0C 1S), [7] (BLOCKED 1C 0S), [6] (BLOCKED 2C 0S), [5] (BLOCKED 1C 0S), [4] (BLOCKED 1C 0S)"
    line = gate_loop_health_lines(_rows(_record(chain)))[0]
    assert "cap did not end the loop" in line and "ruling" not in line, line


def test_a_loop_still_overrunning_after_its_ruling_is_flagged_from_the_ruling():
    chain = "[9] (BLOCKED 1C 0S), [8] (BLOCKED 1C 0S), [7] (BLOCKED 1C 0S ruling r-1), [6] (BLOCKED 2C 0S)"
    line = gate_loop_health_lines(_rows(_record(chain)))[0]
    assert "4 rounds since" in line and "cap did not end the loop" in line, line


# ------------------------------------------------------- the verdict preamble


_CRIT = "## Critical Issues\n\n### Issue: a finding\n- Location: a\n\n## Verdict\n- **outcome**: not-justified\n- **critical_count**: 1\n"


@pytest.mark.t2_tenant
def test_verdict_ruling_flag_restarts_the_round_and_writes_the_mark(rdr_env, monkeypatch):
    _write_rdr(rdr_env["rdr_dir"], "rdr-244-x.md", {"title": "X", "status": "draft"}, _BODY)
    fake = _FakeT2ResearchClient(entries={
        "244-gate-critique-2026-12-01-r4": _CRIT,
        "244-gate-latest": (
            'outcome: "PASSED"\ndate: "2026-11-20"\ncritical_count: 0\nsignificant_count: 1\n'
            "critique: nexus_rdr/244-gate-critique-2026-11-20-r3\n"
            "prior: [3] (BLOCKED 2C 0S), [2] (BLOCKED 1C 0S)\n"
        ),
    })
    monkeypatch.setattr(rdr_mod, "_t2_client_factory", lambda: fake)
    res = _runner().invoke(
        rdr, ["preamble", "rdr-verdict", "--", "244", "244-gate-critique-2026-12-01-r4", "--ruling", "nexus-2k66t.8"],
    )
    assert res.exit_code == 0, res.output
    assert "Gate round 1" in res.output, res.output
    assert "ruling: nexus-2k66t.8" in res.output, res.output
    assert "round: 1" in res.output, res.output
    # Round 1 blocks on any Critical, whatever the old count was.
    assert 'outcome: "BLOCKED"' in res.output, res.output


@pytest.mark.t2_tenant
def test_verdict_accepts_the_equals_form_of_the_flag(rdr_env, monkeypatch):
    _write_rdr(rdr_env["rdr_dir"], "rdr-244-x.md", {"title": "X", "status": "draft"}, _BODY)
    fake = _FakeT2ResearchClient(entries={"244-gate-critique-2026-12-01-r4": _CRIT})
    monkeypatch.setattr(rdr_mod, "_t2_client_factory", lambda: fake)
    res = _runner().invoke(rdr, ["preamble", "rdr-verdict", "--", "244", "244-gate-critique-2026-12-01-r4", "--ruling=nexus-2k66t.8"])
    assert res.exit_code == 0, res.output
    assert "ruling: nexus-2k66t.8" in res.output and "Gate round 1" in res.output, res.output


@pytest.mark.t2_tenant
def test_verdict_with_a_bare_ruling_flag_is_a_usage_error(rdr_env, monkeypatch):
    res = _runner().invoke(rdr, ["preamble", "rdr-verdict", "--", "244", "t", "--ruling"])
    assert res.exit_code == 2 and "--ruling <ref>" in res.output, res.output


@pytest.mark.t2_tenant
def test_the_next_verdict_after_a_ruling_round_carries_the_mark_into_the_chain(rdr_env, monkeypatch):
    _write_rdr(rdr_env["rdr_dir"], "rdr-244-x.md", {"title": "X", "status": "draft"}, _BODY)
    fake = _FakeT2ResearchClient(entries={
        "244-gate-critique-2026-12-02-r2": _CRIT,
        "244-gate-latest": (
            'outcome: "BLOCKED"\ndate: "2026-12-01"\ncritical_count: 1\nsignificant_count: 0\nruling: nexus-2k66t.8\n'
            "critique: nexus_rdr/244-gate-critique-2026-12-01-r4\n"
            "prior: [3] (PASSED 0C 1S)\n"
        ),
    })
    monkeypatch.setattr(rdr_mod, "_t2_client_factory", lambda: fake)
    res = _runner().invoke(rdr, ["preamble", "rdr-verdict", "--", "244", "244-gate-critique-2026-12-02-r2"])
    assert res.exit_code == 0, res.output
    assert "Gate round 2" in res.output, res.output
    assert "(BLOCKED 1C 0S ruling nexus-2k66t.8)" in res.output, res.output
    assert "\nruling:" not in res.output  # only the round that reviews a ruling carries the field


def test_the_gate_skill_tells_the_orchestrator_how_to_mark_a_ruling_round():
    from pathlib import Path

    skill = (Path(__file__).resolve().parent.parent / "conexus" / "skills" / "rdr-gate-checklist" / "SKILL.md").read_text(encoding="utf-8")
    assert "--ruling" in skill and "ruling:" in skill
    assert "Sam" not in skill and "RDR-0" not in skill
