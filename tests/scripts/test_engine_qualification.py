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

ENGINE = "e" * 64
ARCH = "linux-arm64"
LATE = "".join(f"late-commit|{v}\n" for v in ("t|0|0|0|0", "t|3|3|3|3", "t|4|4|4|4", "f|4|4|4|4", "f|4|4|4|4"))
RECALL = "".join(f"{mode} {case} 12 {'1' if case == 'empty' else '1.0'}\n"
                 for mode in ("inherited", "strict_order", "relaxed_order", "off")
                 for case in ("sparse", "filtered", "threshold", "empty"))
CENSUS = "btree|543|t\ngin|1|t\nhnsw|55|t\n"
AREA_FILES = {
    "database": ["database.log", "recovery.log", "backup.log", "databases.txt", "audit-move.log"],
    "modules": ["loaded.json", "modules.log", "align.log"],
    "recovery": ["worker.log", "exit.log", "late.log", "pause.log", "success.log", "sibling.log", "busy.log",
                 "archive.log", "finish.log", "unknown.log"],
    "service": ["contracts.log", "pool.log", "supplement.log", "dangling.log", "grace.log", "engine.loaded"],
    "indexes": ["indexes.log", "nexus.csv", "postgres.csv", "template1.csv"],
    "search": ["cases.log", "http.log", "cohort.log", "supplement.log", "initial.explain", "changed.explain",
               "rebuilt.explain", "cell.json", "plans.txt"],
}


def _bodies(version: str, loaded: dict[str, str]) -> dict[str, str]:
    """The smallest text of each evidence file that carries its pass markers."""
    major, vector = version.split("/")[0].split(".")[0], version.split("/")[1]
    mapped = "".join(f"00490000-009a5000 r-xp 00090000 00:3b 1   /w/bundle/{'bin/postgres' if n == 'postgres' else f'lib/postgresql/{n}.so'}\n"
                     for n in loaded)
    replay = "fixed cookie replay PASS\nfixed missing replay PASS\n"
    explain = "  ->  Index Scan using arm_probe on arm_search\nExecution Time: 2.3 ms\n"
    header = "database,index,kind,method,operators,indisvalid,indisready\n"
    bodies = {
        "database.log": "nexus|C|C|UTF8|c|\non\n",
        "recovery.log": f"7724|{vector}\n" + CENSUS,
        "backup.log": "backup successfully verified\n",
        "databases.txt": "template1|t||\npostgres|t||\nnexus|t||\n",
        "audit-move.log": "*Clusters are compatible*\nLOG:  AUDIT: SESSION\n42\n",
        "loaded.json": json.dumps(loaded, sort_keys=True) + "\n",
        "modules.log": f"1|PostgreSQL {version.split('/')[0]} on aarch64\npg_background|2.0\npg_trgm|1.6\nvector|{vector}\n"
                       + ("gin_index_check passed\n" if major == "19" else "") + mapped
                       + json.dumps(loaded, sort_keys=True) + "\n",
        "align.log": "1|signed_audit_check1|42|1\nLOG:  AUDIT: SESSION\n2|signed_audit_check2|42|1\nLOG:  AUDIT: SESSION\n"
                     + "".join(f"00490000-009a5000 r-xp 00000000 00:3b 2   /w/bundle/lib/postgresql/{n}.so\n"
                               for n in ("pgaudit", "pg_background"))
                     + f"{loaded['pg_background'][7:]}  bundle/lib/postgresql/pg_background.so\n",
        "worker.log": replay + "service automatic retry PASS\n",
        "exit.log": "exactly-once|4\nservice CALLs before old worker exit=1\n",
        "late.log": "ERROR:  57014: canceling\n" + LATE + "finalize PASS\nreplay PASS\n",
        "pause.log": "overlap returned success while paused and worker still blocked\nERROR:  57014: canceling\n"
                     + LATE + "replay PASS\n",
        "success.log": "NOTICE:  run for label late-commit is paused; resume it\n",
        "sibling.log": replay,
        "busy.log": "1|x|PgSleep\narchive deferred PASS\narchive resumed PASS\n",
        "archive.log": "archive deferred PASS\narchive resumed PASS\n",
        "finish.log": "2|t\nrecovery returned; investigate before resuming\nincomplete recovery stopped PASS\n",
        "unknown.log": "100 worker PID matches\nunknown blocked before call\nunknown resumed four rows\n",
        "contracts.log": "NOTICE:  dangling insert 23503\ntenant PASS\nregistry PASS\ntrigger PASS\nscope PASS\n",
        "pool.log": "first read PASS\nfirst write PASS\nfirst health PASS\nfirst version PASS\none visible write PASS\n",
        "supplement.log": "reconnect-PASS\n" + RECALL,
        "dangling.log": "dangling FK rollback and successful control PASS\n",
        "grace.log": "grace and quarantine PASS\nbinary copy and locale PASS\n",
        "engine.loaded": f"{ENGINE}  /proc/1/exe\n",
        "indexes.log": CENSUS + ("migrated_text||checked\n" if major == "19" else ""),
        "nexus.csv": header + "nexus,a,i,gin,{gin_trgm_ops},t,t\n",
        "postgres.csv": header + "postgres,b,i,btree,{int4_ops},t,t\n",
        "template1.csv": header + "template1,c,i,btree,{int4_ops},t,t\n",
        "cases.log": "".join(f"{stage} -1 12 [0.7, 1.4, 1.4] 1.0 20912\n" for stage in ("initial", "changed", "rebuilt"))
                     + "exact PASS\n",
        "http.log": json.dumps({"requests": 60, "recall": 1.0, "timeout": 0}) + "\n",
        "cohort.log": "".join(json.dumps({"times": [1.0] * 12}) + "\n" for _ in range(10)),
        "cell.json": json.dumps({"pair": version, "completed": True, "failures": [], "boots": {
            "load": {"engine_sha256": "sha256:" + ENGINE, "live_sha256": "sha256:" + ENGINE}}}),
        "plans.txt": "Execution Time: 2.3 ms\n",
    }
    for stage in ("initial", "changed", "rebuilt"):
        bodies[f"{stage}.explain"] = explain
    return bodies


