"""Rehearse the tag promotion step offline with exactly the sparse checkout."""
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

import engine_qualification
import pg_candidate_manifest as pg

from tests.scripts.test_promote_engine_release_sh import SCRIPT, WINDOWS_ASSETS, _all_assets, _stub_gh

TAG = "engine-service-v1.0.0"  # failed qualification, stays held
SUCCESSOR = "engine-service-v1.0.1"
SHA = "a" * 40
DIGEST = "sha256:" + "1" * 64
WORKFLOW = SCRIPT.parents[1] / ".github/workflows/engine-service-release.yml"


@pytest.mark.parametrize(("tag", "failure"), [*((TAG, failure) for failure in [
    "second_read_changed", "missing_platform", "missing_amcheck", "wrong_amcheck", "wrong_worker", "wrong_archive", "wrong_inventory", "missing_sidecar", "wrong_engine", "no_windows", "stale_report",
    "missing", "failed", "incomplete", "wrong_bytes", "wrong_commit", "no_review",
    "no_decision", "wrong_decision", "stale_decision", "replaced",
    "missing_evidence", "blank_evidence", "failed_trials", "dispatch", "published", "ok", "other_id",
    "wrong_draft", "wrong_live_id", "tag_moved", "blank_record", "uploading", "no_matrix",
    *(f"divergent_default_{arch}" for arch in pg.SUFFIX),
    *(f"omit_{key}" for key in ("database", "modules", "recovery", "service", "search", "indexes")),
]), *((SUCCESSOR, failure) for failure in [
    "ok", "predecessor_evidence", "predecessor_approval", *(f"divergent_default_{arch}" for arch in pg.SUFFIX),
])])
def test_held_draft(tmp_path: Path, tag: str, failure: str) -> None:
    """Runs against the repository's own policy file, so a tag that is not registered publishes and fails here."""
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    checkout, promote = jobs["promote-release"]["steps"]
    files = checkout["with"]["sparse-checkout"].splitlines()
    release_id = 107 if failure == "other_id" else 42
    should_publish = failure in ("ok", "other_id")
    work, sha = tmp_path, SHA
    if should_publish or failure.startswith("divergent_default_"):
        work, sha = _checkout(tmp_path, [*files, ".github/workflows/engine-service-release.yml"], tag)
    for path in files:
        target = tmp_path / path
        target.parent.mkdir(exist_ok=True)
        shutil.copy2(SCRIPT.parents[1] / path, target)
    bindir, log = _stub_gh(tmp_path, _all_assets() + WINDOWS_ASSETS)
    gh = bindir / "gh"
    gh.write_text(gh.read_text().replace('case "$1 $2" in', """
case "$*" in
    "api repos/owner/repo/commits/develop "*) echo "$REVIEW_SHA"; exit;;
    "api repos/owner/repo/commits/"*) echo "$TAG_SHA"; exit;;
    "api repos/owner/repo/releases/$DRAFT_ID -X PATCH -F draft=false --silent") exit 0;;
    "api repos/owner/repo/releases/$DRAFT_ID")
        if [ -f "$FIXTURE/reread" ] && [ -f "$FIXTURE/replaced.json" ]; then
            cat "$FIXTURE/replaced.json"
        else
            touch "$FIXTURE/reread"
            cat "$FIXTURE/draft.json"
        fi
        exit;;
    *docs/engine-qualifications/"$GITHUB_REF_NAME"/manifest.json?ref="$REVIEW_SHA "*) cat "$FIXTURE/manifest.json"; exit;;
    *docs/engine-qualifications/"$GITHUB_REF_NAME"/approval.json?ref="$REVIEW_SHA "*) cat "$FIXTURE/approval.json"; exit;;
    *databaseId*) echo "$DRAFT_ID"; exit;;
esac
case "$1 $2" in"""))
    assets = {name: "sha256:" + hashlib.sha256(name.encode()).hexdigest() for name in _all_assets()}
    assets["nexus-service-linux-arm64"] = DIGEST
    rows = {p: {"engine": DIGEST, "result": "pass"} for p in ["17/0.8.7", "17/1.0.0", "19/1.0.0"]}
    for pair, row in rows.items():
        row["evidence"] = {key: f"nexus/reviewed-{pair}-{key}" for key in
                           ("database", "modules", "recovery", "service", "search", "indexes")}
    if failure == "missing_evidence":
        del rows["17/0.8.7"]["evidence"]
    if failure == "blank_evidence":
        rows["17/1.0.0"]["evidence"]["modules"] = "   "
    if failure.startswith("omit_"):
        del rows["19/1.0.0"]["evidence"][failure.removeprefix("omit_")]
    if failure == "failed_trials":
        rows["19/1.0.0"]["evidence"] = {}
    manifest = {"tag": tag, "commit": sha, "draft": release_id, "assets": assets, "linux-arm64": rows,
                "nexus-qouqu.1.1": "pass", "nexus-qouqu.1.9": "pass"}
    assets.update(dict.fromkeys(WINDOWS_ASSETS, DIGEST))
    for arch in pg.SUFFIX:
        engine = "nexus-service-" + arch + (".txz" if arch == "windows-x64" else "")
        platform = manifest.setdefault(arch, {})
        for pair in pg.PAIRS:
            label = pair.replace("17.12/", "17/").replace("19.0/", "19/")
            row = platform.setdefault(label, {"result": "pass", "evidence": dict(rows["17/0.8.7"].get("evidence", {}))})
            asset = pg.filename(arch, pair)
            archive = "sha256:" + hashlib.sha256(asset.encode()).hexdigest()
            inventory = {"asset": asset, "digest": archive, "postgres": DIGEST, "modules": dict.fromkeys((*pg.MODULES, "amcheck") if pair.startswith("19.") else pg.MODULES, DIGEST),
                         "arch": arch, "pair": pair, "tag": tag, "commit": sha, "pg_background": "2.0.5"}
            digest = hashlib.sha256((json.dumps(inventory, sort_keys=True, separators=(",", ":")) + "\n").encode())
            assets[asset] = archive
            assets[asset + ".manifest.json"] = "sha256:" + digest.hexdigest()
            for suffix in (".sha256", ".sigstore.json", ".manifest.json.sigstore.json"):
                assets[asset + suffix] = DIGEST
            row.update(inventory=inventory, loaded={"postgres": DIGEST, **inventory["modules"]},
                       engine=assets[engine])
        if failure != f"divergent_default_{arch}":
            assets[f"nexus-pg-{arch}.txz"] = assets[pg.filename(arch, "19.0/1.0.0")]
    if failure == "missing_platform":
        del manifest["mac-arm64"]
    if failure == "missing_amcheck":
        del row["loaded"]["amcheck"]
    if failure == "wrong_amcheck":
        row["loaded"]["amcheck"] = "sha256:" + "8" * 64
    if failure == "wrong_worker":
        row["loaded"]["pg_background"] = "sha256:" + "2" * 64
    if failure == "wrong_archive":
        assets[asset] = assets[f"nexus-pg-{arch}.txz"] = DIGEST
    if failure == "wrong_inventory":
        assets[asset + ".manifest.json"] = DIGEST
    if failure == "missing_sidecar":
        del assets[asset + ".manifest.json.sigstore.json"]
    if failure == "wrong_engine":
        row["engine"] = "sha256:" + "3" * 64
    if failure == "stale_report":
        row["inventory"]["commit"] = "f" * 40
    if failure == "failed":
        rows["19/1.0.0"]["result"] = "fail"
    if failure == "wrong_bytes":
        rows["17/0.8.7"]["engine"] = "sha256:" + "2" * 64
    if failure == "incomplete":
        del rows["17/1.0.0"]
    if failure == "no_review":
        del manifest["nexus-qouqu.1.9"]
    if failure == "wrong_commit":
        manifest["commit"] = "b" * 40
    if failure == "wrong_draft":
        manifest["draft"] = 43
    if failure == "no_matrix":
        del manifest["nexus-qouqu.1.1"]
    if failure == "predecessor_evidence":
        manifest["tag"] = TAG
    raw = json.dumps(manifest)
    if failure != "missing":
        (tmp_path / "manifest.json").write_text(raw)
    approval = {"tag": tag, "manifest_sha256": hashlib.sha256(raw.encode()).hexdigest(),
                "decision": "hold" if failure == "wrong_decision" else "release", "record": "cut-123"}
    if failure == "blank_record":
        approval["record"] = "  "
    if failure == "stale_decision":
        approval["manifest_sha256"] = "e" * 64
    if failure == "predecessor_approval":
        approval["tag"] = TAG
    if failure != "no_decision":
        (tmp_path / "approval.json").write_text(json.dumps(approval))
    if failure == "replaced":
        assets["nexus-pg-linux-arm64.txz"] = "sha256:" + "3" * 64
    draft = {"tag_name": tag, "draft": failure != "published", "id": 43 if failure == "wrong_live_id" else release_id,
             "assets": [{"name": k, "digest": v, "state": "uploaded"} for k, v in assets.items()]}
    if failure == "uploading":
        draft["assets"][0]["state"] = "starter"
    (tmp_path / "draft.json").write_text(json.dumps(draft))
    if failure == "second_read_changed":
        draft["assets"][-1]["digest"] = "sha256:" + "f" * 64
        (tmp_path / "replaced.json").write_text(json.dumps(draft))
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"ref": f"refs/tags/{tag}", "after": sha}))
    env = dict(os.environ, GITHUB_STEP_SUMMARY=str(tmp_path / "summary"), DRAFT_ID=str(release_id), TAG_SHA="f" * 40 if failure == "tag_moved" else sha,
               FIXTURE=str(tmp_path), REVIEW_SHA="c" * 40, GITHUB_EVENT_PATH=str(event),
               GITHUB_ACTIONS="true", GITHUB_REF=f"refs/tags/{tag}", PATH=f"{bindir}:{os.environ['PATH']}", GITHUB_REF_NAME=tag,
               GITHUB_REPOSITORY="owner/repo", GITHUB_SHA=sha, WINDOWS_LEGS="off" if failure == "no_windows" else "on",
               GITHUB_EVENT_NAME="workflow_dispatch" if failure == "dispatch" else "push")
    result = subprocess.run(["bash", "-c", promote["run"]], cwd=work, env=env,
                            capture_output=True, text=True, timeout=20, check=False)
    if failure == "second_read_changed":
        assert "draft bytes changed" in result.stderr
    if failure == "predecessor_evidence":
        assert "different tag, commit or draft" in result.stderr
    if failure == "predecessor_approval":
        assert "missing or mismatched release decision" in result.stderr
    if failure == "wrong_archive":
        assert "does not match signed inventory" in result.stderr
    if failure.startswith("divergent_default_"):
        arch = failure.removeprefix("divergent_default_")
        assert f"{arch} default archive differs" in result.stderr
    if should_publish or failure == "missing":
        report = json.loads((tmp_path / "summary").read_text().split("```json\n")[1].split("\n```")[0])
        assert report == {"tag": tag, "commit": sha, "draft": release_id, "assets": assets}
        assert len(report["assets"]) == 96
    calls = log.read_text().splitlines()
    assert not any(line.startswith("release edit") for line in calls)
    edits = [line for line in calls if "PATCH" in line]
    if should_publish:
        assert edits == [f"api repos/owner/repo/releases/{release_id} -X PATCH -F draft=false --silent"]
    assert len(edits) == int(should_publish), result
    assert (result.returncode == 0) == should_publish, result.stderr


