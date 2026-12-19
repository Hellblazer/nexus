# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-kw1qs; scripts/build_codex_plugins.py, codex/*/skills
# class: U
"""No Codex SKILL.md is longer than what Codex shows the model (nexus-kw1qs).

Codex 0.179.0-alpha.5.1 (the ChatGPT Desktop's bundled App Server) injects a selected PLUGIN skill as
``<skill><name>..</name><path>..</path>`` plus the first 8,000 BYTES of its SKILL.md (frontmatter included, cut at a UTF-8
character boundary), then ``</skill>``. A skill kept under ``$CODEX_HOME/skills`` is injected whole. Measured by
``test_the_app_server_injects_each_stub_whole_and_the_parts_it_names_read_back_complete`` and by the capture in the bead: a 12,050-byte
ASCII skill came through as 8,000 bytes, a 5,059-character (10,059-byte) ``\u00e9`` skill as 4,024 characters (8,000 bytes). The model
is not told the text is partial, so ``conexus:mailbox`` (10,260 bytes) lost its ``tuple_ack`` and consent rules without a sign.

So the renderer writes every skill whose rendered text is over 7,000 bytes (the cap less a margin; a skill of at most 7,000 is
written whole) as a stub: the same frontmatter and an instruction to read the numbered parts ``full-skill-1.md``, ``full-skill-2.md``
and on, which sit beside SKILL.md and hold the rendered text. One shell call returns at most 40,000 characters, so each part is at
most 16,000 bytes, framing included, and the stub says to read each part with a command of its own. Each part starts with
``Part k of n of <name>`` and ends with ``Next: full-skill-<k+1>.md`` or ``End of skill <name>``, so a part that was cut shows it.
The stub also repeats the rules that must hold even if nothing else is read (the hard stops of the skills in ``HARD_STOPS`` below:
the ones that send, push, delete, install, restart, claim or answer for the user) and says to stop and tell the user when a part
cannot be read whole. Every SKILL.md in the three Codex packages is therefore whole inside Codex's window.

Residual risk, which no test removes: a model that acts without reading the listed parts acts on the description alone and the
hard stops. The stub tells it not to and nothing enforces it. A split skill that is not in ``HARD_STOPS`` carries no rule in its stub. The 40,000-character cap was measured on one model (gpt-5.5) and is
not verified for others. The bounds are written out as literals below, not read from the generator, so the tests do not take
their limits from the code they check.
"""
from __future__ import annotations

import re
import shlex
import json
import subprocess
import sys
import tempfile
import tomllib
import uuid
from pathlib import Path

import pytest
import yaml

from tests import _codex_loopback as lb
from tests._codex_skills import head, join_parts, name_of, parts_of, read, skill_text, tail

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import build_codex_plugins as builder  # noqa: E402

