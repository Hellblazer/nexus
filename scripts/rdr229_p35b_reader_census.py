#!/usr/bin/env python3
# owner: engine
# guards: nexus-p2m1x.24, RDR-229; service/src/main/resources/db/changelog
# class: A
"""RDR-229 P3.5b (nexus-p2m1x.24): the census of SQL readers of a collection name column.

One row per (live object, statement, name column) where a statement of a live SQL object reads a collection name
column: a plpgsql or SQL function body, a view's query, a trigger (its column list and WHEN clause; the function it
EXECUTEs is a function row of its own) and a row-level security policy. "Live" is the last definer in
db.changelog-master.xml include order, with <rollback> blocks and XML comments stripped and DROP honoured, the rule
rdr229_p31_writer_census.py uses for functions.

A name column is a column of db/rdr229/p31-checks.tsv's name_column (collection, physical_collection, source_collection,
target_collection, superseded_by), plus nexus.catalog_collections.name, which is the key the others name: an occurrence
counts as catalog_collections.name only when it is qualified by that table or by an alias the statement binds to it
(bare `name` is too common to read). A WRITE of a name column is not a read: an INSERT's column list and an UPDATE's
SET target are skipped (P3.1's writer census holds them). Every other occurrence (WHERE, JOIN, SELECT list, GROUP BY,
ON CONFLICT target, RETURNING, a trigger's UPDATE OF list) is a read.

form: B when the object's text names a chunk-family table (nexus.chunks or a leaf, catalog_document_chunks,
topic_assignments, chunk_orphaned_at), so its redefinition reads both shapes in a plain changeset (RDR-246 refuses a
CONTINUE changeset that names one); A otherwise, a CONTINUE-gated redefinition on the stamp moves' completion.
parse: 'split_part' or 'quarantine' when the body parses a collection name (the RDR's SQL census pin).

METADATA KEYS (nexus-p2m1x.25, the second reader class). A collection label can also be read through a key of a jsonb column, with no
name column in sight: metadata ->> 'origin_collection'. The name_column of such a row is "metadata.<key>" (the keys are LABEL_KEYS, with
the writer that proves each; ID_KEYS are the id twins, never a row). The forms: X->>'k', X->'k', X#>>'{k,...}', X#>'{k,...}',
jsonb_extract_path_text / jsonb_extract_path / jsonb_exists / jsonb_object_field(_text)(X, 'k', ...) and X ? 'k', over any jsonb value
(a column, an alias.column, a parameter), read from the literal-keeping text of the statement. The key reads stay in a function's
statement the same way a name-column read does, so one object statement is one row per (statement, name column or metadata key).

What it does not read: SQL the engine builds in Java (P3.5a and P3.5c), and objects created from Java at runtime. The
engine test Rdr229P35bReaderCensusLiveCatalogTest compares this file's object set with pg_catalog of a migrated
database, so an object this parse misses fails there.

THE BASELINE. The committed file is P3.5b's surface: the readers as they stand before P3.5b's own changelogs
(P35B_OWN, vectors-077, vectors-078 and vectors-084), which the dispositions file disposes one by one. --live reads the whole tree,
P3.5b's redefinitions included, and prints that census to stdout; tests/test_rdr229_p35b_reader_census.py checks it:
after P3.5b a form A object reads no name column but the registry's label, so P4.1's drop meets none of them.

THE DROP MOVE'S ON_COMPLETE (nexus-p2m1x.35). --live also reads service/src/main/resources/db/rdr229/p41-drop-on-complete.sql, the plain SQL text the
drop move runs when it completes, as a definer: its CREATE OR REPLACE replaces the last definition of a function or view and its DROP FUNCTION and
DROP TRIGGER remove them. Its place in the order is just before vectors-095-rdr229-p41-step5-name-lookup-functions.xml, which is CONTINUE-gated on the
move having completed and rewrites 20 of the on_complete's objects after it (a tree with no such include reads the on_complete last). The committed
baseline does not read it. Function identity here is the name; the on_complete is therefore checked by signature (a CREATE OR REPLACE must match a
signature an earlier definer gave, and a DROP must name the one signature the name has), and --live refuses the tree when it does not.

Usage: rdr229_p35b_reader_census.py <tree-root> [--write] [--check] [--live]
  default: print totals; --write rewrites service/src/test/resources/rdr229/p35b-reader-census.tsv;
  --check exits 1 when the committed file differs from a fresh run, the line fields (statement_at's line, create_line) aside: a row that only
  moved prints CENSUS_LINES_STALE <n> and exits 0 (report only; --write refreshes the lines); --live prints the whole-tree census, writes nothing.
"""
from __future__ import annotations