@pytest.mark.parametrize(("tag", "mode"), [
    (TAG, "held"), (SUCCESSOR, "held"), ("engine-service-v1.0.2", "held"), ("engine-service-v1.0.5", "held"),
    ("engine-service-v0.1.218", "ordinary"), ("engine-service-v9.9.9", "ordinary"),
])
def test_release_policy_from_checkout(tmp_path: Path, tag: str, mode: str) -> None:
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    step = next(s for s in jobs["create-release"]["steps"] if s.get("id") == "policy")
    output = tmp_path / "output"
    env = dict(os.environ, GITHUB_REF_NAME=tag, GITHUB_OUTPUT=str(output), GITHUB_EVENT_NAME="push")
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=SCRIPT.parents[1], env=env, check=True, timeout=20)
    assert output.read_text(encoding="utf-8").strip() == f"mode={mode}"


@pytest.mark.parametrize(("listed", "event", "mode"), [
    (True, "push", "held"), (False, "push", "ordinary"), (False, "workflow_dispatch", None),
])
def test_tag_policy(tmp_path: Path, listed: bool, event: str, mode: str | None) -> None:
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    step = next(s for s in jobs["create-release"]["steps"] if s.get("id") == "policy")
    root = tmp_path / "scripts"
    root.mkdir()
    shutil.copy2(SCRIPT.with_name("engine_qualification.py"), root)
    (root / "engine_qualification_tags.txt").write_text(TAG if listed else "# reserved\n")
    output = tmp_path / "output"
    env = dict(os.environ, GITHUB_REF_NAME=TAG, GITHUB_OUTPUT=str(output), GITHUB_EVENT_NAME=event)
    result = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=20, check=False)
    if mode is None:
        assert result.returncode != 0
        return
    assert result.returncode == 0 and output.read_text().strip() == f"mode={mode}"
    uploads = [line for job in jobs.values() for s in job.get("steps", [])
               for line in s.get("run", "").splitlines() if line.strip().startswith("gh release upload")]
    assert len(uploads) == 4
    for line in uploads:
        assert line.count("--clobber") == 1
        assert "needs.create-release.outputs.mode == 'ordinary' && '--clobber' || ''" in line


