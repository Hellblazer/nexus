# SPDX-License-Identifier: AGPL-3.0-or-later
"""conexus/launch/nx_setup.py: the credentials page answers a refused POST and the peer reads the refusal.

A refusal (404, 403, 400, 413) is sent before the request body is read. Closing a socket that still holds unread
request bytes makes the operating system send a reset, and on Windows the reset can discard the answer the peer has
not yet read: the peer sees ``ConnectionAbortedError`` (WinError 10053) instead of the 403. The page closes only after
it has read what the peer is still sending, so the peer reads the status line and then a clean end of stream.

The cases are raw sockets, so they say what bytes the peer sees and not what ``http.client`` made of them.
"""
from __future__ import annotations

import http.client
import socket
import time
import urllib.parse
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.hooks.test_nx_setup import _load_module

_BODY = b"service_url=http%3A%2F%2F127.0.0.1%3A1&service_token=" + b"x" * 16000 + b"&tenant="
_READ_SECONDS = 15.0


class _Opened:
    def __call__(self, path: str) -> bool:
        return True


@pytest.fixture
def make_page(tmp_path: Path) -> Iterator[Callable[[], Any]]:
    made: list[Any] = []

    def build() -> Any:
        setup = tmp_path / "setup"
        setup.mkdir(mode=0o700, exist_ok=True)
        page = _load_module().CredentialsPage(setup, opener=_Opened())
        made.append(page)
        page.start()
        return page

    yield build
    for page in made:
        page.close()


def _post(page: Any, *, path: str | None = None, headers: dict[str, str] | None = None, length: int | str | None = None,
          body: bytes = _BODY, after_answer: bool = False) -> tuple[bytes, bool]:
    """Send a POST as a browser would, read until the page ends the stream. With *after_answer* the body is sent only
    once the page's answer (the end of its headers) has arrived, as when a client sends headers and body in two writes
    and the page has already answered and closed.

    Returns what was read and whether every byte of the body went out. Any socket error on the READ side propagates:
    a reset that eats the answer is the failure this file is about."""
    target = page.address.split(f":{page.port}", 1)[1] if path is None else path
    head = {
        "Host": f"127.0.0.1:{page.port}",
        "Content-Type": "application/x-www-form-urlencoded",
        "Content-Length": str(len(body) if length is None else length),
        **(headers or {}),
    }
    request = f"POST {target} HTTP/1.1\r\n".encode() + b"".join(f"{k}: {v}\r\n".encode() for k, v in head.items()) + b"\r\n"
    complete = True
    chunks: list[bytes] = []
    with socket.create_connection(("127.0.0.1", page.port), timeout=_READ_SECONDS) as conn:
        try:
            if after_answer:
                conn.sendall(request)
                while b"\r\n\r\n" not in b"".join(chunks):
                    chunk = conn.recv(65536)
                    assert chunk, "the page ended the stream before it answered"
                    chunks.append(chunk)
                conn.sendall(body)
            else:
                conn.sendall(request + body)
        except OSError:
            if not after_answer:
                complete = False
            else:
                raise
        while chunk := conn.recv(65536):
            chunks.append(chunk)
        return b"".join(chunks), complete


def _live(page: Any) -> int:
    with page._server._conns_lock:  # noqa: SLF001 -- the page's live connections
        return len(page._server._conns)  # noqa: SLF001