import collections
import pathlib
import re

import changelog_text  # scripts/ is on sys.path when a script here is run or imported by the tests
import sys

import _census_rows

ROOT = pathlib.Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else pathlib.Path(".").resolve()
RES = ROOT / "service/src/main/resources"
OUT = ROOT / "service/src/test/resources/rdr229/p35b-reader-census.tsv"
CHECKS = RES / "db/rdr229/p31-checks.tsv"

NAME_COLS = set()
for _line in CHECKS.read_text().splitlines():
    if not _line or _line.startswith("#") or _line.startswith("table\t"):
        continue
    _col = _line.split("\t")[1]
    if _col != "-":
        NAME_COLS.add(_col)
NAME_COLS = sorted(NAME_COLS)
# jsonb keys that carry a collection LABEL, each with the writer that proves it:
#   origin_collection  chunks.metadata: the quarantine move writes it into every chunk it takes (vectors-077 gc_quarantine_orphans,
#                      gc_quarantine_orphans_bounded and reaper_quarantine_chunks, as jsonb_build_object('origin_collection', ...);
#                      the earlier definers write it the same way; QuarantineOrigin.retagRowsOf and RestoreIdFill write it from Java).
# Not labels: quarantined_at / quarantine_expires_at / reaper_quarantined_at (timestamps), quarantined_by (the actor 'engine-reaper'),
# co_discovered_by (an actor). gc_audit.details carries an origin_collection too but is only written, never read back by key.
LABEL_KEYS = ("origin_collection",)
ID_KEYS = ("origin_collection_id",)   # the id twin: noted in the output, never a row
META_FORMS = (
    r"(?<![\w$.])(?:[\w$]+\.)?[\w$]+\)?\s*(?:->>|->)\s*'(\w+)'",
    r"(?<![\w$.])(?:[\w$]+\.)?[\w$]+\)?\s*#>>?\s*'\{(\w+)[,}]",
    r"\bjsonb_(?:extract_path(?:_text)?|exists|object_field(?:_text)?)\(\s*(?:[\w$]+\.)?[\w$]+\s*,\s*'(\w+)'",
    r"(?<![\w$.])(?:[\w$]+\.)?[\w$]+\s*\?\??\s*'(\w+)'",
)
CHUNK_FAMILY = re.compile(
    r"\bnexus\.(chunks(?:_[a-z0-9_]+)?|catalog_document_chunks|topic_assignments|chunk_orphaned_at)\b", re.I)
SQL_KEYWORDS = {"where", "join", "on", "left", "right", "inner", "outer", "cross", "using", "group", "order", "limit",
                "union", "set", "values", "returning", "as", "and", "or", "full", "natural", "lateral", "for", "having",
                "window", "offset", "except", "intersect", "select", "from", "into", "when", "then", "do", "where"}


def blank(mm):
    return re.sub(r"[^\n]", " ", mm.group(0))


def strip_sql(s):
    """Blank -- comments and '...' literals (keeping offsets); dollar-quoted inner bodies are left alone."""
    out, i, n = [], 0, len(s)
    while i < n:
        if s.startswith("--", i):
            j = s.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif s[i] == "'":
            j = i + 1
            while j < n:
                if s[j] == "'" and j + 1 < n and s[j + 1] == "'":
                    j += 2
                    continue
                if s[j] == "'":
                    break
                j += 1
            out.append("'" + re.sub(r"[^\n]", " ", s[i + 1:j]) + "'")
            i = j + 1
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def strip_comments_keep_literals(s):
    """Blank -- and /* */ comments outside '...' literals, keeping the literals (a parse is often a literal: 'quarantine-%')."""
    out, i, n = [], 0, len(s)
    while i < n:
        if s[i] == "'":
            j = i + 1
            while j < n and not (s[j] == "'" and (j + 1 >= n or s[j + 1] != "'")):
                j += 2 if s[j] == "'" else 1
            out.append(s[i:j + 1])
            i = j + 1
        elif s.startswith("--", i):
            j = s.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif s.startswith("/*", i):
            j = s.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", s[i:j]))
            i = j
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def statements(body):
    """(offset, text) of each ';'-separated statement of a stripped body, at paren depth 0."""
    out, depth, start = [], 0, 0
    for i, c in enumerate(body):
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == ";" and depth <= 0:
            out.append((start, body[start:i]))
            start = i + 1
    if body[start:].strip():
        out.append((start, body[start:]))
    return out


