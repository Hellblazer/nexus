# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The SubagentStart context injector (RDR-215 bead nexus-q02nx.18).

Port of ``conexus/hooks/scripts/subagent-start.sh`` (contract map row 14,
399 lines). Injects storage-tier docs, orchestration directives, and
task/agent-type-scoped guidance into a freshly spawned subagent's initial
context, selectively skipping sections to save tokens for agent types that
do not need them (code-nav, code-review).

**MOVE, DO NOT REWRITE.** The agent-type/task-text classification regexes
and the catalog-awareness regex are carried VERBATIM (see the module
constants below, each extracted programmatically from the script's own
source rather than retyped, so a transcription slip was not available as
a failure mode). Dropping an alternative from one of those alternations
would silently remove guidance from a real dispatch shape.

**It exports/forces ``NX_SESSION_ID`` (nexus-7o1zh), just as the bash
does.** This hook runs detached from any live nx-mcp server, so it cannot
rely on inheriting a session from its environment -- without forcing it
from the payload, every ``nx``/``python3`` subprocess spawned below would
resolve a SIBLING session's machine-wide pointer (or nothing at all).
:func:`_nx_env` is that forcing point, applied uniformly to every
subprocess call this hook makes (git, ``nx catalog links-for-file``,
``nx scratch list``) -- mirroring bash's ``export``, which affects every
child process spawned after it runs, not just the one call it sits
nearest.

**The T2 memory section no longer shells out (RDR-215 bead nexus-b5ugt).**
It used to resolve ``t2_prefix_scan.py`` off ``$CLAUDE_PLUGIN_ROOT`` alone
(with no fallback) and launch it as a ``python3`` subprocess. That path
carried a live defect: ``conexus/.mcp.json`` sets the MCP server's ``env``
block to a LITERAL ``"${CLAUDE_PLUGIN_ROOT}"`` string (Claude Code does
not expand ``${...}`` inside an MCP ``env`` block), so every ``nx-mcp``
process's ``CLAUDE_PLUGIN_ROOT`` was that unexpanded literal and the
subprocess path never resolved -- the "## T2 Memory" section was silently
missing from every dispatched subagent's context. :func:`_t2_memory_section`
now calls :func:`nexus.hooks.t2_prefix_scan.scan` in-process instead; see
that module's docstring for the full port and its one deliberate
behavioural divergence from the plugin-resident mirror it replaces
(still present on disk -- see below -- but no longer on this call path).

The plugin-resident ``conexus/hooks/scripts/t2_prefix_scan.py`` file
itself was NOT deleted by this port, on the stated ground that
``mailbox_drain.py`` and the ``routing/`` guards were still plugin-resident.
nexus-t9klx ported all three, and the file was deleted at nexus-z9cz2.

**``SKIP_T2_SCAN`` is genuinely dead in the bash, and stays dead here.**
The script declares ``SKIP_T2_SCAN=0`` alongside ``SKIP_STORAGE_DOCS`` and
``SKIP_OPERATORS``, gates the T2-memory section on it, but never sets it
to 1 anywhere -- neither classification branch touches it. So the T2 scan
runs for EVERY agent type, including code-nav and code-review dispatches
that skip the storage-tier docs and analytical operators. This port drops
the inert flag rather than carry a variable that can never do anything,
which is a legitimate simplification (observable behaviour is identical:
the T2 scan is unconditional on classification, exactly as today), not a
fix -- flagged here rather than silently normalized away.

**It writes nothing** -- confirmed by inspection, same as the bash: every
branch either returns a string to inject or returns nothing.

**Its entire output is the product.** The bash captures all body stdout
into a tempfile via an fd-3 redirect and an ``EXIT`` trap, then renders one
JSON envelope from it. In Python that machinery collapses to building a
string and returning one :class:`~nexus._hook_runtime._io.HookResult` --
the legitimate simplification the RDR exists for.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from nexus._hook_runtime._io import HookResult, additional_context_utf8
from nexus.hooks import subagent_work
from nexus.hooks.preflight_verb import _project_has_beads, _project_walk
from nexus.hooks.subagent_rules import agent_is_listed as _agent_is_listed

__all__ = ["run"]

# Settings the injected text reads (stdlib only): the guard's mode, the project's preflight command and the extra brief
# questions of the project and the user. ``guard_mode`` tightens (it adds the Git row), so an import failure binds it to
# "strict"; the settings texts only add, so a failure gives none. Each text is printed after its Provenance label
# (RDR-259 Decision 2), which ``provenance_label`` builds, and cleaned by ``clean_text``.
try:
    from nexus.hooks._audience import (
        clean_text as _clean_text,
        guard_mode as _guard_mode,
        project_brief_questions as _project_brief_questions,
        project_text as _project_text,
        provenance_label as _provenance_label,
        user_brief_questions as _user_brief_questions,
    )
except BaseException:  # noqa: BLE001
    def _guard_mode(payload: object, head: bool = False) -> str:
        return "strict"

    def _project_text(payload: object, key: str) -> "str | None":
        return None

    def _project_brief_questions(payload: object) -> "list[str]":
        return []

    def _user_brief_questions(payload: object = None) -> "list[str]":
        return []

    def _provenance_label(key: str, source: str, value: "str | None" = None) -> "str | None":
        return None

    def _clean_text(text: object, limit: int = 60) -> str:
        return ""

#: ``nx agents install`` writes a line like this right after the frontmatter of a user-scope agent it composed from the installed
#: plugins' files, naming them ``sn <v> + conexus <v>``. A conexus agent body is cut to its keep-list (RDR-261 Phase 2) because the
#: protocol block below carries the shared text, so an agent composed from one of those bodies needs the block as much as the plugin
#: agent does. The marker is read, not a name: any agent ``nx agents install`` composes from a conexus body is covered.
_COMPOSED_MARK = "<!-- generated by `nx agents install "
_COMPOSED_FROM_CONEXUS = "+ conexus "
_AGENT_FILE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_COMPOSED_HEAD_BYTES = 8192


