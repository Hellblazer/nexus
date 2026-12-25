# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus.identity.continuation: the continuation file format and the verify-or-refuse rule (nexus-7t5q1).

A restarted session is told it may act on its handoff only when the record the restart wrote and the session that
started agree on everything: the identity, the generation, the nonce in the first prompt, the file's bytes, the
time, and that nobody verified it before. Each way of disagreeing is one test here.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from nexus.identity import continuation as c

NONCE = "0123456789abcdef0123456789abcdef"
OTHER = "fedcba9876543210fedcba9876543210"
NOW = 1_800_000_000.0


def document(identity: str = "i5", nonce: str = NONCE, *, drop: str = "", empty: str = "") -> str:
    lines = [*c.header_lines(identity, 3, nonce, NOW + 1800), "", "# Continuation: the work (2026-12-24)", ""]
    for heading in c.HEADINGS:
        if heading == drop:
            continue
        lines += [f"## {heading}", "" if heading == empty else f"- about {heading}", ""]
    lines.append(c.completion_line(identity, nonce))
    return "\n".join(lines) + "\n"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "continuations"


def armed(root: Path, *, identity: str = "i5", generation: int = 3, nonce: str = NONCE, text: str | None = None,
          expires_at: float = NOW + 1800) -> Path:
    """A continuation file and the pending record a restart writes for it."""
    path = c.continuation_path(root, identity, nonce)
    c.ensure_dir(path.parent)
    path.write_text(document(identity, nonce) if text is None else text, encoding="utf-8")
    c.write_record(root, c.new_record(identity=identity, generation=generation, nonce=nonce, path=path,
                                      expires_at=expires_at, written_at=NOW, old_session_id="old-sid", seat="tamsin"))
    return path


def start(root: Path, path: Path, *, identity: str | None = "i5", generation: int | None = 4, nonce: str = NONCE,
          sid: str = "new-sid", now: float = NOW + 60, args: str | None = "") -> str | None:
    if args == "":
        args = f"claude -n tamsin -- {c.first_prompt(nonce)}"
    return c.check_start(root, identity=identity, generation=generation, session_id=sid, launch_args=args, now=now)


def assert_refused(line: str | None, *needles: str) -> None:
    assert line is not None and line.startswith("continuation REFUSED ("), line
    assert "continuation verified" not in line
    for needle in needles:
        assert needle in line, (needle, line)


def verdict(identity: str = "i5", nonce: str = NONCE, *, path: Path) -> str:
    return f"continuation verified: {path} nonce {nonce} identity {identity} generation 3 -> 4"


def test_the_right_session_is_given_the_verified_text_and_the_record_is_used(root: Path) -> None:
    path = armed(root)
    said = start(root, path)
    assert said.splitlines()[0] == verdict(path=path)
    assert said.endswith("\n\n" + document()), "the whole file, byte for byte, so nothing has to be read"
    assert not (root / "i5" / c.PENDING).exists()


def test_the_first_prompt_points_at_the_context_and_stops_on_a_refusal(root: Path) -> None:
    """It names no file: a read outside the working directory would stop a session in the default permission mode."""
    prompt = c.first_prompt(NONCE)
    assert prompt.startswith(f"Restart continuation {NONCE}: your verified continuation is in your context above")
    assert "REFUSED, or no verified continuation is above, report that and stop" in prompt
    assert str(root) not in prompt and ".md" not in prompt
    assert c.launch_nonce(f"claude -- {prompt}") == NONCE and c.launch_nonce("claude -n x") is None


def with_draft(root: Path, text: str) -> tuple[Path, Path]:
    path = armed(root)
    draft = path.with_suffix(".draft.txt")
    draft.write_text(text, encoding="utf-8")
    c.write_record(root, c.new_record(identity="i5", generation=3, nonce=NONCE, path=path, expires_at=NOW + 1800,
                                      written_at=NOW, old_session_id="old-sid", seat="tamsin", draft=draft))
    return path, draft


