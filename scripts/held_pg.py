# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: RDR-272 held PG variants
# class: U
"""Stage and sign additional PG archives only for an explicitly held tag."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

from engine_qualification import candidate
from pg_candidate_manifest import DEFAULT_PAIR, filename, inventory, verify_signature


def configure(arch: str, pair: str, output: Path) -> None:
    name = filename(arch, pair)
    version, vector = pair.split("/")
    with output.open("a", encoding="utf-8") as env:
        if pair == DEFAULT_PAIR:
            # The native smoke consumers download the platform artifact by its stable name.
            env.write(f"PG_ARTIFACT=nexus-pg-{arch}\n")
        env.write(f"ASSET={name[:-4]}\nPG_VERSION={version}\nPGVECTOR_VERSION=v{vector}\nPG_BACKGROUND_VERSION=v2.0.5\n")


def stage_windows(root: Path, pair: str) -> None:
    source = root / "nexus-pg-windows-x64.txz"
    target = root / filename("windows-x64", pair)
    if target.exists():
        raise FileExistsError(target)
    source.rename(target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    Path(str(target) + ".sha256").write_text(f"{digest}  {target.name}\n", encoding="ascii")
    Path(str(source) + ".sha256").unlink()


def stage_default(root: Path, arch: str) -> None:
    """Publish the checked PG19 bytes twice. Cosign binds the blob, not its filename."""
    archive = root / filename(arch, DEFAULT_PAIR)
    default = root / f"nexus-pg-{arch}.txz"
    data = archive.read_bytes()
    signature = Path(str(archive) + ".sigstore.json").read_bytes()
    with default.open("xb") as stream:
        stream.write(data)
    with Path(str(default) + ".sigstore.json").open("xb") as stream:
        stream.write(signature)
    with Path(str(default) + ".sha256").open("x", encoding="ascii", newline="\n") as stream:
        stream.write(f"{hashlib.sha256(data).hexdigest()}  {default.name}\n")


def sign(root: Path, arch: str, pair: str, tag: str, commit: str) -> None:
    archive = root / filename(arch, pair)
    blob = inventory(archive, arch, pair, tag, commit)
    manifest = Path(str(archive) + ".manifest.json")
    with manifest.open("xb") as stream:
        stream.write(blob)
    bundle = str(manifest) + ".sigstore.json"
    subprocess.run(["cosign", "sign-blob", str(manifest), "--new-bundle-format", "--bundle", bundle],
                   check=True, timeout=120)
    verify_signature(manifest, tag)
    if manifest.read_bytes() != blob or inventory(archive, arch, pair, tag, commit) != blob:
        raise ValueError("candidate changed while signing")
    if pair == DEFAULT_PAIR:
        stage_default(root, arch)


if __name__ == "__main__":
    action, platform, variant = sys.argv[1:]
    tag_name = os.environ["GITHUB_REF_NAME"]
    if (os.environ["GITHUB_EVENT_NAME"] != "push" or os.environ["GITHUB_REF"] != "refs/tags/" + tag_name
            or not candidate(tag_name)):
        raise SystemExit("candidate requires an explicitly held tag push")
    if action == "configure":
        configure(platform, variant, Path(os.environ["GITHUB_ENV"]))
    elif action == "stage" and platform == "windows-x64":
        stage_windows(Path("dist"), variant)
    elif action == "sign":
        sign(Path("dist"), platform, variant, tag_name, os.environ["GITHUB_SHA"])
    else:
        raise SystemExit("unexpected candidate action")
