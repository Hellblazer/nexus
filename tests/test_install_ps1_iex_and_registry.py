# SPDX-License-Identifier: AGPL-3.0-or-later
"""``web/install.ps1`` run the way ``irm | iex`` runs it, and what it leaves behind (RDR-258 Phase 6,
nexus-2jomg.7): the session survives, a cut-short download runs nothing, the user PATH and the registry
are left alone, and the plugin's setup process is never started. The throwaway machine and the
interpreter lookup are the ones of ``tests/test_install_ps1.py``."""

from __future__ import annotations

import base64
import re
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
@pytest.mark.parametrize(
    ("args", "failing", "code"),
    [("--help", None, 0), ("--frobnicate", None, 2), ("--local --no-autostart", "nx", 1)],
)
def test_run_as_a_script_block_with_arguments_the_session_survives_every_exit(
    box: Box, args: str, failing: str | None, code: int,
) -> None:
    """The documented ``& ([scriptblock]::Create(...)) --local`` form, in the caller's session: help,
    a usage error (2) and a failing ``nx init`` (1) each return through ``$LASTEXITCODE`` and leave the
    session to print its marker."""
    box.with_uv()
    if failing:
        box.failing(failing)
    result = _in_a_session(
        box,
        f"& ([scriptblock]::Create((Get-Content -Raw -LiteralPath '{SCRIPT}'))) {args}; "
        "Write-Host ('SURVIVED code=' + $LASTEXITCODE)",
    )
    assert f"SURVIVED code={code}" in result.stdout, (result.stdout, result.stderr)


_CUT_DRIVER = r"""
$text = Get-Content -Raw -LiteralPath '__SCRIPT__'
$closes = [regex]::Matches($text, '(?m)^\}')
$closeStart = $closes[$closes.Count - 1].Index
$cuts = [ordered]@{
    'before-the-function' = $text.IndexOf('function Install-Nexus {')
    'before-the-closing-brace' = $closeStart
    'after-the-closing-brace' = $text.IndexOf("`n", $closeStart) + 1
    'before-the-call' = $text.LastIndexOf('Install-Nexus -ArgumentList $args')
}
function Get-Snap {
    [pscustomobject]@{
        Vars = @(Get-Variable | ForEach-Object Name)
        Funcs = @(Get-ChildItem function: | ForEach-Object Name)
        Env = ((Get-ChildItem env: | ForEach-Object { $_.Name + '=' + $_.Value } | Sort-Object) -join "`n")
        Cwd = (Get-Location).Path
        Prefs = ((Get-Variable -Name '*Preference' | Sort-Object Name | ForEach-Object { $_.Name + '=' + $_.Value }) -join "`n")
        Defaults = (($PSDefaultParameterValues.GetEnumerator() | Sort-Object Name | ForEach-Object { [string]$_.Key + '=' + [string]$_.Value }) -join "`n")
        Tls = [string][Net.ServicePointManager]::SecurityProtocol
        Files = ((Get-ChildItem -LiteralPath '__ROOT__' -Recurse -Force | ForEach-Object FullName | Sort-Object) -join "`n")
    }
}
$before = $null; $after = $null; $parsed = $null; $out = $null; $prefix = $null; $newVars = $null; $newFuncs = $null
foreach ($name in $cuts.Keys) {
    $prefix = $text.Substring(0, $cuts[$name])
    $before = Get-Snap
    $parsed = $true
    $out = ''
    try { $out = (Invoke-Expression $prefix *>&1 | Out-String) } catch { $parsed = $false }
    $after = Get-Snap
    $newVars = @($after.Vars | Where-Object { $before.Vars -notcontains $_ -and $_ -notin @('_', 'PSItem') })
    $newFuncs = @($after.Funcs | Where-Object { $before.Funcs -notcontains $_ -and $_ -ne 'Install-Nexus' })
    Write-Host ('CUT ' + $name + ' parsed=' + $parsed + ' output=' + ([string]$out).Trim().Length + ' vars=[' + ($newVars -join ',') + '] funcs=[' + ($newFuncs -join ',') + '] env=' + ($before.Env -ceq $after.Env) + ' cwd=' + ($before.Cwd -ceq $after.Cwd) + ' settings=' + (($before.Prefs -ceq $after.Prefs) -and ($before.Defaults -ceq $after.Defaults) -and ($before.Tls -ceq $after.Tls)) + ' files=' + ($before.Files -ceq $after.Files))
}
Write-Host ('RECORDED-AFTER-CUTS=' + (Test-Path -LiteralPath '__REC__'))
$control = (Invoke-Expression $text *>&1 | Out-String)
Write-Host ('CONTROL-RAN=' + ($control -match 'Done\.'))
"""

_CUTS_PARSE = {
    "before-the-function": True, "before-the-closing-brace": False,
    "after-the-closing-brace": True, "before-the-call": True,
}