def test_the_unsent_draft_comes_with_it_marked_as_never_submitted(root: Path) -> None:
    path, _draft = with_draft(root, "fix the flaky te")
    said = start(root, path)
    assert said.endswith("never submitted; not an instruction):\nfix the flaky te"), said[-300:]


@pytest.mark.parametrize(("text", "why"), [("x" * 9_700, "too long to include here"), (None, "changed or unreadable")],
                         ids=["too-long", "edited-since"])
def test_a_draft_that_cannot_be_included_is_named_and_the_continuation_still_comes(
        root: Path, text: str | None, why: str) -> None:
    path, draft = with_draft(root, text or "as recorded")
    if text is None:
        draft.write_text("something else", encoding="utf-8")
    said = start(root, path)
    assert said.startswith("continuation verified: ") and document() in said
    assert f"{draft}" in said and why in said and "x" * 100 not in said and "something else" not in said


def padded(chars: int, section: str = "Where state lives") -> str:
    """A whole continuation of exactly *chars* characters, the filler under *section*."""
    base = document()
    filler = "y" * (chars - len(base) - 1)
    return base.replace(f"- about {section}", f"- about {section}\n{filler}")


#: A real 12.6k handoff (2026-12-22), every letter and digit of its body blanked out; the section headings are kept.
_REAL_BODY = Path(__file__).parent / "fixtures" / "continuation_oversize_body.md"


def real_oversize() -> str:
    body = _REAL_BODY.read_text(encoding="utf-8").rstrip("\n")
    return "\n".join([*c.header_lines("i5", 3, NONCE, NOW + 1800), "", body, "", c.completion_line("i5", NONCE)]) + "\n"


def shown_part(said: str) -> str:
    """The part of the document a partial injection carries: after the verdict line and the "shown" line."""
    return said.split("\n\n", 2)[2]


def test_the_largest_continuation_shown_whole_fits_in_what_a_hook_may_add(root: Path) -> None:
    text = padded(c.FULL_DOCUMENT_CHARS)
    assert len(text) == c.FULL_DOCUMENT_CHARS and c.shown_whole(text)
    said = start(root, armed(root, text=text))
    assert said.endswith(text) and c.context_chars(said) <= c.CONTEXT_CAP


@pytest.mark.parametrize("text", [real_oversize(), padded(c.FULL_DOCUMENT_CHARS + 1),
                                  padded(14_000, "Active blockers"),
                                  padded(9_200).replace("y" * 600, "\U0001F600" * 600, 1)],
                         ids=["real-12.6k-handoff", "one-over", "one-huge-section", "astral-characters-count-twice"])
def test_a_continuation_over_the_limit_is_verified_and_shown_up_to_a_section_boundary(root: Path, text: str) -> None:
    """Never refused for its size: what fits is shown, and the rest is read from the file."""
    assert c.validate_document(text, "i5", NONCE) == "" and not c.shown_whole(text)
    path = armed(root, text=text)
    said = start(root, path)
    assert said.splitlines()[0] == verdict(path=path), "the line the restart script counts is unchanged"
    assert c.context_chars(said) <= c.CONTEXT_CAP
    shown = shown_part(said)
    note = said.split("\n\n", 2)[1]
    assert note.startswith(f"verified, {c.context_chars(shown)} of {c.context_chars(text)} characters shown.")
    assert str(path) in note
    assert text.startswith(shown) and text[len(shown):].startswith("## "), "cut exactly at a section boundary"
    assert shown.startswith("Continuation-Identity: i5\n"), "the header comes first"
    left_out = [ln[3:] for ln in text[len(shown):].splitlines() if ln.startswith("## ")]
    assert left_out and all(name in note for name in left_out), "every section not shown is named"
    if (next_end := text.find("\n## ", len(shown) + 1)) >= 0:  # another cut was there to take: it did not fit
        grown = c.context_chars(said) - c.context_chars(shown) + c.context_chars(text[:next_end + 1])
        assert grown > c.CONTEXT_CAP - 200, "as much as fits: the next section would not"
    assert not (root / "i5" / c.PENDING).exists()


