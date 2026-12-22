# Hold an RDR-272 engine candidate

Register the exact engine-service-vX.Y.Z tag on its own line in
`scripts/engine_qualification_tags.txt` in the reviewed tree **before**
the operator authorizes a candidate tag. Verify the policy step returns
`held` for that tag. Unlisted tags follow the ordinary process. A manual
dispatch produces no candidate. Tag authority and release authority are
separate decisions.

The original tag run stamps and signs the native binaries. The four
upload paths refuse to overwrite a held asset. Once all builds and
smokes pass, expect the promotion job to fail closed until the evidence
exists. Keep the draft private. Fetch its assets with
`scripts/fetch_draft_engine.py` and retain their verification evidence.
Use the raw `nexus-service-linux-arm64` digest for the three engine runs.
Check the executable in the local archive against the raw binary too.

On develop, review and record two files under
`docs/engine-qualifications/<tag>/`. Neither belongs on the tag itself.

1. Save `manifest.json` with `tag`, the full source SHA in `commit`,
   the numeric GitHub release ID in `draft`, and `assets`, an object
   mapping **every** release asset filename to its GitHub
   `sha256:<lowercase hex>` digest. Include every signature and sidecar.
   The `linux-arm64` object has exactly three keys, `17/0.8.7`,
   `17/1.0.0` and `19/1.0.0`. Each value records `engine` (the same
   prefixed binary digest) and `result` (`pass` only on full success).
   Attach the supporting database, module and recovery evidence to
   each row. The top-level keys `nexus-qouqu.1.1` and
   `nexus-qouqu.1.9` must both record `pass` after matrix and phase
   validation. The startup diagnostics alone never qualify.
2. After the operator explicitly authorizes **publication** of those
   exact bytes, record the decision separately in `approval.json`.
   Use the same `tag`, `decision` of `release`, a `record` pointing to
   Sam's decision on the cut bead, and `manifest_sha256` with the raw
   lowercase SHA-256 hex of the committed manifest including its final
   newline. The gate trusts reviewed changes to develop as attestations.
   Reviewers must check that the cited decision exists and covers this
   manifest. A tag go alone never supplies this approval.

Rerun **only the failed promotion job** on the original tag run. Never
rerun successful builds to promote. The job reads both records at one
develop SHA and checks the live tag, draft ID and complete asset set
immediately before publication. Leave the draft alone during that step.
GitHub does not give this script a transactional compare-and-publish.
The existing canary follows successful publication. A changed artifact
invalidates the evidence. For a partial upload, expired rerun window or
a rebuild, obtain approval for a fresh tag and repeat qualification.
