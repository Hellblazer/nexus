#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where a test's whole-tree extension scan starts, read from its source (a helper of select_affected_tests.py).

A test that lints every ``.py`` file under ``src/nexus`` writes ``SRC.rglob("*.py")``. The selector used to read the
pattern alone, so any changed ``.py`` file anywhere selected that test. ``scan_globs`` reads the receiver as well:
when the source spells out where the scan starts (``ROOT / "src" / "nexus"``, a module constant, ``Path(__file__).parent``)
the pattern becomes ``src/nexus/*.py``, and only a change under that directory selects the test.

A receiver the source does not spell out (a function parameter, a loop variable, a name imported from another module)
returns nothing for that call, and the caller keeps the repo-wide pattern. So does a path with a part the source does not
spell out (``ROOT / rel``: ``rel`` could be ``..``) or that climbs (``".."``): the whole path is unknown, not its prefix.

Stdlib only.
"""
from __future__ import annotations

import ast
import re

#: ``rglob("*.py")``, ``rglob("**/*.py")``; a flat ``glob`` counts only with ``**`` in it (it lists one directory otherwise).
_BARE_EXT = re.compile(r"(?:\*\*/)?\*+\.(\w+)")
_RECURSIVE_ATTRS = {"rglob"}
_GLOB_ATTRS = {"glob", "iglob"}
_PATH_CTORS = {"Path", "PurePath", "PurePosixPath", "PosixPath"}
_IDENTITY_ATTRS = {"resolve", "absolute"}
_IDENTITY_FUNCS = {"abspath", "realpath"}

Roots = set[tuple[str, ...]]


def _segments(text: str) -> tuple[str, ...] | None:
    """The segments of a relative path string; None for an absolute path or one with a ``..`` part (where it ends is not ours to guess)."""
    if text.startswith("/"):
        return None
    parts = [p for p in text.split("/") if p not in ("", ".")]
    return None if ".." in parts else tuple(parts)


def _pop(roots: Roots, count: int) -> Roots | None:
    out: Roots = set()
    for r in roots:
        if len(r) < count:
            return None  # above the repository
        out.add(r[: len(r) - count])
    return out


class _Scope:
    """The names a module assigns, and the ones it binds some other way (a parameter, a loop variable, an import)."""

    def __init__(self, tree: ast.AST, rel: str) -> None:
        self.file = tuple(rel.split("/"))
        self.assigns: dict[str, list[ast.expr]] = {}
        self.opaque: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.arg):
                self.opaque.add(node.arg)
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                self.assigns.setdefault(node.targets[0].id, []).append(node.value)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                self.assigns.setdefault(node.target.id, []).append(node.value)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                self.opaque.update((a.asname or a.name).split(".")[0] for a in node.names)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
                if node.name:  # a def, a class, ``except E as name``, a match capture
                    self.opaque.add(node.name)
            elif isinstance(node, ast.MatchMapping) and node.rest:
                self.opaque.add(node.rest)
            if isinstance(node, (ast.Assign, ast.For, ast.AsyncFor, ast.comprehension, ast.With, ast.AsyncWith, ast.AugAssign, ast.NamedExpr)):
                self._bind_others(node)

    def _bind_others(self, node: ast.AST) -> None:
        """A name bound by anything but a plain ``NAME = value`` has no one value we can read."""
        if isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                return
            targets = node.targets
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            targets = [node.target]
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            targets = [i.optional_vars for i in node.items if i.optional_vars is not None]
        elif isinstance(node, (ast.AugAssign, ast.NamedExpr)):
            targets = [node.target]
        else:
            return
        for t in targets:
            self.opaque.update(n.id for n in ast.walk(t) if isinstance(n, ast.Name))

    def text(self, node: ast.AST, seen: frozenset[str] = frozenset()) -> str | None:
        """The string an expression spells out: a literal, a ``+`` of such, an f-string with no field, a module constant."""
        if isinstance(node, ast.Constant):
            return node.value if isinstance(node.value, str) else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = self.text(node.left, seen), self.text(node.right, seen)
            return left + right if left is not None and right is not None else None
        if isinstance(node, ast.JoinedStr):
            consts = [v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)]
            return "".join(consts) if len(consts) == len(node.values) else None
        if isinstance(node, ast.Name):
            values = self._values(node.id, seen)
            if values is None:
                return None
            texts = {self.text(v, seen | {node.id}) for v in values}
            return texts.pop() if len(texts) == 1 and None not in texts else None
        return None

    def _values(self, name: str, seen: frozenset[str]) -> list[ast.expr] | None:
        if name in self.opaque or name in seen or name not in self.assigns:
            return None
        return self.assigns[name]

    def joined(self, base: Roots, parts: list[ast.expr], seen: frozenset[str]) -> Roots | None:
        """``base`` joined with parts that each spell out a string; None when one does not (or has a ``..``)."""
        out = base
        for p in parts:
            t = self.text(p, seen)
            segs = _segments(t) if t is not None else None
            if segs is None:
                return None
            out = {r + segs for r in out}
        return out

    def path(self, node: ast.AST, seen: frozenset[str] = frozenset()) -> Roots | None:
        """The repo-relative directories an expression can be (a set: a name assigned twice is each of its values)."""
        if isinstance(node, ast.Name):
            if node.id == "__file__":
                return {self.file}
            values = self._values(node.id, seen)
            if values is None:
                return None
            out: Roots = set()
            for v in values:
                got = self.path(v, seen | {node.id})
                if got is None:
                    return None
                out |= got
            return out
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            base = self.path(node.value, seen)
            return _pop(base, 1) if base is not None else None
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
            idx = node.slice
            base = self.path(node.value.value, seen)
            if base is not None and isinstance(idx, ast.Constant) and isinstance(idx.value, int) and idx.value >= 0:
                return _pop(base, idx.value + 1)
            return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            base = self.path(node.left, seen)
            return self.joined(base, [node.right], seen) if base is not None else None
        if isinstance(node, ast.Call):
            return self._call(node, seen)
        return None

    def _call(self, call: ast.Call, seen: frozenset[str]) -> Roots | None:
        fn = call.func
        name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
        if name in _PATH_CTORS:
            if not call.args:
                return {()}
            first = call.args[0]
            base = self.path(first, seen)
            if base is None:
                t = self.text(first, seen)
                segs = _segments(t) if t is not None else None
                if segs is None:
                    return None
                base = {segs}
            return self.joined(base, list(call.args[1:]), seen)
        if isinstance(fn, ast.Attribute):
            if name in _IDENTITY_ATTRS:
                return self.path(fn.value, seen)
            if name == "joinpath":
                base = self.path(fn.value, seen)
                return self.joined(base, list(call.args), seen) if base is not None else None
            if name == "cwd":
                return {()}
        if name in _IDENTITY_FUNCS and call.args:
            return self.path(call.args[0], seen)
        if name == "dirname" and call.args:
            base = self.path(call.args[0], seen)
            return _pop(base, 1) if base is not None else None
        return None