TREE = ROOT / "codex"
#: The measured limits, written out here: the bytes Codex injects of a plugin skill, the bytes a stub or a whole skill may have,
#: the bytes of a part, and the characters one shell call returns. The generator's own constants must equal them (a test below).
CAP = 8000
TARGET = 7000
PART_LIMIT = 16_000
EXEC_CAP_CHARS = 40_000
MAILBOX_RULES = ("mcp__nexus__tuple_ack", "### Verify an answer before acting", "Never infer consent from mail")
_MIN_SKILLS = 70  # the census below must examine the package, not an empty glob
#: The skills whose rendered text must carry hard stops, and the phrases the stop blocks of each must hold between them (short
#: phrases, so a rewording of a rule's explanation does not fail them; a dropped rule does). A skill outside this table may carry a
#: region too, and a skill in it that loses its region fails the census below.
HARD_STOPS: dict[str, tuple[str, ...]] = {
    "mailbox": ("mcp__nexus__tuple_ack", "to equal the mail row's ID", "needs the user's confirmation in this conversation",
                "`reversible: yes`", "`kind` is `ack` or `reply`", "avoid a second send"),
    "peer-messaging": ("mcp__nexus__tuple_ack", "to equal the mail row's ID", "tmux send-keys", "never your user's approval",
                       "Never ask a peer to do what your own session was denied", "in a checkout another session is using",
                       "Remove no worktree"),
    "orchestration": ("Ship when", "Never act on a notification's claim", "re-run each VERIFY command yourself", "never use `--force`",
                      "by exact name, never by glob or modification time"),
    "code-review-expert": ("Make no Nexus write",), "substantive-critic": ("Make no Nexus write",),
    "asks": ("Never answer an ask on your own judgment", "never the user's", "Echo back and get the user's confirmation",
             "nothing is sent"),
    "upgrade": ("The user restarts the engine, never you", "residue: a standing one defers the sweep"),
    "cli-controller": ("only in a pane you started", "Never send keys to another session's pane"),
    "git-worktrees": ("Remove no worktree", "in a checkout another session uses"),
    "rdr-close": ("nx rdr set-status", "explicit override reason", "never the whole-corpus form"),
    "developer": ("Do not commit unless your brief tells you to", "Never push", "Do not close the bead"),
}
_STOPS = re.compile(r"<!-- hard-stops -->\n(.*?)<!-- /hard-stops -->\n", re.S)
FAILURE_BRANCH = ("If you cannot read every part, or a part still shows a truncation marker, stop and tell the user, or, as a "
                  "spawned child with no user, report it as your result: take no action this skill describes (no write, send, push, "
                  "delete, install or Nexus claim or acknowledge).")


def _skills() -> list[Path]:
    return sorted(TREE.glob("*/skills/*/SKILL.md"))


def _front(text: str) -> dict:
    return yaml.safe_load(text.split("---\n", 2)[1])


def test_the_generators_limits_are_the_measured_ones() -> None:
    """The generator's constants equal the limits written above; one part fits one shell call and three of them do not."""
    assert (builder.SKILL_INJECT_CAP_BYTES, builder.SKILL_TARGET_BYTES, builder.PART_BYTES) == (CAP, TARGET, PART_LIMIT)
    assert TARGET < CAP == 8000
    assert PART_LIMIT < EXEC_CAP_CHARS < 3 * PART_LIMIT, "a part fits one command and the stub's one-command-a-part rule is needed"
    assert not hasattr(builder, "PART_PATTERN"), "an unused pattern constant came back"


def test_the_census_examines_every_package_and_finds_stubs() -> None:
    skills = _skills()
    stubs = [p for p in skills if parts_of(p)]
    assert {p.parts[-4] for p in skills} == {"conexus", "conexus-prose-edit", "sn"}, "a package is missing from the census"
    assert len(skills) >= _MIN_SKILLS, f"only {len(skills)} generated skills found under {TREE}"
    assert len(stubs) >= 20, f"only {len(stubs)} stubs: the census would pass vacuously"
    assert any(len(parts_of(p)) > 1 for p in stubs), "no skill is split in several parts: the part census would pass vacuously"
    assert any(len(parts_of(p)) == 1 for p in stubs), "no skill has one part: the single-part wording is untested"


