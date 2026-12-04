# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 6 rewrite: the CLI reference's list of RDR-232 envelope keys is checked against a real answer envelope."""
from __future__ import annotations

import re
from pathlib import Path

from tests.test_rdr232_request_coverage import _drive


_NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen".split())}


def test_the_cli_reference_documents_every_rdr232_key_the_envelope_carries() -> None:
    """A real structured answer is the producer: each key the reference lists as an always-present RDR-232 key is in the
    envelope, has its own bullet, and has the shape the reference gives it. The count word is the number of keys listed."""
    env, _ = _drive("Tell me about plan matching.")
    docs = (Path(__file__).resolve().parents[1] / "docs" / "cli-reference.md").read_text(encoding="utf-8")
    found = re.search(r"The envelope has (\w+) RDR-232 keys, all always present \((.*?);", docs, re.DOTALL)
    assert found, "the reference no longer lists the RDR-232 envelope keys"
    keys = re.findall(r"`([a-z_]+)`", found.group(2))
    assert _NUMBER_WORDS[found.group(1)] == len(keys) == len(set(keys)), (found.group(1), keys)
    assert "request_coverage" in keys
    # the bullets of the list the sentence introduces: from the sentence to the next heading, at the top level only (a
    # nested bullet of another key must not stand in for a missing one)
    start = found.end()
    following = re.search(r"^#{1,6} ", docs[start:], re.MULTILINE)
    region = docs[start: start + following.start()] if following else docs[start:]
    for key in keys:
        assert key in env, f"the reference lists {key!r}, which the envelope does not carry"
        assert re.search(rf"^- `{key}`", region, re.MULTILINE), f"{key!r} has no top-level bullet in the list"
    for key in ("request_coverage", "plan_eligibility", "run_summary", "coverage"):
        assert isinstance(env[key], dict), key  # documented as always objects
    assert env["scope_diagnostics"] == []  # documented as [] when there is nothing to report
