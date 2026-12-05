# SPDX-License-Identifier: AGPL-3.0-or-later
import shlex
import re
import sys
from collections.abc import Callable
from pathlib import Path

import click
import structlog

_log = structlog.get_logger(__name__)

from nexus.commands._help_links import COLLECTIONS_RULES_EPILOG
from nexus.commands._helpers import read_stdin_utf8
from nexus.corpus import (
    EmbeddingProfileMismatchError,
    LocalVoyageCredentialMissingError,
    store_read_scope,
    t3_collection_name,
    t3_collection_names_for_read,
)
from nexus.db import make_t3
from nexus.db.expire_sweep import ExpireReport, RetiredNote
from nexus.db.t3 import T3Database
from nexus.entity_keys import EntityConfigError, EntityKeyError
from nexus.errors import NoteUriEngineTooOldError, PutOversizedError
from nexus.metadata_schema import ttl_listing_label
from nexus import sensitivity as _sens
from nexus.sensitive_write import (
    ExternalEmbedderRefusedError,
    SensitiveFlagNotSetError,
    ack_help,
    import_ack_help,
    refuse_external_existing_note,
    resolve_sensitive_collection,
    sensitive_help,
    sensitive_write_kwargs,
)
from nexus.ttl import parse_ttl

# C0 (NUL, tab, CR, LF, ESC ...), DEL and C1 controls: stored chunk text printed to an operator's terminal must
# not move the cursor, overwrite a line or start an escape sequence (CSI is ESC [ or the single C1 byte 0x9b).
_CONTROL_CHARS: re.Pattern[str] = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _t3(*, prefetch_routing_listing: bool = False) -> T3Database:
    # No credential pre-flight (nexus-c7aj3): make_t3() constructs the
    # service-backed client unconditionally (RDR-155 P4a.2) — no call site
    # here can reach a direct-Chroma client, so a Chroma/Voyage cred check
    # at this boundary only ever produced false failures on migrated
    # installs. Legacy creds are migration-source config; the ETL that
    # reads them does its own checks. Real construction failures surface
    # as make_t3()'s own honest errors.
    try:
        if prefetch_routing_listing:
            # nexus-w032x: see get_http_vector_client.
            return make_t3(prefetch_routing_listing=True)
        return make_t3()
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc


@click.group()
def store() -> None:
    """Permanent semantic knowledge store (served by the native nexus-service: bge-768 locally, Voyage AI in cloud mode)."""


@store.command("put", epilog=COLLECTIONS_RULES_EPILOG)
@click.argument("source")
@click.option("--collection", "-c", required=True,
              help="Collection: the bare subject this note belongs to, such as "
                   "distributed-systems. Required: the placeholders default/knowledge/"
                   "notes/tmp/test are refused. Never a model token or version; the rules are linked at the end of this help.")
@click.option("--title", "-t", default="", help="Document title (required when SOURCE is -)")
@click.option("--tags", default="", help="Comma-separated tags")
@click.option("--category", default="", help="Category label")
@click.option("--ttl", default="permanent", show_default=True,
              help="TTL: Nd, Nw, or permanent")
@click.option("--entity-key", default="",
              help="Stable identifier this document names, such as CUST-0018, stamped into the "
                   "catalog document's metadata (never a chunk's). At most 256 characters, no "
                   "control characters, refused on a code__ collection. Unset: a collection "
                   "configured with an entity-key pattern stamps the title when the whole title "
                   "matches it. A re-put without it removes the stored key.")
@click.option("--sensitive", is_flag=True, default=False, help=sensitive_help())
@click.option("--ack-external-embedder", "ack_external_embedder", is_flag=True, default=False, help=ack_help())
@click.option("--session-id", default="", hidden=True,
              help="Deprecated: accepted and ignored. A write stores no session id.")
@click.option("--agent", default="", hidden=True, help="Source agent name")
def put_cmd(
    source: str,
    collection: str,
    title: str,
    tags: str,
    category: str,
    ttl: str,
    entity_key: str,
    sensitive: bool,
    ack_external_embedder: bool,
    session_id: str,
    agent: str,
) -> None:
    """Store SOURCE (file path or '-' for stdin) in the T3 knowledge store.

    SOURCE may be a file path or '-' to read from stdin.  When reading from
    stdin, --title is required.

    \b
    Examples:
      nx store put ./notes.md --collection distributed-systems --tags "arch,decision"
      echo "key insight" | nx store put - --title "finding-01" --collection vector-search
      nx store put ./doc.md --ttl 30d --title "sprint-notes"
    """
    if source == "-":
        if not title:
            raise click.ClickException("--title is required when reading from stdin (-)")
        content = read_stdin_utf8()
    else:
        path = Path(source)
        if not path.exists():
            raise click.ClickException(f"File not found: {source}")
        try:
            # utf-8-sig: Windows PowerShell 5.1 `Set-Content -Encoding UTF8` writes a
            # BOM, which would otherwise start every stored chunk (nexus-3ppub).
            content = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            raise click.ClickException(f"File {source!r} is not valid UTF-8.")
        if not title:
            title = path.name

    # MCP store_put refuses empty content up front ("content is required"); so does the CLI, with
    # the same clean error rather than a ValueError traceback from deep in the writer.
    if not content:
        raise click.ClickException(
            f"nothing to store: {'stdin' if source == '-' else repr(source)} is empty."
        )

    try:
        days = parse_ttl(ttl)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    # nexus-tk070.p6b fix-pass (nexus-24rof, RDR-194 D5): pass None through
    # verbatim rather than coercing to 0 — parse_ttl already rejects "0d"/
    # "0w" input (ValueError, caught above), so `days` is either None
    # (permanent) or a positive int here; db.put now rejects an explicit 0
    # itself as defense-in-depth, but this CLI path can never reach it.
    ttl_days = days

    # RDR-243: the usage, cloud and engine refusals, before the T3 handle, the register call and any
    # embedding. An engine that cannot hold the flag would otherwise drop it without an error.
    sensitive_write_kwargs(sensitive, "store put --sensitive", ack=ack_external_embedder)

    db = _t3()
    # nexus-hmxi: pass t3 so the resolver grandfathers an existing
    # legacy 2-segment collection ahead of the auto-promoted
    # conformant shape, keeping store/list/search aligned.
    # for_write=True (nexus-35ok4): this command WRITES new content —
    # a genuinely new corpus mints strictly (raises loud if
    # local.embed_model is voyage-shaped with no key configured).
    # nexus-0fw11: a placeholder subject raises PlaceholderCollectionError,
    # itself a ClickException, so the refusal prints cleanly here and on
    # every other CLI writer without a per-command catch.
    col_name = t3_collection_name(collection, t3=db, for_write=True)
    if sensitive:
        # RDR-243 Q3: a Voyage collection needs the acknowledgement; without it the note goes to the
        # bge collection of the same subject (local mode).
        # A live note of this title already in the Voyage collection would be left unflagged beside a
        # new note in the sibling: refuse that without the ack, before anything is written.
        refuse_external_existing_note(col_name, title, ack=ack_external_embedder, what="store put --sensitive")
        col_name = resolve_sensitive_collection(col_name, ack=ack_external_embedder, what="store put --sensitive")

    # RDR-223 P2.6 (nexus-z0o2p.16): the note is written by the note writer, the
    # same sequence MCP store_put runs (nexus-z0o2p.12). put_note owns the whole
    # caller protocol: split the note to the collection model's token window
    # (nexus-spujb), refuse an over-quota note before minting anything (nexus-xzyr3),
    # register the catalog document, begin the index-run fence, send the pieces
    # and the owner rows as ONE write_manifest_many request (the completion stamp
    # follows the post-store chains, stamp_note), and settle the outcome (fail the
    # fence, remove the row this call minted or put back the identity stamp it
    # changed). A chunk of the note
    # can therefore never land without its owner, and a failed request leaves the
    # previous manifest as it was. This command only words the result.
    from nexus.catalog.note_write import failure_message, fire_note_chains, put_note, stamp_note, superseded_line  # noqa: PLC0415 — deferred: heavy catalog import, rare/branch-local for CLI startup cost

    # nexus-s71lr, deliverable 3 (named literally: "nx store put"): a single
    # document is still ONE embed call, and a large document's embed can run
    # a minute+ with zero progress signal at all -- worse than the per-file
    # loops (not even a start/end line). Same _PhaseHeartbeat mechanism as
    # `nx index rdr`/`nx index pdf --dir`/`nx store import`: ticks every 5s
    # for as long as the write is in flight. arm() sits immediately before the
    # try/finally that guards it (code-review-expert finding d), nothing
    # risky in between.
    from nexus.commands.index import _PhaseHeartbeat  # noqa: PLC0415 — deferred cross-module import; avoids a hard import-time coupling between two independently-loadable command modules
    file_heartbeat = _PhaseHeartbeat(
        is_tty=sys.stdout.isatty(),
        echo=lambda msg, nl: click.echo(msg, nl=nl, err=True),
        interval=5.0,
        prefix="embed",
    )
    file_heartbeat.arm(f"storing {title or source}")
    try:
        outcome = put_note(
            content=content, collection=col_name, title=title, tags=tags,
            category=category, source_agent=agent,
            ttl_days=ttl_days, entity_key=entity_key, sensitive=sensitive,
        )
    except (PutOversizedError, NoteUriEngineTooOldError, EntityKeyError, EntityConfigError, SensitiveFlagNotSetError) as exc:
        # EntityKeyError: an --entity-key the put refuses (a code collection, a control character,
        # over 256 characters; nexus-fai28), raised before any register or write. EntityConfigError
        # names its config file and key. Any other ValueError keeps its traceback.
        # put_note refuses an over-quota note, or one the serving engine is too old to hold
        # (RDR-231, nexus-bivz3.13), before it mints a catalog row.
        raise click.ClickException(str(exc)) from exc
    finally:
        file_heartbeat.disarm()

    # One wording of every outcome that did not store (note_write.failure_message): the same table
    # MCP store_put, nx memory promote and the recovery import read, so a client-side refusal is told
    # to fix its key here exactly as it is there, and an outcome no command knows is never "Stored".
    message = failure_message(outcome, subject=repr(title), check="'nx store list'")
    if message is not None:
        raise click.ClickException(message)
    # nexus-9099: fire the three post-store hook chains so the chash index, taxonomy assignment and
    # aspect-extraction queue see CLI store-put events (RDR-095 symmetric-fire). fire_note_chains is
    # MCP store_put's shape (nexus-spujb): the single and batch chains see every piece, the document
    # chain sees the note once, whole, and carries the CATALOG tumbler (nexus-w8lg1). The manifest was
    # written by the one request above (the completion stamp follows the chains), so the batch chain
    # skips the manifest hook. doc_id is the source identity here: catalog identity for a note is
    # (collection, title) uniformly (nexus-sdp0u), whether SOURCE was a file or stdin: the file's
    # on-disk path is deliberately never passed through as catalog file_path, since that leg is
    # collection-blind and could match/clobber an unrelated `nx index md` document.
    fire_note_chains(outcome, content)
    # The completion stamp, LAST (RDR-223, nexus-z0o2p.34): a kill in a chain above leaves the fence
    # 'indexing', so the next put of the note redoes the write and fires the chains again.
    outcome = stamp_note(outcome)
    message = failure_message(outcome, subject=repr(title), check="'nx store list'")
    if message is not None:
        raise click.ClickException(message)
    pieces = outcome.pieces
    split_note = f"  ({len(pieces)} chunks, split to the embedding model's token window)" if len(pieces) > 1 else ""
    click.echo(f"Stored: {outcome.doc_id}  →  {col_name}{split_note}")
    # RDR-192 Step 13: only when the re-put's sweep removed chunks (or did not finish), so a first put
    # prints as before.
    if (superseded := superseded_line(outcome)) is not None:
        click.echo(superseded)


