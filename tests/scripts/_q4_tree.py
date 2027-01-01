# SPDX-License-Identifier: AGPL-3.0-or-later
"""A qualification evidence tree built from trimmed excerpts of real v1.0.4 linux-arm64 harness output.

``fixtures/engine_qualification_q4`` holds excerpts of the 19/1.0.0 files; the builder lays them out the way
the harness did (baseline and inventory runs, nine stages a pair, one run directory each) and adapts them per
pair. Which file each evidence area names follows the harness's ``report.py``, not the checker.

A tree may hold a second platform: the same excerpts under that platform's name and engine bytes, with its
matrix cells under ``hnsw-matrix/results/<arch>/``.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
from pathlib import Path

import pg_candidate_manifest as pg

FIXTURES = Path(__file__).parent / "fixtures" / "engine_qualification_q4"
ARCH = "linux-arm64"
TAG = "engine-service-v1.0.4"
COMMIT = "a57892b03df6d99ab11100e352716458bdb8e54f"
RELEASE_ID = 497821581
ENGINE = "65430a7bbb7267687ab9f59378433d0b13f0aa91d5f898238dab3a3afa1dbe7e"
OTHER_ARCH = "linux-amd64"
ENGINES = {ARCH: ENGINE, OTHER_ARCH: hashlib.sha256(b"the linux-amd64 engine").hexdigest()}
STAGES = ("main", "cohort", "finish", "busy", "archive", "exit", "unknown", "supplement", "pause")
EXACT = ("initial.exact", "changed.exact", "rebuilt.exact")
RUN_FILES: dict[str, tuple[str, ...]] = {
    "baseline": ("database.log", "recovery.log", "worker.log", *EXACT),
    "inventory": ("backup.log", "databases.txt", "modules.log", "align.log", "indexes.log", "nexus.csv",
                  "postgres.csv", "template1.csv"),
    "main": ("late.log", "contracts.log", "cases.log", "http.log", "initial.explain", "changed.explain",
             "rebuilt.explain", *EXACT, "initial.timings", "changed.timings", "rebuilt.timings"),
    "cohort": ("cohort.log", "dangling.log", "grace.log"),
    "finish": ("finish.log",),
    "busy": ("busy.log",),
    "archive": ("archive.log",),
    "exit": ("exit.log",),
    "unknown": ("unknown.log",),
    "supplement": ("sibling.log", "pool.log", "supplement.log"),
    "pause": ("pause.log", "success.log"),
}
AREAS: dict[str, tuple[tuple[str, str], ...]] = {
    "database": (("baseline", "database.log"), ("baseline", "recovery.log"), ("inventory", "backup.log"),
                 ("inventory", "databases.txt"), ("", "audit-move.log")),
    "modules": (("baseline", "loaded.json"), ("inventory", "modules.log"), ("inventory", "align.log")),
    "recovery": (("baseline", "worker.log"), ("exit", "exit.log"), ("main", "late.log"), ("pause", "pause.log"),
                 ("pause", "success.log"), ("supplement", "sibling.log"), ("busy", "busy.log"),
                 ("archive", "archive.log"), ("finish", "finish.log"), ("unknown", "unknown.log")),
    "service": (("main", "contracts.log"), ("supplement", "pool.log"), ("supplement", "supplement.log"),
                ("cohort", "dangling.log"), ("cohort", "grace.log"), ("main", "engine.loaded")),
    "indexes": (("inventory", "indexes.log"), ("inventory", "nexus.csv"), ("inventory", "postgres.csv"),
                ("inventory", "template1.csv")),
    "search": (("main", "cases.log"), ("main", "http.log"), ("cohort", "cohort.log"),
               ("supplement", "supplement.log"), ("main", "initial.explain"), ("main", "changed.explain"),
               ("main", "rebuilt.explain"), ("cell", "cell.json"), ("cell", "plans.txt")),
}
ACTIVATION_ARMS = ("upgraded_default", "upgraded_off", "written_default", "written_off", "reindexed",
                   "upgraded_forced", "written_forced")
LIBC = "ffff80000000-ffff80010000 r-xp 00000000 00:3b 77                    /usr/lib/aarch64-linux-gnu/libc.so.6\n"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def sha(data: bytes | str) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def plpgsql_bytes(version: str) -> bytes:
    return f"{version.split('/')[0]} plpgsql module bytes".encode()


def short(version: str) -> str:
    full, vector = version.split("/")
    return f"{full.split('.')[0]}/{vector}"


def matrix_summary(cell: dict) -> dict:
    """What the harness's ``build_manifest.py`` wrote into a row from its cell."""
    out = {"completed": cell["completed"], "failures": cell["failures"],
           "engine_sha256": cell["boots"]["load"]["engine_sha256"]}
    for arm in (a for a in ("default", "off", "churned", "forced", *ACTIVATION_ARMS) if a in cell):
        scopes = cell[arm]["scopes"]
        out[arm] = {"min_recall_mean": min(s["recall_mean"] for s in scopes.values()),
                    "max_p50_ms": max(s["ms"]["p50"] for s in scopes.values()),
                    "max_p95_ms": max(s["ms"]["p95"] for s in scopes.values()),
                    "max_p99_ms": max(s["ms"]["p99"] for s in scopes.values()),
                    "unfiltered_hnsw_scans": {n: s["hnsw_scan_total"] for n, s in scopes.items() if s["unfiltered"]},
                    "scopes_without_hnsw_scan": sorted(n for n, s in scopes.items() if not s["hnsw_scan_total"])}
    out["oracle_hnsw_scans"] = cell["oracle"]["hnsw_scan_total"]
    out["oracle_sql_mismatch_queries"] = sum(cell["oracle"]["sql_set_mismatch_queries"].values())
    return out


