# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P4.3 (nexus-p2m1x.37, Sam's ruling 2026-12-05): the re-embed plan and start calls send ``model_version``.

The engine reads request bodies strictly (an unknown field is a 400), and an engine that predates the field is
exactly one that would 400 on it. So the client sends ``model_version`` only to an engine whose ``GET /version``
``release_version`` is at or above ``REEMBED_MODEL_VERSION_MIN_ENGINE_VERSION``; to any other engine, one it cannot read,
or a tree-built one (``release_version`` null) it sends the body it always sent, and the engine falls back to the
``v<n>`` of the target name the client minted.
"""
from __future__ import annotations

from typing import Any

import pytest

from nexus import reembed_job
from nexus.catalog.engine_writes.floors import REEMBED_MODEL_VERSION_MIN_ENGINE_VERSION
from nexus.db.http_vector_client import HttpVectorClient, VectorServiceError

BASE = "/v1/vectors/reembed"
_FLOOR = ".".join(str(p) for p in REEMBED_MODEL_VERSION_MIN_ENGINE_VERSION)
_BELOW = "0.1.1"


class _Wire:
    def __init__(self) -> None:
        self.posts: list[tuple[str, dict]] = []
        self.version_reads = 0
        self.version: Any = {"release_version": _FLOOR}


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> _Wire:
    w = _Wire()

    def fake_post(path: str, body: dict, *, tenant: str = "default", timeout: float = 120) -> Any:
        w.posts.append((path, body))
        return {}

    def fake_get(path: str, *, tenant: str = "default", timeout: float = 30) -> Any:
        assert path == "/version", path
        w.version_reads += 1
        if isinstance(w.version, Exception):
            raise w.version
        return w.version

    monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
    monkeypatch.setattr("nexus.db.http_vector_client._get", fake_get)
    return w


def test_the_floor_is_a_release_the_client_can_name():
    assert len(REEMBED_MODEL_VERSION_MIN_ENGINE_VERSION) == 3
    assert REEMBED_MODEL_VERSION_MIN_ENGINE_VERSION > (0, 1, 207), "the engine tag after the one published when this landed"


def test_the_target_version_the_client_mints_is_the_one_it_sends():
    name = reembed_job.target_collection_name("docs", "1.7", "voyage-3")
    assert name.endswith(f"__v{reembed_job.TARGET_MODEL_VERSION}")


class TestStart:
    def test_an_engine_at_the_floor_gets_model_version(self, wire):
        HttpVectorClient().reembed_start("docs__s", target_collection="docs__t", model_version=1)
        assert wire.posts == [(f"{BASE}/jobs", {
            "source_collection": "docs__s", "keep_source": False, "force_delete": False,
            "target_collection": "docs__t", "model_version": 1,
        })]

    def test_an_engine_below_the_floor_gets_the_body_it_always_got(self, wire):
        wire.version = {"release_version": _BELOW}
        HttpVectorClient().reembed_start("docs__s", target_collection="docs__t", model_version=1)
        assert wire.posts[0][1] == {
            "source_collection": "docs__s", "keep_source": False, "force_delete": False, "target_collection": "docs__t",
        }

    @pytest.mark.parametrize("version", [
        {"release_version": None}, {}, {"release_version": "not-a-version"}, "not a dict", RuntimeError("down"),
    ], ids=["tree-built", "empty", "unparseable", "not-json-object", "unreachable"])
    def test_an_engine_whose_release_is_unknown_is_not_sent_the_field(self, wire, version):
        wire.version = version
        HttpVectorClient().reembed_start("docs__s", target_collection="docs__t", model_version=1)
        assert "model_version" not in wire.posts[0][1]

    def test_no_model_version_asked_means_no_version_read(self, wire):
        HttpVectorClient().reembed_start("docs__s")
        assert wire.version_reads == 0
        assert "model_version" not in wire.posts[0][1]

    def test_the_release_is_read_once_per_client_when_it_is_known(self, wire):
        client = HttpVectorClient()
        client.reembed_plan("docs__s", model_version=1)
        client.reembed_start("docs__s", model_version=1)
        assert wire.version_reads == 1

    def test_an_unreadable_release_is_asked_again_next_time(self, wire):
        client = HttpVectorClient()
        wire.version = RuntimeError("down")
        client.reembed_start("docs__s", model_version=1)
        wire.version = {"release_version": _FLOOR}
        client.reembed_start("docs__s", model_version=1)
        assert "model_version" not in wire.posts[0][1] and wire.posts[1][1]["model_version"] == 1

    def test_the_re_entry_body_is_the_source_alone(self, wire):
        HttpVectorClient().reembed_reenter("docs__s")
        assert wire.posts == [(f"{BASE}/jobs", {"source_collection": "docs__s"})]
        assert wire.version_reads == 0


_UNKNOWN_FIELD = (
    "POST /v1/vectors/reembed/jobs failed: HTTP 400 unknown field model_version; "
    "allowed: [force_delete, keep_source, source_collection, target_collection, token_cap]"
)


def _refuse_unknown_field_once(wire: _Wire, monkeypatch: pytest.MonkeyPatch, path_suffix: str) -> None:
    """The engine answers the field with the 400 an engine that predates it sends, then accepts the same body without it."""

    def fake_post(path: str, body: dict, *, tenant: str = "default", timeout: float = 120) -> Any:
        wire.posts.append((path, body))
        if "model_version" in body:
            raise VectorServiceError(_UNKNOWN_FIELD, code=400)
        return {"ok": True}

    monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)


class TestEngineThatRefusesTheFieldDespiteTheProbe:
    """The floor is a prediction (provisional until the engine tag is cut), so a 400 naming the field is also an answer."""

    @pytest.mark.parametrize("call", ["start", "plan"])
    def test_a_400_naming_the_field_is_retried_once_without_it(self, wire, monkeypatch, call):
        _refuse_unknown_field_once(wire, monkeypatch, call)
        client = HttpVectorClient()
        result = getattr(client, f"reembed_{call}")("docs__s", target_collection="docs__t", model_version=1)
        assert result == {"ok": True}
        assert len(wire.posts) == 2
        assert "model_version" in wire.posts[0][1] and "model_version" not in wire.posts[1][1]
        assert {k: v for k, v in wire.posts[0][1].items() if k != "model_version"} == wire.posts[1][1]

    def test_the_refusal_is_remembered_so_the_next_call_does_not_send_the_field(self, wire, monkeypatch):
        _refuse_unknown_field_once(wire, monkeypatch, "start")
        client = HttpVectorClient()
        client.reembed_start("docs__s", model_version=1)
        wire.posts.clear()
        client.reembed_plan("docs__s", model_version=1)
        assert len(wire.posts) == 1 and "model_version" not in wire.posts[0][1]

    def test_a_400_about_the_value_is_not_retried(self, wire, monkeypatch):
        def fake_post(path: str, body: dict, *, tenant: str = "default", timeout: float = 120) -> Any:
            wire.posts.append((path, body))
            raise VectorServiceError("HTTP 400 model_version must be a positive integer no greater than 2147483647", code=400)

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        with pytest.raises(VectorServiceError, match="positive integer"):
            HttpVectorClient().reembed_start("docs__s", model_version=1)
        assert len(wire.posts) == 1

    def test_another_400_is_not_retried(self, wire, monkeypatch):
        def fake_post(path: str, body: dict, *, tenant: str = "default", timeout: float = 120) -> Any:
            wire.posts.append((path, body))
            raise VectorServiceError("HTTP 400 unknown field token_cap_x", code=400)

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        with pytest.raises(VectorServiceError):
            HttpVectorClient().reembed_start("docs__s", model_version=1)
        assert len(wire.posts) == 1

    def test_a_400_when_no_field_was_sent_is_not_retried(self, wire, monkeypatch):
        wire.version = {"release_version": _BELOW}

        def fake_post(path: str, body: dict, *, tenant: str = "default", timeout: float = 120) -> Any:
            wire.posts.append((path, body))
            raise VectorServiceError(_UNKNOWN_FIELD, code=400)

        monkeypatch.setattr("nexus.db.http_vector_client._post", fake_post)
        with pytest.raises(VectorServiceError):
            HttpVectorClient().reembed_start("docs__s", model_version=1)
        assert len(wire.posts) == 1


class TestPlan:
    def test_an_engine_at_the_floor_gets_model_version(self, wire):
        HttpVectorClient().reembed_plan("docs__s", target_collection="docs__t", model_version=1)
        assert wire.posts == [(f"{BASE}/plan", {
            "source_collection": "docs__s", "target_collection": "docs__t", "model_version": 1,
        })]

    def test_an_engine_below_the_floor_gets_the_body_it_always_got(self, wire):
        wire.version = {"release_version": _BELOW}
        HttpVectorClient().reembed_plan("docs__s", target_collection="docs__t", model_version=1)
        assert wire.posts[0][1] == {"source_collection": "docs__s", "target_collection": "docs__t"}