# nexus-8g79.10 (V1): catalog_store_hook moved to ``nexus.catalog.store_hook``
# (lower layer) so MCP infra can invoke without the MCP layer reaching up into
# this CLI module. The legacy private re-export (``_catalog_store_hook``) is
# gone (RDR-231, nexus-bivz3.15): it registered a note without the serving-engine
# floor check, and nothing in ``src/`` called it.
# nexus-spujb: ``get_cmd`` reads a split note back whole.
from nexus.catalog.store_hook import split_note_text as _split_note_text  # noqa: E402
# RDR-223 P2.6 (nexus-z0o2p.16): ``put_cmd`` writes through
# ``nexus.catalog.note_write.put_note``, so the split-write helpers it used to
# import here (tracked registration, rollbacks, the direct manifest write, the
# note splitters, the oversize check) are no longer re-exported from this module.


@store.command("list", epilog=COLLECTIONS_RULES_EPILOG)
@click.option("--collection", "-c", default="knowledge", show_default=True,
              help="Collection: a bare subject such as distributed-systems (default: "
                   "knowledge, every knowledge collection). Never a model token or "
                   "version; the rules are linked at the end of this help.")
@click.option("--limit", "-n", default=200, show_default=True,
              help="Maximum entries to show")
@click.option("--offset", default=0, show_default=True,
              help="Skip this many entries (for pagination)")
@click.option("--docs", is_flag=True, default=False,
              help="Show unique documents instead of individual chunks")
@click.option("--reapable", is_flag=True, default=False,
              help="List the chunks the engine's reapable predicate selects in --collection "
                   "(read-only; the set 'nx t3 gc' would quarantine). Requires --collection. "
                   "--limit bounds the rows shown.")