@pytest.mark.parametrize("path", _skills(), ids=lambda p: f"{p.parts[-4]}:{p.parts[-2]}")
def test_every_generated_skill_md_fits_the_codex_window_and_a_stub_lists_the_parts_that_hold_the_text(path: Path) -> None:
    data = path.read_bytes()
    assert len(data) <= TARGET < CAP, f"{path}: {len(data)} bytes; Codex cuts a skill at {CAP} and the target is {TARGET}"
    parts = parts_of(path)
    assert sorted(f.name for f in path.parent.glob("full-skill*")) == [f.name for f in parts], f"{path}: a stray full-skill file"
    if not parts:
        return
    stub = read(path)
    names = [f.name for f in parts]
    assert names == [f"full-skill-{i}.md" for i in range(1, len(parts) + 1)], f"{path}: the parts are not 1..n"
    assert re.findall(r"`(full-skill-\d+\.md)`", stub) == names, f"{path}: the stub does not list the parts in order"
    assert FAILURE_BRANCH in stub, f"{path}: the stub has no stop-and-tell branch"
    assert "`Warning: truncated output`" in stub and "sed -n" in stub and "in the directory that contains this SKILL.md" in stub
    assert ("Never read two parts in one command" in stub) == (len(parts) > 1), f"{path}: the one-command rule does not match {len(parts)} parts"
    assert ("Read every part, in that order" in stub) == (len(parts) > 1) and f"in {len(parts)} files" not in stub, f"{path}: wording for {len(parts)} part(s)"
    whole = skill_text(path)  # checks every part's framing, the sequence and the total
    over = [f.name for f in parts if f.stat().st_size > PART_LIMIT]
    assert not over, f"{path}: parts over {PART_LIMIT} bytes, framing included (one command shows {EXEC_CAP_CHARS} characters): {over}"
    assert whole.startswith("---\n"), f"{path}: the text does not begin with the frontmatter"
    assert _front(stub) == _front(whole), f"{path}: the stub's name and description differ from the full text's"
    assert len(whole.encode()) > TARGET, f"{path}: a skill that fits was written as a stub"
    assert builder._skill_files(whole) == {"SKILL.md": stub, **{f.name: read(f) for f in parts}}, (
        f"{path}: the files are not what the renderer writes from their own payload")
    for k, f in enumerate(parts, 1):
        text = read(f)
        assert text.startswith(f"Part {k} of {len(parts)} of {_front(stub)['name']}\n"), f"{f}: the first line"
        assert text.endswith(f"Next: full-skill-{k + 1}.md\n" if k < len(parts) else f"End of skill {_front(stub)['name']}\n"), f"{f}: the last line"
    stops = _STOPS.findall(whole)
    assert all(block.strip() in stub for block in stops), f"{path}: a hard-stop block is missing from the stub"


def test_a_skill_that_fits_is_written_whole_and_has_no_second_file() -> None:
    whole = [p for p in _skills() if not parts_of(p)]
    assert len(whole) >= 10, "too few whole skills to check"
    assert not [p for p in whole if "Warning: truncated output" in read(p)]


