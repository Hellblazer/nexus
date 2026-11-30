# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The SubagentStart rules hook (RDR-261 Phase 1 Step 2, bead nexus-y1ijm.2).

A project names a rules file (``subagent_rules``) and the agent types that get it (``subagent_rules_agents``) in its tracked
``.nexus/project.json``; this hook injects the file's text, under a label that names the file and the checkout it was read
from, into a starting subagent of a listed type. It is a second ``SubagentStart`` registration, apart from
``subagent_start``, because the cap is per string (RDR-261 research 17): the rules text beside the conexus string would pass
it, and on its own string the rules have the whole cap.

What each case injects, here and nowhere else:

* type not listed, or no list: nothing;
* listed, ``subagent_rules`` unset: nothing (``nx settings check`` reports the list with no file);
* listed, the value refused (absolute, ``..``, outside the repository): one line with the reader's own problem;
* listed, the file missing or unreadable: one line naming the path and the reason;
* listed, the cleaned file over 8,000 characters: one line giving its size;
* listed, the file within the cap: the label, a blank line and the file.

The reader is the payload's own checkout, not the session root (``_audience.subagent_rules_setting``). The text is cleaned by
``clean_file_text`` before the cap is checked, so the cap is on what the agent receives. The cap's unit is unknown (Phase 0
Step 2 measured only that 9,900 characters arrive whole and 10,500 become a file path and a preview), so the hook also holds
its emitted JSON, in characters or UTF-8 bytes whichever is more, to 9,900; the JSON is written with non-ASCII characters as themselves
(``additional_context_utf8``), since an escape is six characters where the character is one. Every failure of the audience import injects nothing: the text only adds.
"""
from __future__ import annotations

import os
import stat

from nexus._hook_runtime._io import HookResult, additional_context_utf8

__all__ = ["agent_is_listed", "bare_agent_type", "run"]

try:
    from nexus.hooks._audience import (
        clean_file_text as _clean_file_text,
        clean_text as _clean_text,
        format_problem as _format_problem,
        provenance_label as _provenance_label,
        subagent_rules_setting as _subagent_rules_setting,
    )
except BaseException:  # noqa: BLE001
    def _clean_file_text(text: object) -> str:
        return ""

    def _clean_text(text: object, limit: int = 60) -> str:
        return ""

    def _format_problem(p: object) -> str:
        return ""

    def _provenance_label(key: str, source: str, value: "str | None" = None, checkout: "str | None" = None) -> "str | None":
        return None

    def _subagent_rules_setting(payload: object) -> None:
        return None

#: The most characters of the cleaned file the hook injects (RDR-261: 1,900 under 9,900 stay for the label and a notice).
MAX_RULES_CHARS: int = 8_000
#: The most characters of the emitted JSON: the largest size Phase 0 Step 2 saw arrive whole.
MAX_EMITTED_CHARS: int = 9_900
#: A rules file read stops here; a file this large is not a rules file (the settings file's own limit).
_MAX_FILE_BYTES: int = 64 * 1024
_PLUGIN_PREFIX = "conexus:"


def bare_agent_type(agent_type: str) -> str:
    """*agent_type* without a leading ``conexus:``. No other prefix is stripped and the match that follows is exact."""
    return agent_type[len(_PLUGIN_PREFIX):] if agent_type.startswith(_PLUGIN_PREFIX) else agent_type


def agent_is_listed(payload: "dict | None") -> bool:
    """Whether the payload's checkout lists the payload's agent type in ``subagent_rules_agents``. False on any failure."""
    data = payload or {}
    found = _subagent_rules_setting(data)
    return found is not None and bare_agent_type(str(data.get("agent_type") or "")) in found.agents


def _notice(path: str, why: str) -> HookResult:
    line = f"Rules file `{_clean_text(path, 200)}` was not injected: {why}."
    return HookResult(stdout=additional_context_utf8("SubagentStart", line))


def _read(file: str) -> "tuple[str | None, str]":
    """``(the file's text, "")`` or ``(None, why it cannot be read)``."""
    try:
        if not stat.S_ISREG(os.stat(file).st_mode):
            return None, "it is not a regular file"
        with open(file, "rb") as handle:
            data = handle.read(_MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        return None, "the file does not exist"
    except OSError as exc:
        return None, f"it cannot be read ({type(exc).__name__})"
    if len(data) > _MAX_FILE_BYTES:
        return None, "it is larger than 64 KiB"
    try:
        return data.decode("utf-8"), ""
    except UnicodeDecodeError:
        return None, "it is not valid UTF-8"


def run(payload: "dict | None") -> HookResult:
    """The SubagentStart rules injection for *payload*; ``HookResult()`` (no output) in every case the table says nothing."""
    data = payload or {}
    found = _subagent_rules_setting(data)
    if found is None or bare_agent_type(str(data.get("agent_type") or "")) not in found.agents:
        return HookResult()
    refused = [p for p in found.problems if p.key == "subagent_rules"]
    if refused:
        line = _format_problem(refused[0])
        return HookResult(stdout=additional_context_utf8("SubagentStart", "Rules file not injected: " + line)) if line else HookResult()
    if found.path is None or found.file is None:
        return HookResult()
    label = _provenance_label("subagent_rules", "project", found.path, checkout=found.checkout)
    if not label:
        return HookResult()
    raw, why = _read(found.file)
    if raw is None:
        return _notice(found.path, why)
    body = _clean_file_text(raw)
    if len(body) > MAX_RULES_CHARS:
        return _notice(found.path, f"it is {len(body):,} characters, over the {MAX_RULES_CHARS:,} character limit")
    out = additional_context_utf8("SubagentStart", label + "\n\n" + body)
    size = max(len(out), len(out.encode("utf-8")))  # characters or UTF-8 bytes, whichever unit the cap counts: bytes are the larger
    if size > MAX_EMITTED_CHARS:
        return _notice(
            found.path, f"it is {len(body):,} characters and {size:,} characters or bytes as the hook emits it, over the {MAX_EMITTED_CHARS:,} limit; bytes are counted")
    return HookResult(stdout=out)
