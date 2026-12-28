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


def test_unreadable_gitignore_exits_nonzero_with_empty_stdout(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """An unreadable root or nested .gitignore fails closed without exporting files."""
    import builtins
    import sys

    from repo_to_text.cli.cli import main

    _write(
        tmp_path,
        {
            "web/.gitignore": ".env\n",
            "web/.env": "API_KEY=dummy-only\n",
        },
    )
    real_open = builtins.open
    target = os.path.normcase(os.path.abspath(tmp_path / "web" / ".gitignore"))

    def failing_open(file, *args, **kwargs):
        if os.path.normcase(os.path.abspath(str(file))) == target:
            raise PermissionError("Permission denied")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", failing_open)
    monkeypatch.setattr(sys, "argv", ["repo-to-text", str(tmp_path), "--stdout"])

    try:
        main()
    except SystemExit as exc:
        assert exc.code == 1
    else:
        raise AssertionError("Expected SystemExit(1) for unreadable .gitignore")

    captured = capsys.readouterr()
    assert captured.out == ""


def test_symlinked_nested_gitignore_is_skipped(tmp_path: Path, monkeypatch) -> None:
    """A symlinked nested .gitignore is ignored so root exclusions remain in effect."""
    _write(
        tmp_path,
        {
            ".gitignore": ".env\n",
            "rules": "!.env\n",
            "web/.gitignore": "!.env\n",
            "web/.env": "API_KEY=dummy-only\n",
            "web/app.py": "print('ok')\n",
        },
    )
    real_islink = os.path.islink
    symlink_path = os.path.normcase(os.path.abspath(tmp_path / "web" / ".gitignore"))
    monkeypatch.setattr(
        os.path,
        "islink",
        lambda p: True if os.path.normcase(os.path.abspath(str(p))) == symlink_path else real_islink(p),
    )

    output = save_repo_to_text(str(tmp_path), to_stdout=True)

    assert "API_KEY=dummy-only" not in output
    assert "web/.env" not in output
    assert "web/app.py" in output


def test_subdirectory_gitignore_with_utf8_bom(tmp_path: Path) -> None:
    """A leading UTF-8 BOM in a subdirectory .gitignore does not break the first pattern."""
    web = tmp_path / "web"
    web.mkdir()
    (web / ".gitignore").write_bytes(b"\xef\xbb\xbf.env\n")
    (web / ".env").write_text("BOM_SECRET=1\n", encoding="utf-8")
    (web / "ok.py").write_text("print('ok')\n", encoding="utf-8")

    output = save_repo_to_text(str(tmp_path), to_stdout=True)

    assert "BOM_SECRET=1" not in output
    assert "web/.env" not in output
    assert "web/ok.py" in output


def test_subdirectory_gitignore_respects_core_ignorecase(tmp_path: Path) -> None:
    """Pattern matching honours core.ignoreCase from .git/config."""
    _write(
        tmp_path,
        {
            ".git/config": "[core]\n\tignorecase = true\n",
            "web/.gitignore": ".env\n",
            "web/.ENV": "CASE_SECRET=1\n",
            "web/app.py": "print('ok')\n",
        },
    )

    ci_output = save_repo_to_text(str(tmp_path), to_stdout=True)
    assert "CASE_SECRET=1" not in ci_output
    assert "web/.ENV" not in ci_output
    assert "web/app.py" in ci_output

    _write(tmp_path, {".git/config": "[core]\n\tignorecase = false\n"})
    cs_output = save_repo_to_text(str(tmp_path), to_stdout=True)
    assert "CASE_SECRET=1" in cs_output
    assert "web/.ENV" in cs_output
