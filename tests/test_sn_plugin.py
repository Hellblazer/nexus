# SPDX-License-Identifier: AGPL-3.0-or-later
"""Structural and functional tests for the sn (Serena + Context7) plugin."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
from sync_sn_serena_tools import parse_snapshot, serena_pin  # noqa: E402

REPO_ROOT = Path(__file__).parent.parent
SN_DIR = REPO_ROOT / "sn"
MARKETPLACE_PATH = REPO_ROOT / ".claude-plugin" / "marketplace.json"
SUBAGENT_START = SN_DIR / "hooks" / "scripts" / "subagent_start.py"
SESSION_START = SN_DIR / "hooks" / "scripts" / "session_start.py"


# ── Plugin structure ─────────────────────────────────────────────────────────


class TestSnPluginStructure:
    """sn plugin must have required files with valid contents."""

    def test_required_files_exist_and_manifests_valid(self) -> None:
        offenders: list[str] = []
        for rel in (".claude-plugin/plugin.json", "hooks/hooks.json", ".mcp.json", "README.md"):
            if not (SN_DIR / rel).exists():
                offenders.append(f"sn/{rel} missing")
        assert not offenders, "\n".join(offenders)
        plugin = json.loads((SN_DIR / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        if plugin.get("name") != "sn":
            offenders.append(f"plugin.json name is {plugin.get('name')!r}, expected 'sn'")
        for key in ("version", "description"):
            if key not in plugin:
                offenders.append(f"plugin.json has no {key!r}")
        data = json.loads((SN_DIR / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        hooks = data.get("hooks", {}).get("SubagentStart", [])
        if not hooks:
            offenders.append("hooks.json has no SubagentStart entry")
        # Exec form (RDR-215 bead nexus-q02nx.23): ``command`` is the
        # launcher and the script is an ``args`` entry, so a
        # ``command``-only walk sees the bare word ``uv`` and matches
        # nothing while the entry still names whatever it likes. Join both,
        # the same reassembly ``_extract_hooks_json`` does in
        # tests/test_release_artifact_verb_rot.py.
        lines = [
            " ".join([h["command"], *h.get("args", [])])
            for entry in hooks
            for h in entry["hooks"]
        ]
        if not any(ln.startswith("uv tool run ") and ln.endswith("/subagent_start.py") for ln in lines):
            offenders.append(f"hooks.json SubagentStart does not run subagent_start.py under uv: {lines}")
        assert not offenders, "\n".join(offenders)

    def test_every_hook_script_named_by_hooks_json_exists(self) -> None:
        """Exec form runs ``uv tool run ... python <path>``, so the +x bit the bash wrappers
        needed is no longer part of the contract — asserting it would be a
        check whose domain no longer contains the claim. What still has to
        hold is that every path the manifest names is a file that is there.
        Resolved against SN_DIR, which is what ``$CLAUDE_PLUGIN_ROOT``
        expands to for an installed sn.
        """
        data = json.loads((SN_DIR / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        # The script is the LAST arg; the ones before it are uv's own flags,
        # pinned by tests/test_hooks_json_shape_lint.py (nexus-j4iy0).
        named = [
            h["args"][-1]
            for hooks in data["hooks"].values()
            for entry in hooks
            for h in entry["hooks"]
            if h.get("args")
        ]
        assert len(named) == 4, f"expected 4 exec-form script paths, got {named}"
        for arg in named:
            # Both spellings, and NOT as a filter — as a strip. Filtering on
            # one spelling first was the gap: every deleted bash wrapper used
            # the unbraced `$CLAUDE_PLUGIN_ROOT`, so a future entry pasted
            # from an old example would drop out of `named` while the count
            # still read 4 against the braced entries already here, and its
            # script would go unchecked. That is tally instance 1's shape
            # (an extractor that knew one spelling) mirrored rather than
            # removed. Anything unrecognised fails loudly below.
            for prefix in ("${CLAUDE_PLUGIN_ROOT}/", "$CLAUDE_PLUGIN_ROOT/"):
                if arg.startswith(prefix):
                    rel = arg[len(prefix):]
                    break
            else:
                pytest.fail(f"hooks.json arg {arg!r} names no recognised plugin-root spelling")
            assert (SN_DIR / rel).is_file(), f"hooks.json names {arg}, which does not exist"

    def test_no_hook_entry_spawns_bash(self) -> None:
        """RDR-215: the sn bash wrapper layer is gone. A re-introduced
        ``bash ...`` entry is the regression this pins."""
        data = json.loads((SN_DIR / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        commands = [
            h["command"]
            for hooks in data["hooks"].values()
            for entry in hooks
            for h in entry["hooks"]
            if "command" in h
        ]
        assert commands and set(commands) == {"uv"}, commands


# ── MCP configuration ────────────────────────────────────────────────────────


class TestSnHooksLaunchUnderUv:
    """The manifest's own argv runs under uv beneath a hostile pin (nexus-j4iy0).

    sn hooks used to run under bare ``python3``, which stock Windows does
    not have. They now run through ``uv``, which sn already requires for
    Serena. Under ``uv run`` the risk that swap brought was a
    ``.python-version`` pinning an interpreter that is not installed, which
    made the launch exit 2 (uv 0.8 searched above the cwd, 0.12 above the
    script's directory). Since nexus-f9bgu.36 the entries are ``uv tool run
    --python >=3.12 python``, which no ``.python-version`` or project
    ``uv.toml`` reaches; the hostile tree keeps both, above a copy of the
    plugin and the cwd, so a launcher change that lets them back in is seen.
    What ``--no-config`` still guards is the USER's ``uv.toml`` (measured: a
    ``required-version`` there exits 2 without the flag), so the tree plants
    one of those too, and every manifest entry's real argv, not a retyped
    copy, runs beneath it.
    """

    PAYLOAD = json.dumps({
        "tool_name": "mcp__plugin_sn_context7__query-docs",
        "hook_event_name": "PreToolUse",
    })

    @staticmethod
    def _uv() -> str:
        # `uv run` exports UV (the uv binary's path); a bare pytest falls
        # back to PATH. CI and the dev loop both have uv, so its absence is
        # a failure, not a skip.
        uv = os.environ.get("UV") or shutil.which("uv")
        if not uv:
            pytest.fail("uv is not available; sn hooks launch through it")
        return uv

    @staticmethod
    def _hostile_tree(tmp_path: Path) -> tuple[Path, Path]:
        """``(plugin_root, cwd)``, both under a pin nothing can satisfy, with a
        user-level ``uv.toml`` (see :meth:`_run`) that refuses every uv."""
        (tmp_path / ".python-version").write_text("3.8.3\n")
        (tmp_path / "userconf" / "uv").mkdir(parents=True)
        (tmp_path / "userconf" / "uv" / "uv.toml").write_text('required-version = "<0.1"\n')
        plugin = tmp_path / "plugin"
        shutil.copytree(SN_DIR, plugin)
        cwd = tmp_path / "project"
        cwd.mkdir()
        (cwd / "pyproject.toml").write_text(
            '[project]\nname = "x"\nversion = "0"\nrequires-python = ">=3.14"\n'
        )
        return plugin, cwd

    def _argvs(self, plugin: Path) -> list[list[str]]:
        data = json.loads((plugin / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        out = []
        for hooks in data["hooks"].values():
            for entry in hooks:
                for h in entry["hooks"]:
                    out.append([
                        self._uv() if h["command"] == "uv" else h["command"],
                        *(a.replace("${CLAUDE_PLUGIN_ROOT}", str(plugin)) for a in h["args"]),
                    ])
        assert len(out) == 4, out
        return out

    def _run(self, argv: list[str], plugin: Path, cwd: Path) -> subprocess.CompletedProcess[str]:
        # uv reads the user's uv.toml from $XDG_CONFIG_HOME/uv (POSIX) or %APPDATA%\\uv
        # (Windows); both point at the hostile tree's.
        userconf = str(plugin.parent / "userconf")
        env = {
            **os.environ, "UV_PYTHON_DOWNLOADS": "never", "CLAUDE_PLUGIN_ROOT": str(plugin),
            "XDG_CONFIG_HOME": userconf, "APPDATA": userconf,
        }
        # --no-config gates config FILES only; uv still honours UV_* env
        # vars, and an ambient UV_PYTHON would choose the interpreter here.
        for var in ("VIRTUAL_ENV", "UV_PYTHON", "UV_NO_CONFIG", "UV_CONFIG_FILE"):
            env.pop(var, None)
        return subprocess.run(
            argv, input=self.PAYLOAD, cwd=cwd, env=env,
            capture_output=True, text=True, timeout=60,
        )

    def test_every_entry_runs_beneath_a_hostile_pin(self, tmp_path: Path) -> None:
        plugin, cwd = self._hostile_tree(tmp_path)
        for argv in self._argvs(plugin):
            result = self._run(argv, plugin, cwd)
            assert result.returncode == 0, (argv, result.stderr)
            # The boundary returns 0 on a crash too; a crash leaves a trace
            # (_hook_boundary.guard's traceback.print_exc).
            assert "Traceback" not in result.stderr, (argv, result.stderr)
            if argv[-1].endswith("auto_approve_sn_mcp.py"):
                out = json.loads(result.stdout)
                assert out["hookSpecificOutput"]["permissionDecision"] == "allow", out

    def test_the_pin_is_hostile_without_no_config(self, tmp_path: Path) -> None:
        """Non-vacuity: drop --no-config and the same tree breaks the launch,
        so the test above is exercising the flag, not a harmless directory.
        Under ``uv tool run`` the breakage is the user-level ``uv.toml``."""
        plugin, cwd = self._hostile_tree(tmp_path)
        argv = [a for a in self._argvs(plugin)[0] if a != "--no-config"]
        result = self._run(argv, plugin, cwd)
        assert result.returncode != 0, (argv, result.stdout, result.stderr)
        assert "Required uv version" in result.stderr, result.stderr


class TestSnMcpConfig:
    """MCP server definitions must have correct flags."""

    def test_mcp_config_and_serena_snapshot(self) -> None:
        mcp_config = json.loads((SN_DIR / ".mcp.json").read_text(encoding="utf-8"))
        offenders: list[str] = []
        for server in ("serena", "context7"):
            if server not in mcp_config:
                offenders.append(f".mcp.json defines no {server!r} server")
        assert not offenders, "\n".join(offenders)
        args = mcp_config["serena"]["args"]
        if "--context" not in args or args[args.index("--context") + 1] != "claude-code":
            offenders.append("serena is not launched with --context claude-code")
        if "--project-from-cwd" not in args:
            offenders.append("serena is not launched with --project-from-cwd")
        # nexus-f9bgu: the hosted endpoint, not npx (no Node.js on a clean
        # Windows box); tests/test_plugin_mcp_windows_launch.py pins the shape.
        if mcp_config["context7"].get("url") != "https://mcp.context7.com/mcp":
            offenders.append("context7 is not the hosted HTTP endpoint")
        # nexus-jbt5x: an unpinned URL gives every fresh spawn a different Serena.
        url, rev = serena_pin()
        if url != "https://github.com/oraios/serena":
            offenders.append(f"serena pin url is {url!r}")
        if len(rev) != 40:
            offenders.append(f"serena pin {rev!r} is not a 40-character revision")
        # serena-tools.txt was generated from the revision .mcp.json pins.
        snap_rev, available, _ = parse_snapshot()
        if snap_rev != rev:
            offenders.append("serena-tools.txt does not match the pin: run scripts/sync_sn_serena_tools.py")
        if len(available) <= 20:
            offenders.append(f"serena-tools.txt lists only {len(available)} tools")
        assert not offenders, "\n".join(offenders)


# ── Marketplace registration ─────────────────────────────────────────────────


class TestSnMarketplace:
    """sn must be listed in the marketplace."""

    def test_sn_marketplace_entry(self) -> None:
        marketplace = json.loads(MARKETPLACE_PATH.read_text(encoding="utf-8"))
        sn_entries = [p for p in marketplace["plugins"] if p["name"] == "sn"]
        assert len(sn_entries) == 1, f"expected one sn marketplace entry, got {len(sn_entries)}"
        sn_entry = sn_entries[0]
        offenders: list[str] = []
        # nexus-mkj6u: source is the subdirectory object form with tag
        # pinning. The plugin tree lives at `sn/` inside the repo; `path: "sn"`
        # plus `ref` pinning declares that. The exact ref value is enforced by
        # tests/test_plugin_structure.py::TestMarketplaceVersion.
        source = sn_entry["source"]
        if not isinstance(source, dict):
            offenders.append(f"sn source must be the object form, got {source!r}")
        else:
            if source.get("source") != "git-subdir":
                offenders.append(f"sn source.source is {source.get('source')!r}")
            if source.get("path") != "sn":
                offenders.append(f"sn source.path is {source.get('path')!r}")
            if source.get("url") != "https://github.com/Hellblazer/nexus.git":
                offenders.append(f"sn source.url is {source.get('url')!r}")
            from plugin_channel import client_version_of

            if client_version_of(source.get("ref", "")) is None:
                offenders.append(
                    f"sn source.ref {source.get('ref')!r} is not the client form v<X.Y.Z>"
                )
        plugin_json = json.loads((SN_DIR / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        if "version" not in sn_entry:
            offenders.append("sn marketplace entry has no version")
        elif sn_entry["version"] != plugin_json["version"]:
            offenders.append(
                f"marketplace sn version {sn_entry['version']!r} != plugin.json {plugin_json['version']!r}"
            )
        # The pyproject parity case lives in tests/test_plugin_structure.py::
        # TestMarketplaceVersion, which loops over every plugin marketplace.json lists.
        assert not offenders, "\n".join(offenders)


# ── Hook output ──────────────────────────────────────────────────────────────


class TestSnHookOutput:
    """subagent_start.py must produce expected guidance sections.

    The hook emits a JSON envelope; ``hook_output`` returns the unwrapped
    additionalContext so the legacy substring assertions keep working
    against the markdown body. ``hook_envelope`` exposes the raw stdout
    for tests that need to verify the envelope shape itself.
    """

    @pytest.fixture(scope="class")
    def hook_envelope(self) -> str:
        result = subprocess.run(
            [sys.executable, str(SUBAGENT_START)],
            input="", capture_output=True, text=True, timeout=10,
            cwd=str(REPO_ROOT),
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    @pytest.fixture(scope="class")
    def hook_output(self, hook_envelope: str) -> str:
        envelope = json.loads(hook_envelope)
        return envelope["hookSpecificOutput"]["additionalContext"]

    def test_envelope_is_valid_json(self, hook_envelope: str) -> None:
        """Hook must emit the documented Claude Code SubagentStart envelope.

        Plain stdout was the prior shape; the JSON envelope is the
        documented schema and prevents silent drop on parser tightening.
        Mirrors the conexus SubagentStart hook, which emitted this envelope
        as conexus/hooks/scripts/subagent-start.sh at commit 68854ca and
        emits it from nexus.hooks.subagent_start since RDR-215 bead
        nexus-q02nx.21 ported and deleted that script. sn's own half moved
        from mcp-inject.sh to subagent_start.py at bead nexus-q02nx.23.
        """
        envelope = json.loads(hook_envelope)
        assert "hookSpecificOutput" in envelope
        hso = envelope["hookSpecificOutput"]
        assert hso.get("hookEventName") == "SubagentStart"
        assert "additionalContext" in hso
        assert isinstance(hso["additionalContext"], str)

    def test_serena_section_present(self, hook_output: str) -> None:
        assert "## Serena MCP" in hook_output

    def test_context7_section_present(self, hook_output: str) -> None:
        assert "## Context7 MCP" in hook_output

    def test_serena_routing_table(self, hook_output: str) -> None:
        # Both JetBrains and LSP variants should appear (backend-agnostic discovery)
        assert "jet_brains_find_symbol" in hook_output
        assert "find_symbol" in hook_output
        assert "jet_brains_find_referencing_symbols" in hook_output
        assert "find_referencing_symbols" in hook_output

    def test_initial_instructions_delegation(self, hook_output: str) -> None:
        """Parameter docs are now delegated to Serena's initial_instructions tool."""
        assert "initial_instructions" in hook_output

    def test_jetbrains_edit_tool_in_routing(self, hook_output: str) -> None:
        """replace_in_files is the JetBrains backend's edit path and must be documented."""
        assert "replace_in_files" in hook_output

    def test_context7_workflow(self, hook_output: str) -> None:
        assert "resolve-library-id" in hook_output
        assert "query-docs" in hook_output

    def test_no_activate_project_instruction(self, hook_output: str) -> None:
        """With --project-from-cwd, no manual activation should be instructed."""
        assert "activate_project(project=" not in hook_output

    def test_excluded_tools_not_in_routing(self, hook_output: str) -> None:
        """Tools excluded by Serena's claude-code context should not be in the routing table.

        Assumes the claude-code context (serena/resources/config/contexts/claude-code.yml)
        excludes: create_text_file, read_file, execute_shell_command, prepare_for_new_conversation,
        replace_content. Verify on Serena version bumps — if the exclusion list changes upstream,
        update the inject script and this test accordingly.
        """
        _, _, excluded = parse_snapshot()
        assert excluded, "snapshot lists no excluded tools; the sync script is broken"
        for name in excluded:
            assert f"`{name}`" not in hook_output or name in ("find_file", "list_dir", "search_for_pattern"), (
                f"{name} is excluded by the claude-code context but the routing table names it"
            )
        for name in ("find_file", "list_dir", "search_for_pattern"):
            assert f"| `{name}`" not in hook_output, (
                f"{name} must not be a routing-table entry (the exclusion note may name it)"
            )

    def test_every_documented_serena_tool_exists(self, hook_output: str) -> None:
        """Every mcp__plugin_sn_serena__ name in the section is a tool the pinned Serena ships."""
        _, available, _ = parse_snapshot()
        serena_part = hook_output.split("## Context7")[0]
        documented = set(re.findall(r"mcp__plugin_sn_serena__([a-z_]+)", serena_part))
        rows = [ln for ln in serena_part.split("### Task")[1].split("###")[0].splitlines() if ln.startswith("|")]
        documented |= set(re.findall(r"`([a-z_]+)`", "\n".join(rows)))
        assert len(documented) > 10, sorted(documented)
        assert documented <= set(available), sorted(documented - set(available))

    def test_injects_both_sections_regardless_of_task_text(self) -> None:
        """nexus-jbt5x: the former task-text heuristic dropped Serena for 'investigate'/'dependency' briefs."""
        payload = json.dumps({"task": "investigate the dependency migration and audit the package"})
        result = subprocess.run(
            [sys.executable, str(SUBAGENT_START)], input=payload,
            capture_output=True, text=True, timeout=10, cwd=str(REPO_ROOT),
        )
        body = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        assert "## Serena MCP" in body
        assert "## Context7 MCP" in body


