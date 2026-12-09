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
import httpx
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

#: ``meta`` keys a wrong match also wrote (``nx enrich bib`` stores the matched paper's reference list in ``meta.references``);
#: ``--clear-bib`` removes them with the columns.
WRONG_MATCH_META_KEYS: tuple[str, ...] = ("references",)

_OLD_ENGINE = (
    "the engine does not support removing meta keys (--meta-unset, a null in --meta, --clear-bib's meta.references); "
    "it must be upgraded to the release that carries the meta_delete_keys update field. Nothing was written."
)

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
    (DOIs are case-insensitive)."""
    return _DOI_PREFIX.sub("", value.strip()).strip().lower()


def bib_fields(
    *, clear: bool, given: dict[str, Any], now: datetime | None = None,
) -> dict[str, Any]:
    """The catalog columns a ``--clear-bib`` and / or ``--bib-*`` request writes.

    ``clear`` starts from every bib column empty (``bib_enriched_at`` included, so the document reads as never enriched);
    each value in *given* then overrides its column, and setting a value that says something (not ``""`` or ``0``) stamps
    ``bib_enriched_at`` with *now* (the document was enriched by hand). A year or citation count below zero is refused."""
    fields: dict[str, Any] = dict(BIB_CLEARED) if clear else {}
    says_something = False
    for name, value in given.items():
        if value is None:
            continue
        column = _BIB_OPTION_COLUMNS[name]
        if column in ("bib_year", "bib_citation_count") and int(value) < 0:
            raise click.ClickException(f"--{name.replace('_', '-')} must not be negative")
        stored = normalize_doi(value) if column == "bib_doi" else value
        fields[column] = stored
        says_something = says_something or stored not in ("", 0)
    if says_something:
        fields["bib_enriched_at"] = (now or datetime.now(UTC)).isoformat()
    return fields


def split_meta(raw: str) -> tuple[dict[str, Any], list[str]]:
    """``--meta`` JSON as ``(keys to set, keys to delete)``: a TOP-LEVEL key whose value is JSON null is deleted (the RFC 7386
    merge-patch reading, one level deep), because the engine's merge would store the null under the key and leave it there;
    a null nested inside a value is stored as it is. A blank key is dropped from the delete list (the engine refuses it)."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise click.ClickException(f"--meta is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise click.ClickException("--meta must be a JSON object")
    return (
        {k: v for k, v in parsed.items() if v is not None},
        [k for k, v in parsed.items() if v is None and k.strip()],
    )


def _meta_delete_400(exc: BaseException) -> str | None:
    """The text of a 400 that names ``meta_delete_keys`` (the engine's refusal of that field), else ``None``."""
    if not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code != 400:
        return None
    try:
        body = exc.response.text
    except Exception:  # noqa: BLE001 — a streamed response has no text; the message still names the field
        body = ""
    text = f"{exc} {body}"
    return text if "meta_delete_keys" in text else None


def lacks_meta_delete(exc: BaseException) -> bool:
    """True when *exc* is the 400 an engine WITHOUT the ``meta_delete_keys`` update field answers: its column whitelist
    names the field as "column not updatable". The current engine's own validation errors on the field (more than 64 keys,
    not an array of strings) name it too and are not this."""
    text = _meta_delete_400(exc)
    return text is not None and "column not updatable" in text


