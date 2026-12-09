# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``nx catalog update`` (nexus-zir6y).

Carved out of ``commands.catalog`` (its size cap) so the command could grow the flags that correct a wrong
bibliographic match: ``--bib-*`` sets a document's bib columns, ``--clear-bib`` empties them (including the backend ids, so
``nx enrich bib`` looks the document up again), and ``--meta-unset`` (or a JSON null in ``--meta``) removes a ``meta`` key,
which the engine's merging write cannot do.

Shared helpers (``_get_catalog`` / ``_get_catalog_writer`` / ``_resolve_tumbler``) stay in ``commands.catalog`` and are reached
through the module object inside the command body, so this module's imports stay acyclic and
``patch("nexus.commands.catalog._get_catalog", ...)`` keeps working.
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

import click
import structlog

from nexus.catalog.tumbler import Tumbler

_log = structlog.get_logger(__name__)

#: The eight ``bib_*`` columns of a catalog document (RDR-101, nexus-9l2lg), and the value that reads as unset for each.
BIB_CLEARED: dict[str, Any] = {
    "bib_year": 0,
    "bib_authors": "",
    "bib_venue": "",
    "bib_citation_count": 0,
    "bib_semantic_scholar_id": "",
    "bib_openalex_id": "",
    "bib_doi": "",
    "bib_enriched_at": "",
}

#: ``--bib-*`` option name -> column.
_BIB_OPTION_COLUMNS: dict[str, str] = {
    "bib_year": "bib_year",
    "bib_authors": "bib_authors",
    "bib_venue": "bib_venue",
    "bib_citation_count": "bib_citation_count",
    "bib_semantic_scholar_id": "bib_semantic_scholar_id",
    "bib_openalex_id": "bib_openalex_id",
    "bib_doi": "bib_doi",
}

_DOI_PREFIX = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)


def normalize_doi(value: str) -> str:
    """A DOI as the catalog stores it: no ``https://doi.org/`` or ``doi:`` prefix, no edge whitespace, lower case
    (DOIs are case-insensitive, and the enrichers store them lower case)."""
    return _DOI_PREFIX.sub("", value.strip()).strip().lower()


def bib_fields(
    *, clear: bool, given: dict[str, Any], now: datetime | None = None,
) -> dict[str, Any]:
    """The catalog columns a ``--clear-bib`` and / or ``--bib-*`` request writes.

    ``clear`` starts from every bib column empty (``bib_enriched_at`` included, so the document reads as never enriched);
    each value in *given* then overrides its column, and setting any value stamps ``bib_enriched_at`` with *now* (the
    document was enriched by hand). A year or citation count below zero is refused."""
    fields: dict[str, Any] = dict(BIB_CLEARED) if clear else {}
    for name, value in given.items():
        if value is None:
            continue
        column = _BIB_OPTION_COLUMNS[name]
        if column in ("bib_year", "bib_citation_count") and int(value) < 0:
            raise click.ClickException(f"--{name.replace('_', '-')} must not be negative")
        fields[column] = normalize_doi(value) if column == "bib_doi" else value
    if any(v is not None for v in given.values()):
        fields["bib_enriched_at"] = (now or datetime.now(UTC)).isoformat()
    return fields


