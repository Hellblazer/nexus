"""Candidate inventories must derive from signed bytes and the three matching runtime probes."""
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import pg_candidate_manifest as pg
from tests._module_seam import setattr_in

SHA = "b" * 40
TAG = "engine-service-v1.0.0"
ARCH = "linux-arm64"


def build(root: Path, pair: str, *, duplicate: bool = False, omit: str = "") -> Path:
    version, vector = pair.split("/")
    archive = root / pg.filename(ARCH, pair)
    header = b"\x7fELF\x02\x01" + bytes(12) + b"\xb7\0"
    files = {
        "bin/postgres": header + version.encode(),
        "lib/postgresql/vector.so": header + vector.encode(),
        "lib/postgresql/pg_background.so": header + b"worker",
        "lib/postgresql/pg_trgm.so": header + b"trgm",
        "lib/postgresql/plpgsql.so": header + b"plpgsql",
        "lib/postgresql/dict_snowball.so": header + b"snowball",
        "THIRD-PARTY-NOTICES.txt": (
            f"1. PostgreSQL {version}: test\n2. pgvector v{vector}: test\n3. pg_background v2.0.5: test\n"
        ).encode(),
    }
    if version == "19.0":
        files["lib/postgresql/amcheck.so"] = header + b"amcheck"
        for name in ["amcheck.control", "amcheck--1.0.sql", *(f"amcheck--1.{i}--1.{i+1}.sql" for i in range(5))]:
            files["share/postgresql/extension/" + name] = b"default_version = '1.5'" if name.endswith(".control") else b"sql"
    if omit:
        del files[omit]
    with tarfile.open(archive, "w:xz") as tar:
        for name, data in files.items():
            member = tarfile.TarInfo("bundle/" + name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
            if duplicate and name.endswith("pg_background.so"):
                tar.addfile(member, io.BytesIO(data))
    return archive


def test_duplicate_worker_rejected(tmp_path: Path) -> None:
    pair = "17.12/0.8.7"
    archive = build(tmp_path, pair, duplicate=True)
    with pytest.raises(ValueError, match="duplicate"):
        pg.inventory(archive, ARCH, pair, TAG, SHA)


@pytest.mark.parametrize("failure", ["none", "missing", "pair", "arch", "tag", "commit", "worker", "server", "archive", "signature"])
def test_three_signed_inventories(tmp_path: Path, failure: str) -> None:
    signed = {}
    loaded = {}
    for pair in pg.PAIRS:
        archive = build(tmp_path, pair)
        item = pg.inventory(archive, ARCH, pair, TAG, SHA)
        manifest = Path(str(archive) + ".manifest.json")
        manifest.write_bytes(item)
        Path(str(manifest) + ".sigstore.json").write_bytes(b"fixture")
        signed[manifest.name] = item
        row = json.loads(item)
        loaded[pair] = {"postgres": row["postgres"], **row["modules"]}
    if failure == "missing":
        manifest.unlink()
    elif failure == "server":
        loaded[pair]["postgres"] = "sha256:" + "0" * 64
    elif failure == "worker":
        loaded[pair]["pg_background"] = "sha256:" + "0" * 64
    elif failure == "archive":
        archive.write_bytes(archive.read_bytes() + b"changed")
    elif failure == "signature":
        manifest.write_bytes(b"tampered")
    elif failure in {"tag", "commit", "arch", "pair"}:
        other = {"tag": "engine-service-v1.0.1", "commit": "a" * 40, "arch": "linux-amd64", "pair": pg.PAIRS[0]}
        changed = dict(json.loads(item), **{failure: other[failure]})
        manifest.write_bytes((json.dumps(changed, sort_keys=True, separators=(",", ":")) + "\n").encode())
        signed[manifest.name] = manifest.read_bytes()

    seen = []

    def verify(path: Path, tag: str) -> None:
        assert tag == TAG
        if path.read_bytes() != signed[path.name]:
            raise ValueError("bad signature")
        seen.append(path.name)

    if failure == "none":
        rows = pg.check_matrix(tmp_path, ARCH, TAG, SHA, loaded, verify=verify)
        assert len(rows) == len(set(seen)) == 3
    else:
        with pytest.raises((ValueError, FileNotFoundError)):
            pg.check_matrix(tmp_path, ARCH, TAG, SHA, loaded, verify=verify)


@pytest.mark.parametrize("pair", pg.PAIRS)
def test_archive_identity_is_not_taken_from_filename(tmp_path: Path, pair: str) -> None:
    archive = build(tmp_path, pair)
    wrong = next(p for p in pg.PAIRS if p != pair)
    with pytest.raises(ValueError, match="version"):
        pg.inventory(archive.rename(tmp_path / pg.filename(ARCH, wrong)), ARCH, wrong, TAG, SHA)


def test_wrong_machine_code_rejected(tmp_path: Path) -> None:
    pair = pg.PAIRS[0]
    wrong = "linux-amd64"
    path = build(tmp_path, pair).rename(tmp_path / pg.filename(wrong, pair))
    with pytest.raises(ValueError, match="architecture"):
        pg.inventory(path, wrong, pair, TAG, SHA)


@pytest.mark.parametrize("failure", ["none", "tampered", "wrong_signer", "absent"])
def test_detached_signature_checked_on_the_compared_bytes(tmp_path: Path, failure: str) -> None:
    key = Ed25519PrivateKey.generate()
    trusted = key.public_key()
    loaded = {}
    for pair in pg.PAIRS:
        archive = build(tmp_path, pair)
        data = pg.inventory(archive, ARCH, pair, TAG, SHA)
        row = json.loads(data)
        loaded[pair] = {"postgres": row["postgres"], **row["modules"]}
        manifest = Path(str(archive) + ".manifest.json")
        manifest.write_bytes(data)
        signer = Ed25519PrivateKey.generate() if failure == "wrong_signer" else key
        signature = Path(str(manifest) + ".sigstore.json")
        signature.write_bytes(signer.sign(data))
    if failure == "absent":
        signature.unlink()
    if failure == "tampered":
        manifest.write_bytes(data + b" ")

    def check(path: Path, tag: str) -> None:
        trusted.verify(Path(str(path) + ".sigstore.json").read_bytes(), path.read_bytes())

    if failure == "none":
        assert len(pg.check_matrix(tmp_path, ARCH, TAG, SHA, loaded, verify=check)) == 3
    else:
        with pytest.raises(FileNotFoundError if failure == "absent" else InvalidSignature):
            pg.check_matrix(tmp_path, ARCH, TAG, SHA, loaded, verify=check)


@pytest.mark.parametrize("duplicate", ["pair", "vector"])
def test_cli_rejects_conflicting_measurements(tmp_path: Path, duplicate: str) -> None:
    values = {}
    for pair in pg.PAIRS:
        item = json.loads(pg.inventory(build(tmp_path, pair), ARCH, pair, TAG, SHA))
        values[pair] = {"postgres": item["postgres"], **item["modules"]}
    key = pg.PAIRS[0] if duplicate == "pair" else "vector"
    token = json.dumps(key) + ":"
    path = tmp_path / "loaded.json"
    path.write_text(json.dumps(values).replace(token, token + '"wrong",' + token, 1))
    assert json.loads(path.read_text()) == values
    proc = subprocess.run([sys.executable, pg.__file__, str(tmp_path), "--arch", ARCH, "--tag", TAG,
                           "--commit", SHA, "--check-loaded", str(path)], capture_output=True, text=True)
    assert proc.returncode != 0 and "duplicate measurement" in proc.stderr


def test_cosign_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    setattr_in(monkeypatch, pg, "subprocess.run", lambda args, **options: calls.append((args, options)))
    path = tmp_path / "manifest"
    pg.verify_signature(path, TAG)
    (args, options), = calls
    assert options["check"]
    assert args[:3] == ["cosign", "verify-blob", str(path)]
    assert args[args.index("--bundle") + 1] == str(path) + ".sigstore.json"
    assert args[args.index("--certificate-identity") + 1] == (
        "https://github.com/Hellblazer/nexus/.github/workflows/engine-service-release.yml@refs/tags/" + TAG
    )
    assert args[args.index("--certificate-oidc-issuer") + 1] == "https://token.actions.githubusercontent.com"


@pytest.mark.parametrize("missing", [
    "lib/postgresql/amcheck.so",
    "share/postgresql/extension/amcheck.control",
    "share/postgresql/extension/amcheck--1.0.sql",
    "share/postgresql/extension/amcheck--1.2--1.3.sql",
    "share/postgresql/extension/amcheck--1.4--1.5.sql",
])
def test_no_partial_amcheck_installation(tmp_path: Path, missing: str) -> None:
    pair = "19.0/1.0.0"
    with pytest.raises(ValueError, match="incomplete"):
        pg.inventory(build(tmp_path, pair, omit=missing), ARCH, pair, TAG, SHA)


@pytest.mark.parametrize("pair", pg.PAIRS)
def test_amcheck_is_bound_only_on_19(tmp_path: Path, pair: str) -> None:
    inventory = json.loads(pg.inventory(build(tmp_path, pair), ARCH, pair, TAG, SHA))
    assert ("amcheck" in inventory["modules"]) == pair.startswith("19.")


# What a worker maps besides the extensions: the procedural language, and the English stemmer that every write to
# a table with a to_tsvector('english') column runs (nexus-qouqu.1.20).
SERVER_MODULES = ("plpgsql", "dict_snowball")


@pytest.mark.parametrize("pair", pg.PAIRS)
@pytest.mark.parametrize(("tag", "bound"), [
    ("engine-service-v1.0.4", False), ("engine-service-v0.9.9", False),
    ("engine-service-v1.0.5", True), ("engine-service-v1.1.0", True), ("engine-service-v2.0.0", True),
])
def test_server_modules_join_the_inventory_after_1_0_4(tmp_path: Path, pair: str, tag: str, bound: bool) -> None:
    inventory = json.loads(pg.inventory(build(tmp_path, pair), ARCH, pair, tag, SHA))
    for module in SERVER_MODULES:
        assert (module in inventory["modules"]) == bound
        assert (module in pg.modules_for(pair, tag)) == bound


@pytest.mark.parametrize("pair", pg.PAIRS)
@pytest.mark.parametrize("module", SERVER_MODULES)
def test_a_bundle_without_a_server_module_cannot_be_inventoried_after_1_0_4(
    tmp_path: Path, pair: str, module: str
) -> None:
    archive = build(tmp_path, pair, omit=f"lib/postgresql/{module}.so")
    assert pg.inventory(archive, ARCH, pair, "engine-service-v1.0.4", SHA)
    with pytest.raises(ValueError, match=f"incomplete bundle: missing {module}$"):
        pg.inventory(archive, ARCH, pair, "engine-service-v1.0.5", SHA)


@pytest.mark.parametrize(("change", "message"), [
    ("drop", "missing dict_snowball, plpgsql"), ("add", "unexpected extra"), ("alter", "differs plpgsql"),
])
def test_a_loaded_probe_that_differs_is_refused_by_name(tmp_path: Path, change: str, message: str) -> None:
    tag, loaded = "engine-service-v1.0.5", {}
    for pair in pg.PAIRS:
        archive = build(tmp_path, pair)
        data = pg.inventory(archive, ARCH, pair, tag, SHA)
        manifest = Path(str(archive) + ".manifest.json")
        manifest.write_bytes(data)
        Path(str(manifest) + ".sigstore.json").write_bytes(b"fixture")
        row = json.loads(data)
        loaded[pair] = {"postgres": row["postgres"], **row["modules"]}
    probe = loaded["19.0/1.0.0"]
    if change == "drop":
        del probe["plpgsql"], probe["dict_snowball"]
    elif change == "add":
        probe["extra"] = probe["vector"]
    else:
        probe["plpgsql"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match=f"module mismatch for 19.0/1.0.0: {message}$"):
        pg.check_matrix(tmp_path, ARCH, tag, SHA, loaded, verify=lambda path, tag: None)


def test_modules_for_refuses_a_name_that_is_no_tag() -> None:
    with pytest.raises(ValueError, match="tag"):
        pg.modules_for("19.0/1.0.0", "v1.0.5")
