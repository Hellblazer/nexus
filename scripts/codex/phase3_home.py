# SPDX-License-Identifier: AGPL-3.0-or-later
"""The throwaway Codex home, the install of a build into it, and the capability probe (RDR-268 Phase 3, nexus-c6t9v).

Rules this module enforces:

* Every Codex process runs with a ``CODEX_HOME`` and ``HOME`` created for the run. ``assert_throwaway_home`` refuses a
  path that is, or sits under, the user's own ``~/.codex``; the environment is built from scratch, so an inherited
  ``CODEX_HOME`` is never used.
* No credential is copied unless the caller names a file with ``--auth-file``. The file is copied byte for byte to
  ``auth.json`` in the throwaway home (created with mode 0600, never symlinked) and is never parsed or logged. A SHA-256 of
  the copy is recorded at copy time, and at the end of the run the digests (never the contents) say whether Codex refreshed
  the copy's token and whether the original changed; see :class:`AuthLedger`.
* A build comes in as a marketplace directory (the output of ``build_codex_plugins.py --local``) or as a wheel. A
  marketplace is registered with ``codex plugin marketplace add`` and its plugins with ``codex plugin add``, which is how
  RDR-268 Step 1 installs the package. A wheel is installed with ``uv tool install`` into a throwaway tool directory and
  paired with the marketplace this tree renders.
"""
from __future__ import annotations

import hashlib
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog
from phase3_appserver import minimal_env, opt_out_of_telemetry

log = structlog.get_logger(__name__)

ROOT: Path = Path(__file__).resolve().parents[2]
MAC_APP_CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
MANIFEST = Path(".agents/plugins/marketplace.json")
#: Hook events RDR-268 relies on, as spelled in a plugin's ``hooks.json``.
HOOK_EVENTS = ("UserPromptSubmit", "SessionStart", "PreCompact", "PostCompact", "SessionEnd", "PreToolUse")
Run = Callable[..., subprocess.CompletedProcess[str]]


class HomeError(Exception):
    """The home or the build cannot be set up safely; nothing was written outside the throwaway directory."""


# ---------------------------------------------------------------------------------------------------------------------
# The home guard


def _same(a: Path, b: Path) -> bool:
    """The same file or directory, by identity when both exist (so a case-insensitive file system and a symlink both match)."""
    try:
        return a.samefile(b)
    except OSError:
        return str(a).casefold() == str(b).casefold()


def user_codex_homes(real_home: Path | None = None) -> list[Path]:
    """Every place the user's own Codex home can be: ``~/.codex`` by the password database (which no environment variable can
    move), the same by ``$HOME``, and an inherited ``$CODEX_HOME``. With ``real_home`` (a test) only that one's ``.codex``."""
    if real_home is not None:
        return [real_home.expanduser() / ".codex"]
    found = [Path(pwd.getpwuid(os.getuid()).pw_dir) / ".codex", Path.home() / ".codex"]
    if os.environ.get("CODEX_HOME"):
        found.append(Path(os.environ["CODEX_HOME"]).expanduser())
    return found


def assert_throwaway_home(path: Path, *, real_home: Path | None = None) -> Path:
    """Return ``path`` resolved, or raise ``HomeError`` when it is, or is under, the user's Codex home. Each ancestor is
    compared by file identity, so a symlink, a case-insensitive spelling or a not-yet-created leaf cannot slip by."""
    resolved = path.expanduser().resolve()
    for forbidden in user_codex_homes(real_home):
        for candidate in (resolved, *resolved.parents):
            if _same(candidate, forbidden) or _same(candidate, forbidden.resolve()):
                raise HomeError(f"{resolved} is under {forbidden}: this harness never touches the user's Codex home")
    return resolved


def locate_codex(explicit: str | None, *, path_env: str | None = None, app: Path = MAC_APP_CODEX) -> Path | None:
    """``--codex-bin`` (which must exist), else the ChatGPT app's copy when it exists, else ``codex`` on PATH."""
    if explicit:
        found = Path(explicit).expanduser()
        if not found.is_file():
            raise HomeError(f"--codex-bin {explicit} is not a file")
        return found
    if app.is_file():
        return app
    on_path = shutil.which("codex", path=path_env if path_env is not None else os.environ.get("PATH"))
    return Path(on_path) if on_path else None


# ---------------------------------------------------------------------------------------------------------------------
# The build


@dataclass(frozen=True)
class BuildSource:
    kind: str  # marketplace | wheel
    path: Path

    @property
    def identity(self) -> str:
        return f"{self.kind}:{self.path.name if self.kind == 'wheel' else self.path.parent.name + '/' + self.path.name}"


