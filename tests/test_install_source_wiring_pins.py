# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""WIRING PINS (shakedown playbook §3.1) for the install-source fixes. nexus-hibpr.

Each pin asserts that a caller still INVOKES a fix, not that the fix works --
the behavioural tests do that. This is the cheap proof for the failure class
where a body stays correct and its call site quietly disappears (the
nexus-cp9b8 shape). Every one of these lines was measured absent on
2026-08-27, and each absence produced a false green somewhere.
"""
from __future__ import annotations

import ast
import email
import json
import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest
from packaging.requirements import Requirement

_REPO = Path(__file__).resolve().parents[1]


def _text(rel: str) -> str:
    return (_REPO / rel).read_text()


def test_self_install_registers_the_legacy_tree_on_the_generation_path() -> None:
    text = _text("src/nexus/commands/self_cmd.py")
    body = text[text.index("def perform_self_install"):text.index("def _register_legacy_tree_if_present")]
    assert "_register_legacy_tree_if_present(install_dir, tools)" in body, (
        "perform_self_install's generation branch no longer registers a legacy tree"
    )
    assert '. "{install_dir}/legacy.sh"' in text, "_sh no longer sources legacy.sh"


def test_the_census_enumerates_legacy_candidates() -> None:
    # Reads the CORE. The census twin collapsed, so install_census.py is a
    # re-export with no function bodies in it and the slice below found no
    # "def generation_match_pairs" to start at. This pin is about a call site
    # surviving, and the call site moved with the code.
    text = _text("src/nexus/_install/census_core.py")
    body = text[text.index("def generation_match_pairs"):text.index("def legacy_tree_candidates")]
    assert "legacy_tree_candidates(tools=tools)" in body


def test_the_install_facades_stay_pure_re_exports() -> None:
    """Non-vacuity for the pin above, and a signpost for the next reader.

    install_census.py and install_layout.py exist only to re-export their
    cores under the names the installed world imports. Every source-text pin
    and every monkeypatch in this repo therefore has to name the CORE, not the
    facade -- and a facade that grew a function body would make that advice
    silently wrong for the one that grew it.

    Measured the hard way: a test patching nexus.install_census.generation_
    match_pairs kept passing locally and failed on CI, because
    generation_match_prefixes calls it inside the core's namespace where a
    facade rebinding cannot reach.
    """
    for facade in ("src/nexus/install_census.py", "src/nexus/install_layout.py"):
        tree = ast.parse(_text(facade))
        defs = [
            node.name for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ]
        assert not defs, (
            f"{facade} defines {defs}; it is meant to be a pure re-export of its "
            f"core. Source-text pins and monkeypatches target the core, and a "
            f"body here makes that guidance wrong without anything failing."
        )


def test_doctor_holders_row_asks_for_the_legacy_tree() -> None:
    body = _text("src/nexus/install_holders_row.py")
    assert "legacy_tree_candidates" in body


def test_the_builder_absolutizes_a_directory_source() -> None:
    text = _text("src/nexus/_install/install_generation.sh")
    assert 'SOURCE="$(cd "$SOURCE" && pwd -P)"' in text, (
        "install_generation.sh writes the source verbatim again; a receipt can read \"source\": \".\""
    )


def test_nx_upgrade_repairs_a_uv_takeover_as_a_precondition() -> None:
    """The SessionStart lockstep hook runs `nx upgrade --auto`; the repair must
    sit on that path or a box never heals by itself."""
    text = _text("src/nexus/commands/upgrade.py")
    body = text[text.index("def _converge_preconditions"):text.index("def _run_ladder")]
    assert "repair_uv_takeover(" in body


def test_self_install_repairs_rather_than_migrating_when_a_layout_exists() -> None:
    """Running from uv's tree beside an existing generation layout is a
    takeover; converging through migrate_legacy.sh would bridge extras from
    the rebuilt uv receipt -- the one that dropped [local]."""
    text = _text("src/nexus/commands/self_cmd.py")
    body = text[text.index("def perform_self_install"):text.index("def _build_argv")]
    assert "_generation_layout_present(tools)" in body
    assert "repair_uv_takeover(" in body


def test_doctor_points_a_reclaimed_shim_at_nx_self_install_not_a_repo_script() -> None:
    """A packaged install has no scripts/reinstall-tool.sh (the nexus-gu9zo shape)."""
    text = _text("src/nexus/health.py")
    body = text[text.index("uv has taken them back"):text.index("def _check_shims_match_template")]
    assert "nx self install" in body
    assert "reinstall-tool" not in body


# The override homes (nexus-heykz, nexus-gqrg0 / GH #1533, the 2026-10-07 install-download audit).
#
# Three places carry the same `override-dependencies` entries because each is read by a different resolve: the root
# pyproject.toml (checkout runs and uv.lock), mcpb/pyproject.toml (the bundle's `uv sync`) and the shipped
# src/nexus/_install/overrides.txt (every generation build, via `uv pip install --overrides`). What each must DO:
# `av` stays out (PyAV's ffmpeg dylibs collide), exactly one OpenCV dist stays (mineru wants opencv-python,
# albumentations wants opencv-python-headless, and both write site-packages/cv2/), and pdftext stays below 0.7
# (0.7.x rewrote PageChars and every real mineru parse raises, GH #1533).
#
# So each home is resolved, not read: a probe package set shaped like the real conflict (a `mineru` stand-in that
# requires opencv-python, pdftext>=0.6.3 and av; an `albumentations` stand-in that requires opencv-python-headless;
# pdftext 0.6.3 and 0.7.1 both available) is resolved offline from local wheels under the home's own entries.

_OPENCV_DISTS = frozenset({
    "opencv-python",
    "opencv-python-headless",
    "opencv-contrib-python",
    "opencv-contrib-python-headless",
})

_PLATFORMS = ("linux", "darwin", "win32")

#: (name, version, Requires-Dist) of the probe set's wheels.
_PROBE_WHEELS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("probe-mineru", "1.0", ("opencv-python", "pdftext>=0.6.3", "av")),
    ("probe-albumentations", "1.0", ("opencv-python-headless",)),
    ("pdftext", "0.6.3", ()),
    ("pdftext", "0.7.1", ()),
    ("opencv-python", "1.0", ()),
    ("opencv-python-headless", "1.0", ()),
    ("av", "1.0", ()),
)

_OVERRIDE_HOMES = ("pyproject.toml", "mcpb/pyproject.toml", "src/nexus/_install/overrides.txt")


def _uv() -> str:
    uv = shutil.which("uv")
    assert uv, "uv is the package manager of this repository and must be on PATH"
    return uv


def _write_wheel(into: Path, name: str, version: str, requires: tuple[str, ...]) -> None:
    norm = name.replace("-", "_")
    info = f"{norm}-{version}.dist-info"
    metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(
        f"Requires-Dist: {r}\n" for r in requires
    )
    with zipfile.ZipFile(into / f"{norm}-{version}-py3-none-any.whl", "w") as zf:
        zf.writestr(f"{info}/METADATA", metadata)
        zf.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nGenerator: probe\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        zf.writestr(f"{info}/RECORD", "")


def _installable(requirement_lines: str) -> dict[str, str]:
    """``name -> version`` of every pin (a ``uv export`` or ``uv pip compile`` line) that can fire on some platform.

    uv keeps an overridden-out dist as a pin carrying a never-true marker; what removes it from an install is that
    marker, so a pin counts only when its marker holds on linux, darwin or win32."""
    found: dict[str, str] = {}
    for line in requirement_lines.splitlines():
        if not line.strip() or line.startswith((" ", "#")):
            continue
        req = Requirement(line.strip())
        if req.marker is not None and not any(req.marker.evaluate({"sys_platform": p}) for p in _PLATFORMS):
            continue
        (version,) = [s.version for s in req.specifier]
        found[req.name] = version
    return found


@pytest.fixture(scope="module")
def probe_wheels(tmp_path_factory: pytest.TempPathFactory) -> Path:
    wheels = tmp_path_factory.mktemp("probe-wheels")
    for name, version, requires in _PROBE_WHEELS:
        _write_wheel(wheels, name, version, requires)
    return wheels


@pytest.fixture(scope="module", params=_OVERRIDE_HOMES, ids=("root-pyproject", "mcpb-pyproject", "overrides-txt"))
def resolved_under_home(request: pytest.FixtureRequest, probe_wheels: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """What an install resolves to when it runs under this home's override entries."""
    home: str = request.param
    work = tmp_path_factory.mktemp("resolve")
    uv = _uv()
    if home.endswith("overrides.txt"):
        (work / "requirements.in").write_text("probe-mineru\nprobe-albumentations\n")
        out = subprocess.run(
            [uv, "pip", "compile", "requirements.in", "--offline", "--no-index", "--find-links", str(probe_wheels),
             "--overrides", str(_REPO / home), "--python-version", "3.12"],
            capture_output=True, text=True, cwd=work, check=False,
        )
        assert out.returncode == 0, out.stderr
        return _installable(out.stdout)
    entries = tomllib.loads((_REPO / home).read_text())["tool"]["uv"]["override-dependencies"]
    (work / "pyproject.toml").write_text(
        '[project]\nname = "probe"\nversion = "0"\nrequires-python = ">=3.12"\n'
        'dependencies = ["probe-mineru", "probe-albumentations"]\n'
        f"[tool.uv]\npackage = false\noverride-dependencies = {json.dumps(entries)}\n"
    )
    for argv in (
        [uv, "lock", "--offline", "--no-index", "--find-links", str(probe_wheels)],
        [uv, "export", "--frozen", "--no-hashes"],
    ):
        out = subprocess.run(argv, capture_output=True, text=True, cwd=work, check=False)
        assert out.returncode == 0, (argv, out.stderr)
    return _installable(out.stdout)


