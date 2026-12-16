# SPDX-License-Identifier: AGPL-3.0-or-later
"""``mailbox_peek`` against a real engine (RDR-268 Step 4, nexus-c6t9v.1.9): two identities, the real client path.

Rows of the identity journeys (tests/identity/test_identity_engine_journeys.py); this module holds no test and mints no
tenant. The engine's own refusals (stale generation, ended seat, a subspace in the body) are pinned by the engine's
``IdentityMailboxPeekTest``; what these rows add is the client against that engine: the token the client sends, the cursor,
the restart, and that nothing but references reaches the text.
"""
from __future__ import annotations

import json
import os
import time

import httpx
import pytest

from nexus.db.t2.http_tuple_store import HttpTupleStore
from nexus.identity import token_header
from nexus.identity.token_file import read_token_file, token_path
from nexus.mcp import mail_peek as mp
from tests.identity.conftest import World

CANARY = "RDR268_BODY_CANARY_do_not_surface"


def _version_flag(world: World, timeout: float) -> bool:
    got = httpx.get(f"{world.base_url}/version", timeout=timeout,
                    headers={"Authorization": f"Bearer {os.environ['NX_SERVICE_TOKEN']}"}).json()
    return got.get("mailbox_peek_supported") is True


def row_a_peek_shows_the_owner_references_only_and_never_what_another_identity_holds(world: World) -> None:
    world.now = time.time()
    with pytest.MonkeyPatch.context() as monkeypatch:
        alpha, beta = world.seat("alpha"), world.seat("beta")
        for pid, name, session in ((100, "alpha", "s1"), (200, "beta", "s2")):
            world.process(pid, name=name)
            world.hook(pid, "startup", session)
        paths = {alpha: token_path(world.identity_dir, 100, 100_000), beta: token_path(world.identity_dir, 200, 200_000)}
        for identity, path in paths.items():
            held = read_token_file(path)
            assert held is not None and held.token, f"the engine issued {identity} no identity token (Step 2): a gate never passes vacuously"
        store = HttpTupleStore(base_url=world.base_url, tenant="default", _token=os.environ["NX_SERVICE_TOKEN"])
        calls: list[str] = []
        real_post = store._post

        def counted(path, payload, **kw):
            calls.append(path)
            return real_post(path, payload, **kw)

        monkeypatch.setattr(store, "_post", counted)
        who = {"id": alpha}

        def as_identity(identity: str | None) -> None:
            who["id"] = identity
            monkeypatch.setattr(token_header, "_discover", lambda: paths.get(identity) if identity else None)
            token_header.reset_for_tests()

        def deps(identity: str | None, scope: str) -> mp.Deps:
            as_identity(identity)
            return mp.Deps(scope=lambda: scope, token=token_header.verified_current,
                           capability=lambda t: _version_flag(world, t),
                           read=lambda payload, t: store._post("/mailbox_peek", payload, mutates=False, timeout=t),
                           identity_of=lambda: (lambda session: ""))

        def peek(identity: str | None, scope: str) -> str:
            raw = mp.peek(deps(identity, scope))
            return json.loads(raw)["hookSpecificOutput"]["additionalContext"] if raw else ""    # nothing to say is empty tool text

        mp.reset_for_tests()
        try:
            as_identity(beta)
            for n in (1, 2):                                       # beta writes two messages to alpha, and one to itself
                store.out(f"mailbox/{alpha}", {"to": alpha}, {"from": beta, "kind": "t"}, f"{CANARY} {n}", nonce=f"{world.tag}-a{n}")
            store.out(f"mailbox/{beta}", {"to": beta}, {"from": beta, "kind": "t"}, f"{CANARY} own", nonce=f"{world.tag}-b1")
            as_identity(alpha)
            first = peek(alpha, "thread:alpha")
            assert first.count(mp.REFERENCE_PREFIX) == 2 and CANARY not in first, first
            assert f"from {beta}" in first, "the claimed sender is named"
            assert peek(alpha, "thread:alpha") == "", "the cursor moved past what the thread was shown"
            theirs = peek(beta, "thread:beta")
            assert theirs.count(mp.REFERENCE_PREFIX) == 1 and CANARY not in theirs
            ours = {line.rsplit(mp.REFERENCE_PREFIX, 1)[1].split()[0] for line in first.splitlines() if mp.REFERENCE_PREFIX in line}
            assert not ours & {line.rsplit(mp.REFERENCE_PREFIX, 1)[1].split()[0] for line in theirs.splitlines()
                               if mp.REFERENCE_PREFIX in line}, "beta never sees alpha's references"
            # another identity cannot aim the read at alpha's mailbox: the route takes the token's own mailbox and only `since`
            as_identity(beta)
            with pytest.raises(Exception) as aimed:
                store._post("/mailbox_peek", {"subspace": f"mailbox/{alpha}"}, mutates=False, timeout=1.5)
            assert "400" in str(aimed.value) or "subspace" in str(aimed.value).lower()
            # a restart: the cursor is in memory, so pending mail is shown again once
            mp.reset_for_tests()
            again = peek(alpha, "thread:alpha")
            assert again.count(mp.REFERENCE_PREFIX) == 2, "pending mail is shown again after a restart"
            assert peek(alpha, "thread:alpha") == ""
            # no token: the fixed notice, and the engine is not asked
            mp.reset_for_tests()
            before = len(calls)
            assert peek(None, "thread:none") == mp.NOTICE_UNCHECKED
            assert len(calls) == before, "no network call without a token"
        finally:
            mp.reset_for_tests()
            token_header.reset_for_tests()


ROWS = (
    row_a_peek_shows_the_owner_references_only_and_never_what_another_identity_holds,
)