def paren_span(s, open_at):
    depth = 0
    for i in range(open_at, len(s)):
        if s[i] == "(":
            depth += 1
        elif s[i] == ")":
            depth -= 1
            if depth == 0:
                return open_at, i + 1
    return open_at, len(s)


def write_spans(stmt):
    """Spans of a statement where a name column is written, not read: INSERT column lists and UPDATE SET targets."""
    spans = []
    for mm in re.finditer(r"\bINSERT\s+INTO\s+[\w.%]+(?:\s+(?:AS\s+)?\w+)?\s*\(", stmt, re.I):
        spans.append(paren_span(stmt, mm.end() - 1))
    for mm in re.finditer(r"\bSET\s+", stmt, re.I):
        # each "<col> =" target up to WHERE / FROM / RETURNING at depth 0
        j, depth = mm.end(), 0
        end = len(stmt)
        while j < len(stmt):
            c = stmt[j]
            if c == "(":
                depth += 1
            elif c == ")":
                if depth == 0:
                    end = j
                    break
                depth -= 1
            elif depth == 0 and re.match(r"\b(WHERE|FROM|RETURNING)\b", stmt[j:j + 9], re.I) and (j == 0 or not stmt[j - 1].isalnum() and stmt[j - 1] != "_"):
                end = j
                break
            j += 1
        region = stmt[mm.end():end]
        # targets: start of region and after each depth-0 comma
        depth = 0
        targets = [0]
        for k, c in enumerate(region):
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            elif c == "," and depth == 0:
                targets.append(k + 1)
        for t in targets:
            tm = re.match(r"\s*(\(?[\w\s,.]+?\)?)\s*=", region[t:])
            if tm:
                spans.append((mm.end() + t, mm.end() + t + tm.end(1) + (tm.start(1))))
    return spans


def cc_aliases(stmt):
    """Names a statement binds to nexus.catalog_collections: the table itself and any alias."""
    names = {"catalog_collections"}
    for mm in re.finditer(r"\b(?:nexus\.)?catalog_collections\b(?:\s+(?:AS\s+)?([a-z_][a-z0-9_]*))?", stmt, re.I):
        a = (mm.group(1) or "").lower()
        if a and a not in SQL_KEYWORDS:
            names.add(a)
    return names


def reads(stmt):
    """(offset, column) of each name-column read in one stripped statement."""
    ws = write_spans(stmt)
    inside = lambda p: any(a <= p < b for a, b in ws)
    out = []
    for c in NAME_COLS:
        for mm in re.finditer(rf"(?<![\w$]){c}(?![\w$])", stmt):
            # a parameter or variable reference like p_collection never matches; a column of a jsonb ->> 'x' was blanked
            # `AS collection` names an output column (a view's or a RETURNS TABLE's), not a read
            if not inside(mm.start()) and not re.search(r"\bAS\s+$", stmt[max(0, mm.start() - 8):mm.start()], re.I):
                out.append((mm.start(), c))
    if re.search(r"\bcatalog_collections\b", stmt, re.I):
        al = cc_aliases(stmt)
        for mm in re.finditer(r"(?<![\w$])([a-z_][a-z0-9_]*)\.name(?![\w$])", stmt, re.I):
            if mm.group(1).lower() in al and not inside(mm.start()):
                out.append((mm.start(), "catalog_collections.name"))
        # bare `name` in a statement whose only FROM is catalog_collections: WHERE name = ...
        if re.search(r"\bFROM\s+(?:nexus\.)?catalog_collections\b(?!\s*(?:AS\s+)?\w+\s*(?:,|\bJOIN\b))", stmt, re.I):
            for mm in re.finditer(r"\bWHERE\b[^;]*?(?<![\w$.])name(?![\w$])", stmt, re.I):
                p = mm.end() - 4
                if not inside(p):
                    out.append((p, "catalog_collections.name"))
    return sorted(set(out))