def meta_delete_refusal(exc: BaseException) -> click.ClickException | None:
    """The clean error for a 400 about ``meta_delete_keys``: the upgrade message for an engine that lacks the field, the
    engine's own words for one that has it and refused the value; ``None`` for any other exception."""
    if lacks_meta_delete(exc):
        return click.ClickException(_OLD_ENGINE)
    text = _meta_delete_400(exc)
    return click.ClickException(f"the engine refused the meta keys to remove: {text}") if text is not None else None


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
    help="JSON object merged into the entry's metadata. A top-level key whose value is null is DELETED from it "
         "(the same as --meta-unset; this reading is this command's alone). Naming a key both here with a value and "
         "in --meta-unset is refused.",
)
@click.option(
    "--meta-unset", "meta_unset", multiple=True,
    help="Remove this key from the entry's metadata (repeatable). The merging --meta cannot remove a key. "
         "Needs an engine that carries the meta_delete_keys update field.",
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
@click.option(
    "--bib-doi", default=None,
    help="Set the bib_doi column (a doi.org URL or doi: prefix is stripped; stored lower case). A hand-set bib survives "
         "`nx enrich bib` only with a backend id (--bib-openalex-id or --bib-semantic-scholar-id); without one the next "
         "run looks the entry up again by chunk-text DOI or title and overwrites it. bib_doi is never the lookup key.",
)
@click.option("--bib-year", default=None, type=int, help="Set the bib_year column (0 = unset).")
@click.option("--bib-venue", default=None, help="Set the bib_venue column.")
@click.option("--bib-authors", default=None, help="Set the bib_authors column.")
@click.option("--bib-citation-count", default=None, type=int, help="Set the bib_citation_count column.")
@click.option("--bib-openalex-id", default=None, help="Set the bib_openalex_id column.")
@click.option("--bib-semantic-scholar-id", default=None, help="Set the bib_semantic_scholar_id column.")
@click.option(
    "--clear-bib", "clear_bib", is_flag=True, default=False,
    help="Empty every bib_* column, the backend ids and bib_enriched_at included, remove meta.references (a wrong match "
         "wrote that too), and remove the bib_* keys older indexers left on the chunk rows this entry alone holds. "
         "`nx enrich bib COLLECTION` then looks the entry up again, per collection, by a DOI in its chunk text or by "
         "title (never by bib_doi). A match also overwrites the catalog author and year: reset those with --author and "
         "--year. Combined with --bib-* flags it clears first and then sets those; a hand-set correction survives "
         "`nx enrich bib` only with a backend id (--bib-openalex-id or --bib-semantic-scholar-id).",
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
                  from the entry's metadata; --clear-bib also removes
                  meta.references. A match also overwrote author and year:
                  reset them with --author and --year.
      A hand-set bib survives `nx enrich bib` only with a backend id
      (--bib-openalex-id or --bib-semantic-scholar-id); that run is per
      collection and looks up by chunk-text DOI or title, never by bib_doi.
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
    delete_keys: list[str] = [k for k in dict.fromkeys(meta_unset) if k.strip()]
    if meta:
        to_set, to_delete = split_meta(meta)
        both = sorted(k for k in to_set if k in delete_keys)
        if both:
            raise click.ClickException(
                f"--meta sets {', '.join(both)} and --meta-unset removes it: name a key in one or the other."
            )
        if to_set:
            fields["meta"] = to_set
        delete_keys.extend(k for k in to_delete if k not in delete_keys)
    asked_to_delete = bool(delete_keys)   # the operator named keys to remove, as opposed to --clear-bib's own
    if clear_bib:
        delete_keys.extend(k for k in WRONG_MATCH_META_KEYS if k not in delete_keys)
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
                counts = _update_many([{"tumbler": str(e.tumbler), **fields} for e in entries])
                counts = counts if isinstance(counts, list) else []
                refused = sum(1 for c in counts if isinstance(c, int) and c < 0)
                # The engine marks an update it refused -1 and still answers 200 (an engine without meta_delete_keys
                # refuses every one; a blank key refuses its slot). The client reports a document whose per-document
                # fallback failed as 0 (its other callers count any truthy count as written, so it cannot be -1), and the
                # entries here are live, so 0 is a document that was not updated too.
                missed = sum(1 for c in counts if isinstance(c, int) and c == 0)
                if refused or missed:
                    said = []
                    if refused:
                        said.append(f"the engine refused {refused} of {len(entries)} updates (reported -1)")
                    if missed:
                        said.append(f"did not update {missed} of {len(entries)} (reported 0)")
                    raise click.ClickException(
                        "; ".join(said)
                        + ("." if refused + missed == len(entries) else "; the others were written.")
                        + (" If you used --meta-unset or a null in --meta, the engine must be upgraded to the release "
                           "that carries the meta_delete_keys update field." if refused and asked_to_delete else "")
                    )
            else:
                for entry in entries:
                    writer.update(entry.tumbler, **fields)
        except httpx.HTTPStatusError as exc:
            refusal = meta_delete_refusal(exc)
            if refusal is not None:
                raise refusal from exc
            raise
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
        try:
            writer.update(t, **fields)
        except httpx.HTTPStatusError as exc:
            if not lacks_meta_delete(exc):
                refusal = meta_delete_refusal(exc)
                if refusal is not None:
                    raise refusal from exc
                raise
            if asked_to_delete:
                raise click.ClickException(_OLD_ENGINE) from exc
            # Only --clear-bib's own meta.references removal needs the field: write the rest (an engine that refuses a
            # field writes nothing, so this is the first write) and say what is left.
            fields.pop("meta_delete_keys")
            writer.update(t, **fields)
            click.echo(
                "Note: this engine cannot remove meta keys, so meta.references was NOT removed; run "
                f"`nx catalog update {t} --meta-unset references` after the engine is upgraded.",
                err=True,
            )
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