def list_cmd(collection: str, limit: int, offset: int, docs: bool, reapable: bool) -> None:
    """List entries in a T3 knowledge collection.

    With no --collection, lists the knowledge collections and their sizes
    (every live knowledge collection, as the MCP store_list does); name one to
    page its entries.
    """
    if reapable:
        # The operator must NAME the collection: the default ('knowledge') is a convenience for the
        # plain listing, but an audit of what garbage collection would take should never silently
        # target a collection the operator did not choose.
        from click.core import ParameterSource  # noqa: PLC0415 — deferred, branch-local

        ctx = click.get_current_context()
        if ctx.get_parameter_source("collection") in (ParameterSource.DEFAULT, ParameterSource.DEFAULT_MAP, None):
            raise click.UsageError("--reapable requires --collection (name the collection to inspect).")
        if docs or offset:
            raise click.UsageError("--reapable cannot be combined with --docs or --offset.")
    db = _t3()
    # nexus-9ts7n: the named collection is paged and its live model siblings are
    # named, as the MCP store_list does (nexus-50uw6); naming a sibling pages it.
    # nexus-2y8yw: bare "knowledge" is every knowledge collection (nexus-mgqs8), so
    # it lists the subjects with their sizes rather than paging one of them.
    if reapable:
        scope = t3_collection_names_for_read(collection, t3=db)
    else:
        scope, rows = _store_scope(collection, db, counts=True)
        if len(scope) > 1 and collection.strip() == "knowledge":
            from nexus.db.rows.registry_rows import label_rows_map  # noqa: PLC0415 — command-local import (RDR-229 P4.1 A8)

            counts = {n: r.get("count", "?") for n, r in label_rows_map(r for r in rows if isinstance(r, dict) and "name" in r).items()}
            click.echo(f"{len(scope)} knowledge collections (pass one as --collection to list its entries):")
            for name in scope:
                click.echo(f"  {name}  {counts.get(name, '?')} entries")
            if docs or offset:
                click.echo("  (--docs and --offset apply to a named collection)")
            return
    col_name = scope[0]
    also = (
        f"  also in this corpus: {', '.join(scope[1:])} (pass one as --collection to list it)\n"
        if len(scope) > 1 else ""
    )

    if reapable:
        _list_reapable(db, col_name, limit)
        return

    if docs:
        _list_documents(db, col_name, also=also)
        return

    entries = db.list_store(col_name, limit=limit, offset=offset)
    if not entries:
        click.echo(f"No entries in {col_name} at offset {offset}." + (f"\n{also.rstrip()}" if also else ""))
        return

    # Get total count for page info
    try:
        total = db.collection_info(col_name)["count"]
    except Exception:  # noqa: BLE001 — best-effort total count for display; '?' on any backend failure (incl. KeyError)
        total = "?"

    shown_start = offset + 1
    shown_end = offset + len(entries)
    # nexus-sis0m.3: `total` is the collection's STORED chunk count (the
    # cheap count); the rows listed are live ones, so after a delete the
    # two differ (shakeout 7.64.1 F10). Name it rather than imply live.
    click.echo(f"{col_name}  (showing {shown_start}-{shown_end}; {total} stored)\n" + also)
    # nexus-6pfgb.13 (RDR-236 Phase 2): as the MCP store_list, each chunk's title, tags, expiry and
    # index date are its owning note's own (note_display), from one owner lookup for the page.
    from nexus.catalog import store_hook as _store_hook  # noqa: PLC0415 — deferred to avoid CLI startup cost
    from nexus.context_annotations import SENSITIVE_READER_CLAUSE  # noqa: PLC0415 — as above
    from nexus.sensitive_output import (  # noqa: PLC0415 — as above
        BADGE, chunk_row_facts, cli_output_posture, first_sensitive_owner, stub_line, withheld_note,
    )

    owner_map = _store_hook.live_owner_entries(col_name, [e.get("id", "") for e in entries])
    # RDR-243 Phase 3 fix r1 (nexus-rfvyy.8): a sensitive note's title is content, and what this verb prints under
    # Claude Code reaches the session model (Q2): the stub in the row's slot, or the row with a badge in a terminal.
    # An unreadable catalog makes every row sensitive.
    withhold = cli_output_posture() == "withhold"
    facts = [
        chunk_row_facts(e.get("sensitive"), None if owner_map is None else owner_map.get(e.get("id", ""), []))
        for e in entries
    ]
    if not withhold and any(sens for sens, _o in facts):
        click.echo(SENSITIVE_READER_CLAUSE)
    withheld = 0
    for e, (sens, owners) in zip(entries, facts):
        if sens and withhold:
            withheld += 1
            click.echo(f"  {stub_line(first_sensitive_owner(owners))}")
            continue
        doc_id = e.get("id", "")  # RDR-180: full id — the list->get handle must round-trip
        shown = _store_hook.note_display(
            None if owner_map is None else owner_map.get(doc_id, []),
            row=e, row_title=e.get("title") or "", row_tags=e.get("tags") or "",
            row_ttl_days=e.get("ttl_days"), row_indexed_at=e.get("indexed_at") or "",
        )
        title = shown.title[:40]
        tag_str = f"  [{shown.tags}]" if shown.tags else ""
        badge = f"  {BADGE}" if sens else ""
        click.echo(f"  {doc_id}  {title:<40}  {shown.ttl:<24}  {shown.indexed}{tag_str}{badge}")
    if withheld:
        click.echo(f"[{withheld_note(withheld)}]")

    # A full page is the live signal that more rows may follow; the stored
    # total can exceed the live rows and point at an empty page (review of
    # 56bb2e88e).
    if len(entries) >= limit:
        click.echo(f"\n  Next page: --offset {shown_end}")


def _age_days(stamp: str) -> str:
    """*stamp* (an ISO-8601 timestamp) as whole days ('40d'), or '-' when it will not parse."""
    from datetime import UTC, datetime  # noqa: PLC0415  — stdlib deferred to call site (datetime)

    try:
        born = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return "-"
    if born.tzinfo is None:
        born = born.replace(tzinfo=UTC)
    return f"{max((datetime.now(UTC) - born).days, 0)}d"


def _reapable_known_collection(db: T3Database, col_name: str) -> bool:
    """True when *col_name* is a collection T3 holds chunks for or the catalog has registered, the
    same test ``nx t3 gc`` applies (``membership.collection_is_known`` for the catalog half). The
    engine answers a reapable listing for ANY name with an empty 200, so without this a typo reads
    "0 reapable chunks", the same words a clean collection gets."""
    if col_name in {c["name"] for c in db.list_collections(strict=True, routing=True)}:  # names only (nexus-mjmjl)
        return True
    from nexus.catalog.factory import make_catalog_reader  # noqa: PLC0415 — deferred for startup cost (nexus.catalog.factory)
    from nexus.catalog.membership import collection_is_known  # noqa: PLC0415 — deferred for startup cost (nexus.catalog.membership)

    cat = make_catalog_reader()
    return cat is not None and collection_is_known(cat, col_name)


def _list_reapable(db: T3Database, col_name: str, limit: int) -> None:
    """``nx store list --reapable``: the chunks of *col_name* that the engine's reapable predicate
    selects right now, from ``POST /v1/vectors/reapable`` (RDR-192 Step 8/10). Read-only and
    advisory: a lock-free snapshot with the engine's default grace, i.e. what ``nx t3 gc`` would
    take at this instant. Paged by keyset; ``limit`` bounds the rows printed.

    The age shown is days since ``ownerless_since``, the instant the engine's grace counts from: the
    later of ``last_written_at`` and the moment the chunk last lost an owner
    (``nexus.chunk_orphaned_at``). An engine that does not return the key (one older than the field)
    gets the write age in its place, which is at least the grace for every listed chunk but can
    overstate how long the chunk has been ownerless. ``last_written_at`` and ``created_at`` are
    printed beside it; ``created_at`` is write-once, so it is never the grace clock.

    ``title`` and ``catalog_doc_id`` are the chunk's MANIFEST owner's (RDR-236 Phase 3), blank/``-`` for a chunk
    no manifest row names; ``text_prefix``, the first 80 characters of the chunk's text, is the last column."""
    from nexus.db.http_vector_client import VectorServiceError  # noqa: PLC0415 — deferred for startup cost (nexus.db.http_vector_client)

    reapable_chunks = getattr(db, "reapable_chunks", None)
    if reapable_chunks is None:
        raise click.ClickException(
            "--reapable needs the engine-backed T3 handle (nexus.db.make_t3()); this one carries "
            "no reapable route."
        )
    if not _reapable_known_collection(db, col_name):
        raise click.ClickException(
            f"no collection named {col_name!r}; 'nx collection list' shows the names "
            f"'nx store list --reapable' takes."
        )
    shown = 0
    truncated = False
    try:
        for row in reapable_chunks(col_name):
            if shown >= limit:
                truncated = True
                break
            if shown == 0:
                click.echo(
                    f"{col_name}  (chash, ownerless_since, days ownerless, last_written_at, "
                    f"created_at, title, catalog_doc_id, text_prefix)\n"
                )
            written = row.get("last_written_at") or ""
            ownerless = row.get("ownerless_since") or written
            created = row.get("created_at") or ""
            title = (row.get("title") or "")[:40]
            doc = row.get("catalog_doc_id") or "-"
            # RDR-236 Phase 3: title and catalog_doc_id are the manifest owner's, so an ownerless chunk shows
            # neither; the first 80 characters of its text (engine 0.1.171 and later) are what names it.
            prefix = _CONTROL_CHARS.sub(" ", row.get("text_prefix") or "")
            click.echo(
                f"  {row.get('chash', '')}  {ownerless}  {_age_days(ownerless):>5}  {written}  "
                f"{created}  {title:<40}  {doc}" + (f"  {prefix}" if prefix else "")
            )
            shown += 1
    except VectorServiceError as exc:
        if exc.code == 404:
            raise click.ClickException(
                "The connected engine predates POST /v1/vectors/reapable; upgrade to an engine tag that carries it (compare the deployed "
                "engine's version against nexus.engine_version.REQUIRED_ENGINE_VERSION)."
            ) from exc
        raise click.ClickException(f"Failed to list reapable chunks for {col_name!r}: {exc}") from exc
    if shown == 0:
        click.echo(f"0 reapable chunks in {col_name}")
        return
    if truncated:
        click.echo(f"\n  More reapable chunks exist than --limit {limit}; raise --limit to see them.")