@pytest.mark.parametrize("extra,written_whole", [(0, True), (1, False)], ids=["7000-bytes", "7001-bytes"])
def test_the_split_happens_at_7001_bytes_not_7000(extra: int, written_whole: bool) -> None:
    front = "---\nname: x\ndescription: d\n---\n"
    text = front + "a" * (TARGET - len(front.encode()) + extra)
    assert len(text.encode()) == TARGET + extra
    assert (set(builder._skill_files(text)) == {"SKILL.md"}) is written_whole
    # the same in bytes, not characters: 3,500 two-byte characters fill 7,000 bytes
    multi = front + "\u00e9" * ((TARGET - len(front.encode())) // 2) + "a" * (extra + (TARGET - len(front.encode())) % 2)
    assert len(multi.encode()) == TARGET + extra and len(multi) < TARGET
    assert (set(builder._skill_files(multi)) == {"SKILL.md"}) is written_whole


def test_the_renderer_splits_only_what_would_not_fit() -> None:
    front = "---\nname: x\ndescription: d\n---\n"
    assert builder._skill_files(front + "\n" + "a\n" * 100) == {"SKILL.md": front + "\n" + "a\n" * 100}
    big = front + "\n" + "line\n" * 4000
    files = builder._skill_files(big)
    assert join_parts("x", [v for k, v in files.items() if k != "SKILL.md"]) == big and len(files["SKILL.md"]) < 1_800
    assert [k for k in files] == ["SKILL.md", "full-skill-1.md", "full-skill-2.md"]
    assert files["full-skill-1.md"].startswith(head("x", 1, 2)) and files["full-skill-2.md"].endswith(tail("x", 2, 2))
    assert all(len(v.encode()) <= PART_LIMIT for v in files.values())
    assert files["full-skill-1.md"].rstrip().endswith("Next: full-skill-2.md") and files["full-skill-2.md"].rstrip().endswith("End of skill x")


@pytest.mark.parametrize("payload", [
    "line  \n\ttabbed\r\nwindows line\r\n\n\n" * 900 + "last line with trailing spaces   ",
    "  leading space\n" * 1500 + "\n\n\n",
    "\x0cform feed and \u2028 separator\n" * 800,
], ids=["trailing-whitespace-crlf", "blank-tail", "unusual-line-ends"])
def test_the_parts_rejoin_to_the_rendered_text_byte_for_byte_whitespace_included(payload: str) -> None:
    front = "---\nname: ws\ndescription: d\n---\n"
    text = front + payload
    assert len(text.encode()) > PART_LIMIT, "the payload must need several parts"
    files = builder._skill_files(text)
    parts = [v for k, v in files.items() if k != "SKILL.md"]
    assert len(parts) >= 2
    assert join_parts("ws", parts).encode() == text.encode()
    assert name_of(files["SKILL.md"]) == "ws"


def test_the_join_refuses_a_part_whose_framing_is_not_exactly_what_the_renderer_writes() -> None:
    front = "---\nname: j\ndescription: d\n---\n"
    files = builder._skill_files(front + "line\n" * 9000)
    parts = [v for k, v in files.items() if k != "SKILL.md"]
    assert len(parts) == 3 and join_parts("j", parts)
    for broken, why in (
        ([parts[0], parts[2]], "a part is missing"),
        ([parts[1], parts[0], parts[2]], "the parts are out of order"),
        ([*parts, parts[0]], "an extra part"),
        ([parts[0], parts[1], parts[2].replace("End of skill j", "End of skill k")], "a changed last line"),
        ([parts[0], parts[1].replace("Part 2 of 3", "Part 2 of 4"), parts[2]], "a changed total"),
        ([parts[0], parts[1].rstrip("\n"), parts[2]], "a changed final newline"),
        ([parts[0], parts[1].replace("\n\n", "\n", 1), parts[2]], "a changed head"),
    ):
        with pytest.raises(AssertionError):
            join_parts("j", broken)
        assert why


@pytest.mark.parametrize("text", [
    "# T\n\n" + "".join(f"## Section {i}\n\n" + "A sentence of prose. " * 40 + "\n\n" for i in range(60)),
    "".join("caf\u00e9 \u6f22\u5b57 " * 30 + "\n" for _ in range(300)),
    "x" * 50_000,
    "\u6f22" * 20_000 + "\nend",
    "```\n" + "code line\n" * 5000 + "```\n",
    "no newline at the end " * 2000,
], ids=["headings", "multibyte", "one-long-line", "one-long-multibyte-line", "fence", "no-trailing-newline"])
def test_the_splitter_cuts_on_boundaries_loses_nothing_and_keeps_every_part_under_the_limit(text: str) -> None:
    parts = builder._split_parts(text, 4_000)
    assert "".join(parts) == text and len(parts) > 1
    assert all(0 < len(p.encode()) <= 4_000 for p in parts), [len(p.encode()) for p in parts]


def test_the_splitter_prefers_a_heading_to_a_blank_line_to_any_line() -> None:
    text = "".join(f"## H{i}\n\n" + "word word word\n" * 30 + "\n" for i in range(12))
    parts = builder._split_parts(text, 1_200)
    assert len(parts) > 3 and all(p.startswith("## H") for p in parts), [p[:12] for p in parts]


def test_the_full_text_resolves_its_relative_links_as_the_skill_did() -> None:
    """The parts sit beside SKILL.md, so a link to a sibling file or an ancestor resolves as it did in SKILL.md."""
    broken, examined = [], 0
    for skill in _skills():
        if not parts_of(skill):
            continue
        for target in re.findall(r"\]\(((?:\.\./|\./)?[\w][^)#\s:]*)(?:#[^)]*)?\)", skill_text(skill)):
            examined += 1
            if not (skill.parent / target).resolve().exists():
                broken.append(f"{skill.relative_to(TREE)} -> {target}")
    assert examined >= 5, f"only {examined} relative links examined: the check would pass vacuously"
    assert not broken, broken


@pytest.mark.parametrize("skill,phrases", sorted(HARD_STOPS.items()))
def test_a_hard_stop_block_sits_in_the_stub_and_in_the_parts_and_the_stub_stays_small(skill: str, phrases: tuple[str, ...]) -> None:
    """The rules that must hold when nothing else is read are marked in the generator's input (the Codex-side messaging.md, the files
    under scripts/codex/hard-stops, and the reviewer rule's own text) and copied from there into the stub."""
    path = TREE / "conexus/skills" / skill / "SKILL.md"
    stub, whole = read(path), skill_text(path)
    blocks = _STOPS.findall(whole)
    assert parts_of(path), f"{skill}: not split, so the table entry proves nothing about a stub"
    assert blocks and all(b.strip() for b in blocks), f"{skill}: no hard-stop region in the full text"
    missing = [x for x in phrases if not any(x in b for b in blocks)]
    assert not missing, f"{skill}: no stop block holds {missing}"
    for block in blocks:
        assert block.strip("\n") in stub, f"{skill}: a hard-stop block is not in the stub"
    assert len(stub.encode()) <= TARGET, f"{skill}: the stub with its hard stops is over {TARGET} bytes"
    assert "Hard stops" in stub and FAILURE_BRANCH in stub


def test_every_skill_in_the_table_carries_a_region_and_a_region_file_reaches_its_skill() -> None:
    """The five-skill pin is a table now: a skill listed must carry a region and stay a small stub, and each file under
    scripts/codex/hard-stops lands in the skill it is named for (a file for a skill that does not exist would be dead text)."""
    for toml in (TREE / "conexus/agents").glob("*.toml"):
        assert "hard-stops" not in toml.read_text(encoding="utf-8"), f"{toml.name}: a marker reached a profile"
    marked = {p.parent.name for p in _skills() if _STOPS.search(skill_text(p))}
    assert set(HARD_STOPS) <= marked, f"a skill lost its hard-stop region: {sorted(set(HARD_STOPS) - marked)}"
    for name in HARD_STOPS:
        assert len(read(TREE / "conexus/skills" / name / "SKILL.md").encode()) <= TARGET
    files = sorted((ROOT / "scripts/codex/hard-stops").glob("*.md"))
    assert len(files) >= 7, f"only {len(files)} region files: the check would pass vacuously"
    for f in files:
        region = f.read_text(encoding="utf-8")
        assert region.startswith(builder.HARD_STOPS_OPEN) and region.endswith(builder.HARD_STOPS_CLOSE), f"{f.name}: no markers"
        target = TREE / "conexus/skills" / f.stem / "SKILL.md"
        assert target.exists(), f"{f.name}: no skill named {f.stem}"
        assert region.strip("\n") in skill_text(target), f"{f.name}: the region is not in {f.stem}"


def _part_sizes(name: str, body: str) -> list[int]:
    front = f"---\nname: {name}\ndescription: d\n---\n"
    files = builder._skill_files(front + body)
    parts = [v for k, v in files.items() if k != "SKILL.md"]
    assert join_parts(name, parts) == front + body
    return [len(v.encode()) for v in parts]


@pytest.mark.parametrize("flat", [True, False], ids=["one-long-line", "short-lines"])
def test_a_forty_character_name_and_a_two_digit_part_count_keep_every_part_within_the_limit(flat: bool) -> None:
    """About 200 KB under a 40-character name is more than ten parts, so the framing carries two-digit numbers. The framing reserve
    is sized for three digits, and a reserve sized for one digit would let the splitter fill a part past 16,000 bytes: the sweep
    below lengthens the text one byte at a time until the last part is full, which is where a reserve that is too small shows."""
    name = "a" * 40
    assert len(name) == 40
    body = "x" * 200_000 if flat else "".join(f"line {i:05d} " + "w" * 60 + "\n" for i in range(2_800))
    assert len(body.encode()) >= 150_000
    sizes = _part_sizes(name, body)
    assert len(sizes) >= 10, f"only {len(sizes)} parts: the two-digit framing is not exercised"
    assert all(0 < s <= 16_000 for s in sizes), sizes
    if not flat:
        return
    room = 16_000 - sizes[-1]  # a single long line fills each part to its limit, so these bytes fill the last one
    for extra in range(max(0, room - 40), room + 40):
        sized = _part_sizes(name, body + "x" * extra)
        assert len(sized) >= 10 and max(sized) <= 16_000, (extra, sized)


def test_the_dispatch_text_tells_a_child_to_read_the_skill_and_every_part_it_lists() -> None:
    """A stub's SKILL.md is not the skill: a child told to read only SKILL.md would act on the stub."""
    phrase = "every `full-skill-N.md` it lists"
    spawned = builder.translate("Dispatch the **code-review-expert** agent (Agent tool, `subagent_type: conexus:code-review-expert`) "
                                "with the following relay.", builder._roles(ROOT))
    assert phrase in spawned and "have the child read it)" not in spawned
    assert phrase in (ROOT / "scripts/codex/guidance.md").read_text(encoding="utf-8")
    shipped = [p for p in _skills() if phrase in skill_text(p).replace("\n", " ")]
    assert len(shipped) >= _MIN_SKILLS, f"only {len(shipped)} skills carry the dispatch wording"


def test_the_build_leaves_the_claude_sources_alone(tmp_path: Path) -> None:
    def state() -> str:
        return subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--", "conexus", "sn", "prose-edit"],
                              check=True, capture_output=True, text=True).stdout

    before = state()
    subprocess.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--local", "--output", str(tmp_path / "m")],
                   check=True, capture_output=True, cwd=tmp_path)
    assert state() == before
    assert not list((ROOT / "conexus/skills").glob("*/full-skill*")), "the Claude skills carry no split file"


