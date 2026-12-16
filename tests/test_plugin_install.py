# SPDX-License-Identifier: AGPL-3.0-or-later
"""Installation simulation tests for the conexus plugin.

Simulates what happens when Claude Code installs the plugin from GitHub:
  1. Clone the repo (simulated with a clone of the local checkout)
  2. Set CLAUDE_PLUGIN_ROOT to the `conexus/` subdirectory of the clone
  3. Validate that all referenced files are present in that installed location

This is fundamentally different from test_plugin_structure.py, which validates
the source tree. These tests validate the INSTALLED state that a user would
actually get after running `/plugin marketplace add Hellblazer/nexus`.
"""
import json
import re
import subprocess
import shutil
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent


def _is_shallow(repo: Path) -> bool:
    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--is-shallow-repository"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"git rev-parse failed in {repo}:\n{result.stderr}"
    return result.stdout.strip() == "true"


def _clone_for_install(src: Path, dest: Path) -> str:
    """Clone ``src`` into ``dest`` without copying its object store; return the mode used.

    No explicit --local (nexus-jz9n3): git hard-links objects for a local path and
    falls back to copying when the link fails, but an EXPLICIT --local turns that
    failure fatal. With TMPDIR on another volume than the checkout (the shared
    /Volumes/SanHell TMPDIR on Sam's Mac) every link is cross-device, so --local
    failed all 24 cases at setup.

    A full source clones ``--shared`` (nexus-kyujr): inside a lab-run grant
    tmp_path_factory lives on tmpfs, where hard links to the source are impossible
    and a plain copy of the object store was 1.3 GB per xdist worker on the primary,
    charged to the grant's memory. The tests read only the working tree, so the copy
    borrows the objects through alternates instead.

    A shallow source (CI's actions/checkout) cannot be borrowed: git ignores
    --local/--shared for a shallow source and falls back to the transport, leaving
    no alternates. That clone is bounded by the source's own depth; ``--depth 1``
    over file:// pins the bound at one commit's tree whatever depth CI fetched.
    """
    if _is_shallow(src):
        mode = "shallow"
        cmd = ["git", "clone", "--depth", "1", src.resolve().as_uri(), str(dest)]
    else:
        mode = "shared"
        cmd = ["git", "clone", "--shared", str(src), str(dest)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    assert result.returncode == 0, f"git clone ({mode}) failed:\n{result.stderr}"
    if mode == "shared":
        # The pin for --shared: a plain local clone also succeeds, and silently copies
        # (or hard-links) the whole object store. Alternates are what --shared leaves.
        alternates = dest / ".git" / "objects" / "info" / "alternates"
        assert alternates.is_file(), (
            f"{alternates} is missing: the clone did not borrow the source's objects, so "
            "each xdist worker would copy the whole object store into its (tmpfs) tmp_path"
        )
    else:
        # The pin for the shallow path: the clone holds one commit, not the history.
        count = subprocess.run(
            ["git", "-C", str(dest), "rev-list", "--count", "HEAD"],
            capture_output=True,
            text=True,
        )
        assert (dest / ".git" / "shallow").is_file() and count.stdout.strip() == "1", (
            f"the clone of shallow {src} is not a one-commit shallow clone "
            f"(rev-list --count HEAD = {count.stdout.strip()!r}); it copied history "
            "into the (tmpfs) tmp_path"
        )
    return mode


def _make_repo_with_history(root: Path) -> Path:
    src = root / "src"
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    for i in range(3):
        (src / f"f{i}.txt").write_text(f"{i}\n")
        subprocess.run(["git", "-C", str(src), "add", f"f{i}.txt"], check=True)
        subprocess.run(
            ["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
             "-c", "commit.gpgsign=false", "commit", "-qm", f"c{i}"],
            check=True,
        )
    return src


def test_clone_for_install_borrows_objects_from_a_full_source(tmp_path: Path) -> None:
    src = _make_repo_with_history(tmp_path)
    assert not _is_shallow(src)
    dest = tmp_path / "dest"
    assert _clone_for_install(src, dest) == "shared"
    assert (dest / ".git" / "objects" / "info" / "alternates").is_file()
    assert (dest / "f2.txt").read_text() == "2\n"


def test_clone_for_install_takes_one_commit_from_a_shallow_source(tmp_path: Path) -> None:
    """CI's actions/checkout is shallow: --shared leaves no alternates there
    (git falls back to the transport), which failed every case at setup on
    5588beead. The shallow path must clone, and copy no history."""
    full = _make_repo_with_history(tmp_path)
    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "2", full.resolve().as_uri(), str(shallow)],
        check=True,
    )
    assert _is_shallow(shallow)
    # The failure this replaces: --shared from a shallow source leaves no alternates.
    probe = tmp_path / "probe"
    subprocess.run(["git", "clone", "-q", "--shared", str(shallow), str(probe)], check=True)
    assert not (probe / ".git" / "objects" / "info" / "alternates").exists()

    dest = tmp_path / "dest"
    assert _clone_for_install(shallow, dest) == "shallow"
    assert (dest / "f2.txt").read_text() == "2\n"


