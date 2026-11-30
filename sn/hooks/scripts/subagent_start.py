# SPDX-License-Identifier: AGPL-3.0-or-later
"""sn SubagentStart hook — inject Serena + Context7 guidance into every subagent.

Carries the body of the deleted ``mcp-inject.sh`` (RDR-215 bead
nexus-q02nx.23). What it emits, and why, is unchanged; what went away is
the bash plumbing that got it there.

DELIVERY CONTRACT (Claude Code SubagentStart): the documented JSON envelope
``{"hookSpecificOutput": {"hookEventName": "SubagentStart",
"additionalContext": "<text>"}}``. Plain stdout was the prior shape and once
worked, but the envelope makes the emit intent unambiguous, so a Claude Code
change that tightens parsing will not silently drop the content. The conexus
plugin migrated to it on 2026-05-05 (commit 68854ca); sn missed that
migration and caught up at nexus-t5q2.

The bash built that envelope by redirecting the body's stdout into a
``mktemp`` buffer and wrapping it from an ``EXIT`` trap, so the body could
stay plain ``cat`` calls. That idiom had a real failure mode — when
``mktemp`` failed, the capture no-opped and the sections went to stdout
UNWRAPPED, which is precisely the silent-drop shape the envelope exists to
prevent. Accumulating strings and dumping once removes it: there is no
half-wrapped state to reach.

Section bodies still live in sibling ``.md`` files rather than inline. They
were moved out of heredocs because bash 5.3 feeds a heredoc through an
anonymous pipe that macOS degrades to 512 bytes under memory pressure,
deadlocking any larger body (``tests/hooks/test_heredoc_pipe_budget.py``).
That reason is gone here, but the files are, and the markdown stays
editable as markdown.

Both sections go to every subagent (nexus-jbt5x), except an agent whose
frontmatter denies the server the section is about (nexus-j6un5.5): telling
an agent to ToolSearch a server it cannot call costs it a turn. The denial
sets below are kept equal to ``conexus/agents/*.md`` by
``tests/test_sn_plugin.py::TestDeniedServersGetNoSection``; this hook cannot
read another plugin's frontmatter at run time. Any other agent type that is a
plain file name is looked up as ``.claude/agents/<type>.md`` in the closest directory, walking up
from the payload cwd to the first ``.git``, that holds it; then under ``CLAUDE_PROJECT_DIR``; then
under ``CLAUDE_CONFIG_DIR`` or ``~/.claude`` (nexus-y1ijm.4). Its own ``disallowedTools`` decides the
same way; the plugin names no project's agents. A failure to derive falls back to the sets.

What the lookup does not do, kept on purpose: Claude Code identifies an agent by its frontmatter
``name`` and scans the agents folders recursively, while this hook matches by file stem only (and
checks that the file's ``name`` equals the type); definitions from managed settings or ``--agents``
are not seen. Each of those gaps ends in the full injection for that agent, or at worst drops
advisory text from an agent that could have used it. A ``tools:`` allowlist is not read either.

The former task-text heuristic skipped Serena for any prompt containing "investigate", "audit",
"package", "dependency" or "migrate", which is most debugger and developer
briefs; that was guessing, this is the agent's own declaration.

The only branch is on the caller's cwd (nexus-ftpk3): a subagent dispatched
with ``isolation: "worktree"`` runs in a LINKED git worktree, and Serena's
shared server would write its edits into the primary checkout
(``worktree_guard.py`` has the history). Such an agent gets the worktree
section FIRST, so the routing table's "prefer Serena for edits" is already
overridden when it is read. Detection is delegated to ``worktree_guard.py``
so this hook and the PreToolUse guard cannot disagree on what a worktree is.

Stdlib only: hooks run under system python with no conexus installed.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import stat
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _hook_boundary  # noqa: E402 — bundled sibling, resolved by the path insert above

try:  # noqa: E402 — see _in_worktree; an unimportable guard costs the section, not the envelope
    from worktree_guard import cwd_from_payload, is_linked_worktree
except Exception:  # noqa: BLE001 — including SyntaxError, which is not an ImportError
    cwd_from_payload = is_linked_worktree = None

_HERE = pathlib.Path(__file__).resolve().parent

WORKTREE_SECTION = "worktree-section.md"
SERENA_SECTION = "serena-section.md"
CONTEXT7_SECTION = "context7-section.md"

#: Agent types whose frontmatter denies the shared Serena server / Context7.
SERENA_DENIED: frozenset[str] = frozenset({
    "conexus:architect-planner", "conexus:code-review-expert",
    "conexus:codebase-deep-analyzer", "conexus:debugger", "conexus:deep-analyst",
    "conexus:deep-research-synthesizer", "conexus:developer",
    "conexus:strategic-planner", "conexus:substantive-critic",
    "conexus:test-validator",
})
CONTEXT7_DENIED: frozenset[str] = frozenset({
    "conexus:codebase-deep-analyzer", "conexus:strategic-planner",
    "conexus:test-validator",
})


#: Servers whose denial in an agent's own frontmatter removes the matching section. A server-level
#: entry (``mcp__plugin_sn_serena`` or ``mcp__plugin_sn_serena__*``) denies it; one tool of the server
#: does not, since the agent can still call the rest.
SERENA_SERVER = "mcp__plugin_sn_serena"
CONTEXT7_SERVER = "mcp__plugin_sn_context7"

#: A dispatched type that may be looked up as a file: a plain name, no ':' (the ``conexus:`` types
#: belong to the sets), no '/', no leading '.', so it can never leave the agents directory.
_PLAIN_TYPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")

#: Windows device names; ``con.md`` opens the console there, so such a type is never looked up.
_RESERVED_NAMES = frozenset({"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))})

#: The most of an agent file read; a frontmatter that does not close inside it is not derived.
_FRONTMATTER_BYTES = 8192
_MAX_WALK = 16


class _NotDerived(Exception):
    """The agent file exists but its denials cannot be read; the fixed sets decide."""


def _read_head(path: pathlib.Path) -> str | None:
    """The first bytes of a regular file, or None when there is no such file.

    Non-blocking open so a FIFO in the file's place cannot stall the hook; anything that is not a
    regular file after the open, and any other OS error, means "not derived". A symlink to a regular
    file is read (dotfile managers link agents).
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise _NotDerived(str(exc)) from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise _NotDerived("not a regular file")
        return os.read(fd, _FRONTMATTER_BYTES).decode("utf-8-sig", errors="replace")
    except OSError as exc:
        raise _NotDerived(str(exc)) from exc
    finally:
        os.close(fd)


