#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
# owner: release
# guards: nexus-f7dwp; service/src/main/resources/db/changelog
# class: A
"""Liquibase changeset DATA EFFECT disclosure classifier (nexus-f7dwp).

THE GAP. A changeset that changes or deletes EXISTING rows (tuples-003-2's
DELETE of oversized tuple bodies, tuples-004-1's irreversible NULL of
consumed tuple bodies) was, before this module, disclosed only in its own
``<comment>`` prose, a commit message, and ``docs/tuple-space.md`` — no
record a DEPLOYER reads carries it mechanically. ``docs/wire-contract-
pending.md`` rightly excludes these (no wire change) and
``conexus/PENDING_RELEASE.md`` is plugin-only, so there was no ledger this
class of change belonged in at all.

THE CONVENTION. Every changeset whose forward-running SQL modifies or
removes rows that could already exist on a deployed cluster must carry a
``DATA EFFECT: ...`` sentence inside its ``<comment>`` element — one line
naming what rows it touches and whether the effect is reversible. A purely
additive changeset (CREATE, ADD COLUMN, ADD CONSTRAINT, CREATE INDEX,
GRANT, VALIDATE CONSTRAINT, ...) needs nothing.

WHY THE COMMENT, NOT AN XML COMMENT ABOVE THE CHANGESET. Liquibase's
changeset checksum (``ChangeSet.generateCheckSum()``, liquibase-core
4.29.0) is computed ONLY from the ``Change``/``SqlVisitor`` objects — the
``<sql>``/structured-change body. It does NOT include ``<comment>``,
``<preConditions>``, ``<rollback>``, or ``failOnError`` (verified against
liquibase-core 4.29.0 source; see T3 knowledge doc
``liquibase-failonerror-false-vs-preconditions-mark-ran-databasechangelog``,
corroborated by this repo's own
``SchemaRollbackRoundTripIntegrationTest`` comment: "editing rollbacks
needs no validCheckSum ceremony"). Editing ``<comment>`` text on an
ALREADY-SHIPPED, checksum-locked changeset is therefore safe — it will
never trigger a checksum mismatch on a box that already ran it. Putting
the line INSIDE ``<comment>`` (rather than an XML comment floating above
the ``<changeSet>`` element) also keeps it inside the one element
Liquibase itself surfaces at runtime (``DATABASECHANGELOG.COMMENTS``) and
the one element this module's own parser (and any other tool reading
changeset metadata) already visits — an XML comment above the element is
invisible to anything that isn't scanning raw file text.

WHAT COUNTS AS DATA-EFFECTING. Scoped to the bead's explicit list:
DELETE, UPDATE, TRUNCATE, DROP TABLE, DROP COLUMN, and
``ALTER ... TYPE ... USING`` (a column rewrite touching every existing
row), plus DROP SCHEMA (added 2026-10-13: with ``CASCADE`` it takes every
table in the schema with it, named nowhere in the statement; without it
PostgreSQL refuses a schema that still holds anything, so the statement
removes no rows, but it is classified all the same so that a deployer sees
every schema removal and one rule covers both spellings). The schema's
name goes in the reason's ``table`` field, so the DATA EFFECT sentence must
name it. Detected two ways:

  1. Raw SQL in forward ``<sql>`` elements (see _classify_sql_text).
  2. Structured Liquibase change-type elements ``<delete>``, ``<update>``,
     ``<dropTable>``, ``<dropColumn>``, ``<modifyDataType>``,
     ``<truncateTable>`` as direct children of a ``<changeSet>`` (zero
     current usage of ANY structured tag in this corpus — grep-verified
     2026-09-13, every changeset here uses raw ``<sql>`` — but the bead
     names these explicitly and a future changeset could use them).

DYNAMIC SQL (nexus-679v1). ``EXECUTE 'DROP SCHEMA ...'`` and ``EXECUTE
format('DROP TABLE IF EXISTS staging.%I', t)`` inside a ``DO`` block put the
destructive keyword inside a string literal, which ``_split_statements`` blanks to
``''`` before the keyword regexes run (by design: a label column containing the
text "DELETE FROM" must not classify). ``staging-6-drop-landing-schema`` dropped
seven tables that way and was reported as having no data effect. So the text of
each ``EXECUTE <literal>`` / ``EXECUTE format(<literal>, ...)`` argument is
extracted (``_dynamic_sql_texts``) and classified by the SAME rules as top-level
SQL. Only the literal parts count: a ``%I`` placeholder stays as written and the
non-literal operands of a ``'...' || name || '...'`` concatenation become an
opaque ``__dyn__`` word, so a table named only at run time is reported with no
resolvable table name, or only its static schema qualifier (``staging.%I``
reports ``staging``); the structural check then requires the prose and
reversibility, not a table it cannot know. A bare ``GRANT EXECUTE`` /
``REVOKE EXECUTE`` is not dynamic SQL and is not touched. A dynamic ``DROP
SCHEMA`` classifies like a top-level one.

KNOWN LIMIT, DELIBERATELY NOT BUILT (code-review pass, 2026-09-13):

  - **Function/trigger-body DML that a changeset calls back IMMEDIATELY**,
    in the same ``<sql>`` block, right after defining it (e.g.
    ``CREATE FUNCTION ... AS $$ ... DELETE ... $$; SELECT fn();`` in one
    changeset). ``_strip_exempt_dollar_bodies`` blinds every non-DO dollar
    body regardless of whether the SAME statement block invokes it right
    after — the exemption is correct for the common case (a function
    defined for LATER, caller-triggered use, e.g. catalog-033's
    ``gc_quarantine_orphans``, called only via a separate HTTP endpoint,
    not by its own changeset), but would miss a changeset that defines
    then immediately calls a destructive function in the same breath.
    No changeset in the corpus has that shape (grep-verified 2026-09-13).

``<rollback>`` bodies are STRUCTURALLY EXCLUDED, mirroring
``test_changelog_rls_lint.py``'s own established, reviewed convention:
rollback SQL never runs at migration/deploy time, so it carries no
deploy-facing disclosure need. A DROP TABLE that appears only inside
``<rollback>`` (the overwhelmingly common shape in this corpus — a
baseline changeset's rollback tears down what it just created) is not a
data effect on the deploy path at all.

DELIBERATE SCOPE DECISION: ``UPDATE`` is detected as a STATEMENT-INITIAL
keyword (after stripping a leading ``DO $$ BEGIN`` wrapper, same helper as
the RLS lint), not as a bare substring search. This means
``INSERT INTO ... ON CONFLICT (...) DO UPDATE SET ...`` — an upsert that
inserts NEW/backfill rows and only conditionally touches an existing
conflicting row — does NOT trigger this convention. That statement is
grammatically an INSERT (its statement-initial keyword is INSERT, not
UPDATE); a bare substring match on "UPDATE" would explode this lint across
30+ backfill/stub-register changesets whose actual data-effect profile
(idempotent upsert of catalog/registry metadata) is already the subject of
``test_changelog_rls_lint.py``'s own historical allowlist and a
fundamentally different disclosure need than an unconditional UPDATE or
DELETE against rows that could already be populated with user data.

Function/trigger bodies (``CREATE [OR REPLACE] FUNCTION/TRIGGER ... AS
$$...$$``) are exempt — they define code that runs later, at CALL time,
under the caller's own context, not at migration time. An anonymous
``DO $$ ... $$`` block is NOT exempt — it executes immediately at
migration time (the taxonomy-004-1 ground-truth shape), so DML inside it
is scanned exactly like top-level SQL. Both rules mirror
``test_changelog_rls_lint.py`` verbatim (same preprocessing helpers,
independently re-derived here rather than imported, since this module has
no FORCE-RLS toggle-tracking need and importing a `tests/` module from a
`scripts/` module would invert the dependency direction the pythonpath
convention establishes).
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
CHANGELOG_DIR = _REPO_ROOT / "service" / "src" / "main" / "resources" / "db" / "changelog"
MASTER_CHANGELOG = CHANGELOG_DIR / "db.changelog-master.xml"

_XSD_NS = "{http://www.liquibase.org/xml/ns/dbchangelog}"

DATA_EFFECT_MARKER = "DATA EFFECT:"

# ---------------------------------------------------------------------------
# Text preprocessing — independently re-derived from
# tests/test_changelog_rls_lint.py's own reviewed methodology (comment-strip,
# exempt dollar-body-strip, statement split, leading DO/BEGIN strip). This
# module has no FORCE-RLS toggle-tracking need, so it does not import that
# test file; it keeps the identical preprocessing contract instead.
# ---------------------------------------------------------------------------

_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_DOLLAR_QUOTE_RE = re.compile(r"\$(\w*)\$(.*?)\$\1\$", re.DOTALL)
_STRING_LITERAL_RE = re.compile(r"'(?:[^']|'')*'")
_LEADING_DO_BEGIN_RE = re.compile(r"^\s*(?:DO\s+\$\w*\$\s*|BEGIN\s*)+", re.IGNORECASE)
_LEADING_WITH_RE = re.compile(r"^\s*WITH\s+(?:RECURSIVE\s+)?", re.IGNORECASE)
_CTE_NAME_RE = re.compile(r"\s*[A-Za-z_][A-Za-z0-9_]*\s*")
_CTE_AS_RE = re.compile(
    r"\s*AS\s*(?:NOT\s+MATERIALIZED\s*|MATERIALIZED\s*)?", re.IGNORECASE
)
_CTE_COMMA_RE = re.compile(r"\s*,\s*")
_LEADING_WS_RE = re.compile(r"\s*")


def _skip_balanced_parens(text: str, pos: int) -> int:
    """Return the index just past the balanced ``(...)`` group opening at
    *pos* (which must be ``'('``), or *pos* unchanged if it isn't one."""
    if pos >= len(text) or text[pos] != "(":
        return pos
    depth = 0
    i = pos
    n = len(text)
    while i < n:
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n  # unterminated -- consume to end rather than loop forever