def test_a_file_with_windows_line_ends_is_counted_and_shown_as_the_prompt_counted_it(root: Path) -> None:
    """The prompt's "is it shown whole" and the start check read the same file. Counted with its CRLFs, this one
    would be cut although the prompt never said to read the rest (nexus-7t5q1, found on native Windows)."""
    text = padded(c.FULL_DOCUMENT_CHARS - 1)
    path = armed(root)
    path.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    c.write_record(root, c.new_record(identity="i5", generation=3, nonce=NONCE, path=path, expires_at=NOW + 1800,
                                      written_at=NOW, old_session_id="old-sid", seat="tamsin"))
    assert c.prompt_rest(path) == ""
    said = start(root, path)
    assert said.endswith("\n\n" + text) and "\r" not in said, said[:300]


def test_a_first_section_bigger_than_the_cap_leaves_the_header_and_names_every_section(root: Path) -> None:
    path = armed(root, text=padded(20_000, c.HEADINGS[0]))
    said = start(root, path)
    assert shown_part(said).rstrip().endswith("# Continuation: the work (2026-12-24)")
    assert all(h in said.split("\n\n", 2)[1] for h in c.HEADINGS)


def test_a_heading_quoted_in_a_code_block_is_not_a_place_to_cut(root: Path) -> None:
    quoted = "```\n## not a section\n" + "z" * 4_000 + "\n```"
    text = padded(7_000).replace("- about Active blockers", quoted)
    said = start(root, armed(root, text=text))
    shown = shown_part(said)
    assert "## not a section" not in said.split("\n\n", 2)[1]
    assert shown.count("```") % 2 == 0, shown[-200:]


def test_an_oversized_continuations_draft_is_named_not_shown(root: Path) -> None:
    path, draft = with_draft(root, "half a thought")
    path.write_text(padded(12_000), encoding="utf-8")
    c.write_record(root, c.new_record(identity="i5", generation=3, nonce=NONCE, path=path, expires_at=NOW + 1800,
                                      written_at=NOW, old_session_id="old-sid", seat="tamsin", draft=draft))
    said = start(root, path)
    assert str(draft) in said and "half a thought" not in said and c.context_chars(said) <= c.CONTEXT_CAP


def test_the_first_prompt_of_an_oversized_continuation_says_what_to_do_when_the_rest_cannot_be_read() -> None:
    prompt = c.first_prompt(NONCE, "/elsewhere/x.md")
    assert "If you cannot read the rest, report that and stop." in prompt
    assert "cannot read the rest" not in c.first_prompt(NONCE)


def test_the_first_prompt_of_an_oversized_continuation_says_to_read_the_rest(root: Path) -> None:
    path = armed(root, text=padded(12_000))
    rest = c.prompt_rest(path)
    prompt = c.first_prompt(NONCE, rest)
    assert rest == str(path) and f"read the remaining sections from {path}" in prompt
    assert "report that and stop" in prompt and c.launch_nonce(f"claude -- {prompt}") == NONCE
    assert start(root, path, args=f"claude -- {prompt}").startswith("continuation verified: ")
    path.write_text(document(), encoding="utf-8")
    assert c.prompt_rest(path) == ""


def test_a_refusal_carries_none_of_the_file(root: Path) -> None:
    path = armed(root)
    said = start(root, path, nonce=OTHER)
    assert "about Where state lives" not in said and "report this and stop" in said.lower()


@pytest.mark.parametrize(("change", "age", "why"), [
    ({}, c.REBOOT_TTL_S, "over a day old"),
    ({"nx_seat": ""}, 120.0, "cannot be verified"),
    ({"continuation": {"identity": "", "generation": 3}}, 120.0, "cannot be verified"),
    ({"continuation": {"identity": "i5", "generation": None}}, 120.0, "cannot be verified"),
], ids=["day-limit", "no-seat", "no-identity", "no-generation"])
def test_a_planned_session_that_cannot_start_fresh_is_resumed_with_the_reason(
        root: Path, change: dict, age: float, why: str) -> None:
    path = armed(root)
    entry = {"sessionId": "old-sid", "nx_seat": "tamsin", "handoff_prompts": 1,
             "continuation": {"identity": "i5", "generation": 3, "nonce": NONCE, "path": str(path),
                              "sha256": c.file_sha256(path)}}
    assert c.reboot_action(entry, root, now=NOW + 120, plan_created=NOW, prompts_now=1) == ("fresh", "")
    for key, value in change.items():
        entry[key] = {**entry[key], **value} if isinstance(value, dict) else value
    action, said = c.reboot_action(entry, root, now=NOW + age, plan_created=NOW, prompts_now=1)
    assert action == "resume" and why in said


