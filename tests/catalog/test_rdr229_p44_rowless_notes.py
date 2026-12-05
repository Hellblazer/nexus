# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P4.4 (nexus-p2m1x.38): the name path outlives the format 2 refusal, for one case.

P4.4 refuses a bundle by its header (format 2 and older). A FORMAT 3 bundle can still carry notes with
``collection_id: null``: ``export_collection_rows`` gives a collection with no usable registry row no ``collection`` record,
and its notes the null id. Import reads those into the collection the recorded name resolves to on the target
(``target_collection_for``). That path, and its two callers (``_import_target`` and ``_resolve_link_endpoint``'s re-derive
fallback), retire after RDR-229 P4.1 Phase F, when the registry is keyed by id and every collection has a row. Until then
this file pins both halves: the export writes the null id, and the import lands the notes in the right collection.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from nexus.aspect_readers import uri_for
from nexus.catalog.factory import make_catalog_reader
from nexus.catalog.recovery_bundle import ExportSummary, export_collection_rows, import_bundle, read_bundle, write_bundle
from nexus.db.http_vector_client import HttpVectorClient
from tests.catalog.test_rdr229_p39_recovery_bundle_v3 import _label


def _note(collection: str, title: str) -> dict:
    return {"record": "knowledge_doc", "source_uri": uri_for(collection, title), "collection": collection,
            "title": title, "tags": [], "category": "", "ttl_days": None, "entity_key": "", "sensitive": False,
            "content": f"p44 rowless body of {title} in {collection}"}


def _link(collection: str, a: str, b: str) -> dict:
    return {"record": "link", "from_source_uri": uri_for(collection, a), "to_source_uri": uri_for(collection, b),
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


@pytest.mark.integration
def test_import_of_a_format_3_bundle_with_null_ids_lands_the_notes_in_the_collection_the_name_resolves_to(t2_service_env, tmp_path):
    client = HttpVectorClient(tenant=t2_service_env)
    recorded = "knowledge__p44rowless"                  # no model token: the target promotes it to its active model
    label = _label(client, "p44rowless")
    docs = [_note(recorded, "r1"), _note(recorded, "r2")]
    records = export_collection_rows(SimpleNamespace(list_collections=lambda: []), docs)
    assert records == [] and [d["collection_id"] for d in docs] == [None, None]
    bundle = tmp_path / "rowless.jsonl"
    write_bundle(bundle, docs, [_link(recorded, "r1", "r2")], ExportSummary(), collections=records)
    reader = make_catalog_reader()
    assert reader.get_collection(label) is None, "the premise: nothing registered yet"

    with patch("nexus.mcp.core._get_t3", return_value=client):
        summary = import_bundle(reader, reader, client, bundle)

    assert (summary.docs_imported, summary.docs_failed, summary.docs_uncertain) == (2, 0, 0), summary.doc_failures
    assert summary.collections_refused_label_clash == [] and summary.unresolvable_links == []
    assert reader.get_collection(label) is not None, "the name path registered the collection under the target's model"
    entries = {t: reader.by_source_uri(uri_for(label, t)) for t in ("r1", "r2")}
    assert all(e is not None and e.physical_collection == label for e in entries.values()), entries
    assert summary.links_created + summary.links_merged == 1
    assert {str(link.to_tumbler) for link in reader.links_from(entries["r1"].tumbler, link_type="relates")} == {str(entries["r2"].tumbler)}
