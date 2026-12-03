# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
# owner: plugin
# guards: nexus-h33x8.5; src/nexus/brief.py,src/nexus/hooks/session_context.py
# class: U
"""Every ``nx brief <topic>`` the SessionStart index names renders, and every rendered topic is named.

The index line is the only pointer SessionStart leaves for the blocks that moved behind ``nx brief`` (nexus-h33x8.5). A pointer
to a topic nothing renders is a dead instruction a user receives at every session start. Split out of
``test_session_start_combined_budget.py``, whose remaining tests are a byte ceiling.
"""
from __future__ import annotations

import pytest

from nexus import brief
from nexus.hooks import session_context


@pytest.mark.parametrize("topic", ["memory", "beads", "caps", "map", "rdr", "me"])
def test_every_moved_block_is_reachable_through_a_brief_topic_the_index_names(topic: str) -> None:
    """The index line is the only pointer SessionStart leaves. The topic names are spelled out here, not read back from the same
    tuple the code uses (an alias of itself cannot fail): each must be a rendered topic of ``nexus.brief`` AND named, with a gloss,
    in the index line."""
    assert topic in brief._RENDERERS, f"{topic} is named at session start but nothing renders it"
    assert f"{topic} (" in session_context.BRIEF_INDEX_LINE, f"{topic} is rendered but the index line does not name it"


def test_no_topic_is_rendered_that_the_index_does_not_name() -> None:
    named = {t for t in brief._RENDERERS if f"{t} (" in session_context.BRIEF_INDEX_LINE}
    assert named == set(brief._RENDERERS) == {"memory", "beads", "caps", "map", "rdr", "me"}
