# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rdr-research skill builds a research record with the ``research_add``
procedure (RDR-240 Phase 2 Step 1, Cross-Cutting Concerns: Upgrade;
nexus-qo7ie.33).

The order is: the package ships the procedure, this plugin change moves the
skill onto ``procedure_run``, and a later package release refuses the
bare-argument CLI add (done: tests/test_rdr_research_bare_add_refused.py). These
pins hold the middle step: the skill passes every returned field, reads the title back
before it writes, spells the vocabulary as the table does, no plugin file names an
``nx`` command the CLI lacks, and no plugin file names an ``nx rdr preamble
rdr-research`` form the CLI refuses as retired. The plain-text claim that no shipped
source mentions the bare add stays in tests/test_rdr_research_bare_add_refused.py.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from nexus.cli import main
from nexus.commands import rdr as rdr_cmd
from nexus.commands.rdr import rdr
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
    does), so a command the CLI no longer has is found by name. A command that still resolves but is refused when run
    (the retired ``rdr-research -- add``) is not found here: the next test runs those."""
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


_PREAMBLE_FORM = re.compile(r"`nx rdr preamble rdr-research([^`]*)`")


def _refused_forms(root: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[int, list[str]]:
    """Run each ``nx rdr preamble rdr-research ...`` form the markdown under *root* names through the real command, and
    return (forms run, the ones the CLI refuses as retired). A placeholder such as ``<id>`` is filled with a number."""

    def _boom() -> object:
        raise AssertionError("a research preamble form opened a T2 client")

    monkeypatch.setattr(rdr_cmd, "_t2_client_factory", _boom)
    monkeypatch.setattr(rdr_cmd, "_preamble_resolve_repo", lambda: (str(root), "nexus"))
    ran, refused = 0, []
    for path in sorted(root.rglob("*.md")):
        for rest in _PREAMBLE_FORM.findall(path.read_text(encoding="utf-8")):
            args = ["240" if re.fullmatch(r"<[^>]*>", w) else w for w in shlex.split(rest)]
            ran += 1
            done = CliRunner().invoke(rdr, ["preamble", "rdr-research", *args])
            if done.exit_code != 0 and "the add verb is retired" in done.output:
                refused.append(f"{path.relative_to(root)}: nx rdr preamble rdr-research{rest}")
    return ran, refused


def test_no_plugin_text_names_a_research_preamble_form_the_cli_refuses_as_retired(monkeypatch: pytest.MonkeyPatch) -> None:
    ran, refused = _refused_forms(_PLUGIN, monkeypatch)
    assert not refused, f"the plugin text sends a caller to a retired form: {refused}"
    del ran  # the plugin names none today; the planted-form test below shows the sweep can find one


def test_the_sweep_finds_the_retired_add_form_when_a_skill_names_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    skill = tmp_path / "skills" / "rdr-research" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "Run `nx rdr preamble rdr-research -- add <id> a finding`.\n"
        "Or the status form `nx rdr preamble rdr-research -- status <id>`.\n",
        encoding="utf-8",
    )
    ran, refused = _refused_forms(tmp_path, monkeypatch)
    assert ran == 2
    assert refused == ["skills/rdr-research/SKILL.md: nx rdr preamble rdr-research -- add <id> a finding"]
