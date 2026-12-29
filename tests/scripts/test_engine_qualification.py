"""Rehearse the tag promotion step offline with exactly the sparse checkout."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import engine_qualification_evidence as contents
import pg_candidate_manifest as pg

from tests.scripts._q4_tree import ARCH, ENGINE, Tree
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
    (TAG, "held"), (SUCCESSOR, "held"), ("engine-service-v0.1.218", "ordinary"), ("engine-service-v9.9.9", "ordinary"),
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


# --- evidence contents (nexus-qouqu.1.12) ---------------------------------------------------------------


def _refused(tree: Tree, message: str) -> None:
    with pytest.raises(SystemExit, match=re.escape(message)):
        contents.verify(tree.manifest, tree.root)


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    return Tree(tmp_path)


# The harness's own verdicts: stage status, stage log, baseline and inventory logs.


@pytest.mark.parametrize(("pair", "stage"), [("17/0.8.7", "busy"), ("19/1.0.0", "unknown"), ("17/1.0.0", "exit")])
def test_a_stage_that_did_not_pass_is_refused(tree: Tree, pair: str, stage: str) -> None:
    tree.edit(tree.stage_log(pair, stage)[:-4] + ".status", "pass", "fail")
    _refused(tree, "did not pass")


def test_a_stage_log_without_its_pass_line_is_refused(tree: Tree) -> None:
    tree.drop_lines(tree.stage_log("17/0.8.7", "finish"), r"^extra PASS")
    _refused(tree, "lacks extra PASS 17.12/0.8.7")


def test_a_stage_log_with_a_traceback_is_refused(tree: Tree) -> None:
    tree.edit(tree.stage_log("19/1.0.0", "main"), "OUT=", "Traceback (most recent call last):\nOUT=")
    _refused(tree, "reports a failure")


@pytest.mark.parametrize("stage", ["finish", "cohort", "exit"])
def test_a_stage_deleted_from_the_record_is_refused(tree: Tree, stage: str) -> None:
    log = tree.stage_log("19/1.0.0", stage)
    (tree.root / log).unlink()
    (tree.root / (log[:-4] + ".status")).unlink()
    tree.pin()
    _refused(tree, f"no {'exit or repeat' if stage == 'exit' else stage} stage")


@pytest.mark.parametrize(("log", "line"), [("baseline.log", r"^PASS 17\.12/0\.8\.7"),
                                           ("inventory.log", r"^inventory PASS 19")])
def test_a_baseline_or_inventory_run_that_did_not_pass_is_refused(tree: Tree, log: str, line: str) -> None:
    tree.drop_lines(f"{ARCH}/{log}", line)
    _refused(tree, "lacks")


def test_a_reference_outside_its_stage_run_is_refused(tree: Tree) -> None:
    source = tree.rel("17/0.8.7", "busy", "busy.log")
    stray = f"{ARCH}/evidence/run.stray1/17-0.8.7/busy.log"
    tree.write(stray, (tree.root / source).read_text())
    tree.pin()
    row = tree.doc[ARCH]["17/0.8.7"]["evidence"]
    digest = hashlib.sha256((tree.root / stray).read_bytes()).hexdigest()
    row["recovery"] = re.sub(rf"{re.escape(source)} sha256:\w+", f"{stray} sha256:{digest}", row["recovery"])
    tree.save()
    _refused(tree, "is not recovery evidence")


# Every engine-booting run is bound to the row, not one run a pair.


@pytest.mark.parametrize("stage", ["baseline", "pause", "unknown", "cohort"])
@pytest.mark.parametrize(("name", "old", "new"), [
    ("engine.loaded", ENGINE, "a" * 64),
    ("version.json", '"1.0.4"', '"1.0.3"'),
    ("loaded.json", '"vector": "sha256:', '"vector": "sha256:0'),
])
def test_a_run_of_other_bytes_is_refused(tree: Tree, stage: str, name: str, old: str, new: str) -> None:
    tree.edit(tree.rel("17/0.8.7", stage, name), old, new)
    _refused(tree, name)


def test_the_inventory_run_must_load_the_row_modules(tree: Tree) -> None:
    tree.edit(tree.rel("19/1.0.0", "inventory", "loaded.json"), '"vector": "sha256:', '"vector": "sha256:0')
    _refused(tree, "loaded.json")


# Mapped modules: deleted files, expected names elsewhere, any executable mapping, and filtered listings.


@pytest.mark.parametrize("name", ["modules.log", "align.log"])
def test_a_deleted_mapping_is_refused(tree: Tree, name: str) -> None:
    tree.edit(tree.rel("17/0.8.7", "inventory", name), "pg_background.so", "pg_background.so (deleted)")
    _refused(tree, "maps a deleted file")


@pytest.mark.parametrize("where", ["/usr/lib/postgresql/17/lib/vector.so",
                                   "/tmp/work/run.other1/17-0.8.7/bundle/lib/postgresql/vector.so"])
def test_an_expected_module_mapped_elsewhere_is_refused(tree: Tree, where: str) -> None:
    log = tree.rel("17/0.8.7", "inventory", "modules.log")
    text = (tree.root / log).read_text()
    mapped = re.search(r"/tmp/work/\S+/vector\.so", text)[0]
    tree.edit(log, mapped, where)
    _refused(tree, "outside the run's bundle")


@pytest.mark.parametrize("line", [
    "00400000-00500000 rwxp 00000000 00:3b 9   /tmp/inject.so\n",
    "00400000-00500000 r-xp 00000000 00:3b 9   /usr/lib/postgresql/17/lib/auto_explain.so\n",
    "00400000-00500000 --xp 00000000 00:3b 9   /opt/elsewhere/hook.so\n",
])
def test_an_unknown_executable_mapping_is_refused(tree: Tree, line: str) -> None:
    log = tree.rel("19/1.0.0", "inventory", "modules.log")
    (tree.root / log).write_text(line + (tree.root / log).read_text())
    tree.pin()
    _refused(tree, "unknown loaded module")


def test_filtered_mapping_logs_examine_nothing(tree: Tree) -> None:
    examined = contents.verify(tree.manifest, tree.root)["examined_nothing"]
    assert len(examined) == 6 and all("unknown loaded module" in line for line in examined), examined


def test_unfiltered_mapping_logs_are_examined(tree: Tree) -> None:
    tree.unfilter()
    assert contents.verify(tree.manifest, tree.root)["examined_nothing"] == []


@pytest.mark.parametrize("unfiltered", [False, True])
def test_the_checker_mode_fails_when_something_went_unexamined(tree: Tree, unfiltered: bool) -> None:
    if unfiltered:
        tree.unfilter()
    result = subprocess.run(
        [sys.executable, str(SCRIPT.with_name("engine_qualification.py")), "evidence", str(tree.manifest), str(tree.root)],
        capture_output=True, text=True, timeout=30, check=False)
    assert (result.returncode == 0) == unfiltered, result.stderr
    summary = json.loads(result.stdout)
    assert summary["references"] == 111 and summary["stages"] == 27
    assert ("Release held: examined nothing" in result.stderr) != unfiltered


# Loaded digests are bound to something outside the record itself.


def _other_vector(tree: Tree, pair: str) -> None:
    """Change the vector digest consistently everywhere the record's own files say it."""
    row = tree.doc[ARCH][pair]
    old, new = row["loaded"]["vector"], "sha256:" + "5" * 64
    row["loaded"]["vector"] = new
    for path in tree.root.rglob("*"):
        if path.is_file() and path.suffix in (".json", ".log") and tree.pair_dir(pair) in path.parts:
            path.write_text(path.read_text().replace(old, new))
    tree.pin()


