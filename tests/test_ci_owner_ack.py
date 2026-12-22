# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-gpuil; src/nexus/mcp/ci_owner_ack.py
# class: U
"""``ci_owner_ack`` (nexus-gpuil): the Codex-only tool a mail-woken turn uses to post the board ack of the red it owns.

The tool reads the newest engine-written owner row and posts one ``kind=ack`` row, or refuses and writes nothing. The store here is
an in-memory tuple space with the engine's id rule (one row per nonce), so a repeat call is checked as the engine treats it. The same
tool runs against a real engine in ``tests/identity/test_owner_path_journeys.py`` (row_a), where the nonce it expects is the one the
engine's own notice names.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from nexus import ci_reds
from nexus.mcp import ci_owner_ack as tool
from nexus.mcp import codex_profile

BASE = "nexus-develop"
TIP = "c" * 40
OLD_TIP = "b" * 40
ME, OTHER = "i7", "i9"
S_ME, S_OTHER = "11111111-1111-4111-8111-111111111111", "11111111-1111-4111-8111-111111111112"
SESSIONS = {S_ME: ME, S_OTHER: OTHER}
EPISODE = "2026-12-20T10:30:00.123456Z"
#: base 36 of the episode in whole milliseconds (1797762600123), the engine's ``Long.toString(episode.toEpochMilli(), 36)``.
EPISODE_36 = "mxvpfo3f"
NONCE = "ack-" + "c" * 12 + "-" + EPISODE_36


def _owner_row(n: int, owner: str | None = ME, *, sha: str = TIP, episode: str = EPISODE, reason: str = "earliest_suspect",
               frm: str = "engine", stamp: str | None = None, kind: str = "owner", **body: Any) -> Any:
    payload = {"owner": owner, "episode_at": episode, "reason": reason, "suspects": [sha], **body}
    return SimpleNamespace(id=f"{n:02d}".ljust(64, "0"), created_at=f"2026-12-20T10:30:{n:02d}Z",
                           dims={"kind": kind, "from": frm, "sha": sha}, body=json.dumps(payload), sender_session=stamp)


def test_the_episode_nonce_is_the_engines_base_36_of_the_whole_milliseconds() -> None:
    assert tool.episode_nonce(TIP, EPISODE) == NONCE
    assert tool.episode_nonce("ab" * 20, "2026-12-20T10:30:00Z") == "ack-" + "ab" * 6 + "-" + _base36(1797762600000)
    assert tool.episode_nonce("ab" * 4, "2026-12-20T10:30:00Z") == "ack-abababab-" + _base36(1797762600000), "a short sha is not padded"
    assert tool.episode_nonce(TIP, "not a time") is None and tool.episode_nonce(TIP, None) is None


def _base36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out


class Store:
    """The owner subspace in memory, with the board's id rule: one row per (keys, nonce), a repeat of a nonce is the same row."""

    def __init__(self, owners: list[Any], *, stamp: str | None = S_ME) -> None:
        self.owners, self.stamp = list(owners), stamp
        self.written: list[dict[str, Any]] = []
        self.by_nonce: dict[str, Any] = {}

    def rd(self, subspace: str, keys: dict[str, str], *, n: int, order: str) -> list[Any]:
        assert subspace == f"board/ci/{BASE}--owner" and keys == {"topic": f"{BASE}--owner"} and n == tool.READ_ROWS and order == "desc"
        return list(self.owners)

    def out(self, subspace: str, keys: dict[str, str], dims: dict[str, str], body: str | None, *, nonce: str) -> str:
        assert subspace == f"board/ci/{BASE}--owner" and keys == {"topic": f"{BASE}--owner"}
        self.written.append({"dims": dims, "body": body, "nonce": nonce})
        if nonce in self.by_nonce and self.by_nonce[nonce].dims != dims:
            raise RuntimeError(f"NonceReuseConflict: nonce {nonce} names a row with other dims")   # the board's rule: one nonce, one set of dims
        if nonce not in self.by_nonce:
            row = SimpleNamespace(id=f"{50 + len(self.by_nonce):02d}".ljust(64, "0"), created_at="2026-12-20T10:40:00Z",
                                  dims=dict(dims), body=body or "", sender_session=self.stamp)
            self.by_nonce[nonce] = row
            self.owners.append(row)
        return str(self.by_nonce[nonce].id)

    @property
    def acks(self) -> list[Any]:
        return [r for r in self.owners if r.dims.get("kind") == "ack"]


