# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: emergency-client-legs-draft-assets; scripts/fetch_draft_engine.py, tests/e2e/lib/engine_draft.sh
# class: A
"""The draft-engine opt-in on the operator's side: the fetch script, the legs' shell check and the 6e verdict.

``scripts/fetch_draft_engine.py`` runs the operator's ``gh``; a fake ``gh`` executable on a fixture
directory stands in for GitHub, so the script, its exit codes and the files it leaves are real. The
fetched directory is then fed to ``install_binary`` (the product side is ``tests/daemon/test_draft_engine.py``).
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from nexus.daemon import binary_install as b
from nexus.daemon import draft_engine as de

ROOT = Path(__file__).resolve().parent.parent
FETCH = ROOT / "scripts" / "fetch_draft_engine.py"
LIB = ROOT / "tests" / "e2e" / "lib" / "engine_draft.sh"
TAG = "engine-service-v0.1.777"
PLATFORM = "linux-amd64"

_FAKE_GH = """#!/usr/bin/env bash
# A fake gh over $FAKE_GH_DIR: view.json answers `release view`, assets/ is what `release download` copies.
set -eu
[ "$1 $2" = "release view" ] && { cat "$FAKE_GH_DIR/view.json"; exit 0; }
[ "$1 $2" = "release download" ] || { echo "fake gh: unexpected $*" >&2; exit 9; }
shift 3
dir="" ; names=()
while [ $# -gt 0 ]; do
  case "$1" in --dir) dir="$2"; shift 2 ;; --pattern) names+=("$2"); shift 2 ;; *) shift ;; esac
done
for n in "${names[@]}"; do cp "$FAKE_GH_DIR/assets/$n" "$dir/$n"; done
"""


def _load_fetch():
    spec = importlib.util.spec_from_file_location("_fetch_draft_engine", FETCH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["_fetch_draft_engine"] = module
    spec.loader.exec_module(module)
    return module


fetch_mod = _load_fetch()


def _txz(payload: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tf:
        info = tarfile.TarInfo("nexus-service")
        info.size = len(payload)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


class _Github:
    """The fake gh's world: a release (draft or not) carrying some assets."""

    def __init__(self, tmp_path: Path) -> None:
        self.dir = tmp_path / "github"
        (self.dir / "assets").mkdir(parents=True)
        self.gh = tmp_path / "gh"
        self.gh.write_text(_FAKE_GH)
        self.gh.chmod(0o755)
        self.names: list[str] = []

    def attach(self, name: str, data: bytes, state: str = "uploaded") -> None:
        (self.dir / "assets" / name).write_bytes(data)
        self.names.append(name)
        self._states = getattr(self, "_states", {})
        self._states[name] = state

    def attach_all(self, payload: bytes = b"DRAFT-ENGINE\n") -> None:
        for base, data in ((b.archive_asset_name(PLATFORM), _txz(payload)), (b.pg_bundle_asset_name(PLATFORM), b"pg")):
            self.attach(base, data)
            self.attach(f"{base}.sha256", f"{hashlib.sha256(data).hexdigest()}  {base}\n".encode())
            self.attach(f"{base}.sigstore.json", b"{}")

    def publish_view(self, *, draft: bool = True) -> None:
        assets = [{"name": n, "state": self._states[n]} for n in self.names]
        (self.dir / "view.json").write_text(json.dumps({"isDraft": draft, "assets": assets}))

    def run(self, dest: Path, *, tag: str = TAG) -> subprocess.CompletedProcess[str]:
        self.publish_view(draft=getattr(self, "draft", True))
        env = {**os.environ, "FAKE_GH_DIR": str(self.dir)}
        return subprocess.run(
            [sys.executable, str(FETCH), tag, "--platform", PLATFORM, "--dest", str(dest), "--gh", str(self.gh)],
            capture_output=True, text=True, env=env, check=False,
        )


@pytest.fixture
def github(tmp_path) -> _Github:
    return _Github(tmp_path)


# ── the fetch script ──────────────────────────────────────────────────────


def test_a_complete_draft_is_fetched_with_its_marker_and_the_opt_in_lines(tmp_path, github):
    github.attach_all()
    dest = tmp_path / "fetched"

    r = github.run(dest)

    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in dest.iterdir()) == sorted([*de.required_assets(PLATFORM), de.DRAFT_MARKER])
    assert (dest / de.DRAFT_MARKER).read_text().strip() == TAG
    assert f"NX_ENGINE_FROM_DRAFT={TAG}" in r.stdout and f"NX_ENGINE_DRAFT_DIR={dest}" in r.stdout
    assert "Gate-only" in r.stdout