def _strip_leading_with(text: str) -> str:
    """Strip a leading ``WITH [RECURSIVE] cte AS (...), cte2 AS (...) ``
    CTE list so a CTE-led ``DELETE``/``UPDATE`` (nexus-kjecx: ``_DELETE_RE``/
    ``_UPDATE_RE`` anchor at statement start, so ``WITH x AS (...) DELETE
    FROM ...`` was a full classifier bypass) is exposed at position 0 for
    the statement-initial regexes below. Balanced-paren scanning, not a
    fixed-depth regex, so a CTE subquery with its own parenthesized
    expressions (a JOIN condition, a nested subquery) is handled correctly.
    Returns *text* unchanged if it doesn't open with WITH, or if the shape
    partway through isn't what's expected (never raises).
    """
    m = _LEADING_WITH_RE.match(text)
    if not m:
        return text
    pos = m.end()
    n = len(text)
    while True:
        name_m = _CTE_NAME_RE.match(text, pos)
        if not name_m:
            return text
        pos = name_m.end()
        if pos < n and text[pos] == "(":
            # optional column list, e.g. `cte(col1, col2) AS (...)`
            pos = _skip_balanced_parens(text, pos)
        as_m = _CTE_AS_RE.match(text, pos)
        if not as_m:
            return text
        pos = as_m.end()
        pos = _LEADING_WS_RE.match(text, pos).end()
        if pos >= n or text[pos] != "(":
            return text
        pos = _skip_balanced_parens(text, pos)
        comma_m = _CTE_COMMA_RE.match(text, pos)
        if comma_m:
            pos = comma_m.end()
            continue
        break
    return text[pos:].lstrip()


