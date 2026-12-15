# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-p2m1x.35: what ``EngineBootFloorError`` says, by cause, on each surface. Pure text: no engine, no transport.

The stamp moves (``gate3_latch``) take hours on a large store; the name-key drop move alone takes minutes; a ``restart`` condition is
lifted by one restart and no wait; the library causes are permanent; the rest lift within a minute or two. One cause, one
promise: the message never tells a user to retry when a retry cannot help, and never says hours for a wait of minutes.
"""
from __future__ import annotations

import pytest

from nexus.collection_errors import _BOOT_FLOOR_WAITS, EngineBootFloorError
from nexus.corpus import _SERVICE_RESTART_COMMAND
from nexus.rdr229_completion_health import BOOT_FLOOR_LABEL, check_rdr229_completion
from tests._cli_tree import missing_commands


def _flat(text: str) -> str:
    return " ".join(text.split())


_CLI_VERB = "running the command again works"
_MCP_VERB = "calling this tool again works"


def test_each_surface_names_its_own_verb_and_never_the_others() -> None:
    cli = _flat(str(EngineBootFloorError(("name_key_drop_move",))))
    mcp = _flat(str(EngineBootFloorError(("name_key_drop_move",), surface="mcp")))
    assert _CLI_VERB in cli and "calling this tool" not in cli
    assert _MCP_VERB in mcp and "running the command" not in mcp
    assert cli.replace(_CLI_VERB, "X") == mcp.replace(_MCP_VERB, "X"), "the two differ in the verb alone"
    cli = _flat(str(EngineBootFloorError(("gate3_latch",))))
    mcp = _flat(str(EngineBootFloorError(("gate3_latch",), surface="mcp")))
    assert "Running the command again will not get through sooner" in cli and "Calling this tool" not in cli
    assert "Calling this tool again will not get through sooner" in mcp and "Running the command" not in mcp
    assert cli.replace("Running the command", "X") == mcp.replace("Calling this tool", "X"), "the two differ in the verb alone"


@pytest.mark.parametrize("missing", [("gate3_latch",), ("gate3_latch", "name_key_drop_move")])
def test_a_floor_that_waits_on_the_stamp_moves_says_hours_not_a_minute(missing) -> None:
    """nexus-p2m1x.35: the stamp moves run at 100 chunks and a 20 s pause, about 12 hours for 215,000 chunks. 'Again in a minute or
    two' sent the user to retry a command that cannot succeed for hours. Only the stamp window (``gate3_latch``) is hours."""
    for surface in ("cli", "mcp"):
        text = _flat(str(EngineBootFloorError(missing, surface=surface)))
        assert "minute or two" not in text, text
        assert "hours" in text and "large store" in text, text
        assert "18,000 chunks an hour" in text, "a scale the reader can multiply by their own store"
        # nexus-880-upgrade-floor-wait: a local engine started by 8.8.0 runs the moves without the pause, so the text says both paces.
        assert "local engine started by conexus 8.8.0 or later" in text and "without a pause between chunks" in text, text
        assert "minutes, up to the better part of an hour on a large store" in text, text
        assert "managed or throttled engine takes hours" in text, text
        assert "on its own" in text and "nothing needs doing" in text, "the engine does this unattended"
        assert "restart" not in text.lower(), "no restart is asked for"
        assert "Memory, plans and tuples keep working" in text, text
        assert "nx daemon service status" in text and "nx doctor" in text, "both answer in seconds while the collection routes are closed"
        assert "Waiting does not lift this" not in text, "this wait does lift: it is not the permanent kind"


def test_the_name_key_drop_move_alone_is_a_few_minutes_not_hours() -> None:
    """nexus-p2m1x.35 (critic S1): the drop move runs over the small ``catalog_collections`` and only waits for an index build in progress."""
    cli = _flat(str(EngineBootFloorError(("name_key_drop_move",))))
    mcp = _flat(str(EngineBootFloorError(("name_key_drop_move",), surface="mcp")))
    assert "hours" not in cli and "hours" not in mcp, cli
    assert "usually finishes in a few minutes" in cli and "longer while an index build is in progress" in cli, cli
    assert "on its own" in cli and _CLI_VERB in cli and _MCP_VERB in mcp, cli
    assert "nothing needs doing" not in cli and "Run the command again" not in cli, "no retry-now advice beside a wait that is not over"
    assert "Waiting does not lift this" not in cli and "restart" not in cli.lower(), cli


@pytest.mark.parametrize("missing", [("restart",), ("restart", "gate3_latch"), ("gate3_latch", "restart", "name_key_drop_move")])
def test_a_floor_that_needs_a_restart_says_how_and_does_not_promise_waiting_lifts_it(missing) -> None:
    """nexus-p2m1x.35 (critic S2): a wait does not apply a restart. The message names the one restart and the command for it."""
    for surface in ("cli", "mcp"):
        text = _flat(str(EngineBootFloorError(missing, surface=surface)))
        assert "one restart" in text and _SERVICE_RESTART_COMMAND in text, text
        assert "Waiting does not lift" in text, text
        assert "will not get through sooner" not in text and "minute or two" not in text, "no retry advice: a retry meets the same floor"
        assert "Memory, plans and tuples keep working" in text, text
        assert ("18,000 chunks an hour" in text) == ("gate3_latch" in missing), "the id moves' scale only where they are still to run"
        assert "nothing needs doing" not in text, "a restart is something to do"


