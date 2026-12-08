# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RDR-192 (nexus-wbfpw.41): census and backfill legacy-unmanifested chunks on
every install, and record that it happened.

WHY THIS IS A RUNG. RDR-192 Phase 2 made ``live(c)`` the engine's one liveness
predicate: a chunk with no live manifest owner is invisible to search and get.
Phase 1 censused and backfilled the legacy class (a note stored before
nexus-b6enc, so it has a catalog document but never got a manifest row) by
hand, on the operator tenant only (nexus-wbfpw.6/.7/.32). Every other
install took the engine with the client pin, got ``live(c)`` at once, and was
never censused: its legacy notes went dark, and once the reaper
(nexus-2x9xa, ``reapable(c)``) ships it would MOVE them to quarantine after the
grace window (30 days, then deleted 14 days later). Nothing at upgrade time repaired that.

The upgrade ladder (RDR-185) is the standing mechanism for a data transition
that must converge on every install: ``nx upgrade`` walks it after the
preconditions have brought the engine to the pinned tag, each rung detects,
converges idempotently, and records completion ONLY after a
``verify()`` that read a clean census (RDR-142): each collection's reading was
taken in this session or kept from an earlier one at most 24 hours ago (see THE
CENSUS RESUMES), and the record's detail says how many came from the note and
how old the oldest was. The record lands in the engine's
``nexus.ladder_completions`` (per tenant, no client-side store), which is also
where the engine reaper reads it. Hence a rung, not a doctor row (a doctor
row repairs nothing and leaves no record the reaper can read) and not an
ad-hoc hook (no completion fact, no re-run discipline).

WHAT IT DOES.
  detect  : CHEAP, no census. ``detect()`` runs from ``nx upgrade --auto`` at
            every session start, ``nx upgrade --dry-run``, ``nx doctor`` and
            the root CLI's version-transition callout, so it costs at most
            one ledger read and, when pending, one residual-note read and one
            census-progress-note read.
            Converged only when a completion is on file whose
            ``package_version`` equals the installed version. Otherwise
            pending, and the census belongs to ``converge()``.
  converge: under a cross-process lock, a residual recorded within 24 hours
            at the same package version is not even re-censused. Otherwise
            one census of every non-quarantine collection. A clean census
            completes. An UNCHANGED residual (same per-collection counts and
            package version as the last failed attempt, kept in a T2 note) is
            not retried. Otherwise
            ``backfill_manifest_for_collection(only_gapped=True)`` on each
            collection holding a legacy chunk, re-censusing between passes
            until the count reads zero or a pass makes no progress. The
            backfill never deletes a chunk. A backfill that RAISED is never
            remembered (it is not a residual): the next session start retries.
  verify  : a census over every collection that found zero legacy and zero
            unclassified chunks (each reading taken now or kept from an earlier
            session, at most CENSUS_PROGRESS_MAX_AGE old); the one converge
            just took counts if it is under a minute old, so a clean tenant
            pays for one census, not two. A census that cannot run, or whose answer lacks the bucket
            keys, is unknown, and unknown is not reached (nexus-hdumg); a
            transient outage there defers instead of failing the upgrade.

The completion record carries a census summary in its ``detail``.

THE CENSUS RESUMES (nexus-y67n5). Each collection's census reading is kept in a
T2 note (:mod:`nexus.upgrade_ladder.census_progress`), so a session cut by the
``nx upgrade --auto`` time limit hands its readings to the next one, which reads
only the rest. Readings are at most 24 hours old, are keyed on the listing's
stored chunk count, and are written every 10 readings so a killed session keeps
them; a backfilled collection is dropped and read again. The same note counts,
for ``nx doctor`` (through :meth:`detect`), consecutive sessions the time limit
cut that made no progress, and consecutive sessions whose census failed at the
same collection. Every progress-note call is guarded: a failure there is "no
note", never a failed rung.