def _unquote(item: str) -> str:
    item = item.strip()
    if len(item) >= 2 and item[0] == item[-1] and item[0] in "\"'":
        item = item[1:-1].strip()
    return item


def _items(text: str) -> list[str]:
    return [x for x in (_unquote(p) for p in text.split(",")) if x]


def _frontmatter(head: str) -> dict[str, list[str] | str]:
    """``name`` and ``disallowedTools`` from a YAML frontmatter, as far as these two keys go.

    Not a YAML parser: the plugin is stdlib only. It reads the top-level ``key: value`` lines of the
    block between the first two ``---`` lines, skipping comments, and takes ``disallowedTools`` as an
    inline list, a comma-separated string or a block list. Anything it does not recognise raises
    ``_NotDerived``.
    """
    lines = head.splitlines()
    if not lines or lines[0].strip() != "---":
        raise _NotDerived("no frontmatter")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise _NotDerived("frontmatter does not close") from None
    out: dict[str, list[str] | str] = {}
    i = 1
    while i < end:
        line = lines[i]
        i += 1
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not sep or line[:1] in (" ", "\t", "#", "-") or key not in ("name", "disallowedTools"):
            continue
        if key == "name":
            out.setdefault("name", _unquote(value))
        elif key in out:
            continue
        elif value.startswith("["):
            if not value.endswith("]"):
                raise _NotDerived("unclosed list")
            out[key] = _items(value[1:-1])
        elif value.startswith("{"):
            raise _NotDerived("a mapping is not a tool list")
        elif value:
            out[key] = _items(_unquote(value))
        else:
            block: list[str] = []
            while i < end and lines[i].lstrip().startswith("-") and lines[i][:1] in (" ", "\t", "-"):
                block.append(_unquote(lines[i].lstrip()[1:]))
                i += 1
            out[key] = [x for x in block if x]
    return out


def _denies(tools: list[str], server: str) -> bool:
    return server in tools or server + "__*" in tools


def _candidate_files(agent: str, cwd: str) -> list[pathlib.Path]:
    """Where Claude Code looks for an agent file, project scope before user scope."""
    name = agent + ".md"
    dirs: list[pathlib.Path] = []
    if cwd:
        here = pathlib.Path(cwd)
        for d in (here, *here.parents)[:_MAX_WALK]:
            dirs.append(d)
            if (d / ".git").exists():
                break
    project = os.environ.get("CLAUDE_PROJECT_DIR", "")
    if project and pathlib.Path(project) not in dirs:
        dirs.append(pathlib.Path(project))
    files = [d / ".claude" / "agents" / name for d in dirs]
    config = os.environ.get("CLAUDE_CONFIG_DIR", "")
    files.append((pathlib.Path(config) if config else pathlib.Path.home() / ".claude") / "agents" / name)
    return files


