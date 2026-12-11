# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-z1d0l.4.2: a continuation run whose envelope cannot be produced costs ONE plan run.

``nx_answer(continuation=True)`` stops the plan before its terminal suffix and hands the suffix to the
caller as an envelope. When the envelope cannot be assembled or rendered, the old fallback popped the cut
and ran the whole plan again, so a paid prefix step (``extract`` here) was paid twice and the budget account
forgot the first run. Sam's ruling of 2026-12-10: disclose the failure, do not rerun.

Every test drives the real ``nx_answer`` and the real ``plan_run`` over an interleaved plan
(search -> extract -> search -> terminal); only the operator and retrieval tools are stubbed, and each
stub counts its own dispatches.
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from nexus.plans.match import Match

_PAID_STEP_COST_USD = 0.03


def _match(*, terminal: dict, corpus: str = "knowledge", retrieval_only: bool = False) -> Match:
    steps = [
        {"tool": "search", "args": {"query": "$intent", "corpus": corpus}},
        {"tool": "extract", "args": {"inputs": "$step1.ids", "fields": "a"}},
        {"tool": "search", "args": {"query": "y", "corpus": corpus}},
        terminal,
    ]
    if retrieval_only:
        steps = [steps[0], terminal]
    plan = json.dumps({"steps": steps})
    return Match(
        plan_id=1, name="test", description="test", confidence=0.9,
        dimensions={}, tags="", plan_json=plan,
        required_bindings=[], optional_bindings=[],
        default_bindings={}, parent_dims=None,
    )


_SUMMARIZE = {"tool": "summarize", "args": {"content": "analyze the results"}}
_FILTER = {"tool": "filter", "args": {"items": "[{\"id\": \"1\"}]", "criterion": "keep"}}

_WITH_EVIDENCE = {
    "ids": ["a"], "tumblers": ["1.1"], "distances": [0.1],
    "collections": ["knowledge"], "chunk_text_hash": ["h1"], "chunk_collections": ["knowledge"],
}
_NO_EVIDENCE = {"ids": [], "tumblers": [], "distances": [], "collections": []}


class _Run:
    """What one nx_answer call did: the result, each tool's dispatch count, the telemetry rows."""

    def __init__(self) -> None:
        self.result: dict = {}
        self.search_calls = 0
        self.extract_calls = 0
        self.terminal_calls = 0
        self.records: list[dict] = []
        self.db = MagicMock()


async def _run_nx_answer(
    *, match: Match, search_payload: dict, extra_patches: tuple = (), **kwargs,
) -> _Run:
    from contextlib import ExitStack

    from nexus.mcp import core as mcp_core
    from nexus.mcp.core import nx_answer
    from nexus.operators.dispatch import DispatchUsage, _ambient_usage_sink

    run = _Run()

    async def stub_search(**_kw):
        run.search_calls += 1
        return search_payload

    async def stub_extract(**_kw):
        run.extract_calls += 1
        # The usage a real claude_dispatch appends, so the step record carries a real paid cost.
        sink = _ambient_usage_sink.get()
        if sink is not None:
            sink.append(DispatchUsage(
                model="claude-sonnet-5-20260101", cost_usd=_PAID_STEP_COST_USD,
                input_tokens=5, output_tokens=2, cache_creation_input_tokens=0,
                cache_read_input_tokens=0, duration_ms=100, duration_api_ms=90, num_turns=1,
            ))
        return {"extractions": []}

    async def stub_terminal(**_kw):
        run.terminal_calls += 1
        return {"summary": "must never be produced server-side"}

    db = run.db
    db.plans.save_plan = MagicMock(return_value=1)
    db.plans.get_plan = MagicMock(return_value={"id": 1})
    # Force the per-call record path, so the row arrives through record_nx_answer_run.
    db.telemetry._supports_nx_answer_run_complete.return_value = False
    db.telemetry.record_nx_answer_run.side_effect = lambda **kw: run.records.append(kw)

    with ExitStack() as stack:
        stack.enter_context(patch("nexus.plans.matcher.plan_match", return_value=[match]))
        t2_ctx = stack.enter_context(patch("nexus.mcp.core._t2_ctx"))
        stack.enter_context(patch("nexus.mcp.core._t2_index_write", lambda fn, **_kw: fn(db)))
        stack.enter_context(patch("nexus.mcp.core.scratch", return_value="ok"))
        stack.enter_context(patch("nexus.mcp_infra.get_t1_plan_cache", return_value=None))
        stack.enter_context(patch("nexus.plans.continuation_envelope._CONTINUATION_GO_LIVE", True))
        stack.enter_context(patch.object(mcp_core, "search", stub_search))
        stack.enter_context(patch.object(mcp_core, "operator_extract", stub_extract))
        stack.enter_context(patch.object(mcp_core, "operator_summarize", stub_terminal))
        for p in extra_patches:
            stack.enter_context(p)
        t2_ctx.return_value.__enter__.return_value = db
        run.result = await nx_answer(question="q", continuation=True, structured=True, **kwargs)
    return run


