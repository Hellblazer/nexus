# SPDX-License-Identifier: AGPL-3.0-or-later
"""The in-memory ``/v1/pipeline`` twin moved to ``nexus.db.inmemory_pipeline`` (RDR-223): a PDF dry
run uses it as its buffer, so it is product code now. The stage tests keep their names here.

The dry run waives the engine's collection registry (``ANY_COLLECTION``) because it sends the engine nothing. A stage
test does not: the twin it gets refuses a label its registry lacks, 422 ``unregistered_collection``, as the engine does
(nexus-clfse.3). A stage test drives the indexer past a faked catalog, so the registry the factory builds by default
is a :class:`RegisteringRegistry`: a label is registered the first time the writer names it, as the real writer registers
it before its first write, and ``registry.registered`` says which. A test of the refusal passes a plain dict."""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from datetime import datetime

from nexus.db.http_pipeline_client import HttpPipelineDB
from nexus.db.inmemory_pipeline import (  # noqa: F401 — re-exported for the suites that import them from here
    ANY_COLLECTION,
    InMemoryPipelineEngine,
    _ConflictRunning,
    _StaleRun,
    make_in_memory_pipeline_db,
)


class RegisteringRegistry(Mapping[str, int]):
    """A registry that holds every label a writer asks about: the first ask mints it the next id and records it."""

    def __init__(self) -> None:
        self.registered: dict[str, int] = {}

    def __getitem__(self, label: str) -> int:
        return self.registered.setdefault(label, len(self.registered) + 1)

    def __contains__(self, label: object) -> bool:
        return isinstance(label, str)

    def __iter__(self) -> Iterator[str]:
        return iter(self.registered)

    def __len__(self) -> int:
        return len(self.registered)


class FakePipelineEngine(InMemoryPipelineEngine):
    """The twin as the stage tests build it: ``registered_collections`` defaults to a :class:`RegisteringRegistry`."""

    def __init__(
        self, clock: Callable[[], datetime] | None = None, *, registered_collections: Mapping[str, int] | None = None,
    ) -> None:
        super().__init__(
            clock, registered_collections=RegisteringRegistry() if registered_collections is None else registered_collections)


def make_fake_engine_db(
    clock: Callable[[], datetime] | None = None, *, registered_collections: Mapping[str, int] | None = None,
) -> tuple[HttpPipelineDB, InMemoryPipelineEngine]:
    """``make_in_memory_pipeline_db`` for a stage test: a registering registry unless the test passes its own."""
    return make_in_memory_pipeline_db(
        clock, registered_collections=RegisteringRegistry() if registered_collections is None else registered_collections)