def test_no_override_home_lets_av_into_an_install(resolved_under_home: dict[str, str]) -> None:
    """nexus-heykz: pyproject's [tool.uv] override protected only checkout runs; every user install got av and its
    colliding ffmpeg dylibs until the generation installer and the bundle carried the same exclusion."""
    assert "probe-mineru" in resolved_under_home, "the probe set did not resolve at all"
    assert "av" not in resolved_under_home, resolved_under_home


def test_every_override_home_leaves_exactly_one_opencv_dist(resolved_under_home: dict[str, str]) -> None:
    """mineru requires opencv-python and albumentations opencv-python-headless; both write site-packages/cv2/, so a
    venv with both downloads OpenCV twice and which cv2 wins depends on install order. The headless build stays
    (mineru calls no highgui function; headless needs no libGL on a Linux server)."""
    assert sorted(set(resolved_under_home) & _OPENCV_DISTS) == ["opencv-python-headless"], resolved_under_home


def test_every_override_home_bounds_pdftext_below_07(resolved_under_home: dict[str, str]) -> None:
    """GH #1533 / nexus-gqrg0: mineru declares `pdftext>=0.6.3` with no upper bound and pdftext 0.7.1 rewrote
    `PageChars` into a type with no `__iter__`, so every `import mineru` succeeds and every real parse raises
    `TypeError: 'PageChars' object is not iterable`. With 0.7.1 available, the resolve must still choose 0.6.3."""
    assert resolved_under_home["pdftext"] == "0.6.3", resolved_under_home


