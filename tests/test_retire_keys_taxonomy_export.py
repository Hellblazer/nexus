# SPDX-License-Identifier: AGPL-3.0-or-later
"""A retired ``taxonomy__`` collection cannot be backed up with ``nx store export`` (RDR-229 P4.3, nexus-p2m1x.39).

``nx t3 retire-keys`` blocks such a collection and its advice says what to do about it. The advice must not offer an
export: the export reads the live-filtered chunks, a collection no catalog document owns has none, so the file holds a
header and an empty record stream. This test runs the export against the real engine substrate and pins the count, so the advice
cannot drift back to offering a backup that is empty.
"""
from __future__ import annotations

import gzip
import hashlib
import json

from nexus.db.http_vector_client import HttpVectorClient
from nexus.exporter import export_collection
from tests._chunk_seed import seed_chunks_direct


def test_exporting_a_collection_of_ownerless_taxonomy_chunks_writes_no_records(t2_service_env, tmp_path) -> None:
    client = HttpVectorClient(tenant=t2_service_env)
    name = "taxonomy__p39export"
    texts = ["centroid one", "centroid two", "centroid three"]
    chashes = [hashlib.sha256(t.encode()).hexdigest() for t in texts]
    seed_chunks_direct(name, ids=chashes, documents=texts, metadatas=[{"topic_id": i} for i in range(3)])
    assert set(client.existing_ids(name, chashes)) == set(chashes), "control: the three chunks are physically stored"

    out = tmp_path / "taxonomy.nxexp"
    result = export_collection(db=client, collection_name=name, output_path=out)

    with out.open("rb") as f:  # the file is a JSON header line, then a gzip-compressed msgpack stream of records
        header = json.loads(f.readline())
        with gzip.GzipFile(fileobj=f, mode="rb") as gz:
            body = gz.read()
    assert header["collection_name"] == name, "control: the file is this collection's export"
    assert result["exported_count"] == 0, result
    assert body == b"", f"the export of ownerless chunks carried a record stream of {len(body)} bytes"
