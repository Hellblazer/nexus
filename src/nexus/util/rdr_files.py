# SPDX-License-Identifier: AGPL-3.0-or-later
"""One place that lists a repository's RDR files, whatever the case of their prefix (nexus-z7qvk).

Projects name them ``rdr-017-x.md`` or ``RDR-017-x.md``. ``Path.glob`` matches case-sensitively on POSIX, so a
bare ``rdr-*.md`` misses the uppercase form there; every reader of ``docs/rdr`` goes through this module instead.
Only the ``rdr-`` prefix is case-insensitive: the suffix stays exactly ``.md``, as in ``nx rdr`` and the hook
(glob ``*.md``).
"""
from __future__ import annotations

import re
from pathlib import Path

#: The glob a caller can name in a message when it reports that nothing matched (the match itself is
#: case-insensitive, so this is the pattern in words, not the one used).
RDR_FILE_PATTERN: str = "rdr-*.md"

_RDR_FILE_RE = re.compile(r"^(?i:rdr)-.+\.md$")
_RDR_STEM_NUMBER_RE = re.compile(r"^rdr-0*(\d+)(?:-|$)", re.IGNORECASE)


def rdr_files(rdr_dir: Path) -> list[Path]:
    """The ``rdr-*.md`` files directly under *rdr_dir*, sorted, matching the ``rdr-`` prefix in any case.

    ``[]`` when *rdr_dir* is missing, unreadable or not a directory, as ``Path.glob`` gave."""
    try:
        return sorted(p for p in rdr_dir.iterdir() if _RDR_FILE_RE.match(p.name) and p.is_file())
    except OSError:
        return []


def rdr_number(stem: str) -> str | None:
    """The RDR number (no leading zeros) a file stem such as ``RDR-017-x`` names, else ``None``."""
    m = _RDR_STEM_NUMBER_RE.match(stem)
    return m.group(1) if m else None
