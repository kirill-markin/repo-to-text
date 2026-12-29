"""Git-compatible .gitignore rule matching using an iterative wildmatch engine."""

from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple
from pathspec import PathSpec


def _ascii_lower(char: str) -> str:
    """Lowercase ASCII uppercase letters only, matching Git's WM_CASEFOLD."""
    return chr(ord(char) + 32) if 'A' <= char <= 'Z' else char


def _ascii_upper(char: str) -> str:
    """Uppercase ASCII lowercase letters only."""
    return chr(ord(char) - 32) if 'a' <= char <= 'z' else char


def _is_ascii_punct(char: str) -> bool:
    code = ord(char)
    return (
        0x21 <= code <= 0x2F
        or 0x3A <= code <= 0x40
        or 0x5B <= code <= 0x60
        or 0x7B <= code <= 0x7E
    )


def _is_ascii_alpha(char: str) -> bool:
    return 'A' <= char <= 'Z' or 'a' <= char <= 'z'


def _is_ascii_digit(char: str) -> bool:
    return '0' <= char <= '9'


def _is_ascii_space(char: str) -> bool:
    return char in {' ', '\t', '\n', '\v', '\f', '\r'}


def _is_ascii_upper_or_fold(char: str, casefold: bool) -> bool:
    return 'A' <= char <= 'Z' or (casefold and 'a' <= char <= 'z')


_POSIX_MATCHERS: Dict[str, Callable[[str, bool], bool]] = {
    'alnum': lambda ch, _cf: _is_ascii_alpha(ch) or _is_ascii_digit(ch),
    'alpha': lambda ch, _cf: _is_ascii_alpha(ch),
    'blank': lambda ch, _cf: ch in {' ', '\t'},
    'cntrl': lambda ch, _cf: ord(ch) <= 0x1F or ord(ch) == 0x7F,
    'digit': lambda ch, _cf: _is_ascii_digit(ch),
    'graph': lambda ch, _cf: 0x21 <= ord(ch) <= 0x7E,
    'lower': lambda ch, _cf: 'a' <= ch <= 'z',
    'print': lambda ch, _cf: 0x20 <= ord(ch) <= 0x7E,
    'punct': lambda ch, _cf: _is_ascii_punct(ch),
    'space': lambda ch, _cf: _is_ascii_space(ch),
    'upper': _is_ascii_upper_or_fold,
    'xdigit': lambda ch, _cf: _is_ascii_digit(ch) or 'a' <= ch <= 'f' or 'A' <= ch <= 'F',
}


def _chars_equal(t_ch: str, p_ch: str, casefold: bool) -> bool:
    """Compare a target char (already lowercased if casefold) against a pattern char."""
    return t_ch == (_ascii_lower(p_ch) if casefold else p_ch)


def _range_matches(prev_ch: str, end_ch: str, t_ch: str, casefold: bool) -> bool:
    """Check whether `t_ch` falls in `[prev_ch-end_ch]` with Git's ASCII casefold rules."""
    if prev_ch <= t_ch <= end_ch:
        return True
    if casefold and 'a' <= t_ch <= 'z':
        return prev_ch <= _ascii_upper(t_ch) <= end_ch
    return False


def _consume_escaped(pattern: str, idx: int) -> Optional[Tuple[str, int]]:
    """Read the character following a backslash inside a bracket expression."""
    if idx + 1 >= len(pattern):
        return None
    return pattern[idx + 1], idx + 2


def _match_posix_token(
    pattern: str,
    idx: int,
    t_ch: str,
    casefold: bool,
) -> Tuple[Optional[bool], int]:
    """Match a POSIX `[:name:]` token starting at `idx`.

    Returns `(None, idx)` when no closing `:]` is found so caller treats `[` literally,
    `(None, -1)` on malformed/unclosed class, or `(bool_matched, next_idx)`.
    """
    close = pattern.find(']', idx + 2)
    if close == -1:
        return None, -1
    if close == idx + 2 or pattern[close - 1] != ':':
        return None, idx
    matcher = _POSIX_MATCHERS.get(pattern[idx + 2:close - 1])
    if matcher is None:
        return None, -1
    return matcher(t_ch, casefold), close + 1


