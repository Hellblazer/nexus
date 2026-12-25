# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Codex tool profile (RDR-268, nexus-hxa24).

Codex hides an Agent Plugin's MCP tools past a shared budget: 8,000 bytes a tool spec and 64,000 bytes for every
agent-plugin server together (``mcp_tool_exposure.rs`` at rust-v0.177.4, openai/codex#44308). A hidden tool is registered
for dispatch and never shown to the model. The full ``nx-mcp`` roster is about 100 KB, so a host that starts the servers
with ``NX_MCP_HOST=codex`` gets this profile instead: tools that only a Claude hook or a Claude-side install uses are
dropped, and every remaining tool keeps its name, its arguments and the first part of its description.

The profile is applied once, at the end of module import, to the server object that registered the tools
(:func:`apply_if_codex`). Under any other host nothing changes.
"""
from __future__ import annotations

import inspect
import os
import re
from typing import Any

from mcp.types import ToolAnnotations

#: The host value a Codex launcher sets (``NX_MCP_HOST``).
CODEX_HOST: str = "codex"

#: Tools only a Claude Code hook or the Claude-side service install calls. Codex runs no Claude hooks, and the daemon
#: uninstall is a maintenance command of the Claude install.
CLAUDE_ONLY_TOOLS: frozenset[str] = frozenset({
    "hook_auto_approve", "hook_subagent_rules", "hook_subagent_start", "daemon_uninstall",
})
#: The deprecated ``plan_*`` aliases of the ``answer_plan_*`` tools (nexus-sby49.4). No Codex skill names them.
DEPRECATED_ALIASES: frozenset[str] = frozenset({"plan_save", "plan_search", "plan_delete"})
DROPPED_TOOLS: frozenset[str] = CLAUDE_ONLY_TOOLS | DEPRECATED_ALIASES
#: Tools only a Codex host serves (registered ahead of the profile, in ``nexus.mcp.core``): ``ci_push_claim`` has no Claude counterpart,
#: because a Claude session's own push is stamped by its identity without one (nexus-o5x5r); ``ci_owner_ack`` is the one board write a
#: mail-woken Codex turn may make, because a Claude session acks with ``nx ci ack`` in its shell (nexus-gpuil).
CODEX_ONLY_TOOLS: frozenset[str] = frozenset({"ci_push_claim", "ci_owner_ack", "identity_promote"})

#: What Codex allows a tool spec and all agent-plugin specs together, in bytes of the compact ``tools/list`` entry.
MAX_TOOL_SPEC_BYTES: int = 8_000
MAX_TOTAL_SPEC_BYTES: int = 64_000
#: The tests hold the three servers of the conexus plugin (nexus, nexus-catalog, sequential-thinking) to this, so that
#: Context7 and the other plugins keep room under the 64,000.
PLAN_TOTAL_SPEC_BYTES: int = 60_000

#: The hints only a Codex host is told. RDR-228 gave ``setup`` and ``setup_status`` no annotations on purpose (a Claude
#: application that remembered the stand-in's tool must see the same hints on the real one, and ``setup_status`` is held
#: to the application's prompt, Sam's decision), so a Claude host keeps none. Under Codex ``setup`` says it reaches the
#: network, so it still prompts, and the status read says it reads, so it does not.
CODEX_ANNOTATIONS: dict[str, ToolAnnotations] = {
    "setup": ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True),
    "setup_status": ToolAnnotations(readOnlyHint=True),
    # RDR-268 Step 4: the hook's mail look reads this thread's own mailbox and writes nothing, so it never prompts.
    "mailbox_peek": ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
}


def codex_annotations(name: str, current: ToolAnnotations | None) -> ToolAnnotations | None:
    """The annotations Codex is shown for tool *name*: its own where :data:`CODEX_ANNOTATIONS` has them, else *current*."""
    return CODEX_ANNOTATIONS.get(name, current)


#: A tool description keeps whole paragraphs, in order, while they fit; the first paragraph is always kept.
DESCRIPTION_LIMIT: int = 270
#: An argument description is cut at a sentence end (or a word) at or under this many characters.
ARGUMENT_LIMIT: int = 130
#: Arguments whose whole description a caller needs: ``setup``'s modes are listed there, and ``tuple_ack``'s reply has a shape.
KEEP_FULL_ARGUMENTS: dict[str, frozenset[str] | None] = {"setup": None, "tuple_ack": frozenset({"reply"})}
#: A sentence end: a full stop before a capital, a quote or a bracket, and not after "e.g", "i.e", "etc" or "vs".
_SENTENCE_END = re.compile(r"(?<!e\.g)(?<!i\.e)(?<!etc)(?<!vs)\.(?=\s+[A-Z\"`(\[{])")


#: How the host names the nexus server's search tools to the model: Claude Code prefixes a plugin's server
#: ``mcp__plugin_<plugin>_<server>__``; Codex names it by the ``mcp.json`` key, ``mcp__<server>__``.
CLAUDE_NEXUS_TOOL_PREFIX = "mcp__plugin_conexus_nexus__"
CODEX_NEXUS_TOOL_PREFIX = "mcp__nexus__"


def nexus_tool(name: str) -> str:
    """The model-visible name of the nexus server's tool *name* under the running host."""
    return f"{CODEX_NEXUS_TOOL_PREFIX if is_codex_host() else CLAUDE_NEXUS_TOOL_PREFIX}{name}"


def is_codex_host() -> bool:
    return os.environ.get("NX_MCP_HOST", "").strip().lower() == CODEX_HOST


#: Wording a Claude host reads and a Codex host cannot act on, in the tool descriptions the server serves: the slash
#: command that starts setup (Codex runs the skill) and the hook the brief tool stands in for (the Codex package has none).
CODEX_TEXT_RULES: tuple[tuple[str, str], ...] = (
    ("/conexus:setup", "the conexus:setup skill"),
    ("SessionStart does not inject", "the session does not load for you"),
)


def codex_text(text: str) -> str:
    """*text* with the wording a Codex host cannot act on replaced (:data:`CODEX_TEXT_RULES`)."""
    for old, new in CODEX_TEXT_RULES:
        text = text.replace(old, new)
    return text


def compact_description(text: str, limit: int = DESCRIPTION_LIMIT) -> str:
    """The first paragraph of *text*, then each following paragraph while the whole stays within *limit*."""
    paragraphs = [p.strip() for p in inspect.cleandoc(text).split("\n\n") if p.strip()]
    if not paragraphs:
        return ""
    first = _shorten(paragraphs[0], limit) if len(paragraphs[0]) > limit else paragraphs[0]
    kept = [first]
    size = len(first)
    for paragraph in paragraphs[1:]:
        if size + 2 + len(paragraph) > limit:
            break
        kept.append(paragraph)
        size += 2 + len(paragraph)
    return "\n\n".join(kept)


def _shorten(text: str, limit: int = ARGUMENT_LIMIT) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    window = text[:limit]
    ends = [m.start() for m in _SENTENCE_END.finditer(window)]
    if ends and ends[-1] >= 12:
        return window[: ends[-1] + 1]
    return window[: window.rfind(" ")].rstrip(",;:") + "..."


#: Schema keywords whose value is data, not schema.
_VERBATIM: frozenset[str] = frozenset({"default", "enum", "const", "examples", "required"})


def _compact(node: Any, shorten: bool) -> Any:
    if isinstance(node, list):
        return [_compact(item, shorten) for item in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key == "title" and isinstance(value, str):
            continue
        if key in _VERBATIM:
            out[key] = value
        elif key == "description" and isinstance(value, str):
            out[key] = _shorten(value) if shorten else value
        elif key in ("properties", "$defs", "definitions") and isinstance(value, dict):
            out[key] = {name: _compact(sub, shorten) for name, sub in value.items()}
        else:
            out[key] = _compact(value, shorten)
    return out


def compact_schema(schema: dict[str, Any], keep: frozenset[str] | None = frozenset()) -> dict[str, Any]:
    """*schema* (a tool's input schema) without the generated ``title`` keys, each argument description shortened.
    The arguments in *keep* (all of them when it is None) keep their whole description. A property that is itself named
    ``title`` or ``description`` is kept: only schema keywords are touched."""
    out = _compact({k: v for k, v in schema.items() if k != "properties"}, True)
    properties = schema.get("properties")
    if isinstance(properties, dict):
        out["properties"] = {name: _compact(sub, shorten=keep is not None and name not in keep)
                             for name, sub in properties.items()}
    return out


def apply_codex_profile(server: Any) -> None:
    """Register thread-only tools on nexus, drop Claude-only tools and compact the specs. Idempotent."""
    manager = server._tool_manager
    if server.name == "nexus" and manager.get_tool("identity_promote") is None:
        from nexus.mcp.thread_identity import identity_promote  # noqa: PLC0415 — only the Codex nexus server

        server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True),
                    structured_output=False)(identity_promote)
    for tool in list(manager.list_tools()):
        if tool.name in DROPPED_TOOLS:
            manager.remove_tool(tool.name)
    for tool in manager.list_tools():
        tool.description = codex_text(compact_description(tool.description or ""))
        tool.parameters = compact_schema(tool.parameters, KEEP_FULL_ARGUMENTS.get(tool.name, frozenset()))
        tool.annotations = codex_annotations(tool.name, tool.annotations)


def apply_if_codex(server: Any) -> bool:
    """Apply the profile when ``NX_MCP_HOST`` names Codex. True when it was applied."""
    if not is_codex_host():
        return False
    apply_codex_profile(server)
    return True
