# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-sby49; src/nexus/memory_curate/gate_ttl.py,src/nexus/health.py,src/nexus/db/t1.py
# class: A
"""CLI text a user reads names no person of the project (nexus-sby49, the plugin leak audit R6 to R8).

Three messages named Sam or Hal: the memory gate's missing-dry-run error, two ``nx doctor`` details about a leftover SQLite file,
and the retired ``NX_T1_ISOLATED`` error. A string constant (not a docstring) in those modules is held to the lexicon; the
class-wide check over the plugin's output is the behaviour leg's (``tests/e2e/lib/plugin_behaviour.py``).
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = ("src/nexus/memory_curate/gate_ttl.py", "src/nexus/health.py", "src/nexus/db/t1.py")
PERSON = re.compile(r"\b(?:Sam|Hal)\b")


def _strings(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    return [(n.lineno, n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


@pytest.mark.parametrize("rel", FILES)
def test_a_user_facing_string_names_no_person(rel: str) -> None:
    strings = _strings(ROOT / rel)
    assert len(strings) > 50, f"{rel}: only {len(strings)} string constants examined; a scan of nothing is not a pass"
    found = [f"{rel}:{line}: {text[:80]!r}" for line, text in strings if PERSON.search(text)]
    assert not found, found


def test_the_retired_t1_error_cites_no_person_and_no_bead(monkeypatch) -> None:
    from nexus.db import t1

    monkeypatch.setenv("NX_T1_ISOLATED", "1")
    with pytest.raises(t1.T1IsolatedLegRetiredError) as err:
        t1._raise_if_t1_isolated_requested()
    assert not PERSON.search(str(err.value)) and "nexus-4lkmz" not in str(err.value)
    assert "NX_T1_ISOLATED is retired" in str(err.value) and "unset NX_T1_ISOLATED" in str(err.value)


def test_the_routing_readme_names_no_person_and_no_bead() -> None:
    """The routing hooks' maintainer README no longer ships with the hooks: it lives in docs/ (nexus-sby49 R9, D8)."""
    text = (ROOT / "docs" / "plugin-routing-hooks.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) > 100, "the README was not read"
    found = [ln for ln in text.splitlines() if PERSON.search(ln) or re.search(r"\bnexus-[0-9a-z]{4,6}\b", ln)]
    assert not found, found
