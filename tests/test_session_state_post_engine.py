# SPDX-License-Identifier: AGPL-3.0-or-later
"""The session-state post helper against a real engine (RDR-265 Step 5, nexus-9hs8z.7).

The gate jar must carry Phase 1 (the ``session/state`` template and the replace clock restart).
The helper posts over ``POST /v1/tuples/out`` with ``mode: replace`` and the nonce ``state``; a
second post for the same session replaces the first, so the subspace holds one live row per
session, and the clear post's ttl moves the row's expiry to ten minutes.
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path

import pytest

from nexus.db.t2.http_tuple_store import HttpTupleStore
from tests.hooks._ssp_harness import load_helper, write_config

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the helper is POSIX only (perl, tmux)")


def _instant(text: str | None) -> datetime:
    assert text, "the engine rendered no timestamp"
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def test_a_post_lands_one_row_and_the_next_post_replaces_it(
    t2_service_env: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("TMUX", "TMUX_PANE"):
        monkeypatch.delenv(name, raising=False)
    # The helper resolves its engine from the account's config.yml only (nexus-9hs8z.12): a temporary account home names the
    # substrate engine the fixture started, so the test never reads the real account. The store below keeps using the environment.
    assert os.environ.get("NX_SERVICE_URL") and os.environ.get("NX_SERVICE_TOKEN"), "t2_service_env names the engine and its token"
    account = tmp_path / "acct"
    write_config(account / ".config" / "nexus", os.environ["NX_SERVICE_URL"], os.environ["NX_SERVICE_TOKEN"])
    helper = load_helper("_ssp_engine")
    import _audience  # noqa: PLC0415 -- the module the helper imports, from its own directory

    monkeypatch.setattr(_audience, "_ACCOUNT_HOME_OVERRIDE", str(account))
    monkeypatch.setattr(helper, "_enabled", lambda: True)
    monkeypatch.setattr(helper, "_RETRY_DELAYS_S", (0, 0))
    monkeypatch.setattr(helper, "_log_path", lambda: str(tmp_path / "ssp.log"))
    session = f"example-{uuid.uuid4().hex[:10]}"
    store = HttpTupleStore()
    try:
        assert helper.main(["waiting", "1700000000", "0", "%1", "1", session]) == 0
        rows = store.rd("session/state", {"session": session}, n=5)
        assert len(rows) == 1 and rows[0].keys == {"session": session}
        first = json.loads(rows[0].body or "{}")
        assert first["state"] == "waiting" and first["seen"] is False and first["since"] == "2023-11-14T22:13:20Z"
        assert first["session"] == session and isinstance(first["seq"], int)

        assert helper.main(["needs", "1700000100", "1", "%1", "2", session]) == 0
        rows = store.rd("session/state", {"session": session}, n=5)
        assert len(rows) == 1, "mode replace: still one live row for the session"
        second = json.loads(rows[0].body or "{}")
        assert second["state"] == "needs" and second["seen"] is True and second["seq"] >= first["seq"]
        assert (_instant(rows[0].expires_at) - _instant(rows[0].created_at)).total_seconds() == pytest.approx(172800, abs=5), (
            "no ttl on a state other than clear: the 48-hour retention, restarted by the replace"
        )

        assert helper.main(["clear", "1700000200", "0", "%1", "3", session, "600"]) == 0
        rows = store.rd("session/state", {"session": session}, n=5)
        assert len(rows) == 1 and json.loads(rows[0].body or "{}")["state"] == "clear"
        assert (_instant(rows[0].expires_at) - _instant(rows[0].created_at)).total_seconds() == pytest.approx(600, abs=5)
    finally:
        store.close()
