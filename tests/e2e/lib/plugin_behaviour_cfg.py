# SPDX-License-Identifier: AGPL-3.0-or-later
"""The config dir a behaviour-leg probe runs its hook in (RDR-253 Phase 2, nexus-hczdo.2.1).

A probe either runs with a private, empty config dir (``private_cfg``, so the leg can list what the hook left
there) or with one whose identity token file binds the payload's session to an identity (``bind_identity``, so the
mailbox drain and the board hooks, which resolve the identity from the token file, find the leg's mail and entry).
Both name ``NEXUS_CONFIG_DIR``, so a probe that asks for both is refused. The dir is removed whatever the run raises.
"""
from __future__ import annotations

import shutil
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import plugin_behaviour_engine as legeng


@contextmanager
def probe_config(env: dict[str, str], *, private_cfg: bool, bind_identity: str,
                 session_id: str) -> Generator[tuple[dict[str, str], Path | None]]:
    """Yield the probe's env and, for ``private_cfg``, the dir to list for leaked files (None otherwise)."""
    if private_cfg and bind_identity:
        raise ValueError("a probe sets both private_cfg and bind_identity; each names its own NEXUS_CONFIG_DIR")
    if not (private_cfg or bind_identity):
        yield env, None
        return
    prefix = "plugin-behaviour-cfg." if private_cfg else "plugin-behaviour-bound."
    cfg = Path(tempfile.mkdtemp(prefix=prefix, dir=env.get("TMPDIR") or None))
    try:
        if bind_identity:
            legeng.bind_identity(cfg, session_id, bind_identity)
        yield {**env, "NEXUS_CONFIG_DIR": str(cfg)}, (cfg if private_cfg else None)
    finally:
        shutil.rmtree(cfg, ignore_errors=True)