def test_loaded_modules_must_equal_the_signed_inventory(tree: Tree) -> None:
    _other_vector(tree, "17/0.8.7")
    _refused(tree, "differ from the inventory")


def test_an_inventory_must_be_the_signed_file(tree: Tree) -> None:
    tree.doc[ARCH]["17/0.8.7"]["inventory"]["commit"] = "f" * 40
    tree.save()
    _refused(tree, "not the signed inventory")


def test_without_an_inventory_the_release_archive_decides(tree: Tree) -> None:
    _other_vector(tree, "19/1.0.0")
    _refused(tree, "differ from the release archive")


def test_without_an_inventory_the_archive_must_be_there(tree: Tree) -> None:
    (tree.root / ARCH / "assets" / "nexus-pg-linux-arm64.txz").unlink()
    _refused(tree, "release archive")


# The record's own shape: references, digests, pairs.


def _area(tree: Tree, pair: str, area: str, change) -> None:
    row = tree.doc[ARCH][pair]["evidence"]
    row[area] = " ; ".join(change(row[area].split(" ; ")))
    tree.save()


def test_the_record_passes(tree: Tree) -> None:
    summary = contents.verify(tree.manifest, tree.root)
    assert (summary["pairs"], summary["references"], summary["stages"], summary["runs"], summary["cells"]) == (
        3, 111, 27, 29, 4), summary
    assert summary["results"][f"{ARCH} 19/1.0.0"] == "measured-only" and summary["files"] > 250


