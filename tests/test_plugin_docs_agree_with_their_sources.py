# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-pplwc; conexus/README.md,conexus/registry.yaml,sn/README.md
# class: U
"""Plugin docs describe what the file they document does (nexus-pplwc).

* sn/README.md said Context7 is pinned in ``.mcp.json``; the entry is the hosted HTTP endpoint with no version.
* conexus/README.md and registry.yaml said ``/conexus:continuation`` writes under ``~/.cache/nexus/continuations/``;
  the command writes under ``<nexus config>/continuations/`` (``nexus.commands.continuation_target``).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from nexus.identity.continuation import HEADINGS

pytestmark = pytest.mark.lint

_REPO = Path(__file__).resolve().parents[1]


def test_sn_readme_pins_only_what_mcp_json_pins() -> None:
    context7 = json.loads((_REPO / "sn" / ".mcp.json").read_text(encoding="utf-8"))["context7"]
    assert context7.get("type") == "http" and "@" not in json.dumps(context7), context7
    readme = (_REPO / "sn" / "README.md").read_text(encoding="utf-8")
    wrong = [ln for ln in readme.splitlines()
             if "Context7" in ln and re.search(r"pin", ln, re.IGNORECASE)
             and not re.search(r"not pinned|unpinned", ln, re.IGNORECASE)]
    assert not wrong, "\n".join(wrong)


def test_continuation_docs_name_the_directory_the_command_writes() -> None:
    command = (_REPO / "conexus" / "commands" / "continuation.md").read_text(encoding="utf-8")
    assert "continuations/<identity>/<nonce>.md" in command and "/tmp" not in command
    assert "~/.cache/nexus/continuations" not in command
    for heading in HEADINGS:  # the headings a restart checks for are the ones the command asks for
        assert f"**{heading}.**" in command, heading
    for rel in ("conexus/README.md", "conexus/registry.yaml"):
        lines = [ln for ln in (_REPO / rel).read_text(encoding="utf-8").splitlines() if "ontinuation" in ln or "handoff" in ln]
        assert lines, rel
        assert not [ln for ln in lines if "~/.cache/nexus/continuations" in ln], rel
        assert any("continuations/" in ln and "nexus config" in ln for ln in lines), rel
