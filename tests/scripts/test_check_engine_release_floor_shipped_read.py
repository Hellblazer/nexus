# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``--client-precondition ... --release vX.Y.Z``: the additive test reads this release's tagged ``## Shipped``
entries (nexus-zzbtl.22).

The client release's Step 4b moves the release's wire-ledger entries from ``## Unshipped`` to ``## Shipped``,
tagged ``shipped in `vX.Y.Z```, in the release commit. Run in that tree, the check used to read an empty
``## Unshipped``, judge nothing and exit 0. Every test here runs the real ledger parser on a temp file.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

import check_engine_release_floor as gate

_RELEASE = "v9.9.9"
_OTHER = "v9.9.8"
_SHA_A = "a" * 40
_SHA_B = "b" * 40
_SHA_C = "c" * 40
_UNSHIPPED_ADDITIVE = (
    f"- `{_SHA_C}` -- bead nexus-unsh -- engine tag `engine-service-v9.9.9` -- [additive] still waiting\n"
)


def _shipped(sha: str, bead: str, release: str, token: str) -> str:
    return (
        f"- `{sha}` -- bead {bead} -- shipped in `{release}` -- engine half engine-service-v9.9.9 "
        f"(tagged 2026-12-16 on abc123) -- {token} the wire note\n"
    )


def _ledger(tmp_path, *, unshipped: str = "(none)\n", shipped: str = ""):
    path = tmp_path / "wire-contract-pending.md"
    path.write_text(f"## Unshipped\n\n{unshipped}\n## Shipped\n\n{shipped}", encoding="utf-8")
    return path


def _run(path, release=_RELEASE) -> int:
    with patch.object(gate._wire_ledger, "DEFAULT_LEDGER_PATH", path):
        return gate.check_client_lag_ledger(release=release)


def test_a_non_additive_shipped_entry_for_this_release_refuses(tmp_path, capsys) -> None:
    path = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bad", _RELEASE, "[not-additive]"))
    assert _run(path) == 1
    err = capsys.readouterr().err
    assert "nexus-bad" in err and _RELEASE in err and "BLOCKED" in err


def test_a_shipped_entry_with_no_token_refuses(tmp_path) -> None:
    path = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bare", _RELEASE, "the engine must wait"))
    assert _run(path) == 1


def test_all_additive_shipped_entries_for_this_release_pass_and_the_count_is_named(tmp_path, capsys) -> None:
    shipped = _shipped(_SHA_A, "nexus-one", _RELEASE, "[additive]") + _shipped(_SHA_B, "nexus-two", _RELEASE, "[additive]")
    path = _ledger(tmp_path, shipped=shipped)
    assert _run(path) == 0
    assert "2 entries examined" in capsys.readouterr().out


def test_two_bullets_of_one_sha_are_both_judged(tmp_path, capsys) -> None:
    """The shipped section is multi-bullet by design (one bullet per route of one commit); the parser's per-sha dict
    would let the second bullet shadow the first."""
    shipped = _shipped(_SHA_A, "nexus-bad", _RELEASE, "[not-additive]") + _shipped(_SHA_A, "nexus-bad", _RELEASE, "[additive]")
    path = _ledger(tmp_path, shipped=shipped)
    assert _run(path) == 1
    assert "nexus-bad" in capsys.readouterr().err
    path = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-ok", _RELEASE, "[additive]") * 2)
    assert _run(path) == 0
    assert "2 entries examined" in capsys.readouterr().out


def test_the_unshipped_only_reading_passed_vacuously_where_the_release_reading_refuses(tmp_path, capsys) -> None:
    """The defect: the release tree's Unshipped is empty (Step 4b emptied it), so the old reading judged nothing."""
    path = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bad", _RELEASE, "[not-additive]"))
    assert _run(path, release=None) == 0, "the Unshipped-only reading is unchanged for a run that names no release"
    assert "0 unshipped" in capsys.readouterr().out
    assert _run(path) == 1


def test_a_shipped_entry_tagged_with_a_different_release_is_not_judged(tmp_path, capsys) -> None:
    shipped = _shipped(_SHA_A, "nexus-old", _OTHER, "[not-additive]") + _shipped(_SHA_B, "nexus-new", _RELEASE, "[additive]")
    path = _ledger(tmp_path, shipped=shipped)
    assert _run(path) == 0
    out = capsys.readouterr().out
    assert "1 entries examined" in out and "nexus-old" not in out


def test_a_release_with_no_tagged_entry_and_an_empty_unshipped_is_a_legitimate_zero(tmp_path, capsys) -> None:
    path = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-old", _OTHER, "[not-additive]"))
    assert _run(path) == 0
    out = capsys.readouterr().out
    assert "0 entries examined" in out and "legitimate" in out and _RELEASE in out


