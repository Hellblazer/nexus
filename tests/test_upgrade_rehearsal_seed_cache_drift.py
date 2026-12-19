# SPDX-License-Identifier: AGPL-3.0-or-later
"""A seeder edit no longer misses the seed cache silently (nexus-zzbtl, 6e shared seed store).

The 8.10.2 6e seeded every start (1680 s from 8.10.1, 1656 s from 7.99.0) because the cache was keyed on the
sha256 of the seeder's files, so any edit of ``upgrade_boot_writes.py`` made every entry a miss. The key now holds
``SEED_FORMAT``, a number a person bumps when the seeder's output changes. The entry still records the seeder's
files; a hit whose files differ from the entry's says so in its reason, and a bumped ``SEED_FORMAT`` is a miss.
Fixtures are those of ``tests/test_upgrade_rehearsal_seed_cache.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.test_upgrade_rehearsal_seed_cache import (
    FLOOR,
    Clock,
    _entry,
    cache,
    key,
    make_run,
    new_run,
    sc,
    seeded_cache,
)

SEEDER_V2 = (("upgrade_boot_seed.py", "aa"), ("upgrade_boot_writes.py", "cc"))


def test_the_manifest_records_the_seeders_files(tmp_path: Path) -> None:
    _, k, _ = seeded_cache(tmp_path)
    man = json.loads((_entry(tmp_path, k) / "manifest.json").read_text())
    assert man["seeder"] == [list(x) for x in k.seeder]
    assert "seeder" not in man["key_inputs"] and man["key_inputs"]["seed_format"] == 1
    assert man["schema"] == sc.SCHEMA == 3


def test_an_edited_seeder_still_hits_and_the_restore_names_the_drift(tmp_path: Path) -> None:
    c, k, _ = seeded_cache(tmp_path, clock=Clock())
    edited = key(seeder=SEEDER_V2)
    res = c.restore(edited, new_run(tmp_path), floor=FLOOR)
    assert res.ok, res.reason
    assert res.seeder_drift == (
        "seeder changed since bake 2026-11-16; bump SEED_FORMAT and rebake if its output changed"
    )


def test_an_unchanged_seeder_has_no_drift(tmp_path: Path) -> None:
    c, k, _ = seeded_cache(tmp_path)
    res = c.restore(k, new_run(tmp_path), floor=FLOOR)
    assert res.ok and res.seeder_drift == ""


def test_a_run_that_does_not_know_its_seeder_names_no_drift(tmp_path: Path) -> None:
    c, k, _ = seeded_cache(tmp_path)
    res = c.restore(key(seeder=()), new_run(tmp_path), floor=FLOOR)
    assert res.ok and res.seeder_drift == ""


def test_a_bumped_seed_format_is_a_miss_that_the_next_save_replaces(tmp_path: Path) -> None:
    c, k, _ = seeded_cache(tmp_path)
    bumped = key(seed_format=2)
    res = c.restore(bumped, new_run(tmp_path), floor=FLOOR)
    assert not res.ok and not (tmp_path / "cache" / bumped.name).exists()
    assert c.save(bumped, make_run(tmp_path, "seed-b"), floor=FLOOR).saved
    live = sorted(p.name for p in (tmp_path / "cache").iterdir() if p.is_dir())
    assert live == [bumped.name], "one entry per start: the old format's entry is gone"


def test_a_miss_beside_an_entry_of_the_same_start_names_what_differs(tmp_path: Path) -> None:
    """The silent miss: an entry baked elsewhere (or earlier) whose key differs from this run's is not "no entry"."""
    c, k, _ = seeded_cache(tmp_path)
    res = c.restore(key(seed_format=2, python="3.13"), new_run(tmp_path), floor=FLOOR)
    assert not res.ok
    assert res.reason == (
        f"no entry for this key; the cache holds {k.name} (key differs in python, seed_format)"
    )
    assert (tmp_path / "cache" / k.name).is_dir(), "a miss never evicts"


def test_a_miss_beside_an_entry_of_another_start_is_a_plain_miss(tmp_path: Path) -> None:
    c, k, _ = seeded_cache(tmp_path)
    res = c.restore(key(from_version="7.99.0"), new_run(tmp_path), floor=FLOOR)
    assert (res.ok, res.reason) == (False, "no entry")


def test_discard_removes_one_keys_entry_and_nothing_else(tmp_path: Path) -> None:
    c, k, _ = seeded_cache(tmp_path)
    other = key(from_version="7.99.0")
    assert c.save(other, make_run(tmp_path, "seed-b"), floor=FLOOR).saved
    assert c.discard(k) is True and c.discard(k) is False
    assert sorted(p.name for p in (tmp_path / "cache").iterdir() if p.is_dir()) == [other.name]
