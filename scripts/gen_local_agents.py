#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Generate nexus's local copies of the five read-only conexus agents (RDR-261 Phase 2 Step 4).

    uv run python scripts/gen_local_agents.py            # write .claude/agents/nexus-<name>.md for the five
    uv run python scripts/gen_local_agents.py --check    # write nothing; exit 1 naming each copy that differs

Each copy is the plugin agent under ``conexus/agents/`` with exactly these changes, every other byte copied:

* frontmatter ``name:`` becomes ``nexus-<name>``;
* frontmatter gains ``omitClaudeMd: true``, so the agent starts without CLAUDE.md (the project's rules file reaches it
  through the SubagentStart rules hook instead);
* in the two reviewer copies only, ``disallowedTools: [mcp__plugin_sn_serena]`` becomes
  ``[mcp__plugin_sn_serena, Skill]``, which drops the skill listing from their first turn (Sam's accept ruling 1);
* frontmatter gains a YAML comment line naming the source file and its git blob id;
* a name of one of the five agents is renamed to ``nexus-<name>`` where it matches a rename row (R1 to R5) and kept
  where it matches a keep row (K1 to K6). An occurrence that matches no row stops the run with the file and line, so a
  body edit that adds a name forces a row choice before the copies regenerate.

The rows are literal patterns (``ROWS``), so the rule is mechanical. Run it by hand after any change to one of the five
source files; ``tests/test_local_agent_copies.py`` fails develop when a copy differs from what this script would write.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIR = REPO_ROOT / "conexus" / "agents"
DEST_DIR = REPO_ROOT / ".claude" / "agents"

#: The five read-only agents that get a local copy. The code-writing agents keep CLAUDE.md, so they are not copied.
AGENTS: tuple[str, ...] = (
    "code-review-expert",
    "substantive-critic",
    "deep-analyst",
    "codebase-deep-analyzer",
    "test-validator",
)
#: The two reviewer copies, which also disallow the Skill tool.
REVIEWERS: frozenset[str] = frozenset({"code-review-expert", "substantive-critic"})
PREFIX = "nexus-"
_SERENA_ONLY = "disallowedTools: [mcp__plugin_sn_serena]"

_N = "|".join(sorted((re.escape(a) for a in AGENTS), key=len, reverse=True))
_NAME_RE = re.compile(rf"(?<![\w-])(?P<n>{_N})(?![\w-])")


class UnmatchedName(Exception):
    """An occurrence of one of the five names that matches no rename or keep row."""


@dataclass(frozen=True)
class Site:
    """One occurrence of one of the five names in a source body, and the row that decided it."""

    file: str
    line: int
    name: str
    row: str  # R1..R5 rename, K1..K6 keep
    text: str  # the source line

    @property
    def renamed(self) -> bool:
        return self.row.startswith("R")


def _fm_bounds(text: str, what: str) -> tuple[int, int]:
    """Line indexes of the opening and closing frontmatter fences."""
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        raise ValueError(f"{what}: no frontmatter fence")
    for i in range(1, len(lines)):
        if lines[i] == "---":
            return 0, i
    raise ValueError(f"{what}: unterminated frontmatter")


def _classify(line: str, m: re.Match[str], *, in_description: bool) -> str | None:
    """The row for the occurrence ``m`` in ``line``, or None when no row matches."""
    before, after = line[: m.start()], line[m.end():]
    if before.endswith("conexus:"):
        return "R1"
    if in_description and before.endswith("dispatch ") and after.startswith(" alongside it"):
        return "R2"
    if before.endswith(("Dispatch `", "dispatch `")) and after.startswith("`"):
        return "R3"
    if before == "## Next Step: " and after == "":
        return "R4"
    if before.endswith("Use ") and after.startswith((" for", " to")):
        return "R5"
    if before.endswith('agent="') and after.startswith('"'):
        return "K1"
    if before.endswith("attributes this write to the ") and after.startswith(" role"):
        return "K1"
    if before.endswith('created_by="') and after.startswith('"'):
        return "K2"
    if before.endswith('"source_agent": "') and after.startswith('"'):
        return "K3"
    k = before.rfind('tags="')
    if k != -1 and '"' not in before[k + len('tags="'):]:
        return "K4"
    if line.startswith("- **vs "):
        return "K5"
    if before.endswith("the same convention `") and after.startswith("` uses"):
        return "K6"
    if before.endswith("`") and after.startswith("` emits"):
        return "K6"
    if before == "" or before.endswith((" ", "**")):
        if after.startswith((" owns coverage analysis", " findings link to")):
            return "K6"
    return None


def find_sites(name: str, text: str) -> list[Site]:
    """Every occurrence of one of the five names in the source of agent ``name``, past its frontmatter ``name:`` line.

    Raises UnmatchedName, naming the file and line, for an occurrence that matches no row.
    """
    file = f"{name}.md"
    lines = text.split("\n")
    lo, hi = _fm_bounds(text, file)
    sites: list[Site] = []
    for i, line in enumerate(lines):
        in_fm = lo < i < hi
        if in_fm and line == f"name: {name}":
            continue
        for m in _NAME_RE.finditer(line):
            row = _classify(line, m, in_description=in_fm and line.startswith("description:"))
            if row is None:
                raise UnmatchedName(
                    f"{file}:{i + 1}: {m.group('n')!r} matches no rename or keep row (R1-R5, K1-K6 in "
                    f"scripts/gen_local_agents.py); add a row or reword the line: {line.strip()[:120]}"
                )
            sites.append(Site(file, i + 1, m.group("n"), row, line))
    return sites


def blob_id(data: bytes) -> str:
    """The git blob id of ``data`` (LF line ends, as git stores them)."""
    data = data.replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def render(name: str, source: bytes) -> str:
    """The text of ``.claude/agents/nexus-<name>.md`` for the plugin agent ``name`` whose file bytes are ``source``."""
    text = source.decode("utf-8").replace("\r\n", "\n")
    file = f"{name}.md"
    sites = find_sites(name, text)  # raises first, before any text is built
    lines = text.split("\n")
    lo, hi = _fm_bounds(text, file)
    # body and description renames, per site, right to left within a line so earlier spans stay valid
    by_line: dict[int, list[Site]] = {}
    for s in sites:
        if s.renamed:
            by_line.setdefault(s.line - 1, []).append(s)
    for idx, group in by_line.items():
        line = lines[idx]
        for m in reversed([m for m in _NAME_RE.finditer(line)]):
            row = _classify(line, m, in_description=lo < idx < hi and line.startswith("description:"))
            if row is None or not row.startswith("R"):
                continue
            start = m.start() - len("conexus:") if row == "R1" else m.start()
            line = line[:start] + PREFIX + m.group("n") + line[m.end():]
        lines[idx] = line
    # frontmatter edits
    fm = lines[lo + 1:hi]
    out_fm: list[str] = [
        f"# Generated by scripts/gen_local_agents.py from conexus/agents/{file} (git blob {blob_id(source)}); "
        "do not edit by hand."
    ]
    saw_name = False
    for line in fm:
        if line == f"name: {name}":
            line, saw_name = f"name: {PREFIX}{name}", True
        elif line == _SERENA_ONLY and name in REVIEWERS:
            line = "disallowedTools: [mcp__plugin_sn_serena, Skill]"
        out_fm.append(line)
    if not saw_name:
        raise ValueError(f"{file}: no 'name: {name}' line in the frontmatter")
    if name in REVIEWERS and "disallowedTools: [mcp__plugin_sn_serena, Skill]" not in out_fm:
        raise ValueError(f"{file}: reviewer frontmatter has no '{_SERENA_ONLY}' line to extend")
    out_fm.append("omitClaudeMd: true")
    return "\n".join(["---", *out_fm, *lines[hi:]])


def render_all(source_dir: Path = SOURCE_DIR) -> dict[str, str]:
    """``{copy file name: text}`` for the five agents."""
    return {f"{PREFIX}{n}.md": render(n, (source_dir / f"{n}.md").read_bytes()) for n in AGENTS}


def check(source_dir: Path = SOURCE_DIR, dest_dir: Path = DEST_DIR) -> list[str]:
    """What differs between the copies on disk and what the generator would write; empty when they agree."""
    want = render_all(source_dir)
    problems: list[str] = []
    for fname, text in want.items():
        path = dest_dir / fname
        if not path.is_file():
            problems.append(f"{fname}: missing")
        elif path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8") != text:
            problems.append(f"{fname}: differs from what scripts/gen_local_agents.py writes")
    if dest_dir.is_dir():
        for path in sorted(dest_dir.glob(f"{PREFIX}*")):
            if path.name not in want:
                problems.append(f"{path.name}: not one of the five copies the generator writes")
    return problems


def write_all(source_dir: Path = SOURCE_DIR, dest_dir: Path = DEST_DIR) -> list[str]:
    """Write the five copies; the names of the files whose content changed."""
    changed: list[str] = []
    dest_dir.mkdir(parents=True, exist_ok=True)
    for fname, text in render_all(source_dir).items():
        path = dest_dir / fname
        data = text.encode("utf-8")
        if not path.is_file() or path.read_bytes() != data:
            path.write_bytes(data)
            changed.append(fname)
    return changed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="write nothing; exit 1 naming each copy that differs")
    ap.add_argument("--source-dir", type=Path, default=SOURCE_DIR)
    ap.add_argument("--dest-dir", type=Path, default=DEST_DIR)
    args = ap.parse_args(argv)
    try:
        if args.check:
            problems = check(args.source_dir, args.dest_dir)
            for p in problems:
                sys.stderr.write(p + "\n")
            if problems:
                return 1
            sys.stdout.write(f"{len(AGENTS)} copies agree with their sources\n")
            return 0
        changed = write_all(args.source_dir, args.dest_dir)
    except (UnmatchedName, ValueError, OSError) as exc:
        sys.stderr.write(f"gen_local_agents: {exc}\n")
        return 2
    sys.stdout.write(f"wrote {len(changed)} of {len(AGENTS)} copies" + (": " + ", ".join(changed) if changed else "") + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