def _assert_one_run_disclosed(run: _Run, *, reason_fragment: str, outcome: bool | None) -> None:
    # One plan run: each prefix tool dispatched once, the suffix never.
    assert run.extract_calls == 1, "the paid prefix step must dispatch exactly once, never be re-run"
    assert run.search_calls == 2, "each of the two prefix searches dispatches exactly once"
    assert run.terminal_calls == 0, "the cut suffix must never dispatch server-side"

    result = run.result
    assert result["continuation"] is None
    text = result["final_text"]
    assert text.startswith("[non-answer: error]"), text
    assert "continuation envelope could not be" in text
    assert reason_fragment in text, f"the reason must be named: {text!r}"
    assert "not re-run" in text
    assert result["step_count"] == 3, "the prefix's three steps, not a second run's"

    # Recorded once, with the prefix's records and its real cost.
    assert len(run.records) == 1
    row = run.records[0]
    assert row["step_count"] == 3
    assert row["cost_usd"] == pytest.approx(_PAID_STEP_COST_USD), "the prefix spend stays on the books"
    assert row["final_text"].startswith("Error:")
    assert reason_fragment in row["final_text"]
    if outcome is None:
        # A decline that comes from the plan's shape is not the plan's failure: plan hygiene is not charged.
        run.db.plans.increment_run_outcome.assert_not_called()
    else:
        run.db.plans.increment_run_outcome.assert_called_once_with(1, success=outcome)


@pytest.mark.asyncio
async def test_assembly_exception_costs_one_plan_run():
    def boom(**_kw):
        raise RuntimeError("assembly blew up")

    run = await _run_nx_answer(
        match=_match(terminal=_SUMMARIZE), search_payload=_WITH_EVIDENCE,
        extra_patches=(patch("nexus.plans.continuation_envelope.assemble_continuation_envelope", boom),),
    )
    _assert_one_run_disclosed(run, reason_fragment="assembly blew up", outcome=False)
    assert "continuation=False" in run.result["final_text"], "an error arm points at the headless path"


@pytest.mark.asyncio
async def test_empty_evidence_costs_one_plan_run_and_answers_with_the_no_evidence_shape():
    """The prefix found nothing: the caller gets the same no-match answer a headless run gives, from the one run."""
    run = await _run_nx_answer(match=_match(terminal=_SUMMARIZE), search_payload=_NO_EVIDENCE)

    assert run.extract_calls == 1 and run.search_calls == 2 and run.terminal_calls == 0
    result = run.result
    assert result["answer_shape"] == "no_evidence"
    assert result["continuation"] is None
    text = result["final_text"]
    assert text.startswith("[non-answer: no_evidence] No matching evidence found for 'q'"), text
    assert "The plan's retrieval steps returned zero results" in text
    assert "continuation=False" not in text and "could not be" not in text
    assert result["step_count"] == 3

    assert len(run.records) == 1
    row = run.records[0]
    assert row["step_count"] == 3
    assert row["cost_usd"] == pytest.approx(_PAID_STEP_COST_USD)
    assert row["final_text"].startswith("No matching evidence found")
    run.db.plans.increment_run_outcome.assert_called_once_with(1, success=False)


@pytest.mark.asyncio
async def test_a_prefix_skipped_whole_for_a_scope_conflict_is_not_charged_to_the_plan():
    """Every retrieval step conflicts with the caller's scope: the no-evidence answer names the conflict and
    the plan's outcome counters are not touched (_nx_answer_empty_retrieval_outcome is None)."""
    run = await _run_nx_answer(
        match=_match(terminal=_SUMMARIZE, corpus="code"), search_payload=_NO_EVIDENCE, scope="rdr",
    )
    assert run.search_calls == 0, "both retrieval steps were skipped for the conflict"
    assert run.terminal_calls == 0
    result = run.result
    assert result["answer_shape"] == "no_evidence"
    assert "scope" in result["final_text"].lower()
    assert len(run.records) == 1
    run.db.plans.increment_run_outcome.assert_not_called()


@pytest.mark.asyncio
async def test_oversized_prompt_costs_one_plan_run():
    run = await _run_nx_answer(
        match=_match(terminal=_SUMMARIZE), search_payload=_WITH_EVIDENCE,
        extra_patches=(patch("nexus.plans.continuation_envelope.MAX_CONTINUATION_PROMPT_CHARS", 1),),
    )
    _assert_one_run_disclosed(run, reason_fragment="too large", outcome=None)


@pytest.mark.asyncio
async def test_sql_fast_path_would_serve_costs_one_plan_run():
    run = await _run_nx_answer(
        match=_match(terminal=_FILTER), search_payload=_WITH_EVIDENCE,
        extra_patches=(
            patch("nexus.operators.aspect_sql.try_filter", lambda *a, **kw: {"items": [], "rationale": []}),
        ),
    )
    _assert_one_run_disclosed(run, reason_fragment="SQL fast path", outcome=None)


