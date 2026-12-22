# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""What ``nx doctor`` and ``setup_status`` report about Codex (RDR-268 Step 4, nexus-c6t9v.1.9).

Read-only, and it never runs Codex against the user's Codex home: the one process it starts is ``codex --version``, and that runs with
``CODEX_HOME`` set to a fresh empty temporary directory it removes afterwards, because the real 0.177.4 writes
``tmp/arg0-<os>/codex-arg0XXXX/{.lock,applypatch,apply_patch}`` under whatever ``CODEX_HOME`` it is given. Three rows:

* the Codex version against :data:`FLOOR`, the release the package was verified on (a lower one is a warning);
* the trust of the conexus hooks. Codex runs a plugin hook only when the user has trusted it, and it distrusts a trusted hook whose
  declaration or whose plugin files changed. The check reads ``config.toml`` and the installed plugin and recomputes the two hashes
  Codex compares: the declaration hash (``hook_hash`` in ``codex-rs/hooks/src/engine/discovery.rs``: the sha256 of the sorted-key JSON
  of ``{event_name, hooks: [handler]}``, ``version_for_toml`` in ``codex-rs/config/src/fingerprint.rs``) and the plugin content hash
  (``plugin_content_hash`` in ``codex-rs/hooks/src/engine/plugin_fingerprint.rs``), both at rust-v0.177.4. The install gate checks
  this answer against the ``trustStatus`` of a real Codex (``hooks/list``) in a throwaway home, in each state. An approval this
  module cannot judge (a legacy one with no content hash, a Codex newer than the floor whose hash changed) is a row that says so
  and points at ``/hooks`` in the interactive Codex CLI. This check never starts ``codex app-server``. At 0.177.4 it syncs
  the curated plugins, reinstalls marketplace caches and creates its state databases in the home it runs against;
* the scripts of the Git guard (``hooks/scripts`` in the installed package). The package ships ``hooks/scripts-manifest.json``, the
  sha256 of each script, written by the build from the same list it copies. Codex hashes the whole plugin, so an edited, removed or extra
  file under ``hooks/scripts`` makes it ask for approval again and skip the hooks, the guard included, without a word; a ``trust`` row
  above says the hooks changed, and this row names the files and what to do. The manifest travels with the package, so it stays right
  across a plugin-only release that changes a script. A package with no manifest (an older one) or no installed package gives no row;
* context7's login, which this report does not read: ``codex mcp list`` loads the plugin manager and the auth store, and nothing
  shows it leaves the home alone. The row names the command.

Two limits, kept on purpose. When more than one version of the plugin is cached, Codex's active one is not told apart: the newest by
modification time is judged. And ``setup_status`` runs inside the MCP server, which Codex starts without passing its own
``CODEX_HOME``: a Codex run with a non-default home is read as ``$CODEX_HOME`` of the server's environment or ``~/.codex``, so that
answer can describe another home than the one in use (``nx doctor`` runs in your shell, where the variable is the one you set).

Nothing here trusts a hook, edits a Codex file or logs in. The whole check is bounded by :data:`TOTAL_DEADLINE_S`, and a step that
fails is a warning row, never an exception. Without a launcher only pending reviews in an installed plugin are shown.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from nexus.bounded_subprocess import run_bounded

#: The Codex release this package's hooks were verified against (rust-v0.177.4).
FLOOR: tuple[int, int, int] = (0, 177, 4)
#: The whole check, ``codex --version`` included. The doctor's supplementary sweep runs it on every ``nx doctor`` where Codex exists.
TOTAL_DEADLINE_S: float = 3.0
CODEX_BIN_ENV = "NX_CODEX_BIN"
#: Where the ChatGPT app keeps the Codex CLI on macOS, when ``codex`` is not on PATH.
MAC_APP_CODEX: tuple[Path, ...] = (
    Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"),
    Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"),
)
PLUGIN = "conexus"
HOOKS_DOC = "https://learn.chatgpt.com/docs/hooks"
HOOKS_FILE = "hooks/hooks.json"
#: The hook events of Codex 0.177.4: the ones that have a schema in ``tests/fixtures/codex_hooks`` (a test keeps the two equal). A state
#: entry for any other event is never reported trusted: this check has no verified hash of what such a hook would do.
KNOWN_EVENTS: frozenset[str] = frozenset({
    "Interrupt", "ModelRequest", "PermissionRequest", "PostCompact", "PostToolUse", "PreCompact", "PreToolUse", "SessionEnd",
    "SessionStart", "Stop", "SubagentStart", "SubagentStop", "UserPromptSubmit"})
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_SKIPPED_NAMES = ("__pycache__", ".venv")
_SKIPPED_SUFFIXES = (".pyc", ".egg-info")


