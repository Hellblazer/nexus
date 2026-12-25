"""Offline behavior of the additional held-tag builds."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import held_pg
import pg_candidate_manifest as pg
from tests._module_seam import setattr_in


@pytest.mark.parametrize("arch", pg.SUFFIX)
@pytest.mark.parametrize("pair", pg.PAIRS)
def test_variants(tmp_path: Path, arch: str, pair: str) -> None:
    output = tmp_path / "env"
    held_pg.configure(arch, pair, output)
    env = dict(line.split("=", 1) for line in output.read_text().splitlines())
    artifact = env.pop("PG_ARTIFACT", env["ASSET"])
    assert artifact == ("nexus-pg-" + arch if pair.startswith("19.") else pg.filename(arch, pair)[:-4])
    assert env == {"PG_VERSION": pair.split("/")[0], "PGVECTOR_VERSION": "v" + pair.split("/")[1],
                   "PG_BACKGROUND_VERSION": "v2.0.5", "ASSET": pg.filename(arch, pair)[:-4]}
    if arch == "windows-x64":
        (tmp_path / "nexus-pg-windows-x64.txz").write_bytes(b"packed")
        (tmp_path / "nexus-pg-windows-x64.txz.sha256").write_text("old")
        held_pg.stage_windows(tmp_path, pair)
        asset = pg.filename(arch, pair)
        assert (tmp_path / asset).read_bytes() == b"packed"
        assert (tmp_path / (asset + ".sha256")).read_text() == hashlib.sha256(b"packed").hexdigest() + "  " + asset + "\n"


def test_workflow_only_expands_held_tags() -> None:
    jobs = yaml.safe_load((Path(held_pg.__file__).parents[1] / ".github/workflows/engine-service-release.yml").read_text(encoding="utf-8"))["jobs"]
    for suffix in ("", "-windows"):
        job = jobs["build-publish-pg-bundle" + suffix]
        variants = job["strategy"]["matrix"]["variant"]
        assert "needs.create-release.outputs.mode == 'held'" in variants
        assert json.loads(variants.split("'")[3]) == list(pg.PAIRS)
        assert json.loads(variants.split("'")[5]) == ["default"]
        restore = next(s for s in job["steps"] if s.get("id") == "pg-bundle-cache")
        assert restore["if"] == "matrix.variant == 'default'"
        commands = [s.get("run", "") for s in job["steps"]]
        assert any("held_pg.py sign" in c for c in commands)
        assert any("manifest.json.sigstore.json" in c and "gh release upload" in c for c in commands)


@pytest.mark.parametrize("failure", ["none", "verify", "changed"])
@pytest.mark.parametrize("pair", pg.PAIRS)
def test_inventory_signing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str, pair: str) -> None:
    from tests.scripts.test_pg_candidate_manifest import ARCH, SHA, TAG, build  # noqa: PLC0415

    archive = build(tmp_path, pair)
    Path(str(archive) + ".sigstore.json").write_bytes(b"archive signature")
    expected = pg.inventory(archive, ARCH, pair, TAG, SHA)
    calls = []

    def sign(args: list[str], *, check: bool, timeout: int) -> None:
        assert check and timeout > 0 and args[:2] == ["cosign", "sign-blob"]
        assert Path(args[2]).read_bytes() == expected
        Path(args[args.index("--bundle") + 1]).write_bytes(b"fixture")
        calls.append("sign")

    def verify(path: Path, tag: str) -> None:
        assert tag == TAG and path.read_bytes() == expected
        assert Path(str(path) + ".sigstore.json").read_bytes() == b"fixture"
        calls.append("verify")
        if failure == "verify":
            raise ValueError("untrusted")
        if failure == "changed":
            archive.write_bytes(archive.read_bytes() + b"changed")

    setattr_in(monkeypatch, held_pg, "subprocess.run", sign)
    monkeypatch.setattr(held_pg, "verify_signature", verify)
    if failure == "none":
        held_pg.sign(tmp_path, ARCH, pair, TAG, SHA)
    else:
        with pytest.raises(ValueError, match="untrusted|changed while signing"):
            held_pg.sign(tmp_path, ARCH, pair, TAG, SHA)
    assert calls == ["sign", "verify"]
    default = tmp_path / f"nexus-pg-{ARCH}.txz"
    if failure == "none" and pair == "19.0/1.0.0":
        assert default.read_bytes() == archive.read_bytes()
        assert Path(str(default) + ".sigstore.json").read_bytes() == b"archive signature"
    else:
        assert not default.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Unix release step uses system Bash")
@pytest.mark.parametrize("mode,variant", [("ordinary", "default"), ("held", "17.12/1.0.0"), ("held", "19.0/1.0.0")])
def test_upload_on_system_bash(mode: str, variant: str) -> None:
    jobs = yaml.safe_load((Path(held_pg.__file__).parents[1] / ".github/workflows/engine-service-release.yml").read_text(encoding="utf-8"))["jobs"]
    steps = jobs["build-publish-pg-bundle"]["steps"]
    upload = next(s["run"] for s in steps if "gh release upload" in s.get("run", ""))
    upload = upload.replace("${{ matrix.variant }}", variant).replace(
        "${{ needs.create-release.outputs.mode == 'ordinary' && '--clobber' || '' }}",
        "--clobber" if mode == "ordinary" else "",
    )
    upload = upload.replace("${{ matrix.target.arch }}", "linux-arm64")
    cmd = 'gh() { printf "%s\\n" "$@"; }\n' + upload
    result = subprocess.run(["/bin/bash", "-c", cmd], check=True, capture_output=True, text=True,
                            env={"ASSET": "probe", "GITHUB_REF_NAME": "test"})
    expected = ["release", "upload", "test"]
    if mode == "ordinary":
        expected.append("--clobber")
    expected.extend(["dist/probe.txz", "dist/probe.txz.sha256", "dist/probe.txz.sigstore.json"])
    if variant != "default":
        expected.extend(["dist/probe.txz.manifest.json", "dist/probe.txz.manifest.json.sigstore.json"])
    if variant == "19.0/1.0.0":
        expected.extend("dist/nexus-pg-linux-arm64.txz" + suffix for suffix in ("", ".sha256", ".sigstore.json"))
    assert result.stdout.splitlines() == expected


@pytest.mark.parametrize("arch", pg.SUFFIX)
def test_default_uses_verified_candidate_bytes(tmp_path: Path, arch: str) -> None:
    archive = tmp_path / pg.filename(arch, "19.0/1.0.0")
    archive.write_bytes(b"qualified")
    signature = Path(str(archive) + ".sigstore.json")
    signature.write_bytes(b"detached signature")
    held_pg.stage_default(tmp_path, arch)
    default = tmp_path / f"nexus-pg-{arch}.txz"
    assert default.read_bytes() == archive.read_bytes() == b"qualified"
    assert Path(str(default) + ".sigstore.json").read_bytes() == signature.read_bytes()
    assert Path(str(default) + ".sha256").read_text(encoding="utf-8").split() == [
        hashlib.sha256(b"qualified").hexdigest(), default.name,
    ]
    with pytest.raises(FileExistsError):
        held_pg.stage_default(tmp_path, arch)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS tar copies extended attributes by default")
def test_mac_release_tar_has_only_bundle_root(tmp_path: Path) -> None:
    import tarfile  # noqa: PLC0415

    jobs = yaml.safe_load((Path(held_pg.__file__).parents[1] / ".github/workflows/engine-service-release.yml").read_text(encoding="utf-8"))["jobs"]
    step = next(s for s in jobs["build-publish-pg-bundle"]["steps"] if s.get("name") == "Package .txz")
    bundle = tmp_path / "bundle"
    (bundle / "bin").mkdir(parents=True)
    subprocess.run(["xattr", "-w", "org.nexus.fixture", "metadata", bundle], check=True)
    for command in ("initdb", "pg_config"):
        binary = bundle / "bin" / command
        binary.write_text('#!/bin/sh\necho "$GITHUB_WORKSPACE/bundle/share"\n', encoding="utf-8")
        binary.chmod(0o755)
    control = bundle / "share/extension"
    control.mkdir(parents=True)
    for ext in ("vector", "pg_trgm", "pg_background", "amcheck"):
        (control / f"{ext}.control").touch()
    env = {"GITHUB_WORKSPACE": str(tmp_path), "ASSET": "pg", "PATH": "/usr/bin:/bin", "PG_VERSION": "19.0"}
    subprocess.run(["/bin/bash", "-c", step["run"]], cwd=tmp_path, env=env, check=True, timeout=20)
    with tarfile.open(tmp_path / "dist/pg.txz") as tar:
        assert {Path(item.name).parts[0] for item in tar} == {"bundle"}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows release upload uses PowerShell")
@pytest.mark.parametrize("variant", ["default", *pg.PAIRS])
def test_windows_archive_upload(variant: str) -> None:
    jobs = yaml.safe_load((Path(held_pg.__file__).parents[1] / ".github/workflows/engine-service-release.yml").read_text(encoding="utf-8"))["jobs"]
    steps = jobs["build-publish-pg-bundle-windows"]["steps"]
    upload = next(s["run"] for s in steps if "gh release upload" in s.get("run", ""))
    default = "nexus-pg-windows-x64.txz"
    ordinary = variant == "default"
    asset = default if ordinary else pg.filename("windows-x64", variant)
    upload = upload.replace("${{ matrix.variant }}", variant).replace(
        "${{ needs.create-release.outputs.mode == 'ordinary' && '--clobber' || '' }}",
        "--clobber" if ordinary else "",
    )
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        "function gh { ConvertTo-Json -Compress -InputObject $args }\n"
        f"$env:ASSET='{asset[:-4]}'\n$env:GITHUB_REF_NAME='fixture'\n" + upload
    )
    result = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", script],
                            check=True, capture_output=True, text=True, timeout=20)
    expected = ["release", "upload", "fixture"]
    if ordinary:
        expected.append("--clobber")
    for name in [asset, default] if variant == "19.0/1.0.0" else [asset]:
        expected.extend(f"dist/{name}{suffix}" for suffix in ("", ".sha256", ".sigstore.json"))
        if name != default:
            expected.extend(f"dist/{name}{suffix}" for suffix in (".manifest.json", ".manifest.json.sigstore.json"))
    assert [arg.replace(chr(92), "/") for arg in json.loads(result.stdout)] == expected


@pytest.mark.parametrize("arch", ["linux-arm64", "linux-amd64"])
def test_linux_held_smoke_finds_one_qualified_artifact(tmp_path: Path, arch: str) -> None:
    jobs = yaml.safe_load((Path(held_pg.__file__).parents[1] / ".github/workflows/engine-service-release.yml").read_text(encoding="utf-8"))["jobs"]
    consumer = jobs["smoke-native-data-move"]
    name = next(s["with"]["name"] for s in consumer["steps"] if s.get("with", {}).get("path") == "pgdist")
    wanted = name.replace("${{ matrix.arch }}", arch)
    assets = {}
    for index, pair in enumerate(pg.PAIRS):
        output = tmp_path / str(index)
        held_pg.configure(arch, pair, output)
        env = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
        artifact = env.get("PG_ARTIFACT", env["ASSET"])
        assert artifact not in assets
        assets[artifact] = pair
    assert assets[wanted] == "19.0/1.0.0"
