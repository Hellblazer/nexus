# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The shim writer: nexus-owned regular files, derived not hardcoded.

nexus-utpuw.4 (P1c). Writes ``<bin>/<command>`` for every console script the
installed distribution declares, plus an explicit dependency list, using the
body ``.1`` fixed. These are the files a PATH lookup finds, so they are what
binds a spawn to a generation.

WHY THE SET IS DERIVED. Audit finding F1: a hardcoded five-name allowlist
omitted ``nx-session-end-launcher``, the project's FOURTH console script, which
``conexus/hooks/hooks.json`` invokes by bare PATH name with no fallback — every
SessionEnd flush would have died silently after migration. It works today only
because uv links all of a project's own entry points, so the omission would not
have surfaced until the layout moved. The rule is therefore
``entry_points ∪ {mineru, mineru-api}``, and
``test_a_new_entry_point_is_shimmed_with_no_code_change`` is what keeps it a
rule rather than a longer list.

WHY THE DEPENDENCY LIST IS SEPARATE AND STILL EXPLICIT. uv does not link a
DEPENDENCY's entry points, which is the entire reason the old
``reinstall-tool.sh`` symlinked mineru by hand. But ``<gen>/bin`` also holds
``python``, ``pip`` and ``activate``, so this stays an exclusion discipline —
never a glob over that directory.

ENTRY POINTS ARE THIRD-PARTY DATA. They come from whatever wheels the
distribution depends on, so a name reaching the shim body is not ours. The
allowlist ``.1`` enforces is what stands between a malicious or careless
console-script name and a file written into the operator's PATH — see
nexus-xk7g2, where a denylist admitted ``nx$(touch${IFS}PWNED)``. A name that
fails it is SKIPPED WITH A WARNING, never silently dropped.
"""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from nexus._install import shims_core
from tests._platform import SHELL_HALVES_POSIX_ONLY, scrubbed_env

_REPO = Path(__file__).resolve().parents[2]
_SHIMS = _REPO / "src" / "nexus" / "_install" / "shims.sh"


def _sh(snippet: str, tools: Path, bin_dir: Path, extra_env: dict | None = None):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tools.parent / "home"),
        "NX_TOOLS_DIR": str(tools),
        "NX_BIN_DIR": str(bin_dir),
    }
    env.update(extra_env or {})
    return subprocess.run(
        ["bash", "-c", f'. "{_SHIMS}"; {snippet}'],
        capture_output=True, text=True, env=scrubbed_env(**env),
    )


def _make_gen(tools: Path, name: str, *, entry_points: list[str], bin_extras: list[str] = ()):
    """A generation whose own python answers the entry-point query.

    Stubbing ``<gen>/bin/python`` is the seam: the writer asks the generation
    what it declares, so a test can change the answer without touching code —
    which is exactly what F1's regression case needs.
    """
    gen = tools / f"gen-{name}"
    (gen / "bin").mkdir(parents=True)
    (gen / "nexus-install.json").write_text("{}")

    # The names are DATA, read from a file -- never interpolated into the stub's
    # source. Interpolating them made the stub itself evaluate `$(touch ...)`
    # when it ran, so the payload fired in the harness and the writer only ever
    # received the harmless prefix: the hostile-name cases passed for the wrong
    # reason, and left a marker file in the repo root. Same defect as the
    # rendered-shim injection test, one layer up, and caught the same way --
    # by a marker appearing somewhere it should not.
    names_file = gen / "declared-entry-points.txt"
    names_file.write_text("".join(f"{ep}\n" for ep in entry_points))
    python = gen / "bin" / "python"
    python.write_text(f'#!/bin/sh\ncat "{names_file}"\n')
    python.chmod(python.stat().st_mode | stat.S_IXUSR)

    # Everything the writer might find in bin/, including things it must not shim.
    for name_ in [*entry_points, *bin_extras, "pip", "activate"]:
        target = gen / "bin" / name_
        if target.exists():
            continue
        # Echoes its arguments so the end-to-end test proves the shim forwards
        # "$@" rather than merely reaching the right binary.
        target.write_text(f'#!/bin/sh\necho "ran-{name_} $*"\n')
        target.chmod(target.stat().st_mode | stat.S_IXUSR)
    return gen


@pytest.fixture
def env(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    return tools, bin_dir


_PROJECT_SCRIPTS = ["nx", "nx-mcp", "nx-mcp-catalog", "nx-session-end-launcher"]


def test_shim_writer_is_present() -> None:
    assert _SHIMS.is_file(), f"{_SHIMS} is missing"


# --------------------------------------------------------------------------
# the derived set
# --------------------------------------------------------------------------

@SHELL_HALVES_POSIX_ONLY
def test_every_declared_console_script_is_shimmed(env) -> None:
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=_PROJECT_SCRIPTS)

    result = _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    assert result.returncode == 0, result.stderr
    for name in _PROJECT_SCRIPTS:
        assert (bin_dir / name).is_file(), f"{name} was not shimmed"


@SHELL_HALVES_POSIX_ONLY
def test_nx_session_end_launcher_is_not_forgotten(env) -> None:
    """The F1 case by name. hooks.json invokes it by bare PATH name with no
    fallback, so omitting it kills every SessionEnd flush -- silently."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=_PROJECT_SCRIPTS)
    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)
    assert (bin_dir / "nx-session-end-launcher").is_file()