@dataclass(frozen=True)
class Row:
    level: str  # "ok" or "warn"
    text: str
    review_pending: bool = False


Run = Callable[[list[str], float], "str | None"]


def parse_version(text: str) -> tuple[int, int, int] | None:
    found = _VERSION.search(text or "")
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def bundled_codex() -> Path | None:
    """Return only a known, runnable desktop launcher for the Terminal instructions."""
    return next((p for p in MAC_APP_CODEX if p.is_file() and os.access(p, os.X_OK)), None)


def find_codex() -> Path | None:
    """``NX_CODEX_BIN`` when it names a file, else ``codex`` on PATH, else the ChatGPT app's copy."""
    named = os.environ.get(CODEX_BIN_ENV, "").strip()
    if named:
        return Path(named) if Path(named).is_file() else None
    on_path = shutil.which("codex")
    if on_path:
        return Path(on_path)
    return bundled_codex()


def codex_home() -> Path:
    """``$CODEX_HOME`` or ``~/.codex``: the directory Codex keeps its config and installed plugins in."""
    named = os.environ.get("CODEX_HOME", "").strip()
    return Path(named) if named else Path.home() / ".codex"


def _run(argv: list[str], timeout: float) -> str | None:
    """Run *argv* with ``CODEX_HOME`` set to a fresh empty directory, removed afterwards (an absent path makes Codex warn on stderr)."""
    scratch = tempfile.mkdtemp(prefix="nx-codex-version-")
    try:
        done = run_bounded(argv, timeout=timeout, stdin=subprocess.DEVNULL, env={**os.environ, "CODEX_HOME": scratch})
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return done.stdout if done.returncode == 0 else None


# --- the hashes Codex compares -------------------------------------------------------------------------------------------------


def _event_label(event: str) -> str:
    """``hook_event_key_label``: ``SessionStart`` is ``session_start``."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()


def hook_key(plugin_id: str, event: str, group: int, handler: int) -> str:
    """The ``[hooks.state."<key>"]`` table name of one plugin hook (``hook_key`` and ``plugin_hook_key_source``)."""
    return f"{plugin_id}:{HOOKS_FILE}:{_event_label(event)}:{group}:{handler}"


def declaration_hash(event: str, group: dict, handler: dict) -> str:
    """``hook_hash``: sha256 of the sorted-key compact JSON of ``{event_name, matcher?, hooks: [handler]}``. A command handler is
    normalised with ``async: false`` unless it says otherwise; a ``None`` matcher is absent, as in Codex's TOML round trip."""
    normal = dict(handler)
    if normal.get("type") == "command":
        normal.setdefault("async", False)
    identity: dict = {"event_name": _event_label(event), "hooks": [normal]}
    if group.get("matcher") is not None:
        identity["matcher"] = group["matcher"]
    blob = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(blob).hexdigest()


def content_hash(root: Path, deadline: float) -> str:
    """``plugin_content_hash``: a sha256 over the bundle's file tree in sorted pre-order (name, then kind, length and bytes),
    skipping ``__pycache__``, ``.venv``, ``*.pyc`` and ``*.egg-info``. Raises ``OSError`` for a symlink or other entry Codex
    refuses, and ``TimeoutError`` past *deadline* (a ``time.monotonic`` value)."""
    def check() -> None:
        if time.monotonic() > deadline:
            raise TimeoutError("plugin fingerprint over its deadline")

    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        raise OSError("plugin root is not a directory")
    digest = hashlib.sha256(b"codex-plugin-bundle-v1")
    pending = [root]
    while pending:
        check()
        path = pending.pop()
        relative = path.relative_to(root)
        if relative.name and (relative.name in _SKIPPED_NAMES or relative.name.endswith(_SKIPPED_SUFFIXES)):
            continue
        name = os.fsencode(str(relative)) if relative.name else b""
        digest.update(len(name).to_bytes(8, "little") + name)
        info = path.lstat()
        if path.is_dir() and not path.is_symlink():
            digest.update(b"directory")
            entries = sorted(os.listdir(path), key=os.fsencode)
            pending.extend(path / entry for entry in reversed(entries))
        elif path.is_file() and not path.is_symlink():
            digest.update(b"file" + info.st_size.to_bytes(8, "little"))
            seen = 0
            with path.open("rb") as handle:
                while chunk := handle.read(65536):
                    check()
                    seen += len(chunk)
                    digest.update(chunk)
            if seen != info.st_size:
                raise OSError("plugin file changed while fingerprinting")
        else:
            raise OSError(f"unsupported plugin entry type: {path}")
    return "sha256:" + digest.hexdigest()


