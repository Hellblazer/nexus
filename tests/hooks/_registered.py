# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run a ``conexus/hooks/hooks.json`` registration the way Claude Code does (RDR-258 Phase 6, nexus-2jomg.7).

A test that asks "does this registration make the hook behave" starts the registered argv, with ``${CLAUDE_PLUGIN_ROOT}``
substituted, a payload on stdin, and the hook's own ``timeout`` plus 30 s of start-up slack as the process limit (the
registered timeout itself is not asserted here). It never reads the wiring and compares text.

``Box`` is the machine the hook runs on: an empty home, no Nexus CLI on ``PATH`` and no generation layout, until a test
puts a fake program in ``bindir`` (:meth:`Box.fake`). ``uv`` stays reachable, since it is the launcher every entry starts.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from tests._platform import IS_WINDOWS, WINDOWS_SHEBANG, install_windows_exe_fake, scrubbed_env

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ROOT = REPO_ROOT / "conexus"
HOOKS_JSON = PLUGIN_ROOT / "hooks" / "hooks.json"


class Registration(NamedTuple):
    event: str
    matcher: str
    hook: dict[str, Any]

    @property
    def label(self) -> str:
        args = [a for a in self.hook.get("args", []) if isinstance(a, str)]
        tail = [Path(a.replace("\\", "/")).name if "/" in a or "\\" in a else a for a in args[8:]]
        return f"{self.event}:{self.matcher or '*'}:{'+'.join(tail) or self.hook.get('tool', self.hook.get('type'))}"


def registrations(event: str | None = None, *, kind: str | None = "command") -> list[Registration]:
    """Every registration, one per hook entry, in file order. *kind* ``None`` keeps ``mcp_tool`` entries too."""
    data = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))["hooks"]
    return [
        Registration(ev, group.get("matcher", ""), hook)
        for ev, groups in data.items()
        if event is None or ev == event
        for group in groups
        for hook in group.get("hooks", [])
        if kind is None or hook.get("type") == kind
    ]


def matching(event: str, value: str | None = None) -> list[Registration]:
    """The command registrations of *event* whose matcher selects *value* (a tool name, a start source, an end reason).
    An empty matcher, ``*`` and a missing one select everything; any other is a regular expression matched whole."""
    return [
        r for r in registrations(event)
        if value is None or r.matcher in ("", "*") or re.fullmatch(r.matcher, value)
    ]


HARNESS = REPO_ROOT / "tests" / "hooks" / "audience_harness.py"


def argv(hook: dict[str, Any], *, account_home: Path | None = None) -> list[str]:
    """The registered argv with the plugin root substituted. With *account_home*, ``audience_harness.py`` is inserted before the
    script, as the release battery's behaviour leg does: the plugin reads the account home from the OS account database, which
    no environment variable moves, so a hook that writes under it would otherwise write under the developer's own home."""
    out = [hook["command"], *(a.replace("${CLAUDE_PLUGIN_ROOT}", str(PLUGIN_ROOT)) for a in hook.get("args", []))]
    if account_home is not None:
        i = next(i for i, a in enumerate(out) if a.endswith(".py") and a.startswith(str(PLUGIN_ROOT)))
        out[i:i] = [str(HARNESS), str(account_home)]
    return out


@dataclass
class Box:
    root: Path
    env_extra: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("bin", "home", "config", "claude", "project", "uvbin"):
            (self.root / name).mkdir(exist_ok=True)
        uv = shutil.which("uv")
        assert uv, "uv is not on PATH; it is the launcher under test, so this is a failure, not a skip"
        # uv alone, not its directory: that directory usually holds the developer's own nx-hook too.
        alias = self.root / "uvbin" / Path(uv).name
        if not alias.exists():
            try:
                os.symlink(uv, alias)
            except OSError:
                try:
                    os.link(Path(uv).resolve(), alias)
                except OSError:
                    shutil.copy2(Path(uv).resolve(), alias)

    @property
    def bindir(self) -> Path:
        return self.root / "bin"

    @property
    def home(self) -> Path:
        return self.root / "home"

    @property
    def config(self) -> Path:
        return self.root / "config"

    @property
    def project(self) -> Path:
        return self.root / "project"

    def fake(self, name: str, body: str) -> Path:
        """Put a program *name* in ``bindir`` that runs the Python source *body* (a real ``.exe`` on Windows, which refuses
        a shebang script)."""
        if IS_WINDOWS:
            return install_windows_exe_fake(self.bindir, name, f"{WINDOWS_SHEBANG}\n{body}")
        path = self.bindir / name
        path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
        path.chmod(0o755)
        return path

    def env(self, **extra: str) -> dict[str, str]:
        system = [str(self.root / "uvbin"), *(["/usr/bin", "/bin"] if not IS_WINDOWS else [])]
        path = os.pathsep.join([str(self.bindir), *system])
        values = {
            "PATH": path,
            "HOME": str(self.home),
            "NEXUS_CONFIG_DIR": str(self.config),
            "CLAUDE_CONFIG_DIR": str(self.root / "claude"),
            "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT),
            "NX_TOOLS_DIR": str(self.root / "no-tools"),
            **self.env_extra,
            **extra,
        }
        if not IS_WINDOWS:
            return values
        # uv finds its Pythons and its cache through the profile variables on Windows: keep the host's, drop the
        # interpreter-selection ones, as tests/hooks/test_hook_launcher_uv._hook_env does.
        host = {k: v for k, v in os.environ.items() if k.upper() != "VIRTUAL_ENV" and not k.upper().startswith("PYTHON")}
        return scrubbed_env(**{**host, **values})

    def run(
        self, hook: dict[str, Any], payload: dict[str, Any] | str, *, harness: bool = True, **extra_env: str,
    ) -> subprocess.CompletedProcess[str]:
        """Start *hook* as registered. The payload is what Claude Code writes to stdin; ``cwd`` defaults to the box's project.
        *harness* points the account home at the box (see :func:`argv`) and turns the script's interpreter re-exec off."""
        if isinstance(payload, dict):
            payload = json.dumps({"cwd": str(self.project), **payload})
        return subprocess.run(
            argv(hook, account_home=self.home if harness else None), input=payload, capture_output=True, text=True, encoding="utf-8",
            timeout=int(hook.get("timeout", 60)) + 30, env=self.env(**extra_env), cwd=self.project, check=False,
        )


def context_of(proc: subprocess.CompletedProcess[str]) -> str:
    """The ``additionalContext`` a hook printed on stdout ('' when it printed nothing)."""
    if not proc.stdout.strip():
        return ""
    return json.loads(proc.stdout)["hookSpecificOutput"].get("additionalContext", "")
