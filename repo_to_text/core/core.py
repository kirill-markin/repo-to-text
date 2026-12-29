"""
Core functionality for repo-to-text
"""

import subprocess
import os
import stat
from typing import Tuple, Optional, List, Dict, Any, NamedTuple
from datetime import datetime, timezone
from importlib.machinery import ModuleSpec
import logging
import unicodedata
import yaml # type: ignore
import pathspec
from pathspec import PathSpec

from ..utils.utils import is_ignored_path
from .gitignore import GitIgnoreRuleSet

class TreeNode(NamedTuple):
    """One line of the directory tree with the lines nested under it."""
    label: str
    children: List['TreeNode']

def get_tree_structure(
        path: str = '.',
        gitignore_spec: Optional[PathSpec] = None,
        tree_and_content_ignore_spec: Optional[PathSpec] = None,
        use_gitignore: Optional[bool] = None,
        ignore_case: Optional[bool] = None,
    ) -> str:
    """Generate the tree lines below the root `.` line, without a trailing newline.

    Folders without kept entries are hidden, symlinks are shown as
    `path -> target` and never followed.
    """
    logging.debug('Generating tree structure for path: %s', path)
    if use_gitignore is None:
        use_gitignore = _use_gitignore_setting(path)
    ignore_case = _resolve_ignore_case(path, use_gitignore, gitignore_spec, ignore_case)
    root_specs: List[Tuple[str, PathSpec]] = (
        [('', gitignore_spec)] if gitignore_spec is not None else []
    )
    nodes = _build_tree_nodes(
        path,
        '',
        os.listdir(path),
        tree_and_content_ignore_spec,
        root_specs,
        use_gitignore,
        ignore_case,
    )
    return '\n'.join(_render_tree_lines(nodes, ''))

def _build_tree_nodes(
        directory: str,
        relative_directory: str,
        names: List[str],
        tree_and_content_ignore_spec: Optional[PathSpec],
        gitignore_specs: List[Tuple[str, PathSpec]],
        use_gitignore: bool,
        ignore_case: bool = False,
    ) -> List[TreeNode]:
    """Build kept tree nodes for the entries of one directory."""
    # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
    nodes: List[TreeNode] = []
    for name in sorted(names, key=lambda entry: (entry.lower(), entry)):
        full_path = os.path.join(directory, name)
        relative_path = f'{relative_directory}/{name}' if relative_directory else name
        if _should_ignore_entry(
            full_path,
            relative_path,
            gitignore_specs,
            None,
            tree_and_content_ignore_spec,
        ):
            continue

        label = _escape_tree_label(relative_path)
        if os.path.islink(full_path):
            target = _escape_tree_label(os.readlink(full_path))
            nodes.append(TreeNode(f'{label} -> {target}', []))
        elif os.path.isdir(full_path):
            try:
                child_names = os.listdir(full_path)
            except OSError as err:
                logging.warning('Cannot open directory %s: %s', full_path, err)
                nodes.append(TreeNode(f'{label}  [error opening dir]', []))
                continue
            child_specs = list(gitignore_specs)
            if use_gitignore:
                dir_gitignore = _load_directory_gitignore(full_path, ignore_case=ignore_case)
                if dir_gitignore is not None:
                    child_specs.append((relative_path, dir_gitignore))
            children = _build_tree_nodes(
                full_path,
                relative_path,
                child_names,
                tree_and_content_ignore_spec,
                child_specs,
                use_gitignore,
                ignore_case,
            )
            if children:
                nodes.append(TreeNode(label, children))
        else:
            nodes.append(TreeNode(label, []))
    return nodes

# Controls, line and paragraph separators, and surrogate-escaped undecodable bytes
_LINE_BREAKING_CATEGORIES = frozenset({'Cc', 'Cs', 'Zl', 'Zp'})