def _list_documents(db: T3Database, col_name: str, *, also: str = "") -> None:
    """List documents in a collection, grouped by the catalog manifest.

    Grouping is :func:`nexus.catalog.store_hook.group_documents`, shared
    with the MCP ``store_list(docs=True)`` view, which carried an independent
    copy of the same mistake this replaces: both grouped by each chunk row's
    own ``content_hash``, on the premise that a ``store_put`` note is one
    chunk. Note splitting (nexus-spujb, nexus-b2tld) falsified it, and a
    split note then listed as one row per piece under a repeated title.

    Chunk count is likewise derived from the grouping. It used to read a
    ``chunk_count`` metadata field that only the PDF indexer ever sets, so
    every ``store_put`` note printed ``?`` — the MCP side fixed that half
    alone, and the two displays disagreed.
    """
    try:
        total_chunks = db.collection_info(col_name)["count"]
    except KeyError:
        # nexus-sis0m.1: only an absent or empty collection lands here
        # (collection_info cannot tell the two apart), and it is reported the
        # way plain `store list` reports it, at exit 0. Every other failure,
        # a stopped service among them, used to print "Collection not found"
        # too, which reads as data loss; those now propagate.
        click.echo(f"No documents in {col_name}." + (f"\n{also.rstrip()}" if also else ""))
        return

    from nexus.catalog.store_hook import group_documents  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule)

    docs, degraded = group_documents(db, col_name, total_chunks)
    if not docs:
        click.echo(f"No documents in {col_name}." + (f"\n{also.rstrip()}" if also else ""))
        return

    click.echo(f"{col_name}  ({len(docs)} documents, {total_chunks} stored chunks)\n" + also)
    if degraded:
        click.echo(
            f"  NOTE: grouped by chunk, not by manifest — {degraded}. "
            "A split note appears as one row per piece.\n"
        )
    # page_count is not in ALLOWED_TOP_LEVEL — normalize() drops it so the
    # read always returned empty; removed in nexus-59j0. nexus-1oguj later
    # promoted extraction_method to canonical, but this compact list table
    # wasn't extended to show it (`nx store get` displays the per-chunk
    # value — see its display path).
    # RDR-243 Phase 3 fix r1 (nexus-rfvyy.8): a sensitive document's title is content (Q2, as the MCP docs view): the
    # stub under Claude Code, the row with a badge in a terminal. The list is sorted by title, so a stub left in place
    # would show where its title falls among the others: the sensitive rows go last (a stable sort).
    from nexus.context_annotations import SENSITIVE_READER_CLAUSE  # noqa: PLC0415 — deferred to avoid CLI startup cost
    from nexus.sensitive_output import BADGE, cli_output_posture, stub_line, withheld_note  # noqa: PLC0415 — as above

    withhold = cli_output_posture() == "withhold"
    docs = sorted(docs, key=lambda d: d.sensitive)
    if not withhold and any(d.sensitive for d in docs):
        click.echo(SENSITIVE_READER_CLAUSE)
    withheld = 0
    for i, doc in enumerate(docs, 1):
        if doc.sensitive and withhold:
            withheld += 1
            click.echo(f"  {i:3d}. {stub_line(doc.key)}")
            continue
        title = (doc.title or "untitled")[:60]
        indexed = (doc.indexed_at or doc.entry.get("indexed_at") or "")[:10]  # nexus-6pfgb.13: the document's own date first
        badge = f"  {BADGE}" if doc.sensitive else ""
        click.echo(f"  {i:3d}. {title:<60}  {doc.chunks:>4} chunks  {indexed}{badge}")
    if withheld:
        click.echo(f"[{withheld_note(withheld)}]")



def _store_scope(collection: str, db: T3Database, *, counts: bool = False) -> tuple[list[str], list]:
    """The collections a ``nx store`` read looks in, by the rule the MCP store
    tools use (:func:`nexus.corpus.store_read_scope`, nexus-2y8yw), and the live
    rows listed for it (empty unless the bare ``knowledge`` asked for them).

    The names come from the verb's own T3 handle, one listing, so the scope and
    the counts printed beside it are the client the verb reads through. Only a
    caller that prints *counts* asks for the full listing; the others read the
    routing one, which has the same collections without counting chunks (nexus-mjmjl).
    """
    from nexus.db.http_vector_client import is_live_collection_row  # noqa: PLC0415 — deferred: heavy module

    listed: list = []

    def _knowledge() -> list[str]:
        # A stopped service raises what the CLI group already turns into its
        # "did not answer" / "nx daemon service start" message (nexus-sis0m.1).
        rows = db.list_collections(routing=not counts)
        listed.extend(
            r for r in rows
            if isinstance(r, dict) and "name" in r and is_live_collection_row(r)
            and r.get("content_type") == "knowledge"  # no catalog row: left out, as resolve_corpus does
            and r.get("lifecycle_state", "live") == "live"
        )
        return sorted(r["name"] for r in listed)

    return store_read_scope(collection, t3=db, knowledge_collections=_knowledge), listed


@store.command("get", epilog=COLLECTIONS_RULES_EPILOG)
@click.argument("doc_id")
@click.option("--collection", "-c", default="knowledge", show_default=True,
              help="Collection: a bare subject such as distributed-systems (default: "
                   "knowledge, every knowledge collection). Never a model token or "
                   "version; the rules are linked at the end of this help.")
@click.option("--json", "json_out", is_flag=True, default=False,
              help="Output as JSON")
def get_cmd(doc_id: str, collection: str, json_out: bool) -> None:
    """Retrieve a T3 knowledge entry by its document ID.

    DOC_ID is the 64-char content-hash ID shown by 'nx store list'
    (the full sha256(chunk_text) hexdigest; earlier
    stores used the [:32] prefix form).

    \b
    Examples:
      nx store get a1b2c3d4e5f6789012345678901234abcdef0123456789abcdef0123456789ab
      nx store get a1b2c3d4e5f6789012345678901234abcdef0123456789abcdef0123456789ab --collection code__myrepo --json
    """
    db = _t3()
    # nexus-9ts7n: every live model sibling of the corpus, as the MCP store_get
    # reads (nexus-50uw6); a fully-qualified name is that one collection.
    scope, _rows = _store_scope(collection, db)
    col_name, entry = scope[0], None
    # RDR-243 Phase 2 (nexus-rfvyy.7.8): read once; a `nx store get` a model runs under NX_SENSITIVITY_POSTURE excludes.
    sensitivity = _sens.read_sensitivity()
    for candidate in scope:
        entry = db.get_by_id(candidate, doc_id, sensitivity=sensitivity)
        if entry is not None:
            col_name = candidate
            break
    if entry is None:
        raise click.ClickException(f"Entry {doc_id!r} not found in {', '.join(scope)}")
    # nexus-spujb: a note split to its model's token window reads back whole.
    split = _split_note_text(db, col_name, [entry["id"]], sensitivity=sensitivity)
    if split is not None:
        entry = {**entry, "content": split[1], "chunk_count": split[2]}

    # nexus-6pfgb.13 (RDR-236 Phase 2): the owning notes' own title, tags, expiry and index date
    # (note_display), one owner lookup for the whole display; the row speaks only where no catalog
    # value exists. The text form prints them; ``--json`` keeps the chunk row's keys as they are (the
    # last writer's, as before) and adds them as ``note``.
    from nexus.catalog.store_hook import live_owner_entries, note_display  # noqa: PLC0415 — deferred to avoid CLI startup cost

    owner_map = live_owner_entries(col_name, [entry["id"]])
    owners = None if owner_map is None else owner_map.get(entry["id"], [])

    # RDR-243 Phase 3 fix r1 (nexus-rfvyy.8): Q2's posture, as the MCP store_get. A sensitive note read under Claude
    # Code is the stub (nothing of it, id and body included); in a terminal it prints with a badge and the reader
    # clause. An unreadable catalog makes the note sensitive.
    from nexus.context_annotations import SENSITIVE_READER_CLAUSE  # noqa: PLC0415 — deferred to avoid CLI startup cost
    from nexus.sensitive_output import (  # noqa: PLC0415 — as above
        BADGE, chunk_row_facts, cli_output_posture, first_sensitive_owner, stub_line, withheld_note,
    )

    sens, sens_owners = chunk_row_facts(entry.get("sensitive"), owners)
    if sens and cli_output_posture() == "withhold":
        stub = stub_line(first_sensitive_owner(sens_owners))
        if json_out:
            import json  # noqa: PLC0415 — stdlib import kept branch-local
            click.echo(json.dumps({"sensitive": True, "withheld": stub}, indent=2))
        else:
            click.echo(stub)
            click.echo(f"[{withheld_note(1)}]")
        return
    shown = note_display(
        owners, row=entry, row_title=entry.get("title", ""), row_tags=entry.get("tags", ""),
        row_ttl_days=entry.get("ttl_days"), row_indexed_at=entry.get("indexed_at") or "",
    )

    if json_out:
        import json  # noqa: PLC0415 — stdlib import kept branch-local
        out = {**entry, "collection": col_name, "note": {
            "title": shown.title, "tags": shown.tags, "indexed": shown.indexed, "ttl": shown.ttl,
        }}
        # nexus-6pfgb.16: each owning document's own extraction facts (the chunk row's are the last
        # writer's), ONLY when some owner states any, so a note's JSON is unchanged.
        from nexus.catalog.store_hook import degraded_pages_for_chunk, extraction_facts  # noqa: PLC0415 — deferred to avoid CLI startup cost

        if facts := extraction_facts(owners):
            out["extraction"] = facts
        if owners is not None:
            # RDR-237: the text form prints the degraded pages of the catalog document(s) holding
            # this chunk, so the machine form carries them too, as `degraded_pages`: a list of
            # {tumbler, title, extraction_pages}, ONLY when some document has any (a clean or
            # non-PDF chunk's JSON is unchanged). A script finding degraded documents reads this
            # instead of scraping the text line.
            rows, _n = degraded_pages_for_chunk(col_name, entry["id"], owners=owners)
            if rows:
                out["degraded_pages"] = [
                    {"tumbler": t, "title": title, "extraction_pages": pages} for t, title, pages in rows
                ]
        if sens:
            out["sensitive"] = True
            out["badge"] = BADGE
        click.echo(json.dumps(out, indent=2))
    else:
        title, tags, indexed_at = shown.title, shown.tags, shown.indexed
        if sens:
            click.echo(BADGE)
            click.echo(SENSITIVE_READER_CLAUSE)
        # nexus-6pfgb.16: as the MCP store_get, the extractor, override and source are the owning
        # documents' catalog facts (extraction_lines), never the chunk row's.
        click.echo(f"ID:         {entry['id']}")
        click.echo(f"Collection: {col_name}")
        if title:
            click.echo(f"Title:      {title}")
        if tags:
            click.echo(f"Tags:       {tags}")
        if indexed_at:
            click.echo(f"Indexed:    {indexed_at}")
        if shown.ttl not in ("permanent", "unknown"):
            click.echo(f"TTL:        {shown.ttl}")
        from nexus.catalog.store_hook import degraded_pages_lines, extraction_lines  # noqa: PLC0415 — deferred to avoid CLI startup cost

        for line in extraction_lines(owners):
            click.echo(line)
        if owners is not None:
            # RDR-237: same line as the MCP store_get, from the same helper.
            for line in degraded_pages_lines(col_name, entry["id"], owners=owners):
                click.echo(line)
        click.echo(f"\n{entry.get('content', '')}")