def _consume_range_token(
    pattern: str,
    idx: int,
    prev_ch: str,
    t_ch: str,
    casefold: bool,
) -> Tuple[bool, Optional[str], int]:
    """Consume a `prev-end` range inside `[...]` starting at `-`."""
    idx += 1
    end_ch = pattern[idx]
    if end_ch == '\\':
        esc = _consume_escaped(pattern, idx)
        if esc is None:
            return False, None, -1
        end_ch, next_idx = esc
    else:
        next_idx = idx + 1
    return _range_matches(prev_ch, end_ch, t_ch, casefold), None, next_idx


def _step_char_class_token(
    pattern: str,
    idx: int,
    prev_ch: Optional[str],
    t_ch: str,
    casefold: bool,
) -> Tuple[bool, Optional[str], int]:
    """Process one token inside `[...]`; returns `(token_matched, new_prev_ch, next_idx)`."""
    p_ch = pattern[idx]
    if p_ch == '\\':
        esc = _consume_escaped(pattern, idx)
        if esc is None:
            return False, None, -1
        lit, next_idx = esc
        return _chars_equal(t_ch, lit, casefold), lit, next_idx
    if p_ch == '-' and prev_ch is not None and idx + 1 < len(pattern) and pattern[idx + 1] != ']':
        return _consume_range_token(pattern, idx, prev_ch, t_ch, casefold)
    if p_ch == '[' and idx + 1 < len(pattern) and pattern[idx + 1] == ':':
        posix_res, next_idx = _match_posix_token(pattern, idx, t_ch, casefold)
        if next_idx == -1:
            return False, None, -1
        if posix_res is not None:
            return posix_res, None, next_idx
    return _chars_equal(t_ch, p_ch, casefold), p_ch, idx + 1


def _match_char_class(
    pattern: str,
    start: int,
    t_ch: str,
    pathname: bool,
    casefold: bool,
) -> Tuple[bool, int]:
    """Match a `[...]` character class starting at `start` against `t_ch`."""
    length = len(pattern)
    idx = start + 1
    if idx >= length:
        return False, -1
    negated = pattern[idx] in {'!', '^'}
    if negated:
        idx += 1
        if idx >= length:
            return False, -1
    prev_ch: Optional[str] = None
    matched = False
    first = True
    while idx < length:
        if pattern[idx] == ']' and not first:
            ok = (matched != negated) and not (pathname and t_ch == '/')
            return ok, idx + 1
        first = False
        token_hit, prev_ch, idx = _step_char_class_token(
            pattern, idx, prev_ch, t_ch, casefold
        )
        if idx == -1:
            return False, -1
        if token_hit:
            matched = True
    return False, -1


def _star_info(pattern: str, pi: int, pathname: bool) -> Tuple[int, bool, bool]:
    """Return `(after_stars, match_slash, zero_dir_skip)` for a `*` run at `pi`."""
    p_len = len(pattern)
    after = pi + 1
    while after < p_len and pattern[after] == '*':
        after += 1
    if not pathname:
        return after, True, False
    if after - pi >= 2:
        prev_boundary = pi == 0 or pattern[pi - 1] == '/'
        next_is_slash = after < p_len and pattern[after] == '/'
        next_is_esc_slash = (
            after + 1 < p_len and pattern[after] == '\\' and pattern[after + 1] == '/'
        )
        next_boundary = after == p_len or next_is_slash or next_is_esc_slash
        match_slash = prev_boundary and next_boundary
        return after, match_slash, match_slash and next_is_slash
    return after, False, False


def _advance_non_star(
    pattern: str,
    pi: int,
    t_ch: str,
    pathname: bool,
    casefold: bool,
) -> Optional[int]:
    """Advance past a single non-`*` pattern token if it matches `t_ch`."""
    p_ch = pattern[pi]
    if p_ch == '?':
        return None if (pathname and t_ch == '/') else pi + 1
    if p_ch == '[':
        ok, next_pi = _match_char_class(pattern, pi, t_ch, pathname, casefold)
        return next_pi if ok else None
    if p_ch == '\\':
        if pi + 1 >= len(pattern):
            return None
        return pi + 2 if _chars_equal(t_ch, pattern[pi + 1], casefold) else None
    return pi + 1 if _chars_equal(t_ch, p_ch, casefold) else None


