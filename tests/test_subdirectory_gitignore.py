"""Tests for subdirectory .gitignore loading and precedence."""

import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

import pytest

from repo_to_text.core import core as core_module
from repo_to_text.core.gitignore import GitIgnoreRuleSet
from repo_to_text.core.core import (
    generate_output_content,
    get_tree_structure,
    load_ignore_specs,
    save_repo_to_text,
    should_ignore_file,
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
            "web/.env": "API_KEY=dummy-only\n",
            "web/app.py": "print('ok')\n",
        },
    )
    nested_gitignore = tmp_path / "web" / ".gitignore"
    try:
        os.symlink("../rules", nested_gitignore)
    except (AttributeError, NotImplementedError, OSError):
        nested_gitignore.write_text("!.env\n", encoding="utf-8")
        real_lstat = os.lstat
        symlink_path = os.path.normcase(os.path.abspath(nested_gitignore))

        def fake_lstat(path, *args, **kwargs):
            result = real_lstat(path, *args, **kwargs)
            if os.path.normcase(os.path.abspath(str(path))) == symlink_path:
                return os.stat_result((
                    stat.S_IFLNK | 0o777,
                    *result[1:],
                ))
            return result

        monkeypatch.setattr(os, "lstat", fake_lstat)

    tree, content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))

    assert "web/.env" not in tree
    assert not _has_path_in_content(content, "web/.env")
    assert "API_KEY=dummy-only" not in content
    assert "web/app.py" in tree
    assert _has_path_in_content(content, "web/app.py")


