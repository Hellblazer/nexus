# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P1.4 (nexus-p2m1x.39, Sam 2026-12-13): a catalog row with a blank ``model_version`` and a
conformant name is refused with ``BlankModelVersionError``. The CLI shows its message, which names the
repair, as one error line and exit 1, never a traceback.

The commands run through ``CliRunner`` against a real ``HttpCatalogClient`` whose transport answers
``/collections/for_tuple`` with the blank row, so the error comes from the real client, not a stub.
"""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

import nexus.catalog.factory as factory
import nexus.corpus as corpus
import nexus.repo_identity as repo_identity
from nexus.catalog.http_catalog_client import HttpCatalogClient
from nexus.cli import main

pytestmark = pytest.mark.usefixtures("cloud_mode")

_MODEL = "voyage-context-3"
_BLANK_ROW = {
    "name": "rdr__1-7__voyage-context-3__v3", "content_type": "rdr", "owner_id": "1-7",
    "embedding_model": _MODEL, "model_version": "", "dimension": 1024,
}


@pytest.fixture
def blank_catalog(monkeypatch: pytest.MonkeyPatch) -> HttpCatalogClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/catalog/collections/for_tuple":
            return httpx.Response(200, json=_BLANK_ROW)
        return httpx.Response(200, json={})

    monkeypatch.setenv("NX_SERVICE_TOKEN", "test-token")
    cat = HttpCatalogClient(base_url="http://127.0.0.1:4599")
    cat._client = httpx.Client(base_url="http://127.0.0.1:4599", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(cat, "owner_for_repo", lambda repo_hash: "1.7")
    monkeypatch.setattr(factory, "make_catalog_reader", lambda **kw: cat)
    monkeypatch.setattr(repo_identity, "_repo_identity", lambda repo: ("nexus", "abc123"))
    monkeypatch.setattr(corpus, "resolve_write_embedding_model", lambda ct, *, collection_exists: _MODEL)
    return cat


def _assert_the_repair_not_a_traceback(result) -> None:
    assert result.exit_code == 1, result.output
    assert "repair-catalog-collection-model-version" in result.output
    assert "rdr__1-7__voyage-context-3__v3" in result.output
    assert "Traceback" not in result.output
    assert type(result.exception) is SystemExit, repr(result.exception)


def test_nx_catalog_collection_name_shows_the_repair(blank_catalog, tmp_path: Path) -> None:
    result = CliRunner().invoke(main, ["catalog", "collection-name", "--content-type", "rdr", "--repo", str(tmp_path)])
    _assert_the_repair_not_a_traceback(result)


def test_nx_index_rdr_shows_the_repair(blank_catalog, tmp_path: Path) -> None:
    (tmp_path / "docs" / "rdr").mkdir(parents=True)
    (tmp_path / "docs" / "rdr" / "rdr-001-x.md").write_text("---\ntitle: x\n---\n\n# x\n", encoding="utf-8")
    result = CliRunner().invoke(main, ["index", "rdr", str(tmp_path)])
    _assert_the_repair_not_a_traceback(result)