@SHELL_HALVES_POSIX_ONLY
def test_a_new_entry_point_is_shimmed_with_no_code_change(env) -> None:
    """THE test that keeps this a rule instead of a list. A fifth console
    script appears in the distribution and must be shimmed without anyone
    editing the writer."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=[*_PROJECT_SCRIPTS, "nx-brand-new-verb"])

    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    assert (bin_dir / "nx-brand-new-verb").is_file(), (
        "the shim set must be derived from the distribution's entry points, not "
        "from a hardcoded list that a fifth script would silently fall off"
    )


@SHELL_HALVES_POSIX_ONLY
def test_dependency_scripts_are_shimmed_although_uv_would_not_link_them(env) -> None:
    """mineru is a default dependency, and uv links only the project's OWN
    entry points -- which is why reinstall-tool.sh symlinked these by hand.
    Dropping them regresses `nx mineru start` through its PATH fallback."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=_PROJECT_SCRIPTS,
                    bin_extras=["mineru", "mineru-api"])

    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    assert (bin_dir / "mineru").is_file()
    assert (bin_dir / "mineru-api").is_file()


@SHELL_HALVES_POSIX_ONLY
@pytest.mark.parametrize("never", ["python", "pip", "activate"])
def test_the_venvs_own_machinery_is_never_shimmed(never: str, env) -> None:
    """An exclusion discipline, not a glob over <gen>/bin."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=_PROJECT_SCRIPTS)
    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)
    assert not (bin_dir / never).exists(), f"{never} must never be shimmed"


@SHELL_HALVES_POSIX_ONLY
def test_a_declared_script_missing_from_bin_is_skipped_quietly(env) -> None:
    """Declared but not built (a partial install, an optional extra). No shim,
    and no error -- a shim pointing at nothing would fail at exec with a
    message about the target rather than about the install."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=[*_PROJECT_SCRIPTS, "nx-declared-not-built"])
    (gen / "bin" / "nx-declared-not-built").unlink()

    result = _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    assert result.returncode == 0, result.stderr
    assert not (bin_dir / "nx-declared-not-built").exists()
    assert (bin_dir / "nx").is_file(), "one missing target must not abort the rest"


# --------------------------------------------------------------------------
# entry points are third-party data
# --------------------------------------------------------------------------

@SHELL_HALVES_POSIX_ONLY
@pytest.mark.parametrize("hostile", [
    "nx$(touch${IFS}PWNED)",
    "nx`id`",
    'nx";id;"',
    "nx;id",
    "-nx",
    "../escape",
])
def test_a_hostile_entry_point_name_is_refused_not_written(hostile: str, env) -> None:
    """TRIPWIRE. These names arrive from third-party wheels, and the shim body
    interpolates them into a shell script written onto the operator's PATH.
    nexus-xk7g2 is the reproduction: a denylist admitted the first of these."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=["nx", hostile])

    result = _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    assert (bin_dir / "nx").is_file(), "a bad sibling must not abort the good ones"
    written = sorted(p.name for p in bin_dir.iterdir())
    assert written == ["nx"], f"a refused name still produced a file: {written}"
    # The payload's own effect, checked where it would actually land: the shim
    # writer's working directory, not just the bin dir.
    assert not (bin_dir / "PWNED").exists()
    assert not (tools.parent / "PWNED").exists()
    assert not (Path.cwd() / "PWNED").exists()


@SHELL_HALVES_POSIX_ONLY
def test_a_refused_name_is_warned_about_not_silently_dropped(env) -> None:
    """Silence here means an operator whose tool vanished has nothing to read."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=["nx", "bad name"])

    result = _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    assert "bad name" in result.stderr, (
        f"a skipped entry point must say so: {result.stderr.strip()}"
    )