def _checkout(tmp_path: Path, files: list[str], tag: str) -> tuple[Path, str]:
    """Commit the changed machinery to a disposable repo and mimic tag checkout."""
    source = tmp_path / "source"
    source.mkdir()
    for path in files:
        target = source / path
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copy2(SCRIPT.parents[1] / path, target)

    def git(directory: Path, *args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
             "-c", "tag.gpgSign=false", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
             *args], cwd=directory, text=True, timeout=20,
        ).strip()

    git(source, "init", "-q", "-b", "develop")
    git(source, "commit", "-q", "--allow-empty", "-m", "parent")
    git(source, "add", "--", *files)
    git(source, "commit", "-qm", "candidate")
    git(source, "tag", tag)
    git(tmp_path, "clone", "-q", "--bare", str(source), "origin.git")
    work = tmp_path / "checkout"
    work.mkdir()
    git(work, "init", "-q")
    git(work, "remote", "add", "origin", (tmp_path / "origin.git").as_uri())
    git(work, "fetch", "--depth=1", "--no-tags", "origin", f"refs/tags/{tag}:refs/tags/{tag}")
    git(work, "sparse-checkout", "set", "--no-cone", *(f"/{p}" for p in files if p.startswith("scripts/")))
    git(work, "checkout", "-q", "--detach", tag)
    assert git(work, "rev-list", "--count", "HEAD") == "1"
    assert not (work / ".github").exists()
    return work, git(work, "rev-parse", "HEAD")


