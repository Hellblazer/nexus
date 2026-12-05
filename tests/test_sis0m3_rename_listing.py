# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-sis0m.3 (shakeout 7.64.1 Surface F F9): after ``nx collection rename
A B``, ``collection list`` showed A with 0 chunks and ``collection info A``
said "collection not found". The engine keeps A's catalog row as a retired
tombstone on purpose (nexus-cecqy); the client listed it as a live collection.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest
from click.testing import CliRunner

from nexus.cli import main
from nexus.db.http_vector_client import HttpVectorClient

pytestmark = pytest.mark.integration

_OLD = "docs__sis0m3-old__bge-base-en-v15-768__v1"
_NEW = "docs__sis0m3-new__bge-base-en-v15-768__v1"


def test_a_renamed_collection_is_not_listed_as_live(t2_service_env, tmp_path):
    from nexus.doc_indexer import index_markdown

    client = HttpVectorClient(tenant=t2_service_env)
    md = tmp_path / "sis0m3.md"
    md.write_text("# sis0m3\n\n" + " ".join(f"sis0m3 sentence {j}." for j in range(60)))
    assert index_markdown(md, corpus="sis0m3", t3=client, collection_name=_OLD)

    runner = CliRunner()
    with patch("nexus.commands.collection._t3", return_value=client):
        renamed = runner.invoke(main, ["collection", "rename", _OLD, _NEW])
        assert renamed.exit_code == 0, renamed.output

        listed = runner.invoke(main, ["collection", "list"])
        listed_all = runner.invoke(main, ["collection", "list", "--all"])
        info_old = runner.invoke(main, ["collection", "info", _OLD])

    assert listed.exit_code == 0, listed.output
    names = [ln.split()[0] for ln in listed.output.splitlines()[1:] if ln.strip()]
    assert _NEW in names, listed.output
    assert _OLD not in names, listed.output

    # RDR-229 P3.7 / P4.0: a fresh store has latched gate 3, so the rename is the one-row rename and the registry keeps no tombstone
    # for the old label: ``--all`` lists nothing under it and ``info`` on it is the plain "not found" it is, the collection having
    # been renamed in place. (On a store that has not latched, the tombstone stays and both name the successor; the stub test
    # below pins that listing.)
    assert listed_all.exit_code == 0, listed_all.output
    assert _NEW in listed_all.output, listed_all.output
    assert not any(ln.startswith(_OLD) for ln in listed_all.output.splitlines()), listed_all.output
    assert info_old.exit_code != 0
    assert "not found" in info_old.output, info_old.output
    # the hint a person reads after typing the old label (commands/collection.py info_cmd): the one-row rename leaves nothing under
    # it, so the message says so and names where to look, instead of a bare "not found"
    assert "use: nx collection list" in info_old.output, info_old.output
    assert "leaves no row under its old name" in info_old.output, info_old.output


def test_a_collection_renamed_away_and_back_keeps_its_id_and_its_rows_under_the_first_label(t2_service_env, tmp_path):
    """RDR-229 P4.0: rows follow the collection id and a rename moves nothing, so A -> B -> A is the same collection
    answering to A again: same id, the chunks it held, readable under A, and nothing left listed under B."""
    from nexus.catalog.http_catalog_client import HttpCatalogClient
    from nexus.doc_indexer import index_markdown

    client = HttpVectorClient(tenant=t2_service_env)
    label_a = "docs__sis0m3-back-a__bge-base-en-v15-768__v1"
    label_b = "docs__sis0m3-back-b__bge-base-en-v15-768__v1"
    md = tmp_path / "sis0m3-back.md"
    md.write_text("# sis0m3 back\n\n" + " ".join(f"sis0m3 back sentence {j}." for j in range(60)))
    assert index_markdown(md, corpus="sis0m3-back", t3=client, collection_name=label_a)

    def row(label):
        with HttpCatalogClient() as cat:
            return cat.get_collection(label)

    first = row(label_a)
    assert first is not None and isinstance(first["collection_id"], int)
    held = next(c["count"] for c in client.list_collections() if c["name"] == label_a)
    assert held > 0

    runner = CliRunner()
    with patch("nexus.commands.collection._t3", return_value=client):
        away = runner.invoke(main, ["collection", "rename", label_a, label_b])
        assert away.exit_code == 0, away.output
        assert row(label_a) is None and row(label_b)["collection_id"] == first["collection_id"]
        back = runner.invoke(main, ["collection", "rename", label_b, label_a])
        assert back.exit_code == 0, back.output

    again = row(label_a)
    assert again is not None and again["collection_id"] == first["collection_id"], "a rename back is the same collection"
    assert row(label_b) is None
    names = {c["name"]: c["count"] for c in client.list_collections()}
    assert names.get(label_a) == held, names
    assert label_b not in names, names