@pytest.mark.parametrize("symlink", [False, True])
def test_gitignore_replaced_after_lstat_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symlink: bool
) -> None:
    _write(tmp_path, {".gitignore": ".env\n", "replacement": "!.env\n"})
    path = tmp_path / ".gitignore"
    original = os.lstat(path)
    if symlink:
        if not hasattr(os, "O_NOFOLLOW"):
            pytest.skip("No O_NOFOLLOW support")
        # A link back to the same inode would pass a descriptor identity check.
        path.rename(tmp_path / "original")
        path.symlink_to("original")
    else:
        (tmp_path / "replacement").replace(path)

    real_lstat = os.lstat

    def stale_lstat(name, *args, **kwargs):
        if name == str(path):
            return original
        return real_lstat(name, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", stale_lstat)
    with pytest.raises(OSError, match=r"\.gitignore"):
        load_ignore_specs(str(tmp_path), ignore_case=False)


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


@pytest.mark.parametrize("nested_rules", ["!src/\n", "!*/\n", "!src\n"])
def test_directory_negation_keeps_parent_file_exclusion(
    tmp_path: Path, nested_rules: str
) -> None:
    """A nested directory negation must not un-ignore a parent-excluded file inside it."""
    _write(
        tmp_path,
        {
            ".gitignore": ".env\n",
            "web/.gitignore": nested_rules,
            "web/src/.env": "API_KEY=dummy-only\n",
            "web/src/app.py": "hello\n",
        },
    )

    tree, content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert "web/src/.env" not in tree
    assert not _has_path_in_content(content, "web/src/.env")
    assert "API_KEY=dummy-only" not in content
    assert "web/src/app.py" in tree
    assert _has_path_in_content(content, "web/src/app.py")
    assert "hello" in content


def test_explicit_file_negation_still_overrides_parent_rule(tmp_path: Path) -> None:
    """An explicit nested file negation still un-ignores that file."""
    _write(
        tmp_path,
        {
            ".gitignore": ".env\n",
            "web/.gitignore": "!src/\n!.env\n",
            "web/src/.env": "API_KEY=dummy-only\n",
            "web/src/app.py": "hello\n",
        },
    )

    tree, content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert "web/src/.env" in tree
    assert _has_path_in_content(content, "web/src/.env")
    assert "API_KEY=dummy-only" in content
    assert "web/src/app.py" in tree
    assert _has_path_in_content(content, "web/src/app.py")


@pytest.mark.parametrize(
    "nested_rules",
    ["build/**\n!build/keep.txt\n", "*\n!*/\n!keep.txt\n"],
)
def test_directory_entered_for_nested_file_negation(
    tmp_path: Path, nested_rules: str
) -> None:
    """Directories whose contents are excluded but re-included are still traversed."""
    _write(
        tmp_path,
        {
            "web/.gitignore": nested_rules,
            "web/build/keep.txt": "keep\n",
            "web/build/drop.txt": "drop\n",
        },
    )

    tree, content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert "web/build/keep.txt" in tree
    assert _has_path_in_content(content, "web/build/keep.txt")
    assert "keep" in content
    assert "web/build/drop.txt" not in tree
    assert not _has_path_in_content(content, "web/build/drop.txt")
    assert "drop" not in content


@pytest.mark.parametrize("rel_gitignore", [".gitignore", "web/.gitignore"])
def test_lstat_permission_error_on_gitignore_exits_nonzero_with_empty_stdout(
    tmp_path: Path, monkeypatch, capsys, rel_gitignore: str
) -> None:
    """A PermissionError from os.lstat on a .gitignore fails closed without output."""
    import sys

    from repo_to_text.cli.cli import main

    _write(
        tmp_path,
        {
            rel_gitignore: ".env\n",
            "web/.env": "API_KEY=dummy-only\n",
            "web/app.py": "print('ok')\n",
        },
    )
    real_lstat = os.lstat
    target = os.path.normcase(os.path.abspath(tmp_path / rel_gitignore))

    def failing_lstat(path, *args, **kwargs):
        if os.path.normcase(os.path.abspath(str(path))) == target:
            raise PermissionError("Permission denied")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", failing_lstat)
    monkeypatch.setattr(sys, "argv", ["repo-to-text", str(tmp_path), "--stdout"])

    try:
        main()
    except SystemExit as exc:
        assert exc.code == 1
    else:
        raise AssertionError("Expected SystemExit(1) for lstat PermissionError on .gitignore")

    captured = capsys.readouterr()
    assert captured.out == ""


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_python_api_should_ignore_file_honours_core_ignorecase(
    tmp_path: Path, monkeypatch
) -> None:
    """Direct load_ignore_specs + should_ignore_file honours core.ignoreCase."""
    _git("init", "-q", cwd=tmp_path)
    _git("config", "core.ignoreCase", "true", cwd=tmp_path)
    _write(tmp_path, {".gitignore": ".ENV\n", ".ENV": "API_KEY=dummy-only\n"})
    monkeypatch.chdir(tmp_path)

    specs = load_ignore_specs(".")
    assert should_ignore_file(".ENV", ".ENV", *specs) is True
    assert should_ignore_file(".env", ".env", *specs) is True

    _git("config", "core.ignoreCase", "false", cwd=tmp_path)
    specs_cs = load_ignore_specs(".")
    assert should_ignore_file(".ENV", ".ENV", *specs_cs) is True
    assert should_ignore_file(".env", ".env", *specs_cs) is False


def _git_unignored_files(repo: Path) -> set[str]:
    result = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    return {
        entry.decode("utf-8")
        for entry in result.stdout.split(b"\x00")
        if entry and os.path.basename(entry.decode("utf-8")) != ".gitignore"
    }


def _exported_content_paths(output: str) -> set[str]:
    return {
        match.replace(os.sep, "/")
        for match in re.findall(r'<content full_path="([^"]+)">', output)
    }


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_nested_negation_matches_utf8_bytes(tmp_path: Path) -> None:
    _git("init", "-q", cwd=tmp_path)
    _write(
        tmp_path,
        {
            ".gitignore": "*.key\n*.pair\n*.class\n*.literal\n",
            "web/.gitignore": "!?.key\n!??.pair\n![я].class\n!\\я.literal\n",
            "web/a.key": "public\n",
            "web/я.key": "secret\n",
            "web/я.pair": "public\n",
            "web/я.class": "secret\n",
            "web/я.literal": "public\n",
        },
    )

    expected = _git_unignored_files(tmp_path)
    assert expected == {"web/a.key", "web/я.pair", "web/я.literal"}
    tree, content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert set(re.findall(r"── (web/.*)", tree)) == expected
    assert _exported_content_paths(content) == expected
    assert "secret" not in content


def test_invalid_bytes_in_rules_and_paths(tmp_path: Path) -> None:
    # The first byte of я is invalid UTF-8 by itself.
    (tmp_path / ".gitignore").write_bytes(b"\\\xd1?.key\n[\xd1]?.class\n\xff.raw\n")
    spec, _, _ = load_ignore_specs(str(tmp_path), ignore_case=False)
    assert spec.match_file("я.key")
    assert spec.match_file("я.class")
    assert spec.match_file("\udcff.raw")
    assert not spec.match_file("ÿ.raw")


def test_walks_check_each_directory_once_per_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, {".gitignore": "*.log\n", "a/b/c.txt": "ok", "a/b/d.log": "skip"})
    checked = []
    check_entry = GitIgnoreRuleSet.check_entry

    def record_entry(self, relative_path: str, is_dir: bool):
        if is_dir:
            checked.append(relative_path)
        return check_entry(self, relative_path, is_dir)

    monkeypatch.setattr(GitIgnoreRuleSet, "check_entry", record_entry)
    tree, content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert "a/b/c.txt" in tree
    assert _exported_content_paths(content) == {"a/b/c.txt"}
    assert checked == ["a", "a/b", "a", "a/b"]