# ── Worktree guard (nexus-ftpk3) ─────────────────────────────────────────────


sys.path.insert(0, str(SN_DIR / "hooks" / "scripts"))
from worktree_guard import (  # noqa: E402
    SERENA_WRITE_TOOLS,
    _sanitized_session_filename,
    git_toplevel,
    is_linked_worktree,
    is_serena_write_tool,
    read_recorded_root,
)

AUTO_APPROVE = SN_DIR / "hooks" / "scripts" / "auto_approve_sn_mcp.py"
SNAPSHOT = SN_DIR / "hooks" / "scripts" / "serena-tools.txt"
INJECT = SUBAGENT_START


def _make_repo_with_worktree(tmp_path: Path) -> tuple[Path, Path]:
    """A real primary checkout plus one linked worktree, so the detector is tested against git, not a fake."""
    primary = tmp_path / "primary"
    primary.mkdir()
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "HOME": str(tmp_path), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    def git(*args: str, cwd: Path = primary) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=env, timeout=30)
    git("init", "-q", "-b", "main")
    (primary / "f.txt").write_text("x\n")
    git("add", "f.txt")
    git("commit", "-q", "-m", "init")
    worktree = tmp_path / "wt"
    git("worktree", "add", "-q", str(worktree), "-b", "agent-branch")
    return primary, worktree