# --------------------------------------------------------------------------
# what a shim IS
# --------------------------------------------------------------------------

@SHELL_HALVES_POSIX_ONLY
def test_shim_body_is_exactly_the_contract_template(env) -> None:
    """The body is fixed by .1. If the writer composes its own, the twins test
    keeps passing while the files on disk say something else -- and
    readlink-before-exec is the whole design."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=["nx"])
    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    expected = _sh('nx_render_shim nx', tools, bin_dir).stdout
    assert (bin_dir / "nx").read_text().rstrip("\n") == expected.rstrip("\n")


@SHELL_HALVES_POSIX_ONLY
def test_shims_are_regular_files_not_symlinks(env) -> None:
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=["nx"])
    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    shim = bin_dir / "nx"
    assert shim.is_file() and not shim.is_symlink()
    assert os.access(shim, os.X_OK), "a shim that is not executable is not on PATH in any useful sense"


@SHELL_HALVES_POSIX_ONLY
def test_an_existing_uv_owned_symlink_becomes_a_regular_file(env) -> None:
    """Migration (.7) replaces uv's symlinks at these exact names. The old
    entry must be gone, not followed."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=["nx"])
    legacy_target = tools.parent / "legacy-nx"
    legacy_target.write_text("#!/bin/sh\necho legacy\n")
    (bin_dir / "nx").symlink_to(legacy_target)

    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    assert not (bin_dir / "nx").is_symlink()
    assert (bin_dir / "nx").is_file()
    assert legacy_target.read_text() == "#!/bin/sh\necho legacy\n", (
        "the write must replace the link, never follow it into the old target"
    )