def _strip_comments(sql: str) -> str:
    sql = _BLOCK_COMMENT_RE.sub(" ", sql)
    sql = _LINE_COMMENT_RE.sub("", sql)
    return sql


def _strip_exempt_dollar_bodies(sql: str) -> str:
    """Remove ``CREATE [OR REPLACE] FUNCTION/TRIGGER ... AS $$...$$`` bodies.

    A ``DO $$ ... $$`` anonymous block is left INTACT (see module docstring).
    """
    out: list[str] = []
    pos = 0
    for m in _DOLLAR_QUOTE_RE.finditer(sql):
        pre = sql[pos : m.start()]
        pre_stripped = pre.rstrip()
        is_do_block = bool(re.search(r"(?<![A-Za-z0-9_])DO\s*$", pre_stripped, re.IGNORECASE))
        out.append(pre)
        out.append(m.group(0) if is_do_block else " ")
        pos = m.end()
    out.append(sql[pos:])
    return "".join(out)


def _split_statements(sql: str) -> list[tuple[str, str]]:
    """Split *sql* into ``(original, blanked)`` pairs, one per semicolon-
    delimited statement (comments and exempt dollar-quoted bodies already
    stripped). ``original`` keeps every string literal verbatim -- it is
    what a caller hands to a deployer as the census predicate, so a literal
    like ``'unknown'`` or ``'disputed'`` must survive. ``blanked`` collapses
    every literal to ``''`` and exists ONLY so the classification regexes
    below can't be fooled by a keyword sitting inside a string value (e.g.
    a comment or label column containing the text "DELETE FROM"); it is
    never surfaced to a caller.
    """
    cleaned = _strip_exempt_dollar_bodies(_strip_comments(sql))
    fragments: list[tuple[str, str]] = []
    for raw in cleaned.split(";"):
        frag = raw.strip()
        if not frag:
            continue
        blanked = _STRING_LITERAL_RE.sub("''", frag)
        fragments.append((frag, blanked))
    return fragments


# ---------------------------------------------------------------------------
# Dynamic SQL (nexus-679v1)
# ---------------------------------------------------------------------------

