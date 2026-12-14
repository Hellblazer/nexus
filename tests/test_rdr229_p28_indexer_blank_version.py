# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P2.8 (nexus-p2m1x.13), engine 0.1.200: the indexer's legacy migration after a rename
registers the target again only when the row carries a version.

A row with a blank version and a conformant name makes ``collection_for`` raise ``BlankModelVersionError``
(nexus-p2m1x.39, Sam 2026-12-13). The migration logs it for that content type and goes on with the others.

``collection_for`` answers a grandfathered row with a blank ``model_version`` as it is
(``model_version`` None). That row already exists, so the post-rename registration is skipped:
it would otherwise send ``model_version=""``, which engine 0.1.200's upsert refuses (P2.5, D1).
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from structlog.testing import capture_logs

import nexus.indexer as indexer
from nexus.catalog.collection_name import BlankModelVersionError, CollectionAttributes, CollectionName
from nexus.db.collection_state import CollectionState

pytestmark = pytest.mark.usefixtures("cloud_mode")

_LEGACY = "code__myproject-cafef00d"
_MODEL = "voyage-code-3"


def _row_attrs(label: str, version: int | None) -> CollectionAttributes:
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
    cat.collection_for.return_value = target
    cat.get_collection.return_value = {"embedding_model": _MODEL}
    t3 = MagicMock()
    t3.collection_exists.return_value = False
    indexer._migrate_legacy_collections(
        tmp_path, cat=cat, t3_db=t3, registry=MagicMock(), writer=MagicMock(),
    )
    return registered


def test_a_row_with_no_readable_version_is_not_registered_again(monkeypatch, tmp_path) -> None:
    registered = _migrate(monkeypatch, tmp_path, _row_attrs("notes-from-2024", None))
    assert registered == [], "the row exists; a re-registration would send model_version ''"


def test_no_registration_ever_sends_a_blank_version(monkeypatch, tmp_path) -> None:
    for target in (_row_attrs("notes-from-2024", None), _row_attrs("notes-from-2024", 3)):
        for call in _migrate(monkeypatch, tmp_path, target):
            assert call["model_version"] != ""


def test_a_row_with_a_version_is_registered_with_it(monkeypatch, tmp_path) -> None:
    """The control: the skip is for the missing version only."""
    registered = _migrate(monkeypatch, tmp_path, _row_attrs("notes-from-2024", 3))
    assert [c["model_version"] for c in registered] == ["v3"]


def test_a_rendered_name_is_registered_with_its_version(monkeypatch, tmp_path) -> None:
    name = CollectionName(content_type="code", owner_id="1-1", embedding_model=_MODEL, model_version=1)
    registered = _migrate(monkeypatch, tmp_path, name)
    assert [c["model_version"] for c in registered] == ["v1"]


# -- a conformant row with a blank version (nexus-p2m1x.39) ---------------------------------------------------------


def _migrate_three(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answers: dict) -> tuple[dict, list[dict], list[dict]]:
    """Run the migration over the real ``("code", "docs", "rdr")`` tuple. *answers* maps a content type to
    what ``collection_for`` answers for it (an exception is raised). Returns the result map, the
    registrations and the captured log events."""
    legacy = {ct: f"{ct}__myproject-cafef00d" for ct in ("code", "docs", "rdr")}
    registered: list[dict] = []
    monkeypatch.setattr(indexer, "_migration_source_candidates", lambda repo, ct: [legacy[ct]])
    monkeypatch.setattr("nexus.repo_identity._repo_identity", lambda r: ("myproject", "cafef00d"))
    monkeypatch.setattr(
        "nexus.db.collection_state.probe_collection_state",
        lambda t3, name: CollectionState.PRESENT if name in legacy.values() else CollectionState.ABSENT,
    )
    monkeypatch.setattr("nexus.collection_rename.rename_collection_data_plane", lambda *a, **k: None)
    monkeypatch.setattr(
        "nexus.corpus.ensure_collection_registered",
        lambda name, *, registrar, kwargs: registered.append({"name": name, **kwargs}),
    )

    def collection_for(*, content_type, owner, embedding_model, bump=False):
        answer = answers[content_type]
        if isinstance(answer, Exception):
            raise answer
        return answer

    cat = MagicMock()
    cat.owner_for_repo.return_value = "1.1"
    cat.collection_for.side_effect = collection_for
    cat.get_collection.return_value = {"embedding_model": _MODEL}
    t3 = MagicMock()
    t3.collection_exists.return_value = False
    with capture_logs() as logs:
        result = indexer._migrate_legacy_collections(
            tmp_path, cat=cat, t3_db=t3, registry=MagicMock(), writer=MagicMock(),
        )
    return result, registered, logs


def _name(ct: str) -> CollectionName:
    return CollectionName(content_type=ct, owner_id="1-1", embedding_model=_MODEL, model_version=1)


def test_a_blank_row_for_one_content_type_does_not_stop_the_others(monkeypatch, tmp_path) -> None:
    blank = BlankModelVersionError("docs__1-1__bge-base-en-v15-768__v1")
    result, registered, logs = _migrate_three(
        monkeypatch, tmp_path, {"code": _name("code"), "docs": blank, "rdr": _name("rdr")},
    )
    assert sorted(result) == ["code", "rdr"], "the docs refusal did not discard the other types' results"
    assert sorted(c["content_type"] for c in registered) == ["code", "rdr"]
    (event,) = [e for e in logs if e["event"] == "phase4_migration_blank_model_version"]
    assert event["content_type"] == "docs" and event["log_level"] == "warning"
    assert "repair-catalog-collection-model-version" in event["error"]


def test_a_blank_row_on_the_first_content_type_still_migrates_the_last(monkeypatch, tmp_path) -> None:
    blank = BlankModelVersionError("code__1-1__bge-base-en-v15-768__v1")
    result, registered, logs = _migrate_three(
        monkeypatch, tmp_path, {"code": blank, "docs": _name("docs"), "rdr": _name("rdr")},
    )
    assert sorted(result) == ["docs", "rdr"]
    assert [c["content_type"] for c in registered] == ["docs", "rdr"]
    assert [e["content_type"] for e in logs if e["event"] == "phase4_migration_blank_model_version"] == ["code"]

