# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-d76vc: T1 handoff marker primitives (nexus.daemon.t1_handoff).

Pure file-I/O + structural-validation coverage. Ancestry verification is
NOT this module's job (see its docstring) -- that is exercised separately
against the writer (tests/test_hooks.py) and the watcher
(tests/mcp/test_t1_handoff_release.py).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from typing import Any

import pytest
import structlog.testing

from nexus.daemon import t1_handoff
from nexus.daemon.replace_guard import RETRY_DELAYS_S, ReplaceBlockedError
from nexus.daemon.t1_handoff import (
    HandoffMarker,
    claim_handoff_marker,
    claimed_marker_path,
    consume_claimed_marker,
    consume_handoff_marker,
    handoff_marker_path,
    read_claimed_marker,
    read_claimed_marker_retrying,
    read_handoff_marker,
    write_handoff_marker,
    write_handoff_marker_if_absent,
)


@pytest.fixture(autouse=True)
def _reset_logged_once() -> None:
    """The module logs a repeating failure once per distinct error; keep that state per test."""
    t1_handoff._LOGGED_ONCE.clear()


def test_marker_path_is_keyed_on_mcp_pid(tmp_path: Path) -> None:
    p1 = handoff_marker_path(111, tmp_path)
    p2 = handoff_marker_path(222, tmp_path)
    assert p1 != p2
    assert p1.name == "t1_handoff.111"
    assert p2.name == "t1_handoff.222"


def test_write_then_read_round_trips(tmp_path: Path) -> None:
    write_handoff_marker(
        111, new_session_id="new-sess", claude_pid=999, config_dir=tmp_path,
        clock=lambda: 1000.0,
    )
    marker = read_handoff_marker(111, tmp_path)
    assert marker == HandoffMarker(
        new_session_id="new-sess", claude_pid=999, written_at=1000.0
    )


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the writer asks for 0o600 through os.open's mode argument, which Windows ignores (st_mode reads 0o666 "
    "there); privacy on Windows is the ACL the directory grants, checked by nexus._winsec.owner_only_problem",
)
def test_write_is_mode_0600(tmp_path: Path) -> None:
    write_handoff_marker(
        111, new_session_id="s", claude_pid=1, config_dir=tmp_path,
    )
    path = handoff_marker_path(111, tmp_path)
    assert (path.stat().st_mode & 0o777) == 0o600


def test_write_creates_config_dir(tmp_path: Path) -> None:
    nested = tmp_path / "does" / "not" / "exist"
    write_handoff_marker(
        111, new_session_id="s", claude_pid=1, config_dir=nested,
    )
    assert (nested / "t1_handoff.111").exists()


def test_read_missing_marker_returns_none(tmp_path: Path) -> None:
    assert read_handoff_marker(999, tmp_path) is None


def test_read_malformed_json_returns_none(tmp_path: Path) -> None:
    path = handoff_marker_path(111, tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    path.write_text("not json {{", encoding="utf-8")
    assert read_handoff_marker(111, tmp_path) is None


def test_read_non_utf8_marker_returns_none(tmp_path: Path) -> None:
    """nexus-cd1k0.6 finding (12): UnicodeDecodeError is a ValueError
    subclass, not an OSError -- the OSError-only clause let a non-UTF-8
    marker raise straight out of this function instead of reading as a
    malformed marker like every other corrupt shape above."""
    path = handoff_marker_path(111, tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe{}")
    assert read_handoff_marker(111, tmp_path) is None


def test_read_missing_field_returns_none(tmp_path: Path) -> None:
    path = handoff_marker_path(111, tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    path.write_text('{"new_session_id": "s"}', encoding="utf-8")
    assert read_handoff_marker(111, tmp_path) is None


def test_read_empty_session_id_returns_none(tmp_path: Path) -> None:
    path = handoff_marker_path(111, tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"new_session_id": "  ", "claude_pid": 1, "written_at": 1.0}',
        encoding="utf-8",
    )
    assert read_handoff_marker(111, tmp_path) is None


def test_read_wrong_type_claude_pid_returns_none(tmp_path: Path) -> None:
    path = handoff_marker_path(111, tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"new_session_id": "s", "claude_pid": "not-an-int", "written_at": 1.0}',
        encoding="utf-8",
    )
    assert read_handoff_marker(111, tmp_path) is None


def test_read_bool_claude_pid_rejected(tmp_path: Path) -> None:
    """``bool`` is an ``int`` subclass in Python -- must not silently pass
    the isinstance(int) check as a claude_pid."""
    path = handoff_marker_path(111, tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"new_session_id": "s", "claude_pid": true, "written_at": 1.0}',
        encoding="utf-8",
    )
    assert read_handoff_marker(111, tmp_path) is None


