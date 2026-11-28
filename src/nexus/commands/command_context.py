# SPDX-License-Identifier: AGPL-3.0-or-later
"""command_context -- shared substrate for ``nx command-context`` subcommands (RDR-130 P2).

P2.1: project-type detector consumed by all P2.x preamble subcommands.
P2.2: Click group + composable block helpers + proof subcommand (nexus-sg7hb).

The command-context group exposes per-command subcommands that print markdown
preamble context for the agent-relay slash commands.  Each subcommand accepts
``args`` (``nargs=-1``) so the ``--``/$ARGUMENTS pass-through contract works
exactly like ``nx rdr preamble <name>``.

No T2Database or chromadb opens here -- filesystem helpers use pathlib, git
and bd helpers shell out via subprocess with graceful fallback (RDR-128 lint
stays clean).
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import click

from nexus.beads_state import NO_BEADS_DATABASE_NOTE, failure_summary, is_no_beads_database
from nexus.bounded_subprocess import run_bounded
from nexus.commands.claude_md_language import detect_language
from nexus.commands.preflight_doctor import nx_doctor_block
from nexus.util.nx_argv import nx_argv


# ---------------------------------------------------------------------------
# P2.1: project-type detector (unchanged from P2.1 commit)
# ---------------------------------------------------------------------------

# Ordered list of (glob_pattern, label) pairs matching the bash _pt detector.
# Order is authoritative: polyglot output follows this sequence.
_MARKERS: list[tuple[str, str]] = [
    ("pyproject.toml", "Python"),
    ("setup.py", "Python (setup.py)"),
    ("Cargo.toml", "Rust"),
    ("go.mod", "Go"),
    ("package.json", "Node.js / TypeScript"),
    ("pom.xml", "Java/Kotlin (Maven)"),
    ("build.gradle*", "Java/Kotlin (Gradle)"),
    ("Gemfile", "Ruby"),
    ("composer.json", "PHP"),
    ("*.csproj", "C#/.NET"),
    ("CMakeLists.txt", "C/C++ (CMake)"),
    ("Package.swift", "Swift"),
    ("mix.exs", "Elixir"),
    ("build.sbt", "Scala (sbt)"),
    ("pubspec.yaml", "Dart/Flutter"),
    ("deps.edn", "Clojure"),
    ("project.clj", "Clojure (Leiningen)"),
    ("*.cabal", "Haskell"),
    ("stack.yaml", "Haskell (Stack)"),
    ("Project.toml", "Julia"),
    ("DESCRIPTION", "R"),
    ("build.zig", "Zig"),
    ("dune-project", "OCaml"),
    ("shard.yml", "Crystal"),
]

_UNKNOWN = "- Unknown (no recognized build/marker file)"

# Directories excluded from source-location scanning
_SOURCE_SCAN_EXCLUDE: frozenset[str] = frozenset({"node_modules", "target", ".git"})

# Ceiling for any tool subprocess a preamble shells out to (git/bd/gh/nx).
# A preamble runs synchronously at slash-command invocation; without a bound a
# wedged tool (e.g. ``nx doctor`` against a stuck daemon) would hang it
# indefinitely.  ``subprocess.TimeoutExpired`` subclasses ``Exception``, so the
# per-helper ``try/except Exception`` already routes a timeout to the graceful
# fallback path.
_PREAMBLE_TIMEOUT: int = 15

def _check_output(cmd: list[str], **kwargs: object) -> str:
    """``subprocess.check_output`` with a default ``timeout`` and text decoding.

    Every preamble tool call routes through here so none can hang the
    invocation.  Callers may still override ``timeout``/``stderr``/``text``.

    nexus-t10nc: this is a capture+timeout site — ALWAYS, since both
    defaults are set right here — and the lint's AST scan could not see it,
    because the timeout arrives through ``setdefault`` into a ``**kwargs``
    unpacking rather than as a keyword on the call. Every preamble git,
    bd, gh and nx call funnels through it, which is what made it worth
    converting; the call count itself was not measured. See
    ``test_bounded_subprocess_lint``'s
    ``test_kwargs_funnels_are_named_not_silently_skipped``, which now
    refuses to let a funnel like this pass unexamined.
    """
    kwargs.setdefault("timeout", _PREAMBLE_TIMEOUT)
    kwargs.setdefault("stderr", subprocess.DEVNULL)
    kwargs.setdefault("text", True)
    return run_bounded(cmd, check=True, **kwargs).stdout  # type: ignore[arg-type,no-any-return]


def _run_bd(args: list[str], root: Path) -> tuple[str, str]:
    """Run ``bd <args>`` in *root* and return ``(stdout, note)``.

    *note* is empty when ``bd`` ran and exited 0 (*stdout* may still be empty: a database with no rows).  Otherwise it
    says why there is no list: ``bd`` is not installed, it timed out, it has no database here (the one detector,
    :mod:`nexus.beads_state`, that the console and ``nx brief`` share), or it failed with its own first line.  A false
    "unavailable or no results" is what GH #1689 removed: the preamble used to drop the exit code and stderr.
    """
    try:
        proc = run_bounded(["bd", *args], cwd=str(root), timeout=_PREAMBLE_TIMEOUT)
    except FileNotFoundError:
        return "", "bd is not installed"
    except subprocess.TimeoutExpired:
        return "", f"bd timed out after {_PREAMBLE_TIMEOUT}s"
    except OSError as exc:
        return "", f"bd could not run: {exc}"
    if proc.returncode != 0:
        if is_no_beads_database(proc.stderr, proc.stdout):
            return "", NO_BEADS_DATABASE_NOTE
        return "", f"bd failed ({failure_summary(proc.returncode, proc.stderr, proc.stdout)})"
    return (proc.stdout or "").strip(), ""


def detect_project_types(root: Path) -> list[str]:
    """Return a list of ``"- <Stack>"`` strings for every marker found in *root*.

    Checks are performed in the canonical spec order so polyglot output is
    deterministic.  Returns a single-element list with the *Unknown* sentinel
    when no marker is found.

    Args:
        root: Directory to inspect.  Must be an absolute path; the function
              never consults ``os.getcwd()``.

    Returns:
        Ordered list of ``"- <Stack>"`` labels, or
        ``["- Unknown (no recognized build/marker file)"]``.
    """
    found: list[str] = []
    for pattern, label in _MARKERS:
        if any(True for _ in root.glob(pattern)):
            found.append(f"- {label}")
    return found if found else [_UNKNOWN]


# ---------------------------------------------------------------------------
# P2.2: composable block-builder helpers
# ---------------------------------------------------------------------------


def working_directory_block(cwd: Path) -> str:
    """Return a single markdown line for the working directory.

    Args:
        cwd: The directory to display.  Callers supply this explicitly;
             the helper never consults ``os.getcwd()`` internally.

    Returns:
        A string of the form ``"**Working directory:** <cwd>"``.
    """
    return f"**Working directory:** {cwd}"


def project_type_block(root: Path) -> list[str]:
    """Return the project-type block lines.

    Args:
        root: The project root to inspect.

    Returns:
        A list whose first element is ``"**Project type:**"`` followed by
        one ``"- <Stack>"`` line per detected type (or the Unknown sentinel).
    """
    return ["**Project type:**"] + detect_project_types(root)


def git_branch_block(root: Path) -> list[str]:
    """Return the git-branch block lines, or an empty list if not a git repo.

    Uses ``git -C <root> rev-parse --abbrev-ref HEAD`` and degrades
    gracefully on failure (non-git directory, git absent, etc.).

    Args:
        root: The directory to probe.

    Returns:
        ``["**Branch:** <branch>"]`` when successful, ``[]`` otherwise.
    """
    try:
        branch = _check_output(
            ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return [f"**Branch:** {branch}"]
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return []


def beads_block(root: Path, args: list[str], heading: str | None) -> list[str]:
    """Return bead-list lines under *heading* by shelling to ``bd list <args>``.

    Degrades gracefully when ``bd`` is absent or exits non-zero, and says which: not installed, timed out, no beads
    database here, or failed (with its first line).

    Args:
        root: Working directory for the ``bd`` subprocess.
        args: Extra arguments forwarded verbatim to ``bd list``.
        heading: The markdown heading string to prepend (e.g. ``"### Beads"``).
            Pass ``None`` to append the bead lines under a preceding section
            without emitting a second heading (avoids a blank-line artifact when
            two ``bd list`` calls share one section).

    Returns:
        List of strings: the optional heading, followed by bd output lines or a
        fallback.
    """
    prefix = [heading] if heading is not None else []
    output, note = _run_bd(["list"] + args, root)
    if note:
        return prefix + [f"- ({note})"]
    if output:
        return prefix + output.splitlines()
    return prefix + ["- (no beads found)"]


def top_level_structure_block(root: Path) -> list[str]:
    """Return top-level directory structure lines.

    Lists up to 15 immediate subdirectories of *root*, sorted
    deterministically.  Uses pathlib only -- no shell ``ls`` or ``find``.
    Hidden directories (names starting with ``.``) are excluded to match the
    original ``ls -d */`` semantics, which the shell glob skips by default.

    Args:
        root: The project root.

    Returns:
        List starting with ``"### Top-level Structure"``, followed by
        ``"- <dirname>"`` lines (up to 15), or a fallback when empty.
    """
    header = "### Top-level Structure"
    try:
        dirs = sorted(
            p.name
            for p in root.iterdir()
            if p.is_dir() and not p.name.startswith(".")
        )[:15]
    except OSError:
        dirs = []
    if not dirs:
        return [header]
    return [header] + [f"- {d}" for d in dirs]


def source_locations_block(root: Path) -> list[str]:
    """Return source-location lines for directories named ``src`` under *root*.

    Walks *root* recursively, collects directories named ``src``, excludes
    ``node_modules``, ``target``, and ``.git`` from traversal, returns up to
    10 results sorted deterministically.

    Args:
        root: The project root.

    Returns:
        List starting with ``"### Source Locations"``, followed by
        ``"- <path>"`` lines (relative to root, up to 10), or a fallback.
    """
    header = "### Source Locations"
    src_dirs: list[str] = []
    try:
        for dirpath, dirnames, _ in os.walk(str(root)):
            # Prune excluded directories in-place so os.walk skips them
            dirnames[:] = [
                d for d in dirnames
                if d not in _SOURCE_SCAN_EXCLUDE
            ]
            p = Path(dirpath)
            if p.name == "src":
                try:
                    rel = str(p.relative_to(root))
                except ValueError:
                    rel = str(p)
                src_dirs.append(rel)
    except OSError:
        pass

    src_dirs = sorted(src_dirs)[:10]
    if not src_dirs:
        return [header]
    return [header] + [f"- {d}" for d in src_dirs]


# ---------------------------------------------------------------------------
# P2.2: shared-context composer (analyze-code preamble)
# ---------------------------------------------------------------------------


def render_shared_context(cwd: Path) -> str:
    """Compose the shared preamble context markdown string.

    Joins: ``## Context`` header, working-directory, project-type,
    top-level structure, and source locations.  This is the exact content
    that analyze-code's preamble block currently inlines.

    Args:
        cwd: The project root.  Passed explicitly so the function is
             cwd-independent and safe to call from tests with tmp_path.

    Returns:
        A multi-line markdown string.
    """
    parts: list[str] = []
    parts.append("## Context")
    parts.append("")
    parts.append(working_directory_block(cwd))
    parts.append("")
    parts.extend(project_type_block(cwd))
    parts.append("")
    parts.extend(top_level_structure_block(cwd))
    parts.append("")
    parts.extend(source_locations_block(cwd))
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# P2.3: additional block helpers (git diff, test/pdf discovery, preflight)
# ---------------------------------------------------------------------------


def modified_files_block(root: Path) -> list[str]:
    """Return modified-files block lines from ``git diff --name-only HEAD``.

    Falls back gracefully when root is not a git repo or git is absent.

    Args:
        root: The project root to probe.

    Returns:
        ``["### Modified Files", ...]`` with filenames, or a fallback message.
    """
    header = "### Modified Files"
    try:
        output = _check_output(
            ["git", "-C", str(root), "diff", "--name-only", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        lines = output.splitlines()[:20] if output else []
        if lines:
            return [header] + lines
        return [header, "No uncommitted changes"]
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return [header, "No uncommitted changes"]


def diff_stat_block(root: Path) -> list[str]:
    """Return diff-stat block lines from ``git diff --stat HEAD``.

    Falls back gracefully when root is not a git repo or git is absent.

    Args:
        root: The project root to probe.

    Returns:
        ``["### Diff Summary", ...]`` with the last 10 lines of git diff --stat,
        or a fallback message.
    """
    header = "### Diff Summary"
    try:
        output = _check_output(
            ["git", "-C", str(root), "diff", "--stat", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        lines = output.splitlines()[-10:] if output else []
        if lines:
            return [header] + lines
        return [header, "No diff available"]
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return [header, "No diff available"]


def test_locations_block(root: Path) -> list[str]:
    """Return test-location lines by finding test/tests directories under *root*.

    Uses pathlib only -- no shell. Excludes ``node_modules`` and ``target``.

    Args:
        root: The project root to inspect.

    Returns:
        ``["### Test Locations", ...]`` with relative paths to test dirs, or fallback.
    """
    header = "### Test Locations"
    _TEST_NAMES = frozenset({"test", "tests", "__tests__"})
    found: list[str] = []
    try:
        for dirpath, dirnames, _ in os.walk(str(root)):
            dirnames[:] = [
                d for d in dirnames
                if d not in {"node_modules", "target"}
            ]
            p = Path(dirpath)
            if p.name in _TEST_NAMES:
                try:
                    rel = str(p.relative_to(root))
                except ValueError:
                    rel = str(p)
                found.append(rel)
    except OSError:
        pass

    found = sorted(found)[:5]
    if not found:
        return [header, "No test directories found"]
    return [header] + [f"- {d}" for d in found]


#: Directories a PDF scan never enters: VCS metadata, dependency trees and the agent worktrees
#: (each a full copy of the checkout, so their PDFs duplicate the real ones).
_PDF_SCAN_SKIP_DIRS: frozenset[str] = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__"})
_PDF_SCAN_SKIP_PATHS: tuple[tuple[str, ...], ...] = ((".claude", "worktrees"),)
_PDF_LIST_CAP: int = 20


def _pdf_path_skipped(parts: tuple[str, ...]) -> bool:
    """True when a relative path (as parts) sits under a skipped directory."""
    if any(part in _PDF_SCAN_SKIP_DIRS for part in parts[:-1]):
        return True
    return any(parts[: len(skip)] == skip for skip in _PDF_SCAN_SKIP_PATHS)


def _git_visible_pdfs(root: Path) -> list[str] | None:
    """PDFs git would show under *root* (tracked, or untracked and not ignored), or ``None`` when
    *root* is not in a git work tree or git failed.  One bounded ``git ls-files``: it honours
    ``.gitignore`` without a subprocess per directory."""
    try:
        proc = run_bounded(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ":(icase)*.pdf"],
            timeout=_PREAMBLE_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return [p for p in (proc.stdout or "").split("\0") if p]


def _walked_pdfs(root: Path) -> list[str]:
    """Breadth-first scan of *root* for PDFs, shallowest first, stopping at the cap."""
    found: list[str] = []
    level = [root]
    try:
        while level and len(found) < _PDF_LIST_CAP:
            nxt: list[Path] = []
            for directory in level:
                with os.scandir(directory) as it:
                    entries = sorted(it, key=lambda e: e.name)
                for entry in entries:
                    rel_parts = (*directory.relative_to(root).parts, entry.name)
                    if entry.is_dir(follow_symlinks=False):
                        if not _pdf_path_skipped((*rel_parts, "")):
                            nxt.append(directory / entry.name)
                    elif entry.name.lower().endswith(".pdf") and not _pdf_path_skipped(rel_parts):
                        found.append("/".join(rel_parts))
                        if len(found) >= _PDF_LIST_CAP:
                            return found
            level = nxt
    except OSError:
        pass
    return found


def pdf_files_block(root: Path) -> list[str]:
    """Return PDF files found under *root*, up to 20, shallowest first.

    Skips ``.git``, ``.venv``, ``node_modules`` and ``.claude/worktrees`` (full copies of the
    checkout), and, inside a git work tree, anything git ignores (one ``git ls-files``).  The
    shallowest paths win the cap, so a file in the working directory is never hidden behind a
    fixture tree.

    Args:
        root: The directory to scan.

    Returns:
        ``["### PDF Files in Current Directory", ...]`` with relative paths,
        or a fallback when none found.
    """
    header = "### PDF Files in Current Directory"
    listed = _git_visible_pdfs(root)
    if listed is None:
        pdfs = _walked_pdfs(root)
    else:
        kept = [
            p for p in listed
            if p.lower().endswith(".pdf")
            and not _pdf_path_skipped(tuple(p.split("/")))
            and (root / p).is_file()  # a tracked file deleted in the work tree is still listed by git
        ]
        pdfs = sorted(kept, key=lambda p: (p.count("/"), p))[:_PDF_LIST_CAP]
    if not pdfs:
        return [header, "No PDF files found"]
    return [header] + pdfs


def tool_check_block(tool: str, section_heading: str, fail_message: str) -> list[str]:
    """Return a status block for a CLI tool presence check.

    Shells to ``<tool> --version`` and emits PASS/FAIL status.

    Args:
        tool: The tool binary name to check.
        section_heading: The markdown heading for this section.
        fail_message: Lines to emit after "Status: FAIL" when tool is absent.

    Returns:
        List of lines starting with *section_heading*, then version or fail info.
    """
    lines: list[str] = [section_heading, ""]
    try:
        version = _check_output(
            [tool, "--version"],
            stderr=subprocess.STDOUT,
            text=True,
        ).strip().splitlines()[0]
        lines += ["Status: PASS", f"Version: {version}"]
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        lines += ["Status: FAIL"] + fail_message.splitlines()
    lines.append("")
    return lines


def claude_md_block(root: Path) -> list[str]:
    """Return CLAUDE.md agent-readiness check lines.

    Inspects the CLAUDE.md file at *root* for language, build system, and
    test command mentions.

    Args:
        root: The project root to inspect.

    Returns:
        List of lines for the ### 5. CLAUDE.md Agent Readiness section.
    """
    heading = "### 5. CLAUDE.md Agent Readiness"
    lines: list[str] = [heading, ""]
    claude_md = root / "CLAUDE.md"
    if not claude_md.exists():
        lines += [
            "[ ] CLAUDE.md not found",
            "",
            "Status: WARN",
            "Agents work best when CLAUDE.md specifies language, build system, and test command.",
            "See: https://docs.anthropic.com/en/docs/claude-code/memory#claudemd",
        ]
        lines.append("")
        return lines

    lines.append("[x] CLAUDE.md exists")
    try:
        content = claude_md.read_text(encoding="utf-8")
        language = detect_language(content)
        if language:
            lines.append(f"[x] Language detected: {language}")
        else:
            lines.append("[?] Language: not found (optional - agents can detect from build files)")

        build_match = re.search(
            r"uv|maven|mvn|cargo|go build|go mod|npm|yarn|pnpm|gradle|make|cmake",
            content,
            re.IGNORECASE,
        )
        if build_match:
            lines.append(f"[x] Build system detected: {build_match.group(0)}")
        else:
            lines.append("[?] Build system: not found (optional)")

        test_match = re.search(
            r"pytest|mvn test|go test|cargo test|npm test|jest|vitest|make test|uv run pytest",
            content,
            re.IGNORECASE,
        )
        if test_match:
            lines.append(f"[x] Test command detected: {test_match.group(0)}")
        else:
            lines.append("[?] Test command: not found (optional)")

    except OSError:
        pass

    lines += ["", "Status: PASS (CLAUDE.md present)", ""]
    return lines


def render_nx_preflight(cwd: Path) -> str:
    """Compose the nx-preflight check markdown string.

    Runs dynamic checks for nx, bd, uv, and CLAUDE.md readiness.

    Args:
        cwd: The project root (used for CLAUDE.md check).

    Returns:
        A multi-line markdown string.
    """
    parts: list[str] = ["## conexus Plugin Preflight Check", ""]

    # 1. nx CLI
    parts += tool_check_block(
        "nx",
        "### 1. nx CLI",
        "nx not found in PATH\n"
        "Install: uv tool install conexus --python 3.12  OR  pip install conexus\n"
        "Docs: https://github.com/Hellblazer/nexus",
    )

    # 2. nx doctor
    parts += nx_doctor_block()

    # 3. bd CLI
    parts += tool_check_block(
        "bd",
        "### 3. bd (Beads) CLI",
        "bd not found in PATH\n"
        "Install: https://github.com/BeadsProject/beads",
    )

    # 4. uv
    parts += tool_check_block(
        "uv",
        "### 4. uv (package manager)",
        "uv not found - nx can be installed with pip instead, but uv is recommended\n"
        "Install: curl -LsSf https://astral.sh/uv/install.sh | sh",
    )

    # No Node.js check: since nexus-f9bgu no plugin MCP server is started with
    # npx (sequential-thinking runs on uv, context7 is a hosted HTTP endpoint).

    # 5. CLAUDE.md
    parts += claude_md_block(cwd)

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# P2.4: continuation path computation and context helpers
# ---------------------------------------------------------------------------


def _sanitize_slug(text: str) -> str:
    """Return a filesystem-safe lowercase slug from *text*.

    Mirrors the bash pipeline used in continuation.md:
      tr A-Z a-z | tr -c a-z0-9 - | sed 's/--*/-/g' | sed 's/^-//;s/-$//'

    Algorithm:
      1. Lowercase.
      2. Replace each run of non-``[a-z0-9]`` chars with a single ``-``.
      3. Strip leading and trailing ``-``.

    Returns an empty string when no alnum chars are present; callers apply
    their own fallback (``"repo"``, ``"session"``, etc.).

    Args:
        text: Any string (branch name, topic, repo basename, etc.).

    Returns:
        A slug string containing only ``[a-z0-9-]``, with no leading or
        trailing dash, or ``""`` when the input has no alnum content.
    """
    lowered = text.lower()
    dashed = re.sub(r"[^a-z0-9]+", "-", lowered)
    return dashed.strip("-")


def compute_continuation_path(
    *,
    repo_safe: str,
    slug: str,
    now: datetime,
    out_dir: Path,
    exists: Callable[[Path], bool],
    session: str = "",
) -> Path:
    """Return the target path for a continuation handoff file.

    Constructs ``<out_dir>/nexus-continuation-<repo_safe>-<slug>[-<session>]-<YYYY-MM-DD>.md``.
    *session* (the first 8 characters of the session id, when one is known)
    keeps two sessions on one repo and branch from writing one file in the
    same minute, where the last writer won (nexus-73vf4).
    When *exists* returns ``True`` for the base path (i.e., a same-day file
    already exists), appends a ``-HHMM`` suffix so successive invocations on
    the same day do not silently overwrite prior handoffs.

    The *now* and *exists* parameters are mandatory injection points so the
    function is deterministic under test: callers pass a fixed ``datetime``
    and a ``lambda`` predicate rather than the function consulting wall-clock
    or the filesystem internally.

    Args:
        repo_safe: Sanitized repo basename (e.g. ``"nexus"``).
        slug: Sanitized topic or branch slug (e.g. ``"rdr-130-p2"``).
        now: The datetime to use for date/time formatting.
        out_dir: Directory for the handoff file (e.g. ``Path("/tmp")``).
        exists: Predicate called with the base ``Path``; returns ``True`` when
                the file already exists.

    Returns:
        Absolute ``Path`` to the target handoff file.
    """
    date_str = now.strftime("%Y-%m-%d")
    stem = f"nexus-continuation-{repo_safe}-{slug}" + (f"-{session}" if session else "")
    base = out_dir / f"{stem}-{date_str}.md"
    if exists(base):
        hhmm = now.strftime("%H%M")
        return out_dir / f"{stem}-{date_str}-{hhmm}.md"
    return base


#: A handoff file this module (and ``scripts/claude-restart-sessions``) writes, whole name.
#: ``fullmatch`` on the entry name: a draft (``.md.draft.txt``) or a lookalike is not a handoff.
_HANDOFF_NAME_RE = re.compile(r"nexus-continuation-[A-Za-z0-9._-]+\.md")
#: Handoffs older than this are removed when a new one is about to be written (nexus-2v7da).
_HANDOFF_MAX_AGE_S = 7 * 24 * 3600.0


def prune_continuation_files(out_dir: Path, *, now: float) -> list[Path]:
    """Remove handoff files in *out_dir* whose mtime is more than 7 days before *now*.

    Only regular files directly in *out_dir* whose whole name matches
    ``nexus-continuation-<...>.md`` are candidates: no glob delete, no recursion, no symlink
    (never followed, never removed), no directory. Returns the paths actually removed; a
    missing directory or a file that cannot be removed is skipped, never raised.
    """
    removed: list[Path] = []
    try:
        entries = list(os.scandir(out_dir))
    except OSError:
        return removed
    for entry in entries:
        if not _HANDOFF_NAME_RE.fullmatch(entry.name):
            continue
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
            if now - entry.stat(follow_symlinks=False).st_mtime <= _HANDOFF_MAX_AGE_S:
                continue
            path = Path(entry.path)
            path.unlink()
        except OSError:
            continue
        removed.append(path)
    return removed


def _prune_handoffs_at_write(out_dir: Path) -> None:
    """Prune old handoffs from the directory the new one is named in. Never raises."""
    import time  # noqa: PLC0415 — only the write-time call needs it

    try:
        prune_continuation_files(out_dir, now=time.time())
    except Exception:  # noqa: BLE001 — housekeeping must not fail the command that names the handoff
        pass


def _continuation_dir() -> Path:
    """Where a continuation handoff is written: ``/tmp`` on POSIX, the user's
    temp directory on Windows, where ``/tmp`` names ``\\tmp`` on the current
    drive, a directory that does not normally exist (RDR-224)."""
    if os.name == "nt":
        import tempfile  # noqa: PLC0415 — Windows-only branch

        return Path(tempfile.gettempdir())
    return Path("/tmp")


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
        _check_output(
            ["git", "-C", str(cwd), "rev-parse", "--git-dir"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        lines.append("- **branch:** (not a git repo)")
        return lines

    # Branch
    try:
        branch = _check_output(
            ["git", "-C", str(cwd), "branch", "--show-current"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        branch = "(unknown)"
    lines.append(f"- **branch:** `{branch}`")

    # HEAD
    try:
        head = _check_output(
            ["git", "-C", str(cwd), "log", "--oneline", "-1"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        lines.append(f"- **HEAD:** `{head}`")
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        lines.append("- **HEAD:** (no commits)")

    # Upstream
    try:
        upstream = _check_output(
            ["git", "-C", str(cwd), "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        upstream = "(no upstream)"
    lines.append(f"- **upstream:** {upstream}")

    # Ahead / behind
    try:
        ahead = _check_output(
            ["git", "-C", str(cwd), "rev-list", "--count", "@{u}..HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        behind = _check_output(
            ["git", "-C", str(cwd), "rev-list", "--count", "HEAD..@{u}"],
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
        output = _check_output(
            ["git", "-C", str(cwd), "status", "--short"],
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
        output = _check_output(
            ["git", "-C", str(cwd), "log", "--oneline", "-10"],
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
        _check_output(["gh", "--version"], stderr=subprocess.DEVNULL, text=True)
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return [header, "(gh not installed)"]

    try:
        output = _check_output(
            [
                "gh", "pr", "list",
                "--head", branch,
                "--state", "open",
                "--json", "number,title,baseRefName",
                "--jq", '.[] | "PR #\\(.number) -> \\(.baseRefName): \\(.title)"',
            ],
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
    output, note = _run_bd(["ready", "--limit=10"], cwd)
    if note:
        return [header, f"- ({note})"]
    lines = output.splitlines()[:25] if output else []
    return [header] + lines if lines else [header, "- (none)"]


def _nx_memory_titles_block(repo: str) -> list[str]:
    """Return nx-memory title lines for the ``<repo>_active`` project.

    Shells to ``nx memory get --project <repo>_active --title ""``.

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
        output = _check_output(
            nx_argv("memory", "get", "--project", proj_active, "--title", ""),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        lines = output.splitlines()[:15] if output else []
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
        branch = _check_output(
            ["git", "-C", str(cwd), "branch", "--show-current"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return branch if branch else "no-branch"
    except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
        return "no-branch"


# ---------------------------------------------------------------------------
# P2.2: Click group + proof subcommand
# ---------------------------------------------------------------------------


@click.group("command-context")
def command_context() -> None:
    """Preamble context for agent-relay slash commands.

    Each subcommand corresponds to one slash command and prints the
    markdown context block that the CC injection layer injects before
    the user's arguments.  Subcommands accept trailing args via
    ``-- $ARGUMENTS`` so the caller can pass through the user's input
    without interfering with nx option parsing.
    """


@command_context.command("analyze-code")
@click.argument("args", nargs=-1)
def analyze_code(args: tuple[str, ...]) -> None:
    """Print the shared preamble context for the analyze-code slash command.

    Outputs: working directory, project type, top-level structure, and
    source locations.  The *args* parameter accepts (and ignores) any
    trailing content after ``--``, mirroring the P1 preamble contract.
    """
    print(render_shared_context(Path.cwd()))


# ---------------------------------------------------------------------------
# P2.3: 14 additional subcommands (one per agent-relay command)
# ---------------------------------------------------------------------------


@command_context.command("architecture")
@click.argument("args", nargs=-1)
def architecture(args: tuple[str, ...]) -> None:
    """Print preamble context for the architecture slash command.

    Outputs: working directory, git branch, project structure (project type),
    active beads, pipeline position, and a tip.
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    branch = git_branch_block(cwd)
    if branch:
        parts.extend(branch)
        parts.append("")
    parts.append("### Project Structure")
    parts.extend(project_type_block(cwd))
    parts.append("")
    parts.extend(beads_block(cwd, ["--status=in_progress", "--limit=5"], "### Active Beads"))
    parts.append("")
    parts.extend(beads_block(cwd, ["--type=epic", "--limit=3"], None))
    parts.append("")
    parts.extend([
        "### Pipeline Position",
        "",
        "strategic-planner -> nx_plan_audit -> architect-planner -> developer",
        "",
        "### Tip",
        "",
        "The agent uses the search tool with corpus='code' (30-50 results) for discovery,",
        "then LSP for precision navigation (documentSymbol, goToImplementation, findReferences).",
    ])
    print("\n".join(parts))


@command_context.command("create-plan")
@click.argument("args", nargs=-1)
def create_plan(args: tuple[str, ...]) -> None:
    """Print preamble context for the create-plan slash command.

    Outputs: working directory, git branch, existing epics/features beads,
    and project structure (project type).
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    branch = git_branch_block(cwd)
    if branch:
        parts.extend(branch)
        parts.append("")
    parts.extend(beads_block(cwd, ["--type=epic", "--limit=5"], "### Existing Epics/Features"))
    parts.append("")
    parts.extend(beads_block(cwd, ["--type=feature", "--status=open", "--limit=5"], None))
    parts.append("")
    parts.append("### Project Structure")
    parts.extend(project_type_block(cwd))
    print("\n".join(parts))


@command_context.command("implement")
@click.argument("args", nargs=-1)
def implement(args: tuple[str, ...]) -> None:
    """Print preamble context for the implement slash command.

    Outputs: working directory, git branch, plan-audit note, active work
    beads, and project info (project type).
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    branch = git_branch_block(cwd)
    if branch:
        parts.extend(branch)
        parts.append("")
    parts.append(
        "**Note:** Ensure plan has been validated by mcp__plugin_conexus_nexus__nx_plan_audit"
        " before implementing."
    )
    parts.append("")
    parts.extend(beads_block(cwd, ["--status=in_progress", "--limit=5"], "### Active Work"))
    parts.append("")
    parts.append("### Project Info")
    parts.extend(project_type_block(cwd))
    print("\n".join(parts))


@command_context.command("debug")
@click.argument("args", nargs=-1)
def debug(args: tuple[str, ...]) -> None:
    """Print preamble context for the debug slash command.

    Outputs: working directory, recent test failures (filesystem scan),
    and active beads.
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    # Recent test failures: check for known report directories (pathlib only)
    parts.append("### Recent Test Failures")
    surefire = cwd / "target" / "surefire-reports"
    reports = cwd / "reports"
    if surefire.is_dir():
        # Match the original shell semantics (grep -l "FAILURE\|ERROR"): list
        # only reports that actually contain a failure/error, not every report
        # file, so the "### Recent Test Failures" heading is truthful.
        failures: list[str] = []
        for p in sorted(surefire.glob("*.txt")):
            if not p.is_file():
                continue
            try:
                content = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "FAILURE" in content or "ERROR" in content:
                failures.append(str(p.relative_to(cwd)))
                if len(failures) >= 5:
                    break
        if failures:
            parts.extend(failures)
        else:
            parts.append("No recent failures in surefire-reports")
    elif reports.is_dir():
        xmls = sorted(
            str(p.relative_to(cwd))
            for p in reports.glob("*.xml")
            if p.is_file()
        )[:5]
        parts.extend(xmls) if xmls else parts.append("No XML reports found")
    elif (cwd / "pytest.xml").exists() or (cwd / "test-results.xml").exists():
        parts.append("Test results file found")
    else:
        parts.append("No test output found - run the project's test command (check CLAUDE.md)")
    parts.append("")
    parts.extend(beads_block(cwd, ["--status=in_progress", "--limit=3"], "### Active Beads"))
    print("\n".join(parts))


@command_context.command("deep-analysis")
@click.argument("args", nargs=-1)
def deep_analysis(args: tuple[str, ...]) -> None:
    """Print preamble context for the deep-analysis slash command.

    Outputs: working directory, git branch, active beads, and a tip.
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    branch = git_branch_block(cwd)
    if branch:
        parts.extend(branch)
        parts.append("")
    parts.extend(beads_block(cwd, ["--status=in_progress", "--limit=5"], "### Active Beads"))
    parts.append("")
    parts.extend([
        "### Tip",
        "",
        "The deep-analyst works hypothesis -> evidence -> evaluation -> conclusion.",
        "For cross-cutting issues, this agent explores multiple components before converging on root cause.",
    ])
    print("\n".join(parts))


@command_context.command("enrich-plan")
@click.argument("args", nargs=-1)
def enrich_plan(args: tuple[str, ...]) -> None:
    """Print preamble context for the enrich-plan slash command.

    Outputs: working directory, and related (open epic) beads.
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    parts.extend(
        beads_block(cwd, ["--type=epic", "--status=open", "--limit=5"], "### Related Beads")
    )
    print("\n".join(parts))


@command_context.command("knowledge-tidy")
@click.argument("args", nargs=-1)
def knowledge_tidy(args: tuple[str, ...]) -> None:
    """Print preamble context for the knowledge-tidy slash command.

    Outputs: working directory, existing knowledge note, recently completed
    beads, and storage standards.
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    parts.extend([
        "### Existing Knowledge",
        "",
        "Use **store_list** tool: collection='knowledge' to list existing knowledge entries.",
        "",
    ])
    parts.extend(beads_block(cwd, ["--status=done", "--limit=5"], "### Recently Completed Beads"))
    parts.append("")
    parts.extend([
        "### Storage Standards",
        "",
        "Title conventions: research-{topic}, decision-{component}-{name}, pattern-{name}, debug-{component}-{issue}",
        "All entries stored via store_put tool: collection='knowledge'",
    ])
    print("\n".join(parts))


#: Seconds the subject listing may take before the preamble prints its fallback line.
_SUBJECTS_TIMEOUT: float = 8.0
#: Subjects printed, largest first; the rest are counted, not listed.
_SUBJECTS_LISTED: int = 40
_SUBJECTS_FALLBACK: str = "(could not list subjects here; `nx collection list` shows them, the OWNER column of the knowledge rows)"


def _knowledge_subjects() -> list[tuple[str, int]]:
    """``(subject, documents)`` for every live knowledge collection, largest first.

    Reads what ``nx collection list`` reads: the vector listing's live rows (a row's
    ``owner_id`` is its subject; a minted ``c<id>`` label is not) and the catalog's per-collection
    document counts.  Raises on any failure; the caller owns the fallback.
    """
    from nexus.catalog.factory import make_catalog_reader  # noqa: PLC0415 — command-local import (catalog)
    from nexus.db import make_t3  # noqa: PLC0415 — command-local import (db)
    from nexus.db.http_vector_client import live_collection_rows  # noqa: PLC0415 — command-local import (http_vector_client)

    rows = [
        row for row in live_collection_rows(make_t3())
        if isinstance(row, dict) and row.get("content_type") == "knowledge"
    ]
    reader = make_catalog_reader()
    counts = reader.collection_doc_counts() if reader is not None else {}
    docs: dict[str, int] = {}
    for row in rows:
        name = str(row.get("name", ""))
        subject = str(row.get("owner_id") or name)
        if subject:
            docs[subject] = docs.get(subject, 0) + int(counts.get(name, 0))
    return sorted(docs.items(), key=lambda kv: (-kv[1], kv[0]))


def knowledge_subjects_block() -> list[str]:
    """The "Existing Indexed Collections" section: bare subject names with document counts.

    Bounded by ``_SUBJECTS_TIMEOUT`` (the read runs on a daemon thread) and by
    ``_SUBJECTS_LISTED`` lines.  Any failure or timeout prints one fallback line; it never
    raises.
    """
    header = "### Existing Indexed Collections"
    box: list[list[tuple[str, int]]] = []

    def _read() -> None:
        try:
            box.append(_knowledge_subjects())
        except Exception:  # noqa: BLE001 — a preamble probe never aborts the command
            pass

    worker = threading.Thread(target=_read, name="pdf-process-subjects", daemon=True)
    worker.start()
    worker.join(_SUBJECTS_TIMEOUT)
    if worker.is_alive() or not box:
        return [header, "", _SUBJECTS_FALLBACK]
    subjects = box[0]
    if not subjects:
        return [header, "", "(no knowledge subjects yet; the first `nx index pdf --collection <subject>` creates one)"]
    lines = [header, "", "Knowledge subjects (reuse one when it fits):"]
    lines += [f"- {name} ({n} documents)" for name, n in subjects[:_SUBJECTS_LISTED]]
    if len(subjects) > _SUBJECTS_LISTED:
        lines.append(f"- ... and {len(subjects) - _SUBJECTS_LISTED} more (`nx collection list`)")
    return lines


@command_context.command("pdf-process")
@click.argument("args", nargs=-1)
def pdf_process(args: tuple[str, ...]) -> None:
    """Print preamble context for the pdf-process slash command.

    Outputs: working directory, PDF files in cwd (bounded scan), existing
    knowledge subjects with document counts, and a tip.
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    parts.extend(pdf_files_block(cwd))
    parts.append("")
    parts.extend(knowledge_subjects_block())
    parts.append("")
    parts.extend([
        "### Tip",
        "",
        "Specify PDF paths or a directory. nx index pdf extracts text, chunks content,",
        "and indexes into T3 for semantic search via the search tool.",
    ])
    print("\n".join(parts))


def _dt_reachable() -> tuple[bool, str]:
    """(reachable, transport-or-reason) over the in-wheel DT MCP client."""
    try:
        from nexus.mcp_client import devonthink as _dt  # noqa: PLC0415 — command-local import (mcp_client.devonthink)

        ok = _dt.available(refresh=True)
        detail = _dt.dt_mcp_transport() if ok else (_dt.last_unreachable_detail() or "unreachable")
        return ok, str(detail)
    except Exception as exc:  # noqa: BLE001 — a preamble probe never aborts the command
        return False, f"{type(exc).__name__}: {exc}"


def _knowledge_collections() -> list[str]:
    """Live ``knowledge__*`` collection names.

    nexus-bgt0r: the pre-fix version enumerated names via
    ``live_collection_rows(make_t3())`` (correct: bulk, live-filtered)
    but then made a SEPARATE per-name ``mcp_infra.get_collection_row()``
    call just to read ``content_type`` -- and that per-name lookup is the
    one backed by the ``/v1/vectors/stats`` cache whose own docstring
    names the exact failure shape (a row missing from the stats response
    reads identically to "never registered"), which is how this printed
    "(none listed)" against 15 live knowledge collections in service
    mode. The fix is not a different data source, only not throwing away
    ``content_type`` the bulk row already carries: read it directly off
    each row instead of re-fetching it one collection at a time.

    nexus-bc7ps: ``live_collection_rows`` is itself the routing-safe,
    live-only enumeration (a quarantine/dormant/disputed knowledge
    collection is not a subject an agent should be told to reuse), so
    this needs no separate lifecycle filtering of its own.
    """
    try:
        from nexus.db import make_t3  # noqa: PLC0415 — command-local import (db)
        from nexus.db.http_vector_client import live_collection_rows  # noqa: PLC0415 — command-local import (http_vector_client)

        return sorted(
            name
            for row in live_collection_rows(make_t3())
            if isinstance(row, dict)
            and row.get("content_type") == "knowledge"
            and (name := str(row.get("name", "")))
        )
    except Exception:  # noqa: BLE001 — a preamble probe never aborts the command
        return []


_UUID_RE = re.compile(r"[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")

#: The explicit selector flags ``nx dt index`` accepts, exactly as the
#: devonthink-index skill's own preamble tells the agent to pass them
#: (nexus-bgt0r). ``--selection`` is a bare flag (no value); the rest
#: each take one value token.
_DT_SELECTOR_FLAGS = frozenset({
    "--uuid", "--group", "--smart-group", "--tag", "--selection",
})


@command_context.command("devonthink-index")
@click.argument("args", nargs=-1)
def devonthink_index(args: tuple[str, ...]) -> None:
    """Print preamble context for the devonthink-index slash command:
   the ``nx dt index`` invocation for the given selector,
    DEVONthink MCP reachability, existing knowledge subjects, and the
    page-coverage rule."""
    tokens = [a for a in args if a.strip() and a != "--"]
    selector = tokens[0] if tokens else ""
    if selector in _DT_SELECTOR_FLAGS:
        # nexus-bgt0r: an explicit flag form (what the skill itself tells
        # the agent to pass after ``--``) used to fall through to the
        # smart-group guess below, which has no way to tell "an unknown
        # bare name" from "a flag the caller already knows the shape of"
        # -- ``nx command-context devonthink-index -- --uuid <UUID>``
        # rendered as ``nx dt index --smart-group "--uuid" <UUID>``.
        # Recognised verbatim, every token (flag AND value) passed
        # through unchanged, so ``rest`` below must stay empty.
        verb = "nx dt index " + " ".join(tokens)
        rest = ""
    else:
        rest = " ".join(tokens[1:])
        if _UUID_RE.fullmatch(selector):
            verb = f"nx dt index --uuid {selector}"
        elif selector.startswith("/"):
            verb = f'nx dt index --group "{selector}"'
        elif selector:
            verb = f'nx dt index --smart-group "{selector}"'
        else:
            verb = 'nx dt index --uuid <UUID> | --group "/Path" | --smart-group "Name" | --tag <tag> | --selection'
    if rest:
        verb += f" {rest}"
    ok, detail = _dt_reachable()
    parts: list[str] = ["## Context", "", working_directory_block(Path.cwd()), ""]
    parts.append(f"DEVONthink MCP: {'reachable' if ok else 'unreachable'} ({detail}).")
    if not ok:
        parts.append(
            "With the MCP unreachable the verb still indexes (AppleScript resolves the records) "
            "but pageCount cannot be read, so every record reports page coverage unverified."
        )
    parts.append("")
    parts.append("### Invocation")
    parts.append("")
    parts.append(f"    {verb} --collection knowledge__<subject>")
    parts.append("")
    parts.append(
        "Identity is the x-devonthink-item URI (stamped by the verb); the file is read in place, "
        "never copied. A second run is a no-op under the same tumbler; --force re-chunks in place."
    )
    parts.append("")
    parts.append("### Knowledge subjects (reuse one; a subject, never a source app)")
    parts.append("")
    cols = _knowledge_collections()
    if cols:
        parts.extend(f"- {c}" for c in cols)
    else:
        parts.append("(none listed; the default is knowledge__dt-papers)")
    parts.append("")
    parts.append("### Page coverage")
    parts.append("")
    parts.append(
        "Pages that produced text are compared with DEVONthink's pageCount; a gap is a per-record "
        "failure and a non-zero exit (chunks stay stored, meta.page_gap records the missing pages). "
        "--allow-page-gap accepts it; --extractor mineru is the formula-aware retry."
    )
    print("\n".join(parts))


@command_context.command("plan-audit")
@click.argument("args", nargs=-1)
def plan_audit(args: tuple[str, ...]) -> None:
    """Print preamble context for the plan-audit slash command.

    Outputs: working directory, static instruction line, and related beads.
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    parts.append("Provide the plan to audit in the arguments or reference existing documentation.")
    parts.append("")
    parts.extend(
        beads_block(cwd, ["--type=epic", "--status=open", "--limit=3"], "### Related Beads")
    )
    print("\n".join(parts))


@command_context.command("research")
@click.argument("args", nargs=-1)
def research(args: tuple[str, ...]) -> None:
    """Print preamble context for the research slash command.

    Outputs: working directory, available knowledge sources, and a tip.
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    parts.extend([
        "### Available Knowledge Sources",
        "",
        "- **nx store**: Semantic search across stored knowledge",
        "- **Web**: Current information from web search",
        "- **Codebase**: Relevant code examples and patterns",
        "- **nx memory**: Session context and prior work",
        "",
        "### Tip",
        "",
        "The agent will first search the T3 store for existing research on this topic.",
        "Prior findings will be incorporated into the synthesis.",
    ])
    print("\n".join(parts))


@command_context.command("review-code")
@click.argument("args", nargs=-1)
def review_code(args: tuple[str, ...]) -> None:
    """Print preamble context for the review-code slash command.

    Outputs: working directory, git branch (if repo), modified files and
    diff summary (if repo), otherwise a note and recently modified files,
    and active beads.
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    branch = git_branch_block(cwd)
    if branch:
        parts.extend(branch)
        parts.append("")
        parts.extend(modified_files_block(cwd))
        parts.append("")
        parts.extend(diff_stat_block(cwd))
    else:
        parts.append("**Note:** Not a git repository")
        parts.append("")
        parts.append("### Modified Files")
        parts.append("No uncommitted changes")
    parts.append("")
    parts.extend(beads_block(cwd, ["--status=in_progress", "--limit=3"], "### Active Beads"))
    print("\n".join(parts))


@command_context.command("substantive-critique")
@click.argument("args", nargs=-1)
def substantive_critique(args: tuple[str, ...]) -> None:
    """Print preamble context for the substantive-critique slash command.

    Outputs: working directory, git branch (if repo), modified files (if
    repo), active beads, and a tip.
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    branch = git_branch_block(cwd)
    if branch:
        parts.extend(branch)
        parts.append("")
        parts.extend(modified_files_block(cwd))
        parts.append("")
    parts.extend(beads_block(cwd, ["--status=in_progress", "--limit=3"], "### Active Beads"))
    parts.append("")
    parts.extend([
        "### Tip",
        "",
        "The substantive-critic analyzes structure, logical consistency, completeness, and spec conformance.",
        "Findings are prioritized: Critical > Significant > Minor.",
    ])
    print("\n".join(parts))


@command_context.command("test-validate")
@click.argument("args", nargs=-1)
def test_validate(args: tuple[str, ...]) -> None:
    """Print preamble context for the test-validate slash command.

    Outputs: working directory, test locations, recently modified files
    (if git repo), and active beads.
    """
    cwd = Path.cwd()
    parts: list[str] = ["## Context", ""]
    parts.append(working_directory_block(cwd))
    parts.append("")
    parts.extend(test_locations_block(cwd))
    parts.append("")
    branch = git_branch_block(cwd)
    if branch:
        parts.append("### Recently Modified Files")
        try:
            output = _check_output(
                ["git", "-C", str(cwd), "diff", "--name-only", "HEAD~5"],
                stderr=subprocess.DEVNULL,
                text=True,
            ).strip()
            src_lines = [
                ln for ln in output.splitlines()
                if ln.endswith((".java", ".py", ".ts", ".js"))
            ][:10]
            if src_lines:
                parts.extend(src_lines)
            else:
                parts.append("No recent source changes")
        except Exception:  # noqa: BLE001 — preamble block builder: degrade to placeholder text rather than crash CLI
            parts.append("No recent source changes")
        parts.append("")
    parts.extend(beads_block(cwd, ["--status=in_progress", "--limit=3"], "### Active Beads"))
    print("\n".join(parts))


@command_context.command("nx-preflight")
@click.argument("args", nargs=-1)
def nx_preflight(args: tuple[str, ...]) -> None:
    """Print the conexus plugin preflight check output.

    Runs dynamic checks for the nx CLI, nx doctor, the beads CLI, uv, and CLAUDE.md
    agent readiness.  Reports PASS/FAIL/WARN per dependency.
    """
    print(render_nx_preflight(Path.cwd()))


@command_context.command("continuation")
@click.argument("args", nargs=-1)
def continuation(args: tuple[str, ...]) -> None:
    """Print path and mechanical session context for a continuation handoff.

    Computes the dated ``/tmp/nexus-continuation-*.md`` target path and
    gathers working-state context (cwd, branch, HEAD, upstream, ahead/behind,
    git status, recent commits, open PRs, in-progress and ready beads,
    nx-memory titles, feedback-memory filenames).  Does NOT write the handoff
    file -- that is the agent's responsibility via ``## Action`` in the skill.

    The topic is taken from trailing ``args`` (joined with spaces).  When no
    topic is supplied, the current git branch is used as slug.

    Output mirrors the shell block in ``continuation.md`` lines 11-124.
    """
    cwd = Path.cwd()
    topic = " ".join(args).strip()

    # ---- Resolve repo + slug -----------------------------------------------
    repo_safe = _sanitize_slug(cwd.name) or "repo"

    branch = _current_branch(cwd)

    if topic:
        slug = _sanitize_slug(topic) or "session"
        title_topic = topic
    else:
        slug = _sanitize_slug(branch) or "session"
        title_topic = f"current branch {branch}"

    # ---- Compute output path ------------------------------------------------
    from nexus.session import resolve_explicit_session_id  # noqa: PLC0415 — command-local import (session)

    out_dir = _continuation_dir()
    _prune_handoffs_at_write(out_dir)
    out = compute_continuation_path(
        repo_safe=repo_safe,
        slug=slug,
        now=datetime.now(),
        out_dir=out_dir,
        exists=Path.exists,
        session=_sanitize_slug((resolve_explicit_session_id() or "")[:8]),
    )

    # ---- Emit header lines --------------------------------------------------
    print(f"**Target file:** `{out}`")
    print("")
    print(f"**Topic:** {title_topic}")
    print("")

    # ---- Working state ------------------------------------------------------
    print("## Working state")
    print("")
    for line in _git_working_state(cwd):
        print(line)
    print("")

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
    for line in beads_block(cwd, ["--status=in_progress", "--limit=10"], "### In-progress beads"):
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