_ORACLE_CASES = [
    pytest.param(
        False,
        {
            ".gitignore": ".env\n",
            "web/.gitignore": "!src/\n",
            "web/src/.env": "secret\n",
            "web/src/app.py": "ok\n",
        },
        id="parent-env-child-negate-dir",
    ),
    pytest.param(
        False,
        {
            ".gitignore": ".env\n",
            "web/.gitignore": "!*/\n",
            "web/src/.env": "secret\n",
            "web/src/app.py": "ok\n",
        },
        id="parent-env-child-negate-glob-dir",
    ),
    pytest.param(
        False,
        {
            ".gitignore": ".env\n",
            "web/.gitignore": "!src\n",
            "web/src/.env": "secret\n",
            "web/src/app.py": "ok\n",
        },
        id="parent-env-child-negate-name",
    ),
    pytest.param(
        False,
        {
            ".gitignore": ".env\n",
            "web/.gitignore": "!src/\n!.env\n",
            "web/src/.env": "secret\n",
            "web/src/app.py": "ok\n",
        },
        id="parent-env-child-negate-explicit-file",
    ),
    pytest.param(
        False,
        {
            "web/.gitignore": "build/**\n!build/keep.txt\n",
            "web/build/keep.txt": "keep\n",
            "web/build/drop.txt": "drop\n",
            "web/build/sub/deep.txt": "deep\n",
        },
        id="globstar-dir-contents-negate-file",
    ),
    pytest.param(
        False,
        {
            "web/.gitignore": "*\n!*/\n!keep.txt\n",
            "web/keep.txt": "root-keep\n",
            "web/drop.txt": "root-drop\n",
            "web/build/keep.txt": "keep\n",
            "web/build/drop.txt": "drop\n",
        },
        id="star-allow-dirs-allow-file",
    ),
    pytest.param(
        False,
        {
            "web/.gitignore": "build/\n!build/keep.txt\n",
            "web/build/keep.txt": "nope\n",
            "web/ok.txt": "ok\n",
        },
        id="excluded-dir-cannot-reinclude-child",
    ),
    pytest.param(
        False,
        {
            ".gitignore": "*.log\n",
            "web/.gitignore": "!src/**\n",
            "web/root.log": "drop\n",
            "web/src/app.log": "keep\n",
            "web/src/app.py": "keep\n",
        },
        id="negate-globstar-subpath",
    ),
    pytest.param(
        False,
        {
            ".gitignore": "a/**/b\n",
            "a/b": "drop\n",
            "a/x/b": "drop\n",
            "a/x/y/b": "drop\n",
            "a/x/c": "keep\n",
        },
        id="inner-globstar",
    ),
    pytest.param(
        False,
        {
            ".gitignore": "*.tmp\n",
            "web/.gitignore": "!*.tmp\n",
            "web/sub/.gitignore": "secret.tmp\n",
            "web/keep.tmp": "keep\n",
            "web/sub/keep.tmp": "keep\n",
            "web/sub/secret.tmp": "drop\n",
        },
        id="three-level-stack",
    ),
    pytest.param(
        False,
        {
            ".gitignore": "/*\n!/*/\n!keep.txt\n",
            "keep.txt": "keep\n",
            "drop.txt": "drop\n",
            "sub/nested.txt": "keep\n",
        },
        id="anchored-star-allow-dirs-allow-file",
    ),
    pytest.param(
        False,
        {
            ".gitignore": "\\#hash\n\\!bang\n[a-c].txt\n[!a-c].log\n[z-a].bad\nspaced   \n",
            "#hash": "drop\n",
            "!bang": "drop\n",
            "a.txt": "drop\n",
            "d.txt": "keep\n",
            "a.log": "keep\n",
            "d.log": "drop\n",
            "a.bad": "keep\n",
            "z.bad": "drop\n",
            "spaced": "drop\n",
        },
        id="escapes-char-classes-and-trailing-spaces",
    ),
    pytest.param(
        False,
        {
            ".gitignore": "**\\/foo\na/***/c\n[9-0]\n[a-c][z-a]\n[d--e]\n",
            "a/foo": "drop\n",
            "a/b/foo": "drop\n",
            "foo": "keep\n",
            "a/c": "drop\n",
            "a/x/y/c": "drop\n",
            "a/x/d": "keep\n",
            "9": "drop\n",
            "az": "drop\n",
            "cz": "drop\n",
            "d": "drop\n",
            "e": "drop\n",
            "-": "keep\n",
        },
        id="escaped-globstar-triple-star-and-reversed-ranges",
    ),
    pytest.param(
        True,
        {
            ".gitignore": ".env\n",
            "web/.gitignore": "!SRC/\n",
            "web/src/.ENV": "secret\n",
            "web/src/app.py": "ok\n",
        },
        id="ignorecase-parent-env-child-negate-dir",
    ),
    pytest.param(
        True,
        {
            ".gitignore": ".ENV\n",
            "web/.gitignore": "BUILD/**\n!build/KEEP.TXT\n",
            "web/.env": "drop\n",
            "web/build/keep.txt": "keep\n",
            "web/build/drop.txt": "drop\n",
        },
        id="ignorecase-globstar-negate-file",
    ),
    pytest.param(
        False,
        {
            "web/.gitignore": "build/**\n",
            "web/build/only_ignored.txt": "drop\n",
            "web/main.py": "ok\n",
        },
        id="globstar-dir-only-ignored-files",
    ),
]


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
@pytest.mark.parametrize(("ignore_case", "files"), _ORACLE_CASES)
def test_export_matches_git_ls_files(
    tmp_path: Path, ignore_case: bool, files: dict[str, str]
) -> None:
    """Exported content paths match `git ls-files --others --exclude-standard`."""
    _git("init", "-q", cwd=tmp_path)
    _git("config", "core.ignoreCase", "true" if ignore_case else "false", cwd=tmp_path)
    _write(tmp_path, files)

    expected = _git_unignored_files(tmp_path)
    output = save_repo_to_text(str(tmp_path), to_stdout=True)
    actual = _exported_content_paths(output)

    assert actual == expected