def test_a_retired_name_still_holding_chunks_stays_listed(monkeypatch):
    """Critique of e91a9daed: only an EMPTY tombstone is hidden. One that holds
    chunks (written after the rename, or never fully moved) must stay visible in
    plain ``list``, labelled with its successor."""
    from types import SimpleNamespace

    import nexus.commands.collection as coll

    listed = [
        {"name": _NEW, "count": 3, "stored_count": 3},
        {"name": _OLD, "count": 0, "stored_count": 2},
    ]
    monkeypatch.setattr(coll, "_t3", lambda: SimpleNamespace(list_collections=lambda strict=False: listed))
    rows = {
        _NEW: {"name": _NEW, "superseded_by": "", "lifecycle_state": "live"},
        _OLD: {"name": _OLD, "superseded_by": _NEW, "lifecycle_state": "live"},
    }
    monkeypatch.setattr(coll, "_catalog_collection_rows", lambda: (rows, ""))

    out = CliRunner().invoke(main, ["collection", "list"])
    assert out.exit_code == 0, out.output
    old_line = next(ln for ln in out.output.splitlines() if ln.startswith(_OLD))
    assert f"superseded->{_NEW}" in old_line, out.output


def test_a_renamed_note_keeps_one_identity_under_the_new_name(t2_service_env, tmp_path):
    """Engine half (Surface F F9): after renaming a knowledge collection, the new
    row carries the new subject as its owner, the note's source_uri names the
    new collection, and re-putting the same title into it updates that note
    rather than minting a second document."""
    from nexus.aspect_readers import uri_for
    from nexus.catalog.factory import make_catalog_reader
    from nexus.corpus import t3_collection_name

    client = HttpVectorClient(tenant=t2_service_env)
    note = tmp_path / "rn-note.md"
    note.write_text("sis0m3 renamed note body, one identity across a rename")

    def _put(subject: str):
        with patch("nexus.commands.store._t3", return_value=client):
            return CliRunner().invoke(main, ["store", "put", str(note), "-c", subject, "-t", "rn-note"])

    assert (r := _put("sis0m3-src")).exit_code == 0, r.output
    # RDR-229 P3.8: the subject's collection is a label the engine minted (c<id>), found by its row through the process
    # client (a client built under the minted tenant's name answers no row, nexus-fryrd); the target is the conformant
    # name of the new subject in the row's model, so the rename moves the subject as before.
    from nexus.db.http_vector_client import get_http_vector_client

    old = t3_collection_name("sis0m3-src", t3=get_http_vector_client())
    new = f"knowledge__sis0m3-dst__{make_catalog_reader().get_collection(old)['embedding_model']}__v1"
    with patch("nexus.commands.collection._t3", return_value=client):
        renamed = CliRunner().invoke(main, ["collection", "rename", old, new])
    assert renamed.exit_code == 0, renamed.output

    reader = make_catalog_reader()
    assert reader is not None
    row = next(c for c in reader.list_collections() if c.get("name") == new)
    assert row.get("owner_id") == "sis0m3-dst", row
    doc = reader.by_source_uri(uri_for(new, "rn-note"))
    assert doc is not None, "the note's source_uri still names the old collection"
    assert doc.physical_collection == new
    assert reader.by_source_uri(uri_for(old, "rn-note")) is None

    assert (r := _put("sis0m3-dst")).exit_code == 0, r.output
    titled = [d for d in reader.list_by_collection(new) if d.title == "rn-note"]
    assert len(titled) == 1, [(d.tumbler, d.source_uri) for d in titled]
