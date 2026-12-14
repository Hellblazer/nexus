# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mirror an RDR file's lifecycle frontmatter onto its T2 ``nexus_rdr`` record.

``nx rdr set-status`` writes the file, then the record. These helpers are the
text half of that second write: which frontmatter keys travel, how a record's
content is rewritten without losing a line, and how to tell that a record
already agrees with the file. Pure text in, text out; the T2 client stays in
``rdr.py`` where tests inject it.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping

import yaml

#: Frontmatter keys copied from the file onto the record when the file carries
#: a value for them. ``status`` travels separately; a blank value is never
#: copied (it would erase what the record holds).
MIRROR_KEYS: tuple[str, ...] = (
    "accepted_date", "closed_date", "close_reason", "deferred_date",
    "deferred_reason", "resumed_date", "superseded_by",
)


def file_mirror_fields(meta: Mapping[str, object], render: Callable[[str], str]) -> dict[str, str]:
    """``{key: rendered value}`` for each :data:`MIRROR_KEYS` entry the file's
    frontmatter *meta* carries with a value. Strings go through *render* (the
    YAML scalar renderer, so a reason with a colon stays one line); dates are
    written as ISO text."""
    out: dict[str, str] = {}
    for key in MIRROR_KEYS:
        value = meta.get(key)
        if value is None or not str(value).strip():
            continue
        out[key] = render(value) if isinstance(value, str) else str(value)
    return out


#: A record may carry an older spelling of a key (nexus_rdr/226 has ``closed:``,
#: not ``closed_date:``). The mirror updates the spelling the record already
#: uses and never adds the other.
_ALIASES: dict[str, tuple[str, ...]] = {"closed_date": ("closed",)}


def _is_key_line(line: str, key: str) -> bool:
    """True for an unindented ``key:`` line. An indented one belongs to some
    other key's block value and is prose here."""
    return line.startswith(f"{key}:")


def _spelling(lines: list[str], key: str) -> str:
    """The key as the record spells it: the key itself when present, else its
    alias when that is present, else the key."""
    for name in (key, *_ALIASES.get(key, ())):
        if any(_is_key_line(ln, name) for ln in lines):
            return name
    return key


def mirror_content(content: str, new_status: str, fields: Mapping[str, str]) -> str:
    """*content* with ``status:`` set to *new_status* and each key of *fields*
    set to its rendered value: the first unindented line for a key (under the
    record's own spelling) is replaced together with the indented lines or
    ``- `` list items that were its value, a missing key is inserted right
    after ``status:``, and every other line is kept as it was. A record with
    no ``status:`` line gets one first."""
    source = content.splitlines()
    wanted: dict[str, str] = {"status": new_status}
    wanted.update({k: v for k, v in fields.items() if k != "status"})
    spelled = {key: _spelling(source, key) for key in wanted}
    targets = {spelled[k]: f"{spelled[k]}: {v}" for k, v in wanted.items()}
    seen: set[str] = set()
    out: list[str] = []
    skipping = False
    skip_list = False
    for line in source:
        if skipping and line.strip() and (line[:1] in (" ", "\t") or (skip_list and line.startswith("- "))):
            continue
        skipping = skip_list = False
        key = next((k for k in targets if k not in seen and _is_key_line(line, k)), None)
        if key is None:
            out.append(line)
            continue
        seen.add(key)
        out.append(targets[key])
        skipping, skip_list = True, not line.split(":", 1)[1].strip()
    if "status" not in seen:
        out.insert(0, targets["status"])
    at = next(i for i, ln in enumerate(out) if _is_key_line(ln, "status")) + 1
    for key, line in targets.items():
        if key not in seen and key != "status":
            out.insert(at, line)
            at += 1
    return "\n".join(out) + "\n"


def content_drift(content: str, new_status: str, fields: Mapping[str, str]) -> list[str]:
    """The keys (``status`` included) on which a record's *content* disagrees
    with *new_status* and *fields*: absent, or holding another value."""
    wanted = {"status": new_status, **{k: v for k, v in fields.items() if k != "status"}}
    drift: list[str] = []
    for key, want in wanted.items():
        lines = content.splitlines()
        line = next((ln for ln in lines if _is_key_line(ln, _spelling(lines, key))), None)
        if line is None:
            drift.append(key)
            continue
        raw = line.strip().split(":", 1)[1].strip()
        try:
            have = yaml.safe_load(raw)
            want_v = yaml.safe_load(want) if key != "status" else new_status
        except yaml.YAMLError:
            have, want_v = raw, want
        norm = str.lower if key == "status" else str
        if norm(str(have if have is not None else "").strip()) != norm(str(want_v if want_v is not None else "").strip()):
            drift.append(key)
    return drift
