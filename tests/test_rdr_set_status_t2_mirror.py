# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx rdr set-status`` leaves the file and the T2 ``<repo>_rdr`` record in agreement.

The record used to carry only ``status`` and the flip's own date/reason. RDR-189
(deferred, 2026-11-05) and RDR-226 (abandoned, 2026-10-09) sat stale for weeks:
the record kept its old status and none of the deferral or close fields the
file held. The flip now copies the file's lifecycle keys onto the record, keeps
every other line, and a re-run completes a mirror that fell behind.

Pure text tests run without a substrate. The CLI tests use the real T2 path
(``T2Database`` under the default T2 client factory), not a mock.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from click.testing import CliRunner

import nexus.commands.rdr as rdr_mod
from nexus.commands._rdr_t2_mirror import content_drift, file_mirror_fields, mirror_content
from nexus.commands.rdr import _yaml_scalar, rdr
from nexus.db.t2 import T2Database

# --------------------------------------------------------------------------- text


def test_mirror_replaces_present_keys_and_keeps_every_other_line():
    content = (
        "status: accepted\naccepted_date: 2026-10-24\nid: RDR-189\n"
        "title: \"Target layer\"\nSAM ADOPTED D1=(a)\n\nrelated_issues: [a, b]\n"
    )
    got = mirror_content(content, "deferred", {"deferred_date": "2026-11-05", "deferred_reason": '"P2 needs a family"'})
    lines = got.splitlines()
    assert lines[0] == "status: deferred"
    assert "deferred_date: 2026-11-05" in lines and 'deferred_reason: "P2 needs a family"' in lines
    for kept in ("accepted_date: 2026-10-24", "id: RDR-189", 'title: "Target layer"', "SAM ADOPTED D1=(a)", "", "related_issues: [a, b]"):
        assert kept in lines, kept


def test_mirror_replaces_a_multiline_value_whole():
    content = "status: accepted\nclose_reason: >\n  an old\n  wrapped reason\nid: 1\n"
    got = mirror_content(content, "closed", {"close_reason": '"new"'})
    assert got == 'status: closed\nclose_reason: "new"\nid: 1\n'


def test_mirror_never_touches_indented_lines_under_another_key():
    """An indented ``closed_date:`` inside a block scalar is prose, not the key."""
    content = "status: accepted\nsummary: |\n  closed_date: x\n  more prose\nid: 1\n"
    got = mirror_content(content, "closed", {"closed_date": "2026-12-01"})
    lines = got.splitlines()
    assert "summary: |" in lines and "  closed_date: x" in lines and "  more prose" in lines
    assert "closed_date: 2026-12-01" in lines


def test_mirror_replaces_a_block_list_value_whole():
    got = mirror_content("status: accepted\nsuperseded_by:\n- 12\n- 13\nid: 1\n", "superseded", {"superseded_by": "RDR-99"})
    assert got == "status: superseded\nsuperseded_by: RDR-99\nid: 1\n"


def test_mirror_updates_the_closed_alias_instead_of_adding_closed_date():
    """nexus_rdr/226 carries ``closed:`` and no ``closed_date:``."""
    got = mirror_content("status: abandoned\nclosed: 2026-10-09\nid: 226\n", "abandoned", {"closed_date": "2026-12-01"})
    assert got == "status: abandoned\nclosed: 2026-12-01\nid: 226\n"


def test_a_record_with_both_closed_keys_gets_the_closed_date_one():
    got = mirror_content("status: closed\nclosed: a\nclosed_date: b\n", "closed", {"closed_date": "2026-12-01"})
    assert got == "status: closed\nclosed: a\nclosed_date: 2026-12-01\n"


def test_drift_reads_the_closed_alias():
    assert content_drift("status: closed\nclosed: 2026-12-01\n", "closed", {"closed_date": "2026-12-01"}) == []
    assert content_drift("status: closed\nclosed: 2026-10-09\n", "closed", {"closed_date": "2026-12-01"}) == ["closed_date"]