_DYN = "__dyn__"
# EXECUTE followed (through an optional ``format(``) by a string literal. A bare
# ``GRANT EXECUTE ON ...`` has neither, so it never matches.
_EXECUTE_RE = re.compile(r"(?<![A-Za-z0-9_])EXECUTE\s+(?:format\s*\(\s*)?(?=')", re.IGNORECASE)
_SQ_LITERAL_RE = re.compile(r"'((?:[^']|'')*)'")
# What may sit between two literals of one concatenated command: ``||``, an
# expression with no quote or comma at top level, ``||``.
_CONCAT_GAP_RE = re.compile(r"^\s*\|\|\s*(?:[^'|,]*?\|\|\s*)?$")


def _dynamic_sql_texts(stmt: str) -> list[str]:
    """SQL text built by each ``EXECUTE '<literal>' [|| expr || '<literal>']`` or
    ``EXECUTE format('<literal>', ...)`` in *stmt* (a statement with its string
    literals intact). ``format()`` placeholders (``%I``) stay as written, since
    that is the statement as the deployer reads it; the operands between
    concatenated literals become the opaque word ``__dyn__``. The arguments of
    ``format()`` and the ``USING`` list are not part of the command and are
    ignored."""
    texts: list[str] = []
    for m in _EXECUTE_RE.finditer(stmt):
        first = _SQ_LITERAL_RE.match(stmt, m.end())
        if not first:
            continue
        parts = [first.group(1)]
        pos = first.end()
        while True:
            nxt = _SQ_LITERAL_RE.search(stmt, pos)
            if not nxt or not _CONCAT_GAP_RE.match(stmt[pos : nxt.start()]):
                break
            parts.append(nxt.group(1))
            pos = nxt.end()
        text = f" {_DYN} ".join(p.replace("''", "'") for p in parts)
        texts.append(text)
    return texts


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

_DELETE_RE = re.compile(r"^DELETE\s+FROM\b", re.IGNORECASE)
_UPDATE_RE = re.compile(r"^UPDATE\s+\S+.*?\bSET\b", re.IGNORECASE | re.DOTALL)
_TRUNCATE_RE = re.compile(r"^TRUNCATE\b", re.IGNORECASE)
_DROP_TABLE_RE = re.compile(r"\bDROP\s+TABLE\b", re.IGNORECASE)
_DROP_COLUMN_RE = re.compile(r"\bDROP\s+COLUMN\b", re.IGNORECASE)
_DROP_SCHEMA_RE = re.compile(r"\bDROP\s+SCHEMA\b", re.IGNORECASE)
_CASCADE_RE = re.compile(r"\bCASCADE\b", re.IGNORECASE)
# ALTER COLUMN ... TYPE ... USING <expr> — a table rewrite of every existing
# row's value in that column. Bounded to one statement (already split on
# ';'), DOTALL because the TYPE/USING pair can span a formatted multi-line
# ALTER TABLE statement.
_ALTER_TYPE_USING_RE = re.compile(
    r"\bALTER\s+COLUMN\s+\S+\s+TYPE\b.*?\bUSING\b", re.IGNORECASE | re.DOTALL
)

# Liquibase structured change-type elements that are themselves data effects
# regardless of what a raw <sql> scan would find. <modifyDataType> and
# <truncateTable> (the structured counterparts of ALTER ... TYPE ... USING
# and TRUNCATE) were added alongside <delete>/<update>/<dropTable>/
# <dropColumn> so the structured-element path names the SAME five kinds the
# raw-<sql> path already detects (zero usage of ANY structured tag in this
# corpus today — every changeset here uses raw <sql> — but the bead names
# these explicitly and a future changeset could use them).
_STRUCTURED_DATA_EFFECT_TAGS = (
    "delete",
    "update",
    "dropTable",
    "dropColumn",
    "modifyDataType",
    "truncateTable",
)

