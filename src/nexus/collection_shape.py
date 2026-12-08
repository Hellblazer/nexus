# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only shape audit of the collection SET (nexus-ger23): ``nx collection shape``.

Distinct from :mod:`nexus.collection_audit`, which is the RDR-087 deep-dive
of ONE collection (``nx collection audit NAME``: distance histogram,
projections, orphans, hubs). This module asks a different question of the
whole tenant: does the set of collections obey docs/collections.md?

The rules live in ``docs/collections.md``; this module turns them into
checks. Every check is a pure function over gathered facts, so the whole
audit is testable without an engine, and the single I/O entry point
(:func:`audit`) does three reads and nothing else. It never writes and
never calls a model.

Two seams are deliberate:

* :func:`shape_of` is the ONLY place that derives a
  collection's content type, owner, model and version. Today it prefers the
  catalog row's columns and falls back to parsing the name (158 of 223 rows
  on the tenant measured were blank stubs, 12 of them live collections, T2
  ``nexus_rdr/204-research-1``). When
  RDR-204 lands, the fallback goes and this function is the one-line
  repoint.
* :data:`CHECKS_BY_RULE` maps each ``## Rule N`` heading in the doc to the
  checks that enforce it; ``tests/test_collection_shape.py`` pins the two
  to each other so a rule without a check, or a check without a rule,
  fails.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import structlog

_log = structlog.get_logger(__name__)

__all__ = [
    "CHECKS_BY_RULE",
    "FANOUT_FLOOR",
    "GENERIC_SUBJECT_TOKENS",
    "MODEL_DIMS",
    "PLACEHOLDER_SUBJECTS",
    "SOURCE_APP_SUBJECTS",
    "TASK_OR_DOCUMENT_TOKENS",
    "TEST_RESIDUE_TOKENS",
    "THIN_CHUNK_FLOOR",
    "AuditReport",
    "CollectionShape",
    "CollectionFacts",
    "Finding",
    "audit",
    "shape_of",
    "gather_facts",
    "run_checks",
]

# ── pinned constants (the audit's opinions, each one line to change) ───────

#: Rule 1. Subjects that are containers, not topics. Closed list on purpose:
#: a false positive here is a one-line fix and a reader can see exactly
#: what the audit believes. ``knowledge`` and ``default`` are the two that
#: exist on a production tenant today.
PLACEHOLDER_SUBJECTS: frozenset[str] = frozenset({
    "default", "knowledge", "notes", "note", "tmp", "temp", "test", "tests",
    "scratch", "misc", "stuff", "data", "docs", "code", "rdr", "general",
    "other", "new", "my", "personal",
})

#: Rule 1. Tokens that make a subject read as one document or one piece of
#: work rather than a topic. Singular ``paper`` on purpose: ``papers`` is a
#: legitimate subject suffix (a collection OF papers), ``paper`` is one.
TASK_OR_DOCUMENT_TOKENS: frozenset[str] = frozenset({
    "paper", "pdf", "session", "task", "todo", "draft", "meeting", "sprint",
    "week", "day", "ticket", "issue", "bead",
})

#: Rule 1. Identifier shapes that mark a subject as one piece of work: an
#: RDR or bead id inside the subject (``rdr-204-notes``, ``nexus-ger23-audit``).
_WORK_ID_RE = re.compile(r"(?:^|-)(?:rdr-\d{1,4}|jdr-\d{1,4}|nexus-[a-z0-9]{4,6}|conexus-[a-z0-9]{4,6}|gh-?\d{2,5}|pr-?\d{2,5})(?:-|$)")

#: Rule 1. Subjects named after where content came from instead of what it
#: is about. Provenance belongs in tags.
SOURCE_APP_SUBJECTS: frozenset[str] = frozenset({
    "devonthink", "dt", "browser", "chrome", "safari", "firefox", "clips",
    "clippings", "bookmarks", "obsidian", "notion", "slack", "email", "mail",
    "zotero", "kindle", "pocket", "readwise", "downloads", "inbox",
    "exports", "export", "imports", "import", "archive", "web",
})