def test_what_it_fetched_installs_through_the_product_seam_with_the_gates_running(tmp_path, github, monkeypatch):
    github.attach_all(b"FETCHED-DRAFT-ENGINE\n")
    dest = tmp_path / "fetched"
    assert github.run(dest).returncode == 0
    monkeypatch.setenv(de.ENGINE_FROM_DRAFT_ENV, TAG)
    monkeypatch.setenv(de.ENGINE_DRAFT_DIR_ENV, str(dest))
    seen: list[bytes] = []

    class Checker:
        def check(self, *, asset_bytes: bytes, **_kw) -> None:
            seen.append(asset_bytes)

    installed, _prov = b.install_binary(
        TAG, tmp_path / "cfg", checker=Checker(), download_dir=tmp_path, platform_tag=PLATFORM,
        quiesce=contextlib.nullcontext(),
    )

    assert b"FETCHED-DRAFT-ENGINE" in installed.read_bytes()
    assert len(seen) == 1


@pytest.mark.parametrize(
    "absent",
    [
        pytest.param(b.archive_asset_name(PLATFORM), id="engine-archive-not-attached"),
        pytest.param(b.pg_bundle_asset_name(PLATFORM) + ".sigstore.json", id="pg-bundle-signature-not-attached"),
    ],
)
def test_a_draft_that_is_still_filling_exits_2_naming_what_is_not_attached(tmp_path, github, absent):
    github.attach_all()
    github.names.remove(absent)
    dest = tmp_path / "fetched"

    r = github.run(dest)

    assert r.returncode == 2
    assert absent in r.stderr and "Missing" in r.stderr
    assert not dest.exists(), "nothing half-fetched is left to be mistaken for a draft"


def test_an_asset_still_uploading_does_not_count_as_attached(tmp_path, github):
    github.attach_all()
    name = b.archive_asset_name(PLATFORM)
    github._states[name] = "starter"

    r = github.run(tmp_path / "fetched")

    assert r.returncode == 2 and name in r.stderr


def test_a_published_release_is_not_a_draft_and_says_so(tmp_path, github):
    github.attach_all()
    github.draft = False

    r = github.run(tmp_path / "fetched")

    assert r.returncode == 3
    assert "published" in r.stderr


def test_a_digest_that_does_not_match_its_sidecar_is_refused_at_fetch(tmp_path, github):
    github.attach_all()
    (github.dir / "assets" / b.pg_bundle_asset_name(PLATFORM)).write_bytes(b"changed after it was hashed")

    r = github.run(tmp_path / "fetched")

    assert r.returncode == 1 and "sha256 mismatch" in r.stderr


def test_a_tag_outside_the_engine_namespace_is_refused(tmp_path, github):
    github.attach_all()

    r = github.run(tmp_path / "fetched", tag="v8.10.7")

    assert r.returncode == 1 and "engine-service-v" in r.stderr


# ── the legs' shell check ─────────────────────────────────────────────────


def _check(env_extra: dict[str, str]) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("NX_ENGINE_")}
    env.update(env_extra)
    return subprocess.run(
        ["bash", "-c", f'source "{LIB}"; engine_draft_check || exit $?; echo "NOTE=[$ENGINE_DRAFT_NOTE]"'],
        capture_output=True, text=True, env=env, check=False,
    )


def test_unset_the_check_is_silent_and_the_note_is_empty():
    r = _check({})

    assert r.returncode == 0
    assert "NOTE=[]" in r.stdout and r.stderr == ""


def test_set_with_a_fetched_directory_the_note_and_banner_name_the_draft(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / de.DRAFT_MARKER).write_text(TAG + "\n")

    r = _check({"NX_ENGINE_FROM_DRAFT": TAG, "NX_ENGINE_DRAFT_DIR": str(d)})

    assert r.returncode == 0
    assert f"NOTE=[ [engine from DRAFT release {TAG}, gate-only]]" in r.stdout
    assert f"ENGINE FROM DRAFT RELEASE {TAG}" in r.stderr


@pytest.mark.parametrize(
    "extra, why",
    [
        pytest.param({"NX_ENGINE_FROM_DRAFT": TAG}, "NX_ENGINE_DRAFT_DIR is not", id="no-directory"),
        pytest.param({"NX_ENGINE_FROM_DRAFT": "v8.10.7", "NX_ENGINE_DRAFT_DIR": "/"}, "not an engine-service", id="not-an-engine-tag"),
        pytest.param({"NX_ENGINE_FROM_DRAFT": TAG, "NX_ENGINE_DRAFT_DIR": "/nonexistent-draft"}, "not a directory", id="no-such-dir"),
    ],
)
def test_a_bad_opt_in_returns_2_and_says_why(extra, why):
    r = _check(extra)

    assert r.returncode == 2 and why in r.stderr


