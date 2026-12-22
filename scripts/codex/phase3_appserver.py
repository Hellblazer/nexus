# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small JSON-RPC client for ``codex app-server --listen stdio://`` (RDR-268 Phase 3 harness, nexus-c6t9v).

Newline-delimited JSON over the child's stdin and stdout, as the RDR-268 evidence fixtures drive it
(``docs/rdr/evidence/rdr-268/run.py``, class ``App``). Notifications are kept, in order, so a check can read the
hook and MCP-startup events that arrived while it waited for a response. The client starts no model turn on its
own: ``turn/start`` is a method a check has to call by name.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger(__name__)

#: ``item/completed`` is kept for the compaction item (``contextCompaction``), the one Codex-side record that a compaction ran.
NOTIFICATIONS = ("hook/started", "hook/completed", "mcpServer/startupStatus/updated", "turn/completed", "item/completed")


class AppServerError(Exception):
    """The App Server answered with an error, closed, or did not answer in time."""


class AppServer:
    """One ``codex app-server`` process. Use as a context manager; ``rpc`` raises ``AppServerError`` on an error reply."""

    def __init__(self, codex: Path, env: Mapping[str, str], cwd: Path, stderr_path: Path, *,
                 extra_args: tuple[str, ...] = (), timeout: float = 30.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.codex = codex
        self.env = dict(env)
        self.cwd = cwd
        self.stderr_path = stderr_path
        self.extra_args = extra_args
        self.timeout = timeout
        self.clock = clock
        self.events: list[dict[str, Any]] = []
        self._inbox: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._next = 0
        self._proc: subprocess.Popen[str] | None = None
        self._stderr: Any = None

    @property
    def pid(self) -> int:
        assert self._proc is not None
        return self._proc.pid

    def __enter__(self) -> AppServer:
        try:
            self._stderr = self.stderr_path.open("a", encoding="utf-8")
            self._proc = subprocess.Popen(
                [str(self.codex), "app-server", *self.extra_args, "--listen", "stdio://"], cwd=self.cwd, env=self.env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._stderr, text=True, encoding="utf-8", bufsize=1)
            threading.Thread(target=self._pump, daemon=True).start()
            self.rpc("initialize", {"clientInfo": {"name": "nexus-phase3-checks", "version": "1"},
                                    "capabilities": {"experimentalApi": True}})
            self._send({"method": "initialized"})
        except BaseException:
            self.__exit__(None, None, None)  # a failed start or handshake must not leave the child or the stderr file open
            raise
        return self

    def _pump(self) -> None:
        assert self._proc and self._proc.stdout
        for line in self._proc.stdout:
            try:
                self._inbox.put(json.loads(line))
            except ValueError:
                log.warning("app_server_garbled_line", line=line[:200])
        self._inbox.put(None)

    def _send(self, message: dict[str, Any]) -> None:
        assert self._proc and self._proc.stdin
        self._proc.stdin.write(json.dumps(message) + "\n")
        self._proc.stdin.flush()

    def until(self, match: Callable[[dict[str, Any]], bool], seconds: float | None = None) -> dict[str, Any]:
        """The first message ``match`` accepts; every notification on the way is kept in ``events``."""
        deadline = self.clock() + (self.timeout if seconds is None else seconds)
        while True:
            try:
                message = self._inbox.get(timeout=max(0.05, deadline - self.clock()))
            except queue.Empty:
                raise AppServerError("no matching message from the app server in time") from None
            if message is None:
                raise AppServerError("the app server closed its output")
            if message.get("method") in NOTIFICATIONS:
                self.events.append({**message, "_at": self.clock()})
            if match(message):
                return message

    def rpc(self, method: str, params: Mapping[str, Any] | None = None, *, seconds: float | None = None) -> Any:
        self._next += 1
        ident = self._next
        self._send({"id": ident, "method": method, "params": dict(params or {})})
        try:
            reply = self.until(lambda m: m.get("id") == ident and "method" not in m, seconds)
        except AppServerError as exc:
            raise AppServerError(f"{method}: {exc}") from None
        if "error" in reply:
            raise AppServerError(f"{method}: {reply['error']}")
        return reply.get("result")

    def drain(self, seconds: float) -> None:
        """Keep reading notifications for ``seconds`` (a quiet period is not an error)."""
        end = self.clock() + seconds
        while self.clock() < end:
            try:
                self.until(lambda _m: False, max(0.05, end - self.clock()))
            except AppServerError:
                if self._proc and self._proc.poll() is not None:
                    return

    def children(self) -> dict[int, str]:
        """Direct children of the app server process: pid to command line (by ``ps``, never by name pattern)."""
        done = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,command="], capture_output=True, text=True, check=False)
        found: dict[int, str] = {}
        for line in done.stdout.splitlines():
            parts = line.split(None, 2)
            if len(parts) == 3 and parts[1] == str(self.pid):
                found[int(parts[0])] = parts[2]
        return found

    def __exit__(self, *exc: object) -> None:
        proc = self._proc
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        if self._stderr is not None:
            self._stderr.close()


def hook_entries(listing: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The flat hook list of a ``hooks/list`` result (it groups hooks by working directory)."""
    return [hook for group in listing.get("data", []) for hook in group.get("hooks", [])]


NO_TELEMETRY_ENV = "NX_NO_TELEMETRY"  # nexus.install_ping.NO_TELEMETRY_ENV: any non-empty value other than "0" opts out
NO_TELEMETRY_VALUE = "1"


#: ``NEXUS_CONFIG_DIR`` as the process had it when this module was imported: the user's own, before any harness sets one of its own.
_IMPORT_TIME_NEXUS_CONFIG_DIR = os.environ.get("NEXUS_CONFIG_DIR", "").strip()


class RealConfigError(Exception):
    """A directory the harness was about to write config to is, or is under, the user's own Nexus config."""


def _real_config_dirs() -> list[Path]:
    dirs = [Path.home() / ".config" / "nexus"]  # read at call time, so a test can point Path.home() at a tmp dir
    if _IMPORT_TIME_NEXUS_CONFIG_DIR:
        dirs.append(Path(_IMPORT_TIME_NEXUS_CONFIG_DIR).expanduser())
    return dirs


def _is_or_under(path: Path, forbidden: Path) -> bool:
    for candidate in (path, *path.parents):  # by file identity where both exist: a symlink or a case-insensitive spelling cannot slip by
        try:
            if os.path.samefile(candidate, forbidden):
                return True
        except OSError:
            if candidate == forbidden or candidate == forbidden.resolve():
                return True
    return False


def assert_not_real_config(path: Path) -> Path:
    """Return *path* resolved, or raise ``RealConfigError`` when it is, or is under, the user's own Nexus config directory."""
    resolved = path.expanduser().resolve()
    for forbidden in _real_config_dirs():
        if _is_or_under(resolved, forbidden):
            raise RealConfigError(f"{resolved} is under {forbidden}: this harness never writes to the user's own Nexus config")
    return resolved


def opt_out_of_telemetry(*config_dirs: Path, home: Path | None = None) -> dict[str, str]:
    """Turn the install beacon off for every Nexus process that reads one of *config_dirs* or runs under the throwaway *home*, and return the env fragment to merge.

    The env var alone is not enough: Codex hands a stdio MCP server only a small set of its own variables (HOME, PATH, TERM), so the
    ``nx-mcp-codex`` and ``nx-mcp-catalog`` that the plugin's ``mcp.json`` starts never see ``NX_NO_TELEMETRY``. What they do read is
    ``config.yml`` in ``$HOME/.config/nexus`` (no ``NEXUS_CONFIG_DIR`` reaches them either; that is *home*), and in each of
    *config_dirs* for the processes that do get it. It raises ``RealConfigError`` for a directory that is, or is under, the user's own Nexus config. ``telemetry.enabled: false`` there is the opt-out ``nexus.install_ping`` reads (nexus-c6t9v)."""
    import yaml  # noqa: PLC0415 -- only the callers that build a throwaway home need it

    targets = [assert_not_real_config(d) for d in ((home / ".config" / "nexus",) if home else ()) + config_dirs]  # all checked before any write
    for directory in targets:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "config.yml"
        data = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}
        data = data if isinstance(data, dict) else {}
        section = data.get("telemetry") if isinstance(data.get("telemetry"), dict) else {}
        data["telemetry"] = {**section, "enabled": False}
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return {NO_TELEMETRY_ENV: NO_TELEMETRY_VALUE}


def minimal_env(home: Path, codex_home: Path, path: str, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """An environment built from scratch: no inherited credentials, config or Nexus settings, and the install beacon off."""
    env = {"PATH": path, "HOME": str(home), "CODEX_HOME": str(codex_home), "TMPDIR": str(home / "tmp"),
           "LANG": os.environ.get("LANG", "en_US.UTF-8"), "TERM": "dumb", "NO_COLOR": "1",
           "NEXUS_CONFIG_DIR": str(home / "nexus-config")}
    env.update(extra or {})
    # After `extra`, so no caller can drop it. A fresh NEXUS_CONFIG_DIR is a fresh install to the install beacon; without
    # this every nx-mcp a harness run starts mints an install and pings production (nexus-c6t9v).
    env[NO_TELEMETRY_ENV] = NO_TELEMETRY_VALUE
    return env