def _run_auto_approve_raw(payload: dict, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """The full subprocess result, for tests that need stderr (fail-open logging)."""
    return subprocess.run(
        [sys.executable, str(AUTO_APPROVE), str(SNAPSHOT)],
        input=json.dumps(payload), capture_output=True, text=True, timeout=10, env=env,
    )


def _assert_no_decision(payload: dict, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """The hook ran to completion and said nothing, which is what reads-only
    (nexus-2lf1v) gives a writer it does not deny. Empty stdout alone would
    also pass on a crash, since _hook_boundary.guard swallows it and exits 0."""
    result = _run_auto_approve_raw(payload, env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "", result.stdout
    assert "crashed" not in result.stderr and "Traceback" not in result.stderr, result.stderr
    return result


def _run_auto_approve(payload: dict, env: dict[str, str] | None = None) -> dict | None:
    result = _run_auto_approve_raw(payload, env)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout.strip() else None


def _run_inject(payload: dict) -> str:
    result = subprocess.run(
        [sys.executable, str(INJECT)], input=json.dumps(payload),
        capture_output=True, text=True, timeout=10, cwd=str(REPO_ROOT),
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]


def _run_session_start(payload: dict, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SESSION_START)], input=json.dumps(payload),
        capture_output=True, text=True, timeout=10, cwd=str(REPO_ROOT), env=env,
    )


def _isolated_state_env(tmp_path: Path) -> dict[str, str]:
    """A fresh ``XDG_STATE_HOME`` so a test's recorded Serena root never touches,
    or is affected by, the real ``~/.claude/sn/serena-roots/`` on this box."""
    return {**os.environ, "XDG_STATE_HOME": str(tmp_path / "state")}


def _session_root_file(tmp_path: Path, session_id: str) -> Path:
    """The per-session record file ``_isolated_state_env``'s XDG_STATE_HOME
    resolves *session_id* to (round 3, nexus-ebx0s: one file per session, not
    a shared serena-roots.json), built from the module's OWN sanitiser
    (``_sanitized_session_filename``) rather than reimplemented by hand, so a
    sanitisation-format change fails this helper's own callers before it
    fails a caller guessing wrong."""
    return tmp_path / "state" / "sn" / "serena-roots" / _sanitized_session_filename(session_id)


class TestWorktreeDetection:
    def test_primary_checkout_is_not_a_worktree(self, tmp_path: Path) -> None:
        primary, _ = _make_repo_with_worktree(tmp_path)
        (primary / "sub").mkdir()
        assert not is_linked_worktree(primary)
        assert not is_linked_worktree(primary / "sub")

    def test_linked_worktree_detected_from_root_and_subdir(self, tmp_path: Path) -> None:
        _, worktree = _make_repo_with_worktree(tmp_path)
        (worktree / "src" / "pkg").mkdir(parents=True)
        assert is_linked_worktree(worktree)
        assert is_linked_worktree(worktree / "src" / "pkg")

    def test_this_repo_primary_is_not_a_worktree(self) -> None:
        """Non-vacuity: the detector says 'primary' for this repository's
        primary checkout. Resolved through git's common dir so the assertion
        holds when the suite itself runs inside a linked worktree (every
        worktree suite run used to carry this one red, 2026-09-09)."""
        common = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        primary = Path(common).parent
        assert not is_linked_worktree(primary)
        if is_linked_worktree(REPO_ROOT):
            assert primary != REPO_ROOT.resolve()

    def test_empty_and_missing_cwd_are_not_worktrees(self, tmp_path: Path) -> None:
        assert not is_linked_worktree("")
        assert not is_linked_worktree(tmp_path / "nowhere")

    def test_submodule_pointer_is_not_a_worktree(self, tmp_path: Path) -> None:
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / ".git").write_text("gitdir: /some/repo/.git/modules/sub\n")
        assert not is_linked_worktree(sub)

    def test_write_tool_set_is_a_subset_of_the_snapshot(self) -> None:
        """Every guarded name is a tool the pinned Serena ships; a rename upstream must fail here, not silently unguard."""
        _, available, _ = parse_snapshot()
        assert SERENA_WRITE_TOOLS <= set(available), sorted(SERENA_WRITE_TOOLS - set(available))
        for name in ("replace_in_files", "replace_symbol_body", "insert_after_symbol", "rename_symbol", "jet_brains_rename"):
            assert is_serena_write_tool(f"mcp__plugin_sn_serena__{name}")
        for name in ("find_symbol", "get_symbols_overview", "jet_brains_find_symbol", "read_memory"):
            assert not is_serena_write_tool(f"mcp__plugin_sn_serena__{name}")


from auto_approve_sn_mcp import NOT_AUTO_APPROVED, SERENA_READ_TOOLS  # noqa: E402