#: Rule 5. A subject containing one of these tokens is test or rehearsal
#: residue unless someone says otherwise. ``probe`` and ``sample`` were
#: removed after critique: they are ordinary vocabulary in this tenant's
#: interpretability and ML collections.
TEST_RESIDUE_TOKENS: frozenset[str] = frozenset({
    "shakedown", "smoke", "test", "fixture", "rehearsal", "tmp", "scratch",
    "dummy",
})

#: Rule 3. Dimension each known model token embeds at (mirrors the engine's
#: ``PgVectorRepository.MODEL_DIMS``). A live collection whose stored
#: dimension disagrees with its name's token is the GH #667 class.
MODEL_DIMS: dict[str, int] = {
    "voyage-code-3": 1024, "voyage-context-3": 1024, "voyage-3": 1024,
    "bge-base-en-v15-768": 768, "minilm-l6-v2-384": 384,
}

#: Rule 4. Below this many chunks a collection is not yet earning its
#: partition (a shard per query, its own taxonomy, no cross-document
#: ranking). Advisory, not a floor the system enforces.
THIN_CHUNK_FLOOR: int = 20

#: Rule 4. The bare-corpus fan-out drops a collection below this many chunks
#: when a sibling under the same prefix is not thin (nexus-rbhci). Must
#: equal ``nexus.mcp.core._FANOUT_MIN_COLLECTION_CHUNK_COUNT``; the test
#: suite pins the two. Duplicated rather than imported because
#: ``nexus.mcp.core`` is the whole MCP server and this module must stay
#: cheap to import from the CLI.
FANOUT_FLOOR: int = 3

#: Rule 2. difflib ratio at or above which two knowledge subjects are
#: reported as likely duplicates. Name-only evidence; the finding says so.
DUP_NAME_SIMILARITY: float = 0.80

#: Rule 2. Tokens too generic to carry a subject on their own. Removed before
#: the token-subset comparison so ``search`` does not pair with
#: ``vector-search`` while ``consensus`` still pairs with ``consensus-papers``.
GENERIC_SUBJECT_TOKENS: frozenset[str] = frozenset({
    "search", "papers", "paper", "notes", "docs", "doc", "data", "systems",
    "system", "dev", "development", "research", "misc", "general", "and", "the",
})

_DATE_LIKE = re.compile(r"(?:^|-)(?:20\d{2}(?:-?\d{2}){0,2}|\d{8})(?:-|$)")

#: Rule number -> check ids. The doc headings are the source of truth for
#: the numbers; the test pins this map to them.
CHECKS_BY_RULE: dict[int, tuple[str, ...]] = {
    1: ("placeholder-subject", "task-or-document-subject", "source-app-subject",
        "default-corpus"),
    2: ("duplicate-subject",),
    3: ("model-differs-from-install", "dimension-disagrees-with-model",
        "write-model-unresolvable"),
    4: ("thin-collection", "one-document", "below-fanout-floor"),
    5: ("test-residue",),
    6: ("ghost-row", "blank-attributes", "superseded-live",
        "unregistered-collection"),
}
_RULE_OF_CHECK: dict[str, int] = {c: r for r, cs in CHECKS_BY_RULE.items() for c in cs}


# ── facts ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class CollectionShape:
    """What the name or the row says a collection is. See module docstring
    for why this is the RDR-204 seam."""

    content_type: str
    owner_id: str
    embedding_model: str
    model_version: str
    quarantine: bool
    #: ``"row"`` (catalog columns), ``"name"`` (parsed), ``"unknown"``.
    source: str