def _escape_tree_label(label: str) -> str:
    """Escape characters that can break or corrupt a line as backslash-octal UTF-8 bytes,
    like `tree`.
    """
    return ''.join(
        char if unicodedata.category(char) not in _LINE_BREAKING_CATEGORIES else ''.join(
            f'\\{byte:03o}' for byte in char.encode('utf-8', 'surrogateescape')
        )
        for char in label
    )

def _render_tree_lines(nodes: List[TreeNode], prefix: str) -> List[str]:
    """Render tree nodes as `tree`-style lines with connectors."""
    lines: List[str] = []
    for index, node in enumerate(nodes):
        is_last = index == len(nodes) - 1
        lines.append(prefix + ('└── ' if is_last else '├── ') + node.label)
        lines.extend(
            _render_tree_lines(node.children, prefix + ('    ' if is_last else '│   '))
        )
    return lines

def _use_gitignore_setting(path: str) -> bool:
    """Return whether .gitignore loading is enabled in .repo-to-text-settings.yaml."""
    repo_settings_path = os.path.join(path, '.repo-to-text-settings.yaml')
    if not os.path.exists(repo_settings_path):
        return True
    try:
        with open(repo_settings_path, 'r', encoding='utf-8') as f:
            settings = yaml.safe_load(f)
    except OSError as err:
        logging.warning('Cannot read settings file %s: %s', repo_settings_path, err)
        return True
    if isinstance(settings, dict):
        return bool(settings.get('gitignore-import-and-ignore', True))
    return True