def test_a_directory_fetched_for_another_tag_returns_2(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / de.DRAFT_MARKER).write_text("engine-service-v0.1.700\n")

    r = _check({"NX_ENGINE_FROM_DRAFT": TAG, "NX_ENGINE_DRAFT_DIR": str(d)})

    assert r.returncode == 2 and "not a fetched copy" in r.stderr


# ── the 6e driver: environment and verdict ────────────────────────────────


def _driver():
    spec = importlib.util.spec_from_file_location("_ur_for_draft", ROOT / "scripts" / "upgrade_rehearsal.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["_ur_for_draft"] = module
    spec.loader.exec_module(module)
    return module


def _passed(ur, version: str = "8.0.0"):
    steps = [ur.StepResult(name=n, status="ok", exit_code=0, wall_s=1.0) for n in ur.JUDGED_STEPS]
    return ur.build_verdict(
        from_version=version, target="wheel w", steps=steps, findings=[],
        prepare={"verdict": "prepared", "collections": {"a": 60_000}}, floor=1,
    )


def test_a_draft_run_says_so_on_the_passed_line_and_the_default_line_is_unchanged(monkeypatch):
    ur = _driver()
    monkeypatch.delenv("NX_ENGINE_FROM_DRAFT", raising=False)
    plain_verdict = _passed(ur)
    plain = ur.gate_result([plain_verdict])
    monkeypatch.setenv("NX_ENGINE_FROM_DRAFT", TAG)
    drafted_verdict = _passed(ur)

    word, line, code = ur.gate_result([drafted_verdict])

    assert plain[0] == word == "PASSED" and plain[2] == code == 0
    assert plain[1] == f"{ur.GATE_MARK} PASSED: from 8.0.0 to wheel w"
    assert line == f"{plain[1]} [engine from DRAFT release {TAG}, gate-only]"
    assert drafted_verdict["engine_from_draft"] == TAG and "engine_from_draft" not in plain_verdict


def test_the_step_environment_carries_the_tag_and_directory_only_when_opted_in_and_never_a_token(tmp_path, monkeypatch):
    ur = _driver()
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_secret")
    monkeypatch.setenv("GH_TOKEN", "ghs_secret")
    monkeypatch.delenv("NX_ENGINE_FROM_DRAFT", raising=False)
    monkeypatch.setenv("NX_ENGINE_DRAFT_DIR", "/d")
    off = ur.build_env(tmp_path / "home", tmp_path / "config")
    monkeypatch.setenv("NX_ENGINE_FROM_DRAFT", TAG)
    on = ur.build_env(tmp_path / "home", tmp_path / "config")

    assert not any(k.startswith("NX_ENGINE_") for k in off)
    assert on["NX_ENGINE_FROM_DRAFT"] == TAG and on["NX_ENGINE_DRAFT_DIR"] == "/d"
    assert "ghs_secret" not in set(on.values()) | set(off.values())


# ── the legs forward the opt-in and label the verdict ─────────────────────


def test_each_leg_carries_the_opt_in_to_where_the_product_runs_and_labels_its_verdict():
    mvv = (ROOT / "tests/e2e/fresh-install-mvv.sh").read_text()
    run = (ROOT / "tests/e2e/migration-rehearsal/run.sh").read_text()
    rehearse = (ROOT / "tests/e2e/migration-rehearsal/rehearse_package_upgrade.sh").read_text()
    parallel = (ROOT / "tests/e2e/upgrade-rehearsal-parallel.sh").read_text()
    wrapper = (ROOT / "tests/e2e/upgrade-rehearsal.sh").read_text()
    # mvv: the env -i allowlist of _nx() lets the pair through, and both PASSED lines end with the note
    assert 'NX_ENGINE_FROM_DRAFT="$NX_ENGINE_FROM_DRAFT"' in mvv and 'NX_ENGINE_DRAFT_DIR="$NX_ENGINE_DRAFT_DIR"' in mvv
    assert mvv.count("$ENGINE_DRAFT_NOTE") == 2
    # package-upgrade: the fetched files go into the container read-only, a token never does, --acquire refuses it
    assert '-v "$NX_ENGINE_DRAFT_DIR:/draft-engine:ro"' in run
    assert "TOKEN" not in run.split("NX_ENGINE_FROM_DRAFT")[1][:1500]
    assert '--acquire exercises the PUBLISHED artifact: NX_ENGINE_FROM_DRAFT does not apply' in run
    assert "${ENGINE_DRAFT_NOTE:-}" in rehearse
    # 6e: each part gets its own copy, and the wrapper turns the flag into the pair
    assert 'cp -R "$REPO_ROOT/.engine-draft/$DRAFT_TAG"' in parallel
    assert 'NX_ENGINE_DRAFT_DIR="$REPO_ROOT/.engine-draft/$DRAFT_TAG"' in wrapper
