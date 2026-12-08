# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-2jomg.7; prose-edit
"""RDR-258 Phase 6 rewrites for the prose-edit plugin: what a user's session does with the shipped files.

Each test loads a shipped file the way its consumer does (a YAML parser for frontmatter, the permission-rule matcher
for ``allowed-tools``, the real click-free scripts under ``python -I -S``) and checks what the consumer would do, so a
reworded sentence changes nothing and a broken contract fails. They replace text pins of the same files.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "prose-edit"
SKILLS = PLUGIN / "skills"
SCRIPTS = SKILLS / "prose-edit" / "scripts"
AGENT = PLUGIN / "agents" / "line-editor.md"
README = PLUGIN / "README.md"
MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"
CONEXUS = ROOT / "conexus"


def _scalar(raw: str) -> object:
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        return [item.strip() for item in raw[1:-1].split(",") if item.strip()]
    return {"true": True, "false": False}.get(raw, raw)


def load_frontmatter(path: Path) -> tuple[dict[str, object], str]:
    """The frontmatter and body of a skill or agent file, read as Claude Code's loader reads it: one ``key: value``
    per line, split at the first ``: ``. A strict YAML parser is the wrong stand-in: it refuses the agent's
    description, which has a ``: `` in an unquoted value, and Claude Code loads it."""
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), path
    _, block, body = text.split("---\n", 2)
    meta: dict[str, object] = {}
    for line in block.strip().splitlines():
        key, sep, value = line.partition(": ")
        assert sep, f"{path}: frontmatter line is not key: value: {line!r}"
        meta[key] = _scalar(value)
    return meta, body


def rule_matches(rule: str, command: str) -> bool:
    """A ``Bash(<pattern>)`` permission rule: ``*`` matches any run of characters, everything else is literal."""
    inner = re.fullmatch(r"Bash\((.*)\)", rule)
    assert inner, rule
    regex = ".*".join(re.escape(part) for part in inner.group(1).split("*"))
    return re.fullmatch(regex, command) is not None


def rules_of(allowed: str) -> list[str]:
    rules = re.findall(r"Bash\([^)]*\)", allowed)
    assert allowed == " ".join(rules), allowed  # nothing but Bash rules, none cut short by a ")" in a pattern
    return rules


def skill_text(name: str) -> str:
    """What the model reads for a skill: its SKILL.md, plus the route file prose-edit sends a path run to."""
    parts = [(SKILLS / name / "SKILL.md").read_text(encoding="utf-8")]
    route = SKILLS / name / "markup-route.md"
    if route.is_file():
        parts.append(route.read_text(encoding="utf-8"))
    return "\n".join(parts)


def command_prefixes(text: str) -> dict[str, str]:
    """The NAME -> command prefix table a skill gives the model (BRIEF, MEMORY, REVIEW)."""
    return dict(re.findall(r"^\| (BRIEF|MEMORY|REVIEW) \| `([^`]+)` \|$", text, re.MULTILINE))


def commands_told(text: str) -> set[tuple[str, str]]:
    """Every (NAME, verb) the skill tells the model to run, e.g. ('REVIEW', 'apply')."""
    return set(re.findall(r"`(BRIEF|MEMORY|REVIEW) ([a-z][a-z-]*)", text))


def expand(prefix: str) -> Path:
    assert prefix.startswith("python3 ${CLAUDE_PLUGIN_ROOT}/"), prefix
    return PLUGIN / prefix.removeprefix("python3 ${CLAUDE_PLUGIN_ROOT}/")


def run_script(script: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    """Run a shipped script as a user's bare Python runs it: isolated, no site-packages, so no nexus."""
    return subprocess.run(
        [sys.executable, "-I", "-S", str(script), *args],
        input=stdin, capture_output=True, text=True, timeout=60, check=False,
    )


# ---------------------------------------------------------------------------
# The agent: what the loader gives it
# ---------------------------------------------------------------------------


