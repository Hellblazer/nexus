# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: RDR-272 draft qualification
# class: U
"""Hold named tag builds until reviewed qualification and release records agree."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

POLICY = Path(__file__).with_name("engine_qualification_tags.txt")
PAIRS = {"17/0.8.7", "17/1.0.0", "19/1.0.0"}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"Release held: {message}")


def candidate(tag: str) -> bool:
    tags = [line.strip() for line in POLICY.read_text().splitlines()
            if line.strip() and not line.startswith("#")]
    require(all(re.fullmatch(r"engine-service-v\d+\.\d+\.\d+", name) for name in tags), "invalid tag policy")
    return tag in tags


def gh(*args: str) -> bytes:
    return subprocess.check_output(["gh", *args], timeout=45)


def check(tag: str, repo: str, expected: set[str]) -> str:
    if not candidate(tag):
        return "ordinary"
    require(os.environ["GITHUB_EVENT_NAME"] == "push" and tag == os.environ["GITHUB_REF_NAME"],
            "only the original tag run can publish")
    sha = os.environ["GITHUB_SHA"]
    base = f"repos/{repo}"
    release = int(gh("release", "view", tag, "--repo", repo, "--json", "databaseId", "--jq", ".databaseId"))
    draft_path = f"{base}/releases/{release}"
    sys.stderr.write(f"Checking held draft {release} for {tag} at {sha}\n")
    # Read the two reviewed records from one revision. Never run code from develop.
    revision = gh("api", f"{base}/commits/develop", "--jq", ".sha").decode().strip()
    require(bool(re.fullmatch("[0-9a-f]{40}", revision)), "invalid evidence revision")

    def record(name: str) -> bytes:
        return gh("api", f"{base}/contents/docs/engine-qualifications/{tag}/{name}.json?ref={revision}",
                  "-H", "Accept: application/vnd.github.raw+json")

    raw = record("manifest")
    manifest = json.loads(raw)
    require(manifest["tag"] == tag and manifest["commit"] == sha and manifest["draft"] == release,
            "different tag, commit or draft")
    require(manifest["nexus-qouqu.1.1"] == manifest["nexus-qouqu.1.9"] == "pass",
            "matrix or phase validation incomplete")
    assets = manifest["assets"]
    require(set(assets) == expected and all(re.fullmatch(r"sha256:[0-9a-f]{64}", d) for d in assets.values()),
            "incomplete or invalid asset digests")
    pairs = manifest["linux-arm64"]
    require(set(pairs) == PAIRS, "missing or unexpected database pair")
    for pair in PAIRS:
        row = pairs[pair]
        require(row["result"] == "pass" and row["engine"] == assets["nexus-service-linux-arm64"],
                f"{pair} failed or used different bytes")
        evidence = row.get("evidence")
        require(isinstance(evidence, dict), f"{pair} has no supporting evidence")
        for area in ("database", "modules", "recovery", "service", "indexes", "search"):
            ref = evidence.get(area)
            require(isinstance(ref, str) and bool(ref.strip()), f"{pair} missing {area} evidence")
    approval = json.loads(record("approval"))
    require(approval["tag"] == tag and approval["decision"] == "release"
            and isinstance(approval["record"], str) and bool(approval["record"].strip())
            and approval["manifest_sha256"] == hashlib.sha256(raw).hexdigest(),
            "missing or mismatched release decision")
    current = gh("api", f"{base}/commits/{tag}", "--jq", ".sha").decode().strip()
    require(current == sha, "tag moved")
    draft = json.loads(gh("api", draft_path))
    require(draft["draft"] is True and draft["tag_name"] == tag and draft["id"] == release, "draft changed")
    actual = draft["assets"]
    require(len(actual) == len(expected) and all(a["state"] == "uploaded" for a in actual)
            and {a["name"]: a["digest"] for a in actual} == assets, "draft bytes changed")
    sys.stderr.write(f"Qualification and release decision verified at {revision}\n")
    return str(release)


if __name__ == "__main__":
    if sys.argv[1] == "mode":
        require(os.environ["GITHUB_EVENT_NAME"] == "push", "dispatch cannot target a release tag")
        sys.stdout.write("held\n" if candidate(sys.argv[2]) else "ordinary\n")
    else:
        sys.stdout.write(check(sys.argv[1], sys.argv[2], set(sys.argv[3:])) + "\n")
