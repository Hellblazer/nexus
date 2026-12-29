# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.12, RDR-272; scripts/engine_qualification_evidence.py
# class: U
"""Check the addendum a published qualification record is supplemented by (RDR-272).

``addendum.json``, committed beside the record's ``manifest.json``, pins the runs made after publication.
It is the trust root for them, as the manifest is for the published evidence; ADDENDUM_ROOT holds only files::

    {"manifest_sha256": "<the published manifest>", "platform": "linux-arm64",
     "excluded": {"red-1.0.1": "<why this directory is no evidence for the record>"},
     "items": [{"dir": "nexus-qouqu.1.11", "kind": "maps|results|job", "supplements": "<published check>",
                "engine": "sha256:...", "pairs": ["17.12/0.8.7"], "sums": {"SHA256SUMS": "sha256:..."},
                "controls": [result file], "verdicts": {log: [line]}, "engine_bound": false}]}

Every directory under ADDENDUM_ROOT is an item or is excluded with a reason. ``sums`` names each digest list of
the item and its own digest; every file a list names is checked, and only listed files are read. A result file
is any ``out/*.json`` or ``chain*.json``: it names its ``pair`` and ``started``, and its pair is one of the item's.
Logs and status files of ``maps`` and ``results`` items are not judged.

``results`` items judge the newest result file of each pair and harness: it must have completed and passed on
the record's engine and release. Older ones are not held: ``superseded_red`` lists those that were no pass and,
for a chain run, whatever its mappings show. A ``controls`` run is left
out only if it ran other engine bytes. ``maps`` items must have ``chain*.json`` runs that mapped at least
``MAPS_MUST_MAP``. A chain run, in any item, carries unfiltered per-process maps: every mapped library is a
module the row records, or one ``ACCEPTED_ARCHIVE_MEMBERS`` names, with that digest, from the run's one
bundle, or a system library. In the harness's fault-injection stages the module it swaps (pg_background) may be
deleted or differ.

``job`` items end with ``job.rc`` 0 and the verdict lines the item names, cover each pair with a line that is
not one ``baseline.log`` printed, have no failure line in any listed log, ``pass`` in every listed status file
and no unlisted log or status file. An engine is bound by ``engine.loaded`` or by a result file's ``boots``;
every run directory that booted an engine has one. Release and modules are checked only where the run recorded
``version.json``, ``boots`` or ``loaded.json``. A pair a run directory names is one of ``pairs``, or one of ``baseline_only``, which ``baseline.log``
must have passed. Result files that carry a verdict are judged as above. A job whose files record no engine
holds unless the item declares ``"engine_bound": false``; it is then named in ``no_engine_binding``.

Every problem is collected, not only the first; the record stays held while any remains.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path

import pg_candidate_manifest as pg

import engine_qualification_files as files
from engine_qualification import _unique, engine_asset, require

# Stages in which the chain harnesses replace pg_background on disk on purpose.
FAULT_STAGES = frozenset({"file-replaced-retained", "file-replaced-new-backends", "wrong-bytes",
                          "replaced-while-running", "replaced-new-session", "replaced-next-move",
                          "restored-no-restart"})
SWAPPED = "pg_background"
VERDICT_LINE = re.compile(r"\bPASS\b|\bcomplete\b")
ENGINE_LOG = re.compile(r"engine(-\w+)?\.log")  # with version.json, what a run that booted an engine leaves
VERDICT_FIELDS = frozenset({"completed", "passed", "failures"})
PAIR_DIRECTORIES = {f"{version.split('.')[0]}-{version.split('/')[1]}": version for version in pg.PAIRS}
# Modules no signed inventory or row records, accepted because the released archive holds these bytes. Each
# entry is a named decision; the addendum cannot add one. (tag, PostgreSQL version, module) -> digest.
# plpgsql.so for engine-service-v1.0.4 only: T2 nexus/sam-ruling-rdr272-f16-deadline-plpgsql-2026-12-29. Later
# tags bind it in the signed inventory (pg_candidate_manifest.modules_for).
ACCEPTED_ARCHIVE_MEMBERS = {
    ("engine-service-v1.0.4", "17.12", "plpgsql"):
        "sha256:21ebc6a13b14bfe39830d3488db0b39989b08b4629c3d160482ab9a16b366e8e",
    ("engine-service-v1.0.4", "19.0", "plpgsql"):
        "sha256:393e599d361158014017975a256b49e4334f3da3f68d52f90e05ca26c1ffc792",
}
# A maps run that never loaded these examined nothing the engine's search and chunk work loads.
MAPS_MUST_MAP = ("vector", "pg_background")
TOP_KEYS = frozenset({"manifest_sha256", "platform", "items", "excluded"})
ITEM_KEYS = frozenset({"dir", "kind", "supplements", "engine", "pairs", "sums", "controls", "verdicts",
                       "engine_bound", "baseline_only"})
NOT_CHECKED = (
    "logs and status files of maps and results items are not judged",
    "files an item's digest lists do not name are not read; an unlisted result file holds, and so does an unlisted "
    ".log or .status in a job item",
    "job runs: the release is checked only where version.json or boots record it, and the modules only where "
    "loaded.json records them",
    "a re-pin shows in the addendum.json diff only as a changed digest: read superseded_red, excluded and "
    "no_engine_binding in the run output",
    "the addendum's trust root is the committed addendum.json: nothing signs it, and whoever edits it can exclude "
    "a directory, re-pin changed files, choose a job's pairs and verdict lines or declare engine_bound false",
    "an excluded directory is never read: excluding one that holds a red run removes that run, and only the reason "
    "written beside it says why",
    "addendum result files: their verdict and engine, not what their checks measured",
    "which run is newest is read from the file's own started field; a run that wrote no result file is not seen",
    "files that lie beside item directories, in the addendum root or a directory above an item, are not read",
    "a control need only have run other engine bytes; that it failed as intended is not checked",
    "maps runs: the processes their harness sampled, not the published stages' processes; anonymous and "
    "system-library mappings are not inventoried; a row is supplemented even when a recorded module other than "
    "vector and pg_background was never mapped (modules_never_mapped)",
    "job items: a result file with no verdict field (no_verdict_field) is not judged; ERROR lines are counted "
    "(error_lines) and not held, since expected refusals print them; FAIL and Traceback lines are held",
    "which runs and items an addendum must carry",
)


def _row(manifest: dict, platform: str, version: str) -> dict:
    full, vector = version.split("/")
    return manifest[platform][f"{full.split('.')[0]}/{vector}"]


class Addendum:
    """One addendum judged against one published record; ``held`` collects what does not hold."""

    def __init__(self, record: Path, root: Path, manifest: dict, evidence_root: Path) -> None:
        self.root, self.manifest, self.evidence_root = root, manifest, evidence_root
        raw = record.read_bytes()
        self.sha256 = hashlib.sha256(raw).hexdigest()
        self.doc = json.loads(raw, object_pairs_hook=_unique)
        self.platform = self.doc["platform"]
        self.release = manifest["tag"].removeprefix("engine-service-v")
        self.engine = manifest["assets"][engine_asset(self.platform)]
        self.held: list[str] = []
        self.items: dict[str, dict] = {}
        self.maps: dict[str, list[str]] = {}  # version -> the maps runs that passed the module rule
        self.seen_modules: dict[str, set[str]] = {}
        self.controls: list[str] = []
        self.no_pass_flag: list[str] = []
        self.superseded_red: list[str] = []
        self.unbound: list[str] = []
        self.unbound_runs: dict[str, list[str]] = {}
        self.no_verdict_field: list[str] = []
        self.error_lines: dict[str, int] = {}
        self.baseline_only: dict[str, list[str]] = {}
        self.runs_used: list[str] = []
        self.members: dict[tuple[str, str], str] = {}
        self.accepted_used: set[str] = set()

    def _try(self, where: str, check, *args: object) -> None:
        try:
            check(*args)
        except SystemExit as error:
            self.held.append(f"{where}: {str(error).removeprefix('Release held: ')}")
        except files.MALFORMED as error:
            self.held.append(f"{where}: malformed or unreadable: {type(error).__name__}: {error}")

    # -- items --------------------------------------------------------------------------------------------
    def _listed(self, item: dict) -> dict[str, str]:
        """Item-relative path -> digest of every file the item's digest lists name, each verified."""
        base = files.inside(self.root, item["dir"], "the addendum root")
        require(bool(item["sums"]), "no digest list")
        listed: dict[str, str] = {}
        for name, digest in item["sums"].items():
            sums = files.inside(base, name, "the item directory")
            require("sha256:" + files.sha(sums) == digest, f"digest list {name} changed since it was pinned")
            prefix = Path(name).parent
            for path, sha256 in files.digest_list(sums).items():
                relative = str(prefix / path.removeprefix("./"))
                files.verify_listed(base, relative, sha256)
                listed[relative] = sha256
        return listed

    def _item(self, item: dict) -> None:
        self.held += [f"{item.get('dir', '?')}: unknown key {key}" for key in sorted(set(item) - ITEM_KEYS)]
        require(isinstance(item["supplements"], str) and bool(item["supplements"]), "no supplements named")
        require(item["engine"] == self.engine, "another engine than the record's")
        require(bool(item["pairs"]) and set(item["pairs"]) <= set(pg.PAIRS), "names no database pair of the record")
        require(item["kind"] in ("maps", "results", "job"), f"unknown kind {item['kind']!r}")
        listed = self._listed(item)
        base = self.root / item["dir"]
        self.items[item["dir"]] = {"kind": item["kind"], "supplements": item["supplements"], "files": len(listed)}
        if item["kind"] == "job":
            self._try(item["dir"], self._job, item, base, listed)
        self._results(item, base, listed)

    # -- result files -------------------------------------------------------------------------------------
    @staticmethod
    def _family(relative: str) -> str:
        """The harness a result file came from, whatever round wrote it: chain3.json -> chain."""
        return Path(relative).stem.rstrip("0123456789")

    def _result_files(self, item: dict, base: Path, listed: dict[str, str]) -> dict[str, dict]:
        """The result files of an item: every ``out/*.json`` and ``chain*.json``, and any other JSON naming a run."""
        results: dict[str, dict] = {}
        for path in sorted(base.rglob("*.json")):
            relative = str(path.relative_to(base))
            named = path.parent.name == "out" or path.name.startswith("chain")
            data = json.loads(path.read_text()) if path.stat().st_size else None
            complete = isinstance(data, dict) and {"pair", "started"} <= set(data)
            if not (named or complete):
                continue
            require(relative in listed, f"unpinned result {relative}: its digest list does not name it")
            if complete:
                results[relative] = data
            else:
                self.held.append(f"{item['dir']}/{relative}: a result file that is empty or lacks pair and started")
        return results

    def _results(self, item: dict, base: Path, listed: dict[str, str]) -> None:
        """Judge the newest result of each pair and harness; in a job, only the files that carry a verdict."""
        job = item["kind"] == "job"
        require(job or "baseline_only" not in item, "baseline_only is for job items")
        results = self._result_files(item, base, listed)
        judged_pairs = [*item["pairs"], *item.get("baseline_only", ())]
        self.held += [f"{item['dir']}: a result for a pair the item does not name: {pair}"
                      for pair in sorted({str(data["pair"]) for data in results.values()} - set(judged_pairs))]
        if job:
            judged = {path: data for path, data in results.items()
                      if VERDICT_FIELDS & set(data) or Path(path).name.startswith("chain")}
            self.no_verdict_field += [f"{item['dir']}/{path}" for path in results if path not in judged]
            results = judged
        controls = self._controls(item, results)
        chosen: dict[tuple[str, str], str] = {}
        for relative, data in results.items():
            if relative in controls:
                continue
            key = (data["pair"], self._family(relative))
            if key not in chosen or results[chosen[key]]["started"] < data["started"]:
                chosen[key] = relative
        for relative, data in results.items():
            if relative not in controls and relative not in chosen.values():
                self._superseded(f"{item['dir']}/{relative}", data)
        for version in judged_pairs:
            runs = sorted(path for (pair, _), path in chosen.items() if pair == version)
            require(job or bool(runs), f"{version}: no result for the pair")
            maps = [path for path in runs if Path(path).name.startswith("chain")]
            require(item["kind"] != "maps" or bool(maps), f"{version}: no maps run")
            for relative in runs:
                self.runs_used.append(f"{item['dir']}/{relative}")
                self._run(item["kind"], f"{item['dir']}/{relative}", version, results[relative])

    def _controls(self, item: dict, results: dict[str, dict]) -> set[str]:
        """The declared controls that really are: a run of the record's own engine is judged like any other."""
        declared = set(item.get("controls", ()))
        require(declared <= set(results), "names a control run that is no listed result")
        controls = set()
        for name in sorted(declared):
            if all(isinstance(results[name].get(key), str) and results[name][key] != self.engine
                   for key in ("engine_sha256", "live_sha256")):
                controls.add(name)
                self.controls.append(f"{item['dir']}/{name}")
            else:
                self.held.append(f"{item['dir']}/{name}: declared control ran the record's engine, or names none")
        return controls

    def _superseded(self, path: str, result: dict) -> None:
        """A run a newer one replaces is not held: list why it was no pass, and what its mappings show."""
        reasons = [reason] if (reason := self._red(result)) else []
        if Path(path).name.startswith("chain") and result["pair"] in pg.PAIRS:
            try:
                reasons += self._modules(result["pair"], result, ())[0]
            except SystemExit as error:
                reasons.append(str(error).removeprefix("Release held: "))
            except files.MALFORMED as error:
                reasons.append(f"mappings malformed or unreadable: {type(error).__name__}: {error}")
        if reasons:
            self.superseded_red.append(f"{path} ({result['pair']}): {'; '.join(reasons)}")

    def _run(self, kind: str, path: str, version: str, result: dict) -> None:
        """One run's verdict and, in a maps item, its mappings; a row is supplemented only when both hold."""
        where, before = f"{path} ({version})", len(self.held)
        self._try(where, self._verdict, path, result)
        if Path(path).name.startswith("chain"):
            required = MAPS_MUST_MAP if kind == "maps" else ()
            self._try(where, self._judge_maps, where, version, result, required)
            if kind == "maps" and len(self.held) == before:
                self.maps.setdefault(version, []).append(path)

    def _red(self, result: dict) -> str:
        """Why a result is no pass on the record's engine and release; empty when it is one."""
        failures = result.get("failures", [])
        if result.get("completed") is not True or result.get("passed", True) is not True or failures != []:
            return "did not pass: " + ("; ".join(map(str, failures)) or "not completed")
        if result.get("engine_sha256") != self.engine or result.get("live_sha256") != self.engine:
            return "ran another engine"
        return "" if result.get("release_version") == self.release else "ran another release"

    def _verdict(self, path: str, result: dict) -> None:
        reason = self._red(result)
        require(not reason, reason)
        if "passed" not in result:
            self.no_pass_flag.append(path)

    # -- unfiltered maps ----------------------------------------------------------------------------------
    @staticmethod
    def _processes(result: dict) -> Iterator[tuple[str, dict]]:
        inventory = result.get("library_inventory")
        if inventory is not None:
            stages = {name: value["processes"] for name, value in inventory.items()}
        else:
            stages = result.get("stages", {})
        require(bool(stages), "no unfiltered maps")
        for stage, processes in stages.items():
            for process in processes:
                require("libraries" in process, "no unfiltered maps")
                yield stage, process

    def _accepted(self, version: str, name: str) -> str | None:
        """The digest a named rule accepts for a module no row records, checked against the release archive."""
        digest = ACCEPTED_ARCHIVE_MEMBERS.get((self.manifest["tag"], version.split("/")[0], name))
        if digest is None:
            return None
        require(self._member(version, name) == digest,
                f"the digest accepted by name for {name} is not the release archive member")
        self.accepted_used.add(f"{version} {name} {digest}")
        return digest

    def _member(self, version: str, name: str) -> str:
        if (version, name) not in self.members:
            self.members[version, name] = self._read_member(version, name)
        return self.members[version, name]

    def _read_member(self, version: str, name: str) -> str:
        """A module's digest inside the pair's release archive, itself bound to the release or the inventory."""
        full, vector = version.split("/")
        inventory = _row(self.manifest, self.platform, version)["inventory"]
        if inventory is None:
            asset = f"nexus-pg-{self.platform}.txz"
            expected = self.manifest["assets"][asset]
        else:
            asset = f"nexus-pg-{self.platform}-pg{full}-vector{vector}-pgbg2.0.5.txz"
            expected = inventory["digest"]
        archive = self.evidence_root / self.platform / "assets" / asset
        require(archive.is_file() and "sha256:" + files.sha(archive) == expected,
                f"the release archive {asset} is missing or not the release's")
        return files.archive_members(archive, {f"bundle/lib/postgresql/{name}.so": name}).get(name, "")

    def _judge_maps(self, where: str, version: str, result: dict, required: tuple[str, ...]) -> None:
        problems, seen = self._modules(version, result, required)
        self.seen_modules.setdefault(version, set()).update(seen)
        self.held += [f"{where}: {problem}" for problem in problems]

    def _modules(self, version: str, result: dict, required: tuple[str, ...]) -> tuple[list[str], set[str]]:
        """Every mapped library of every sampled process: (each distinct problem, the modules mapped)."""
        loaded = _row(self.manifest, self.platform, version)["loaded"]
        problems: dict[str, None] = {}
        roots: set[str] = set()
        seen: set[str] = set()
        engine_backends = 0
        for stage, process in self._processes(result):
            fault = stage in FAULT_STAGES
            paths = [library["path"] for library in process["libraries"]]
            servers = [path for path in paths if path.endswith("/bundle/bin/postgres")]
            if len(servers) != 1:
                problems["examined nothing: a process maps no server binary"] = None
                continue
            root = servers[0].removesuffix("bin/postgres")
            roots.add(root)
            if not any(re.search(r"/libc(\.so|-)", path) for path in paths):
                problems["examined nothing: a listing without the C library was filtered"] = None
            engine_backends += not fault and "nexus_svc" in process["kind"]
            for library in process["libraries"]:
                path, name = library["path"], Path(library["path"]).name
                stem = name.removesuffix(".so")
                if not path.startswith(root):
                    if library["deleted"]:
                        problems[f"{name} is mapped deleted: {path}"] = None
                    system = path.startswith(files.SYSTEM_LIBRARIES) and "/postgresql/" not in path
                    if not system:
                        problems[f"unknown loaded module outside the run's bundle: {path}"] = None
                    elif stem in loaded or stem in files.UNRECORDED:
                        problems[f"{name} is mapped outside the run's bundle: {path}"] = None
                    continue
                wanted = root + ("bin/postgres" if stem == "postgres" else f"lib/postgresql/{stem}.so")
                if path != wanted:
                    problems[f"unknown loaded module outside the module directory: {path}"] = None
                    continue
                swapped = fault and stem == SWAPPED
                if not swapped:  # a fault stage's stand-in is not the module mapped
                    seen.add(stem)
                digest = loaded.get(stem) or self._accepted(version, stem)
                if digest is None:
                    same = library.get("sha256") == self._member(version, stem)
                    problems[f"unknown loaded module {stem}: no recorded digest and no rule accepts it (mapped "
                             f"{library.get('sha256')}, which {'equals' if same else 'differs from'} the release "
                             "archive member)"] = None
                elif library.get("sha256") != digest and not swapped:
                    problems[f"{name} differs from the recorded digest"] = None
                if library["deleted"] and not swapped:
                    problems[f"{name} is mapped deleted"] = None
        if not engine_backends:
            problems["examined nothing: no engine backend outside the fault stages"] = None
        if len(roots) > 1:
            problems["processes map more than one bundle"] = None
        for name in required:
            if name not in seen:
                problems[f"the maps run never mapped {name}"] = None
        return list(problems), seen

    # -- jobs ---------------------------------------------------------------------------------------------
    @staticmethod
    def _names(version: str, line: str) -> bool:
        """Whether a verdict line names the pair, by its name or its PostgreSQL major."""
        return version in line or re.search(rf"\bPG{version.split('.')[0]}\b", line) is not None

    def _job(self, item: dict, base: Path, listed: dict[str, str]) -> None:
        def read(relative: str) -> str:
            require(relative in listed, f"{relative} is not in its digest list")
            return (base / relative).read_text(errors="replace")

        self.held += [f"{item['dir']}: {relative} is in the item and no digest list names it"
                      for relative in sorted(str(path.relative_to(base)) for path in base.rglob("*")
                                             if path.suffix in (".log", ".status"))
                      if relative not in listed]
        self._job_pairs(item, listed, read)
        booted: dict[Path, set[str]] = {}  # run directory -> the engine logs in it
        for path in map(Path, listed):
            if path.name == "version.json" or ENGINE_LOG.fullmatch(path.name):
                booted.setdefault(path.parent, set()).update({path.name} - {"version.json"})
        boots = self._boots(item, listed, read)
        without = sorted(str(run) for run, logs in booted.items()
                         if str(run / "engine.loaded") not in listed
                         and not (logs and logs <= boots.get(run, set())))
        require(read("job.rc").strip() == "0", "job.rc is not 0")
        for relative in sorted(listed):
            if relative.endswith(".log"):
                text = read(relative)
                files.clean(relative, text)
                if errors := len(re.findall(r"^.*\bERROR\b.*$", text, re.M)):
                    self.error_lines[item["dir"]] = self.error_lines.get(item["dir"], 0) + errors
            elif relative.endswith(".status"):
                require(read(relative).strip() == "pass", f"{relative} does not read pass")
        baseline = {line for relative in listed if Path(relative).name == "baseline.log"
                    for line in read(relative).splitlines()}
        named: list[str] = []
        for log, lines in item["verdicts"].items():
            text = read(log)
            files.clean(log, text)
            for line in lines:
                require(bool(VERDICT_LINE.search(line)), f"{line!r} is no verdict line")
                require(line in text.splitlines(), f"{log} lacks its verdict line {line!r}")
                if line not in baseline:  # a baseline pass is not the job's own check of the pair
                    named.append(line)
        for version in item["pairs"]:
            require(any(self._names(version, line) for line in named), f"names no verdict line for {version}")
        engines = sum(map(len, boots.values()))
        for relative in sorted(listed):
            path = Path(relative)
            if path.name not in ("engine.loaded", "version.json", "loaded.json"):
                continue
            version = PAIR_DIRECTORIES.get(path.parent.name)
            pairs = [version] if version else item["pairs"]
            digest = self.engine
            if path.name == "engine.loaded":
                engines += 1
                require(re.fullmatch(rf"{digest.removeprefix('sha256:')}  /proc/\d+/exe\n?", read(relative))
                        is not None, f"{relative} is not the row's engine")
            elif path.name == "version.json":
                require(json.loads(read(relative))["release_version"] == self.release,
                        f"{relative} is not release {self.release}")
            else:
                measured = json.loads(read(relative), object_pairs_hook=_unique)
                require(any(measured == _row(self.manifest, self.platform, v)["loaded"] for v in pairs),
                        f"{relative} differs from the recorded module digests")
        wholly_unbound = not engines and item.get("engine_bound", True) is False
        if not wholly_unbound:
            self.held += [f"{item['dir']}: {run} booted an engine and records no engine.loaded" for run in without]
        if not engines:
            require(wholly_unbound, "binds no engine: no engine.loaded is listed")
            self.unbound.append(item["dir"])
            self.unbound_runs[item["dir"]] = without

    def _boots(self, item: dict, listed: dict[str, str], read: Callable[[str], str]) -> dict[Path, set[str]]:
        """Run directory -> the engine logs a result file there binds through its ``boots``, each checked."""
        bound: dict[Path, set[str]] = {}
        for relative in sorted(listed):
            if not relative.endswith(".json") or Path(relative).name in ("loaded.json", "version.json"):
                continue
            data = json.loads(read(relative) or "null")
            for name, boot in (data.get("boots") or {}).items() if isinstance(data, dict) else ():
                release = (boot.get("version") or {}).get("release_version", boot.get("release_version"))
                if boot.get("engine_sha256") == boot.get("live_sha256") == self.engine and release == self.release:
                    bound.setdefault(Path(relative).parent, set()).add(f"engine-{name}.log")
                else:
                    self.held.append(f"{item['dir']}/{relative}: boot {name} is not the row's engine and release")
        return bound

    def _job_pairs(self, item: dict, listed: dict[str, str], read: Callable[[str], str]) -> None:
        """Every pair a run directory names is one of the item's, judged or declared as run for the baseline only."""
        alone = list(item.get("baseline_only", ()))
        require(set(alone) <= set(pg.PAIRS) and not set(alone) & set(item["pairs"]),
                "baseline_only names a judged pair or none of the record's")
        ran = {PAIR_DIRECTORIES[part] for relative in listed for part in Path(relative).parts[:-1]
               if part in PAIR_DIRECTORIES}
        self.held += [f"{item['dir']}: its runs name a pair the item does not: {pair}"
                      for pair in sorted(ran - set(item["pairs"]) - set(alone))]
        passed = {line for relative in listed if Path(relative).name == "baseline.log"
                  for line in read(relative).splitlines()}
        beyond = [line for relative in listed
                  if relative.endswith(".log") and Path(relative).name != "baseline.log"
                  for line in read(relative).splitlines() if VERDICT_LINE.search(line) and line not in passed]
        for version in alone:
            require(f"PASS {version}" in passed, f"no baseline.log passed {version}")
            require(not any(self._names(version, line) for line in beyond),
                    f"{version} is not baseline_only: a log other than baseline.log passed it")
        if alone:
            self.baseline_only[item["dir"]] = alone

    # -- the whole addendum -------------------------------------------------------------------------------
    def directories(self) -> dict[str, str]:
        """Hold every directory that is neither an item nor excluded with a reason; return the exclusions."""
        items = [Path(item["dir"]) for item in self.doc["items"]]
        excluded: dict[Path, str] = {}
        for name, reason in self.doc.get("excluded", {}).items():
            path = Path(name)
            if any(path.is_relative_to(item) or item.is_relative_to(path) for item in items):
                self.held.append(f"excluded {name} holds or lies within an item")
            elif not (isinstance(reason, str) and reason.strip()):
                self.held.append(f"excluded {name} gives no reason")
            else:
                excluded[path] = reason

        def walk(directory: Path) -> None:
            for sub in sorted(path for path in directory.iterdir() if path.is_dir()):
                name = sub.relative_to(self.root)
                if name in items or name in excluded:
                    continue
                if any(path.is_relative_to(name) for path in (*items, *excluded)):
                    walk(sub)
                else:
                    self.held.append(f"evidence directory {name} is neither an item nor excluded")

        walk(self.root)
        return {str(path): reason for path, reason in excluded.items()}