@pytest.fixture(scope="module")
def installed_plugin(tmp_path_factory) -> Path:
    """
    Simulate a Claude Code plugin installation by cloning the repo locally.

    Claude Code does:
      git clone <github-url> ~/.claude/plugins/cache/<org>/<repo>/<version>/
      CLAUDE_PLUGIN_ROOT = <install_path>/<source>   # source from marketplace.json

    We replicate this with a clone of the local checkout, so no network is needed.
    Returns the path that would be CLAUDE_PLUGIN_ROOT.
    """
    clone_root = tmp_path_factory.mktemp("plugin-install")
    # A clone simulates a real install: only committed, tracked files arrive.
    # How it avoids copying the object store, on a full or a shallow source:
    # _clone_for_install.
    _clone_for_install(REPO_ROOT, clone_root)

    # Read source dir from marketplace.json (same as Claude Code does).
    # nexus-mkj6u: source is now the git-subdir object form with tag
    # pinning. The `path` field is what we used to read off the
    # bare relative-path string (e.g. "./conexus" -> "conexus").
    marketplace = json.loads(
        (REPO_ROOT / ".claude-plugin" / "marketplace.json").read_text()
    )
    source_field = marketplace["plugins"][0]["source"]
    if isinstance(source_field, dict):
        source = source_field.get("path", "")
    else:
        source = source_field.lstrip("./")  # legacy relative-path form

    plugin_root = clone_root / source
    assert plugin_root.is_dir(), (
        f"CLAUDE_PLUGIN_ROOT would be {plugin_root} but it does not exist in the clone. "
        f"Check marketplace.json source field: {marketplace['plugins'][0]['source']!r}"
    )
    return plugin_root


# ── Required files and dirs must exist in installed clone ─────────────────────


REQUIRED_FILES = [
    "registry.yaml",
    "README.md",
    "CHANGELOG.md",
    "hooks/hooks.json",
    "resources/agent-shared/RELAY_TEMPLATE.md",
    "resources/agent-shared/CONTEXT_PROTOCOL.md",
    "resources/agent-shared/ERROR_HANDLING.md",
    "resources/agent-shared/MAINTENANCE.md",
    "resources/agent-shared/README.md",
    "resources/rdr/TEMPLATE.md",
    "resources/rdr/post-mortem/TEMPLATE.md",
    "resources/rdr/README-TEMPLATE.md",
]

REQUIRED_DIRS = [
    "agents",
    "resources/agent-shared",
    "skills",
    "commands",
    "hooks/scripts",
    "resources/rdr",
]


def test_required_files_and_dirs_present_after_install(installed_plugin: Path) -> None:
    """Every required plugin file and directory must be present, and non-empty,
    in a git-cloned install."""
    offenders: list[str] = []
    for rel_path in REQUIRED_FILES:
        full = installed_plugin / rel_path
        if not full.exists():
            offenders.append(
                f"CLAUDE_PLUGIN_ROOT/{rel_path} is MISSING from a cloned install "
                "(check it is committed to git and not in .gitignore)"
            )
        elif full.stat().st_size == 0:
            offenders.append(f"CLAUDE_PLUGIN_ROOT/{rel_path} is empty in the cloned install")
    for rel_dir in REQUIRED_DIRS:
        full = installed_plugin / rel_dir
        if not full.is_dir():
            offenders.append(f"CLAUDE_PLUGIN_ROOT/{rel_dir}/ is MISSING from a cloned install")
        elif not any(full.iterdir()):
            offenders.append(f"CLAUDE_PLUGIN_ROOT/{rel_dir}/ is empty in the cloned install")
    assert not offenders, "\n".join(offenders)


# ── $CLAUDE_PLUGIN_ROOT refs resolve in installed clone ───────────────────────


def _nested_plugin_root(src_file: Path, top: Path) -> Path:
    """The case-local plugin directory at or above ``src_file``: a directory
    directly inside an eval case (``top/evals/<case>/<dir>``) that the case's
    ``case.yaml`` loads by name in ``plugins``. A ref inside it means that
    plugin's root. These plugins carry no manifest: claude.ai refuses a plugin
    with a nested ``.claude-plugin/plugin.json`` (GH #1708), and Claude Code
    names a manifest-less plugin after its directory. ``top`` is the fallback."""
    for parent in src_file.parents:
        if parent == top:
            break
        rel = parent.relative_to(top).parts
        if len(rel) == 3 and rel[0] == "evals":
            case_yaml = parent.parent / "case.yaml"
            if case_yaml.is_file():
                plugins = (yaml.safe_load(case_yaml.read_text(encoding="utf-8")) or {}).get("plugins") or []
                if parent.name in plugins:
                    return parent
    return top


def _collect_all_plugin_root_refs(plugin_root: Path) -> list[tuple[str, str, Path]]:
    """Scan every file in the installed plugin for $CLAUDE_PLUGIN_ROOT/... refs,
    each with the root it resolves against (the nearest enclosing nested plugin)."""
    results = []
    for src_file in sorted(plugin_root.rglob("*")):
        if not src_file.is_file():
            continue
        try:
            text = src_file.read_text()
        except UnicodeDecodeError:
            continue
        label = str(src_file.relative_to(plugin_root))
        root = _nested_plugin_root(src_file, plugin_root)
        for match in re.finditer(r"\$\{?CLAUDE_PLUGIN_ROOT\}?/([^\s'\"`)}\]\\]+)", text):
            results.append((label, match.group(1), root))
    return results


