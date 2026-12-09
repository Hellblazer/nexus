# SPDX-License-Identifier: AGPL-3.0-or-later
"""The constraints the engine's Liquibase changelogs put on a table, read from the changelogs (nexus-clfse.3).

``scan({"pdf_pages", ...})`` walks ``db.changelog-master.xml`` in include order, takes the SQL of every ``<sql>`` body
(never a ``<rollback>``, never a comment, never a dollar-quoted function body) and replays the statements that make or
unmake a constraint, so the answer is the net set a fresh migration leaves, not every constraint that ever existed.
Keys are ``<table>:<kind>:<name>`` as ``nexus.db.fake_engine.constraints`` defines them.

What it reads: ``CREATE TABLE`` (column NOT NULL, inline and named table constraints), ``ALTER TABLE`` ``ADD CONSTRAINT``
(PRIMARY KEY, UNIQUE, FOREIGN KEY, CHECK), ``ADD COLUMN ... NOT NULL``, ``ALTER COLUMN ... SET/DROP NOT NULL``,
``DROP CONSTRAINT``, ``DROP COLUMN``, ``RENAME CONSTRAINT``, ``CREATE UNIQUE INDEX``, ``DROP INDEX``, ``DROP TABLE``.

``ADD CONSTRAINT <c> PRIMARY KEY|UNIQUE USING INDEX <idx>`` (vectors-094) promotes an existing unique index: the constraint
takes the index's own columns, resolved from that index's ``CREATE UNIQUE INDEX`` in the changelogs when one is there, else
from the twin the engine builds at run time (``ArbiterTwins.java``, which ``IdUniqueIndexPass`` turns into ``CREATE UNIQUE
INDEX``). The index stops being a separate ``unique_index`` entry: PostgreSQL makes it the constraint's index. An index the
scan cannot resolve, or a partial or expression one (which PostgreSQL refuses for USING INDEX), lands in ``Scan.unparsed``.

A tracked table's run-time twin indexes (``ArbiterTwins`` entries that name an index) are added as ``unique_index`` entries,
since the engine holds them though no changelog creates them; one a promotion spent is not.

What it cannot read, and says so: a statement that touches a tracked table in a shape it does not parse (a rename of
the table, a partition attach) lands in ``Scan.unparsed``, and the parity test fails on it. DDL that a function builds at
run time (``EXECUTE format(...)``) is invisible by construction; the engine's own Java tests pin those.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
CHANGELOG_DIR = _REPO / "service" / "src" / "main" / "resources" / "db" / "changelog"
#: where the unique indexes the engine builds at run time (``IdUniqueIndexPass``) are defined: one ``new ArbiterTwins(...)`` each
TWIN_SOURCE = _REPO / "service" / "src" / "main" / "java" / "dev" / "nexus" / "service" / "datamove" / "ArbiterTwins.java"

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
    #: unique indexes a ``USING INDEX`` promotion made into constraints: the run-time twin of that name is spent
    promoted: set[str] = field(default_factory=set)

    def of(self, table: str) -> dict[str, str]:
        return {k: v for k, v in self.constraints.items() if k.split(":", 1)[0] == table}


_CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)
_DO_BLOCK = re.compile(r"\bDO\s+(?:LANGUAGE\s+\w+\s+)?\$(\w*)\$(.*?)\$\1\$", re.S | re.I)
_DDL_WORDS = re.compile(r"\b(ALTER\s+TABLE|CREATE\s+(?:UNIQUE\s+)?INDEX|CREATE\s+TABLE|DROP\s+(?:TABLE|INDEX|CONSTRAINT|COLUMN))\b", re.I)
#: ``ALTER TABLE t VALIDATE CONSTRAINT c`` finishes a constraint added NOT VALID; it changes no definition
_VALIDATE = re.compile(r"ALTER\s+TABLE\s+\S+\s+VALIDATE\s+CONSTRAINT\s+\S+", re.I)
_LITERAL_MARK = re.compile(r"'\u0001(\d+)\u0001'")
#: a statement that stands for DDL inside a ``DO`` block: ``_apply`` lists it as unparsed when a tracked table is named
DO_DDL_PREFIX = "DO-BLOCK-DDL: "


def _sql_text(body: str) -> str:
    """A ``<sql>`` body as SQL text: a CDATA section is taken as written (its markers dropped, so the first statement is
    not glued to ``<![CDATA[``), the rest has its XML entities decoded."""
    parts, last = [], 0
    for m in _CDATA.finditer(body):
        parts.append(html.unescape(body[last:m.start()]))
        parts.append(m.group(1))
        last = m.end()
    parts.append(html.unescape(body[last:]))
    return "".join(parts)


def _sql_statements(xml: str) -> list[str]:
    """The statements of every ``<sql>`` body, each with its string literals as written.

    Order matters and is tested: rollbacks and comments are cut from the XML first; a ``DO`` block is lifted out whole
    (its DDL is reported, never run on the state); other dollar-quoted bodies go (a function's DDL runs when it is
    called, not when the migration does); string literals are lifted next, so a ``--`` or a ``;`` inside one reads as
    text; only then are SQL comments cut and the text split on ``;``. The literals go back into each statement, because a
    CHECK that was widened is a changed constraint."""
    xml = _ROLLBACK.sub("", _COMMENT_TAG.sub("", _XML_COMMENT.sub("", xml)))
    out: list[str] = []
    for body in _SQL_BODY.findall(xml):
        text = _sql_text(body)
        do_ddl = [" ".join(m.group(2).split()) for m in _DO_BLOCK.finditer(text) if _DDL_WORDS.search(_VALIDATE.sub("", m.group(2)))]
        text = _DOLLAR_BODY.sub("$$", text)
        literals: list[str] = []

        def lift(m: re.Match[str]) -> str:
            literals.append(m.group(0))
            return f"'\u0001{len(literals) - 1}\u0001'"

        text = _STRING.sub(lift, text)
        text = _SQL_BLOCK_COMMENT.sub(" ", _SQL_LINE_COMMENT.sub(" ", text))
        for stmt in text.split(";"):
            stmt = " ".join(stmt.split())
            if stmt:
                out.append(_LITERAL_MARK.sub(lambda m: literals[int(m.group(1))], stmt))
        out.extend(DO_DDL_PREFIX + ddl for ddl in do_ddl)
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


_TWIN_ENTRY = re.compile(
    r'new\s+ArbiterTwins\(\s*"(?P<table>\w+)"\s*,\s*"[^"]*"\s*,\s*"(?P<cols>[^"]*)"\s*,\s*(?P<pred>null|[\w.]+|"[^"]*")\s*,\s*'
    r'(?P<idx>null|"\w+")\s*\)')
_USING_INDEX = re.compile(
    r'ADD\s+(?:CONSTRAINT\s+"?(?P<n>\w+)"?\s+)?(?P<kind>PRIMARY\s+KEY|UNIQUE)\s+USING\s+INDEX\s+"?(?P<idx>\w+)"?', re.I)


def _twin_source_text(source: Path) -> str:
    return _SQL_BLOCK_COMMENT.sub(" ", source.read_text(encoding="utf-8"))


def _twin_indexes(source: Path | None) -> tuple[dict[str, tuple[str, str, str | None]], list[str]]:
    """``(twins, unread)``: index name to ``(table, columns, predicate)`` for the unique indexes the engine builds at run
    time, and a note for each thing the scan could not read (a missing source file, an ``ArbiterTwins(`` entry whose shape
    ``_TWIN_ENTRY`` does not match), so a twin it loses is never lost in silence. ``source=None`` opts out: no twins, no notes."""
    if source is None:
        return {}, []
    if not source.is_file():
        return {}, [f"twin source {source} is missing"]
    text = _twin_source_text(source)
    out: dict[str, tuple[str, str, str | None]] = {}
    unread: list[str] = []
    for start in (m.start() for m in re.finditer(r"new\s+ArbiterTwins\(", text)):
        m = _TWIN_ENTRY.match(text, start)
        if not m:
            unread.append(" ".join(text[start:start + 160].split()))
        elif m.group("idx") != "null":
            out[m.group("idx").strip('"')] = (m.group("table"), m.group("cols"), None if m.group("pred") == "null" else m.group("pred"))
    return out, unread


def _index_columns(rest: str) -> list[str] | None:
    """The plain column names of a ``CREATE UNIQUE INDEX`` tail ``(a, b) [WHERE ...]``; ``None`` for a partial index, an
    expression or an ordering/opclass suffix, none of which ``USING INDEX`` accepts."""
    m = re.match(r"\s*\(([^()]*)\)\s*(?:INCLUDE\b.*)?$", rest, re.I)
    if not m:
        return None
    cols = [c.strip().strip('"') for c in m.group(1).split(",")]
    return cols if all(re.fullmatch(r"\w+", c) for c in cols) else None


def _promote_index(state: dict[str, str], table: str, m: re.Match[str], twins: dict[str, tuple[str, str, str | None]],
                   promoted: set[str]) -> bool:
    """Apply ``ADD [CONSTRAINT c] PRIMARY KEY|UNIQUE USING INDEX idx``; ``False`` when the index's columns cannot be resolved."""
    idx = m.group("idx")
    if (held := state.get(f"{table}:unique_index:{idx}")) is not None:
        cols = _index_columns(held)
    elif idx in twins and twins[idx][0] == table and twins[idx][2] is None:
        cols = [c.strip() for c in twins[idx][1].split(",")]
    else:
        return False
    if not cols:
        return False
    kind = "pk" if m.group("kind").upper().startswith("P") else "unique"
    _put(state, table, kind, m.group("n") or idx, f"{'PRIMARY KEY' if kind == 'pk' else 'UNIQUE'} ({', '.join(cols)})")
    state.pop(f"{table}:unique_index:{idx}", None)  # the index is the constraint's now, under the constraint's name
    promoted.add(idx)
    return True


def _put(state: dict[str, str], table: str, kind: str, name: str, detail: str) -> None:
    state[f"{table}:{kind}:{name or 'unnamed' + _cols(detail)}"] = " ".join(detail.split())


def _drop_named(state: dict[str, str], table: str | None, name: str, kinds: tuple[str, ...]) -> None:
    for k in list(state):
        t, kind, n = k.split(":", 2)
        if n == name and kind in kinds and (table is None or t == table):
            del state[k]


def _drop_column(state: dict[str, str], table: str, column: str) -> None:
    """PostgreSQL drops with a column every index and table constraint that involves it (a CHECK that names it, a UNIQUE or
    PRIMARY KEY or FOREIGN KEY whose columns include it, a partial index whose predicate reads it), and its NOT NULL."""
    state.pop(f"{table}:notnull:{column}", None)
    word = re.compile(rf"(?<!\w){re.escape(column)}(?!\w)")
    for k, definition in list(state.items()):
        t, kind, _ = k.split(":", 2)
        if t != table or kind == "notnull":
            continue
        own = _STRING.sub("''", definition)
        if kind == "fk":  # its own columns precede REFERENCES; the referenced table's columns are another table's
            own = re.split(r"\bREFERENCES\b", own, maxsplit=1, flags=re.I)[0]
        if word.search(own):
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


def _apply(stmt: str, state: dict[str, str], tracked: set[str], scan: Scan, file: str,
           twins: dict[str, tuple[str, str, str | None]] | None = None) -> None:
    bare = _STRING.sub("''", stmt)  # for reading the shape of a statement: its literals are not its words

    def tracked_mention() -> bool:
        return any(re.search(rf"(?<!\w){re.escape(t)}\b", bare) for t in tracked)

    if stmt.startswith(DO_DDL_PREFIX):  # DDL a DO block runs: never read, never silent
        if tracked_mention():
            scan.unparsed.append((file, stmt))
        return
    if re.search(r"(?i)\b(?:TABLE|INDEX|ON)\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?(?!nexus\.)\"?[a-z_]+\"?\.\"?\w+", bare):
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
            if am := _USING_INDEX.match(action):
                if not _promote_index(state, table, am, twins or {}, scan.promoted) and table in tracked:
                    scan.unparsed.append((file, stmt))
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
                _drop_column(state, table, am.group("c"))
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


def scan(tracked: set[str] | frozenset[str], changelog_dir: Path = CHANGELOG_DIR, twin_source: Path | None = TWIN_SOURCE) -> Scan:
    """The net constraints of every table, with ``unparsed`` filled for statements that touch a *tracked* one."""
    result = Scan()
    twins, unread = _twin_indexes(twin_source)
    result.unparsed.extend((TWIN_SOURCE.name, note) for note in unread)
    master = _XML_COMMENT.sub("", (changelog_dir / "db.changelog-master.xml").read_text(encoding="utf-8"))
    for name in _INCLUDE.findall(master):
        path = changelog_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"master includes {name!r}, which is not in {changelog_dir}")
        result.files += 1
        for stmt in _sql_statements(path.read_text(encoding="utf-8")):
            result.statements += 1
            _apply(stmt, result.constraints, set(tracked), result, name, twins)
    # The unique indexes the engine builds at run time (IdUniqueIndexPass, from ArbiterTwins) are constraints it holds on a
    # tracked table too, though no changelog says so; one a USING INDEX promotion spent is the constraint's, not a twin.
    for idx, (table, cols, predicate) in twins.items():
        key = f"{table}:unique_index:{idx}"
        if table in tracked and idx not in result.promoted and key not in result.constraints:
            result.constraints[key] = f"({cols})" + (f" WHERE {predicate}" if predicate else "")
    return result
