# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-lyfv5
# class: U
"""Rehearse the held PG artifacts with throwaway signatures. Never publish them."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import held_pg
import pg_candidate_manifest as pg
from engine_qualification import held_tags

# The newest registered hold. A failed candidate keeps its line, and its tag name is already used.
TAG = max(held_tags(), key=lambda tag: tuple(map(int, tag.removeprefix("engine-service-v").split("."))))


def _check(path: Path) -> str:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if Path(str(path) + ".sha256").read_text(encoding="ascii").split() != [digest, path.name]:
        raise ValueError(f"bad checksum for {path}")
    return digest


def stage(root: Path, arch: str, pair: str, sha: str) -> None:
    if arch == "windows-x64":
        held_pg.stage_windows(root, pair)
    archive = root / pg.filename(arch, pair)
    digest = _check(archive)
    manifest = Path(str(archive) + ".manifest.json")
    manifest.write_bytes(pg.inventory(archive, arch, pair, TAG, sha))
    # Only the filenames imitate the draft. No Sigstore identity or network.
    openssl = r"C:\Program Files\Git\usr\bin\openssl.exe" if os.name == "nt" else "openssl"

    def run(*args: str | Path) -> None:
        subprocess.run([openssl, *args], check=True, timeout=60)

    with tempfile.TemporaryDirectory() as directory:
        key, pub = Path(directory) / "test.key", Path(directory) / "test.pub"
        run("genrsa", "-out", key, "2048")
        run("rsa", "-in", key, "-pubout", "-out", pub)
        files = [archive, manifest]
        for file in files:
            run("dgst", "-sha256", "-sign", key, "-out", str(file) + ".sigstore.json", file)
        if pair == pg.DEFAULT_PAIR:
            held_pg.stage_default(root, arch)
            default = root / f"nexus-pg-{arch}.txz"
            if _check(default) != digest:
                raise ValueError("installer differs from PG19")
            files.append(default)
        for file in files:
            run("dgst", "-sha256", "-verify", pub, "-signature", str(file) + ".sigstore.json", file)
    if manifest.read_bytes() != pg.inventory(archive, arch, pair, TAG, sha) or _check(archive) != digest:
        raise ValueError("staged bytes changed")
    if len(list(root.iterdir())) != (8 if len(files) == 3 else 5):
        raise ValueError("unexpected staged files")
    report = f"{sha} {arch} {pair} sha256 {digest}" + (" + installer" if len(files) == 3 else "")
    sys.stdout.write(report + "\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write(report + "\n")


if __name__ == "__main__":
    if (os.environ["GITHUB_EVENT_NAME"] != "workflow_dispatch"
            or os.environ["GITHUB_REF"] != "refs/heads/develop" or not held_pg.candidate(TAG)):
        raise SystemExit("requires develop dispatch with a registered hold")
    action, platform, variant = sys.argv[1:]
    if action == "configure":
        held_pg.configure(platform, variant, Path(os.environ["GITHUB_ENV"]))
    elif action == "stage":
        stage(Path("dist"), platform, variant, os.environ["GITHUB_SHA"])
    else:
        raise SystemExit("unknown rehearsal step")