def test_a_dropped_reference_is_refused(tree: Tree) -> None:
    _area(tree, "17/0.8.7", "recovery", lambda refs: [r for r in refs if "late.log" not in r])
    _refused(tree, "recovery evidence is missing late.log")


def test_a_dropped_area_is_refused(tree: Tree) -> None:
    del tree.doc[ARCH]["19/1.0.0"]["evidence"]["search"]
    tree.save()
    _refused(tree, "missing search evidence")


def test_a_reference_given_twice_is_refused(tree: Tree) -> None:
    _area(tree, "17/0.8.7", "modules", lambda refs: [*refs, refs[0]])
    _refused(tree, "referenced twice")


def test_a_reference_that_is_no_file_reference_is_refused(tree: Tree) -> None:
    _area(tree, "17/0.8.7", "modules", lambda refs: ["T2 nexus/some-record [65409]"])
    _refused(tree, "not a file reference")


@pytest.mark.parametrize("name", ["notes.log", "busy.log"])
def test_a_file_the_area_does_not_take_is_refused(tree: Tree, name: str) -> None:
    extra = tree.rel("17/0.8.7", "busy", name)
    tree.write(extra, (tree.root / extra).read_text() if (tree.root / extra).exists() else "PASS\n")
    tree.pin()
    digest = hashlib.sha256((tree.root / extra).read_bytes()).hexdigest()
    _area(tree, "17/0.8.7", "service", lambda refs: [*refs, f"file {extra} sha256:{digest}"])
    _refused(tree, "is not service evidence")


def test_another_pairs_file_is_refused(tree: Tree) -> None:
    other = tree.rel("19/1.0.0", "main", "late.log")
    digest = hashlib.sha256((tree.root / other).read_bytes()).hexdigest()
    _area(tree, "17/0.8.7", "recovery",
          lambda refs: [f"file {other} sha256:{digest}" if "late.log" in r else r for r in refs])
    _refused(tree, "is not recovery evidence")


def test_a_deleted_file_is_refused(tree: Tree) -> None:
    (tree.root / tree.rel("17/1.0.0", "supplement", "pool.log")).unlink()
    _refused(tree, "listed file is missing")


def test_an_unlisted_reference_is_refused(tree: Tree) -> None:
    tree.pin(skip=(tree.rel("19/1.0.0", "cohort", "grace.log"),))
    _refused(tree, "not in the evidence list")


def test_a_record_with_no_platform_is_refused(tree: Tree) -> None:
    del tree.doc[ARCH]
    tree.save()
    _refused(tree, "records no platform")


def test_a_missing_pair_is_refused(tree: Tree) -> None:
    del tree.doc[ARCH]["17/1.0.0"]
    tree.save()
    _refused(tree, "missing or unexpected database pair")


def test_a_file_changed_after_signing_is_refused(tree: Tree) -> None:
    tree.edit(tree.rel("17/0.8.7", "baseline", "worker.log"), "PASS", "PASS ", pin=False)
    _refused(tree, "digest mismatch")


def test_a_wrong_reference_digest_is_refused(tree: Tree) -> None:
    _area(tree, "17/0.8.7", "service", lambda refs: [refs[0][:-4] + "0f0f", *refs[1:]])
    _refused(tree, "digest mismatch")


@pytest.mark.parametrize(("key", "value", "message"), [
    ("sha256", "sha256:" + "0" * 64, "evidence list digest mismatch"),
    ("files", 1, "evidence list has"),
    ("path", "../outside", "leaves the evidence root"),
])
def test_a_wrong_evidence_list_pin_is_refused(tree: Tree, key: str, value: object, message: str) -> None:
    tree.doc["evidence_sha256"][key] = value
    tree.save()
    _refused(tree, message)


def test_a_record_without_an_evidence_list_is_refused(tree: Tree) -> None:
    del tree.doc["evidence_sha256"]
    tree.save()
    _refused(tree, "pins no evidence list")