def meta_reads(stmt):
    """(offset, key) of each read of a LABEL_KEYS key in one statement whose literals are kept (comments blanked)."""
    out = set()
    for pat in META_FORMS:
        for mm in re.finditer(pat, stmt):
            if mm.group(1) in LABEL_KEYS:
                out.add((mm.start(), mm.group(1)))
    return out


id_key_reads = collections.Counter()   # object -> reads of an ID_KEYS key (noted, never a row)


# ---------------------------------------------------------------- live objects
master = re.sub(r"<!--.*?-->", "", (RES / "db/changelog/db.changelog-master.xml").read_text(), flags=re.S)
includes = re.findall(r'<include\s+file="([^"]+)"', master)
# P3.5b's own redefinitions: left out of the baseline (the surface it disposes), read by --live. An object P3.5b's files
# create that no earlier changeset defines (the id twins <name>_by_id, linda 2026-11-22) is in the baseline all the same:
# it is a live reader the dispositions must name, and it has no earlier text to be disposed instead of.
# vectors-083 (RDR-229 P3.7, nexus-p2m1x.27) redefines four of those objects again (the restore functions and the reattach plan find a quarantined chunk's
# origin by id from gate 3); it is a later definer of objects P3.5b already redefined, so the baseline stays at the definer before P3.5b.
# vectors-086 (nexus-p2m1x.28) is the same kind: it redefines nexus.reaper_expire_quarantine and reaper_expire_client_quarantine once more
# (the row's own origin id guards it), so the baseline stays at the definer before P3.5b.
# vectors-095-rdr229-p41-step5-name-lookup-functions (RDR-229 P4.1 step 5, Phase F, nexus-p2m1x.35) is the same kind once more: it redefines 22 of those objects in their post-drop text with a live-first label
# lookup (and catalog_collection_doc_owner on the live row), a later definer, so the baseline stays at the definer before P3.5b; --live reads it.
# vectors-099-rdr229-p4g-quarantine-mover-refuse (RDR-229 P4.G, nexus-p2m1x.39) redefines the three SQL quarantine movers once more (a quarantine row alone is refreshed): a later definer, same rule.
P35B_OWN = {"db/changelog/vectors-077-rdr229-p35b-readers-both.xml", "db/changelog/vectors-095-rdr229-p41-step5-name-lookup-functions.xml", "db/changelog/vectors-078-rdr229-p35b-readers-continue.xml",
            "db/changelog/vectors-083-restore-by-origin-id.xml", "db/changelog/vectors-084-rdr229-ann-query-by-id.xml",
            "db/changelog/vectors-086-reaper-expiry-by-origin-id.xml", "db/changelog/vectors-099-rdr229-p4g-quarantine-mover-refuse.xml"}
