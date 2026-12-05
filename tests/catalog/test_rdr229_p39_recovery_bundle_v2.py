# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P3.9 acceptance item (b), turned into its refusal by P4.4 (nexus-p2m1x.38): a bundle of format 2 or older
is refused, and the install it was aimed at is left exactly as it was.

Format 3 added the ``collection`` registry records and each note's ``collection_id``. A bundle written before that
carries neither: only a note's recorded ``collection`` NAME. Until P4.4 such a bundle imported through the name path;
from P4.4 ``read_bundle`` refuses it, with a message that says to re-export and names the last release line that
imports it, before ``import_bundle`` registers a collection, writes a note or creates a link. The fixtures are the
shapes the older writers produced (``git show 9edad9ea67:src/nexus/catalog/recovery_bundle.py`` for format 1,
``git show 328bb67294^:...`` for format 2), kept so the refusal is shown on real old bundles, not on a bare header:

* format 1: ``tags`` a comma STRING, ``chroma://`` source URIs, no ``ttl_days``, ``entity_key`` or ``sensitive`` keys;
* format 2 (nexus-6pfgb.38): ``tags`` an ARRAY, ``nx-note://`` URIs, plus ``ttl_days``, ``entity_key`` and ``sensitive``.

Real engine substrate (``t2_service_env``), no registry mocks.
"""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from nexus.aspect_readers import uri_for
from nexus.catalog.factory import make_catalog_reader
from nexus.catalog.recovery_bundle import import_bundle
from nexus.db.http_vector_client import HttpVectorClient
from nexus.errors import RecoveryBundleFormatTooOldError
from tests.catalog.test_rdr229_p39_recovery_bundle_v3 import _label

_OLD_MODEL = "voyage-context-3-1024"      # a source install's model token, other than the target's


def _doc(version: int, collection: str, title: str, *, tags: list[str], category: str = "", **v2_only) -> dict:
    """One ``knowledge_doc`` record as the version's writer produced it: no ``collection_id`` in either."""
    if version == 1:
        assert not v2_only, "format 1 wrote no ttl_days, entity_key or sensitive"
        return {"record": "knowledge_doc", "source_uri": f"chroma://{collection}/{title}", "collection": collection,
                "title": title, "tags": ",".join(tags), "category": category,
                "content": f"p39 v1 body of {title} in {collection}"}
    return {"record": "knowledge_doc", "source_uri": uri_for(collection, title), "collection": collection,
            "title": title, "tags": tags, "category": category, "ttl_days": v2_only.get("ttl_days"),
            "entity_key": v2_only.get("entity_key", ""), "sensitive": False,
            "content": f"p39 v2 body of {title} in {collection}"}


def _link(version: int, from_collection: str, from_title: str, to_collection: str, to_title: str) -> dict:
    def uri(collection, title):
        return f"chroma://{collection}/{title}" if version == 1 else uri_for(collection, title)

    return {"record": "link", "from_source_uri": uri(from_collection, from_title),
            "to_source_uri": uri(to_collection, to_title), "link_type": "relates", "from_span": "", "to_span": "",
            "created_by": "user"}


def _write_bundle(path, version: int, docs: list[dict], links: list[dict]) -> None:
    header = {"format": "nexus-recovery-bundle", "format_version": version, "exported_at": "2026-11-01T00:00:00Z",
              "knowledge_docs": len(docs), "links": len(links), "ghosts_skipped": 0, "notes_incomplete": 0}
    with path.open("w", encoding="utf-8") as f:
        for rec in [header, *docs, *links]:
            f.write(json.dumps(rec) + "\n")


@pytest.mark.integration
@pytest.mark.parametrize("version", [1, 2])
def test_an_older_bundle_is_refused_and_the_target_registers_and_writes_nothing(t2_service_env, tmp_path, version):
    client = HttpVectorClient(tenant=t2_service_env)
    conf_stem, legacy_stem = f"p44v{version}conf", f"p44v{version}legacy"
    conformant = f"knowledge__{conf_stem}__{_OLD_MODEL}__v1"
    legacy = f"knowledge__{legacy_stem}"
    extra = {"ttl_days": 14, "entity_key": f"p44-entity-{version}"} if version == 2 else {}
    bundle = tmp_path / f"v{version}.jsonl"
    _write_bundle(bundle, version, [
        _doc(version, conformant, "c1", tags=["alpha", "one"], category="design", **extra),
        _doc(version, conformant, "c2", tags=[]),
        _doc(version, legacy, "l1", tags=["beta"]),
    ], [
        _link(version, conformant, "c1", conformant, "c2"),
        _link(version, conformant, "c1", legacy, "l1"),
    ])
    reader = make_catalog_reader()
    assert reader is not None
    labels = (_label(client, conf_stem), _label(client, legacy_stem))
    assert all(reader.get_collection(label) is None for label in labels), "the premise: nothing registered yet"

    with patch("nexus.mcp.core._get_t3", return_value=client):
        with pytest.raises(RecoveryBundleFormatTooOldError, match="re-export") as info:
            import_bundle(reader, reader, client, bundle)

    assert info.value.bundle_version == version
    assert all(reader.get_collection(label) is None for label in labels), "a refused bundle registered a collection"
    assert all(client.count(label) == 0 for label in labels), "a refused bundle wrote chunks"
    for label in labels:
        for title in ("c1", "c2", "l1"):
            assert reader.by_source_uri(uri_for(label, title)) is None, "a refused bundle wrote a note"