def shape_of(row: dict[str, Any]) -> CollectionShape:
    """Derive a collection's attributes, preferring the catalog row's columns.

    The name is parsed only when the row is blank (the stub-insert class) or
    absent. A ``quarantine-<type>`` prefix is reported as the base content
    type with ``quarantine=True``: it is a lifecycle state the orphan GC
    owns (nexus-xukbj), not a content type.
    """
    name = str(row.get("name") or "")
    ct = str(row.get("content_type") or "")
    owner = str(row.get("owner_id") or "")
    model = str(row.get("embedding_model") or "")
    ver = str(row.get("model_version") or "")
    # nexus-7q8zg: since nexus-uxd2a a quarantine sibling's row carries the
    # BASE content type; lifecycle_state is what says quarantine.
    quarantine = str(row.get("lifecycle_state") or "") == "quarantine"
    if ct and owner:
        if ct.startswith("quarantine-"):
            ct, quarantine = ct[len("quarantine-"):], True
        return CollectionShape(ct, owner, model, ver, quarantine, "row")
    parts = name.split("__")
    if len(parts) < 2 or not parts[0]:
        return CollectionShape("", "", "", "", False, "unknown")
    p_ct = parts[0]
    if p_ct.startswith("quarantine-"):
        p_ct, quarantine = p_ct[len("quarantine-"):], True
    p_owner = parts[1]
    p_model = parts[2] if len(parts) >= 3 else ""
    p_ver = parts[3] if len(parts) >= 4 else ""
    return CollectionShape(p_ct, p_owner, p_model, p_ver, quarantine, "name")


@dataclass(slots=True)
class CollectionFacts:
    """Everything the checks read, joined from the catalog row, the vector
    stats row, and the catalog document count.

    ``chunk_count`` is the stored count (the stats row's ``stored_count``,
    RDR-192 Step 5 amendment), not the live count: the shape audit asks what
    a collection holds, and a collection of unowned chunks is not a ghost. An
    engine older than the amendment sends no ``stored_count``, and
    :func:`gather_facts` falls back to ``count``.
    """

    name: str
    attrs: CollectionShape
    catalog_row: bool
    superseded_by: str   # the successor's label; "" when live, and for a retired collection that names none (the engine's marker is not a label)
    has_stats: bool
    chunk_count: int
    dim: int | None
    doc_count: int
    no_successor: bool = False   # retired and names no live successor (RDR-229 P4.1)

    @property
    def live(self) -> bool:
        return self.has_stats and self.chunk_count > 0


def gather_facts(
    *,
    catalog_rows: Iterable[dict[str, Any]],
    stats_rows: Iterable[dict[str, Any]],
    doc_counts: dict[str, int],
) -> list[CollectionFacts]:
    """Join the three read surfaces by collection name. Pure.

    A collection present in the vector stats but absent from the catalog is
    kept (with ``catalog_row=False``) so it can be reported; dropping it
    would hide exactly the registration gap Rule 6 is about.
    """
    # RDR-229 P4.1 A8: a label joins its live row (the one it resolves to), never a tombstone that shares it.
    from nexus.db.rows.registry_rows import label_rows_map, names_no_successor, successor_label  # noqa: PLC0415 — deferred: the shape module is imported at CLI start

    rows = label_rows_map(r for r in catalog_rows if r.get("name"))
    stats = label_rows_map(s for s in stats_rows if s.get("name"))
    facts: list[CollectionFacts] = []
    for name in sorted(set(rows) | set(stats)):
        row = rows.get(name, {"name": name})
        st = stats.get(name)
        facts.append(CollectionFacts(
            name=name,
            attrs=shape_of(row),
            catalog_row=name in rows,
            superseded_by=successor_label(row),
            has_stats=st is not None,
            chunk_count=(
                int(st["stored_count"]) if st and st.get("stored_count") is not None
                else int(st.get("count") or 0) if st else 0
            ),
            dim=int(st["dim"]) if st and st.get("dim") is not None else None,
            doc_count=int(doc_counts.get(name, 0) or 0),
            no_successor=names_no_successor(row),
        ))
    return facts


