# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared rig for the ``session_state_post`` helper tests (RDR-265 Step 5, nexus-9hs8z.7).

A recording http.server on 127.0.0.1:0 stands in for the engine, answering from a script of
``(status, body, delay)`` steps; the helper is loaded as a module under a throwaway name and its
retry delays, attempt deadline, log path and opt-in are set per test. Nothing here writes the
real account home's log.

The engine is named the way the account names it: a ``config.yml`` under ``<account home>/.config/nexus``
(``Rig.config_dir``), the account home set through ``_audience._ACCOUNT_HOME_OVERRIDE``. The helper resolves its
endpoint and credential from that directory alone (RDR-265, nexus-9hs8z.12), so the rig leaves every
``NX_SERVICE_*`` variable and ``NEXUS_CONFIG_DIR`` unset; a test that sets one is setting a decoy.
"""
from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "conexus" / "hooks" / "scripts"
HELPER = SCRIPTS / "session_state_post.py"

OK_BODY = {"id": "00" * 16, "outcome": "created"}
#: a script step that closes the connection with no answer
DROP = ("drop", None, 0.0)


def load_helper(name: str = "_session_state_post_under_test") -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, HELPER)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@dataclass
class Seen:
    path: str
    auth: str
    content_type: str
    payload: dict[str, Any]


class Engine:
    """Answers each POST from *script* in order, then 200; ``on_request(n)`` runs first (n counts from 1)."""

    def __init__(self, script: list[tuple[Any, Any, float]] | None = None) -> None:
        self.requests: list[Seen] = []
        self.script: list[tuple[Any, Any, float]] = list(script or [])
        self.on_request: Callable[[int], None] | None = None
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a: Any) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    payload = json.loads(raw.decode("utf-8") or "{}")
                except ValueError:
                    payload = {"_unparsed": raw.decode("utf-8", "replace")}
                outer.requests.append(Seen(
                    self.path, self.headers.get("Authorization", ""), self.headers.get("Content-Type", ""), payload,
                ))
                n = len(outer.requests)
                if outer.on_request is not None:
                    outer.on_request(n)
                status, body, delay = outer.script.pop(0) if outer.script else (200, OK_BODY, 0.0)
                if delay:
                    time.sleep(delay)
                if status == "drop":
                    self.close_connection = True
                    self.connection.close()
                    return
                data = json.dumps(body).encode() if not isinstance(body, bytes) else body
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:  # the client gave up on an attempt that outlived its deadline
                    pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def seqs(self) -> set[int]:
        return {json.loads(r.payload["body"])["seq"] for r in self.requests}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def write_config(config_dir: Path, url: str | None, token: str | None = None) -> Path:
    """The account's ``config.yml``: ``credentials.service_url`` and ``credentials.service_token`` (each left out when None)."""
    config_dir.mkdir(parents=True, exist_ok=True)
    lines = ["credentials:"]
    if url is not None:
        lines.append(f"  service_url: {url}")
    if token is not None:
        lines.append(f"  service_token: {token}")
    path = config_dir / "config.yml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def write_supervisor_lease(config_dir: Path, port: int, token: str = "supervisor-token") -> Path:
    """A live local supervisor lease naming ``127.0.0.1:<port>``, as ``read_storage_service_lease`` reads it."""
    from nexus.daemon.service_registry import LeaseRecord, service_identity  # noqa: PLC0415 -- the lease's own writer

    config_dir.mkdir(parents=True, exist_ok=True)
    record = LeaseRecord(
        scope_key="storage_service", generation=1, owner_token="owner", heartbeat_epoch=time.time(), ttl=600.0,
        endpoint={"host": "127.0.0.1", "port": port, "token": token}, version="0.0.0-fixture",
    )
    path = config_dir / f"storage_service_addr.{service_identity()}"
    path.write_text(record.to_json(), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def write_lease(config_dir: Path, base_url: str, *, token: str = "LEASED", remaining: float = 600.0,
                ttl: float = 600.0, scheme: str = "http") -> Path:
    """A data-token lease for *base_url*'s host, as ``read_data_token_lease`` reads it."""
    host = base_url.split("://", 1)[1].partition("/")[0]
    digest = hashlib.sha256(f"{host}\x00default".encode()).hexdigest()
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / f"data_token_lease.{digest[:16]}"
    path.write_text(json.dumps({
        "format_version": 1, "token": token, "tenant": "default", "base_url_digest": digest,
        "expires_at": time.time() + remaining, "ttl_seconds": ttl, "scheme": scheme,
    }), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


@dataclass
class Rig:
    helper: ModuleType
    engine: Engine
    config_dir: Path
    log: Path
    lines: list[str] = field(default_factory=list)

    def run(self, state: str = "working", since: str = "1700000000", seen: str = "0", pane: str = "%1",
            post: str = "3", name: str = "wren s5", *extra: str) -> int:
        return self.helper.main([state, since, seen, pane, post, name, *extra])

    def log_lines(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Rig]:
    """The helper pointed at a recording listener, opted in, with no wall-clock waits and a private log.

    The listener is the account's engine: ``config.yml`` under the account's ``.config/nexus`` names it with the token
    ``tok-env``. The environment names no engine, no token and no config directory."""
    for name in ("TMUX", "TMUX_PANE", "NX_SERVICE_URL", "NX_SERVICE_HOST", "NX_SERVICE_PORT", "NX_SERVICE_TOKEN", "NX_MINT_TOKEN",
                 "NX_MINT_TENANT", "NEXUS_CONFIG_DIR", "NX_CONFIG_DIR", "XDG_CONFIG_HOME",
                 "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    engine = Engine()
    home = tmp_path / "acct"
    cfg = home / ".config" / "nexus"
    write_config(cfg, engine.url, "tok-env")
    helper = load_helper()
    import _audience  # noqa: PLC0415 -- the module the helper imports, from its own directory

    monkeypatch.setattr(_audience, "_ACCOUNT_HOME_OVERRIDE", str(home))
    log = tmp_path / "logs" / "session_state_post.log"
    monkeypatch.setattr(helper, "_RETRY_DELAYS_S", (0, 0))
    monkeypatch.setattr(helper, "_ATTEMPT_DEADLINE_S", 2.0)
    monkeypatch.setattr(helper, "_log_path", lambda: str(log))
    monkeypatch.setattr(helper, "_enabled", lambda: True)
    try:
        yield Rig(helper, engine, cfg, log)
    finally:
        engine.close()
