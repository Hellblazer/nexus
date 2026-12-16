#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-ujbz8, RDR-224; service/pom.xml
# class: A
"""Published engine binaries must be under their size ceilings (nexus-ujbz8).

``sizes <engine-service-vX.Y.Z>``
    Reads the release's asset sizes (``gh release view --json assets``, or
    ``--assets-json FILE`` for a saved copy) and fails when a binary is back
    at its pre-fix size. Exit 0 ok, 1 an asset is over its ceiling or absent,
    2 the release could not be read.

Ceilings are in MiB and sit between the old and the fixed size so a regression
trips them and normal growth does not: v0.1.142 shipped linux-amd64 at 231.8,
linux-arm64 at 227.0 and mac-arm64 at 193.3; nexus-lhr6a measured the fixed
build at 150 (amd64) and 154 (mac). It never measured linux-arm64; its
ceiling uses the amd64 margin (see ``SIZE_CEILINGS_MIB``). ``--max NAME=MIB``
overrides one ceiling.

``--windows on`` adds the Windows engine archive (RDR-224, nexus-f9bgu.9) to the checked set, as
required: the promote script passes it while the Windows legs are on and omits it otherwise, so a
release with them off is checked exactly as before.

Placement. ``sizes`` is BLOCKING in ``scripts/promote_engine_release.sh``, the
draft-to-published gate (engine-service-release.yml's promote-release job): an
oversized binary leaves the release a DRAFT instead of publishing an immutable
tag whose only remedy is a re-cut. Step 5 of the skill names this check; the
post-publish re-read was dropped on 2026-12-15 as a duplicate of it.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

_MIB = 1024 * 1024

#: Release asset name -> ceiling in MiB. The pre-fix sizes were 231.8, 227.0, 193.3;
#: nexus-lhr6a measured the fixed build at 150 (amd64) and 154 (mac).
#: MEASURED, published engine-service-v0.1.202 (2026-11-24): linux-amd64 174.0,
#: linux-arm64 172.4, mac-arm64 177.2. That is a uniform +5.1 to 5.3 MiB over
#: v0.1.201 (linux-arm64 167.2, mac-arm64 172.1) from the RDR-229 Phase 3 engine
#: code, not a dedup failure. mac-arm64 exceeded the old 175 and the release was
#: promoted by hand (Sam, T2 nexus/sam-ruling-0202-manual-promote-and-size-ceiling-2026-11-24).
#: 185 leaves about 8 to 13 MiB of growth over those sizes, and still sits under
#: mac-arm64's pre-fix 193.3, so a lost dedup still trips every binary.
SIZE_CEILINGS_MIB: dict[str, int] = {
    "nexus-service-linux-amd64": 185,
    "nexus-service-linux-arm64": 185,
    "nexus-service-mac-arm64": 185,
}

#: The windows-x64 engine archive (RDR-224 P0.4, nexus-f9bgu.9): one .txz holding the exe, the four
#: VC++ runtime DLLs and the notice. Checked, and REQUIRED, only with ``--windows on``: the Windows
#: legs run only while NX_WINDOWS_RELEASE_LEGS is on, and with it off the release has no such asset.
#: MEASURED: 32.1 MiB (33,687,968 bytes) for an -Ob build of the exe on qwentescence, 2026-10-05 (the
#: exe 127.1 MB, xz). The release builds at -O2, which was NOT measured; it is expected a few MiB
#: larger. 55 leaves about 15 MiB over that expectation, enough to catch a .pdb (290 MB raw in the
#: nexus-lhr6a incident) or a second copy of the larger native libraries, and no more. Replace the
#: estimate with the first published size, as for linux-arm64 above.
WINDOWS_SIZE_CEILINGS_MIB: dict[str, int] = {
    "nexus-service-windows-x64.txz": 55,
}


def ceilings_for(*, windows: bool) -> dict[str, int]:
    """The ceilings that apply: the three binaries, plus the Windows archive when the Windows legs are on."""
    return {**SIZE_CEILINGS_MIB, **(WINDOWS_SIZE_CEILINGS_MIB if windows else {})}


def check_sizes(
    assets: list[dict],
    ceilings_mib: dict[str, int] | None = None,
) -> tuple[int, list[str]]:
    """Return ``(exit_code, report_lines)`` for ``sizes`` from release asset dicts."""
    ceilings = SIZE_CEILINGS_MIB if ceilings_mib is None else ceilings_mib
    by_name = {a.get("name"): a.get("size") for a in assets}
    lines: list[str] = []
    bad = 0
    for name, ceiling in sorted(ceilings.items()):
        size = by_name.get(name)
        if not isinstance(size, int) or size <= 0:
            bad += 1
            lines.append(f"MISSING  {name}: no such asset (or size {size!r}) on the release")
            continue
        mib = size / _MIB
        if mib > ceiling:
            bad += 1
            lines.append(
                f"TOO BIG  {name}: {mib:.1f} MiB > {ceiling} MiB ceiling "
                "(the dedup did not take effect in the release build, nexus-ujbz8)"
            )
        else:
            lines.append(f"ok       {name}: {mib:.1f} MiB <= {ceiling} MiB")
    if bad:
        lines.append(f"FAILED: {bad} asset check(s) failed")
        return 1, lines
    lines.append(f"PASSED: {len(ceilings)} binary size(s) under their ceilings")
    return 0, lines


def _release_assets(tag: str, assets_json: str | None, repo: str | None = None) -> list[dict]:
    if assets_json:
        data = json.loads(Path(assets_json).read_text())
    else:
        proc = subprocess.run(
            ["gh", "release", "view", tag, *(["--repo", repo] if repo else []), "--json", "assets"],
            capture_output=True, text=True, check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"gh release view {tag} failed: {proc.stderr.strip()}")
        data = json.loads(proc.stdout)
    assets = data.get("assets") if isinstance(data, dict) else data
    if not isinstance(assets, list):
        raise RuntimeError("no 'assets' list in the release JSON")
    return assets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sizes", help="published release assets must be under their size ceilings")
    s.add_argument("tag", help="engine-service-vX.Y.Z")
    s.add_argument("--assets-json", default=None, help="read a saved `gh release view --json assets` instead of calling gh")
    s.add_argument("--repo", default=None, help="owner/repo for gh (default: the current checkout's)")
    s.add_argument("--max", action="append", default=[], metavar="NAME=MIB", help="override one ceiling")
    s.add_argument(
        "--windows", choices=("on", "off"), default="off",
        help="on: the Windows engine archive is required and held to its ceiling (the release has the "
        "Windows legs on); off (default): it is neither",
    )
    args = parser.parse_args(argv)

    ceilings = ceilings_for(windows=args.windows == "on")
    for item in args.max:
        name, _, val = item.partition("=")
        if not val.isdigit():
            print(f"UNVERIFIABLE: --max {item!r} is not NAME=MIB", file=sys.stderr)
            return 2
        ceilings[name] = int(val)
    try:
        assets = _release_assets(args.tag, args.assets_json, args.repo)
    except (RuntimeError, OSError, ValueError) as exc:
        print(f"UNVERIFIABLE: {exc}", file=sys.stderr)
        return 2
    rc, lines = check_sizes(assets, ceilings)
    print("\n".join(lines))
    return rc


if __name__ == "__main__":
    sys.exit(main())
