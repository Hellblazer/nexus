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
its emitted JSON to 9,900 characters. That JSON is written escaped (pure ASCII), so its length is the same in characters, bytes and
UTF-16 units. Every failure of the audience import injects nothing: the text only adds.
"""
from __future__ import annotations

import os
import stat
from typing import Any

from nexus._hook_runtime._io import HookResult, additional_context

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

    def _format_problem(p: Any) -> str:
        return ""

    def _provenance_label(key: str, source: str, value: "str | None" = None, checkout: "str | None" = None) -> "str | None":
        return None

    def _subagent_rules_setting(payload: object) -> Any:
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
    shown = _clean_text(path, 200).replace("`", "'")  # a backtick in the path could end the code span and write in the hook's voice
    line = f"Rules file `{shown}` was not injected: {why}."
    return HookResult(stdout=additional_context("SubagentStart", line))


def _read(file: str) -> "tuple[str | None, str]":
    """``(the file's text, "")`` or ``(None, why it cannot be read)``."""
    # One open, then fstat on the descriptor: a path checked and opened apart can be swapped between the two. O_NOFOLLOW refuses a link
    # in the last component (the reader's path is already a real path), O_NONBLOCK keeps a FIFO from blocking the open.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(file, flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None, "it is not a regular file"
            with os.fdopen(fd, "rb") as handle:
                fd = -1  # the file object owns the descriptor now
                data = handle.read(_MAX_FILE_BYTES + 1)
        finally:
            if fd >= 0:
                os.close(fd)
    except FileNotFoundError:
        return None, "the file does not exist"
    except OSError as exc:
        if os.path.isdir(file):  # Windows refuses to open a directory (PermissionError) where POSIX opens it
            return None, "it is not a regular file"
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
        return HookResult(stdout=additional_context("SubagentStart", "Rules file not injected: " + line)) if line else HookResult()
    if found.path is None or found.file is None:
        return HookResult()
    label = _provenance_label("subagent_rules", "project", found.path, checkout=found.checkout)
    if not label:
        return HookResult()
    raw, why = _read(found.file)
    if raw is None:
        return _notice(found.path, why)
    body = _clean_file_text(raw)
    if not body.strip():
        return _notice(found.path, "the file is empty")
    if len(body) > MAX_RULES_CHARS:
        return _notice(found.path, f"it is {len(body):,} characters, over the {MAX_RULES_CHARS:,} character limit")
    out = additional_context("SubagentStart", label + "\n\n" + body)
    if len(out) > MAX_EMITTED_CHARS:  # escaped JSON is pure ASCII, so this length is the same in characters, bytes and UTF-16 units
        return _notice(
            found.path, f"it is {len(body):,} characters and {len(out):,} as the hook emits it (JSON escaping included), over the {MAX_EMITTED_CHARS:,} limit")
    return HookResult(stdout=out)