# ── findings ───────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Finding:
    collection: str
    check: str
    severity: str  # "warn" | "info"
    message: str
    action: str
    related: str = ""

    @property
    def rule(self) -> int:
        return _RULE_OF_CHECK[self.check]

    def to_dict(self) -> dict[str, Any]:
        return {
            "collection": self.collection, "check": self.check, "rule": self.rule,
            "severity": self.severity, "message": self.message, "action": self.action,
            "related": self.related,
        }


def _subject_tokens(subject: str) -> list[str]:
    return [t for t in re.split(r"[-_]+", subject.lower()) if t]


def _is_placeholder_subject(subject: str) -> bool:
    s = subject.lower()
    if s in PLACEHOLDER_SUBJECTS:
        return True
    if _DATE_LIKE.search(s):
        return True
    return False


def _is_task_or_document_subject(subject: str) -> bool:
    s = subject.lower()
    if _WORK_ID_RE.search(s):
        return True
    return any(t in TASK_OR_DOCUMENT_TOKENS for t in _subject_tokens(s))


def _is_source_app_subject(subject: str) -> bool:
    """True when EVERY token names a source or a transfer, leaving no topic
    (``browser-clips``, ``dt-inbox``); ``dt-papers`` keeps a topic word and
    is a subject."""
    toks = _subject_tokens(subject)
    return bool(toks) and all(t in SOURCE_APP_SUBJECTS for t in toks)


def _has_residue_token(subject: str) -> bool:
    return any(t in TEST_RESIDUE_TOKENS for t in _subject_tokens(subject))


def _name_owner_segment(name: str) -> str:
    """The owner segment *name* spells, or ``""``. Goes through
    :func:`shape_of` with a blank row, the one place this module
    parses a name (RDR-204 census), so the audit reports a placeholder by name
    without adding a second parse site. Never a routing decision."""
    return shape_of({"name": name}).owner_id


