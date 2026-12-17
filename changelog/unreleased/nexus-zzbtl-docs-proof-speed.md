### Changed

- **The docs-readers push proof runs faster.** The version-answers parity check read and parsed its TOML table once per
  lookup (46,656 times, three runs in one test), and each of eight meta-test replays re-read every test file's imports:
  about 405 s of the 871 s serial proof on chas lab-m (2026-12-16). The table is read once per comparison and the replays
  share one import read of the checkout, with the same comparisons and the same product of assignments. The import memo is
  keyed on the repo and the test file, and it also makes a production `select()` about 6x faster (31 s to 5 s, measured in
  review), which the push gate and stage0 call. The proof's recipe may carry `-n auto`: the push gate accepts it, and its
  refusals of narrowing and of configuration swaps still apply beside it
  (`tests/scripts/test_push_check_gate_parallel_proof.py`). At `-n auto` (4 workers, lab-m) the proof took 170-259 s,
  varying with host load. Also fixes the stale file and test counts in ci.yml's `test-docs-readers` comments.
  (nexus-zzbtl)