def test_mirror_prepends_status_when_the_record_has_none():
    got = mirror_content("STATUS: Accepted (prose)\nid: 5\n", "closed", {"closed_date": "2026-12-01"})
    assert got.splitlines()[:2] == ["status: closed", "closed_date: 2026-12-01"]
    assert "id: 5" in got


def test_file_fields_skip_blank_values_and_render_strings():
    meta = {"closed_date": date(2026, 12, 1), "close_reason": "Sam's decision: stop", "superseded_by": "", "deferred_date": None}
    got = file_mirror_fields(meta, _yaml_scalar)
    assert got == {"closed_date": "2026-12-01", "close_reason": _yaml_scalar("Sam's decision: stop")}


def test_drift_names_the_keys_that_disagree():
    content = "status: accepted\ndeferred_date: 2026-11-01\nid: 1\n"
    fields = {"deferred_date": "2026-11-05", "deferred_reason": '"x"'}
    assert content_drift(content, "deferred", fields) == ["status", "deferred_date", "deferred_reason"]
    agreed = mirror_content(content, "deferred", fields)
    assert content_drift(agreed, "deferred", fields) == []


# ----------------------------------------------------------------------- real T2


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch):
    """A tmp repo root with docs/rdr and a real T2Database behind the default client."""
    rdr_dir = tmp_path / "docs" / "rdr"
    rdr_dir.mkdir(parents=True)
    db_path = tmp_path / "t2.db"
    monkeypatch.setattr("nexus.commands._helpers.default_db_path", lambda: db_path)
    db = T2Database(db_path)
    yield {"root": tmp_path, "rdr_dir": rdr_dir, "db": db, "project": f"{tmp_path.name}_rdr"}
    db.close()


def _write_file(rdr_dir: Path, num: int, status: str, extra: str = "") -> Path:
    p = rdr_dir / f"rdr-{num:03d}-x.md"
    p.write_text(
        f'---\ntitle: "RDR-{num:03d} X"\nid: RDR-{num:03d}\ntype: Architecture\nstatus: {status}\n'
        f"priority: high\ncreated: 2026-06-22\n{extra}---\n\n## Problem Statement\n\nText.\n",
        encoding="utf-8",
    )
    return p


def _set(repo, *args: str):
    return CliRunner().invoke(rdr, ["set-status", *args, "--root", str(repo["root"])])


@pytest.mark.t2_tenant
def test_flip_copies_the_files_deferral_and_reason_onto_the_record(repo):
    extra = 'accepted_date: 2026-10-24\ndeferred_date: 2026-11-05\ndeferred_reason: "P2 needs a family"\n'
    _write_file(repo["rdr_dir"], 189, "accepted", extra)
    repo["db"].put(project=repo["project"], title="189",
                   content="status: accepted\naccepted_date: 2026-10-24\nid: RDR-189\nbody line kept\n", ttl=None)

    res = _set(repo, "189", "deferred")
    assert res.exit_code == 0, res.output

    got = repo["db"].get(project=repo["project"], title="189")["content"].splitlines()
    assert got[0] == "status: deferred"
    assert "deferred_date: 2026-11-05" in got
    assert 'deferred_reason: P2 needs a family' in got
    assert "accepted_date: 2026-10-24" in got and "body line kept" in got


@pytest.mark.t2_tenant
def test_close_and_supersede_fields_reach_the_record(repo):
    _write_file(repo["rdr_dir"], 7, "accepted", "accepted_date: 2026-06-23\n")
    repo["db"].put(project=repo["project"], title="7", content="status: accepted\nid: 7\n", ttl=None)
    res = _set(repo, "7", "closed", "--date", "2026-12-01")
    assert res.exit_code == 0, res.output
    got = repo["db"].get(project=repo["project"], title="7")["content"]
    assert "status: closed" in got and "closed_date: 2026-12-01" in got and "accepted_date: 2026-06-23" in got