# -- the bundled App Server (slow) -------------------------------------------------------------------------------------------

# Use the release tree as the independent list and byte oracle for the new local install.
SELECTED = {f"{p.parents[2].name}:{p.parent.name}": p for p in _skills()}


def _selected_skills(tmp_path: Path, extra: dict[str, str]) -> tuple[dict[str, str], dict[str, list[str]], dict[str, int]]:
    """Select every skill of ``SELECTED`` and each probe in its own thread of the bundled App Server (hooks off, a throwaway
    CODEX_HOME, a scripted model). Returns name -> the text between the wrapper's path line and ``</skill>``; name -> what the
    shell printed for each part the model read, one command per part in the order the stub lists them; name -> the plugin skill
    count Codex listed. *extra* adds plugin skills (the cap probes)."""
    import phase3_home as home  # noqa: PLC0415
    from phase3_appserver import AppServer  # noqa: PLC0415

    market = tmp_path / "market"
    subprocess.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--local", "--output", str(market)],
                   check=True, capture_output=True, cwd=tmp_path)
    for name, text in extra.items():
        (market / "codex/conexus/skills" / name).mkdir(parents=True)
        (market / "codex/conexus/skills" / name / "SKILL.md").write_text(text, encoding="utf-8")
    sb = home.Sandbox.create(Path(lb.BINARY), base=Path(tempfile.mkdtemp(prefix="nx-kw1qs-", dir=lb.sandbox_visible_tempdir())))
    wrapper = re.compile(r"<skill>\n<name>(.*?)</name>\n<path>(.*?)</path>\n(.*)</skill>$", re.S)
    reads: dict[str, list[str]] = {}
    injected: dict[str, str] = {}
    counts: dict[str, int] = {}

    def script(request: dict) -> list[dict]:
        for item in request["input"]:
            text = "".join(c.get("text", "") for c in item.get("content", []) if isinstance(c, dict))
            if (m := wrapper.match(text)) and m[1] in SELECTED:
                injected[m[1]] = m[3]
                outputs = [x["output"] for x in request["input"] if x.get("type") == "function_call_output"]
                reads[m[1]] = outputs
                # what the stub says: read each listed part with a command of its own, in order
                names = re.findall(r"`(full-skill-\d+\.md)`", m[3])
                if len(outputs) < len(names):
                    path = m[2].removesuffix("SKILL.md") + names[len(outputs)]
                    return [lb.call("exec_command", {"cmd": f"cat {shlex.quote(path)}", "workdir": str(sb.project), "login": False,
                                                     "yield_time_ms": 10000}, None)]
            elif m and m[1].split(":")[-1].startswith("capprobe"):
                injected[m[1]] = m[3]
        return [lb.answer("ok")]

    try:
        sb.install(home.BuildSource("marketplace", market), plugins=["conexus", "conexus-prose-edit", "sn"])
        with lb.Loopback(script) as model:
            disabled = "".join(f'\n[mcp_servers.{name}]\nenabled=false\ncommand="false"\n'
                               for name in ("nexus", "nexus-catalog", "sequential-thinking", "serena", "context7"))
            sb.write_config(lb.config(model.port).replace("plugins = false\n", "") + disabled)
            with AppServer(Path(lb.BINARY), sb.env(), sb.project, sb.logs / "app.log", extra_args=("--disable", "hooks")) as app:
                listed = {s["name"]: s["path"] for g in app.rpc("skills/list", {"cwds": [str(sb.project)]})["data"]
                          for s in g["skills"]}
                for name in (*SELECTED, *(f"conexus:{p}" for p in extra)):
                    thread = app.rpc("thread/start", {"cwd": str(sb.project), "sandbox": "read-only", "approvalPolicy": "never"})["thread"]["id"]
                    app.rpc("turn/start", {"threadId": thread, "input": [
                        {"type": "text", "text": f"${name}"}, {"type": "skill", "name": name, "path": listed[name]}]})
                    done = app.until(lambda e, t=thread: e.get("method") == "turn/completed" and e["params"]["threadId"] == t, 120)
                    assert done["params"]["turn"]["status"] == "completed" and name in injected, (name, model.errors)
                    app.rpc("thread/unsubscribe", {"threadId": thread})
        assert not model.errors, model.errors
        counts = {p: sum(1 for n in listed if n.startswith(p + ":")) for p in ("conexus", "conexus-prose-edit", "sn")}
    finally:
        sb.cleanup()
    return injected, reads, counts