def test_all_plugin_root_refs_resolve_after_install(installed_plugin: Path) -> None:
    """Every $CLAUDE_PLUGIN_ROOT/... reference in the installed plugin must resolve."""
    refs = _collect_all_plugin_root_refs(installed_plugin)
    assert refs, "No $CLAUDE_PLUGIN_ROOT references found — something is wrong"
    assert any(r[2] != installed_plugin for r in refs), (
        "no $CLAUDE_PLUGIN_ROOT ref resolved against a nested eval plugin root"
    )
    missing = []
    for source, rel_path, ref_root in refs:
        full = ref_root / rel_path
        if not full.exists():
            missing.append(f"  {source}: $CLAUDE_PLUGIN_ROOT/{rel_path}")
    assert not missing, (
        f"{len(missing)} $CLAUDE_PLUGIN_ROOT reference(s) would be broken after install:\n"
        + "\n".join(missing)
    )


# ── Relative markdown links resolve in installed clone ────────────────────────


def test_all_shared_relative_links_resolve_after_install(installed_plugin: Path) -> None:
    """Every markdown link to agent-shared/ must resolve from its location in the clone.

    The pattern once said ``_shared/``, the directory's pre-nexus-cnzei.4 name,
    which no link carries any more, so the walk examined nothing and passed.
    The floor makes that state a failure.
    """
    missing = []
    examined = 0
    for md_file in sorted(installed_plugin.rglob("*.md")):
        if "agent-shared" in md_file.parts:
            continue
        text = md_file.read_text()
        for match in re.finditer(r"\[([^\]]*)\]\(([^)]*agent-shared/[^)]*)\)", text):
            examined += 1
            raw_path = match.group(2).split("#")[0]
            root = "${CLAUDE_PLUGIN_ROOT}/"  # nexus-egv6q: agents and commands link by the plugin root
            base = installed_plugin if raw_path.startswith(root) else md_file.parent
            resolved = (base / raw_path.removeprefix(root)).resolve()
            if not resolved.exists():
                label = str(md_file.relative_to(installed_plugin))
                missing.append(f"  {label}: [{raw_path!r}] → {resolved}")
    assert examined >= 40, f"only {examined} agent-shared links examined in the installed clone"
    assert not missing, (
        f"{len(missing)} relative agent-shared/ link(s) would be broken after install:\n"
        + "\n".join(missing)
    )


# ── All agent files present in installed clone ────────────────────────────────


def test_all_agent_files_present_after_install(installed_plugin: Path) -> None:
    """Every agent .md file from the source tree must be present after install."""
    source_agents = {p.name for p in (REPO_ROOT / "conexus" / "agents").glob("*.md")}
    installed_agents = {
        p.name for p in (installed_plugin / "agents").glob("*.md")
    }
    missing = source_agents - installed_agents
    assert not missing, (
        f"Agent files missing from cloned install: {missing}\n"
        f"Check these are committed to git."
    )


# ── All skill SKILL.md files present in installed clone ───────────────────────


def test_all_skill_files_present_after_install(installed_plugin: Path) -> None:
    """Every skills/<name>/SKILL.md from the source tree must survive the install."""
    source_skills = {p.parent.name for p in (REPO_ROOT / "conexus" / "skills").glob("*/SKILL.md")}
    installed_skills = {
        p.parent.name for p in (installed_plugin / "skills").glob("*/SKILL.md")
    }
    missing = source_skills - installed_skills
    assert not missing, (
        f"Skill SKILL.md files missing from cloned install: {missing}\n"
        f"Check these are committed to git."
    )


# ── All command files present in installed clone ──────────────────────────────


def test_all_command_files_present_after_install(installed_plugin: Path) -> None:
    """Every commands/*.md from the source tree must survive the install."""
    source_cmds = {p.name for p in (REPO_ROOT / "conexus" / "commands").glob("*.md")}
    installed_cmds = {p.name for p in (installed_plugin / "commands").glob("*.md")}
    missing = source_cmds - installed_cmds
    assert not missing, (
        f"Command files missing from cloned install: {missing}\n"
        f"Check these are committed to git."
    )


# ── Hook scripts present in installed clone ───────────────────────────────────


def test_all_hook_scripts_present_after_install(installed_plugin: Path) -> None:
    """Every hook script from the source tree must survive the install."""
    source_scripts = {
        p.name for p in (REPO_ROOT / "conexus" / "hooks" / "scripts").iterdir()
        if p.is_file()
    }
    installed_scripts = {
        p.name for p in (installed_plugin / "hooks" / "scripts").iterdir()
        if p.is_file()
    }
    missing = source_scripts - installed_scripts
    assert not missing, (
        f"Hook scripts missing from cloned install: {missing}\n"
        f"Check these are committed to git."
    )