def test_escaped_trailing_space_pattern_matches_literal_space() -> None:
    """An escaped trailing space is preserved as a literal character."""
    spec = GitIgnoreRuleSet.from_gitignore_lines(["kept\\ \n"])
    assert spec.match_file("kept ") is True
    assert spec.match_file("kept") is False


@pytest.mark.parametrize("rel_gitignore", [".gitignore", "web/.gitignore"])
def test_non_utf8_gitignore_does_not_crash(tmp_path: Path, rel_gitignore: str) -> None:
    """Non-UTF-8 bytes in a .gitignore do not crash export."""
    target = tmp_path / rel_gitignore
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"# \xff\xfe bad bytes\n.env\n")
    _write(
        tmp_path,
        {
            "web/.env": "SECRET=1\n",
            "web/ok.txt": "ok\n",
        },
    )

    tree, content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert "web/.env" not in tree
    assert not _has_path_in_content(content, "web/.env")
    assert "SECRET=1" not in content
    assert "web/ok.txt" in tree
    assert _has_path_in_content(content, "web/ok.txt")


def test_bare_cr_in_gitignore_is_not_split_as_newline(tmp_path: Path) -> None:
    """Bare CR inside a line is preserved; a single trailing CR at EOF is stripped."""
    (tmp_path / ".gitignore").write_bytes(b"drop.txt\rkeep.txt\r")
    _write(tmp_path, {"drop.txt": "drop\n", "keep.txt": "keep\n"})

    tree, content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert "drop.txt" in tree
    assert "keep.txt" in tree
    assert _has_path_in_content(content, "drop.txt")
    assert _has_path_in_content(content, "keep.txt")


