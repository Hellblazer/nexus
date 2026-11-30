# SPDX-License-Identifier: AGPL-3.0-or-later
"""The project's commit-scope audit command, for the ``nx command-context continuation`` preamble (nexus-sby49).

``conexus/commands/continuation.md`` ships to every user, so it names no script of any one project. A project that keeps an
audit script says so in its tracked ``.nexus/project.json`` (``commit_scope_audit``, RDR-259); the preamble prints that value
under its provenance label, so the model reads it as the project's text and not the plugin's, and nothing here runs it.
"""
from __future__ import annotations

from pathlib import Path

# The text only adds: a helper that cannot be imported gives no block, as the hooks' readers do.
try:
    from nexus.hooks._audience import project_text as _project_text, provenance_label as _provenance_label
except BaseException:  # noqa: BLE001
    def _project_text(payload: object, key: str) -> "str | None":
        return None

    def _provenance_label(key: str, source: str, value: "str | None" = None) -> "str | None":
        return None

__all__ = ["commit_scope_audit_block"]


def commit_scope_audit_block(cwd: Path) -> list[str]:
    """The preamble lines naming the project's audit command under its label, or ``[]`` when the project sets none."""
    try:
        command = _project_text({"cwd": str(cwd)}, "commit_scope_audit")
        label = _provenance_label("commit_scope_audit", "project", command) if command else None
    except BaseException:  # noqa: BLE001 -- preamble builder: degrade to no block rather than crash the command
        return []
    return ["### Commit-scope audit", "", label, ""] if label else []
