# SPDX-License-Identifier: AGPL-3.0-or-later
"""``tests/_hvc_logging.py`` gives a test the logging state it reads, whatever an earlier test left (nexus-2jomg.7).

Each test here plays the earlier test (the leaker) inside its own body, then enters the helper and reads
the events. The leaker's state is written the way a leak is written, as raw attributes, so no stdlib
``isEnabledFor`` cache clear comes with it. A test that relied on pytest's per-phase ``root.setLevel`` to
wipe that cache would pass without the helper; these do not, because nothing separates the leak from the
helper.
"""

from __future__ import annotations

import logging

import pytest
import structlog
from structlog.testing import capture_logs

import nexus.db.http_vector_client as hvc
from tests._hvc_logging import owned_hvc_logging_state

_LOGGER = logging.getLogger(hvc.__name__)


@pytest.fixture
def _stdlib_logging_restored():
    """Put the module logger's level and the global disable threshold back, through the public calls."""
    level, disable = _LOGGER.level, logging.root.manager.disable
    yield
    _LOGGER.setLevel(level)
    logging.disable(disable)


@pytest.mark.usefixtures("_stdlib_logging_restored")
class TestStdlibState:
    def _emit_warning_through_stdlib(self, monkeypatch) -> None:
        structlog.configure(
            processors=[structlog.stdlib.render_to_log_kwargs],
            wrapper_class=structlog.stdlib.BoundLogger,
            logger_factory=structlog.stdlib.LoggerFactory(),
        )
        hvc._log.warning("hvc_logging_owned_probe")

    def test_a_leaker_that_primed_the_isenabledfor_cache_does_not_hide_the_record(self, monkeypatch):
        # The leaker: the effective level is ERROR, a WARNING check caches False, the level is then
        # written back raw, so the cache keeps the False.
        _LOGGER.setLevel(logging.ERROR)
        assert _LOGGER.isEnabledFor(logging.WARNING) is False
        _LOGGER.level = logging.NOTSET
        with owned_hvc_logging_state(monkeypatch) as records:
            self._emit_warning_through_stdlib(monkeypatch)
        assert [r.msg for r in records] == ["hvc_logging_owned_probe"]

    def test_a_leaker_that_primed_logging_disable_does_not_hide_the_record(self, monkeypatch):
        logging.disable(logging.CRITICAL)
        assert _LOGGER.isEnabledFor(logging.WARNING) is False
        logging.root.manager.disable = logging.NOTSET  # raw: the cached False stays
        with owned_hvc_logging_state(monkeypatch) as records:
            self._emit_warning_through_stdlib(monkeypatch)
        assert [r.msg for r in records] == ["hvc_logging_owned_probe"]

    def test_a_disabled_filtered_logger_still_collects(self, monkeypatch):
        monkeypatch.setattr(_LOGGER, "disabled", True)
        monkeypatch.setattr(_LOGGER, "filters", [lambda record: False])
        with owned_hvc_logging_state(monkeypatch) as records:
            self._emit_warning_through_stdlib(monkeypatch)
        assert [r.msg for r in records] == ["hvc_logging_owned_probe"]

    def test_the_prior_level_and_threshold_come_back_and_the_cache_agrees(self, monkeypatch):
        _LOGGER.setLevel(logging.ERROR)
        logging.disable(logging.NOTSET)
        with owned_hvc_logging_state(monkeypatch):
            assert _LOGGER.isEnabledFor(logging.WARNING) is True
        assert _LOGGER.level == logging.ERROR
        assert logging.root.manager.disable == logging.NOTSET
        # A cache entry cached True inside the block must not survive the restore.
        assert _LOGGER.isEnabledFor(logging.WARNING) is False


class TestStructlogState:
    def test_a_pinned_proxy_does_not_hide_the_events_from_capture_logs(self, monkeypatch):
        # The leaker (tests/_structlog_recorder.py): a method of the module's own lazy proxy bound under a
        # configuration whose processors list is later replaced, left as an instance attribute.
        structlog.configure(processors=[lambda logger, name, event_dict: event_dict["event"]])
        pinned = hvc._log.warning
        monkeypatch.setitem(hvc._log.__dict__, "warning", pinned)
        assert "warning" in hvc._log.__dict__
        with owned_hvc_logging_state(monkeypatch):
            with capture_logs() as logs:
                hvc._log.warning("hvc_logging_owned_probe")
        assert [e["event"] for e in logs] == ["hvc_logging_owned_probe"]

    def test_the_once_per_process_flags_are_down_inside_and_back_after(self, monkeypatch):
        monkeypatch.setattr(hvc, "_skip_existing_deprecation_logged", True)
        monkeypatch.setattr(hvc, "_update_chunks_missing_unreported_logged", True)
        with owned_hvc_logging_state(monkeypatch):
            assert hvc._skip_existing_deprecation_logged is False
            assert hvc._update_chunks_missing_unreported_logged is False