def _reap_catalog_for_doc_ids(doc_ids: list[str], *, expected_collection: str | None) -> None:
    """Best-effort: tombstone catalog entries for T3 docs about to be deleted.

    Why: ``nx store delete`` removed only the T3 doc, leaving the catalog
    entry visible to ``nx catalog list`` until the next ``nx catalog gc``.
    Eventual consistency surprised users who expected delete to be atomic.
    Skipped silently when the catalog is uninitialised.

    Thin wrapper around :func:`nexus.catalog.store_hook.reap_catalog_manifest_for_chashes`
    (nexus-o8dil.5: relocated to that lower layer so ``db/http_vector_client.py``'s
    ``expire()`` can share it too, without a db-layer-imports-commands-layer
    inversion). Kept here, at this name, because ``tests/test_5axey_chash_catalog_lookups.py``
    and ``tests/test_kmo9h_catalog_gate_census.py`` import and call it directly.

    CALL BEFORE deleting the T3 chunk(s), not after — see the relocated
    function's docstring for why the order is load-bearing (RDR-191 F10c's
    anti-join). CALL ONLY after confirming *doc_ids* actually exist in the
    target T3 collection (nexus-c53hy) — its chash resolution is scoped to
    *expected_collection* plus blank-collection ghosts (nexus-r3cdg), so
    calling it before knowing whether the T3 delete will find anything can
    still tombstone a ghost that happens to share the chash. See ``delete_cmd``'s ``--id``
    branch for the existence-check-first call shape.

    *doc_ids* are T3 chunk natural ids (chashes), not tumblers.
    *expected_collection* is REQUIRED, no default (nexus-h7nax — see
    :func:`reap_catalog_manifest_for_chashes`'s docstring for why a
    defaultable guard is the recurring failure mode here). Forwarded
    verbatim as a defense-in-depth scoping guard; pass ``None`` explicitly
    when there is genuinely no collection to scope to.
    """
    from nexus.catalog.store_hook import reap_catalog_manifest_for_chashes  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost

    reap_catalog_manifest_for_chashes(doc_ids, expected_collection=expected_collection)


@store.command("delete")
@click.option("--collection", "-c", required=True,
              help="Collection name (required)")
@click.option("--id", "doc_id", default=None,
              help="Exact 64-char content-hash document ID from 'nx store list'")
@click.option("--title", default=None,
              help="Title of the document(s) to delete; a chunk another document "
                   "still holds is kept and that document named")
@click.option("--yes", "-y", is_flag=True, default=False,
              help="Skip confirmation prompt")
def delete_cmd(collection: str, doc_id: str | None, title: str | None, yes: bool) -> None:
    """Delete an entry from a T3 knowledge collection.

    Use --id for a single known entry, --title to delete all chunks of a document.
    To remove an entire collection use: nx collection delete <name>

    Note: T3 chunk natural IDs are content-derived
    (the full sha256(text) hexdigest), so two documents with identical
    content share one T3 row. --title removes the named document and keeps
    any chunk another document still holds, naming that document.
   --id names a chunk; one that two documents share is
    kept for both.
    """
    if not doc_id and not title:
        raise click.UsageError("provide --id or --title")
    if doc_id and title:
        raise click.UsageError("--id and --title are mutually exclusive")

    db = _t3()
    col_name = t3_collection_name(collection, t3=db)

    if doc_id:
        # nexus-c53hy (RDR-191 P2 round-2 fix): resolve-and-VERIFY before
        # reaping. A collection-scoped T3 existence check runs FIRST -- a
        # doc_id that is not actually in col_name (bogus/stale, or paired
        # with the wrong --collection) is caught here, before the catalog
        # reap ever fires. When this landed the reap resolved purely by
        # chash and could tombstone a live, unrelated document owning this
        # exact chash under a DIFFERENT collection -- the inverse of the
        # F10c bug class this whole area exists to fix. The reap is now
        # collection-scoped itself (nexus-r3cdg); this check stays as the
        # primary layer.
        if db.get_by_id(col_name, doc_id, sensitivity="include") is None:
            # nexus-9ts7n: a delete stays in the one collection it names (reads span
            # the corpus's siblings, a delete does not), so say which sibling has it.
            hint = _holder_hint(db, collection, col_name, lambda s: db.get_by_id(s, doc_id, sensitivity="include") is not None)
            raise click.ClickException(f"Entry {doc_id!r} not found in {col_name}{hint}")

        # nexus-o8dil.5 (RDR-191 F10c follow-up): reap BEFORE delete, not
        # after. PgVectorRepository#delete's anti-join refuses to delete a
        # chash any LIVE manifest row still references -- including this
        # very document's own not-yet-tombstoned manifest row. Reaping
        # first tombstones the owning document so the anti-join sees no
        # live reference and the delete can actually succeed; reaping
        # after (the old order) left the manifest row live at delete
        # time, so the delete was silently refused and the reap ran too
        # late to matter. See store_hook.reap_catalog_manifest_for_chashes.
        # Now gated on the existence check above, and scoped to col_name
        # as a second defense-in-depth layer.
        _reap_catalog_for_doc_ids([doc_id], expected_collection=col_name)
        if not db.delete_by_id(col_name, doc_id):
            # Existence was confirmed a moment ago, so this is NOT a plain
            # "not found" -- either a genuine race (something else deleted
            # it concurrently) or the delete hit the anti-join because the
            # reap above declined to act (e.g. an ambiguous chash shared
            # with another live document). Distinguish from the true
            # not-found case above; the reap for this id has already run.
            raise click.ClickException(
                f"Entry {doc_id!r} existed in {col_name} moments ago but the "
                "delete did not remove it -- likely anti-join-protected by "
                "another live reference, or a concurrent modification. Any "
                "catalog cleanup for it has already run; check 'nx catalog "
                "list' / 'nx catalog reconcile'."
            )
        click.echo(f"Deleted: {doc_id}  from  {col_name}")
    else:
        _delete_by_title(
            db, col_name, title, yes,
            hint=lambda: _holder_hint(db, collection, col_name, lambda s: bool(db.find_ids_by_title(s, title))),
        )