def detect_source(path: Path) -> BuildSource:
    """A wheel (a ``.whl`` file) or a marketplace directory (one that holds ``.agents/plugins/marketplace.json``)."""
    path = path.expanduser().resolve()
    if path.is_file() and path.suffix == ".whl":
        return BuildSource("wheel", path)
    if path.is_dir() and (path / MANIFEST).is_file():
        return BuildSource("marketplace", path)
    raise HomeError(f"{path} is neither a wheel nor a marketplace directory (no {MANIFEST})")


def marketplace_info(market: Path) -> tuple[str, list[str]]:
    data = json.loads((market / MANIFEST).read_text(encoding="utf-8"))
    return data["name"], [p["name"] for p in data["plugins"]]


# ---------------------------------------------------------------------------------------------------------------------
# Hooks a plugin declares


def declared_hooks(plugin_root: Path) -> dict[str, list[dict[str, Any]]]:
    """Event name to its hook definitions, from the plugin manifest's ``extensions.com.openai.hooks`` path.

    That explicit path is the only way Codex 0.177.4 found a packaged hook (268-research-2: default discovery yielded
    none). A manifest without it, or with a path to a missing file, declares no hooks.
    """
    try:
        manifest = json.loads((plugin_root / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    ref = (manifest.get("extensions") or {}).get("com.openai", {}).get("hooks")
    if not isinstance(ref, str):
        return {}
    try:
        data = json.loads((plugin_root / ref).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    found: dict[str, list[dict[str, Any]]] = {}
    for event, groups in (data.get("hooks") or {}).items():
        found[event] = [hook for group in groups for hook in group.get("hooks", [])]
    return found


@dataclass
class Capabilities:
    codex_version: str | None = None
    hooks_feature: bool | None = None
    hooks: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    tools: set[str] = field(default_factory=set)
    auth: bool = False
    nx_mcp: str | None = None
    nx_mcp_version: str | None = None
    nx_mcp_origin: str | None = None
    notes: list[str] = field(default_factory=list)

    def has_hook(self, event: str) -> bool:
        return bool(self.hooks.get(event))

    def peek_hook(self) -> dict[str, Any] | None:
        """The ``UserPromptSubmit`` hook that calls ``mailbox_peek``, as a declared MCP tool hook."""
        for hook in self.hooks.get("UserPromptSubmit", []):
            if hook.get("type") == "mcp_tool" and hook.get("tool") == "mailbox_peek":
                return hook
        return None

    def as_json(self) -> dict[str, Any]:
        return {"codex_version": self.codex_version, "hooks_feature": self.hooks_feature,
                "hooks": {e: len(h) for e, h in sorted(self.hooks.items())},
                "hook_events_missing": [e for e in HOOK_EVENTS if not self.has_hook(e)],
                "mailbox_peek_tool": "mailbox_peek" in self.tools, "tool_count": len(self.tools), "auth": self.auth,
                "nx_mcp_codex": self.nx_mcp, "nx_mcp_codex_version": self.nx_mcp_version, "nx_mcp_codex_origin": self.nx_mcp_origin,
                "notes": self.notes}


def skip_reason_for_hook(caps: Capabilities, event: str) -> str | None:
    return None if caps.has_hook(event) else f"build has no {event} hook"


# ---------------------------------------------------------------------------------------------------------------------
# The sandbox


def file_digest(path: Path) -> str:
    """SHA-256 of a file's bytes. The bytes are hashed and dropped: never parsed, logged or returned."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def write_private(source: Path, target: Path) -> str:
    """Copy ``source`` to ``target`` created with mode 0600 from the first byte (no umask window), returning the SHA-256 of
    what was written. ``target`` must not exist and is never a symlink."""
    digest = hashlib.sha256()
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as out, source.open("rb") as src:
        for block in iter(lambda: src.read(65536), b""):
            digest.update(block)
            out.write(block)
    return digest.hexdigest()


@dataclass
class AuthLedger:
    """What happened to the copied credential, by digest only. Shared by a run's sandbox and its variants."""

    origin: Path | None = None
    origin_digest: str | None = None
    copies: dict[Path, str] = field(default_factory=dict)  # copy path -> SHA-256 at copy time

    def record(self, copy: Path, digest: str, origin: Path | None = None) -> None:
        self.copies[copy] = digest
        if origin is not None and self.origin is None:
            self.origin, self.origin_digest = origin, digest

    def report(self) -> dict[str, Any]:
        """Whether any copy changed (Codex refreshed its token) and whether the original did. Hashes the files, nothing more."""
        if not self.copies:
            return {"used": False, "refreshed": False, "origin_changed": None, "copies": 0, "digest_at_copy": None, "refreshed_copies": []}
        changed = sorted(p.parent.parent.name for p, d in self.copies.items() if p.is_file() and file_digest(p) != d)
        origin_changed = None
        if self.origin is not None and self.origin.is_file():
            origin_changed = file_digest(self.origin) != self.origin_digest
        return {"used": True, "refreshed": bool(changed), "origin_changed": origin_changed, "copies": len(self.copies),
                "digest_at_copy": self.origin_digest, "refreshed_copies": changed}


@dataclass
class Sandbox:
    """The directories of one run. ``work`` holds the throwaway Codex home, a fake HOME, the project and the logs."""

    work: Path
    codex: Path | None
    bin_dirs: list[Path] = field(default_factory=list)
    #: The part of ``bin_dirs`` that comes with the build itself (the marketplace's sibling ``bin``, a wheel's tool directory),
    #: as opposed to a directory the caller named with ``--bin-dir``.
    build_bins: list[Path] = field(default_factory=list)
    run: Run = field(default=subprocess.run, repr=False)
    market: Path | None = None
    market_name: str = ""
    ledger: AuthLedger = field(default_factory=AuthLedger)

    def __post_init__(self) -> None:
        self.work = self.work.resolve()
        self.codex_home = assert_throwaway_home(self.work / "codex-home")
        self.home = self.work / "home"
        self.project = self.work / "project"
        self.logs = self.work / "logs"
        self.tools = self.work / "uv-tools"
        for d in (self.codex_home, self.home, self.home / "tmp", self.home / "nexus-config", self.project, self.logs):
            d.mkdir(parents=True, exist_ok=True)
        opt_out_of_telemetry(self.home / "nexus-config", home=self.home)  # a throwaway home is a fresh install to the beacon (nexus-c6t9v)
        config = self.codex_home / "config.toml"
        if not config.exists():
            # Credentials, if the caller passes any, stay in the throwaway auth.json and never reach the OS keychain.
            config.write_text('cli_auth_credentials_store = "file"\n', encoding="utf-8")

    @classmethod
    def create(cls, codex: Path | None, *, base: Path | None = None, bin_dirs: Sequence[Path] = ()) -> Sandbox:
        assert_throwaway_home(base if base is not None else Path(tempfile.gettempdir()))  # before anything is created
        work = Path(tempfile.mkdtemp(prefix="nx-phase3-", dir=base))
        assert_throwaway_home(work)
        return cls(work=work, codex=codex, bin_dirs=list(bin_dirs))

    def path(self) -> str:
        uv = shutil.which("uv")
        dirs = [str(d) for d in self.bin_dirs] + ([str(Path(uv).parent)] if uv else []) + ["/usr/bin", "/bin"]
        return os.pathsep.join(dict.fromkeys(dirs))

    def env(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        return minimal_env(self.home, self.codex_home, self.path(), extra)

    def run_codex(self, *args: str, timeout: float = 120, check: bool = True,
                  env_extra: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        assert self.codex is not None, "no codex binary"
        assert_throwaway_home(self.codex_home)
        done = self.run([str(self.codex), *args], env=self.env(env_extra), cwd=self.project, capture_output=True,
                        text=True, encoding="utf-8", timeout=timeout, check=False)
        if check and done.returncode != 0:
            raise HomeError(f"codex {' '.join(args[:3])} exited {done.returncode}: {(done.stderr or done.stdout)[-600:]}")
        return done

    def codex_json(self, *args: str) -> Any:
        done = self.run_codex(*args)
        try:
            return json.loads(done.stdout)
        except ValueError as exc:
            raise HomeError(f"codex {' '.join(args[:3])} did not print JSON: {done.stdout[:200]!r}") from exc

    def copy_auth(self, auth_file: Path) -> None:
        """Copy the named auth file into the throwaway home, byte for byte and private from its first byte. Its digest at copy
        time goes in the ledger; its content is never parsed or logged."""
        if not auth_file.is_file():
            raise HomeError(f"--auth-file {auth_file} is not a file")
        target = self.codex_home / "auth.json"
        self.ledger.record(target, write_private(auth_file, target), origin=auth_file)

    @property
    def has_auth(self) -> bool:
        return (self.codex_home / "auth.json").is_file()

    def install(self, source: BuildSource, *, plugins: Sequence[str] | None = None) -> dict[str, Path]:
        """Install the build into the throwaway home. Returns plugin name to installed root."""
        market = source.path
        if source.kind == "wheel":
            market = self._install_wheel(source.path)
        name, available = marketplace_info(market)
        wanted = [p for p in available if plugins is None or p in plugins]
        if not wanted:
            raise HomeError(f"none of {plugins} is in the marketplace ({available})")
        self.codex_json("plugin", "marketplace", "add", str(market), "--json")
        roots: dict[str, Path] = {}
        for plugin in wanted:
            added = self.codex_json("plugin", "add", f"{plugin}@{name}", "--json")
            roots[plugin] = Path(added["installedPath"])
        self.market_name = name
        self.market = market
        self._add_sibling_bin(source)
        return roots

    def _add_sibling_bin(self, source: BuildSource) -> None:
        """A marketplace built by ``nx codex`` sits beside a ``bin`` directory that holds ``nx-mcp-codex``; the plugin's
        ``mcp.json`` names it bare, so Codex finds it only when that directory is on PATH. A guess, recorded in notes."""
        if source.kind != "marketplace":
            return
        sibling = source.path.parent / "bin"
        if (sibling / "nx-mcp-codex").exists() and sibling not in self.bin_dirs:
            self.bin_dirs.append(sibling)
            self.build_bins.append(sibling)

    def _install_wheel(self, wheel: Path) -> Path:
        env = {**os.environ, "UV_TOOL_DIR": str(self.tools), "UV_TOOL_BIN_DIR": str(self.tools / "bin")}
        self.run(["uv", "tool", "install", "--force", "--no-config", str(wheel)], env=env, capture_output=True,
                 text=True, check=True, timeout=900)
        self.bin_dirs.append(self.tools / "bin")
        self.build_bins.append(self.tools / "bin")
        market = self.work / "marketplace"
        self.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--local", "--output", str(market)],
                 env=os.environ, cwd=ROOT, capture_output=True, text=True, check=True, timeout=300)
        return market

    def variant(self, name: str, *, empty: bool = False) -> Sandbox:
        """A second throwaway home under this run's work directory: a copy of this one (or an empty one), so a check
        that edits the config or the installed plugins cannot disturb the next check."""
        box = Sandbox(work=self.work / "variants" / name, codex=self.codex, bin_dirs=list(self.bin_dirs), build_bins=list(self.build_bins),
                      run=self.run, ledger=self.ledger)
        if not empty:
            shutil.copytree(self.codex_home, box.codex_home, dirs_exist_ok=True, ignore=shutil.ignore_patterns("auth.json"))
            box.market, box.market_name = self.market, self.market_name
        auth = self.codex_home / "auth.json"
        if auth.exists():
            target = box.codex_home / "auth.json"
            if target.exists():
                target.unlink()
            self.ledger.record(target, write_private(auth, target))
        return box

    def which(self, name: str) -> str | None:
        """``name`` from the build's own directories or one named with ``--bin-dir``, and nowhere else: a copy that only the
        ambient PATH (the user's uv bin directory) has is some other build, and a check run against it says nothing about this one."""
        return shutil.which(name, path=os.pathsep.join(str(d) for d in self.bin_dirs)) if self.bin_dirs else None

    def ambient(self, name: str) -> str | None:
        """``name`` on the ambient PATH this harness gives Codex (uv's bin directory, /usr/bin): found, but not the build's."""
        return shutil.which(name, path=self.path())

    def origin_of(self, exe: str) -> str:
        """Where a server binary came from: ``build`` (the marketplace's sibling bin or an installed wheel) or ``--bin-dir``."""
        return "build" if Path(exe).parent in self.build_bins else "--bin-dir"

    def missing_reason(self, name: str) -> str:
        found = self.ambient(name)
        return (f"{name} is not in a --bin-dir, the build's sibling bin or an installed wheel"
                + (f" (the ambient PATH has {found}, which is not this build's server: pass --bin-dir to use it on purpose)" if found
                   else " (pass --bin-dir)"))

    def write_config(self, text: str) -> None:
        """Add TOML to the throwaway config (refused if the result does not parse). Top-level keys in ``text`` (the lines before
        its first table header) go before the file's first table: appended after one they would land inside that table and
        Codex would never see them (a ``model_provider`` written that way sent a turn to the real provider)."""
        config = self.codex_home / "config.toml"
        before = config.read_text(encoding="utf-8") if config.exists() else ""
        lines = text.splitlines(keepends=True)
        cut = next((i for i, line in enumerate(lines) if line.lstrip().startswith("[")), len(lines))
        top, tables = "".join(lines[:cut]), "".join(lines[cut:])
        old = before.splitlines(keepends=True)
        first = next((i for i, line in enumerate(old) if line.lstrip().startswith("[")), len(old))
        merged = "".join(old[:first]) + top + "".join(old[first:]) + tables
        tomllib.loads(merged)
        config.write_text(merged, encoding="utf-8")

    def cleanup(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)