def split_meta(raw: str) -> tuple[dict[str, Any], list[str]]:
    """``--meta`` JSON as ``(keys to set, keys to delete)``: a key whose value is JSON null is deleted (RFC 7386 merge-patch
    reading), because the engine's merge would store the null under the key and leave it there."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise click.ClickException(f"--meta is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise click.ClickException("--meta must be a JSON object")
    return (
        {k: v for k, v in parsed.items() if v is not None},
        [k for k, v in parsed.items() if v is None],
    )


def strip_chunk_bib(tumbler: Tumbler | str) -> int:
    """Remove the ``bib_*`` keys older indexers left on the T3 chunk rows that *tumbler* ALONE holds; returns the rows cleaned.

    Since RDR-236 Phase 4 Step 1 no writer puts a bibliography on a chunk row, but a row written before that still carries
    its last writer's, and ``nx enrich bib`` reads a document whose chunks name an id as ``chunk_only`` (left to
    ``--backfill-catalog``, which would copy the wrong id back). A chunk two documents hold is the other document's too and
    is left as it is. Raises on a catalog or T3 failure: the caller has already written the catalog row, and the run is
    idempotent, so it says so and exits non-zero.
    """
    from nexus.catalog.factory import make_catalog_reader  # noqa: PLC0415 — deferred import; keeps `nx catalog` start-up light
    from nexus.catalog.orphan_backfill import live_owners_in_collection  # noqa: PLC0415 — deferred import; keeps `nx catalog` start-up light
    from nexus.db import make_t3  # noqa: PLC0415 — deferred import; keeps `nx catalog` start-up light
    from nexus.errors import CollectionNotFoundError  # noqa: PLC0415 — deferred import; keeps `nx catalog` start-up light

    t = str(tumbler)
    reader = make_catalog_reader()
    if reader is None:
        return 0
    try:
        entry = reader.resolve(Tumbler.parse(t))
        manifest = reader.get_manifest(t)
        by_collection: dict[str, list[str]] = {}
        for row in manifest:
            collection = row.collection or (getattr(entry, "physical_collection", "") or "")
            if collection and row.chash:
                by_collection.setdefault(collection, []).append(row.chash)
        db = make_t3()
        cleaned = 0
        for collection, chashes in by_collection.items():
            chashes = list(dict.fromkeys(chashes))
            owners = live_owners_in_collection(reader, chashes, collection)
            sole = [c for c in chashes if owners.get(c) == [t]]
            if not sole:
                continue
            try:
                col = db.get_collection(collection)
            except CollectionNotFoundError:
                continue
            carrying: list[str] = []
            for start in range(0, len(sole), 300):
                page = sole[start:start + 300]
                got = col.get(ids=page, include=["metadatas"], sensitivity="include")
                for cid, meta in zip(got.get("ids") or [], got.get("metadatas") or []):
                    if any(k in (meta or {}) for k in BIB_CLEARED):
                        carrying.append(cid)
            if carrying:
                db.update_chunks(collection, carrying, [{} for _ in carrying], delete_keys=list(BIB_CLEARED))
                cleaned += len(carrying)
        return cleaned
    finally:
        close = getattr(reader, "close", None)
        if close is not None:
            close()


@click.command("update")
@click.argument("tumbler", default="")
@click.option("--title", default="")
@click.option("--author", default="")
@click.option("--year", default=0, type=int)
@click.option("--corpus", default="")
@click.option(
    "--meta", default="",
    help="JSON object merged into the entry's metadata. A key whose value is null is DELETED from it "
         "(the same as --meta-unset).",
)
@click.option(
    "--meta-unset", "meta_unset", multiple=True,
    help="Remove this key from the entry's metadata (repeatable). The merging --meta cannot remove a key.",
)
@click.option(
    "--source-uri",
    "source_uri",
    default="",
    help="Catalog source identity URI (e.g. x-devonthink-item://<UUID>). "
         "Recovery path for entries whose DT-URI stamp failed during "
         "nx dt index, or for manual reassignment of catalog identity. "
         "For an https:// URI, also makes ONE real outbound HEAD request "
         "afterward to capture its ETag (same best-effort budget as "
         "register; NX_REFERENCE_ETAG_CAPTURE=0 disables it).",
)
@click.option(
    "--file-path",
    "file_path",
    default="",
    help="Catalog file_path column. Recovery path for entries "
         "whose recorded path no longer matches disk (e.g. a moved DEVONthink "
         "export) — the engine's UPDATABLE_DOC_COLUMNS already accepted this "
         "column; this flag exposes it on the CLI.",
)
@click.option(
    "--alias-of",
    "alias_of",
    default="",
    help="Canonical tumbler this entry is a duplicate of. "
         "Sets ONLY the alias pointer — it does NOT move source_uri and "
         "does NOT remap this entry's links onto the canonical, so a "
         "second entry can still surface in search results and its links "
         "still point at the alias. For the atomic path that does both "
         "in one transaction, use `nx catalog merge <dup> <canonical>` "
         "instead; reach for --alias-of only when you want "
         "the pointer set by itself, e.g. scripting the three-step "
         "recipe merge automates.",
)
@click.option("--bib-doi", default=None, help="Set the bib_doi column (a doi.org URL or doi: prefix is stripped; stored lower case).")
@click.option("--bib-year", default=None, type=int, help="Set the bib_year column (0 = unset).")
@click.option("--bib-venue", default=None, help="Set the bib_venue column.")
@click.option("--bib-authors", default=None, help="Set the bib_authors column.")
@click.option("--bib-citation-count", default=None, type=int, help="Set the bib_citation_count column.")
@click.option("--bib-openalex-id", default=None, help="Set the bib_openalex_id column.")
@click.option("--bib-semantic-scholar-id", default=None, help="Set the bib_semantic_scholar_id column.")
@click.option(
    "--clear-bib", "clear_bib", is_flag=True, default=False,
    help="Empty every bib_* column, the backend ids and bib_enriched_at included, so `nx enrich bib` looks the entry up "
         "again. Combined with --bib-* flags it clears first and then sets those. Also removes the bib_* keys older "
         "indexers left on the chunk rows this entry alone holds.",
)
@click.option("--owner", default="", help="Batch: update all entries for this owner")
@click.option("--search", "search_query", default="", help="Batch: update all entries matching this search")
def update_cmd(
    tumbler: str, title: str, author: str, year: int, corpus: str, meta: str, meta_unset: tuple[str, ...],
    source_uri: str, file_path: str, alias_of: str,
    bib_doi: str | None, bib_year: int | None, bib_venue: str | None, bib_authors: str | None,
    bib_citation_count: int | None, bib_openalex_id: str | None, bib_semantic_scholar_id: str | None,
    clear_bib: bool, owner: str, search_query: str,
) -> None:
    """Update catalog entry metadata. TUMBLER can be a tumbler or title.

    Batch mode: use --owner or --search to update multiple entries at once.
    Example: nx catalog update --owner 1.9 --corpus schema-evolution

    --source-uri sets or replaces the catalog identity URI. Use this to
    recover an entry whose DT-URI stamp failed during 'nx dt index'
    (the entry will carry source_uri=file://… instead of x-devonthink-
    item://<UUID>). The URI is validated against the same scheme allowlist
    as register-time. For an https:// URI, this also makes ONE real
    outbound HEAD request afterward to capture the resource's ETag (same
    best-effort, few-seconds-at-most budget as `register`; set
    NX_REFERENCE_ETAG_CAPTURE=0 to disable it).

    --file-path sets or replaces the catalog file_path column. Use this to
    repoint an entry whose recorded path is dead (moved/renamed on disk)
    without touching its source_uri identity.

    --alias-of points this entry at its canonical duplicate: a show on
    this tumbler afterward returns the canonical entry instead of the
    duplicate. It sets ONLY the alias pointer, in this one call — it does
    NOT move source_uri onto the canonical and does NOT remap this
    entry's links, so used alone it can leave the duplicate's identity
    URI orphaned and its links still pointing at the alias rather than
    the canonical. For the atomic path that does all three in one
    transaction (the recipe this flag existed to let an operator hand-
    assemble), use `nx catalog merge <dup> <canonical>` instead
    — that is the recovery path for a duplicate
    registration; reach for --alias-of by itself only when you
    deliberately want just the pointer set.

    \b
    Correcting a wrong bibliographic match (one entry at a time):
      --bib-doi / --bib-year / --bib-venue / --bib-authors /
      --bib-citation-count / --bib-openalex-id / --bib-semantic-scholar-id
                  set that bib_* column and stamp bib_enriched_at.
      --clear-bib empties all eight bib_* columns (the backend ids too), so
                  `nx enrich bib <collection>` looks the entry up again;
                  with --bib-* flags it clears first, then sets those.
                  The bib_* keys older indexers left on the chunk rows this
                  entry alone holds are removed too.
      --meta-unset KEY (repeatable), or a null value in --meta, removes a key
                  from the entry's metadata.
    """
    from nexus.commands import catalog as _cat_cmd  # noqa: PLC0415 — module-routed helper access keeps import acyclic + monkeypatch-visible

    bib_given = {
        "bib_doi": bib_doi, "bib_year": bib_year, "bib_venue": bib_venue, "bib_authors": bib_authors,
        "bib_citation_count": bib_citation_count, "bib_openalex_id": bib_openalex_id,
        "bib_semantic_scholar_id": bib_semantic_scholar_id,
    }
    bib_requested = clear_bib or any(v is not None for v in bib_given.values())
    if bib_requested and (owner or search_query):
        raise click.ClickException(
            "--clear-bib and --bib-* correct ONE document's bibliography; they cannot be combined with --owner/--search."
        )

    cat = _cat_cmd._get_catalog()
    writer = _cat_cmd._get_catalog_writer()
    fields: dict = {}
    if title:
        fields["title"] = title
    if author:
        fields["author"] = author
    if year:
        fields["year"] = year
    if corpus:
        fields["corpus"] = corpus
    delete_keys: list[str] = [k for k in meta_unset if k]
    if meta:
        to_set, to_delete = split_meta(meta)
        if to_set:
            fields["meta"] = to_set
        delete_keys.extend(k for k in to_delete if k not in delete_keys)
    if delete_keys:
        fields["meta_delete_keys"] = delete_keys
    if source_uri:
        fields["source_uri"] = source_uri
    if file_path:
        fields["file_path"] = file_path
    if alias_of:
        try:
            fields["alias_of"] = str(Tumbler.parse(alias_of))
        except ValueError as exc:
            # nexus-bt8w8: same clean-error convention as source_uri
            # (nexus-fb6x) — a malformed alias target is refused here
            # rather than discovered later on a resolve.
            raise click.ClickException(str(exc)) from exc
    if bib_requested:
        fields.update(bib_fields(clear=clear_bib, given=bib_given))
    if not fields:
        raise click.ClickException("No fields to update")

    if source_uri and (owner or search_query):
        # nexus-0ne1m critique (significant #3): refused outright, on two
        # independent grounds. (1) source_uri is a PER-DOCUMENT identity
        # (ux_catalog_documents_live_source_uri, catalog-016) -- setting
        # the SAME literal URI across a batch would have every entry but
        # the first lose the race to the engine's own unique index, a
        # confusing partial-batch failure with no clean per-entry report.
        # (2) even if source_uri varied per entry (it cannot, from one
        # CLI flag), best-effort ETag capture firing once per matched
        # document turns a metadata edit into an uncontrolled-fan-out
        # network sweep -- exactly the "silent network call" shape this
        # critique's Critical finding is about, multiplied by batch size.
        # `nx catalog backfill-etags` is the bounded, purpose-built sweep
        # for capturing ETags across many documents at once.
        raise click.ClickException(
            "--source-uri cannot be combined with --owner/--search: "
            "source_uri is a per-document identity, and batching would "
            "either collide on the engine's live-source_uri uniqueness "
            "constraint or silently fan out one ETag-capture HEAD request "
            "per matched document. Update one tumbler at a time, or run "
            "`nx catalog backfill-etags` to capture ETags in bulk."
        )

    # Batch mode
    if owner or search_query:
        entries = []
        if owner:
            entries = cat.by_owner(Tumbler.parse(owner))
        elif search_query:
            # nexus-3bafq: every match, not the first 50 (a batch update
            # silently skipped the rest).
            entries = cat.find_all(search_query)
        if not entries:
            raise click.ClickException("No entries matched")
        # nexus-xedhp: batch via update_many (service mode) instead of one
        # writer.update() per entry — every entry here shares the SAME
        # *fields* dict, the simplest case update_many was built for.
        # SQLite/daemon-mode writers don't expose update_many (capability
        # check falls back safely, unchanged behaviour there).
        _update_many = getattr(writer, "update_many", None)
        try:
            if callable(_update_many):
                _update_many([{"tumbler": str(e.tumbler), **fields} for e in entries])
            else:
                for entry in entries:
                    writer.update(entry.tumbler, **fields)
        except ValueError as exc:
            # nexus-fb6x: source_uri / file_path validation can raise
            # ValueError (unknown scheme, malformed URI, owner-root
            # mismatch). Re-raise as ClickException so the operator
            # sees a clean error line instead of a stack trace.
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Updated {len(entries)} entries")
        return

    # Single entry mode
    if not tumbler:
        raise click.ClickException("Provide a tumbler/title or use --owner/--search for batch")
    t = _cat_cmd._resolve_tumbler(cat, tumbler)
    try:
        writer.update(t, **fields)
        if source_uri:
            # nexus-0ne1m: --source-uri is the "refresh" path (recovering a
            # dead/replaced identity) — best-effort ETag capture, no-op for
            # every non-https scheme, never raises.
            from nexus.aspect_readers import record_https_etag  # noqa: PLC0415 — deferred local import — avoids import-time cost / circular deps

            record_https_etag(writer, t, source_uri)
    except ValueError as exc:
        # nexus-fb6x: same UX-cleanup as the batch path.
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Updated: {t}")
    if bib_requested:
        try:
            cleaned = strip_chunk_bib(t)
        except Exception as exc:  # noqa: BLE001 — the catalog row is written; surfaced as a non-zero exit with the rerun advice
            _log.warning("catalog_update_chunk_bib_strip_failed", tumbler=str(t), exc_info=True)
            raise click.ClickException(
                f"{t}: the catalog row was updated, but its chunk rows could not be cleaned of bib_* keys: {exc}. "
                "Run the same command again (it is idempotent)."
            ) from exc
        if cleaned:
            click.echo(f"Removed bib_* keys from {cleaned} chunk row(s) this entry alone holds.")


def register(group: click.Group) -> None:
    """Attach ``update`` to the shared ``catalog`` group."""
    group.add_command(update_cmd)
