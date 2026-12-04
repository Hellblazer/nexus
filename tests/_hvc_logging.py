"""Own the logging state ``nexus.db.http_vector_client`` is read through (nexus-2jomg.7).

A test that reads the module's log events (``structlog.testing.capture_logs()``, or a stdlib-routed
structlog configuration and the records it emits) depends on state an earlier test can leave behind. The
state is: a stale bound logger on the module's lazy ``_log`` proxy, the module's two once-per-process
flags, and the stdlib logger's own switches. ``owned_hvc_logging`` gives each test that state from a known
start and puts the shared stdlib parts back afterwards. Import it into a ``conftest.py`` (or a test
module) and apply it with ``pytest.mark.usefixtures``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
import structlog

import nexus.db.http_vector_client as hvc


@contextmanager
def owned_hvc_logging_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[logging.LogRecord]]:
    """Set the logging state described in the module docstring; yield the stdlib records collected.

    The module logs through ``_log = structlog.get_logger(__name__)``, a lazy proxy. A proxy that an
    earlier test left with a stale bound logger (a cached first use, or a method pinned as an instance
    attribute: ``tests/_structlog_recorder.py`` documents the second, and
    ``tests/test_search_per_collection_route.py`` was its leaker, per d4c16946a7) keeps the processors list
    of the configuration it was bound under, which is not the current one, so ``capture_logs`` on a reset
    configuration sees nothing and the same test passes alone and fails after that earlier test. (It is
    not ``cache_logger_on_first_use``: nothing in the repo sets that True, and ``logging_setup.py`` sets it
    False.) A non-empty ``hvc._log.__dict__`` means a pinned proxy. The leaker of the 2026-11-28
    order failure is still unidentified. The two once-per-process flags and the stdlib logger's switches
    (``disabled``, ``logging.disable``, the level, filters) carry the same order hazard.

    So the block starts from: structlog's defaults (the autouse ``_restore_structlog_after_test`` puts the
    session configuration back afterwards), a fresh unbound proxy in the module, both flags down, and a
    stdlib logger that is on and unfiltered, with its own collecting handler, so a test does not depend
    on what is installed on the root logger.

    The level and the global ``logging.disable`` threshold are changed and restored through
    ``Logger.setLevel`` and ``logging.disable``, never as raw attributes: both calls clear the stdlib
    ``isEnabledFor`` cache, and a raw write leaves a stale entry there (a leaker that checked WARNING while
    the root was at ERROR leaves ``False`` cached, and the logger then drops the record whatever level it
    now has).
    """
    structlog.reset_defaults()
    monkeypatch.setattr(hvc, "_log", structlog.get_logger(hvc.__name__))
    monkeypatch.setattr(hvc, "_skip_existing_deprecation_logged", False)
    monkeypatch.setattr(hvc, "_update_chunks_missing_unreported_logged", False)

    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    stdlib_logger = logging.getLogger(hvc.__name__)
    prior_level = stdlib_logger.level
    prior_disable = logging.root.manager.disable
    monkeypatch.setattr(stdlib_logger, "disabled", False)
    monkeypatch.setattr(stdlib_logger, "filters", [])
    monkeypatch.setattr(stdlib_logger, "handlers", [_Collect(level=logging.DEBUG)])
    stdlib_logger.setLevel(logging.DEBUG)
    logging.disable(logging.NOTSET)
    try:
        yield records
    finally:
        stdlib_logger.setLevel(prior_level)
        logging.disable(prior_disable)


@pytest.fixture
def owned_hvc_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[logging.LogRecord]]:
    """``owned_hvc_logging_state`` as a fixture: the stdlib records the module logger emits."""
    with owned_hvc_logging_state(monkeypatch) as records:
        yield records
