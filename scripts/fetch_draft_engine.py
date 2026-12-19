#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: emergency-client-legs-draft-assets; src/nexus/daemon/draft_engine.py
# class: U
"""Fetch the assets of a DRAFT engine release for the gate legs of an emergency patch release.

    uv run python scripts/fetch_draft_engine.py engine-service-vX.Y.Z [--platform linux-amd64] [--dest DIR]

A draft has no public download URL, so this runs the operator's own authenticated ``gh`` once and leaves
the engine archive and the PostgreSQL bundle of one platform, with their sha256 and sigstore sidecars,
in ``.engine-draft/<tag>/`` of the worktree (never ``git add`` it: stage by path). It prints the two
variables that make the legs use it:

    NX_ENGINE_FROM_DRAFT=<tag>   NX_ENGINE_DRAFT_DIR=<that directory>

This is gate-only. The legs still verify the sha256 and the sigstore signature on those bytes, and the
`--acquire` gate on the published bytes is still required before the client tag.

Exit codes: 0 fetched; 2 the draft does not carry every needed asset yet (it names them; run again
when the engine release workflow's upload job has finished); 3 the release is already published (use
it normally); 1 anything else (``gh`` missing, not authenticated, no such release, a digest that does
not match its sidecar).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO = "Hellblazer/nexus"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from nexus.daemon.binary_install import verify_sha256  # noqa: E402
from nexus.daemon.draft_engine import (  # noqa: E402
    DRAFT_MARKER,
    ENGINE_DRAFT_DIR_ENV,
    ENGINE_FROM_DRAFT_ENV,
    required_assets,
)
from nexus.db.pg_bundle import current_platform_tag  # noqa: E402


class FetchError(Exception):
    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


def _gh(gh: str, *args: str) -> str:
    try:
        done = subprocess.run([gh, *args], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        raise FetchError(f"{gh}: not found. Install the GitHub CLI and run `gh auth login`.") from None
    if done.returncode != 0:
        raise FetchError(f"`gh {' '.join(args[:2])}` failed: {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout


def fetch(tag: str, dest: Path, platform_tag: str, *, gh: str = "gh", repo: str = REPO) -> list[str]:
    """Fetch *tag*'s draft assets for *platform_tag* into a fresh *dest*; return the names fetched."""
    if not tag.startswith("engine-service-v"):
        raise FetchError(f"{tag!r} is not an engine-service-v* tag")
    info = json.loads(_gh(gh, "release", "view", tag, "--repo", repo, "--json", "isDraft,assets"))
    if not info.get("isDraft"):
        raise FetchError(
            f"{tag} is published: no draft opt-in is needed, run the legs without {ENGINE_FROM_DRAFT_ENV}.", 3
        )
    attached = {a["name"] for a in info.get("assets", []) if a.get("state", "uploaded") == "uploaded"}
    needed = required_assets(platform_tag)
    absent = [n for n in needed if n not in attached]
    if absent:
        raise FetchError(
            f"draft {tag} does not carry every {platform_tag} asset yet. Missing: {', '.join(absent)}. "
            f"Attached: {', '.join(sorted(attached)) or 'nothing'}. Run this again when the engine "
            "release workflow's uploading jobs have finished.",
            2,
        )
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    patterns = [arg for n in needed for arg in ("--pattern", n)]
    _gh(gh, "release", "download", tag, "--repo", repo, "--dir", str(dest), *patterns)
    gone = [n for n in needed if not (dest / n).is_file()]
    if gone:
        raise FetchError(f"gh did not write {', '.join(gone)} into {dest}")
    for base in (n for n in needed if not n.endswith((".sha256", ".sigstore.json"))):
        try:
            verify_sha256(dest / base, dest / f"{base}.sha256")
        except Exception as exc:
            raise FetchError(f"{base}: {exc}") from exc
    (dest / DRAFT_MARKER).write_text(tag + "\n")
    return list(needed)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tag", help="the draft's engine tag, engine-service-vX.Y.Z")
    ap.add_argument("--platform", default=None, help="platform tag (default: this host's, e.g. linux-amd64)")
    ap.add_argument("--dest", type=Path, default=None, help="directory (default: .engine-draft/<tag> in the worktree)")
    ap.add_argument("--gh", default="gh", help="the GitHub CLI to run")
    ap.add_argument("--repo", default=REPO)
    args = ap.parse_args(argv)
    platform_tag = args.platform or current_platform_tag()
    dest = (args.dest or ROOT / ".engine-draft" / args.tag).resolve()
    try:
        names = fetch(args.tag, dest, platform_tag, gh=args.gh, repo=args.repo)
    except FetchError as exc:
        sys.stderr.write(f"fetch_draft_engine: {exc}\n")
        return exc.code
    print(f"fetched {len(names)} assets of DRAFT release {args.tag} ({platform_tag}) into {dest}:")
    for n in names:
        print(f"  {n}")
    print("\nGate-only. Run the legs with:")
    print(f"  export {ENGINE_FROM_DRAFT_ENV}={args.tag} {ENGINE_DRAFT_DIR_ENV}={dest}")
    print("(the 6e wrapper takes `--engine-from-draft TAG` and looks in .engine-draft/TAG itself)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
