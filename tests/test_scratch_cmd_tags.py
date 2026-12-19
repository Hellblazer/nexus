# SPDX-License-Identifier: AGPL-3.0-or-later
"""nx scratch search --tags / get ID... (nexus-k5dzn). The store is a stand-in, so no test tenant is minted
(tests/test_scratch_cmd.py carries the t2_tenant module mark)."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from nexus.cli import main


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


# ── nexus-k5dzn: search --tags, get several ids ──────────────────────────────

def test_scratch_search_tags_option_reaches_the_store(runner: CliRunner) -> None:
    fake_store = MagicMock()
    fake_store.search.return_value = [{"id": "abc12345-x", "tags": "map", "content": "tagged row"}]
    with patch("nexus.commands.scratch._t1", return_value=fake_store):
        result = runner.invoke(main, ["scratch", "search", "--tags", "map,x", "row"])

    assert result.exit_code == 0, result.output
    fake_store.search.assert_called_once_with("row", n_results=10, tags="map,x")
    assert "tagged row" in result.output


def test_scratch_search_tags_alone_needs_no_query(runner: CliRunner) -> None:
    fake_store = MagicMock()
    fake_store.search.return_value = []
    with patch("nexus.commands.scratch._t1", return_value=fake_store):
        result = runner.invoke(main, ["scratch", "search", "--tags", "map"])

    assert result.exit_code == 0, result.output
    fake_store.search.assert_called_once_with("", n_results=10, tags="map")


def test_scratch_search_without_query_or_tags_is_a_usage_error(runner: CliRunner) -> None:
    fake_store = MagicMock()
    with patch("nexus.commands.scratch._t1", return_value=fake_store):
        result = runner.invoke(main, ["scratch", "search"])

    assert result.exit_code != 0
    fake_store.search.assert_not_called()


def test_scratch_search_without_tags_sends_no_tags_kwarg(runner: CliRunner) -> None:
    fake_store = MagicMock()
    fake_store.search.return_value = []
    with patch("nexus.commands.scratch._t1", return_value=fake_store):
        runner.invoke(main, ["scratch", "search", "row"])

    fake_store.search.assert_called_once_with("row", n_results=10)


def _two_entry_store() -> MagicMock:
    rows = {"aaaaaaaa-1": "first note", "bbbbbbbb-2": "second note"}
    store = MagicMock()
    store.list_entries.return_value = [{"id": k} for k in rows]
    store.get.side_effect = lambda i: {"id": i, "content": rows[i]}
    return store


def test_scratch_get_one_id_prints_bare_content(runner: CliRunner) -> None:
    with patch("nexus.commands.scratch._t1", return_value=_two_entry_store()):
        result = runner.invoke(main, ["scratch", "get", "aaaaaaaa"])

    assert result.exit_code == 0, result.output
    assert result.output == "first note\n"


def test_scratch_get_several_ids_prints_each_under_its_id(runner: CliRunner) -> None:
    with patch("nexus.commands.scratch._t1", return_value=_two_entry_store()):
        result = runner.invoke(main, ["scratch", "get", "aaaaaaaa", "bbbbbbbb"])

    assert result.exit_code == 0, result.output
    out = result.output
    assert out.index("aaaaaaaa-1") < out.index("first note") < out.index("bbbbbbbb-2") < out.index("second note")


def test_scratch_get_several_ids_with_one_missing_prints_the_rest_then_fails(runner: CliRunner) -> None:
    with patch("nexus.commands.scratch._t1", return_value=_two_entry_store()):
        result = runner.invoke(main, ["scratch", "get", "aaaaaaaa", "zzzzzzzz"])

    assert result.exit_code != 0
    assert "first note" in result.output
    assert "zzzzzzzz" in result.output


def test_scratch_get_several_ids_names_an_ambiguous_prefix_and_trailing_comma_is_ignored(runner: CliRunner) -> None:
    store = MagicMock()
    rows = {"aaaaaaaa-1": "first note", "aaaaaaaa-9": "other note", "bbbbbbbb-2": "second note"}
    store.list_entries.return_value = [{"id": k} for k in rows]
    store.get.side_effect = lambda i: {"id": i, "content": rows[i]}
    with patch("nexus.commands.scratch._t1", return_value=store):
        result = runner.invoke(main, ["scratch", "get", "aaaa", "bbbbbbbb"])
        single = runner.invoke(main, ["scratch", "get", "bbbbbbbb,"])

    assert result.exit_code != 0
    assert "second note" in result.output and "ambiguous" in result.output.lower()
    assert single.exit_code == 0 and single.output == "second note\n"
