# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-253 Step 5: an identity-shaped ``from`` is labelled by what the stamped session is bound to.

``mailbox_send`` lets a sender put its own identity in ``from`` (the guard accepts it), but the engine stamps only
the session id, so a receiver comparing ``from`` to the stamp called every such message "unverified". The receiver
now asks which identity the stamped session is bound to (a local file or a live engine session): the same identity is no
label; another identity, or no binding it can read, stays ``unverified``.
"""
from __future__ import annotations

import importlib.util
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest

from nexus.mcp.channel import ChannelWaiter, TupleRow, _mailbox_notification_content, _row_case
from nexus.tuple_sender import CASE_MISMATCH, CASE_UNRESOLVED, UNVERIFIED, sender_case, sender_label

SENDER_SESSION = "3f2a9c1e-5b7d-4e8a-9c21-0a1b2c3d4e5f"
SCRIPTS = Path(__file__).resolve().parents[2] / "conexus" / "hooks" / "scripts"


def _bound(session: str, identity: str):
    return lambda s: identity if s == session else ""


def test_an_identity_from_that_the_stamped_session_is_bound_to_earns_no_label() -> None:
    bound = _bound(SENDER_SESSION, "i12")
    assert sender_case("i12", SENDER_SESSION, identity_of=bound) is None
    assert sender_label("i12", SENDER_SESSION, identity_of=bound) is None


@pytest.mark.parametrize("claim", ["i13", "i1", "I12", "i12x", "i"])
def test_another_identity_or_an_unresolved_binding_stays_unverified(claim: str) -> None:
    assert sender_case(claim, SENDER_SESSION, identity_of=_bound(SENDER_SESSION, "i12")) == CASE_MISMATCH
    assert sender_label(claim, SENDER_SESSION, identity_of=_bound(SENDER_SESSION, "i12")) == UNVERIFIED


def test_an_identity_from_with_no_resolver_or_a_failing_one_is_unverified() -> None:
    def boom(_session: str) -> str:
        raise OSError("no token files here")

    assert sender_case("i12", SENDER_SESSION) == CASE_UNRESOLVED
    assert sender_case("i12", SENDER_SESSION, identity_of=boom) == CASE_UNRESOLVED
    assert sender_case("i12", SENDER_SESSION, identity_of=lambda _s: "") == CASE_UNRESOLVED


def test_the_resolver_is_asked_only_for_an_identity_shaped_claim_under_a_canonical_stamp() -> None:
    asked: list[str] = []

    def spy(session: str) -> str:
        asked.append(session)
        return "i12"

    sender_case("peer-a", SENDER_SESSION, identity_of=spy)
    sender_case("i12", "not-a-uuid", identity_of=spy)
    sender_case("i12", None, identity_of=spy)
    assert asked == [], "no file read for a claim that is not an identity, or a stamp that is not a session"


def _token_file(config_dir: Path, identity: str, session: str) -> None:
    directory = config_dir / "identity"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "1.1.token").write_text(
        json.dumps({"identity": identity, "generation": 1, "pid": 1, "started_at": 1,
                    "session_id": session, "session_ids": [session]}), encoding="utf-8")


def _drain_module(renderer: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The drain hook's ``_sender_tag`` (both copies) reading token files under *tmp_path*."""
    if renderer == "plugin":
        import sys  # noqa: PLC0415

        sys.path.insert(0, str(SCRIPTS))
        try:
            spec = importlib.util.spec_from_file_location("_plugin_drain_label", SCRIPTS / "mailbox_drain.py")
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        finally:
            sys.path.remove(str(SCRIPTS))
    else:
        import nexus.hooks.mailbox_drain as mod  # noqa: PLC0415
    monkeypatch.setattr(mod, "_config_dir", lambda: tmp_path)
    return mod