def _git_ignore_case(path: str) -> bool:
    """Return True if Git reports core.ignoreCase=true for `path` inside a repo."""
    abs_path = os.path.abspath(path)
    try:
        inside = subprocess.run(
            ['git', '-C', abs_path, 'rev-parse', '--is-inside-work-tree'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        if inside.returncode != 0 or inside.stdout.strip().lower() != 'true':
            return False
        result = subprocess.run(
            ['git', '-C', abs_path, 'config', '--bool', '--get', 'core.ignoreCase'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as err:
        logging.debug('Cannot query git core.ignoreCase for %s: %s', path, err)
        return False
    return result.returncode == 0 and result.stdout.strip().lower() == 'true'

def _resolve_ignore_case(
    path: str,
    use_gitignore: bool,
    gitignore_spec: Optional[PathSpec],
    ignore_case: Optional[bool],
) -> bool:
    """Resolve effective case-insensitive matching for .gitignore evaluation."""
    if ignore_case is not None:
        return ignore_case
    if not use_gitignore:
        return False
    if isinstance(gitignore_spec, GitIgnoreRuleSet):
        return gitignore_spec.ignore_case
    return _git_ignore_case(path)

def _load_directory_gitignore(
    directory: str,
    ignore_case: bool = False,
) -> Optional[PathSpec]:
    """Load a regular .gitignore file directly inside `directory`, if present."""
    gitignore_path = os.path.join(directory, '.gitignore')
    try:
        entry_stat = os.lstat(gitignore_path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not stat.S_ISREG(entry_stat.st_mode):
        return None

    def open_gitignore(path: str, flags: int) -> int:
        # A symlink or FIFO can replace the regular file after lstat.
        flags |= getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        return os.open(path, flags)

    logging.debug('Loading .gitignore from path: %s', gitignore_path)
    with open(
        gitignore_path,
        'r',
        encoding='utf-8-sig',
        errors='surrogateescape',
        newline='\n',
        opener=open_gitignore,
    ) as f:
        opened = os.fstat(f.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(entry_stat, opened):
            raise OSError(f'File changed while opening {gitignore_path}')
        return GitIgnoreRuleSet.from_gitignore_lines(f, ignore_case=ignore_case)

def _eval_stacked_entry(
    clean_path: str,
    is_dir: bool,
    gitignore_specs: List[Tuple[str, PathSpec]],
) -> bool:
    """Evaluate stacked (prefix, spec) rules for a single entry without ancestor walk."""
    ignored = False
    for prefix, spec in gitignore_specs:
        if prefix:
            if not clean_path.startswith(prefix + '/'):
                continue
            sub_path = clean_path[len(prefix) + 1:]
        else:
            sub_path = clean_path
        if isinstance(spec, GitIgnoreRuleSet):
            decision = spec.check_entry(sub_path, is_dir=is_dir)
            if decision is not None:
                ignored = decision
            continue
        candidate = f'{sub_path}/' if is_dir else sub_path
        if hasattr(spec, 'check_file'):
            decision = spec.check_file(candidate).include
            if decision is not None:
                ignored = bool(decision)
        elif spec.match_file(candidate):
            ignored = True
    return ignored

def _matches_gitignore_specs(
    relative_path: str,
    gitignore_specs: List[Tuple[str, PathSpec]],
) -> bool:
    """Evaluate stacked .gitignore rules, respecting excluded ancestor directories."""
    is_dir = relative_path.endswith('/')
    clean_path = relative_path.rstrip('/')
    if not clean_path:
        return False
    slash = clean_path.find('/')
    while slash != -1:
        if _eval_stacked_entry(clean_path[:slash], True, gitignore_specs):
            return True
        slash = clean_path.find('/', slash + 1)
    return _eval_stacked_entry(clean_path, is_dir, gitignore_specs)

def load_ignore_specs(
        path: str = '.',
        cli_ignore_patterns: Optional[List[str]] = None,
        ignore_case: Optional[bool] = None,
    ) -> Tuple[Optional[PathSpec], Optional[PathSpec], PathSpec]:
    """Load ignore specifications from various sources.
    
    Args:
        path: Base directory path
        cli_ignore_patterns: List of patterns from command line
        ignore_case: Whether to match .gitignore patterns case-insensitively;
            when None, queried from Git if .gitignore loading is enabled
        
    Returns:
        Tuple[Optional[PathSpec], Optional[PathSpec], PathSpec]: Tuple of gitignore_spec,
        content_ignore_spec, and tree_and_content_ignore_spec
    """
    gitignore_spec = None
    content_ignore_spec = None
    tree_and_content_ignore_list: List[str] = []
    use_gitignore = True

    repo_settings_path = os.path.join(path, '.repo-to-text-settings.yaml')
    if os.path.exists(repo_settings_path):
        logging.debug(
            'Loading .repo-to-text-settings.yaml for ignore specs from path: %s',
            repo_settings_path
        )
        with open(repo_settings_path, 'r', encoding='utf-8') as f:
            settings: Dict[str, Any] = yaml.safe_load(f)
            use_gitignore = settings.get('gitignore-import-and-ignore', True)
            if 'ignore-content' in settings:
                content_ignore_spec = pathspec.PathSpec.from_lines(
                    'gitwildmatch', settings['ignore-content']
                )
            if 'ignore-tree-and-content' in settings:
                tree_and_content_ignore_list.extend(
                    settings.get('ignore-tree-and-content', [])
                )

    if cli_ignore_patterns:
        tree_and_content_ignore_list.extend(cli_ignore_patterns)

    if use_gitignore:
        if ignore_case is None:
            ignore_case = _git_ignore_case(path)
        gitignore_spec = _load_directory_gitignore(path, ignore_case=ignore_case)

    tree_and_content_ignore_spec = pathspec.PathSpec.from_lines(
        'gitwildmatch', tree_and_content_ignore_list
    )
    return gitignore_spec, content_ignore_spec, tree_and_content_ignore_spec

def load_additional_specs(path: str = '.') -> Dict[str, Any]:
    """Load additional specifications from the settings file."""
    additional_specs: Dict[str, Any] = {
        'maximum_word_count_per_file': None
    }
    repo_settings_path = os.path.join(path, '.repo-to-text-settings.yaml')
    if os.path.exists(repo_settings_path):
        logging.debug(
            'Loading .repo-to-text-settings.yaml for additional specs from path: %s',
            repo_settings_path
        )
        with open(repo_settings_path, 'r', encoding='utf-8') as f:
            settings: Dict[str, Any] = yaml.safe_load(f)
            if 'maximum_word_count_per_file' in settings:
                max_words = settings['maximum_word_count_per_file']
                if isinstance(max_words, int) and max_words > 0:
                    additional_specs['maximum_word_count_per_file'] = max_words
                elif max_words is not None: # Allow null/None to mean "not set"
                    logging.warning(
                        "Invalid value for 'maximum_word_count_per_file': %s. "
                        "It must be a positive integer or null. Ignoring.", max_words
                    )
    return additional_specs

def should_ignore_file(
    file_path: str,
    relative_path: str,
    gitignore_spec: Optional[PathSpec],
    content_ignore_spec: Optional[PathSpec],
    tree_and_content_ignore_spec: Optional[PathSpec],
    gitignore_specs: Optional[List[Tuple[str, PathSpec]]] = None,
) -> bool:
    """Check if a file should be ignored based on various ignore specifications.
    
    Args:
        file_path: Full path to the file
        relative_path: Path relative to the repository root
        gitignore_spec: PathSpec object for gitignore patterns
        content_ignore_spec: PathSpec object for content ignore patterns
        tree_and_content_ignore_spec: PathSpec object for tree and content ignore patterns
        gitignore_specs: Optional stacked (prefix, spec) gitignore rules from root to child
        
    Returns:
        bool: True if file should be ignored, False otherwise
    """
    # pylint: disable=too-many-arguments,too-many-positional-arguments
    relative_path = _entry_path(file_path, relative_path)
    if gitignore_specs is not None:
        gitignore_match = _matches_gitignore_specs(relative_path, gitignore_specs)
    elif gitignore_spec is not None:
        gitignore_match = bool(gitignore_spec.match_file(relative_path))
    else:
        gitignore_match = False

    return gitignore_match or _matches_settings(
        file_path, relative_path, content_ignore_spec, tree_and_content_ignore_spec
    )

def _entry_path(file_path: str, relative_path: str) -> str:
    relative_path = relative_path.replace(os.sep, '/')

    if relative_path.startswith('./'):
        relative_path = relative_path[2:]

    if (
        not relative_path.endswith('/')
        and not os.path.islink(file_path)
        and os.path.isdir(file_path)
    ):
        relative_path += '/'
    return relative_path

def _should_ignore_entry(
    file_path: str,
    relative_path: str,
    gitignore_specs: List[Tuple[str, PathSpec]],
    content_ignore_spec: Optional[PathSpec],
    tree_and_content_ignore_spec: Optional[PathSpec],
) -> bool:
    # Both walks prune ignored directories before visiting their children.
    entry = _entry_path(file_path, relative_path)
    return _eval_stacked_entry(
        entry.rstrip('/'), entry.endswith('/'), gitignore_specs
    ) or _matches_settings(file_path, entry, content_ignore_spec, tree_and_content_ignore_spec)

def _matches_settings(
    file_path: str,
    relative_path: str,
    content_ignore_spec: Optional[PathSpec],
    tree_and_content_ignore_spec: Optional[PathSpec],
) -> bool:
    result = (
        is_ignored_path(file_path) or
        bool(
            content_ignore_spec and
            content_ignore_spec.match_file(relative_path)
        ) or
        bool(
            tree_and_content_ignore_spec and
            tree_and_content_ignore_spec.match_file(relative_path)
        ) or
        os.path.basename(file_path).startswith('repo-to-text_')
    )

    logging.debug('Checking if file should be ignored:')
    logging.debug('    file_path: %s', file_path)
    logging.debug('    relative_path: %s', relative_path)
    logging.debug('    Result: %s', result)
    return result

def save_repo_to_text(
        path: str = '.',
        output_dir: Optional[str] = None,
        to_stdout: bool = False,
        cli_ignore_patterns: Optional[List[str]] = None,
        skip_binary: bool = False
    ) -> str:
    """Save repository structure and contents to a text file or multiple files."""
    # pylint: disable=too-many-locals
    logging.debug('Starting to save repo structure to text for path: %s', path)
    use_gitignore = _use_gitignore_setting(path)
    ignore_case = _git_ignore_case(path) if use_gitignore else False
    gitignore_spec, content_ignore_spec, tree_and_content_ignore_spec = (
        load_ignore_specs(path, cli_ignore_patterns, ignore_case=ignore_case)
    )
    additional_specs = load_additional_specs(path)
    maximum_word_count_per_file = additional_specs.get(
        'maximum_word_count_per_file'
    )

    tree_structure: str = get_tree_structure(
        path,
        gitignore_spec,
        tree_and_content_ignore_spec,
        use_gitignore=use_gitignore,
        ignore_case=ignore_case,
    )
    logging.debug('Final tree structure to be written: %s', tree_structure)

    output_content_segments = generate_output_content(
        path,
        tree_structure,
        gitignore_spec,
        content_ignore_spec,
        tree_and_content_ignore_spec,
        maximum_word_count_per_file,
        skip_binary,
        use_gitignore=use_gitignore,
        ignore_case=ignore_case,
    )

    if to_stdout:
        for segment in output_content_segments:
            print(segment, end='') # Avoid double newlines if segments naturally end with one
        # Return joined content for consistency, though primarily printed
        return "".join(output_content_segments)

    timestamp = datetime.now(timezone.utc).strftime('%Y-%m-%d-%H-%M-%S-UTC')
    base_output_name_stem = f'repo-to-text_{timestamp}'
    
    output_filepaths: List[str] = []

    if not output_content_segments:
        logging.warning(
            "generate_output_content returned no segments. No output file will be created."
        )
        return "" # Or handle by creating an empty placeholder file

    if len(output_content_segments) == 1:
        single_filename = f"{base_output_name_stem}.txt"
        full_path_single_file = (
            os.path.join(output_dir, single_filename) if output_dir else single_filename
        )
        
        if output_dir and not os.path.exists(output_dir):
            os.makedirs(output_dir)
            
        with open(full_path_single_file, 'w', encoding='utf-8') as f:
            f.write(output_content_segments[0])
        output_filepaths.append(full_path_single_file)
        copy_to_clipboard(output_content_segments[0])
        # Use basename for safe display in case relpath fails
        display_path = os.path.basename(full_path_single_file)
        print(
            "[SUCCESS] Repository structure and contents successfully saved to "
            f"file: \"{display_path}\""
        )
    else: # Multiple segments
        if output_dir and not os.path.exists(output_dir):
            os.makedirs(output_dir) # Create output_dir once if needed

        for i, segment_content in enumerate(output_content_segments):
            part_filename = f"{base_output_name_stem}_part_{i+1}.txt"
            full_path_part_file = (
                os.path.join(output_dir, part_filename) if output_dir else part_filename
            )
            
            with open(full_path_part_file, 'w', encoding='utf-8') as f:
                f.write(segment_content)
            output_filepaths.append(full_path_part_file)
        
        print(
            f"[SUCCESS] Repository structure and contents successfully saved to "
            f"{len(output_filepaths)} files:"
        )
        for fp in output_filepaths:
            # Use basename for safe display in case relpath fails
            display_path = os.path.basename(fp)
            print(f"  - \"{display_path}\"")
            
    if output_filepaths:
        # Return the actual file path for existence checks
        return output_filepaths[0]
    return ""

def _read_file_content(file_path: str, skip_binary: bool = False) -> str:
    """Read file content, handling binary files and broken symlinks.
    
    Args:
        file_path: Path to the file to read
        skip_binary: Whether to skip binary files
        
    Returns:
        str: File content or appropriate message for special cases
    """
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            return f.read()
    except UnicodeDecodeError:
        if skip_binary:
            logging.debug('Skipping binary file: %s', file_path)
            return "binary content skipped"
        logging.debug('Handling binary file contents: %s', file_path)
        with open(file_path, 'rb') as f_bin:
            binary_content: bytes = f_bin.read()
        return binary_content.decode('latin1')
    except FileNotFoundError as e:
        # Minimal handling for bad symlinks
        if os.path.islink(file_path) and not os.path.exists(file_path):
            try:
                target = os.readlink(file_path)
            except OSError:
                target = ''
            return f"[symlink] -> {target}"
        raise e


def _prune_and_collect_dir_specs(
    root: str,
    dirs: List[str],
    rel_root: str,
    active_specs: List[Tuple[str, PathSpec]],
    tree_and_content_ignore_spec: Optional[PathSpec],
    dir_gitignore_specs: Dict[str, List[Tuple[str, PathSpec]]],
    use_gitignore: bool,
    ignore_case: bool = False,
) -> List[str]:
    """Prune ignored subdirectories and record stacked .gitignore specs for kept ones."""
    # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
    kept_dirs: List[str] = []
    for dirname in dirs:
        dir_full_path = os.path.join(root, dirname)
        dir_rel_path = f'{rel_root}/{dirname}' if rel_root else dirname
        if _should_ignore_entry(
            dir_full_path,
            dir_rel_path,
            active_specs,
            None,
            tree_and_content_ignore_spec,
        ):
            continue
        kept_dirs.append(dirname)
        if not os.path.islink(dir_full_path):
            child_specs = list(active_specs)
            if use_gitignore:
                dir_gitignore = _load_directory_gitignore(dir_full_path, ignore_case=ignore_case)
                if dir_gitignore is not None:
                    child_specs.append((dir_rel_path, dir_gitignore))
            dir_gitignore_specs[dir_rel_path] = child_specs
    return kept_dirs


def generate_output_content(
        path: str,
        tree_structure: str,
        gitignore_spec: Optional[PathSpec],
        content_ignore_spec: Optional[PathSpec],
        tree_and_content_ignore_spec: Optional[PathSpec],
        maximum_word_count_per_file: Optional[int] = None,
        skip_binary: bool = False,
        use_gitignore: Optional[bool] = None,
        ignore_case: Optional[bool] = None,
    ) -> List[str]:
    """Generate the output content for the repository, potentially split into segments."""
    # pylint: disable=too-many-arguments
    # pylint: disable=too-many-locals
    # pylint: disable=too-many-positional-arguments
    output_segments: List[str] = []
    current_segment_builder: List[str] = []
    current_segment_word_count: int = 0
    project_name = os.path.basename(os.path.abspath(path))

    def count_words(text: str) -> int:
        return len(text.split())

    def _finalize_current_segment():
        nonlocal current_segment_word_count # Allow modification
        if current_segment_builder:
            output_segments.append("".join(current_segment_builder))
            current_segment_builder.clear()
            current_segment_word_count = 0
    
    def _add_chunk_to_output(chunk: str):
        nonlocal current_segment_word_count
        chunk_wc = count_words(chunk)

        if maximum_word_count_per_file is not None:
            # If current segment is not empty, and adding this chunk would exceed limit,
            # finalize the current segment before adding this new chunk.
            if (current_segment_builder and 
                current_segment_word_count + chunk_wc > maximum_word_count_per_file):
                _finalize_current_segment()
        
        current_segment_builder.append(chunk)
        current_segment_word_count += chunk_wc
        
        # This logic ensures that if a single chunk itself is larger than the limit,
        # it forms its own segment. The next call to _add_chunk_to_output
        # or the final _finalize_current_segment will commit it.

    _add_chunk_to_output('<repo-to-text>\n')
    _add_chunk_to_output(f'Directory: {project_name}\n\n')
    _add_chunk_to_output('Directory Structure:\n')
    _add_chunk_to_output('<directory_structure>\n.\n')
    _add_chunk_to_output(tree_structure + '\n' + '</directory_structure>\n')
    logging.debug('Tree structure added to output content segment builder')

    if use_gitignore is None:
        use_gitignore = _use_gitignore_setting(path)
    ignore_case = _resolve_ignore_case(path, use_gitignore, gitignore_spec, ignore_case)
    root_specs: List[Tuple[str, PathSpec]] = (
        [('', gitignore_spec)] if gitignore_spec is not None else []
    )
    dir_gitignore_specs: Dict[str, List[Tuple[str, PathSpec]]] = {'': root_specs}

    for root, dirs, files in os.walk(path):
        rel_root = os.path.relpath(root, path).replace(os.sep, '/')
        if rel_root == '.':
            rel_root = ''
        active_specs = dir_gitignore_specs.get(rel_root, root_specs)

        dirs[:] = _prune_and_collect_dir_specs(
            root,
            dirs,
            rel_root,
            active_specs,
            tree_and_content_ignore_spec,
            dir_gitignore_specs,
            use_gitignore,
            ignore_case,
        )

        for filename in files:
            file_path = os.path.join(root, filename)
            relative_path = os.path.relpath(file_path, path)

            if _should_ignore_entry(
                file_path,
                relative_path,
                active_specs,
                content_ignore_spec,
                tree_and_content_ignore_spec,
            ):
                continue

            cleaned_relative_path = relative_path.replace('./', '', 1)
            
            _add_chunk_to_output(f'\n<content full_path="{cleaned_relative_path}">\n')
            file_content = _read_file_content(file_path, skip_binary)
            _add_chunk_to_output(file_content)
            _add_chunk_to_output('\n</content>\n')

    _add_chunk_to_output('\n</repo-to-text>\n')
    
    _finalize_current_segment() # Finalize any remaining content in the builder

    logging.debug(
        'Repository contents generated into %s segment(s)', len(output_segments)
    )
    
    # Ensure at least one segment is returned, even if it's just the empty repo structure
    if not output_segments and not current_segment_builder:
        # This case implies an empty repo and an extremely small word limit that split
        # even the minimal tags. Or, if all content was filtered out.
        # Return a minimal valid structure if everything else resulted in empty.
        # However, the _add_chunk_to_output for repo tags should ensure
        # current_segment_builder is not empty. And _finalize_current_segment ensures
        # output_segments gets it. If output_segments is truly empty, it means an error
        # or unexpected state. For safety, if it's empty, return a list with one empty
        # string or minimal tags. Given the logic, this path is unlikely.
        logging.warning(
            "No output segments were generated. Returning a single empty segment."
        )
        return ["<repo-to-text>\n</repo-to-text>\n"]


    return output_segments


# The original write_output_to_file function is no longer needed as its logic
# is incorporated into save_repo_to_text for handling single/multiple files.

def copy_to_clipboard(output_content: str) -> None:
    """Copy the output content to the clipboard if possible."""
    try:
        import importlib.util  # pylint: disable=import-outside-toplevel
        spec: Optional[ModuleSpec] = importlib.util.find_spec("pyperclip")  # type: ignore
        if spec:
            import pyperclip  # pylint: disable=import-outside-toplevel # type: ignore
            pyperclip.copy(output_content)  # type: ignore
            logging.debug('Repository structure and contents copied to clipboard')
        else:
            print("Tip: Install 'pyperclip' package to enable automatic clipboard copying:")
            print("     pip install pyperclip")
    except ImportError as e:
        logging.warning(
            'Could not copy to clipboard. You might be running this '
            'script over SSH or without clipboard support.'
        )
        logging.debug('Clipboard copy error: %s', e)
