# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.1.9, nexus-c6t9v.2.11, nexus-c6t9v.2.12; scripts/build_codex_plugins.py, scripts/codex/hooks.json, codex/conexus/hooks/, codex/*/skills/
"""The Codex package declares its hooks explicitly, and every declaration is one Codex 0.177.4 loads (RDR-268 Step 4, Step 7).

An Agent Plugins package has no default ``hooks/hooks.json`` (H1): the hooks reach Codex only through
``extensions["com.openai"].hooks`` in ``plugin.json`` (``codex-rs/core-plugins/src/agent_plugin_manifest.rs``). The handler
fields are those of ``codex-rs/protocol/src/hooks.rs`` (``HookHandlerConfig``): an unknown field is refused, a ``timeout`` is a whole
number of seconds, and ``additionalContextLimit`` is a token count. ``tests/test_codex_hook_parser_live.py`` and the install gate
(``scripts/codex/install_gate.py``) load the rendered file in a real Codex.
"""
from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from nexus import tuple_sender
from nexus._hook_runtime.entry import VERB_TABLE
from nexus.hooks.codex_session_start import SESSION_CONTEXT_MAX_BYTES
from nexus.mcp import mail_peek

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_codex_plugins as builder  # noqa: E402
from plugin_channel import is_channel_path  # noqa: E402
CODEX = ROOT / "codex"
EVENTS = {"SessionStart", "UserPromptSubmit", "PreToolUse", "PreCompact", "Stop", "SessionEnd"}
COMMAND_FIELDS = {"type", "command", "commandWindows", "timeout", "async", "statusMessage", "onFailure", "additionalContextLimit"}
MCP_FIELDS = {"type", "server", "tool", "input", "timeout", "statusMessage", "onFailure", "additionalContextLimit"}
SESSION_END_CAP_S = 3  # codex-rs/hooks/src/events/session_end.rs clamps a SessionEnd hook to 1-3 s


def _hooks() -> dict:
    return json.loads((CODEX / "conexus/hooks/hooks.json").read_text(encoding="utf-8"))


def _handlers() -> list[tuple[str, dict]]:
    return [(event, handler) for event, groups in _hooks()["hooks"].items() for group in groups for handler in group["hooks"]]


def test_the_rendered_manifest_declares_the_hooks_file_and_it_is_a_regular_file_inside_the_plugin() -> None:
    manifest = json.loads((CODEX / "conexus/plugin.json").read_text(encoding="utf-8"))
    declared = manifest["extensions"]["com.openai"]["hooks"]
    assert declared == "./hooks/hooks.json"
    target = (CODEX / "conexus" / declared).resolve()
    assert target.is_relative_to((CODEX / "conexus").resolve()) and target.is_file() and not target.is_symlink()
    assert set(manifest) <= {"$schema", "name", "version", "description", "author", "homepage", "repository", "license", "keywords",
                            "extensions"}, "Codex refuses a root field it does not know"


@pytest.mark.parametrize("name", ["sn", "conexus-prose-edit"])
def test_the_other_packages_declare_no_hooks(name: str) -> None:
    assert "extensions" not in json.loads((CODEX / name / "plugin.json").read_text(encoding="utf-8"))
    assert not (CODEX / name / "hooks").exists()


def test_the_hooks_file_names_exactly_the_events_this_package_handles() -> None:
    assert set(_hooks()["hooks"]) == EVENTS
    assert set(_hooks()) <= {"description", "hooks"}
    assert "PostCompact" not in _hooks()["hooks"], "PostCompact cannot carry context and nothing here needs it"


def test_every_handler_has_only_fields_codex_reads_and_an_explicit_whole_second_timeout() -> None:
    seen = 0
    for event, handler in _handlers():
        allowed = COMMAND_FIELDS if handler["type"] == "command" else MCP_FIELDS
        assert set(handler) <= allowed, (event, set(handler) - allowed)
        assert isinstance(handler["timeout"], int) and not isinstance(handler["timeout"], bool) and handler["timeout"] > 0, event
        assert handler.get("onFailure", "continue") == "continue", f"{event}: a hook here fails open"
        seen += 1
    assert seen == 6