def _wait_until_idle(page: Any, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if _live(page) == 0:
            return True
        time.sleep(0.02)
    return _live(page) == 0


@pytest.mark.parametrize(
    ("label", "kwargs", "code"),
    [
        ("another origin", {"headers": {"Origin": "http://evil.example"}}, 403),
        ("another fetch site", {"headers": {"Sec-Fetch-Site": "cross-site"}}, 403),
        ("another path", {"path": "/not-the-page"}, 404),
        ("a bad length", {"length": "twelve"}, 400),
        ("a body over the limit", {"length": 1024 * 1024, "body": b"y" * (200 * 1024)}, 413),
    ],
)
@pytest.mark.parametrize("after_answer", [False, True], ids=["body-with-headers", "body-after-the-answer"])
def test_a_refused_post_is_read_to_the_end_by_the_peer(
    make_page: Callable[[], Any], label: str, kwargs: dict[str, Any], code: int, after_answer: bool,
) -> None:
    page = make_page()
    answer, complete = _post(page, after_answer=after_answer, **kwargs)
    assert answer.startswith(f"HTTP/1.0 {code} ".encode()), (label, answer[:80])
    assert complete, f"{label}: the page closed on the peer before it had taken the whole body"
    assert page.accepted is None and page.state == _load_module().CREDENTIAL_STATES[0], "a refused body was taken up"


def test_a_peer_that_streams_past_the_linger_cap_is_cut_off(make_page: Callable[[], Any]) -> None:
    """The page reads at most PAGE_LINGER_BYTES of a refused body. A peer that keeps streaming past that is closed on: its
    sends fail well before 64 MiB have gone out (the kernel buffers hold a few MiB at most), and it is done within the linger bound plus margin."""
    mod = _load_module()
    page = make_page()
    chunk = b"z" * 16384
    request = (
        f"POST /elsewhere HTTP/1.1\r\nHost: 127.0.0.1:{page.port}\r\nContent-Length: {1 << 30}\r\n\r\n"
    ).encode()
    sent = 0
    started = time.monotonic()
    with socket.create_connection(("127.0.0.1", page.port), timeout=_READ_SECONDS) as conn:
        conn.sendall(request)
        with pytest.raises(OSError):
            for _ in range(4096):
                conn.sendall(chunk)
                sent += len(chunk)
    assert sent >= mod.PAGE_LINGER_BYTES, "the page stopped reading before its cap"
    assert time.monotonic() - started < 5
    assert _wait_until_idle(page, 2.5)


def test_a_refusal_does_not_hold_the_connection_for_a_peer_that_never_closes(make_page: Callable[[], Any]) -> None:
    """The page waits for the peer to finish sending, but only for PAGE_LINGER_SECONDS: a peer that keeps its end open
    is let go."""
    mod = _load_module()
    page = make_page()
    request = (
        f"POST /elsewhere HTTP/1.1\r\nHost: 127.0.0.1:{page.port}\r\nContent-Length: {len(_BODY)}\r\n\r\n"
    ).encode()
    with socket.create_connection(("127.0.0.1", page.port), timeout=_READ_SECONDS) as conn:
        conn.sendall(request + _BODY[:100])  # the rest never comes, and the peer never closes
        answer = b""
        while chunk := conn.recv(65536):
            answer += chunk
        assert answer.startswith(b"HTTP/1.0 404 ")
        # The stream ended from the page's side; its thread for the connection is done within the linger bound.
        assert mod.PAGE_LINGER_SECONDS <= 1.5, "the linger bound grew"
        assert _wait_until_idle(page, 2.5), "the connection outlived the linger bound"


def test_an_accepted_post_does_not_linger(make_page: Callable[[], Any]) -> None:
    """A submit whose body the page read has nothing left to read out: its slot is released at once, not after the
    linger bound, even though the peer keeps its end open."""
    page = make_page()
    body = urllib.parse.urlencode({"service_url": "http://127.0.0.1:1", "service_token": "t" * 20, "tenant": ""}).encode()
    answer, complete = _post(page, path=page.address.split(f":{page.port}", 1)[1], body=body)
    assert answer.startswith(b"HTTP/1.0 200 ") and complete
    # Under the 1 s linger bound with room for a loaded runner: a slot held for the linger is still seen as held.
    assert _wait_until_idle(page, 0.8), "the accepted post held its slot"


def test_refused_posts_that_are_being_read_out_do_not_lock_the_page(make_page: Callable[[], Any]) -> None:
    """PAGE_MAX_CONNECTIONS peers each send a refused POST that declares a body and sends none, and keep the connection
    open. The page has answered them all and is reading them out; a real request still gets in (the slot of one being
    read out is given up, as a stalled unread one is)."""
    mod = _load_module()
    page = make_page()
    held: list[socket.socket] = []
    try:
        for _ in range(mod.PAGE_MAX_CONNECTIONS):
            conn = socket.create_connection(("127.0.0.1", page.port), timeout=_READ_SECONDS)
            held.append(conn)
            conn.sendall(f"POST /x HTTP/1.1\r\nHost: 127.0.0.1:{page.port}\r\nContent-Length: 1000\r\n\r\n".encode())
        for conn in held:  # each is answered: past its read, and now being read out
            seen = b""
            while b"\r\n\r\n" not in seen:
                seen += conn.recv(4096)
        assert _live(page) == mod.PAGE_MAX_CONNECTIONS
        parts = urllib.parse.urlsplit(page.address)
        client = http.client.HTTPConnection(parts.hostname, parts.port, timeout=_READ_SECONDS)
        try:
            client.request("GET", parts.path)
            response = client.getresponse()
            assert response.status == 200
            response.read()
        finally:
            client.close()
        assert page.loaded
    finally:
        for conn in held:
            conn.close()