# --- the trust of the installed hooks ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class HookTrust:
    event: str
    status: str  # trusted, untrusted, modified, disabled, unverified or unknown (an event this check has no verified hash for)
    mailbox_peek: bool = False
    mail_wake_context: str = ""


def _installed_root(home: Path, plugin_id: str, *, require_unique: bool = False) -> Path | None:
    """Return a unique cached plugin. The newest copy need not be the active one."""
    name, _, marketplace = plugin_id.partition("@")
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", marketplace):
        raise _AmbiguousHooks
    versions = [p for p in (home / "plugins" / "cache" / marketplace / name).glob("*") if p.is_dir()]
    if len(versions) > 1:
        if require_unique:
            return None
        raise _AmbiguousHooks
    return versions[0] if versions else None


class _AmbiguousHooks(ValueError):
    """More than one plugin or cache entry could be the active installation."""


def hook_trust(home: Path, deadline: float, *, require_unique: bool = False) -> tuple[str, list[HookTrust]] | None:
    """``(plugin id, trust of each hook)`` for the conexus plugin enabled in the Codex *home*, or None when none is.

    Raises ``OSError``, ``ValueError`` or ``TimeoutError`` when the home cannot be read in time."""
    config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8")) if (home / "config.toml").is_file() else {}
    from nexus.codex_installation import enabled_packages  # noqa: PLC0415

    ids = [key for key in enabled_packages(config) if key.startswith(PLUGIN + "@")]
    if not require_unique and len(ids) > 1:
        raise _AmbiguousHooks
    if not ids or (require_unique and len(ids) != 1):
        return None
    plugin_id = ids[0]
    root = _installed_root(home, plugin_id, require_unique=require_unique)
    if root is None or not (root / HOOKS_FILE).is_file():
        return plugin_id, []
    document = json.loads((root / HOOKS_FILE).read_text(encoding="utf-8"))
    declared = document.get("hooks", {}) if isinstance(document, dict) else None
    table = config.get("hooks") or {}
    state = table.get("state") or {} if isinstance(table, dict) else None
    if not isinstance(declared, dict) or not isinstance(state, dict) or not all(
            isinstance(groups, list) and all(isinstance(g, dict) and isinstance(g.get("hooks") or [], list)
                                             and all(isinstance(x, dict) for x in g.get("hooks") or []) for g in groups)
            for groups in declared.values()):
        raise ValueError("the hooks or the hook state have a shape Codex does not write")
    content: str | None = None
    out: list[HookTrust] = []
    for event, groups in declared.items():
        for g, group in enumerate(groups):
            for h, handler in enumerate(group.get("hooks") or []):
                entry = state.get(hook_key(plugin_id, event, g, h)) or {}
                if not isinstance(entry, dict):
                    raise ValueError("a hook state entry is not a table")
                declared_hash = declaration_hash(event, group, handler)
                if event not in KNOWN_EVENTS:
                    status = "unknown"
                elif entry.get("enabled") is False:
                    status = "disabled"
                elif not entry.get("trusted_hash"):
                    status = "untrusted"
                elif entry["trusted_hash"] != declared_hash:
                    status = "modified"
                elif not entry.get("trusted_content_hash"):
                    status = "unverified"
                else:
                    content = content or content_hash(root, deadline)
                    status = "trusted" if entry["trusted_content_hash"] == content else "modified"
                peek = (event == "UserPromptSubmit" and not group.get("matcher")
                        and handler.get("type") == "mcp_tool" and handler.get("server") == "nexus"
                        and handler.get("tool") == "mailbox_peek" and handler.get("input", {}) == {})
                wake_context = ""
                if (status == "trusted" and event == "SessionStart" and not group.get("matcher")
                        and handler.get("type") == "command"
                        and handler.get("command") == "nx-hook codex-session-start --codex"):
                    from nexus.codex_wake_context import read_policy  # noqa: PLC0415

                    _, wake_context = read_policy(root)
                out.append(HookTrust(event, status, mailbox_peek=peek, mail_wake_context=wake_context))
    return plugin_id, out


