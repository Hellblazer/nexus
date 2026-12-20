# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nexus.brief``: the on-demand half of SessionStart progressive disclosure.

Design of record: T2 nexus/design-sessionstart-progressive-disclosure-2026-11-20 (approved by Sam). Only the ``me`` topic is
left: memory, beads, caps, map and rdr were removed on Sam's ruling of 2026-12-20 (nexus-hczdo). These tests hold the
fail-safe (a topic that breaks says so and never raises), that a removed topic is refused with the live topics listed,
and the one structured log line per call the usage record reads.

The CLI verb is tested in ``tests/test_brief_cmd.py`` and the MCP tool in ``tests/mcp/test_brief_tool.py``.
"""
from __future__ import annotations

import json
from pathlib import Path

import click
import pytest

from nexus import brief
from nexus.hooks import session_context, t2_prefix_scan, usage_log


def test_topics_are_the_hooks_index_topics() -> None:
    assert brief.TOPICS == session_context.BRIEF_TOPICS == ("me",)


def test_every_topic_has_a_help_line_and_the_index_lists_them_all() -> None:
    assert set(brief.TOPIC_HELP) == set(brief.TOPICS)
    index = brief.index_text()
    for topic in brief.TOPICS:
        assert topic in index
    assert "nx brief <topic>" in index


@pytest.mark.parametrize("removed", ["memory", "beads", "caps", "map", "rdr"])
def test_a_removed_topic_is_refused_and_the_live_topics_are_listed(removed: str) -> None:
    """nexus-hczdo: no compatibility shim. The refusal is the unknown-topic answer, which names what is left."""
    result = brief.render(removed)
    assert not result.ok
    assert f"unknown topic {removed!r}" in result.text
    assert result.text.endswith("topics are me")
    assert removed not in brief._RENDERERS


def test_the_scan_leaves_this_processs_logging_alone_when_asked(monkeypatch) -> None:
    """The scan's own ``configure_hook_logging`` is for a hook process; a caller with its own sink passes
    ``configure_logging=False``."""
    calls: list[bool] = []
    monkeypatch.setattr(t2_prefix_scan, "configure_hook_logging", lambda: calls.append(True))

    class _Store:
        def get_projects_with_prefix(self, prefix):
            return []

        def close(self) -> None:
            pass

    monkeypatch.setattr(t2_prefix_scan, "HttpMemoryStore", lambda **k: _Store())
    assert t2_prefix_scan.scan("p", configure_logging=False) == ""
    assert calls == []
    assert t2_prefix_scan.scan("p") == ""
    assert calls == [True]


# -- me: the seat's own startup note, printed as data --------------------------


class _Store:
    def __init__(self, row: dict | None, error: BaseException | None = None) -> None:
        self.row = row
        self.error = error
        self.closed = False
        self.asked: list[tuple[str, str]] = []

    def get(self, project=None, title=None, **_k):
        self.asked.append((project, title))
        if self.error:
            raise self.error
        return self.row

    def close(self) -> None:
        self.closed = True


def test_me_prints_the_startup_note_of_the_callers_identity_as_data(monkeypatch) -> None:
    store = _Store({"title": "startup", "content": "Run `nx identity show` first.\nThen drain the mailbox."})
    monkeypatch.setattr(brief, "_own_notes_project", lambda: "identity/i5")
    monkeypatch.setattr(brief, "_open_memory_store", lambda: store)
    result = brief.render("me")
    assert result.ok
    assert store.asked == [("identity/i5", "startup")]
    assert "Run `nx identity show` first.\nThen drain the mailbox." in result.text
    head = result.text.splitlines()[0]
    assert "identity/i5" in head and "startup" in head
    assert "not executed" in result.text.lower() or "data" in result.text.lower()


def test_me_closes_its_store_even_when_the_read_fails(monkeypatch) -> None:
    """The MCP server is long-lived: a client leaked per call would pile up."""
    ok, bad = _Store({"title": "startup", "content": "x"}), _Store(None, error=RuntimeError("engine down"))
    monkeypatch.setattr(brief, "_own_notes_project", lambda: "identity/i5")
    for store in (ok, bad):
        monkeypatch.setattr(brief, "_open_memory_store", lambda store=store: store)
        brief.render("me")
        assert store.closed
    assert not brief.render("me").ok


def test_me_caps_the_note_at_two_kb_with_a_marker(monkeypatch) -> None:
    store = _Store({"title": "startup", "content": "word " * 2000})
    monkeypatch.setattr(brief, "_own_notes_project", lambda: "identity/i5")
    monkeypatch.setattr(brief, "_open_memory_store", lambda: store)
    text = brief.render("me").text
    body = text.split("\n", 2)[2]
    assert len(body.encode("utf-8")) <= brief.ME_MAX_BYTES + len("\n(truncated)") and body.endswith("(truncated)")
    short = _Store({"title": "startup", "content": "a short note"})
    monkeypatch.setattr(brief, "_open_memory_store", lambda: short)
    assert "(truncated)" not in brief.render("me").text


def test_me_without_a_startup_note_prints_one_line_saying_so(monkeypatch) -> None:
    monkeypatch.setattr(brief, "_own_notes_project", lambda: "identity/i5")
    from nexus.identity import notes  # noqa: PLC0415

    monkeypatch.setattr(notes, "write_refusal", lambda project: None)  # a seat: no identity lookup against a real engine
    monkeypatch.setattr(brief, "_open_memory_store", lambda: _Store(None))
    result = brief.render("me")
    assert result.ok and "\n" not in result.text
    assert "no startup note" in result.text.lower() and "identity/i5" in result.text


def test_me_does_not_suggest_a_write_the_identity_would_refuse(monkeypatch) -> None:
    """gh#1680: an ephemeral or delegated identity keeps no identity notes, and the hint named ``nx memory put --mine``,
    which that same identity refuses. The hint follows what ``notes.write_refusal`` says the caller may do."""
    from nexus.identity import notes  # noqa: PLC0415

    def refuse(project: str) -> tuple[str, str]:
        return "i5", "this ephemeral identity keeps no identity notes; only a seat does: write the note in project T2"

    monkeypatch.setattr(brief, "_own_notes_project", lambda: "identity/i5")
    monkeypatch.setattr(brief, "_open_memory_store", lambda: _Store(None))
    monkeypatch.setattr(notes, "write_refusal", refuse)
    result = brief.render("me")
    assert result.ok and "\n" not in result.text
    assert "no startup note" in result.text.lower() and "identity/i5" in result.text
    assert "--mine" not in result.text, "the refused write must not be offered"
    assert "only a seat" in result.text


def test_me_still_suggests_the_mine_write_to_a_seat(monkeypatch) -> None:
    from nexus.identity import notes  # noqa: PLC0415

    monkeypatch.setattr(brief, "_own_notes_project", lambda: "identity/i5")
    monkeypatch.setattr(brief, "_open_memory_store", lambda: _Store(None))
    monkeypatch.setattr(notes, "write_refusal", lambda project: None)
    assert "nx memory put --mine --title startup" in brief.render("me").text


def test_a_failing_identity_lookup_never_fails_the_me_topic(monkeypatch) -> None:
    """The hint is best effort: whatever the guard raises, the topic still answers, with a neutral hint."""
    from nexus.identity import notes  # noqa: PLC0415

    def boom(project: str):
        raise RuntimeError("identity engine exploded")

    monkeypatch.setattr(brief, "_own_notes_project", lambda: "identity/i5")
    monkeypatch.setattr(brief, "_open_memory_store", lambda: _Store(None))
    monkeypatch.setattr(notes, "write_refusal", boom)
    result = brief.render("me")
    assert result.ok and "\n" not in result.text
    assert "no startup note" in result.text.lower() and "if this identity is a seat" in result.text


def test_me_without_an_identity_says_so(monkeypatch) -> None:
    def no_identity() -> str:
        raise click.ClickException("--mine needs an identity, and no identity is bound to this process")

    monkeypatch.setattr(brief, "_own_notes_project", no_identity)
    result = brief.render("me")
    assert result.ok and "\n" not in result.text and "no identity" in result.text.lower()


def test_me_asks_for_nothing_but_the_startup_title(monkeypatch) -> None:
    """Notes are data: the brief reads one titled note, never searches, never lists, never writes."""
    store = _Store({"title": "startup", "content": "x"})
    monkeypatch.setattr(brief, "_own_notes_project", lambda: "identity/i9")
    monkeypatch.setattr(brief, "_open_memory_store", lambda: store)
    brief.render("me")
    assert store.asked == [("identity/i9", "startup")]


# -- fail safe, unknown topics, the log line -----------------------------------


def test_a_topic_that_breaks_says_so_and_does_not_raise(monkeypatch) -> None:
    def boom() -> str:
        raise RuntimeError("cache exploded")

    monkeypatch.setattr(brief, "_own_notes_project", boom)
    result = brief.render("me")
    assert not result.ok
    assert result.text.startswith("brief me failed: RuntimeError: cache exploded")


def test_an_unknown_topic_names_the_topics() -> None:
    result = brief.render("nonsense")
    assert not result.ok
    for topic in brief.TOPICS:
        assert topic in result.text


def _stub_me(monkeypatch) -> None:
    monkeypatch.setattr(brief, "_own_notes_project", lambda: "identity/i5")
    monkeypatch.setattr(brief, "_open_memory_store", lambda: _Store({"title": "startup", "content": "a note"}))


class _Log:
    """Records structlog calls. The suite's structlog filter drops INFO before ``capture_logs`` can see it."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def info(self, event: str, **fields) -> None:
        self.events.append((event, fields))


