#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read and validate the three header lines of a check module (RDR-258 Phase 0 step 4, nexus-2jomg.1).

A check module is any module that is not a product test: a ``lint`` or ``census`` pytest module, a gate or ratchet
script, a vacuity floor. Each one opens with three comment lines::

    # owner: <area that keeps it>
    # guards: <incident or bead id>[, <id>...]; <comma-separated paths of the guarded thing>
    # class: U | A

``class: U`` guards a failure a user can receive; ``class: A`` is everything else (docs/agents/check-classes.md has the
rule and the owner vocabulary). The ``guards:`` paths name the guarded thing, never the check's own ceiling, ledger or
allowlist file: the value report counts a guard catch when a fix touched those paths.

No test and no gate fails on a missing or malformed header (RDR-258: a gate to police the gates would repeat Gap 2).
This module only reads. Every problem it finds is a :class:`Finding` for the report to list, never a failure. Finding kinds:
``missing``, ``duplicate`` and ``malformed`` (the header cannot be read, so ``header`` is None); and, with the header kept,
``unknown_owner`` (not in :data:`OWNERS`), ``guard_path_names_ledger`` (a guards path is itself a ceiling, ledger,
allowlist or exceptions file), and, when a root is given, ``guard_path_missing`` (a guards path is not in the tree) and
``guard_path_contains_own_ledger`` (a guards directory holds a ceiling, ledger or allowlist file the module's own text
names). The two ledger findings are heuristics from file names; a guards directory that merely holds some other check's
ledger is not flagged, because the header alone cannot say whose it is. :func:`parse_header` takes ``(path, text)`` and touches no file, so a report can run it over a
historical tree (``git show <sha>:<path>``). :func:`check_modules` and :func:`read_headers` walk a repo root. Nothing here
imports a check module.

Which files are check modules (the rule, in three parts; :func:`check_modules`):

1. a ``tests/`` Python file that applies ``pytest.mark.lint`` or ``pytest.mark.census`` anywhere (the rule
   ``scripts/meta_tests.py`` uses);
2. a path listed in ``scripts/check-modules.txt`` (the gates and ratchets a marker cannot find);
3. a file under ``scripts/`` or ``tests/`` that already carries a ``class:`` header line.

A check that has no header and is neither marked nor listed is not seen. Add it to the list when it lands.

Stdlib only.
"""
from __future__ import annotations

import ast
import re
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

#: The header fields, in the order the RDR names them.
FIELDS: tuple[str, ...] = ("owner", "guards", "class")
#: The class values.
CLASSES: frozenset[str] = frozenset({"U", "A"})
#: The owner list (docs/agents/check-classes.md). An owner outside it is a non-gating ``unknown_owner`` finding.
OWNERS: frozenset[str] = frozenset({"engine", "client", "plugin", "release", "ci", "test-harness", "docs", "windows"})
#: Finding kinds that leave the header unreadable (``header`` is None).
STRUCTURAL_KINDS: frozenset[str] = frozenset({"missing", "duplicate", "malformed"})
#: The committed list of checks no marker finds, relative to the repo root.
INVENTORY_LIST = "scripts/check-modules.txt"
#: Pytest marks that make a test module a check module.
CHECK_MARKS: tuple[str, ...] = ("lint", "census")

_HEADER_LINE = re.compile(r"^(?:#|//)\s*(owner|guards|class)\s*:\s*(.*?)\s*$")
_COMMENT_OR_BLANK = re.compile(r"^\s*(?:#|//|$)")
_OWNER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_PATH = re.compile(r"^[^\s,;]+$")
#: A file name that is a check's own ceiling, ledger, allowlist or exceptions list: a guards path must not name one.
_LEDGER_NAME = re.compile(r"(ceiling|allowlist|exceptions|ledger|pending_release)[^/]*\.(toml|txt|md|tsv|json)$", re.IGNORECASE)


@dataclass(frozen=True)
class Header:
    """A module's three header lines, parsed."""

    owner: str
    guard_ids: tuple[str, ...]
    guard_paths: tuple[str, ...]
    klass: str


