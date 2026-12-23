### Fixed

- **The upgrade-boot write harness no longer reports a resume boot that never reached idle as an unadopted index.** The resume is now unmeasured, and a `--restart-mid-queue` leg waits 7200 s by default. (nexus-svzp2)
