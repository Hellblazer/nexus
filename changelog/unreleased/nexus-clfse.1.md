### Added

- **`cloud-leg.sh --local-vs-local --all-routes` drives every mapped route probe against the candidate engine before the tag.** The leg picked routes from the wire ledger, which had no Unshipped entries, so no route probe ran and 0.1.203's new constraints met the old probes first in production. The engine-release skill gains Step 3j, a blocking pre-tag run of it on the frozen tree (nexus-clfse.1).
