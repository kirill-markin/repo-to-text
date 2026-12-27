"""Tests for subdirectory .gitignore loading and precedence."""

import os
from pathlib import Path

from repo_to_text.core.core import (
    generate_output_content,
    get_tree_structure,
    load_ignore_specs,
    save_repo_to_text,
)


def _write(base: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def test_subdirectory_gitignore_hides_secret_without_root_gitignore(tmp_path: Path) -> None:
    """A subdirectory .gitignore excludes matching files from tree and content."""
    demo = tmp_path / "demo"
    _write(
        demo,
        {
            "web/.gitignore": ".env\n",
            "web/.env": "API_KEY=not-a-real-key\n",
            "web/app.py": "print('ok')\n",
            "other/.env": "PUBLIC_FLAG=1\n",
        },
    )

    output = save_repo_to_text(str(demo), to_stdout=True)

    assert "API_KEY=not-a-real-key" not in output
    assert "web/.env" not in output
    assert "web/app.py" in output
    assert "other/.env" in output
    assert "PUBLIC_FLAG=1" in output


def test_subdirectory_ignored_directory_is_pruned(tmp_path: Path) -> None:
    """An ignored directory is not entered, even if it has its own negation."""
    _write(
        tmp_path,
        {
            "web/.gitignore": "build/\n",
            "web/build/.gitignore": "!secret.txt\n",
            "web/build/secret.txt": "SHOULD_NOT_APPEAR\n",
            "web/main.py": "x = 1\n",
        },
    )

    gitignore_spec, content_spec, tree_and_content_spec = load_ignore_specs(str(tmp_path))
    tree = get_tree_structure(str(tmp_path), gitignore_spec, tree_and_content_spec)
    output = "".join(
        generate_output_content(
            str(tmp_path),
            tree,
            gitignore_spec,
            content_spec,
            tree_and_content_spec,
        )
    )

    assert "build" not in tree
    assert "SHOULD_NOT_APPEAR" not in output
    assert "web/main.py" in output


def test_subdirectory_anchored_pattern_only_matches_that_directory(tmp_path: Path) -> None:
    """A leading slash in a subdirectory .gitignore anchors relative to that directory."""
    _write(
        tmp_path,
        {
            "web/.gitignore": "/local.txt\n",
            "web/local.txt": "ROOT_ONLY_SECRET\n",
            "web/sub/local.txt": "NESTED_KEEP\n",
        },
    )

    output = save_repo_to_text(str(tmp_path), to_stdout=True)

    assert "ROOT_ONLY_SECRET" not in output
    assert "web/local.txt" not in output
    assert "NESTED_KEEP" in output
    assert "web/sub/local.txt" in output


def test_subdirectory_negation_overrides_parent_gitignore(tmp_path: Path) -> None:
    """A negated pattern in a subdirectory .gitignore un-ignores matching files there."""
    _write(
        tmp_path,
        {
            ".gitignore": "*.log\n",
            "web/.gitignore": "!keep.log\n",
            "web/drop.log": "DROP_ME\n",
            "web/keep.log": "KEEP_ME\n",
        },
    )

    output = save_repo_to_text(str(tmp_path), to_stdout=True)

    assert "DROP_ME" not in output
    assert "web/drop.log" not in output
    assert "KEEP_ME" in output
    assert "web/keep.log" in output


def test_subdirectory_gitignore_respects_disabled_setting(tmp_path: Path) -> None:
    """Setting gitignore-import-and-ignore: False skips subdirectory .gitignore files."""
    _write(
        tmp_path,
        {
            ".repo-to-text-settings.yaml": "gitignore-import-and-ignore: False\n",
            "web/.gitignore": ".env\n",
            "web/.env": "VISIBLE_WHEN_DISABLED=1\n",
        },
    )

    output = save_repo_to_text(str(tmp_path), to_stdout=True)

    assert "VISIBLE_WHEN_DISABLED=1" in output
    assert os.path.join("web", ".env") in output or "web/.env" in output