# Table-name extraction, one regex per statement kind, run against the SAME
# leading-stripped text the classifier already matched against. Used only to
# populate DataEffectReason.table for the structural DATA EFFECT check
# (check_data_effect_structure) -- never for classification itself.
#
# nexus-kjecx: a bare identifier segment OR a double-quoted one (Postgres
# quoted-identifier syntax, needed for a mixed-case or reserved-word table
# name), either side of the optional schema-qualifying dot.
_IDENT_SEGMENT = r'(?:"[^"]+"|[A-Za-z_][A-Za-z0-9_]*)'
_TABLE_TOKEN = rf"{_IDENT_SEGMENT}(?:\.{_IDENT_SEGMENT})?"
# `ONLY` (Postgres: exclude descendant partitions/inherited tables) is valid
# before the table name on DELETE, UPDATE, and TRUNCATE alike -- skipped,
# never captured, so it never itself reads back as the table name.
_DELETE_TABLE_RE = re.compile(
    rf"^DELETE\s+FROM\s+(?:ONLY\s+)?({_TABLE_TOKEN})", re.IGNORECASE
)
_UPDATE_TABLE_RE = re.compile(rf"^UPDATE\s+(?:ONLY\s+)?({_TABLE_TOKEN})", re.IGNORECASE)
_TRUNCATE_TABLE_RE = re.compile(
    rf"^TRUNCATE\s+(?:TABLE\s+)?(?:ONLY\s+)?({_TABLE_TOKEN})", re.IGNORECASE
)
_DROP_TABLE_TABLE_RE = re.compile(
    rf"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?!IF\b)({_TABLE_TOKEN})", re.IGNORECASE
)
# ``(?!IF\b)``: when the name is a run-time placeholder (``DROP TABLE IF EXISTS %I``)
# the optional ``IF EXISTS`` must not be skipped and ``IF`` read as the name.
# The schema's own name, carried in DataEffectReason.table like a table's.
_DROP_SCHEMA_NAME_RE = re.compile(
    rf"\bDROP\s+SCHEMA\s+(?:IF\s+EXISTS\s+)?(?!IF\b)({_IDENT_SEGMENT})", re.IGNORECASE
)
# Covers both DROP COLUMN and ALTER COLUMN ... TYPE ... USING -- both are
# clauses of an ALTER TABLE statement, so the table name comes from the
# same place either way.
_ALTER_TABLE_TABLE_RE = re.compile(
    rf"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?(?!IF\b|ONLY\b)({_TABLE_TOKEN})", re.IGNORECASE
)

_TABLE_EXTRACTORS: dict[str, tuple[re.Pattern[str], str]] = {
    # kind -> (regex, "match" | "search")
    "delete": (_DELETE_TABLE_RE, "match"),
    "update": (_UPDATE_TABLE_RE, "match"),
    "truncate": (_TRUNCATE_TABLE_RE, "match"),
    "drop_table": (_DROP_TABLE_TABLE_RE, "search"),
    "drop_column": (_ALTER_TABLE_TABLE_RE, "search"),
    "drop_schema": (_DROP_SCHEMA_NAME_RE, "search"),
    "alter_type_using": (_ALTER_TABLE_TABLE_RE, "search"),
}


def _extract_table(kind: str, stmt_text: str) -> str:
    """Best-effort table name for *kind* out of *stmt_text*, or ``""`` if
    the shape doesn't match (a statement this module's regexes can't parse,
    or a kind with no single-table shape, e.g. a structured-tag reason).

    A double-quoted identifier segment (``_IDENT_SEGMENT``) is returned
    with its quotes stripped -- callers and ``check_data_effect_structure``
    compare bare table names against DATA EFFECT prose, which never quotes.
    """
    extractor = _TABLE_EXTRACTORS.get(kind)
    if extractor is None:
        return ""
    pattern, mode = extractor
    m = pattern.match(stmt_text) if mode == "match" else pattern.search(stmt_text)
    return m.group(1).replace('"', "") if m else ""


@dataclass(frozen=True)
class DataEffectReason:
    kind: str  # "delete" | "update" | "truncate" | "drop_table" | "drop_column" | "drop_schema" | "alter_type_using" | "structured:<tag>"
    detail: str
    # The exact matched SQL statement, comment-stripped, string literals
    # INTACT (see _split_statements) -- empty for a structured-tag reason
    # with no <sql> text of its own. Handed to scripts/list_data_effects.py
    # verbatim as the starting point for the census predicate a deployer
    # runs on their own fork before trusting a predicted row count — it is
    # literally the statement that will run, not a re-derived summary of it.
    statement: str = ""
    # The table this reason's statement touches, best-effort (see
    # _extract_table); "" when unresolved (a structured-tag reason, or a
    # statement shape none of _TABLE_EXTRACTORS covers). Used only by
    # check_data_effect_structure below.
    table: str = ""


