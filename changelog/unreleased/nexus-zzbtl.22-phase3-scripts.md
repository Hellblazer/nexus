### Changed

- **The engine-release skill names the gate-equivalence script.** Step 2b, the authority doc and the release rules say an engine
  leg (`engine-java`, `engine-native`, `engine-3h`, `engine-3j`, or `engine` for all four) carries its green result to a new
  `TAG_SHA` when `scripts/gate_equivalence.py` prints EQUIVALENT against a complete green run with the same external inputs; the
  "until each gate's inputs are listed" wording is gone now that nexus-zzbtl.16 lists them (nexus-zzbtl.22).