def _holder_hint(db: T3Database, collection: str, col_name: str, holds: Callable[[str], bool]) -> str:
    """``; it is in S: pass --collection S`` for the first other collection a
    read of *collection* would look in (``nx store get``'s scope) that *holds*
    what a delete did not find in *col_name*, else empty (nexus-9ts7n,
    nexus-jald5). Read-only and best effort: a delete never reaches into a
    collection it was not given, and a probe that fails leaves the plain
    not-found message."""
    try:
        others = [s for s in _store_scope(collection, db)[0] if s != col_name]
        holder = next((s for s in others if holds(s)), None)
    except Exception:  # noqa: BLE001 — the hint only improves a not-found answer; it must not replace it
        _log.warning("store_delete_holder_hint_failed", collection=col_name, exc_info=False)
        return ""
    return f"; it is in {holder}: pass --collection {shlex.quote(holder)}" if holder else ""


def _delete_by_title(
    db: T3Database, col_name: str, title: str, yes: bool,
    hint: Callable[[], str] = str,
) -> None:
    """``--title`` names documents (nexus-sis0m.5).

    Catalog documents titled *title* are tombstoned with their own manifest
    rows retracted first; their chunks are then deleted, and any chunk
    another live document still holds is kept and that document named.
    Chunks whose row title matches but that no catalog document owns (a
    note stored before the catalog, or with the catalog down) go through
    the older chunk-title path alongside.
    """
    from nexus.catalog.store_hook import (  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost
        live_holders_of_chashes,
        reap_catalog_documents_by_title,
        title_reap_candidates,
    )

    row_ids = db.find_ids_by_title(col_name, title)

    def present(chash: str) -> bool:
        return db.get_by_id(col_name, chash, sensitivity="include") is not None

    docs = reap_catalog_documents_by_title(col_name, title, row_ids, present) if yes else None
    if not yes:
        # Count before asking, act after: the reap tombstones, so it cannot
        # run ahead of the confirmation. The count is the reap's own
        # candidate set, so the prompt names what will be touched.
        from nexus.catalog.factory import make_catalog_reader  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost

        reader = make_catalog_reader()
        n_docs = 0
        if reader is not None:
            try:
                n_docs = len(title_reap_candidates(reader, col_name, title, row_ids, present))
            finally:
                reader.close()
        if not n_docs and not row_ids:
            raise click.ClickException(f"No entries with title {title!r} in {col_name}{hint()}")
        click.echo(
            f"Found {n_docs} document(s) and {len(row_ids)} chunk(s) titled "
            f"{title!r} in {col_name}."
        )
        click.confirm("Delete?", abort=True)
        docs = reap_catalog_documents_by_title(col_name, title, row_ids, present)

    reaped = docs.documents if docs else ()
    if not reaped and not row_ids and not (docs and docs.failures):
        raise click.ClickException(f"No entries with title {title!r} in {col_name}{hint()}")

    # Chunks titled *title* that no reaped document named: the chunk-title
    # path, reap-before-delete, exactly as before.
    doc_chashes = list(docs.chashes) if docs else []
    # A failed document's chunks are held back from the chunk-title path
    # too: that path resolves a chunk to its sole owner and would reap the
    # very document the title reap just refused.
    skip = set(doc_chashes) | set(docs.held if docs else ())
    loose = [i for i in row_ids if i not in skip]
    if loose:
        _reap_catalog_for_doc_ids(loose, expected_collection=col_name)
    targets = list(dict.fromkeys(doc_chashes + loose))

    for tumbler, _t in reaped:
        click.echo(f"Deleted document {title!r} ({tumbler}) from {col_name}.")
    # nexus-o8dil.45: the server-reported count, never len(targets): the
    # engine's anti-join keeps a chunk another live document still holds.
    try:
        deleted = db.batch_delete(col_name, targets) if targets else 0
    except Exception as exc:
        # The documents above are already tombstoned; their chunks stay
        # until a retry or purge-trash sweeps them.
        raise click.ClickException(
            f"the chunk delete failed after {len(reaped)} document(s) were "
            f"tombstoned ({type(exc).__name__}: {exc}); re-run the delete to "
            "remove the chunks."
        ) from exc
    if deleted:
        click.echo(f"Deleted {deleted} {'entry' if deleted == 1 else 'entries'} with title {title!r} from {col_name}.")
    kept = len(targets) - deleted
    holders = live_holders_of_chashes(col_name, targets) if kept > 0 else {}
    if kept > 0:
        named = sorted({f"{t!r} ({tb})" for hs in holders.values() for tb, t in hs})
        click.echo(
            f"  {kept} of {len(targets)} chunk(s) kept: still held by "
            + (", ".join(named) if named else "another live document")
            + ".",
            err=True,
        )
    failures = docs.failures if docs else ()
    for tumbler, err in failures:
        click.echo(f"  document {tumbler} was NOT deleted: {err}", err=True)
    if failures or (not reaped and deleted == 0):
        # *title* was not removed as asked: a document left live, or only
        # uncataloged chunks, every one of them kept.
        raise click.ClickException(
            f"{title!r} was not fully deleted from {col_name}; see above."
        )


@store.command("expire")
@click.option("--dry-run", is_flag=True, default=False,
              help="List the notes this would retire and write nothing. Judged by the same catalog TTL the real run uses.")
def expire_cmd(dry_run: bool) -> None:
    """Remove T3 knowledge__ entries whose TTL has expired.

    Each note is judged by its own TTL and its own put time, kept in its catalog entry,
    not by the chunk row it shares with any note of identical text. A lapsed note is retired; its chunk
    is deleted only when no other live note holds it. Every retired note is printed (collection, title,
    tumbler, the instant its TTL ran out) before the totals.
    """
    from nexus.db.http_vector_client import HttpVectorClient  # noqa: PLC0415 — command-local; keeps CLI startup flat

    db = _t3()
    if not isinstance(db, HttpVectorClient):  # the in-memory facade (tests) has no catalog to judge notes by
        if dry_run:
            raise click.ClickException("--dry-run needs the service-backed store: only it judges notes by their catalog TTL.")
        count = db.expire()
        click.echo(f"Expired {count} {'entry' if count == 1 else 'entries'}.")
        return
    report = db.expire_report(dry_run=dry_run)
    count = report.chunks_deleted
    held = len(report.catalog_ttl_stale)
    held_text = f" {held} lapsed {'note' if held == 1 else 'notes'} held, not retired." if held else ""
    if dry_run:
        _echo_expire_dry_run(report, held_text)
    else:
        for note in report.retired:
            click.echo(_retired_line("retired", note))
        click.echo(f"Expired {count} {'entry' if count == 1 else 'entries'}.{held_text}")
        if report.notes_tombstoned:
            n = report.notes_tombstoned
            click.echo(f"{n} {'note' if n == 1 else 'notes'} retired; {count} {'chunk' if count == 1 else 'chunks'} deleted.")
    skipped = report.retired_collections_skipped
    if skipped:
        click.echo(
            f"{len(skipped)} retired collection{' was' if len(skipped) == 1 else 's were'} not swept (the engine "
            f"refuses a read of a retired collection that has no live successor): {', '.join(skipped)}",
            err=True,
        )
    if report.row_ttl_unattributed:
        click.echo(
            f"{report.row_ttl_unattributed} chunk(s) carry a lapsed TTL on the chunk row but are held by "
            "several notes, or by one note whose own TTL the catalog does not record and whose write the "
            "row is not, so none was judged by it.",
            err=True,
        )
    if report.catalog_ttl_stale:
        for tumbler, title in report.catalog_ttl_stale:
            click.echo(
                f"  note {tumbler} ({title!r}) has lapsed in the catalog but was NOT retired: a chunk row of it "
                "records a later put than its catalog TTL (the cause may be an older client or an import). "
                "It never expires until it is re-put with this client (with or without --ttl) or deleted "
                "with nx store delete --title.",
                err=True,
            )
    if report.failures:
        verb = "would NOT be retired" if dry_run else "was NOT retired"
        for tumbler, why in report.failures:
            click.echo(f"  note {tumbler} {verb}: {why}", err=True)
        raise click.ClickException(
            f"{len(report.failures)} lapsed note(s) {'could not be judged' if dry_run else 'were not retired and stay live'}"
            f"{'' if dry_run else '; run it again once fixed'}."
        )


