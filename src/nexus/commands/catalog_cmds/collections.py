# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Collection-management commands for the ``nx catalog`` group (nexus-whh61.4).

Carved verbatim out of ``commands.catalog``: ``backfill-collections`` /
``collection-name`` / ``rename-collection`` / ``collection-gc`` — the verbs
that operate on the collections projection and T3 collection lifecycle.
Behaviour-preserving; ``register`` attaches all four to the shared ``catalog``
group so ``nx catalog backfill-collections`` (etc.) resolve exactly as before.

Shared helpers (``_get_catalog`` / ``_get_catalog_writer``) stay in
``commands.catalog`` and are reached through the module object inside each
body — keeping this module's imports acyclic and preserving the
``patch("nexus.commands.catalog._get_catalog", …)`` test seam.
"""
from __future__ import annotations

import shlex
from pathlib import Path

import click


@click.command("backfill-collections")
@click.option(
    "--dry-run/--no-dry-run",
    default=True,
    help="Report-only (default). Use --no-dry-run to actually register. "
    "Matches the safe-default convention of the other Phase 6 verbs "
    "(rename-collection, migrate-fallback, t3 gc).",
)
def backfill_collections_cmd(dry_run: bool) -> None:
    """Populate the Phase 6 collections projection from existing state.

    \b
    Walks both T3 (live ChromaDB collections) and the catalog
    documents.physical_collection column, unions the two sets, and
    registers each name not already in the projection.

    \b
    Idempotent: re-running adds only the names that appeared since the
    last run. The conventional first-time invocation is dry-run, then
    --no-dry-run after operator review.

    \b
    Examples:
      nx catalog backfill-collections --dry-run
      nx catalog backfill-collections
    """
    from nexus.db import make_t3  # noqa: PLC0415  — command-local import (nexus.db)
    from nexus.db.rows.lifecycle import bypasses_canonical_schema  # noqa: PLC0415  — command-local import (nexus.db.rows.lifecycle)

    from nexus.commands import catalog as _cat_cmd  # noqa: PLC0415 — module-routed helper access keeps import acyclic + monkeypatch-visible

    cat = _cat_cmd._get_catalog()
    writer = _cat_cmd._get_catalog_writer()

    try:
        t3_db = make_t3()
        # nexus-o6aa.14: skip bypass-schema collections (``taxonomy__*``)
        # to keep the projection in sync with the drift check at
        # ``_run_collections_drift`` which excludes the same prefixes.
        # Pre-fix the projection registered taxonomy rows whose T3
        # collection is invisible to drift, producing a permanent
        # "projection row whose T3 collection is gone" report that no
        # backfill could clear.
        t3_names = {
            c["name"] for c in t3_db.list_collections()
            if not bypasses_canonical_schema(c["name"], c)
        }
    except Exception as exc:
        # Refusing to do a "partial" backfill that registers only the
        # catalog-side names: an operator running this during a T3
        # outage would get a green exit code and half the projection
        # missing, then think the verb is idempotent (it is, but the
        # second run after T3 recovers would silently fix it). Better
        # to fail loud here so the operator knows to retry.
        raise click.ClickException(
            f"Failed to list T3 collections: {exc}. Aborting to avoid a "
            f"partial backfill. Re-run after T3 is reachable."
        ) from exc

    catalog_names = set(cat.distinct_doc_collections())

    candidate_names = sorted(t3_names | catalog_names)
    already = {r["name"] for r in cat.list_collections()}
    missing = [n for n in candidate_names if n not in already]
    # nexus-ny7j4: the client never registers a quarantine sibling (the
    # engine does, from the origin's row, when it first quarantines a
    # chunk), and the registration seam skips one rather than deriving
    # fields from a name whose first segment is not a content type. A
    # sibling with chunks but no row is therefore reported, never counted
    # as registered: silently passing it through the seam's skip would
    # print it under "new" while nx catalog doctor kept flagging it. The
    # T3 listing above already drops quarantine- names, so this reaches
    # only a name that arrived through a document's physical_collection.
    from nexus.catalog.chunk_quarantine import is_quarantine_sibling_name  # noqa: PLC0415  — command-local import
    quarantine_unregistered = [n for n in missing if is_quarantine_sibling_name(n)]
    to_register = [n for n in missing if n not in quarantine_unregistered]
    for name in quarantine_unregistered:
        click.echo(
            f"skipping {name}: a quarantine sibling with no catalog row; the "
            "client never registers one (the engine does, from the origin "
            "collection's row). Check the origin collection and `nx t3 gc`.",
        )

    if not to_register:
        click.echo(
            f"Nothing to backfill: {len(already)} collection(s) already registered, "
            f"0 new."
        )
        return

    verb = "would register" if dry_run else "registering"
    click.echo(f"{verb} {len(to_register)} new collection(s):")
    for name in to_register:
        click.echo(f"  {name}")

    if dry_run:
        return

    # RDR-204 Phase 3 fix round (nexus-ft04v.28 item 4): routed through
    # the registration seam (ensure_collection_registered) instead of a
    # direct writer.register_collection call -- gets the seam's early
    # EmbeddingProfileMismatchError diagnostic this backfill previously
    # skipped, matching every write-path registration site.
    #
    # EXPLICIT kwargs for the conformant branch, never bare
    # name-derivation: a `to_register` name may be a PHYSICALLY EXISTING
    # T3 collection with real chunks under whatever model its own name
    # segment encodes (backfill's whole job is adding the MISSING
    # catalog projection row for collections T3 already has) --
    # collection_registration_kwargs's generic derivation always
    # recomputes embedding_model via the CURRENT write-intent
    # (effective_embedding_model_for_writes), which can disagree with
    # the model those chunks were actually embedded under if the
    # install's local.embed_model changed since. parse_conformant_
    # collection_name(name) preserves the name's own segments exactly
    # like the code this replaces did. The non-conformant (legacy
    # 2-segment) branch stays on bare name-derivation, matching
    # register_collection's own pre-existing internal fallback for that
    # shape. `writer`'s `.close()` (called once per name by the seam) is
    # a documented no-op on the shared service-catalog handle this
    # writer wraps -- safe to call from a loop.
    from nexus.corpus import ensure_collection_registered  # noqa: PLC0415  — command-local import (nexus.corpus)
    from nexus.catalog.rows.legacy_names import (  # noqa: PLC0415  — command-local import (nexus.corpus)
        is_conformant_collection_name,
        parse_conformant_collection_name,
    )
    for name in to_register:
        if is_conformant_collection_name(name):
            parsed = parse_conformant_collection_name(name)
            ensure_collection_registered(
                name,
                registrar=lambda: writer,
                kwargs={
                    "content_type": parsed["content_type"],
                    "owner_id": parsed["owner_id"],
                    "embedding_model": parsed["embedding_model"],
                    "model_version": parsed["model_version"],
                },
            )
        else:
            ensure_collection_registered(name, registrar=lambda: writer)

    click.echo(
        f"\nDone: {len(to_register)} new, "
        f"{len(already)} already registered."
    )


@click.command("collection-name")
@click.option(
    "--content-type",
    required=True,
    type=click.Choice(["code", "docs", "rdr", "knowledge"]),
    help="Content type to resolve (code | docs | rdr | knowledge).",
)
@click.option(
    "--repo",
    type=click.Path(file_okay=False, exists=True, path_type=Path),
    default=None,
    help="Repository root (default: current working directory).",
)
def collection_name_cmd(content_type: str, repo: Path | None) -> None:
    """Resolve and emit the conformant T3 collection name for ``--content-type`` in ``--repo``.

    \b
    Plugin-layer call sites (rdr-close SKILL.md post-mortem archival,
    rdr_hook status reporting) use this to look up the canonical
    ``CollectionName`` without constructing the legacy 2-segment shape
    themselves. The catalog must be initialized AND the repo must have
    a registered owner (typically populated by the indexer's
    ``_catalog_hook`` on first index).

    Output is a single line: the rendered ``CollectionName``. Operators
    can capture it via shell substitution:

        nx store put --collection "$(nx catalog collection-name --content-type knowledge)" ...
    """
    from nexus.commands import catalog as _cat_cmd  # noqa: PLC0415 — module-routed helper access keeps import acyclic + monkeypatch-visible

    cat = _cat_cmd._get_catalog()
    target_repo = repo if repo is not None else Path.cwd()
    try:
        name = cat.collection_for_repo(target_repo, content_type)
    except LookupError as exc:
        raise click.ClickException(
            f"{exc}\n\n"
            f"Run 'nx index repo {target_repo}' first; the indexer's "
            f"_catalog_hook registers the owner row that this command needs."
        ) from exc
    click.echo(name.label)


def _registry_row_moved(cat, old_row: dict, new: str) -> bool:
    """True when the engine renamed the registry row in place: *new* now holds the ``collection_id`` the source row had.

    The name path leaves the source as a tombstone and gives *new* a fresh id, so the ids differ. A source row with no id
    (an engine that predates the column) cannot match, and the verb keeps its supersede step.
    """
    old_id = old_row.get("collection_id")
    if old_id is None:
        return False
    new_row = cat.get_collection(new)
    return new_row is not None and new_row.get("collection_id") == old_id


@click.command("rename-collection")
@click.argument("old")
@click.argument("new")
@click.option(
    "--dry-run/--no-dry-run",
    default=False,
    help="Report the rename plan without writing.",
)
@click.option(
    "--yes",
    is_flag=True,
    default=False,
    help="Required to actually rename. Without --yes (and without "
    "--dry-run), the command falls back to report-only.",
)
@click.option(
    "--allow-legacy",
    is_flag=True,
    default=False,
    help="Skip the is_conformant_collection_name gate on the new name. "
    "The renamed collection still gets a row in the projection. Use only "
    "when migrating between two names of the older, non-conformant form (rare).",
)
def rename_collection_cmd(
    old: str, new: str, dry_run: bool, yes: bool, allow_legacy: bool,
) -> None:
    """Rename a collection with full lifecycle.

    \b
    Runs the engine's one atomic rename (chunks, T2 stores and catalog
    documents re-pointed together) and keeps the collections registry
    in step. On an engine that renames the registry row in place (the
    collection keeps its id; the old name has no row afterwards) that
    is all there is to do. On an engine that retires the old row as a
    superseded tombstone, this verb also marks it superseded by the new
    name and says so. ``nx collection rename`` runs the engine rename
    alone; this verb adds the name-conformance gate and the registry
    check.

    \b
    Validation gates fire BEFORE any side effect:
      - new name must be conformant (or pass --allow-legacy)
      - old name must be in the collections projection
      - old name must not already be superseded
      - new name must not already exist in T3
      - new name's model token must match the old collection's catalog-row
        embedding_model (rename never re-embeds; for a mis-modelled row,
        ``nx collection rename --force-prefix-change`` carries the override)

    \b
    Examples:
      nx catalog rename-collection knowledge__delos \\
          knowledge__1-1__voyage-context-3__v1 --yes
      nx catalog rename-collection docs__nexus-571b8edd ... --dry-run
    """
    from nexus.collection_rename import rename_summary_parts  # noqa: PLC0415  — command-local import (nexus.collection_rename)
    from nexus.commands.collection import (  # noqa: PLC0415  — command-local import (nexus.commands.collection)
        rename_collection_data_plane,
    )
    from nexus.corpus import rename_model_conflict  # noqa: PLC0415  — command-local import (nexus.corpus)
    from nexus.catalog.rows.legacy_names import (  # noqa: PLC0415  — command-local import (nexus.corpus)
        embedding_model_for_collection_name,
        is_conformant_collection_name,
    )
    from nexus.db import make_t3  # noqa: PLC0415  — command-local import (nexus.db)

    from nexus.commands import catalog as _cat_cmd  # noqa: PLC0415 — module-routed helper access keeps import acyclic + monkeypatch-visible

    cat = _cat_cmd._get_catalog()
    writer = _cat_cmd._get_catalog_writer()
    t3_db = make_t3()

    if not is_conformant_collection_name(new) and not allow_legacy:
        raise click.ClickException(
            f"new name {new!r} is not conformant. Expected "
            f"<content_type>__<owner_id>__<embedding_model>__v<n>. "
            f"Pass --allow-legacy to rename to a grandfathered name "
            f"(rare; only when migrating between two legacy names)."
        )

    old_row = cat.get_collection(old)
    if old_row is None:
        raise click.ClickException(
            f"old name {old!r} is not registered in the collections "
            f"projection. Run 'nx catalog backfill-collections' if this "
            f"is an existing collection that has not been registered."
        )
    if old_row.get("superseded_by"):
        from nexus.db.rows.registry_rows import successor_label  # noqa: PLC0415 — command-local import (RDR-229 P4.1 A8)

        # The engine's retired_no_successor marker is not a label to print as a successor.
        by = successor_label(old_row)
        raise click.ClickException(
            f"old name {old!r} is already superseded by "
            f"{by!r}. Refusing to rename a stale entry." if by else
            f"old name {old!r} is already retired and names no successor. Refusing to rename a stale entry."
        )

    # Source-exists check fires BEFORE collision check so an operator
    # who typoes the old name gets "old not found" rather than "new
    # already exists" (the latter is misleading when old never existed).
    #
    # Tombstone-vs-absent (RDR-156 P3, Decision 6; nexus-9n485): on the
    # service path collection_exists() reads the tombstone-filtered stats
    # view, so a collection whose every chunk belongs to a trashed document
    # reads exactly like one that never existed. probe_collection_state
    # tells the two apart via the RAW /v1/vectors/collections listing
    # (never tombstone-filtered) for a real HttpVectorClient; every other
    # backend (T3Database, test fakes) keeps the prior two-state behaviour.
    from nexus.db.collection_state import CollectionState, probe_collection_state  # noqa: PLC0415  — command-local import (nexus.db.collection_state)

    old_state = probe_collection_state(t3_db, old)
    if old_state is CollectionState.ABSENT:
        raise click.ClickException(f"old name {old!r} does not exist in T3.")
    if old_state is CollectionState.TOMBSTONED:
        raise click.ClickException(
            f"old name {old!r} is tombstoned (every chunk belongs to a "
            f"trashed document) — run `nx catalog trash` to see it, then "
            f"`nx catalog restore <tumbler>` to bring the document(s) back "
            f"before renaming."
        )
    if old == new:
        raise click.ClickException(
            f"old and new names are identical ({old!r}); rename is a no-op."
        )
    new_state = probe_collection_state(t3_db, new)
    if new_state is not CollectionState.ABSENT:
        raise click.ClickException(
            f"new name {new!r} already exists in T3. "
            f"Refusing to rename {old!r} on top of an existing collection."
        )

    # nexus-7f4o4: the engine rename keeps the SOURCE row's embedding_model,
    # so a conformant `new` whose model token disagrees with that row would
    # register a name claiming a model the vectors are not in. The model is
    # read from `old_row`, the engine row this verb already fetched above,
    # not from the stats-view cache: a failed listing there would silently
    # fall to the name and let a mismatch through. A non-conformant `new`
    # (--allow-legacy) carries no token to compare. A source row with no
    # model, or a legacy source with no row, has nothing to compare (the
    # name fallback answers only from a conformant token), so this verb's
    # long-accepted legacy -> conformant rename stays accepted.
    #
    # A `disputed` source (hygiene-002: its bytes disagree with its row)
    # has a row model that is itself in doubt, so the comparison is skipped
    # with a warning. The single-row read carries no lifecycle_state, so
    # that one field comes from the stats cache; a failed read there only
    # means the comparison runs against the engine row.
    lifecycle = old_row.get("lifecycle_state")
    if lifecycle is None:
        try:
            from nexus.mcp_infra import get_collection_row  # noqa: PLC0415 — command-local import (nexus.mcp_infra)

            cached = get_collection_row(old)
        except Exception:  # noqa: BLE001 — the lifecycle hint is advisory; a failed cache read must not block or fail-open the model comparison
            cached = None
        lifecycle = (cached or {}).get("lifecycle_state")
    if lifecycle == "disputed":
        click.echo(
            f"warning: {old!r} is a disputed collection (its bytes disagree "
            f"with its catalog row), so its row model is not trusted and "
            f"{new!r}'s model token was not compared with it.",
            err=True,
        )
        conflict = None
    else:
        conflict = rename_model_conflict(
            old, new, name_fallback=embedding_model_for_collection_name,
            row_resolver=lambda _name: old_row,
        )
    if conflict is not None:
        source_model, token_model, correct_name = conflict
        raise click.ClickException(
            f"embedding-model mismatch: {old!r} holds {source_model!r} "
            f"vectors (its catalog row) but {new!r} names {token_model!r}. "
            f"rename never re-embeds -- the vectors would stay "
            f"{source_model!r} under a name claiming {token_model!r}. "
            f"Rename to {correct_name!r} instead; if the row is the wrong "
            f"one and the vectors really are {token_model!r}, "
            f"`nx collection rename {shlex.quote(old)} {shlex.quote(new)} --force-prefix-change` "
            f"carries the override."
        )

    if dry_run:
        click.echo(f"would rename: {old} -> {new}")
        return
    if not yes:
        click.echo(
            f"would rename: {old} -> {new}\n"
            f"--no-dry-run alone is treated as report-only. "
            f"Add --yes to actually rename."
        )
        return

    counts = rename_collection_data_plane(
        old, new, t3_db=t3_db, catalog=cat,
        on_warn=lambda msg: click.echo(msg, err=True),
    )

    # T3 has been renamed by this point. If projection writes raise,
    # we end up with T3 ahead of the projection. Catch and surface so
    # the operator knows what state the system is in - a half-applied
    # rename is recoverable but only if the operator has the recovery
    # plan in front of them.
    renamed_in_place = False
    try:
        # RDR-229 P3.7: an engine whose gate 3 has latched renames the registry row in place. The collection keeps its
        # id, the old label has no row left, and a supersede of it would 404 for a rename that fully succeeded. The
        # engine's 200 says so (``ids_stable``), but the client's cascade call returns only the counts; the same fact is
        # in the registry: the new label now holds the id the old one held. The name path gives the new label a fresh id.
        renamed_in_place = _registry_row_moved(cat, old_row, new)
        if renamed_in_place:
            # nothing to register (the row exists under its new label) and nothing to supersede (no old row)
            superseded_rows = 0
        else:
            # RDR-204 Phase 3 fix round (nexus-ft04v.28 item 4): routed
            # through the registration seam (ensure_collection_registered)
            # instead of a direct writer.register_collection call -- gets
            # the seam's early EmbeddingProfileMismatchError diagnostic this
            # rename path previously skipped. `new` was just confirmed
            # CollectionState.ABSENT above, so it has no catalog row yet by
            # construction -- this call is what creates one.
            #
            # EXPLICIT kwargs for the conformant branch, never bare
            # name-derivation: T3's chunks were just renamed in place
            # (rename_collection_data_plane above) -- their embeddings are
            # UNCHANGED, so the new row must record the model those chunks
            # actually carry, which is what the OPERATOR TYPED into `new`'s
            # own name segment, never a recomputed CURRENT write-intent
            # (collection_registration_kwargs's generic derivation would
            # substitute the latter). parse_conformant_collection_name(new)
            # preserves the typed segments exactly like the code this
            # replaces did. The non-conformant (--allow-legacy) branch stays
            # on bare name-derivation, matching register_collection's own
            # pre-existing internal fallback for that shape.
            from nexus.corpus import ensure_collection_registered  # noqa: PLC0415  — command-local import (nexus.corpus)
            from nexus.catalog.rows.legacy_names import parse_conformant_collection_name  # noqa: PLC0415  — command-local import (nexus.corpus)
            if is_conformant_collection_name(new):
                parsed = parse_conformant_collection_name(new)
                ensure_collection_registered(
                    new,
                    registrar=lambda: writer,
                    kwargs={
                        "content_type": parsed["content_type"],
                        "owner_id": parsed["owner_id"],
                        "embedding_model": parsed["embedding_model"],
                        "model_version": parsed["model_version"],
                    },
                )
            else:
                ensure_collection_registered(new, registrar=lambda: writer)
            superseded_rows = writer.supersede_collection(old, new, reason="rename-collection")
    except Exception as exc:
        click.echo(
            f"WARN: T3 was renamed {old!r} -> {new!r} but the projection "
            f"update failed: {exc}. Recover by running:\n"
            f"  nx catalog backfill-collections --no-dry-run  "
            f"# registers {new!r}\n"
            f"then re-run this rename to retry the supersede (idempotent), "
            f"or supersede via the service API:\n"
            f"  python -c \"from nexus.catalog.factory import make_catalog_writer; "
            f"w = make_catalog_writer(); "
            f"w.supersede_collection({old!r}, {new!r}); w.close()\"",
            err=True,
        )
        raise click.exceptions.Exit(2) from exc

    parts: list[str] = []
    if counts["tax_topics"] or counts["tax_assignments"] or counts["tax_meta"]:
        parts.append(
            f"{counts['tax_topics']} topics, "
            f"{counts['tax_assignments']} assignments, "
            f"{counts['tax_meta']} meta"
        )
    if counts["chash"]:
        parts.append(f"{counts['chash']} chash rows")
    if counts["catalog_docs"]:
        parts.append(f"{counts['catalog_docs']} catalog docs")
    parts.extend(rename_summary_parts(counts))
    suffix = f" ({'; '.join(parts)})" if parts else ""
    click.echo(f"Renamed: {old} -> {new}{suffix}")
    if renamed_in_place:
        click.echo(
            f"The registry row moved to {new!r} and keeps its collection id; "
            f"{old!r} has no row of its own, so nothing was marked superseded."
        )
    elif superseded_rows:
        click.echo(f"Emitted CollectionSuperseded({old} -> {new})")
    else:
        # nexus-cecqy: only claim the supersede when it actually marked a row. An engine that DELETEs the old row on
        # rename (older than 2026-07-31) leaves the UPDATE nothing to match.
        click.echo(
            f"NOTE: no registry row was left to mark superseded, so this "
            f"rename's history is not recorded in superseded_by/superseded_at. "
            f"The rename itself succeeded. The engine deleted the old row "
            f"instead of retiring it or moving it in place, which only an "
            f"older engine does: upgrade it to record rename history"
            f"."
        )


@click.command("collection-gc")
@click.option(
    "--apply",
    is_flag=True,
    default=False,
    help="Actually delete zombie T3 collections. Without this flag the "
    "command is a dry-run report only.",
)
def collection_gc_cmd(apply: bool) -> None:
    """Sweep zombie T3 collections (0 chunks, no catalog projection,
    no document references).

    \b
    Targets the junkyard pattern flagged by
    ``nx catalog doctor --collections-drift``: T3 collections that
    accumulate from interrupted indexes, deleted worktrees, or any
    indexer path that pre-creates a collection name (via
    ``get_or_create_collection``) and then never writes a chunk.
    Each one shows up in the doctor's "T3 collections without
    projection rows" list and never gets cleaned up because no verb
    targets them.

    \b
    Conservative deletion criteria. A T3 collection must satisfy ALL
    of:

      * 0 chunks (``col.count() == 0``);
      * NOT registered in the catalog ``collections`` projection;
      * NOT referenced by any ``documents.physical_collection`` row;
      * NOT bypass-schema (``taxonomy__*`` is operator-managed and
        out of scope).

    \b
    Default is dry-run: reports per-candidate deletion plan without
    writing. Pass ``--apply`` to actually delete.

    \b
    Stale projection rows (catalog has the row, T3 collection is
    gone) are NOT handled here: the catalog event log is
    append-only, so removing a projection row requires
    ``supersede_collection(<old>, <target>)`` against an explicit
    operator-chosen target. Use the recipe printed by
    ``nx catalog doctor --collections-drift`` for those cases.

    \b
    Examples:
      nx catalog collection-gc          # dry-run report
      nx catalog collection-gc --apply  # actually delete

    \b
    """
    from nexus.db import make_t3  # noqa: PLC0415 — deferred import; rare/branch-local path or circular-dep / startup-cost avoidance
    from nexus.db.rows.lifecycle import bypasses_canonical_schema  # noqa: PLC0415 — deferred import; rare/branch-local path or circular-dep / startup-cost avoidance

    from nexus.commands import catalog as _cat_cmd  # noqa: PLC0415 — module-routed helper access keeps import acyclic + monkeypatch-visible

    cat = _cat_cmd._get_catalog()
    try:
        t3_db = make_t3()
        t3_collections = t3_db.list_collections()
    except Exception as exc:  # noqa: BLE001 — re-raises after cleanup/translation
        click.echo(f"Failed to list T3 collections: {exc}", err=True)
        raise SystemExit(1)

    # nexus-pz24 (RDR-108 Phase 4 review CR-M2): mirror the T3 path's
    # error-handling shape so a SQLite failure (locked DB, schema
    # mismatch, FS issue) surfaces a clean operator message rather
    # than a raw Python traceback.
    try:
        projection_names = {r["name"] for r in cat.list_collections()}
        # nexus-xnz0o: use distinct_doc_collections() (uniform API).
        doc_collection_names = set(cat.distinct_doc_collections())
    except Exception as exc:  # noqa: BLE001 — re-raises after cleanup/translation
        click.echo(f"Failed to query catalog: {exc}", err=True)
        raise SystemExit(1)

    candidates: list[tuple[str, int]] = []
    skipped_referenced = 0
    skipped_nonempty = 0
    skipped_bypass = 0

    for c in t3_collections:
        name = c["name"]
        # RDR-192 Step 5 amendment: "empty" means no stored chunk. A
        # collection whose chunks have no live owner has live count 0 but is
        # not empty, and must not be deleted as a zombie.
        count = c.get("stored_count", c.get("count", 0))
        if bypasses_canonical_schema(name, c):
            skipped_bypass += 1
            continue
        if name in projection_names or name in doc_collection_names:
            skipped_referenced += 1
            continue
        if count > 0:
            skipped_nonempty += 1
            continue
        candidates.append((name, count))

    candidates.sort()

    click.echo(
        f"T3 collections: {len(t3_collections)} total"
    )
    click.echo(
        f"  catalog projection: {len(projection_names)} entries"
    )
    click.echo(
        f"  documents.physical_collection: {len(doc_collection_names)} entries"
    )
    click.echo(
        f"  bypass-schema (excluded): {skipped_bypass}"
    )
    click.echo(
        f"  referenced by catalog (kept): {skipped_referenced}"
    )
    click.echo(
        f"  unreferenced but non-empty (kept, needs operator review): "
        f"{skipped_nonempty}"
    )
    click.echo(
        f"  unreferenced AND empty (zombie candidates): {len(candidates)}"
    )

    if not candidates:
        click.echo("\nNothing to gc.")
        return

    verb = "would delete" if not apply else "deleted"
    click.echo(f"\nZombie collections ({verb}):")
    # Cap at 30 to keep output sane; the operator gets the count above.
    for name, count in candidates[:30]:
        click.echo(f"  {verb} {name} ({count} chunks)")
    if len(candidates) > 30:
        click.echo(f"  ... and {len(candidates) - 30} more")

    if apply:
        actually_deleted = 0
        failures: list[tuple[str, str]] = []
        for name, _ in candidates:
            try:
                t3_db.delete_collection(name)
                actually_deleted += 1
            except Exception as exc:  # noqa: BLE001 — boundary catch; third-party raises undocumented types, handled gracefully
                failures.append((name, str(exc)))
        click.echo(
            f"\nSummary: deleted {actually_deleted} zombie collection(s) "
            f"of {len(candidates)} candidate(s)."
        )
        if failures:
            click.echo(f"  {len(failures)} delete(s) failed:")
            for name, err in failures[:10]:
                click.echo(f"    {name}: {err}")
            raise SystemExit(1)
    else:
        click.echo(
            f"\nSummary: would delete {len(candidates)} zombie collection(s). "
            "Re-run with --apply to actually delete."
        )


def register(group: click.Group) -> None:
    """Attach the collection-management commands to the shared ``catalog`` group."""
    group.add_command(backfill_collections_cmd)
    group.add_command(collection_name_cmd)
    group.add_command(rename_collection_cmd)
    group.add_command(collection_gc_cmd)