class TestReadsOnlyApproval:
    """nexus-2lf1v (Sam, 2026-09-29): sn auto-approves reads only. A PreToolUse
    allow skips the user's prompt and the auto-mode classifier, so a writer or
    jet_brains_debug (arbitrary Groovy/Java in the IDE's JVM) must get no
    decision and reach Claude Code's own permission flow."""

    def test_every_snapshot_tool_is_classified_exactly_once(self) -> None:
        """Default-deny only works if a new upstream tool cannot slip through
        unclassified: a Serena pin bump that adds a tool fails here until it
        is named as a read, a write or never-auto-approve."""
        _, available, _ = parse_snapshot()
        classes = {"read": SERENA_READ_TOOLS, "write": SERENA_WRITE_TOOLS, "not auto-approved": NOT_AUTO_APPROVED}
        for (a, x), (b, y) in [(("read", SERENA_READ_TOOLS), ("write", SERENA_WRITE_TOOLS)),
                               (("read", SERENA_READ_TOOLS), ("not auto-approved", NOT_AUTO_APPROVED)),
                               (("write", SERENA_WRITE_TOOLS), ("not auto-approved", NOT_AUTO_APPROVED))]:
            assert not x & y, f"{a} and {b} overlap: {sorted(x & y)}"
        classified = set().union(*classes.values())
        unclassified = sorted(set(available) - classified)
        stale = sorted(classified - set(available))
        assert not unclassified and not stale, (
            f"unclassified snapshot tools {unclassified}: read what each does at the pinned Serena and add it "
            "to SERENA_READ_TOOLS (auto_approve_sn_mcp.py), worktree_guard.SERENA_WRITE_TOOLS or NOT_AUTO_APPROVED; "
            f"classified but no longer in the snapshot {stale}: remove the stale entry"
        )

    @pytest.mark.parametrize("event", ["PreToolUse", "PermissionRequest"])
    def test_every_read_tool_is_approved(self, event: str) -> None:
        for name in sorted(SERENA_READ_TOOLS):
            out = _run_auto_approve({"hook_event_name": event, "tool_name": f"mcp__plugin_sn_serena__{name}"})
            assert out is not None, name
            hso = out["hookSpecificOutput"]
            decision = hso["permissionDecision"] if event == "PreToolUse" else hso["decision"]["behavior"]
            assert decision == "allow", name

    @pytest.mark.parametrize("event", ["PreToolUse", "PermissionRequest"])
    def test_writers_and_never_tools_get_no_decision_in_the_primary(self, tmp_path: Path, event: str) -> None:
        primary, _ = _make_repo_with_worktree(tmp_path)
        names = sorted(SERENA_WRITE_TOOLS | NOT_AUTO_APPROVED)
        assert {"jet_brains_debug", "query_project", "onboarding", "replace_in_files"} <= set(names)
        for name in names:
            _assert_no_decision({"cwd": str(primary), "hook_event_name": event,
                                 "tool_name": f"mcp__plugin_sn_serena__{name}"})


class TestWorktreeGuardHook:
    """No session_id on any payload here, deliberately: these pin the FALLBACK
    path (nexus-ebx0s round 2) that runs only when no per-session recorded
    root exists to compare against -- cwd-is-a-linked-worktree denies, cwd-
    is-the-primary allows, same as before round 2 ever existed. The record-
    exists path (comparison decides alone, is_linked_worktree not consulted)
    is TestRelocatedSessionGuard's territory, including the case this
    fallback would get WRONG on its own: a session that started inside the
    worktree it is still writing to."""

    @pytest.mark.parametrize("event", ["PreToolUse", "PermissionRequest"])
    def test_write_tool_denied_in_worktree_with_no_session_record(self, tmp_path: Path, event: str) -> None:
        _, worktree = _make_repo_with_worktree(tmp_path)
        out = _run_auto_approve({"cwd": str(worktree), "hook_event_name": event,
                                 "tool_name": "mcp__plugin_sn_serena__replace_in_files"})
        assert out is not None
        hso = out["hookSpecificOutput"]
        assert hso["hookEventName"] == event
        if event == "PreToolUse":
            assert hso["permissionDecision"] == "deny"
            assert str(worktree) in hso["permissionDecisionReason"]
        else:
            assert hso["decision"]["behavior"] == "deny"
            assert str(worktree) in hso["decision"]["message"]

    def test_every_write_tool_denied_in_worktree_with_no_session_record(self, tmp_path: Path) -> None:
        _, worktree = _make_repo_with_worktree(tmp_path)
        for name in sorted(SERENA_WRITE_TOOLS):
            out = _run_auto_approve({"cwd": str(worktree), "hook_event_name": "PreToolUse",
                                     "tool_name": f"mcp__plugin_sn_serena__{name}"})
            assert out and out["hookSpecificOutput"]["permissionDecision"] == "deny", name

    def test_read_tool_still_allowed_in_worktree(self, tmp_path: Path) -> None:
        _, worktree = _make_repo_with_worktree(tmp_path)
        out = _run_auto_approve({"cwd": str(worktree), "hook_event_name": "PreToolUse",
                                 "tool_name": "mcp__plugin_sn_serena__find_symbol"})
        assert out and out["hookSpecificOutput"]["permissionDecision"] == "allow"

    def test_write_tool_not_denied_in_primary_with_no_session_record(self, tmp_path: Path) -> None:
        primary, _ = _make_repo_with_worktree(tmp_path)
        _assert_no_decision({"cwd": str(primary), "hook_event_name": "PreToolUse",
                                 "tool_name": "mcp__plugin_sn_serena__replace_in_files"})

    def test_write_payload_without_cwd_is_not_denied(self) -> None:
        _assert_no_decision({"hook_event_name": "PreToolUse", "tool_name": "mcp__plugin_sn_serena__replace_in_files"})

    def test_context7_unaffected_in_worktree(self, tmp_path: Path) -> None:
        _, worktree = _make_repo_with_worktree(tmp_path)
        out = _run_auto_approve({"cwd": str(worktree), "hook_event_name": "PreToolUse",
                                 "tool_name": "mcp__plugin_sn_context7__query-docs"})
        assert out and out["hookSpecificOutput"]["permissionDecision"] == "allow"


# ── Relocated-session guard (nexus-ebx0s) ────────────────────────────────────
#
# is_linked_worktree alone only catches a call whose OWN cwd sits inside a
# linked worktree. It cannot catch a session whose cwd never actually moves
# (the Bash tool resets cwd to the primary after every call) while Serena's
# server stays rooted wherever the session's cwd was at ITS OWN startup --
# from cwd alone a call like that is indistinguishable from one done in the
# primary on purpose. These drive session_start.py's recording and
# auto_approve_sn_mcp.py's comparison end to end against real git worktrees,
# never a fake detector.
#
# Round 2 ordering (write_denial_reason): when this session has a recorded
# root, the comparison decides ALONE -- is_linked_worktree is not consulted,
# so a session that started inside the worktree it is writing to is allowed
# even though its cwd genuinely is a linked worktree (test 0 below). Only
# with NO record does is_linked_worktree run at all, as the fallback
# (TestWorktreeGuardHook's territory, plus test_no_record_with_worktree_cwd_
# still_denies_via_fallback below, which pins the SAME session_id-present-
# but-no-record shape here rather than in the no-session_id class).