def _deps(store: Store, *, thread: str | None = "thread-1", identity: str = ME, held: str = "", child: bool = False,
          supported: bool = True) -> tool.Deps:
    return tool.Deps(thread=lambda: thread, identity=lambda: identity, held_by=lambda: held, store=lambda: store, is_child=lambda: child,
                     resolver=lambda: ci_reds.AckResolver(lambda sid: {"identity": SESSIONS[sid], "kind": "seat"} if sid in SESSIONS else {}),
                     wake_ack_supported=lambda: supported)


def _ack(store: Store, *, sha: str = TIP, nonce: str = NONCE, base: str = BASE, **deps: Any) -> str:
    return tool.ack(base, sha, nonce, _deps(store, **deps))


def _refused(answer: str, text: str, store: Store) -> None:
    assert answer.startswith("ci_owner_ack refused") and text in answer, answer
    assert store.written == [], "a refusal writes nothing"


def test_the_owner_of_the_open_red_acks_the_tip_as_a_wake_ack_with_the_episode_nonce_and_nothing_else() -> None:
    store = Store([_owner_row(1)])
    answer = _ack(store)
    assert answer.startswith("ACKED cccccccccccc on nexus-develop") and "stamped by i7" in answer, answer
    assert "as seen" in answer and "nx ci ack" in answer, "the answer says what a wake ack is"
    (written,) = store.written
    assert written["nonce"] == NONCE + "-wake" and written["body"] is None, "under the notice's nonce plus -wake, so the notice's own stays free"
    assert written["dims"] == {"kind": "ack", "sha": TIP, "from": ME, "via": "wake"}, "the marker is always on the row and no argument sets it"
    assert len(store.acks) == 1


def test_a_repeat_call_with_the_same_nonce_adds_no_row() -> None:
    store = Store([_owner_row(1)])
    assert _ack(store).startswith("ACKED")
    assert _ack(store).startswith("ACKED")
    assert len(store.acks) == 1, "the board's id is keys + nonce, so the same nonce is the same row"
    assert {w["nonce"] for w in store.written} == {NONCE + "-wake"}, "both calls named one nonce and one set of dims"


HAND_DIMS = {"kind": "ack", "sha": TIP, "from": ME}


def test_a_hand_ack_with_the_notices_own_nonce_and_the_wake_ack_conflict_in_neither_order() -> None:
    """``nx ci ack`` or a hand ``tuple_out`` posts the notice's nonce with no ``via``. The wake ack is under another nonce, so whichever is second works."""
    wake_first = Store([_owner_row(1)])
    assert _ack(wake_first).startswith("ACKED")
    assert wake_first.out(f"board/ci/{BASE}--owner", {"topic": f"{BASE}--owner"}, HAND_DIMS, None, nonce=NONCE), "no NonceReuseConflict"
    assert _ack(wake_first).startswith("ACKED"), "a repeat wake call after the hand ack still lands on its own row"
    assert len(wake_first.acks) == 2 and {r.dims.get("via") for r in wake_first.acks} == {"wake", None}

    hand_first = Store([_owner_row(1)])
    hand_first.out(f"board/ci/{BASE}--owner", {"topic": f"{BASE}--owner"}, HAND_DIMS, None, nonce=NONCE)
    answer = _ack(hand_first)
    assert answer.startswith("ACKED"), answer
    assert len(hand_first.acks) == 2 and {w["nonce"] for w in hand_first.written} == {NONCE, NONCE + "-wake"}