def test_an_unshipped_entry_is_still_judged_beside_the_release_entries(tmp_path, capsys) -> None:
    path = _ledger(tmp_path, unshipped=_UNSHIPPED_ADDITIVE, shipped=_shipped(_SHA_A, "nexus-one", _RELEASE, "[additive]"))
    assert _run(path) == 0
    assert "2 entries examined" in capsys.readouterr().out
    path = _ledger(
        tmp_path,
        unshipped=_UNSHIPPED_ADDITIVE.replace("[additive]", "[not-additive]"),
        shipped=_shipped(_SHA_A, "nexus-one", _RELEASE, "[additive]"),
    )
    assert _run(path) == 1


def test_tagged_lines_the_parser_cannot_read_refuse_naming_the_mismatch(tmp_path, capsys) -> None:
    """Non-vacuity: the raw text holds a bullet tagged for this release, the parser yields none (malformed)."""
    malformed = f"- `{_SHA_A}` bead nexus-bad shipped in `{_RELEASE}` [additive] separators missing\n"
    path = _ledger(tmp_path, shipped=malformed)
    assert _run(path) == 1
    err = capsys.readouterr().err
    assert "1 line(s)" in err and "0 parsed" in err and _RELEASE in err


def test_a_malformed_line_beside_a_parsed_one_is_a_mismatch_too(tmp_path, capsys) -> None:
    malformed = f"- `{_SHA_B}` bead nexus-bad shipped in `{_RELEASE}` [additive] separators missing\n"
    path = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-one", _RELEASE, "[additive]") + malformed)
    assert _run(path) == 1
    assert "2 line(s)" in capsys.readouterr().err


def test_prose_that_mentions_the_phrase_is_not_a_tagged_line(tmp_path) -> None:
    path = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-one", _RELEASE, "[additive]"))
    path.write_text(path.read_text() + f"\nEntries read shipped in `{_RELEASE}` once moved.\n", encoding="utf-8")
    assert _run(path) == 0


def test_main_passes_the_release_to_the_ledger_check_in_client_precondition_mode(tmp_path, capsys) -> None:
    path = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bad", _RELEASE, "[not-additive]"))
    argv = ["--client-precondition", "engine-service-v9.9.9", "--release", _RELEASE]
    with patch.object(gate._wire_ledger, "DEFAULT_LEDGER_PATH", path), \
         patch.object(gate, "check_data_effect_relay", return_value=0):
        assert gate.main(argv) == 1
        assert gate.main(["--client-precondition", "engine-service-v9.9.9"]) == 0, "no release named: Unshipped only"
    assert "nexus-bad" in capsys.readouterr().err


def test_main_accepts_the_release_without_its_v_and_with_the_pinned_tag_default(tmp_path) -> None:
    path = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bad", _RELEASE, "[not-additive]"))
    with patch.object(gate._wire_ledger, "DEFAULT_LEDGER_PATH", path), \
         patch.object(gate, "check_data_effect_relay", return_value=0):
        assert gate.main(["--client-precondition", "--release", "9.9.9"]) == 1


