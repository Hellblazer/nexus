# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local receipts for the packaged mailbox procedure emitted by Codex SessionStart.

This module is imported by the SessionStart hook on every Codex start, so it is a sibling of the ``nexus.codex_wake`` package
and not inside it (the package ``__init__`` runs first and pulls the engine clients), and ``structlog`` is imported only
where a failure is logged (``tests/hooks/test_hook_runtime_thin.py``).
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from nexus._winsec import make_user_dir

def nexus_config_dir() -> Path:
    """``nexus.config.nexus_config_dir()``, restated: that module imports structlog (about 50 ms) and a SessionStart hook runs
    on every Codex start. ``tests/test_codex_wake_context.py`` pins the two to the same answer."""
    override = os.environ.get("NEXUS_CONFIG_DIR", "").strip()
    return Path(override) if override else Path.home() / ".config" / "nexus"


_DIGEST_HEX = 64
#: Three sha256 digests, ``<content>.<copy>.<install>``: the procedure's bytes, the resolved path of its cached copy and the
#: ``sys.prefix`` of the nx that wrote the receipt. They are separate so a mismatch can say which one moved.
_FINGERPRINT_LEN = 3 * _DIGEST_HEX + 2


def _warn(event: str) -> None:
    import structlog  # noqa: PLC0415 -- deferred: structlog costs ~60 ms and this runs on the failure path only

    structlog.get_logger(__name__).warning(event, exc_info=True)


def _digest(*parts: bytes) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part)
    return digest.hexdigest()


def read_policy(root: Path | None) -> tuple[str, str]:
    """Return the bounded procedure and a fingerprint of its specific cached copy.

    The fingerprint holds no modification time: the content digest already covers a changed file, so an mtime term only
    turned a harmless re-extraction of the same bytes into a stopped watcher.
    """
    if root is None:
        return "", ""
    path = root / "hooks" / "mail-wake.md"
    try:
        with path.open("rb") as stream:
            data = stream.read(4097)
        if len(data) > 4096 or not (text := data.decode("utf-8").strip()):
            return "", ""
    except (OSError, UnicodeError):
        return "", ""
    try:
        parts = (_digest(data), _digest(str(path.resolve()).encode()), _digest(str(Path(sys.prefix).resolve()).encode()))
    except Exception:  # noqa: BLE001 -- a receipt problem must not cost the thread its procedure text
        _warn("codex_wake_fingerprint_failed")
        return text, ""
    return text, ".".join(parts)


def _receipt_path(thread: object) -> Path | None:
    if not isinstance(thread, str):
        return None
    try:
        if str(UUID(thread)) == thread:
            return nexus_config_dir() / "codex-mail-wake-context" / thread
    except ValueError:
        pass
    return None


def record(thread: object, fingerprint: str) -> None:
    """Record the hook's output for this thread, clearing old evidence on an empty output.

    Never raises: a failure here (no home directory, an unwritable config directory) leaves the thread without a receipt,
    which wake refuses, and the rest of the SessionStart output stays available.
    """
    try:
        path = _receipt_path(thread)
        if path is None or (not fingerprint and not path.is_file()):
            return
        make_user_dir(path.parent)
        stream = NamedTemporaryFile(dir=path.parent, delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                stream.write(fingerprint.encode("ascii"))
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 -- see the docstring
        _warn("codex_wake_receipt_failed")


def compare(thread: str, fingerprint: str) -> str | None:
    """None when the thread's receipt is for this copy and install, else why not: ``missing``, ``install``, ``copy`` or ``content``."""
    path = _receipt_path(thread)
    if path is None or not fingerprint:
        return "missing"
    try:
        with path.open("rb") as stream:
            held = stream.read(_FINGERPRINT_LEN + 1).decode("ascii")
    except (OSError, UnicodeError):
        return "missing"
    if held == fingerprint:
        return None
    have, want = held.split("."), fingerprint.split(".")
    if len(have) != 3 or len(want) != 3:
        return "content"
    # the install is named first: after nx is reinstalled every receipt differs there, whatever else did or did not change
    for reason, index in (("install", 2), ("copy", 1), ("content", 0)):
        if have[index] != want[index]:
            return reason
    return "content"


def matches(thread: str, fingerprint: str) -> bool:
    """Check the exact receiving thread and installed copy without inspecting its transcript."""
    return compare(thread, fingerprint) is None
