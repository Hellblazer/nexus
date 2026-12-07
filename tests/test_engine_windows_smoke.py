# SPDX-License-Identifier: AGPL-3.0-or-later
"""The windows-x64 engine smoke (RDR-224 P1.2, nexus-f9bgu.9).

``scripts/engine_windows_smoke.py`` boots the packaged engine exe against the
Windows PostgreSQL bundle, the way service/native-smoke.sh does against a Docker
pgvector on the other three legs. The process launcher, the HTTP client, the
command runner and the platform are injected, so both the Windows and the
non-Windows branch run here on every OS and nothing skip-passes on a laptop. The
real run (a real exe, the real bundle, a real bge embedding) happened on
qwentescence and is recorded on the bead.
"""

from __future__ import annotations

import hashlib
import io
import json
import lzma
import re
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

import build_pg_bundle_windows as bw
import engine_windows_smoke as es
import pg_bundle_windows_smoke as sm
import windows_engine_release as wer
from tests._module_seam import setattr_in

REPO = Path(__file__).resolve().parent.parent
CHANGELOG = REPO / "service" / "src" / "main" / "resources" / "db" / "changelog"


@pytest.fixture(autouse=True)
def _runtime_dlls_are_signed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The packaging round trip below stages fake DLLs on any OS; Authenticode is asked of a real file on Windows only."""
    monkeypatch.setattr(bw, "read_authenticode", lambda path: bw.Signature("Valid", "CN=Microsoft Windows, O=Microsoft Corporation, C=US"))


# --------------------------------------------------------------------------- #
# The expected changeset count is read from the changelog
# --------------------------------------------------------------------------- #


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_changeset_count_follows_includes_and_ignores_comments(tmp_path: Path) -> None:
    root = tmp_path / "db" / "changelog"
    _write(root / "db.changelog-master.xml", """<databaseChangeLog>
      <!-- <include file="db/changelog/commented.xml"/> -->
      <include file="db/changelog/a.xml"/>
      <include file="db/changelog/b.xml"/>
      <changeSet id="own" author="x"><sql>select 1</sql></changeSet>
    </databaseChangeLog>""")
    _write(root / "a.xml", """<databaseChangeLog>
      <changeSet id="1" author="x"/><changeSet id="2" author="x" runAlways="true"/>
      <!-- <changeSet id="old" author="x"/> -->
    </databaseChangeLog>""")
    _write(root / "b.xml", "<databaseChangeLog><changeSet id=\"3\" author=\"x\"/></databaseChangeLog>")
    _write(root / "commented.xml", "<databaseChangeLog><changeSet id=\"9\" author=\"x\"/></databaseChangeLog>")
    assert es.changeset_count(root) == 4


def test_changeset_count_on_the_real_changelog_is_the_sum_over_its_includes() -> None:
    n = es.changeset_count(CHANGELOG)
    assert n >= 500  # 508 on 2026-10-05; the count is read, never hardcoded, so only a floor is asserted
    strip = lambda t: re.sub(r"<!--.*?-->", "", t, flags=re.S)  # noqa: E731
    master = strip((CHANGELOG / "db.changelog-master.xml").read_text(encoding="utf-8"))
    files = re.findall(r'<include\s+file="db/changelog/([^"]+)"', master)
    assert len(set(files)) == len(files), "the master includes a file twice: Liquibase would run it once"
    independent = len(re.findall(r"<changeSet\b", master)) + sum(
        len(re.findall(r"<changeSet\b", strip((CHANGELOG / f).read_text(encoding="utf-8")))) for f in files
    )
    assert n == independent


def test_changeset_count_refuses_a_missing_master_or_an_empty_changelog(tmp_path: Path) -> None:
    with pytest.raises(es.SmokeError, match="master"):
        es.changeset_count(tmp_path)
    _write(tmp_path / "db.changelog-master.xml", "<databaseChangeLog/>")
    with pytest.raises(es.SmokeError, match="no changeSet"):
        es.changeset_count(tmp_path)


def test_changeset_count_refuses_an_include_that_does_not_exist(tmp_path: Path) -> None:
    _write(tmp_path / "db.changelog-master.xml", '<databaseChangeLog><include file="db/changelog/gone.xml"/></databaseChangeLog>')
    with pytest.raises(es.SmokeError, match="gone.xml"):
        es.changeset_count(tmp_path)


# --------------------------------------------------------------------------- #
# The bge model
# --------------------------------------------------------------------------- #


def test_model_pins_equal_the_prime_action_s() -> None:
    action = (REPO / ".github" / "actions" / "prime-bge-onnx" / "action.yml").read_text(encoding="utf-8")
    assert re.search(rf"MODEL_SHA256: {es.MODEL_PINS['model.onnx']}\b", action)
    assert re.search(rf"TOKENIZER_SHA256: {es.MODEL_PINS['tokenizer.json']}\b", action)
    assert re.search(rf"default: {es.MODEL_ASSET_TAG}\b", action)


def _fetcher(blobs: dict[str, bytes], calls: list[str]):
    def fetch(url: str, dest: Path) -> None:
        calls.append(url)
        dest.write_bytes(blobs[url.rsplit("/", 1)[1]])
    return fetch


def _pins(blobs: dict[str, bytes]) -> dict[str, str]:
    return {n: hashlib.sha256(b).hexdigest() for n, b in blobs.items()}


BLOBS = {"model.onnx": b"onnx-bytes", "tokenizer.json": b"{}"}


def test_ensure_model_downloads_what_is_absent_and_verifies_it(tmp_path: Path) -> None:
    calls: list[str] = []
    model = es.ensure_model(tmp_path, fetch=_fetcher(BLOBS, calls), repo="o/r", pins=_pins(BLOBS), emit=lambda m: None)
    assert model == tmp_path / "bge-base-en-v1.5" / "onnx" / "model.onnx"
    assert model.read_bytes() == b"onnx-bytes"
    assert sorted(c.rsplit("/", 1)[1] for c in calls) == ["model.onnx", "tokenizer.json"]
    assert all(c.startswith(f"https://github.com/o/r/releases/download/{es.MODEL_ASSET_TAG}/") for c in calls)


def test_ensure_model_leaves_a_verified_copy_alone(tmp_path: Path) -> None:
    es.ensure_model(tmp_path, fetch=_fetcher(BLOBS, []), repo="o/r", pins=_pins(BLOBS), emit=lambda m: None)
    calls: list[str] = []
    es.ensure_model(tmp_path, fetch=_fetcher(BLOBS, calls), repo="o/r", pins=_pins(BLOBS), emit=lambda m: None)
    assert calls == []


def test_ensure_model_replaces_a_corrupt_copy(tmp_path: Path) -> None:
    d = tmp_path / "bge-base-en-v1.5" / "onnx"
    d.mkdir(parents=True)
    (d / "model.onnx").write_bytes(b"truncated")
    (d / "tokenizer.json").write_bytes(BLOBS["tokenizer.json"])
    calls: list[str] = []
    es.ensure_model(tmp_path, fetch=_fetcher(BLOBS, calls), repo="o/r", pins=_pins(BLOBS), emit=lambda m: None)
    assert [c.rsplit("/", 1)[1] for c in calls] == ["model.onnx"]
    assert (d / "model.onnx").read_bytes() == b"onnx-bytes"


def test_ensure_model_refuses_and_removes_a_download_that_fails_its_digest(tmp_path: Path) -> None:
    bad = dict(BLOBS, **{"model.onnx": b"someone-elses-bytes"})
    with pytest.raises(es.SmokeError, match="model.onnx"):
        es.ensure_model(tmp_path, fetch=_fetcher(bad, []), repo="o/r", pins=_pins(BLOBS), emit=lambda m: None)
    assert not (tmp_path / "bge-base-en-v1.5" / "onnx" / "model.onnx").exists()


def test_ensure_model_retries_a_transient_download_failure(tmp_path: Path) -> None:
    attempts = {"n": 0}

    def flaky(url: str, dest: Path) -> None:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise OSError("reset")
        dest.write_bytes(BLOBS[url.rsplit("/", 1)[1]])

    es.ensure_model(tmp_path, fetch=flaky, repo="o/r", pins=_pins(BLOBS), emit=lambda m: None, sleep=lambda s: None)
    assert (tmp_path / "bge-base-en-v1.5" / "onnx" / "model.onnx").exists()


# --------------------------------------------------------------------------- #
# Response checks
# --------------------------------------------------------------------------- #


def test_check_version_requires_the_changelog_count_exactly() -> None:
    es.check_version('{"schema_changeset_count":508,"release_version":null}', 508)
    for text in ('{"schema_changeset_count":507}', '{"schema_changeset_count":null}', '{"schema_changeset_count":"508"}',
                 "{}", "not json", ""):
        with pytest.raises(es.SmokeError):
            es.check_version(text, 508)


def test_check_embedding_requires_one_finite_nonzero_768_vector() -> None:
    vec = [0.1] * 768
    assert es.check_embedding(json.dumps({"embeddings": [vec]})) == 768
    for payload in ({"embeddings": [[0.1] * 767]}, {"embeddings": []}, {"embeddings": [vec, vec]}, {"embeddings": [[0.0] * 768]},
                    {"embeddings": [["x"] * 768]}, {"nope": 1}):
        with pytest.raises(es.SmokeError):
            es.check_embedding(json.dumps(payload))
    with pytest.raises(es.SmokeError):
        es.check_embedding('{"embeddings": [[NaN, 1.0]]}')
    with pytest.raises(es.SmokeError):
        es.check_embedding("garbage")


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #


class FakeProc:
    """A stand-in engine. On a delivered interrupt it exits with *exit_code* and appends what the real engine's
    stop path logs (*stop_log*) to the log it was started with."""

    def __init__(self, *, exits_after_interrupt: bool = True, exit_code: int = 149, dies_at_poll: int | None = None,
                 interrupt_error: OSError | None = None,
                 stop_log: str = "event=shutdown_signal\nevent=service_stopped\n") -> None:
        self.pid = 4242
        self.polls = 0
        self.interrupted = False
        self.killed = False
        self._exits_after_interrupt = exits_after_interrupt
        self._exit_code = exit_code
        self._dies_at_poll = dies_at_poll
        self._interrupt_error = interrupt_error
        self._stop_log = stop_log
        self.log: Path | None = None
        self.returncode: int | None = None

    def fresh(self) -> FakeProc:
        """The same engine, booted again."""
        return FakeProc(exits_after_interrupt=self._exits_after_interrupt, exit_code=self._exit_code,
                        dies_at_poll=self._dies_at_poll, interrupt_error=self._interrupt_error, stop_log=self._stop_log)

    def poll(self) -> int | None:
        self.polls += 1
        if self._dies_at_poll is not None and self.polls >= self._dies_at_poll:
            self.returncode = 1
        return self.returncode

    def interrupt(self) -> None:
        if self._interrupt_error is not None:
            raise self._interrupt_error
        self.interrupted = True

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def wait(self, timeout: float) -> int | None:
        if self.interrupted and self._exits_after_interrupt and self.returncode is None:
            self.returncode = self._exit_code
            if self.log is not None and self._stop_log:
                with self.log.open("a", encoding="utf-8") as fh:
                    fh.write(self._stop_log)
        return self.returncode


class FakeLauncher:
    """Each start gets a fresh engine like the first. The first boots a fresh database (*first_boot_new*
    changesets applied); every later boot finds it migrated (*reboot_new* applied)."""

    def __init__(self, proc: FakeProc | None = None, *, first_boot_new: int = 3, reboot_new: int | None = 0) -> None:
        self.proc = proc or FakeProc()
        self.procs: list[FakeProc] = []
        self.started: list[tuple[list[str], dict[str, str], Path]] = []
        self.engine_dir_listing: list[str] = []
        self._first_boot_new = first_boot_new
        self._reboot_new = reboot_new

    def start(self, argv, env, log):  # noqa: ANN001
        self.started.append((list(argv), dict(env), log))
        self.engine_dir_listing = sorted(p.name for p in Path(argv[0]).parent.iterdir())
        proc = self.proc if not self.procs else self.procs[-1].fresh()
        proc.log = log
        self.procs.append(proc)
        new = self._first_boot_new if len(self.procs) == 1 else self._reboot_new
        text = 'event=ort_native_dir source=extracted dir="X"\nevent=service_ready\n'
        if new is not None:
            text = f"event=schema_migration_complete new_changesets={new} reexecuted_changesets=12\n" + text
        log.write_text(text)
        return proc


GOOD_STATUS = '{"embedding_mode":"onnx-local","rdr229_completion":{"gate1":{"state":"open"}}}'


class FakeHttp:
    def __init__(self, *, health_after: int = 1, version: str, embed: str, status: str = GOOD_STATUS) -> None:
        self.health_after = health_after
        self.version = version
        self.embed = embed
        self.status = status
        self.calls: list[tuple[str, str]] = []
        self._h = 0

    def get(self, url: str, headers: dict[str, str]) -> tuple[int, str]:
        self.calls.append(("GET", url))
        if url.endswith("/health"):
            self._h += 1
            return (200, "ok") if self._h >= self.health_after else (0, "")
        if url.endswith("/version"):
            assert headers.get("Authorization") == "Bearer smoketoken"
            return 200, self.version
        if url.endswith("/v1/status"):
            assert headers.get("Authorization") == "Bearer smoketoken"
            return 200, self.status
        return 404, ""

    def post_json(self, url: str, headers: dict[str, str], payload: dict) -> tuple[int, str]:
        self.calls.append(("POST", url))
        assert headers.get("Authorization") == "Bearer smoketoken"
        assert payload == {"model": "bge-base-en-v15-768", "texts": [es.EMBED_TEXT]}
        return 200, self.embed


class FakeRunner(sm.Runner):
    """*journals*: what each psql read of ``public.databasechangelog`` answers, one entry per read (first boot, then
    the reboot); the last one repeats. The default is every changeset of ``_changelog``'s three."""

    def __init__(self, *, modules: str = "", journals: list[set[str]] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.modules = modules
        self.journals = journals or [{"0", "1", "2"}]

    def to_file(self, argv, *, env, out):  # noqa: ANN001
        self.calls.append(list(argv))
        return 0

    def capture(self, argv, *, env):  # noqa: ANN001
        self.calls.append(list(argv))
        if argv and "powershell" in str(argv[0]).lower():
            return 0, self.modules
        if any("databasechangelog" in str(a) for a in argv):
            journal = self.journals.pop(0) if len(self.journals) > 1 else self.journals[0]
            return 0, "\n".join(sorted(journal)) + "\n"
        return 0, ""


def _tar(path: Path, members: dict[str, bytes]) -> Path:
    with lzma.open(path, "wb") as xz, tarfile.open(fileobj=xz, mode="w") as tf:
        for name, data in members.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return path


def _engine_archive(tmp_path: Path) -> Path:
    return _tar(tmp_path / "engine.txz", {
        "nexus-service.exe": b"MZ", **{d: b"MZ" for d in bw.VC_RUNTIME_DLLS}, "THIRD-PARTY-NOTICES.txt": b"n",
    })


def _pg_archive(tmp_path: Path) -> Path:
    return _tar(tmp_path / "pg.txz", {"bundle/bin/initdb.exe": b"x", "bundle/.build_prefix": b"/gone"})


GOOD_VERSION = json.dumps({"schema_changeset_count": 3, "release_version": None})
GOOD_EMBED = json.dumps({"embeddings": [[0.01 * (i % 7 + 1) for i in range(768)]]})


def _changelog(tmp_path: Path, n: int = 3) -> Path:
    root = tmp_path / "changelog"
    sets = "".join(f'<changeSet id="{i}" author="t"/>' for i in range(n))
    _write(root / "db.changelog-master.xml", f"<databaseChangeLog>{sets}</databaseChangeLog>")
    return root


def _model(tmp_path: Path) -> Path:
    root = tmp_path / "models"
    d = root / "bge-base-en-v1.5" / "onnx"
    d.mkdir(parents=True)
    (d / "model.onnx").write_bytes(BLOBS["model.onnx"])
    (d / "tokenizer.json").write_bytes(BLOBS["tokenizer.json"])
    return root


def _modules(engine_dir: Path, *, msvcp: bool = True, foreign: bool = False) -> str:
    base = [f"{engine_dir}\\vcruntime140.dll", f"{engine_dir}\\vcruntime140_1.dll"]
    if msvcp:
        base += [f"{engine_dir}\\msvcp140.dll", f"{engine_dir}\\msvcp140_1.dll"]
    if foreign:
        base[0] = r"C:\Windows\System32\vcruntime140.dll"
    return "\r\n".join(base)


def _run(tmp_path: Path, *, windows: bool, http: FakeHttp | None = None, launcher: FakeLauncher | None = None,
         runner: FakeRunner | None = None, engine: Path | None = None,
         ports: tuple[int, int] | None = (55001, 55002), **kw):
    out: list[str] = []
    launcher = launcher or FakeLauncher()
    http = http or FakeHttp(version=GOOD_VERSION, embed=GOOD_EMBED)
    runner = runner or FakeRunner()
    # the module listing names the real engine dir, which only exists once the run extracts it:
    # FakeRunner is told to answer with a listing built from whatever dir the launcher saw.
    es.run(
        engine_archive=engine or _engine_archive(tmp_path), pg_archive=_pg_archive(tmp_path),
        model_root=_model(tmp_path), changelog_dir=_changelog(tmp_path), workdir=tmp_path / "work",
        platform=sm.Platform(windows=windows), runner=runner, launcher=launcher, http=http,
        base_env={"SystemRoot": r"C:\Windows", "TEMP": str(tmp_path), "PATH": r"C:\Program Files\Microsoft Visual Studio\bin"},
        emit=out.append, sleep=lambda s: None, ports=ports, keep=False,
        **{"fresh_boot_pending": {}, **kw},  # the synthetic changelog has none of the real allowlist's ids
    )
    return out, launcher, http, runner


# --------------------------------------------------------------------------- #
# The run
# --------------------------------------------------------------------------- #


class _ListingRunner(FakeRunner):
    """Answers the Windows module listing with DLLs under the directory the engine was started from."""

    def __init__(self, launcher: FakeLauncher, **kw) -> None:  # noqa: ANN003
        super().__init__()
        self._launcher = launcher
        self._kw = kw

    def capture(self, argv, *, env):  # noqa: ANN001
        if argv and "powershell" in str(argv[0]).lower():
            self.calls.append(list(argv))
            return 0, _modules(Path(self._launcher.started[0][0][0]).parent, **self._kw)
        return super().capture(argv, env=env)


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "non-windows"])
def test_the_happy_path_runs_every_stage_in_order(tmp_path: Path, windows: bool) -> None:
    launcher = FakeLauncher()
    runner = _ListingRunner(launcher)
    out, launcher, http, runner = _run(tmp_path, windows=windows, launcher=launcher, runner=runner)
    assert out[-1] == "SMOKE PASSED"
    exe = ".exe" if windows else ""
    pg_calls = [c for c in runner.calls if "powershell" not in str(c[0]).lower()]
    # the migration journal is read once per boot (a second time after the Windows reboot)
    journal_reads = [f"psql{exe}"] * (2 if windows else 1)
    assert [Path(c[0]).name for c in pg_calls] == [f"initdb{exe}", f"pg_ctl{exe}", f"createdb{exe}", *journal_reads, f"pg_ctl{exe}"]
    assert pg_calls[1][-1] == "start" and pg_calls[-1][-1] == "stop"
    assert all("public.databasechangelog" in c[-1] for c in pg_calls if Path(c[0]).name == f"psql{exe}")
    kinds = [(m, u.rsplit("/", 1)[-1]) for m, u in http.calls]
    first = [("GET", "health"), ("GET", "version"), ("POST", "embed"), ("GET", "status")]
    reboot = [("GET", "health"), ("GET", "version")]
    assert kinds == (first + reboot if windows else first)
    assert (len([c for c in runner.calls if "powershell" in str(c[0]).lower()]) == 1) is windows
    text = "\n".join(out)
    assert "changesets 3/3" in text and "applied 3/3" in text and "768" in text