@pytest.mark.parametrize(
    "argv",
    [
        ["--release", _RELEASE],
        ["--ledger-only", "--release", _RELEASE],
        ["--client-precondition", "--release", "banana"],
        ["--client-precondition", "--release", "v9.9"],
    ],
    ids=["alone", "with-ledger-only", "not-a-version", "two-parts"],
)
def test_release_is_refused_outside_client_precondition_or_when_malformed(argv, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        gate.main(argv)
    assert exc.value.code == 2


def test_ledger_only_reads_unshipped_alone_unless_the_tree_is_a_release_tree() -> None:
    """--ledger-only keeps the Unshipped-only reading off a release tree (nexus-zzbtl.22 gives a release tree its own
    reading, pinned in test_check_engine_release_floor_ledger_only_release_tree.py)."""
    not_release = gate._wire_ledger.ReleaseTreeVerdict(applicable=False, reason="pinned for this test")
    with patch.object(gate._wire_ledger, "release_tree_verdict", return_value=not_release), \
         patch.object(gate, "check_client_lag_ledger", return_value=0) as ledger, \
         patch.object(gate, "check_feature_floors_vs_pin", return_value=0):
        gate.main(["--ledger-only"])
    ledger.assert_called_once_with()


def test_the_vacuity_line_counts_the_release_entries(tmp_path, capsys) -> None:
    """With nothing registered and nothing examined, the precondition run still says it verified nothing; with
    one tagged entry examined it does not."""
    path = _ledger(tmp_path)
    with patch.object(gate._wire_ledger, "DEFAULT_LEDGER_PATH", path), \
         patch.object(gate, "check_data_effect_relay", return_value=0):
        assert gate.check_client_precondition("engine-service-v0.0.0-nonexistent", release=_RELEASE) == 0
        assert "VACUOUS" in capsys.readouterr().out
        path = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-one", _RELEASE, "[additive]"))
    with patch.object(gate._wire_ledger, "DEFAULT_LEDGER_PATH", path), \
         patch.object(gate, "check_data_effect_relay", return_value=0):
        assert gate.check_client_precondition("engine-service-v0.0.0-nonexistent", release=_RELEASE) == 0
        assert "VACUOUS" not in capsys.readouterr().out


@pytest.mark.real_ledger
def test_every_release_the_real_ledger_tags_is_read_in_full() -> None:
    """The live ledger against the new count: every release it tags parses to as many entries as the text holds
    (a first live run: the counts examined are printed on failure)."""
    path = gate._wire_ledger.DEFAULT_LEDGER_PATH
    ledger = gate._wire_ledger.parse_ledger(path)
    releases = sorted({e.shipped_in for e in ledger.shipped_entries})
    assert len(releases) >= 10, "the live ledger carries few tagged releases: the sweep examined too little"
    mismatched = {
        r: (gate._tagged_shipped_lines(path, r), sum(1 for e in ledger.shipped_entries if e.shipped_in == r))
        for r in releases
        if gate._tagged_shipped_lines(path, r) != sum(1 for e in ledger.shipped_entries if e.shipped_in == r)
    }
    assert not mismatched, f"raw tagged lines vs parsed entries per release: {mismatched}"


_ROW_TAG = "engine-service-v9.9.9"
_ROW = {_ROW_TAG: {_SHA_A: "a hand-filled precondition row"}}


def _precondition_run(path, release, latest, *, argv=False) -> tuple[int, list[tuple[str, str]]]:
    """Run --client-precondition for a tag that HAS a precondition row; latest_release_tag() is faked to ``latest``."""
    checked: list[tuple[str, str]] = []

    def fake_is_ancestor(commit: str, tag: str) -> bool:
        checked.append((commit, tag))
        return True

    with patch.object(gate._wire_ledger, "DEFAULT_LEDGER_PATH", path), \
         patch.object(gate, "ENGINE_CLIENT_PRECONDITIONS", _ROW), \
         patch.object(gate, "check_data_effect_relay", return_value=0), \
         patch.object(gate, "latest_release_tag", return_value=latest), \
         patch.object(gate, "is_ancestor", side_effect=fake_is_ancestor):
        if argv:
            rc = gate.main(["--client-precondition", _ROW_TAG, "--release", release])
        else:
            rc = gate.check_client_precondition(_ROW_TAG, release=release)
    return rc, checked


def test_a_precondition_row_does_not_replace_the_release_the_ledger_read_judges(tmp_path, capsys) -> None:
    """The row compares its commits against the newest released client; that must not become the release whose
    tagged Shipped entries the ledger read judges."""
    bad_here = _ledger(tmp_path, shipped=_shipped(_SHA_B, "nexus-bad", _RELEASE, "[not-additive]"))
    rc, checked = _precondition_run(bad_here, _RELEASE, _OTHER)
    assert rc == 1, "a non-additive entry tagged with --release must refuse"
    assert "nexus-bad" in capsys.readouterr().err
    assert checked == [(_SHA_A, _OTHER)], "the row still compares against the newest released client"

    bad_elsewhere = _ledger(tmp_path, shipped=_shipped(_SHA_B, "nexus-old", _OTHER, "[not-additive]"))
    rc, _ = _precondition_run(bad_elsewhere, _RELEASE, _OTHER)
    assert rc == 0, "an entry tagged only with the other version is not judged"
    assert "nexus-old" not in capsys.readouterr().err


def test_main_with_a_precondition_row_still_hands_the_release_argument_to_the_ledger_read(tmp_path, capsys) -> None:
    path = _ledger(tmp_path, shipped=_shipped(_SHA_B, "nexus-bad", _RELEASE, "[not-additive]"))
    assert _precondition_run(path, _RELEASE, _OTHER, argv=True)[0] == 1
    path = _ledger(tmp_path, shipped=_shipped(_SHA_B, "nexus-old", _OTHER, "[not-additive]"))
    assert _precondition_run(path, _RELEASE, _OTHER, argv=True)[0] == 0