def run_checks(
    facts: Iterable[CollectionFacts],
    *,
    write_model_for: Callable[[str], str | None],
) -> list[Finding]:
    """Evaluate every rule over *facts*. Pure.

    *write_model_for(content_type)* answers "which model does this install
    write new collections of this type with"; a raise or ``None`` is
    reported as ``write-model-unresolvable`` once per content type rather
    than propagated, because an audit that crashes on one install's
    credential state reports nothing about the other rules.
    """
    facts = [f for f in facts if not f.attrs.quarantine]  # GC machinery, never a target
    out: list[Finding] = []
    unresolvable: set[str] = set()

    def write_model(ct: str) -> str | None:
        if ct in unresolvable or not ct:
            return None
        try:
            return write_model_for(ct)
        except Exception as exc:  # noqa: BLE001 — reported as a finding, never propagated
            unresolvable.add(ct)
            out.append(Finding(
                collection="", check="write-model-unresolvable", severity="warn",
                message=f"could not resolve the install's write model for content type "
                        f"{ct!r}: {exc}",
                action="fix the embedding configuration (local.embed_model / voyage_api_key) "
                       "and re-run; Rule 3 was not evaluated for this content type",
            ))
            return None

    knowledge_live: list[CollectionFacts] = []

    for f in facts:
        a = f.attrs
        # Rule 6: registration and lifecycle state.
        if not f.catalog_row:
            out.append(Finding(f.name, "unregistered-collection", "warn",
                               "chunks exist in T3 but the catalog has no row for this collection",
                               "register through the catalog (nx index repo for repo collections; "
                               "re-put for knowledge) or delete the orphan chunks"))
        if f.catalog_row and not f.has_stats:
            out.append(Finding(f.name, "ghost-row", "warn",
                               "catalog row with no chunks",
                               "delete with nx collection delete (cascades), or leave for the "
                               "RDR-204 ghost sweep"))
        if f.catalog_row and f.live and a.source == "name":
            out.append(Finding(f.name, "blank-attributes", "info",
                               "catalog row has blank content_type/owner_id/embedding_model "
                               "(a stub insert); attributes shown here were parsed from the name",
                               "no action; the RDR-204 backfill fills these"))
        if f.superseded_by and f.live:
            out.append(Finding(f.name, "superseded-live", "info",
                               f"superseded by {f.superseded_by} but still holds {f.chunk_count} chunks",
                               "confirm the successor is complete, then delete this one",
                               related=f.superseded_by))
        elif f.no_successor and f.live:
            out.append(Finding(f.name, "superseded-live", "info",
                               f"retired with no successor but still holds {f.chunk_count} chunks",
                               "nothing replaced it: index its documents into a live collection if you still need them, "
                               "then delete this one"))
        if not f.live:
            continue  # every remaining rule is about collections that carry vectors

        # Rule 1: subjects, for knowledge; default corpus for repo types.
        if a.content_type == "knowledge" and _is_placeholder_subject(a.owner_id):
            out.append(Finding(f.name, "placeholder-subject", "warn",
                               f"subject {a.owner_id!r} is a container word or a date, not a topic",
                               "rename to a durable subject (nx collection rename) or merge "
                               "its documents into the subject collections they belong to"))
        elif a.content_type == "knowledge" and _is_task_or_document_subject(a.owner_id):
            out.append(Finding(f.name, "task-or-document-subject", "warn",
                               f"subject {a.owner_id!r} names one document or one piece of work, "
                               "not a topic",
                               "put the documents in the subject collection they are about; "
                               "carry the task or RDR id as a tag"))
        elif a.content_type == "knowledge" and _is_source_app_subject(a.owner_id):
            out.append(Finding(f.name, "source-app-subject", "warn",
                               f"subject {a.owner_id!r} names where the content came from, "
                               "not what it is about",
                               "file by subject; record the source as a tag"))
        # nexus-6pbwx: the engine now rewrites a repo collection's owner_id to its
        # documents' owner segment ("default" -> "1-14" for the estate's
        # docs__default), so the row's owner no longer says "default". The NAME still
        # does, and this is a placeholder the audit reports by name, so key on either.
        if a.content_type in ("docs", "code", "rdr") and "default" in (a.owner_id, _name_owner_segment(f.name)):
            out.append(Finding(f.name, "default-corpus", "warn",
                               "the 'default' corpus is a placeholder owner",
                               "route these documents to a knowledge subject "
                               "(nx index md --collection <subject>) and delete this collection"))

        # Rule 3: model versus what the install writes with.
        wm = write_model(a.content_type)
        if wm and a.embedding_model and a.embedding_model != wm:
            out.append(Finding(f.name, "model-differs-from-install", "info",
                               f"embedded with {a.embedding_model}; this install now writes "
                               f"{a.content_type} with {wm}",
                               "expected after a model switch; re-index under the current "
                               "model when you want one search space, then delete this sibling"))

        expected_dim = MODEL_DIMS.get(a.embedding_model)
        if expected_dim is not None and f.dim is not None and f.dim != expected_dim:
            out.append(Finding(f.name, "dimension-disagrees-with-model", "warn",
                               f"stored vectors are {f.dim}-dimensional but the name's model "
                               f"{a.embedding_model} embeds at {expected_dim}",
                               "the label lies about the bytes (the GH #667 class); re-index "
                               "under the current model and delete this collection"))

        # Rule 4: size.
        if f.chunk_count < FANOUT_FLOOR:
            out.append(Finding(f.name, "below-fanout-floor", "warn",
                               f"{f.chunk_count} chunk(s): dropped from bare-corpus fan-out "
                               f"whenever a sibling has {FANOUT_FLOOR} or more",
                               "add its documents to a broad subject collection"))
        elif f.chunk_count < THIN_CHUNK_FLOOR:
            out.append(Finding(f.name, "thin-collection", "warn",
                               f"{f.chunk_count} chunks; a collection is meant to hold many documents",
                               "add to it, or merge it into the broader subject"))
        if f.doc_count == 1:
            out.append(Finding(f.name, "one-document", "warn",
                               "exactly one document: a partition with no cross-document ranking",
                               "add the other documents on this subject, or move this one into "
                               "the broader subject it belongs to"))

        # Rule 5: residue. A subject already reported as a placeholder is not
        # reported a second time here (the two token lists overlap on purpose).
        if (a.content_type == "knowledge" and _has_residue_token(a.owner_id)
                and not _is_placeholder_subject(a.owner_id)):
            out.append(Finding(f.name, "test-residue", "warn",
                               f"subject {a.owner_id!r} looks like test or rehearsal residue",
                               "delete it when the run is over; if its documents already "
                               "carry a TTL they expire on their own and this finding "
                               "clears with them"))

        if a.content_type == "knowledge":
            knowledge_live.append(f)

    # Rule 2: likely duplicate subjects among live knowledge collections,
    # same model only (a different model is a deliberate sibling).
    seen: set[tuple[str, str]] = set()
    for i, x in enumerate(knowledge_live):
        for y in knowledge_live[i + 1:]:
            if x.attrs.embedding_model != y.attrs.embedding_model:
                continue
            sx, sy = x.attrs.owner_id.lower(), y.attrs.owner_id.lower()
            if sx == sy:
                continue
            tx = set(_subject_tokens(sx)) - GENERIC_SUBJECT_TOKENS
            ty = set(_subject_tokens(sy)) - GENERIC_SUBJECT_TOKENS
            ratio = difflib.SequenceMatcher(None, sx, sy).ratio()
            token_subset = bool(tx and ty) and (tx <= ty or ty <= tx)
            if ratio >= DUP_NAME_SIMILARITY or token_subset:
                key = (min(x.name, y.name), max(x.name, y.name))
                if key in seen:
                    continue
                seen.add(key)
                out.append(Finding(x.name, "duplicate-subject", "warn",
                                   f"subjects {sx!r} and {sy!r} look like one topic "
                                   f"(name-only evidence, similarity {ratio:.2f})",
                                   "confirm with nx collection merge-candidates (topic "
                                   "overlap), then merge the smaller into the larger with "
                                   "nx collection rename, or record why they are distinct",
                                   related=y.name))
    return out


