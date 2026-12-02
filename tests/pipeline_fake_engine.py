# SPDX-License-Identifier: AGPL-3.0-or-later
"""The in-memory ``/v1/pipeline`` twin moved to ``nexus.db.inmemory_pipeline`` (RDR-223): a PDF dry
run uses it as its buffer, so it is product code now. The stage tests keep their names here.

The dry run waives the engine's collection registry (``ANY_COLLECTION``) because it sends the engine nothing. A stage
test does not: the twin it gets starts with an EMPTY registry and refuses a label it was not given, 422
``unregistered_collection``, as the engine does for a collection nobody registered (nexus-clfse.3). A test names the
labels its writer registers in ``collections=`` (the in-memory counterpart of the seed registration a real writer does
before its first write), or registers one later with ``engine.register(label)``. ``DOCS_TEST`` is the label most of them
share."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime

from nexus.db.http_pipeline_client import HttpPipelineDB
from nexus.db.inmemory_pipeline import (  # noqa: F401 — re-exported for the suites that import them from here
    ANY_COLLECTION,
    InMemoryPipelineEngine,
    _ConflictRunning,
    _StaleRun,
    pipeline_db_over,
)

#: The collection label most stage tests write under.
DOCS_TEST = "docs__test"


def registry_of(collections: Iterable[str]) -> dict[str, int]:
    """``{label: collection_id}`` for *collections*, ids from 1 in the order given."""
    return {label: i for i, label in enumerate(dict.fromkeys(collections), start=1)}


class FakePipelineEngine(InMemoryPipelineEngine):
    """The twin as the stage tests build it: the registry holds *collections* and nothing else until ``register`` is called."""

    def __init__(self, clock: Callable[[], datetime] | None = None, *, collections: Iterable[str] = ()) -> None:
        super().__init__(clock, registered_collections=registry_of(collections))

    def register(self, *labels: str) -> None:
        """Register more labels, as a writer does before its first write to a collection it has not used yet."""
        for label in labels:
            self._registry.setdefault(label, len(self._registry) + 1)  # type: ignore[union-attr]  # a dict, built above


def make_fake_engine_db(
    clock: Callable[[], datetime] | None = None, *, collections: Iterable[str] = (),
) -> tuple[HttpPipelineDB, FakePipelineEngine]:
    """A stage test's buffer: a real ``HttpPipelineDB`` over a strict twin whose registry holds *collections*."""
    engine = FakePipelineEngine(clock, collections=collections)
    return pipeline_db_over(engine), engine
