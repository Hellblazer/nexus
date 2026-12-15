# SPDX-License-Identifier: AGPL-3.0-or-later
"""The throwaway Codex home, the install of a build into it, and the capability probe (RDR-268 Phase 3, nexus-c6t9v).

Rules this module enforces:

* Every Codex process runs with a ``CODEX_HOME`` and ``HOME`` created for the run. ``assert_throwaway_home`` refuses a
  path that is, or sits under, the user's own ``~/.codex``; the environment is built from scratch, so an inherited
  ``CODEX_HOME`` is never used.
* No credential is copied unless the caller names a file with ``--auth-file``. Its content is never read here: the file
  is copied to ``auth.json`` with mode 0600 and only its existence is looked at afterwards.
* A build comes in as a marketplace directory (the output of ``build_codex_plugins.py --local``) or as a wheel. A
  marketplace is registered with ``codex plugin marketplace add`` and its plugins with ``codex plugin add``, which is how
  RDR-268 Step 1 installs the package. A wheel is installed with ``uv tool install`` into a throwaway tool directory and
  paired with the marketplace this tree renders.
"""
from __future__ import annotations

import json
import os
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
from phase3_appserver import minimal_env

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


def assert_throwaway_home(path: Path, *, real_home: Path | None = None) -> Path:
    """Return ``path`` resolved, or raise ``HomeError`` when it is, or is under, the user's ``~/.codex``."""
    real = (real_home or Path.home()).expanduser()
    resolved = path.expanduser().resolve()
    for forbidden in {real / ".codex", (real / ".codex").resolve()}:
        if resolved == forbidden or forbidden in resolved.parents:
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
                "nx_mcp_codex": self.nx_mcp, "notes": self.notes}


def skip_reason_for_hook(caps: Capabilities, event: str) -> str | None:
    return None if caps.has_hook(event) else f"build has no {event} hook"


# ---------------------------------------------------------------------------------------------------------------------
# The sandbox


@dataclass
class Sandbox:
    """The directories of one run. ``work`` holds the throwaway Codex home, a fake HOME, the project and the logs."""

    work: Path
    codex: Path | None
    bin_dirs: list[Path] = field(default_factory=list)
    run: Run = field(default=subprocess.run, repr=False)
    market: Path | None = None
    market_name: str = ""

    def __post_init__(self) -> None:
        self.work = self.work.resolve()
        self.codex_home = assert_throwaway_home(self.work / "codex-home")
        self.home = self.work / "home"
        self.project = self.work / "project"
        self.logs = self.work / "logs"
        self.tools = self.work / "uv-tools"
        for d in (self.codex_home, self.home, self.home / "tmp", self.home / "nexus-config", self.project, self.logs):
            d.mkdir(parents=True, exist_ok=True)
        config = self.codex_home / "config.toml"
        if not config.exists():
            # Credentials, if the caller passes any, stay in the throwaway auth.json and never reach the OS keychain.
            config.write_text('cli_auth_credentials_store = "file"\n', encoding="utf-8")

    @classmethod
    def create(cls, codex: Path | None, *, base: Path | None = None, bin_dirs: Sequence[Path] = ()) -> Sandbox:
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
        """Copy the named auth file into the throwaway home. Nothing is read from it."""
        if not auth_file.is_file():
            raise HomeError(f"--auth-file {auth_file} is not a file")
        target = self.codex_home / "auth.json"
        shutil.copyfile(auth_file, target)
        target.chmod(0o600)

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

    def _install_wheel(self, wheel: Path) -> Path:
        env = {**os.environ, "UV_TOOL_DIR": str(self.tools), "UV_TOOL_BIN_DIR": str(self.tools / "bin")}
        self.run(["uv", "tool", "install", "--force", "--no-config", str(wheel)], env=env, capture_output=True,
                 text=True, check=True, timeout=900)
        self.bin_dirs.append(self.tools / "bin")
        market = self.work / "marketplace"
        self.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--local", "--output", str(market)],
                 env=os.environ, cwd=ROOT, capture_output=True, text=True, check=True, timeout=300)
        return market

    def variant(self, name: str, *, empty: bool = False) -> Sandbox:
        """A second throwaway home under this run's work directory: a copy of this one (or an empty one), so a check
        that edits the config or the installed plugins cannot disturb the next check."""
        box = Sandbox(work=self.work / "variants" / name, codex=self.codex, bin_dirs=list(self.bin_dirs), run=self.run)
        if not empty:
            shutil.copytree(self.codex_home, box.codex_home, dirs_exist_ok=True)
            box.market, box.market_name = self.market, self.market_name
        if (self.codex_home / "auth.json").exists():
            shutil.copyfile(self.codex_home / "auth.json", box.codex_home / "auth.json")
            (box.codex_home / "auth.json").chmod(0o600)
        return box

    def which(self, name: str) -> str | None:
        return shutil.which(name, path=self.path())

    def write_config(self, text: str) -> None:
        """Append TOML to the throwaway config (refused if the result does not parse)."""
        config = self.codex_home / "config.toml"
        before = config.read_text(encoding="utf-8") if config.exists() else ""
        tomllib.loads(before + text)
        config.write_text(before + text, encoding="utf-8")

    def cleanup(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)