def test_the_line_editor_loads_as_a_read_only_agent() -> None:
    meta, _ = load_frontmatter(AGENT)
    assert meta["name"] == "line-editor"
    # the loader hands the agent exactly these tools; any write-capable tool would let it change files
    assert list(meta["tools"]) == ["Read", "Grep", "Glob"]
    assert meta["model"] in {"opus", "sonnet", "haiku"}
    assert meta["omitClaudeMd"] is True


def _brief_module():
    spec = importlib.util.spec_from_file_location("prose_edit_brief_p6", SCRIPTS / "brief.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_the_agents_example_reply_is_taken_whole_by_the_filter_machinery() -> None:
    """The model copies its example, so what the example shows must be accepted: the reply is extracted from the
    fence, validated, and every edit and query survives the checks the filter applies to a document that holds it."""
    brief = _brief_module()
    mem_spec = importlib.util.spec_from_file_location("prose_edit_memory_p6", SCRIPTS / "memory.py")
    assert mem_spec and mem_spec.loader
    mem = importlib.util.module_from_spec(mem_spec)
    sys.modules[mem_spec.name] = mem
    mem_spec.loader.exec_module(mem)

    _, body = load_frontmatter(AGENT)
    blocks = re.findall(r"```json\n.*?\n```", body, re.DOTALL)
    assert len(blocks) == 1
    proposal = mem.validate_proposal(brief.extract_proposal("Here is my report.\n\n" + blocks[0]))
    assert proposal["edits"] and proposal["queries"]

    document = "\n\n".join(f"A sentence. {e['old']} Another one." for e in proposal["edits"]) + "\n\n" + \
        "\n\n".join(f"About {q['anchor']} here." for q in proposal["queries"]) + "\n"
    spans = brief.protected_spans(document)
    for edit in proposal["edits"]:
        assert brief.edit_problem(document, edit["old"], spans, None) is None, edit
    for query in proposal["queries"]:
        assert query["anchor"] in document
    # the example includes a lengthening edit: an edit run keeps it, a cut-only run would not
    lengthening = [e for e in proposal["edits"] if len(e["new"]) > len(e["old"])]
    assert lengthening
    assert all(not brief.is_cut(e["old"], e["new"], False) for e in lengthening)
    # the example is what the model copies, so it must show the parse row's prefix on the edit and on a query
    prefixes = ("noun stack:", "coined verb:", "inanimate subject:", "dependency:", "optional word:")
    assert all(e["reason"].startswith(prefixes) for e in lengthening), lengthening
    assert any(q["text"].startswith(prefixes) for q in proposal["queries"]), proposal["queries"]


# ---------------------------------------------------------------------------
# The skills: permissions, dispatch and the scripts they name
# ---------------------------------------------------------------------------


def _skill(name: str) -> tuple[dict, str]:
    return load_frontmatter(SKILLS / name / "SKILL.md")


def test_the_two_skills_ship_and_prose_edit_stays_the_authors_own_command() -> None:
    assert sorted(p.parent.name for p in SKILLS.glob("*/SKILL.md")) == ["prose-cut", "prose-edit"]
    edit, _ = _skill("prose-edit")
    cut, _ = _skill("prose-cut")
    assert edit["disable-model-invocation"] is True  # the author types it; no model may start it
    assert "disable-model-invocation" not in cut  # the site-page gate is a model and calls this one
    for name in ("prose-edit", "prose-cut"):
        assert skill_text(name).count("$ARGUMENTS") == 1  # the loader substitutes every occurrence


@pytest.mark.parametrize("name", ["prose-edit", "prose-cut"])
def test_every_command_a_skill_tells_the_model_to_run_is_pre_approved_and_runs(name: str) -> None:
    """In dont-ask mode a command outside the allowed-tools rule is refused, so each command line the skill shows
    (its prefix plus a verb it names) must match a rule, and the script behind it must exist and answer that verb."""
    meta, _ = _skill(name)
    rules = rules_of(meta["allowed-tools"])
    text = skill_text(name)
    prefixes = command_prefixes(text)
    told = commands_told(text)
    assert prefixes and told
    assert {n for n, _ in told} <= set(prefixes), "a command is named whose prefix the skill never gives"
    for prefix in prefixes.values():
        assert expand(prefix).is_file(), prefix
    for command_name, verb in sorted(told):
        line = f"{prefixes[command_name]} {verb} 'x.md'"
        assert any(rule_matches(r, line) for r in rules), (name, line)
        done = run_script(expand(prefixes[command_name]), verb, "--help")
        assert done.returncode == 0, (name, command_name, verb, done.stderr)


def test_prose_cut_is_refused_the_memory_script_that_prose_edit_may_run() -> None:
    edit, _ = _skill("prose-edit")
    cut, _ = _skill("prose-cut")
    memory = "python3 ${CLAUDE_PLUGIN_ROOT}/skills/prose-edit/scripts/memory.py voice-card 'x.md'"
    other = "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/x.py"
    assert any(rule_matches(r, memory) for r in rules_of(edit["allowed-tools"]))
    assert not any(rule_matches(r, memory) for r in rules_of(cut["allowed-tools"]))
    for meta in (edit, cut):
        assert not any(rule_matches(r, other) for r in rules_of(meta["allowed-tools"]))


@pytest.mark.parametrize("name", ["prose-edit", "prose-cut"])
def test_the_agent_a_skill_dispatches_is_one_the_plugin_ships(name: str) -> None:
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    shipped = {f"{manifest['name']}:{load_frontmatter(p)[0]['name']}" for p in (PLUGIN / "agents").glob("*.md")}
    dispatched = set(re.findall(r"`subagent_type` `([^`]+)`", skill_text(name)))
    assert dispatched and dispatched <= shipped, (dispatched, shipped)


def test_the_markup_route_names_only_review_verbs_the_script_has() -> None:
    text = skill_text("prose-edit")
    verbs = {v for n, v in commands_told(text) if n == "REVIEW"}
    assert verbs >= {"render", "translate", "proposed", "decisions", "answer", "apply", "log-retry"}, verbs
    review = SCRIPTS / "review.py"
    for verb in sorted(verbs):
        assert run_script(review, verb, "--help").returncode == 0, verb
    gone = run_script(review, "record", "--help")  # the removed verb: the script refuses it
    assert gone.returncode != 0 and "invalid choice" in gone.stderr


# ---------------------------------------------------------------------------
# The scripts run on the author's bare Python
# ---------------------------------------------------------------------------


SHIPPED_SCRIPTS = sorted(SCRIPTS.glob("*.py"))


def test_the_script_census_is_not_empty() -> None:
    assert {p.name for p in SHIPPED_SCRIPTS} >= {"brief.py", "memory.py", "review.py"}


@pytest.mark.parametrize("script", SHIPPED_SCRIPTS, ids=lambda p: p.name)
def test_a_shipped_script_runs_under_isolated_python_with_no_nexus(script: Path) -> None:
    """The plugin runs on the author's plain python: no nexus, no site-packages. Running the script under -I -S is
    what a missing or third-party import breaks, whatever the script imports."""
    done = run_script(script, "--help")
    assert done.returncode == 0, done.stderr
    assert "ImportError" not in done.stderr and "ModuleNotFoundError" not in done.stderr


def _imports_outside_stdlib(source: str, siblings: set[str]) -> set[str]:
    """Every module a script imports in any scope (module level, inside a function or a try) that a bare Python lacks."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found - set(sys.stdlib_module_names) - {"__future__"} - siblings


@pytest.mark.parametrize("script", SHIPPED_SCRIPTS, ids=lambda p: p.name)
def test_no_scope_of_a_shipped_script_imports_outside_the_stdlib(script: Path) -> None:
    """``--help`` reaches only module-level imports. An import inside a function runs when the author reaches that
    verb, so every scope is read: nothing but the standard library and the scripts beside it."""
    siblings = {p.stem for p in SHIPPED_SCRIPTS}
    assert _imports_outside_stdlib(script.read_text(encoding="utf-8"), siblings) == set()


def test_an_import_inside_a_function_is_found_and_a_module_level_one_fails_the_isolated_run(tmp_path: Path) -> None:
    """Both checks can fail: a third-party import hidden in a function of memory.py is found by the scope walk, and one
    at module level fails the isolated run."""
    source = (SCRIPTS / "memory.py").read_text(encoding="utf-8")
    assert "from __future__ import annotations\n" in source
    hidden = source + "\n\ndef _p6_probe() -> None:\n    import yaml  # noqa: F401\n"
    assert _imports_outside_stdlib(hidden, {p.stem for p in SHIPPED_SCRIPTS}) == {"yaml"}
    mutated = tmp_path / "memory.py"
    mutated.write_text(
        source.replace("from __future__ import annotations\n", "from __future__ import annotations\nimport yaml\n", 1),
        encoding="utf-8",
    )
    done = run_script(mutated, "--help")
    assert done.returncode != 0 and "ModuleNotFoundError" in done.stderr


# ---------------------------------------------------------------------------
# The README a user follows
# ---------------------------------------------------------------------------

BUILT_IN = {"plugin", "reload-plugins"}  # Claude Code's own commands


def _quick_start() -> list[str]:
    text = README.read_text(encoding="utf-8")
    start = text.index("## Quick start")
    block = text[start: text.index("\n## ", start + 5)]
    return re.findall(r"^\d+\. (.*)$", block, re.MULTILINE)


def test_every_quick_start_command_resolves_in_the_shipped_plugins() -> None:
    """A user types the quick start literally. Each slash command must be a built-in, or a skill or command of a
    plugin the marketplace ships; the setup argument must be a mode the script's own parser accepts."""
    marketplace = json.loads(MARKETPLACE.read_text(encoding="utf-8"))
    plugin_names = {p["name"] for p in marketplace["plugins"]}
    manifest_names = {
        "conexus": json.loads((CONEXUS / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["name"],
        "conexus-prose-edit": json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["name"],
    }
    assert {"conexus", "conexus-prose-edit"} <= plugin_names
    assert all(k == v for k, v in manifest_names.items())
    examined = 0
    for item in _quick_start():
        match = re.search(r"`(/[^`]+)`", item)
        assert match, item
        parts = match.group(1)[1:].split()
        target, args = parts[0], parts[1:]
        examined += 1
        if target in BUILT_IN:
            if target == "plugin" and args[:1] == ["install"]:
                name, _, market = args[1].partition("@")
                assert name in plugin_names and market == marketplace["name"], args
            continue
        plugin, _, skill = target.partition(":")
        root = {"conexus": CONEXUS, "conexus-prose-edit": PLUGIN}[plugin]
        assert (root / "skills" / skill / "SKILL.md").is_file() or (root / "commands" / f"{skill}.md").is_file(), target
        if plugin == "conexus-prose-edit" and args:
            done = run_script(SCRIPTS / "brief.py", "parse", *args)
            assert done.returncode == 0 and json.loads(done.stdout)["mode"] == args[0], (args, done.stderr)
    assert examined == 6


def test_the_readme_genre_table_lists_exactly_the_genres_the_scripts_know() -> None:
    text = README.read_text(encoding="utf-8")
    table = text[text.index("## Genres"): text.index("\n## ", text.index("## Genres") + 5)]
    listed = re.findall(r"^\| `([a-z-]+)` \|", table, re.MULTILINE)
    assert sorted(listed) == sorted(_brief_module().GENRES)