def _push_star_states(
    stack: List[Tuple[int, int, bool]],
    pattern: str,
    text: str,
    state: Tuple[int, int, bool],
    pathname: bool,
) -> None:
    """Push next states for a `*` run in `_wildmatch`."""
    pi, ti, in_star = state
    after, match_slash, zero_dir_skip = _star_info(pattern, pi, pathname)
    if not in_star and zero_dir_skip:
        stack.append((after + 1, ti, False))
    stack.append((after, ti, False))
    if ti < len(text) and (match_slash or text[ti] != '/'):
        stack.append((pi, ti + 1, True))


def _wildmatch(pattern: str, text: str, *, pathname: bool, casefold: bool) -> bool:
    """Iterative, memoized O(|P|*|T|) port of Git's wildmatch.c."""
    p_len = len(pattern)
    t_len = len(text)
    stack: List[Tuple[int, int, bool]] = [(0, 0, False)]
    seen: set[Tuple[int, int, bool]] = set()
    while stack:
        state = stack.pop()
        if state in seen:
            continue
        seen.add(state)
        pi, ti, _ = state
        if pi == p_len:
            if ti == t_len:
                return True
            continue
        if pattern[pi] == '*':
            _push_star_states(stack, pattern, text, state, pathname)
            continue
        if ti == t_len:
            continue
        t_ch = _ascii_lower(text[ti]) if casefold else text[ti]
        next_pi = _advance_non_star(pattern, pi, t_ch, pathname, casefold)
        if next_pi is not None:
            stack.append((next_pi, ti + 1, False))
    return False


def _strip_unescaped_trailing_spaces(line: str) -> str:
    """Strip trailing ASCII spaces unless escaped by an odd number of backslashes."""
    end = len(line)
    while end > 0 and line[end - 1] == ' ':
        bs_count = 0
        pos = end - 2
        while pos >= 0 and line[pos] == '\\':
            bs_count += 1
            pos -= 1
        if bs_count % 2 == 1:
            break
        end -= 1
    return line[:end]


def _has_odd_trailing_backslashes(text: str) -> bool:
    """Return True if `text` ends with an odd number of backslashes."""
    count = 0
    pos = len(text) - 1
    while pos >= 0 and text[pos] == '\\':
        count += 1
        pos -= 1
    return count % 2 == 1


class _GitIgnoreRule(NamedTuple):
    """One compiled .gitignore rule."""

    pattern: bytes
    include: bool
    dir_only: bool
    anchored: bool
    ignore_case: bool
    simple: bool

    def matches(self, path: bytes, basename: bytes) -> bool:
        """Git wildcards consume one byte at a time, including in bracket expressions."""
        target = path if self.anchored else basename
        if self.simple:
            if self.ignore_case:
                target = target.lower()
            if self.pattern.startswith(b'*'):
                return target.endswith(self.pattern[1:])
            return target == self.pattern

        # Latin-1 maps each byte to one character for the string-based state machine.
        return _wildmatch(
            self.pattern.decode('latin-1'),
            target.decode('latin-1'),
            pathname=self.anchored,
            casefold=self.ignore_case,
        )

    def match_file(self, file: str) -> Optional[bool]:
        """PathSpec Pattern-compatible match returning True on hit or None on miss."""
        is_dir = file.endswith('/')
        clean = file.rstrip('/')
        if not clean or (self.dir_only and not is_dir):
            return None
        path = clean.encode('utf-8', 'surrogateescape')
        return True if self.matches(path, path.rpartition(b'/')[2]) else None


