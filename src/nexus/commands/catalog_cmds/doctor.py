# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Catalog diagnostics for the ``nx catalog`` group (nexus-whh61.4).

Carved out of ``commands.catalog``: ``doctor``, the multi-check catalog/T3
health report, together with the ``_run_*`` / ``_print_*`` check pairs and the
doctor threshold constants. ``register`` attaches it to the shared ``catalog``
group.

The LOCAL-EVENT-LOG half of this module is gone (nexus-i711w Stage 2 sub-stage
C-store): the ``synthesize-log`` command, ``_check_bootstrap_status``,
``_run_replay_equality`` / ``_snapshot_table`` / its printer, and
``_run_t3_doc_id_coverage`` / its printer. All four of this module's
local-presence gates lived in them, which is why its kmo9h census entry drops
to zero rather than shrinking. (Spelling the gate's dotted name here would
re-trip that census: it skips ``#`` comments, not docstrings.) They were local-only BY DESIGN and
said so — the event log, the JSONL, and the SQLite projection are local
artifacts, and in service mode the live catalog is owned by the Java service —
so each already refused there via a local-artifacts error (that helper, and
this module's ``nexus.catalog.catalog`` import, went with them). Replay
equality in particular has no service meaning at all: it diffs a projection
rebuilt from events.jsonl against .catalog.db, and service mode has neither.

The only catalog-side helper still referenced here is ``_get_catalog``,
reached through the ``nexus.commands.catalog`` module object inside the
``_run_*`` helpers that need it — keeping imports acyclic and preserving the
``patch("nexus.commands.catalog._get_catalog", …)`` test seam.
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click
import structlog

from nexus.collection_errors import RetiredNoSuccessorError
from nexus.db.engine_errors.retired_rows import RetiredSkips

_log = structlog.get_logger(__name__)


def _bypass_free_listing(t3: Any) -> list[dict]:
    """The T3 listing a per-collection check reads, bypass-schema (``taxonomy__*``) rows left out.

    A collection the engine refuses to read as retired with no live successor (RDR-229 R7) is NOT filtered here: the
    listing cannot tell (its ``superseded_by`` is label text, and a tombstone with a live successor is still served), so
    each check reads and skips what the read refuses, through :class:`~nexus.db.engine_errors.retired_rows.RetiredSkips`, and carries
    the names as ``retired_skipped``."""
    from nexus.db.rows.lifecycle import bypasses_canonical_schema  # noqa: PLC0415 — command-local import (nexus.db.rows.lifecycle)

    return [c for c in t3.list_collections() if not bypasses_canonical_schema(c["name"], c)]


#: ``_run_name_vs_embed_dim``'s probe error for a collection the engine refuses as retired with no live successor.
_RETIRED_PROBE = "retired-no-successor"


def _echo_retired_skipped(report: dict) -> None:
    skipped = report.get("retired_skipped") or []
    if skipped:
        click.echo(
            f"  skipped {len(skipped)} retired collection{'' if len(skipped) == 1 else 's'} "
            f"(no live successor; the engine refuses a read by label): {', '.join(skipped)}"
        )

#: The exit status of ``--sensitive-with-aspects`` when its row could not look ("not checked": the engine's
#: sensitive list is unavailable, capped or unreadable). It differs from pass (0), fail (1) and a usage error (2):
#: a gate that could not run must not read as a pass (the nexus-moht0 doctrine). A FAIL in the same run wins (1).
EXIT_COULD_NOT_CHECK = 3


@click.command("doctor")
@click.option(
    "--collections-drift",
    "collections_drift",
    is_flag=True,
    help=(
        "Phase 6 check: every T3 collection and every distinct "
        "documents.physical_collection has a row in the collections "
        "projection. Drift is a release blocker; remediate with "
        "'nx catalog backfill-collections'."
    ),
)
@click.option(
    "--chunk-size-distribution",
    "chunk_size_distribution",
    is_flag=True,
    help=(
        "per-collection chunk size stats (p50/p95/p99/max). "
        "FAIL on any chunk > MAX_DOCUMENT_BYTES (Voyage will reject); "
        "WARN when >5% of chunks are < 100 bytes (micro-chunks)."
    ),
)
@click.option(
    "--chunk-text-dedup",
    "chunk_text_dedup",
    is_flag=True,
    help=(
        "collect chunk_text_hash across all collections. "
        "Within-collection dupe ratio > 5% signals a chunker bug; "
        "cross-collection dupe count > 100 chunks signals a cross-"
        "ingest investigation lead."
    ),
)
@click.option(
    "--t3-vs-catalog",
    "t3_vs_catalog",
    is_flag=True,
    help=(
        "bridge the projection-vs-T3 gap. Reports T3 "
        "collections with no catalog documents (orphan), T3 collections "
        "in catalog projection but with 0 chunks (zombie), and catalog "
        "documents whose physical_collection is gone from T3."
    ),
)
@click.option(
    "--name-vs-embed-dim",
    "name_vs_embed_dim",
    is_flag=True,
    help=(
        "detect pre-4.32 mislabeled collections. Samples "
        "one chunk per conformant T3 collection and compares the "
        "actual embedding dim to the dim implied by the collection's "
        "__<model>__ segment. FAIL on mismatch; suggests `nx collection "
        "rename` to relabel the collection cosmetically (no re-embed)."
    ),
)
@click.option(
    "--store-put-integrity",
    "store_put_integrity",
    is_flag=True,
    help=(
        "store_put-origin integrity. "
        "For content_type='knowledge' docs with no file_path: FAIL on "
        "chunk_count != manifest-row count (drift) and on ghosts (row "
        "with zero manifest AND zero T3 chunks — reported by title + "
        "tumbler so the content can be re-created while still "
        "remembered)."
    ),
)
@click.option(
    "--link-coverage",
    "link_coverage",
    is_flag=True,
    help=(
        "per-content-type link coverage. FAIL on any content "
        "type holding >= MIN_TYPE_DOCS documents with ZERO links, which "
        "means no generator has ever run for that type rather than that "
        "its documents are genuinely unrelated. Percentages are REPORTED "
        "and never flagged: a measured full generator pass over this "
        "corpus yields 133 links, so a low percentage is the natural "
        "ceiling of filepath extraction and no available remedy moves it. "
        "Index-time generation only links NEWLY registered tumblers, so a "
        "corpus can sit permanently unlinked with every other check green."
    ),
)
@click.option(
    "--visible-outside-manifest",
    "visible_outside_manifest",
    is_flag=True,
    help=(
        "live(c) regression canary. Per "
        "knowledge__ collection, takes the census 'superseded' bucket (chunks "
        "with no own-collection manifest row whose owning note is live) and "
        "asks the NORMAL reader, never the physical one, whether each is "
        "visible (get only, not search). FAIL on any visible chunk "
        "(collection, note, chash); the census and probe are separate "
        "reads, so re-run to confirm. Bounded by a row budget and a time "
        "budget checked between calls (a call can run to the 120s HTTP "
        "timeout) and reports 'checked N of M'. INCONCLUSIVE (exit 1) when "
        "cut short before probing anything; 'nothing to probe' (exit 0, no "
        "PASS) when no chunk is census-superseded; not applicable on a box "
        "with no knowledge__ collection."
    ),
)
@click.option(
    "--sensitive-in-aspect-eligible",
    "sensitive_in_aspect_eligible",
    is_flag=True,
    help=(
        "WARN for a sensitive document whose collection has an aspect "
        "extractor or already holds aspect rows. Does not change the exit status. Not applicable "
        "(never a pass) on a tenant with no sensitive documents."
    ),
)
@click.option(
    "--sensitive-with-aspects",
    "sensitive_with_aspects",
    is_flag=True,
    help=(
        "FAIL for a sensitive document that already has an aspect row or "
        "a queued aspect task; prints `nx enrich delete --tumbler <t>` for each. Not applicable "
        "(never a pass) on a tenant with no sensitive documents. Exits 3 when the row reads "
        "'not checked' (the engine's sensitive list did not answer); a FAIL still exits 1."
    ),
)
@click.option(
    "--sensitive-in-external-embedder",
    "sensitive_in_external_embedder",
    is_flag=True,
    help=(
        "WARN for a sensitive document in a Voyage (external-embedder) "
        "collection. Does not change the exit status. Not applicable (never a pass) on a tenant "
        "with no sensitive documents."
    ),
)
@click.option(
    "--sensitivity-mcp-output",
    "sensitivity_mcp_output",
    is_flag=True,
    help=(
        "report the active sensitivity.mcp_output value (withhold or flag); "
        "WARN when it is flag. Does not change the exit status."
    ),
)
@click.option(
    "--uri-residue",
    "uri_residue",
    is_flag=True,
    help=(
        "count the chroma:// source-URI rows whose segment has no "
        "rdr__/docs__/code__ prefix, split by whether their collection is code/docs/rdr, and the nx-note:// "
        "rows of such a collection with a prefix-free segment, across catalog_documents, document_aspects and "
        "document_highlights. One engine read (engine-service 0.1.200), no catalog walk. WARN on any; never "
        "changes the exit status. Not checked, never a pass, on an engine without the route."
    ),
)
@click.option(
    "--json", "as_json", is_flag=True,
    help="Emit machine-readable JSON instead of text output.",
)
def doctor_cmd(
    collections_drift: bool,
    chunk_size_distribution: bool,
    chunk_text_dedup: bool,
    t3_vs_catalog: bool,
    name_vs_embed_dim: bool,
    store_put_integrity: bool,
    link_coverage: bool,
    visible_outside_manifest: bool,
    sensitive_in_aspect_eligible: bool,
    sensitive_with_aspects: bool,
    sensitive_in_external_embedder: bool,
    sensitivity_mcp_output: bool,
    uri_residue: bool,
    as_json: bool,
) -> None:
    """Run the catalog doctor checks.

    Every check here works against the SERVICE-owned catalog and T3. The two
    that could not — ``--replay-equality`` and ``--t3-doc-id-coverage``, both
    of which read expectations out of the local ``events.jsonl`` — were removed
    with the local catalog.

      - ``--collections-drift``: every T3
        collection and every documents.physical_collection has a row
        in the collections projection.
      - ``--chunk-size-distribution`` / ``--chunk-text-dedup`` /
        ``--t3-vs-catalog`` / ``--name-vs-embed-dim`` and
        ``--store-put-integrity``: read-only audits over T3 + catalog.
      - ``--visible-outside-manifest``: a
        live(c) regression canary over the census ``superseded`` bucket.
    """
    any_check = (
        collections_drift
        or chunk_size_distribution or chunk_text_dedup or t3_vs_catalog
        or name_vs_embed_dim or store_put_integrity
        or link_coverage or visible_outside_manifest
        or sensitive_in_aspect_eligible or sensitive_with_aspects
        or sensitive_in_external_embedder or sensitivity_mcp_output
        or uri_residue
    )
    if not any_check:
        raise click.UsageError(
            "Pass a check flag: --collections-drift, "
            "--chunk-size-distribution, --chunk-text-dedup, "
            "--t3-vs-catalog, --name-vs-embed-dim, "
            "--store-put-integrity, --link-coverage, "
            "--visible-outside-manifest, --sensitive-in-aspect-eligible, "
            "--sensitive-with-aspects, --sensitive-in-external-embedder, "
            "--sensitivity-mcp-output, or --uri-residue."
        )

    overall_pass = True
    could_not_check = False
    json_payload: dict = {}

    if collections_drift:
        report = _run_collections_drift()
        if as_json:
            json_payload["collections_drift"] = report
        else:
            _print_collections_drift_text(report)
        if not report["pass"]:
            overall_pass = False

    # nexus-6dan: 3 new checks. Each is read-only against T3 + catalog.
    _printed_anything = collections_drift
    if chunk_size_distribution:
        report = _run_chunk_size_distribution()
        if as_json:
            json_payload["chunk_size_distribution"] = report
        else:
            if _printed_anything:
                click.echo("")
            _print_chunk_size_distribution_text(report)
            _printed_anything = True
        if not report["pass"]:
            overall_pass = False
    if chunk_text_dedup:
        report = _run_chunk_text_dedup()
        if as_json:
            json_payload["chunk_text_dedup"] = report
        else:
            if _printed_anything:
                click.echo("")
            _print_chunk_text_dedup_text(report)
            _printed_anything = True
        if not report["pass"]:
            overall_pass = False
    if t3_vs_catalog:
        report = _run_t3_vs_catalog()
        if as_json:
            json_payload["t3_vs_catalog"] = report
        else:
            if _printed_anything:
                click.echo("")
            _print_t3_vs_catalog_text(report)
            _printed_anything = True
        if not report["pass"]:
            overall_pass = False
    if name_vs_embed_dim:
        report = _run_name_vs_embed_dim()
        if as_json:
            json_payload["name_vs_embed_dim"] = report
        else:
            if _printed_anything:
                click.echo("")
            _print_name_vs_embed_dim_text(report)
            _printed_anything = True
        if not report["pass"]:
            overall_pass = False
    if store_put_integrity:
        report = _run_store_put_integrity()
        from nexus.sensitive_output import CliDocumentLines, withhold_flagged_rows  # noqa: PLC0415 — deferred to avoid CLI startup cost

        # nexus-rfvyy.9 item 2: a flagged document's title is content (the stub under Claude Code, a badge in a
        # terminal), in the text report and the JSON one.
        integrity_lines = CliDocumentLines()
        if as_json:
            json_payload["store_put_integrity"] = withhold_flagged_rows(
                report, integrity_lines, keep=("chunk_count", "manifest_count", "verified_by", "reason"),
            )
        else:
            if _printed_anything:
                click.echo("")
            _print_store_put_integrity_text(report, integrity_lines)
            for line in integrity_lines.notes():
                click.echo(line)
            _printed_anything = True
        if not report["pass"]:
            overall_pass = False

    if link_coverage:
        report = _run_link_coverage()
        if as_json:
            json_payload["link_coverage"] = report
        else:
            if _printed_anything:
                click.echo("")
            _print_link_coverage_text(report)
            _printed_anything = True
        if not report["pass"]:
            overall_pass = False

    if visible_outside_manifest:
        report = _run_visible_outside_manifest()
        if as_json:
            json_payload["visible_outside_manifest"] = report
        else:
            if _printed_anything:
                click.echo("")
            _print_visible_outside_manifest_text(report)
            _printed_anything = True
        if not report["pass"]:
            overall_pass = False

    # RDR-243 (nexus-rfvyy.6.17): the sensitivity rows. The text and the verdicts live in
    # nexus.catalog.sensitivity_doctor, which `nx doctor` prints through too. Only the FAIL row gates; the gating row reading "not checked" exits EXIT_COULD_NOT_CHECK.
    for wanted, check in (
        (sensitive_in_aspect_eligible, "check_sensitive_in_aspect_eligible"),
        (sensitive_with_aspects, "check_sensitive_with_aspects"),
        (sensitive_in_external_embedder, "check_sensitive_in_external_embedder"),
        (sensitivity_mcp_output, "check_sensitivity_mcp_output"),
    ):
        if not wanted:
            continue
        from nexus.catalog import sensitivity_doctor as _sd  # noqa: PLC0415 — command-local import deferred to avoid CLI startup cost

        report = getattr(_sd, check)()
        if as_json:
            json_payload[report["name"]] = report
        else:
            if _printed_anything:
                click.echo("")
            for line in _sd.render_text(report):
                click.echo(line)
            _printed_anything = True
        if report["status"] == _sd.FAIL:
            overall_pass = False
        elif check == "check_sensitive_with_aspects" and _sd.is_not_checked(report):
            could_not_check = True

    if uri_residue:
        from nexus.catalog.rdr229 import uri_residue_doctor as _ur  # noqa: PLC0415 — command-local import deferred to avoid CLI startup cost

        report = _ur.check_uri_residue()
        if as_json:
            json_payload[report["name"]] = report
        else:
            if _printed_anything:
                click.echo("")
            for line in _ur.render_text(report):
                click.echo(line)
            _printed_anything = True

    if as_json:
        click.echo(json.dumps(json_payload, indent=2))

    if not overall_pass:
        raise click.exceptions.Exit(1)
    if could_not_check:
        raise click.exceptions.Exit(EXIT_COULD_NOT_CHECK)


def _run_collections_drift() -> dict:
    """Phase 6 check: collections projection vs T3 + documents.physical_collection.

    Returns ``{"pass": bool, "t3_not_in_projection": list,
    "doc_collections_not_in_projection": list, "projection_not_in_t3": list,
    "projection_tombstoned": list, "projection_unprobed": list}``.

    A projection row whose ``superseded_by`` is set is allowed to be
    absent from T3 (post-rename state). Bypass-schema collections
    (``taxonomy__*``) are out of scope for this check.

    nexus-e1k14: a projection row missing from ``t3_names`` is NOT
    automatically "gone" — ``t3_names`` comes from ``list_collections()``,
    which on :class:`~nexus.db.http_vector_client.HttpVectorClient` reads
    the tombstone-filtered ``collection_vector_stats`` view (RDR-156 P3
    Decision 6). A collection whose every document is trashed (soft-deleted,
    ``deleted_at`` set) vanishes from that view even though its chunk rows
    are still physically present. :func:`~nexus.db.collection_state.probe_collection_state`
    is used to split the candidate set three ways:

      - ABSENT -> ``projection_not_in_t3`` (the supersede recipe remains
        correct there — the data really is gone).
      - TOMBSTONED -> ``projection_tombstoned`` (never the supersede
        recipe; the remedy is ``nx catalog restore``, nexus-dkymw — the
        verb nexus-xavu7 found missing).
        Superseding a tombstoned name would set ``superseded_by`` and
        permanently exclude it from name resolution before the operator
        gets a chance to restore, turning a reversible trash into an
        unreachable orphan (the bug this split exists to prevent).
      - PRESENT -> skipped entirely, logged only. This is a TOCTOU case:
        the collection was restored between the T3/projection snapshot
        above and this per-name probe. A live collection must never
        receive either recipe.

    The probe itself is a second network round trip per candidate name and
    can fail transiently (nexus-e1k14 critique fixup): a raised exception
    from ``probe_collection_state`` is caught PER NAME, logged, and the
    name goes to ``projection_unprobed`` (needs a rerun) rather than
    either remedy bucket or, worse, aborting the whole check for every
    other candidate. The check's established contract is best-effort-
    with-report, not all-or-nothing.
    """
    from nexus.db import make_t3  # noqa: PLC0415  — command-local import (nexus.db)
    from nexus.db.rows.lifecycle import bypasses_canonical_schema  # noqa: PLC0415  — command-local import (nexus.db.rows.lifecycle)
    from nexus.db.collection_state import CollectionState, probe_collection_state  # noqa: PLC0415  — command-local import (nexus.db.collection_state)

    from nexus.commands import catalog as _cat_cmd  # noqa: PLC0415 — module-routed helper access keeps import acyclic + monkeypatch-visible
    cat = _cat_cmd._get_catalog()
    try:
        t3_db = make_t3()
        t3_names = {
            c["name"] for c in t3_db.list_collections()
            if not bypasses_canonical_schema(c["name"], c)
        }
    except Exception as exc:  # noqa: BLE001 — best-effort fallback path; failure is non-fatal here
        return {
            "pass": False,
            "t3_not_in_projection": [],
            "doc_collections_not_in_projection": [],
            "projection_not_in_t3": [],
            "projection_tombstoned": [],
            "projection_unprobed": [],
            "error": f"Failed to list T3 collections: {exc}",
        }

    projection = cat.list_collections()
    projection_names = {r["name"] for r in projection}
    # RDR-229 P4.1 A8: a label is retired when no row of it is live. A tombstone that shares a label with a live row must not take the
    # live collection out of the drift check.
    from nexus.db.rows.registry_rows import retired_labels  # noqa: PLC0415 — command-local import

    superseded_names = retired_labels(projection)

    # nexus-xnz0o: use distinct_doc_collections() (uniform API).
    doc_collections = set(cat.distinct_doc_collections())

    t3_not_in_projection = sorted(t3_names - projection_names)
    doc_not_in_projection = sorted(doc_collections - projection_names)

    # nexus-e1k14: candidates for "T3 collection is gone" -- split by
    # probed state before deciding which remedy is safe to print.
    projection_maybe_gone = sorted(
        projection_names - t3_names - superseded_names
    )
    projection_not_in_t3: list[str] = []
    projection_tombstoned: list[str] = []
    projection_unprobed: list[dict] = []
    for name in projection_maybe_gone:
        try:
            state = probe_collection_state(t3_db, name)
        except Exception as exc:  # noqa: BLE001 — a transient probe failure must be reported (needs-rerun), never silently misclassified into either remedy bucket
            _log.warning(
                "collections_drift_probe_failed", collection=name, error=str(exc),
            )
            projection_unprobed.append({"name": name, "error": str(exc)})
            continue
        if state is CollectionState.TOMBSTONED:
            projection_tombstoned.append(name)
        elif state is CollectionState.ABSENT:
            projection_not_in_t3.append(name)
        else:
            # PRESENT: TOCTOU -- the collection was restored between the
            # T3/projection snapshot above and this probe. A live
            # collection must never receive either recipe; skip it
            # entirely rather than risk printing one against live data.
            _log.info("collections_drift_probe_toctou_present", collection=name)

    passed = (
        not t3_not_in_projection
        and not doc_not_in_projection
        and not projection_not_in_t3
        and not projection_tombstoned
        and not projection_unprobed
    )
    return {
        "pass": passed,
        "t3_not_in_projection": t3_not_in_projection,
        "doc_collections_not_in_projection": doc_not_in_projection,
        "projection_not_in_t3": projection_not_in_t3,
        "projection_tombstoned": projection_tombstoned,
        "projection_unprobed": projection_unprobed,
    }


def _print_collections_drift_text(report: dict) -> None:
    if report.get("error"):
        click.echo(f"collections-drift: ERROR - {report['error']}")
        return
    status = "PASS" if report["pass"] else "FAIL"
    click.echo(f"collections-drift: {status}")
    if report["t3_not_in_projection"]:
        click.echo(
            f"  T3 collections without projection rows "
            f"({len(report['t3_not_in_projection'])}):"
        )
        for n in report["t3_not_in_projection"]:
            click.echo(f"    {n}")
        click.echo(
            "  Remediate: nx catalog backfill-collections"
        )
    if report["doc_collections_not_in_projection"]:
        click.echo(
            f"  documents.physical_collection without projection rows "
            f"({len(report['doc_collections_not_in_projection'])}):"
        )
        for n in report["doc_collections_not_in_projection"]:
            click.echo(f"    {n}")
        click.echo(
            "  Remediate: nx catalog backfill-collections"
        )
    if report.get("projection_tombstoned"):
        click.echo(
            f"  Projection rows whose T3 collection is TRASHED but "
            f"RESTORABLE ({len(report['projection_tombstoned'])}):"
        )
        for n in report["projection_tombstoned"]:
            click.echo(f"    {n}")
        # nexus-e1k14: the chunks are NOT gone -- every one belongs to a
        # soft-deleted (trashed) document, still physically present. DO
        # NOT supersede: supersede sets superseded_by, which permanently
        # excludes the name from name resolution, and the revive path is
        # identity-gated (only the collection a row was superseded FROM
        # may revive it) -- so superseding here turns a reversible trash
        # into an unreachable orphan.
        #
        # nexus-dkymw: nexus-xavu7's gap is closed -- document_restore
        # (catalog-003-soft-delete.xml) now has an operator-facing caller,
        # `nx catalog restore`. Point at it instead of a hand-written SQL
        # UPDATE.
        click.echo(
            "  Remediate: do NOT supersede this name -- every chunk here "
            "belongs to a soft-deleted (trashed) document, not to real "
            "data loss. Run `nx catalog trash` to list the tombstoned "
            "document(s) in this collection, then `nx catalog restore "
            "<tumbler>` for each one you want back. Once restored, the "
            "chunks reappear in the live T3 view and this collection "
            "drops out of this report on its own. Past the "
            "`nx catalog purge-trash` grace window, restore is no longer "
            "possible and recovery means re-indexing the source."
        )
    if report["projection_not_in_t3"]:
        click.echo(
            f"  Projection rows whose T3 collection is gone and not "
            f"superseded ({len(report['projection_not_in_t3'])}):"
        )
        for n in report["projection_not_in_t3"]:
            click.echo(f"    {n}")
        # 'rename-collection' would refuse here (it requires the old
        # T3 collection to exist). Direct supersede is the correct
        # recovery; a future 'nx catalog supersede-collection' verb
        # would wrap this script.
        #
        # The ORDER is load-bearing (nexus-g8z8n): supersede now refuses a
        # superseded_by that names an unregistered collection, so the target
        # must be registered first. Do not reorder these two calls.
        click.echo(
            "  Remediate: register a target collection and supersede manually:\n"
            "    python -c \"from nexus.catalog.factory import make_catalog_writer; "
            "w = make_catalog_writer(); "
            "w.register_collection('<TARGET>'); "
            "w.supersede_collection('<OLD>', '<TARGET>'); w.close()\""
        )
    if report.get("projection_unprobed"):
        click.echo(
            f"  Projection rows whose T3 state could not be probed "
            f"({len(report['projection_unprobed'])}) -- NEEDS RERUN:"
        )
        for u in report["projection_unprobed"]:
            click.echo(f"    {u['name']}  ERROR: {u['error']}")
        click.echo(
            "  Remediate: transient probe failure (network/service). "
            "These names were NOT classified as tombstoned or gone -- "
            "neither remedy above applies until re-probed successfully. "
            "Re-run 'nx catalog doctor --collections-drift' once the "
            "vector service is reachable."
        )


# nexus-6dan: tunable thresholds for the 3 new doctor checks. Module-
# level constants so tests can stub them without re-implementing.
_MICRO_CHUNK_BYTES = 100
_MICRO_CHUNK_WARN_RATIO = 0.05
_WITHIN_COLL_DUPE_WARN_RATIO = 0.05
_CROSS_COLL_DUPE_WARN_COUNT = 100


def _percentile(sorted_values: list[int], q: float) -> int:
    """Return the q-th percentile (q in [0,1]) of a sorted-ascending
    int list. Empty list returns 0; single value returns itself.
    Linear interpolation between adjacent values; matches numpy
    default semantics closely enough for ops display.
    """
    if not sorted_values:
        return 0
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = q * (len(sorted_values) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return int(sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac)


def _run_chunk_size_distribution() -> dict:
    """Per-collection chunk-size statistics (nexus-6dan).

    Walks every T3 collection (paginating <= 300 records per call),
    measures ``len(document_text)`` for each chunk, and reports
    p50/p95/p99/max + counts of micro-chunks (< 100 bytes) and
    over-quota chunks (> ``MAX_DOCUMENT_BYTES``). FAIL on any
    over-quota chunk (Voyage will reject these at embed time);
    WARN flagged at the per-collection level when > 5% of chunks
    are micro-chunks (likely a chunker bug).

    Returns ``{"pass": bool, "tables": {coll_name: {...stats...}}}``.
    Bypass-schema (``taxonomy__*``) collections are skipped: they
    carry centroid embeddings, not chunked text, so size stats
    aren't meaningful.
    """
    from nexus.db import make_t3  # noqa: PLC0415  — command-local import (nexus.db)
    from nexus.db.rows.lifecycle import bypasses_canonical_schema  # noqa: PLC0415  — command-local import (nexus.db.rows.lifecycle)
    from nexus.db.limits import QUOTAS  # noqa: PLC0415  — command-local import (nexus.db.limits)

    try:
        t3 = make_t3()
        collections = [c["name"] for c in _bypass_free_listing(t3)]
        retired_skipped = RetiredSkips("catalog_doctor_chunk_size_distribution")
    except Exception as exc:  # noqa: BLE001 — best-effort fallback path; failure is non-fatal here
        return {
            "pass": False,
            "error": f"Failed to list T3 collections: {exc}",
            "tables": {},
        }

    page = QUOTAS.MAX_QUERY_RESULTS  # 300
    max_doc_bytes = QUOTAS.MAX_DOCUMENT_BYTES
    overall_pass = True
    tables: dict[str, dict] = {}
    for name in collections:
        try:
            # nexus-5z0us sibling: a handle for a name just listed, not
            # get_collection (which re-lists the whole tenant per call).
            col = t3.get_or_create_collection(name)
        except RetiredNoSuccessorError:
            retired_skipped.add(name)
            continue
        except Exception as exc:  # noqa: BLE001 — best-effort fallback path; failure is non-fatal here
            tables[name] = {"error": f"open: {exc}"}
            overall_pass = False
            continue
        sizes: list[int] = []
        offset = 0
        while True:
            try:
                got = col.get(
                    limit=page, offset=offset, include=["documents"], sensitivity="include",
                )
            except RetiredNoSuccessorError:
                retired_skipped.add(name)
                break
            except Exception as exc:  # noqa: BLE001 — best-effort fallback path; failure is non-fatal here
                tables[name] = {"error": f"get: {exc}"}
                overall_pass = False
                break
            docs = got.get("documents") or []
            if not docs:
                break
            sizes.extend(len(d or "") for d in docs)
            if len(docs) < page:
                break
            offset += page
        else:
            continue
        if name in retired_skipped.names:
            continue
        sizes.sort()
        n = len(sizes)
        micros = sum(1 for s in sizes if s < _MICRO_CHUNK_BYTES)
        over_quota = sum(1 for s in sizes if s > max_doc_bytes)
        ratio = (micros / n) if n else 0.0
        coll_pass = over_quota == 0
        if not coll_pass:
            overall_pass = False
        tables[name] = {
            "total_chunks": n,
            "p50": _percentile(sizes, 0.5),
            "p95": _percentile(sizes, 0.95),
            "p99": _percentile(sizes, 0.99),
            "max": sizes[-1] if sizes else 0,
            "micro_count": micros,
            "micro_ratio": round(ratio, 4),
            "over_quota_count": over_quota,
            "warn": ratio > _MICRO_CHUNK_WARN_RATIO,
            "pass": coll_pass,
        }
    return {
        "pass": overall_pass,
        "max_document_bytes": max_doc_bytes,
        "micro_chunk_bytes": _MICRO_CHUNK_BYTES,
        "tables": tables,
        "retired_skipped": retired_skipped.names,
    }


def _print_chunk_size_distribution_text(report: dict) -> None:
    if report.get("error"):
        click.echo(f"chunk-size-distribution: ERROR - {report['error']}")
        return
    status = "PASS" if report["pass"] else "FAIL"
    click.echo(f"chunk-size-distribution: {status}")
    click.echo(
        f"  thresholds: micro < {report['micro_chunk_bytes']}B, "
        f"over-quota > {report['max_document_bytes']}B"
    )
    _echo_retired_skipped(report)
    for name, t in report["tables"].items():
        if "error" in t:
            click.echo(f"  ERROR {name}: {t['error']}")
            continue
        marker = "FAIL" if not t["pass"] else ("WARN" if t["warn"] else "ok")
        click.echo(
            f"  {marker} {name}  total={t['total_chunks']}  "
            f"p50={t['p50']}  p95={t['p95']}  p99={t['p99']}  "
            f"max={t['max']}  micro={t['micro_count']} "
            f"({t['micro_ratio']:.2%})  over_quota={t['over_quota_count']}"
        )


def _run_chunk_text_dedup() -> dict:
    """Cross-collection chunk_text_hash dedup audit (nexus-6dan).

    Walks every non-bypass-schema T3 collection, collects each
    chunk's ``chunk_text_hash`` metadata, and reports:
      - within-collection dupe ratio (one chash mapping to >1 cid):
        WARN when > 5% (signals a chunker bug producing non-distinct
        chunk text from distinct source positions).
      - cross-collection dupes (one chash present in >= 2 collections):
        WARN when count > 100 chunks (signals a cross-ingest pattern
        worth investigating, e.g. fixture re-import or multi-corpus
        leakage).

    Returns
    ``{"pass": bool, "within": {coll: {...}}, "cross": [{...}]}``.
    """
    from nexus.db import make_t3  # noqa: PLC0415  — command-local import (nexus.db)
    from nexus.db.rows.lifecycle import bypasses_canonical_schema  # noqa: PLC0415  — command-local import (nexus.db.rows.lifecycle)
    from nexus.db.limits import QUOTAS  # noqa: PLC0415  — command-local import (nexus.db.limits)

    try:
        t3 = make_t3()
        collections = [c["name"] for c in _bypass_free_listing(t3)]
        retired_skipped = RetiredSkips("catalog_doctor_chunk_text_dedup")
    except Exception as exc:  # noqa: BLE001 — best-effort fallback path; failure is non-fatal here
        return {
            "pass": False,
            "error": f"Failed to list T3 collections: {exc}",
            "within": {},
            "cross": [],
        }

    page = QUOTAS.MAX_QUERY_RESULTS
    overall_pass = True
    within_summary: dict[str, dict] = {}
    chash_to_collections: dict[str, set[str]] = {}
    for name in collections:
        try:
            # nexus-5z0us sibling: a handle for a name just listed, not
            # get_collection (which re-lists the whole tenant per call).
            col = t3.get_or_create_collection(name)
        except RetiredNoSuccessorError:
            retired_skipped.add(name)
            continue
        except Exception as exc:  # noqa: BLE001 — best-effort fallback path; failure is non-fatal here
            within_summary[name] = {"error": f"open: {exc}"}
            overall_pass = False
            continue
        chash_count: dict[str, int] = {}
        offset = 0
        while True:
            try:
                got = col.get(
                    limit=page, offset=offset, include=["metadatas"], sensitivity="include",
                )
            except RetiredNoSuccessorError:
                retired_skipped.add(name)
                break
            except Exception as exc:  # noqa: BLE001 — best-effort fallback path; failure is non-fatal here
                within_summary[name] = {"error": f"get: {exc}"}
                overall_pass = False
                break
            metas = got.get("metadatas") or []
            ids = got.get("ids") or []
            if not metas:
                break
            for meta in metas:
                meta = meta or {}
                ch = meta.get("chunk_text_hash") or ""
                if not ch:
                    continue
                chash_count[ch] = chash_count.get(ch, 0) + 1
                chash_to_collections.setdefault(ch, set()).add(name)
            if len(ids) < page:
                break
            offset += page
        else:
            continue
        if name in retired_skipped.names:
            continue
        total = sum(chash_count.values())
        # within-coll dupes: chashes seen >= 2 times in the same collection.
        dupe_chunks = sum(c for c in chash_count.values() if c >= 2)
        ratio = (dupe_chunks / total) if total else 0.0
        warn = ratio > _WITHIN_COLL_DUPE_WARN_RATIO
        within_summary[name] = {
            "total_chunks_with_hash": total,
            "dupe_chunks": dupe_chunks,
            "dupe_ratio": round(ratio, 4),
            "warn": warn,
        }
        # within-coll dupes are surfaced as WARN, not FAIL; the only
        # FAIL surface here is the open/get exception path.

    # Cross-collection: chashes present in >= 2 collections.
    cross = [
        {"chash": ch[:32], "collections": sorted(colls)}
        for ch, colls in chash_to_collections.items()
        if len(colls) >= 2
    ]
    cross_warn = len(cross) > _CROSS_COLL_DUPE_WARN_COUNT
    return {
        "pass": overall_pass,
        "within": within_summary,
        "cross_dupe_chunk_count": len(cross),
        "cross_dupe_warn_threshold": _CROSS_COLL_DUPE_WARN_COUNT,
        "cross_dupe_warn": cross_warn,
        "cross_sample": cross[:20],
        "retired_skipped": retired_skipped.names,
    }


def _print_chunk_text_dedup_text(report: dict) -> None:
    if report.get("error"):
        click.echo(f"chunk-text-dedup: ERROR - {report['error']}")
        return
    status = "PASS" if report["pass"] else "FAIL"
    click.echo(f"chunk-text-dedup: {status}")
    _echo_retired_skipped(report)
    for name, t in report["within"].items():
        if "error" in t:
            click.echo(f"  ERROR {name}: {t['error']}")
            continue
        marker = "WARN" if t["warn"] else "ok"
        click.echo(
            f"  {marker} {name}  total={t['total_chunks_with_hash']}  "
            f"dupes={t['dupe_chunks']} ({t['dupe_ratio']:.2%})"
        )
    cross_marker = "WARN" if report["cross_dupe_warn"] else "ok"
    click.echo(
        f"  {cross_marker} cross-collection dupes: "
        f"{report['cross_dupe_chunk_count']} "
        f"(threshold {report['cross_dupe_warn_threshold']})"
    )


def _run_t3_vs_catalog() -> dict:
    """Bridge T3 vs catalog: surface 3 drift classes (nexus-6dan).

    Reports:
      - ``t3_orphans``: T3 collections with chunks but no LIVE catalog
        documents at all (no live row referencing the collection) --
        ``class == "orphan"`` rows plus any unreadable-count ``error``
        rows. Shared classification (nexus-8tnz2):
        ``classify_t3_orphan_collections`` is the SAME function
        ``nx catalog reconcile-stale --execute drop-orphan-collections``
        and ``nx catalog verify`` consume, so all three agree by
        construction.
      - ``t3_tombstoned_only`` (nexus-8tnz2 fix-round CRITICAL 2): T3
        collections with chunks whose catalog documents are ALL
        soft-tombstoned (still restorable until ``purge_trash``, RDR-156
        D6) rather than genuinely absent -- ``class == "tombstoned-only"``
        rows. Reported separately; never counted toward ``pass``, and
        never a target for ``drop-orphan-collections``.
      - ``zombies``: collections in the catalog projection that have
        a T3 collection but with 0 chunks.
      - ``docs_pointing_at_missing_t3``: catalog documents whose
        ``physical_collection`` value is not in T3 (e.g. T3 collection
        was deleted out from under the catalog).

    All read-only. PASS when ``t3_orphans``/``zombies``/
    ``docs_pointing_at_missing_t3`` are all empty (``t3_tombstoned_only``
    never affects pass -- it is not debris, just data pending purge).
    Bypass-schema collections (``taxonomy__*``) are skipped from all.
    """
    from nexus.db import make_t3  # noqa: PLC0415  — command-local import (nexus.db)
    from nexus.db.rows.lifecycle import bypasses_canonical_schema  # noqa: PLC0415  — command-local import (nexus.db.rows.lifecycle)

    from nexus.commands import catalog as _cat_cmd  # noqa: PLC0415 — module-routed helper access keeps import acyclic + monkeypatch-visible
    from nexus.commands.catalog_cmds.t3_orphans import classify_t3_orphan_collections  # noqa: PLC0415 — command-local import
    cat = _cat_cmd._get_catalog()
    try:
        t3_db = make_t3()
        from nexus.db.rows.registry_rows import label_rows_map  # noqa: PLC0415 — command-local import (RDR-229 P4.1 A8: a label's live row)

        t3_listing = label_rows_map(
            c for c in t3_db.list_collections()
            if not bypasses_canonical_schema(c["name"], c)
        )
    except Exception as exc:  # noqa: BLE001 — best-effort fallback path; failure is non-fatal here
        return {
            "pass": False,
            "error": f"Failed to list T3 collections: {exc}",
            "t3_orphans": [], "t3_tombstoned_only": [], "zombies": [],
            "docs_pointing_at_missing_t3": [],
        }

    t3_names = set(t3_listing.keys())
    # nexus-xnz0o: use collection_doc_counts() (uniform API).
    docs_per_coll: dict[str, int] = cat.collection_doc_counts()

    # T3 collections with chunks but zero LIVE catalog docs (nexus-8tnz2:
    # shared classification, consumed identically by the reconcile-stale
    # sweep arm and by `nx catalog verify`). Split by class: a genuine
    # orphan (or an unreadable count -- never silently dropped) counts
    # toward t3_orphans/FAIL; a tombstoned-only collection is reported
    # separately and never affects pass (fix-round CRITICAL 2).
    classified = classify_t3_orphan_collections(cat, t3_db)
    t3_orphans = [r for r in classified if r.get("class") == "orphan" or "error" in r]
    t3_tombstoned_only = [r for r in classified if r.get("class") == "tombstoned-only"]

    # Zombies: in catalog projection AND in T3 BUT 0 chunks in T3.
    projection = cat.list_collections()
    projection_names = {
        r["name"] for r in projection if not r.get("superseded_by")
    }
    zombies = []
    zombie_errors: list[dict] = []
    for name in sorted(projection_names & t3_names):
        # nexus-5z0us sibling: the listing's physical count, not a
        # get_collection per name (each re-lists the whole tenant).
        row = t3_listing[name]
        raw = row.get("stored_count", row.get("count"))
        if raw is None or int(raw) < 0:
            # (-1 is the pre-catalog-005 fallback listing's failed count.)
            # nexus-pyv0e sibling: an unreadable count is reported, never
            # silently read as zero (or dropped from consideration).
            zombie_errors.append({"name": name, "error": "no chunk count in the collection listing"})
            continue
        count = int(raw)
        if count == 0:
            zombies.append(name)

    # Catalog docs whose physical_collection is missing from T3.
    docs_missing = [
        {"physical_collection": pc, "doc_count": cnt}
        for pc, cnt in sorted(docs_per_coll.items())
        if pc and pc not in t3_names
    ]

    overall_pass = (
        not t3_orphans and not zombies and not docs_missing
        and not zombie_errors
    )
    return {
        "pass": overall_pass,
        "t3_orphans": t3_orphans,
        "t3_tombstoned_only": t3_tombstoned_only,
        "zombies": zombies,
        "zombie_errors": zombie_errors,
        "docs_pointing_at_missing_t3": docs_missing,
    }


def _print_t3_vs_catalog_text(report: dict) -> None:
    if report.get("error"):
        click.echo(f"t3-vs-catalog: ERROR - {report['error']}")
        return
    status = "PASS" if report["pass"] else "FAIL"
    click.echo(f"t3-vs-catalog: {status}")
    if report["t3_orphans"]:
        click.echo(
            f"  T3 collections with chunks but no catalog docs "
            f"({len(report['t3_orphans'])}):"
        )
        for o in report["t3_orphans"][:20]:
            if "error" in o:
                click.echo(f"    {o['name']}  ERROR: {o['error']}")
            else:
                click.echo(f"    {o['name']}  chunks={o['chunk_count']}")
    if report.get("t3_tombstoned_only"):
        click.echo(
            f"  T3 collections whose catalog documents are ALL tombstoned, not gone "
            f"(restorable until `nx catalog purge-trash --no-dry-run --confirm`; never FAILs, "
            f"never a drop-orphan-collections target) ({len(report['t3_tombstoned_only'])}):"
        )
        for o in report["t3_tombstoned_only"][:20]:
            click.echo(
                f"    {o['name']}  chunks={o['chunk_count']} tombstoned_docs={o['tombstoned_count']}"
            )
    if report["zombies"]:
        click.echo(
            f"  Zombie collections (registered, 0 chunks in T3) "
            f"({len(report['zombies'])}):"
        )
        for n in report["zombies"][:20]:
            click.echo(f"    {n}")
        click.echo(
            "  Remediate: nx catalog collection-gc --apply"
        )
    if report.get("zombie_errors"):
        click.echo(
            f"  Collections that could not be checked for zombie status "
            f"({len(report['zombie_errors'])}):"
        )
        for e in report["zombie_errors"][:20]:
            click.echo(f"    {e['name']}  ERROR: {e['error']}")
    if report["docs_pointing_at_missing_t3"]:
        click.echo(
            f"  Catalog documents whose physical_collection is gone "
            f"from T3 ({len(report['docs_pointing_at_missing_t3'])}):"
        )
        for d in report["docs_pointing_at_missing_t3"][:20]:
            click.echo(
                f"    {d['physical_collection']}  docs={d['doc_count']}"
            )


# ── nexus-j9ey: --name-vs-embed-dim ──────────────────────────────────────


_VOYAGE_DIM = 1024
"""All current voyage-3 family embedders produce 1024-dim vectors
(voyage-3, voyage-code-3, voyage-context-3). Hardcoded because the
token alone has no dim suffix. If Voyage adds a different-dim model
to the canonical set this needs to grow into a map."""


def _expected_dim_for_model_token(token: str) -> int | None:
    """Return the dim implied by a conformant ``__<model>__`` segment,
    or None if the token is unrecognized.

    Local-mode tokens encode the dim in the suffix
    (``minilm-l6-v2-384`` -> 384, ``bge-base-en-v15-768`` -> 768).
    Voyage tokens are hardcoded to 1024."""
    from nexus.corpus import (  # noqa: PLC0415  — command-local import (nexus.corpus)
        CANONICAL_EMBEDDING_MODELS,
        LOCAL_EMBEDDING_MODELS,
    )
    if token in CANONICAL_EMBEDDING_MODELS:
        return _VOYAGE_DIM
    if token in LOCAL_EMBEDDING_MODELS:
        tail = token.rsplit("-", 1)[-1]
        try:
            return int(tail)
        except ValueError:
            return None
    return None


def _run_name_vs_embed_dim() -> dict:
    """Detect mislabeled conformant collections (4.28-era write-side bug).

    Iterates T3 collections, skips bypass-schema and non-conformant
    names, samples one chunk per remaining collection, and compares
    actual embedding dim to the dim implied by the name's
    ``__<model>__`` segment. Read-only against T3."""
    # RDR-204 Phase 3 repoint (nexus-ft04v.26): deliberately NOT the
    # row-based collection_model -- this diagnostic's whole point is
    # comparing what the NAME CLAIMS against the actual embedding dim
    # (a "4.28-era write-side bug" class), so it needs the name's own
    # segment, not the (should-already-agree) catalog row.
    # embedding_model_for_collection_name (regex, unaffected by the
    # repoint) reads it directly.
    from nexus.catalog.rows.legacy_names import (  # noqa: PLC0415  — command-local import (nexus.corpus)
        embedding_model_for_collection_name,
        is_conformant_collection_name,
    )
    from nexus.db import make_t3  # noqa: PLC0415  — command-local import (nexus.db)
    from nexus.db.rows.lifecycle import bypasses_canonical_schema  # noqa: PLC0415  — command-local import (nexus.db.rows.lifecycle)

    mismatches: list[dict] = []
    empty: list[str] = []
    checked = 0
    skipped_non_conformant = 0
    unknown_token: list[dict] = []
    read_errors: list[dict] = []

    try:
        t3_db = make_t3()
        cols = list(dict.fromkeys(c["name"] for c in _bypass_free_listing(t3_db)))  # one per label: a probe reads by label, live first
        retired_skipped = RetiredSkips("catalog_doctor_name_vs_embed_dim")
    except Exception as exc:  # noqa: BLE001 — best-effort fallback path; failure is non-fatal here
        return {
            "pass": False,
            "checked": 0,
            "mismatches": [],
            "empty": [],
            "skipped_non_conformant": 0,
            "unknown_token": [],
            "error": f"Failed to list T3 collections: {exc}",
        }

    def _probe(name: str) -> tuple[list, object, str | None]:
        """``(ids, embeddings, error)`` for one sampled chunk of *name*."""
        probe_err: str | None = None
        ids: list = []
        embs = None
        # ou4tb critique: ONE bounded retry so a single transient blip
        # during a multi-collection run doesn't flap the whole check to
        # FAIL; persistent unreadability still fails loud below.
        for _attempt in (1, 2):
            try:
                # nexus-5z0us: a handle, not get_collection(). get_collection
                # re-lists every collection to check existence -- a full
                # /v1/vectors/stats pass, 3.5s measured on a 111-collection
                # tenant -- once per probed collection, which made this
                # check ~5s per collection (8 minutes in `nx upgrade
                # --dry-run`). These names came from that listing a moment
                # ago; the handle is side-effect free.
                # nexus-pyv0e: sample via the dual-mode-safe public surface
                # (collection handle + get_embeddings), not client._client.
                coll = t3_db.get_or_create_collection(name)
                sample = coll.get(limit=1, sensitivity="include")
                ids = sample.get("ids") or []
                embs = t3_db.get_embeddings(name, ids[:1]) if ids else None
                probe_err = None
                break
            except RetiredNoSuccessorError:
                return [], None, _RETIRED_PROBE  # refused by the engine, not unreadable: no retry, no read error
            except Exception as exc:  # noqa: BLE001 — boundary catch; third-party raises undocumented types, handled gracefully
                probe_err = str(exc)
        return ids, embs, probe_err

    targets: list[tuple[str, str, int]] = []
    for name in cols:
        if not is_conformant_collection_name(name):
            skipped_non_conformant += 1
            continue
        # name is already confirmed conformant above -- the regex read
        # never returns None here.
        token = embedding_model_for_collection_name(name) or ""
        expected = _expected_dim_for_model_token(token)
        if expected is None:
            unknown_token.append({"collection": name, "token": token})
            continue
        targets.append((name, token, expected))

    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415 — only this check fans out

    # nexus-5z0us: probes run concurrently, under QUOTAS.MAX_CONCURRENT_READS.
    with ThreadPoolExecutor(max_workers=8) as pool:
        probes = list(pool.map(lambda t: _probe(t[0]), targets))

    for (name, token, expected), (ids, embs, probe_err) in zip(targets, probes):
        if probe_err == _RETIRED_PROBE:
            retired_skipped.add(name)  # RDR-229 R7: reported as skipped, never a read error
            continue
        if probe_err is not None:
            # nexus-ou4tb walk (MEDIUM): a read failure is NOT an
            # "unrecognized model token" — burying it there let a fully
            # unreadable/degraded store render PASS (checked=0), the
            # confident-but-blind false all-clear this check exists to
            # prevent. Read errors get their own bucket and FAIL the check.
            read_errors.append(
                {"collection": name, "token": token, "error": probe_err}
            )
            continue
        if not ids:
            empty.append(name)
            continue
        if embs is None or len(embs) == 0:
            empty.append(name)
            continue
        actual = len(embs[0])
        checked += 1
        if actual != expected:
            mismatches.append({
                "collection": name,
                "claimed_model": token,
                "expected_dim": expected,
                "actual_dim": actual,
            })

    return {
        "pass": not mismatches and not read_errors,
        "checked": checked,
        "mismatches": mismatches,
        "empty": empty,
        "skipped_non_conformant": skipped_non_conformant,
        "unknown_token": unknown_token,
        "read_errors": read_errors,
        "retired_skipped": retired_skipped.names,
    }


def _print_name_vs_embed_dim_text(report: dict) -> None:
    if report.get("error"):
        click.echo(f"name-vs-embed-dim: ERROR - {report['error']}")
        return
    status = "PASS" if report["pass"] else "FAIL"
    click.echo(f"name-vs-embed-dim: {status}")
    click.echo(
        f"  checked={report['checked']}  "
        f"mismatches={len(report['mismatches'])}  "
        f"empty={len(report['empty'])}  "
        f"skipped-non-conformant={report['skipped_non_conformant']}"
    )
    _echo_retired_skipped(report)
    if report["mismatches"]:
        click.echo(
            f"\n  Mislabeled collections ({len(report['mismatches'])}):"
        )
        for m in report["mismatches"]:
            click.echo(
                f"    {m['collection']}\n"
                f"      claims {m['claimed_model']} "
                f"({m['expected_dim']}d) but holds {m['actual_dim']}d vectors"
            )
        click.echo(
            "\n  Remediate: relabel the collection to match its actual "
            "embeddings:\n"
            "    nx collection rename <old> <new>\n"
            "  Local-mode users: replace the voyage-* segment with the "
            "matching local token (e.g. minilm-l6-v2-384 for 384d, "
            "bge-base-en-v15-768 for 768d). No re-embed; cosmetic only."
        )
    if report["unknown_token"]:
        click.echo(
            f"\n  Collections with unrecognized model token "
            f"({len(report['unknown_token'])}):"
        )
        for u in report["unknown_token"][:20]:
            extra = f"  ({u['error']})" if u.get("error") else ""
            click.echo(f"    {u['collection']}  token={u['token']}{extra}")
    if report.get("read_errors"):
        click.echo(
            f"\n  UNREADABLE collections ({len(report['read_errors'])}) — "
            f"embedding probe failed; the store could not be verified "
            f"(degraded vector service?):"
        )
        for u in report["read_errors"][:20]:
            click.echo(f"    {u['collection']}  {u['error']}")


def _run_store_put_integrity() -> dict:
    """store_put-origin integrity check (nexus-b6enc / GH #1419 Issue 8).

    Scope: catalog documents with ``content_type='knowledge'``, no
    ``file_path`` and a ``meta.doc_id`` (the chunk natural id) — the
    store_put / memory-promote origin signature.

    Two failure classes, both FATAL (``pass=False``):
      - **drift**: ``documents.chunk_count`` != COUNT of manifest rows
        (the C3 manifest-swallow damage class).
      - **ghost**: row with zero manifest rows AND zero T3 chunks (the
        C2 ghost-register damage class). Reported with TITLE + TUMBLER
        so the content can be re-created while it is still remembered.

    A third, NON-fatal bucket (critic Sig 1 / CRE Imp 2):
      - **unverifiable**: a ghost CANDIDATE (zero manifest + zero
        chunk_count) whose T3 presence could not be confirmed — either
        ``make_t3()`` itself failed, or this doc's chunk lookup raised
        (``get_by_id`` already maps a missing collection to ``None``, so
        a raise here is a transient/environmental error, never the
        ghost signature). These are WARNED with named docs and never
        classified as ghosts: "content is GONE" is a claim this check
        must only make about a VERIFIED zero-chunk doc.

    ``checked`` counts scanned store_put-origin docs so a clean result
    is provably non-vacuous.
    """
    from nexus.commands import catalog as _cat_cmd  # noqa: PLC0415 — module-routed helper access keeps import acyclic + monkeypatch-visible
    from nexus.db import make_t3  # noqa: PLC0415 — command-local import (nexus.db)
    from nexus.indexer_utils import is_note_shaped  # noqa: PLC0415 — command-local import (nexus.indexer_utils)

    from nexus.commands.catalog_cmds.integrity import note_chunks_present  # noqa: PLC0415 — command-local import, same package

    try:
        cat = _cat_cmd._get_catalog()
    except Exception as exc:  # noqa: BLE001 — best-effort fallback path; failure is non-fatal here
        return {
            "pass": False,
            "error": f"Failed to open catalog: {exc}",
            "checked": 0, "drift": [], "ghosts": [],
        }
    try:
        # nexus-cotmr (substantive-critic Significant finding): this is
        # the store_put-origin identity predicate — same shape as
        # indexer_utils.is_note_shaped (file_path=="" AND meta.doc_id
        # truthy), now consolidated onto that single function instead of
        # a fourth independent re-derivation.
        docs = [e for e in cat.all_documents(content_type="knowledge") if is_note_shaped(e)]
    except Exception as exc:  # noqa: BLE001 — best-effort fallback path; failure is non-fatal here
        return {
            "pass": False,
            "error": f"Failed to list knowledge documents: {exc}",
            "checked": 0, "drift": [], "ghosts": [],
        }

    t3_db = None
    t3_error = ""
    try:
        t3_db = make_t3()
    except Exception as exc:  # noqa: BLE001 — T3 unavailable: ghost detection degrades loudly, never a silent all-clean
        t3_error = str(exc)

    from nexus.sensitive_output import entries_flagged  # noqa: PLC0415 — deferred to avoid CLI startup cost

    # nexus-rfvyy.9 item 2: the flag of each row, a merged duplicate (alias_of) following its canonical, read once;
    # an alias whose canonical cannot be read counts flagged (fail closed).
    flagged = entries_flagged(docs, cat=cat)

    def _flag(entry: Any) -> dict:
        # Only on a flagged row, so an unflagged row's shape is unchanged.
        return {"sensitive": True} if str(entry.tumbler) in flagged else {}

    drift: list[dict] = []
    ghosts: list[dict] = []
    check_errors: list[dict] = []
    unverifiable: list[dict] = []
    for e in docs:
        tumbler = str(e.tumbler)
        try:
            manifest_count = len(cat.get_manifest(tumbler))
        except Exception as exc:  # noqa: BLE001 — a failed per-doc read must be reported, not silently skipped (false PASS)
            check_errors.append({"tumbler": tumbler, "error": str(exc)})
            continue
        if e.chunk_count != manifest_count:
            drift.append({
                "tumbler": tumbler,
                "title": e.title,
                **_flag(e),
                "chunk_count": e.chunk_count,
                "manifest_count": manifest_count,
            })
        if e.chunk_count == 0 and manifest_count == 0:
            # Ghost candidate: confirm zero T3 chunks for the doc's
            # chunk natural id in its physical_collection. A ghost
            # verdict ("content is GONE") requires a VERIFIED lookup:
            # when T3 is unavailable, or this doc's lookup raises
            # (``get_by_id`` returns None for a missing collection, so
            # a raise is transient — timeout/auth/network, not the
            # ghost signature), the doc is UNVERIFIABLE, never a ghost
            # (critic Sig 1 / CRE Imp 2).
            chash = (e.meta or {}).get("doc_id", "")
            if t3_db is None:
                unverifiable.append({
                    "tumbler": tumbler, "title": e.title, **_flag(e),
                    "reason": f"T3 unavailable: {t3_error}",
                })
                continue
            if not e.physical_collection:
                # No collection to look in — nothing can be in T3.
                ghosts.append({"tumbler": tumbler, "title": e.title, **_flag(e), "verified_by": "no_collection"})
                continue
            # ONE LOOKUP, SHARED WITH `nx catalog verify` (nexus-1uekf). The
            # two instruments called the same 226 rows "legitimate by
            # design" and "ghost" respectively, because verify never looked
            # and this check looked by chash only. A note re-stored under a
            # new chash keeps its title, so a chash miss alone is not
            # "content is gone" -- note_chunks_present tries the title too,
            # and the report says which key(s) reached the verdict.
            try:
                chunk_present, verified_by = note_chunks_present(
                    t3_db, e.physical_collection, chash, e.title or "",
                )
            except Exception as exc:  # noqa: BLE001 — transient per-doc lookup failure: unverifiable, never a false "GONE" verdict
                unverifiable.append({
                    "tumbler": tumbler, "title": e.title, **_flag(e),
                    "reason": f"chunk lookup failed: {exc}",
                })
                continue
            if not chunk_present:
                ghosts.append({
                    "tumbler": tumbler, "title": e.title, **_flag(e), "verified_by": verified_by,
                })

    report = {
        "pass": not drift and not ghosts and not check_errors,
        "checked": len(docs),
        "drift": drift,
        "ghosts": ghosts,
        "check_errors": check_errors,
        "unverifiable": unverifiable,
    }
    if t3_error:
        report["t3_unavailable"] = t3_error
    return report


def _print_store_put_integrity_text(report: dict, lines: Any) -> None:
    def _named(row: dict) -> str:
        # nexus-rfvyy.9 item 2: a flagged document's title is the stub (Claude Code) or carries a badge (terminal).
        return lines.label(str(row.get("tumbler", "")), row.get("sensitive") is True, repr(row.get("title")))

    if report.get("error"):
        click.echo(f"store-put-integrity: ERROR - {report['error']}")
        return
    status = "PASS" if report["pass"] else "FAIL"
    click.echo(
        f"store-put-integrity: {status} "
        f"(checked {report['checked']} store_put-origin docs)"
    )
    if report.get("t3_unavailable"):
        click.echo(
            f"  WARNING: T3 unavailable ({report['t3_unavailable']}) — "
            "ghost candidates could not be verified (see unverifiable)."
        )
    if report["drift"]:
        click.echo(
            f"  chunk_count/manifest drift ({len(report['drift'])}):"
        )
        for d in report["drift"][:20]:
            click.echo(
                f"    {d['tumbler']}  {_named(d)}  "
                f"chunk_count={d['chunk_count']} "
                f"manifest={d['manifest_count']}"
            )
        click.echo(
            "  Remediate: nx catalog reconcile (rebuilds a manifest with no "
            "rows; marks one with some rows for re-index, which re-indexing "
            "its source clears)"
        )
    if report["ghosts"]:
        click.echo(
            f"  GHOSTS — row with zero manifest AND zero chunks "
            f"({len(report['ghosts'])}); content is GONE, re-create it "
            f"from the titles below:"
        )
        for g in report["ghosts"][:50]:
            click.echo(f"    {g['tumbler']}  {_named(g)}")
    if report.get("unverifiable"):
        click.echo(
            f"  WARNING: unverifiable ghost candidates "
            f"({len(report['unverifiable'])}) — T3 presence could not "
            f"be confirmed; NOT claiming their content is gone. Re-run "
            f"when T3 is reachable:"
        )
        for u in report["unverifiable"][:50]:
            click.echo(
                f"    {u['tumbler']}  {_named(u)}  ({u['reason']})"
            )
    if report.get("check_errors"):
        click.echo(
            f"  Docs that could not be checked "
            f"({len(report['check_errors'])}):"
        )
        for e in report["check_errors"][:20]:
            click.echo(f"    {e['tumbler']}  ERROR: {e['error']}")


# ── visible chunks outside the manifest (RDR-192 Step 14, nexus-wbfpw.26) ────
#
# Under live(c) a chunk with no own-collection manifest row is hidden from
# search and get. The census ``superseded`` bucket is the manifest-less chunks
# whose owning document is live and whose manifest names a different chash: the
# divergence signature RDR-192 Step 14 names ("nx catalog show reports a clean
# manifest while raw search returns two versions of one title"). This check asks
# the NORMAL reader whether any of them is visible. After the RDR-192 live(c)
# work it finds nothing unless live(c) regresses or a new liveness predicate
# drifts; that is its whole job.
#
# Read narrowly, by Sam's ruling recorded in RDR-192 at 357ff6225: a split note
# legitimately has several live chunks, so "title with more than one live chunk"
# is NOT the test. A census-superseded chunk the reader can still see is.
#
# The reader must stay the live(c)-filtered one. Passing ``include_non_live``
# (or reading the physical ``nx-note://`` permalink) would return exactly the
# correctly hidden debris this check is looking for and flag all of it, so the
# probe is a plain ``get(ids=...)`` and nothing else.

#: Superseded chunks probed per run, across every collection. A budget, not a
#: sample: chashes are taken in census order (ascending chash) per collection,
#: so a backlog larger than the budget is checked in the same slice every run
#: until it shrinks.
VISIBLE_CHECK_ROW_BUDGET: int = 5000

#: Wall-clock seconds for one run. Checked BETWEEN calls (before a collection,
#: a census page, a probe batch), never inside one: a single census or get call
#: can run to the HTTP timeout (120 s), so a run can finish about 120 s past
#: this budget on a call that was in flight when it expired, and ~240 s in the
#: worst case of a slow census page followed by a slow probe batch.
VISIBLE_CHECK_TIME_BUDGET_S: float = 120.0

_VISIBLE_CHECK_CONTENT_TYPE = "knowledge"


def _titles_for_tumblers(tumblers: list[str]) -> dict[str, str]:
    """Titles for the owner tumblers of findings, in one batched catalog read.
    Best-effort: a catalog that cannot answer leaves the title blank and never
    changes the verdict."""
    if not tumblers:
        return {}
    try:
        from nexus.catalog.factory import make_catalog_reader  # noqa: PLC0415 — command-local import deferred to avoid CLI startup cost (nexus.catalog.factory)

        reader = make_catalog_reader()
        if reader is None:
            return {}
        return {t: e.title for t, e in reader.resolve_many(sorted(set(tumblers))).items() if e.title}
    except Exception as exc:  # noqa: BLE001 — titles are a convenience; the finding must still print
        _log.debug("visible_outside_manifest_titles_unavailable", error=str(exc))
        return {}


def _run_visible_outside_manifest(
    *,
    t3=None,
    row_budget: int = VISIBLE_CHECK_ROW_BUDGET,
    time_budget_s: float = VISIBLE_CHECK_TIME_BUDGET_S,
    clock: Callable[[], float] = time.monotonic,
) -> dict:
    """Canary for a live(c) regression (RDR-192 Step 14, nexus-wbfpw.26).

    For each ``knowledge__*`` collection: page the census route (<= 300 per
    call), keep the ``superseded`` bucket, and ask the normal reader
    (``get(ids=batch)``, no ``include_non_live``) which of those chashes it can
    see. Each census page is probed as it lands, so a stop partway through the
    paging still probes everything the earlier pages listed. Each visible chunk
    is a finding naming collection, owner tumbler, title and chash, and fails
    the check.

    The reader is the ``get`` family only. There is no search probe: querying
    search with a superseded chunk's text needs that text, and the only read of
    a non-live chunk (``include_non_live``) returns ids and metadata, never
    content, by engine design (RDR-192 Step 14, as built).

    Bounds: at most ``row_budget`` superseded chunks are probed and at most
    ``time_budget_s`` seconds are spent, checked between calls (one call can
    run to the 120 s HTTP timeout, so wall time can reach ~240 s). Either
    stops the run with ``truncated=True`` and a reason; the report always
    carries ``checked`` (chunks probed) and ``total`` (superseded chunks
    reported by the collections reached), so a clean result states what it
    covered. ``collections_unreached`` counts collections the run never opened.
    A re-run re-lists from the head of each collection, so a backlog larger
    than a budget is always probed from the same head slice.

    Verdicts, in order:

    * ``not_applicable`` (pass): no ``knowledge__`` collection, or the engine
      has no census route.
    * ``pass`` False: a finding, or any census/open/get error.
    * ``inconclusive`` (pass False, exit 1): the run was cut short before it
      probed a single chunk, so it proved nothing. Not a pass: a gate that
      examined nothing is not green (nexus-moht0).
    * ``vacuous`` (pass True, exit 0): every collection was read, none holds a
      census-superseded chunk, so nothing was probed and this run could not
      have detected a regression. The text carries no PASS word.
    * otherwise a pass; a truncated run that probed something passes with the
      PARTIAL caveat.
    """
    from nexus.db.limits import QUOTAS  # noqa: PLC0415 — command-local import (nexus.db.limits)

    started = clock()
    report: dict = {
        "pass": True, "not_applicable": False, "vacuous": False, "inconclusive": False,
        "reason": "", "checked": 0, "total": 0, "findings": [], "collections": [],
        "collections_total": 0, "collections_unreached": 0, "unrowed_collections": 0,
        "truncated": False, "truncated_reason": "",
        "check_errors": [], "elapsed_s": 0.0,
        "row_budget": row_budget, "time_budget_s": time_budget_s,
    }

    try:
        if t3 is None:
            from nexus.db import make_t3  # noqa: PLC0415 — command-local import (nexus.db)

            t3 = make_t3()
        listing = list(t3.list_collections())
        retired_skipped = RetiredSkips("catalog_doctor_visible_outside_manifest")
        names = sorted({  # a set: the census is by label, so a tombstone sharing a live row's label is the same census
            c["name"] for c in listing
            if c.get("content_type") == _VISIBLE_CHECK_CONTENT_TYPE and c.get("lifecycle_state") != "quarantine"
        })
        # A listing row with no content_type has no catalog row behind it (RDR-229 P2.9): counted, not read as
        # "no knowledge collection here".
        report["unrowed_collections"] = sum(1 for c in listing if not c.get("content_type"))
    except Exception as exc:  # noqa: BLE001 — an unreadable T3 is UNKNOWN, never a pass
        report["pass"] = False
        report["error"] = f"Failed to list T3 collections: {exc}"
        return report

    if not names:
        report["not_applicable"] = True
        report["reason"] = "no knowledge__ collection on this box; nothing to check"
        if report["unrowed_collections"]:
            report["reason"] += (
                f" ({report['unrowed_collections']} collection(s) carry no catalog row and were not examined)"
            )
        return report
    report["collections_total"] = len(names)

    page_limit = QUOTAS.MAX_QUERY_RESULTS  # 300

    def over_time() -> bool:
        return (clock() - started) > time_budget_s

    def stop(reason: str) -> None:
        if not report["truncated"]:
            report["truncated"] = True
            report["truncated_reason"] = reason

    time_reason = f"time budget of {time_budget_s:g}s reached"
    row_reason = f"row budget of {row_budget} reached"

    for index, name in enumerate(names):
        if over_time() or report["checked"] >= row_budget:
            stop(time_reason if over_time() else row_reason)
            report["collections_unreached"] = len(names) - index
            break

        coll_row = {"collection": name, "superseded": 0, "checked": 0}
        owners: dict[str, dict] = {}
        visible_here: list[str] = []
        listed = 0          # superseded chashes the census has listed so far
        superseded_total = 0
        col = None
        errored = False
        offset = 0
        while True:
            # 1. One census page. totals are collection-wide and identical on
            # every page, so a collection with no superseded chunk costs one call.
            try:
                page = t3.manifest_less_census(name, limit=page_limit, offset=offset)
            except RetiredNoSuccessorError:
                retired_skipped.add(name)  # RDR-229 R7: refused by the engine; reported as skipped, not an error
                break
            except Exception as exc:  # noqa: BLE001 — classified here, never a silent skip
                # A 404 means the engine has no census route. Safe to treat as
                # not-applicable only because REQUIRED_ENGINE_VERSION makes the
                # client refuse any engine below the pinned identity: v0.1.133
                # and v0.1.134 carry the route WITHOUT live(c) (live(c) arrives
                # at v0.1.135) and against them every superseded chunk would
                # read visible, but the floor keeps the client off them. The
                # check itself does not know the floor; nothing here goes red if
                # the floor is lowered.
                if getattr(exc, "code", None) == 404:
                    report.update(
                        not_applicable=True, findings=[], checked=0, total=0, collections=[],
                        reason="the connected engine does not carry the manifest-less census route; nothing to check",
                        elapsed_s=round(clock() - started, 3),
                    )
                    return report
                report["check_errors"].append({"collection": name, "error": f"census: {exc}"})
                report["pass"] = False
                errored = True
                break
            if offset == 0:
                superseded_total = int((page.get("totals") or {}).get("superseded", 0))
                report["total"] += superseded_total
                coll_row["superseded"] = superseded_total
                report["collections"].append(coll_row)
            page_chashes = list((page.get("chashes") or {}).get("superseded", []))
            listed += len(page_chashes)
            owners.update(page.get("owners") or {})

            # 2. Probe this page's superseded chashes now, with the normal
            # reader: a plain get(ids=...), filtered by live(c). No
            # include_non_live and no physical read. A page that lands past the
            # time budget is not probed (the stop below records it).
            if page_chashes and not over_time():
                if col is None:
                    try:
                        col = t3.get_or_create_collection(name)
                    except Exception as exc:  # noqa: BLE001 — classified here, never a silent skip
                        report["check_errors"].append({"collection": name, "error": f"open: {exc}"})
                        report["pass"] = False
                        errored = True
                        break
                for start in range(0, len(page_chashes), page_limit):
                    remaining = row_budget - report["checked"]
                    if remaining <= 0:
                        stop(row_reason)
                        break
                    if over_time():
                        stop(time_reason)
                        break
                    batch = page_chashes[start: start + page_limit][:remaining]
                    try:
                        got = col.get(ids=batch, include=["metadatas"], sensitivity="include")
                    except Exception as exc:  # noqa: BLE001 — classified here, never a silent skip
                        report["check_errors"].append({"collection": name, "error": f"get: {exc}"})
                        report["pass"] = False
                        errored = True
                        break
                    asked = set(batch)
                    visible_here.extend(i for i in (got.get("ids") or []) if i in asked)
                    report["checked"] += len(batch)
                    coll_row["checked"] += len(batch)
                if errored:
                    break

            # 3. Next page, unless the collection is done or a budget says stop.
            if (
                superseded_total == 0
                or listed >= superseded_total
                or int(page.get("returned", 0)) < page_limit
            ):
                break
            if report["checked"] >= row_budget:
                stop(row_reason)
                break
            if over_time():
                stop(time_reason)
                break
            offset += page_limit

        if name in retired_skipped.names:
            continue
        if not errored and coll_row["checked"] < superseded_total:
            # Some superseded chunk went unprobed. Name the budget that
            # stopped it if no stop was recorded yet.
            stop(time_reason if over_time() else row_reason)
        for chash in sorted(visible_here):
            owner = owners.get(chash) or {}
            report["findings"].append({
                "collection": name, "chash": chash,
                "tumbler": owner.get("owner_tumbler") or "", "title": "",
            })

    if report["findings"]:
        report["pass"] = False
        titles = _titles_for_tumblers([f["tumbler"] for f in report["findings"] if f["tumbler"]])
        for f in report["findings"]:
            f["title"] = titles.get(f["tumbler"], "")
    elif report["pass"]:
        if report["truncated"] and report["checked"] == 0:
            report["pass"] = False
            report["inconclusive"] = True
        elif not report["truncated"] and report["total"] == 0 and report["checked"] == 0:
            report["vacuous"] = True
    report["elapsed_s"] = round(clock() - started, 3)
    report["retired_skipped"] = retired_skipped.names
    return report


def _print_visible_outside_manifest_text(report: dict) -> None:
    if report.get("error"):
        click.echo(f"visible-outside-manifest: ERROR - {report['error']}")
        return
    _echo_retired_skipped(report)
    if report.get("not_applicable"):
        click.echo(f"visible-outside-manifest: not applicable - {report['reason']}")
        return
    examined = len(report["collections"])
    of_total = (
        f" (of {report['collections_total']} on the box)"
        if report.get("collections_total") and report["collections_total"] != examined else ""
    )
    scope = f"{examined} knowledge__ collections{of_total}"
    if report.get("vacuous"):
        click.echo(
            f"visible-outside-manifest: nothing to probe - no census-superseded chunk in "
            f"{scope}, so this run could not detect a regression "
            f"({report['elapsed_s']}s). It proves something only when the census "
            "superseded bucket is not empty."
        )
        return
    if report.get("inconclusive"):
        status = "INCONCLUSIVE"
    else:
        status = "PASS" if report["pass"] else "FAIL"
    click.echo(
        f"visible-outside-manifest: {status} "
        f"(checked {report['checked']} of {report['total']} census-superseded chunks "
        f"in {scope}, {report['elapsed_s']}s)"
    )
    if report["truncated"]:
        parts = [report["truncated_reason"]]
        unchecked = report["total"] - report["checked"]
        if unchecked > 0:
            parts.append(f"{unchecked} listed superseded chunks unchecked")
        if report["collections_unreached"]:
            parts.append(f"{report['collections_unreached']} collections not examined")
        click.echo(f"  PARTIAL: {'; '.join(parts)}.")
    if report.get("inconclusive"):
        click.echo(
            "  Nothing was probed, so this run proves nothing about live(c) and exits 1. "
            "Re-run; if it stops at the same place the census is the slow part."
        )
    if report["findings"]:
        click.echo(
            f"  VISIBLE superseded chunks ({len(report['findings'])}): live(c) is not "
            "hiding a chunk outside its note's manifest:"
        )
        for f in report["findings"][:50]:
            title = f"  {f['title']!r}" if f.get("title") else ""
            click.echo(
                f"    {f['collection']}  owner={f['tumbler'] or '-'}{title}  chash={f['chash']}"
            )
        click.echo(
            "  A healthy engine returns none of these from search or get. Treat this as a "
            "live(c) regression (or a predicate that drifted from it), not as data loss. "
            "The census and the probe are separate reads, so a chunk re-attached to its "
            "note in between reads as visible: re-run to confirm before acting."
        )
    if report.get("check_errors"):
        click.echo(f"  Collections that could not be checked ({len(report['check_errors'])}):")
        for e in report["check_errors"][:20]:
            click.echo(f"    {e['collection']}  ERROR: {e['error']}")


def register(group: click.Group) -> None:
    """Attach the diagnostics commands to the shared ``catalog`` group."""
    group.add_command(doctor_cmd)


# ── link coverage (nexus-glivh) ──────────────────────────────────────────────
#
# Index-time link generation is scoped to NEWLY registered tumblers
# (indexer.py, `if new_tumblers`), so links accrue only at first registration
# and nothing walks the corpus retroactively. A corpus can therefore sit at
# near-zero link coverage indefinitely while every other doctor check is
# green, which is exactly the state found on the live catalog 2026-08-23:
# code 8.3%, rdr 22.3%, prose 13.3%, knowledge 9.7%, and a median document
# with no links at depth 2. Typed-link traversal (the traverse operator,
# search_graph_hop, follow_links on query()) then walks an empty graph and
# returns nothing rather than failing, which is a silent-wrong-answer class.

#: A content type below this many documents is too small for a coverage
#: percentage to mean anything; a 2-document type at 0% is noise.
MIN_TYPE_DOCS: int = 10

#: There is deliberately NO low-coverage percentage threshold.
#:
#: The first draft of this check warned below 25%, set just above the
#: measured 2026-08-23 baseline. A dry run of every generator over that same
#: corpus then showed the whole corpus-wide pass would create 133 links,
#: taking the catalog 2,680 -> 2,813. So low percentage coverage is the
#: NATURAL state of a filepath-extraction link graph -- most code files are
#: never named by path in any prose document -- and no available remedy moves
#: it. A warning that fires permanently with nothing to do about it is the
#: alarm-fatigue pattern, and it trains people to ignore the row that DOES
#: mean something. Percentages are reported; only the unambiguous case fails.
#:
#: Restore a threshold only alongside a link source that can actually move
#: the number, and set it where that source's measured yield puts it.


def _run_link_coverage() -> dict:
    """Per-content-type link coverage over the whole catalog.

    FAIL is reserved for the unambiguous signal: a content type with at least
    :data:`MIN_TYPE_DOCS` documents and ZERO linked documents. That is not a
    corpus whose documents happen to be unrelated, it is a generator that has
    never run for that type. There is deliberately no low-percentage
    threshold and therefore no WARN channel; see :data:`MIN_TYPE_DOCS` and
    the comment block above it for why a permanent unactionable warning was
    removed rather than tuned.

    Returns ``{"pass": bool, "rows": [...], "failures": [...],
    "totals": {...}}``.
    """
    from nexus.commands import catalog as _cat_cmd  # noqa: PLC0415 — module-routed helper access keeps import acyclic + monkeypatch-visible

    try:
        cat = _cat_cmd._get_catalog()
        raw = cat.coverage_by_content_type("")
    except Exception as exc:  # noqa: BLE001 — an unreadable catalog is UNKNOWN, never a pass
        return {
            "pass": False, "rows": [], "failures": [],
            "totals": {},
            "error": f"{type(exc).__name__}: {exc}",
        }

    if not raw:
        # A sweep that found nothing to check is a failure, not a pass
        # (the vacuous-gate doctrine, nexus-moht0).
        return {
            "pass": False, "rows": [], "failures": [],
            "totals": {},
            "error": "catalog reported no content types; nothing was checked",
        }

    rows, failures = [], []
    tot_docs = tot_linked = 0
    for r in sorted(raw, key=lambda r: r["content_type"] or ""):
        ct = r["content_type"] or "(none)"
        total = int(r["total"])
        linked = int(r["linked"])
        pct = (linked / total * 100) if total else 0.0
        tot_docs += total
        tot_linked += linked
        row = {"content_type": ct, "total": total, "linked": linked, "pct": round(pct, 1)}
        rows.append(row)
        if total >= MIN_TYPE_DOCS and linked == 0:
            failures.append(row)

    return {
        "pass": not failures,
        "rows": rows,
        "failures": failures,
        "totals": {
            "documents": tot_docs,
            "linked": tot_linked,
            "pct": round((tot_linked / tot_docs * 100) if tot_docs else 0.0, 1),
        },
    }


def _print_link_coverage_text(report: dict) -> None:
    click.echo("Link coverage by content type:")
    if report.get("error"):
        click.echo(f"  ✗ {report['error']}")
        return
    for row in report["rows"]:
        mark = " "
        if row in report["failures"]:
            mark = "✗"
        click.echo(
            f"  {mark} {row['content_type']:<12} {row['linked']:>5}/{row['total']:<6} "
            f"= {row['pct']:5.1f}%"
        )
    tot = report["totals"]
    click.echo(f"  total: {tot['linked']}/{tot['documents']} = {tot['pct']}%")
    for row in report["failures"]:
        click.echo(
            f"  ✗ FAIL {row['content_type']}: {row['total']} documents, ZERO links. "
            "No generator has run for this type."
        )
    if report["failures"]:
        click.echo(
            "  Remediate with: nx catalog generate-links --dry-run  "
            "(measure the volume BEFORE writing)"
        )
    click.echo(
        "  Note: a low percentage is NOT flagged. Measured 2026-08-23, the "
        "full generator pass over this corpus yields 133 links, so low "
        "coverage is the natural state here and no available remedy moves it."
    )