def _classify_sql_text(sql_text: str) -> list[DataEffectReason]:
    """Classify one changeset's concatenated forward ``<sql>`` text.

    Returns the list of distinct reasons this changeset is data-effecting
    (empty if none — a purely additive changeset). Deduplicated by
    ``(kind, table)``, NOT by kind alone (nexus-kjecx): two statements of
    the same kind against DIFFERENT tables (two DELETEs in one changeset,
    say) must both be reported, or the second table goes unchecked by
    ``check_data_effect_structure``. Two statements of the same kind
    against the SAME (or an equally unresolved, empty-string) table still
    collapse to one reason — nothing is gained by repeating it.
    """
    reasons: list[DataEffectReason] = []
    seen: set[tuple[str, str]] = set()

    def _add(kind: str, detail: str, orig_stmt: str, table: str) -> None:
        key = (kind, table)
        if key in seen:
            return
        seen.add(key)
        reasons.append(DataEffectReason(kind, detail, orig_stmt, table))

    def _classify_statement(orig: str, blanked: str, dynamic: bool = False) -> None:
        stmt_for_leading = _strip_leading_with(_LEADING_DO_BEGIN_RE.sub("", blanked))
        orig_for_leading = _strip_leading_with(_LEADING_DO_BEGIN_RE.sub("", orig))

        def table_of(kind: str) -> str:
            table = _extract_table(kind, orig_for_leading)
            # A name known only at run time (``staging.__dyn__``): keep the
            # static qualifier if any, never the placeholder.
            return table.split(_DYN)[0].rstrip(".") if _DYN in table else table

        if _DELETE_RE.match(stmt_for_leading):
            _add("delete", "DELETE FROM statement", orig, table_of("delete"))

        if _UPDATE_RE.match(stmt_for_leading):
            _add("update", "UPDATE ... SET statement", orig, table_of("update"))

        if _TRUNCATE_RE.match(stmt_for_leading):
            _add("truncate", "TRUNCATE statement", orig, table_of("truncate"))

        if _DROP_TABLE_RE.search(stmt_for_leading):
            _add("drop_table", "DROP TABLE statement", orig, table_of("drop_table"))

        if _DROP_COLUMN_RE.search(stmt_for_leading):
            _add("drop_column", "DROP COLUMN clause", orig, table_of("drop_column"))

        if _DROP_SCHEMA_RE.search(stmt_for_leading):
            detail = (
                "DROP SCHEMA ... CASCADE statement (takes every object in the schema)"
                if _CASCADE_RE.search(stmt_for_leading)
                else "DROP SCHEMA statement (succeeds only on an empty schema)"
            )
            _add("drop_schema", detail, orig, table_of("drop_schema"))

        if _ALTER_TYPE_USING_RE.search(stmt_for_leading):
            _add(
                "alter_type_using",
                "ALTER COLUMN ... TYPE ... USING clause",
                orig,
                table_of("alter_type_using"),
            )

        if not dynamic:
            # nexus-679v1: EXECUTE <literal> / EXECUTE format(<literal>, ...).
            for dyn_text in _dynamic_sql_texts(orig):
                for d_orig, d_blanked in _split_statements(dyn_text):
                    _classify_statement(d_orig, d_blanked, dynamic=True)

    for orig, blanked in _split_statements(sql_text):
        _classify_statement(orig, blanked)

    return reasons


def classify_changeset(sql_text: str, structured_tags: list[str]) -> list[DataEffectReason]:
    """Classify a changeset given its forward ``<sql>`` text and any
    structured data-effect change-type tags found as direct children."""
    reasons = _classify_sql_text(sql_text)
    seen_kinds = {r.kind for r in reasons}
    for tag in structured_tags:
        kind = f"structured:{tag}"
        if kind not in seen_kinds:
            seen_kinds.add(kind)
            reasons.append(DataEffectReason(kind, f"structured <{tag}> element"))
    return reasons


def has_data_effect_line(comment_text: str | None) -> bool:
    """Whether *comment_text* (a changeset's raw ``<comment>`` text) carries
    the ``DATA EFFECT:`` marker on some line."""
    if not comment_text:
        return False
    return DATA_EFFECT_MARKER in comment_text


# A paragraph break inside a <comment> -- a blank line (allowing trailing
# whitespace on the blank line itself). Terminates a DATA EFFECT paragraph
# when a multi-paragraph comment has one.
_PARAGRAPH_BREAK_RE = re.compile(r"\n[ \t]*\n")

# A line that itself opens a NEW labelled paragraph, e.g. "DATA EFFECT:" is
# one instance of this shape. Used defensively to stop the DATA EFFECT
# extraction before a hypothetical second label sharing the same paragraph
# (no blank line between them) -- not exercised by any of the 63 lines
# backfilled by nexus-f7dwp today (DATA EFFECT is always the LAST labelled
# paragraph of its <comment>), but the module docstring's rule needs to
# name a stopping point for a future comment that adds one after it.
_LABELLED_LINE_RE = re.compile(r"^[ \t]*[A-Z][A-Z0-9 \-]{2,40}:[ \t]", re.MULTILINE)

_WHITESPACE_RUN_RE = re.compile(r"\s+")


def _normalize_whitespace(text: str) -> str:
    return _WHITESPACE_RUN_RE.sub(" ", text).strip()