@pytest.mark.t2_tenant
def test_rerun_completes_field_drift_when_the_status_already_agrees(repo):
    """The status was mirrored (by hand or an earlier run) but the deferral
    fields were not: the re-run used to say no-op and leave the record behind."""
    _write_file(repo["rdr_dir"], 189, "deferred", 'deferred_date: 2026-11-05\ndeferred_reason: "why"\n')
    repo["db"].put(project=repo["project"], title="189", content="status: deferred\nid: RDR-189\n", ttl=None)
    res = _set(repo, "189", "deferred")
    assert res.exit_code == 0, res.output
    assert "no-op" not in res.output.lower(), res.output
    got = repo["db"].get(project=repo["project"], title="189")["content"]
    assert "deferred_date: 2026-11-05" in got and 'deferred_reason: why' in got
    # And once they agree, the next run is a no-op that writes nothing.
    again = _set(repo, "189", "deferred")
    assert "no-op" in again.output.lower(), again.output


# ------------------------------------------------------------- T2 write failure


class _DownT2:
    """T2 whose reads work and whose write fails: the file write must stand."""

    def __init__(self, entry: dict):
        self.entry = entry

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, project=None, title=None, id=None):
        return self.entry if title == "9" else None

    def put(self, **kw):
        raise ConnectionError("T2 down")


@pytest.mark.t2_tenant
def test_a_failed_t2_write_keeps_the_file_and_warns_with_the_rerun_command(repo, monkeypatch):
    f = _write_file(repo["rdr_dir"], 9, "accepted", "accepted_date: 2026-06-23\n")
    monkeypatch.setattr(rdr_mod, "_t2_client_factory", lambda: _DownT2({"content": "status: accepted\n"}))
    res = CliRunner().invoke(
        rdr, ["set-status", "9", "closed", "--date", "2026-12-01", "--root", str(repo["root"])]
    )
    assert res.exit_code == 0, res.output  # a warning, not a failure: the file flip is done
    assert "status: closed" in f.read_text(encoding="utf-8")
    assert "WARNING" in res.stderr and "T2 status not mirrored" in res.stderr, res.stderr
    assert "nx rdr set-status 9 closed" in res.stderr, res.stderr


# ------------------------------------------------- record absent, file unreadable


@pytest.mark.t2_tenant
def test_no_t2_record_says_to_create_it_and_not_to_re_run(repo):
    _write_file(repo["rdr_dir"], 31, "accepted", "accepted_date: 2026-06-23\n")
    res = CliRunner().invoke(rdr, ["set-status", "31", "closed", "--date", "2026-12-01", "--root", str(repo["root"])])
    assert res.exit_code == 0, res.output
    assert f"no T2 record {repo['project']}/31" in res.stderr, res.stderr
    assert "create it with" in res.stderr and "nx memory put" in res.stderr, res.stderr
    assert "re-run" not in res.stderr, res.stderr


@pytest.mark.t2_tenant
def test_an_unreadable_file_for_the_mirror_does_not_fail_the_flip(repo, monkeypatch):
    f = _write_file(repo["rdr_dir"], 32, "accepted", "accepted_date: 2026-06-23\n")
    repo["db"].put(project=repo["project"], title="32", content="status: accepted\nid: 32\n", ttl=None)

    def boom(meta, render):
        raise OSError("disk went away")

    monkeypatch.setattr(rdr_mod, "file_mirror_fields", boom)
    res = CliRunner().invoke(rdr, ["set-status", "32", "closed", "--date", "2026-12-01", "--root", str(repo["root"])])
    assert res.exit_code == 0, res.output
    assert "status: closed" in f.read_text(encoding="utf-8")
    assert "lifecycle fields" in res.stderr and "disk went away" in res.stderr, res.stderr
    # The status still reaches the record.
    assert "status: closed" in repo["db"].get(project=repo["project"], title="32")["content"]