def test_the_fake_board_does_conflict_on_one_nonce_with_other_dims() -> None:
    """The control for the test above: with the wake ack under the notice's own nonce, the second of the two would be refused."""
    store = Store([_owner_row(1)])
    store.out(f"board/ci/{BASE}--owner", {"topic": f"{BASE}--owner"}, {**HAND_DIMS, "via": "wake"}, None, nonce=NONCE)
    with pytest.raises(RuntimeError, match="NonceReuseConflict"):
        store.out(f"board/ci/{BASE}--owner", {"topic": f"{BASE}--owner"}, HAND_DIMS, None, nonce=NONCE)


def test_a_refresh_of_the_same_episode_keeps_the_nonce_valid() -> None:
    store = Store([_owner_row(1), _owner_row(2, refresh=True)])
    assert _ack(store).startswith("ACKED")


def test_a_stale_episode_nonce_is_refused_and_writes_nothing() -> None:
    """The engine counts an ack of the current tip from the owner whatever its nonce, so only the tool holds the episode."""
    store = Store([_owner_row(1, episode="2026-12-20T11:00:00Z", sha=TIP)])
    _refused(_ack(store), "episode", store)
    stale = Store([_owner_row(1, episode="2026-12-20T11:00:00Z")])
    _refused(_ack(stale, nonce=NONCE), "episode", stale)


def test_a_nonce_of_another_shape_or_sha_is_refused() -> None:
    store = Store([_owner_row(1)])
    for nonce in ("disclaim-" + "c" * 12 + "-" + EPISODE_36, "ack-" + "d" * 12 + "-" + EPISODE_36, "ack-" + "c" * 12, "", "x" * 300):
        _refused(_ack(store, nonce=nonce), "nonce", store)


def test_the_owner_row_of_another_identity_is_refused() -> None:
    store = Store([_owner_row(1, OTHER)])
    _refused(_ack(store), "owned by i9", store)


def test_a_sha_that_is_not_the_red_tip_is_refused() -> None:
    store = Store([_owner_row(1, sha=TIP)])
    other = "d" * 40
    _refused(_ack(store, sha=other, nonce="ack-" + "d" * 12 + "-" + EPISODE_36), "not a tip", store)
    _refused(_ack(store, sha=OLD_TIP, nonce="ack-" + "b" * 12 + "-" + EPISODE_36), "not a tip", store)


def test_any_tip_of_the_open_red_is_acked_with_a_nonce_built_from_that_sha_and_the_episode() -> None:
    """The red moved to a newer tip in the same episode: the notice named the first tip, and the engine and ``nx ci ack`` take any tip of the red."""
    store = Store([_owner_row(1, sha=OLD_TIP), _owner_row(2, sha=TIP, refresh=True)])
    assert _ack(store, sha=OLD_TIP, nonce="ack-" + "b" * 12 + "-" + EPISODE_36).startswith("ACKED bbbbbbbbbbbb")
    assert _ack(store).startswith("ACKED cccccccccccc")
    assert {w["dims"]["sha"] for w in store.written} == {OLD_TIP, TIP}
    wrong = Store([_owner_row(1, sha=OLD_TIP), _owner_row(2, sha=TIP, refresh=True)])
    _refused(_ack(wrong, sha=OLD_TIP, nonce=NONCE), "nonce", wrong)   # a tip's nonce is built from that tip's sha, not another's


def test_an_escalated_a_cleared_or_ownerless_red_is_refused() -> None:
    escalated = Store([_owner_row(1), _owner_row(2, ME, reason="escalated", episode="2026-12-20T10:50:00Z")])
    _refused(_ack(escalated), "escalated", escalated)
    cleared = Store([_owner_row(1), _owner_row(2, kind="clear")])
    _refused(_ack(cleared), "no open red", cleared)
    ownerless = Store([_owner_row(1, None)])
    _refused(_ack(ownerless), "no owner", ownerless)
    empty = Store([])
    _refused(_ack(empty), "no open red", empty)