@SHELL_HALVES_POSIX_ONLY
def test_writing_twice_is_idempotent(env) -> None:
    """Re-running the installer must repair a reverted shim without churning
    the ones that were already right."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=_PROJECT_SCRIPTS)

    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)
    first = {p.name: p.read_text() for p in bin_dir.iterdir()}
    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)
    second = {p.name: p.read_text() for p in bin_dir.iterdir()}

    assert first == second


@SHELL_HALVES_POSIX_ONLY
def test_no_temporary_files_are_left_behind(env) -> None:
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=_PROJECT_SCRIPTS)
    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)
    leftovers = [p.name for p in bin_dir.iterdir() if p.name.startswith(".")]
    assert leftovers == [], f"temporary files left behind: {leftovers}"


@SHELL_HALVES_POSIX_ONLY
def test_a_written_shim_actually_runs(env) -> None:
    """The artefact, end to end: shim on PATH -> current -> generation binary."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=["nx"])
    (tools / "current").symlink_to(gen)
    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    result = subprocess.run([str(bin_dir / "nx"), "doctor"], capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ran-nx doctor"


@SHELL_HALVES_POSIX_ONLY
def test_shims_survive_a_flip_and_follow_it(env) -> None:
    """Shims are written once and are not rewritten by a flip: they resolve
    `current` at spawn, which is the property the whole epic is built on."""
    tools, bin_dir = env
    gen_a = _make_gen(tools, "A", entry_points=["nx"])
    gen_b = _make_gen(tools, "B", entry_points=["nx"])
    (gen_b / "bin" / "nx").write_text("#!/bin/sh\necho ran-from-B\n")
    (gen_b / "bin" / "nx").chmod(0o755)

    (tools / "current").symlink_to(gen_a)
    _sh(f'nx_write_shims "{gen_a}"', tools, bin_dir)
    before = subprocess.run([str(bin_dir / "nx")], capture_output=True, text=True).stdout.strip()

    tmp = tools / ".current.tmp"
    tmp.symlink_to(gen_b)
    os.replace(tmp, tools / "current")

    after = subprocess.run([str(bin_dir / "nx")], capture_output=True, text=True).stdout.strip()

    assert before == "ran-nx"
    assert after == "ran-from-B", "the shim must follow the pointer without being rewritten"


@SHELL_HALVES_POSIX_ONLY
def test_a_metadata_lookup_failure_refuses_the_whole_shim_set(env) -> None:
    """RG-A finding. The lookup used to swallow every exception and exit 0, so a
    distribution-name mismatch printed nothing and the run reported success --
    every one of the project's OWN console scripts silently unshimmed while the
    dependency scripts still appeared. Strictly worse than the hardcoded list
    (F1) this rule replaced, because a list at least fails visibly."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=["nx"], bin_extras=["mineru"])
    # A python that cannot answer -- the shape of a dist-name mismatch.
    python = gen / "bin" / "python"
    python.write_text("#!/bin/sh\necho 'NX_LOOKUP_FAILED simulated' >&2\nexit 3\n")
    python.chmod(0o755)

    result = _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    assert result.returncode != 0, "a lookup that could not run must not report success"
    assert "could not read console scripts" in result.stderr
    assert list(bin_dir.iterdir()) == [], (
        "no partial shim set: writing mineru while nx vanishes is the failure "
        "mode that would send someone hunting the wrong thing"
    )


@SHELL_HALVES_POSIX_ONLY
def test_a_shim_uv_symlinked_over_is_repaired_by_rewriting(env) -> None:
    """nexus-utpuw.7's accepted risk, and the ONLY one of its three named
    mitigations that is supposed to work inside this arc rather than in a later
    bead (.11, .15). Between migration and reap uv still holds a valid receipt,
    so a stray `uv tool upgrade conexus` re-symlinks ~/.local/bin/nx over our
    shim and live sessions start resolving through uv's tree again.

    The mitigation is that shim writes are idempotent: re-running the writer
    repairs it. test_an_existing_uv_owned_symlink_becomes_a_regular_file already
    covers the replacement itself; what was missing is the property that makes
    the repair WORTH anything -- that the repaired shim still resolves through
    the current pointer instead of baking a generation path. A repair that
    silently pinned every reclaimed name to one tree would satisfy the older
    test and break the next flip.

    Both assertions were watched failing: mutating the writer's atomic
    `mv -f` to a write-through redirect (which follows uv's symlink instead of
    replacing it) turns this test and its sibling red."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=_PROJECT_SCRIPTS)
    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    # uv takes the name back the way uv actually does it: a symlink into its
    # own tree, replacing our regular-file shim.
    uv_tree = tools.parent / "uvtools" / "conexus" / "bin"
    uv_tree.mkdir(parents=True)
    (uv_tree / "nx").write_text("#!/bin/sh\necho uv\n")
    shim = bin_dir / "nx"
    shim.unlink()
    shim.symlink_to(uv_tree / "nx")
    assert shim.is_symlink(), "fixture failed to reproduce uv's takeover"

    result = _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    assert result.returncode == 0, result.stderr
    assert not shim.is_symlink(), (
        "re-running the writer left uv's symlink in place; the accepted risk of "
        "nexus-utpuw.7 has no working mitigation"
    )
    body = shim.read_text()
    assert f"{tools}/current" in body, (
        "the repaired shim does not resolve through the current pointer"
    )
    # Contract #2, readlink-before-exec: the shim must bake the POINTER, never a
    # generation path. A repair that wrote the generation in directly would look
    # correct here and pin every repaired name to one tree across the next flip.
    assert str(gen) not in body, (
        "the repaired shim baked a generation path instead of the current pointer"
    )


# ── pruning a shim the new generation no longer owns (nexus-3z8vb) ────────


@SHELL_HALVES_POSIX_ONLY
def test_a_shim_for_a_departed_console_script_is_pruned(env) -> None:
    """The real nexus-3z8vb failure, reproduced end to end.

    Generation A ships nx-hook; B (the released 7.54.0, cut while that
    console script was deferred) does not. Writing B's shims must remove the
    shim A left, because it resolves `current` and then execs a path that is
    gone.
    """
    tools, bin_dir = env
    gen_a = _make_gen(tools, "A", entry_points=["nx", "nx-hook"])
    gen_b = _make_gen(tools, "B", entry_points=["nx"])
    (tools / "current").symlink_to(gen_a)

    _sh(f'nx_write_shims "{gen_a}"', tools, bin_dir)
    assert (bin_dir / "nx-hook").is_file(), "precondition: A must shim nx-hook"
    # The bug is invisible to a presence probe, so assert the pre-state the
    # way the operator's tooling would see it -- it looks healthy here.
    assert os.access(bin_dir / "nx-hook", os.X_OK)

    tmp = tools / ".current.tmp"
    tmp.symlink_to(gen_b)
    os.replace(tmp, tools / "current")
    res = _sh(f'nx_write_shims "{gen_b}"', tools, bin_dir)

    assert res.returncode == 0, res.stderr
    assert not (bin_dir / "nx-hook").exists(), (
        "a shim whose program this generation does not ship must be removed, "
        "not left to fail at exec"
    )
    assert (bin_dir / "nx").is_file(), "the surviving script keeps its shim"
    assert "nx-hook" in res.stderr, "the operator is told which shim went"


@SHELL_HALVES_POSIX_ONLY
def test_pruning_never_touches_a_file_nexus_did_not_write(env) -> None:
    """The bin dir holds tools nexus does not own. Identification is by
    CONTENT, not by 'any name we did not just write' -- the same exclusion
    discipline F1/nexus-xk7g2 forced on the writer."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=["nx"])
    (tools / "current").symlink_to(gen)

    foreign = bin_dir / "some-other-tool"
    foreign.write_text("#!/bin/sh\necho not-ours\n")
    foreign.chmod(0o755)

    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    assert foreign.is_file(), "a foreign binary must survive the prune"
    assert foreign.read_text() == "#!/bin/sh\necho not-ours\n"


@SHELL_HALVES_POSIX_ONLY
def test_pruning_leaves_another_installs_shims_alone(env, tmp_path) -> None:
    """Two nexus roots can share one bin dir. A shim is pruned only when it
    names OUR pointer, so the other install's shims are not collateral."""
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=["nx"])
    (tools / "current").symlink_to(gen)

    other_tools = tmp_path / "other-tools"
    other_gen = _make_gen(other_tools, "X", entry_points=["nx", "other-cmd"])
    (other_tools / "current").symlink_to(other_gen)
    _sh(f'nx_write_shims "{other_gen}"', other_tools, bin_dir)
    assert (bin_dir / "other-cmd").is_file()

    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    assert (bin_dir / "other-cmd").is_file(), (
        "our prune must not remove a shim belonging to a different nexus root"
    )