def test_command_hooks_run_the_codex_flavoured_nx_hook_verbs() -> None:
    verbs = {}
    for event, handler in _handlers():
        if handler["type"] != "command":
            continue
        words = handler["command"].split()
        assert words[0] == "nx-hook" and words[-1] == "--codex" and "commandWindows" not in handler, handler
        assert words[1] in VERB_TABLE, f"{words[1]} is not a verb of this CLI"
        verbs[event] = words[1]
    assert verbs == {"SessionStart": "codex-session-start", "PreToolUse": "codex-git-guard", "PreCompact": "codex-compact",
                     "Stop": "codex-stop-review", "SessionEnd": "codex-session-end"}


def test_the_prompt_hook_is_the_argument_free_mailbox_peek_tool_with_a_whole_second_budget() -> None:
    (prompt,) = [h for e, h in _handlers() if e == "UserPromptSubmit"]
    assert (prompt["type"], prompt["server"], prompt["tool"], prompt["input"]) == ("mcp_tool", "nexus", "mailbox_peek", {})
    # The decision was 2.5 s; Codex counts whole seconds, so the hook declares 3 s. The tool bounds its own engine read at 1.5 s.
    assert prompt["timeout"] == 3
    # The sender-lookup allowance comes after the engine read (mail_peek docstring, "Time"): the read and the lookups fit the hook's budget.
    assert mail_peek.READ_DEADLINE_S + tuple_sender.SENDER_LOOKUP_S < prompt["timeout"]


def test_session_end_fits_the_cap_and_session_start_may_carry_what_the_hook_prints() -> None:
    by_event = {e: h for e, h in _handlers()}
    assert by_event["SessionEnd"]["timeout"] <= SESSION_END_CAP_S
    # 2,500 tokens is Codex's default and spills longer context to a file: the limit must cover the hook's own bound at 3 bytes a token.
    assert by_event["SessionStart"]["additionalContextLimit"] * 3 >= SESSION_CONTEXT_MAX_BYTES


def test_the_package_ships_the_guidance_the_session_start_hook_reads() -> None:
    assert (CODEX / "conexus/hooks/mail-wake.md").read_bytes() == (ROOT / "scripts/codex/mail-wake.md").read_bytes()
    assert (CODEX / "conexus/hooks/guidance.md").read_text(encoding="utf-8") == (ROOT / "scripts/codex/guidance.md").read_text(
        encoding="utf-8")


def test_the_claude_plugin_registers_none_of_this() -> None:
    claude = (ROOT / "conexus/hooks/hooks.json").read_text(encoding="utf-8")
    assert "codex" not in claude and "--codex" not in claude


