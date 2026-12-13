# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P2.8 (nexus-p2m1x.13), engine 0.1.200: the indexer's legacy migration never registers a
target with a blank ``model_version``, which engine 0.1.200's upsert refuses (P2.5, D1).

A registered row with a blank ``model_version`` used to be answered by ``collection_for`` with no
version, and the post-rename registration was skipped. Since nexus-p2m1x.39 (Sam 2026-12-13)
``collection_for`` raises ``BlankModelVersionError`` for such a row, so the migration stops before
it renames or registers anything; its caller (``index_repository``) logs ``phase4_migration_failed``.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

import nexus.indexer as indexer
from nexus.catalog.collection_name import BlankModelVersionError, CollectionAttributes, CollectionName
from nexus.db.collection_state import CollectionState

pytestmark = pytest.mark.usefixtures("cloud_mode")

_LEGACY = "code__myproject-cafef00d"
_MODEL = "voyage-code-3"


def _row_attrs(label: str, version: int) -> CollectionAttributes:
    return CollectionAttributes(
        collection_id=None, label=label, content_type="code", owner_id="1-1",
        embedding_model=_MODEL, model_version=version, dimension=None, lifecycle_state=None,
    )


def _migrate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, target) -> list[dict]:
    """Run the migration for ``code`` with *target* as ``collection_for``'s answer; return the
    kwargs of every ``ensure_collection_registered`` call."""
    registered: list[dict] = []
    monkeypatch.setattr(indexer, "_MIGRATION_CONTENT_TYPES", ("code",))
    monkeypatch.setattr(indexer, "_migration_source_candidates", lambda repo, ct: [_LEGACY])
    monkeypatch.setattr("nexus.repo_identity._repo_identity", lambda r: ("myproject", "cafef00d"))
    monkeypatch.setattr(
        "nexus.db.collection_state.probe_collection_state",
        lambda t3, name: CollectionState.PRESENT if name == _LEGACY else CollectionState.ABSENT,
    )
    monkeypatch.setattr("nexus.collection_rename.rename_collection_data_plane", lambda *a, **k: None)
    monkeypatch.setattr(
        "nexus.corpus.ensure_collection_registered",
        lambda name, *, registrar, kwargs: registered.append({"name": name, **kwargs}),
    )
    cat = MagicMock()
    cat.owner_for_repo.return_value = "1.1"
    if isinstance(target, Exception):
        cat.collection_for.side_effect = target
    else:
        cat.collection_for.return_value = target
    cat.get_collection.return_value = {"embedding_model": _MODEL}
    t3 = MagicMock()
    t3.collection_exists.return_value = False
    indexer._migrate_legacy_collections(
        tmp_path, cat=cat, t3_db=t3, registry=MagicMock(), writer=MagicMock(),
    )
    return registered


def test_a_row_with_a_blank_version_stops_the_migration_and_registers_nothing(monkeypatch, tmp_path) -> None:
    registered: list[dict] = []
    with pytest.raises(BlankModelVersionError, match="repair-catalog-collection-model-version"):
        registered = _migrate(monkeypatch, tmp_path, BlankModelVersionError("notes-from-2024"))
    assert registered == [], "nothing was registered before the refusal"


def test_no_registration_ever_sends_a_blank_version(monkeypatch, tmp_path) -> None:
    for target in (_row_attrs("notes-from-2024", 3), CollectionName(
        content_type="code", owner_id="1-1", embedding_model=_MODEL, model_version=1,
    )):
        calls = _migrate(monkeypatch, tmp_path, target)
        assert calls
        for call in calls:
            assert call["model_version"] != ""


def test_a_row_with_a_version_is_registered_with_it(monkeypatch, tmp_path) -> None:
    """The control: the skip is for the missing version only."""
    registered = _migrate(monkeypatch, tmp_path, _row_attrs("notes-from-2024", 3))
    assert [c["model_version"] for c in registered] == ["v3"]


def test_a_rendered_name_is_registered_with_its_version(monkeypatch, tmp_path) -> None:
    name = CollectionName(content_type="code", owner_id="1-1", embedding_model=_MODEL, model_version=1)
    registered = _migrate(monkeypatch, tmp_path, name)
    assert [c["model_version"] for c in registered] == ["v1"]