def test_a_red_handed_to_someone_else_is_refused_even_with_the_first_episodes_nonce() -> None:
    store = Store([_owner_row(1), _owner_row(2, OTHER, reason="handoff", episode="2026-12-20T10:50:00Z")])
    _refused(_ack(store), "owned by i9", store)


def test_rows_a_client_wrote_are_not_the_engines_and_decide_nothing() -> None:
    """A tenant client can post ``kind=owner`` with any ``from`` but the reserved one (the route refuses ``from=engine``), and a row that
    carries a sender stamp is a session's. Neither opens, continues or ends a red, as in ``nx group ack-times``."""
    forged_from = Store([_owner_row(1, frm="i7")])
    _refused(_ack(forged_from), "no open red", forged_from)
    forged_stamp = Store([_owner_row(1, stamp=S_ME)])
    _refused(_ack(forged_stamp), "no open red", forged_stamp)
    real_then_forged = Store([_owner_row(1), _owner_row(2, OTHER, frm="mallory", reason="handoff", episode="2026-12-20T10:50:00Z")])
    assert _ack(real_then_forged).startswith("ACKED"), "a forged later owner row does not displace the engine's"
    forged_clear = Store([_owner_row(1), _owner_row(2, kind="clear", frm="mallory")])
    assert _ack(forged_clear).startswith("ACKED"), "a forged clear row does not end the red"


def test_a_wrong_sha_or_a_wrong_episode_nonce_is_refused_whoever_sent_the_notice_it_came_from() -> None:
    """The tool takes the base, the sha and the nonce and reads only the board (never mail): a peer's copy of a notice (mailbox ``from`` is
    free text) with a sha the board does not name, or an episode it does not hold, is refused by the board row it cannot change."""
    store = Store([_owner_row(1)])
    peer_notice_sha = "e" * 40
    _refused(_ack(store, sha=peer_notice_sha, nonce="ack-" + "e" * 12 + "-" + EPISODE_36), "not a tip", store)
    _refused(_ack(store, nonce="ack-" + "c" * 12 + "-" + _base36(1797762600000 - 1)), "episode", store)


@pytest.mark.parametrize("kwargs, text", [
    ({"thread": None}, "not a Codex thread"),
    ({"identity": ""}, "holds no identity"),
    ({"identity": "", "held": "pid 4101"}, "held by pid 4101"),
    ({"child": True}, "delegated"),
])
def test_a_call_with_no_thread_or_identity_or_from_a_delegated_agent_is_refused_before_anything_is_read(kwargs: dict[str, Any], text: str) -> None:
    class Untouchable(Store):
        def rd(self, *a: Any, **kw: Any) -> list[Any]:
            raise AssertionError("a refused call reads nothing")

    store = Untouchable([_owner_row(1)])
    _refused(_ack(store, **kwargs), text, store)


@pytest.mark.parametrize("base, sha", [("", TIP), ("a--b", TIP), ("a/b", TIP), (BASE, "xyz"), (BASE, "c" * 12)])
def test_arguments_of_the_wrong_shape_are_refused(base: str, sha: str) -> None:
    store = Store([_owner_row(1)])
    _refused(_ack(store, base=base, sha=sha), "is", store)


def test_the_sha_and_nonce_are_compared_lower_cased_and_stripped() -> None:
    store = Store([_owner_row(1)])
    assert _ack(store, sha=TIP.upper() + " ", nonce=" " + NONCE.upper()).startswith("ACKED")
    assert store.written[0]["nonce"] == NONCE + "-wake"


@pytest.mark.parametrize("stamp, text", [(None, "maps to no identity"), ("11111111-1111-4111-8111-111111111119", "maps to no identity"),
                                         (S_OTHER, "maps to i9, not to you")])
