# SPDX-License-Identifier: AGPL-3.0-or-later
"""The cloud-leg window marker writer, shared by the window tests and the shell-leg tests (nexus-ge349)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def marker(d: Path, wid: str = "w1", at: datetime | None = None, **over: str | timedelta) -> Path:
    """Write a window marker. A ``timedelta`` override is an offset from ``at`` (default: the clock at call time),
    resolved here, when the test runs, never when the module is collected."""
    base = at or now()
    doc = {"window": wid, "scope": "cloud-leg", "tenant": "release-test", "opened_by": "sam",
           "announced": "in the halcyon session", "opened_at": iso(base - timedelta(minutes=5)),
           "expires_at": iso(base + timedelta(hours=2))}
    doc.update({k: iso(base + v) if isinstance(v, timedelta) else v for k, v in over.items()})
    p = d / f"{wid}.window"
    p.write_text("\n".join(f"{k}: {v}" for k, v in doc.items()) + "\n")
    p.chmod(0o600)
    return p