A tenant with no collections is converged when the catalog also holds no
manifest rows; an empty listing over a non-empty catalog is a listing failure
and defers.
The engine's reaper gate (``Rdr192BackfillGate``) reads at least as strictly as
this branch (it counts quarantine chunks, which the census skips; no chunk
means no manifest row, because of the manifest's foreign key), so a tenant
that is empty by it passes the gate with no completion record (nexus-wbfpw.73). The gate writes none: this rung stays the one recorder.

WHAT IT DOES NOT DO. It does not touch the ``superseded``, ``dead-owner`` or
``no-owner`` buckets: those are the reaper's input by design, not a backfill
target. It writes no ``.nxexp`` owner and never removes a chunk.

IT DOES NOT MEASURE A TOMBSTONE THAT SHARES ITS LABEL (RDR-229 P4.1 label reuse,
nexus-3ufgc). The census is by label, the engine resolves a label live-first
(else its newest tombstone), and a retired id is refused on every route, so a
retired row that shares its label with a live row, an older tombstone beneath a
newer one, and a tombstone beside an EMPTY live namesake (which the stats
listing omits, so the census lands on the empty live row and reads scope 0) are
all out of reach. The rung does not stall on them and does not read them: it
counts them as ``tombstone_unmeasured`` (in :meth:`CensusReading.summary`, so
in the completion record's detail), and a manifest-less chunk such a row holds
is not part of this attestation. A tombstone-only label (no live row at all) IS
measured, against its newest tombstone. An empty scope over a stored count is a
census failure (the census read another tenant or collection), with ONE
exception: a tombstone holding chunks whose census answers scope 0 is skipped
only when the catalog registry, asked just then and only for that case, holds a
live row of the same label (an empty one, which the stats listing omits). With
no live row registered, or with the registry unreadable, it is still a census
failure and the rung defers.

RESIDUAL. A legacy chunk the backfill cannot heal leaves the census above
zero. The rung DEFERS (it never raises): ``nx upgrade`` keeps running its
remaining steps (plugin lockstep, git hooks, install-mode record, ...), the
walk reports the collections and the remedy, ``nx doctor`` shows the row, NO
completion is recorded, and so, on a tenant with no earlier record, the reaper
stays refused until an operator resolves it. (On a tenant that already holds a
record from an older package version the old record still stands and the gate
is open; the reaper's own in-engine census is what covers that tenant.) It is
retried when the residual or the package version changes, after 24 hours, or on
demand with NX_RDR192_BACKFILL_RETRY=1. See :func:`_remedy` for what actually
heals each class (for most skipped classes no verb does, and the note's text is
hidden, so the user's own copy is needed).

THE REAPER GATE. :func:`rdr192_backfill_complete` and
:func:`require_rdr192_backfill_complete` are the client-side reads of the
completion fact. The engine side is ``Rdr192BackfillGate`` (Java,
``service/src/main/java/dev/nexus/service/db/``), keyed on the same
:data:`RUNG_NAME`; ``tests/upgrade/test_rdr192_manifest_backfill_rung.py``
pins the two literals equal.

THE RECORD IS AN ATTESTATION, NOT PROOF. The engine can compute this census
itself, and new legacy-shaped chunks can appear after a completion (RDR-223:
``store_put`` registers the document before the chunk write, so a client
killed between the two leaves a document-owned, manifest-less chunk). A census
built across sessions is weaker still: a kept reading can be up to 24 hours old
when the walk finishes, and the stored-chunk-count check that retires a kept
reading does not see a catalog-side change that leaves the count alone (a
document registered for a chunk already stored, a manifest row removed). The
gate answers "the client verified a census at package version X, from readings
at most 24 hours old"; the reaper bead
(nexus-2x9xa) must re-check the census in the engine per collection per pass
and treat this record as necessary, not sufficient.

COMPLETION IS PER TENANT AND WRITTEN BY WHOEVER RUNS ``nx upgrade`` AGAINST
THAT TENANT. A cloud tenant that no client has upgraded since this rung
shipped has no record and the gate stays closed: that is the intended
fail-safe, not a gap to paper over.
"""
from __future__ import annotations

import shlex
import contextlib
import hashlib
import json
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import structlog

from nexus.db.rows.registry_rows import by_label, is_tombstone
from nexus.upgrade_ladder.auto_guard import (
    INTERACTIVE_REMEDY,
    managed_service,
    refuses_managed_unattended,
    refuses_unbounded_read,
    unattended_verify_refusal,
)
from nexus.upgrade_ladder.census_progress import (
    CHECKPOINT_EVERY,
    CensusProgress,
    T2NoteStore,
    guarded,
    is_quarantine_entry,
)
from nexus.upgrade_ladder.completion import CompletionRecord
from nexus.upgrade_ladder.deadline import active_deadline, active_expired
from nexus.upgrade_ladder.protocol import (
    CompletionLedger,
    ConvergeOutcome,
    ConvergeResult,
    ProgressReporter,
    RungStatus,
)
from nexus.upgrade_ladder.registry import RUNG_RDR192_MANIFEST_BACKFILL
from nexus.upgrade_ladder.retire_keys_state import swept_pin_reason
from nexus.upgrade_ladder.runner import installed_package_version
from nexus.upgrade_ladder.rungs.rdr192_memo import MEMO_PROJECT, MEMO_TITLE, ResidualMemo, T2ResidualMemo  # noqa: F401 — re-exported: the module's public names

_log = structlog.get_logger(__name__)

#: The ladder rung name. ``Rdr192BackfillGate.RUNG_NAME`` (Java) is the same
#: literal; a test pins the two equal.
RUNG_NAME = RUNG_RDR192_MANIFEST_BACKFILL

#: Backfill passes per converge call. Each pass backfills every collection
#: still holding a legacy chunk and re-censuses; the loop also ends the first
#: time a pass fails to lower the legacy total. The backfill is one
#: document-driven sweep, so one pass heals everything it can; a second pass
#: exists for a collection whose first pass skipped a document a sibling
#: write then unblocked.
DEFAULT_MAX_PASSES = 3

#: The five buckets ``POST /v1/vectors/manifest-less-census`` reports in
#: ``totals`` (``VectorHandler``: "always carries all five bucket keys").
_BUCKETS = ("superseded", "legacy-unmanifested", "dead-owner", "no-owner", "unclassified")

#: T2 note holding per-collection census readings and the time-limit cut count
#: (nexus-y67n5; see :mod:`nexus.upgrade_ladder.census_progress`). The residual-fingerprint memo note is
#: :mod:`nexus.upgrade_ladder.rungs.rdr192_memo`.
PROGRESS_TITLE = f"{RUNG_NAME}.census-progress"

#: Cap on the record ``detail`` (a TEXT column; a summary, not a dump).
_DETAIL_MAX = 600

#: A failed attempt's residual is not even re-censused for this long at the
#: same package version: a stuck tenant would otherwise pay one census request
#: per collection at every session start (nx upgrade --auto).
RESIDUAL_RETRY_AFTER = timedelta(hours=24)

#: ``NX_RDR192_BACKFILL_RETRY=1`` forces an immediate full retry (skips the
#: time gate and the unchanged-residual skip). For an operator who has just
#: re-put a stranded note and does not want to wait for the gate.
RETRY_ENV = "NX_RDR192_BACKFILL_RETRY"

#: verify() reuses the census converge just took, if it is at most this old.
#: That census IS independent evidence (a census read, not the backfill's own
#: return value); reading it a second time only doubled the cost of every
#: clean tenant at every package version.
_VERIFY_REUSE = timedelta(seconds=60)


class CensusUnavailable(RuntimeError):
    """The census could not be taken: engine unreachable, older than the
    census route, or an answer that lacks the positive signal. Distinct from
    a census that ran and found something."""


class CensusDeadlineReached(CensusUnavailable):
    """The ``nx upgrade --auto`` ceiling passed between census calls
    (nexus-dcbof). A census is a read, so stopping loses only the reading; the
    rung defers and the next session's run takes it again. A subclass of
    :class:`CensusUnavailable` so every caller that defers on an unavailable
    census defers on this too."""


class BackfillIncompleteError(RuntimeError):
    """The RDR-192 legacy-unmanifested backfill has not completed on this
    tenant, so the reaper must not run."""


@dataclass(frozen=True)
class CollectionReading:
    """One collection's census totals. The two blocking buckets are required;
    the others feed the record's provenance summary."""

    collection: str
    legacy_unmanifested: int
    unclassified: int
    superseded: int = 0
    dead_owner: int = 0
    no_owner: int = 0
    scope_chunks: int = 0


@dataclass(frozen=True)
class CensusReading:
    """A completed census over the tenant. Having this object at all means
    the listing and every per-collection census SUCCEEDED and carried its
    positive signal; a census that could not run raises
    :class:`CensusUnavailable` instead."""

    collections: tuple[CollectionReading, ...]
    #: Collections the engine refused as quarantine (out of the census by
    #: construction) that the listing had not already marked as such.
    quarantine_skipped: int = 0
    #: Readings served from the progress note instead of a census call
    #: (nexus-y67n5), and the age in seconds of the oldest one.
    from_note: int = 0
    oldest_note_age_s: float | None = None
    #: Tombstones (retired rows) of the listing this census could not measure: one that shares its label with a row the label
    #: resolves to instead, and one the label resolves to an empty live row over (nexus-3ufgc). The census is by label and a retired
    #: id is refused on every route, so no verb of this rung reads them; their chunks are the reaper's own census, not this record's.
    tombstone_unmeasured: int = 0

    @property
    def legacy_total(self) -> int:
        return sum(c.legacy_unmanifested for c in self.collections)

    @property
    def unclassified_total(self) -> int:
        return sum(c.unclassified for c in self.collections)

    @property
    def legacy_collections(self) -> tuple[CollectionReading, ...]:
        return tuple(c for c in self.collections if c.legacy_unmanifested > 0)

    @property
    def clean(self) -> bool:
        return self.legacy_total == 0 and self.unclassified_total == 0

    def describe_residual(self) -> str:
        parts = [
            f"{c.collection}: {c.legacy_unmanifested} legacy-unmanifested"
            for c in self.collections if c.legacy_unmanifested > 0
        ] + [
            f"{c.collection}: {c.unclassified} unclassified"
            for c in self.collections if c.unclassified > 0
        ]
        return "; ".join(parts)

    def fingerprint(self, package_version: str) -> str:
        """Identity of the residual: its per-collection counts and the
        package version. Two attempts with the same fingerprint would run the
        same backfill against the same data."""
        payload = json.dumps(
            {
                "v": package_version,
                "r": sorted(
                    (c.collection, c.legacy_unmanifested, c.unclassified)
                    for c in self.collections
                    if c.legacy_unmanifested or c.unclassified
                ),
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def summary(self) -> str:
        """One line for the completion record's ``detail``, including how many
        readings were kept from earlier sessions and how old the oldest was, so
        the attestation says what it rests on."""
        def total(attr: str) -> int:
            return sum(getattr(c, attr) for c in self.collections)

        text = (
            f"census: collections={len(self.collections)} "
            f"quarantine_skipped={self.quarantine_skipped} "
            f"tombstone_unmeasured={self.tombstone_unmeasured} "
            f"chunks={total('scope_chunks')} "
            f"legacy-unmanifested={self.legacy_total} unclassified={self.unclassified_total} "
            f"superseded={total('superseded')} dead-owner={total('dead_owner')} "
            f"no-owner={total('no_owner')} from_note={self.from_note}"
        )
        if self.from_note and self.oldest_note_age_s is not None:
            text += f" oldest_note_age={self.oldest_note_age_s / 3600:.1f}h"
        return text[:_DETAIL_MAX]


CensusFn = Callable[[], CensusReading]
#: Backfill one collection for real, ``only_gapped``. Returns a
#: :class:`BackfillOutcome`, or a bare chunk count (no skip detail).
BackfillFn = Callable[[str], "BackfillOutcome | int"]
#: The completion record on file for this tenant, or None.
RecordFn = Callable[[], CompletionRecord | None]


#: BackfillResult skip counters worth surfacing, as (field, label). The
#: has_manifest counter is benign (the document is healthy) and omitted.
_SKIP_FIELDS = (
    ("docs_skipped_zero_chunks", "zero_chunks"),
    ("docs_skipped_no_t3", "no_t3_collection"),
    ("docs_skipped_phase3_no_index", "phase3_no_chunk_index"),
    ("docs_skipped_chash_divergent", "chash_divergent"),
    ("docs_skipped_fk_409", "fk_409"),
    ("docs_cross_collection_forward_owner_skipped", "cross_collection_forward_owner"),
    ("docs_reverse_multi_piece_skipped", "reverse_multi_piece"),
    ("docs_skipped_chunk_count_mismatch", "chunk_count_mismatch"),
)


@dataclass(frozen=True)
class BackfillOutcome:
    """What one collection's backfill did: rows written and, per skip class,
    how many documents it left alone (counts, because the backfill reports
    counts; the document ids are in its structlog warnings)."""

    chunks_written: int = 0
    skipped: dict[str, int] = field(default_factory=dict)

    @classmethod
    def from_result(cls, result: Any) -> "BackfillOutcome":
        skipped = {
            label: int(getattr(result, attr, 0) or 0)
            for attr, label in _SKIP_FIELDS
            if getattr(result, attr, 0)
        }
        return cls(chunks_written=int(result.chunks_written), skipped=skipped)


def _describe_skipped(skipped: dict[str, dict[str, int]]) -> str:
    parts = [
        f"{collection}: " + ", ".join(f"{label}={n}" for label, n in sorted(counts.items()))
        for collection, counts in sorted(skipped.items()) if counts
    ]
    return "The backfill skipped documents: " + "; ".join(parts) + "." if parts else ""


def _remedy(reading: CensusReading) -> str:
    """What an operator can actually do about the residual, per class present.

    Measured, not hoped for: ``nx t3 backfill-manifest`` is what this rung
    already ran, so repeating it cannot heal what it skipped (owner registered
    under another collection, no matching chunk, chash divergence, a matched
    chunk count above the registered one, several chunks at one position).
    ``nx catalog reconcile`` rebuilds file-indexed documents from a recorded
    content hash and does not apply to notes. The path RDR-192 Phase 1 used
    for the operator tenant's leftover live notes was a re-put (nexus-wbfpw.7),
    and ``tests/upgrade/test_rdr192_manifest_backfill_substrate.py`` proves it
    heals a stranded note end to end.

    The catch, stated in the text: a stranded note's text is hidden from
    ``nx store get`` and search (``live(c)``), and no ``nx`` verb reads it, so
    a re-put needs the user's own copy of the note."""
    lines: list[str] = []
    if reading.legacy_total:
        example = reading.legacy_collections[0].collection
        lines.append(
            "legacy-unmanifested: the backfill already ran and skipped these documents; "
            "running it again cannot heal them, and no verb does. Their text is hidden "
            "from `nx store get` and search and no `nx` verb reads it, so a fix needs "
            "your own copy of each note. `nx t3 census-manifest-less --collection "
            f"{shlex.quote(example)}` lists each chunk with its owner document's title. To heal one, "
            "re-put your copy under the same title into the collection named there, "
            f"for example `nx store put - --collection {shlex.quote(example)} --title '<title>'`: "
            "the new chunk is manifested under the same document and the old chunk is "
            "left to the reaper. A note you cannot re-put stays hidden."
        )
    if reading.unclassified_total:
        lines.append(
            "unclassified: the census could not place these chunks and no verb heals "
            "them. Send `nx t3 census-manifest-less --collection <collection> --json` "
            "to the maintainers."
        )
    lines.append(
        "`nx upgrade` retries when the residual or the package version changes, or "
        f"after 24 hours; set {RETRY_ENV}=1 to retry now. On a tenant with no prior "
        "completion record the reaper stays refused until the census reads zero."
    )
    return " ".join(lines)


# ── production seams ─────────────────────────────────────────────────────────


class _QuarantineRefusal(Exception):
    """The census route refused a collection as quarantine."""


class _ShadowedTombstone(Exception):
    """The census of a label whose listing row is a tombstone holding chunks answered an empty scope. Either the label resolves to a
    live row the stats listing does not carry (it has a row only for a collection that holds chunks, so an empty live namesake is
    absent) or the label is tombstone-only and the census read the wrong tenant or collection. The registry tells the two apart."""

    def __init__(self, name: str, stored: int) -> None:
        super().__init__(name)
        self.name = name
        self.stored = stored


def _empty_scope_failure(name: str, stored: int) -> CensusUnavailable:
    return CensusUnavailable(
        f"the census scope for {name} is empty while the listing shows {stored} "
        "chunk(s); the census read a different tenant or collection"
    )


def _live_namesake_registered(name: str) -> bool:
    """Whether the catalog registry holds a LIVE row (not a tombstone) labelled *name*. The registry lists a registered row whether or
    not it holds chunks, which the stats listing does not."""
    from nexus.catalog.factory import make_catalog_reader  # noqa: PLC0415 — deferred; keeps cold CLI start cheap

    catalog = make_catalog_reader()
    if catalog is None:
        raise CensusUnavailable(
            f"the census scope for {name} is empty over a tombstone and there is no catalog to tell a live namesake from a fault"
        )
    return any(r.get("name") == name and not is_tombstone(r) for r in catalog.list_collections() if isinstance(r, dict))


def _reading_fields(reading: CollectionReading) -> tuple[int, ...]:
    return (
        reading.legacy_unmanifested, reading.unclassified, reading.superseded,
        reading.dead_owner, reading.no_owner, reading.scope_chunks,
    )


def _reading_from_entry(name: str, entry: dict[str, Any]) -> CollectionReading:
    legacy, unclassified, superseded, dead_owner, no_owner, scope = (int(x) for x in entry["r"])
    return CollectionReading(
        collection=name, legacy_unmanifested=legacy, unclassified=unclassified,
        superseded=superseded, dead_owner=dead_owner, no_owner=no_owner, scope_chunks=scope,
    )


def _listing_stored(row: dict) -> int:
    """The listing's stored chunk count for a collection, or -1 when the row
    carries none the cache can trust (a missing key, a non-integer, a negative
    fallback value). -1 never matches a kept reading."""
    value = row.get("stored_count", row.get("count"))
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else -1


@dataclass
class CensusTally:
    """What one session's census walk and backfill did, for the progress
    note's accounting (nexus-y67n5): a session that kept a new reading or
    backfilled a collection made progress; a census call that failed names the
    collection it failed at."""

    fresh_readings: int = 0
    backfilled: int = 0
    stalled_at: str | None = None

    @property
    def progressed(self) -> bool:
        return self.fresh_readings > 0 or self.backfilled > 0


def _default_census(
    progress: CensusProgress | None = None, version: str = "", tally: CensusTally | None = None
) -> CensusReading:
    """Census every non-quarantine collection via the engine's read-only
    manifest-less-census route. ``limit=1`` because only the collection-wide
    ``totals`` are read, which the route reports identically on every page.

    With *progress* (nexus-y67n5) a collection read within the age bound, at
    this package version, whose stored chunk count in the listing is unchanged,
    is taken from the note instead of asking the engine again. What this call
    reads is written to the note every :data:`CHECKPOINT_EVERY` readings and
    again when the call ends, however it ends (the ``--auto`` time limit, an
    engine failure), so the next session resumes and a killed one loses little.
    *tally* receives the count of new readings and the collection a failed call
    stopped at. Every progress call is guarded."""
    from nexus.db import make_t3  # noqa: PLC0415 — deferred; keeps cold CLI start cheap and breaks an import cycle
    from nexus.db.http_vector_client import VectorServiceError  # noqa: PLC0415 — deferred; same reason
    from nexus.db.service_endpoint import ServiceEndpointUnresolvableError  # noqa: PLC0415 — deferred; same reason

    def reach(call: Callable[[], Any]) -> Any:
        """Run one engine-reaching call. Everything that stops the call from
        completing (an unresolvable endpoint, a malformed config.yml read
        while resolving it, a refused connection, a timeout, an HTTP error)
        means the census could not be taken, which is "unknown" and defers.
        Only this call is wrapped: judging what came back is not, so a bug in
        that stays loud."""
        try:
            return call()
        except CensusUnavailable:
            raise
        except VectorServiceError as exc:
            if exc.code == 404:
                raise CensusUnavailable(
                    "the connected engine predates the manifest-less-census route "
                    "(RDR-192 S2); `nx upgrade` converges the engine to the pinned tag first"
                ) from exc
            if exc.code == 400 and "quarantine" in str(exc).lower():
                # The engine's own refusal (VectorHandler.requireNotQuarantineCollection):
                # a quarantine sibling the listing carried no catalog row for.
                raise _QuarantineRefusal(str(exc)) from exc
            raise CensusUnavailable(f"the census request failed: {exc}") from exc
        except ServiceEndpointUnresolvableError as exc:
            # Say it cleanly: the exception's own text also explains a retired
            # Chroma path, which is noise to anyone reading `nx upgrade`.
            raise CensusUnavailable(
                "the engine could not be reached: no nexus-service endpoint is resolvable; "
                "start it with `nx daemon service start`"
            ) from exc
        except Exception as exc:  # noqa: BLE001 — see the docstring: any failure to reach the engine is "census unavailable"
            raise CensusUnavailable(
                f"the engine could not be reached: {type(exc).__name__}: {exc}"
            ) from exc

    client = reach(make_t3)
    rows = reach(lambda: client.list_collections(strict=True))
    # A row with no name is a listing bug, not an engine fault: it would be dropped by the label grouping below (the old code sent
    # it to the engine and stalled), so it fails here, loud as a KeyError (not "census unavailable", which defers quietly), before
    # any engine call; and a listing of only such rows is never read as an empty tenant.
    for index, listed_row in enumerate(rows):
        if not isinstance(listed_row, dict) or not listed_row.get("name"):
            raise KeyError(f"the collection listing row {index} carries no name: {listed_row!r}")
    # One row per label, the row the label resolves to (its live row, else its newest tombstone): the census asks the engine by
    # label and the engine resolves a label live-first, so a tombstone that shares a live row's label is neither the row the note
    # is keyed by nor a second census of the live collection (RDR-229 P4.1 label reuse, nexus-3ufgc). The other rows of a label are
    # tombstones, unreachable by label and counted in `tombstone_unmeasured`.
    groups = by_label(rows)
    census_rows = [group[0] for group in groups.values()]
    tombstone_unmeasured = sum(len(group) - 1 for group in groups.values())
    cached: dict[str, dict[str, Any]] = {}
    if progress is not None:
        listed = {r["name"]: _listing_stored(r) for r in census_rows}
        cached = guarded("usable", lambda: progress.usable(version, listed), {})
    fresh: dict[str, dict[str, Any]] = {}
    flushed = 0
    from_note = 0
    oldest_age_s: float | None = None
    readings: list[CollectionReading] = []
    quarantine_skipped = 0

    def flush() -> None:
        nonlocal flushed
        flushed = len(fresh)
        guarded("commit", lambda: progress.commit(version, {**cached, **fresh}), None)

    def keep(name: str, stored: int, fields: tuple[int, ...] | None) -> None:
        """Remember one new reading, and write the note every few of them."""
        if stored < 0:
            # The listing could not measure this collection's stored count, so a
            # reading of it can never be served from the note (usable() refuses
            # it). Saving it, or counting it as progress, would make every
            # session on such a listing "progress" and hide STARVED.
            return
        if tally is not None:
            tally.fresh_readings += 1
        if progress is None:
            return
        entry = guarded("entry", lambda: progress.entry(stored=stored, reading=fields), None)
        if entry is None:
            return
        fresh[name] = entry
        if len(fresh) - flushed >= CHECKPOINT_EVERY:
            flush()

    try:
        for row in census_rows:
            # Catalog-authoritative, never a name-prefix parse (RDR-204):
            # quarantine siblings are out of the census by construction.
            if row.get("lifecycle_state") == "quarantine":
                quarantine_skipped += 1
                continue
            name = row["name"]
            hit = cached.get(name)
            if hit is not None:
                # `usable` already vetted the entry; a reading that still cannot
                # be rebuilt is not served, the engine is asked instead.
                is_q = is_quarantine_entry(hit)
                kept = None if is_q else guarded("reading", lambda: _reading_from_entry(name, hit), None)
                if is_q or kept is not None:
                    from_note += 1
                    age = guarded("age", lambda: progress.age(hit), None)
                    if age is not None:
                        oldest_age_s = max(oldest_age_s or 0.0, age.total_seconds())
                    if kept is None:
                        quarantine_skipped += 1
                    else:
                        readings.append(kept)
                    continue
            # nexus-dcbof safe point: between census calls, never inside one. A
            # census call can take up to its HTTP timeout, so this check is what
            # keeps the census from outliving the `--auto` ceiling by a whole pass.
            # A reading served from the note costs no call and needs no check.
            if active_expired():
                raise CensusDeadlineReached(
                    f"the `nx upgrade --auto` time limit passed after {len(readings)} of "
                    f"{len(census_rows)} collection(s) were censused; the census resumes from there on the next `nx upgrade`"
                )
            try:
                page = reach(lambda n=name: client.manifest_less_census(n, limit=1, offset=0))
                reading = _parse_census_page(name, page, row)
            except _QuarantineRefusal:
                quarantine_skipped += 1
                _log.info("rdr192_census_skipped_quarantine", collection=name)
                keep(name, _listing_stored(row), None)
                continue
            except _ShadowedTombstone as shadow:
                # The listing row is a tombstone holding chunks and the census read an empty scope. It is skipped only when the
                # registry shows a LIVE row of that label (an empty one, which the stats listing omits): the label then resolves
                # to that row and the tombstone is out of reach. A tombstone-only label resolves to this very tombstone, so there
                # an empty scope is the wrong-tenant fault, and the registry being unreadable leaves the two indistinguishable.
                # Nothing is kept (a skip is not a reading); the tombstone is counted unmeasured.
                try:
                    has_live_namesake = reach(lambda n=name: _live_namesake_registered(n))
                except CensusUnavailable:
                    if tally is not None:
                        tally.stalled_at = name
                    raise
                if not has_live_namesake:
                    if tally is not None:
                        tally.stalled_at = name
                    raise _empty_scope_failure(name, shadow.stored) from shadow
                tombstone_unmeasured += 1
                _log.info("rdr192_census_skipped_shadowed_tombstone", collection=name)
                continue
            except CensusUnavailable:
                if tally is not None:
                    tally.stalled_at = name
                raise
            readings.append(reading)
            keep(name, _listing_stored(row), _reading_fields(reading))
    finally:
        # Written even when the walk above stopped early: that is the point.
        if progress is not None and len(fresh) > flushed:
            flush()
    if not rows:
        _cross_check_empty_listing()
    return CensusReading(
        collections=tuple(readings), quarantine_skipped=quarantine_skipped,
        from_note=from_note, oldest_note_age_s=oldest_age_s, tombstone_unmeasured=tombstone_unmeasured,
    )


def _parse_census_page(name: str, page: Any, listing_row: dict) -> CollectionReading:
    """Read one census answer, failing CLOSED. The route always returns all
    five bucket keys and ``scope_chunk_total``; an answer without them is not
    a clean census, it is no census (nexus-hdumg: verify asserts the presence
    of a positive signal, never the absence of a negative one)."""
    totals = page.get("totals") if isinstance(page, dict) else None
    scope = page.get("scope_chunk_total") if isinstance(page, dict) else None
    if not isinstance(totals, dict) or scope is None:
        raise CensusUnavailable(
            f"the census answer for {name} carries no totals/scope_chunk_total; "
            "not treating it as clean"
        )
    missing = [b for b in _BUCKETS if b not in totals]
    if missing:
        raise CensusUnavailable(
            f"the census answer for {name} lacks bucket key(s) {', '.join(missing)}; "
            "not treating it as clean"
        )
    scope_chunks = int(scope)
    stored = int(listing_row.get("stored_count", listing_row.get("count", 0)) or 0)
    if stored > 0 and scope_chunks == 0:
        if is_tombstone(listing_row):
            # Maybe not a fault: the engine resolves a label live-first and the stats listing omits an empty live row, so a
            # tombstone holding chunks beside an empty live namesake reads as an empty scope. The caller asks the registry for a
            # live row of the label and raises the failure below when there is none. A live row's empty scope raises here.
            raise _ShadowedTombstone(name, stored)
        raise _empty_scope_failure(name, stored)
    return CollectionReading(
        collection=name,
        legacy_unmanifested=int(totals["legacy-unmanifested"]),
        unclassified=int(totals["unclassified"]),
        superseded=int(totals["superseded"]),
        dead_owner=int(totals["dead-owner"]),
        no_owner=int(totals["no-owner"]),
        scope_chunks=scope_chunks,
    )


def _cross_check_empty_listing() -> None:
    """An empty collection listing is only 'nothing to census' if the catalog
    agrees. The catalog's live-document manifest row count is positive proof
    that chunks exist (the manifest FK requires the chunk row), so a positive
    count over an empty listing is a listing failure, not a clean tenant."""
    from nexus.catalog.factory import make_catalog_reader  # noqa: PLC0415 — deferred; keeps cold CLI start cheap

    try:
        catalog = make_catalog_reader()
        stats = catalog.stats() if catalog is not None else {}
        manifest_rows = int((stats or {}).get("chunk_count", 0) or 0)
    except Exception as exc:  # noqa: BLE001 — cannot cross-check => cannot call the tenant empty
        raise CensusUnavailable(
            f"the collection listing is empty and the catalog could not confirm it: {exc}"
        ) from exc
    if manifest_rows > 0:
        raise CensusUnavailable(
            f"the collection listing is empty but the catalog holds {manifest_rows} manifest "
            "row(s); refusing to call the tenant empty"
        )


def _default_backfill(collection: str) -> BackfillOutcome:
    """The same call ``nx t3 backfill-manifest -c <collection> --no-dry-run
    --only-gapped`` makes. Returns rows written and the per-class skip counts."""
    from nexus.catalog.factory import make_catalog_reader  # noqa: PLC0415 — deferred; keeps cold CLI start cheap
    from nexus.catalog.manifest_backfill import backfill_manifest_for_collection  # noqa: PLC0415 — deferred; same reason
    from nexus.db import make_t3  # noqa: PLC0415 — deferred; same reason

    catalog = make_catalog_reader()
    if catalog is None:
        # No catalog means no document to own a chunk: nothing is
        # backfillable, and the census still reads what it reads.
        return BackfillOutcome()
    result = backfill_manifest_for_collection(
        catalog, make_t3(), collection, dry_run=False, only_gapped=True,
    )
    return BackfillOutcome.from_result(result)


def _default_record() -> CompletionRecord | None:
    """This tenant's completion record for the rung, from the engine's
    ledger. Raises when the ledger cannot be read (the caller decides)."""
    from nexus.upgrade_ladder.http_store import HttpLadderStore  # noqa: PLC0415 — deferred; keeps cold CLI start cheap

    with HttpLadderStore() as store:
        return store.completions().get(RUNG_NAME)


@contextlib.contextmanager
def _cross_process_lock() -> Iterator[bool]:
    """Non-blocking exclusive lock so concurrent session starts do not stack
    backfills. Yields False when another process holds it. The repo's shared
    primitive (:mod:`nexus._locking`) on a ``<name>.lock`` file beside the
    other config-dir locks; a holder that dies releases it with its fd."""
    from nexus._locking import lock_fd, unlock_fd  # noqa: PLC0415 — deferred; keeps cold CLI start cheap
    import nexus.config as _config  # noqa: PLC0415 — deferred; same reason. Module attribute, never a by-value import (nexus-78blw)

    directory = _config.nexus_config_dir()
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(directory / "rdr192_manifest_backfill.lock"), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            lock_fd(fd, blocking=False)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            unlock_fd(fd)
    finally:
        os.close(fd)


# ── the rung ─────────────────────────────────────────────────────────────────


@dataclass
class Rdr192ManifestBackfillRung:
    """The ladder rung. Every collaborator is constructor injected; the
    defaults call the engine."""

    #: ``None`` runs the engine census with :attr:`progress` (resumable).
    census_fn: CensusFn | None = None
    backfill_fn: BackfillFn = _default_backfill
    #: The completion record on file (default: the engine's ledger).
    record_fn: RecordFn = _default_record
    installed_version_fn: Callable[[], str] = installed_package_version
    memo: ResidualMemo = field(default_factory=T2ResidualMemo)
    #: Per-collection census readings and the no-progress cut and stall counts,
    #: kept across sessions (nexus-y67n5). ``None`` resolves at use (see
    #: :meth:`_progress`) to the T2-backed default, or a disabled one when the
    #: *memo* is not the T2 one (so no test reaches a real engine through the
    #: default, whenever it sets the memo).
    progress: CensusProgress | None = None
    lock_factory: Callable[[], contextlib.AbstractContextManager[bool]] = _cross_process_lock
    #: Is the engine a managed service? (nexus-75w5d: the unattended-run refusal in :meth:`converge`.)
    managed_fn: Callable[[], bool] = managed_service
    #: The retire-keys sweep's completion record (RDR-236 pin, :func:`swept_pin_reason`); ``None``: the ledger's.
    sweep_record_fn: RecordFn | None = None
    now_fn: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731 — a dataclass default seam, not a def
    max_passes: int = DEFAULT_MAX_PASSES
    name: str = RUNG_NAME
    _errors: dict[str, str] = field(default_factory=dict, init=False, repr=False)
    _skipped: dict[str, dict[str, int]] = field(default_factory=dict, init=False, repr=False)
    _verify_detail: str = field(default="", init=False, repr=False)
    _verify_deferred: bool = field(default=False, init=False, repr=False)
    _record_detail: str = field(default="", init=False, repr=False)
    _last_clean: tuple[CensusReading, datetime] | None = field(default=None, init=False, repr=False)
    _cut_at: str | None = field(default=None, init=False, repr=False)
    _tally: CensusTally = field(default_factory=CensusTally, init=False, repr=False)

    def _progress(self) -> CensusProgress:
        """The progress note in force NOW: the injected one, else the T2-backed
        default when the memo is the T2 one, else a disabled one. Decided at
        each use, not at construction, so setting :attr:`memo` afterwards
        cannot leave a live T2 note behind."""
        if self.progress is not None:
            return self.progress
        store = T2NoteStore(PROGRESS_TITLE) if isinstance(self.memo, T2ResidualMemo) else None
        return CensusProgress(store, now_fn=self.now_fn)

    def _census(self) -> CensusReading:
        """The census: the injected one, else the engine's, resuming from (and
        adding to) the progress note."""
        if self.census_fn is not None:
            return self.census_fn()
        return _default_census(self._progress(), self.installed_version_fn(), self._tally)

    def _forget_backfilled(self, collection: str) -> None:
        """A backfilled collection changed, so its cached reading is stale."""
        if self.census_fn is None:
            progress = self._progress()
            guarded(
                "invalidate", lambda: progress.invalidate(self.installed_version_fn(), collection), None
            )

    def _end_session(self) -> None:
        """Fold this converge into the progress note's counters (guarded)."""
        progress, tally = self._progress(), self._tally
        guarded(
            "end_session",
            lambda: progress.end_session(
                self.installed_version_fn(), cut_at=self._cut_at,
                stalled_at=tally.stalled_at, progressed=tally.progressed,
            ),
            None,
        )

    def _sweep_pin(self) -> str | None:
        """Why this rung does not run: the retire-keys sweep completed on the install (nexus-6pfgb.43). ``None`` otherwise."""
        return swept_pin_reason(self.sweep_record_fn, ledger_default=self.record_fn is _default_record)

    # ── detect ───────────────────────────────────────────────────────────────

    def detect(self) -> RungStatus:
        """No census. Converged iff the completion on file was written at the
        installed package version; otherwise pending, and ``converge()`` takes
        the census.

        Cheap on purpose: this runs at every session start (``nx upgrade
        --auto``), from ``--dry-run`` and ``nx doctor``, and from the root
        CLI's version-transition callout. A completion is only ever written
        after a census read zero (``verify()``). Re-deriving when the package
        version changes decides WHEN this client looks again; it does not
        bound the record's authority (the engine gate ignores
        ``package_version`` and there is no revoke route), which is why the
        reaper must run its own census in the engine. An operator can
        re-derive on demand with ``nx t3 census-manifest-less --all
        --require-zero legacy-unmanifested``. An unreadable ledger is not a
        record."""
        version = self.installed_version_fn()
        record: CompletionRecord | None = None
        ledger_error = ""
        try:
            record = self.record_fn()
        except Exception as exc:  # noqa: BLE001 — an unreadable ledger is 'not recorded', reported as such
            ledger_error = f" (the completion ledger could not be read: {exc})"
        if record is not None and record.package_version == version:
            return RungStatus(applicable=True, converged=True)
        if (pinned := self._sweep_pin()) is not None:
            return RungStatus(applicable=False, converged=False, pending_detail=pinned)
        if refuses_managed_unattended(self.managed_fn):
            # converge() refuses this run anyway (nexus-75w5d). Said here, as the sibling data rungs do, the walk
            # skips the rung with no deferral warning and `nx doctor` lists it once as not checked; refused only
            # in converge, it logged a warning at every unattended session start after each version bump. The runner
            # still holds this rung's hard-edge dependents (RungRun.declined). On a local engine an unattended run is
            # not refused: it censuses and backfills within the `--auto` time limit, resuming from its progress note.
            if record is not None:
                held = (
                    f"the completion recorded at package version {record.package_version} stands (the engine's "
                    "gate reads a record at any version)"
                )
            elif ledger_error:
                held = ledger_error.strip().removeprefix("(").removesuffix(")")  # "the completion ledger could not be read: ..."
            else:
                held = "no completion is recorded, so the engine's reaper stays refused"
            note = guarded("residual_note", self.memo.load, None)
            if note and note.get("detail"):
                held += f", and the last attempt ({note.get('at', '?')}) left a residual: {note['detail']}"
            reason = (
                f"{held}; unattended `nx upgrade` does not census a managed service's collections "
                f"(one engine scan each); {INTERACTIVE_REMEDY}"
            )
            return RungStatus(applicable=False, converged=False, pending_detail=reason)

        if record is not None:
            state = (
                f"completion recorded at package version {record.package_version}, "
                f"installed {version}; the census re-runs on `nx upgrade`"
            )
        else:
            state = f"no completion recorded; the census runs on `nx upgrade`{ledger_error}"
        note = self.memo.load()
        if note and note.get("detail"):
            state += f". Last attempt {note.get('at', '?')} left a residual: {note['detail']}"
        progress = self._progress()
        starved = guarded("describe", lambda: progress.describe(version), "")
        if starved:
            state += f". {starved}"
        return RungStatus(applicable=True, converged=False, pending_detail=state)

    # ── converge ─────────────────────────────────────────────────────────────

    def converge(self, report: ProgressReporter) -> ConvergeResult:
        self._errors.clear()
        self._skipped.clear()
        self._last_clean = None
        self._cut_at = None
        self._tally = CensusTally()
        if (pinned := self._sweep_pin()) is not None:
            return ConvergeResult(ConvergeOutcome.DEFERRED, detail=pinned)
        if refuses_unbounded_read(self.managed_fn):
            # nexus-75w5d: the census is one engine statement per collection, a per-chunk anti-join
            # whose cost grows with the collection (112 to 152 s on one 80,000-chunk collection, with no
            # statement timeout on the route), and the completion record is keyed by package version, so
            # every box of a tenant re-derives it after each version bump until one box records it. On a
            # managed service nobody runs that unattended: no census call, no lock, no backfill. The
            # engine gate ignores the record's version (see detect()), so a record from an older version
            # keeps the reaper answered; an interactive `nx upgrade` writes the current one.
            reason = (
                "unattended `nx upgrade` does not census a managed service's collections "
                f"(one engine scan each); {INTERACTIVE_REMEDY}"
            )
            _log.info("rdr192_backfill_rung_skipped", reason=reason)
            return ConvergeResult(ConvergeOutcome.DEFERRED, detail=reason)
        try:
            with self.lock_factory() as acquired:
                if not acquired:
                    return ConvergeResult(
                        ConvergeOutcome.DEFERRED,
                        detail="another nx process is running the RDR-192 backfill; retried on the next `nx upgrade`",
                    )
                try:
                    result = self._converge_locked(report)
                except CensusDeadlineReached as exc:
                    self._log_deadline_reached("during the census")
                    self._cut_at = "during the census"
                    result = ConvergeResult(ConvergeOutcome.DEFERRED, detail=str(exc))
                except CensusUnavailable as exc:
                    if self._tally.stalled_at is None:
                        # The engine was unreachable or lacks the route, not a
                        # collection that fails: nothing to count, counters stand.
                        return ConvergeResult(ConvergeOutcome.DEFERRED, detail=str(exc))
                    result = ConvergeResult(ConvergeOutcome.DEFERRED, detail=str(exc))
                self._end_session()
                return result
        except OSError as exc:
            # An unwritable config dir cannot take the lock. A rung that cannot
            # run defers; it must not fail `nx upgrade` and skip its later steps.
            _log.warning("rdr192_backfill_lock_unavailable", error=str(exc))
            return ConvergeResult(
                ConvergeOutcome.DEFERRED,
                detail=f"the RDR-192 backfill could not take its lock ({type(exc).__name__}: {exc}); "
                "retried on the next `nx upgrade`",
            )

    def _residual_age(self, note: dict[str, Any]) -> timedelta | None:
        try:
            return self.now_fn() - datetime.fromisoformat(str(note["at"]))
        except (KeyError, ValueError, TypeError):
            return None

    def _converge_locked(self, report: ProgressReporter) -> ConvergeResult:
        version = self.installed_version_fn()
        force = os.environ.get(RETRY_ENV) == "1"
        note = self.memo.load()

        # A stuck tenant must not pay a census per collection at every session
        # start: within the gate, at the same package version, do not even look.
        if note and not force and note.get("version") == version:
            age = self._residual_age(note)
            if age is not None and age < RESIDUAL_RETRY_AFTER:
                detail = (
                    f"residual recorded {note.get('at')}; not re-examined before "
                    f"{RESIDUAL_RETRY_AFTER} have passed or the package version changes "
                    f"({RETRY_ENV}=1 retries now): {note.get('detail', '')}"
                )
                _log.warning("rdr192_backfill_residual_gated", detail=detail)
                return ConvergeResult(ConvergeOutcome.DEFERRED, detail=detail)

        if active_expired():
            return self._deadline_deferral("before the census")
        reading = self._census()
        if reading.clean:
            return self._completed(reading)

        if note and not force and note.get("fingerprint") == reading.fingerprint(version):
            # Same residual after the gate: renew the timestamp so the next
            # census is another gate away, and do not repeat the backfill.
            self.memo.save({**note, "at": self.now_fn().isoformat(timespec="seconds"), "version": version})
            detail = (
                f"unchanged since the last attempt ({note.get('at', '?')}), not retried: "
                f"{note.get('detail', reading.describe_residual())}"
            )
            _log.warning("rdr192_backfill_residual_unchanged", detail=detail)
            return ConvergeResult(ConvergeOutcome.DEFERRED, detail=detail)

        for pass_number in range(1, self.max_passes + 1):
            targets = reading.legacy_collections
            if not targets:
                break
            for target in targets:
                # nexus-dcbof safe point: between collections. A collection's
                # backfill is either finished or not started, and what it wrote
                # is in the database, so the next run's census no longer lists it.
                if active_expired():
                    return self._deadline_deferral(
                        f"in pass {pass_number} before backfilling {target.collection}"
                    )
                try:
                    outcome = self.backfill_fn(target.collection)
                except Exception as exc:  # noqa: BLE001 — one collection's failure must not stop the rest; the next census names what remains
                    self._forget_backfilled(target.collection)
                    self._errors[target.collection] = f"{type(exc).__name__}: {exc}"
                    _log.warning(
                        "rdr192_backfill_collection_failed",
                        collection=target.collection, error=str(exc),
                    )
                    continue
                self._forget_backfilled(target.collection)
                self._tally.backfilled += 1
                if not isinstance(outcome, BackfillOutcome):
                    outcome = BackfillOutcome(chunks_written=int(outcome or 0))
                self._skipped[target.collection] = dict(outcome.skipped)
                report.emit(
                    "rdr192_backfill_collection_done",
                    collection=target.collection, pass_number=pass_number,
                    legacy_before=target.legacy_unmanifested,
                    manifest_rows_written=outcome.chunks_written,
                    skipped=outcome.skipped,
                )
            if active_expired():
                return self._deadline_deferral(f"after pass {pass_number}")
            after = self._census()
            progressed = after.legacy_total < reading.legacy_total
            reading = after
            if not progressed:
                break  # the residual is not this rung's to heal

        if reading.clean:
            return self._completed(reading)

        skipped = _describe_skipped(self._skipped)
        residual = (
            f"{reading.legacy_total} legacy-unmanifested and {reading.unclassified_total} "
            f"unclassified chunk(s) remain ({reading.describe_residual()})."
        )
        if self._errors:
            # A backfill that RAISED is not an unhealable residual: a transient
            # 503 or timeout must not be remembered, or the healable chunk stays
            # hidden until the next package version. Nothing is saved; the next
            # session start retries.
            errors = "".join(
                f" Backfill error in {name}: {err}." for name, err in sorted(self._errors.items())
            )
            detail = (
                f"{residual}{errors} A backfill error is usually transient; nothing is "
                f"remembered, so the next `nx upgrade` retries. {skipped}"
            ).strip()
            _log.warning("rdr192_backfill_errored", detail=detail)
            return ConvergeResult(ConvergeOutcome.DEFERRED, detail=detail)

        detail = f"{residual} {skipped} {_remedy(reading)}".replace("  ", " ")
        self.memo.save({
            "fingerprint": reading.fingerprint(version),
            "version": version,
            "at": self.now_fn().isoformat(timespec="seconds"),
            "detail": detail[:_DETAIL_MAX * 3],
        })
        _log.warning("rdr192_backfill_residual", detail=detail)
        return ConvergeResult(ConvergeOutcome.DEFERRED, detail=detail)

    def _deadline_deferral(self, where: str) -> ConvergeResult:
        """The `nx upgrade --auto` ceiling passed at a safe point (nexus-dcbof).
        Non-fatal and nothing is remembered: backfill progress is already in the
        database, and the next session's census starts from it."""
        detail = (
            f"the `nx upgrade --auto` time limit passed {where}; "
            "the next `nx upgrade` continues from what is already backfilled and censused"
        )
        self._log_deadline_reached(where)
        self._cut_at = where
        return ConvergeResult(ConvergeOutcome.DEFERRED, detail=detail)

    @staticmethod
    def _log_deadline_reached(where: str) -> None:
        """One event for every cut, census or backfill: where it stopped and
        how long the run had been going (nexus-dcbof)."""
        deadline = active_deadline()
        _log.warning(
            "rdr192_backfill_deadline_reached",
            where=where,
            elapsed_s=None if deadline is None else round(deadline.elapsed(), 1),
        )

    def _completed(self, reading: CensusReading) -> ConvergeResult:
        self.memo.clear()
        guarded("clear", self._progress().clear, None)
        self._last_clean = (reading, self.now_fn())
        return ConvergeResult(ConvergeOutcome.COMPLETED)

    # ── verify ───────────────────────────────────────────────────────────────

    def verify(self) -> bool:
        """A census over every collection that found nothing to backfill (each
        reading taken now or kept from an earlier session, at most
        :data:`~nexus.upgrade_ladder.census_progress.CENSUS_PROGRESS_MAX_AGE` old).

        Reuses the clean census ``converge`` took moments ago instead of
        taking the same census again (it is a census read, independent of the
        backfill's own return values, and a clean tenant otherwise paid it
        twice per package version). Anything older than
        :data:`_VERIFY_REUSE`, and any second call, reads afresh.

        Unknown is not reached, and it is not a failure either: a census that
        cannot run returns False with the reason and marks the verdict as a
        deferral (:meth:`verify_deferred`), so a transient outage does not
        abort the rest of `nx upgrade`. Only a real non-zero residual is a
        plain refusal."""
        self._verify_deferred = False
        if refuses_unbounded_read(self.managed_fn):
            # converge() refuses the census unattended against a managed service, so verify() is reached
            # there only after detect() answered converged from the record while the walk's own ledger did
            # not hold it: not a reason to run the census (one engine scan per collection) that converge declined.
            self._verify_deferred = True
            self._verify_detail = unattended_verify_refusal("every collection's chunks")
            return False
        reading: CensusReading | None = None
        if self._last_clean is not None:
            cached, taken = self._last_clean
            self._last_clean = None
            if self.now_fn() - taken <= _VERIFY_REUSE:
                reading = cached
        if reading is None:
            try:
                reading = self._census()
            except CensusUnavailable as exc:
                self._verify_deferred = True
                self._verify_detail = (
                    f"the RDR-192 census could not run, so completion is not "
                    f"recorded; retried on the next `nx upgrade`: {exc}"
                )
                return False
        if reading.clean:
            self._verify_detail = ""
            self._record_detail = reading.summary()
            return True
        self._verify_detail = (
            f"{reading.legacy_total} legacy-unmanifested and "
            f"{reading.unclassified_total} unclassified chunk(s) remain "
            f"({reading.describe_residual()}). {_remedy(reading)}"
        )
        return False

    def verify_deferred(self) -> bool:
        """True when the last ``verify()`` refused only because the census
        could not run (the runner reports DEFERRED, not VERIFY_FAILED)."""
        return self._verify_deferred

    def verify_detail(self) -> str:
        return self._verify_detail

    def record_detail(self) -> str:
        """The census summary the passing verify() read, for the durable
        record (the runner stores it in ``ladder_completions.detail``)."""
        return self._record_detail


# ── the reaper's gate (client side) ──────────────────────────────────────────


def rdr192_backfill_complete(ledger: CompletionLedger | None = None) -> bool:
    """True when this tenant has a verified completion record for the RDR-192
    backfill rung. A ledger that cannot be read answers False: the reaper
    fails closed, never open. ``ledger`` defaults to the engine-backed
    ``HttpLadderStore`` for the current tenant."""
    try:
        return RUNG_NAME in _verified_rungs(ledger)
    except Exception as exc:  # noqa: BLE001 — a gate that cannot read its fact is closed
        _log.warning("rdr192_backfill_gate_unreadable", error=str(exc))
        return False


def require_rdr192_backfill_complete(ledger: CompletionLedger | None = None) -> None:
    """Raise :class:`BackfillIncompleteError` unless the backfill completed on
    this tenant. The call every client-driven destructive path for
    manifest-less chunks makes before it deletes one."""
    try:
        verified = _verified_rungs(ledger)
    except Exception as exc:  # noqa: BLE001 — fail closed, and say why
        raise BackfillIncompleteError(
            f"cannot confirm the RDR-192 manifest backfill completed on this tenant "
            f"(reading the completion ledger failed: {exc}); refusing to reap manifest-less chunks."
        ) from exc
    if RUNG_NAME not in verified:
        raise BackfillIncompleteError(
            f"the RDR-192 manifest backfill has not completed on this tenant "
            f"(no verified '{RUNG_NAME}' completion); refusing to reap manifest-less chunks. "
            f"Run `nx upgrade` to census and backfill legacy-unmanifested chunks first."
        )


def _verified_rungs(ledger: CompletionLedger | None) -> frozenset[str]:
    if ledger is not None:
        return ledger.verified_rungs()
    from nexus.upgrade_ladder.http_store import HttpLadderStore  # noqa: PLC0415 — deferred; keeps cold CLI start cheap

    with HttpLadderStore() as store:
        return store.verified_rungs()