def test_an_ack_whose_stamp_does_not_map_to_the_owner_is_not_reported_as_acked(stamp: str | None, text: str) -> None:
    store = Store([_owner_row(1)], stamp=stamp)
    answer = _ack(store)
    assert answer.startswith("ACK NOT CONFIRMED") and f"): its stamp {text}." in answer and "will not count" in answer, answer
    assert "retry does not change it" in answer and "nx ci ack" in answer, "the nonce is fixed, so a retry is no remedy; the hand ack is"


def test_a_stamp_that_cannot_be_looked_up_says_so() -> None:
    def broken(_sid: str) -> dict[str, Any]:
        raise RuntimeError("identity service down")

    store = Store([_owner_row(1)])
    deps = _deps(store)
    deps.resolver = lambda: ci_reds.AckResolver(broken)
    answer = tool.ack(BASE, TIP, NONCE, deps)
    assert answer.startswith("ACK NOT CONFIRMED") and "): its stamp could not be looked up." in answer, answer
    assert len(store.acks) == 1


def test_a_failed_read_or_write_is_an_answer_not_an_exception() -> None:
    class Down(Store):
        def rd(self, *a: Any, **kw: Any) -> list[Any]:
            raise ConnectionError("engine down")

    answer = _ack(Down([]))
    assert answer.startswith("ci_owner_ack failed: ConnectionError"), answer

    class NoWrite(Store):
        def out(self, *a: Any, **kw: Any) -> str:
            raise ValueError("this process holds no identity")

    answer = _ack(NoWrite([_owner_row(1)]))
    assert answer.startswith("ci_owner_ack failed: ValueError") and "no identity" in answer, answer


def test_the_tool_is_registered_for_a_codex_host_only_and_annotated_to_raise_no_approval_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    assert tool.TOOL_NAME in codex_profile.CODEX_ONLY_TOOLS

    class Server:
        def __init__(self) -> None:
            self.calls: list[tuple[dict[str, Any], Any]] = []

        def tool(self, **kw: Any) -> Any:
            def deco(fn: Any) -> Any:
                self.calls.append((kw, fn))
                return fn
            return deco

    monkeypatch.delenv("NX_MCP_HOST", raising=False)
    claude = Server()
    assert tool.register_if_codex(claude) is False and claude.calls == []
    monkeypatch.setenv("NX_MCP_HOST", "codex")
    codex = Server()
    assert tool.register_if_codex(codex) is True
    ((kw, fn),) = codex.calls
    assert kw["annotations"] == {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}
    assert fn.__name__ == "ci_owner_ack"


def test_an_engine_without_wake_acks_gets_nothing_written_and_the_trace_reason() -> None:
    store = Store([_owner_row(1)])
    answer = _ack(store, supported=False)
    assert answer == "ci_owner_ack refused: engine predates wake acks", answer
    assert store.written == [] and store.acks == []


def test_a_supported_engine_is_asked_only_after_the_board_checks_pass() -> None:
    """A red that is not the caller's is refused for that reason on any engine; the capability is read once the write is the next step."""
    asked: list[int] = []
    deps = _deps(Store([_owner_row(1, OTHER)]))
    deps.wake_ack_supported = lambda: asked.append(1) or True
    assert tool.ack(BASE, TIP, NONCE, deps).startswith("ci_owner_ack refused: the red on nexus-develop is owned by i9") and asked == []
    deps = _deps(Store([_owner_row(1)]))
    deps.wake_ack_supported = lambda: asked.append(1) or True
    assert tool.ack(BASE, TIP, NONCE, deps).startswith("ACKED") and asked == [1]


@pytest.mark.parametrize("advertised, expected", [({"ci_wake_ack_supported": True}, True), ({"ci_wake_ack_supported": False}, False), ({}, False),
                                                  ({"ci_wake_ack_supported": "true"}, False), ({"ci_wake_ack_supported": 1}, False)])