def _usage_lines(config: Path) -> list[dict]:
    path = config / "logs" / "brief.log"
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def test_one_usage_record_per_call_with_topic_ok_bytes_session_and_repo(tmp_path: Path, monkeypatch) -> None:
    config = tmp_path / "config"
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
    monkeypatch.setenv("NX_SESSION_ID", "sess-42")
    monkeypatch.setattr(session_context, "run_command", lambda args, timeout, cwd=None: "/work/myrepo")
    log = _Log()
    monkeypatch.setattr(brief, "_log", log)
    _stub_me(monkeypatch)
    ok = brief.render("me", source="mcp")
    monkeypatch.setattr(brief, "_own_notes_project", lambda: (_ for _ in ()).throw(ValueError("x")))
    bad = brief.render("me", source="cli")
    assert [e for e, _ in log.events] == ["brief_load", "brief_load"]
    first, second = (f for _, f in log.events)
    assert first == {"topic": "me", "ok": True, "bytes": len(ok.text.encode("utf-8")), "source": "mcp",
                     "session_id": "sess-42", "repo": "myrepo"}
    assert second == {"topic": "me", "ok": False, "bytes": len(bad.text.encode("utf-8")), "source": "cli",
                      "session_id": "sess-42", "repo": "myrepo"}
    lines = _usage_lines(config)
    assert [{k: v for k, v in ln.items() if k not in ("ts", "event")} for ln in lines] == [first, second]
    assert all(ln["event"] == "brief_load" and ln["ts"].endswith("Z") for ln in lines)