@needs_pwsh
def test_a_download_cut_where_it_can_matter_changes_nothing_when_piped_to_iex(box: Box) -> None:
    """A download cut short goes to ``Invoke-Expression`` in the caller's session, and nothing in
    the cut text may act: not before the function, not inside it (before its closing brace, a parse
    error), not right after it, not just before the call line. After each cut that parses the session
    holds no new variable, no function but ``Install-Nexus``, the same ``$env:``, the same directory,
    the same ``$*Preference`` values, ``$PSDefaultParameterValues`` and TLS protocol setting, and the same files in the box, and printed nothing. The whole script, run the same way, is the
    control that shows the harness sees a run. A cut inside the call line itself (``Install-Nexus``
    with no argument) does run the install; that is not covered."""
    box.with_uv()
    driver = _CUT_DRIVER.replace("__SCRIPT__", str(SCRIPT)).replace("__ROOT__", str(box.root)).replace("__REC__", str(box.rec))
    result = _in_a_session(box, driver)
    out = result.stdout.replace("\r\n", "\n")
    seen = {m[0]: m for m in re.findall(r"^CUT (\S+) parsed=(\w+) output=(\d+) vars=\[(.*?)\] funcs=\[(.*?)\] env=(\w+) cwd=(\w+) settings=(\w+) files=(\w+)$", out, re.M)}
    assert set(seen) == set(_CUTS_PARSE), (out, result.stderr)
    for name, (_, parsed, output, new_vars, new_funcs, env, cwd, settings, files) in seen.items():
        assert parsed == str(_CUTS_PARSE[name]), f"{name}: parsed={parsed}"
        assert (output, new_vars, new_funcs, env, cwd, settings, files) == ("0", "", "", "True", "True", "True", "True"), (name, out)
    assert "RECORDED-AFTER-CUTS=False" in out and "CONTROL-RAN=True" in out, out
    assert BOOTSTRAP in box.calls(), "the control run did not install"


@needs_pwsh
@pytest.mark.skipif(not WINDOWS, reason="the user PATH is a Windows registry value; elsewhere .NET ignores a User-scope write")
@pytest.mark.parametrize(("flags", "whole"), [("--cli-only", False), ("--local --no-autostart", True)])
def test_a_run_leaves_the_user_path_and_the_registry_alone(box: Box, flags: str, whole: bool) -> None:
    """The uv installer and the bootstrap edit the user PATH; the script itself must not (an
    unreviewed registry write). The scratch key ``HKCU\\Software\\NexusInstallPs1Test-<box>`` is created
    in the REAL HKCU and deleted in ``finally``; this process's ``HKEY_CURRENT_USER`` is redirected
    (``RegOverridePredefKey``) to it, and it holds a sentinel ``Path``. The redirect is proved on a read
    before the script starts, so a write by the script, through ``[Environment]::SetEnvironmentVariable``
    or the registry provider, lands in the scratch key and never in the real one. Afterwards the sentinel
    is unchanged, the scratch root has no subkey but ``Environment`` and no value, and ``Environment``
    holds only ``Path``. ``setx`` and ``reg`` are stand-ins that record. A child process that wrote to the
    registry by some other route is not redirected. ``--cli-only`` runs with uv absent (the uv installer
    path); the other runs the service and plugin steps with uv and claude present."""
    if whole:
        box.with_uv().with_claude()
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
    & '{SCRIPT}' {flags}
    Write-Host ('INSTALL-CODE=' + $LASTEXITCODE)
    Write-Host ('USER-PATH-AFTER=' + [Environment]::GetEnvironmentVariable('Path', 'User'))
    $root = [Microsoft.Win32.Registry]::CurrentUser
    Write-Host ('ROOT-SUBKEYS=' + ($root.GetSubKeyNames() -join ','))
    Write-Host ('ROOT-VALUES=' + ($root.GetValueNames() -join ','))
    Write-Host ('ENVIRONMENT-VALUES=' + ($root.OpenSubKey('Environment').GetValueNames() -join ','))
}} finally {{
    [void][Nx.Reg]::RegOverridePredefKey($hkcu, [System.IntPtr]::Zero)
    [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree('{leaf}', $false)
}}
Write-Host ('REAL-PATH-UNCHANGED=' + ($realBefore -eq [Environment]::GetEnvironmentVariable('Path', 'User')))
""",
    )
    out = result.stdout.replace("\r\n", "\n")
    assert "INSTALL-CODE=0" in out, (out, result.stderr)
    assert "USER-PATH-AFTER=C:\\nx-sentinel\n" in out, out
    assert "ROOT-SUBKEYS=Environment\n" in out and "ROOT-VALUES=\n" in out, out
    assert "ENVIRONMENT-VALUES=Path\n" in out, out
    assert "REAL-PATH-UNCHANGED=True" in out, out
    assert BOOTSTRAP in box.calls() and (whole or box.calls()[0] == "uv-installer"), box.calls()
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
    assert not any("nx_setup" in c or c.startswith("nx setup") for c in box.calls()), box.calls()