# The module set follows the tag: every release after v1.0.4 also records plpgsql and dict_snowball
# (nexus-qouqu.1.12, nexus-qouqu.1.20).

LATER = "engine-service-v1.0.5"
SERVER_AND_17 = ("vector", "pg_background", "pg_trgm")
AFTER_1_0_4 = (*SERVER_AND_17, "plpgsql", "dict_snowball")


def _platforms(tag: str, modules: tuple[str, ...]) -> dict:
    """Rows and assets for ``tag``; each pair records ``modules``, plus amcheck on PostgreSQL 19."""
    manifest: dict = {"assets": {}}
    assets = manifest["assets"]
    for arch in pg.SUFFIX:
        engine = engine_qualification.engine_asset(arch)
        assets[engine] = DIGEST
        rows = manifest.setdefault(arch, {})
        for pair in pg.PAIRS:
            asset = pg.filename(arch, pair)
            names = (*modules, "amcheck") if pair.startswith("19.") else modules
            inventory = {"asset": asset, "digest": DIGEST, "postgres": DIGEST, "modules": dict.fromkeys(names, DIGEST),
                         "arch": arch, "pair": pair, "tag": tag, "commit": SHA, "pg_background": "2.0.5"}
            encoded = json.dumps(inventory, sort_keys=True, separators=(",", ":")) + "\n"
            assets[asset] = DIGEST
            assets[asset + ".manifest.json"] = "sha256:" + hashlib.sha256(encoded.encode()).hexdigest()
            label = pair.replace("17.12/", "17/").replace("19.0/", "19/")
            rows[label] = {"result": "pass", "engine": DIGEST, "inventory": inventory,
                           "loaded": {"postgres": DIGEST, **inventory["modules"]},
                           "evidence": dict.fromkeys(
                               ("database", "modules", "recovery", "service", "search", "indexes"), "reviewed")}
        assets[f"nexus-pg-{arch}.txz"] = DIGEST
    return manifest


@pytest.mark.parametrize(("tag", "modules"), [(SUCCESSOR, SERVER_AND_17), ("engine-service-v1.0.4", SERVER_AND_17),
                                              (LATER, AFTER_1_0_4)])
def test_the_platform_rows_record_the_tags_module_set(tag: str, modules: tuple[str, ...]) -> None:
    engine_qualification.check_platforms(_platforms(tag, modules), SHA, tag)


@pytest.mark.parametrize(("tag", "modules", "message"), [
    (LATER, SERVER_AND_17, "incomplete runtime probes: missing dict_snowball, plpgsql"),
    (LATER, (*SERVER_AND_17, "plpgsql"), "incomplete runtime probes: missing dict_snowball$"),
    (LATER, ("vector", "plpgsql", "dict_snowball"), "incomplete runtime probes: missing pg_background, pg_trgm"),
    ("engine-service-v1.0.4", (*SERVER_AND_17, "plpgsql"), "incomplete runtime probes: unexpected plpgsql"),
    ("engine-service-v1.0.4", (*SERVER_AND_17, "dict_snowball"), "incomplete runtime probes: unexpected dict_snowball"),
])
def test_a_row_with_another_tags_module_set_is_refused_by_name(
    tag: str, modules: tuple[str, ...], message: str
) -> None:
    with pytest.raises(SystemExit, match=message):
        engine_qualification.check_platforms(_platforms(tag, modules), SHA, tag)
