# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P4.4 (nexus-p2m1x.38): the name path outlives the format 2 refusal, for one case.

P4.4 refuses a bundle by its header (format 2 and older). A FORMAT 3 bundle can still carry notes with
``collection_id: null``: ``export_collection_rows`` gives a collection with no usable registry row no ``collection`` record,
and its notes the null id. Import reads those into the collection the recorded name resolves to on the target
(``target_collection_for``). That path, and its two callers (``_import_target`` and ``_resolve_link_endpoint``'s re-derive
fallback), retire in the first release from 8.26.0 (needs RDR-229 P4.1 Phase F too), when the registry is keyed by id and every collection has a row. Until then
this file pins both halves: the export writes the null id, and the import lands the notes in the right collection.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from nexus.aspect_readers import uri_for
from nexus.catalog.factory import make_catalog_reader
from nexus.catalog.rows.legacy_names import parse_conformant_collection_name
from nexus.catalog.recovery_bundle import ExportSummary, export_collection_rows, import_bundle, read_bundle, write_bundle
from nexus.db.http_vector_client import HttpVectorClient
from tests.catalog.test_rdr229_p39_recovery_bundle_v3 import _label


def _uri(collection: str, title: str) -> str:
    """A note's stored identity, written out: ``uri_for`` routes by the collection's content type and would reach the
    engine, which the export-only test has none of."""
    return f"nx-note://{collection}/{title}"


def _note(collection: str, title: str) -> dict:
    return {"record": "knowledge_doc", "source_uri": _uri(collection, title), "collection": collection,
            "title": title, "tags": [], "category": "", "ttl_days": None, "entity_key": "", "sensitive": False,
            "content": f"p44 rowless body of {title} in {collection}"}


def _link(collection: str, a: str, b: str) -> dict:
    return {"record": "link", "from_source_uri": _uri(collection, a), "to_source_uri": _uri(collection, b),
            "link_type": "relates", "from_span": "", "to_span": "", "created_by": "user"}


def test_export_of_a_collection_with_no_row_writes_null_ids_and_no_collection_record(tmp_path):
    held = "knowledge__p44held__bge-base-en-v15-768__v1"
    rowless = "knowledge__p44rowless"
    registry = [{"name": held, "collection_id": 41, "content_type": "knowledge", "owner_id": "p44held",
                 "embedding_model": "bge-base-en-v15-768", "model_version": "v1", "lifecycle_state": "live"}]
    docs = [_note(held, "h1"), _note(rowless, "r1"), _note(rowless, "r2")]

    records = export_collection_rows(SimpleNamespace(list_collections=lambda: registry), docs)

    assert [r["label"] for r in records] == [held], "only the collection with a row gets a collection record"
    assert [d["collection_id"] for d in docs] == [41, None, None]
    bundle = tmp_path / "mixed.jsonl"
    write_bundle(bundle, docs, [], ExportSummary(), collections=records)
    header, read = read_bundle(bundle)
    assert header["format_version"] == 3, "a row-less collection does not lower the bundle's format"
    assert [r.get("collection_id") for r in read if r["record"] == "knowledge_doc"] == [41, None, None]


_OTHER_MODEL = "voyage-context-3-1024"      # a source install's model token, other than the target's


@pytest.mark.integration
def test_import_of_a_format_3_bundle_with_null_ids_lands_the_notes_where_the_names_resolve_and_links_cross(t2_service_env, tmp_path):
    """Two row-less collections: one named with a conformant name that carries ANOTHER install's model token (the target
    must not keep it), one with a legacy name that has no token. Notes land in the label each resolves to under the
    target's own model, and links inside and across the two resolve (the P3.9 engine test this replaces, for format 3)."""
    client = HttpVectorClient(tenant=t2_service_env)
    conformant = f"knowledge__p44rowa__{_OTHER_MODEL}__v1"
    legacy = "knowledge__p44rowb"
    label_a, label_b = _label(client, "p44rowa"), _label(client, "p44rowb")
    target_model = parse_conformant_collection_name(label_a)["embedding_model"]
    assert target_model != _OTHER_MODEL and conformant != label_a, "the premise needs a foreign model token"
    docs = [_note(conformant, "a1"), _note(conformant, "a2"), _note(legacy, "b1")]
    records = export_collection_rows(SimpleNamespace(list_collections=lambda: []), docs)
    assert records == [] and [d["collection_id"] for d in docs] == [None, None, None]
    links = [_link(conformant, "a1", "a2"),
             {**_link(conformant, "a1", "a1"), "to_source_uri": _uri(legacy, "b1")}]      # across the two
    bundle = tmp_path / "rowless.jsonl"
    write_bundle(bundle, docs, links, ExportSummary(), collections=records)
    reader = make_catalog_reader()
    assert reader.get_collection(label_a) is None and reader.get_collection(label_b) is None, "the premise: nothing registered"

    with patch("nexus.mcp.core._get_t3", return_value=client):
        summary = import_bundle(reader, reader, client, bundle)

    assert (summary.docs_imported, summary.docs_failed, summary.docs_uncertain) == (3, 0, 0), summary.doc_failures
    assert summary.collections_refused_label_clash == [] and summary.unresolvable_links == [], summary.unresolvable_links
    for label, (content_type, owner) in ((label_a, ("knowledge", "p44rowa")), (label_b, ("knowledge", "p44rowb"))):
        row = reader.get_collection(label)
        assert row is not None and (row["content_type"], row["owner_id"]) == (content_type, owner), (label, row)
        assert row["embedding_model"] == target_model, "registered under the target's own model, not the source's token"
    assert reader.get_collection(conformant) is None, "the source's model-token name must not be kept"
    entries = {t: reader.by_source_uri(uri_for(label, t)) for t, label in (("a1", label_a), ("a2", label_a), ("b1", label_b))}
    assert all(e is not None and e.physical_collection == label for (t, e), label in zip(entries.items(), (label_a, label_a, label_b))), entries
    assert summary.links_created + summary.links_merged == 2
    out = {str(link.to_tumbler) for link in reader.links_from(entries["a1"].tumbler, link_type="relates")}
    assert out == {str(entries["a2"].tumbler), str(entries["b1"].tumbler)}, out