def _below_root(roots: Roots | None) -> bool:
    return bool(roots) and () not in (roots or set())


def _has_unscoped_walk(tree: ast.AST, scope: _Scope) -> bool:
    """True when the file walks a tree the source does not scope to a directory below the repo root, with a pattern that is not
    a bare-extension glob of another type (``root.rglob("*")`` plus a suffix filter, ``os.walk(x)``, a pattern held in a variable).
    Such a walk can read ``.py`` files anywhere, so no ``.py`` scan of the same file may narrow itself (the retired-command
    callers lint scans ``src/nexus/commands`` with one walk and every caller scope with another)."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Attribute) and fn.attr == "walk":
            if isinstance(fn.value, ast.Name) and fn.value.id == "os":
                roots = scope.path(node.args[0]) if node.args else None
            else:  # ``ast.walk(tree)`` walks a syntax tree; only ``Path.walk()`` on a path the source spells out is a file walk
                roots = scope.path(fn.value)
                if roots is None:
                    continue
        elif isinstance(fn, ast.Attribute) and (fn.attr in _RECURSIVE_ATTRS or (fn.attr in _GLOB_ATTRS and node.args)):
            arg = node.args[0] if node.args else None
            const = arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else None
            if fn.attr in _GLOB_ATTRS and (const is None or "**" not in const):
                continue  # a flat glob lists one directory
            m = _BARE_EXT.fullmatch(const) if const is not None else None
            if m:
                continue  # a bare-extension scan: scoped or repo-wide on its own terms
            roots = scope.path(fn.value)
        else:
            continue
        if not _below_root(roots):
            return True
    return False


def scan_globs(tree: ast.AST, rel: str) -> dict[int, list[str]]:
    """id of each bare-extension pattern constant -> the root-scoped patterns that replace it.

    Only a call whose receiver resolves to a directory below the repo root is scoped; a receiver that is the repo root,
    or that the source does not spell out, is not in the result (the caller keeps the repo-wide pattern).
    """
    scope = _Scope(tree, rel)
    if _has_unscoped_walk(tree, scope):
        return {}
    out: dict[int, list[str]] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args):
            continue
        arg = node.args[0]
        attr = node.func.attr
        if attr not in _RECURSIVE_ATTRS | _GLOB_ATTRS or not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
            continue
        m = _BARE_EXT.fullmatch(arg.value)
        if not m or (attr in _GLOB_ATTRS and "**" not in arg.value):
            continue
        roots = scope.path(node.func.value)
        if not roots or () in roots:
            continue
        out[id(arg)] = sorted(f"{'/'.join(r)}/*.{m.group(1)}" for r in roots)
    return out