@pytest.fixture(scope="module")
def built_wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The wheel this checkout builds (one build for every test below)."""
    out = tmp_path_factory.mktemp("wheel")
    built = subprocess.run(
        [_uv(), "build", "--wheel", "--out-dir", str(out), str(_REPO)], capture_output=True, text=True, check=False,
    )
    assert built.returncode == 0, built.stderr
    (wheel,) = out.glob("conexus-*.whl")
    return wheel


@pytest.fixture(scope="module")
def built_wheel_requires(built_wheel: Path) -> list[Requirement]:
    """The ``Requires-Dist`` of the wheel this checkout builds."""
    with zipfile.ZipFile(built_wheel) as zf:
        (meta_name,) = [n for n in zf.namelist() if n.endswith(".dist-info/METADATA")]
        meta = email.message_from_bytes(zf.read(meta_name))
    return [Requirement(r) for r in meta.get_all("Requires-Dist") or []]


_HOOK_SCRIPTS = _REPO / "conexus" / "hooks" / "scripts"
_GUARD_SCRIPT = "routing/subagent_git_write_requires_orchestrator.py"


def _guard_files_in_pyproject() -> set[str]:
    """The hook scripts the wheel ships, relative to ``conexus/hooks/scripts``, from pyproject's force-include."""
    build = tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"]["targets"]
    prefix = "conexus/hooks/scripts"
    mapped = {k: v for k, v in build["wheel"]["force-include"].items() if k.startswith(prefix)}
    for source, target in mapped.items():
        assert target == source.replace(prefix, "nexus/_resources/hook-scripts", 1), (source, target)
    assert {i for i in build["sdist"]["include"] if i.startswith(prefix)} == set(mapped), "wheel and sdist differ"
    return {k.removeprefix(prefix).lstrip("/") for k in mapped}


def _imported_hook_scripts(start: str) -> set[str]:
    """*start* and every hook script it imports, directly or through another one, imports inside functions included."""
    by_stem = {p.stem: p.relative_to(_HOOK_SCRIPTS).as_posix() for p in _HOOK_SCRIPTS.rglob("*.py")}
    assert len(by_stem) == len(list(_HOOK_SCRIPTS.rglob("*.py"))), "two hook scripts share a name"
    found, todo = set(), [start]
    while todo:
        name = todo.pop()
        if name in found:
            continue
        found.add(name)
        for node in ast.walk(ast.parse((_HOOK_SCRIPTS / name).read_text(encoding="utf-8"))):
            parts: list[str] = []
            if isinstance(node, ast.Import):
                parts = [x for a in node.names for x in a.name.split(".")]
            elif isinstance(node, ast.ImportFrom):
                parts = [*(node.module or "").split("."), *(a.name for a in node.names)]
            todo += [by_stem[x] for x in parts if x in by_stem]
    return found