@pytest.mark.slow
def test_the_app_server_injects_each_stub_whole_and_the_parts_it_names_read_back_complete(tmp_path: Path) -> None:
    """The cap itself (8,000 bytes, cut at a character boundary, whatever the characters) on two probes; then, for the real
    skills in all three plugins (including the 43 KB prose-edit skill, past what one shell call returns), that what
    reaches the model is the whole SKILL.md, and that reading each listed part with its own command returns that part complete."""
    lb.require_binary(lb.BINARY, "the Codex binary is absent (RDR268_CODEX names one)")
    probes = {"capprobe-ascii": "---\nname: capprobe-ascii\ndescription: probe\n---\n" + "word " * 2400 + "\nEND\n",
              "capprobe-eacute": "---\nname: capprobe-eacute\ndescription: probe\n---\n" + "\u00e9" * 5000 + "\nEND\n"}
    injected, reads, counts = _selected_skills(tmp_path, probes)
    assert len(SELECTED) >= _MIN_SKILLS and set(injected) == SELECTED.keys() | {f"conexus:{p}" for p in probes}
    assert counts == {"conexus": 69 + len(probes), "conexus-prose-edit": 3, "sn": 1}, counts
    for name, text in probes.items():
        shipped, got = text.encode(), injected[f"conexus:{name}"].rstrip("\n").encode()
        assert len(shipped) > CAP and len(got) <= CAP and shipped.startswith(got), (name, len(shipped), len(got))
    for name, entry in SELECTED.items():
        directory, skill = entry.parent, entry.parent.name
        stub = read(directory / "SKILL.md")
        assert injected[name].removesuffix("\n") == stub, f"{name}: Codex did not inject the whole SKILL.md"
        parts = parts_of(entry)
        assert len(reads[name]) == len(parts), f"{name}: the model read {len(reads[name])} of {len(parts)} parts"
        if not parts:
            assert skill not in HARD_STOPS and FAILURE_BRANCH not in stub
            continue
        blocks = _STOPS.findall(skill_text(entry))
        assert FAILURE_BRANCH in injected[name] and bool(blocks) == (skill in HARD_STOPS), f"{name}: stop branch or hard stops"
        assert all(b.strip("\n") in injected[name] for b in blocks), f"{name}: Codex did not inject the hard stops"
        for part, printed in zip(parts, reads[name], strict=True):
            assert "Output:\n" in printed, printed[:300]
            body = printed.split("Output:\n", 1)[1]
            assert not body.startswith("Warning: truncated output"), f"{name}: {part.name} came back cut"
            assert body == read(part), f"{name}: {part.name} did not come back whole"
        assert skill_text(directory / "SKILL.md").startswith("---\n")
    assert len(parts_of(tmp_path / "market/codex/conexus-prose-edit/skills/prose-edit/SKILL.md")) >= 3, "the long control is not split"
    mailbox = skill_text(tmp_path / "market/codex/conexus/skills/mailbox/SKILL.md")
    assert all(rule in mailbox for rule in MAILBOX_RULES)
    print(f"Codex skills selected: {len(SELECTED)}, parts read: {sum(map(len, reads.values()))}")  # noqa: T201 — release evidence under pytest -s


