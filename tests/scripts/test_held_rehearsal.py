# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise the held release workflow without a release, token or network."""
import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

import engine_qualification as qualification
import rehearse_held_pg as rehearsal
from tests.scripts.test_pg_candidate_manifest import ARCH, SHA, build
from tests.test_windows_release_legs_workflow import _eval_if

from tests.scripts.test_promote_engine_release_sh import SCRIPT, WINDOWS_ASSETS, _all_assets, _stub_gh

#: The highest-versioned registered hold, so registering a successor needs no edit here.
TAG = max(qualification.held_tags(), key=lambda tag: tuple(int(n) for n in tag.rsplit("-v", 1)[1].split(".")))
WORKFLOW = SCRIPT.parents[1] / ".github/workflows/engine-service-release.yml"


def test_rehearsal_dispatch_isolated():
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = doc[True]
    assert set(triggers) == {"workflow_dispatch", "push"}
    assert triggers["workflow_dispatch"]["inputs"]["rehearse_held"]["default"] is False
    jobs = doc["jobs"]
    job = jobs["rehearse-held"]
    assert job["if"] == ("github.event_name == 'workflow_dispatch' && inputs.rehearse_held && "
                         "github.ref == 'refs/heads/develop' && github.actor == 'Hellblazer'")
    win = jobs["rehearse-held-windows"]
    for leg in [win, job]:
        assert _eval_if(leg["if"], switch="on", rehearsal=True)
        assert not _eval_if(leg["if"], switch="on", rehearsal=False)
        assert not _eval_if(leg["if"], switch="on", rehearsal=True, event="push")
        assert not _eval_if(leg["if"], switch="on", rehearsal=True, ref="refs/tags/" + TAG)
    assert not _eval_if(win["if"], switch="off", rehearsal=True)
    assert win["runs-on"] == "win-release"
    assert win["strategy"]["matrix"]["variant"] == job["strategy"]["matrix"]["variant"]
    assert win["permissions"] == job["permissions"]
    assert job["permissions"] == {"contents": "read"}
    for name in ("jooq-codegen", "build-publish-pg-bundle", "build-publish-pg-bundle-windows"):
        cond = jobs[name]["if"]
        ok = {"create-release": "skipped"}
        assert not _eval_if(cond, switch="on", results=ok, rehearsal=True)
        assert not _eval_if(cond, switch="on", results=ok, ref="refs/tags/" + TAG)
        assert _eval_if(cond, switch="on", results=ok, ref="refs/tags/" + TAG, event="push")
        assert _eval_if(cond, switch="on", results=ok)
    assert "github.event_name == 'push'" in jobs["create-release"]["if"]
    assert "refs/tags/engine-service-v" in jobs["promote-release"]["if"]
    assert "needs.create-release.result == 'success'" in jobs["promote-release"]["if"]
    assert "needs.jooq-codegen.result == 'success'" in jobs["build-publish"]["if"]
    for forbidden in ("secrets.", "id-token", "gh release", "upload-artifact", "apple-signing", "cosign"):
        assert forbidden not in str([job, win])
    matrix = job["strategy"]["matrix"]
    assert set(matrix["variant"]) == {"17.12/0.8.7", "17.12/1.0.0", "19.0/1.0.0"}
    assert {t["arch"] for t in matrix["target"]} == {"linux-amd64", "linux-arm64", "mac-arm64"}
    runs = [s.get("run") for s in job["steps"] + win["steps"]]
    for suffix in ("", "-windows"):
        for step in jobs["build-publish-pg-bundle" + suffix]["steps"]:
            if step.get("name") in ("Build PG + pgvector bundle (cache miss only)", "Package .txz"):
                assert step["run"] in runs


