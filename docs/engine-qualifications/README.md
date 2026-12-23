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
exists. Keep the draft private. Fetch the local archives and sidecars with
`uv run python scripts/fetch_draft_engine.py "$tag" --platform linux-arm64`.
Fetch the separate raw executable into a fresh directory. Set `tag` to
the reviewed tag and run from the repository root.

```bash
set -euo pipefail
raw=$(mktemp -d)
asset=nexus-service-linux-arm64
gh release download "$tag" --dir "$raw" --pattern "$asset" --pattern "$asset.sha256" \
  --pattern "$asset.sigstore.json" --pattern "$asset.cosign.bundle"
identity="https://github.com/Hellblazer/nexus/.github/workflows/engine-service-release.yml@refs/tags/$tag"
issuer=https://token.actions.githubusercontent.com
archive=".engine-draft/$tag/$asset.txz"
for file in "$raw/$asset" "$archive"; do
  cosign verify-blob "$file" --new-bundle-format --bundle "$file.sigstore.json" \
    --certificate-identity "$identity" --certificate-oidc-issuer "$issuer"
done
shasum -a 256 "$raw/$asset" "$archive"
test "$(tar -tf "$archive")" = nexus-service
tar -xOf "$archive" nexus-service > "$raw/from-archive"
cmp "$raw/$asset" "$raw/from-archive"
```

Check both hashes against the draft and sidecars before using the raw
binary digest for all three pairs. Stop on any mismatch.

On develop, review and record two files under
`docs/engine-qualifications/<tag>/`. Neither belongs on the tag itself.

1. Save `manifest.json` with `tag`, the full source SHA in `commit`,
   the numeric GitHub release ID in `draft`, and `assets`, an object
   mapping **every** release asset filename to its GitHub
   `sha256:<lowercase hex>` digest. Include every signature and sidecar.
   The `linux-arm64` object has exactly three keys, `17/0.8.7`,
   `17/1.0.0` and `19/1.0.0`. Each value records `engine` (the same
   prefixed binary digest) and `result` (`pass` only on full success).
   Each row needs an `evidence` object with nonempty references for
   `database`, `modules`, `recovery`, `service`, `indexes` and `search`.
   Use immutable records or pinned artifacts. Reviewers verify the references. The top-level keys `nexus-qouqu.1.1` and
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

## Candidate archive rehearsal (RDR-272)

This check is separate from promotion. It neither registers a held tag nor
changes ordinary release assets. Use an isolated directory for each platform
(`linux-arm64`, `linux-amd64`, `mac-arm64`, `windows-x64`). Supply the
expected tag and full source commit from the reviewed build record.

Run `uv run python scripts/pg_candidate_manifest.py DIR --arch ARCH --tag TAG --commit SHA --inventory PAIR`
once per pair (`17.12/0.8.7`, `17.12/1.0.0`, `19.0/1.0.0`). The input
name follows `nexus-pg-ARCH-pgVERSION-vectorVECTOR-pgbg2.0.5.txz`.
The command creates an adjacent `.txz.manifest.json` exclusively. It records
the archive, server and module hashes. Each manifest requires a detached
`.txz.manifest.json.sigstore.json` bundle from the engine release workflow
on that exact tag. Production signing and promotion integration remain pending.

After relocation, use a fresh backend for each pair. Verify the runtime
versions and identify its mapped files before hashing them. Keep the
measurements independent of the manifests. In a JSON object keyed by pair,
give each pair exactly four keys, `postgres`, `vector`, `pg_background`
and `pg_trgm`, with values of the form `sha256:<64 lowercase hex digits>`.
Replace `--inventory PAIR` with `--check-loaded measurements.json` to verify
all three signatures with cosign and compare each inventory and measurement.
This comparison relies on the operator to establish probe provenance.
Local fixture signatures cannot qualify a release.