@pytest.mark.asyncio
async def test_finalization_failure_costs_one_plan_run():
    """The envelope assembled, but rendering the instruction text for the caller raised."""

    def boom(_envelope):
        raise RuntimeError("render blew up")

    run = await _run_nx_answer(
        match=_match(terminal=_SUMMARIZE), search_payload=_WITH_EVIDENCE,
        extra_patches=(patch("nexus.plans.continuation_envelope.render_continuation_text", boom),),
    )
    _assert_one_run_disclosed(run, reason_fragment="render blew up", outcome=False)


@pytest.mark.asyncio
async def test_disclosure_in_text_mode_names_the_failure():
    """The text-mode caller (structured=False) reads the same disclosure in the returned string."""
    from nexus.mcp import core as mcp_core  # noqa: F401 -- imported for the patch targets below
    from nexus.mcp.core import nx_answer

    def boom(**_kw):
        raise RuntimeError("assembly blew up")

    run = _Run()

    async def stub_search(**_kw):
        run.search_calls += 1
        return _WITH_EVIDENCE

    async def stub_extract(**_kw):
        run.extract_calls += 1
        return {"extractions": []}

    db = MagicMock()
    db.plans.save_plan = MagicMock(return_value=1)
    db.plans.get_plan = MagicMock(return_value={"id": 1})
    with patch("nexus.plans.matcher.plan_match", return_value=[_match(terminal=_SUMMARIZE)]), \
         patch("nexus.mcp.core._t2_ctx") as t2_ctx, \
         patch("nexus.mcp.core._t2_index_write", lambda fn, **_kw: fn(db)), \
         patch("nexus.mcp.core.scratch", return_value="ok"), \
         patch("nexus.mcp_infra.get_t1_plan_cache", return_value=None), \
         patch("nexus.plans.continuation_envelope._CONTINUATION_GO_LIVE", True), \
         patch("nexus.plans.continuation_envelope.assemble_continuation_envelope", boom), \
         patch.object(mcp_core, "search", stub_search), \
         patch.object(mcp_core, "operator_extract", stub_extract):
        t2_ctx.return_value.__enter__.return_value = db
        text = await nx_answer(question="q", continuation=True)

    assert isinstance(text, str)
    assert text.startswith("[non-answer: error]")
    assert "continuation envelope could not be" in text
    assert "assembly blew up" in text
    assert run.extract_calls == 1


@pytest.mark.asyncio
async def test_retrieval_only_prefix_says_it_ran_no_paid_step():
    """A prefix of retrieval steps alone spent nothing on paid steps; the disclosure says so, not "cost unknown"."""

    def boom(**_kw):
        raise RuntimeError("assembly blew up")

    run = await _run_nx_answer(
        match=_match(terminal=_SUMMARIZE, retrieval_only=True), search_payload=_WITH_EVIDENCE,
        extra_patches=(patch("nexus.plans.continuation_envelope.assemble_continuation_envelope", boom),),
    )
    text = run.result["final_text"]
    assert run.extract_calls == 0 and run.search_calls == 1
    assert "no paid step" in text, text
    assert "unknown" not in text


@pytest.mark.asyncio
async def test_stored_final_text_is_capped_and_the_caller_reads_the_whole_text():
    long_reason = "x" * 3000

    def boom(**_kw):
        raise RuntimeError(long_reason)

    run = await _run_nx_answer(
        match=_match(terminal=_SUMMARIZE), search_payload=_WITH_EVIDENCE,
        extra_patches=(patch("nexus.plans.continuation_envelope.assemble_continuation_envelope", boom),),
    )
    assert len(run.records[0]["final_text"]) <= 2000
    assert long_reason in run.result["final_text"]


@pytest.mark.asyncio
async def test_failed_run_spend_is_recorded_once_against_the_budget():
    """With budget_usd set, the failed hand-off's prefix spend lands on the one record, once; the old rerun
    paid the paid step again and the account forgot the first run."""

    def boom(**_kw):
        raise RuntimeError("assembly blew up")

    run = await _run_nx_answer(
        match=_match(terminal=_SUMMARIZE), search_payload=_WITH_EVIDENCE, budget_usd=1.0,
        extra_patches=(patch("nexus.plans.continuation_envelope.assemble_continuation_envelope", boom),),
    )
    assert run.extract_calls == 1
    assert len(run.records) == 1
    assert run.records[0]["cost_usd"] == pytest.approx(_PAID_STEP_COST_USD), "one extract, paid once"
    assert "$0.0300" in run.result["final_text"]


def test_cost_sentence_adds_the_out_of_step_spend():
    from types import SimpleNamespace

    from nexus.mcp._nx_answer_continuation import continuation_unavailable_text

    paid = SimpleNamespace(source="llm", cost_usd=0.03)
    free = SimpleNamespace(source="sql", cost_usd=0.0)
    text = continuation_unavailable_text(
        kind="assembly_error", reason="boom", step_records=[free, paid], step_count=2, out_of_step_cost_usd=0.02,
    )
    assert "$0.0500" in text and "0.0300" in text and "0.0200" in text
    free_only = continuation_unavailable_text(
        kind="assembly_error", reason="boom", step_records=[free], step_count=1, out_of_step_cost_usd=None,
    )
    assert "no paid step" in free_only