@pytest.mark.parametrize("rel_gitignore", [".gitignore", "web/.gitignore"])
def test_trailing_bare_cr_at_eof_excludes_file(tmp_path: Path, rel_gitignore: str) -> None:
    """A single trailing CR at EOF without LF still excludes the target file."""
    target = tmp_path / rel_gitignore
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b".env\r")
    _write(tmp_path, {"web/.env": "SECRET=1\n", "web/ok.txt": "ok\n"})

    tree, content = _split_sections(save_repo_to_text(str(tmp_path), to_stdout=True))
    assert "web/.env" not in tree
    assert not _has_path_in_content(content, "web/.env")
    assert "SECRET=1" not in content
    assert "web/ok.txt" in tree
    assert _has_path_in_content(content, "web/ok.txt")


def test_wildmatch_avoids_catastrophic_backtracking() -> None:
    """Repeated wildcards do not cause exponential backtracking."""
    import time

    rs = GitIgnoreRuleSet.from_gitignore_lines(["a*a*a*a*a*a*a*a*a*a*a*a*b"])
    start = time.monotonic()
    assert rs.match_file("a" * 40 + "c") is False
    assert time.monotonic() - start < 0.5


def test_gitignore_ruleset_pathspec_contract() -> None:
    """GitIgnoreRuleSet honours PathSpec `+`, `+=`, and `from_lines` contracts."""
    from pathspec import PathSpec

    rs1 = GitIgnoreRuleSet.from_gitignore_lines(["*.log"], ignore_case=True)
    rs2 = GitIgnoreRuleSet.from_gitignore_lines(["*.tmp"])
    combined = rs1 + rs2
    assert combined.match_file("APP.LOG") is True
    assert combined.match_file("cache.tmp") is True
    assert combined.ignore_case is True

    plain = PathSpec.from_lines("gitwildmatch", ["*.tmp"])
    assert (plain + rs1).match_file("a.tmp") is True
    assert (plain + rs1).match_file("APP.LOG") is True
    plain += rs1
    assert plain.match_file("APP.LOG") is True

    from_lines = GitIgnoreRuleSet.from_lines("gitwildmatch", ["*.log"])
    assert from_lines.match_file("a.log") is True
    assert from_lines.match_file("a.txt") is False


def test_char_classes_emit_no_future_warnings() -> None:
    """Character classes with regex-special pairs emit no FutureWarning."""
    import warnings

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        rs = GitIgnoreRuleSet.from_gitignore_lines(
            ["[a&&b]", "[a--b]", "[a~~b]", "[a||b]", "[[a]"]
        )
        assert rs.match_file("a") is True
    assert not [w for w in caught if issubclass(w.category, FutureWarning)]


def test_ignorecase_folds_ascii_only() -> None:
    """Case-insensitive matching folds ASCII characters only, like Git."""
    rs = GitIgnoreRuleSet.from_gitignore_lines([".ENV", "café"], ignore_case=True)
    assert rs.match_file(".env") is True
    assert rs.match_file("CAFÉ") is False


def test_plain_pathspec_and_stacked_ancestor_checks(tmp_path: Path) -> None:
    """Plain PathSpec keeps uppercase patterns; stacked specs check ancestors."""
    from pathspec import PathSpec

    plain = PathSpec.from_lines("gitwildmatch", [".ENV"])
    assert should_ignore_file(".ENV", ".ENV", plain, None, None) is True

    spec = GitIgnoreRuleSet.from_gitignore_lines(["build/"])
    secret = tmp_path / "build" / "secret.txt"
    secret.parent.mkdir(parents=True)
    secret.write_text("x", encoding="utf-8")
    assert should_ignore_file(
        str(secret), "build/secret.txt", spec, None, None, gitignore_specs=[("", spec)]
    ) is True