@pytest.mark.parametrize("line", ["not a digest line\n", None])
def test_a_bad_or_repeated_evidence_list_line_is_refused(tree: Tree, line: str | None) -> None:
    listing = tree.root / "evidence.sha256"
    text = listing.read_text()
    listing.write_text(text + (line or text.splitlines(keepends=True)[0]))
    tree.doc["evidence_sha256"]["sha256"] = "sha256:" + hashlib.sha256(listing.read_bytes()).hexdigest()
    tree.save()
    _refused(tree, "bad or repeated evidence list line")


# What the files say.


@pytest.mark.parametrize(("pair", "stage", "name", "old", "new", "message"), [
    ("17/1.0.0", "main", "contracts.log", "scope PASS", "scope PASS\ntenant FAIL", "reports a failure"),
    ("19/1.0.0", "unknown", "unknown.log", "unknown resumed four rows", "resume FAILED", "reports a failure"),
    ("19/1.0.0", "pause", "pause.log", "late-commit|f|4|4|4|4", "late-commit|f|4|4|4|3", "late-commit rows differ"),
    ("17/0.8.7", "main", "http.log", '"recall": 1.0', '"recall": 0.5', "http run"),
    ("17/0.8.7", "main", "http.log", '"requests": 60', '"requests": 59', "http run"),
    ("17/0.8.7", "main", "http.log", '"timeout": 0', '"timeout": 1', "http run"),
    ("17/0.8.7", "main", "http.log", '"ms": [', '"ms": [1200.0, ', "over the predeclared budget"),
    ("17/0.8.7", "main", "http.log", '"engine_rss_MiB": ', '"engine_rss_MiB": 9', "over the predeclared budget"),
    ("17/0.8.7", "cohort", "cohort.log", '"times": [', '"times": [1.0, ', "cohort run is incomplete"),
    ("17/0.8.7", "main", "cases.log", "1.0 20", "0.9 20", "recall below 1"),
    ("17/0.8.7", "main", "initial.timings", " 1.0 ", " 0.9 ", "timing sample"),
    ("17/0.8.7", "main", "changed.timings", " 1.0 ", " 1.0 9999", "timing sample"),
    ("17/0.8.7", "main", "rebuilt.exact", "|", "|x", "differs from the baseline run"),
    ("17/0.8.7", "inventory", "nexus.csv", ",t,t,", ",f,t,", "invalid index"),
    ("17/0.8.7", "inventory", "nexus.csv", "nexus,", "postgres,", "another database"),
    ("17/0.8.7", "inventory", "nexus.csv", "_ops}", "_bpchar_ops}", "bpchar"),
    ("17/0.8.7", "inventory", "indexes.log", "hnsw|55|t", "hnsw|55|f", "invalid index"),
    ("17/0.8.7", "baseline", "recovery.log", "gin|23|t", "gin|23|f", "invalid index"),
    ("17/0.8.7", "inventory", "align.log", "'signed_audit_check2', r.x", "'other', r.x", "lacks"),
    ("17/0.8.7", "inventory", "modules.log", "vector|0.8.7", "vector|1.0.0", "lacks vector"),
    ("17/0.8.7", "inventory", "modules.log", "PostgreSQL 17.12", "PostgreSQL 17.5", "lacks version"),
    ("17/0.8.7", "inventory", "modules.log", '{"pg_background": "sha256:', '{"pg_background": "sha256:0', "differs from"),
    ("17/0.8.7", "inventory", "align.log", "  bundle/lib/postgresql/pg_background.so", "  other", "pg_background digest"),
    ("17/0.8.7", "main", "engine.loaded", "/exe", "/exe\nx", "engine.loaded"),
])
def test_a_file_saying_otherwise_is_refused(
    tree: Tree, pair: str, stage: str, name: str, old: str, new: str, message: str
) -> None:
    tree.edit(tree.rel(pair, stage, name), old, new)
    _refused(tree, message)


@pytest.mark.parametrize(("pair", "stage", "name", "line", "message"), [
    ("17/0.8.7", "main", "cases.log", r"^initial -1 ", "cases"),
    ("17/0.8.7", "main", "initial.timings", r"^12 99 ", "timing sample"),
    ("19/1.0.0", "inventory", "indexes.log", r"^migrated_text\|\|checked", "GIN"),
    ("19/1.0.0", "inventory", "indexes.log", r"Index Scan using migrated_vec", "lacks"),
    ("17/0.8.7", "inventory", "nexus.csv", r"^nexus,", "lists no index"),
    ("17/0.8.7", "inventory", "modules.log", r"/pg_trgm\.so$", "lacks a mapping for pg_trgm"),
    ("17/0.8.7", "inventory", "align.log", r"/pgaudit\.so$", "lacks the pgaudit"),
    ("19/1.0.0", "inventory", "modules.log", r"^gin_index_check passed", "gin_index_check"),
])
def test_a_file_missing_a_line_is_refused(
    tree: Tree, pair: str, stage: str, name: str, line: str, message: str
) -> None:
    tree.drop_lines(tree.rel(pair, stage, name), line)
    _refused(tree, message)


