# SPDX-License-Identifier: AGPL-3.0-or-later
"""The seed format of the upgrade rehearsal's seed cache and shared seed store (release step 6e, nexus-zzbtl).

``SEED_FORMAT`` is part of every entry's key (``upgrade_rehearsal_seed_cache.KeyInputs``). Bump it when the output
of the seeder changes (the rows it writes, the collections, the sentinel, the stand-in's synthetic repo); then
every host's entry and the shared store's entry for the old number is a miss, and ``upgrade_rehearsal_seed_store.py
bake`` makes the new one. An edit of a seeder file that leaves its output alone changes nothing here: the entry
records the files' hashes, a hit whose files differ says "seeder changed since bake <date>", and the run goes on
with the entry. The keyed-on-file-hashes cache it replaces missed on every seeder edit and the miss was silent
(8.10.2 6e seeded every start: 1680 s from 8.10.1, 1656 s from 7.99.0).

``SEEDER_PIN_HISTORY`` is each seeder file's hashes at the reviews of ``SEED_FORMAT``, oldest first, each with the ``SEED_FORMAT``
it was taken at; ``SEEDER_PIN`` (the newest hash of each file) and ``SEEDER_PIN_FORMAT`` (the newest format) come from it.
``tests/test_upgrade_rehearsal_seed_format_pin.py`` compares the files with the pin in report mode, so a seeder edit shows up
in the lint report with the instruction below. To record an edit, APPEND ``(SEED_FORMAT, new hash)`` to that file's history, after
bumping ``SEED_FORMAT`` when the output changed. A file whose last two entries carry the same format was re-pinned without a bump:
the report says so, which is right when the edit left the output alone and is the thing to look at when it did not.

Standard library only: the cache and the store load this file by path.
"""

from __future__ import annotations

from pathlib import Path

SEED_FORMAT: int = 1

#: file name -> ((SEED_FORMAT, sha256), ...) at each review of the seeder's files, oldest first. Append, never edit in place.
SEEDER_PIN_HISTORY: dict[str, tuple[tuple[int, str], ...]] = {
    "upgrade_boot_seed.py": ((1, "0ca4ae042096fdac870785227ed3666fabbd6ef0ef5d1d5188242603e010e909"),),
    "upgrade_boot_writes.py": ((1, "dfa3675bee994ca7f6b07b2564cd7d5e564a7cb00b2122c8dc4a7ffd8acb0888"),),
    "upgrade_rehearsal_standin_prepare.py": ((1, "5e892fd14452c7c74acb09ef2b9fcb2b23295e7389ef87180f99d88095f87f9f"),),
}
#: file name -> sha256 of the seeder's files, at the last review of ``SEED_FORMAT``.
SEEDER_PIN: dict[str, str] = {name: hist[-1][1] for name, hist in SEEDER_PIN_HISTORY.items()}
#: the SEED_FORMAT the pin was taken at (the newest format in the history).
SEEDER_PIN_FORMAT: int = max(hist[-1][0] for hist in SEEDER_PIN_HISTORY.values())

REAL_SEEDER: tuple[str, ...] = ("upgrade_boot_writes.py", "upgrade_boot_seed.py")
STANDIN_SEEDER: tuple[str, ...] = ("upgrade_rehearsal_standin_prepare.py",)


def seeder_files(scripts_dir: Path, *, standin: bool) -> tuple[Path, ...]:
    """The files the prepare step reads, which the manifest records and the pin test hashes."""
    return tuple(scripts_dir / n for n in (STANDIN_SEEDER if standin else REAL_SEEDER))