@pytest.mark.parametrize("renderer", ["plugin", "wheel"])
def test_the_drain_hook_labels_an_identity_from_by_the_senders_token_file(
    renderer: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    tag = _drain_module(renderer, monkeypatch, tmp_path)._sender_tag
    row = {"sender_session": SENDER_SESSION}
    dims = {"from": "i12"}
    assert f"[{UNVERIFIED}]" in tag(row, dims), "without a binding the claim is unresolved"
    _token_file(tmp_path, "i12", SENDER_SESSION)
    assert tag(row, dims) == "", "the stamped session is bound to i12: the claim is backed"
    assert tag(row, {"from": "i13"}) == f" [{UNVERIFIED}]", "another seat's identity is never backed"


def test_the_channel_push_labels_an_identity_from_by_the_senders_token_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    _token_file(tmp_path, "i12", SENDER_SESSION)

    def row(frm: str) -> Any:
        return TupleRow(id="t1", subspace="mailbox/i1", template="mailbox", keys={}, dims={"from": frm}, body="hi",
                        claim_state=None, claimant=None, lease_until=None, attempts=0, consumed_at=None,
                        consumed_by=None, expires_at=None, created_at="2026-11-19T00:00:00Z",
                        sender_session=SENDER_SESSION, sender_session_known=True)

    assert _row_case(row("i12")) is None
    assert _row_case(row("i13")) == CASE_MISMATCH


# nexus-didxm: the sender's identity lives in another process and has no local token file.
@pytest.fixture
def index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    state = SimpleNamespace(
        requests=[], status=200, view={"session_id": SENDER_SESSION, "identity": "i12",
                                      "generation": 1, "current_generation": 1, "state": "live", "liveness": "live"},
    )

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state.requests.append((urlsplit(self.path).path, self.headers.get("X-Nexus-Identity-Token")))
            self.send_response(state.status)
            self.end_headers()
            self.wfile.write(json.dumps(state.view).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
        state.url = f"http://127.0.0.1:{http.server_port}"
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        monkeypatch.setenv("NX_SERVICE_URL", state.url)
        monkeypatch.setenv("NX_SERVICE_TOKEN", "test")
        worker = threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield state
        finally:
            http.shutdown()
            worker.join(2)


@pytest.mark.parametrize(("status", "fields", "expected"), [
    (200, {}, "match"),
    (200, {"identity": "i13"}, "mismatch"),
    (200, {"identity": "other"}, "unresolved"),
    (404, {}, "unresolved"),
    (503, {}, "unresolved"),
    (200, {"session_id": "wrong"}, "unresolved"),
    (200, {"current_generation": 2}, "unresolved"),
    (200, {"state": "ended"}, "unresolved"),
    (200, {"liveness": "lapsed"}, "unresolved"),
    (200, {"generation": None, "current_generation": None}, "unresolved"),
])
@pytest.mark.parametrize("renderer", ["plugin", "wheel", "channel"])
def test_indexed_sender_without_a_local_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, index: Any,
    status: int, fields: dict, expected: str, renderer: str,
) -> None:
    index.status = status
    index.view.update(fields)
    row = dict(id="m1", subspace="mailbox/i1", template="mailbox", keys={}, dims={"from": "i12"},
               body="hello", claim_state=None, claimant=None, lease_until=None, attempts=0, consumed_at=None,
               consumed_by=None, expires_at=None, created_at="2026-11-19T00:00:00Z", sender_session=SENDER_SESSION)
    if renderer == "channel":
        case = _row_case(TupleRow(**row, sender_session_known=True))
        blocks = [_mailbox_notification_content("mailbox/i1", "m1", "i1", case=case, session=SENDER_SESSION)]
    else:
        drain = _drain_module(renderer, monkeypatch, tmp_path)
        blocks = []
        claims = iter([{"claim_id": "c", "tuple": row}, None])

        class Sink:
            def block(self, text: str, labelled: bool) -> None:
                assert labelled == ("[unverified]" in text)
                blocks.append(text)

        post = drain._post

        def tuples(base: str, token: str, route: str, body: Any, **kw: Any) -> Any:
            if route.endswith("/rd"):
                return {"tuples": [row, dict(row, id="dead", claim_state="dead")]}
            if route.endswith("/in"):
                return next(claims)
            if route.endswith("/ack"):
                return {"ok": True}
            return post(base, token, route, body, **kw)

        monkeypatch.setattr(drain, "_post", tuples)
        monkeypatch.setattr(drain, "_IDENTITY_TOKEN", "receiver")
        drain._drain_address(index.url, "test", "i1", is_local=True, config_dir=tmp_path,
                             deadline=time.monotonic() + 6, out=Sink())
        assert len(blocks) == 2 and "hello" in blocks[1]
    for text in blocks:
        assert ("unverified" in text) == (expected != "match")
        assert ("binding unavailable" in text) == (expected == "unresolved")
    assert index.requests == [(f"/v1/identity/sessions/{SENDER_SESSION}", None)]


@pytest.mark.asyncio
async def test_channel_catchup_resolves_a_sender_once_per_pass(index: Any) -> None:
    from datetime import UTC, datetime  # noqa: PLC0415
    from tests.test_mcp_channel import _FakeSender, _FakeTupleStore, _fake_store_factory, _subs  # noqa: PLC0415

    receiver = "9d8c7b6a-1111-4222-8333-444455556666"
    address = f"mailbox/{receiver}"
    store, sender = _FakeTupleStore(), _FakeSender()
    for key in ("first", "second"):
        store.seed(address, key, dims={"from": "i12"}, sender_session=SENDER_SESSION)
        store._mutate(address, key, announced_at=datetime.now(UTC).isoformat(), announce_count=1)
    waiter = ChannelWaiter(receiver, _fake_store_factory(store), _subs(receiver), sender=sender)
    await waiter._catchup_mailbox_rows()
    assert len(sender.calls) == 2 and all("sender" not in meta for _, meta in sender.calls)
    assert len(index.requests) == 1
    index.status = 503
    await waiter._catchup_mailbox_rows()
    assert len(sender.calls) == 4 and all(meta["sender"] == "unverified" for _, meta in sender.calls[2:])
    assert len(index.requests) == 2


def test_slow_channel_setup_does_not_hold_delivery(monkeypatch: pytest.MonkeyPatch, index: Any) -> None:
    from nexus.identity.bind_client import IdentityClient  # noqa: PLC0415
    from nexus.mcp.push_notices import _sender_lookup  # noqa: PLC0415

    started, release, done = threading.Event(), threading.Event(), threading.Event()

    def slow(**kwargs: Any) -> None:
        started.set()
        release.wait(5)
        done.set()
        raise OSError("unreachable engine")

    monkeypatch.setattr(IdentityClient, "from_config", slow)
    try:
        assert sender_case("i12", SENDER_SESSION, identity_of=_sender_lookup()) == CASE_UNRESOLVED
        assert started.is_set() and not done.is_set(), "the label must return before the stalled client does"
    finally:
        release.set()
        assert done.wait(2)


@pytest.mark.asyncio
async def test_board_batch_distinguishes_a_mismatch_from_a_missing_binding(index: Any) -> None:
    from tests.test_mcp_channel import _FakeSender, _FakeTupleStore, _fake_store_factory, _subs  # noqa: PLC0415

    receiver = "9d8c7b6a-1111-4222-8333-444455556666"
    topic = "board/topic"
    store, sender = _FakeTupleStore(), _FakeSender()
    rows = [
        store.seed(topic, "good", dims={"from": "i12"}, sender_session=SENDER_SESSION),
        store.seed(topic, "different", dims={"from": "i13"}, sender_session=SENDER_SESSION),
        store.seed(topic, "unknown", dims={"from": "i14"}, sender_session=receiver),
    ]
    waiter = ChannelWaiter(receiver, _fake_store_factory(store), _subs(receiver), sender=sender)
    await waiter._deliver_board_rows(topic, rows, None)
    (content, meta), = sender.calls
    assert "sender" not in meta and meta["labelled_tuple_ids"] == "different,unknown"
    assert "does not match the writing session: different" in content
    assert "binding unavailable: unknown" in content
    assert len(index.requests) == 2


def test_sender_resolution_reserves_time_for_ack_and_limits_one_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    from nexus import tuple_sender  # noqa: PLC0415
    from tests._module_seam import setattr_in  # noqa: PLC0415

    now = [1.0]
    setattr_in(monkeypatch, tuple_sender, "time.monotonic", lambda: now[0])
    attempts = []

    def stalled(session: str, budget: float) -> None:
        attempts.append(session)
        now[0] += budget
        raise TimeoutError

    other = "9d8c7b6a-1111-4222-8333-444455556666"
    resolve = tuple_sender.sender_resolver(lambda _: "", stalled, deadline=1.35)
    assert sender_case("i12", SENDER_SESSION, identity_of=resolve) == CASE_UNRESOLVED
    assert not attempts
    resolve = tuple_sender.sender_resolver(lambda _: "", stalled, deadline=7.0)
    for stamp in (SENDER_SESSION, other):
        assert sender_case("i12", stamp, identity_of=resolve) == CASE_UNRESOLVED
    assert attempts == [SENDER_SESSION]
