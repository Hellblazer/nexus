# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-zir6y: ``nx catalog update`` corrects a wrong bibliographic match.

The case: catalog 1.12.304 is Grossberg & Williamson 2001, but the enricher matched the wrong paper and wrote its
``bib_*`` columns (Carpenter 2001, a different DOI and venue). ``nx catalog update`` exposed no bib field, ``--meta``
merges and cannot delete a key (a null stays as a null), and ``nx enrich bib`` skips a row that already holds a backend id.

These tests run the real command against the engine substrate. Only the bib backend (network) is replaced.
"""
from __future__ import annotations

import hashlib
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from nexus.catalog.factory import make_catalog_writer
from nexus.catalog.http_catalog_client import HttpCatalogClient
from nexus.cli import main
from nexus.commands.enrich import enrich
from nexus.db import make_t3
from tests._catalog_fixture_ops import register_seed_collections
from tests._chunk_seed import seed_chunks_direct
from tests.conftest import fake_credentials

pytestmark = [pytest.mark.integration, pytest.mark.t2_tenant]

_WRONG_BIB = {
    "bib_year": 2001, "bib_authors": "Carpenter", "bib_venue": "TiCS", "bib_citation_count": 42,
    "bib_openalex_id": "W-carpenter", "bib_semantic_scholar_id": "ss-carpenter",
    "bib_doi": "10.1016/s1364-6613(00)01591-6", "bib_enriched_at": "2026-11-10T00:00:00+00:00",
}
_BIB_KEYS = tuple(_WRONG_BIB)
_RIGHT_DOI = "10.1093/cercor/11.1.37"


def _chash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _row(chash: str, position: int) -> dict:
    return {
        "chash": chash, "position": position, "chunk_index": position,
        "section_title": "", "section_type": "", "page_number": None,
    }


class _World:
    """Paper G (the mis-enriched one) and paper H in one collection. ``own1`` and ``own2`` are G's alone; ``shared`` is
    held by both. Every chunk row carries the wrong paper's bib, as a row written before RDR-236 Phase 4 Step 1 would.
    G's catalog row carries it too, plus six null ``bib_*`` meta keys (what a failed ``--meta`` workaround leaves) and one
    key worth keeping. H is a different paper whose own bib must survive."""

    def __init__(self, tag: str) -> None:
        self.collection = f"docs__{tag}__bge-base-en-v15-768__v1"
        self.title_g = f"{tag} Grossberg and Williamson 2001"
        self.title_h = f"{tag} Some other paper"
        self.ch = {n: _chash(f"{tag}-{n}") for n in ("own1", "own2", "shared", "h_only")}
        register_seed_collections(self.collection)
        null_bib_meta = {k: None for k in (
            "bib_doi", "bib_year", "bib_venue", "bib_authors", "bib_openalex_id", "bib_citation_count")}
        with HttpCatalogClient() as cat:
            owner = cat.register_owner(f"{tag}-owner", "repo", repo_hash=f"{tag}-hash")
            self.g = str(cat.register(
                owner, self.title_g, content_type="paper", physical_collection=self.collection, chunk_count=3,
                meta={"content_hash": f"hash-{tag}-G", "keep": "me", "references": ["ss-carpenter-ref"], **null_bib_meta},
            ))
            self.h = str(cat.register(
                owner, self.title_h, content_type="paper", physical_collection=self.collection, chunk_count=2,
                meta={"content_hash": f"hash-{tag}-H"},
            ))
        names = list(self.ch)
        seed_chunks_direct(
            self.collection,
            ids=[self.ch[n] for n in names],
            documents=[f"{tag} {n} text" for n in names],
            embed=True,
            metadatas=[{**_WRONG_BIB, "chunk_text_hash": self.ch[n]} for n in names],
        )
        writer = make_catalog_writer()
        try:
            writer.write_manifest(
                self.g, [_row(self.ch[n], i) for i, n in enumerate(("own1", "own2", "shared"))],
                collection=self.collection,
            )
            writer.write_manifest(
                self.h, [_row(self.ch[n], i) for i, n in enumerate(("shared", "h_only"))],
                collection=self.collection,
            )
            writer.update(self.g, **_WRONG_BIB)
            writer.update(self.h, bib_year=1999, bib_venue="H-venue", bib_semantic_scholar_id="ss-h")
        finally:
            writer.close()

    def entry(self, tumbler: str):
        with HttpCatalogClient() as cat:
            return cat.resolve(tumbler)

    def chunk_meta(self, name: str) -> dict:
        col = make_t3().get_or_create_collection(self.collection)
        got = col.get(ids=[self.ch[name]], include=["metadatas"], sensitivity="include")
        assert got["ids"] == [self.ch[name]], f"{name} is not readable: {got}"
        return got["metadatas"][0]


def _update(*args: str):
    return CliRunner().invoke(main, ["catalog", "update", *args])


def test_set_bib_corrects_the_columns_and_leaves_the_others_and_other_documents() -> None:
    w = _World("zir6y-set")

    result = _update(
        w.g, "--bib-doi", f"https://doi.org/{_RIGHT_DOI.upper()}", "--bib-year", "2001",
        "--bib-venue", "Cerebral Cortex", "--bib-authors", "Grossberg; Williamson",
    )

    assert result.exit_code == 0, result.output
    g = w.entry(w.g)
    assert g.bib_doi == _RIGHT_DOI, "a doi.org URL is stripped and the DOI stored lower case"
    assert (g.bib_year, g.bib_venue, g.bib_authors) == (2001, "Cerebral Cortex", "Grossberg; Williamson")
    assert g.bib_citation_count == 42 and g.bib_openalex_id == "W-carpenter", "a column that was not named is left as it was"
    assert g.bib_enriched_at and g.bib_enriched_at != _WRONG_BIB["bib_enriched_at"], "setting a value stamps bib_enriched_at"
    assert (g.meta or {}).get("references") == ["ss-carpenter-ref"], "--bib-* alone leaves meta.references"
    h = w.entry(w.h)
    assert (h.bib_year, h.bib_venue, h.bib_semantic_scholar_id) == (1999, "H-venue", "ss-h"), "another document is untouched"


def test_clear_bib_empties_every_column_and_the_chunk_rows_the_document_alone_holds() -> None:
    w = _World("zir6y-clear")

    result = _update(w.g, "--clear-bib")

    assert result.exit_code == 0, result.output
    g = w.entry(w.g)
    assert (g.bib_year, g.bib_authors, g.bib_venue, g.bib_citation_count) == (0, "", "", 0)
    assert (g.bib_semantic_scholar_id, g.bib_openalex_id, g.bib_doi, g.bib_enriched_at) == ("", "", "", "")
    assert "Removed bib_* keys from 2 chunk row(s)" in result.output, result.output
    meta = g.meta or {}
    assert "references" not in meta, "the wrong paper's reference list goes with its bib"
    assert meta.get("keep") == "me", "other meta keys stay"
    for own in ("own1", "own2"):
        assert not any(k in w.chunk_meta(own) for k in _BIB_KEYS), f"{own}: {w.chunk_meta(own)}"
    # A chunk another document also holds is that document's too: left as it is.
    assert w.chunk_meta("shared")["bib_openalex_id"] == "W-carpenter"
    assert w.chunk_meta("h_only")["bib_openalex_id"] == "W-carpenter", "a chunk of another document is not this document's"
    h = w.entry(w.h)
    assert (h.bib_year, h.bib_semantic_scholar_id) == (1999, "ss-h")
    again = _update(w.g, "--clear-bib")
    assert again.exit_code == 0 and "Removed" not in again.output, "a rerun finds nothing left to clean"


def test_clear_bib_then_enrich_bib_looks_the_document_up_again() -> None:
    """The point of clearing: the document held a backend id, so ``nx enrich bib`` skipped it (and its chunks naming the
    id would have sent it to ``--backfill-catalog``, which copies the wrong id back). Cleared, it is looked up."""
    w = _World("zir6y-reenrich")
    right = {"year": 2001, "venue": "Cerebral Cortex", "authors": "Grossberg", "citation_count": 7,
             "semantic_scholar_id": "ss-right"}

    def _backend(title: str) -> dict:
        if title != w.title_g:
            raise AssertionError(f"the backend was asked about {title!r}")
        return dict(right)

    def _enrich_bib():
        with patch("nexus.config.get_credential", side_effect=fake_credentials()), \
                patch("nexus.bib_enricher.enrich", side_effect=_backend) as backend:
            return CliRunner().invoke(enrich, ["bib", w.collection, "--source", "s2", "--delay", "0"]), backend

    before, backend_before = _enrich_bib()
    assert before.exit_code == 0, before.output
    assert backend_before.call_args_list == [], "a row holding an id is not looked up"
    assert w.entry(w.g).bib_semantic_scholar_id == "ss-carpenter"

    assert _update(w.g, "--clear-bib").exit_code == 0

    after, backend_after = _enrich_bib()
    assert after.exit_code == 0, after.output
    assert [c.args for c in backend_after.call_args_list] == [(w.title_g,)], after.output
    g = w.entry(w.g)
    assert (g.bib_semantic_scholar_id, g.bib_year, g.bib_venue) == ("ss-right", 2001, "Cerebral Cortex")


def test_clear_bib_with_values_clears_first_then_sets() -> None:
    w = _World("zir6y-both")

    result = _update(
        w.g, "--clear-bib", "--bib-doi", _RIGHT_DOI, "--bib-year", "2001", "--author", "Grossberg", "--year", "2001",
        "--bib-openalex-id", "W-right",
    )

    assert result.exit_code == 0, result.output
    g = w.entry(w.g)
    assert (g.author, g.year) == ("Grossberg", 2001), "author and year are reset in the same write"
    assert g.bib_openalex_id == "W-right" and (g.meta or {}).get("references") is None
    assert (g.bib_doi, g.bib_year) == (_RIGHT_DOI, 2001)
    assert (g.bib_venue, g.bib_authors, g.bib_citation_count) == ("", "", 0), "the wrong paper's other columns are gone"
    assert g.bib_semantic_scholar_id == "", "so is its other backend id (the one given replaces the wrong paper's)"


def test_meta_unset_and_a_null_in_meta_remove_keys_including_null_valued_ones() -> None:
    w = _World("zir6y-meta")
    assert "bib_doi" in (w.entry(w.g).meta or {}), "the fixture holds the null keys a failed workaround leaves"

    result = _update(
        w.g, "--meta-unset", "bib_doi", "--meta-unset", "bib_year",
        "--meta", '{"bib_venue": null, "bib_authors": null, "added": 1}',
    )

    assert result.exit_code == 0, result.output
    meta = w.entry(w.g).meta or {}
    assert meta.get("keep") == "me" and meta.get("added") == 1 and meta.get("content_hash")
    assert not {"bib_doi", "bib_year", "bib_venue", "bib_authors"} & set(meta), meta
    assert {"bib_openalex_id", "bib_citation_count"} <= set(meta), "only the keys named were removed"

    rest = _update(w.g, "--meta", '{"bib_openalex_id": null, "bib_citation_count": null}')
    assert rest.exit_code == 0, rest.output
    assert not any(k.startswith("bib_") for k in (w.entry(w.g).meta or {})), "the six null keys are gone"


def test_bib_flags_are_for_one_document() -> None:
    result = _update("--owner", "1.1", "--clear-bib")

    assert result.exit_code != 0
    assert "ONE document" in result.output, result.output


def test_a_hand_set_correction_survives_enrich_bib_only_with_a_backend_id() -> None:
    """The documented limit: the next ``nx enrich bib`` looks up every row with no id for the backend, by title or a DOI in
    the chunk text, and overwrites it. A hand-set bib that carries the backend's id is skipped."""
    w = _World("zir6y-pin")
    answer = {"year": 1, "venue": "Wrong", "authors": "X", "citation_count": 1, "semantic_scholar_id": "ss-x"}

    def _enrich_bib():
        with patch("nexus.config.get_credential", side_effect=fake_credentials()), \
                patch("nexus.bib_enricher.enrich", return_value=dict(answer)) as backend:
            result = CliRunner().invoke(enrich, ["bib", w.collection, "--source", "s2", "--delay", "0"])
        return result, backend

    assert _update(w.g, "--clear-bib", "--bib-venue", "Cerebral Cortex", "--bib-doi", _RIGHT_DOI).exit_code == 0
    result, backend = _enrich_bib()
    assert result.exit_code == 0, result.output
    assert [c.args for c in backend.call_args_list] == [(w.title_g,)], "no id on the row: it is looked up again"
    assert w.entry(w.g).bib_venue == "Wrong", "and the hand-set venue is overwritten"

    assert _update(w.g, "--clear-bib", "--bib-venue", "Cerebral Cortex", "--bib-semantic-scholar-id", "ss-hand").exit_code == 0
    result, backend = _enrich_bib()
    assert result.exit_code == 0, result.output
    assert backend.call_args_list == [], "with the backend id on the row it is skipped"
    assert w.entry(w.g).bib_venue == "Cerebral Cortex"


def test_update_many_reports_a_document_whose_fallback_update_failed_as_not_written(monkeypatch) -> None:
    """The client's contract ``nx catalog update --owner`` relies on: a page the engine fails is retried per document, and a
    document that still fails counts 0 (never a truthy count, which the other update_many callers read as written)."""
    w = _World("zir6y-um")
    with HttpCatalogClient() as cat:
        real_post, real_update = cat._post, cat.update

        def post(path, *args, **kwargs):
            if path == "/update_many":
                raise httpx.ConnectError("the page failed")
            return real_post(path, *args, **kwargs)

        def update(tumbler, **fields):
            if str(tumbler) == w.h:
                raise RuntimeError("this document's update failed")
            return real_update(tumbler, **fields)

        monkeypatch.setattr(cat, "_post", post)
        monkeypatch.setattr(cat, "update", update)

        counts = cat.update_many([{"tumbler": w.g, "author": "Fallback A"}, {"tumbler": w.h, "author": "Fallback B"}])

    assert counts == [1, 0]
    assert w.entry(w.g).author == "Fallback A" and w.entry(w.h).author != "Fallback B"