@dataclass(frozen=True)
class Finding:
    """A header problem. ``field`` is one of FIELDS; ``kind`` is ``missing``, ``malformed`` or ``duplicate``."""

    path: str
    field: str
    kind: str
    detail: str


@dataclass(frozen=True)
class HeaderResult:
    """One record per check module: the parsed header (None when any field failed) and the findings."""

    path: str
    header: Header | None
    findings: tuple[Finding, ...]

    @property
    def ok(self) -> bool:
        """True when the header reads and nothing is worth listing."""
        return self.header is not None and not self.findings


def _leading_comment_lines(text: str) -> list[str]:
    """The file's leading block of comment and blank lines (shebang and SPDX line included), up to the first code or docstring."""
    out: list[str] = []
    for line in text.splitlines():
        if not _COMMENT_OR_BLANK.match(line):
            break
        out.append(line)
    return out


def _parse_guards(value: str) -> tuple[tuple[str, ...], tuple[str, ...], str | None]:
    """Split ``<ids>; <paths>``. Returns (ids, paths, problem)."""
    if ";" not in value:
        return (), (), "needs '<id>[, <id>...]; <path>[, <path>...]' (no ';' found)"
    left, right = value.split(";", 1)
    ids = tuple(p.strip() for p in left.split(",") if p.strip())
    paths = tuple(p.strip() for p in right.split(",") if p.strip())
    if not ids:
        return ids, paths, "no incident or bead id before ';'"
    bad_id = next((i for i in ids if not _ID.match(i)), None)
    if bad_id:
        return ids, paths, f"id {bad_id!r} is not a single token"
    if not paths:
        return ids, paths, "no path after ';'"
    bad_path = next((p for p in paths if not _PATH.match(p)), None)
    if bad_path:
        return ids, paths, f"path {bad_path!r} holds whitespace"
    return ids, paths, None


def parse_header(path: str, text: str) -> HeaderResult:
    """Read the three header lines from ``text`` (the module's content, whatever tree it came from).

    The lines must sit in the file's leading comment block, so a ``# class:`` inside a docstring or code does not count.
    """
    found: dict[str, list[str]] = {f: [] for f in FIELDS}
    for line in _leading_comment_lines(text):
        m = _HEADER_LINE.match(line)
        if m:
            found[m.group(1)].append(m.group(2))
    findings: list[Finding] = []
    owner = ""
    ids: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    klass = ""
    for fld in FIELDS:
        values = found[fld]
        if not values:
            findings.append(Finding(path, fld, "missing", f"no '# {fld}:' line in the leading comment block"))
            continue
        if len(values) > 1:
            findings.append(Finding(path, fld, "duplicate", f"{len(values)} '# {fld}:' lines"))
            continue
        value = values[0]
        if fld == "owner":
            if _OWNER.match(value):
                owner = value
            else:
                findings.append(Finding(path, fld, "malformed", f"owner {value!r} is empty or not a single token"))
        elif fld == "class":
            if value in CLASSES:
                klass = value
            else:
                findings.append(Finding(path, fld, "malformed", f"class {value!r} is not U or A"))
        else:
            ids, paths, problem = _parse_guards(value)
            if problem:
                findings.append(Finding(path, fld, "malformed", problem))
    if findings:
        return HeaderResult(path, None, tuple(findings))
    if owner not in OWNERS:
        findings.append(Finding(path, "owner", "unknown_owner", f"owner {owner!r} is not in the owner list"))
    for gp in paths:
        if _LEDGER_NAME.search(gp.rsplit("/", 1)[-1]):
            findings.append(Finding(path, "guards", "guard_path_names_ledger", f"{gp!r} looks like the check's own ledger, ceiling or allowlist"))
    return HeaderResult(path, Header(owner, ids, paths, klass), tuple(findings))


