# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plans
# guards: nexus-2jomg.7; conexus/plans
"""RDR-258 Phase 6 rewrites for the builtin plan templates: run each template, not read its YAML.

Every shipped template goes through ``plan_run`` with a recording dispatcher, with every required binding set to
free text, and the calls the runner would make to the tools are checked: no literal author filter, no free-text
topic, the abstract-themes search carries the broad threshold and the references filter. The seed loader builds the
library row for each template and the registry loader gives the dimensions the strict check uses.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from nexus.plans.loader import _load_registered_dimensions
from nexus.plans.match import Match
from nexus.plans.runner import plan_run
from nexus.plans.schema import validate_plan_template
from nexus.plans.seed_loader import desired_row_for_template

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "conexus"
BUILTIN = PLUGIN / "plans" / "builtin"
TEMPLATES = sorted(BUILTIN.glob("*.yml")) + sorted(BUILTIN.glob("*.yaml"))
FREE_TEXT = "FREE TEXT FROM THE CALLER"


def test_the_builtin_template_census_is_not_empty() -> None:
    assert len(TEMPLATES) >= 10


class RecordingDispatcher:
    """Answers every tool with an empty result that has every field a later step may reference."""

    OUTPUT = {
        "ids": [], "tumblers": [], "distances": [], "collections": [], "contents": [], "text": "stub", "chunks": [],
        "items": [], "results": [], "groups": [], "ranked": [], "aggregates": [], "summary": "s", "answer": "a",
        "verified": [], "claims": [],
    }

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((tool, dict(args)))
        return dict(self.OUTPUT)


def _match(template: dict[str, Any]):
    return Match(
        plan_id=1, name=template["name"], description=template["description"], confidence=0.9,
        dimensions=template["dimensions"], tags=template.get("tags", ""), plan_json=json.dumps(template["plan_json"]),
        required_bindings=list(template.get("required_bindings") or []),
        optional_bindings=list(template.get("optional_bindings") or []),
        default_bindings=dict(template.get("default_bindings") or {}), parent_dims=None,
    )


async def _run(path: Path, **extra: Any) -> list[tuple[str, dict[str, Any]]]:
    template = yaml.safe_load(path.read_text(encoding="utf-8"))
    bindings = {name: FREE_TEXT for name in template.get("required_bindings") or []} | extra
    dispatcher = RecordingDispatcher()
    await plan_run(_match(template), bindings, dispatcher=dispatcher, bundle_operators=False)
    return dispatcher.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
async def test_a_template_runs_and_its_author_filter_comes_only_from_the_caller(path: Path) -> None:
    """A literal ``author: nexus`` narrowed every debug answer to one catalog author. Whatever the template says, the
    author the runner sends to a retrieval tool is the one the caller bound, or none."""
    calls = await _run(path, author="CALLER-BOUND AUTHOR")
    assert calls, path.name
    for tool, args in calls:
        assert args.get("author") in (None, "CALLER-BOUND AUTHOR"), (path.name, tool, args["author"])


@pytest.mark.asyncio
@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
async def test_no_template_sends_the_callers_free_text_as_a_taxonomy_topic(path: Path) -> None:
    """``topic`` filters to an already-discovered taxonomy label; the caller's free text matches none, and a step that
    sent it returned zero results on every call (nexus-opraf)."""
    for tool, args in await _run(path):
        topic = args.get("topic")
        assert topic is None or FREE_TEXT not in str(topic), (path.name, tool, topic)


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_the_library_row_a_template_seeds_carries_the_two_routing_dimensions(path: Path) -> None:
    """The matcher selects a seeded row by verb and scope; a row built without them is never offered."""
    row = desired_row_for_template(yaml.safe_load(path.read_text(encoding="utf-8")))
    assert row.verb and row.scope, path.name


@pytest.mark.asyncio
async def test_abstract_themes_searches_broad_and_leaves_out_reference_chunks() -> None:
    """The first call the abstract-themes plan makes is a search with no distance cutoff (threshold 2.0, applied by the
    runner from the plan's broad mode) and a filter that drops bibliography chunks."""
    calls = await _run(BUILTIN / "abstract-themes.yml")
    tool, args = calls[0]
    assert tool == "search"
    assert args["threshold"] == 2.0 and "mode" not in args
    assert args["where"] == "section_type!=references"
    assert args["query"] == FREE_TEXT


def test_the_dimension_registry_covers_every_dimension_the_shipped_templates_use() -> None:
    """The loader's own reader of ``dimensions.yml`` gives the registered keys; validating every builtin strictly
    against them is what CI does, so a template with an unregistered dimension, or a registry without the routing
    keys, fails here."""
    registered = _load_registered_dimensions(PLUGIN)
    assert registered is not None
    assert {"verb", "scope", "strategy"} <= registered
    for path in TEMPLATES:
        validate_plan_template(yaml.safe_load(path.read_text(encoding="utf-8")), registered_dimensions=registered, strict=True)