def test_an_upgrade_audit_line_must_be_the_signed_check(tree: Tree) -> None:
    tree.edit(f"{ARCH}/audit-move.log", "signedcheck", "other")
    _refused(tree, "lacks")


def test_every_pair_must_return_the_same_ordered_results(tree: Tree) -> None:
    log = tree.rel("19/1.0.0", "main", "http.log")
    ordered = json.loads((tree.root / log).read_text())["ordered"]
    tree.edit(log, ordered, "f" * 64)
    _refused(tree, "ordered results differ")


def test_a_short_ordered_digest_is_refused(tree: Tree) -> None:
    log = tree.rel("19/1.0.0", "main", "http.log")
    ordered = json.loads((tree.root / log).read_text())["ordered"]
    tree.edit(log, ordered, "f" * 10)
    _refused(tree, "http run")


def test_an_unknown_recorded_module_is_refused(tree: Tree) -> None:
    tree.doc[ARCH]["19/1.0.0"]["loaded"]["auto_explain"] = "sha256:" + "7" * 64
    tree.save()
    _refused(tree, "unknown loaded module auto_explain")


def test_a_missing_recorded_module_is_refused(tree: Tree) -> None:
    del tree.doc[ARCH]["19/1.0.0"]["loaded"]["amcheck"]
    tree.save()
    _refused(tree, "incomplete runtime probes")


# Results, engine, matrix, cells and budgets.


@pytest.mark.parametrize(("pair", "change", "message"), [
    ("19/1.0.0", {"result": "fail"}, "result is 'fail'"),
    ("19/1.0.0", {"result": "pass"}, "needs a signed inventory"),
    ("17/0.8.7", {"result": "measured-only"}, "measured-only is accepted for"),
    ("17/0.8.7", {"result": "measured-only", "inventory": None}, "measured-only is accepted for"),
    ("17/0.8.7", {"engine": "sha256:" + "3" * 64}, "different engine bytes"),
    ("17/0.8.7", {"matrix": {}}, "matrix summary differs"),
])
def test_a_row_claim_the_evidence_does_not_bear_out_is_refused(
    tree: Tree, pair: str, change: dict, message: str
) -> None:
    tree.doc[ARCH][pair].update(change)
    tree.save()
    _refused(tree, message)


def test_measured_only_needs_the_known_finding(tree: Tree) -> None:
    tree.doc["known_findings"] = [{"id": "K2", "finding": "something else"}]
    tree.save()
    _refused(tree, "K1")


def test_measured_only_with_an_inventory_is_refused(tree: Tree) -> None:
    tree.doc[ARCH]["19/1.0.0"]["inventory"] = tree.doc[ARCH]["17/0.8.7"]["inventory"]
    tree.save()
    _refused(tree, "measured-only is accepted for")


def _scope(cell: dict, arm: str = "default", name: str = "u_L1") -> dict:
    return cell[arm]["scopes"][name]


@pytest.mark.parametrize(("change", "message"), [
    (lambda c: c.update(completed=False), "did not complete"),
    (lambda c: c.update(failures=["recall"]), "did not complete"),
    (lambda c: c.update(pair="17.12/1.0.0"), "another pair"),
    (lambda c: c["boots"]["load"].update(live_sha256="sha256:" + "a" * 64), "different engine"),
    (lambda c: c.update(boots={}), "different engine"),
    (lambda c: _scope(c).update(recall_mean=0.94), "budget"),
    (lambda c: _scope(c, "off").update(count_mismatches=1), "budget"),
    (lambda c: _scope(c, "churned").update(timeouts=1), "budget"),
    (lambda c: _scope(c)["ms"].update(p50=100), "budget"),
    (lambda c: _scope(c)["ms"].update(p99=1000), "budget"),
    (lambda c: _scope(c).update(hnsw_scan_total=0), "budget"),
    (lambda c: c["off"].update(engine_rss_MiB=2048), "budget"),
    (lambda c: c["off"].update(backend_peak_rss_MiB=512), "budget"),
    (lambda c: c.update(predeclared_sha256="sha256:" + "0" * 64), "predeclared"),
])
def test_a_cell_outside_its_predeclared_line_is_refused(tree: Tree, change, message: str) -> None:
    tree.edit_cell("17/0.8.7", change)
    _refused(tree, message)