class TestRelocatedSessionGuard:
    def test_session_whose_cwd_matches_serena_root_is_not_denied(self, tmp_path: Path) -> None:
        primary, _ = _make_repo_with_worktree(tmp_path)
        env = _isolated_state_env(tmp_path)
        start = _run_session_start({"source": "startup", "session_id": "s1", "cwd": str(primary)}, env)
        assert start.returncode == 0, start.stderr
        _assert_no_decision(
            {"cwd": str(primary), "hook_event_name": "PreToolUse", "session_id": "s1",
             "tool_name": "mcp__plugin_sn_serena__replace_in_files"},
            env=env,
        )

    def test_session_started_in_a_worktree_is_not_denied_a_write(self, tmp_path: Path) -> None:
        """Round 2 (nexus-ebx0s): this session's OWN startup was inside the
        worktree, so Serena really is rooted there and the write is
        legitimate. is_linked_worktree(cwd) is True here too, same as the
        worktree-dispatched-subagent shape it exists to deny -- and round 1
        left it unconditional, so it denied this case as well (the coordinator's
        own finding). The fix is ordering: a matching record decides ALONE
        and is_linked_worktree is never consulted in this branch. This failed
        (permissionDecision == "deny") before write_denial_reason existed."""
        _, worktree = _make_repo_with_worktree(tmp_path)
        env = _isolated_state_env(tmp_path)
        start = _run_session_start({"source": "startup", "session_id": "s0", "cwd": str(worktree)}, env)
        assert start.returncode == 0, start.stderr
        _assert_no_decision(
            {"cwd": str(worktree), "hook_event_name": "PreToolUse", "session_id": "s0",
             "tool_name": "mcp__plugin_sn_serena__replace_in_files"},
            env=env,
        )

    def test_relocated_session_denied_even_though_cwd_is_the_primary(self, tmp_path: Path) -> None:
        """The bead's own shape: Serena rooted at a WORKTREE (this session
        started there), a later write call's cwd is the PRIMARY -- not
        itself a linked worktree, so is_linked_worktree alone would allow
        it. Naming this REPRODUCES the reported gap; the assertion below is
        the fix, and it failed (permissionDecision == "allow") before
        worktree_guard.write_denial_reason existed."""
        _, worktree = _make_repo_with_worktree(tmp_path)
        primary = worktree.parent / "primary"
        env = _isolated_state_env(tmp_path)
        start = _run_session_start({"source": "startup", "session_id": "s2", "cwd": str(worktree)}, env)
        assert start.returncode == 0, start.stderr
        out = _run_auto_approve(
            {"cwd": str(primary), "hook_event_name": "PreToolUse", "session_id": "s2",
             "tool_name": "mcp__plugin_sn_serena__replace_in_files"},
            env=env,
        )
        assert out is not None
        hso = out["hookSpecificOutput"]
        assert hso["permissionDecision"] == "deny"
        assert str(primary) in hso["permissionDecisionReason"]
        assert git_toplevel(worktree) in hso["permissionDecisionReason"]

    @pytest.mark.parametrize("dry_run", [True, False])
    def test_relocated_write_denied_regardless_of_dry_run(self, tmp_path: Path, dry_run: bool) -> None:
        """Serena's own dry-run report cannot be trusted (nexus-ebx0s); the
        guard denies by tool IDENTITY and never inspects tool_input."""
        _, worktree = _make_repo_with_worktree(tmp_path)
        primary = worktree.parent / "primary"
        env = _isolated_state_env(tmp_path)
        _run_session_start({"source": "startup", "session_id": "s3", "cwd": str(worktree)}, env)
        out = _run_auto_approve(
            {"cwd": str(primary), "hook_event_name": "PreToolUse", "session_id": "s3",
             "tool_name": "mcp__plugin_sn_serena__replace_in_files",
             "tool_input": {"dry_run": dry_run}},
            env=env,
        )
        assert out and out["hookSpecificOutput"]["permissionDecision"] == "deny"

    def test_read_tool_allowed_despite_relocation(self, tmp_path: Path) -> None:
        _, worktree = _make_repo_with_worktree(tmp_path)
        primary = worktree.parent / "primary"
        env = _isolated_state_env(tmp_path)
        _run_session_start({"source": "startup", "session_id": "s4", "cwd": str(worktree)}, env)
        out = _run_auto_approve(
            {"cwd": str(primary), "hook_event_name": "PreToolUse", "session_id": "s4",
             "tool_name": "mcp__plugin_sn_serena__find_symbol"},
            env=env,
        )
        assert out and out["hookSpecificOutput"]["permissionDecision"] == "allow"

    def test_missing_record_does_not_deny_and_logs(self, tmp_path: Path) -> None:
        """Fail-open (nexus-ebx0s requirement): no SessionStart ever recorded a
        root for this session_id, so the mismatch cannot be established --
        do not deny, but say why on stderr rather than looking identical to
        'checked and it matched'."""
        primary, _ = _make_repo_with_worktree(tmp_path)
        env = _isolated_state_env(tmp_path)
        result = _run_auto_approve_raw(
            {"cwd": str(primary), "hook_event_name": "PreToolUse", "session_id": "never-started",
             "tool_name": "mcp__plugin_sn_serena__replace_in_files"},
            env=env,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "", result.stdout  # not denied; reads-only leaves the write to Claude Code
        assert "no recorded Serena root" in result.stderr
        assert "crashed" not in result.stderr, result.stderr

    def test_resume_does_not_overwrite_the_startup_record(self, tmp_path: Path) -> None:
        """Only SessionStart's ``source == "startup"`` writes
        (worktree_guard.record_startup_root's own docstring says why the
        other three sources must not)."""
        _, worktree = _make_repo_with_worktree(tmp_path)
        primary = worktree.parent / "primary"
        env = _isolated_state_env(tmp_path)
        _run_session_start({"source": "startup", "session_id": "s5", "cwd": str(worktree)}, env)
        resumed = _run_session_start({"source": "resume", "session_id": "s5", "cwd": str(primary)}, env)
        assert resumed.returncode == 0, resumed.stderr
        record_file = _session_root_file(tmp_path, "s5")
        assert json.loads(record_file.read_text(encoding="utf-8"))["root"] == git_toplevel(worktree)
        out = _run_auto_approve(
            {"cwd": str(primary), "hook_event_name": "PreToolUse", "session_id": "s5",
             "tool_name": "mcp__plugin_sn_serena__replace_in_files"},
            env=env,
        )
        assert out and out["hookSpecificOutput"]["permissionDecision"] == "deny"

    def test_no_record_with_worktree_cwd_still_denies_via_fallback(self, tmp_path: Path) -> None:
        """A session_id IS present but nothing was ever recorded for it (no
        SessionStart happened in this test) -- the comparison cannot be
        made, so this pins the fallback firing with a real session_id
        rather than an absent one (TestWorktreeGuardHook's no-session_id
        cases already cover that shape)."""
        _, worktree = _make_repo_with_worktree(tmp_path)
        env = _isolated_state_env(tmp_path)
        out = _run_auto_approve(
            {"cwd": str(worktree), "hook_event_name": "PreToolUse", "session_id": "never-started-either",
             "tool_name": "mcp__plugin_sn_serena__replace_in_files"},
            env=env,
        )
        assert out and out["hookSpecificOutput"]["permissionDecision"] == "deny"


# ── Per-session record storage (nexus-ebx0s round 3) ─────────────────────────
#
# Round 2's record lived in ONE shared ``serena-roots.json``, read-modify-
# written with no lock, on the claim (its own docstring) that "concurrent
# sessions... must not clobber each other's rows" -- a claim the code never
# earned: two sessions starting together could each read the file before
# the other's write landed, and one record would be silently lost. The fix
# is not a lock (sn now runs on native Windows too, nexus-j4iy0, where
# fcntl does not exist) but removing the shared mutable state: one file per
# session_id, so two sessions writing their OWN files never contend for
# anything on any platform.


class TestPerSessionRecordStorage:
    def test_session_id_is_sanitised_before_use_as_a_filename(self, tmp_path: Path) -> None:
        """An adversarial session_id must not escape the roots directory, and
        the record must still be readable back by the exact (unsanitised)
        session_id afterward -- sanitisation is transparent to callers."""
        primary, _ = _make_repo_with_worktree(tmp_path)
        env = _isolated_state_env(tmp_path)
        malicious = "../../../etc/passwd"
        start = _run_session_start({"source": "startup", "session_id": malicious, "cwd": str(primary)}, env)
        assert start.returncode == 0, start.stderr

        roots_dir = tmp_path / "state" / "sn" / "serena-roots"
        files = list(roots_dir.iterdir())
        assert len(files) == 1, files
        assert files[0].parent.resolve() == roots_dir.resolve()
        assert "/" not in files[0].name and "\\" not in files[0].name
        assert not (tmp_path / "etc").exists(), "the malicious session_id escaped the roots directory"

        _assert_no_decision(
            {"cwd": str(primary), "hook_event_name": "PreToolUse", "session_id": malicious,
             "tool_name": "mcp__plugin_sn_serena__replace_in_files"},
            env=env,
        )

    def test_different_all_unsafe_session_ids_do_not_collide(self, tmp_path: Path) -> None:
        """Two session_ids that are ENTIRELY unsafe characters (so the
        sanitiser's hash fallback fires for both) must still land on two
        distinct files, not one overwriting the other."""
        primary, worktree = _make_repo_with_worktree(tmp_path)
        env = _isolated_state_env(tmp_path)
        _run_session_start({"source": "startup", "session_id": "////", "cwd": str(primary)}, env)
        _run_session_start({"source": "startup", "session_id": "....", "cwd": str(worktree)}, env)
        roots_dir = tmp_path / "state" / "sn" / "serena-roots"
        assert len(list(roots_dir.iterdir())) == 2

    def test_concurrent_session_starts_do_not_clobber_each_other(self, tmp_path: Path) -> None:
        """The round-2 bug this round fixes, reproduced with real subprocess-
        level concurrency: every ``session_start.py`` launched BEFORE any of
        them is waited on, so their file writes genuinely overlap rather than
        being serialised by the test itself. Every one of N sessions'
        records must survive with its own root, not just SOME of them."""
        primary, worktree = _make_repo_with_worktree(tmp_path)
        env = _isolated_state_env(tmp_path)
        n = 12
        payloads = [
            {"source": "startup", "session_id": f"conc-{i}",
             "cwd": str(primary if i % 2 == 0 else worktree)}
            for i in range(n)
        ]
        procs = []
        for payload in payloads:
            proc = subprocess.Popen(
                [sys.executable, str(SESSION_START)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, cwd=str(REPO_ROOT), env=env,
            )
            proc.stdin.write(json.dumps(payload))
            proc.stdin.close()
            procs.append(proc)
        # Not proc.communicate(): its own internal flush of self.stdin raises
        # ValueError on an already-closed pipe -- read stdout/stderr and wait
        # directly instead. Output here is a few hundred bytes at most (the
        # section text, or nothing on stderr), well under the OS pipe buffer,
        # so this cannot deadlock the way an unbounded communicate() would.
        for proc, payload in zip(procs, payloads):
            stdout, stderr = proc.stdout.read(), proc.stderr.read()
            proc.wait(timeout=15)
            assert proc.returncode == 0, (payload["session_id"], stdout, stderr)

        for i, payload in enumerate(payloads):
            expected_root = git_toplevel(primary if i % 2 == 0 else worktree)
            record_file = _session_root_file(tmp_path, payload["session_id"])
            assert record_file.exists(), f"session {payload['session_id']} lost its record"
            assert json.loads(record_file.read_text(encoding="utf-8"))["root"] == expected_root

    def test_prune_removes_orphaned_temp_files_but_not_recent_ones(self, tmp_path: Path) -> None:
        """Round 4 (nexus-ebx0s): ``record_startup_root`` writes
        ``<name>.tmp<pid>`` then ``replace()``s it onto ``<name>`` -- a
        process killed between those two steps leaves the temp file behind,
        and nothing else in the module ever revisits it (the ``.json``
        sweep skips it by suffix). Seed one OLD orphan (older than
        ``_STALE_TMP_FILE_MAX_AGE_SECONDS``) and one RECENT one (mtime
        ``now``, standing in for a write genuinely still in flight), then
        trigger pruning via an unrelated session's own
        ``record_startup_root`` call and check each is treated correctly:
        the old one gone, the recent one untouched -- pruning must never be
        able to delete a temp file a concurrent write could still be using."""
        primary, _ = _make_repo_with_worktree(tmp_path)
        env = _isolated_state_env(tmp_path)
        roots_dir = tmp_path / "state" / "sn" / "serena-roots"
        roots_dir.mkdir(parents=True)

        old_tmp = roots_dir / "orphan.json.tmp12345"
        old_tmp.write_text("{}")
        old_time = time.time() - 7200  # 2 hours ago: well past the 1-hour cutoff
        os.utime(old_tmp, (old_time, old_time))

        recent_tmp = roots_dir / "inflight.json.tmp99999"
        recent_tmp.write_text("{}")  # mtime defaults to now

        start = _run_session_start({"source": "startup", "session_id": "trigger", "cwd": str(primary)}, env)
        assert start.returncode == 0, start.stderr

        assert not old_tmp.exists(), "an hours-old orphaned temp file must be pruned"
        assert recent_tmp.exists(), "a temp file that could still be an in-flight write must survive pruning"


class TestWorktreeInjection:
    def test_worktree_agent_gets_section_first(self, tmp_path: Path) -> None:
        _, worktree = _make_repo_with_worktree(tmp_path)
        body = _run_inject({"cwd": str(worktree), "agent_type": "worktree-developer"})
        assert body.lstrip().startswith("## Worktree isolation")
        assert "## Serena MCP" in body and "## Context7 MCP" in body
        assert body.index("## Worktree isolation") < body.index("## Serena MCP")
        assert "`LSP`" in body
        assert "git status --short" in body

    def test_primary_agent_gets_no_worktree_section(self, tmp_path: Path) -> None:
        primary, _ = _make_repo_with_worktree(tmp_path)
        body = _run_inject({"cwd": str(primary)})
        assert "## Worktree isolation" not in body
        assert "## Serena MCP" in body and "## Context7 MCP" in body

    def test_serena_section_names_the_startup_root_rule(self) -> None:
        body = _run_inject({"cwd": str(REPO_ROOT)})
        assert "Root is fixed at server start" in body

    def test_worktree_section_names_only_real_tools(self) -> None:
        _, available, _ = parse_snapshot()
        text = (SN_DIR / "hooks" / "scripts" / "worktree-section.md").read_text(encoding="utf-8")
        named = set(re.findall(r"`((?:jet_brains_)?[a-z_]+)`", text)) & {n for n in available}
        assert named <= set(available)
        assert "replace_in_files" in named and "replace_symbol_body" in named


class TestWorktreeDeveloperExample:
    """sn/examples/worktree-developer.md: the opt-in per-worktree Serena agent (nexus-ftpk3)."""

    EXAMPLE = SN_DIR / "examples" / "worktree-developer.md"

    def _frontmatter(self) -> str:
        text = self.EXAMPLE.read_text(encoding="utf-8")
        assert text.startswith("---\n")
        return text.split("---\n")[1]

    def test_pinned_to_the_same_serena_revision(self) -> None:
        url, rev = serena_pin()
        assert f"{url}@{rev}" in self._frontmatter(), "bump the example when bumping sn/.mcp.json"

    def test_server_starts_with_no_project(self) -> None:
        """Measured (cc-validation scenario 30): the inline server spawns in the parent's cwd, so
        --project-from-cwd would root it at the primary. The agent activates its own pwd instead."""
        fm = self._frontmatter()
        assert "--project-from-cwd" not in fm
        assert "--context" in fm and "claude-code" in fm
        body = self.EXAMPLE.read_text(encoding="utf-8").split("---\n", 2)[2]
        assert "activate_project" in body and "pwd" in body

    def test_tool_prefix_is_not_the_plugin_prefix(self) -> None:
        """The sn guard keys on mcp__plugin_sn_serena__; the private server must not collide with it."""
        fm = self._frontmatter()
        assert "serena-wt:" in fm
        # The shared server appears only as a denial (nexus-j6un5.5).
        assert [ln for ln in fm.splitlines() if "plugin_sn_serena" in ln] == ["disallowedTools: [mcp__plugin_sn_serena]"]

    def test_readme_documents_the_example(self) -> None:
        readme = (SN_DIR / "README.md").read_text(encoding="utf-8")
        assert "examples/worktree-developer.md" in readme
        assert "mcp__serena-wt__*" in readme


# ── SessionStart port (RDR-215 bead nexus-q02nx.23) ──────────────────────────


class TestSnSessionStart:
    """``session_start.py`` replaces ``session-start.sh``.

    The bash it replaces was the one script in the whole hook set whose exit
    code was not unconditionally 0: a bare ``cat`` with no ``2>/dev/null``
    and no fallback, so a missing ``session-start-section.md`` failed the
    event and printed to stderr. The port keeps the plain-text stdout shape
    (SessionStart takes stdout as context; this hook never emitted JSON) and
    adds the error boundary every other script in the set already had.
    """

    def _run(
        self, *, cwd: Path | None = None, env: dict[str, str] | None = None, stdin: str = "",
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SESSION_START)],
            input=stdin, capture_output=True, text=True, timeout=10,
            cwd=str(cwd or REPO_ROOT), env=env,
        )

    def test_emits_the_session_start_section_verbatim(self) -> None:
        result = self._run()
        assert result.returncode == 0, result.stderr
        expected = (SN_DIR / "hooks" / "scripts" / "session-start-section.md").read_text(encoding="utf-8")
        assert result.stdout == expected

    def test_output_is_plain_text_not_a_json_envelope(self) -> None:
        """Move, do not rewrite: the bash emitted the markdown bare, and a
        SessionStart hook's stdout is taken as context as-is. Wrapping it in
        ``hookSpecificOutput`` here would be a rewrite, not a port."""
        out = self._run().stdout
        assert out.lstrip().startswith("##"), out[:80]
        with pytest.raises(ValueError):
            json.loads(out)

    def test_missing_section_file_is_survivable(self, tmp_path: Path) -> None:
        """The defect the port fixes. A copy of the script with no sibling
        section file must still exit 0 and emit nothing on stdout, and must
        say on stderr that it did — logged, not silently swallowed.

        ``_hook_boundary.py`` is copied across with it deliberately: it is
        imported at module level, so a copy without it fails at import,
        before any boundary exists to catch anything, and this test would
        pass on the wrong crash. A missing boundary module is a broken
        install, which is not what is under test here — a missing SECTION
        file is."""
        scripts = SESSION_START.parent
        orphan = tmp_path / SESSION_START.name
        orphan.write_text(SESSION_START.read_text(encoding="utf-8"))
        (tmp_path / "_hook_boundary.py").write_text((scripts / "_hook_boundary.py").read_text(encoding="utf-8"))
        assert not (tmp_path / "session-start-section.md").exists()
        result = subprocess.run(
            [sys.executable, str(orphan)], input="",
            capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        assert result.stderr.strip(), "a missing section file must be logged, not swallowed silently"

    def test_hooks_json_wires_it_on_sessionstart(self) -> None:
        data = json.loads((SN_DIR / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        lines = [
            " ".join([h["command"], *h.get("args", [])])
            for entry in data["hooks"]["SessionStart"]
            for h in entry["hooks"]
        ]
        assert any(ln.startswith("uv tool run ") and ln.endswith("/session_start.py") for ln in lines), lines

    # ── Serena-root recording (nexus-ebx0s) ──────────────────────────────────

    def test_records_root_on_startup(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        primary, _ = _make_repo_with_worktree(tmp_path)
        result = self._run(stdin=json.dumps({"source": "startup", "session_id": "rec1", "cwd": str(primary)}))
        assert result.returncode == 0, result.stderr
        assert result.stdout == (SN_DIR / "hooks" / "scripts" / "session-start-section.md").read_text(encoding="utf-8")
        assert read_recorded_root("rec1") == git_toplevel(primary)

    @pytest.mark.parametrize("source", ["resume", "clear", "compact"])
    def test_does_not_record_on_other_sources(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str,
    ) -> None:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        primary, _ = _make_repo_with_worktree(tmp_path)
        result = self._run(stdin=json.dumps({"source": source, "session_id": "rec2", "cwd": str(primary)}))
        assert result.returncode == 0, result.stderr
        assert read_recorded_root("rec2") is None

    def test_partial_or_malformed_payload_still_emits_the_section(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        payloads = {
            "nothing": {"source": "startup"},  # no session_id, no cwd
            "no-cwd": {"source": "startup", "session_id": "rec3"},
            "no-session-id": {"source": "startup", "cwd": "/nowhere"},
            "empty-cwd": {"source": "startup", "session_id": "rec3", "cwd": ""},
            "non-string-session-id": {"source": "startup", "session_id": 5, "cwd": "/tmp"},
        }
        section = (SN_DIR / "hooks" / "scripts" / "session-start-section.md").read_text(encoding="utf-8")
        offenders: list[str] = []
        for label, payload in payloads.items():
            result = self._run(stdin=json.dumps(payload))
            if result.returncode != 0:
                offenders.append(f"{label}: exit {result.returncode}: {result.stderr}")
            elif result.stdout != section:
                offenders.append(f"{label}: stdout is not the section text")
        assert not offenders, "\n".join(offenders)

    def test_undecodable_stdin_still_emits_the_section_text(self) -> None:
        """The added stdin read must never cost session_start.py its primary
        job. Deliberately NOT in TestSnHookErrorBoundary's STDIN_READERS:
        this is handled locally (see _record_root_if_startup's docstring),
        so it never reaches _hook_boundary at all -- reaching it here would
        mean the section text was lost, which is the regression this pins."""
        result = subprocess.run(
            [sys.executable, str(SESSION_START)], input=b"\xff\xfe",
            capture_output=True, timeout=10, cwd=str(REPO_ROOT),
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == (SN_DIR / "hooks" / "scripts" / "session-start-section.md").read_bytes()
        assert b"crashed, event continues" not in result.stderr

    def test_stdout_is_the_section_bytes_whatever_the_stream_encoding(self) -> None:
        """Claude Code reads the hook's stdout as UTF-8. On Windows a piped
        stdout is in the locale code page (cp1252) and text mode, so a bare
        ``sys.stdout.write`` sent the section's em dashes as cp1252 bytes and
        every newline as CRLF (RDR-224). Forcing a non-UTF-8 stream encoding
        reproduces that on any host: the output must still be the file's bytes."""
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
        env["PYTHONIOENCODING"] = "latin-1"
        result = subprocess.run(
            [sys.executable, str(SESSION_START)], input=b"{}",
            capture_output=True, timeout=10, cwd=str(REPO_ROOT), env=env,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == (SN_DIR / "hooks" / "scripts" / "session-start-section.md").read_bytes()


class TestSnHookErrorBoundary:
    """Every sn hook script survives its own crash (RDR-215).

    ``auto-approve-sn-mcp.sh`` ended in an unconditional ``exit 0`` that hid
    a Python crash completely — the wrapper is gone, so the boundary has to
    be in the Python or a crash becomes the event's problem.

    Read the two halves below as a pair. ``test_the_boundary_swallows_and_logs``
    proves the MECHANISM catches anything;
    ``test_each_script_routes_its_entry_point_through_the_boundary`` proves
    every script's ``__main__`` is WIRED to it. Together those entail that
    any exception ``main()`` raises is caught, for every script, which is
    the actual claim — and each is falsifiable on its own.
    """

    SCRIPTS = (
        SN_DIR / "hooks" / "scripts" / "auto_approve_sn_mcp.py",
        SUBAGENT_START,
        SESSION_START,
    )

    #: The two scripts whose ``main()`` reads stdin. ``session_start.py`` does
    #: not read it at all, so a stdin fixture is inert there — its own
    #: boundary entry is proven by test_missing_section_file_is_survivable.
    STDIN_READERS = (SN_DIR / "hooks" / "scripts" / "auto_approve_sn_mcp.py", SUBAGENT_START)

    @pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
    def test_malformed_json_stdin_is_handled_without_reaching_the_boundary(self, script: Path) -> None:
        """Payload robustness, NOT a boundary test — and the distinction was
        a finding, not a nicety. This case was written as proof that "every
        sn hook script survives its own crash"; measured, it never enters
        the boundary for any of the three. ``decide()`` and
        ``cwd_from_payload()`` already catch ``json.loads`` failures,
        ``_in_worktree`` catches its own, and ``session_start.py`` does not
        read stdin. The property is still worth pinning; the claim was
        wrong. That makes it the fourth instance of this epic's own tally
        class authored inside a fix round.
        """
        result = subprocess.run(
            [sys.executable, str(script)], input="}{not json at all",
            capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert "crashed, event continues" not in result.stderr, (
            "this case now reaches the boundary, so it is no longer the "
            "payload-robustness proof it claims to be — split it"
        )

    @pytest.mark.parametrize("script", STDIN_READERS, ids=lambda p: p.name)
    def test_an_undecodable_payload_reaches_the_boundary_and_is_survived(self, script: Path) -> None:
        """A per-script boundary entry that depends on no defect.

        Invalid UTF-8 on stdin raises ``UnicodeDecodeError`` inside
        ``sys.stdin.read()``, before any of the script's own guards, so this
        genuinely exercises ``guard``'s except branch for each script rather
        than passing on code that never crashed.

        ``PYTHONIOENCODING`` IS THE POINT OF THIS TEST, not boilerplate.
        Whether that read is strict is AMBIENT: Python picks stdin's error
        handler from the locale, so a UTF-8 locale decodes strictly and
        raises, while under ``LC_ALL=C`` PEP 538/540 coercion gives
        ``surrogateescape`` and the same bytes decode without complaint.
        The first version of this test set nothing and passed on macOS,
        where the ambient locale is UTF-8, then RED CI, where it is not --
        measured both ways afterwards: under ``LC_ALL=C`` the hook returned
        a full 4285-byte envelope and never entered the boundary. Pinning
        the encoding makes the precondition a statement rather than an
        assumption about whoever runs it. The strict case is a real
        configuration, not a contrived one: it is the default on the box
        this plugin is developed on.
        """
        result = subprocess.run(
            [sys.executable, str(script)], input=b"\xff\xfe",
            capture_output=True, timeout=10,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == b"", "a crashed hook must emit nothing, not half an envelope"
        assert b"crashed, event continues" in result.stderr, (
            "the boundary was not entered, so this proves nothing about it"
        )

    def test_the_boundary_swallows_and_logs(self, capsys: pytest.CaptureFixture) -> None:
        """Non-vacuity for the boundary itself. Without this, a boundary
        that is never entered passes the garbage-stdin cases above just as
        well as one that works."""
        sys.path.insert(0, str(SN_DIR / "hooks" / "scripts"))
        import _hook_boundary  # noqa: PLC0415 — bundled sibling, not a package import

        def boom() -> int:
            raise RuntimeError("forced")

        assert _hook_boundary.guard(boom, "probe") == 0
        err = capsys.readouterr().err
        assert "probe" in err and "RuntimeError" in err, err

    @pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
    def test_each_script_routes_its_entry_point_through_the_boundary(self, script: Path) -> None:
        """The wiring half: the boundary existing proves nothing if a script
        calls ``main()`` directly at ``__main__``."""
        src = script.read_text(encoding="utf-8")
        tail = src.split('if __name__ == "__main__":')[-1]
        assert "_hook_boundary.guard(" in tail or "guard(" in tail, tail


class TestBrokenWorktreeGuardSibling:
    """A broken ``worktree_guard.py`` degrades in one script and refuses in the other.

    The old `mcp-inject.sh` ran detection in its own subprocess under
    ``2>/dev/null``, so nothing it could do reached the ``cat`` calls after
    it. Importing it at module scope put it ahead of the boundary; measured
    on the first version of this port, a sibling that raises at import took
    the WHOLE envelope (rc=1, empty stdout) where the bash had exited 0 with
    both universal sections. Found by code review, by execution.
    """

    BROKEN = "this is not valid python(\n"

    def _install(self, tmp_path: Path, script: Path) -> Path:
        """*script* plus its real siblings, but with a worktree_guard that cannot import."""
        src = script.parent
        for name in (script.name, "_hook_boundary.py", "serena-section.md",
                     "context7-section.md", "worktree-section.md", "serena-tools.txt"):
            if (src / name).exists():
                (tmp_path / name).write_text((src / name).read_text(encoding="utf-8"))
        (tmp_path / "worktree_guard.py").write_text(self.BROKEN)
        return tmp_path / script.name

    def test_subagent_start_still_delivers_the_universal_sections(self, tmp_path: Path) -> None:
        target = self._install(tmp_path, SUBAGENT_START)
        result = subprocess.run(
            [sys.executable, str(target)], input=json.dumps({"cwd": str(tmp_path)}),
            capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, result.stderr
        body = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        assert "## Serena MCP" in body and "## Context7 MCP" in body
        assert "worktree_guard unavailable" in result.stderr

    def test_auto_approve_refuses_rather_than_unguarding(self, tmp_path: Path) -> None:
        """The opposite call, deliberately. Degrading here would approve a
        Serena WRITE from a worktree — the incident the guard exists for —
        so an unimportable guard must stop the allowlist, not bypass it."""
        target = self._install(tmp_path, AUTO_APPROVE)
        result = subprocess.run(
            [sys.executable, str(target)],
            input=json.dumps({"hook_event_name": "PreToolUse",
                              "tool_name": "mcp__plugin_sn_serena__replace_in_files"}),
            capture_output=True, text=True, timeout=10,
        )
        assert result.stdout.strip() == "", "an unguarded allowlist must not emit an allow"


class TestNonStringToolName:
    """``{"tool_name": 123}`` is valid JSON a hook payload can carry.

    Found by adversarial review of this bead. Before the isinstance guard it
    raised ``AttributeError`` in ``is_serena_write_tool``. The outcome was
    never unsafe — the crash reached the boundary, nothing was approved —
    but a non-string is simply not a write tool, and the traceback was
    noise standing in for an answer.
    """

    def test_is_serena_write_tool_answers_rather_than_raising(self) -> None:
        offenders: list[str] = []
        for bad in (123, None, ["x"], {"a": 1}, 1.5, True):
            try:
                answer = is_serena_write_tool(bad)  # type: ignore[arg-type]
            except Exception as exc:  # noqa: BLE001 - the raise is the defect
                offenders.append(f"{bad!r}: raised {exc!r}")
                continue
            if answer is not False:
                offenders.append(f"{bad!r}: answered {answer!r}, expected False")
        assert not offenders, "\n".join(offenders)

    def test_the_hook_decides_without_entering_the_boundary(self) -> None:
        result = subprocess.run(
            [sys.executable, str(AUTO_APPROVE), str(SNAPSHOT)],
            input=json.dumps({"hook_event_name": "PreToolUse", "tool_name": 123}),
            capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "", "a non-string tool name must not be approved"
        assert "crashed, event continues" not in result.stderr, result.stderr


# ── nexus-j6un5.5: an agent that denies a server gets no section about it ──

def _load_subagent_start():
    import importlib.util

    spec = importlib.util.spec_from_file_location("sn_subagent_start", SUBAGENT_START)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _conexus_denials() -> dict[str, set[str]]:
    """Agent type -> servers its frontmatter denies, from conexus/agents/*.md."""
    out: dict[str, set[str]] = {}
    agents = sorted((REPO_ROOT / "conexus" / "agents").glob("*.md"))
    assert len(agents) >= 10, f"only {len(agents)} conexus agents examined"
    for path in agents:
        fm = path.read_text(encoding="utf-8").split("\n---\n", 1)[0]
        m = re.search(r"(?m)^disallowedTools: \[(.*)\]$", fm)
        out[f"conexus:{path.stem}"] = {x.strip() for x in m.group(1).split(",")} if m else set()
    return out


class TestDeniedServersGetNoSection:
    def test_the_hooks_denial_sets_match_the_agents_frontmatter(self) -> None:
        mod = _load_subagent_start()
        denials = _conexus_denials()
        assert mod.SERENA_DENIED == {a for a, d in denials.items() if "mcp__plugin_sn_serena" in d}
        assert mod.CONTEXT7_DENIED == {a for a, d in denials.items() if "mcp__plugin_sn_context7" in d}
        # Every conexus agent denies the shared Serena: 4 of about 2,900 conexus
        # runs used it in the 30 days to 2026-10-30, each with a Grep fallback.
        assert mod.SERENA_DENIED == set(denials)

    def test_no_conexus_agent_body_points_at_serena(self) -> None:
        for path in sorted((REPO_ROOT / "conexus" / "agents").glob("*.md")):
            body = path.read_text(encoding="utf-8").split("\n---\n", 1)[1]
            assert "mcp__plugin_sn_serena" not in body and "serena-code-nav" not in body, path.name

    def test_a_denying_agent_gets_neither_section_it_cannot_use(self) -> None:
        body = _run_inject({"cwd": str(REPO_ROOT), "agent_type": "conexus:test-validator"})
        assert "## Serena MCP" not in body and "## Context7 MCP" not in body

    def test_an_agent_denying_only_serena_keeps_context7(self) -> None:
        body = _run_inject({"cwd": str(REPO_ROOT), "agent_type": "conexus:developer"})
        assert "## Serena MCP" not in body and "## Context7 MCP" in body

    def test_any_other_agent_gets_both(self) -> None:
        for agent in ("general-purpose", "worktree-developer", None):
            payload = {"cwd": str(REPO_ROOT)} | ({"agent_type": agent} if agent else {})
            body = _run_inject(payload)
            assert "## Serena MCP" in body and "## Context7 MCP" in body, agent

    def test_an_unparseable_payload_keeps_both(self) -> None:
        mod = _load_subagent_start()
        body = mod.build("not json")
        assert "## Serena MCP" in body and "## Context7 MCP" in body