def test_a_call_with_no_session_id_still_records_an_empty_one(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    for var in ("NX_SESSION_ID", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("nexus.session.resolve_session_id", lambda arg=None: None)
    _stub_me(monkeypatch)
    brief.render("me")
    [line] = _usage_lines(tmp_path)
    assert line["session_id"] == ""


def test_an_unknown_topic_is_recorded_too_with_a_bounded_name(tmp_path: Path, monkeypatch) -> None:
    config = tmp_path / "config"
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
    brief.render("x" * 500)
    [line] = _usage_lines(config)
    assert line["ok"] is False and len(line["topic"]) <= 40


def test_a_usage_file_that_cannot_be_written_costs_the_brief_nothing(tmp_path: Path, monkeypatch) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(blocker))  # logs/ cannot be created under a file
    _stub_me(monkeypatch)
    assert brief.render("me").ok


def test_the_brief_writes_through_the_shared_rotating_writer(tmp_path: Path, monkeypatch) -> None:
    """One writer for ``brief_load`` and ``session_start`` lines (tests/hooks/test_usage_log.py holds the rotation)."""
    (tmp_path / "logs").mkdir()
    path = tmp_path / "logs" / "brief.log"
    path.write_text("x" * (usage_log.MAX_BYTES + 1), encoding="utf-8")
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    _stub_me(monkeypatch)
    brief.render("me")
    assert path.with_name("brief.log.1").exists()
    [line] = _usage_lines(tmp_path)
    assert line["event"] == "brief_load"


def test_a_topic_is_case_insensitive_and_trimmed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    assert brief.render(" ME ") == brief.render("me")