def _tree(directory: Path) -> dict[str, bytes]:
    return {p.relative_to(directory).as_posix(): p.read_bytes() for p in sorted(directory.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("render")
    subprocess.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--output", str(out), "--skip-ref-check"], cwd=out, check=True)
    return out / "codex"


def differences(committed: Path, fresh: Path) -> list[str]:
    """The files of the two directories that are in one and not the other, or differ."""
    have, want = _tree(committed), _tree(fresh)
    return sorted(k for k in have.keys() | want.keys() if have.get(k) != want.get(k))


def test_the_render_is_the_committed_tree(rendered: Path) -> None:
    for rel in ("conexus/plugin.json", "conexus/hooks/hooks.json", "conexus/hooks/guidance.md", "conexus/hooks/mail-wake.md"):
        assert (rendered / rel).read_bytes() == (CODEX / rel).read_bytes(), rel
    assert differences(CODEX / "conexus/hooks", rendered / "conexus/hooks") == [], "run scripts/build_codex_plugins.py and commit codex/"


def test_the_committed_skill_files_are_what_the_build_renders(rendered: Path) -> None:
    """Every plugin's skills and its ``skill-files.json``: an edit to a skill's source that was not rebuilt is reported."""
    plugins = sorted(p.parent.name for p in rendered.glob("*/skills"))
    assert plugins == sorted(p.parent.name for p in CODEX.glob("*/skills")) and "conexus" in plugins
    assert sum(len(_tree(rendered / p / "skills")) for p in plugins) >= 100, "the render produced too few skill files"
    stale = [f"{p}/skills/{name}" for p in plugins for name in differences(CODEX / p / "skills", rendered / p / "skills")]
    stale += [f"{p}/skill-files.json" for p in plugins
              if (CODEX / p / "skill-files.json").read_bytes() != (rendered / p / "skill-files.json").read_bytes()]
    assert stale == [], "run scripts/build_codex_plugins.py and commit codex/"


def test_the_check_that_the_package_matches_its_source_fails_on_an_edited_copy_a_missing_one_and_an_extra_one(rendered: Path, tmp_path: Path) -> None:
    """The comparison above covers the script copies: an edit to one, a deleted one and a stray one are each reported."""
    copy = tmp_path / "hooks"
    shutil.copytree(CODEX / "conexus/hooks", copy)
    assert differences(copy, rendered / "conexus/hooks") == [], "non-vacuity: an unedited copy is clean"
    rule = copy / "scripts" / builder.GUARD_SCRIPT
    rule.write_text(rule.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
    assert differences(copy, rendered / "conexus/hooks") == ["scripts/" + builder.GUARD_SCRIPT]
    (copy / "scripts/_exec_path.py").unlink()
    (copy / "scripts/stray.py").write_text("", encoding="utf-8")
    assert differences(copy, rendered / "conexus/hooks") == sorted(["scripts/" + builder.GUARD_SCRIPT, "scripts/_exec_path.py", "scripts/stray.py"])


def test_the_package_carries_the_rule_script_and_every_script_it_imports_byte_for_byte() -> None:
    source = ROOT / "conexus/hooks/scripts"
    needed = builder.guard_script_files(source)
    assert builder.GUARD_SCRIPT in needed and len(needed) > 1, "the import walk followed nothing"
    package = _tree(CODEX / "conexus/hooks/scripts")
    assert sorted(package) == needed
    assert package == {rel: (source / rel).read_bytes() for rel in needed}


def test_the_import_walk_follows_a_deferred_import_and_a_package_relative_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(builder, "GUARD_SCRIPT", "routing/rule.py")
    (tmp_path / "routing").mkdir()
    (tmp_path / "routing/rule.py").write_text("def f():\n    import _late\n", encoding="utf-8")
    (tmp_path / "_late.py").write_text("from . import _lib\nimport os\n", encoding="utf-8")
    (tmp_path / "_lib.py").write_text("", encoding="utf-8")
    (tmp_path / "_unrelated.py").write_text("", encoding="utf-8")
    assert builder.guard_script_files(tmp_path) == ["_late.py", "_lib.py", "routing/rule.py"]
    (tmp_path / "routing/_lib.py").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="share the name _lib"):
        builder.guard_script_files(tmp_path)


def test_the_import_walk_follows_a_dotted_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``import a._b`` and ``from a._b import c`` name the script by a dotted path: the walk matches every part against a script's name."""
    monkeypatch.setattr(builder, "GUARD_SCRIPT", "rule.py")
    (tmp_path / "rule.py").write_text("import pkg._first\nfrom pkg._second import thing\n", encoding="utf-8")
    for name in ("_first", "_second", "_unrelated"):
        (tmp_path / f"{name}.py").write_text("", encoding="utf-8")
    assert builder.guard_script_files(tmp_path) == ["_first.py", "_second.py", "rule.py"]


NO_COUNTERPART = ["_interpreter.py", "routing/_user_git_seatbelt.py", "routing/subagent_git_write_requires_orchestrator.py"]


def test_the_scripts_with_a_client_counterpart_are_the_ones_the_docs_name_and_the_rest_can_change_alone() -> None:
    """A fix to a script with a counterpart in the client (a copy held byte for byte, or a parity test on its answers) has to keep the
    client in step, so it is not a plugin-only release. The set is fixed here: a script added to or dropped from it fails this test
    until the build's tables, the docs and this list agree. The paths are all inside the plugin-only lane, so the lane's rule is
    not what separates them."""
    scripts = ROOT / "conexus/hooks/scripts"
    needed = builder.guard_script_files(scripts)
    paired = sorted([*builder.BYTE_PAIRED, *builder.BEHAVIOUR_PAIRED])
    assert paired == ["_append_atomic.py", "_audience.py", "_audience_profile.py", "_endpoint_resolve.py", "_exec_path.py", "routing/_lib.py"]
    assert sorted(set(needed) - set(paired)) == NO_COUNTERPART and set(paired) <= set(needed)
    for rel, client in builder.BYTE_PAIRED.items():
        assert (ROOT / client).read_bytes() == (scripts / rel).read_bytes(), f"{rel} and {client} are no longer the same bytes"
    for rel, (module, test) in builder.BEHAVIOUR_PAIRED.items():
        assert (ROOT / "src" / (module.replace(".", "/") + ".py")).is_file(), f"{module} is not a client module"
        assert Path(rel).stem in (ROOT / test).read_text(encoding="utf-8"), f"{test} does not test {rel}"
    docs = (ROOT / "docs/mcp-hosts.md").read_text(encoding="utf-8")
    assert all(f"`{rel}`" in docs for rel in paired), "the docs name each script that has a client counterpart"
    for rel in needed:
        assert all(is_channel_path(p) for p in (f"conexus/hooks/scripts/{rel}", f"codex/conexus/hooks/scripts/{rel}")), rel


def unguarded_nexus_imports(source: str) -> list[int]:
    """Lines that import ``nexus`` or ``nexus.*`` anywhere but inside an ``except ImportError`` handler (a fallback after the plugin's own
    sibling module failed to import). Under a Codex hook no ``nexus`` need be importable."""
    tree = ast.parse(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

    def in_import_error_handler(node: ast.AST) -> bool:
        while node in parents:
            node = parents[node]
            if isinstance(node, ast.ExceptHandler) and node.type is not None:
                names = [n.id for n in ast.walk(node.type) if isinstance(n, ast.Name)]
                if "ImportError" in names or "ModuleNotFoundError" in names:
                    return True
        return False

    bad: list[int] = []
    for node in ast.walk(tree):
        modules = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else []
        if any(m == "nexus" or m.startswith("nexus.") for m in modules) and not in_import_error_handler(node):
            bad.append(node.lineno)
    return bad


def test_the_lint_for_a_nexus_import_finds_one_and_lets_a_fallback_through() -> None:
    assert unguarded_nexus_imports("import nexus\n") == [1]
    assert unguarded_nexus_imports("def f():\n    from nexus.util import x\n") == [2]
    assert unguarded_nexus_imports("try:\n    import nexus.x\nexcept ValueError:\n    pass\n") == [2]
    assert unguarded_nexus_imports("try:\n    import _mine\nexcept ImportError:\n    import nexus.x\n") == []
    assert unguarded_nexus_imports("try:\n    import _mine\nexcept (ImportError, KeyError):\n    from nexus import y\n") == []
    assert unguarded_nexus_imports("import nexusfoo\nfrom . import nexus\n") == []


def test_no_script_the_guard_ships_imports_nexus_outside_an_import_error_fallback() -> None:
    """The scripts run where no ``nexus`` is importable (a hook under a Codex package, ``uv tool run python``). The contract test would
    pass with such an import, because the test process has nexus; this is what catches it."""
    scripts = ROOT / "conexus/hooks/scripts"
    needed = builder.guard_script_files(scripts)
    assert len(needed) == 9, "non-vacuity"
    fallbacks = 0
    for rel in needed:
        source = (scripts / rel).read_text(encoding="utf-8")
        assert unguarded_nexus_imports(source) == [], f"{rel} imports nexus outside an `except ImportError` fallback"
        fallbacks += source.count("from nexus")
    assert fallbacks >= 4, "non-vacuity: the lint passes over the four fallback imports the scripts do carry"


def test_no_rendered_text_says_codex_runs_no_hook_that_the_package_registers() -> None:
    """The package registers hooks, so the guidance in every skill cannot say hook events do not apply or that Codex runs no start
    hook; it says what the six hooks do and that an untrusted one is skipped silently."""
    stale = ("hook events, channels and automatic session cleanup do not apply", "Codex runs no start hook", "runs no start hook")
    offenders = [str(p.relative_to(ROOT)) for p in (ROOT / "codex").rglob("*.md") if any(s in p.read_text(encoding="utf-8") for s in stale)]
    assert offenders == []
    guidance = (ROOT / "codex" / "conexus" / "hooks" / "guidance.md").read_text(encoding="utf-8")
    for needle in ("six Codex hooks", "threads-board entry", "mail notice", "checkpoint", "NX_CODEX_REQUIRE_REVIEWS=1", "/hooks",
                   "without a message", "nx doctor"):
        assert needle in guidance, needle
