# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.12, RDR-272; docs/engine-qualifications/engine-service-v1.0.4/addendum.json
# class: U
"""Write ``addendum.json`` beside a v1.0.4 manifest from the digest lists on disk.

    python scripts/q4_addendum/make_addendum.py docs/engine-qualifications/engine-service-v1.0.4/manifest.json \
        <addendum-root>

It pins whatever the directories hold now, so run it only after reading what changed, and review the diff of
the committed file: that file, not the evidence directory, is what the checker trusts.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

PAIRS = ("17.12/0.8.7", "17.12/1.0.0", "19.0/1.0.0")
EXCLUDED = {
    "nexus-qouqu.1.12": "the checker's own run records, not evidence for the record",
    "nexus-qouqu.1.17/prospero-historical-01":
        "F16 historical damage, not reproduced: job.rc is 0 and evidence/historical-out/verdict.txt reads 'no drift "
        "observed ... 248 executed plans', but it has no PASS line and binds no engine. Closed on current evidence "
        "by T2 nexus/sam-ruling-rdr272-f16-deadline-plpgsql-2026-12-29",
    "red-1.0.1": "the 1.0.1 engine binary the red mint control ran, not a result",
}


def _sha(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _per_pair(prefix: str, *lines: str, pairs: tuple[str, ...] = PAIRS) -> dict[str, list[str]]:
    return {f"{prefix}-{pair.replace('/', '-')}.log": [line.format(pair) for line in lines] for pair in pairs}


def build(root: Path, manifest: dict) -> list[dict]:
    engine = manifest["assets"]["nexus-service-linux-arm64"]

    def item(directory: str, kind: str, supplements: str, sums: list[str], *,
             pairs: tuple[str, ...] = PAIRS, **extra: object) -> dict:
        return {"dir": directory, "kind": kind, "supplements": supplements, "engine": engine, "pairs": list(pairs),
                "sums": {name: _sha(root / directory / name) for name in sums}, **extra}

    def job(directory: str, supplements: str, verdicts: dict[str, list[str]], **extra: object) -> dict:
        return item(directory, "job", supplements, ["SHA256SUMS.evidence"], verdicts=verdicts, **extra)

    damage = "Q4 damage PASS {} tenants=2 indexes=2 plans=12 comparisons=24 skipped=0"
    isolation = (root / "nexus-qouqu.1.17/prospero-isolation-01/job.log").read_text().splitlines()
    return [
        item("nexus-qouqu.1.11", "maps", "modules area: unknown loaded module (name-filtered listings); preload chain",
             ["SHA256SUMS", "round2/SHA256SUMS"], controls=["runs/mint-red/out/mint.json"]),
        item("nexus-qouqu.1.13", "results", "recovery area: deadline cancel, follow-the-survivor and engine restart",
             ["SHA256SUMS", "round2/SHA256SUMS"]),
        item("nexus-qouqu.1.14", "results", "recovery area: worker race, fault injection on lab builds",
             ["SHA256SUMS", "round2/SHA256SUMS"]),
        job("nexus-qouqu.1.15/prospero-recovery-01", "recovery area: automatic retry and stable replay",
            _per_pair("recovery", "extra PASS {}")),
        job("nexus-qouqu.1.15/prospero-recovery-02", "recovery area: automatic retry with a sibling",
            _per_pair("retry_sibling-recovery", "extra PASS {}")),
        job("nexus-qouqu.1.16/prospero-contracts-02", "service area: contracts",
            _per_pair("contracts", "Q4 contracts PASS {}")),
        job("nexus-qouqu.1.16/prospero-k16-02", "K16: host report and inventory",
            {"job.log": ["HOST PASS linux-arm64", "K16 complete"],
             "inventory.log": [f"inventory PASS {pair}" for pair in PAIRS]}),
        job("nexus-qouqu.1.16/prospero-preflight-03", "K11: PG 19 upgrade preflight",
            {"job.log": ["K11 PASS PG19 1 refused, 1 walked, 0 skipped"]}, pairs=("19.0/1.0.0",)),
        job("nexus-qouqu.1.17/prospero-damage-01", "indexes area: damaged index detection",
            _per_pair("damage-damage", "extra PASS {}", damage)),
        job("nexus-qouqu.1.17/prospero-strict-01", "search area: K8 strict recall and K12 with iterative scan off",
            _per_pair("strict-strict", "extra PASS {}", "Q4 strict PASS {}")),
        job("nexus-qouqu.1.17/prospero-amcheck17-01", "indexes area: physical index check on PostgreSQL 17",
            _per_pair("damage-damage", "extra PASS {}", damage, pairs=PAIRS[:2]), pairs=PAIRS[:2],
            baseline_only=["19.0/1.0.0"]),
        item("nexus-qouqu.1.17/halcyon-k12-01", "job", "search area: K12", ["SHA256SUMS"],
             verdicts=_per_pair("k12-k12", "extra PASS {}", "Q4 k12 PASS {}")),
        # The isolation harness records its engine per boot, in each run's cell.json.
        job("nexus-qouqu.1.17/prospero-isolation-01", "search area: two-tenant isolation",
            {"job.log": [line for line in isolation if line.startswith("ISOLATION PASS ")]}),
    ]


def main(manifest_path: Path, root: Path) -> None:
    raw = manifest_path.read_bytes()
    document = {"manifest_sha256": hashlib.sha256(raw).hexdigest(), "platform": "linux-arm64",
                "excluded": EXCLUDED, "items": build(root, json.loads(raw))}
    target = manifest_path.with_name("addendum.json")
    target.write_text(json.dumps(document, indent=1) + "\n")
    sys.stdout.write(f"{target} {_sha(target)}\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
