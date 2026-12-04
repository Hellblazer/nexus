# SPDX-License-Identifier: AGPL-3.0-or-later
"""The merge pass's written claims (nexus-bivz3.24, review round 1): what the docs and labels say about the window,
the chunk guard and what stays behind the alias must match what the code does. Each assertion fails if its fix is
reverted."""
from __future__ import annotations

import re

from click.testing import CliRunner

from nexus.cli import main
from nexus.commands.catalog_cmds import note_uri_repair as cmd


def test_no_page_calls_the_window_one_request_long_unconditionally():
    assert "It is one request long" not in cmd._WINDOW_NOTE


def test_every_page_says_the_twin_is_merged_last_and_who_finishes_an_interrupted_run():
    assert "merged last" in cmd._WINDOW_NOTE and "repair-note-uris --apply" in cmd._WINDOW_NOTE


def test_help_says_the_same():
    out = CliRunner().invoke(main, ["catalog", "repair-note-uris", "--help"]).stdout
    flat = re.sub(r"\s+", " ", out)
    assert "one-request window" not in flat
    assert "merged last" in flat and "repair-note-uris --apply" in flat
