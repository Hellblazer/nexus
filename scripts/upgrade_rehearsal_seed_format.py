# SPDX-License-Identifier: AGPL-3.0-or-later
"""The seed format of the upgrade rehearsal's seed cache and shared seed store (release step 6e, nexus-zzbtl).

``SEED_FORMAT`` is part of every entry's key (``upgrade_rehearsal_seed_cache.KeyInputs``). Bump it when the output
of the seeder changes (the rows it writes, the collections, the sentinel, the stand-in's synthetic repo); then
every host's entry and the shared store's entry for the old number is a miss, and ``upgrade_rehearsal_seed_store.py
bake`` makes the new one. An edit of a seeder file that leaves its output alone changes nothing here: the entry
records the files' hashes, a hit whose files differ says "seeder changed since bake <date>", and the run goes on
with the entry. The keyed-on-file-hashes cache it replaces missed on every seeder edit and the miss was silent
(8.10.2 6e seeded every start: 1680 s from 8.10.1, 1656 s from 7.99.0).

``SEEDER_PIN`` is the hashes of the seeder's files at the last bump. ``tests/test_upgrade_rehearsal_seed_format_pin.py``
compares them with the tree in report mode, so a seeder edit shows up in the lint report with the instruction below.
Update the pin in the same commit as the edit (and bump ``SEED_FORMAT`` first when the output changed).

Standard library only: the cache and the store load this file by path.
"""

from __future__ import annotations

from pathlib import Path

SEED_FORMAT: int = 1

#: file name -> sha256 of the seeder's files, at the last review of ``SEED_FORMAT``.
SEEDER_PIN: dict[str, str] = {
    "upgrade_boot_seed.py": "0ca4ae042096fdac870785227ed3666fabbd6ef0ef5d1d5188242603e010e909",
    "upgrade_boot_writes.py": "dfa3675bee994ca7f6b07b2564cd7d5e564a7cb00b2122c8dc4a7ffd8acb0888",
    "upgrade_rehearsal_standin_prepare.py": "5e892fd14452c7c74acb09ef2b9fcb2b23295e7389ef87180f99d88095f87f9f",
}

REAL_SEEDER: tuple[str, ...] = ("upgrade_boot_writes.py", "upgrade_boot_seed.py")
STANDIN_SEEDER: tuple[str, ...] = ("upgrade_rehearsal_standin_prepare.py",)


def seeder_files(scripts_dir: Path, *, standin: bool) -> tuple[Path, ...]:
    """The files the prepare step reads, which the manifest records and the pin test hashes."""
    return tuple(scripts_dir / n for n in (STANDIN_SEEDER if standin else REAL_SEEDER))
