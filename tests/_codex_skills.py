# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read a generated Codex skill as the model reads it in full (nexus-kw1qs).

A skill over 7,000 bytes is written as a stub SKILL.md plus numbered sibling parts (``full-skill-1.md`` and on) that hold the
rendered text, so a test of what a skill SAYS reads the parts joined when there are any. A test of the stub reads the SKILL.md.

Each part is framed: it starts with the two lines ``Part k of n of <name>`` and its warning, and ends with ``Next: full-skill-<k+1>.md``
or ``End of skill <name>``. The framing is written out here, in this file, and not imported from the generator, so a change to the
generator's framing fails the tests that join the parts instead of passing with it. ``join_parts`` removes exactly those lines
(never a character of the payload), checks the sequence and the total, and returns the payload byte for byte.
"""
from __future__ import annotations

import re
from pathlib import Path

PART = re.compile(r"full-skill-(\d+)\.md")


def _last_line(name: str, k: int, n: int) -> str:
    return f"Next: full-skill-{k + 1}.md" if k < n else f"End of skill {name}"


def head(name: str, k: int, n: int) -> str:
    """The lines a part starts with."""
    return (f"Part {k} of {n} of {name}\nThis part ends with the line `{_last_line(name, k, n)}`. If this output begins with "
            f"`Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.\n\n")


def tail(name: str, k: int, n: int) -> str:
    """The lines a part ends with."""
    return f"\n\n{_last_line(name, k, n)}\n"


def name_of(stub: str) -> str:
    """The ``name`` of a SKILL.md's frontmatter."""
    found = re.search(r"(?m)^name: (.+)$", stub.split("---\n", 2)[1])
    assert found, f"no name in the frontmatter: {stub[:200]!r}"
    return found[1].strip()


def join_parts(name: str, parts: list[str]) -> str:
    """The payload of *parts* (their texts, in order), the framing of each removed and checked. Raises ``AssertionError`` when a
    part lacks its exact framing, when the numbering is not 1..n, or when the total differs from the number of parts."""
    payloads = []
    for k, part in enumerate(parts, 1):
        start, end = head(name, k, len(parts)), tail(name, k, len(parts))
        assert part.startswith(start), f"part {k} of {len(parts)} does not start with its framing: {part[:200]!r}"
        assert part.endswith(end) and len(part) >= len(start) + len(end), f"part {k} of {len(parts)} does not end with its framing: {part[-200:]!r}"
        payloads.append(part[len(start):len(part) - len(end)])
    return "".join(payloads)


def read(path: Path) -> str:
    """*path* decoded as UTF-8 with no newline translation, so a carriage return in a skill is compared as it is."""
    return path.read_bytes().decode("utf-8")


def parts_of(skill_md: Path) -> list[Path]:
    """The part files beside *skill_md*, in order (empty for a skill that is written whole)."""
    found = [(int(m[1]), p) for p in skill_md.parent.iterdir() if (m := PART.fullmatch(p.name))]
    return [p for _, p in sorted(found)]


def skill_text(skill_md: Path) -> str:
    """The rendered text of the skill whose SKILL.md is *skill_md*: its parts joined when it has any, else the file itself."""
    parts = parts_of(skill_md)
    if not parts:
        return read(skill_md)
    assert [p.name for p in parts] == [f"full-skill-{i}.md" for i in range(1, len(parts) + 1)], f"{skill_md}: the parts are not 1..n"
    return join_parts(name_of(read(skill_md)), [read(p) for p in parts])
