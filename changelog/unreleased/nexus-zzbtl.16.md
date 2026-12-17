### Added

- **Release operators can check whether an engine gate's evidence still applies.** `scripts/gate_equivalence.py --leg <engine leg> <green commit or tree> [HEAD]` prints EQUIVALENT, or DIFFERS with the changed input files, for the engine Java, native, 3h, 3j and combined legs. It is report mode and compares committed files only: the host, toolchain and published clients must match by hand. Docs-reader and write-seam proofs are not judged by it; the push gate's own rules apply to them (nexus-zzbtl.16).