def _compile_gitignore_rule(raw_line: str, ignore_case: bool) -> Optional[_GitIgnoreRule]:
    """Parse one line from a .gitignore file (LF/CRLF only, preserving bare CR)."""
    line = raw_line[:-1] if raw_line.endswith('\n') else raw_line
    if line.endswith('\r'):
        line = line[:-1]
    line = _strip_unescaped_trailing_spaces(line)
    if not line or line.startswith('#'):
        return None
    include = True
    if line.startswith('!'):
        include = False
        line = line[1:]
    if not line or line == '/' or _has_odd_trailing_backslashes(line):
        return None
    dir_only = line.endswith('/')
    if dir_only:
        line = line[:-1]
    anchored = '/' in line
    if line.startswith('/'):
        line = line[1:]
    if not line:
        return None
    # A leading star can match any prefix of a basename, but not a path separator.
    literal = line if anchored else line.removeprefix('*')
    simple = not any(char in literal for char in '*?[\\')
    pattern = line.encode('utf-8', 'surrogateescape')
    return _GitIgnoreRule(
        pattern=pattern.lower() if simple and ignore_case else pattern,
        simple=simple,
        include=include,
        dir_only=dir_only,
        anchored=anchored,
        ignore_case=ignore_case,
    )


def _check_patterns(
    patterns: Sequence[Any],
    relative_path: str,
    is_dir: bool,
) -> Tuple[Optional[bool], Optional[int]]:
    """Evaluate compiled rules (or fallback PathSpec patterns) for one entry."""
    path = relative_path.encode('utf-8', 'surrogateescape')
    basename = path.rpartition(b'/')[2]
    for index in reversed(range(len(patterns))):
        rule = patterns[index]
        if isinstance(rule, _GitIgnoreRule):
            if rule.dir_only and not is_dir:
                continue
            if rule.matches(path, basename):
                return rule.include, index
        elif rule.include is not None:
            candidate = f'{relative_path}/' if is_dir else relative_path
            if rule.match_file(candidate) is not None:
                return rule.include, index
    return None, None


class _GitIgnoreBackend:
    """PathSpec-compatible matching backend backed by `_GitIgnoreRule` objects."""

    def __init__(self, patterns: Sequence[Any]) -> None:
        self._patterns = tuple(patterns)

    def match_file(self, file: str) -> Tuple[Optional[bool], Optional[int]]:
        """Match a normalized POSIX path, respecting excluded ancestor directories."""
        is_dir = file.endswith('/')
        clean = file.rstrip('/')
        if not clean:
            return None, None
        slash = clean.find('/')
        while slash != -1:
            ancestor_decision, ancestor_index = _check_patterns(
                self._patterns, clean[:slash], is_dir=True
            )
            if ancestor_decision:
                return True, ancestor_index
            slash = clean.find('/', slash + 1)
        return _check_patterns(self._patterns, clean, is_dir=is_dir)

    def __repr__(self) -> str:
        return f'_GitIgnoreBackend(rules={len(self._patterns)})'


class GitIgnoreRuleSet(PathSpec):
    """PathSpec subclass implementing Git .gitignore matching with embedded case mode."""

    def __init__(
        self,
        patterns: Sequence[Any],
        *,
        backend: Any = None,
        _test_backend_factory: Any = None,
        ignore_case: bool = False,
    ) -> None:
        self._ignore_case = ignore_case
        super().__init__(
            patterns,
            backend=backend,
            _test_backend_factory=_test_backend_factory,
        )

    def __add__(self, other: PathSpec) -> 'GitIgnoreRuleSet':
        if isinstance(other, PathSpec):
            other_ic = other.ignore_case if isinstance(other, GitIgnoreRuleSet) else False
            return GitIgnoreRuleSet(
                [*self.patterns, *other.patterns],
                ignore_case=self._ignore_case or other_ic,
            )
        return NotImplemented

    @property
    def ignore_case(self) -> bool:
        """Return whether these rules match case-insensitively."""
        return self._ignore_case

    @staticmethod
    def _make_backend(name: Any, patterns: Sequence[Any]) -> Any:
        del name
        return _GitIgnoreBackend(patterns)

    @classmethod
    def from_gitignore_lines(
        cls,
        lines: Iterable[str],
        *,
        ignore_case: bool = False,
    ) -> 'GitIgnoreRuleSet':
        """Compile raw .gitignore lines into a `GitIgnoreRuleSet`."""
        rules = [
            rule
            for line in lines
            if (rule := _compile_gitignore_rule(line, ignore_case)) is not None
        ]
        return cls(rules, ignore_case=ignore_case)

    def check_entry(self, relative_path: str, is_dir: bool) -> Optional[bool]:
        """Return True/False/None for a single entry without matching parent directories."""
        return _check_patterns(self.patterns, relative_path, is_dir=is_dir)[0]