@pytest.mark.skipif(os.name == "nt", reason="Bash promotion gate on Linux")
@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_staged_held_count(tmp_path, delta):
    root = tmp_path / "draft"
    root.mkdir()
    names = _all_assets() + WINDOWS_ASSETS
    for arch in ("linux-arm64", "linux-amd64", "mac-arm64", "windows-x64"):
        for pair in ("17.12-vector0.8.7", "17.12-vector1.0.0", "19.0-vector1.0.0"):
            for side in ("", ".sha256", ".sigstore.json", ".manifest.json", ".manifest.json.sigstore.json"):
                names.append(f"nexus-pg-{arch}-pg{pair}-pgbg2.0.5.txz{side}")
    if delta == -1:
        names.pop()
    elif delta == 1:
        names.append("unexpected")
    for name in names:
        (root / name).write_bytes(b"fixture")
    assets = [{"name": p.name, "digest": "sha256:" + "a" * 64, "state": "uploaded"} for p in root.iterdir()]
    assert len(assets) == 96 + delta
    (tmp_path / "draft.json").write_text(json.dumps(dict(id=42, draft=True, tag_name=TAG, assets=assets)), encoding="utf-8")
    bindir, log = _stub_gh(tmp_path, [a["name"] for a in assets])
    gh = bindir / "gh"
    gh.write_text(gh.read_text(encoding="utf-8").replace('case "$1 $2" in', """
case "$*" in
  *databaseId*) echo 42; exit;;
  "api repos/owner/repo/releases/42") cat "$FIXTURE/draft.json"; exit;;
  "api repos/owner/repo/commits/develop "*) echo no-approval; exit;;
esac
case "$1 $2" in"""), encoding="utf-8")
    summary = tmp_path / "summary"
    env = dict(PATH=f"{bindir}:{os.environ['PATH']}", FIXTURE=str(tmp_path),
               GITHUB_EVENT_NAME="push", GITHUB_REF_NAME=TAG, GITHUB_SHA="b" * 40,
               GITHUB_STEP_SUMMARY=str(summary))
    result = subprocess.run(["bash", str(SCRIPT), TAG, "owner/repo", "on"], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert "release edit" not in log.read_text(encoding="utf-8") and "PATCH" not in log.read_text(encoding="utf-8")
    if delta:
        assert "incomplete or invalid draft" in result.stderr
        assert not summary.exists()
    else:
        assert "invalid evidence revision" in result.stderr
        assert set(json.loads(summary.read_text(encoding="utf-8").split("```json")[1].split("```")[0])["assets"]) == set(names)


@pytest.mark.parametrize("pair", ["17.12/0.8.7", "17.12/1.0.0", "19.0/1.0.0"])
def test_ephemeral_signing(tmp_path, pair):

    tmp_path = tmp_path / "dist"
    tmp_path.mkdir()
    archive = build(tmp_path, pair)
    side = Path(str(archive) + ".sha256")
    side.write_text("invalid", encoding="ascii")
    with pytest.raises(ValueError, match="checksum"):
        rehearsal.stage(tmp_path, ARCH, pair, SHA)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    side.write_text(f"{digest}  {archive.name}", encoding="ascii")
    rehearsal.stage(tmp_path, ARCH, pair, SHA)
    # The rehearsal names the highest-versioned registered hold.
    assert json.loads(Path(str(archive) + ".manifest.json").read_bytes())["tag"] == TAG
    assert len(list(tmp_path.iterdir())) == (8 if pair.startswith("19.") else 5)
    assert not list(tmp_path.glob("*.key"))


def test_complete_rehearsal_requires_both_matrices():
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert "Held PG rehearsal" in doc["run-name"]
    jobs = doc["jobs"]
    gate = jobs["held-result"]
    assert set(gate["needs"]) == {"rehearse-held", "rehearse-held-windows"}
    assert "always()" in gate["if"]
    assert _eval_if(gate["if"], switch="off", rehearsal=True)
    assert not _eval_if(gate["if"], switch="on", rehearsal=False)
    assert not _eval_if(gate["if"], switch="on", rehearsal=True, ref="refs/tags/" + TAG)
    for leg in gate["needs"]:
        runs = [s.get("run", "") for s in jobs[leg]["steps"]]
        assert sum("rehearse_held_pg.py stage " in run for run in runs) == 1
        assert sum("rehearse_held_pg.py configure " in run for run in runs) == 1
    step, = gate["steps"]
    for posix, windows in [("success", "success"), ("success", "skipped"), ("failure", "success"),
                           ("skipped", "success"), ("success", "cancelled")]:
        command = step["run"].replace("${{ needs.rehearse-held.result }}", posix)
        command = command.replace("${{ needs.rehearse-held-windows.result }}", windows)
        if os.name != "nt":
            result = subprocess.run(["bash", "-e", "-c", command], timeout=10)
            assert (result.returncode == 0) == (posix == windows == "success")


def test_signature_damage_rejected(tmp_path, monkeypatch):
    root = tmp_path / "dist"
    root.mkdir()
    pair = "19.0/1.0.0"
    archive = build(root, pair)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    Path(str(archive) + ".sha256").write_text(f"{digest}  {archive.name}", encoding="ascii")
    original = rehearsal.held_pg.stage_default

    def corrupt(directory, arch):
        original(directory, arch)
        (directory / f"nexus-pg-{arch}.txz.sigstore.json").write_bytes(b"damaged")

    monkeypatch.setattr(rehearsal.held_pg, "stage_default", corrupt)
    with pytest.raises(subprocess.CalledProcessError):
        rehearsal.stage(root, ARCH, pair, SHA)