def test_the_wheel_ships_exactly_the_hook_scripts_the_codex_git_guard_imports() -> None:
    """nexus-e7rm4: a module the guard imports and the wheel lacks would turn off part of the rules without an error; one it does
    not import would leave the plugin-only release lane for nothing (scripts/plugin_channel.py)."""
    needed = _imported_hook_scripts(_GUARD_SCRIPT)
    assert len(needed) > 1, "the import walk followed nothing"
    assert _guard_files_in_pyproject() == needed


def test_the_codex_git_guard_denies_from_the_built_wheel(built_wheel: Path, tmp_path: Path) -> None:
    """nexus-e7rm4: the wheel carries the guard's scripts byte for byte, and the guard run from the unpacked wheel, with no
    checkout beside it, denies a delegated child's destructive command."""
    prefix = "nexus/_resources/hook-scripts/"
    with zipfile.ZipFile(built_wheel) as zf:
        names = zf.namelist()
        assert len(names) == len(set(names)), "a file is in the wheel twice"
        in_wheel = {n.removeprefix(prefix): zf.read(n) for n in names if n.startswith(prefix)}
        zf.extractall(tmp_path / "wheel")
    assert in_wheel == {f: (_HOOK_SCRIPTS / f).read_bytes() for f in _guard_files_in_pyproject()}
    call = json.loads((_REPO / "tests/fixtures/codex_hooks/pre_tool_use_child_bash.captured.json").read_text(encoding="utf-8"))
    call |= {"cwd": str(tmp_path), "tool_input": {"command": "git branch -D topic"}}
    program = ("import json, sys; from nexus.hooks import codex_git_guard as g; "
               "r = g.run(json.load(sys.stdin)); print(json.dumps([g.__file__, r.stdout]))")
    done = subprocess.run(
        [sys.executable, "-c", program], input=json.dumps(call), capture_output=True, text=True, encoding="utf-8",
        check=False, cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(tmp_path / "wheel")},
    )
    assert done.returncode == 0, done.stderr
    ran_from, answer = json.loads(done.stdout)
    assert Path(ran_from).is_relative_to(tmp_path / "wheel"), ran_from
    assert json.loads(answer)["hookSpecificOutput"]["permissionDecision"] == "deny", answer


def test_the_pdftext_bound_travels_in_the_built_wheels_requires_dist(built_wheel_requires: list[Requirement]) -> None:
    """GH #1533 round 2 (nexus-gqrg0): an override table is read only from the invoking project's own resolve and
    never reaches installed wheel metadata, so a fresh `uv tool install conexus[pdf]` resolves mineru's unbounded
    `pdftext>=0.6.3` fresh off PyPI. The bound must ship in the wheel itself: nexus-2k66t.4.2 made the PDF stack the
    ``pdf`` extra, so it is a ``Requires-Dist: pdftext<0.7,>=0.6.3; extra == 'pdf'`` and no core requirement names
    pdftext (or the slim install is not slim)."""
    pdftext = [r for r in built_wheel_requires if r.name == "pdftext"]
    assert pdftext, "the built wheel carries no pdftext requirement; the GH #1533 bound does not travel with it"
    for req in pdftext:
        assert req.marker is not None and req.marker.evaluate({"extra": "pdf"}), req
        assert not req.marker.evaluate({"extra": ""}), f"{req} binds the core install, not only the pdf extra"
        assert req.specifier.contains("0.6.3") and not req.specifier.contains("0.7.0"), req.specifier
        assert not req.specifier.contains("0.7.1"), req.specifier


def test_the_lock_resolves_exactly_one_opencv_dist_and_no_av() -> None:
    """The resolution itself: uv.lock is what CI, the publish job and every checkout install. ``uv export`` renders
    the install set the lock describes (an overridden-out dist stays listed with a never-true marker, which is what
    removes it), so what is installed is every pin whose marker can fire on linux, darwin or win32. Exactly one
    OpenCV dist, the headless one; PyAV stays out (nexus-usppl)."""
    exported = subprocess.run(
        [_uv(), "export", "--frozen", "--no-hashes", "--no-emit-project", "--all-extras", "--directory", str(_REPO)],
        capture_output=True, text=True, check=False,
    )
    assert exported.returncode == 0, exported.stderr
    installed = _installable(exported.stdout)
    assert sorted(set(installed) & _OPENCV_DISTS) == ["opencv-python-headless"], sorted(set(installed) & _OPENCV_DISTS)
    assert "av" not in installed
