# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release-PR carry, shadow mode (scripts/release_pr_carry.py shadow, nexus-zzbtl.12; report only, owner: release).

While the switch NX_RELEASE_PR_CARRY is off, ci.yml records what the carry would do. The record is one flat JSON line per
release-PR run, counted later; nothing reads it and a failure in it is a note.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from _release_pr_carry_fixture import B0, BASE, HEAD, World, _wire_cli_evidence, carry, full_run


# --- shadow mode: what the carry would do while its switch is off ------------------------------------------

def _shadow(tmp_path: Path, *extra: str) -> tuple[int, dict | None, str]:
    rec, summary = tmp_path / "shadow.json", tmp_path / "summary.md"
    rc = carry.main(["shadow", "--repo", str(tmp_path), "--event", "pull_request", "--action", "synchronize", "--base-ref", "main",
                     "--tested-base", BASE, "--head", HEAD, "--before", B0, "--json", str(rec), "--summary", str(summary), *extra])
    return rc, (json.loads(rec.read_text()) if rec.exists() else None), (summary.read_text() if summary.exists() else "")


def test_shadow_records_would_carry_on_evidence_that_carries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}))
    rc, rec, summary = _shadow(tmp_path)
    assert rc == 0 and rec is not None
    assert rec["would_carry"] is True and len(rec["carried"]) == 16 and rec["rerun"] == [] and rec["error"] == ""
    assert rec["head"] == HEAD and rec["before"] == B0 and rec["switch"] == "off" and rec["reason"].startswith("carry from ")
    assert "would carry" in summary and "shadow" in summary.lower()
    assert list(tmp_path.glob("*")) and not (tmp_path / "out").exists(), "no GITHUB_OUTPUT: nothing a job could read"


def test_shadow_records_would_run_everything_with_the_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md", "src/nexus/a.py"]}))
    rc, rec, summary = _shadow(tmp_path)
    assert rc == 0 and rec["would_carry"] is False and rec["carried"] == []
    assert "outside the changelog allowlist" in rec["reason"] and "would run everything" in summary


def test_shadow_ignores_the_switch_and_does_not_need_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The record is the answer the carry would give: it computes with the switch forced on, whatever ci.yml passes."""
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}))
    _, rec, _ = _shadow(tmp_path, "--workflow", "ci.yml")
    assert rec["would_carry"] is True


def test_a_shadow_that_fails_is_a_note_never_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _wire_cli_evidence(monkeypatch, World({}, {}))

    def boom(*a, **k):
        raise RuntimeError("the evidence reader blew up")
    monkeypatch.setattr(carry, "_decide_from_cli", boom)
    rc, rec, summary = _shadow(tmp_path)
    assert rc == 0 and rec["would_carry"] is False and "RuntimeError" in rec["error"]
    assert "failed" in summary and "recorded nothing" in summary


def test_a_shadow_with_no_token_records_a_full_run_not_a_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    rc, rec, _ = _shadow(tmp_path)
    assert rc == 0 and rec["would_carry"] is False


def test_a_shadow_that_cannot_write_its_files_exits_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}))
    missing = tmp_path / "no-such-dir" / "x.json"
    rc = carry.main(["shadow", "--repo", str(tmp_path), "--event", "pull_request", "--head", HEAD, "--before", B0,
                     "--tested-base", BASE, "--json", str(missing), "--summary", str(missing)])
    assert rc == 0 and "could not write" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["shadow"], ["shadow", "--bogus"], ["shadow", "--event"]])
def test_a_shadow_with_bad_arguments_exits_zero(argv: list[str]):
    assert carry.main(argv) == 0


def test_a_shadow_record_is_one_flat_line_whatever_a_path_holds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md", "x\n::error::bad"]}))
    rc, rec, summary = _shadow(tmp_path)
    assert len((tmp_path / "shadow.json").read_text().splitlines()) == 1
    assert not any(line.startswith("::") for line in summary.splitlines())


def test_a_shadow_record_names_the_run_and_attempt_that_wrote_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The record joins to a run: ``GET /actions/runs/{run_id}`` and the head's check runs say whether a would-carry run failed later."""
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}))
    monkeypatch.setenv("GITHUB_RUN_ID", "4242")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    _, rec, _ = _shadow(tmp_path)
    assert rec["run_id"] == "4242" and rec["run_attempt"] == "2"


def test_a_shadow_record_outside_actions_has_empty_run_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _wire_cli_evidence(monkeypatch, World({B0: full_run()}, {(B0, HEAD): ["CHANGELOG.md"]}))
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.delenv("GITHUB_RUN_ATTEMPT", raising=False)
    _, rec, _ = _shadow(tmp_path)
    assert rec["run_id"] == "" and rec["run_attempt"] == ""