def root_findings(result: HeaderResult, text: str, root: str | Path) -> tuple[Finding, ...]:
    """The findings that need a checkout: a guards path that is missing, or a guards directory holding the module's own ledger.

    ``text`` is the module's own text. A guards directory is flagged when a file in it (to depth four) has a ledger-style
    name that the module's text also names; a ceiling that belongs to another check is not flagged.
    """
    if result.header is None:
        return ()
    base = Path(root)
    found: list[Finding] = []
    for gp in result.header.guard_paths:
        target = base / gp
        if not target.exists():
            found.append(Finding(result.path, "guards", "guard_path_missing", f"{gp!r} is not in the tree"))
            continue
        if not target.is_dir():
            continue
        for f in target.rglob("*"):
            if f.is_file() and f.relative_to(base).as_posix() != result.path and len(f.relative_to(target).parts) <= 4 \
                    and _LEDGER_NAME.search(f.name) and f.name in text:
                found.append(Finding(result.path, "guards", "guard_path_contains_own_ledger",
                                     f"{gp!r} holds {f.relative_to(base).as_posix()}, which the module names"))
                break
    return tuple(found)


def _applies_check_mark(text: str) -> bool:
    if not any(f"mark.{m}" in text for m in CHECK_MARKS):
        return False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return False
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr in CHECK_MARKS
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "mark"
        ):
            return True
    return False


def listed_modules(text: str) -> list[str]:
    """The paths in the text of ``scripts/check-modules.txt``: one per line, ``#`` starts a comment."""
    out: list[str] = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def check_modules(root: str | Path) -> list[str]:
    """Repo-relative paths of every check module under ``root``, sorted (the three-part rule in the module docstring)."""
    base = Path(root)
    found: set[str] = set()
    for sub in ("tests", "scripts"):
        for p in sorted((base / sub).rglob("*")):
            if not p.is_file() or "__pycache__" in p.parts or p.suffix not in {".py", ".sh"}:
                continue
            rel = p.relative_to(base).as_posix()
            text = _read(p)
            if text is None:
                continue
            is_test = sub == "tests" and p.suffix == ".py" and (p.name.startswith("test_") or p.name.endswith("_test.py"))
            if is_test and _applies_check_mark(text):
                found.add(rel)
            elif any(m.group(1) == "class" for line in _leading_comment_lines(text) if (m := _HEADER_LINE.match(line))):
                found.add(rel)
    listing = _read(base / INVENTORY_LIST)
    if listing is not None:
        for rel in listed_modules(listing):
            if (base / rel).is_file():
                found.add(rel)
    return sorted(found)


def read_headers(root: str | Path, paths: Iterable[str] | None = None) -> list[HeaderResult]:
    """One :class:`HeaderResult` per check module: every module under ``root``, or just ``paths`` (repo-relative)."""
    base = Path(root)
    chosen = list(paths) if paths is not None else check_modules(base)
    out: list[HeaderResult] = []
    for rel in chosen:
        text = _read(base / rel)
        if text is None:
            out.append(HeaderResult(rel, None, (Finding(rel, "owner", "missing", "file unreadable"),)))
            continue
        r = parse_header(rel, text)
        extra = root_findings(r, text, base)
        out.append(HeaderResult(r.path, r.header, r.findings + extra) if extra else r)
    return out


def read_header_texts(texts: Mapping[str, str]) -> list[HeaderResult]:
    """Parse a ``{path: text}`` mapping, for a historical tree read through ``git show <sha>:<path>``."""
    return [parse_header(p, t) for p, t in sorted(texts.items())]


def main(argv: list[str] | None = None) -> int:
    """Print one line per check module: ``ok`` or its findings. Always exits 0: a header finding is a report line, not a failure."""
    import sys

    args = argv if argv is not None else sys.argv[1:]
    root = Path(args[0]) if args else Path(__file__).resolve().parents[1]
    results = read_headers(root)
    unreadable = flagged = 0
    for r in results:
        if r.ok:
            continue
        if r.header is None:
            unreadable += 1
        else:
            flagged += 1
        for f in r.findings:
            print(f"{f.path}: {f.field} {f.kind}: {f.detail}")
    print(f"{len(results)} check modules, {unreadable} without a complete header, {flagged} with a finding")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
