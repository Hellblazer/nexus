# SPDX-License-Identifier: AGPL-3.0-or-later
"""conexus/launch/nx_setup.py: the credentials page answers a refused POST and the peer reads the refusal.

A refusal (404, 403, 400, 413) is sent before the request body is read. Closing a socket that still holds unread
request bytes makes the operating system send a reset, and on Windows the reset can discard the answer the peer has
not yet read: the peer sees ``ConnectionAbortedError`` (WinError 10053) instead of the 403. The page closes only after
it has read what the peer is still sending, so the peer reads the status line and then a clean end of stream.

The cases are raw sockets, so they say what bytes the peer sees and not what ``http.client`` made of them.
"""
from __future__ import annotations

import socket
import time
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
          body: bytes = _BODY, sent: int | None = None, pause: float = 0.0) -> tuple[bytes, bool]:
    """Send a POST as a browser would, read until the page ends the stream. With *pause* the body follows the
    headers after that long (the page has answered by then), as when a client sends headers and body in two writes.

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
    payload = body if sent is None else body[:sent]
    complete = True
    with socket.create_connection(("127.0.0.1", page.port), timeout=_READ_SECONDS) as conn:
        try:
            if pause:
                conn.sendall(request)
                time.sleep(pause)
                conn.sendall(payload)
            else:
                conn.sendall(request + payload)
        except OSError:
            complete = False
        chunks: list[bytes] = []
        while chunk := conn.recv(65536):
            chunks.append(chunk)
        return b"".join(chunks), complete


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
@pytest.mark.parametrize("pause", [0.0, 0.3], ids=["body-with-headers", "body-after-the-answer"])
def test_a_refused_post_is_read_to_the_end_by_the_peer(
    make_page: Callable[[], Any], label: str, kwargs: dict[str, Any], code: int, pause: float,
) -> None:
    page = make_page()
    answer, complete = _post(page, pause=pause, **kwargs)
    assert answer.startswith(f"HTTP/1.0 {code} ".encode()), (label, answer[:80])
    assert complete, f"{label}: the page closed on the peer before it had taken the whole body"
    assert page.accepted is None and page.state == _load_module().CREDENTIAL_STATES[0], "a refused body was taken up"


def test_a_refusal_does_not_hold_the_connection_for_a_peer_that_never_closes(make_page: Callable[[], Any]) -> None:
    """The page waits for the peer to finish sending, but only briefly: a peer that keeps its end open is let go."""
    page = make_page()
    started = time.monotonic()
    request = (
        f"POST /elsewhere HTTP/1.1\r\nHost: 127.0.0.1:{page.port}\r\nContent-Length: {len(_BODY)}\r\n\r\n"
    ).encode()
    with socket.create_connection(("127.0.0.1", page.port), timeout=_READ_SECONDS) as conn:
        conn.sendall(request + _BODY[:100])  # the rest never comes, and the peer never closes
        answer = b""
        while chunk := conn.recv(65536):
            answer += chunk
        assert answer.startswith(b"HTTP/1.0 404 ")
        # The stream ended from the page's side; the page's own thread for this connection must also be done soon.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and page._server._conns:  # noqa: SLF001 -- the page's live connections
            time.sleep(0.05)
        assert not page._server._conns, "the connection thread outlived its bound"  # noqa: SLF001
    assert time.monotonic() - started < 10
