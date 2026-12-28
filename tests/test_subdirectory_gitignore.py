"""Tests for subdirectory .gitignore loading and precedence."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest

from repo_to_text.core import core as core_module
from repo_to_text.core.core import (
    generate_output_content,
    get_tree_structure,
    load_ignore_specs,
    save_repo_to_text,
)


def _split_sections(output: str) -> tuple[str, str]:
    """Split exported output into directory tree and content sections."""
    marker = "</directory_structure>"
    tree_section, content_section = output.split(marker, maxsplit=1)
    return tree_section, content_section


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def _has_path_in_content(content_section: str, rel_posix: str) -> bool:
    return rel_posix in content_section or rel_posix.replace("/", os.sep) in content_section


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


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_subdirectory_gitignore_respects_core_ignorecase(tmp_path: Path) -> None:
    """Pattern matching honours core.ignoreCase from Git configuration."""
    _git("init", "-q", cwd=tmp_path)
    _git("config", "core.ignoreCase", "true", cwd=tmp_path)
    _write(
        tmp_path,
        {
            "web/.gitignore": ".env\n",
            "web/.ENV": "CASE_SECRET=1\n",
            "web/app.py": "print('ok')\n",
        },
    )

    ci_tree, ci_content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert "web/.ENV" not in ci_tree
    assert not _has_path_in_content(ci_content, "web/.ENV")
    assert "CASE_SECRET=1" not in ci_content
    assert "web/app.py" in ci_tree
    assert _has_path_in_content(ci_content, "web/app.py")
    assert "print('ok')" in ci_content

    _git("config", "core.ignoreCase", "false", cwd=tmp_path)
    cs_tree, cs_content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert "web/.ENV" in cs_tree
    assert _has_path_in_content(cs_content, "web/.ENV")
    assert "CASE_SECRET=1" in cs_content


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_repeated_git_config_fetch_entries_do_not_break_export(tmp_path: Path) -> None:
    """Valid multi-value entries in .git/config do not break exports."""
    _git("init", "-q", cwd=tmp_path)
    _git("remote", "add", "origin", "https://example.invalid/repo.git", cwd=tmp_path)
    _git(
        "config",
        "--add",
        "remote.origin.fetch",
        "+refs/pull/*/head:refs/remotes/origin/pr/*",
        cwd=tmp_path,
    )
    _write(tmp_path, {"hello.txt": "hello\n"})

    tree, content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert "hello.txt" in tree
    assert _has_path_in_content(content, "hello.txt")
    assert "hello" in content


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_separate_git_dir_honours_core_ignorecase(tmp_path: Path) -> None:
    """A repo using --separate-git-dir still honours core.ignoreCase."""
    metadata = tmp_path / "metadata"
    demo = tmp_path / "demo"
    _git("init", "-q", f"--separate-git-dir={metadata}", str(demo), cwd=tmp_path)
    _git("config", "core.ignoreCase", "true", cwd=demo)
    _write(
        demo,
        {
            "web/.gitignore": ".env\n",
            "web/.ENV": "API_KEY=dummy-only\n",
            "web/app.py": "print('ok')\n",
        },
    )

    tree, content = _split_sections(save_repo_to_text(str(demo), to_stdout=True))
    assert "web/.ENV" not in tree
    assert not _has_path_in_content(content, "web/.ENV")
    assert ".ENV" not in content
    assert "API_KEY=dummy-only" not in content
    assert "web/app.py" in tree
    assert _has_path_in_content(content, "web/app.py")
    assert "print('ok')" in content


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_git_config_inline_comment_honours_core_ignorecase(tmp_path: Path) -> None:
    """An inline comment on core.ignoreCase in .git/config is handled like Git."""
    demo = tmp_path / "demo"
    _git("init", "-q", str(demo), cwd=tmp_path)
    _write(
        demo,
        {
            ".git/config": (
                "[core]\n"
                "\trepositoryformatversion = 0\n"
                "\tfilemode = false\n"
                "\tbare = false\n"
                "\tignorecase = true # macOS\n"
            ),
            "web/.gitignore": ".env\n",
            "web/.ENV": "API_KEY=dummy-only\n",
            "web/app.py": "print('ok')\n",
        },
    )

    tree, content = _split_sections(save_repo_to_text(str(demo), to_stdout=True))
    assert "web/.ENV" not in tree
    assert not _has_path_in_content(content, "web/.ENV")
    assert "API_KEY=dummy-only" not in content
    assert "web/app.py" in tree
    assert _has_path_in_content(content, "web/app.py")
    assert "print('ok')" in content


def test_gitignore_disabled_skips_git_config_lookup(tmp_path: Path, monkeypatch) -> None:
    """Setting gitignore-import-and-ignore: False skips calling git."""
    _write(
        tmp_path,
        {
            ".repo-to-text-settings.yaml": "gitignore-import-and-ignore: False\n",
            "web/.gitignore": ".env\n",
            "web/.env": "VISIBLE_WHEN_DISABLED=1\n",
        },
    )

    def fail_subprocess(*_args, **_kwargs):
        raise AssertionError(
            "git lookup must be skipped when gitignore-import-and-ignore is False"
        )

    monkeypatch.setattr(core_module.subprocess, "run", fail_subprocess)

    tree, content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert "web/.env" in tree
    assert _has_path_in_content(content, "web/.env")
    assert "VISIBLE_WHEN_DISABLED=1" in content


def test_export_works_without_git_installed(tmp_path: Path, monkeypatch) -> None:
    """Exports still work and honour .gitignore when git is unavailable."""
    _write(
        tmp_path,
        {
            "web/.gitignore": ".env\n",
            "web/.env": "NO_GIT_SECRET=1\n",
            "web/app.py": "print('ok')\n",
        },
    )

    def missing_git(*_args, **_kwargs):
        raise FileNotFoundError("git not found")

    monkeypatch.setattr(core_module.subprocess, "run", missing_git)

    tree, content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert "web/.env" not in tree
    assert not _has_path_in_content(content, "web/.env")
    assert "NO_GIT_SECRET=1" not in content
    assert "web/app.py" in tree
    assert _has_path_in_content(content, "web/app.py")
    assert "print('ok')" in content
