# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local receipts for the packaged mailbox procedure emitted by Codex SessionStart."""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from nexus._winsec import make_user_dir
from nexus.config import nexus_config_dir


def read_policy(root: Path | None) -> tuple[str, str]:
    """Return the bounded procedure and a fingerprint of its specific cached copy."""
    if root is None:
        return "", ""
    path = root / "hooks" / "mail-wake.md"
    try:
        with path.open("rb") as stream:
            data = stream.read(4097)
            mtime_ns = os.fstat(stream.fileno()).st_mtime_ns
        if len(data) <= 4096 and (text := data.decode("utf-8").strip()):
            digest = hashlib.sha256(data)
            digest.update(f"\0{path.resolve()}\0{mtime_ns}\0{Path(sys.prefix).resolve()}".encode())
            return text, digest.hexdigest()
    except (OSError, UnicodeError):
        pass
    return "", ""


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
    """Record the hook's output for this thread, clearing old evidence on an empty output."""
    path = _receipt_path(thread)
    if path is None or (not fingerprint and not path.is_file()):
        return
    try:
        make_user_dir(path.parent)
        stream = NamedTemporaryFile(dir=path.parent, delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                stream.write(fingerprint.encode("ascii"))
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    except OSError:
        # Wake refuses a missing receipt. Keep the rest of the SessionStart output available.
        return


def matches(thread: str, fingerprint: str) -> bool:
    """Check the exact receiving thread and installed copy without inspecting its transcript."""
    path = _receipt_path(thread)
    if path is None or not fingerprint:
        return False
    try:
        with path.open("rb") as stream:
            return stream.read(65) == fingerprint.encode("ascii")
    except OSError:
        return False