def test_the_capability_is_a_literal_true_in_the_engines_version(monkeypatch: pytest.MonkeyPatch, advertised: dict[str, Any], expected: bool) -> None:
    from nexus.db import http_vector_client  # noqa: PLC0415

    monkeypatch.setattr(http_vector_client, "_get", lambda path, **kw: advertised if path == "/version" else pytest.fail(path))
    assert tool.engine_supports_wake_ack() is expected


def test_a_version_that_is_not_an_object_is_an_error_not_a_no(monkeypatch: pytest.MonkeyPatch) -> None:
    from nexus.db import http_vector_client  # noqa: PLC0415

    monkeypatch.setattr(http_vector_client, "_get", lambda path, **kw: "nope")
    with pytest.raises(ValueError, match="did not answer an object"):
        tool.engine_supports_wake_ack()
    store = Store([_owner_row(1)])
    deps = _deps(store)
    deps.wake_ack_supported = tool.engine_supports_wake_ack
    assert tool.ack(BASE, TIP, NONCE, deps).startswith("ci_owner_ack failed: ValueError") and store.written == []


def test_a_read_back_that_fails_after_the_write_is_not_confirmed_not_failed() -> None:
    class RdDownAfterWrite(Store):
        def rd(self, *a: Any, **kw: Any) -> list[Any]:
            if self.written:
                raise ConnectionError("engine went away")
            return super().rd(*a, **kw)

    store = RdDownAfterWrite([_owner_row(1)])
    answer = _ack(store)
    assert answer.startswith("ACK NOT CONFIRMED") and "): written, but reading it back failed (ConnectionError)." in answer, answer
    assert "nx ci ack" in answer and len(store.acks) == 1, "the row is there, and the answer must not call the call failed"

    class ResolverDown(Store):
        pass

    deps = _deps(ResolverDown([_owner_row(1)]))

    def boom(_sid: str) -> dict[str, Any]:
        raise RuntimeError("index down")

    deps.resolver = lambda: ci_reds.AckResolver(boom)
    assert tool.ack(BASE, TIP, NONCE, deps).startswith("ACK NOT CONFIRMED")


def test_no_refusal_claims_to_know_whether_the_notice_was_the_engines() -> None:
    store = Store([_owner_row(1, episode="2026-12-20T11:00:00Z")])
    answer = _ack(store)
    assert "not the engine's" not in answer and "episode" in answer, answer


def test_the_tool_takes_no_argument_for_the_marker_and_the_server_lists_three() -> None:
    import inspect  # noqa: PLC0415

    assert list(inspect.signature(tool.ci_owner_ack).parameters) == ["base", "sha", "nonce"]


def test_every_not_confirmed_answer_carries_one_short_reason_before_its_first_full_stop() -> None:
    """The woken turn's trace is ``ack written, not confirmed (<reason>)``: the reason is what follows ``): `` up to the first full stop."""
    class RdDown(Store):
        def rd(self, *a: Any, **kw: Any) -> list[Any]:
            if self.written:
                raise ConnectionError("down")
            return super().rd(*a, **kw)

    def boom(_sid: str) -> dict[str, Any]:
        raise RuntimeError("index down")

    answers = [_ack(Store([_owner_row(1)], stamp=None)), _ack(Store([_owner_row(1)], stamp=S_OTHER)), _ack(RdDown([_owner_row(1)]))]
    deps = _deps(Store([_owner_row(1)]))
    deps.resolver = lambda: ci_reds.AckResolver(boom)
    answers.append(tool.ack(BASE, TIP, NONCE, deps))
    reasons = []
    for answer in answers:
        assert answer.startswith("ACK NOT CONFIRMED"), answer
        reasons.append(answer.split("): ", 1)[1].split(". ", 1)[0])
    assert reasons == ["its stamp maps to no identity", "its stamp maps to i9, not to you",
                       "written, but reading it back failed (ConnectionError)", "its stamp could not be looked up"], reasons
