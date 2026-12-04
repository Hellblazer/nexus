# SPDX-License-Identifier: AGPL-3.0-or-later
"""``web/install.ps1`` run the way ``irm | iex`` runs it, and what it leaves behind (RDR-258 Phase 6,
nexus-2jomg.7): the session survives, a cut-short download runs nothing, the user PATH and the registry
are left alone, and the plugin's setup process is never started. The throwaway machine and the
interpreter lookup are the ones of ``tests/test_install_ps1.py``."""

from __future__ import annotations

import base64
import subprocess

import pytest

from tests._installer_standins import BOOTSTRAP
from tests.test_install_ps1 import EXT, PWSH, POLICY, SCRIPT, WINDOWS, Box, _executable, needs_pwsh


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def _in_a_session(box: Box, code: str) -> subprocess.CompletedProcess[str]:
    """*code* as the typed text of an interactive session: ``-EncodedCommand`` has no
    ``$PSCommandPath`` (as ``-Command``), and carries multi-line code through any quoting."""
    assert PWSH is not None
    encoded = base64.b64encode(code.encode("utf-16-le")).decode()
    return subprocess.run(
        [PWSH, "-NoProfile", *POLICY, "-EncodedCommand", encoded], input="", capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=box.env(), cwd=box.root, timeout=180,
    )


@needs_pwsh
@pytest.mark.parametrize(("failing", "code"), [(None, 0), ("uv-installer", 1)])
def test_run_as_iex_text_a_success_and_a_failed_uv_install_leave_the_session_alive(
    box: Box, failing: str | None, code: int,
) -> None:
    """``irm | iex`` (no arguments can be passed) on the two ends the other test does not cover,
    a whole install and a refusal before the build: the script text runs in the caller's session
    and reports through ``$LASTEXITCODE``, never ``exit`` (which would close the user's window).
    The marker after it proves the session lived."""
    if failing:
        box.failing(failing)
    else:
        box.with_uv()
    result = _in_a_session(
        box,
        f"Invoke-Expression (Get-Content -Raw -LiteralPath '{SCRIPT}'); "
        "Write-Host ('SURVIVED code=' + $LASTEXITCODE)",
    )
    assert f"SURVIVED code={code}" in result.stdout, (result.stdout, result.stderr)
    assert (BOOTSTRAP in box.calls()) == (code == 0), box.calls()


@needs_pwsh
def test_a_download_cut_anywhere_before_the_call_runs_nothing_when_piped_to_iex(box: Box) -> None:
    """Every line boundary, and the middle of every line, from the first byte to the start of the
    last line (the call): the prefix goes to ``Invoke-Expression`` and must do nothing. A command
    outside ``Install-Nexus`` would print or run a stand-in; the whole script, run the same way,
    is the control that shows the harness would see it. A cut inside the call line itself
    (``Install-Nexus`` and no argument) does run the install; that is not covered."""
    box.with_uv()
    result = _in_a_session(
        box,
        f"""
$text = Get-Content -Raw -LiteralPath '{SCRIPT}'
$call = $text.LastIndexOf('Install-Nexus -ArgumentList $args')
$cuts = @(0)
$previous = 0
foreach ($m in [regex]::Matches($text, "`n")) {{
    $start = $m.Index + 1
    if ($start -gt $call) {{ break }}
    $cuts += [int](($previous + $start) / 2)
    $cuts += $start
    $previous = $start
}}
$ran = @()
foreach ($cut in $cuts) {{
    $out = ''
    try {{ $out = (& {{ Invoke-Expression $text.Substring(0, $cut) }} *>&1 | Out-String) }} catch {{ }}
    if ($out.Trim()) {{ $ran += $cut }}
}}
Write-Host ('CUTS=' + $cuts.Count + ' RAN=[' + ($ran -join ',') + ']')
Write-Host ('RECORDED-AFTER-CUTS=' + (Test-Path -LiteralPath '{box.rec}'))
$control = (& {{ Invoke-Expression $text }} *>&1 | Out-String)
Write-Host ('CONTROL-RAN=' + ($control -match 'Done\\.'))
""",
    )
    out = result.stdout
    assert "RAN=[]" in out and "RECORDED-AFTER-CUTS=False" in out, (out, result.stderr)
    cuts = int(out.split("CUTS=")[1].split()[0])
    assert cuts > 400, f"the sweep looked at only {cuts} cuts"
    assert "CONTROL-RAN=True" in out and BOOTSTRAP in box.calls(), "the control run did not install"


