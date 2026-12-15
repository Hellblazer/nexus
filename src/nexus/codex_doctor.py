# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""What ``nx doctor`` and ``setup_status`` report about Codex (RDR-268 Step 4, nexus-c6t9v.1.9).

Three rows, all read-only:

* the Codex version against :data:`FLOOR`, the release the package was verified on (a lower one is a warning);
* the trust of the conexus hooks. Codex runs a plugin hook only when the user has trusted its hash, and it distrusts a trusted hook
  whose declaration changed. The answer is ``hooks/list`` of ``codex app-server`` (``trustStatus``: ``untrusted``, ``modified``,
  ``trusted``, ``managed``), the one source that includes "changed since trust": the hash is Codex's own and nothing outside it can
  compute it;
* context7's login, from ``auth_status`` in ``codex mcp list --json``. The report names the command to log in and never runs it.

Nothing here trusts a hook, edits a Codex file or logs in. Each Codex call is bounded, the whole check is bounded by
:data:`TOTAL_DEADLINE_S`, and a call that fails is a warning row, never an exception. With no Codex on the machine the check says
nothing.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

#: The Codex release this package's hooks were verified against (rust-v0.177.4).
FLOOR: tuple[int, int, int] = (0, 177, 4)
TOTAL_DEADLINE_S: float = 15.0
CODEX_BIN_ENV = "NX_CODEX_BIN"
#: Where the ChatGPT app keeps the Codex CLI on macOS, when ``codex`` is not on PATH.
MAC_APP_CODEX: tuple[Path, ...] = (
    Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"),
    Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"),
)
PLUGIN = "conexus"
HOOKS_DOC = "https://learn.chatgpt.com/docs/hooks"
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")


@dataclass(frozen=True)
class Row:
    level: str  # "ok" or "warn"
    text: str


Run = Callable[[list[str], float], "str | None"]
Listing = Callable[[Path, Path, float], "dict | None"]


def parse_version(text: str) -> tuple[int, int, int] | None:
    found = _VERSION.search(text or "")
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def find_codex() -> Path | None:
    """``NX_CODEX_BIN`` when it names a file, else ``codex`` on PATH, else the ChatGPT app's copy."""
    named = os.environ.get(CODEX_BIN_ENV, "").strip()
    if named:
        return Path(named) if Path(named).is_file() else None
    on_path = shutil.which("codex")
    if on_path:
        return Path(on_path)
    return next((p for p in MAC_APP_CODEX if p.is_file()), None)


def _run(argv: list[str], timeout: float) -> str | None:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _hooks_listing(codex: Path, cwd: Path, timeout: float, env: dict[str, str] | None = None) -> dict | None:
    """The ``hooks/list`` answer of a short-lived ``codex app-server`` for *cwd*, or None when it did not come in time."""
    try:
        proc = subprocess.Popen([str(codex), "app-server", "--listen", "stdio://"], cwd=cwd, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1, env=env)
    except OSError:
        return None
    lines: queue.Queue[str | None] = queue.Queue()

    def pump() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()
    try:
        assert proc.stdin is not None
        for message in ({"id": 1, "method": "initialize",
                         "params": {"clientInfo": {"name": "nx-doctor", "version": "1"}, "capabilities": {"experimentalApi": True}}},
                        {"method": "initialized"},
                        {"id": 2, "method": "hooks/list", "params": {"cwds": [str(cwd)]}}):
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()
        end = time.monotonic() + timeout
        while True:
            try:
                line = lines.get(timeout=max(0.01, end - time.monotonic()))
            except queue.Empty:
                return None
            if line is None:
                return None
            try:
                reply = json.loads(line)
            except ValueError:
                continue
            if isinstance(reply, dict) and reply.get("id") == 2:
                result = reply.get("result")
                return result if isinstance(result, dict) else None
    except (OSError, ValueError):
        return None
    finally:
        try:
            proc.stdin.close()  # type: ignore[union-attr]
            proc.wait(timeout=3)
        except (OSError, subprocess.SubprocessError):
            proc.kill()