class Tree:
    """An evidence root with its digest list, manifest and approval; ``pin`` re-signs what is on disk."""

    def __init__(self, root: Path, platforms: tuple[str, ...] = (ARCH,)) -> None:
        self.root = root
        self.platforms = platforms
        self.rerun: dict[tuple[str, str], str] = {}  # (platform, pair) -> the directory of its serving rerun
        self.manifest = root / "record" / "manifest.json"
        self.approval = root / "record" / "approval.json"
        self.manifest.parent.mkdir(parents=True)
        rows, assets, extra = {}, {}, {}
        for arch in platforms:
            rows[arch] = {short(version): self._pair(version, arch) for version in pg.PAIRS}
            self._shared(arch)
            archive = f"nexus-pg-{arch}.txz"
            assets[f"nexus-service-{arch}"] = "sha256:" + ENGINES[arch]
            assets[archive] = "sha256:" + sha((root / arch / "assets" / archive).read_bytes())
        self.write("release-1.0.4.json", json.dumps({"tag": TAG, "id": RELEASE_ID, "assets": assets}))
        for arch in platforms:
            extra.update(self._extra(arch, rows[arch]))
        self.doc: dict = {
            "tag": TAG, "commit": COMMIT, "draft": RELEASE_ID, "release_id": RELEASE_ID, "assets": assets,
            **rows,
            "matrix_extra": extra,
            "known_findings": [{"id": "K1", "finding": "The 19/1.0.0 pair is measured only. There is no signed "
                                                       "1.0.4 inventory, so its inventory is null."}],
        }
        self.pin()

    def _extra(self, arch: str, rows: dict) -> dict:
        """A platform's ``matrix_extra``; a second platform's entries are named ``<name>@<arch>``."""
        suffix = "" if arch == ARCH else f"@{arch}"
        extra = self._cell("cell-1024-17.12-0.8.7", "17.12/0.8.7", arch)
        activation = self._cell("cell-activate-17.12-0.8.7", "17.12/0.8.7", arch)
        signed = {v: rows[f"17/{v}"]["loaded"]["vector"] for v in ("0.8.7", "1.0.0")}
        cell = json.loads((self.root / activation[0]["path"]).read_text())
        return {
            f"cell_1024_17.12-0.8.7{suffix}": {
                "completed": True, "failures": [], "refs": extra, "summary": matrix_summary(
                    json.loads((self.root / extra[0]["path"]).read_text()))},
            f"activation_17.12-0.8.7-to-1.0.0{suffix}": {
                "completed": True, "failures": [], "refs": activation, "summary": matrix_summary(cell),
                "predeclared_sha256": cell["predeclared_sha256"], "signed_modules": signed,
                "pre_upgrade_vector": "0.8.7", "post_upgrade_vector": "1.0.0",
                "mapped_vector_before": [signed["0.8.7"]], "mapped_vector_after": [signed["1.0.0"]]}}

    # -- layout -------------------------------------------------------------------------------------------
    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    @staticmethod
    def pair_dir(pair: str) -> str:
        return pair.replace("/", "-")

    @staticmethod
    def run_name(pair: str, stage: str) -> str:
        return "run." + sha(f"{pair if stage not in ('baseline', 'inventory') else ''}{stage}")[:6]

    def matrix_dir(self, arch: str = ARCH) -> str:
        """One platform's record keeps the flat path; several name the platform."""
        return f"hnsw-matrix/results/{arch}" if len(self.platforms) > 1 else "hnsw-matrix/results"

    def rel(self, pair: str, stage: str, name: str, arch: str = ARCH) -> str:
        """``pair`` is the short form, ``stage`` as in ``AREAS``."""
        if name == "http.log" and (arch, pair) in self.rerun:
            return f"{self.rerun[arch, pair]}/{name}"
        stage = "repeat" if stage == "exit" and pair == "17/1.0.0" else stage
        name = "repeat.log" if name == "exit.log" and pair == "17/1.0.0" else name
        if stage == "":
            return f"{arch}/{name}"
        if stage == "cell":
            full = "19.0" if pair.startswith("19") else "17.12"
            return f"{self.matrix_dir(arch)}/cell-{full}-{pair.split('/')[1]}/{name}"
        return f"{arch}/evidence/{self.run_name(pair, stage)}/{self.pair_dir(pair)}/{name}"

    def stage_log(self, pair: str, stage: str, arch: str = ARCH) -> str:
        stage = "repeat" if stage == "exit" and pair == "17/1.0.0" else stage
        full = "19.0" if pair.startswith("19") else "17.12"
        return f"{arch}/evidence/{stage}-{full}-{pair.split('/')[1]}.log"

    # -- content ------------------------------------------------------------------------------------------
    @staticmethod
    def _fixture(name: str, arch: str) -> str:
        """An excerpt as ``arch``'s run would have written it: its name and its engine's digest."""
        return fixture(name).replace(ENGINE, ENGINES[arch]).replace(ARCH, arch)

    def _adapt(self, text: str, version: str, run: str, loaded: dict[str, str]) -> str:
        full, vector = version.split("/")
        major = full.split(".")[0]
        if major != "19":
            text = "".join(line for line in text.splitlines(keepends=True) if line.startswith("{")
                           or not any(only in line for only in ("amcheck", "gin_index_check", "||checked")))
        for name, digest in json.loads(fixture("loaded.json")).items():
            if name in loaded:
                text = text.replace(digest.removeprefix("sha256:"), loaded[name].removeprefix("sha256:"))
        text = text.replace("19.0/1.0.0", f"{full}/{vector}").replace("19-1.0.0", f"{major}-{vector}")
        text = text.replace("PostgreSQL 19.0", f"PostgreSQL {full}").replace("vector|1.0.0", f"vector|{vector}")
        text = re.sub(r"(?m)^(\d+)\|1\.0\.0$", rf"\g<1>|{vector}", text)
        return re.sub(r"run\.\w{6}", run, text)

    def _module_bytes(self, version: str) -> dict[str, bytes]:
        return {name: f"{version} {name} module bytes".encode() for name in ("postgres", *pg.modules_for(version, TAG))}

    def _archive(self, arch: str, asset: str, version: str, blobs: dict[str, bytes]) -> bytes:
        path = self.root / arch / "assets" / asset
        path.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(path, "w:xz") as archive:
            for name, blob in {**blobs, "plpgsql": plpgsql_bytes(version)}.items():
                member = tarfile.TarInfo("bundle/bin/postgres" if name == "postgres"
                                         else f"bundle/lib/postgresql/{name}.so")
                member.size = len(blob)
                archive.addfile(member, io.BytesIO(blob))
        return path.read_bytes()

    def _pair(self, version: str, arch: str) -> dict:
        pair = short(version)
        blobs = self._module_bytes(version)
        loaded = {name: "sha256:" + sha(blob) for name, blob in blobs.items()}
        loaded_json = json.dumps(loaded, sort_keys=True) + "\n"
        for stage in ("baseline", "inventory", *STAGES):
            real_stage = "repeat" if stage == "exit" and pair == "17/1.0.0" else stage
            run = self.run_name(pair, real_stage)
            for name in RUN_FILES[stage]:
                text = self._adapt(self._fixture(name, arch), version, run, loaded)
                if name in ("modules.log",):
                    text = re.sub(r"(?m)^\{.*\}$", loaded_json.strip(), text)
                self.write(self.rel(pair, stage, name, arch), text)
            self.write(self.rel(pair, stage, "loaded.json", arch), loaded_json)
            if stage == "inventory":
                continue
            self.write(self.rel(pair, stage, "engine.loaded", arch), self._fixture("engine.loaded", arch))
            self.write(self.rel(pair, stage, "version.json", arch), fixture("version.json"))
            if stage != "baseline":
                log = self.stage_log(pair, stage, arch)
                self.write(log, self._adapt(self._fixture("stage.log", arch), version, run, loaded))
                self.write(log[:-4] + ".status", fixture("stage.status"))
        inventory = None
        if not pair.startswith("19"):
            full, vector = version.split("/")
            asset = f"nexus-pg-{arch}-pg{full}-vector{vector}-pgbg2.0.5.txz"
            inventory = json.loads(self._fixture("inventory17.json", arch))
            inventory.update(pair=version, asset=asset, postgres=loaded["postgres"],
                             modules={k: v for k, v in loaded.items() if k != "postgres"},
                             digest="sha256:" + sha(self._archive(arch, asset, version, blobs)))
            self.write(f"{arch}/assets/{asset}.manifest.json", json.dumps(inventory))
        else:
            self._archive(arch, f"nexus-pg-{arch}.txz", version, blobs)
        refs = self._cell(f"cell-{version.replace('/', '-')}", version, arch)
        cell = json.loads((self.root / refs[0]["path"]).read_text())
        return {"engine": "sha256:" + ENGINES[arch], "loaded": loaded, "inventory": inventory,
                "result": "measured-only" if inventory is None else "pass", "matrix": matrix_summary(cell)}

    def _cell(self, name: str, version: str, arch: str = ARCH) -> list[dict[str, str]]:
        cell = json.loads(self._fixture("cell.json", arch))
        cell["pair"] = version
        if "1024" in name:  # the 1024-d cell also ran the forced arm
            cell["forced"] = json.loads(json.dumps(cell["default"]))
        if "activate" in name:  # an activation run has the upgraded, written and reindexed arms instead
            arm = cell.pop("default")
            del cell["off"], cell["churned"]
            for key in ACTIVATION_ARMS:
                cell[key] = json.loads(json.dumps(arm))
        base = f"{self.matrix_dir(arch)}/{name}"
        self.write(f"{base}/cell.json", json.dumps(cell, indent=1) + "\n")
        self.write(f"{base}/plans.txt", fixture("plans.txt"))
        return [{"path": f"{base}/{leaf}", "sha256": "sha256:" + sha((self.root / base / leaf).read_bytes())}
                for leaf in ("cell.json", "plans.txt")]

    def _shared(self, arch: str) -> None:
        for name, run in (("baseline.log", "baseline"), ("inventory.log", "inventory")):
            text = self._fixture(name, arch)
            self.write(f"{arch}/{name}", re.sub(r"run\.\w{6}", self.run_name("", run), text))
        self.write(f"{arch}/audit-move.log", fixture("audit-move.log"))
        self.write(f"{arch}/ci-checks.json", fixture("ci-checks.json"))
        self.write("hnsw-matrix/harness/predeclared.json", fixture("predeclared.json"))

    # -- signing and mutation -----------------------------------------------------------------------------
    def pin(self, *, skip: tuple[str, ...] = (), refs: bool = True) -> None:
        unlisted = {"record", "evidence.sha256"}
        files = sorted(p for p in self.root.rglob("*") if p.is_file() and p.suffix != ".txz"
                       and p.relative_to(self.root).parts[0] not in unlisted)
        digests = {str(p.relative_to(self.root)): sha(p.read_bytes()) for p in files}
        for path in skip:
            del digests[path]
        listing = self.root / "evidence.sha256"
        listing.write_text("".join(f"{d}  {p}\n" for p, d in digests.items()))
        self.doc["evidence_sha256"] = {"path": "evidence.sha256", "files": len(digests),
                                       "sha256": "sha256:" + sha(listing.read_bytes())}
        if refs:
            for arch in self.platforms:
                for pair, row in self.doc.get(arch, {}).items():
                    row["evidence"] = {
                        area: " ; ".join(f"file {p} sha256:{digests.get(p, '0' * 64)}"
                                         for p in (self.rel(pair, stage, name, arch) for stage, name in files_))
                        for area, files_ in AREAS.items()}
            for entry in self.doc.get("matrix_extra", {}).values():
                for ref in entry["refs"]:
                    ref["sha256"] = "sha256:" + digests.get(ref["path"], "0" * 64)
        self.save()

    def save(self) -> None:
        self.manifest.write_text(json.dumps(self.doc))
        self.approval.write_text(json.dumps({"tag": TAG, "decision": "release",
                                             "manifest_sha256": sha(self.manifest.read_bytes())}))

    def edit(self, relative: str, old: str, new: str, *, pin: bool = True) -> None:
        path = self.root / relative
        text = path.read_text()
        assert old in text, (relative, old)
        path.write_text(text.replace(old, new, 1))
        if pin:
            self.pin()

    def edit_cell(self, pair: str, change, arch: str = ARCH) -> None:
        """Change a row's search cell and re-derive the row summary, so only the cell's own content is wrong."""
        path = self.root / self.rel(pair, "cell", "cell.json", arch)
        cell = json.loads(path.read_text())
        change(cell)
        path.write_text(json.dumps(cell, indent=1) + "\n")
        self.doc[arch][pair]["matrix"] = matrix_summary(cell)
        self.pin()

    def drop_lines(self, relative: str, pattern: str) -> None:
        path = self.root / relative
        lines = path.read_text().splitlines(keepends=True)
        kept = [line for line in lines if not re.search(pattern, line.rstrip("\n"))]
        assert len(kept) < len(lines), (relative, pattern)
        path.write_text("".join(kept))
        self.pin()

    def unfilter(self) -> None:
        """Give every mapping listing a libc line, as an unfiltered ``/proc/PID/maps`` would have."""
        for pair in self.doc[ARCH]:
            for name in ("modules.log", "align.log"):
                path = self.root / self.rel(pair, "inventory", name)
                path.write_text(LIBC + path.read_text())
        self.pin()
