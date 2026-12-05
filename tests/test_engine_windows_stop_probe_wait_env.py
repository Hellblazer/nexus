# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stop probe's ORT-init wait setting reaches the engine's own resolver (RDR-258 Phase 6, nexus-2jomg.7).

``scripts/engine_windows_stop_probe.py`` shortens the engine's ORT-init shutdown wait bound by putting a variable
in the engine child's environment (``Config.ort_wait_ms``); ``OrtInitGate.resolveWaitMillis`` reads it. If the two
names drift, the probe silently waits the full default and proves nothing about the shortened bound.

This test runs the engine's real resolver, loaded from the built gate jar, against the environment the probe's real
``engine_env`` builds. It never names the variable: it takes the keys the wait setting ADDS to the probe's
environment (the difference of two ``engine_env`` calls) and hands only those to a JVM.

Kept out of ``tests/test_engine_windows_stop_probe.py`` because that file runs on the Windows win-release leg with
``--noconftest`` and no engine jar built; this one needs the jar (``scripts/build-gate-jar.sh``) and fails loudly,
naming the remedy, when it is absent, like tests/test_main_bootstrap_failure.py.
It needs the jar and ``java`` whatever ``NX_TEST_T2_SUBSTRATE`` says, so a hand run under ``none`` without a
built jar fails here too.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import engine_windows_stop_probe as probe
from tests.db._service_fixture import jvm_error_file_arg

_JAR = Path(__file__).resolve().parents[1] / "service" / "target" / "nexus-service-1.0-SNAPSHOT.jar"

# ``resolveWaitMillis`` is package-private and the source launcher loads this class through its own class loader,
# so the same-package trick does not work (IllegalAccessError); reflection reaches it in the jar's unnamed module.
_RESOLVER_SRC = """\
import java.lang.reflect.Method;
import java.util.function.UnaryOperator;

public class ResolveWait {
    public static void main(String[] args) throws Exception {
        Class<?> gate = Class.forName("dev.nexus.service.vectors.OrtInitGate");
        Method resolve = gate.getDeclaredMethod("resolveWaitMillis", UnaryOperator.class);
        resolve.setAccessible(true);
        UnaryOperator<String> env = System::getenv;
        System.out.println("resolved=" + resolve.invoke(null, env));
        System.out.println("default=" + gate.getField("DEFAULT_WAIT_MILLIS").get(null));
    }
}
"""

_BASE_ENV_KEYS = ("PATH", "JAVA_HOME", "HOME", "TMPDIR", "SystemRoot")


class _Cluster:
    port = 5555


def _probe_env(tmp_path: Path, **kw: object) -> dict[str, str]:
    cfg = probe.Config(tmp_path / "e.exe", tmp_path / "pg" / "bin", tmp_path / "models", tmp_path / "db", tmp_path / "run", **kw)  # type: ignore[arg-type]
    return probe.engine_env(cfg, _Cluster(), 1, {})  # type: ignore[arg-type]


def _resolve_in_the_engine(source: Path, env_extra: dict[str, str]) -> dict[str, int]:
    java = shutil.which("java")
    assert java is not None, "no java on PATH"
    base = {k: os.environ[k] for k in _BASE_ENV_KEYS if k in os.environ}
    done = subprocess.run(
        [java, jvm_error_file_arg(), "-cp", str(_JAR), str(source)],
        env={**base, **env_extra}, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
    )
    assert done.returncode == 0, done.stderr
    return {k: int(v) for k, v in (ln.split("=", 1) for ln in done.stdout.splitlines() if ln.startswith(("resolved=", "default=")))}


def test_the_wait_setting_the_probe_adds_is_the_one_the_engine_resolves(tmp_path: Path) -> None:
    assert _JAR.exists(), f"gate jar missing at {_JAR}; run scripts/build-gate-jar.sh"
    source = tmp_path / "ResolveWait.java"
    source.write_text(_RESOLVER_SRC, encoding="utf-8")

    plain = _probe_env(tmp_path)
    short = _probe_env(tmp_path, ort_wait_ms=1234)
    added = {k: v for k, v in short.items() if plain.get(k) != v}
    assert len(added) == 1, f"the wait setting should add exactly one environment entry, added {added}"

    unset = _resolve_in_the_engine(source, {})
    assert unset["resolved"] == unset["default"] != 1234, "without the setting the engine must use its default wait"
    assert _resolve_in_the_engine(source, added)["resolved"] == 1234, (
        f"the engine ignored the probe's wait setting {sorted(added)}: the probe would wait the full default")