def _derived_denials(agent: str, cwd: str) -> tuple[bool, bool] | None:
    """(denies Serena, denies Context7) from the agent's own file, or None when not derivable.

    The first file that exists decides, so a project file that cannot be read does not fall through
    to the user's copy of the same name, which Claude Code would not run.
    """
    if not _PLAIN_TYPE.fullmatch(agent) or agent.lower() in _RESERVED_NAMES:
        return None
    try:
        for path in _candidate_files(agent, cwd):
            head = _read_head(path)
            if head is None:
                continue
            fm = _frontmatter(head)
            if fm.get("name") != agent:
                raise _NotDerived("name does not match the file")
            tools = fm.get("disallowedTools", [])
            if not isinstance(tools, list):
                raise _NotDerived("disallowedTools is not a list")
            return _denies(tools, SERENA_SERVER), _denies(tools, CONTEXT7_SERVER)
    except Exception as exc:  # noqa: BLE001 — any failure to derive falls back to the fixed sets, never to an error
        if sys.stderr is not None:  # print(file=None) would write to stdout, the delivery channel
            print(f"[sn-subagent-start] denials not derived for {agent}: {exc}", file=sys.stderr)  # noqa: T201 — stderr is this hook's only diagnostic surface
    return None


def _cwd(payload: str) -> str:
    """The payload's ``cwd``, or '' when it cannot be read."""
    try:
        value = json.loads(payload).get("cwd", "")
    except Exception:  # noqa: BLE001 — an unreadable payload has no cwd
        return ""
    return value if isinstance(value, str) else ""


def _section(name: str) -> str:
    """A section file's text, or '' if it cannot be read.

    Per-file rather than one boundary around the whole build, because the
    bash was per-file too: each section was its own ``cat``, so a missing
    one lost that section and the rest still reached the subagent. A single
    outer boundary would turn one unreadable file into an empty envelope.
    """
    try:
        return (_HERE / name).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"[sn-subagent-start] section unavailable: {name}: {exc}", file=sys.stderr)  # noqa: T201 — stderr is this hook's only diagnostic surface
        return ""


def _in_worktree(payload: str) -> bool:
    """Whether the payload's ``cwd`` is a linked worktree; False if undecidable.

    The bash ran this detection through ``python3 ... 2>/dev/null`` and read
    an empty result as "not a worktree", so a detection failure degraded to
    the common case rather than losing the injection. Preserved deliberately:
    without this, a raising detector would reach the outer boundary and the
    subagent would get no sections at all.

    The IMPORT is guarded for the same reason and it is a separate case: the
    bash ran the detector in its own subprocess, so nothing it could do —
    not a syntax error, not a missing file — reached the ``cat`` calls that
    followed. Importing it at module scope put it ahead of the boundary, and
    a broken sibling took the whole envelope rather than one section.
    Measured: the bash exited 0 with both universal sections; the first
    version of this port exited 1 with empty stdout.

    ``auto_approve_sn_mcp.py`` imports the same module and deliberately does
    NOT do this. Its dependency is the guard itself — degrading there would
    approve a Serena write from a worktree, which is the incident
    ``worktree_guard.py`` exists to prevent, so failing is correct. Here the
    dependency is one advisory section and the enforcement lives there, so
    degrading costs a warning rather than removing a guard.
    """
    if is_linked_worktree is None or cwd_from_payload is None:
        print("[sn-subagent-start] worktree_guard unavailable; assuming not a worktree", file=sys.stderr)  # noqa: T201 — stderr is this hook's only diagnostic surface
        return False
    try:
        return is_linked_worktree(cwd_from_payload(payload))
    except Exception as exc:  # noqa: BLE001 — matches the bash's 2>/dev/null degrade-to-false
        print(f"[sn-subagent-start] worktree detection failed: {exc}", file=sys.stderr)  # noqa: T201 — stderr is this hook's only diagnostic surface
        return False


def _agent_type(payload: str) -> str:
    """The payload's ``agent_type``, or '' when it cannot be read (both sections then go)."""
    try:
        value = json.loads(payload).get("agent_type")
    except Exception:  # noqa: BLE001 — an unreadable payload degrades to the full injection
        return ""
    return value if isinstance(value, str) else ""


def build(payload: str) -> str:
    """The ``additionalContext`` body for a dispatch carrying *payload*."""
    agent = _agent_type(payload)
    derived = _derived_denials(agent, _cwd(payload)) if agent else None
    no_serena = agent in SERENA_DENIED or bool(derived and derived[0])
    no_context7 = agent in CONTEXT7_DENIED or bool(derived and derived[1])
    parts = []
    if _in_worktree(payload):
        parts.append(_section(WORKTREE_SECTION))
    if not no_serena:
        parts.append(_section(SERENA_SECTION))
    if not no_context7:
        parts.append(_section(CONTEXT7_SECTION))
    return "".join(parts)


def main() -> int:
    payload = sys.stdin.read()
    envelope = {
        "hookSpecificOutput": {
            "hookEventName": "SubagentStart",
            "additionalContext": build(payload),
        },
    }
    print(json.dumps(envelope))  # noqa: T201 — stdout IS this hook's delivery channel
    return 0


if __name__ == "__main__":
    sys.exit(_hook_boundary.guard(main, "sn-subagent-start"))