def _composed_from_conexus(agent_type: str) -> bool:
    """Whether ``~/.claude/agents/<agent_type>.md`` is an agent ``nx agents install`` composed from a conexus body. False on any
    failure: a type that is no plain file name, no such file, an unreadable one, or no marker line in its first 8 KB."""
    if not _AGENT_FILE_NAME_RE.fullmatch(agent_type):
        return False
    path = os.path.join(os.path.expanduser("~"), ".claude", "agents", f"{agent_type}.md")
    try:
        with open(path, "rb") as handle:
            head = handle.read(_COMPOSED_HEAD_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return False
    return any(
        line.startswith(_COMPOSED_MARK) and _COMPOSED_FROM_CONEXUS in line for line in head.splitlines()
    )


# -- Classification regexes (verbatim; see module docstring) -----------------

#: subagent-start.sh:124
_CODE_NAV_TYPE_RE = re.compile(r"^explore$|codebase-deep-analyzer", re.IGNORECASE)
#: subagent-start.sh:125
_CODE_NAV_TASK_RE = re.compile(
    r"refactor|rename.*symbol|find.*method|type.hierarch|navigate.code", re.IGNORECASE
)
#: subagent-start.sh:129
_CODE_REVIEW_TYPE_RE = re.compile(r"code-review", re.IGNORECASE)
#: subagent-start.sh:130
_CODE_REVIEW_TASK_RE = re.compile(r"code.review|review.code|lint|style.check", re.IGNORECASE)
#: nexus-yjg4v: agent types that change code get the brief check. Keyed on
#: agent_type because a real dispatch carries no task text. Read-only types
#: (explore, reviewers, critics, validators, planners, researchers) do not match.
_IMPLEMENTER_TYPE_RE = re.compile(r"developer|general-purpose|^claude$|debugger", re.IGNORECASE)
#: subagent-start.sh:297
_PHASE_GATE_TASK_RE = re.compile(
    r"close.*phase|phase.*clos|phase.*review|review.*gate|approach.*cross.walk|"
    r"cross.walk.*approach|phase.*close|closeout|rdr.*phase|phase.*rdr|"
    r"silent.scope|scope.reduc",
    re.IGNORECASE,
)
#: subagent-start.sh:365
_CATALOG_TASK_RE = re.compile(
    r"author|cit(e|ation|es|ed)|who wrote|what did.*write|papers? (by|about)|"
    r"provenance|corpus|collection|tumbler|what research|informed by|based on|"
    r"relationship|links? (from|to)|referenc|follow.on|build.on|"
    r"what (implements|supersedes)|link (audit|query|graph)|orphan|catalog|"
    r"rdr.*(close|accept|show|gate|research)|close.*rdr|accept.*rdr|supersed|"
    r"consolidat|tidy|knowledge|research|synthesiz|archive|store_put|store put|"
    r"debug.*finding|root.cause|prevention.pattern|architecture.*map|"
    r"pattern.*catalog|architect.*decision|risk.assess|insight.*developer|"
    r"analysis.*deep|analyz.*codebas",
    re.IGNORECASE,
)
#: subagent-start.sh:180
_FILE_PATH_RE = re.compile(r"(?:src|tests|docs|nx)/[\w/.-]+\.\w+")
#: subagent-start.sh:188
_ARROW_LINE_RE = re.compile(r"^\s+[←→]")

# -- Static injected content (verbatim heredoc bodies) ------------------------
#
# Each constant is the exact bytes `cat <<'TAG' ... TAG` would write: the
# heredoc body plus the one trailing newline the heredoc's own closing line
# consumes. Extracted programmatically from the script source rather than
# retyped -- see the extraction used to derive these in the port's own
# working notes; a byte-for-byte diff against the script is what
# `tests/hooks/test_subagent_start_byte_budget.py` and the retargeted
# `test_subagent_start_hook.py` both exercise.

_RELAY = (
    "\n## Relay Format (Required Fields)\n\n"
    "| Field | Description |\n"
    "|-------|-------------|\n"
    "| Task | 1-2 sentence summary |\n"
    "| Bead | Bead ID with status, a tracking id, or 'none' |\n"
    "| Input Artifacts | nx store, nx memory, nx scratch, files |\n"
    "| Deliverable | What the agent should produce |\n"
    "| Quality Criteria | Checkbox list |\n\n"
    'Relays are constructed by the caller. Subagents output "Recommended Next Step" '
    "blocks for the caller to use.\n"
)

#: RDR-261 Phase 1 Step 3: the text that is the same in every conexus agent body, sent once. It replaces ``_RELAY`` (whose table
#: it contains) for a ``conexus:`` agent type, for a type the project lists in ``subagent_rules_agents`` and for a user-scope agent
#: ``nx agents install`` composed from a conexus body (``_composed_from_conexus``). It carries no Next Step instruction: each agent's
#: target and condition differ, so each body keeps its own.
_PROTOCOL_HEAD = (
    "\n## Agent protocol\n\n"
    "Before substantive work, read the tiers, widest first: T3 `mcp__plugin_conexus_nexus__search` corpus=\"knowledge\" (prior work; code: Read, Grep), T2 "
    "`mcp__plugin_conexus_nexus__memory_search` (this project), T1 `mcp__plugin_conexus_nexus__scratch` with "
    'action="search" (sibling agents in this session may have done the work; not independent reviewers) and '
    "`mcp__plugin_conexus_nexus__answer_plan_search` (saved retrieval plans). These reads are mandatory even when the "
    "answer feels directly available; the only valid skip is structural inapplicability (a tier cannot hold what you need), and a "
    "search with no match still counts as a check. Skip the steps that call nexus tools when those tools are absent, and say so in "
    "your hand-back.\n\n"
    "A dispatch brief (the relay) carries these fields; validate them before you start:\n\n"
    "| Field | Description |\n"
    "|-------|-------------|\n"
    "| Task | 1-2 sentence summary |\n"
    "| Bead | Bead ID with status, a tracking id, or 'none' |\n"
    "| Input Artifacts | nx store, nx memory, nx scratch, files |\n"
    "| Deliverable | What the agent should produce |\n"
    "| Quality Criteria | Checkbox list |\n\n"
    "When a field is missing, recover before you ask: search T3, then T2 memory, then T1 scratch (not an independent reviewer, "
    "as above) for the missing context"
)

#: The one clause only a beads project gets (nexus-y1ijm.2): a user's repository has no beads, and the plugin behaviour leg forbids
#: the word ``bd`` in any hook output outside a project with a ``.beads/`` directory.
_PROTOCOL_BD_STEP = "; then run `bd list --status=in_progress`"

_PROTOCOL_TAIL = (
    ". Then flag the gap in your hand-back and go on "
    "with what you found, naming each assumption.\n\n"
    "Before you return, write back what a later agent needs: T1 `scratch` put for siblings; T2 `memory_put` "
    "only for a record your brief or agent definition requires; T3 `store_put` for validated knowledge other projects can "
    "use. A bug, race or gap noticed in passing is a finding: put it in T1 or your hand-back.\n"
)

#: The block as a project without ``.beads/`` gets it, and as a project with one gets it (``_agent_protocol``).
_AGENT_PROTOCOL = _PROTOCOL_HEAD + _PROTOCOL_TAIL
_AGENT_PROTOCOL_BEADS = _PROTOCOL_HEAD + _PROTOCOL_BD_STEP + _PROTOCOL_TAIL

#: Sam 2026-12-10, RDR facts from T2: agents grepped RDR markdown for status, gate and epic that T2 already holds (449 tool calls
#: touching RDR files against 17 T2 reads in one measured session). The line goes only to a project that has an RDR directory. The
#: titles are the ones ``nx rdr`` writes (``commands/rdr.py``): project ``<repo>_rdr`` with ``<repo>`` the MAIN checkout's directory
#: name, ``<id>`` for status and epic, ``<id>-gate-latest`` for the gate outcome, ``<id>-research-<n>`` for research; the file's
#: frontmatter answers where T2 has no record. ``<main checkout>`` is left for the agent to fill, as the SessionStart bullet leaves it.
_PROTOCOL_RDR_FACTS = (
    "\nRDR facts, `memory_get` in `<main checkout>_rdr`: `<id>` status+epic, `<id>-gate-latest`, `<id>-research-<n>`; "
    "no record: the file's frontmatter; decisions: `search` corpus `rdr`\n"
)


def _project_has_rdr_dir(payload: dict | None) -> bool:
    """True when the payload's project has an RDR directory (``docs/rdr``, or the ``.nexus.yml`` path), found as
    :func:`~nexus.hooks.preflight_verb._project_has_beads` finds ``.beads/``. A project whose directory cannot be read is not shown
    to be an RDR project, so the line stays out. Never raises."""
    try:
        from nexus.hooks.rdr_verb import _rdr_dir  # noqa: PLC0415 — deferred: only this gate pays for the verb's imports

        return _project_walk(payload, lambda here: _rdr_dir(Path(here)).is_dir())
    except Exception:  # noqa: BLE001 — a hook never fails on a gate
        return False


def _agent_protocol(payload: dict, rdr_dir: bool = False) -> str:
    """The protocol block for this dispatch: the ``bd`` recovery step only where the payload's project has a ``.beads/`` directory,
    and the RDR-facts line only where it has an RDR directory (*rdr_dir*, from :func:`_project_has_rdr_dir`).

    The detection is the preflight verb's (``preflight_verb._project_has_beads``, nexus-sby49.4): the payload's cwd or a parent up to
    the repository root, then ``CLAUDE_PROJECT_DIR``. The SessionStart index line's gate also wants ``bd`` on PATH, which would
    drop the step for a beads project whose ``bd`` is not installed; the step is a recovery hint a missing ``bd`` merely fails
    to run, and the behaviour leg's ``plain-beads`` fixture creates the directory alone and hides ``bd`` from PATH.
    """
    protocol = _AGENT_PROTOCOL_BEADS if _project_has_beads(payload) else _AGENT_PROTOCOL
    return protocol + _PROTOCOL_RDR_FACTS if rdr_dir else protocol


#: One constant per row of the Orchestration table, each declared in ``tests/plugin-audience.yaml``. Every reader gets the
#: head, Completion, Inbox and Search scope rows; the Git row goes where the target rule or the full guard runs (``subagent_git`` target or strict).
_ORCH_HEAD = (
    "\n## Orchestration (Required)\n\n"
    "| Directive | Rule |\n"
    "|-----------|------|\n"
)

_ORCH_COMPLETION = (
    "| Completion | Before idling, SubagentHandback full result (success/failure/blocked + live task ids); "
    "plain final text is not delivered. If absent: SendMessage, else final message. |\n"
)

_ORCH_INBOX = (
    "| Inbox | Re-check inbox right before composing any hand-back; newest directive "
    "wins |\n"
)

_ORCH_GIT = (
    "| Git | The primary checkout is read-only for agents: a hook denies non-read git it can see; the "
    "seatbelt list applies. After `cd`, use `&&` or `git -C`. In a worktree "
    "your caller also works in, hand back diffs+paths unless your brief says to commit. |\n"
)

_ORCH_SEARCH_SCOPE = (
    "| Search scope | Search only under the roots your brief names, or your working "
    "directory; never a whole-disk or whole-home search (`find /`, `find ~`, `grep -r /`, "
    "`mdfind`). A file you cannot find: hand back naming it |\n"
)


def _orchestration(payload: dict) -> str:
    """The Orchestration table for this dispatch: the head, Completion, Inbox and Search scope for everyone, and the Git row
    where the project or the user turned the target rule or the full subagent git guard on (``subagent_git`` target or strict)."""
    rows = [_ORCH_HEAD, _ORCH_COMPLETION, _ORCH_INBOX]
    if _guard_mode(payload, head=True) in ("target", "strict"):  # as the guard answers: a repository strict only at HEAD gets the row too
        rows.append(_ORCH_GIT)
    rows.append(_ORCH_SEARCH_SCOPE)
    return "".join(rows)


def _worktree_preflight_row(payload: dict) -> str:
    """The Preflight row: only when the project's settings name a ``preflight`` command, which a worktree agent runs first."""
    command = _project_text(payload, "preflight")
    label = _provenance_label("preflight", "project", command) if command else None
    if not label:
        return ""
    return f"| Preflight | For an isolation:worktree dispatch: {label} |\n"


#: nexus-mtheb: the T1 contract, first in every injection, review and code-nav
#: agents included. Five rounds of T1 design faded because the guidance was
#: buried or pointed elsewhere: this block used to be absent for reviewers, and the
#: only write-back line sent findings to T2 or T3 (survey of 9 sessions,
#: 2026-11-01: 0 T1 writes in ~45 dispatches).
_NX_T1 = (
    "## T1: this session's working layer\n"
    "Your scratch IS your parent session's T1, shared with every sibling agent; the "
    "parent can read it while you run.\n"
    "- If your brief says you are an independent reviewer, read only its T1 ids and search nothing. "
    "Otherwise get the id it names, mcp__plugin_conexus_nexus__scratch"
    '(action="get", entry_id=...), then search T1 for your task.\n'
    "- If no `map` entry is copied below, create one first: file:line sites and key finds. Put what you find under tag "
    "`map`; recheck sites after edits.\n"
    "- Interim findings and working notes go to T1: scratch put, with the tags your "
    'brief names (for example tags="my-task,review-r1") and agent="<your role>".\n'
    "- T2 memory_put only for a record your brief or your agent definition requires "
    "(gate records stay mandatory); never overwrite a T2 record it did not give you. "
    "T3 store_put only for validated, reusable knowledge.\n"
    "T1 survives compaction; a /clear, /resume or fresh restart starts a new scope, "
    "an idle session is swept after 24 h, and flagged entries land in T2 at session end "
    "and on a move to a new id.\n\n"
)

#: The two lines of :data:`_NX_T1` that ask an agent to write to T1. A review role (:func:`nexus.hooks.subagent_stop_t1_nudge.is_review_role`)
#: hands back its report as the record, so its contract leaves them out; it still gets every entry copied for it.
_T1_WRITE_LINE_STARTS = ("- If no `map` entry is copied below", "- Interim findings and working notes")


def _nx_t1(agent_type: str) -> str:
    """The T1 contract for *agent_type*: all of it, or without the write-to-T1 lines for a review role (nexus-k5dzn)."""
    from nexus.hooks.subagent_stop_t1_nudge import is_review_role  # noqa: PLC0415 — stdlib-only module; kept off the import path

    if not is_review_role(agent_type):
        return _NX_T1
    return "".join(ln for ln in _NX_T1.splitlines(keepends=True) if not ln.startswith(_T1_WRITE_LINE_STARTS))


_NX_TIERS = (
    "\n## Nexus storage (call as mcp__plugin_conexus_nexus__<tool>; paged: footer shows "
    "offset=N)\n\n"
    "Read widest -> narrowest BEFORE any work; check before duplicating effort:\n"
    "  T3 search            all sessions/projects   <- check before researching\n"
    "  T2 memory            project-scoped          <- check before project work\n"
    "  T1 scratch           shared with siblings    <- brief's ids, then search; not independent\n"
)

_NX_TOOLS = (
    "\nT1: scratch, scratch_manage\n"
    "T2: memory_get, memory_search, memory_put, memory_delete\n"
)

_NX_T3 = (
    "T3: search (where, cluster_by, topic), query (catalog-aware; follow_links, "
    "depth, subtree),\n"
    "    store_list, store_get, store_put, collection_list\n"
    "Answer plans (T2, retrieval only, never implementation plans): answer_plan_search, answer_plan_save\n"
    "\n"
    "WRITE-BACK when your work produced findings: interim findings to "
    "T1 (scratch put, your brief's tags); the record your brief or agent definition requires to T2; only "
    "validated, reusable knowledge to T3. Your brief comes first: when it says not to use tools, or the "
    "task produced nothing to keep, write nothing.\n"
)

_NX_ANSWER = (
    "\nnx_answer ONLY when the answer must be REDUCED FROM MANY DOCUMENTS (cross-corpus synthesis, "
    "ranking/comparing across documents, RDR research); it takes minutes and can time out at 300s. "
    "File:line or single-fact lookups: search/query (seconds).\n"
)

_NX_AUTOLINK = (
    "\nAUTO-LINK RECIPE (drives store_put -> catalog links):\n"
    "  1. catalog_search your task references -> target tumblers\n"
    '  2. scratch put (tag: "link-context"), JSON content: '
    '{"targets": [{"tumbler": "<tumbler>", "link_type": "relates"}], "source_agent": "<your-role>"} '
    "(any other shape is skipped)\n"
    "  3. store_put -- auto-creates the links\n\n"
    "If a sibling already did 1+2 (link-context in scratch), skip to step 3.\n\n"
    'AGENT TAG: pass agent="<your-role>" to memory_put so nx tier-status slices '
    "writes by agent.\n"
)

_PHASE_GATE = (
    "\n## Phase Boundary Gate (mandatory)\n\n"
    "If your task closes a phase-review bead, walk the `phase-review-gate` "
    "skill's checklist BEFORE close: list every numbered item of the phase in "
    "the RDR, and for each write `Item N = <closing bead id>` or `Item N = none` "
    "with a one-line reason. Do not close while an item has neither. Nothing "
    "enforces this; skipping it is the silent-scope-reduction failure mode"
)
#: How the block ends.
_PHASE_GATE_NEUTRAL = ": a dropped item surfaces phases later.\n"


def _phase_gate(payload: dict) -> str:
    """The Phase Boundary Gate block."""
    return _PHASE_GATE + _PHASE_GATE_NEUTRAL

#: The four questions behind the review fix rounds that opened on a brief that stated WHAT to change and left one of these
#: open; a reviewer then asked it. The development skill's Pre-Dispatch section carries the same list for the brief's author.
#: One constant per question, each declared in ``tests/plugin-audience.yaml``; every implementer dispatch gets them, and
#: a project's ``brief_questions`` setting adds its own. They are numbered when the block is assembled.
_BRIEF_CHECK_HEAD = (
    "\n## Brief check (if you change code)\n\n"
    "Before your first edit, find your brief's answer to each question. Where "
    "it has none or says UNKNOWN, resolve it first (read the code, measure, or "
    "ask the dispatcher) and put the answers at the top of your hand-back. If "
    "you cannot resolve one, stop and report it; do not guess.\n"
)
#: The longest an added question may be (RDR-259 Decision 2); a longer one is already rejected when the file is read.
_BRIEF_QUESTION_BYTES = 160
_BRIEF_Q_CONSUMERS = (
    "Consumers: every caller and consumer of what you change, by name, and "
    "which of them filter, re-rank or page AFTER it.\n"
)
_BRIEF_Q_FINAL_POINT = (
    "Final point: where the output's real final order or display is decided "
    "(after boosts, caps, paging), and that your change acts there.\n"
)
_BRIEF_Q_BOUNDS = (
    "Bounds: which pool, permit, memory or thread limit the change draws on, "
    "and its size against that limit on small and large boxes.\n"
)
_BRIEF_Q_STATE = (
    "State: every cache or shared state you touch, who invalidates it, the "
    "invalidate-vs-in-flight-fill race, the first-write and empty cases, and "
    "the test reset hooks.\n"
)


#: Sam 2026-12-10, RDR facts from T2: the RDR line's cost is taken from the project's added brief questions, the one text a project
#: fills to its cap, so the largest dispatch (every settings key at its cap, beads and RDR directory both present) stays under the
#: 9,900-byte cap (RDR-261: bytes AND characters). The questions a project or the user adds (``MAX_BRIEF_QUESTIONS`` in all, each up to
#: ``_BRIEF_QUESTION_BYTES``) are cut, with the ``...`` mark, to the cap less this share when the line is sent; a question already
#: under the cut reads as written.
_MAX_ADDED_QUESTIONS = 3  # ``_audience.MAX_BRIEF_QUESTIONS``, mirrored (the audience lint admits no other name from that module); a test pins them equal

def _brief_question_bytes(rdr_facts: bool) -> int:
    """The most bytes an added brief question keeps: its cap, less the RDR line's cost shared across the questions when the line is sent."""
    if not rdr_facts:
        return _BRIEF_QUESTION_BYTES
    share = -(-len(_PROTOCOL_RDR_FACTS.encode("utf-8")) // _MAX_ADDED_QUESTIONS)  # ceiling: the questions give back at least the line
    return _BRIEF_QUESTION_BYTES - share


def _brief_check(payload: dict, question_bytes: int = _BRIEF_QUESTION_BYTES) -> str:
    """The brief check for an implementer dispatch: the four generic questions, then the project's own, numbered. An added question
    is cut to *question_bytes* (``_brief_question_bytes``)."""
    questions = [_BRIEF_Q_CONSUMERS, _BRIEF_Q_FINAL_POINT, _BRIEF_Q_BOUNDS, _BRIEF_Q_STATE]
    out = _BRIEF_CHECK_HEAD + "".join(f"{n}. {q}" for n, q in enumerate(questions, 1))
    n = len(questions)
    # The project's questions, then the user's, each list after the label that names its file (Decision 2), numbered on.
    for source, extra in (("project", _project_brief_questions(payload)), ("user", _user_brief_questions(payload))):
        label = _provenance_label("brief_questions", source) if extra else None
        if not label:
            continue
        out += label + "\n"
        for q in extra:
            n += 1
            out += f"{n}. {_clean_text(q, question_bytes)}\n"
    return out

#: GitHub #1656 (2026-11-13): the "Sequential Thinking" section is no longer injected. With it in the hook's
#: output, subagents were stopped by the API's safety classifier ([reasoning_extraction]); on the reporter's machine
#: the same prompt went 0 of 11 blocked with it removed (tool absent), against 4 of 8 with it present.

_OPERATORS = (
    "\n## Analytical operators\n\n"
    "summarize, extract, rank, compare and generate are plan steps inside "
    "nx_answer,\n"
    "not MCP tools; each wraps claude -p (300s default, ~11s minimum per "
    "round trip).\n"
    "For analysis or multi-step retrieval (plan-match gate), call nx_answer.\n"
)

_CATALOG_TOOLS = (
    "\n## Catalog - metadata-first queries (author, corpus, citations, "
    "provenance)\n"
    "(call as mcp__plugin_conexus_nexus-catalog__<tool>)\n\n"
    "  search, show, resolve\n"
    '  links (direction="in"|"out", link_type, depth=2 -> nodes+edges; live docs '
    "only)\n"
    "  link (from_tumbler, to_tumbler, link_type, created_by, spans)\n"
    "  link_query (admin/audit; includes orphans)\n"
)

_CATALOG_LINKING = (
    'Link spans: "chash:<sha256hex>" preferred (content-addressed); ":<start>-<end>" '
    "sub-chunk;\n"
    'fallback "L-L" or "C:S-E" (positional, may go stale). chash via search '
    "chunk_text_hash.\n\n"
    "Link types: cites, implements, supersedes, quotes, relates, comments "
    "(implements-heuristic only on edges older than engine 0.1.57).\n\n"
    "For full plan execution call nx_answer.\n"
)


def _nx_env(session_id: str) -> dict[str, str]:
    """The environment every subprocess this hook spawns needs (nexus-7o1zh).

    Forces ``NX_SESSION_ID`` from the payload, matching the bash's
    unconditional ``export`` -- applied here to every subprocess call
    (git, the T2 scan, ``nx catalog links-for-file``, ``nx scratch list``),
    not only the one nearest the original export site, because bash's
    ``export`` affects every child process spawned afterward regardless of
    which command sits next to it in the file.

    **Deliberately does NOT set ``NX_T1_ALLOW_SHARED_FALLBACK``.**
    The bd-close gate (deleted at cleanup step A2, nexus-0r1uz) set that flag
    for its own T1 reads; this hook does not. ``subagent-start.sh`` forced
    ``NX_SESSION_ID`` (line 71) with no such flag, so an explicit session id
    with no live T1 lease under it can fail loud (``T1ServerNotFoundError``,
    nexus-f7xyq) exactly as it does in the bash today. That is a real,
    pre-existing gap in the script this ports, carried rather than
    silently closed -- see the module docstring's stance on scope.
    """
    env = dict(os.environ)
    if session_id:
        env["NX_SESSION_ID"] = session_id
    return env


def _run_captured(argv: list[str], *, env: dict[str, str], timeout: float) -> str:
    """Run *argv*, returning stdout with trailing newlines stripped.

    Mirrors bash's ``$(... 2>/dev/null)``: a nonzero exit, a timeout, or an
    outright failure to spawn are all indistinguishable from "no output" --
    the bash never inspects an exit code here either, only whether the
    captured text is non-empty.
    """
    from nexus.bounded_subprocess import run_bounded  # noqa: PLC0415 — deferred by this directory's convention only: the module runs inside nx-mcp as an mcp_tool hook, which has already imported structlog, so the deferral saves nothing here (nexus-rcoze review)

    from nexus.util.nx_argv import argv_off_cwd  # noqa: PLC0415 - stdlib-only; kept off the hook's import path

    try:
        # Windows: resolved off the cwd (the project), never a planted git.exe.
        proc = run_bounded(
            argv_off_cwd(argv), timeout=timeout, env=env
        )
    except Exception:  # noqa: BLE001 — carried: a missing/hanging tool is "no output"
        return ""
    return proc.stdout.rstrip("\n")


def _repo_root(env: dict[str, str]) -> str:
    """The MAIN repo root, resolved via ``--git-common-dir``.

    nexus-cnzei.2 (S6): ``--show-toplevel`` resolves to a worktree's OWN
    root for a worktree-isolated dispatch, whose basename is the
    worktree's directory name, not the project's. ``--git-common-dir``
    resolves to the same shared ``.git`` directory from either the primary
    checkout or any linked worktree, so its parent directory names the
    actual project consistently from both -- used for both the T2 scan and
    the Knowledge Map lookup below, one call shared between them (the bash
    calls this twice, once per section, under different variable names;
    same git state either way, so sharing the one call is a legitimate
    simplification, not a behaviour change).
    """
    from nexus.util.nx_argv import which_off_cwd  # noqa: PLC0415 - stdlib-only; kept off the hook's import path

    if which_off_cwd("git") is None:
        return ""
    common_git_dir = _run_captured(
        ["git", "rev-parse", "--git-common-dir"], env=env, timeout=10
    )
    if not common_git_dir:
        return ""
    parent = os.path.dirname(common_git_dir) or "."
    try:
        return os.path.realpath(parent)
    except Exception:  # noqa: BLE001 — carried: an unresolvable path is "no project"
        return ""


def _t2_memory_section(repo_root: str) -> str:
    """The "## T2 Memory" section, or "" (subagent-start.sh:136-162).

    Calls :func:`nexus.hooks.t2_prefix_scan.scan` in-process (RDR-215
    bead nexus-b5ugt) rather than shelling out to the plugin-resident
    ``t2_prefix_scan.py`` -- see the module docstring above for the
    ``CLAUDE_PLUGIN_ROOT`` defect this replaces. The import is deferred so
    ``httpx``/the T2 HTTP client are only paid for when this section
    actually runs.
    """
    if not repo_root:
        return ""
    project = os.path.basename(repo_root)
    if not project:
        return ""
    from nexus.hooks.t2_prefix_scan import scan  # noqa: PLC0415 — deferred: see docstring above

    try:
        t2_out = scan(project)
    except Exception:  # noqa: BLE001 — best-effort context injection; a scan bug must not break the rest of the hook
        return ""
    if not t2_out:
        return ""
    return f"## T2 Memory\n{t2_out}\n\n"


def _extract_file_paths(task_text: str) -> list[str]:
    """The first 5 raw regex matches, deduplicated (subagent-start.sh:176-183).

    Order matches the bash exactly: cap at 5 BEFORE deduplicating via
    ``set()`` -- both here and there, iteration order over the resulting
    set is Python's normal (hash-randomized) set order, so this carries
    the bash's own nondeterminism rather than introducing new.
    """
    paths = _FILE_PATH_RE.findall(task_text)
    return list(set(paths[:5]))


def _linked_rdrs_section(task_text: str, env: dict[str, str]) -> str:
    """The "## Linked RDRs (files in task)" section, or "" (subagent-start.sh:173-199)."""
    if shutil.which("nx") is None:
        return ""
    from nexus.util.nx_argv import nx_argv  # noqa: PLC0415 — stdlib-only; kept off the hook's import path

    file_paths = _extract_file_paths(task_text)
    if not file_paths:
        return ""
    link_chunks: list[str] = []
    for fp in file_paths:
        # --for-model: this text is injected into a subagent's context, so a sensitive peer is withheld whatever
        # the environment marker says (RDR-243 Phase 3 fix r1, nexus-rfvyy.8).
        raw = _run_captured(
            nx_argv("catalog", "links-for-file", "--for-model", fp), env=env, timeout=30
        )
        matched = [ln for ln in raw.splitlines() if _ARROW_LINE_RE.match(ln)]
        if matched:
            link_chunks.append(f"  {fp}:\n" + "\n".join(matched) + "\n")
    link_out = "".join(link_chunks)
    if not link_out:
        return ""
    return "\n## Linked RDRs (files in task)\n" + link_out + "\n"


def _classify(agent_type: str, task_text: str) -> tuple[bool, bool]:
    """(skip_storage_docs, skip_operators) for this dispatch (subagent-start.sh:119-134).

    nexus-cnzei.6: the real SubagentStart payload carries ``agent_type``
    and never ``task``/``prompt``, so the ``agent_type`` arms are what
    actually fire in production; the ``task_text`` arms are a fallback
    that stays live only for a caller that does supply those fields (tests,
    and any future dispatcher that starts to).
    """
    if _CODE_NAV_TYPE_RE.search(agent_type) or _CODE_NAV_TASK_RE.search(task_text):
        return True, True
    if _CODE_REVIEW_TYPE_RE.search(agent_type) or _CODE_REVIEW_TASK_RE.search(task_text):
        return True, True
    return False, False


def _config_dir() -> str:
    """``nexus.config.nexus_config_dir``: NEXUS_CONFIG_DIR when set, else
    ``~/.config/nexus``. Read inline to keep this module import-light; the
    Knowledge Map cache and the catalog live under it (nexus-3fme8)."""
    return os.environ.get("NEXUS_CONFIG_DIR", "").strip() or os.path.join(
        os.path.expanduser("~"), ".config", "nexus"
    )


def _knowledge_map_section(repo_root: str) -> str:
    """The L1 Knowledge Map cache dump, or "" (subagent-start.sh:306-336)."""
    if not repo_root:
        return ""
    context_dir = os.path.join(_config_dir(), "context")
    repo_hash = hashlib.sha1(repo_root.encode()).hexdigest()[:8]  # noqa: S324 — cache key, not security
    repo_name = os.path.basename(repo_root)
    context_file = os.path.join(context_dir, f"{repo_name}-{repo_hash}.txt")
    if not os.path.isfile(context_file):
        return ""
    try:
        # nexus.context writes UTF-8; the locale default is cp1252 on Windows,
        # where a non-ASCII label raised here and dropped the map (nexus-3fme8).
        content = Path(context_file).read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001 — carried: an unreadable cache file is "no map"
        return ""
    return "\n" + content


#: The most entry lines the T1 index shows; the rest are counted.
_T1_INDEX_MAX: int = 8

#: Longest index line in UTF-8 bytes, id and tags included. Tags are free-length,
#: so without a clamp the section has no byte bound (8 lines x 100 B is its worst
#: case). Bytes, not characters, because the budget tests count bytes and a
#: non-ASCII tag is up to 4 B a character.
_T1_INDEX_LINE_MAX: int = 100

#: The T1 entries a brief names, and the entries tagged ``map``, are copied into the injection (nexus-k5dzn): at most this
#: many entries, at most this many content bytes in all, and a seconds bound on the reads, which run side by side.
#: The first entry the brief names (usually the design of record) keeps its full size up to the total; the others, smallest
#: first, share what is left evenly, so a short entry keeps all of itself and a long one is cut to its share.
_T1_NAMED_MAX_ENTRIES: int = 6
_T1_NAMED_TOTAL_BYTES: int = 6144
_T1_NAMED_READ_TIMEOUT_S: float = 4.0

#: Bytes read from the head of the agent's transcript to find its brief (the first user entry is the brief).
_BRIEF_READ_BYTES: int = 262_144
_BRIEF_ENTRY_LINES: int = 5

_T1_NAMED_HEADING = (
    "\n## T1 entries your brief names, and `map` entries (copied here, at most 6 KB in all; do not get a copied one again, "
    "get the id of a cut one for the rest)\n"
)

_MAP_TAG = "map"
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")
_HEX_TOKEN = re.compile(r"\b[0-9a-f]{6,8}\b")
_INDEX_ID = re.compile(r"\[([0-9a-f]+)\]")


def _clamp_index_line(line: str) -> str:
    raw = line.encode("utf-8")
    if len(raw) <= _T1_INDEX_LINE_MAX:
        return line
    ellipsis = "…".encode("utf-8")
    return (raw[: _T1_INDEX_LINE_MAX - len(ellipsis)] + ellipsis).decode("utf-8", errors="ignore")


def _index_tags(line: str) -> list[str]:
    """The tags of a ``nx scratch list`` entry line, ``[id] tag,tag  flagged=False``."""
    head = line.split("  flagged=", 1)[0]
    return head.split("] ", 1)[1].split(",") if "] " in head else []


def _agent_transcript(session_id: str, agent_id: str) -> Path | None:
    """The agent's own transcript, ``<projects>/<project>/<session>/subagents/agent-<id>.jsonl``, or ``None``.

    The SubagentStart payload carries no brief text, but the harness has written the brief as the first entry of this file by
    the time the hook runs. Both ids go into a glob, so each must be a plain token. A home directory or a glob that fails
    is no transcript: the injection then carries the ids only, never nothing."""
    if not (_SAFE_ID.match(session_id) and _SAFE_ID.match(agent_id)):
        return None
    try:
        config = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
        base = Path(config) if config else Path.home() / ".claude"
        for found in (base / "projects").glob(f"*/{session_id}/subagents/agent-{agent_id}.jsonl"):
            return found
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def _entry_text(entry: object) -> str:
    message = entry.get("message") if isinstance(entry, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b["text"] for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def _transcript_brief(session_id: str, agent_id: str) -> str:
    """The first user entry of the agent's transcript, or "" when it cannot be read."""
    path = _agent_transcript(session_id, agent_id)
    if path is None:
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            head = fh.read(_BRIEF_READ_BYTES)
    except OSError:
        return ""
    for line in head.split("\n")[:_BRIEF_ENTRY_LINES]:
        if not line.startswith("{"):
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("type") == "user":
            return _entry_text(entry)
    return ""


def _named_ids(brief: str, listed: list[str]) -> list[str]:
    """Entry ids from *listed* that *brief* names, in the brief's order, each once.

    A token of 6-8 hex characters with a digit in it names the one entry whose id starts with it; a token that starts two
    entries, or none, names nothing. Matching against the listed ids is what keeps a hex-looking word or a commit sha from
    being fetched. A brief that names an id in order to say "do not read it" still gets it copied: the hook reads ids, not
    sentences."""
    named: list[str] = []
    for token in _HEX_TOKEN.findall(brief):
        if not any(c.isdigit() for c in token):
            continue
        hits = [i for i in listed if i.startswith(token)]
        if len(hits) == 1 and hits[0] not in named:
            named.append(hits[0])
    return named


def _allocate(sizes: list[int], total: int, *, first_full: bool) -> list[int]:
    """Bytes of each entry to keep, within *total*.

    With *first_full* the first entry keeps its whole size (up to *total*) before anything else is shared. The rest, smallest
    first, each take an even share of what is left, or all of themselves when shorter than that share."""
    keep = [0] * len(sizes)
    left = total
    rest = list(range(len(sizes)))
    if first_full and sizes:
        keep[0] = min(sizes[0], left)
        left -= keep[0]
        rest = rest[1:]
    rest.sort(key=lambda i: sizes[i])
    for pos, i in enumerate(rest):
        keep[i] = min(sizes[i], left // (len(rest) - pos))
        left -= keep[i]
    return keep


def _cut(text: str, limit: int) -> str:
    return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


def _t1_list_lines(env: dict[str, str]) -> list[str]:
    """The ``[id] tags  flagged=...`` lines of ``nx scratch list``, unclamped, or [] when there are none."""
    if shutil.which("nx") is None:
        return []
    from nexus.util.nx_argv import nx_argv  # noqa: PLC0415 — stdlib-only; kept off the hook's import path

    t1_entries = _run_captured(nx_argv("scratch", "list"), env=env, timeout=30)
    if not t1_entries or t1_entries == "No scratch entries.":
        return []
    # split("\n"), not splitlines(): splitlines() also breaks on \r, \x0b, \x0c,
    # \x1c-\x1e, \x85 and U+2028/9, so a content line holding one of them followed
    # by "[" would surface as an index line and leak the contents this section
    # exists to keep out.
    return [ln.rstrip("\r") for ln in t1_entries.split("\n") if ln.startswith("[")]


def _t1_copied_section(env: dict[str, str], lines: list[str], data: dict) -> str:
    """The "## T1 entries your brief names" section, or "": the content of the listed entries the brief names, then those
    tagged ``map``, under one byte cap.

    nexus-k5dzn: briefs that named a T1 id fell from 61% to 6-16% in six weeks and agents spent about 2,000 ``get`` calls on
    what a brief pointed at, so the hook delivers the named entries; a ``map`` entry (the file:line sites an earlier agent
    found) is delivered whether the brief names it or not. The index stays ids and tags only: any other entry is never
    copied (nexus-mtheb; an independent reviewer reads only the ids it is given). An entry whose read fails or times out is
    listed as not copied, never dropped without a word. Any failure here leaves the injection with its index and nothing
    copied."""
    try:
        return _copied_section(env, lines, data)
    except Exception:  # noqa: BLE001 — carried: the copy is an addition; a failure must not cost the rest of the injection
        return ""


def _copied_section(env: dict[str, str], lines: list[str], data: dict) -> str:
    listed = [m.group(1) for ln in lines if (m := _INDEX_ID.match(ln))]
    if not listed:
        return ""
    brief = " ".join([str(data.get("task") or ""), str(data.get("prompt") or "")])
    brief += " " + _transcript_brief(str(data.get("session_id") or ""), str(data.get("agent_id") or ""))
    named = _named_ids(brief, listed)
    # ``nx scratch list`` is newest first (ts desc), so the entry cap keeps the latest map entries.
    maps = [i for i, ln in zip(listed, lines) if _MAP_TAG in _index_tags(ln) and i not in named]
    wanted = named + maps
    if not wanted:
        return ""
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415 — only a dispatch that copies an entry pays for it
    from nexus.util.nx_argv import nx_argv  # noqa: PLC0415 — stdlib-only; kept off the hook's import path

    read, over = wanted[:_T1_NAMED_MAX_ENTRIES], wanted[_T1_NAMED_MAX_ENTRIES:]
    with ThreadPoolExecutor(max_workers=len(read)) as pool:
        bodies = list(pool.map(
            lambda i: _run_captured(nx_argv("scratch", "get", i), env=env, timeout=_T1_NAMED_READ_TIMEOUT_S), read,
        ))
    got = [(i, b.rstrip("\n")) for i, b in zip(read, bodies) if b.strip()]
    missed = [i for i, b in zip(read, bodies) if not b.strip()]
    keep = _allocate([len(b.encode("utf-8")) for _, b in got], _T1_NAMED_TOTAL_BYTES, first_full=bool(got and named and got[0][0] == named[0]))
    tags_of = {m.group(1): ln for ln in lines if (m := _INDEX_ID.match(ln))}
    out = [_T1_NAMED_HEADING]
    for (entry_id, body), n in zip(got, keep):
        if n == 0:
            missed.append(entry_id)
            continue
        out.append(_clamp_index_line(tags_of[entry_id]).split("  flagged=")[0] + "\n" + _cut(body, n) + "\n")
        if len(body.encode("utf-8")) > n:
            out.append(f"... (cut; scratch get {entry_id} for the rest)\n")
    out += [f"[{i}] not copied, get it\n" for i in missed + over]
    if len(out) == 1:
        return ""
    return "".join(out) + "\n"


def _t1_scratch_section(env: dict[str, str], lines: list[str]) -> str:
    """The "## T1 index" section, or "" (subagent-start.sh:390-399).

    nexus-mtheb: ids and tags only, never contents. The section used to dump
    every entry's first 120 characters into every subagent, which is noise
    once T1 is in use and breaks independent review: a fix-check critic briefed
    to read no sibling findings was handed them anyway. An agent reads the
    entries its brief names, by id or tag, then searches T1 for its task, unless its brief says it is an independent reviewer, who
    reads only the ids named and searches nothing. The entries copied into the injection come from
    :func:`_t1_copied_section`, right after the T1 contract; naming (or the ``map`` tag) is the one thing that lets content
    through.
    """
    index = [_clamp_index_line(ln) for ln in lines]
    if not index:
        return ""
    shown = index[:_T1_INDEX_MAX]
    more = len(index) - len(shown)
    body = "\n".join(shown) + (f"\n... ({more} more)" if more else "")
    return (
        "\n## T1 index (ids and tags; search T1 unless an independent reviewer)\n"
        f"{body}\n\n"
    )


def run(payload: dict | None) -> HookResult:
    """Build the SubagentStart ``additionalContext`` injection."""
    data = payload or {}
    session_id = str(data.get("session_id") or "")
    task_text = " ".join([str(data.get("task", "")), str(data.get("prompt", ""))]).lower()
    agent_id = str(data.get("agent_id") or "")
    agent_type = str(data.get("agent_type") or "")

    try:
        subagent_work.register_start(data)   # RDR-253 Step 6: the dispatch is work its identity owns; never blocks it
    except Exception:  # noqa: BLE001 — a label never blocks a dispatch
        pass

    env = _nx_env(session_id)
    repo_root = _repo_root(env)

    parts: list[str] = []

    # nexus-mtheb: first, and for every agent type (reviewers included). A real
    # payload always carries agent_id, so the claimant line goes AFTER the
    # contract or it would open the injection instead.
    parts.append(_nx_t1(agent_type))

    if agent_id:
        parts.append(f"Claimant id: {agent_id} — mailbox: mailbox/{agent_id}\n")

    # nexus-k5dzn: the entries the brief names, and the `map` entries, come next, before the long blocks below, so a
    # truncation of the injection cuts its tail and never the entries.
    t1_lines = _t1_list_lines(env)
    parts.append(_t1_copied_section(env, t1_lines, data))

    parts.append(_t2_memory_section(repo_root))
    parts.append(_linked_rdrs_section(task_text, env))

    protocol = agent_type.startswith("conexus:") or _agent_is_listed(data) or _composed_from_conexus(agent_type)
    rdr_facts = protocol and _project_has_rdr_dir(data)  # the line rides the protocol block, so a relay dispatch has none
    parts.append(_agent_protocol(data, rdr_facts) if protocol else _RELAY)
    parts.append(_orchestration(data))
    parts.append(_worktree_preflight_row(data))

    skip_storage_docs, skip_operators = _classify(agent_type, task_text)

    if not skip_storage_docs:
        parts.append(_NX_TIERS)
        parts.append(_NX_TOOLS)
        parts.append(_NX_T3)
        parts.append(_NX_ANSWER)
        parts.append(_NX_AUTOLINK)
        if _PHASE_GATE_TASK_RE.search(task_text):
            parts.append(_phase_gate(data))
        parts.append(_knowledge_map_section(repo_root))

    if _IMPLEMENTER_TYPE_RE.search(agent_type):
        parts.append(_brief_check(data, _brief_question_bytes(rdr_facts)))

    if not skip_operators:
        parts.append(_OPERATORS)

    if _CATALOG_TASK_RE.search(task_text):
        catalog_path = os.environ.get("NEXUS_CATALOG_PATH") or os.path.join(_config_dir(), "catalog")
        if os.path.isdir(os.path.join(catalog_path, ".git")) and os.path.isfile(
            os.path.join(catalog_path, "documents.jsonl")
        ):
            parts.append(_CATALOG_TOOLS)
            parts.append(_CATALOG_LINKING)

    parts.append(_t1_scratch_section(env, t1_lines))

    body = "".join(parts)
    return HookResult(stdout=additional_context_utf8("SubagentStart", body))
