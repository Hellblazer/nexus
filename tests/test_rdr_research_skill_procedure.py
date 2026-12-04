# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rdr-research skill builds a research record with the ``research_add``
procedure (RDR-240 Phase 2 Step 1, Cross-Cutting Concerns: Upgrade;
nexus-qo7ie.33).

The order is: the package ships the procedure, this plugin change moves the
skill onto ``procedure_run``, and a later package release refuses the
bare-argument CLI add (done: tests/test_rdr_research_bare_add_refused.py). These
pins hold the middle step: the skill passes every returned field, reads the title back
before it writes, spells the vocabulary as the table does, and no plugin file
still sends a caller to the form the refusal will remove.
"""
from __future__ import annotations

from pathlib import Path

import click

from nexus.cli import main
from nexus.tables.rdr_research_vocab import CLASSIFICATIONS, METHODS
from tests._cli_tree import named_commands

_PLUGIN = Path(__file__).parent.parent / "conexus"
_SKILL = _PLUGIN / "skills" / "rdr-research" / "SKILL.md"


def _add_section() -> str:
    text = _SKILL.read_text()
    start = text.index("### `/conexus:rdr-research add <id>`")
    end = text.index("### `/conexus:rdr-research status <id>`")
    return text[start:end]


def test_add_runs_the_research_add_procedure_and_names_no_cli() -> None:
    add = _add_section()
    assert 'mcp__plugin_conexus_nexus__procedure_run(name="research_add"' in add
    for arg in ('"rdr"', '"classification"', '"method"', '"finding"'):
        assert arg in add, f"the procedure call lacks {arg}"
    assert '"repo"' not in add, "repo is filled by the host and refused if passed"


def test_add_reads_the_title_back_before_it_writes_all_four_fields() -> None:
    add = _add_section()
    get = add.index("mcp__plugin_conexus_nexus__memory_get(project=<project>, title=<title>)")
    put = add.index(
        "mcp__plugin_conexus_nexus__memory_put(project=<project>, title=<title>, "
        "content=<content>, tags=<tags>)"
    )
    assert get < put, "the read-back must come before the write"
    assert "never write over" in add
    assert "`Not found`" in add, "the read-back must say what a free title looks like"
    assert "real\n   line breaks" in add or "real line breaks" in add, "content's \\n are line breaks"
    assert "never\n   write the record by hand" in add, "a procedure error must stop, not fall back to a hand write"


def test_the_skill_has_one_write_path() -> None:
    text = _SKILL.read_text()
    hand_puts = [ln for ln in text.splitlines() if "memory_put" in ln and 'title="NNN-research-' in ln]
    assert not hand_puts, f"a hand-built research memory_put survives: {hand_puts}"
    assert "rdr,research,{classification}" not in text, "a hand-built tag set survives"
    assert "just write the T2 record" not in text


def test_add_spells_the_vocabulary_as_the_table_does() -> None:
    add = _add_section()
    for value in (*CLASSIFICATIONS, *METHODS):
        assert f"`{value}`" in add, f"{value} from rdr-research-vocab.toml is not in the add step"


#: Commands the plugin text names on purpose although the CLI has none, each with the reason.
NAMED_BUT_GONE = {
    "guided-upgrade ...": "the upgrade skill names the retired pre-service command to say never to run it",
}


def _resolves(words: list[str]) -> bool:
    """*words* reach a command or a command group of the real click tree; what follows a command is its arguments."""
    cmd: click.Command = main
    for word in words:
        if not isinstance(cmd, click.Group):
            return True
        sub = cmd.get_command(click.Context(cmd), word)
        if sub is None:
            return False
        cmd = sub
    return True


def test_every_nx_command_the_plugin_text_names_exists_in_the_cli() -> None:
    """A user who follows the plugin's text types the command. Each backticked ``nx ...`` command in a plugin markdown
    file must resolve through the real click tree (the group name alone counts: prose names ``nx ask`` the way a person
    does); a command the CLI removed, like the old ``rdr-research -- add`` entry, is found here by name."""
    named, gone = 0, []
    for path in sorted(_PLUGIN.rglob("*.md")):
        if path.name == "CHANGELOG.md":
            continue
        for words in named_commands(path.read_text(encoding="utf-8")):
            named += 1
            line = " ".join(words)
            elision = words[:1] == ["..."]  # prose such as `nx ... > run.log`
            if not elision and not _resolves(words) and line not in NAMED_BUT_GONE:
                gone.append(f"{path.relative_to(_PLUGIN)}: nx {line}")
    assert not gone, f"the plugin text names commands the CLI does not have: {gone}"
    assert named > 200, f"the sweep found only {named} commands to check"