@SHELL_HALVES_POSIX_ONLY
def test_pruning_is_idempotent(env) -> None:
    """A second run finds nothing to prune and still succeeds quietly."""
    tools, bin_dir = env
    gen_a = _make_gen(tools, "A", entry_points=["nx", "nx-hook"])
    gen_b = _make_gen(tools, "B", entry_points=["nx"])
    (tools / "current").symlink_to(gen_a)
    _sh(f'nx_write_shims "{gen_a}"', tools, bin_dir)

    tmp = tools / ".current.tmp"
    tmp.symlink_to(gen_b)
    os.replace(tmp, tools / "current")
    _sh(f'nx_write_shims "{gen_b}"', tools, bin_dir)
    second = _sh(f'nx_write_shims "{gen_b}"', tools, bin_dir)

    assert second.returncode == 0, second.stderr
    assert "removed stale shim" not in second.stderr


@SHELL_HALVES_POSIX_ONLY
def test_prune_uses_the_owned_set_not_merely_what_exists_in_bin(env) -> None:
    """The prune must ask "did we write this?", not "is there a file of that
    name in the generation".

    Those diverge for any name excluded by NX_NEVER_SHIM or refused by the
    layout allowlist: the generation's bin legitimately holds `uv`, so a
    file-exists test keeps a nexus-authored shim at that name forever, while
    the writer never writes one. install_layout.owned_shim_names is the
    authority -- (declared | DEPENDENCY_SCRIPTS) - NEVER_SHIM, restricted to
    what exists -- and the shell prune has to agree with it or the twins
    drift. nx doctor walks only the owned set, so nothing else would catch a
    shim stranded this way.

    Reachable today only by planting the shim, which is what this does; it
    becomes reachable for real the first time a name moves into NEVER_SHIM.
    """
    tools, bin_dir = env
    gen = _make_gen(tools, "A", entry_points=["nx"], bin_extras=["uv"])
    (tools / "current").symlink_to(gen)
    _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    # A nexus-authored shim at a NEVER_SHIM name, carrying our marker and our
    # pointer -- indistinguishable from one an older release wrote.
    planted = bin_dir / "uv"
    planted.write_text(
        "#!/bin/sh\n"
        "# Generated by nexus. Rewritten on every install; edits are lost.\n"
        f'NX_GEN="$(readlink "{tools}/current")"\n'
        'exec "$NX_GEN/bin/uv" "$@"\n'
    )
    planted.chmod(0o755)
    assert (gen / "bin" / "uv").exists(), "precondition: the generation does ship a uv"

    res = _sh(f'nx_write_shims "{gen}"', tools, bin_dir)

    assert res.returncode == 0, res.stderr
    assert not planted.exists(), (
        "a nexus shim at a name the writer never writes is stale and must be "
        "pruned, even though the generation has a file of that name"
    )
    assert (bin_dir / "nx").is_file(), "the genuinely owned shim survives"