def _retired_line(verb: str, note: RetiredNote) -> str:
    """One audit line: ``<verb>  <collection>  '<title>' (<tumbler>)  expired <instant>``; the basis is named
    only when it is not the catalog's."""
    expired = note.expires_at or "(instant unknown)"
    via = "" if note.basis == "catalog" else f" (judged by its {note.basis})"
    # Catalog titles are user and file data: repr() quotes them and escapes control characters.
    return f"  {verb}  {note.collection}  {note.title!r} ({note.tumbler})  expired {expired}{via}"


def _echo_expire_dry_run(report: ExpireReport, held_text: str) -> None:
    """The ``--dry-run`` summary: each note it would retire, then what the real run would send to the engine's
    delete. It never says anything was expired or retired: nothing was."""
    retired = report.retired
    for note in retired:
        click.echo(_retired_line("would retire", note))
    n = len(retired)
    click.echo(f"Would retire {n} {'note' if n == 1 else 'notes'}.{held_text}")
    chunks = report.candidate_chunks
    orphans = report.orphan_chunks
    if chunks:
        extra = f" ({orphans} with no live note)" if orphans else ""
        click.echo(
            f"{chunks} {'chunk' if chunks == 1 else 'chunks'} would go to the delete{extra}; the engine keeps any "
            "chunk another live note still holds."
        )
    click.echo("Dry run: nothing was written.")


def _echo_left_out(result: dict) -> None:
    """Say which documents the import left chunks out of, and why. A document another run left
    ``indexing`` or ``failed`` is kept by the same rule as a finished one, but it is not one "with a
    different chunk list": it is unfinished, and the message says that."""
    docs = result.get("unowned_documents") or []
    if not result.get("unowned_count") or not docs:
        return
    target = result.get("collection_name", "")
    unfinished = [d for d in docs if d.get("index_state") in ("indexing", "failed")]
    current = [d for d in docs if d.get("index_state") not in ("indexing", "failed")]
    restore = (
        "To restore one from this file instead, delete it (this discards its current version, and "
        "--title removes every document with that title in the collection), then import again:"
    )
    for group, lead in (
        (current, "their {n} document(s) already exist with a different chunk list, which an import "
                  "never replaces, and a chunk is never stored without its owner."),
        (unfinished, "their {n} document(s) were left unfinished by another run (another export, "
                     "or an index run, left them indexing or failed), and an import finishes "
                     "only the runs of its own file; a chunk is never stored without its owner."),
    ):
        if not group:
            continue
        left = sum(int(d.get("left_out") or 0) for d in group)
        click.echo(f"  {left} records were left out of the import: " + lead.format(n=len(group)) + " " + restore)
        for d in group[:5]:
            title = d.get("title")
            tumbler = d.get("tumbler")
            if title is None:
                click.echo(f"    (could not look up document {tumbler}'s title; see nx catalog show {tumbler})")
            elif not title:
                click.echo(f"    (document {tumbler} has no title; see nx catalog show {tumbler})")
            else:
                # Catalog titles are user and file data: quote them so a
                # pasted command cannot run anything else.
                safe = "".join(ch for ch in title if ch.isprintable())
                click.echo(f"    nx store delete -c {shlex.quote(target)} --title {shlex.quote(safe)}")
        if len(group) > 5:
            click.echo(f"    ... and {len(group) - 5} more")


def _resolve_bare_subject(collection: str, *, t3: object | None = None, for_write: bool = False) -> str:
    """Resolve a ``--collection`` argument for export and import the way
    every other store verb does (:func:`t3_collection_name` with *t3*).

    A bare subject resolved from nexus-8o7ae on; a legacy two-segment name
    still passed raw, reached the exporter's model gate unresolved, where
    the model is guessed from the prefix, and a bge install was refused as
    a Voyage target, while export looked for a collection by that literal
    name (nexus-sis0m.5). With *t3*, an existing legacy collection is
    grandfathered and a missing one promoted to the conformant name.

    A write naming a placeholder subject is refused by the resolver, except
    into a collection that already exists under exactly that name: that is
    a restore, the case ``allow_placeholder`` exists for, and a raw legacy
    import such as ``knowledge__knowledge`` worked before this resolved.
    """
    from nexus.catalog.rows.legacy_names import split_candidate_collection_name  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost

    restore = bool(
        for_write and t3 is not None
        and split_candidate_collection_name(collection)[0]
        and t3.collection_exists(collection)  # type: ignore[attr-defined]
    )
    return t3_collection_name(
        collection, t3=t3, for_write=for_write, allow_placeholder=restore,
    )


@store.command("export")
@click.argument("collection", default="", required=False)
@click.option("--output", "-o", default=None,
              help="Output file path (.nxexp) or directory (when --all).")
@click.option("--include", "includes", multiple=True,
              help="Glob pattern matched against source_path. Repeat for OR logic.")
@click.option("--exclude", "excludes", multiple=True,
              help="Glob pattern matched against source_path. Repeat for OR logic.")
@click.option("--all", "export_all", is_flag=True, default=False,
              help="Export every collection to separate .nxexp files.")
def export_cmd(
    collection: str,
    output: str | None,
    includes: tuple[str, ...],
    excludes: tuple[str, ...],
    export_all: bool,
) -> None:
    """Export a T3 collection to a portable .nxexp backup file.

    The export preserves all documents, metadata, and embeddings, enabling
    later import without re-embedding (saves Voyage AI API costs).

    \b
    Examples:
      nx store export code__myrepo -o myrepo-backup.nxexp
      nx store export code__myrepo --include "*.py" -o python-only.nxexp
      nx store export --all
      nx store export --all -o /path/to/backup-dir/
    """
    from datetime import date  # noqa: PLC0415 — stdlib import kept branch-local

    from nexus.errors import EmbeddingModelMismatch, FormatVersionError  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost
    from nexus.exporter import export_collection  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost
    from nexus.label_filename import safe_label_filename  # noqa: PLC0415 — deferred, as export_collection above

    if export_all and collection:
        raise click.UsageError("Cannot specify COLLECTION together with --all.")
    if not export_all and not collection:
        raise click.UsageError("Provide a COLLECTION name or use --all.")

    db = _t3()

    if export_all:
        # One .nxexp file per collection; output may be a directory.
        out_dir = Path(output) if output else Path.cwd()
        if output and not out_dir.exists():
            out_dir.mkdir(parents=True, exist_ok=True)
        from nexus.collection_errors import RetiredNoSuccessorError  # noqa: PLC0415 — deferred: CLI startup cost
        from nexus.db.engine_errors.retired_rows import RetiredSkips  # noqa: PLC0415 — deferred: CLI startup cost

        # RDR-229 R7: the engine refuses a by-label read of a retired collection that has no live successor. The
        # listing cannot say which rows those are, so the export decides: it is reported below, never an ERROR line.
        collections_info = db.list_collections()
        retired_skipped = RetiredSkips("store_export_all")
        if not collections_info:
            click.echo("No collections found.")
            return
        today = date.today().isoformat()
        total_exported = 0
        for info in collections_info:
            col_name: str = info["name"]
            fname = f"{safe_label_filename(col_name)}-{today}.nxexp"  # a label may hold ':', '\\', '..' (RDR-229 P3.6)
            out_path = out_dir / fname
            try:
                result = export_collection(
                    db=db,
                    collection_name=col_name,
                    output_path=out_path,
                    includes=includes,
                    excludes=excludes,
                )
                click.echo(
                    f"Exported {result['exported_count']:>6} records  "
                    f"{col_name}  ->  {out_path.name}"
                )
                total_exported += result["exported_count"]
            except RetiredNoSuccessorError:
                retired_skipped.add(col_name)
            except Exception as exc:  # noqa: BLE001 — per-collection export failure surfaced via click.echo, loop continues
                click.echo(f"ERROR exporting {col_name}: {exc}", err=True)
        exported_n = len(collections_info) - len(retired_skipped.names)
        click.echo(f"\nTotal: {total_exported} records across {exported_n} collections.")
        if retired_skipped:
            n = len(retired_skipped.names)
            click.echo(
                f"{n} retired collection{' was' if n == 1 else 's were'} "
                f"not exported (the engine refuses a read of a retired collection that has no live successor): "
                f"{', '.join(retired_skipped.names)}",
                err=True,
            )
    else:
        col_name = _resolve_bare_subject(collection, t3=db)
        out_path = Path(output) if output else Path(f"{safe_label_filename(col_name)}.nxexp")
        try:
            result = export_collection(
                db=db,
                collection_name=col_name,
                output_path=out_path,
                includes=includes,
                excludes=excludes,
            )
        except (EmbeddingModelMismatch, FormatVersionError) as exc:
            raise click.ClickException(str(exc)) from exc
        except Exception as exc:
            raise click.ClickException(f"Export failed: {exc}") from exc

        size_kb = result["file_bytes"] / 1024
        click.echo(
            f"Exported {result['exported_count']} records from {col_name} "
            f"-> {out_path}  ({size_kb:.1f} KB, {result['elapsed_seconds']:.1f}s)"
        )


