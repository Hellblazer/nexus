"""A stand-in for a module's structlog ``_log``.

Install it with ``monkeypatch.setattr(mod, "_log", LogRecorder())``. Never
patch a method on the structlog lazy proxy itself
(``monkeypatch.setattr(mod._log, "warning", fn)``): the save reads the method
through the proxy, which binds a concrete logger from the configuration of that
moment, and the undo writes that bound method back as an instance attribute,
pinning the proxy to a stale logger for the rest of the process, so a later
``capture_logs`` never sees the module's events (the order failures of
``tests/db/test_http_vector_client.py``).
"""

from __future__ import annotations


class LogRecorder:
    """Records each call as ``(event, kwargs)`` under its level's list."""

    def __init__(self) -> None:
        self.warnings: list[tuple[str, dict]] = []
        self.debugs: list[tuple[str, dict]] = []
        self.infos: list[tuple[str, dict]] = []
        self.errors: list[tuple[str, dict]] = []

    def warning(self, event, **kw) -> None:
        self.warnings.append((event, kw))

    def debug(self, event, **kw) -> None:
        self.debugs.append((event, kw))

    def info(self, event, **kw) -> None:
        self.infos.append((event, kw))

    def error(self, event, **kw) -> None:
        self.errors.append((event, kw))


def patch_log(monkeypatch, module) -> LogRecorder:
    """Replace ``module._log`` with a fresh recorder for the test and return it."""
    rec = LogRecorder()
    monkeypatch.setattr(module, "_log", rec)
    return rec