# Files whose CREATE FUNCTIONs are ADDED OVERLOADS of functions an earlier file defines (vectors-084: taxonomy_ann_query_<dim> with a
# trailing p_collection_id), not redefinitions: each is the object nexus.<name>/by-id, and the text-signature function keeps its own.
OVERLOAD_FILES = {"db/changelog/vectors-084-rdr229-ann-query-by-id.xml"}
BASELINE = "--live" not in sys.argv
FN_RE = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+(nexus\.[a-z0-9_]+)\s*\(", re.I)
FN_DROP = re.compile(r"DROP\s+FUNCTION\s+(?:IF\s+EXISTS\s+)?(nexus\.[a-z0-9_]+)", re.I)
VIEW_RE = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?(MATERIALIZED\s+)?VIEW\s+(?:IF\s+NOT\s+EXISTS\s+)?(nexus\.[a-z0-9_]+)", re.I)
VIEW_DROP = re.compile(r"DROP\s+(?:MATERIALIZED\s+)?VIEW\s+(?:IF\s+EXISTS\s+)?(nexus\.[a-z0-9_]+)", re.I)
TRG_RE = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?TRIGGER\s+([a-z0-9_]+)\s.*?\bON\s+(nexus\.[a-z0-9_]+)", re.I | re.S)
TRG_DROP = re.compile(r"DROP\s+TRIGGER\s+(?:IF\s+EXISTS\s+)?([a-z0-9_]+)\s+ON\s+(nexus\.[a-z0-9_]+)", re.I)
POL_RE = re.compile(r"CREATE\s+POLICY\s+([a-z0-9_\"]+)\s+ON\s+(nexus\.[a-z0-9_]+)", re.I)
POL_DROP = re.compile(r"DROP\s+POLICY\s+(?:IF\s+EXISTS\s+)?([a-z0-9_\"]+)\s+ON\s+(nexus\.[a-z0-9_]+)", re.I)


def stmt_end(text, start):
    """End of the SQL statement starting at start: ';' at paren depth 0 outside literals, or the </sql> close."""
    depth, i, n = 0, start, len(text)
    while i < n:
        c = text[i]
        if c == "'":
            j = i + 1
            while j < n and not (text[j] == "'" and (j + 1 >= n or text[j + 1] != "'")):
                j += 2 if text[j] == "'" else 1
            i = j + 1
            continue
        if text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == "$":
            mm = re.match(r"\$[a-zA-Z_]*\$", text[i:])
            if mm:
                e = text.find(mm.group(0), i + mm.end())
                i = n if e < 0 else e + mm.end()
                continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == ";" and depth <= 0:
            return i
        if text.startswith("</sql>", i) or text.startswith("]]>", i):
            return i
        i += 1
    return n


# RDR-229 P4.1 step 2's on_complete (nexus-p2m1x.35): the plain SQL text MoveSql.runOnComplete runs when the drop move completes. It is a definer
# like a changelog: it replaces 44 survivor bodies and the two form-B views in their final form, and drops seven trigger functions with their triggers.
# It is NOT the last definer. vectors-095-rdr229-p41-step5-name-lookup-functions.xml is CONTINUE-gated on the move having completed (its header,
# "WHEN IT RUNS": its bodies are always written AFTER the on_complete) and redefines 20 of the same objects, so the on_complete sits just before that
# include in the order. --live reads it there; the committed baseline is the surface before P3.5b and does not. Sam's ruling of 2026-12-13
# (ask rdr229-p35b-pin-target, option 1).
ON_COMPLETE = "db/rdr229/p41-drop-on-complete.sql"
AFTER_ON_COMPLETE = "db/changelog/vectors-095-rdr229-p41-step5-name-lookup-functions.xml"


def with_on_complete(includes):
    """The include order with the on_complete in its place: before the changeset gated on the move having completed, else last."""
    if AFTER_ON_COMPLETE in includes:
        i = includes.index(AFTER_ON_COMPLETE)
        return includes[:i] + [ON_COMPLETE] + includes[i:]
    return includes + [ON_COMPLETE]


TYPE_ALIASES = {"int": "integer", "int4": "integer", "int8": "bigint", "int2": "smallint", "bool": "boolean", "float8": "double precision",
                "float4": "real", "varchar": "character varying", "timestamptz": "timestamp with time zone"}


def arg_types(text, open_at):
    """Normalized argument types of the parenthesized list opening at open_at, or None when it does not close. A CREATE's list has argument names
    (p_collection text, dim integer DEFAULT 1) and a DROP's may not (text, integer): the name is the first word of a multi-word argument, a mode
    (IN, INOUT, VARIADIC) goes first, an OUT argument is no part of the signature, a DEFAULT clause is no part of the type."""
    depth, i, parts, cur = 0, open_at, [], []
    while i < len(text):
        c = text[i]
        if c == "(":
            depth += 1
            if depth > 1:
                cur.append(c)
        elif c == ")":
            depth -= 1
            if depth == 0:
                parts.append("".join(cur))
                break
            cur.append(c)
        elif c == "," and depth == 1:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    else:
        return None
    out = []
    for a in parts:
        words = re.sub(r"\s+DEFAULT\b.*$|\s*=.*$", "", " ".join(a.split()), flags=re.I | re.S).split(" ")
        words = [w for w in words if w]
        if not words:
            continue
        mode = words[0].lower() if words[0].lower() in ("in", "out", "inout", "variadic") else ""
        if mode:
            words = words[1:]
        if mode == "out" or not words:
            continue
        if len(words) > 1 and not re.match(r"(?i)(double precision|character varying|bit varying|timestamp with|timestamp without|time with|time without)\b", " ".join(words)):
            words = words[1:]  # the argument's name
        base, dims = re.match(r"(.*?)((?:\[\d*\])*)$", " ".join(words).lower()).groups()
        out.append(TYPE_ALIASES.get(base, base) + dims)
    return tuple(out)


signatures = collections.defaultdict(set)  # nexus.<name> -> the signatures live so far (--live only, for the on_complete's guard)
live = {}  # key -> (kind, object, file, create_line, body_line, body)
for inc in (includes if BASELINE else with_on_complete(includes)):
    own = BASELINE and inc in P35B_OWN
    p = RES / inc
    if not p.exists():
        if inc == ON_COMPLETE:
            raise SystemExit(f"{ON_COMPLETE} is missing: --live would read the tree without the drop move's on_complete")
        continue
    raw = p.read_text()
    text = changelog_text.strip_noise(raw)  # comments before rollbacks; the order lives in scripts/changelog_text.py
    if inc == ON_COMPLETE:
        text = strip_comments_keep_literals(text)  # plain SQL: a -- comment naming a CREATE or a DROP is not one
    fname = inc.split("/")[-1]
    ev = []
    for mm in FN_RE.finditer(text):
        name = mm.group(1).lower()
        # An overload file adds a second live function of an existing name (it replaces nothing): its own object, so the
        # overload it leaves in place keeps its last definer and its rows.
        if inc in OVERLOAD_FILES:
            name += "/by-id"
        ev.append((mm.start(), "def", ("function", name), mm))
    for mm in FN_DROP.finditer(text):
        ev.append((mm.start(), "drop", ("function", mm.group(1).lower()), mm))
    for mm in VIEW_RE.finditer(text):
        ev.append((mm.start(), "def", ("matview" if mm.group(1) else "view", mm.group(2).lower()), mm))
    for mm in VIEW_DROP.finditer(text):
        ev.append((mm.start(), "drop", ("view", mm.group(1).lower()), mm))
        ev.append((mm.start(), "drop", ("matview", mm.group(1).lower()), mm))
    for mm in TRG_RE.finditer(text):
        if stmt_end(text, mm.start()) < mm.end():
            continue  # the ON matched past the statement
        ev.append((mm.start(), "def", ("trigger", f"{mm.group(2).lower()}.{mm.group(1).lower()}"), mm))
    for mm in TRG_DROP.finditer(text):
        ev.append((mm.start(), "drop", ("trigger", f"{mm.group(2).lower()}.{mm.group(1).lower()}"), mm))
    for mm in POL_RE.finditer(text):
        ev.append((mm.start(), "def", ("policy", f"{mm.group(2).lower()}.{mm.group(1).strip(chr(34)).lower()}"), mm))
    for mm in POL_DROP.finditer(text):
        ev.append((mm.start(), "drop", ("policy", f"{mm.group(2).lower()}.{mm.group(1).strip(chr(34)).lower()}"), mm))
    for pos, what, key, mm in sorted(ev, key=lambda e: e[0]):
        if own and key in live:
            continue  # a P3.5b redefinition of an object the baseline already holds: that object is what P3.5b disposes
        if key[0] == "function" and not BASELINE:
            fname_, known = mm.group(1).lower(), signatures[mm.group(1).lower()]
            if what == "def":
                sig = arg_types(text, mm.end() - 1)
                if inc == ON_COMPLETE and sig not in known:
                    raise SystemExit(f"{inc}: CREATE OR REPLACE {fname_}{sig} matches no signature an earlier definer gave ({sorted(known)}): "
                                     "PG creates an overload there, and this census keys a function by name")
                known.add(sig)
            else:
                m2 = re.match(r"\s*\(", text[mm.end():])
                sig = arg_types(text, mm.end() + m2.end() - 1) if m2 else None
                if inc == ON_COMPLETE and (sig is None and len(known) != 1 or sig is not None and sig not in known or len(known) > 1):
                    raise SystemExit(f"{inc}: DROP FUNCTION {fname_}{'' if sig is None else sig} names no single existing overload "
                                     f"(signatures so far: {sorted(known)}): a DROP here removes the function by name, siblings included")
                known.discard(sig) if sig is not None else known.clear()
        if what == "drop":
            live.pop(key, None)
            continue
        cline = text.count("\n", 0, pos) + 1
        if key[0] == "function":
            dq = re.search(r"AS\s+(\$[a-zA-Z_]*\$)", text[mm.end():])
            if not dq:
                continue
            tag = dq.group(1)
            bstart = mm.end() + dq.end()
            e = text.find(tag, bstart)
            body = text[bstart:e if e > 0 else len(text)]
        else:
            bstart = pos  # the whole statement: a trigger's UPDATE OF list and WHEN clause precede its ON
            body = text[bstart:stmt_end(text, bstart)]
        live[key] = (key[0], key[1], fname, cline, text.count("\n", 0, bstart) + 1, body)

# ---------------------------------------------------------------- rows
rows = []
parse_count = 0
for key in sorted(live):
    kind, obj, f, cline, bline, body = live[key]
    raw_body = body
    code = strip_comments_keep_literals(body)  # a parse named in a -- comment is not a parse
    form = "B" if CHUNK_FAMILY.search(code) else "A"
    parse = []
    if re.search(r"split_part\s*\([^;]*?'__'", code, re.I | re.S):
        parse.append("split_part")
    if re.search(r"'quarantine-", code):
        parse.append("quarantine")
    parse_count += len(parse)
    sbody = strip_sql(body)
    for off, st in statements(sbody):
        cols = sorted({c for _, c in reads(st)})
        raw_st = code[off:off + len(st)]   # the same statement with its literals kept, for the metadata-key forms
        cols += sorted("metadata." + k for _, k in meta_reads(raw_st))
        for pat in META_FORMS:
            for mm in re.finditer(pat, raw_st):
                if mm.group(1) in ID_KEYS:
                    id_key_reads[obj] += 1
        if not cols:
            continue
        line = bline + sbody.count("\n", 0, off + len(st) - len(st.lstrip()))
        tables = sorted({m.group(1).lower() for m in re.finditer(r"\bnexus\.([a-z_][a-z0-9_]*)", st)}
                        - {obj.split(".")[-1]} if kind != "trigger" else {obj.split(".")[1]})
        for c in cols:
            rows.append((kind, obj, f"{f}:{line}", str(cline), c, form, ",".join(parse) or "-",
                         ",".join(t for t in tables if not t.endswith("_fn")) or "-"))

def normalize_row(r):
    """A census row without its line numbers: the trailing ``:line`` of ``statement_at`` and the whole ``create_line`` (a bare number)."""
    return tuple(_census_rows.blank_after_colon(c) if i == 2 else _census_rows.blank_number(c) if i == 3 else c for i, c in enumerate(r))


HEAD = ("kind", "object", "statement_at", "create_line", "name_column", "form", "parse", "tables_named")
rows = sorted(set(rows))
if BASELINE:
    # An object whose only name read is the registry's label has nothing for P4.1's DROP COLUMN to meet, and the engine test's
    # catalog query (it looks for the name columns) cannot see it: the id twins <name>_by_id read the label for their output
    # column and nothing else (linda 2026-11-23). --live keeps them, as it keeps every form A object that now reads the label.
    _reads_a_name_column = {(r[0], r[1]) for r in rows if r[4] != "catalog_collections.name"}
    rows = [r for r in rows if (r[0], r[1]) in _reads_a_name_column]
text = "# RDR-229 P3.5b (nexus-p2m1x.24): every live SQL object statement that reads a collection name column.\n"
text += "# Generated by scripts/rdr229_p35b_reader_census.py (a drift check: --check). Live = last definer in master include order.\n"
text += "# One row per (object, statement, name column). statement_at is changelog:line of the statement; create_line the CREATE's line.\n"
text += "# form B: the object names a chunk-family table (read both shapes, plain changeset); A: CONTINUE-gated on the stamp moves.\n"
text += "# parse: the body parses a collection name (split_part on '__', a 'quarantine-' prefix). Writes (INSERT column lists, SET targets) are P3.1's.\n"
text += "\t".join(HEAD) + "\n" + "".join("\t".join(r) + "\n" for r in rows)

if __name__ == "__main__" and "--live" in sys.argv:
    sys.stdout.write(text)
    sys.exit(0)
if __name__ == "__main__":
    objs = collections.Counter(r[0] for r in {(r[0], r[1]) for r in rows})
    print("rows", len(rows), "objects", sum(objs.values()), dict(objs))
    print("form", dict(collections.Counter(f for _, f in {(r[1], r[5]) for r in rows})))
    print("columns", dict(collections.Counter(r[4] for r in rows)))
    print("id-key reads (never rows)", sum(id_key_reads.values()), "in", len(id_key_reads), "objects")
    print("live objects scanned", dict(collections.Counter(k[0] for k in live)), "name-parsing bodies", parse_count)
    if "--write" in sys.argv:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(text)
    if "--check" in sys.argv:
        sys.exit(_census_rows.check_exit([(OUT, text, normalize_row)]))