def _version_row(codex: Path, run: Run, budget: float) -> Row:
    text = run([str(codex), "--version"], budget)
    version = parse_version(text or "")
    floor = ".".join(map(str, FLOOR))
    if version is None:
        return Row("warn", f"Codex: could not read its version (the package was verified on {floor})")
    shown = ".".join(map(str, version))
    if version < FLOOR:
        return Row("warn", f"Codex {shown} is below {floor}, the release the conexus hooks were verified on; upgrade Codex")
    return Row("ok", f"Codex {shown} (floor {floor})")


def _hook_rows(codex: Path, listing: Listing, cwd: Path, budget: float) -> list[Row]:
    answer = listing(codex, cwd, budget)
    if answer is None:
        return [Row("warn", "Codex hooks: could not read the hook list from codex app-server, so their trust is not known")]
    rows: list[Row] = []
    hooks: list[dict] = []
    for group in answer.get("data") or []:
        for error in group.get("errors") or []:
            rows.append(Row("warn", f"Codex hooks: {error}"))
        hooks += [h for h in group.get("hooks") or [] if h.get("source") == "plugin" and str(h.get("pluginId", "")).startswith(PLUGIN + "@")]
    if not hooks:
        return rows + [Row("ok", "Codex hooks: no conexus hooks are loaded (the plugin is not installed or not enabled here)")]
    by_status = Counter(str(h.get("trustStatus")) for h in hooks)
    events = lambda status: ", ".join(sorted(str(h.get("eventName")) for h in hooks if h.get("trustStatus") == status))  # noqa: E731
    if by_status["untrusted"]:
        rows.append(Row("warn", f"Codex hooks: {by_status['untrusted']} untrusted ({events('untrusted')}); Codex skips an untrusted "
                                f"hook, so those events do nothing until you trust them ({HOOKS_DOC})"))
    if by_status["modified"]:
        rows.append(Row("warn", f"Codex hooks: {by_status['modified']} changed since trusted ({events('modified')}); Codex skips them "
                                f"until you trust the new version ({HOOKS_DOC})"))
    good = by_status["trusted"] + by_status["managed"]
    if good and not (by_status["untrusted"] or by_status["modified"]):
        rows.append(Row("ok", f"Codex hooks: {good} conexus hooks trusted"))
    elif good:
        rows.append(Row("ok", f"Codex hooks: {good} of {len(hooks)} conexus hooks trusted"))
    return rows


def _context7_row(codex: Path, run: Run, budget: float) -> Row | None:
    text = run([str(codex), "mcp", "list", "--json"], budget)
    if text is None:
        return None
    try:
        entries = json.loads(text)
    except ValueError:
        return None
    entry = next((e for e in entries if isinstance(e, dict) and e.get("name") == "context7"), None)
    if entry is None:
        return None
    if entry.get("auth_status") == "not_logged_in":
        return Row("warn", "Codex context7: not logged in, so its library docs are unavailable; log in with `codex mcp login context7` "
                           "(this report never does)")
    return Row("ok", f"Codex context7: {entry.get('auth_status')}")


def check(*, codex: Path | None, run: Run | None = None, listing: Listing | None = None, cwd: Path | None = None) -> list[Row]:
    """The rows for this Codex; empty when there is none. Never raises."""
    if codex is None:
        return []
    run, listing, cwd = run or _run, listing or _hooks_listing, cwd or Path.cwd()
    start = time.monotonic()

    def left() -> float:
        return max(1.0, TOTAL_DEADLINE_S - (time.monotonic() - start))

    rows: list[Row] = []
    for step in (lambda: [_version_row(codex, run, min(5.0, left()))], lambda: _hook_rows(codex, listing, cwd, left()),
                 lambda: [row] if (row := _context7_row(codex, run, left())) else []):
        try:
            rows += step()
        except Exception as exc:  # noqa: BLE001 -- a diagnostic never fails the report it is part of
            rows.append(Row("warn", f"Codex: a check failed ({type(exc).__name__})"))
    return rows


def render(rows: list[Row]) -> str:
    return "\n".join(("[✓] " if row.level == "ok" else "[!] ") + row.text for row in rows)