def test_the_engine_port_is_chosen_after_postgres_holds_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Two free_port() calls in a row can return the same number; then PostgreSQL takes it and the engine
    # dies with "Address already in use" (run 38682323262, 2026-10-15). The engine's port is asked for
    # only once PostgreSQL is listening, and the run says which port it is.
    launcher = FakeLauncher()
    runner = _ListingRunner(launcher)
    seen: list[list[str]] = []
    numbers = iter([55011, 55012])

    def free_port() -> int:
        seen.append([Path(c[0]).name for c in runner.calls if "powershell" not in str(c[0]).lower()])
        return next(numbers)

    monkeypatch.setattr(es.sm, "free_port", free_port)
    out, launcher, http, runner = _run(tmp_path, windows=True, launcher=launcher, runner=runner, ports=None)
    assert out[-1] == "SMOKE PASSED"
    assert seen == [[], ["initdb.exe", "pg_ctl.exe", "createdb.exe"]]
    assert "SMOKE postgres: up on 127.0.0.1:55011, database nexus" in out
    assert "SMOKE engine port: 127.0.0.1:55012" in out
    assert all(":55012/" in u for _, u in http.calls)


def test_the_engine_starts_from_the_extracted_archive_with_the_four_dlls_beside_it(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    _, launcher, _, _ = _run(tmp_path, windows=True, launcher=launcher, runner=_ListingRunner(launcher))
    argv, env, log = launcher.started[0]
    assert Path(argv[0]).name == "nexus-service.exe"
    assert "-Duser.timezone=UTC" in argv
    assert launcher.engine_dir_listing == sorted(["nexus-service.exe", *bw.VC_RUNTIME_DLLS, "THIRD-PARTY-NOTICES.txt"])
    # the build host's toolchain is not on the engine's PATH: the DLLs must come from beside the exe
    assert "Visual Studio" not in env["PATH"]
    assert Path(argv[0]).parent.as_posix() in env["PATH"].replace("\\", "/")
    assert env["NX_SERVICE_TOKEN"] == "smoketoken" and env["NX_EMBED_MODE"] == "onnx"
    assert env["NX_DB_URL"] == "jdbc:postgresql://127.0.0.1:55001/nexus"
    assert env["NX_SERVICE_PORT"] == "55002"
    assert env["NX_ONNX_MODEL_DIR"] == str(tmp_path / "models")
    assert env["NX_OWNERLESS_WRITE_MODE"] == "enforce"
    assert env["NX_CHUNK_KEY_CHECK_MODE"] == "enforce"
    assert env["NX_DB_USER"] and env["NX_DB_PASS"]


def test_a_bad_engine_archive_fails_before_anything_starts(tmp_path: Path) -> None:
    bad = _tar(tmp_path / "bad.txz", {"nexus-service.exe": b"MZ"})
    launcher = FakeLauncher()
    with pytest.raises(es.SmokeError, match="msvcp140|missing"):
        _run(tmp_path, windows=True, launcher=launcher, engine=bad)
    assert launcher.started == []


class _PgCtlStartFails(FakeRunner):
    """pg_ctl start writes its server log and its own output, then exits 1, as a postgres that cannot bind does."""

    def to_file(self, argv, *, env, out):  # noqa: ANN001
        self.calls.append(list(argv))
        if argv[-1] == "start":
            Path(argv[argv.index("-l") + 1]).write_text(
                'LOG:  could not bind IPv4 address "127.0.0.1": Address already in use\n'
                "FATAL:  could not create any TCP/IP sockets\n", encoding="utf-8")
            Path(out).write_text("waiting for server to start.... stopped waiting\npg_ctl: could not start server\n",
                                 encoding="utf-8")
            return 1
        return 0


def test_a_failed_pg_ctl_start_reports_what_postgres_said(tmp_path: Path) -> None:
    # Run 46231411150 printed only the log's path, and the work directory and RUNNER_TEMP were gone
    # before anyone could read it. The failure itself carries the log and pg_ctl's output.
    launcher = FakeLauncher()
    with pytest.raises(es.SmokeError) as exc:
        _run(tmp_path, windows=True, launcher=launcher, runner=_PgCtlStartFails())
    text = str(exc.value)
    assert text.startswith("pg_ctl start failed (1) on port 55001")
    assert "could not create any TCP/IP sockets" in text
    assert "pg_ctl: could not start server" in text
    assert launcher.started == [], "the engine must not start without postgres"
    assert not list((tmp_path / "work").iterdir()), "the work directory is still removed"


def test_a_wrong_changeset_count_fails_and_still_stops_everything(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    runner = _ListingRunner(launcher)
    http = FakeHttp(version=json.dumps({"schema_changeset_count": 2}), embed=GOOD_EMBED)
    with pytest.raises(es.SmokeError, match="changeset"):
        _run(tmp_path, windows=True, http=http, launcher=launcher, runner=runner)
    assert launcher.proc.interrupted or launcher.proc.killed, "the engine must not be left running"
    assert any("stop" in c for c in runner.calls), "postgres must be stopped"
    assert not any(u.endswith("/v1/vectors/embed") for _, u in http.calls), "the embed must not run past a failed check"


def test_a_bad_embedding_fails(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    http = FakeHttp(version=GOOD_VERSION, embed=json.dumps({"embeddings": [[0.1] * 100]}))
    with pytest.raises(es.SmokeError, match="768"):
        _run(tmp_path, windows=True, http=http, launcher=launcher, runner=_ListingRunner(launcher))


def test_the_engine_dying_during_startup_fails_with_its_log_tail(tmp_path: Path) -> None:
    launcher = FakeLauncher(FakeProc(dies_at_poll=2))
    http = FakeHttp(health_after=99, version=GOOD_VERSION, embed=GOOD_EMBED)
    with pytest.raises(es.SmokeError, match=r"exited with code \d+ during startup"):
        _run(tmp_path, windows=True, http=http, launcher=launcher, runner=_ListingRunner(launcher))


def test_an_engine_that_never_becomes_healthy_times_out(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    http = FakeHttp(health_after=10**9, version=GOOD_VERSION, embed=GOOD_EMBED)
    with pytest.raises(es.SmokeError, match="healthy"):
        _run(tmp_path, windows=True, http=http, launcher=launcher, runner=_ListingRunner(launcher), health_timeout_s=3)
    assert launcher.proc.interrupted or launcher.proc.killed


def test_a_vc_runtime_loaded_from_outside_the_engine_directory_fails(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    runner = _ListingRunner(launcher, foreign=True)
    with pytest.raises(es.SmokeError, match="vcruntime140.dll"):
        _run(tmp_path, windows=True, launcher=launcher, runner=runner)


def test_the_embed_must_have_loaded_msvcp140_from_the_engine_directory(tmp_path: Path) -> None:
    """msvcp140.dll is imported only by onnxruntime.dll; if the listing lacks it the check saw nothing
    of the very library the shipped copy exists for."""
    launcher = FakeLauncher()
    runner = _ListingRunner(launcher, msvcp=False)
    with pytest.raises(es.SmokeError, match="msvcp140.dll"):
        _run(tmp_path, windows=True, launcher=launcher, runner=runner)


def test_a_graceful_stop_reports_the_exit_code_and_off_windows_a_hard_stop_is_only_reported(tmp_path: Path) -> None:
    launcher = FakeLauncher(FakeProc(exits_after_interrupt=True, exit_code=149))
    out, *_ = _run(tmp_path, windows=True, launcher=launcher, runner=_ListingRunner(launcher))
    assert any("CTRL_BREAK" in ln and "149" in ln for ln in out)
    launcher = FakeLauncher(FakeProc(exits_after_interrupt=False))
    (tmp_path / "again").mkdir()
    out, *_ = _run(tmp_path / "again", windows=False, launcher=launcher, runner=FakeRunner())
    assert launcher.proc.killed
    assert any("hard" in ln.lower() for ln in out)
    assert out[-1] == "SMOKE PASSED"


# --------------------------------------------------------------------------- #
# Wiring and environment
# --------------------------------------------------------------------------- #


def test_the_ort_native_log_check_accepts_the_real_event_and_refuses_a_fallback_or_silence() -> None:
    """nexus-8ool4: the leg proves the engine loaded ONNX Runtime from the shared directory."""
    es.check_ort_native_log('INFO event=ort_native_dir source=extracted dir="C:\\run\\ort_native\\1.20.0-win-x64"')
    es.check_ort_native_log('event=ort_native_dir source=reused dir="/x"\n')
    with pytest.raises(es.SmokeError, match="lacks event=ort_native_dir"):
        es.check_ort_native_log("event=service_ready\n")
    with pytest.raises(es.SmokeError, match="ort_native_dir_unavailable"):
        es.check_ort_native_log('event=ort_native_dir_unavailable root="/x"\n')
    with pytest.raises(es.SmokeError, match="ort_native_dir_untrusted"):
        es.check_ort_native_log('event=ort_native_dir source=reused dir="/x"\nevent=ort_native_dir_untrusted dir="/y"')


def test_a_run_whose_engine_never_logs_the_ort_native_event_fails(tmp_path: Path) -> None:
    class Silent(FakeLauncher):
        def start(self, argv, env, log):  # noqa: ANN001
            proc = super().start(argv, env, log)
            log.write_text(log.read_text().replace("event=ort_native_dir", "event=other"))
            return proc

    with pytest.raises(es.SmokeError, match="lacks event=ort_native_dir"):
        _run(tmp_path, windows=True, launcher=Silent(), runner=_ListingRunner(Silent()))


# --------------------------------------------------------------------------- #
# nexus-clfse.4: RDR-229's completion work must start in the engine the smoke boots
# --------------------------------------------------------------------------- #


def test_the_completion_status_is_read_from_the_rdr229_completion_block() -> None:
    assert es.check_completion_status(GOOD_STATUS)
    for text in ("{}", "", "not json", '{"rdr229_completion":null}', '{"rdr229_completion":{}}', "[1]"):
        assert not es.check_completion_status(text), text


def test_a_run_whose_status_never_reports_the_completion_work_fails(tmp_path: Path) -> None:
    """The v0.1.200 to v0.1.202 shape on a Windows binary: the engine boots, migrates and embeds, and /v1/status
    never carries rdr229_completion. The wait is bounded (2 ticks here) and the failure names the field."""
    http = FakeHttp(version=GOOD_VERSION, embed=GOOD_EMBED, status="{}")
    launcher = FakeLauncher()
    with pytest.raises(es.SmokeError, match="/v1/status has no rdr229_completion after 2s"):
        _run(tmp_path, windows=True, http=http, launcher=launcher, runner=_ListingRunner(launcher), completion_timeout_s=2)
    assert [u for m, u in http.calls if u.endswith("/v1/status")] == ["http://127.0.0.1:55002/v1/status"] * 3


@pytest.mark.parametrize("line", [
    "event=rdr229_completion_not_started cause=java.lang.ExceptionInInitializerError",
    "Caused by: java.lang.IllegalStateException: db/rdr229/p33a-fk-twins.tsv is not on the classpath",
    "event=leaf_index_pass_not_started reason=no_completion_check",
])
def test_a_start_failure_line_in_the_log_fails_even_when_the_status_reports_the_completion(tmp_path: Path, line: str) -> None:
    class Noisy(FakeLauncher):
        def start(self, argv, env, log):  # noqa: ANN001
            proc = super().start(argv, env, log)
            log.write_text(log.read_text() + line + "\n")
            return proc

    launcher = Noisy()
    with pytest.raises(es.SmokeError, match="RDR-229 completion start failure line"):
        _run(tmp_path, windows=True, launcher=launcher, runner=_ListingRunner(launcher))


def test_engine_env_keeps_only_the_os_basics_and_the_nx_settings() -> None:
    env = es.engine_env(
        engine_dir=Path(r"C:\run\engine"), platform=sm.Platform(windows=True),
        base={"SystemRoot": r"C:\Windows", "TEMP": r"C:\t", "USERPROFILE": r"C:\u", "SECRET_TOKEN": "x",
              "GH_TOKEN": "y", "PATH": r"C:\Program Files\Python313", "JAVA_HOME": r"D:\jdk"},
        db_url="jdbc:postgresql://127.0.0.1:1/nexus", db_user="u", port=2, model_root=Path(r"C:\m"),
        ort_native_root=Path(r"C:\ort"),
    )
    assert env["NX_ORT_NATIVE_DIR"] == str(Path(r"C:\ort"))
    assert "SECRET_TOKEN" not in env and "GH_TOKEN" not in env and "JAVA_HOME" not in env
    assert "Python313" not in env["PATH"]
    assert env["TEMP"] == r"C:\t" and env["USERPROFILE"] == r"C:\u"


def test_the_default_launcher_is_windows_aware_and_never_used_in_tests() -> None:
    assert es.ProcessLauncher.WINDOWS_FLAGS_ATTR == "CREATE_NEW_PROCESS_GROUP"


def test_the_script_starts_with_no_site_packages_and_only_its_sibling_scripts() -> None:
    """The smoke runs on a Windows runner with no project dependencies: ``-S`` drops site-packages (and with it
    nexus and every third-party module), so only the stdlib and the scripts beside it can be imported. ``-E`` keeps
    PYTHONPATH out, and the script's own directory stays on sys.path for its two sibling scripts."""
    done = subprocess.run(
        [sys.executable, "-S", "-E", str(REPO / "scripts" / "engine_windows_smoke.py"), "--help"],
        capture_output=True, text=True, cwd=REPO / "docs",
    )
    assert done.returncode == 0, done.stderr
    assert "--engine-archive" in done.stdout


def test_the_engine_archive_checked_here_is_the_one_package_builds(tmp_path: Path) -> None:
    """End to end across the two scripts: what windows_engine_release.package writes, the smoke accepts."""
    redist_dir = tmp_path / "r"
    redist_dir.mkdir()
    for d in bw.VC_RUNTIME_DLLS:
        (redist_dir / d).write_bytes(b"MZ")
    exe = tmp_path / "nexus-service.exe"
    exe.write_bytes(b"MZ" * 50)
    archive = wer.package(exe, bw.Redist(redist_dir, "14.44.1"), tmp_path / "dist", min_exe_bytes=1)
    launcher = FakeLauncher()
    out, *_ = _run(tmp_path, windows=True, launcher=launcher, runner=_ListingRunner(launcher), engine=archive)
    assert out[-1] == "SMOKE PASSED"


# --------------------------------------------------------------------------- #
# nexus-f9bgu.30 (critique S1): on Windows the stop is an ASSERTION
# --------------------------------------------------------------------------- #


def _run_windows(tmp_path: Path, proc: FakeProc, **launcher_kw):
    launcher = FakeLauncher(proc, **launcher_kw)
    return _run(tmp_path, windows=True, launcher=launcher, runner=_ListingRunner(launcher)) + (launcher,)


def test_the_windows_run_stops_boots_again_and_stops_again(tmp_path: Path) -> None:
    out, launcher, http, runner, _ = _run_windows(tmp_path, FakeProc())
    assert out[-1] == "SMOKE PASSED"
    assert len(launcher.started) == 2 and [p.interrupted for p in launcher.procs] == [True, True]
    assert launcher.started[0][1] == launcher.started[1][1], "the reboot runs under the same environment, against the same database"
    assert not any(p.killed for p in launcher.procs)
    text = "\n".join(out)
    assert text.count("CTRL_BREAK, exit code 149") == 2
    assert "applied 0 new changesets" in text
    reboot_get = [u for m, u in http.calls if m == "GET"][-2:]
    assert [u.rsplit("/", 1)[1] for u in reboot_get] == ["health", "version"]


def test_a_session_that_cannot_deliver_ctrl_break_fails_the_windows_smoke_rather_than_warning(tmp_path: Path) -> None:
    proc = FakeProc(interrupt_error=OSError(6, "The handle is invalid"))
    with pytest.raises(es.SmokeError, match="no console"):
        _run_windows(tmp_path, proc)
    assert proc.killed, "the engine is still stopped, hard, before the failure is raised"


def test_off_windows_an_undeliverable_signal_is_a_warning_as_before(tmp_path: Path) -> None:
    launcher = FakeLauncher(FakeProc(interrupt_error=OSError(1, "nope")))
    out, *_ = _run(tmp_path, windows=False, launcher=launcher, runner=FakeRunner())
    assert any("WARNING" in ln for ln in out) and out[-1] == "SMOKE PASSED"


def test_an_engine_that_ignores_ctrl_break_fails_the_windows_smoke(tmp_path: Path) -> None:
    proc = FakeProc(exits_after_interrupt=False)
    with pytest.raises(es.SmokeError, match="did not exit within"):
        _run_windows(tmp_path, proc)
    assert proc.killed


@pytest.mark.parametrize("code", [0, 1, 143, -9])
def test_any_exit_code_but_149_fails_the_windows_stop(tmp_path: Path, code: int) -> None:
    with pytest.raises(es.SmokeError, match=rf"exited with code {code} on CTRL_BREAK, expected 149"):
        _run_windows(tmp_path, FakeProc(exit_code=code))


@pytest.mark.parametrize(
    ("stop_log", "missing"),
    [
        ("event=service_stopped\n", "shutdown_signal"),
        ("event=shutdown_signal\n", "service_stopped"),
        ("", "shutdown_signal, event=service_stopped"),
        ("shutdown_signal service_stopped\n", "shutdown_signal"),  # the words without the event= key are not the events
    ],
)
def test_the_windows_stop_requires_both_shutdown_events_in_the_engine_log(tmp_path: Path, stop_log: str, missing: str) -> None:
    with pytest.raises(es.SmokeError, match=rf"lacks event={missing}"):
        _run_windows(tmp_path, FakeProc(stop_log=stop_log))


def test_a_stop_slower_than_the_bound_fails_even_with_the_right_exit_code(tmp_path: Path) -> None:
    ticks = iter([0.0, 11.0])
    proc = FakeProc()
    log = tmp_path / "e.log"
    proc.log = log
    with pytest.raises(es.SmokeError, match="took 11.0s"):
        es.assert_serving_stop(proc, log, lambda m: None, bound_s=10.0, clock=lambda: next(ticks))


def test_the_bound_is_the_documented_ten_seconds_and_the_code_is_128_plus_21() -> None:
    assert es.STOP_BOUND_S == 10.0 and es.WINDOWS_STOP_EXIT_CODE == 149


@pytest.mark.parametrize("new", [1, 12, 508])
def test_a_second_boot_that_applies_changesets_fails(tmp_path: Path, new: int) -> None:
    with pytest.raises(es.SmokeError, match=rf"applied {new} new changesets"):
        _run_windows(tmp_path, FakeProc(), reboot_new=new)


def test_a_second_boot_log_without_the_changeset_line_is_not_a_pass(tmp_path: Path) -> None:
    with pytest.raises(es.SmokeError, match="new_changesets=<n>"):
        _run_windows(tmp_path, FakeProc(), reboot_new=None)


def test_a_second_boot_that_never_becomes_healthy_fails_and_is_stopped(tmp_path: Path) -> None:
    launcher = FakeLauncher(FakeProc())
    http = FakeHttp(version=GOOD_VERSION, embed=GOOD_EMBED)
    real_get = http.get
    state = {"health": 0}

    def get(url: str, headers: dict[str, str]):  # noqa: ANN202
        if url.endswith("/health"):
            state["health"] += 1
            if state["health"] > 1:
                return 0, ""
        return real_get(url, headers)

    http.get = get  # type: ignore[method-assign]
    with pytest.raises(es.SmokeError, match="never became healthy"):
        _run(tmp_path, windows=True, http=http, launcher=launcher, runner=_ListingRunner(launcher), health_timeout_s=2)
    assert launcher.procs[-1].interrupted or launcher.procs[-1].killed


def test_a_second_stop_that_fails_fails_the_run(tmp_path: Path) -> None:
    """First boot stops cleanly, the reboot exits wrong: the leg is red."""

    class Flaky(FakeProc):
        def fresh(self) -> FakeProc:
            return FakeProc(exit_code=1)

    with pytest.raises(es.SmokeError, match="exited with code 1"):
        _run_windows(tmp_path, Flaky())


# --------------------------------------------------------------------------- #
# nexus-f9bgu.27: review findings
# --------------------------------------------------------------------------- #


def test_the_model_download_carries_no_credential(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """urllib forwards every header across the redirect to the CDN host; the repository is public."""
    seen: list[object] = []

    def fake_urlopen(req, timeout=None):  # noqa: ANN001
        seen.append(req)
        return io.BytesIO(b"payload")

    monkeypatch.setenv("GH_TOKEN", "ghp_should_never_be_sent")
    monkeypatch.setenv("GITHUB_TOKEN", "also_never")
    setattr_in(monkeypatch, es, "urllib.request.urlopen", fake_urlopen)
    dest = tmp_path / "m"
    es.fetch_url("https://github.com/o/r/releases/download/t/model.onnx", dest)
    assert dest.read_bytes() == b"payload" and len(seen) == 1
    headers = getattr(seen[0], "headers", {})
    assert not any(k.lower() == "authorization" for k in headers), headers
    assert isinstance(seen[0], str) or not getattr(seen[0], "has_header", lambda h: False)("Authorization")
    src = (REPO / "scripts" / "engine_windows_smoke.py").read_text(encoding="utf-8")
    assert "GH_TOKEN" not in src and "GITHUB_TOKEN" not in src and "Bearer {token}" not in src


@pytest.mark.parametrize("bad", ["C:evil.exe", "a:b", "..", "x..y.dll"])
def test_extract_engine_refuses_member_names_that_are_not_bare_file_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    arc = _tar(tmp_path / "e.txz", {"nexus-service.exe": b"MZ", **{d: b"MZ" for d in bw.VC_RUNTIME_DLLS},
                                    "THIRD-PARTY-NOTICES.txt": b"n", bad: b"x"})
    with pytest.raises(es.SmokeError, match="layout check"):
        es.extract_engine(arc, tmp_path / "out")  # verify_archive refuses it first
    assert not (tmp_path / "out").exists()
    # and the second, local refusal stands on its own when the first is out of the picture
    monkeypatch.setattr(wer, "verify_archive", lambda a: [])
    with pytest.raises(es.SmokeError, match="not a file name|holds ':'|not a bare"):
        es.extract_engine(arc, tmp_path / "out2")
    assert sorted(p.name for p in (tmp_path / "out2").iterdir() if p.name == bad) == []


def test_extract_engine_names_a_non_regular_member_instead_of_asserting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the layout check out of the picture, a directory member (extractfile returns None) is a
    named SmokeError, not an AssertionError that python -O would skip into a NoneType crash."""
    arc = tmp_path / "e.txz"
    with lzma.open(arc, "wb") as xz, tarfile.open(fileobj=xz, mode="w") as tf:
        ti = tarfile.TarInfo("sub")
        ti.type = tarfile.DIRTYPE
        tf.addfile(ti)
    monkeypatch.setattr(wer, "verify_archive", lambda a: [])
    with pytest.raises(es.SmokeError, match="member 'sub' is not a regular file"):
        es.extract_engine(arc, tmp_path / "out")
    assert "assert src" not in (REPO / "scripts" / "engine_windows_smoke.py").read_text(encoding="utf-8")


def test_the_engine_module_check_compares_long_forms_so_an_8_3_temp_is_not_a_false_failure() -> None:
    short = Path("C:/Users/RUNNER~1/AppData/Local/Temp/engine")
    modules = [rf"C:\Users\runneradmin\AppData\Local\Temp\engine\{d}" for d in bw.VC_RUNTIME_DLLS]

    def long_form(p: str) -> str:
        return p.replace("RUNNER~1", "runneradmin")

    assert "vcruntime140.dll" in es.check_engine_modules(modules, short, long_path=long_form)
    with pytest.raises(es.SmokeError, match="not from the bundle"):
        es.check_engine_modules(modules, short, long_path=lambda p: p)


# --------------------------------------------------------------------------- #
# A fresh boot's designed deferrals (RDR-229 Phase 3 reland, linda's ruling)
# --------------------------------------------------------------------------- #


def test_every_fresh_boot_pending_entry_is_a_changeset_of_the_real_changelog() -> None:
    """The allowlist names real changesets, and the id set agrees with the count, so the exact-set check is not
    vacuous: collections-001-2 waits for the re-own move and is applied on a later boot."""
    ids = es.changeset_ids(CHANGELOG)
    assert len(ids) == es.changeset_count(CHANGELOG)
    assert es.FRESH_BOOT_PENDING, "the allowlist is checked, never empty by accident"
    assert set(es.FRESH_BOOT_PENDING) <= ids
    assert "collections-001-2" in es.FRESH_BOOT_PENDING
    assert "aspects-006-2" in es.FRESH_BOOT_PENDING, "nexus-8ps97: a fresh boot leaves it unrecorded until the stamp move completes"


def test_a_fresh_boot_that_leaves_the_aspects_index_unrecorded_passes_the_applied_check() -> None:
    """nexus-8ps97: aspects-006-2 waits for the stamp move, so a fresh boot's database lacks it. The real changelog's id set minus
    every allowed deferral passes, and the same set minus one changeset that is not allowed fails."""
    ids = es.changeset_ids(CHANGELOG)
    fresh = ids - set(es.FRESH_BOOT_PENDING)
    assert "aspects-006-2" not in fresh and "aspects-006-1" in fresh
    es.check_applied(fresh, ids)
    with pytest.raises(es.SmokeError, match="did not apply 1 changeset"):
        es.check_applied(fresh - {"aspects-006-1"}, ids)


def test_continue_list_ids_reads_ids_and_skips_comments_blanks_and_an_absent_file(tmp_path: Path) -> None:
    listing = tmp_path / "list.txt"
    listing.write_text("# header\n\nvectors-078-1\n  vectors-078-2  \n# trailing\n", encoding="utf-8")
    assert es.continue_list_ids(listing) == ["vectors-078-1", "vectors-078-2"]
    assert es.continue_list_ids(tmp_path / "absent.txt") == []


def test_the_p35b_continue_list_is_allowed_pending_on_a_fresh_boot_when_the_tree_has_it() -> None:
    """Every id of P3.5b's CONTINUE list is an allowed fresh-boot deferral; on a tree without the list there are none
    to allow, and the planted case shows the merge is not vacuous."""
    ids = es.continue_list_ids(es.P35B_CONTINUE_LIST)
    assert set(ids) <= set(es.FRESH_BOOT_PENDING)
    assert es.P35B_CONTINUE_LIST.is_file() == bool(ids)


# P4.1 A1's eight VALIDATE changesets, then step 4's ten per-table changesets (Phase E; the eleventh, the retired queue's, records on a fresh install)
_P41_STEP4_WAITS = [f"rdr229-p41-step4-{t}" for t in (
    "taxonomy_centroids", "document_aspects", "topics", "taxonomy_meta", "document_highlights", "canary_query_ring", "catalog_documents",
    "chash_remap", "pdf_pipeline", "reembed_jobs")]
# then step 5's two changesets (Phase F, vectors-095): the name-lookup functions rewrite, which waits for the drop move, and the registry changeset, which waits for it, the drop move and step 4
_P41_STEP5_WAITS = ["rdr229-p41-step5-name-lookup-functions", "rdr229-p41-step5-catalog_collections"]
_P41_VALIDATE_WAITS = [f"vectors-088-{n}" for n in (13, 14, 15, 16, 17, 18, 19, 21)] + _P41_STEP4_WAITS + _P41_STEP5_WAITS


def test_the_p41_a1_validate_waits_are_allowed_pending_on_a_fresh_boot() -> None:
    """nexus-p2m1x.35: RDR-229 P4.1 A1's VALIDATE changesets wait, behind CONTINUE preconditions, for their stamp move's on_complete, so a
    fresh install's first boot leaves exactly these eight unrecorded, and step 4's ten per-table changesets (Phase E) wait on their
    stamp move and the drop move. The smoke passes that, and a fresh set missing one more fails."""
    ids = es.changeset_ids(CHANGELOG)
    assert set(es.continue_list_ids(es.P41_CONTINUE_LIST)) == set(_P41_VALIDATE_WAITS)
    assert set(_P41_VALIDATE_WAITS) <= set(es.FRESH_BOOT_PENDING)
    # develop 260d84b787's fresh install: every deferral unrecorded, the eight A1 ids among them
    fresh = ids - set(es.FRESH_BOOT_PENDING)
    assert not set(_P41_VALIDATE_WAITS) & fresh
    assert "vectors-088-13" in es.check_applied(fresh, ids)
    with pytest.raises(es.SmokeError, match=r"did not apply 1 changeset\(s\): \['vectors-088-12'\]"):
        es.check_applied(fresh - {"vectors-088-12"}, ids)  # a changeset that is not a listed wait still fails


def test_removing_an_id_from_the_p41_list_makes_the_fresh_install_check_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The smoke's allowance is the file, not a copy of it: a list without vectors-088-13 does not allow it pending."""
    ids = es.changeset_ids(CHANGELOG)
    shortened = tmp_path / "p41-continue-changesets.txt"
    shortened.write_text("".join(f"{cid}\n" for cid in _P41_VALIDATE_WAITS if cid != "vectors-088-13"), encoding="utf-8")
    allow = es.fresh_boot_pending(es.P35B_CONTINUE_LIST, shortened)
    assert "vectors-088-13" not in allow and "vectors-088-14" in allow
    fresh_a1_missing = ids - set(_P41_VALIDATE_WAITS) - set(es.FRESH_BOOT_PENDING)
    with pytest.raises(es.SmokeError, match=r"did not apply 1 changeset\(s\): \['vectors-088-13'\]"):
        es.check_applied(fresh_a1_missing, ids, allow)
    es.check_applied(fresh_a1_missing, ids, es.fresh_boot_pending(es.P35B_CONTINUE_LIST, es.P41_CONTINUE_LIST))


def test_check_applied_passes_only_an_allowed_deferral_and_names_it() -> None:
    declared = {"a", "b", "c"}
    assert es.check_applied({"a", "b", "c"}, declared, {"c": "why"}) == "applied 3/3"
    assert es.check_applied({"a", "b"}, declared, {"c": "why"}) == "applied 2/3; pending as designed: c"
    with pytest.raises(es.SmokeError, match=r"did not apply 1 changeset\(s\): \['b'\]"):
        es.check_applied({"a"}, declared, {"c": "why"})  # a planted unknown missing id
    with pytest.raises(es.SmokeError, match=r"does not have: \['gone'\]"):
        es.check_applied(declared, declared, {"gone": "why"})  # a stale allowlist entry
    with pytest.raises(es.SmokeError, match=r"does not declare: \['z'\]"):
        es.check_applied(declared | {"z"}, declared, {})


def test_changeset_ids_refuses_a_repeated_or_missing_id(tmp_path: Path) -> None:
    root = tmp_path / "changelog"
    _write(root / "db.changelog-master.xml", '<databaseChangeLog><changeSet id="a" author="t"/><changeSet id="a" author="u"/></databaseChangeLog>')
    with pytest.raises(es.SmokeError, match="repeat"):
        es.changeset_ids(root)
    _write(root / "db.changelog-master.xml", '<databaseChangeLog><changeSet id="a" author="t"/><changeSet author="u"/></databaseChangeLog>')
    with pytest.raises(es.SmokeError, match="carry no id"):
        es.changeset_ids(root)


def test_a_first_boot_may_leave_an_allowed_changeset_pending_and_the_reboot_applies_exactly_it(tmp_path: Path) -> None:
    launcher = FakeLauncher(FakeProc(), first_boot_new=2, reboot_new=1)
    runner = _ListingRunner(launcher)
    runner.journals = [{"0", "1"}, {"0", "1", "2"}]
    http = FakeHttp(version=json.dumps({"schema_changeset_count": 2, "release_version": None}), embed=GOOD_EMBED)
    http_reboot_version = json.dumps({"schema_changeset_count": 3, "release_version": None})
    real_get = http.get

    def get(url, headers):  # noqa: ANN001 — the reboot's /version reports the deferral applied
        status, text = real_get(url, headers)
        if url.endswith("/version") and sum(1 for _, u in http.calls if u.endswith("/version")) == 2:
            return status, http_reboot_version
        return status, text

    http.get = get  # type: ignore[method-assign]
    out, *_ = _run(tmp_path, windows=True, http=http, launcher=launcher, runner=runner, fresh_boot_pending={"2": "deferred"})
    text = "\n".join(out)
    assert out[-1] == "SMOKE PASSED"
    assert "applied 2/3; pending as designed: 2" in text
    assert "second boot applied 1 new changesets (2, deferred by design)" in text


def test_a_first_boot_missing_a_changeset_not_deferred_by_design_fails(tmp_path: Path) -> None:
    launcher = FakeLauncher(FakeProc(), first_boot_new=2, reboot_new=1)
    runner = _ListingRunner(launcher)
    runner.journals = [{"0", "1"}, {"0", "1", "2"}]
    with pytest.raises(es.SmokeError, match=r"did not apply 1 changeset\(s\): \['2'\]"):
        _run(tmp_path, windows=True, launcher=launcher, runner=runner)
