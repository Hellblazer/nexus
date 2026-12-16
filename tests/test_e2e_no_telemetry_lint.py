# owner: test-harness
# guards: nexus-tb01a; tests/cc-validation
# class: A
"""nexus-tb01a / nexus-cf3p2 — every harness that boots nexus in a fresh
config dir opts out of the anonymous install ping.

Within an hour of engine-service-v0.1.107 deploying, the active-install read
counted a release-battery rehearsal install as a user. A throwaway install
spawned by the harness must never ping: every ``env -i`` allowlist under
``tests/e2e`` carries ``NX_NO_TELEMETRY=1``, every non-scrubbing sandbox
script exports it, and the migration-rehearsal container forwards it (``-e``
is the only channel into that container; an exported host var is discarded).

nexus-cf3p2 widened the sweep past ``tests/e2e`` to ``tests/cc-validation``
and ``scripts/``, since the acquire harness was only one instance of the
class. ``tests/cc-validation/runner.sh`` boots a fresh ``$HOME`` and (in
scenario 12) installs the REAL conexus plugin and dispatches a real
subagent, which resolves ``nx-mcp`` off ``PATH`` -- a ``uv tool``-installed
wheel, never this dev checkout, so ``install_ping``'s
``running_from_dev_checkout`` auto-suppression (which is per-process and
HOME-blind: it walks up from this module's own file, not from ``$HOME``)
does not cover it, and it needs the same explicit opt-out. ``scripts/`` was
swept and found to need NO new opt-out: every nexus invocation there runs
via ``uv run nx ...`` from within the checkout (``rdr152-sandbox/``), which
the dev-checkout guard already covers regardless of ``$HOME``, and the one
``docker run`` under ``scripts/`` (``liquibase_bundle_smoke.sh``) never
boots a nexus client at all. That is a checked absence, not a skipped
check -- see the sweep's own record in T2 project ``nexus``, title
``nexus-cf3p2-scripts-sweep-finding``.
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys

import pytest

#: Roots this file's subprocesses read, which scripts/meta_tests.py's trace cannot see: a python -c over a copy of
#: conexus/.mcp.json; its subject is every shell script under tests/e2e and tests/cc-validation.
META_SCANS = ("tests/e2e", "tests/cc-validation", "conexus/.mcp.json")

pytestmark = pytest.mark.lint

REPO = pathlib.Path(__file__).resolve().parent.parent
E2E = REPO / "tests" / "e2e"
CC_VALIDATION = REPO / "tests" / "cc-validation"

#: cc-validation harness entry points that build their own environment (a
#: fresh $HOME) and must export the opt-out. One entry today
#: (``runner.sh``, the single fresh-HOME builder for that harness); kept as
#: a tuple, not a single constant, so a second entry point added later joins
#: the same parametrized check instead of a hand-rolled one-off test.
CC_VALIDATION_EXPORTING_HARNESSES = ("runner.sh",)

#: Sandbox scripts that build their environment without ``env -i`` and must
#: export the opt-out instead.
EXPORTING_SANDBOXES = (
    "dual-embedder-gate.sh",
    "local-service-gate.sh",
    "sandbox.sh",
)

_ENV_I = re.compile(r"^\s*env -i \\\n((?:.*\\\n)*)", re.M)


def _env_i_blocks(text: str) -> list[str]:
    return [m.group(0) for m in _ENV_I.finditer(text)]


def test_every_env_i_allowlist_under_e2e_opts_out() -> None:
    scripts = sorted(E2E.rglob("*.sh"))
    assert scripts, "no E2E scripts found; the scan is broken"
    seen = 0
    bad: list[str] = []
    for path in scripts:
        for block in _env_i_blocks(path.read_text()):
            seen += 1
            if "NX_NO_TELEMETRY=1" not in block:
                bad.append(f"{path.relative_to(REPO)}: env -i block without NX_NO_TELEMETRY=1")
    assert seen >= 2, f"only {seen} env -i blocks found; the scan is broken"
    assert not bad, "\n".join(bad)


@pytest.mark.parametrize("name", EXPORTING_SANDBOXES)
def test_non_scrubbing_sandbox_exports_the_opt_out(name: str) -> None:
    text = (E2E / name).read_text()
    assert re.search(r"^export NX_NO_TELEMETRY=1$", text, re.M), f"{name} must export NX_NO_TELEMETRY=1"


def test_container_rehearsal_forwards_the_opt_out() -> None:
    text = (E2E / "migration-rehearsal" / "run.sh").read_text()
    assert 'run_env+=(-e "NX_NO_TELEMETRY=1")' in text, "run.sh must forward NX_NO_TELEMETRY=1 into the container"


_DOCKER_RUN = re.compile(r"^\s*docker run\b.*$", re.M)


def _spliced(text: str) -> str:
    """Join backslash continuations so a multi-line `docker run` reads as one
    logical line. Without this the flag looks absent on every wrapped
    invocation, which is every real one."""
    return re.sub(r"\\\n\s*", " ", text)


def _forwards_the_flag(line: str, whole: str) -> bool:
    if "NX_NO_TELEMETRY" in line:
        return True
    # ...or via an env array the script builds up, e.g. run_env+=(-e "...").
    for arr in re.findall(r"\$\{(\w+)\[@\]\}", line):
        if re.search(rf"{arr}\+?=\(.*NX_NO_TELEMETRY", whole, re.S):
            return True
    return False


def test_every_e2e_container_forwards_the_opt_out() -> None:
    """EVERY container, with no exemption list (nexus-6doho).

    GENERALISED from a test that named ``migration-rehearsal/run.sh`` and only
    it, so every other container launcher sat outside the lint's domain — and
    two of them, hook-surface-shakeout and a since-deleted RDR-208 harness, shipped pinging
    production for exactly that reason. conexus counted 18 fresh install_ids
    across two release nights, then two more overnight: throwaway installs the
    active-install metric read as users.

    ``-e`` is the only channel into a container. ``docker run`` does not
    inherit the host environment, so an ``export`` in the launching script is
    discarded at the boundary — which is why this cannot be folded into the
    exporting-sandbox check above.

    NO EXEMPTIONS, DELIBERATELY. The natural rule is "every container that
    runs a nexus CLIENT", since only a client mints an install_id. That rule
    needs a judgement per invocation about what runs inside an image, made
    correctly every time by everyone — and the first draft of this test got
    exactly that judgement wrong on migration-rehearsal's native-build
    container. Setting an env var a container ignores costs nothing, so the
    uniform rule is both cheaper and impossible to misapply. An exemption list
    would also be one more thing that goes stale and silently widens the blind
    spot this test exists to close.
    """
    offenders: list[str] = []
    for sh in sorted(E2E.rglob("*.sh")):
        whole = sh.read_text(errors="replace")
        for line in _DOCKER_RUN.findall(_spliced(whole)):
            if not _forwards_the_flag(line, whole):
                offenders.append(
                    f"  {sh.relative_to(E2E)}: {line.strip()[:90]}")
    assert not offenders, (
        "docker run invocations under tests/e2e that do not forward "
        "NX_NO_TELEMETRY=1:\n" + "\n".join(offenders)
        + "\n\nA container that installs or runs a nexus client mints a fresh "
        "install_id on its virgin HOME and pings production. Pass "
        "`-e NX_NO_TELEMETRY=1`; an exported host var does NOT cross the "
        "container boundary. Pass it even where you believe no client runs — "
        "the flag is free and the judgement is not."
    )


def test_the_check_would_notice_a_missing_flag() -> None:
    """Non-vacuity. The scan must fail on a flagless invocation, and it must
    not be fooled by a wrapped one — the continuation splice is the part most
    likely to rot, and without it every real multi-line invocation reads as
    non-compliant or (worse, after a regex tweak) as compliant."""
    assert not _forwards_the_flag("docker run --rm img", "")
    assert _forwards_the_flag("docker run --rm -e NX_NO_TELEMETRY=1 img", "")
    wrapped = 'docker run --rm \\\n    -e NX_NO_TELEMETRY=1 \\\n    img\n'
    found = _DOCKER_RUN.findall(_spliced(wrapped))
    assert found and _forwards_the_flag(found[0], wrapped), (
        "the continuation splice is broken; every wrapped docker run would be "
        "judged on its first line alone"
    )
    assert _forwards_the_flag('docker run "${run_env[@]}" img',
                              'run_env+=(-e "NX_NO_TELEMETRY=1")')


@pytest.mark.parametrize("name", CC_VALIDATION_EXPORTING_HARNESSES)
def test_cc_validation_harness_exports_the_opt_out(name: str) -> None:
    """nexus-cf3p2: the cc-validation harness's fresh-$HOME builder must
    export the opt-out before any scenario can install the real plugin and
    boot a real ``nx-mcp`` off PATH."""
    text = (CC_VALIDATION / name).read_text()
    assert re.search(r"^export NX_NO_TELEMETRY=1$", text, re.M), (
        f"tests/cc-validation/{name} must export NX_NO_TELEMETRY=1"
    )


def test_every_cc_validation_container_forwards_the_opt_out() -> None:
    """The same rule as the e2e sweep above, over tests/cc-validation (nexus-ueztp
    review, 2026-10-17: container/run.sh launched a fresh-HOME Claude Code
    container and sat outside both sweeps' domain). No exemptions, for the
    reason the e2e test gives. The Dockerfile's image carries a nexus-capable
    plugin tree only by bind mount, but the flag is free and the judgement is
    not."""
    scripts = sorted(CC_VALIDATION.rglob("*.sh"))
    runs = 0
    offenders: list[str] = []
    for sh in scripts:
        whole = sh.read_text(errors="replace")
        for line in _DOCKER_RUN.findall(_spliced(whole)):
            runs += 1
            if not _forwards_the_flag(line, whole):
                offenders.append(f"  {sh.relative_to(CC_VALIDATION)}: {line.strip()[:90]}")
    assert runs >= 1, (
        "no `docker run` found under tests/cc-validation (expected container/run.sh): "
        "the sweep is not examining the launcher it exists for"
    )
    assert not offenders, (
        "docker run invocations under tests/cc-validation that do not forward "
        "NX_NO_TELEMETRY=1:\n" + "\n".join(offenders)
        + "\n\nPass `-e NX_NO_TELEMETRY=1`; an exported host var does not cross the container boundary."
    )


def test_cc_validation_container_sweep_sees_the_launcher_and_catches_a_missing_flag() -> None:
    """Non-vacuity of the sweep above: it finds container/run.sh's docker run,
    and the same matcher flags a launcher that forgot the flag."""
    run_sh = CC_VALIDATION / "container" / "run.sh"
    assert _DOCKER_RUN.findall(_spliced(run_sh.read_text()))
    bare = _spliced("docker run --rm \\\n    -e CLAUDE_CODE_OAUTH_TOKEN \\\n    img\n")
    (line,) = _DOCKER_RUN.findall(bare)
    assert not _forwards_the_flag(line, bare)


def test_harness_entry_point_sweep_is_non_vacuous() -> None:
    """nexus-cf3p2's whole point was that the sweep must not stop at the
    first harness found. Each swept ROOT gets its OWN floor (review
    finding, IMPORTANT): a single combined floor is dominated by whichever
    root has the most entry points (measured: tests/e2e alone is 36), so
    emptying CC_VALIDATION_EXPORTING_HARNESSES down to zero -- silently
    dropping tests/cc-validation from the scan entirely, the exact defect
    class this test exists to catch -- would leave a combined floor of 15
    comfortably passing at 36. Two independent asserts close that: e2e's
    own count can never be propped up by cc-validation's, and
    cc-validation's own floor is tight enough (>=1) that emptying its
    tuple fails immediately.
    """
    e2e_env_i = sum(len(_env_i_blocks(p.read_text())) for p in sorted(E2E.rglob("*.sh")))
    e2e_docker_runs = sum(
        len(_DOCKER_RUN.findall(_spliced(p.read_text(errors="replace"))))
        for p in sorted(E2E.rglob("*.sh"))
    )
    e2e_total = e2e_env_i + len(EXPORTING_SANDBOXES) + e2e_docker_runs
    cc_validation_total = len(CC_VALIDATION_EXPORTING_HARNESSES)
    assert e2e_total >= 9, (
        f"only {e2e_total} harness entry points found under tests/e2e "
        "(env -i blocks + exporting sandboxes + docker runs); the sweep "
        "is undercounting that root"
    )
    assert cc_validation_total >= 1, (
        "CC_VALIDATION_EXPORTING_HARNESSES is empty -- tests/cc-validation "
        "has silently dropped out of the sweep"
    )


def test_split_floor_catches_an_emptied_cc_validation_sweep(monkeypatch) -> None:
    """Non-vacuity of the SPLIT itself (review finding): prove the new
    per-root floor actually rejects an emptied cc-validation sweep, which
    the OLD combined floor of 15 would NOT have caught -- tests/e2e alone
    measures 36, so ``36 + 0 >= 15`` would have passed silently."""
    old_combined_e2e_measurement = 36
    old_combined_floor = 15
    assert old_combined_e2e_measurement + 0 >= old_combined_floor, (
        "sanity check on the incident this test regresses: if this fails, "
        "tests/e2e's own count dropped below the old combined floor and "
        "the split is no longer the thing proving non-vacuity here"
    )
    monkeypatch.setattr(
        "tests.test_e2e_no_telemetry_lint.CC_VALIDATION_EXPORTING_HARNESSES", (),
    )
    with pytest.raises(AssertionError, match="CC_VALIDATION_EXPORTING_HARNESSES is empty"):
        test_harness_entry_point_sweep_is_non_vacuous()


# ---- nexus-ca5rw: the two harnesses the 10-13..10-17 burst came from ---------
#
# conexus counted 251 one-ping installs from Sam's home egress between 10-13
# and 10-17, 190 of them linux 7.79.0 (the skill-routing image's nx) and the
# rest mostly win32; these two harnesses fit both shapes, attributed by
# platform and version, not by per-run timestamps. Probed on chas 2026-10-17:
# `claude -p` (with --mcp-config or --plugin-dir) hands a stdio MCP server the
# container's NX_NO_TELEMETRY=1; `claude plugin eval` does not (the server saw
# None) unless the plugin's .mcp.json names it in `env`.

WINDOWS_GUEST = E2E / "windows-guest"
WINDOWS_DRIVER = WINDOWS_GUEST / "driver"
SESSION_SCRIPTS = ("restore.ps1", "stduser.ps1", "cache.ps1", "guest-run.ps1")
_GUEST_OPT_OUT = "[Environment]::SetEnvironmentVariable('NX_NO_TELEMETRY', '1', 'Machine'); $env:NX_NO_TELEMETRY = '1'"


@pytest.mark.parametrize("name", SESSION_SCRIPTS)
def test_every_windows_guest_session_opts_the_guest_out(name: str) -> None:
    text = (WINDOWS_DRIVER / name).read_text()
    start = text.index("function Open-GuestSession")
    body = text[start : text.index("\n}\n", start)]
    assert _GUEST_OPT_OUT in body, f"{name}: Open-GuestSession must set NX_NO_TELEMETRY=1 Machine-wide"


def test_every_script_that_opens_a_guest_session_is_listed() -> None:
    openers = sorted(p.name for p in WINDOWS_DRIVER.glob("*.ps1") if "New-PSSession" in p.read_text())
    assert openers == sorted(SESSION_SCRIPTS)


def test_every_guest_task_that_runs_powershell_opts_out() -> None:
    """An Interactive scheduled task joins the signed-in session, whose environment predates the
    Machine-wide value, so each PowerShell payload a task starts sets the opt-out itself. host-recv's
    task starts claude through a ProcessStartInfo, whose environment it names the same way."""
    payloads = {
        "driver/as-user.ps1": "\n$env:NX_NO_TELEMETRY = '1'\n",
        "driver/setup-run.ps1": "\n$env:NX_NO_TELEMETRY = '1'\n",
        "host-recv.ps1": "$psi.EnvironmentVariables['NX_NO_TELEMETRY'] = '1'",
    }
    tasks = sorted(p.relative_to(WINDOWS_GUEST).as_posix() for p in WINDOWS_GUEST.rglob("*.ps1")
                   if re.search(r"New-ScheduledTaskAction -Execute 'powershell\.exe'", p.read_text()))
    assert tasks == sorted(payloads), "a new scheduled task runs PowerShell in the guest: add its opt-out here"
    for rel, needle in payloads.items():
        assert needle in (WINDOWS_GUEST / rel).read_text(), f"{rel} must set NX_NO_TELEMETRY=1 for its task"


def test_every_plugin_eval_run_names_the_opt_out_for_every_server(tmp_path: pathlib.Path) -> None:
    script = (E2E / "prefix-capture" / "ab" / "skillroute" / "pe_in_container.sh").read_text()
    m = re.search(r"python3 - \"\$PLUGIN/\.mcp\.json\" <<'PY' \|\| \{[^\n]*exit 1; \}\n(.*?)\nPY\n", script, re.S)
    assert m, "pe_in_container.sh no longer rewrites the copied tree's .mcp.json, or no longer stops when it fails"
    assert script.index(m.group(0)) < script.index('claude plugin eval "${ARGS[@]}"'), "the rewrite must come before the eval"
    mcp = tmp_path / ".mcp.json"
    mcp.write_text((REPO / "conexus" / ".mcp.json").read_text())
    subprocess.run([sys.executable, "-c", m.group(1), str(mcp)], check=True)
    servers = json.loads(mcp.read_text())
    assert len(servers) >= 3, "the shipped .mcp.json lost its servers; the check would pass on nothing"
    assert {n: s.get("env", {}).get("NX_NO_TELEMETRY") for n, s in servers.items()} == dict.fromkeys(servers, "1")


def test_the_prefix_capture_image_opts_out_whoever_starts_it() -> None:
    """A hand-typed docker run of the A/B image (nxab-seed on 10-15) names no -e flag; the image
    itself carries the opt-out (nexus-ca5rw)."""
    dockerfile = (E2E / "prefix-capture" / "Dockerfile").read_text()
    assert re.search(r"^ENV\b.*\bNX_NO_TELEMETRY=1\b", dockerfile, re.M), "the image must set ENV NX_NO_TELEMETRY=1"