@pytest.mark.parametrize("missing", [("p35b_list_missing",), ("p35c_readers_absent",), ("p35b_list_missing", "p35c_readers_absent")])
def test_an_engine_build_floor_says_the_engine_needs_upgrading_and_retrying_will_not_help(missing) -> None:
    """nexus-p2m1x.35: the table says to upgrade the engine for these; 'run the command again in a minute or two' beside it was false."""
    for surface in ("cli", "mcp"):
        text = _flat(str(EngineBootFloorError(missing, surface=surface)))
        assert "needs upgrading" in text and "`nx upgrade`" in text and "Waiting does not lift this" in text, text
        assert "minute or two" not in text and "Run the command" not in text and "Call this tool" not in text, text
        assert "nothing needs doing" not in text, "an upgrade is something to do"
        assert "Memory, plans and tuples keep working" in text, text
        assert missing_commands(text) == [], "the command named exists"


def test_readiness_unreadable_is_a_short_wait_that_does_not_promise_nothing_needs_doing() -> None:
    """nexus-p2m1x.35: the cause includes a failed read of the engine's migration state, which a wait does not mend."""
    cli = _flat(str(EngineBootFloorError(("readiness_unreadable",))))
    mcp = _flat(str(EngineBootFloorError(("readiness_unreadable",), surface="mcp")))
    for text in (cli, mcp):
        assert "usually lifts within a minute" in text and "If it does not" in text and "engine log" in text and "`nx doctor`" in text, text
        assert "nothing needs doing" not in text and "hours" not in text, text
    assert "Run the command again" in cli and "Call this tool again" in mcp, "a retry is the right move once the minute is up"


@pytest.mark.parametrize("missing", [(), ("mystery_condition",)])
def test_the_other_floors_keep_their_short_wait_wording(missing) -> None:
    cli = _flat(str(EngineBootFloorError(missing)))
    mcp = _flat(str(EngineBootFloorError(missing, surface="mcp")))
    assert "nothing needs doing" not in cli, "nothing is known of an unnamed cause"
    assert "Run the command again in a minute or two" in cli and "hours" not in cli, cli
    assert "Call this tool again in a minute or two" in mcp and "hours" not in mcp, mcp


# ── nx doctor's floor row: the same words, one table ────────────────────────────────────────────────────────────────

def _floor_row(*missing: str) -> str:
    rows = {r.label: r for r in check_rdr229_completion({"boot_floor": {"held": False, "missing": list(missing)}})}
    return _flat(rows[BOOT_FLOOR_LABEL].detail)


def test_the_doctor_floor_row_and_the_error_share_one_table_of_what_each_condition_waits_for() -> None:
    """nexus-p2m1x.35 (critic S3): the row used to print the engine's raw condition names beside an error that spells them out."""
    for condition, words in _BOOT_FLOOR_WAITS.items():
        if condition in ("pg_background", "data_move_libraries"):
            continue  # the doctor's two library rows say it their own way, with a fix
        assert words in _floor_row(condition), condition
        assert words in _flat(str(EngineBootFloorError((condition,)))), condition
    assert "gate3_latch" not in _floor_row("gate3_latch", "name_key_drop_move"), "no raw condition name where the table has words"
    assert "mystery_condition" in _floor_row("mystery_condition"), "a condition the table lacks is named as the engine sent it"
    assert "its migration state is read" in _floor_row(), "no condition named: the row still says what is pending"


def test_the_doctor_floor_row_says_how_long_by_cause() -> None:
    hours = _floor_row("gate3_latch", "name_key_drop_move")
    assert "hours" in hours and "large store" in hours and "18,000 chunks an hour" in hours and "nothing needs doing" in hours, hours
    assert "Run the command" not in hours and "Call this tool" not in hours and "will not get through sooner" not in hours, "a doctor run has no command to repeat"
    few = _floor_row("name_key_drop_move")
    assert "usually finishes in a few minutes" in few and "index build is in progress" in few and "hours" not in few, few
    short = _floor_row("readiness_unreadable")
    assert "usually lifts within a minute" in short and "hours" not in short and "Run the command" not in short, short
    build = _floor_row("p35b_list_missing")
    assert "needs upgrading" in build and "`nx upgrade`" in build and "minute or two" not in build, build


def test_the_doctor_floor_row_names_the_restart_when_one_is_needed() -> None:

    for missing in (("restart",), ("restart", "gate3_latch")):
        row = _floor_row(*missing)
        assert "one restart" in row and _SERVICE_RESTART_COMMAND in row and "Waiting does not lift" in row, row
        assert "nothing needs doing" not in row, row