def _review_steps(plugin_id: str) -> str:
    bundle = bundled_codex()
    launch = f" In Terminal you can start the bundled CLI with `{bundle}`." if bundle else ""
    return ("Choose Review hooks if offered. Otherwise enter /hooks in the interactive Codex CLI. "
            f"In desktop chat /hooks is a message.{launch} "
            f"Use the same Codex home. In the CLI, select each event, press Enter, verify the source ({plugin_id}) "
            "and review its action. To approve, press t on the individual hook screen only, then Esc to go back. "
            f"Start a fresh session and check `nx doctor`. {HOOKS_DOC}")


def _hook_rows(home: Path, deadline: float) -> list[Row]:
    try:
        from nexus.codex_installation import warnings  # noqa: PLC0415

        if issues := warnings(home, deadline):
            return [Row("warn", issue, review_pending=True) for issue in issues]
        found = hook_trust(home, deadline)
    except _AmbiguousHooks:
        return [Row("warn", "Codex hooks: multiple enabled Conexus plugins or cached versions. Keep one enabled "
                    "plugin and one cached version, then review hooks and run nx codex wake --idle-only --check "
                    "with the receiving thread and identity before rearming.", review_pending=True)]
    except (OSError, ValueError, TimeoutError, AttributeError, TypeError, KeyError) as exc:
        return [Row("warn", f"Codex hooks: could not read their trust from {home} ({type(exc).__name__}). "
                            "Please check /hooks in Codex's interactive CLI.")]
    if found is None:
        return [Row("ok", "Codex hooks: the conexus plugin is not enabled in this Codex home")]
    plugin_id, hooks = found
    if not hooks:
        return [Row("warn", f"Codex hooks: {plugin_id} is enabled but no installed copy with a hooks file is cached, so its trust cannot "
                            "be read. Please check /hooks in Codex's interactive CLI.")]
    by_status = Counter(h.status for h in hooks)
    events = lambda status: ", ".join(sorted(h.event for h in hooks if h.status == status))  # noqa: E731
    rows: list[Row] = []
    pending = [f"{by_status[s]} {label} ({events(s)})" for s, label in
               (("untrusted", "untrusted"), ("modified", "changed since trusted")) if by_status[s]]
    if pending:
        rows.append(Row("warn", f"Conexus installed, hook review pending. {', '.join(pending)}. "
                        f"Codex skips these hooks without a message. {_review_steps(plugin_id)}", review_pending=True))
    if by_status["disabled"]:
        rows.append(Row("warn", f"Codex hooks: {by_status['disabled']} disabled ({events('disabled')}) in your Codex config"))
    if by_status["unverified"]:
        rows.append(Row("warn", f"Codex hooks: {by_status['unverified']} approved by an older Codex, which this check cannot judge "
                            f"({events('unverified')}). Please check /hooks in Codex's interactive CLI."))
    if by_status["unknown"]:
        rows.append(Row("warn", f"Codex hooks: {by_status['unknown']} for an event this check does not know ({events('unknown')}); "
                                "check /hooks in Codex's interactive CLI."))
    if by_status["trusted"] and len(rows) == 0:
        rows.append(Row("ok", f"Codex hooks: {by_status['trusted']} conexus hooks trusted"))
    elif by_status["trusted"]:
        rows.append(Row("ok", f"Codex hooks: {by_status['trusted']} of {len(hooks)} conexus hooks trusted"))
    return rows


SCRIPTS_DIR = "hooks/scripts"
SCRIPTS_MANIFEST = "hooks/scripts-manifest.json"