@needs_pwsh
@pytest.mark.skipif(not WINDOWS, reason="the user PATH is a Windows registry value; elsewhere .NET ignores a User-scope write")
def test_a_run_leaves_the_user_path_and_the_registry_alone(box: Box) -> None:
    """The uv installer and the bootstrap edit the user PATH; the script itself must not (an
    unreviewed registry write). The run is a whole install that has to fetch uv, with this
    process's ``HKEY_CURRENT_USER`` redirected (``RegOverridePredefKey``) to a scratch key that
    holds a sentinel ``Path``; the redirect is proved on a read before the script starts, so a
    write by the script, through ``[Environment]::SetEnvironmentVariable`` or the registry
    provider, lands in the scratch key and never in the real one. ``setx`` and ``reg`` are
    stand-ins that record. A child process that wrote to the registry by some other route is not
    redirected."""
    for name in ("setx", "reg"):
        _executable(box.bin / f"{name}.cmd", f'@echo off\r\n>> "{box.rec}" echo registry-edit {name} %*\r\nexit /b 0\r\n')
    leaf = f"Software\\NexusInstallPs1Test-{box.root.name}"
    result = _in_a_session(
        box,
        f"""
$ErrorActionPreference = 'Stop'
Add-Type -Namespace Nx -Name Reg -MemberDefinition '[DllImport("advapi32.dll")] public static extern int RegOverridePredefKey(System.IntPtr hKey, System.IntPtr hNewKey);'
$hkcu = [System.IntPtr]::new(-2147483647)
$realBefore = [Environment]::GetEnvironmentVariable('Path', 'User')
$scratch = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('{leaf}')
$scratch.CreateSubKey('Environment').SetValue('Path', 'C:\\nx-sentinel')
try {{
    if ([Nx.Reg]::RegOverridePredefKey($hkcu, $scratch.Handle.DangerousGetHandle()) -ne 0) {{ throw 'no redirect' }}
    if ([Environment]::GetEnvironmentVariable('Path', 'User') -ne 'C:\\nx-sentinel') {{ throw 'the redirect did not take' }}
    & '{SCRIPT}' --cli-only
    Write-Host ('INSTALL-CODE=' + $LASTEXITCODE)
    Write-Host ('USER-PATH-AFTER=' + [Environment]::GetEnvironmentVariable('Path', 'User'))
    $names = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment').GetValueNames()
    Write-Host ('ENVIRONMENT-VALUES=' + ($names -join ','))
}} finally {{
    [void][Nx.Reg]::RegOverridePredefKey($hkcu, [System.IntPtr]::Zero)
    [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree('{leaf}', $false)
}}
Write-Host ('REAL-PATH-UNCHANGED=' + ($realBefore -eq [Environment]::GetEnvironmentVariable('Path', 'User')))
""",
    )
    out = result.stdout
    assert "INSTALL-CODE=0" in out, (out, result.stderr)
    assert "USER-PATH-AFTER=C:\\nx-sentinel" in out, out
    assert "ENVIRONMENT-VALUES=Path\n" in out.replace("\r\n", "\n"), out
    assert "REAL-PATH-UNCHANGED=True" in out, out
    assert box.calls()[0] == "uv-installer" and BOOTSTRAP in box.calls(), box.calls()
    assert [c for c in box.calls() if c.startswith("registry-edit")] == []


def _with_a_recording_python(machine: Box) -> None:
    """``python``, ``python3`` and ``py`` ahead of the real ones on the PATH, each recording its
    argv (``python3 nx_setup.py`` and so on) in the box's record and doing nothing."""
    for name in ("python", "python3", "py"):
        if WINDOWS:
            text = f'@echo off\r\n>> "{machine.rec}" echo {name} %*\r\nexit /b 0\r\n'
        else:
            text = f'#!/bin/sh\necho "{name} $*" >> "{machine.rec}"\nexit 0\n'
        _executable(machine.bin / f"{name}{EXT}", text)


@needs_pwsh
def test_a_full_install_never_starts_the_plugins_setup_process(box: Box) -> None:
    """The script owns its own flow: the plugin's ``nx_setup`` process is the plugin's, and a call to
    it from here (``python nx_setup.py``) would be a second setup path. A whole install, service step
    and plugin step included, runs with a recording ``python`` ahead of the real one."""
    box.with_uv().with_claude()
    _with_a_recording_python(box)
    probe = subprocess.run([str(box.bin / f"python{EXT}"), "probe"], capture_output=True, env=box.env(), check=True)
    assert probe.returncode == 0 and box.calls() == ["python probe"], "the stand-in does not record"
    result = box.run("--local", "--no-autostart", script=SCRIPT)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert BOOTSTRAP in box.calls() and "claude plugin install conexus@nexus-plugins" in box.calls()
    python_calls = [c for c in box.calls() if c.split()[0] in ("python", "python3", "py")]
    assert python_calls == ["python probe"], python_calls