# ── report ─────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class AuditReport:
    findings: list[Finding]
    collections_examined: int
    collections_skipped_quarantine: int = 0
    by_check: Counter = field(default_factory=Counter)

    @classmethod
    def build(
        cls,
        facts: list[CollectionFacts],
        *,
        write_model_for: Callable[[str], str | None],
    ) -> AuditReport:
        findings = run_checks(facts, write_model_for=write_model_for)
        quarantine = sum(1 for f in facts if f.attrs.quarantine)
        return cls(
            findings=findings,
            collections_examined=len(facts) - quarantine,
            collections_skipped_quarantine=quarantine,
            by_check=Counter(f.check for f in findings),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "collections_examined": self.collections_examined,
            "collections_skipped_quarantine": self.collections_skipped_quarantine,
            "finding_count": len(self.findings),
            "by_check": dict(self.by_check),
            "findings": [f.to_dict() for f in self.findings],
        }


def audit(
    *,
    catalog: Any,
    t3: Any,
    write_model_for: Callable[[str], str | None],
) -> AuditReport:
    """The one I/O entry point: three reads, then the pure pipeline.

    Any read failure propagates: an audit that cannot see the tenant must
    not print an empty report that reads as clean (the nexus-moht0
    vacuous-gate doctrine).
    """
    rows = catalog.list_collections()
    stats = t3.collection_stats()
    docs = catalog.collection_doc_counts()
    _log.info("collection_shape_read", catalog_rows=len(rows), stats_rows=len(stats),
              doc_counted=len(docs))
    facts = gather_facts(catalog_rows=rows, stats_rows=stats, doc_counts=docs)
    return AuditReport.build(facts, write_model_for=write_model_for)