@pytest.mark.parametrize(("change", "message"), [
    (lambda e: e.update(failures=["x"]), "did not complete"),
    (lambda e: e.update(completed=False), "did not complete"),
    (lambda e: e["summary"]["default"].update(max_p99_ms=1.0), "summary differs"),
    (lambda e: e["refs"][0].update(sha256="sha256:" + "0" * 64), "digest mismatch"),
    (lambda e: e["refs"].pop(0), "names no cell.json"),
])
def test_an_extra_matrix_entry_is_checked(tree: Tree, change, message: str) -> None:
    change(tree.doc["matrix_extra"]["cell_1024_17.12-0.8.7"])
    tree.save()
    _refused(tree, message)


def test_an_extra_cell_on_another_engine_is_refused(tree: Tree) -> None:
    path = "hnsw-matrix/results/cell-1024-17.12-0.8.7/cell.json"
    tree.edit(path, '"live_sha256": "sha256:6', '"live_sha256": "sha256:a')
    _refused(tree, "different engine")


# Tag, commit, release and approval.


@pytest.mark.parametrize(("relative", "old", "new", "message"), [
    ("release-1.0.4.json", '"tag": "engine-service-v1.0.4"', '"tag": "engine-service-v1.0.3"', "release record"),
    ("release-1.0.4.json", '"id": 497821581', '"id": 7', "release record"),
    ("release-1.0.4.json", '"nexus-service-linux-arm64": "sha256:6', '"nexus-service-linux-arm64": "sha256:a',
     "release record"),
    (f"{ARCH}/ci-checks.json", '"head_sha": "a5', '"head_sha": "b5', "release workflow"),
    (f"{ARCH}/ci-checks.json", '"head_branch": "engine-service-v1.0.4', '"head_branch": "develop', "release workflow"),
])
def test_a_record_for_another_tag_or_commit_is_refused(
    tree: Tree, relative: str, old: str, new: str, message: str
) -> None:
    tree.edit(relative, old, new)
    _refused(tree, message)


@pytest.mark.parametrize(("key", "value"), [("tag", "v1.0.4"), ("commit", "a578"), ("release_id", 7)])
def test_a_manifest_naming_another_release_is_refused(tree: Tree, key: str, value: object) -> None:
    tree.doc[key] = value
    tree.save()
    _refused(tree, key if key != "release_id" else "release record")


@pytest.mark.parametrize(("key", "value"), [("manifest_sha256", "0" * 64), ("tag", "engine-service-v1.0.3"),
                                            ("decision", "hold")])
def test_an_approval_of_something_else_is_refused(tree: Tree, key: str, value: str) -> None:
    approval = json.loads(tree.approval.read_text())
    approval[key] = value
    tree.approval.write_text(json.dumps(approval))
    _refused(tree, "approval does not cover")


def test_a_record_without_an_approval_says_so(tree: Tree) -> None:
    tree.approval.unlink()
    assert any("approval" in line for line in contents.verify(tree.manifest, tree.root)["not_checked"])


# Malformed input refuses; it does not crash.


@pytest.mark.parametrize("break_it", [
    lambda t: t.manifest.write_text("{not json"),
    lambda t: (t.doc.pop("assets"), t.save()),
    lambda t: (t.doc.update({ARCH: []}), t.save()),
    lambda t: (t.doc[ARCH]["17/0.8.7"].update(evidence="all good"), t.save()),
    lambda t: (t.doc.update(matrix_extra={"x": {}}), t.save()),
    lambda t: t.approval.write_text("[]"),
    lambda t: t.edit(t.rel("17/0.8.7", "main", "http.log"), "{", "["),
    lambda t: (t.root / ARCH / "assets" / "nexus-pg-linux-arm64.txz").write_bytes(b"not an archive"),
    lambda t: t.manifest.unlink(),
])
def test_malformed_input_is_refused_cleanly(tree: Tree, break_it) -> None:
    break_it(tree)
    _refused(tree, "Release held: ")
