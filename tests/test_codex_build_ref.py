# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-hxa24; scripts/build_codex_plugins.py ref verification
# class: U
"""The marketplace the build emits must name a ref that holds the Codex packages."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_codex_plugins as builder  # noqa: E402

PLUGINS = {"conexus": "conexus", "sn": "sn", "conexus-prose-edit": "prose-edit"}
URL = "https://example.invalid/nexus.git"


def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=env).stdout


def _fixture(repo: Path, version: str = "1.0.0") -> None:
    """A minimal client tree: three plugin sources plus the Claude marketplace."""
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")

    def put(rel: str, text: str) -> None:
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    put("pyproject.toml", f'[project]\nname = "x"\nversion = "{version}"\n')
    put(".claude-plugin/marketplace.json", json.dumps({
        "name": "nexus-plugins", "owner": {"name": "o"},
        "plugins": [{"name": name, "version": version,
                     "source": {"source": "git-subdir", "url": URL, "path": path, "ref": "v" + version}}
                    for name, path in PLUGINS.items()],
    }))
    put("sn/.mcp.json", (ROOT / "sn/.mcp.json").read_text(encoding="utf-8"))
    put("conexus/skills/hello/SKILL.md", "---\nname: hello\ndescription: Say hello.\n---\nHello.\n")
    put("conexus/launch/_stdio_loop.py", "")
    scripts = ROOT / "conexus/hooks/scripts"  # the Codex package carries the Git guard's scripts, so the client tree has them
    for rel in builder.guard_script_files(scripts):
        put(f"conexus/hooks/scripts/{rel}", (scripts / rel).read_text(encoding="utf-8"))
    put("prose-edit/skills/edit/SKILL.md", "---\nname: edit\ndescription: Edit.\n---\nEdit.\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "client tree")


def _build(repo: Path, out: Path, **kwargs: object) -> None:
    builder.build(out, root=repo, **kwargs)


def test_an_existing_tag_without_the_codex_tree_is_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _fixture(repo)
    _git(repo, "tag", "v1.0.0")
    with pytest.raises(ValueError, match=r"v1\.0\.0.*codex/conexus/plugin\.json.*bump the version"):
        _build(repo, tmp_path / "out")
    assert not (tmp_path / "out/.agents").exists()


def test_a_tag_missing_only_one_package_names_that_package(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _fixture(repo)
    _build(repo, repo)  # a rendered tree, then drop one package before tagging
    (repo / "codex/sn/plugin.json").unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "render")
    _git(repo, "tag", "v1.0.0")
    with pytest.raises(ValueError) as refused:
        _build(repo, tmp_path / "out")
    assert "codex/sn/plugin.json" in str(refused.value)
    assert "codex/conexus/plugin.json" not in str(refused.value)


def test_a_tag_cut_from_the_rendered_tree_builds(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _fixture(repo)
    _build(repo, repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "render")
    _git(repo, "tag", "v1.0.0")
    _build(repo, tmp_path / "out")
    entries = json.loads((tmp_path / "out/.agents/plugins/marketplace.json").read_text())["plugins"]
    assert {e["source"]["ref"] for e in entries} == {"v1.0.0"}
    assert {e["source"]["source"] for e in entries} == {"git-subdir"}


def test_a_tag_not_yet_cut_is_allowed_because_the_release_makes_it_from_this_tree(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "repo"
    _fixture(repo)
    _build(repo, tmp_path / "out")
    assert (tmp_path / "out/codex/conexus/plugin.json").is_file()
    # a clone without the tags skips the check the same way: the skip is said, never a silent pass
    assert "ref v1.0.0 was not found in this clone" in capsys.readouterr().err


def test_a_ref_that_is_found_is_checked_without_the_skip_note(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "repo"
    _fixture(repo)
    _build(repo, repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "render")
    _git(repo, "tag", "v1.0.0")
    capsys.readouterr()  # the first render ran before the tag existed
    _build(repo, tmp_path / "out")
    assert "was not found in this clone" not in capsys.readouterr().err


def test_the_check_can_be_skipped_for_rendering_before_the_version_bump(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _fixture(repo)
    _git(repo, "tag", "v1.0.0")
    _build(repo, tmp_path / "out", verify_ref=False)
    assert (tmp_path / "out/codex/conexus/plugin.json").is_file()


def test_a_local_preview_marketplace_points_at_the_rendered_directories_and_skips_the_ref(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _fixture(repo)
    _git(repo, "tag", "v1.0.0")  # an existing tag that lacks codex/ must not matter for a preview
    _build(repo, tmp_path / "out", local=True)
    catalog = json.loads((tmp_path / "out/.agents/plugins/marketplace.json").read_text())
    assert catalog["name"] == "nexus-local"
    assert {p["name"]: p["source"] for p in catalog["plugins"]} == {
        name: {"source": "local", "path": f"./codex/{name}"} for name in PLUGINS}
    # the manifests are the same files the git marketplace would install
    assert json.loads((tmp_path / "out/codex/sn/plugin.json").read_text())["version"] == "1.0.0"
