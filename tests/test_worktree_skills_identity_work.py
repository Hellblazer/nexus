# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The two skills an agent follows literally when it makes and removes a worktree (RDR-253 Step 6, nexus-hczdo.1.9).

An agent obeys the text, so the text is pinned: removal asks ``nx identity may-stop`` first, treats ANY nonzero exit
as a stop, and marks the row done only when the removal succeeded (``&&``); creation labels the worktree and never lets
the label block the work (``|| true``). Both use the real path (``pwd -P``), because the label is spelled by it."""
from __future__ import annotations

import re
from pathlib import Path

import click

from nexus.cli import main

SKILLS = Path(__file__).resolve().parent.parent / "conexus" / "skills"
FINISH = (SKILLS / "finishing-branch" / "SKILL.md").read_text(encoding="utf-8")
CREATE = (SKILLS / "git-worktrees" / "SKILL.md").read_text(encoding="utf-8")
DOCS = Path(__file__).resolve().parent.parent / "docs" / "agents"
GUIDE = (DOCS / "worktrees.md").read_text(encoding="utf-8")
RUNNERS = (DOCS / "self-hosted-runners.md").read_text(encoding="utf-8")


def test_removal_asks_may_stop_first_with_the_real_path_and_stops_on_any_nonzero_exit() -> None:
    ask = 'nx identity may-stop --kind worktree --ref "$(pwd -P)"'
    assert ask in FINISH
    section = FINISH[FINISH.index(ask):]
    assert "Any nonzero exit: stop, do not remove" in section.split("```bash")[0]
    assert FINISH.index(ask) < FINISH.index("git worktree remove"), "the check comes before the removal"


def test_done_is_chained_to_the_removal_so_a_failed_removal_leaves_the_row_running() -> None:
    chain = re.search(r"^git worktree remove \S+ && nx identity work done --kind worktree --ref \S+$", FINISH, re.M)
    assert chain, "git worktree remove <path> && nx identity work done ..."
    assert not re.search(r"^git worktree remove [^&\n]*$", FINISH, re.M), "no unchained removal line"


def test_an_unowned_worktree_is_not_removed_on_the_checks_say_so_alone() -> None:
    text = " ".join(FINISH.split())
    assert "If unowned, confirm it is yours" in text and "never remove one you cannot account for" in text


def test_creation_labels_the_worktree_by_its_real_path_and_the_label_never_blocks() -> None:
    assert 'nx identity work register --kind worktree --ref "$(pwd -P)" || true' in CREATE


def test_the_worktree_guide_labels_creation_and_asks_before_removal() -> None:
    """Agents make worktrees from the guide's rule 1 as often as from the skill (nexus-hczdo.1.10 r1 item 1)."""
    rule1 = GUIDE[GUIDE.index("1. **Site worktrees as siblings**"):GUIDE.index("2. **The primary KEEPS")]
    assert 'nx identity work register --kind worktree --ref "$(pwd -P)" || true' in rule1
    ask = 'nx identity may-stop --kind worktree --ref "$(pwd -P)"'
    assert ask in rule1 and rule1.index(ask) < rule1.index("git worktree remove")
    assert re.search(r"git worktree remove \S+ && nx identity work done --kind worktree --ref \S+", rule1)


def test_the_runner_prune_asks_may_stop_before_it_removes() -> None:
    prune = RUNNERS[RUNNERS.index("**Prune the others.**"):]
    prune = prune[:prune.index("\n\n")]
    assert "nx identity may-stop --kind worktree --ref" in prune
    assert prune.index("nx identity may-stop") < prune.index("git worktree remove") < prune.index("git worktree prune")


def test_the_pre_push_skill_tells_a_hand_started_long_job_to_register_and_end_its_wait() -> None:
    """RDR-253 Step 6 part 1 (nexus-hczdo): a wait or a job started by hand has no hook behind it, so the skill an agent
    reads before such a job says to register it and mark it done, and that the label never blocks the job."""
    skill = " ".join((Path(__file__).resolve().parent.parent / ".claude" / "skills" / "pre-push-review" / "SKILL.md")
                     .read_text(encoding="utf-8").split())
    assert "nx identity work register --kind wait --ref <what>" in skill
    assert "nx identity work done --kind wait --ref <what>" in skill
    assert skill.index("work register --kind wait") < skill.index("work done --kind wait")


def _cli_accepts(words: list[str]) -> bool:
    """Parse ``nx <words>`` with the CLI's own click tree, group by group, without running anything: an unknown
    command, a missing required option or a ``--kind`` value outside the accepted choices raises ``UsageError``."""
    ctx = main.make_context("nx", list(words), resilient_parsing=False)
    cmd: click.Command = main
    while isinstance(cmd, click.Group):
        name, sub, rest = cmd.resolve_command(ctx, [*ctx.protected_args, *ctx.args])
        assert sub is not None, f"no command {name!r}"
        ctx = sub.make_context(name, rest, parent=ctx)
        cmd = sub
    return True


def test_the_plugin_orchestration_skill_commands_for_a_hand_started_job_parse_under_the_real_cli() -> None:
    """Review item 8: the plugin's orchestration skill tells every user to register a hand-started wait and mark it done.
    Parse each `nx identity work ...` command the shipped skill names with the CLI's own parser (placeholders filled):
    the register, done and run forms must all be accepted, which fails if the verb, an option or the `wait` / `remote-run`
    kind is renamed."""
    skill = " ".join((SKILLS / "orchestration" / "SKILL.md").read_text(encoding="utf-8").split())
    commands = [c for c in re.findall(r"`(nx identity work [^`]+)`", skill)]
    verbs = sorted(c.split()[3] for c in commands)
    assert verbs == ["done", "register", "run"], commands
    for command in commands:
        words = command.split()[1:]
        words = ["--" if w == "--" else "true" if w == "<command>" else "job" if w.startswith("<") else w for w in words]
        assert _cli_accepts(words), command
    assert {c.split()[c.split().index("--kind") + 1] for c in commands} == {"wait", "remote-run"}
