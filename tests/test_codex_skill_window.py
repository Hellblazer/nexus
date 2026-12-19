# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-kw1qs; scripts/build_codex_plugins.py, codex/*/skills
# class: U
"""No Codex SKILL.md is longer than what Codex shows the model (nexus-kw1qs).

Codex 0.179.0-alpha.5.1 (the ChatGPT Desktop's bundled App Server) injects a selected PLUGIN skill as
``<skill><name>..</name><path>..</path>`` plus the first 8,000 BYTES of its SKILL.md (frontmatter included, cut at a UTF-8
character boundary), then ``</skill>``. A skill kept under ``$CODEX_HOME/skills`` is injected whole. Measured by
``test_the_app_server_injects_the_whole_stub_and_the_model_can_read_the_full_text`` and by the capture in the bead: a 12,050-byte ASCII skill
came through as 8,000 bytes, a 5,059-character (10,059-byte) ``é`` skill as 4,024 characters (8,000 bytes). The model is not
told the text is partial, so ``conexus:mailbox`` (10,260 bytes) lost its ``tuple_ack`` and consent rules without a sign.

So the renderer writes every skill whose rendered text is over ``SKILL_TARGET_BYTES`` (7,000, the cap less a margin) as a stub: the same
frontmatter and an instruction to read ``full-skill.md`` beside it, with the rendered text in that file. Every SKILL.md in the three
Codex packages is therefore whole inside Codex's window.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

from tests import _codex_loopback as lb
from tests._codex_skills import parts_of, skill_text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import build_codex_plugins as builder  # noqa: E402

TREE = ROOT / "codex"
CAP = builder.SKILL_INJECT_CAP_BYTES
TARGET = builder.SKILL_TARGET_BYTES
PART_LIMIT = builder.PART_BYTES
FULL_PART = builder.PART_NAME
MAILBOX_RULES = ("mcp__nexus__tuple_ack", "### Verify an answer before acting", "Never infer consent from mail")
_MIN_SKILLS = 70  # the census below must examine the package, not an empty glob


def _skills() -> list[Path]:
    return sorted(TREE.glob("*/skills/*/SKILL.md"))


def _front(text: str) -> dict:
    return yaml.safe_load(text.split("---\n", 2)[1])


def test_the_census_examines_every_package_and_finds_stubs() -> None:
    skills = _skills()
    stubs = [p for p in skills if parts_of(p)]
    assert {p.parts[-4] for p in skills} == {"conexus", "conexus-prose-edit", "sn"}, "a package is missing from the census"
    assert len(skills) >= _MIN_SKILLS, f"only {len(skills)} generated skills found under {TREE}"
    assert len(stubs) >= 20, f"only {len(stubs)} stubs: the census would pass vacuously"
    assert any(len(parts_of(p)) > 1 for p in stubs), "no skill is split in several parts: the part census would pass vacuously"


@pytest.mark.parametrize("path", _skills(), ids=lambda p: f"{p.parts[-4]}:{p.parts[-2]}")
def test_every_generated_skill_md_fits_the_codex_window_and_a_stub_lists_the_parts_that_hold_the_text(path: Path) -> None:
    data = path.read_bytes()
    assert len(data) <= TARGET < CAP, f"{path}: {len(data)} bytes; Codex cuts a skill at {CAP} and the target is {TARGET}"
    parts = parts_of(path)
    assert sorted(f.name for f in path.parent.glob("full-skill*")) == [f.name for f in parts], f"{path}: a stray full-skill file"
    if not parts:
        return
    stub = path.read_text(encoding="utf-8")
    assert [f.name for f in parts] == [FULL_PART.format(n=i) for i in range(1, len(parts) + 1)], f"{path}: the parts are not 1..n"
    assert re.findall(r"`(full-skill-\d+\.md)`", stub) == [f.name for f in parts], f"{path}: the stub does not list the parts in order"
    assert "its own shell command" in stub and "Never read two parts in one command" in stub and "sed -n" in stub
    whole = skill_text(path)
    over = [f.name for f in parts if f.stat().st_size > PART_LIMIT]
    assert not over, f"{path}: parts over {PART_LIMIT} bytes (one command shows 40,000 characters): {over}"
    assert parts[0].read_text(encoding="utf-8").startswith("---\n"), f"{path}: the first part does not begin with the frontmatter"
    assert _front(stub) == _front(whole), f"{path}: the stub's name and description differ from the full text's"
    assert len(whole.encode()) > TARGET, f"{path}: a skill that fits was written as a stub"
    assert builder._skill_files(whole) == {"SKILL.md": stub, **{f.name: f.read_text(encoding="utf-8") for f in parts}}, (
        f"{path}: the parts are not what the renderer writes from their own concatenation")


def test_a_skill_that_fits_is_written_whole_and_has_no_second_file() -> None:
    whole = [p for p in _skills() if not parts_of(p)]
    assert len(whole) >= 10, "too few whole skills to check"
    assert not [p for p in whole if "Read every one of them" in p.read_text(encoding="utf-8")]


def test_the_renderer_splits_only_what_would_not_fit() -> None:
    front = "---\nname: x\ndescription: d\n---\n"
    assert builder._skill_files(front + "\n" + "a\n" * 100) == {"SKILL.md": front + "\n" + "a\n" * 100}
    big = front + "\n" + "line\n" * 4000
    files = builder._skill_files(big)
    assert "".join(v for k, v in files.items() if k != "SKILL.md") == big and len(files["SKILL.md"]) < 1_200
    assert [k for k in files] == ["SKILL.md", "full-skill-1.md", "full-skill-2.md"]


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
    broken = []
    for skill in _skills():
        if not parts_of(skill):
            continue
        for target in re.findall(r"\]\(((?:\.\./|\./)?[\w][^)#\s:]*)(?:#[^)]*)?\)", skill_text(skill)):
            if not (skill.parent / target).resolve().exists():
                broken.append(f"{skill.relative_to(TREE)} -> {target}")
    assert not broken, broken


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

#: The skills the App Server run selects: a stub with a few parts and the longest, which needs several.
SELECTED = ("conexus:mailbox", "conexus:orchestration", "conexus-prose-edit:prose-edit")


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
                    return [lb.call("exec_command", {"cmd": f"cat {path}", "workdir": str(sb.project), "login": False,
                                                     "yield_time_ms": 10000}, None)]
            elif m and m[1].split(":")[-1].startswith("capprobe"):
                injected[m[1]] = m[3]
        return [lb.answer("ok")]

    try:
        sb.install(home.BuildSource("marketplace", market), plugins=["conexus", "conexus-prose-edit"])
        with lb.Loopback(script) as model:
            sb.write_config(lb.config(model.port).replace("plugins = false\n", ""))
            with AppServer(Path(lb.BINARY), sb.env(), sb.project, sb.logs / "app.log", extra_args=("--disable", "hooks")) as app:
                listed = {s["name"]: s["path"] for g in app.rpc("skills/list", {"cwds": [str(sb.project)]})["data"]
                          for s in g["skills"]}
                for name in (*SELECTED, *(f"conexus:{p}" for p in extra)):
                    thread = app.rpc("thread/start", {"cwd": str(sb.project), "sandbox": "read-only", "approvalPolicy": "never"})["thread"]["id"]
                    app.rpc("turn/start", {"threadId": thread, "input": [
                        {"type": "text", "text": f"${name}"}, {"type": "skill", "name": name, "path": listed[name]}]})
                    app.until(lambda e, t=thread: e.get("method") == "turn/completed" and e["params"]["threadId"] == t, 120)
        assert not model.errors, model.errors
        counts = {p: sum(1 for n in listed if n.startswith(p + ":")) for p in ("conexus", "conexus-prose-edit")}
    finally:
        sb.cleanup()
    return injected, reads, counts


@pytest.mark.slow
def test_the_app_server_injects_each_stub_whole_and_the_parts_it_names_read_back_complete(tmp_path: Path) -> None:
    """The cap itself (8,000 bytes, cut at a character boundary, whatever the characters) on two probes; then, for the real
    ``mailbox``, ``orchestration`` and ``prose-edit`` skills (the last is 43 KB, past what one shell call returns), that what
    reaches the model is the whole SKILL.md, and that reading each listed part with its own command returns that part complete."""
    lb.require_binary(lb.BINARY, "the Codex binary is absent (RDR268_CODEX names one)")
    probes = {"capprobe-ascii": "---\nname: capprobe-ascii\ndescription: probe\n---\n" + "word " * 2400 + "\nEND\n",
              "capprobe-eacute": "---\nname: capprobe-eacute\ndescription: probe\n---\n" + "\u00e9" * 5000 + "\nEND\n"}
    injected, reads, counts = _selected_skills(tmp_path, probes)
    assert counts["conexus"] >= 69 and counts["conexus-prose-edit"] == 3, counts
    for name, text in probes.items():
        shipped, got = text.encode(), injected[f"conexus:{name}"].rstrip("\n").encode()
        assert len(shipped) > CAP and len(got) <= CAP and shipped.startswith(got), (name, len(shipped), len(got))
    for name in SELECTED:
        plugin, skill = name.split(":")
        directory = tmp_path / "market/codex" / plugin / "skills" / skill
        stub = (directory / "SKILL.md").read_text(encoding="utf-8")
        assert injected[name].rstrip("\n") == stub.rstrip("\n"), f"{name}: Codex did not inject the whole SKILL.md"
        parts = parts_of(directory / "SKILL.md")
        assert len(reads[name]) == len(parts) >= 1, f"{name}: the model read {len(reads[name])} of {len(parts)} parts"
        for part, printed in zip(parts, reads[name], strict=True):
            body = printed.split("Output:\n", 1)[-1]
            assert body.rstrip("\n") == part.read_text(encoding="utf-8").rstrip("\n"), f"{name}: {part.name} did not come back whole"
            assert "truncated" not in printed.split("Output:\n", 1)[0]
        assert "".join(p.read_text(encoding="utf-8") for p in parts).startswith("---\n")
    assert len(parts_of(tmp_path / "market/codex/conexus-prose-edit/skills/prose-edit/SKILL.md")) >= 3, "the long control is not split"
    mailbox = skill_text(tmp_path / "market/codex/conexus/skills/mailbox/SKILL.md")
    assert all(rule in mailbox for rule in MAILBOX_RULES)