def extract_data_effect_text(comment_text: str | None) -> str | None:
    """Return the full, whitespace-normalized ``DATA EFFECT: ...`` sentence
    from *comment_text*, or ``None`` if the marker isn't present.

    THE TERMINATOR RULE. The multi-line XML `<comment>` style this corpus
    uses wraps a sentence across several physical lines with leading
    indentation on each continuation -- a naive ``line for line in
    comment.splitlines() if MARKER in line`` (the bug this function
    replaces, nexus-f7dwp critic finding) silently drops every
    continuation line, which is where 44 of the 63 backfilled lines carry
    their table name or their reversibility clause. The text actually runs
    from the marker to the end of its PARAGRAPH, where "paragraph" ends at
    whichever of these comes first:

      1. a blank line (a paragraph break within a multi-paragraph
         `<comment>` -- several of the 63 lines have prose paragraphs
         BEFORE the DATA EFFECT paragraph, separated by blank lines; none
         has one AFTER, but the rule has to name a stop for one that did);
      2. the start of another labelled paragraph sharing the same
         paragraph with no blank line between (``_LABELLED_LINE_RE`` --
         defensive, not exercised by the current corpus);
      3. the end of the `<comment>` text itself (the common case today:
         DATA EFFECT is always the LAST paragraph of its comment across
         all 63 lines, checked exhaustively 2026-09).

    Internal whitespace (the line-wrap newlines and the multi-line style's
    leading indentation) is collapsed to single spaces so the returned
    text reads as one sentence regardless of how the XML wrapped it.
    """
    if not comment_text or DATA_EFFECT_MARKER not in comment_text:
        return None
    start = comment_text.index(DATA_EFFECT_MARKER)
    rest = comment_text[start:]

    para_break = _PARAGRAPH_BREAK_RE.search(rest)
    if para_break:
        rest = rest[: para_break.start()]

    # A labelled line at position 0 is the DATA EFFECT marker line itself;
    # only a LATER one (within the same paragraph) terminates the text --
    # re.search alone would keep re-finding that same position-0 match, so
    # this scans every match and takes the first one that isn't it.
    for label in _LABELLED_LINE_RE.finditer(rest):
        if label.start() > 0:
            rest = rest[: label.start()]
            break

    return _normalize_whitespace(rest)


_REVERSIBILITY_KEYWORD = "reversible"  # substring of "irreversible" too


def check_data_effect_structure(
    comment_text: str | None, reasons: list["DataEffectReason"]
) -> list[str]:
    """Structural validation of the DATA EFFECT sentence in *comment_text*
    against *reasons* (this changeset's own classifier findings) — checks
    WHAT it says, not just that the marker is present (``has_data_effect_
    line`` already covers presence; this is the one layer down critic
    finding Significant-1 named: a vacuous ``DATA EFFECT: cleans up rows.``
    passes the presence check today).

    Returns a list of problem strings (empty when structurally sound).
    Two checks, both derived from what the 63 lines already do in
    practice, not invented vocabulary:

      1. **Names every table.** Every distinct, resolvable
         ``DataEffectReason.table`` (see ``_extract_table``) must appear in
         the extracted text, schema-qualified (``nexus.tuples``) or bare
         (``tuples``) — the corpus uses both spellings. A reason with no
         resolvable table (a ``structured:<tag>`` reason, or a SQL shape
         none of ``_TABLE_EXTRACTORS`` covers) is skipped — there is
         nothing to require by name.
      2. **States reversibility**, using the corpus's own vocabulary: the
         substring "reversible" (case-insensitive), which also matches
         "irreversible" — the only two spellings any of the 63 lines use
         (measured 2026-09-13; no line says "not reversible" or anything
         else).
    """
    text = extract_data_effect_text(comment_text)
    if text is None:
        return ["no DATA EFFECT: line"]
    lowered = text.lower()

    problems: list[str] = []
    if _REVERSIBILITY_KEYWORD not in lowered:
        problems.append("does not state reversibility (reversible/irreversible)")

    tables = sorted({r.table for r in reasons if r.table})
    for table in tables:
        bare = table.rsplit(".", 1)[-1]
        if table.lower() not in lowered and bare.lower() not in lowered:
            problems.append(f"does not name table {table!r}")

    return problems


# ---------------------------------------------------------------------------
# Master include-order walk + per-changeset extraction
# ---------------------------------------------------------------------------


def parse_master_include_order(master_path: Path) -> list[str]:
    tree = ET.parse(master_path)
    root = tree.getroot()
    return [
        Path(file_attr).name
        for el in root.iter(f"{_XSD_NS}include")
        if (file_attr := el.get("file"))
    ]


@dataclass(frozen=True)
class ChangesetInfo:
    changeset_id: str
    file: str
    author: str
    sql_text: str
    comment_text: str | None
    structured_tags: list[str]