def check(record: Path, root: Path, manifest: dict, manifest_raw: bytes, evidence_root: Path) -> dict[str, object]:
    """What the addendum beside ``record`` holds against it, and which rows' unfiltered maps passed."""
    addendum = Addendum(record.with_name("addendum.json"), root, manifest, evidence_root)
    require(addendum.doc["manifest_sha256"] == hashlib.sha256(manifest_raw).hexdigest(),
            "the addendum supplements another record")
    addendum.held += [f"addendum.json: unknown key {key}" for key in sorted(set(addendum.doc) - TOP_KEYS)]
    for item in addendum.doc["items"]:
        addendum._try(item.get("dir", "?"), addendum._item, item)
    excluded = addendum.directories()
    runs, never = {}, {}
    for version, paths in sorted(addendum.maps.items()):
        full, vector = version.split("/")
        label = f"{addendum.platform} {full.split('.')[0]}/{vector}"
        runs[label] = paths[-1]
        never[label] = sorted(set(_row(manifest, addendum.platform, version)["loaded"])
                              - addendum.seen_modules.get(version, set()))
    return {"held": addendum.held, "sha256": addendum.sha256, "items": addendum.items, "maps_runs": runs,
            "modules_never_mapped": never, "controls": addendum.controls,
            "no_pass_flag": sorted(set(addendum.no_pass_flag)), "superseded_red": addendum.superseded_red,
            "no_engine_binding": addendum.unbound,
            "unbound_runs": addendum.unbound_runs, "accepted_by_rule": sorted(addendum.accepted_used),
            "no_verdict_field": addendum.no_verdict_field, "error_lines": addendum.error_lines,
            "baseline_only": addendum.baseline_only,
            "runs_used": sorted(addendum.runs_used), "excluded": excluded}