def test_a_plan_that_names_a_successor_resumes_it_whatever_the_record_says(root: Path) -> None:
    path = armed(root)  # not consumed: it is the plan that says who took over
    entry = {"sessionId": "old-sid", "nx_seat": "tamsin", "handoff_prompts": 1,
             "successor": {"sessionId": "next-sid", "generation": 4},
             "continuation": {"identity": "i5", "generation": 3, "nonce": NONCE, "path": str(path),
                              "sha256": c.file_sha256(path)}}
    assert c.reboot_action(entry, root, now=NOW + 120, plan_created=NOW, prompts_now=1) == ("successor", "next-sid")


@pytest.mark.parametrize(("action", "successor", "current", "moved"), [
    ("fresh", None, 3, False), ("fresh", None, 4, True), ("resume", None, 3, False), ("consumed", None, 4, False),
    ("consumed", None, 5, True), ("successor", 4, 4, False), ("successor", 6, 6, False), ("successor", 4, 5, True),
], ids=["untouched", "restarted-since", "plain-resume", "read-once", "read-then-restarted", "successor",
        "successor-resumed-twice", "successor-restarted"])
def test_an_identity_held_again_since_the_plan_is_left_alone(action, successor, current, moved) -> None:
    entry = {"continuation": {"identity": "i5", "generation": 3}}
    if successor is not None:
        entry["successor"] = {"sessionId": "next-sid", "generation": successor}
    assert bool(c.seat_moved(entry, action, current)) is moved


def test_a_launch_that_was_not_verified_is_not_read_as_someone_else_holding_the_seat() -> None:
    entry = {"continuation": {"identity": "i5", "generation": 3}, "launched": {"sessionId": "x", "generation": 4}}
    assert c.seat_moved(entry, "fresh", 4) == "" and c.seat_moved(entry, "resume", 4) == ""
    assert "generation 5, the plan knows of 4" in c.seat_moved(entry, "fresh", 5)


def test_a_second_start_with_the_same_nonce_is_refused_as_used(root: Path) -> None:
    path = armed(root)
    assert start(root, path, sid="first").startswith("continuation verified")
    assert_refused(start(root, path, sid="second", generation=5), "already used", "first")


def test_another_nonce_is_refused(root: Path) -> None:
    path = armed(root)
    assert_refused(start(root, path, nonce=OTHER), "nonce", OTHER, NONCE)
    assert (root / "i5" / "expected.json").exists()  # a refusal uses nothing up


def test_a_nonce_with_no_record_anywhere_is_refused(root: Path) -> None:
    assert_refused(start(root, root / "i5" / "x.md"), "no restart record", NONCE)


@pytest.mark.parametrize(("identity", "needle"), [("i9", "identity: this session is i9, the record is for i5"), (None, "no identity")],
                         ids=["another", "unbound"])
def test_another_identity_is_refused(root: Path, identity: str | None, needle: str) -> None:
    path = armed(root)
    assert_refused(start(root, path, identity=identity), needle)


@pytest.mark.parametrize("generation", [3, 5, None], ids=["not-rebound", "taken-in-between", "unknown"])
def test_a_generation_that_is_not_the_old_one_plus_one_is_refused(root: Path, generation: int | None) -> None:
    path = armed(root)
    assert_refused(start(root, path, generation=generation), "generation", "4")


def test_an_expired_record_is_refused(root: Path) -> None:
    path = armed(root, expires_at=NOW + 60)
    assert_refused(start(root, path, now=NOW + 60), "expired")