class _Tree:
    """An evidence root with its digest list and manifest; ``pin`` re-signs whatever is on disk."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.refs: dict[str, dict[str, list[str]]] = {}
        self.rows: dict[str, dict] = {}
        for version in pg.PAIRS:
            short = version.split(".")[0] + "/" + version.split("/")[1]
            loaded = {name: "sha256:" + hashlib.sha256(f"{version}{name}".encode()).hexdigest()
                      for name in ("postgres", *pg.modules_for(version))}
            bodies = _bodies(version, loaded)
            self.refs[short] = {}
            for area, names in AREA_FILES.items():
                for name in names:
                    path = self.path(short, name)
                    (root / path).parent.mkdir(parents=True, exist_ok=True)
                    (root / path).write_text(bodies[name])
                    self.refs[short].setdefault(area, []).append(path)
            self.rows[short] = {"engine": "sha256:" + ENGINE, "result": "pass", "loaded": loaded}
        self.manifest = root / "manifest.json"
        self.doc: dict = {"assets": {"nexus-service-linux-arm64": "sha256:" + ENGINE}, ARCH: self.rows}
        self.pin()

    @staticmethod
    def path(pair: str, name: str) -> str:
        major, vector = pair.split("/")
        if name in ("cell.json", "plans.txt"):
            full = "19.0" if major == "19" else "17.12"
            return f"hnsw-matrix/results/cell-{full}-{vector}/{name}"
        if name == "audit-move.log":
            return f"{ARCH}/audit-move.log"
        return f"{ARCH}/evidence/run.Ab12/{major}-{vector}/{name}"

    def pin(self, *, skip: tuple[str, ...] = (), refs: bool = True) -> None:
        files = sorted(p for p in self.root.rglob("*") if p.is_file()
                       and p.name not in ("manifest.json", "evidence.sha256"))
        digests = {str(p.relative_to(self.root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
        for path in skip:
            del digests[path]
        listing = self.root / "evidence.sha256"
        listing.write_text("".join(f"{d}  {p}\n" for p, d in digests.items()))
        self.doc["evidence_sha256"] = {"path": "evidence.sha256", "files": len(digests),
                                       "sha256": "sha256:" + hashlib.sha256(listing.read_bytes()).hexdigest()}
        if refs:
            for short, areas in self.refs.items():
                self.rows[short]["evidence"] = {area: " ; ".join(
                    f"file {p} sha256:{digests.get(p, '0' * 64)}" for p in paths) for area, paths in areas.items()}
        self.save()

    def save(self) -> None:
        self.manifest.write_text(json.dumps(self.doc))

    def edit(self, pair: str, name: str, old: str, new: str) -> None:
        path = self.root / self.path(pair, name)
        text = path.read_text()
        assert old in text, (name, old)
        path.write_text(text.replace(old, new, 1))


def test_evidence_contents_pass(tmp_path: Path) -> None:
    tree = _Tree(tmp_path)
    summary = contents.verify(tree.manifest, tree.root)
    assert summary == {"platforms": [ARCH], "pairs": 3, "references": 111, "files": summary["files"],
                       "results": {f"{ARCH} {p}": "pass" for p in ("17/0.8.7", "17/1.0.0", "19/1.0.0")}}
    assert summary["files"] > 90


def _drop_ref(t: _Tree) -> None:
    t.refs["17/0.8.7"]["recovery"].remove(t.path("17/0.8.7", "late.log"))
    t.pin()


def _drop_area(t: _Tree) -> None:
    del t.rows["19/1.0.0"]["evidence"]["search"]
    t.save()


def _delete_file(t: _Tree) -> None:
    (t.root / t.path("17/1.0.0", "pool.log")).unlink()


def _unlisted(t: _Tree) -> None:
    t.pin(skip=(t.path("19/1.0.0", "grace.log"),))


def _no_platform(t: _Tree) -> None:
    del t.doc[ARCH]
    t.save()


def _missing_pair(t: _Tree) -> None:
    del t.rows["17/1.0.0"]
    t.save()


def _changed_after_pin(t: _Tree) -> None:
    t.edit("17/0.8.7", "worker.log", "service automatic retry PASS", "service automatic retry PASS\nmore")


def _wrong_ref_digest(t: _Tree) -> None:
    ref = t.rows["17/0.8.7"]["evidence"]["service"]
    t.rows["17/0.8.7"]["evidence"]["service"] = ref[:-4] + ("0000" if not ref.endswith("0000") else "1111")
    t.save()


def _wrong_list_pin(t: _Tree) -> None:
    t.doc["evidence_sha256"]["sha256"] = "sha256:" + "0" * 64
    t.save()


def _wrong_list_count(t: _Tree) -> None:
    t.doc["evidence_sha256"]["files"] += 1
    t.save()


def _other_pair(t: _Tree) -> None:
    refs = t.refs["19/1.0.0"]["recovery"]
    refs[refs.index(t.path("19/1.0.0", "late.log"))] = t.path("17/0.8.7", "late.log")
    t.pin()


def _other_engine(t: _Tree) -> None:
    t.edit("17/0.8.7", "engine.loaded", ENGINE, "a" * 64)
    t.pin()


def _other_module_bytes(t: _Tree) -> None:
    t.edit("17/0.8.7", "loaded.json", t.rows["17/0.8.7"]["loaded"]["vector"], "sha256:" + "9" * 64)
    t.pin()


def _says_fail(t: _Tree) -> None:
    t.edit("17/1.0.0", "contracts.log", "scope PASS\n", "scope PASS\ntenant FAIL\n")
    t.pin()


def _marker_gone(name: str, marker: str, pair: str = "17/0.8.7"):
    def mutate(t: _Tree) -> None:
        t.edit(pair, name, marker, "")
        t.pin()
    return mutate


def _replaced(name: str, old: str, new: str, pair: str = "17/0.8.7"):
    def mutate(t: _Tree) -> None:
        t.edit(pair, name, old, new)
        t.pin()
    return mutate


def _row_failed(t: _Tree) -> None:
    t.rows["19/1.0.0"]["result"] = "fail"
    t.save()


def _unknown_in_record(t: _Tree) -> None:
    loaded = t.rows["17/0.8.7"]["loaded"]
    before = json.dumps(loaded, sort_keys=True)
    loaded["auto_explain"] = "sha256:" + "7" * 64
    path = t.root / t.path("17/0.8.7", "loaded.json")
    path.write_text(path.read_text().replace(before, json.dumps(loaded, sort_keys=True)))
    t.pin()


def _unknown_mapped(name: str):
    def mutate(t: _Tree) -> None:
        path = t.root / t.path("17/0.8.7", name)
        path.write_text("00400000-00500000 r-xp 00000000 00:3b 9   /w/bundle/lib/postgresql/auto_explain.so\n"
                        + path.read_text())
        t.pin()
    return mutate


def _unknown_file(t: _Tree) -> None:
    extra = t.path("17/0.8.7", "notes.log")
    (t.root / extra).write_text("PASS\n")
    t.refs["17/0.8.7"]["service"].append(extra)
    t.pin()


@pytest.mark.parametrize(("mutate", "message"), [
    # missing
    (_drop_ref, "missing late.log"),
    (_drop_area, "missing search evidence"),
    (_delete_file, "listed file is missing"),
    (_unlisted, "not in the evidence list"),
    (_no_platform, "no platform"),
    (_missing_pair, "missing or unexpected database pair"),
    (_marker_gone("late.log", "replay PASS\n"), "lacks"),
    (_marker_gone("backup.log", "backup successfully verified"), "lacks"),
    (_marker_gone("supplement.log", "off empty 12 1\n"), "lacks"),
    (_marker_gone("modules.log", "gin_index_check passed\n", "19/1.0.0"), "lacks"),
    # failed
    (_says_fail, "reports a failure"),
    (_replaced("unknown.log", "unknown resumed four rows", "unknown resume FAILED"), "reports a failure"),
    (_replaced("late.log", "late-commit|f|4|4|4|4", "late-commit|f|4|4|4|3"), "late-commit"),
    (_replaced("cell.json", '"completed": true', '"completed": false'), "did not complete"),
    (_replaced("cell.json", '"failures": []', '"failures": ["recall"]'), "did not complete"),
    (_replaced("http.log", '"recall": 1.0', '"recall": 0.5'), "http"),
    (_replaced("cohort.log", "[1.0, ", "["), "cohort"),
    (_replaced("cases.log", "1.0 20912", "0.9 20912"), "recall below 1"),
    (_replaced("nexus.csv", "t,t", "f,t"), "invalid index"),
    (_replaced("indexes.log", "hnsw|55|t", "hnsw|55|f"), "invalid index"),
    (_marker_gone("indexes.log", "migrated_text||checked\n", "19/1.0.0"), "GIN"),
    (_row_failed, "result is 'fail'"),
    # mismatched
    (_changed_after_pin, "digest mismatch"),
    (_wrong_ref_digest, "digest mismatch"),
    (_wrong_list_pin, "evidence list digest mismatch"),
    (_wrong_list_count, "evidence list has"),
    (_other_pair, "another pair"),
    (_other_engine, "lacks"),
    (_other_module_bytes, "differs from the recorded module digests"),
    (_replaced("cell.json", '"pair": "17.12/0.8.7"', '"pair": "17.12/1.0.0"'), "another pair"),
    (_replaced("cell.json", '"live_sha256": "sha256:e', '"live_sha256": "sha256:a'), "different engine"),
    # unknown loaded modules
    (_unknown_in_record, "unknown loaded module"),
    (_unknown_mapped("modules.log"), "unknown loaded module"),
    (_unknown_mapped("align.log"), "unknown loaded module"),
    (_unknown_file, "unknown evidence file"),
])
def test_evidence_contents_refused(tmp_path: Path, mutate, message: str) -> None:
    tree = _Tree(tmp_path)
    mutate(tree)
    with pytest.raises(SystemExit, match=re.escape(message)):
        contents.verify(tree.manifest, tree.root)


@pytest.mark.parametrize("broken", [False, True])
def test_evidence_mode_of_the_checker(tmp_path: Path, broken: bool) -> None:
    tree = _Tree(tmp_path)
    if broken:
        _says_fail(tree)
    result = subprocess.run(
        [sys.executable, str(SCRIPT.with_name("engine_qualification.py")), "evidence", str(tree.manifest), str(tree.root)],
        capture_output=True, text=True, timeout=30, check=False)
    assert (result.returncode != 0) == broken, result.stderr
    if broken:
        assert "Release held: " in result.stderr and "reports a failure" in result.stderr
    else:
        assert json.loads(result.stdout)["references"] == 111
