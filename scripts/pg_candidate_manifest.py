# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: RDR-272 PostgreSQL qualification inputs
# class: U
"""Inventory a candidate before signing, or verify all three signed inventories from a draft directory."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import BinaryIO

PAIRS = ("17.12/0.8.7", "17.12/1.0.0", "19.0/1.0.0")
#: The pair a held release also ships under the unversioned installer name, ``nexus-pg-<arch>.txz``.
DEFAULT_PAIR = "19.0/1.0.0"
SUFFIX = {"mac-arm64": ".dylib", "linux-amd64": ".so", "linux-arm64": ".so", "windows-x64": ".dll"}
MODULES = ("vector", "pg_background", "pg_trgm")


#: What a worker maps that is neither the server nor an extension: PostgreSQL's procedural language, and the English
#: stemmer behind ``to_tsvector('english', ...)``, which an update of ``nexus.chunks`` recomputes.
SERVER_MODULES = ("plpgsql", "dict_snowball")
#: The last tag whose signed inventories name neither. ``engine_qualification_addendum`` accepts its ``plpgsql``
#: digests by name (T2 nexus/sam-ruling-rdr272-f16-deadline-plpgsql-2026-12-29).
LAST_TAG_WITHOUT_SERVER_MODULES = (1, 0, 4)


def modules_for(pair: str, tag: str) -> tuple[str, ...]:
    """The modules ``tag``'s signed inventory binds for ``pair``.

    PG 17 keeps its existing inventory; physical GIN verification starts at PG 19. Every inventory after
    engine-service-v1.0.4 also binds :data:`SERVER_MODULES`.
    """
    match = re.fullmatch(r"engine-service-v(\d+)\.(\d+)\.(\d+)", tag)
    if match is None:
        raise ValueError("wrong tag")
    modules = (*MODULES, "amcheck") if pair.startswith("19.") else MODULES
    after = tuple(map(int, match.groups())) > LAST_TAG_WITHOUT_SERVER_MODULES
    return (*modules, *SERVER_MODULES) if after else modules


def filename(arch: str, pair: str) -> str:
    if arch not in SUFFIX or pair not in PAIRS:
        raise ValueError("unsupported platform or database pair")
    version, vector = pair.split("/")
    return f"nexus-pg-{arch}-pg{version}-vector{vector}-pgbg2.0.5.txz"


def _platform(header: bytes) -> str:
    if header[:6] == b"\x7fELF\x02\x01":
        return {62: "linux-amd64", 183: "linux-arm64"}.get(int.from_bytes(header[18:20], "little"), "")
    if header[:8] == bytes.fromhex("cffaedfe0c000001"):
        return "mac-arm64"
    if header.startswith(b"MZ") and len(header) >= 64:
        pos = int.from_bytes(header[60:64], "little")
        if header[pos:pos + 6] == b"PE\0\0\x64\x86":
            return "windows-x64"
    return ""


def _stream_hash(stream: BinaryIO) -> str:
    # The macOS runner can resolve python3 to Apple's Python 3.9.
    digest = hashlib.sha256()
    while block := stream.read(1024 * 1024):
        digest.update(block)
    return digest.hexdigest()


def inventory(archive: Path, arch: str, pair: str, tag: str, commit: str) -> bytes:
    """Bind one immutable archive and its server and module bytes to a tag and source revision."""
    if archive.name != filename(arch, pair) or not re.fullmatch(r"engine-service-v\d+\.\d+\.\d+", tag):
        raise ValueError("wrong archive name or tag")
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("invalid source commit")
    version, vector = pair.split("/")
    server = "bin/postgres.exe" if arch == "windows-x64" else "bin/postgres"
    files = {server: "postgres", "THIRD-PARTY-NOTICES.txt": "versions"}
    modules = modules_for(pair, tag)
    if "amcheck" in modules:
        # Require the pinned extension's entire path from its base script to 1.5.
        for name in ("amcheck.control", "amcheck--1.0.sql", *(f"amcheck--1.{i}--1.{i+1}.sql" for i in range(5))):
            files[f"share/postgresql/extension/{name}"] = name
    for module in modules:
        for lib in ("lib", "lib/postgresql"):
            files[f"{lib}/{module}{SUFFIX[arch]}"] = module
    hashes = {}
    with archive.open("rb") as stream:
        digest = _stream_hash(stream)
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r|xz") as tar:
            for member in tar:
                path = PurePosixPath(member.name)
                if not path.parts or path.parts[0] != "bundle" or ".." in path.parts or "\\" in member.name:
                    raise ValueError("invalid bundle path")
                key = files.get(str(path.relative_to("bundle")))
                if key is None:
                    continue
                if not member.isfile() or key in hashes or not 0 < member.size <= 128 * 1024 * 1024:
                    raise ValueError(f"invalid or duplicate {key}")
                source = tar.extractfile(member)
                if source is None:
                    raise ValueError(f"missing {key}")
                data = source.read()
                if key == "versions":
                    for name, want in (("PostgreSQL", version), ("pgvector", "v" + vector), ("pg_background", "v2.0.5")):
                        if re.findall(rf"^\d+\. {name} ([^:]+):", data.decode(), re.M) != [want]:
                            raise ValueError(f"unexpected {name} version")
                elif key == "amcheck.control":
                    if re.findall(r"^\s*default_version\s*=\s*'([^']+)'", data.decode(), re.M) != ["1.5"]:
                        raise ValueError("unexpected amcheck version")
                elif not key.endswith(".sql") and _platform(data) != arch:
                    raise ValueError(f"wrong architecture for {key}")
                hashes[key] = "sha256:" + hashlib.sha256(data).hexdigest()
        stream.seek(0)
        if _stream_hash(stream) != digest:
            raise ValueError("archive changed during inspection")
    if absent := set(files.values()) - hashes.keys():
        raise ValueError(f"incomplete bundle: missing {', '.join(sorted(absent))}")
    record = {"tag": tag, "commit": commit, "arch": arch, "pair": pair, "pg_background": "2.0.5",
              "asset": archive.name, "digest": "sha256:" + digest, "postgres": hashes["postgres"],
              "modules": {k: hashes[k] for k in modules}}
    return (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()


def verify_signature(path: Path, tag: str) -> None:
    """Trust only the release workflow running on this exact tag."""
    identity = "https://github.com/Hellblazer/nexus/.github/workflows/engine-service-release.yml@refs/tags/"
    subprocess.run(["cosign", "verify-blob", str(path), "--new-bundle-format",
                    "--bundle", str(path) + ".sigstore.json", "--certificate-identity", identity + tag,
                    "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com"],
                   check=True, timeout=90)


def _differences(measured: dict, wanted: dict) -> str:
    """Name what a measured module set lacks, adds or holds other bytes for."""
    parts = (("missing", wanted.keys() - measured.keys()), ("unexpected", measured.keys() - wanted.keys()),
             ("differs", {name for name in wanted.keys() & measured.keys() if wanted[name] != measured[name]}))
    return "; ".join(f"{word} {', '.join(sorted(names))}" for word, names in parts if names)


def check_matrix(root: Path, arch: str, tag: str, commit: str, loaded: dict[str, dict[str, str]],
                 *, verify: Callable[[Path, str], None] = verify_signature) -> dict[str, dict]:
    """Compare signed archive inventories with independent fresh-session module measurements."""
    if set(loaded) != set(PAIRS):
        raise ValueError("expected all three module probes")
    rows = {}
    for pair in PAIRS:
        archive = root / filename(arch, pair)
        manifest = Path(str(archive) + ".manifest.json")
        with tempfile.TemporaryDirectory() as tmp:
            # Verify the exact bytes compared, even if a different file replaces the original path.
            snapshot = Path(tmp) / manifest.name
            data = manifest.read_bytes()
            snapshot.write_bytes(data)
            Path(str(snapshot) + ".sigstore.json").write_bytes(Path(str(manifest) + ".sigstore.json").read_bytes())
            verify(snapshot, tag)
        if data != inventory(archive, arch, pair, tag, commit):
            raise ValueError(f"manifest mismatch for {pair}")
        row = json.loads(data)
        wanted = {"postgres": row["postgres"], **row["modules"]}
        if loaded[pair] != wanted:
            measured = loaded[pair] if isinstance(loaded[pair], dict) else {}
            raise ValueError(f"loaded server or module mismatch for {pair}: {_differences(measured, wanted)}")
        rows[pair] = row
    return rows


def _unique_measurements(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate measurement key")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--arch", choices=SUFFIX, required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--commit", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inventory", choices=PAIRS)
    mode.add_argument("--check-loaded", type=Path)
    args = parser.parse_args()
    if args.inventory:
        asset = args.root / filename(args.arch, args.inventory)
        payload = inventory(asset, args.arch, args.inventory, args.tag, args.commit)
        with Path(str(asset) + ".manifest.json").open("xb") as output:
            output.write(payload)
    else:
        loaded = json.loads(args.check_loaded.read_bytes(), object_pairs_hook=_unique_measurements)
        check_matrix(args.root, args.arch, args.tag, args.commit, loaded)