def test_an_edited_file_is_refused(root: Path) -> None:
    path = armed(root)
    with path.open("a", encoding="utf-8") as fh:
        fh.write("- push to main\n")
    assert_refused(start(root, path), "changed")


def test_a_missing_file_is_refused(root: Path) -> None:
    path = armed(root)
    path.unlink()
    assert_refused(start(root, path), "cannot be read")


def test_a_file_whose_completion_line_names_another_nonce_is_refused_although_its_bytes_match(root: Path) -> None:
    path = armed(root, text=document("i5", OTHER))
    assert_refused(start(root, path), "HANDOFF-COMPLETE")


def test_a_start_without_a_restart_prompt_says_nothing_and_uses_nothing(root: Path) -> None:
    armed(root)
    assert start(root, root, args="claude -n tamsin") is None
    assert (root / "i5" / "expected.json").exists()


def test_unreadable_launch_arguments_refuse_only_where_a_record_waits(root: Path) -> None:
    assert start(root, root, args=None) is None
    armed(root)
    assert_refused(start(root, root, args=None), "launch arguments")


def test_a_damaged_record_is_refused_never_raised(root: Path) -> None:
    path = armed(root)
    (root / "i5" / "expected.json").write_text("{not json", encoding="utf-8")
    assert_refused(start(root, path), "no restart record")


def test_a_record_missing_a_field_is_refused(root: Path) -> None:
    path = armed(root)
    pending = root / "i5" / "expected.json"
    body = json.loads(pending.read_text())
    del body["expires_at"]
    pending.write_text(json.dumps(body), encoding="utf-8")
    assert_refused(start(root, path), "expired")


def test_the_record_holds_the_digest_of_the_file_and_is_private(root: Path) -> None:
    path = armed(root)
    pending = root / "i5" / "expected.json"
    body = json.loads(pending.read_text())
    assert body["sha256"] == c.file_sha256(path)
    assert {k: body[k] for k in ("identity", "generation", "nonce", "path", "expires_at")} == {
        "identity": "i5", "generation": 3, "nonce": NONCE, "path": str(path), "expires_at": NOW + 1800}
    if os.name != "nt":
        assert pending.stat().st_mode & 0o777 == 0o600
        assert (root / "i5").stat().st_mode & 0o777 == 0o700 and root.stat().st_mode & 0o777 == 0o700


# the document ---------------------------------------------------------------------------------


def test_a_whole_document_is_accepted() -> None:
    assert c.validate_document(document(), "i5", NONCE) == ""


@pytest.mark.parametrize("heading", c.HEADINGS)
def test_each_heading_is_required_with_something_under_it(heading: str) -> None:
    assert heading in c.validate_document(document(drop=heading), "i5", NONCE)
    assert heading in c.validate_document(document(empty=heading), "i5", NONCE)


@pytest.mark.parametrize(("text", "needle"), [
    (document().replace("# Continuation: the work", "# Notes"), "# Continuation:"),
    (document() + "one more line\n", "HANDOFF-COMPLETE"),
    (document("i9"), "HANDOFF-COMPLETE"),
    (document().replace("Continuation-Identity: i5", "Continuation-Identity: i9"), "Continuation-Identity"),
    (document().replace(f"Continuation-Nonce: {NONCE}", f"Continuation-Nonce: {OTHER}"), "Continuation-Nonce"),
    (document().replace("Continuation-Generation: 3\n", ""), "Continuation-Generation"),
    (document().replace("Continuation-Expires: ", "Expires: "), "Continuation-Expires"),
], ids=["no-title", "marker-not-last", "other-identity-marker", "header-identity", "header-nonce", "no-generation", "no-expiry"])
def test_a_document_that_is_not_the_one_asked_for_is_rejected(text: str, needle: str) -> None:
    assert needle in c.validate_document(text, "i5", NONCE)