def _script_digest(path: Path) -> str:
    """sha256 of a script's text with line ends read as ``\\n``: a Windows install may hold the package with ``\\r\\n``."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def script_changes(root: Path, deadline: float) -> tuple[list[str], list[str], list[str]]:
    """``(edited, removed, extra)`` file names under the package's ``hooks/scripts`` against its manifest; all empty when it has none."""
    manifest_file = root / SCRIPTS_MANIFEST
    if not manifest_file.is_file():
        return [], [], []
    listed = json.loads(manifest_file.read_text(encoding="utf-8"))
    if not isinstance(listed, dict):
        raise ValueError("the scripts manifest is not an object")
    scripts = root / SCRIPTS_DIR
    present: dict[str, Path] = {}
    for dirpath, dirs, files in os.walk(scripts):
        dirs[:] = [d for d in dirs if d not in _SKIPPED_NAMES and not d.endswith(_SKIPPED_SUFFIXES)]
        for name in files:
            if not name.endswith(_SKIPPED_SUFFIXES):
                present[(Path(dirpath) / name).relative_to(scripts).as_posix()] = Path(dirpath) / name
    edited, removed, extra = [], [], []
    for rel, digest in sorted(listed.items()):
        if time.monotonic() > deadline:
            raise TimeoutError("scripts check over its deadline")
        if rel not in present:
            removed.append(rel)
        elif present[rel].is_symlink() or _script_digest(present[rel]) != digest:
            edited.append(rel)
    extra = sorted(set(present) - set(listed))
    return edited, removed, extra


def _script_rows(home: Path, deadline: float) -> list[Row]:
    """One warning naming each changed script of the installed conexus package; nothing when it is unchanged or not installed."""
    config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8")) if (home / "config.toml").is_file() else {}
    from nexus.codex_installation import enabled_packages  # noqa: PLC0415

    ids = [key for key in enabled_packages(config) if key.startswith(PLUGIN + "@")]
    if len(ids) != 1:
        return []
    root = _installed_root(home, ids[0], require_unique=True)
    if root is None:
        return []
    edited, removed, extra = script_changes(root, deadline)
    parts = [f"{label}: {', '.join(names)}" for label, names in (
        ("changed since it was installed", edited), ("missing", removed), ("not part of the package", extra)) if names]
    if not parts:
        return []
    return [Row("warn", f"Codex Git guard: the installed {ids[0]} package's hooks/scripts differ from what it shipped ({'; '.join(parts)}). "
                "Codex treats the plugin as changed, skips its hooks without a message, and the guard that stops a delegated agent's "
                "destructive Git commands does not run. Reinstall the conexus plugin, then approve its hooks again in Codex "
                "(/hooks in the interactive Codex CLI; Choose Review hooks if offered).", review_pending=True)]


def review_notice(home: Path) -> str | None:
    """Installation problems first, then actionable hook approvals. Never launch Codex or change trust."""
    return render(check(codex=None, home=home)) or None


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


CONTEXT7_ROW = Row("ok", "Codex context7: login is not checked here; `codex mcp list` shows it, and `codex mcp login context7` logs in")


def check(*, codex: Path | None, run: Run | None = None, home: Path | None = None) -> list[Row]:
    """Read cached hook approvals even without a launcher. The only Codex process started is ``codex --version``."""
    run, home = run or _run, home or codex_home()
    deadline = time.monotonic() + TOTAL_DEADLINE_S
    rows: list[Row] = []
    steps: list[Callable[[], list[Row]]] = [lambda: _hook_rows(home, deadline), lambda: _script_rows(home, deadline)]
    if codex is not None:
        steps.insert(0, lambda: [_version_row(codex, run, max(0.5, deadline - time.monotonic()))])
        steps.append(lambda: [CONTEXT7_ROW])
    for step in steps:
        try:
            rows += step()
        except Exception as exc:  # noqa: BLE001 -- a diagnostic never fails the report it is part of
            rows.append(Row("warn", f"Codex: a check failed ({type(exc).__name__}); check /hooks in Codex's interactive CLI."))
    return rows if codex is not None else [row for row in rows if row.review_pending]


def render(rows: list[Row]) -> str:
    return "\n".join(("[✓] " if row.level == "ok" else "[!] ") + row.text for row in rows)


def print_check(echo: Callable[[str], None]) -> None:
    """The ``nx doctor`` supplementary row: the report when Codex is on this machine, one line otherwise."""
    rows = check(codex=find_codex())
    echo(render(rows) if rows else "  no Codex CLI on this machine; nothing to check")
