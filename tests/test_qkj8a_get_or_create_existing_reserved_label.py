"""nexus-qkj8a: ``T3Database.get_or_create_collection`` returns a collection that exists whatever its label.

The label rule (:func:`nexus.corpus.validate_collection_name`) gates the CREATION of a label. A legacy collection the
engine keeps under ``retired_no_successor`` (the wire's no-successor marker) or ``c<digits>`` (the engine's minted
form) was refused on every open because the rule ran before the existence check.
"""

from __future__ import annotations

import pytest

from nexus.db.inmemory_vector_store import InMemoryVectorClient
from nexus.db.t3 import T3Database

LEGACY_LABELS = ["retired_no_successor", "c4242", "c007"]


class _ToyEF:
    def __call__(self, input):  # noqa: A002 - the embedding-function protocol's name
        return [[1.0, 0.0, 0.0, 0.0] for _ in input]

    @staticmethod
    def name() -> str:
        return "toy"


def _t3(client: InMemoryVectorClient) -> T3Database:
    return T3Database(_client=client, _ef_override=_ToyEF())


@pytest.mark.parametrize("label", LEGACY_LABELS)
def test_an_existing_collection_is_returned_whatever_its_label(label: str) -> None:
    client = InMemoryVectorClient()
    existing = client.create_collection(label, metadata={"hnsw:space": "cosine"}, embedding_function=_ToyEF())
    existing.add(ids=["k"], documents=["kept"])

    col = _t3(client).get_or_create_collection(label)

    assert col.get(ids=["k"], include=["documents"], sensitivity="include")["documents"] == ["kept"]


@pytest.mark.parametrize("label", LEGACY_LABELS)
def test_a_new_collection_under_such_a_label_is_still_refused(label: str) -> None:
    client = InMemoryVectorClient()
    t3 = _t3(client)

    with pytest.raises(ValueError, match="minted form|reserved"):
        t3.get_or_create_collection(label, strict=False)

    assert not t3.collection_exists(label)


def test_the_other_label_clauses_still_refuse_a_new_label_before_the_conformance_check() -> None:
    t3 = _t3(InMemoryVectorClient())

    with pytest.raises(ValueError, match="'/'"):
        t3.get_or_create_collection("docs__a/b", strict=False)


def _probe_counter(t3: T3Database) -> list[str]:
    """Count the ``collection_exists`` probes *t3* makes (the real method still answers)."""
    probes: list[str] = []
    real = t3.collection_exists

    def counting(name: str) -> bool:
        probes.append(name)
        return real(name)

    t3.collection_exists = counting  # type: ignore[method-assign]
    return probes


@pytest.mark.parametrize("label", LEGACY_LABELS)
def test_opening_an_existing_legacy_label_costs_one_existence_probe(label: str) -> None:
    client = InMemoryVectorClient()
    client.create_collection(label, metadata={"hnsw:space": "cosine"}, embedding_function=_ToyEF())
    t3 = _t3(client)
    probes = _probe_counter(t3)

    t3.get_or_create_collection(label)

    assert probes == [label]


def test_a_label_the_rule_accepts_adds_no_probe_of_its_own() -> None:
    # the strict conformance check probes once, as it did before nexus-qkj8a; the label rule's refusal path adds none
    name = "docs__owner__toy-ef__v1"
    t3 = _t3(InMemoryVectorClient())
    probes = _probe_counter(t3)

    t3.get_or_create_collection(name)

    assert probes == [name]