@store.command("import")
@click.argument("file", type=click.Path(exists=True))
@click.option("--collection", "-c", default=None,
              help="Override target collection name (default: from export header).")
@click.option("--remap", "remaps", multiple=True,
              help="Path substitution: /old/path:/new/path  (repeat for multiple remaps).")
@click.option("--assume-model", default=None,
              help="Override the export header's declared embedding model. "
                   "Pre-migration .nxexp files can carry a wrong label (GH #1370); "
                   "use this to supply the true model instead of trusting the header.")
@click.option("--skip-existing", is_flag=True, default=False,
              help="Do not send the text or vector of a record whose chunk the target collection "
                   "already holds: the stored chunk and vector stay, and the record still gets "
                   "its owner. Without it every record is written with the file's vector, which "
                   "replaces a stored one.")
@click.option("--ack-external-embedder", "ack_external_embedder", is_flag=True, default=False,
              help=import_ack_help())
def import_cmd(
    file: str,
    collection: str | None,
    remaps: tuple[str, ...],
    assume_model: str | None,
    skip_existing: bool,
    ack_external_embedder: bool,
) -> None:
    """Import a .nxexp export file into T3.

    Embedding model validation is enforced: importing a code__ export into a
    docs__ collection (or vice versa) is rejected to prevent silent corruption
    of the target collection's vector space. Non-conformant legacy chunk ids
    (pre-migration backups) are re-hashed to content-derived ids automatically.

    \b
    Examples:
      nx store import myrepo-backup.nxexp
      nx store import myrepo-backup.nxexp --remap "/old/path:/new/path"
      nx store import myrepo-backup.nxexp --collection code__newname
      nx store import old-backup.nxexp --assume-model bge-base-en-v15-768
      nx store import partial-backup.nxexp --skip-existing
    """
    from nexus.errors import (  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost
        EmbeddingDimensionMismatch,
        EmbeddingModelMismatch,
        FormatVersionError,
    )
    from nexus.exporter import import_collection  # noqa: PLC0415 — deferred to avoid import cycle / CLI startup cost

    # Parse --remap options (format: old:new).
    parsed_remaps: list[tuple[str, str]] = []
    for remap in remaps:
        if ":" not in remap:
            raise click.UsageError(
                f"--remap requires old:new format (e.g. /old/path:/new/path), "
                f"got: {remap!r}"
            )
        old, new = remap.split(":", 1)
        if not old:
            raise click.UsageError(
                f"--remap old prefix cannot be empty, got: {remap!r}"
            )
        parsed_remaps.append((old, new))

    db = _t3()
    input_path = Path(file)
    # nexus-8o7ae: passed raw, a bare subject reached the exporter's model
    # gate unresolved and was refused as a voyage-code-3 target on a bge
    # install. The resolve's two profile refusals name their remedy; exit
    # cleanly with it, as put does (7.38.0 shakeout), not with a traceback.
    if collection:
        try:
            collection = _resolve_bare_subject(collection, t3=db, for_write=True)
        except (EmbeddingProfileMismatchError, LocalVoyageCredentialMissingError) as exc:
            raise click.ClickException(str(exc)) from exc

    # nexus-s71lr: "nx store put"/import bulk writes had NO progress signal at
    # all -- import_collection is one opaque call with no per-record callback,
    # so a large .nxexp file is total silence until it returns (worse than the
    # per-file loops: not even a start/end line per record). Reuses the exact
    # `_PhaseHeartbeat` mechanism `nx index rdr` / `nx index pdf --dir` arm:
    # ticks every 5s for as long as the call is in flight, disarmed in
    # finally so a raise from import_collection itself never leaks the
    # background thread (code-review-expert finding d: arm() sits immediately
    # before the try/finally that guards it, nothing risky in between).
    from nexus.commands.index import _PhaseHeartbeat  # noqa: PLC0415 — deferred cross-module import; avoids a hard import-time coupling between two independently-loadable command modules
    file_heartbeat = _PhaseHeartbeat(
        is_tty=sys.stdout.isatty(),
        echo=lambda msg, nl: click.echo(msg, nl=nl, err=True),
        interval=5.0,
        prefix="import",
    )
    file_heartbeat.arm(f"importing {input_path.name}")
    try:
        try:
            result = import_collection(
                db=db,
                input_path=input_path,
                target_collection=collection,
                remaps=parsed_remaps,
                assume_model=assume_model,
                skip_existing=skip_existing,
                ack_external_embedder=ack_external_embedder,
            )
        except ExternalEmbedderRefusedError:
            raise  # already a ClickException naming the document and the flag
        except FormatVersionError as exc:
            raise click.ClickException(str(exc)) from exc
        except EmbeddingDimensionMismatch as exc:
            raise click.ClickException(str(exc)) from exc
        except EmbeddingModelMismatch as exc:
            raise click.ClickException(str(exc)) from exc
        except Exception as exc:
            raise click.ClickException(f"Import failed: {exc}") from exc
    finally:
        file_heartbeat.disarm()

    click.echo(
        f"Imported {result['imported_count']} records into "
        f"{result['collection_name']}  ({result['elapsed_seconds']:.1f}s)"
    )
    if result.get("skipped_count"):
        click.echo(
            f"  Skipped {result['skipped_count']} records: already stored (--skip-existing), or "
            "belonging to a document that keeps its current chunk list."
        )
    if result.get("owned_count"):
        click.echo(f"  {result['owned_count']} records are owned by a catalog document.")
    if result.get("vector_mismatches"):
        n = result["vector_mismatches"]
        click.echo(
            f"  {n} stored vector{'s' if n != 1 else ''} differed from the file's and "
            f"{'were' if n != 1 else 'was'} replaced by it."
        )
    if result.get("sweep_skipped"):
        n = result["sweep_skipped"]
        click.echo(
            f"  {n} document{'s' if n != 1 else ''} replaced an earlier chunk list whose old chunks "
            "could not be swept. The documents are complete; those chunks stay stored, owned by "
            "no document, until `nx t3 gc` removes them."
        )
    if result.get("owner_fallback_count"):
        click.echo(
            f"  Warning: {result['collection_name']} was registered under the knowledge curator because "
            f"its source could not be found ({result.get('owner_fallback_reason') or 'no reason given'}). "
            "The knowledge curator is not its source."
        )
    if result.get("owner_hint"):
        click.echo(f"  Note: {result['owner_hint']}")
    _echo_left_out(result)
    if result.get("rehashed_count"):
        click.echo(
            f"  Re-hashed {result['rehashed_count']} non-conformant legacy "
            "chunk ids to conformant content hashes."
        )