def test_write_strips_session_id_whitespace(tmp_path: Path) -> None:
    path = handoff_marker_path(111, tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"new_session_id": "  padded-sess  ", "claude_pid": 1, "written_at": 1.0}',
        encoding="utf-8",
    )
    marker = read_handoff_marker(111, tmp_path)
    assert marker is not None
    assert marker.new_session_id == "padded-sess"


def test_consume_deletes_marker(tmp_path: Path) -> None:
    write_handoff_marker(111, new_session_id="s", claude_pid=1, config_dir=tmp_path)
    assert read_handoff_marker(111, tmp_path) is not None
    consume_handoff_marker(111, tmp_path)
    assert read_handoff_marker(111, tmp_path) is None


def test_consume_missing_marker_is_idempotent_noop(tmp_path: Path) -> None:
    consume_handoff_marker(999, tmp_path)  # must not raise


def test_rewrite_overwrites_prior_unconsumed_marker(tmp_path: Path) -> None:
    """A rapid clear-then-resume before the watcher's next tick must hand
    off to the LATEST session id, not queue/preserve a stale one."""
    write_handoff_marker(
        111, new_session_id="first", claude_pid=1, config_dir=tmp_path,
        clock=lambda: 1.0,
    )
    write_handoff_marker(
        111, new_session_id="second", claude_pid=1, config_dir=tmp_path,
        clock=lambda: 2.0,
    )
    marker = read_handoff_marker(111, tmp_path)
    assert marker is not None
    assert marker.new_session_id == "second"
    assert marker.written_at == 2.0


# ── claim/read-claimed/consume-claimed (fix-round TOCTOU fix) ──────────────


def test_claimed_marker_path_is_disjoint_from_live_path(tmp_path: Path) -> None:
    live = handoff_marker_path(111, tmp_path)
    claimed = claimed_marker_path(111, tmp_path)
    assert live != claimed
    assert claimed.name == "t1_handoff.claimed.111"


def test_claim_renames_live_marker_to_claimed_path(tmp_path: Path) -> None:
    write_handoff_marker(111, new_session_id="s", claude_pid=1, config_dir=tmp_path)
    live_path = handoff_marker_path(111, tmp_path)

    claimed_path = claim_handoff_marker(111, tmp_path)

    assert claimed_path == claimed_marker_path(111, tmp_path)
    assert not live_path.exists()  # gone from the live path
    assert claimed_path.exists()  # present at the claimed path


def test_claim_with_no_live_marker_returns_none_and_is_a_noop(tmp_path: Path) -> None:
    result = claim_handoff_marker(999, tmp_path)
    assert result is None
    assert not claimed_marker_path(999, tmp_path).exists()


