# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Probes 3a + 3b — ``nx doctor --check-search``.

RDR-087 Phase 3. Two probes running back-to-back under one CLI flag:

**Probe 3a — name resolution** (Phase 3.2, nexus-yi4b.3.2). Walks the
``NAME_CANARIES`` fixture through three name-resolution surfaces
(``resolve_corpus``, ``rdr_resolve``, ``resolve_span``). Outcomes per
dispatch:

- ``matched`` — surface returned a positive result.
- ``empty``   — surface completed cleanly but found nothing.
- ``error``   — surface raised an unexpected exception. Regression.

**Probe 3b — retrieval quality** (Phase 3.3, nexus-yi4b.3.3). One
``search_cross_corpus`` call per registered collection with a canned
query; classifies each as:

- ``matched``        — kept>0 (rows the collection contributed to the
  engine's candidate pool), or raw>0 with nothing dropped by the threshold
  (a pool-limit cut alone is not a threshold problem). Healthy.
- ``empty``          — raw==0 AND kept==0. Empty or corrupt.
- ``threshold_drop`` — kept==0 with dropped>0: the collection's nearest real
  neighbours fall past its threshold (nexus-rc45 class, silent
  threshold-drop). A WARNING, not an exit-2 failure; see below.
- ``model_drift``    — a row-consistency check: the registered
  ``embedding_model`` is none of the models the same catalog row's
  ``content_type`` allows on this install: the one this install embeds with
  (:func:`corpus.resolve_read_embedding_model`: bge-768 in local mode, Voyage
  on the voyage profile and in cloud mode) or the other family's model for
  that content type (the Voyage canonical, or the local bge token), because
  RDR-210 lets bge and Voyage collections coexist and an existing collection
  keeps its profile. A wrong model in either family (voyage-code-3 on a docs
  row) is drift. The label is consulted only for a collection whose row has no
  content type; a collection that names none either (a ``c<id>``) is
  *unjudged*: counted and reported, never drift, and when every examined
  collection is unjudged the model check did not run, which exits 2. It does
  not compare the label's model token: once the one-row rename is live (8.5.6
  and later, after the engine's restart), a rename changes only the label
  (RDR-229), so a label's model token is not authority. Regression.
- ``error``          — unexpected exception during search or
  metadata lookup.

The CLI exits ``2`` when either probe produced any ``error`` /
``model_drift`` outcome, or when collections were examined and none could be
judged for model drift, ``0`` otherwise. A ``threshold_drop`` WARNS
(Sam, 2026-09-28, nexus-dhvzx): its row names the nearest real-neighbour
distance, the threshold, and the sample the verdict rests on, so a reader
can judge it.
``--json`` emits a parseable payload covering both probes.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import click

from nexus.collection_errors import RetiredNoSuccessorError
from nexus.db.engine_errors.retired_rows import RetiredSkips

_CHASH_SHAPE = re.compile(r"chash:[0-9a-f]{64}(:\d+-\d+)?")


# Retrieval-quality outcomes that signal a regression (exit 2). A
# threshold_drop warns instead: it rests on one sampled chunk and is often
# borderline (0.655 against 0.65 on the live tenant), so it is shown with
# its evidence and left to the reader (Sam, 2026-09-28, nexus-dhvzx).
_FAIL_OUTCOMES = {"error", "model_drift"}


@dataclass(frozen=True)
class ProbeResult:
    name: str
    surface: str
    outcome: str  # matched | empty | error | threshold_drop | model_drift | retired_skipped
    error: str | None = None
    shape_note: str = ""
    # Probe 3b-specific context (None on probe 3a rows).
    raw_count: int | None = None
    kept_count: int | None = None
    expected_model: str | None = None
    actual_model: str | None = None
    # threshold_drop evidence (nexus-dhvzx): the nearest dropped (real)
    # neighbour's distance, the collection's threshold, and how many probe
    # chunks the verdict rests on (0 = the canned query was used).
    nearest_distance: float | None = None
    threshold: float | None = None
    probe_chunks: int | None = None
    # Whether the model check had an expected model to compare (False: the collection is unjudged, GH #1702).
    # None on a row that is not a probed collection (probe 3a, an enumeration error, a retired skip).
    model_judged: bool | None = None


def _retired_result(col: str, expected: str = "", actual: str = "") -> "ProbeResult":
    """The result for a collection the engine refuses to read: it is retired and has no live successor (RDR-229 R7).
    Skipped and shown, never an error and never a failure."""
    return ProbeResult(
        name=col, surface="retrieval_quality", outcome="retired_skipped",
        error="retired with no live successor; not probed",
        expected_model=expected or None, actual_model=actual or None,
    )


# ── Surface runners (probe 3a, production-wired) ────────────────────────────


def _default_rdr_dir() -> Path:
    """Locate ``docs/rdr/`` relative to the nearest repo root."""
    cwd = Path.cwd()
    for base in (cwd, *cwd.parents):
        candidate = base / "docs" / "rdr"
        if candidate.is_dir():
            return candidate
    return cwd / "docs" / "rdr"


def _corpus_runner(name: str, all_collections: list[str]) -> list[str]:
    from nexus.corpus import resolve_corpus  # noqa: PLC0415 — deferred import; diagnostic dep only needed in this probe

    return resolve_corpus(name, all_collections)


def _rdr_runner(name: str) -> str:
    from nexus.doc.resolvers import RdrResolver  # noqa: PLC0415 — deferred import; diagnostic dep only needed in this probe

    return RdrResolver(_default_rdr_dir()).resolve(name, field=None, filters={})


def _span_runner(name: str) -> bool:
    return bool(_CHASH_SHAPE.fullmatch(name))


def _load_canaries():
    from nexus.name_canaries import NAME_CANARIES  # noqa: PLC0415 — deferred import; diagnostic dep only needed in this probe

    return NAME_CANARIES


# ── Collection + metadata enumerators (probe 3b, production-wired) ──────────


def _make_t3():
    from nexus.db import make_t3  # noqa: PLC0415 — deferred import; diagnostic dep only needed in this probe

    return make_t3()


def _list_collections() -> list[dict[str, Any]]:
    """Every registered T3 collection's listing row, from one listing call: the names to probe and the catalog
    attributes (``content_type``) the expected model comes from."""
    t3 = _make_t3()
    return [r for r in t3.list_collections() if isinstance(r, dict)]


#: A row that spells a quarantine twin's content type with the lead (``quarantine-docs``) means its origin's. An exact
#: table, not a prefix strip: the collection-name parse census counts a strip as a parse site.
_QUARANTINE_ORIGIN_TYPE: dict[str, str] = {
    "quarantine-code": "code", "quarantine-docs": "docs", "quarantine-rdr": "rdr", "quarantine-knowledge": "knowledge",
}


def _canonical_type(content_type: str | None) -> str:
    """*content_type* as one of the canonical four (a quarantine twin's lead means its origin's), ``""`` for any other."""
    from nexus.corpus import CONTENT_TYPES  # noqa: PLC0415 — deferred import; diagnostic dep only needed in this probe

    origin = _QUARANTINE_ORIGIN_TYPE.get(content_type or "", content_type or "")
    return origin if origin in CONTENT_TYPES else ""


def _label_content_type(col: str) -> str:
    """The canonical content type *col*'s label names, ``""`` for a label that names none (an engine-minted ``c<id>``)."""
    from nexus.corpus import candidate_content_type  # noqa: PLC0415 — deferred import; diagnostic dep only needed in this probe

    return _canonical_type(candidate_content_type(col))


def _content_type_for_rows(rows: list[dict[str, Any]]) -> Callable[[str], str]:
    """The canonical content type of a collection: its catalog row's, else its label's, else ``""``.

    A row that carries no content type, or one outside the canonical four (a fixture or legacy row), is judged by its
    label; a label that names no content type either gives ``""``, which the probe reads as no basis to judge.
    """
    # RDR-229 P4.1 A8: a label reads its live row's content type, never a tombstone's that shares it
    from nexus.db.rows.registry_rows import label_rows_map  # noqa: PLC0415 — deferred, as the other imports in this module

    content_type = {
        str(name): str(r["content_type"]) for name, r in label_rows_map(x for x in rows if x.get("name")).items() if r.get("content_type")
    }

    def type_of(col: str) -> str:
        return _canonical_type(content_type.get(col)) or _label_content_type(col)

    return type_of


def _model_for_rows(rows: list[dict[str, Any]]) -> Callable[[str], str]:
    """``model_for`` for the retrieval probe: the model this install embeds the collection's content type with, else ``""``.

    This makes ``model_drift`` a row-consistency check: the model this install embeds the row's ``content_type`` with
    (:func:`nexus.corpus.resolve_read_embedding_model`: bge-768 in local mode, Voyage on the voyage profile and in cloud
    mode, so a local bge install's own collections pass, GH #1702) against the
    ``embedding_model`` the same row registers. It is not a name-versus-row compare, on purpose: once the one-row rename
    is live (8.5.6 and later, after the engine's restart), a rename changes only the label (RDR-229), so a label's model
    token is not authority. The label also names no content type for the engine-minted ``c<id>`` labels
    every new knowledge subject gets, which the old label rule read as voyage-code-3 (nexus-p2m1x.48); those get ``""``.

    A quarantine twin's row carries its origin's content type; a content type that spells the ``quarantine-`` lead
    (``quarantine-docs``) means its origin's type (:func:`_content_type_for_rows`).
    """
    from nexus.corpus import resolve_read_embedding_model  # noqa: PLC0415 — deferred import; diagnostic dep only needed in this probe

    type_of = _content_type_for_rows(rows)

    def model_for(col: str) -> str:
        ct = type_of(col)
        return resolve_read_embedding_model(ct) if ct else ""

    return model_for


def _accepted_models(content_type: str) -> frozenset[str]:
    """Every model a collection of *content_type* may be registered with on any install: the posture's own, the
    Voyage canonical, and the local bge token.

    RDR-210 lets bge and Voyage collections coexist (an existing collection keeps its profile), a profile switch needs
    no engine restart, and a self-hosted service runs bge, so a collection of either family is consistent. Built from the
    existing helpers: the posture's model (:func:`nexus.corpus.resolve_read_embedding_model`), the Voyage canonical
    (:func:`nexus.corpus.canonical_embedding_model`) and bge's token (:func:`nexus.db.local_ef.local_model_token`).
    """
    from nexus.corpus import canonical_embedding_model, resolve_read_embedding_model  # noqa: PLC0415 — deferred import; diagnostic dep only needed in this probe
    from nexus.db.local_ef import _TIER1_MODEL, local_model_token  # noqa: PLC0415 — deferred import; diagnostic dep only needed in this probe

    return frozenset({
        resolve_read_embedding_model(content_type), canonical_embedding_model(content_type), local_model_token(_TIER1_MODEL),
    })


def _accepted_models_for_rows(rows: list[dict[str, Any]]) -> Callable[[str], frozenset[str]]:
    """``accepted_for`` for the retrieval probe: :func:`_accepted_models` of the collection's content type, empty for a
    collection that names none."""
    type_of = _content_type_for_rows(rows)

    def accepted_for(col: str) -> frozenset[str]:
        ct = type_of(col)
        return _accepted_models(ct) if ct else frozenset()

    return accepted_for


def _collection_metadata(t3, col: str) -> dict[str, Any]:
    """Return the ChromaDB metadata dict for *col* (or empty dict)."""
    return t3.collection_metadata(col)


# ── Probe 3a: name resolution ───────────────────────────────────────────────


def run_name_resolution_probe(
    canaries,
    *,
    resolve_corpus_fn: Callable[[str, list[str]], list[str]] = _corpus_runner,
    rdr_resolve_fn: Callable[[str], str] = _rdr_runner,
    resolve_span_fn: Callable[[str], bool] = _span_runner,
    all_collections: list[str] | None = None,
) -> list[ProbeResult]:
    """Dispatch each canary to every surface in its ``expected_surface`` set.

    Injected runners make the probe testable without live catalog / T3 /
    RDR filesystem state. Defaults wire to the real production surfaces.
    """
    from nexus.doc.resolvers import ResolutionError  # noqa: PLC0415 — deferred import; diagnostic dep only needed in this probe

    cols = all_collections if all_collections is not None else []
    out: list[ProbeResult] = []
    for canary in canaries:
        for surface in sorted(canary.expected_surface):
            outcome: str
            error: str | None = None
            try:
                if surface == "resolve_corpus":
                    matched = bool(resolve_corpus_fn(canary.name, cols))
                    outcome = "matched" if matched else "empty"
                elif surface == "rdr_resolve":
                    try:
                        rdr_resolve_fn(canary.name)
                        outcome = "matched"
                    except ResolutionError:
                        outcome = "empty"
                elif surface == "resolve_span":
                    outcome = "matched" if resolve_span_fn(canary.name) else "empty"
                else:
                    outcome = "error"
                    error = f"unknown surface literal: {surface!r}"
            except Exception as exc:  # noqa: BLE001 — probe captures any failure as ProbeResult outcome=error (diagnostic)
                outcome = "error"
                error = f"{type(exc).__name__}: {exc}"
            out.append(
                ProbeResult(
                    name=canary.name,
                    surface=surface,
                    outcome=outcome,
                    error=error,
                    shape_note=canary.shape_note,
                )
            )
    return out


# ── Probe 3b: retrieval quality ─────────────────────────────────────────────


def _default_search_fn(*args, **kwargs):
    from nexus.search_engine import search_cross_corpus  # noqa: PLC0415 — deferred import; diagnostic dep only needed in this probe

    return search_cross_corpus(*args, **kwargs)


def _default_model_for(col: str) -> str:
    """The model this install embeds with for the content type *col*'s label names, ``""`` when the label names none.

    The install's own posture decides (:func:`nexus.corpus.resolve_read_embedding_model`): bge-768 in local mode, Voyage
    when the local profile is voyage and in cloud mode (RDR-210). ``""`` is "no basis to judge", for a label that names
    no content type (an engine-minted ``c<id>``) on a row that carries none either (GH #1702).
    """
    from nexus.corpus import resolve_read_embedding_model  # noqa: PLC0415 — deferred import; diagnostic dep only needed in this probe

    content_type = _label_content_type(col)
    return resolve_read_embedding_model(content_type) if content_type else ""


#: Probe text drawn from a chunk is cut to this many characters. The whole
#: chunk, not a prefix: a 400-char prefix of a code chunk is mostly the
#: shared SPDX header, which finds every file's header (review, 29fab0df4).
_PROBE_QUERY_CHARS: int = 2000

#: A neighbour closer than this is duplicate text, not a real neighbour: it
#: says nothing about the collection's distance floor.
_DUPLICATE_DISTANCE: float = 0.02


#: Chunks sampled per collection; the verdict is the MEDIAN of their nearest
#: real-neighbour distances. One chunk was too noisy: 2 of 3 live drops sat
#: within 0.005 of the threshold (critique, 29fab0df4).
_PROBE_SAMPLES: int = 3


def _default_probe_for(t3, col: str) -> list[tuple[str, str]]:
    """``[(chunk_text, chunk_id), ...]``: up to ``_PROBE_SAMPLES`` of *col*'s
    own chunks, the queries for :func:`_neighbour_probe`.

    nexus-dhvzx. One canned query ("example test probe") for every
    collection was irrelevant to most of them, so the threshold correctly
    dropped it, 58 of 111 collections read ``threshold_drop``, and the check
    exited 2 on every real tenant. What RDR-087 built this probe to catch is
    a healthy collection whose natural distance floor sits above its
    threshold (docs__art-grossberg-papers, MVV item 2): related text exists
    but every real neighbour lands past the cut. A chunk's own text finds
    the chunk itself, which proves nothing, so the neighbour probe excludes
    it BY ID; a document-title query was tried and rejected on measurement
    (chunk titles are often synthetic, "README.md:chunk-20").
    """
    got = t3.get_or_create_collection(col).get(include=["documents"], limit=_PROBE_SAMPLES, sensitivity="include")
    out: list[tuple[str, str]] = []
    for cid, doc in zip(got.get("ids") or [], got.get("documents") or []):
        text = " ".join((doc or "").split())[:_PROBE_QUERY_CHARS]
        if text and cid:
            out.append((text, cid))
    return out


def _default_threshold_for(col: str, t3: Any = None) -> float | None:
    from nexus.config import load_config  # noqa: PLC0415 — deferred, like this module's other imports
    from nexus.search_engine import (  # noqa: PLC0415 — deferred import
        _catalog_rows,
        _collection_content_type_resolver,
        _collection_model_resolver,
        _engine_is_dual,
        _threshold_for_collection_model,
        _voyage_thresholds_active,
    )

    # The same rule search applies. Search gates every threshold on
    # _voyage_thresholds_active, so on an onnx-local or unknown-mode engine it
    # filters nothing and the probe must not judge by a threshold search would
    # not apply. Past the gate, a local-model (bge, MiniLM) collection has no
    # Voyage-calibrated threshold, and neither has a model-less legacy name on
    # a dual engine (nexus-ndr0t). The family is the catalog row's, as in search
    # (nexus-noayy).
    if not _voyage_thresholds_active(t3):
        return None
    rows = _catalog_rows(t3, [col])
    return _threshold_for_collection_model(
        col, load_config(), dual=_engine_is_dual(t3),
        model_of=_collection_model_resolver(t3, [col], rows),
        content_type_of=_collection_content_type_resolver(t3, [col], rows),
    )


def _neighbour_probe(
    col: str,
    samples: list[tuple[str, str]],
    *,
    t3,
    search_fn: Callable[..., Any],
    n_results: int,
    threshold_for: Callable[[str], float | None] | None,
    expected: str,
    actual: str,
) -> "ProbeResult":
    """Judge *col* by its sample chunks' nearest REAL neighbours.

    Each sample is searched with the threshold off, its own row is removed
    by id and near-duplicate text (distance under ``_DUPLICATE_DISTANCE``)
    is ignored (never assumed: a re-embedded snippet of a context-embedded chunk
    need not land near its stored vector, and counting on the self-hit
    either hid the incident or invented one; critique, 29fab0df4), and the
    nearest remaining distance is taken. The verdict compares the median of
    those against the collection's threshold. No sample with a real
    neighbour reads ``empty``.

    ``raw_count`` / ``kept_count`` on the result are the real neighbours
    judged across all samples and how many of them individually fall within
    the threshold. They are context, not the verdict: the verdict is the
    median of each sample's NEAREST distance, so a row can read ``matched``
    with a low ``kept_count``.
    """
    import statistics  # noqa: PLC0415 — probe path only

    nearest: list[float] = []
    seen = kept = 0
    try:
        # Inside the try: the default rule reads the engine's embedding_mode(),
        # which may raise, and one collection's failure is its own row.
        threshold = threshold_for(col) if threshold_for else _default_threshold_for(col, t3)
        for text, self_id in samples:
            rows = search_fn(text, [col], n_results + 1, t3,
                             diagnostics_out=[], threshold_override=float("inf"),
                             sensitivity="include")  # a probe over canned text, read by no model
            # search_cross_corpus over-fetches (up to 4x) and returns the
            # whole pool; judge only the n_results nearest real neighbours so
            # the evidence line's count is the window actually used. The
            # nearest distance is the same either way (critique, 634cc2b66).
            real = sorted(r.distance for r in rows or []
                          if r.id != self_id and r.distance >= _DUPLICATE_DISTANCE)[:n_results]
            seen += len(real)
            if threshold is not None:
                kept += sum(1 for d in real if d <= threshold)
            if real:
                nearest.append(min(real))
    except RetiredNoSuccessorError:
        return _retired_result(col, expected, actual)
    except Exception as exc:  # noqa: BLE001 — probe captures any failure as ProbeResult outcome=error (diagnostic)
        return ProbeResult(name=col, surface="retrieval_quality", outcome="error",
                           error=f"{type(exc).__name__}: {exc}",
                           expected_model=expected, actual_model=actual, model_judged=bool(expected))
    median = statistics.median(nearest) if nearest else None
    if median is None:
        outcome = "empty"
    elif threshold is None or median <= threshold:
        outcome = "matched"
    else:
        outcome = "threshold_drop"
    return ProbeResult(
        name=col, surface="retrieval_quality", outcome=outcome,
        raw_count=seen, kept_count=kept if threshold is not None else seen,
        expected_model=expected, actual_model=actual, model_judged=bool(expected),
        nearest_distance=median, threshold=threshold, probe_chunks=len(samples),
    )


def run_retrieval_quality_probe(
    *,
    t3,
    collections: list[str],
    search_fn: Callable[..., Any] = _default_search_fn,
    model_for: Callable[[str], str] = _default_model_for,
    accepted_for: Callable[[str], frozenset[str]] | None = None,
    metadata_fn: Callable[[str], dict[str, Any]] | None = None,
    query: str = "example test probe",
    probe_for: Callable[[str], list[tuple[str, str]]] | None = None,
    threshold_for: Callable[[str], float | None] | None = None,
    n_results: int = 5,
) -> list[ProbeResult]:
    """Query each registered collection and classify retrieval health.

    Model-drift detection runs *before* the search so a drifted collection
    is flagged even if the query happened to return data (wrong embedding
    model → systematically wrong distances, even when non-empty).

    Args:
        t3: T3Database client. Passed through to ``search_fn``.
        collections: collection names to probe (caller enumerates).
        search_fn: injectable ``search_cross_corpus`` stand-in for tests.
        model_for: maps collection name → expected embedding_model (``""``:
            no basis to judge, the collection is counted as unjudged).
        accepted_for: maps collection name → the other models that are
            consistent with its row (the other embedding family, RDR-210);
            ``None`` accepts the expected model only.
        metadata_fn: ``col_name -> metadata dict``. Defaults to
            ``t3.collection_metadata`` when *None*.
        query: canned probe query, used for a collection when
            ``probe_for`` is unset or yields nothing (no readable chunk).
        probe_for: ``col_name -> [(chunk_text, chunk_id), ...]``;
            ``run_check_search`` passes :func:`_default_probe_for`. When it
            yields samples, :func:`_neighbour_probe` decides the verdict.
        threshold_for: ``col_name -> distance threshold`` for the neighbour
            probe; defaults to the search engine's per-collection threshold.
        n_results: small probe depth.
    """
    from nexus.search_engine import SearchDiagnostics  # noqa: F401,PLC0415 — deferred import; presence-probe only needed in this diagnostic

    if metadata_fn is None:
        def metadata_fn(col: str) -> dict[str, Any]:
            return _collection_metadata(t3, col)

    out: list[ProbeResult] = []
    for col in collections:
        expected = ""
        actual = ""
        try:
            expected = model_for(col)
            accepted = {expected, *(accepted_for(col) if accepted_for is not None else ())}
            meta = metadata_fn(col) or {}
            actual = str(meta.get("embedding_model") or "")
        except RetiredNoSuccessorError:
            out.append(_retired_result(col, expected, actual))
            continue
        except Exception as exc:  # noqa: BLE001 — probe captures any failure as ProbeResult outcome=error (diagnostic)
            out.append(
                ProbeResult(
                    name=col,
                    surface="retrieval_quality",
                    outcome="error",
                    error=f"{type(exc).__name__}: {exc}",
                    expected_model=expected or None,
                    actual_model=actual or None,
                )
            )
            continue

        if actual and expected and actual not in accepted:
            out.append(
                ProbeResult(
                    name=col,
                    surface="retrieval_quality",
                    outcome="model_drift",
                    expected_model=expected,
                    actual_model=actual,
                    model_judged=True,
                )
            )
            continue

        try:
            samples = probe_for(col) if probe_for is not None else None
        except RetiredNoSuccessorError:
            out.append(_retired_result(col, expected, actual))
            continue
        if samples:
            out.append(_neighbour_probe(
                col, samples, t3=t3, search_fn=search_fn, n_results=n_results,
                threshold_for=threshold_for, expected=expected, actual=actual,
            ))
            continue

        try:
            diag_list: list[Any] = []
            search_fn(
                query, [col], n_results, t3,
                diagnostics_out=diag_list, sensitivity="include",
            )
        except RetiredNoSuccessorError:
            out.append(_retired_result(col, expected, actual))
            continue
        except Exception as exc:  # noqa: BLE001 — probe captures any failure as ProbeResult outcome=error (diagnostic)
            out.append(
                ProbeResult(
                    name=col,
                    surface="retrieval_quality",
                    outcome="error",
                    error=f"{type(exc).__name__}: {exc}",
                    expected_model=expected,
                    actual_model=actual,
                    model_judged=bool(expected),
                )
            )
            continue

        if not diag_list:
            out.append(
                ProbeResult(
                    name=col,
                    surface="retrieval_quality",
                    outcome="error",
                    error="search_fn did not populate diagnostics_out",
                    expected_model=expected,
                    actual_model=actual,
                    model_judged=bool(expected),
                )
            )
            continue

        diag = diag_list[0]
        per_col = diag.per_collection.get(col, (0, 0, None, None))
        raw, dropped = per_col[0], per_col[1]
        # nexus-079ly: rows the collection contributed, which on the
        # per-collection route is not raw - dropped (the global limit cut and
        # the lexical union both move it).
        kept = diag.kept_for(col)
        if kept > 0:
            outcome = "matched"
        elif raw == 0:
            outcome = "empty"
        elif dropped > 0:
            outcome = "threshold_drop"
        else:
            # Rows came back and the threshold dropped none of them, so the
            # collection answers; only the pool limit cut them.
            outcome = "matched"
        out.append(
            ProbeResult(
                name=col,
                surface="retrieval_quality",
                outcome=outcome,
                raw_count=raw,
                kept_count=kept,
                expected_model=expected,
                actual_model=actual,
                model_judged=bool(expected),
                nearest_distance=per_col[3] if len(per_col) > 3 else None,
                threshold=per_col[2] if len(per_col) > 2 else None,
                probe_chunks=0,
            )
        )
    return out


# ── Output formatters ───────────────────────────────────────────────────────


_GLYPH = {
    "matched": "[\u2713]",
    "empty": "[-]",
    "error": "[\u2717]",
    "threshold_drop": "[!]",
    "model_drift": "[\u2717]",
    "retired_skipped": "[-]",
}


def _format_probe_section(title: str, results: list[ProbeResult]) -> list[str]:
    lines = [f"{title}:"]
    for r in results:
        glyph = _GLYPH.get(r.outcome, "[?]")
        detail_parts: list[str] = []
        if r.raw_count is not None:
            detail_parts.append(f"raw={r.raw_count} kept={r.kept_count}")
        if r.outcome == "threshold_drop":
            near = f"{r.nearest_distance:.3f}" if r.nearest_distance is not None else "?"
            thr = f"{r.threshold:.3f}" if r.threshold is not None else "?"
            basis = (f"{r.probe_chunks} probe chunk(s) and {r.raw_count} neighbour(s)"
                     if r.probe_chunks else "the canned query (no readable chunk)")
            label = "median nearest real neighbour" if r.probe_chunks else "nearest dropped candidate"
            detail_parts.append(
                f"{label} d={near} > threshold {thr}; verdict rests on {basis}"
            )
        if r.outcome == "model_drift":
            detail_parts.append(
                f"expected={r.expected_model} actual={r.actual_model}"
            )
        if r.error:
            detail_parts.append(r.error)
        detail = ("  " + " ".join(detail_parts)) if detail_parts else ""
        lines.append(
            f"  {glyph} {r.outcome:<15} {r.name} ({r.surface}){detail}"
        )
    return lines


def _summary_counts(results: list[ProbeResult]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for r in results:
        counts[r.outcome] = counts.get(r.outcome, 0) + 1
    return counts


def model_check_counts(results: list[ProbeResult]) -> dict[str, Any]:
    """How the model check fared over the probed collections: ``judged`` had an expected model to compare, ``unjudged``
    had none (no content type on the row and none in the label, GH #1702), and ``ran`` is False when collections were
    examined and every one was unjudged, so a pass says nothing about their models."""
    judged = sum(1 for r in results if r.model_judged is True)
    unjudged = sum(1 for r in results if r.model_judged is False)
    return {"judged": judged, "unjudged": unjudged, "ran": not (unjudged and not judged)}


def _model_check_line(results: list[ProbeResult]) -> str | None:
    counts = model_check_counts(results)
    if not counts["unjudged"]:
        return None
    line = (f"Model check: {counts['judged']} judged, {counts['unjudged']} unjudged "
            "(no content type on the row or in the label, so no model to expect).")
    if not counts["ran"]:
        line += (" NOT RUN: every examined collection was unjudged, so no model was compared "
                 "and this is not a pass.")
    return line


def format_combined_human(
    name_results: list[ProbeResult],
    retrieval_results: list[ProbeResult],
) -> str:
    lines: list[str] = []
    lines.extend(_format_probe_section("name_resolution probe", name_results))
    nr = _summary_counts(name_results)
    lines.append(
        f"Summary: {nr.get('matched', 0)} matched, "
        f"{nr.get('empty', 0)} empty, {nr.get('error', 0)} error."
    )
    lines.append("")
    lines.extend(
        _format_probe_section("retrieval_quality probe", retrieval_results)
    )
    rq = _summary_counts(retrieval_results)
    lines.append(
        f"Summary: {rq.get('matched', 0)} matched, "
        f"{rq.get('empty', 0)} empty, "
        f"{rq.get('threshold_drop', 0)} threshold_drop (warning), "
        f"{rq.get('model_drift', 0)} model_drift, "
        f"{rq.get('retired_skipped', 0)} retired_skipped (not probed), "
        f"{rq.get('error', 0)} error."
    )
    if (model_line := _model_check_line(retrieval_results)) is not None:
        lines.append(model_line)
    return "\n".join(lines)


def format_combined_json(
    name_results: list[ProbeResult],
    retrieval_results: list[ProbeResult],
) -> str:
    payload = {
        "probes": [
            {
                "probe": "name_resolution",
                "results": [asdict(r) for r in name_results],
                "summary": _summary_counts(name_results),
            },
            {
                "probe": "retrieval_quality",
                "results": [asdict(r) for r in retrieval_results],
                "summary": _summary_counts(retrieval_results),
                "model_check": model_check_counts(retrieval_results),
            },
        ],
    }
    return json.dumps(payload, indent=2)


# ── CLI entry point ─────────────────────────────────────────────────────────


def run_check_search(*, json_out: bool) -> None:
    """Execute both probes and exit 2 when any regression signal is seen, or when the model check judged nothing."""
    # Probe 3a.
    canaries = _load_canaries()
    name_results = run_name_resolution_probe(
        canaries,
        resolve_corpus_fn=_corpus_runner,
        rdr_resolve_fn=_rdr_runner,
        resolve_span_fn=_span_runner,
    )

    # Probe 3b — enumerate collections via a live T3 client.  Any failure
    # in the enumeration itself is reported as a single error row so the
    # probe stays informative even when T3 is unreachable.
    retrieval_results: list[ProbeResult] = []
    try:
        rows = _list_collections()
    except Exception as exc:  # noqa: BLE001 — probe captures any failure as ProbeResult outcome=error (diagnostic)
        retrieval_results.append(
            ProbeResult(
                name="<enumerate>",
                surface="retrieval_quality",
                outcome="error",
                error=f"{type(exc).__name__}: {exc}",
            )
        )
    else:
        collections = [str(r["name"]) for r in rows if r.get("name")]
        if collections:
            try:
                t3 = _make_t3()
            except Exception as exc:  # noqa: BLE001 — probe captures any failure as ProbeResult outcome=error (diagnostic)
                retrieval_results.append(
                    ProbeResult(
                        name="<t3_client>",
                        surface="retrieval_quality",
                        outcome="error",
                        error=f"{type(exc).__name__}: {exc}",
                    )
                )
            else:
                probed = run_retrieval_quality_probe(
                    t3=t3,
                    collections=collections,
                    model_for=_model_for_rows(rows),
                    accepted_for=_accepted_models_for_rows(rows),
                    probe_for=lambda col: _default_probe_for(t3, col),
                )
                retrieval_results.extend(probed)
                skips = RetiredSkips("doctor_check_search")
                for r in probed:
                    if r.outcome == "retired_skipped":
                        skips.add(r.name)  # logged: a skip is never silent

    if json_out:
        click.echo(format_combined_json(name_results, retrieval_results))
    else:
        click.echo(format_combined_human(name_results, retrieval_results))

    combined = name_results + retrieval_results
    if any(r.outcome in _FAIL_OUTCOMES for r in combined):
        raise SystemExit(2)
    if not model_check_counts(retrieval_results)["ran"]:
        raise SystemExit(2)  # unverifiable is not a pass: nothing was judged