def iter_changesets_from_text(xml_text: str, basename: str):
    """Yield :class:`ChangesetInfo` for every ``<changeSet>`` in *xml_text*
    (a changelog file's raw content, from disk or from ``git show``), in
    document order. ``<rollback>`` bodies are structurally excluded.

    Text-based (not path-based) so a caller can parse a changelog file's
    content AT A GIT REF without checking that revision out — the shape
    ``scripts/list_data_effects.py`` needs to compare two refs' changeset
    sets without touching the working tree.
    """
    root = ET.fromstring(xml_text)
    for cs in root.iter(f"{_XSD_NS}changeSet"):
        cs_id = cs.get("id", "")
        author = cs.get("author", "")
        sql_texts = [el.text or "" for el in cs.findall(f"{_XSD_NS}sql") if el.text]
        comment_el = cs.find(f"{_XSD_NS}comment")
        comment_text = comment_el.text if comment_el is not None else None
        structured_tags = [
            tag for tag in _STRUCTURED_DATA_EFFECT_TAGS if cs.find(f"{_XSD_NS}{tag}") is not None
        ]
        yield ChangesetInfo(
            changeset_id=cs_id,
            file=basename,
            author=author,
            sql_text="\n".join(sql_texts),
            comment_text=comment_text,
            structured_tags=structured_tags,
        )


def iter_changesets(changelog_dir: Path, basename: str):
    """Yield :class:`ChangesetInfo` for every ``<changeSet>`` in *basename*
    on disk, in document order. Thin wrapper over
    :func:`iter_changesets_from_text`."""
    path = changelog_dir / basename
    yield from iter_changesets_from_text(path.read_text(), basename)


@dataclass
class DataEffectFinding:
    changeset: ChangesetInfo
    reasons: list[DataEffectReason]


@dataclass
class StructuralProblem:
    finding: DataEffectFinding
    problems: list[str]


@dataclass
class AnalysisResult:
    walked_files: list[str] = field(default_factory=list)
    data_effecting: list[DataEffectFinding] = field(default_factory=list)
    missing_disclosure: list[DataEffectFinding] = field(default_factory=list)
    # Present (has_data_effect_line is True) but structurally deficient --
    # doesn't name every table its own reasons touch, or doesn't state
    # reversibility. Disjoint from missing_disclosure: a finding lands in
    # at most one of the two lists.
    structurally_invalid: list[StructuralProblem] = field(default_factory=list)


def analyze_changelog(
    changelog_dir: Path = CHANGELOG_DIR,
    master_path: Path = MASTER_CHANGELOG,
) -> AnalysisResult:
    """Walk *master_path*'s include order and classify every changeset.

    Returns every data-effecting changeset found, the subset still missing
    a ``DATA EFFECT:`` line entirely, and the subset that HAS one but fails
    ``check_data_effect_structure`` (present but vacuous or incomplete).
    """
    include_order = parse_master_include_order(master_path)

    on_disk = {p.name for p in changelog_dir.glob("*.xml") if p.name != master_path.name}
    included = set(include_order)
    assert included == on_disk, (
        "db.changelog-master.xml include list drifted from the changelog "
        f"directory contents: included-not-on-disk={included - on_disk}, "
        f"on-disk-not-included={on_disk - included}"
    )

    result = AnalysisResult(walked_files=include_order)

    for basename in include_order:
        for cs in iter_changesets(changelog_dir, basename):
            reasons = classify_changeset(cs.sql_text, cs.structured_tags)
            if not reasons:
                continue
            finding = DataEffectFinding(changeset=cs, reasons=reasons)
            result.data_effecting.append(finding)
            if not has_data_effect_line(cs.comment_text):
                result.missing_disclosure.append(finding)
                continue
            problems = check_data_effect_structure(cs.comment_text, reasons)
            if problems:
                result.structurally_invalid.append(StructuralProblem(finding, problems))

    return result


if __name__ == "__main__":
    res = analyze_changelog()
    print(f"walked {len(res.walked_files)} files")
    print(f"{len(res.data_effecting)} data-effecting changeset(s)")
    invalid_ids = {sp.finding.changeset.changeset_id for sp in res.structurally_invalid}
    for f in res.data_effecting:
        kinds = ",".join(r.kind for r in f.reasons)
        if f in res.missing_disclosure:
            flag = "MISSING"
        elif f.changeset.changeset_id in invalid_ids:
            flag = "INVALID"
        else:
            flag = "ok"
        print(f"  [{flag}] {f.changeset.file}:{f.changeset.changeset_id} ({kinds})")
    for sp in res.structurally_invalid:
        print(
            f"    {sp.finding.changeset.file}:{sp.finding.changeset.changeset_id}: "
            + "; ".join(sp.problems)
        )
