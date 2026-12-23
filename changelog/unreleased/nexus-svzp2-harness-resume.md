### Fixed

- **The upgrade-boot write harness no longer reports a resume boot that never reached idle as an unadopted index.** The resume is now unmeasured, `pci_after` and `hnsw_after` are null instead of 0, and a `--restart-mid-queue` leg waits 7200 s by default. (nexus-svzp2)