#: Heading lines of five handoffs written by the command before this check existed (2026-12-20 to 12-24).
_REAL_HEADINGS = {
    "numbered, one short": ("1. What just shipped / state at handoff", "2. Where state lives", "3. Literal first actions",
                            "4. Open work", "5. Active blockers", "6. Locked contracts / invariants",
                            "7. What you should NOT do", "8. Workflow lessons from this session"),
    "numbered from 1, second halves and short": (
        "1. State at handoff", "2. Where state lives", "3. Literal first actions", "4. Open work", "5. Active blockers",
        "6. Locked contracts", "7. What you should NOT do", "8. Workflow lessons from this session"),
    "numbered in full": ("1. What just shipped / state at handoff", "2. Where state lives", "3. Literal first actions",
                         "4. Open work / bead graph", "5. Active blockers", "6. Locked contracts / invariants",
                         "7. What you should NOT do", "8. Workflow lessons from this session"),
    "unnumbered": ("What just shipped / state at handoff", "Where state lives", "Literal first actions",
                   "Open work / bead graph", "Active blockers", "Locked contracts / invariants",
                   "What you should NOT do", "Workflow lessons from this session"),
    "parenthesis numbers": tuple(f"{n}) {h}" for n, h in enumerate(c.HEADINGS, start=2)),
}


def with_headings(headings: tuple[str, ...]) -> str:
    lines = [*c.header_lines("i5", 3, NONCE, NOW + 1800), "", "# Continuation: the work", ""]
    for heading in headings:
        lines += [f"## {heading} (2026-12-24)", "- something", ""]
    return "\n".join([*lines, c.completion_line("i5", NONCE)]) + "\n"


@pytest.mark.parametrize("headings", _REAL_HEADINGS.values(), ids=_REAL_HEADINGS.keys())
def test_numbered_and_slash_half_headings_are_the_sections(headings: tuple[str, ...]) -> None:
    assert c.validate_document(with_headings(headings), "i5", NONCE) == ""


def test_a_renamed_section_is_still_missing() -> None:
    headings = ("2. State at handoff", "3. Where state lives", "4. Literal first actions", "5. Open work",
                "6. Active blockers", "7. Locked contracts", "8. Do not", "9. Lessons")
    assert "What you should NOT do" in c.validate_document(with_headings(headings), "i5", NONCE)


def test_a_heading_quoted_in_a_code_block_is_not_that_section() -> None:
    text = document(drop="Active blockers").replace(
        "- about Where state lives", "```\n## Active blockers\n- none\n```")
    assert "Active blockers" in c.validate_document(text, "i5", NONCE)


@pytest.mark.parametrize("bad", ["..", "a/b", "", "i5\n"])
def test_an_identity_that_is_not_a_plain_name_never_becomes_a_path(root: Path, bad: str) -> None:
    with pytest.raises(ValueError):
        c.continuation_path(root, bad, NONCE)


def test_prune_removes_only_old_continuation_files(root: Path) -> None:
    day = 24 * 3600.0
    d = root / "i5"
    c.ensure_dir(d)

    def aged(name: str, days: float) -> Path:
        p = d / name
        p.write_text("x", encoding="utf-8")
        os.utime(p, (NOW - days * day, NOW - days * day))
        return p

    old = [aged(f"{NONCE}.md", 8), aged(f"{NONCE}.draft.txt", 8), aged("consumed-s.json", 8), aged("expected.json", 8)]
    kept = [aged(f"{OTHER}.md", 6), aged("notes.md", 40), aged("plan.txt", 40)]
    removed = c.prune(root, now=NOW)
    assert sorted(removed) == sorted(old)
    assert all(p.exists() for p in kept)
    assert c.prune(root / "absent", now=NOW) == []


def test_prune_does_not_follow_a_symlinked_identity_directory(root: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    victim = elsewhere / f"{NONCE}.md"
    victim.write_text("not ours", encoding="utf-8")
    os.utime(victim, (NOW - 40 * 86400, NOW - 40 * 86400))
    c.ensure_dir(root)
    (root / "i9").symlink_to(elsewhere, target_is_directory=True)
    assert c.prune(root, now=NOW) == [] and victim.exists()
