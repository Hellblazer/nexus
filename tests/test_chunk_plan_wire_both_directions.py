# SPDX-License-Identifier: AGPL-3.0-or-later
"""The chunk-key plan on the wire in both directions across RDR-229 P4.3 (nexus-p2m1x.39).

The engine's bypass set lost ``taxonomy__``. An engine from before that change refuses a plan unless its
``bypass_prefixes`` is exactly ``quarantine-`` and ``taxonomy__``. The current engine accepts a plan that still names
``taxonomy__`` and ignores the entry. So the client keeps sending both, and each side works with the other:

- new client, old engine: this file holds a copy of the old engine's rule and checks the plan against it;
- old client, new engine: ``ChunkKeyPlanTest`` and ``ChunkKeySweepTaxonomyIntegrationTest`` on the engine side.

The ledger entry for this is in ``docs/wire-contract-pending.md``.
"""
from __future__ import annotations

from nexus.tables import chunk_metadata_keys as ckm

#: The old engine's rule, copied from ``ChunkKeyPlan.of`` as it stood before RDR-229 P4.3: no duplicates, every prefix
#: of the set named, and no prefix outside it. Do not edit this copy to follow the engine; it is the engine that shipped.
OLD_ENGINE_BYPASS_SET = ("taxonomy__", "quarantine-")


def old_engine_accepts(bypass_prefixes: list[str]) -> bool:
    sent = list(bypass_prefixes)
    return len(sent) == len(set(sent)) and set(OLD_ENGINE_BYPASS_SET) <= set(sent) <= set(OLD_ENGINE_BYPASS_SET)


def test_the_plan_the_client_sends_is_one_an_engine_from_before_the_change_accepts() -> None:
    assert old_engine_accepts(ckm.engine_plan()["bypass_prefixes"])


def test_the_old_engines_rule_refuses_a_plan_without_the_retired_prefix_which_is_why_it_is_still_sent() -> None:
    assert not old_engine_accepts(list(ckm.BYPASS_PREFIXES)), "the quarantine prefix alone is a 400 on that engine"
    assert old_engine_accepts(["quarantine-", "taxonomy__"])
    assert not old_engine_accepts(["quarantine-", "taxonomy__", "knowledge__"])
    assert not old_engine_accepts(["taxonomy__"])


def test_the_client_does_not_list_the_retired_prefix_as_exempt() -> None:
    """Sent for the old engine's sake only: the client's own exemption list is the quarantine prefix alone."""
    assert "taxonomy__" not in ckm.BYPASS_PREFIXES
    assert ckm.SENT_FOR_OLD_ENGINES == ("taxonomy__",)
