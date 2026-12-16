# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/stage0_handover.py (nexus-zzbtl.1): the hand-over file between stage 0 and the push gate.

The gate skips a light leg the file records green, so a planted or stale file would make a push skip a check it never ran. The file
is therefore keyed by the tip commit, its tree and the base commit, and it is trusted only from a private directory this user owns:
no symlink, no group- or world-writable directory or file, and an owner that is this user.
"""
from __future__ import annotations

import os
import stat
import time
from pathlib import Path

import pytest

import stage0_handover as ho
from tests._module_seam import setattr_in

pytestmark = pytest.mark.skipif(not hasattr(os, "geteuid"), reason="owner and mode checks are POSIX")

LEGS = {"file-size": {"ok": True, "reported": False, "seconds": 0.4}, "ruff": {"ok": False, "reported": False, "seconds": 1.0}}


def _write(path: Path, *, tree: str = "T1", base: str = "B1", tip: str = "P1", clean: bool = True, head_is_tip: bool = True) -> None:
    ho.write(path, tree, base, tip, LEGS, clean=clean, head_is_tip=head_is_tip)


# ── the key ──────────────────────────────────────────────────────────────────

def test_a_green_leg_is_handed_over_only_for_the_same_tip_tree_and_base(tmp_path: Path) -> None:
    path = tmp_path / "ho" / "tree.json"
    _write(path)
    assert set(ho.green(path, "T1", "B1", "P1")) == {"file-size"}, "a red leg is never handed over"
    assert ho.green(path, "T2", "B1", "P1") == {}
    assert ho.green(path, "T1", "B2", "P1") == {}
    assert ho.green(path, "T1", "B1", "P2") == {}, "the tip commit is part of the key: the wire ledger reads history, not only the tree"
    assert ho.green(tmp_path / "absent.json", "T1", "B1", "P1") == {}
    path.write_text("not json")
    assert ho.green(path, "T1", "B1", "P1") == {}, "an unreadable file hands over nothing"


def test_the_checkout_counts_only_when_it_was_clean_and_the_tip_was_head(tmp_path: Path) -> None:
    path = tmp_path / "ho" / "a.json"
    _write(path)
    assert ho.checkout_matched(path, "T1", "B1", "P1")
    _write(path, clean=False)
    assert not ho.checkout_matched(path, "T1", "B1", "P1")
    _write(path, head_is_tip=False)
    assert not ho.checkout_matched(path, "T1", "B1", "P1"), "a file written while HEAD was not the tip vouches for no checkout"
    assert not ho.checkout_matched(path, "T1", "B1", "P2")


# ── the directory and the file are this user's and private ──────────────────

def test_the_directory_is_created_private(tmp_path: Path) -> None:
    path = tmp_path / "nx-stage0-1" / "t.json"
    _write(path)
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0, "the file is not readable or writable by group or others"


def test_a_symlinked_directory_hands_over_nothing_and_is_not_written_into(tmp_path: Path) -> None:
    real = tmp_path / "real"
    _write(real / "t.json")
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    assert ho.green(link / "t.json", "T1", "B1", "P1") == {}
    victim_before = sorted(p.name for p in real.iterdir())
    ho.write(link / "u.json", "T1", "B1", "P1", LEGS, clean=True, head_is_tip=True)
    assert sorted(p.name for p in real.iterdir()) == victim_before, "nothing was written through the link"


@pytest.mark.parametrize("mode", [0o770, 0o707, 0o777, 0o720])
def test_a_group_or_world_writable_directory_is_refused(tmp_path: Path, mode: int) -> None:
    path = tmp_path / "d" / "t.json"
    _write(path)
    path.parent.chmod(mode)
    assert ho.green(path, "T1", "B1", "P1") == {}
    ho.write(path.parent / "new.json", "T1", "B1", "P1", LEGS, clean=True, head_is_tip=True)
    assert not (path.parent / "new.json").exists()


@pytest.mark.parametrize("mode", [0o660, 0o602, 0o666, 0o620])
def test_a_group_or_world_writable_file_is_refused(tmp_path: Path, mode: int) -> None:
    path = tmp_path / "d" / "t.json"
    _write(path)
    assert ho.green(path, "T1", "B1", "P1")
    path.chmod(mode)
    assert ho.green(path, "T1", "B1", "P1") == {}


def test_a_file_that_is_a_symlink_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "d" / "t.json"
    _write(path)
    elsewhere = tmp_path / "planted.json"
    elsewhere.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(elsewhere)
    assert ho.green(path, "T1", "B1", "P1") == {}


def test_a_directory_or_file_owned_by_someone_else_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "d" / "t.json"
    _write(path)
    assert ho.green(path, "T1", "B1", "P1")
    setattr_in(monkeypatch, ho, "os.geteuid", lambda: os.getuid() + 1)
    assert ho.green(path, "T1", "B1", "P1") == {}, "the owner is not the effective user"
    ho.write(path.parent / "new.json", "T1", "B1", "P1", LEGS, clean=True, head_is_tip=True)
    assert not (path.parent / "new.json").exists()


# ── the write ────────────────────────────────────────────────────────────────

def test_the_temp_file_is_created_exclusively_without_following_a_planted_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "d" / "t.json"
    _write(path)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    setattr_in(monkeypatch, ho, "secrets.token_hex", lambda _n=8: "aaaa")
    (path.parent / ".t.json.aaaa.tmp").symlink_to(victim)
    ho.write(path, "T2", "B1", "P1", LEGS, clean=True, head_is_tip=True)
    assert victim.read_text() == "keep me", "O_EXCL | O_NOFOLLOW: the planted link is not written through"
    assert ho.green(path, "T2", "B1", "P1") == {}, "the write failed; the old file for another tree stays and hands over nothing"


def test_temp_names_are_random(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    real = os.replace

    def spy(src, dst):  # noqa: ANN001
        seen.append(Path(src).name)
        real(src, dst)

    setattr_in(monkeypatch, ho, "os.replace", spy)
    for _ in range(3):
        _write(tmp_path / "d" / "t.json")
    assert len(set(seen)) == 3 and all(n.startswith(".t.json.") and n.endswith(".tmp") for n in seen)
    assert not any(p.name.endswith(".tmp") for p in (tmp_path / "d").iterdir()), "a finished write leaves no temp file"


def test_a_write_prunes_old_files_and_leftover_temp_files_and_leaves_the_rest(tmp_path: Path) -> None:
    d = tmp_path / "d"
    path = d / "t.json"
    _write(path)
    old = time.time() - ho.KEEP_SECONDS - 60
    stale_json, stale_tmp, fresh_tmp = d / "old.json", d / ".old.json.1.tmp", d / ".new.json.2.tmp"
    for p in (stale_json, stale_tmp, fresh_tmp):
        p.write_text("{}")
    for p in (stale_json, stale_tmp):
        os.utime(p, (old, old))
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    os.utime(outside, (old, old))
    (d / "link.json").symlink_to(outside)
    os.utime(d / "link.json", (old, old), follow_symlinks=False)
    _write(path, tip="P2")
    assert not stale_json.exists() and not stale_tmp.exists()
    assert fresh_tmp.exists(), "a temp file a concurrent writer may still hold is left"
    assert outside.exists(), "pruning unlinks a link, never its target"


# ── the private-file helpers the meta-tests job shares (scripts/stage0_meta_bg.py) ──

def test_a_private_json_file_round_trips_and_is_read_only_from_a_private_place(tmp_path: Path) -> None:
    path = tmp_path / "nx-stage0-1" / "t.meta.verdict.json"
    assert ho.write_private_json(path, {"result": "green", "exit_code": 0})
    assert ho.read_json(path) == {"result": "green", "exit_code": 0}
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700 and stat.S_IMODE(path.stat().st_mode) & 0o077 == 0
    path.chmod(0o666)
    assert ho.read_json(path) == {}, "a group- or world-writable file is not trusted"
    path.unlink()
    assert ho.read_json(path) == {} and ho.read_json(None) == {}
    path.write_text("[1, 2]")
    assert ho.read_json(path) == {}, "only a JSON object counts"


def test_a_private_json_write_does_not_go_through_a_link_or_into_a_shared_directory(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    assert not ho.write_private_json(link / "v.json", {"a": 1}) and list(real.iterdir()) == []
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    assert not ho.write_private_json(shared / "v.json", {"a": 1}) and not ho.private_dir(shared)


def test_a_write_prunes_an_old_job_log_beside_the_json(tmp_path: Path) -> None:
    d = tmp_path / "d"
    _write(d / "t.json")
    old = time.time() - ho.KEEP_SECONDS - 60
    stale_log, fresh_log = d / "x.meta.log", d / "y.meta.log"
    for p in (stale_log, fresh_log):
        p.write_text("output")
    os.utime(stale_log, (old, old))
    stale_lock, fresh_lock = d / "x.meta.lock", d / "y.meta.lock"
    for p in (stale_lock, fresh_lock):
        p.write_text("")
    os.utime(stale_lock, (old, old))
    _write(d / "t.json", tip="P2")
    assert not stale_log.exists() and fresh_log.exists()
    assert not stale_lock.exists() and fresh_lock.exists(), "a job's lock file goes the same way once it is old"
