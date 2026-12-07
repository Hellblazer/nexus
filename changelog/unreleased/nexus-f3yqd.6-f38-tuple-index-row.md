### Changed

- **`nx doctor` no longer warns about the collection tuple index on a fresh install's first run.** With engine 0.1.208 a new install finishes its background data moves on the first start, and the engine builds its live-tuple unique index at the next start. The "Collection tuple index" row now says so as information instead of a warning, and still says to read the engine's boot log for changeset `collections-001-2` if the index is absent after a restart.
