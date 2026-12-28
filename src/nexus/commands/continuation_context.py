# SPDX-License-Identifier: AGPL-3.0-or-later
"""What ``nx command-context continuation`` prints: the working-state helpers and the command body.

Split out of :mod:`nexus.commands.command_context` (size cap, nexus-od6ju.2). The click command stays on the
``command_context`` group. git, gh, nx and bd run through that module's ``_check_output`` and ``_run_bd``, so there is one
subprocess funnel for every preamble and one seam for a test to stub.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from nexus.commands import command_context
from nexus.util.nx_argv import argv_off_cwd, nx_argv


# ---------------------------------------------------------------------------
# Helpers (the handoff's target file: continuation_target.py)
# ---------------------------------------------------------------------------


def _git_working_state(cwd: Path) -> list[str]:
    """Return working-state bullet lines for the continuation block.

    Emits cwd, and -- when inside a git repo -- branch, HEAD, upstream, and
    ahead/behind counts.  Degrades gracefully when git is absent or cwd is
    not a repo.

    Args:
        cwd: The working directory to probe.

    Returns:
        List of markdown bullet lines for the ``## Working state`` section.
    """
    lines: list[str] = [f"- **cwd:** `{cwd}`"]
    # Check if git repo
    try:
        command_context._check_output(
            argv_off_cwd(["git", "-C", str(cwd), "rev-parse", "--git-dir"]),
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        lines.append("- **branch:** (not a git repo)")
        return lines

    # Branch
    try:
        branch = command_context._check_output(
            argv_off_cwd(["git", "-C", str(cwd), "branch", "--show-current"]),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        branch = "(unknown)"
    lines.append(f"- **branch:** `{branch}`")

    # HEAD
    try:
        head = command_context._check_output(
            argv_off_cwd(["git", "-C", str(cwd), "log", "--oneline", "-1"]),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        lines.append(f"- **HEAD:** `{head}`")
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        lines.append("- **HEAD:** (no commits)")

    # Upstream
    try:
        upstream = command_context._check_output(
            argv_off_cwd(["git", "-C", str(cwd), "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        upstream = "(no upstream)"
    lines.append(f"- **upstream:** {upstream}")

    # Ahead / behind
    try:
        ahead = command_context._check_output(
            argv_off_cwd(["git", "-C", str(cwd), "rev-list", "--count", "@{u}..HEAD"]),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        behind = command_context._check_output(
            argv_off_cwd(["git", "-C", str(cwd), "rev-list", "--count", "HEAD..@{u}"]),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        lines.append(f"- **ahead/behind:** {ahead} / {behind}")
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        lines.append("- **ahead/behind:** ? / ?")

    return lines


def _git_uncommitted_block(cwd: Path) -> list[str]:
    """Return the ### Uncommitted block lines (git status --short, head 20).

    Args:
        cwd: The working directory to probe.

    Returns:
        List starting with ``"### Uncommitted"`` followed by status lines or
        a fallback.
    """
    header = "### Uncommitted"
    try:
        output = command_context._check_output(
            argv_off_cwd(["git", "-C", str(cwd), "status", "--short"]),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        lines = output.splitlines()[:20] if output else []
        return [header] + lines if lines else [header, "(clean)"]
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return [header, "(no git status)"]


def _git_recent_commits_block(cwd: Path) -> list[str]:
    """Return the ### Recent commits block lines (git log --oneline -10).

    Args:
        cwd: The working directory to probe.

    Returns:
        List starting with ``"### Recent commits (last 10 on this branch)"``
        followed by commit lines or a fallback.
    """
    header = "### Recent commits (last 10 on this branch)"
    try:
        output = command_context._check_output(
            argv_off_cwd(["git", "-C", str(cwd), "log", "--oneline", "-10"]),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        lines = output.splitlines() if output else []
        return [header] + lines if lines else [header, "(no log)"]
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return [header, "(no log)"]


def _git_open_prs_block(cwd: Path, branch: str) -> list[str]:
    """Return open-PR lines for *branch* via ``gh pr list``.

    Falls back to ``(gh not installed)`` when gh is absent.

    Args:
        cwd: Working directory for the gh subprocess.
        branch: Branch name to query.

    Returns:
        List starting with ``"### Open PRs from this branch"``.
    """
    header = "### Open PRs from this branch"
    try:
        command_context._check_output(argv_off_cwd(["gh", "--version"]), stderr=subprocess.DEVNULL, text=True)
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return [header, "(gh not installed)"]

    try:
        output = command_context._check_output(
            argv_off_cwd([
                "gh", "pr", "list",
                "--head", branch,
                "--state", "open",
                "--json", "number,title,baseRefName",
                "--jq", '.[] | "PR #\\(.number) -> \\(.baseRefName): \\(.title)"',
            ]),
            cwd=str(cwd),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        lines = output.splitlines()[:5] if output else []
        return [header] + lines if lines else [header, "(none)"]
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return [header, "(none)"]


def _ready_beads_block(cwd: Path) -> list[str]:
    """Return ready-beads lines via ``bd ready --limit=10`` (head 25).

    Args:
        cwd: Working directory for the bd subprocess.

    Returns:
        List starting with ``"### Ready beads (top 10)"``.
    """
    header = "### Ready beads (top 10)"
    output, note = command_context._run_bd(["ready", "--limit=10"], cwd)
    if note:
        return [header, f"- ({note})"]
    lines = output.splitlines()[:25] if output else []
    return [header] + lines if lines else [header, "- (none)"]


def _nx_memory_titles_block(repo: str) -> list[str]:
    """Return nx-memory title lines for the ``<repo>_active`` project.

    Shells to ``nx memory list --project <repo>_active``.

    Args:
        repo: The RAW repo basename (``cwd.name``), matching the
            ``<basename>_active`` convention that ``session_start_hook`` uses
            (``os.path.basename(os.path.realpath(cwd))``).  NOT the sanitized
            slug: the sanitized form is only for the on-disk handoff filename.
            (The original continuation shell left ``$REPO`` unset, so it
            queried the prefixless ``_active`` project; routing the real
            basename here is the intended fix.)

    Returns:
        List starting with the heading.
    """
    proj_active = f"{repo}_active"
    header = f"### nx memory ({proj_active}) titles"
    try:
        output = command_context._check_output(
            nx_argv("memory", "list", "--project", proj_active),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        lines = output.splitlines()[:15] if output != "No entries found." else []
        return [header] + lines if lines else [header, "(no active-project memory)"]
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return [header, "(no active-project memory)"]


def _feedback_memories_block(cwd: Path) -> list[str]:
    """Return feedback-memory filenames from the Claude Code auto-memory dir.

    The directory is the one ``nexus._hook_runtime.memory_dir.memory_dir`` finds (RDR-238 S-10):
    ``autoMemoryDirectory`` when set, else ``<config dir>/projects/<key>/memory`` keyed on the
    PRIMARY checkout, with ``$CLAUDE_CONFIG_DIR`` honoured.  Lists ``feedback_*`` files in it, head 10.

    Args:
        cwd: The working directory (absolute path).

    Returns:
        List starting with ``"### Feedback memories (auto-memory dir, if present)"``.
    """
    header = "### Feedback memories (auto-memory dir, if present)"
    from nexus._hook_runtime.memory_dir import memory_dir  # noqa: PLC0415 — deferred: the one directory rule lives in the stdlib-only hook module, shared with `nx memory curate` (RDR-238 S-10)

    try:
        proj_dir = memory_dir(cwd)
        if proj_dir is not None:
            files = sorted(
                p.name
                for p in proj_dir.iterdir()
                if p.name.startswith("feedback_")
            )[:10]
            if files:
                return [header] + [f"- {f}" for f in files]
        return [header, "(none; auto-memory not configured for this repo)"]
    except OSError:
        return [header, "(none; auto-memory not configured for this repo)"]


def _current_branch(cwd: Path) -> str:
    """Return current git branch name, or ``"no-branch"`` on failure.

    Args:
        cwd: Directory to probe.

    Returns:
        Branch string or ``"no-branch"``.
    """
    try:
        branch = command_context._check_output(
            argv_off_cwd(["git", "-C", str(cwd), "branch", "--show-current"]),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return branch if branch else "no-branch"
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return "no-branch"


# ---------------------------------------------------------------------------
# The command body
# ---------------------------------------------------------------------------


def run_continuation(args: tuple[str, ...], requested: Path | None) -> None:
    """Print the continuation context for *args* (the topic words) and *requested* (a restart's named handoff file)."""
    cwd = Path.cwd()
    topic = " ".join(args).strip()

    # ---- Topic ---------------------------------------------------------------
    branch = _current_branch(cwd)
    title_topic = topic or f"current branch {branch}"

    # ---- Target file --------------------------------------------------------
    from nexus.commands.commit_scope_block import commit_scope_audit_block  # noqa: PLC0415 — command-local import (the project's audit text)
    from nexus.commands.continuation_target import continuation_target  # noqa: PLC0415 — command-local import

    target = continuation_target(requested)

    # ---- Emit header lines --------------------------------------------------
    print(f"**Target file:** `{target.path}`")
    print("")
    print(f"**Topic:** {title_topic}")
    print("")

    # ---- Working state ------------------------------------------------------
    print("## Working state")
    print("")
    for line in _git_working_state(cwd):
        print(line)
    print("")

    # ---- The project's commit-scope audit (only when its settings name one) --
    # After the working state: the compaction checkpoint keeps the lines before the first ``###`` heading first.
    for line in commit_scope_audit_block(cwd):
        print(line)

    # ---- Uncommitted --------------------------------------------------------
    for line in _git_uncommitted_block(cwd):
        print(line)
    print("")

    # ---- Recent commits -----------------------------------------------------
    for line in _git_recent_commits_block(cwd):
        print(line)
    print("")

    # ---- Open PRs -----------------------------------------------------------
    for line in _git_open_prs_block(cwd, branch):
        print(line)
    print("")

    # ---- In-progress beads --------------------------------------------------
    for line in command_context.beads_block(cwd, ["--status=in_progress", "--limit=10"], "### In-progress beads"):
        print(line)
    print("")

    # ---- Ready beads --------------------------------------------------------
    for line in _ready_beads_block(cwd):
        print(line)
    print("")

    # ---- nx memory titles ---------------------------------------------------
    # Raw basename, not repo_safe: the <basename>_active memory project follows
    # session_start_hook's unsanitized basename convention (repo_safe is only
    # for the handoff filename).
    for line in _nx_memory_titles_block(cwd.name):
        print(line)
    print("")

    # ---- Feedback memories --------------------------------------------------
    for line in _feedback_memories_block(cwd):
        print(line)
    print("")

    # ---- How to write the target file ---------------------------------------
    # Last, under its own heading: the compaction checkpoint omits it.
    for line in target.lines:
        print(line)
