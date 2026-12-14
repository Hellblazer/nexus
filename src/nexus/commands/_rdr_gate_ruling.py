# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gate rounds opened to review a design change the user ruled.

Such a round restarts the round count (2026-12-14): the design under
review is the new one, and the cap that bounds a loop over one design does not
apply across a ruling. The round is marked on its own gate record with a
``ruling: <ref>`` line (``<ref>`` is the ruling's bead or T2 record). When the
next round supersedes that record, ``rdr-verdict`` writes the mark into the
``prior:`` chain entry as ``(OUTCOME nC nS ruling <ref>)``, so the mark
survives every later round with no field of its own.
"""
from __future__ import annotations

import re
from urllib.parse import quote, unquote

_CHAIN_ENTRY = re.compile(r"\[\d+\]\s*(?:\(([^)]*)\))?")
_RULING_IN_ENTRY = re.compile(r"\bruling\s+(\S+?)\s*$")


def _chain_entries(content: str) -> list[str]:
    from nexus.commands.rdr import _t2_field_block  # noqa: PLC0415 — circular-dep avoidance: rdr.py imports this module at load

    return [e or "" for e in _CHAIN_ENTRY.findall(_t2_field_block(content, "prior"))]


def _latest_ref(content: str) -> str:
    from nexus.commands.rdr import _preamble_parse_t2_field  # noqa: PLC0415 — circular-dep avoidance

    return (_preamble_parse_t2_field(content, "ruling") or "").strip()


def ruling_refs(content: str) -> list[str]:
    """The ruling refs a gate record shows, oldest first: each marked chain
    entry, then the record's own ``ruling:`` line."""
    refs = [unquote(m.group(1)) for e in reversed(_chain_entries(content)) if (m := _RULING_IN_ENTRY.search(e.strip()))]
    if (own := _latest_ref(content)):
        refs.append(own)
    return refs


def rounds_since_ruling(content: str) -> int | None:
    """Rounds so far counted from the latest ruling round (that round
    included, and this record's own round included), or ``None`` when no round
    of the record's history carries a mark."""
    if _latest_ref(content):
        return 1
    for i, entry in enumerate(_chain_entries(content)):  # newest first
        if _RULING_IN_ENTRY.search(entry.strip()):
            return i + 2
    return None


def chain_entry_mark(content: str) -> str:
    """The `` ruling <ref>`` suffix a superseded record's chain entry carries
    (empty when the record has no ``ruling:`` line)."""
    ref = _latest_ref(content)
    # Percent-encoded so a ref with a parenthesis or a space cannot end the
    # chain entry's own parentheses or split its token; read back by ruling_refs.
    return f" ruling {quote(ref, safe='/:@#.,+=')}" if ref else ""