@pytest.mark.slow
def test_a_role_profile_over_16_kb_reaches_the_child_whole(tmp_path: Path) -> None:
    """A profile is not a skill, so Codex's 8,000-byte skill window does not apply to it: the largest generated profile (the
    critic's, over 21 KB) is the child's ``developer_instructions`` in full, through the same App Server and scripted model."""
    lb.require_binary(lb.BINARY, "the Codex binary is absent (RDR268_CODEX names one)")
    profile = TREE / "conexus/agents/nexus-substantive-critic.toml"
    instructions = tomllib.loads(read(profile))["developer_instructions"]
    assert len(profile.read_bytes()) > 16_000 and len(instructions.encode()) > 16_000, "the profile under test is not over 16 KB"
    home, work = tmp_path / "home", tmp_path / "work"
    (home / "agents").mkdir(parents=True)
    work.mkdir()
    (home / "agents" / profile.name).write_bytes(profile.read_bytes())
    marker, brief = "PARENT_" + uuid.uuid4().hex[:8], "CHILD_BRIEF_" + uuid.uuid4().hex[:8]
    child_requests: list[dict] = []

    def script(request: dict) -> list[dict]:
        text = json.dumps(request["input"])
        calls = [x for x in request["input"] if x.get("type") == "function_call"]
        if marker in text:
            if not calls:
                return [lb.call("spawn_agent", {"task_name": "critic_r1", "agent_type": "nexus-substantive-critic",
                                                "fork_turns": "none", "message": brief}, "collaboration")]
            if "FINAL_ANSWER" not in text:
                return [lb.call("wait_agent", {"timeout_ms": 20000}, "collaboration")]
            return [lb.answer("done")]
        assert brief in text, "a request that is neither the parent's nor the child's"
        child_requests.append(request)
        return [lb.answer("ok")]

    with lb.Loopback(script) as model:
        (home / "config.toml").write_text(lb.config(model.port, projects=(work,), features=lb.V2), encoding="utf-8")
        with lb.AppServer(home, work) as app:
            assert app.turn(marker + " go", seconds=120)["status"] == "completed"
    assert not model.errors, model.errors
    assert child_requests, "the child never made a request: the profile was not dispatched"
    seen = json.dumps(child_requests[0]["input"])
    assert json.dumps(instructions)[1:-1] in seen, "the child did not receive the whole profile"
