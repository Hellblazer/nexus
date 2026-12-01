# SPDX-License-Identifier: AGPL-3.0-or-later
"""The constraints the engine's Liquibase changelogs put on a table, read from the changelogs (nexus-clfse.3).

``scan({"pdf_pages", ...})`` walks ``db.changelog-master.xml`` in include order, takes the SQL of every ``<sql>`` body
(never a ``<rollback>``, never a comment, never a dollar-quoted function body) and replays the statements that make or
unmake a constraint, so the answer is the net set a fresh migration leaves, not every constraint that ever existed.
Keys are ``<table>:<kind>:<name>`` as ``nexus.db.fake_engine.constraints`` defines them.

What it reads: ``CREATE TABLE`` (column NOT NULL, inline and named table constraints), ``ALTER TABLE`` ``ADD CONSTRAINT``
(PRIMARY KEY, UNIQUE, FOREIGN KEY, CHECK), ``ADD COLUMN ... NOT NULL``, ``ALTER COLUMN ... SET/DROP NOT NULL``,
``DROP CONSTRAINT``, ``DROP COLUMN``, ``RENAME CONSTRAINT``, ``CREATE UNIQUE INDEX``, ``DROP INDEX``, ``DROP TABLE``.

What it cannot read, and says so: a statement that touches a tracked table in a shape it does not parse (a rename of
the table, a partition attach) lands in ``Scan.unparsed``, and the parity test fails on it. DDL that a function builds at
run time (``EXECUTE format(...)``) is invisible by construction; the engine's own Java tests pin those.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path

CHANGELOG_DIR = Path(__file__).resolve().parents[1] / "service" / "src" / "main" / "resources" / "db" / "changelog"

_XML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_ROLLBACK = re.compile(r"<rollback\b.*?</rollback>", re.S)
_COMMENT_TAG = re.compile(r"<comment\b.*?</comment>", re.S)
_SQL_BODY = re.compile(r"<sql\b[^>]*>(.*?)</sql>", re.S)
_INCLUDE = re.compile(r'<include\s+file="db/changelog/([^"]+)"')
_DOLLAR_BODY = re.compile(r"\$(\w*)\$.*?\$\1\$", re.S)
_SQL_LINE_COMMENT = re.compile(r"--[^\n]*")
_SQL_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_STRING = re.compile(r"'(?:[^']|'')*'")

_T = r'(?:nexus\.)?"?(?P<t>\w+)"?'
_KINDS = ("pk", "unique", "unique_index", "fk", "check")


@dataclass
class Scan:
    constraints: dict[str, str] = field(default_factory=dict)
    #: statements that name a tracked table in a shape the scan does not read: (file, statement)
    unparsed: list[tuple[str, str]] = field(default_factory=list)
    #: how many changelog files and statements were read, for the parity test's non-vacuity floor
    files: int = 0
    statements: int = 0

    def of(self, table: str) -> dict[str, str]:
        return {k: v for k, v in self.constraints.items() if k.split(":", 1)[0] == table}


def _sql_statements(xml: str) -> list[str]:
    xml = _ROLLBACK.sub("", _COMMENT_TAG.sub("", _XML_COMMENT.sub("", xml)))
    out: list[str] = []
    for body in _SQL_BODY.findall(xml):
        text = html.unescape(body)
        text = _DOLLAR_BODY.sub("$$$$", _SQL_BLOCK_COMMENT.sub(" ", _SQL_LINE_COMMENT.sub(" ", text)))
        text = _STRING.sub("''", text)
        for stmt in text.split(";"):
            stmt = " ".join(stmt.split())
            if stmt:
                out.append(stmt)
    return out


def _top_level_split(text: str, sep: str = ",") -> list[str]:
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def _cols(text: str) -> str:
    m = re.search(r"\(([^()]*)\)", text)
    return "(" + ",".join(c.strip().strip('"') for c in (m.group(1) if m else "").split(",")) + ")"


def _constraint_of(item: str) -> tuple[str, str, str] | None:
    """``(kind, name or '', detail)`` for a table-constraint clause, else ``None``."""
    m = re.match(r"(?:CONSTRAINT\s+\"?(?P<n>\w+)\"?\s+)?(?P<body>(?:PRIMARY\s+KEY|UNIQUE|FOREIGN\s+KEY|CHECK)\b.*)$", item, re.I)
    if not m:
        return None
    body = m.group("body")
    head = body.split("(", 1)[0].strip().upper()
    kind = {"PRIMARY KEY": "pk", "UNIQUE": "unique", "FOREIGN KEY": "fk", "CHECK": "check"}[" ".join(head.split())]
    return kind, m.group("n") or "", body


def _put(state: dict[str, str], table: str, kind: str, name: str, detail: str) -> None:
    state[f"{table}:{kind}:{name or 'unnamed' + _cols(detail)}"] = " ".join(detail.split())


def _drop_named(state: dict[str, str], table: str | None, name: str, kinds: tuple[str, ...]) -> None:
    for k in list(state):
        t, kind, n = k.split(":", 2)
        if n == name and kind in kinds and (table is None or t == table):
            del state[k]


def _column_def(state: dict[str, str], table: str, item: str) -> None:
    m = re.match(r'"?(\w+)"?\s+(.*)$', item)
    if not m:
        return
    col, rest = m.group(1), m.group(2)
    if re.search(r"\bNOT\s+NULL\b", rest, re.I):
        state[f"{table}:notnull:{col}"] = "NOT NULL"
    if re.search(r"\bPRIMARY\s+KEY\b", rest, re.I):
        _put(state, table, "pk", "", f"PRIMARY KEY ({col})")
    if re.search(r"\bUNIQUE\b", rest, re.I):
        _put(state, table, "unique", "", f"UNIQUE ({col})")
    if re.search(r"\bREFERENCES\b", rest, re.I):
        _put(state, table, "fk", "", f"FOREIGN KEY ({col}) {rest[rest.upper().index('REFERENCES'):]}")


def _apply(stmt: str, state: dict[str, str], tracked: set[str], scan: Scan, file: str) -> None:
    def tracked_mention() -> bool:
        return any(re.search(rf"(?<!\w){re.escape(t)}\b", stmt) for t in tracked)

    if re.search(r"(?i)\b(?:TABLE|INDEX|ON)\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?(?!nexus\.)\"?[a-z_]+\"?\.\"?\w+", stmt):
        return  # another schema's table (staging.*, pg_catalog.*): the engine's contract is the nexus schema

    if m := re.match(rf"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{_T}\s*\((?P<body>.*)\)\s*(?:PARTITION\s+BY.*)?$", stmt, re.I):
        table = m.group("t")
        for k in [k for k in state if k.split(":", 1)[0] == table]:
            del state[k]
        for item in _top_level_split(m.group("body")):
            if parsed := _constraint_of(item):
                _put(state, table, parsed[0], parsed[1], parsed[2])
            elif not re.match(r"(LIKE|EXCLUDE)\b", item, re.I):
                _column_def(state, table, item)
        return
    if m := re.match(rf"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?{_T}\s+(?P<actions>.*)$", stmt, re.I):
        table, actions = m.group("t"), m.group("actions")
        for action in _top_level_split(actions):
            if re.match(r"(ENABLE|DISABLE|FORCE|NO\s+FORCE|OWNER|SET\s+(?!NOT)|RESET|REPLICA|CLUSTER|VALIDATE)\b", action, re.I) and not re.match(r"ALTER", action, re.I):
                continue
            if am := re.match(r"ADD\s+(?P<c>CONSTRAINT\b.*|(?:PRIMARY\s+KEY|UNIQUE|FOREIGN\s+KEY|CHECK)\b.*)$", action, re.I):
                if parsed := _constraint_of(am.group("c")):
                    _put(state, table, parsed[0], parsed[1], parsed[2])
                    continue
            if am := re.match(r'ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?(?P<d>.*)$', action, re.I):
                _column_def(state, table, am.group("d"))
                continue
            if am := re.match(r'ALTER\s+(?:COLUMN\s+)?"?(?P<c>\w+)"?\s+SET\s+NOT\s+NULL$', action, re.I):
                state[f"{table}:notnull:{am.group('c')}"] = "NOT NULL"
                continue
            if am := re.match(r'ALTER\s+(?:COLUMN\s+)?"?(?P<c>\w+)"?\s+DROP\s+NOT\s+NULL$', action, re.I):
                state.pop(f"{table}:notnull:{am.group('c')}", None)
                continue
            if re.match(r"ALTER\s+(?:COLUMN\s+)?\"?\w+\"?\s+(SET|DROP|TYPE|ADD|RESTART|SET\s+DATA)\b", action, re.I):
                continue  # default, identity, type, statistics: no constraint moves
            if am := re.match(r'DROP\s+CONSTRAINT\s+(?:IF\s+EXISTS\s+)?"?(?P<n>\w+)"?', action, re.I):
                _drop_named(state, table, am.group("n"), ("pk", "unique", "fk", "check"))
                continue
            if am := re.match(r'DROP\s+COLUMN\s+(?:IF\s+EXISTS\s+)?"?(?P<c>\w+)"?', action, re.I):
                state.pop(f"{table}:notnull:{am.group('c')}", None)
                continue
            if am := re.match(r'RENAME\s+CONSTRAINT\s+"?(?P<a>\w+)"?\s+TO\s+"?(?P<b>\w+)"?', action, re.I):
                for k in [k for k in state if k.startswith(f"{table}:") and k.split(":", 2)[2] == am.group("a")]:
                    kind = k.split(":", 2)[1]
                    state[f"{table}:{kind}:{am.group('b')}"] = state.pop(k)
                continue
            if tracked_mention() and table in tracked:
                scan.unparsed.append((file, stmt))
        return
    if m := re.match(rf"CREATE\s+UNIQUE\s+INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?(?:nexus\.)?\"?(?P<n>\w+)\"?\s+ON\s+(?:ONLY\s+)?{_T}\s*(?:USING\s+\w+\s*)?(?P<rest>.*)$", stmt, re.I):
        state[f"{m.group('t')}:unique_index:{m.group('n')}"] = " ".join(m.group("rest").split())
        return
    if m := re.match(r"DROP\s+INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+EXISTS\s+)?(?P<names>.*?)(?:\s+(?:CASCADE|RESTRICT))?$", stmt, re.I):
        for name in m.group("names").split(","):
            _drop_named(state, None, name.strip().removeprefix("nexus.").strip('"'), ("unique_index",))
        return
    if m := re.match(rf"DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?P<names>.*?)(?:\s+(?:CASCADE|RESTRICT))?$", stmt, re.I):
        for name in m.group("names").split(","):
            t = name.strip().removeprefix("nexus.").strip('"')
            for k in [k for k in state if k.split(":", 1)[0] == t]:
                del state[k]
        return
    if re.match(r"(ALTER\s+INDEX|ALTER\s+TABLE)\b", stmt, re.I) and tracked_mention():
        scan.unparsed.append((file, stmt))


def scan(tracked: set[str] | frozenset[str], changelog_dir: Path = CHANGELOG_DIR) -> Scan:
    """The net constraints of every table, with ``unparsed`` filled for statements that touch a *tracked* one."""
    result = Scan()
    master = _XML_COMMENT.sub("", (changelog_dir / "db.changelog-master.xml").read_text(encoding="utf-8"))
    for name in _INCLUDE.findall(master):
        path = changelog_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"master includes {name!r}, which is not in {changelog_dir}")
        result.files += 1
        for stmt in _sql_statements(path.read_text(encoding="utf-8")):
            result.statements += 1
            _apply(stmt, result.constraints, set(tracked), result, name)
    return result