@SHELL_HALVES_POSIX_ONLY
def test_an_unremovable_stale_shim_does_not_fail_the_whole_install(env, monkeypatch) -> None:
    """The write phase has already succeeded and `current` may already point
    at this generation, so one unremovable file must not turn into a failed
    `nx self install` (self_cmd's _sh raises on a non-zero return).

    THE INJECTION MECHANISM HAD TO BE PORTED, not just the assertion. This test
    used to shadow `rm` on PATH, which isolated the prune exactly, because the
    prune was the only thing that ran `rm`. The deleter is now
    `shims_core._prune` calling `Path.unlink`, so a shadowed `rm` injects
    nothing and the file is removed -- the test would have gone on passing for
    the removal message while asserting nothing about the branch it names.

    Sealing the bin dir is still the wrong injection for the same reason as
    before: it breaks the WRITE phase too. There is no portable way to make one
    file unremovable as a non-root user (macOS `chflags uchg` has no Linux
    equivalent short of CAP_LINUX_IMMUTABLE), so the failure is injected where
    the deletion now lives, at the same isolation the shadowed `rm` gave.
    """
    tools, bin_dir = env
    gen_a = _make_gen(tools, "A", entry_points=["nx", "nx-hook"])
    gen_b = _make_gen(tools, "B", entry_points=["nx"])
    (tools / "current").symlink_to(gen_a)
    _sh(f'nx_write_shims "{gen_a}"', tools, bin_dir)
    assert (bin_dir / "nx-hook").is_file(), "precondition: A shims nx-hook"

    tmp = tools / ".current.tmp"
    tmp.symlink_to(gen_b)
    os.replace(tmp, tools / "current")

    real_unlink = Path.unlink

    def refuse(self, *args, **kwargs):
        if self.name == "nx-hook":
            raise OSError(1, "Operation not permitted")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse)

    diagnostics = shims_core.write_shims(gen_b, bin_dir)

    assert any("could not remove stale shim" in line for line in diagnostics), (
        f"the operator is told: {diagnostics}"
    )
    assert (bin_dir / "nx-hook").exists(), "it really was not removed"
    assert (bin_dir / "nx").is_file(), "the write phase still completed"


@SHELL_HALVES_POSIX_ONLY
def test_the_unremovable_branch_is_reached_through_the_shell_too(env) -> None:
    """The companion to the above: the SHELL path returns 0 when the prune
    reports something, so `nx self install` survives it. Injecting the failure
    itself cannot cross the subprocess boundary, so this pins the half that
    can -- a prune that produced a diagnostic still exits 0.
    """
    tools, bin_dir = env
    gen_a = _make_gen(tools, "A", entry_points=["nx", "nx-hook"])
    gen_b = _make_gen(tools, "B", entry_points=["nx"])
    (tools / "current").symlink_to(gen_a)
    _sh(f'nx_write_shims "{gen_a}"', tools, bin_dir)

    tmp = tools / ".current.tmp"
    tmp.symlink_to(gen_b)
    os.replace(tmp, tools / "current")

    res = _sh(f'nx_write_shims "{gen_b}"', tools, bin_dir)

    assert res.returncode == 0, f"rc={res.returncode} stderr={res.stderr}"
    assert "removed stale shim" in res.stderr, "the operator is told"
    assert res.stdout == "", (
        "the dispatch's stdout is reserved for results; a diagnostic there is "
        f"how a caller ends up installing into it: {res.stdout!r}"
    )
