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


def held_tags() -> list[str]:
    """The tags registered in the policy file beside this script."""
    tags = [line.strip() for line in POLICY.read_text().splitlines()
            if line.strip() and not line.startswith("#")]
    require(all(re.fullmatch(r"engine-service-v\d+\.\d+\.\d+", name) for name in tags), "invalid tag policy")
    return tags


def candidate(tag: str) -> bool:
    return tag in held_tags()


def gh(*args: str) -> bytes:
    return subprocess.check_output(["gh", *args], timeout=45)


def _unique(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    require(len(items) == len(result), "duplicate record key")
    return result


def engine_asset(arch: str) -> str:
    """The release asset holding a platform's engine."""
    return "nexus-service-" + arch + (".txz" if arch == "windows-x64" else "")


def candidate_assets(expected: set[str]) -> set[str]:
    import pg_candidate_manifest as pg  # noqa: PLC0415

    require("nexus-service-windows-x64.txz" in expected, "held candidates require Windows")
    required = expected.copy()
    for arch in pg.SUFFIX:
        for pair in pg.PAIRS:
            asset = pg.filename(arch, pair)
            required.update(asset + suffix for suffix in (
                "", ".sha256", ".sigstore.json", ".manifest.json", ".manifest.json.sigstore.json",
            ))
    return required


def draft_assets(path: str, tag: str, release: int, names: set[str]) -> dict[str, str]:
    draft = json.loads(gh("api", path))
    require(draft["draft"] is True and draft["tag_name"] == tag and draft["id"] == release, "draft changed")
    actual = draft["assets"]
    assets = {a["name"]: a["digest"] for a in actual}
    require(len(actual) == len(names) and set(assets) == names
            and all(a["state"] == "uploaded" for a in actual)
            and all(re.fullmatch(r"sha256:[0-9a-f]{64}", d) for d in assets.values()),
            "incomplete or invalid draft")
    return assets


def check_platforms(manifest: dict, sha: str, tag: str) -> None:
    # The policy-only checkout and ordinary promotions need no candidate tooling.
    import pg_candidate_manifest as pg  # noqa: PLC0415

    assets = manifest["assets"]
    for arch in pg.SUFFIX:
        engine = engine_asset(arch)
        # Every held release: the installer consumes the unversioned asset. Qualify those exact bytes.
        require(assets[f"nexus-pg-{arch}.txz"] == assets[pg.filename(arch, pg.DEFAULT_PAIR)],
                f"{arch} default archive differs from the qualified PostgreSQL 19 archive")
        rows = manifest[arch]
        require(set(rows) == PAIRS, f"{arch} missing or unexpected database pair")
        for version in pg.PAIRS:
            major, vector = version.split("/")
            pair = major.split(".")[0] + "/" + vector
            row = rows[pair]
            asset = pg.filename(arch, version)
            require(row["result"] == "pass" and row["engine"] == assets[engine],
                    f"{arch} {pair} failed or used different engine bytes")
            loaded = row["loaded"]
            modules = pg.modules_for(version, tag)
            wanted = {"postgres", *modules}
            differs = "".join(f": {word} {', '.join(sorted(names))}" for word, names in
                              (("missing", wanted - set(loaded)), ("unexpected", set(loaded) - wanted)) if names)
            require(not differs and all(re.fullmatch(r"sha256:[0-9a-f]{64}", d) for d in loaded.values()),
                    f"{arch} {pair} incomplete runtime probes{differs}")
            inventory = {"tag": tag, "commit": sha, "arch": arch, "pair": version, "pg_background": "2.0.5",
                         "asset": asset, "digest": assets[asset], "postgres": loaded["postgres"],
                         "modules": {name: loaded[name] for name in modules}}
            encoded = (json.dumps(inventory, sort_keys=True, separators=(",", ":")) + "\n").encode()
            require(row["inventory"] == inventory and
                    assets[asset + ".manifest.json"] == "sha256:" + hashlib.sha256(encoded).hexdigest(),
                    f"{arch} {pair} does not match signed inventory")
            evidence = row.get("evidence")
            require(isinstance(evidence, dict), f"{arch} {pair} has no supporting evidence")
            for area in ("database", "modules", "recovery", "service", "indexes", "search"):
                ref = evidence.get(area)
                require(isinstance(ref, str) and bool(ref.strip()), f"{arch} {pair} missing {area} evidence")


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
    names = candidate_assets(expected)
    snapshot = draft_assets(draft_path, tag, release, names)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        report = {"tag": tag, "commit": sha, "draft": release, "assets": snapshot}
        with Path(summary).open("a", encoding="utf-8") as output:
            output.write("### Candidate inventory (unqualified)\n\n```json\n")
            output.write(json.dumps(report, sort_keys=True, indent=2) + "\n```\n")
    # Read the two reviewed records from one revision. Never run code from develop.
    revision = gh("api", f"{base}/commits/develop", "--jq", ".sha").decode().strip()
    require(bool(re.fullmatch("[0-9a-f]{40}", revision)), "invalid evidence revision")

    def record(name: str) -> bytes:
        return gh("api", f"{base}/contents/docs/engine-qualifications/{tag}/{name}.json?ref={revision}",
                  "-H", "Accept: application/vnd.github.raw+json")

    raw = record("manifest")
    manifest = json.loads(raw, object_pairs_hook=_unique)
    require(manifest["tag"] == tag and manifest["commit"] == sha and manifest["draft"] == release,
            "different tag, commit or draft")
    require(manifest["nexus-qouqu.1.1"] == manifest["nexus-qouqu.1.9"] == "pass",
            "matrix or phase validation incomplete")
    assets = manifest["assets"]
    require(assets == snapshot, "reviewed assets differ from draft")
    check_platforms(manifest, sha, tag)
    approval = json.loads(record("approval"), object_pairs_hook=_unique)
    require(approval["tag"] == tag and approval["decision"] == "release"
            and isinstance(approval["record"], str) and bool(approval["record"].strip())
            and approval["manifest_sha256"] == hashlib.sha256(raw).hexdigest(),
            "missing or mismatched release decision")
    current = gh("api", f"{base}/commits/{tag}", "--jq", ".sha").decode().strip()
    require(current == sha, "tag moved")
    require(draft_assets(draft_path, tag, release, names) == assets, "draft bytes changed")
    sys.stderr.write(f"Qualification and release decision verified at {revision}\n")
    return str(release)


if __name__ == "__main__":
    if sys.argv[1] == "mode":
        require(os.environ["GITHUB_EVENT_NAME"] == "push", "dispatch cannot target a release tag")
        sys.stdout.write("held\n" if candidate(sys.argv[2]) else "ordinary\n")
    elif sys.argv[1] == "evidence":  # evidence MANIFEST ROOT [--addendum ROOT]: what the recorded files say
        from engine_qualification_evidence import verify  # noqa: PLC0415

        paths = sys.argv[2:]
        require(len(paths) == 2 or (len(paths) == 4 and paths[2] == "--addendum"),
                "usage: evidence MANIFEST ROOT [--addendum ADDENDUM_ROOT]")
        summary = verify(Path(paths[0]), Path(paths[1]), Path(paths[3]) if len(paths) == 4 else None)
        sys.stdout.write(json.dumps(summary, indent=2, sort_keys=True) + "\n")
        problems = summary["held"] + summary["examined_nothing"]
        require(not problems, f"{len(problems)} problem(s), every other check passed: " + "; ".join(problems))
    else:
        sys.stdout.write(check(sys.argv[1], sys.argv[2], set(sys.argv[3:])) + "\n")