def test_claim_overwrites_a_prior_unconsumed_claimed_file(tmp_path: Path) -> None:
    """A leftover claimed file from a crashed prior tick is overwritten
    by a fresh claim -- it was already in an indeterminate state."""
    claimed_path = claimed_marker_path(111, tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    claimed_path.write_text("leftover-from-a-crashed-tick", encoding="utf-8")

    write_handoff_marker(111, new_session_id="fresh", claude_pid=1, config_dir=tmp_path)
    with structlog.testing.capture_logs() as logs:
        result = claim_handoff_marker(111, tmp_path)

    # When this goes red on Windows the blocked-claim record names the real error.
    blocked = [e for e in logs if e["event"] == "t1_handoff_claim_blocked"]
    assert result == claimed_path, f"claim returned {result!r}; blocked-claim logs: {blocked!r}"
    marker = read_claimed_marker(claimed_path)
    assert marker is not None
    assert marker.new_session_id == "fresh"


def test_read_claimed_marker_round_trips(tmp_path: Path) -> None:
    write_handoff_marker(
        111, new_session_id="s", claude_pid=1, config_dir=tmp_path,
        clock=lambda: 5.0,
    )
    claimed_path = claim_handoff_marker(111, tmp_path)
    assert claimed_path is not None

    marker = read_claimed_marker(claimed_path)
    assert marker == HandoffMarker(new_session_id="s", claude_pid=1, written_at=5.0)


def test_read_claimed_marker_missing_returns_none(tmp_path: Path) -> None:
    assert read_claimed_marker(tmp_path / "does-not-exist") is None


def test_read_claimed_marker_malformed_returns_none(tmp_path: Path) -> None:
    claimed_path = claimed_marker_path(111, tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    claimed_path.write_text("not json {{", encoding="utf-8")
    assert read_claimed_marker(claimed_path) is None


def test_read_claimed_marker_non_utf8_returns_none(tmp_path: Path) -> None:
    """nexus-cd1k0.6 finding (12): worse than the live-path sibling above --
    this file has ALREADY been claimed (renamed off the live path), so an
    uncaught raise here meant the caller's malformed-marker handling (which
    consumes the claimed file on a None return) never ran, and the claimed
    file was left on disk forever. Must read as malformed, like any other
    corrupt shape."""
    claimed_path = claimed_marker_path(111, tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    claimed_path.write_bytes(b"\xff\xfe{}")
    assert read_claimed_marker(claimed_path) is None


def test_consume_claimed_marker_deletes_it(tmp_path: Path) -> None:
    write_handoff_marker(111, new_session_id="s", claude_pid=1, config_dir=tmp_path)
    claimed_path = claim_handoff_marker(111, tmp_path)
    assert claimed_path is not None
    assert claimed_path.exists()

    consume_claimed_marker(claimed_path)

    assert not claimed_path.exists()


def test_consume_claimed_marker_missing_is_idempotent_noop(tmp_path: Path) -> None:
    consume_claimed_marker(tmp_path / "does-not-exist")  # must not raise


def test_claim_then_fresh_write_to_live_path_survives_untouched(tmp_path: Path) -> None:
    """The exact TOCTOU scenario the claim step exists to close: after
    claiming marker A, a fresh write of marker B to the LIVE path must
    remain completely untouched -- it is a DIFFERENT file from the one
    the claim step already moved aside."""
    write_handoff_marker(
        111, new_session_id="A", claude_pid=1, config_dir=tmp_path, clock=lambda: 1.0,
    )
    claimed_path = claim_handoff_marker(111, tmp_path)
    assert claimed_path is not None

    # A second /clear lands while "processing" is still in flight.
    write_handoff_marker(
        111, new_session_id="B", claude_pid=1, config_dir=tmp_path, clock=lambda: 2.0,
    )

    # A is safely isolated at the claimed path...
    marker_a = read_claimed_marker(claimed_path)
    assert marker_a is not None
    assert marker_a.new_session_id == "A"

    # ...and B is untouched at the live path, ready for its own claim.
    marker_b = read_handoff_marker(111, tmp_path)
    assert marker_b is not None
    assert marker_b.new_session_id == "B"

    # Consuming the claimed A does not touch the live B.
    consume_claimed_marker(claimed_path)
    assert read_handoff_marker(111, tmp_path) is not None
    assert read_handoff_marker(111, tmp_path).new_session_id == "B"


# ── write_handoff_marker_if_absent (fix-round 2: no-clobber reinstate) ─────


def test_write_if_absent_succeeds_when_live_path_is_empty(tmp_path: Path) -> None:
    result = write_handoff_marker_if_absent(
        111, new_session_id="s", claude_pid=1, config_dir=tmp_path, clock=lambda: 5.0,
    )
    assert result is True
    marker = read_handoff_marker(111, tmp_path)
    assert marker == HandoffMarker(new_session_id="s", claude_pid=1, written_at=5.0)


def test_write_if_absent_returns_false_and_does_not_clobber_existing(
    tmp_path: Path,
) -> None:
    write_handoff_marker(
        111, new_session_id="newer", claude_pid=1, config_dir=tmp_path,
        clock=lambda: 20.0,
    )

    result = write_handoff_marker_if_absent(
        111, new_session_id="stale", claude_pid=1, config_dir=tmp_path,
        clock=lambda: 10.0,
    )

    assert result is False
    # Completely untouched -- still the "newer" marker, not the stale one.
    marker = read_handoff_marker(111, tmp_path)
    assert marker is not None
    assert marker.new_session_id == "newer"
    assert marker.written_at == 20.0


def test_write_if_absent_creates_config_dir(tmp_path: Path) -> None:
    nested = tmp_path / "does" / "not" / "exist"
    result = write_handoff_marker_if_absent(
        111, new_session_id="s", claude_pid=1, config_dir=nested,
    )
    assert result is True
    assert (nested / "t1_handoff.111").exists()


def test_write_if_absent_leaves_no_temp_file_on_success(tmp_path: Path) -> None:
    write_handoff_marker_if_absent(111, new_session_id="s", claude_pid=1, config_dir=tmp_path)
    leftovers = [p for p in tmp_path.iterdir() if p.name != "t1_handoff.111"]
    assert leftovers == []


def test_write_if_absent_leaves_no_temp_file_on_supersede(tmp_path: Path) -> None:
    write_handoff_marker(111, new_session_id="newer", claude_pid=1, config_dir=tmp_path)
    write_handoff_marker_if_absent(111, new_session_id="stale", claude_pid=1, config_dir=tmp_path)
    leftovers = [p for p in tmp_path.iterdir() if p.name != "t1_handoff.111"]
    assert leftovers == []


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the writer asks for 0o600 through os.open's mode argument, which Windows ignores (st_mode reads 0o666 "
    "there); privacy on Windows is the ACL the directory grants, checked by nexus._winsec.owner_only_problem",
)
def test_write_if_absent_mode_0600_on_success(tmp_path: Path) -> None:
    write_handoff_marker_if_absent(111, new_session_id="s", claude_pid=1, config_dir=tmp_path)
    path = handoff_marker_path(111, tmp_path)
    assert (path.stat().st_mode & 0o777) == 0o600


# ── claim over a held CLAIMED file (Windows sharing violation) ─────────────


def _flaky_replace(failures: int):
    """An ``os.replace`` that raises PermissionError *failures* times, then works."""
    calls: list[tuple[str, str]] = []

    def replace(src, dst):
        calls.append((str(src), str(dst)))
        if len(calls) <= failures:
            raise PermissionError(13, "sharing violation", str(dst))
        os.replace(src, dst)

    return replace, calls


def test_claim_retries_a_sharing_violation_on_windows(tmp_path: Path) -> None:
    """A scanner briefly holding the CLAIMED file makes ``os.replace`` raise
    PermissionError on Windows; the claim is retried, not lost."""
    write_handoff_marker(111, new_session_id="fresh", claude_pid=1, config_dir=tmp_path)
    claimed_path = claimed_marker_path(111, tmp_path)
    claimed_path.write_text("leftover-from-a-crashed-tick", encoding="utf-8")
    replace, calls = _flaky_replace(2)
    slept: list[float] = []

    result = claim_handoff_marker(
        111, tmp_path, platform="win32", sleep=slept.append, replace=replace,
    )

    assert result == claimed_path
    assert len(calls) == 3
    assert len(slept) == 2
    marker = read_claimed_marker(claimed_path)
    assert marker is not None and marker.new_session_id == "fresh"
    assert not handoff_marker_path(111, tmp_path).exists()


def test_claim_with_no_live_marker_logs_nothing_on_windows(tmp_path: Path) -> None:
    with structlog.testing.capture_logs() as logs:
        result = claim_handoff_marker(
            999, tmp_path, platform="win32", sleep=lambda _s: None,
        )
    assert result is None
    assert logs == []


def test_claim_blocked_past_the_retries_is_logged_and_keeps_the_live_marker(
    tmp_path: Path,
) -> None:
    """A replace still blocked after the retries is not the silent "no marker"
    case: it is logged naming both paths, returns None, and the live marker is
    left in place for the next tick."""
    write_handoff_marker(111, new_session_id="fresh", claude_pid=1, config_dir=tmp_path)
    live_path = handoff_marker_path(111, tmp_path)
    replace, calls = _flaky_replace(10_000)

    with structlog.testing.capture_logs() as logs:
        result = claim_handoff_marker(
            111, tmp_path, platform="win32", sleep=lambda _s: None, replace=replace,
        )

    assert result is None
    assert live_path.exists()
    assert len(calls) == len(RETRY_DELAYS_S) + 1
    blocked = [e for e in logs if e["event"] == "t1_handoff_claim_blocked"]
    assert len(blocked) == 1
    assert blocked[0]["log_level"] == "warning"
    assert blocked[0]["src"] == str(live_path)
    assert blocked[0]["dst"] == str(claimed_marker_path(111, tmp_path))


def test_claim_blocked_log_names_the_error_class_and_errno_not_the_replace_remedy(
    tmp_path: Path,
) -> None:
    write_handoff_marker(111, new_session_id="fresh", claude_pid=1, config_dir=tmp_path)
    replace, _calls = _flaky_replace(10_000)

    with structlog.testing.capture_logs() as logs:
        claim_handoff_marker(
            111, tmp_path, platform="win32", sleep=lambda _s: None, replace=replace,
        )

    (record,) = [e for e in logs if e["event"] == "t1_handoff_claim_blocked"]
    assert record["error_class"] == "PermissionError"
    assert record["errno"] == 13
    # ReplaceBlockedError's text is an install remedy ("Stop the storage service ..."):
    # wrong advice for a handoff marker, so it never reaches the log.
    assert "storage service" not in repr(record)


def test_claim_blocked_on_posix_is_logged_once_and_returns_none(tmp_path: Path) -> None:
    """A non-ENOENT error on POSIX makes one bare attempt, returns None with the
    live marker kept, and logs once per distinct error, not on every 5 s tick."""
    write_handoff_marker(111, new_session_id="fresh", claude_pid=1, config_dir=tmp_path)
    live_path = handoff_marker_path(111, tmp_path)
    replace, calls = _flaky_replace(10_000)

    with structlog.testing.capture_logs() as logs:
        results = [
            claim_handoff_marker(111, tmp_path, platform="linux", replace=replace)
            for _ in range(3)
        ]

    assert results == [None, None, None]
    assert len(calls) == 3  # POSIX: one bare call each, no retry
    assert live_path.exists()
    blocked = [e for e in logs if e["event"] == "t1_handoff_claim_blocked"]
    assert len(blocked) == 1
    assert blocked[0]["error_class"] == "PermissionError"


def test_claim_blocked_logs_again_after_the_block_clears(tmp_path: Path) -> None:
    write_handoff_marker(111, new_session_id="a", claude_pid=1, config_dir=tmp_path)
    blocked_replace, _ = _flaky_replace(10_000)

    with structlog.testing.capture_logs() as logs:
        assert claim_handoff_marker(111, tmp_path, platform="linux", replace=blocked_replace) is None
        assert claim_handoff_marker(111, tmp_path, platform="linux") is not None  # clears
        write_handoff_marker(111, new_session_id="b", claude_pid=1, config_dir=tmp_path)
        assert claim_handoff_marker(111, tmp_path, platform="linux", replace=blocked_replace) is None

    assert len([e for e in logs if e["event"] == "t1_handoff_claim_blocked"]) == 2


def test_claim_picks_up_a_claimed_file_left_when_the_read_failed(tmp_path: Path) -> None:
    """No live marker but an unconsumed CLAIMED file (a tick that could not read
    it kept it): the next claim hands it back, so the handoff is retried."""
    write_handoff_marker(111, new_session_id="kept", claude_pid=1, config_dir=tmp_path)
    first = claim_handoff_marker(111, tmp_path)
    assert first is not None

    second = claim_handoff_marker(111, tmp_path)

    assert second == first
    marker = read_claimed_marker(second)
    assert marker is not None and marker.new_session_id == "kept"


def test_a_newer_live_marker_replaces_the_kept_claimed_file(tmp_path: Path) -> None:
    write_handoff_marker(111, new_session_id="old", claude_pid=1, config_dir=tmp_path)
    claimed = claim_handoff_marker(111, tmp_path)
    write_handoff_marker(111, new_session_id="newer", claude_pid=1, config_dir=tmp_path)

    again = claim_handoff_marker(111, tmp_path)

    assert again == claimed
    marker = read_claimed_marker(again)
    assert marker is not None and marker.new_session_id == "newer"


# ── reading a CLAIMED file: an OSError is not malformed content ────────────


def _flaky_read(failures: int, text: str):
    calls: list[Path] = []

    def read(path: Path) -> str:
        calls.append(path)
        if len(calls) <= failures:
            raise PermissionError(13, "sharing violation", str(path))
        return text

    return read, calls


_GOOD = '{"new_session_id": "s", "claude_pid": 1, "written_at": 5.0}'


def test_read_retrying_survives_a_brief_sharing_violation(tmp_path: Path) -> None:
    claimed_path = claimed_marker_path(111, tmp_path)
    read, calls = _flaky_read(2, _GOOD)
    slept: list[float] = []

    marker = read_claimed_marker_retrying(claimed_path, sleep=slept.append, read_text=read)

    assert marker == HandoffMarker(new_session_id="s", claude_pid=1, written_at=5.0)
    assert len(calls) == 3 and len(slept) == 2


def test_read_retrying_raises_oserror_and_never_deletes_the_file(tmp_path: Path) -> None:
    """A read that stays blocked is not "malformed": it raises (never None), and
    the claimed file is still on disk for the next tick."""
    write_handoff_marker(111, new_session_id="s", claude_pid=1, config_dir=tmp_path)
    claimed_path = claim_handoff_marker(111, tmp_path)
    read, calls = _flaky_read(10_000, _GOOD)

    with structlog.testing.capture_logs() as logs:
        with pytest.raises(PermissionError):
            read_claimed_marker_retrying(claimed_path, sleep=lambda _s: None, read_text=read)
        with pytest.raises(PermissionError):
            read_claimed_marker_retrying(claimed_path, sleep=lambda _s: None, read_text=read)

    assert claimed_path.exists()
    assert len(calls) > 2
    unreadable = [e for e in logs if e["event"] == "t1_handoff_claimed_unreadable"]
    assert len(unreadable) == 1  # once per distinct error, not per tick
    assert unreadable[0]["error_class"] == "PermissionError"


def test_read_retrying_still_reads_malformed_content_as_none(tmp_path: Path) -> None:
    claimed_path = claimed_marker_path(111, tmp_path)
    read, _ = _flaky_read(0, "not json {{")
    assert read_claimed_marker_retrying(claimed_path, read_text=read) is None


# ── writing the marker: bounded retry, no temp file left behind ────────────


def _tmp_leftovers(tmp_path: Path) -> list[str]:
    return [p.name for p in tmp_path.iterdir() if p.name != "t1_handoff.111"]


def test_write_retries_a_sharing_violation_on_windows(tmp_path: Path) -> None:
    replace, calls = _flaky_replace(2)

    write_handoff_marker(
        111, new_session_id="s", claude_pid=1, config_dir=tmp_path,
        platform="win32", sleep=lambda _s: None, replace=replace,
    )

    assert len(calls) == 3
    marker = read_handoff_marker(111, tmp_path)
    assert marker is not None and marker.new_session_id == "s"
    assert _tmp_leftovers(tmp_path) == []


def test_write_blocked_past_the_retries_raises_and_removes_its_temp_file(
    tmp_path: Path,
) -> None:
    replace, calls = _flaky_replace(10_000)

    with pytest.raises(ReplaceBlockedError):
        write_handoff_marker(
            111, new_session_id="s", claude_pid=1, config_dir=tmp_path,
            platform="win32", sleep=lambda _s: None, replace=replace,
        )

    assert len(calls) == len(RETRY_DELAYS_S) + 1
    assert not handoff_marker_path(111, tmp_path).exists()
    assert _tmp_leftovers(tmp_path) == []


# ── markers whose MCP server has exited (nexus-fban1) ───────────────────────

_DAY = 24 * 3600.0


def _aged_marker(config_dir: Path, name: str, *, age_s: float, now: float) -> Path:
    path = config_dir / name
    path.write_text('{"new_session_id": "s", "claude_pid": 1, "written_at": 0}', encoding="utf-8")
    os.utime(path, (now - age_s, now - age_s))
    return path


def test_pruning_removes_only_markers_older_than_a_day_whose_mcp_server_has_exited(tmp_path: Path) -> None:
    now = 1_000_000.0
    old_dead = _aged_marker(tmp_path, "t1_handoff.111", age_s=_DAY + 60, now=now)
    old_dead_claimed = _aged_marker(tmp_path, "t1_handoff.claimed.222", age_s=_DAY + 60, now=now)
    young_dead = _aged_marker(tmp_path, "t1_handoff.333", age_s=_DAY - 60, now=now)
    old_alive = _aged_marker(tmp_path, "t1_handoff.444", age_s=10 * _DAY, now=now)
    not_a_pid = _aged_marker(tmp_path, "t1_handoff.555.9.abc.tmp", age_s=10 * _DAY, now=now)
    other = _aged_marker(tmp_path, "t1_addr.666", age_s=10 * _DAY, now=now)

    removed = t1_handoff.prune_dead_handoff_markers(tmp_path, now=now, alive=lambda pid: pid == 444)

    assert sorted(removed) == ["t1_handoff.111", "t1_handoff.claimed.222"]
    assert not old_dead.exists() and not old_dead_claimed.exists()
    assert young_dead.exists() and old_alive.exists() and not_a_pid.exists() and other.exists()


def test_pruning_asks_the_shared_pid_probe_by_default(tmp_path: Path) -> None:
    now = 1_000_000.0
    mine = _aged_marker(tmp_path, f"t1_handoff.{os.getpid()}", age_s=2 * _DAY, now=now)
    gone = _aged_marker(tmp_path, "t1_handoff.90000001", age_s=2 * _DAY, now=now)   # past every platform's pid maximum

    t1_handoff.prune_dead_handoff_markers(tmp_path, now=now)

    assert mine.exists() and not gone.exists()


def test_pruning_goes_on_past_a_marker_that_cannot_be_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A marker held open on Windows: the rest still go, and SessionStart sees no error."""
    import time

    now = time.time()
    stuck = _aged_marker(tmp_path, "t1_handoff.90000001", age_s=2 * _DAY, now=now)
    other = _aged_marker(tmp_path, "t1_handoff.90000002", age_s=2 * _DAY, now=now)
    real = Path.unlink

    def unlink(self: Path, *a: Any, **k: Any) -> None:
        if self.name == stuck.name:
            raise PermissionError("held open")
        real(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", unlink)

    assert t1_handoff.prune_dead_handoff_markers(tmp_path, now=now, alive=lambda pid: False) == [other.name]
    assert stuck.exists() and not other.exists()


def test_the_session_start_handoff_write_prunes_the_dead_markers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from nexus.hooks import _write_t1_handoff_markers

    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr("nexus.session.find_immediate_claude_pid", lambda *a, **k: 4242)
    monkeypatch.setattr("nexus.session.find_mcp_sibling_pids", lambda pid: [os.getpid()])
    gone = _aged_marker(tmp_path, "t1_handoff.90000001", age_s=2 * _DAY, now=time.time())

    _write_t1_handoff_markers("new-sess-id")

    assert not gone.exists()
    assert read_handoff_marker(os.getpid(), tmp_path).new_session_id == "new-sess-id"
