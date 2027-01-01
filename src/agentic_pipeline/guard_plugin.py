"""Pure-local pipeline enforcement for Hermes tool calls.

The plugin deliberately imports only the standard library. Its rules use
synthetic completion evidence supplied by Hermes; they perform no network or
subprocess calls and read only the optional repository manifest. The one
exception is ``push_base``, which no rule calls: the Claude Code hook uses it
to pick a push's diff base and it runs ``gh`` and ``git`` to do so.
"""

from __future__ import annotations

import logging
import ntpath
import os
import re
from pathlib import Path
from typing import Any, Mapping


def unquote(text: str) -> str:
    """Percent-decode a ``file:`` URL part (stdlib ``urllib`` is not imported here)."""
    raw = re.sub(
        rb"%([0-9A-Fa-f]{2})",
        lambda m: bytes([int(m.group(1), 16)]),
        text.encode("utf-8", "surrogateescape"),
    )
    return raw.decode("utf-8", "surrogateescape")

logger = logging.getLogger(__name__)

_RULE_COMPLETION = "G-B2"
_RULE_DEFAULT_BRANCH = "G-A"
_RULE_DATABASE = "G-C"
_RULE_PROFILE_SKILL = "G-D"
_RULE_WORKSPACE_ESCAPE = "G-B3"
_RULE_EVIDENCE = "G-B4"
_RULE_POLL = "G-P"
_RULE_ISSUE_LINKS = "G-I"
# Every rule id this plugin can emit, sorted. tests/test_guard_rule_ids.py keeps
# it equal to the ids assigned to the _RULE_* constants (#335).
RULE_IDS: tuple[str, ...] = (
    "G-A",
    "G-B2",
    "G-B3",
    "G-B4",
    "G-C",
    "G-D",
    "G-E",
    "G-I",
    "G-P",
    "G-Z",
)
_INTERNAL_ERROR = {
    "action": "block",
    "message": "pipeline-guard internal error (fail-closed)",
}
_DEFAULT_BRANCHES = frozenset({"main", "master"})
_DEFAULT_DB_PATTERN = r"(?:^|[_\-.])(?:test|ci)(?:$|[_\-.])"
_PR_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_PR_URL_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)"
)
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_CANONICAL_REQUIRED_CHECKS = (
    "g0-laziness",
    "secrets",
    "db-guard",
    "pr-checklist",
    "supply-chain",
    "decision-citation",
)
_CANONICAL_DECLARED_CHECKS = (
    "lint",
    "typecheck",
    "unit",
    "build",
    "contract-drift",
    "contract-orphans",
    "e2e",
)

_DESTRUCTIVE_SQL_RE = re.compile(
    r"\b(?:DROP\s+(?:DATABASE|SCHEMA|TABLE)|TRUNCATE(?:\s+TABLE)?|CREATE\s+DATABASE)\b",  # db-guard:allow:db-name-unparseable the rule's own detection regex, not SQL
    re.IGNORECASE,
)
_DESTRUCTIVE_CLI_RE = re.compile(
    r"(?:\bmigrate\s+--down\b|\bdb\s+(?:drop|reset)\b|"
    r"\bdb:schema:load\b|\bseed[-_]fake[-_]data\b)",
    re.IGNORECASE,
)
_SQL_IDENTIFIER = r"(?:\"[^\"]+\"|`[^`]+`|\[[^\]]+\]|[A-Za-z0-9_$-]+)"
_SQL_DATABASE_RE = re.compile(
    rf"\b(?:DROP|CREATE)\s+DATABASE\s+(?:IF\s+EXISTS\s+)?({_SQL_IDENTIFIER})",
    re.IGNORECASE,
)
_SQL_SCHEMA_RE = re.compile(
    rf"\bDROP\s+SCHEMA\s+(?:IF\s+EXISTS\s+)?({_SQL_IDENTIFIER})(?:\s+CASCADE)?",
    re.IGNORECASE,
)
_SQL_TABLE_RE = re.compile(
    rf"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?({_SQL_IDENTIFIER})(?:\s+CASCADE)?",
    re.IGNORECASE,
)
_SQL_TRUNCATE_RE = re.compile(
    rf"\bTRUNCATE\s+(?:TABLE\s+)?({_SQL_IDENTIFIER})",
    re.IGNORECASE,
)
_CLI_FLAG_DATABASE_RE = re.compile(
    r"--(?:db|database)(?:=|[ \t]+)([^\s;&|]+)",
    re.IGNORECASE,
)
_CLI_POSITIONAL_DATABASE_RE = re.compile(
    r"\bdb\s+(?:drop|reset)\s+(?!--[\w-]+(?:=|[ \t]))([^\s;&|]+)",
    re.IGNORECASE,
)


def _block(rule_id: str, message: str) -> dict[str, str]:
    directive = {"action": "block", "message": f"[{rule_id}] {message}"}
    logger.warning("pipeline-guard blocked tool call: %s", directive["message"])
    return directive


def _string_map(value: Any) -> dict[str, str]:
    """Read a small YAML subset without importing PyYAML or another package."""
    if not isinstance(value, Mapping):
        return {}
    result: dict[str, str] = {}
    for key, item in value.items():
        if isinstance(item, (Mapping, list, tuple, set)):
            continue
        if item is not None and not isinstance(item, bool):
            result[str(key)] = str(item)
    return result


def _load_manifest() -> dict[str, Any]:
    """Load only ``ci.contract``, ``db_guard.pattern`` and the gates marker."""
    workspace = os.environ.get("HERMES_KANBAN_WORKSPACE", "").strip()  # g0:allow:secrets t_f213080e
    if not workspace:
        return {}
    manifest_path = Path(workspace) / ".apipe" / "pipeline.yaml"
    try:
        lines = manifest_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    try:
        return _minimal_pipeline_yaml(lines)
    except (TypeError, ValueError):
        raise


def _minimal_pipeline_yaml(lines: list[str]) -> dict[str, Any]:
    """Parse the small mapping subset used by the hook.

    Supported forms are indentation-based mappings and scalar values. Flow
    mappings and lists are recognized only where the hook needs their key
    presence. Any ambiguity is an error so the outer hook fails closed.
    """
    result: dict[str, Any] = {}
    section: dict[str, Any] | None = None
    section_name: str | None = None
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if "\t" in line[:indent]:
            raise ValueError("tabs are not supported in the pipeline manifest")
        if indent == 0:
            section = None
            section_name = None
            if ":" not in stripped:
                continue
            key, value = _split_yaml_pair(stripped)
            if value == "":
                section = {}
                section_name = key
                result[key] = section
            else:
                result[key] = _scalar(value)
            continue
        if section is None or section_name is None or ":" not in stripped:
            continue
        key, value = _split_yaml_pair(stripped)
        section[key] = _yaml_marker(value) if key == "gates" else _scalar(value)
    return result


def _split_yaml_pair(value: str) -> tuple[str, str]:
    key, separator, raw = value.partition(":")
    if not separator or not key.strip():
        raise ValueError("expected a key/value mapping")
    return key.strip(), raw.strip()


def _strip_yaml_comment(value: str) -> str:
    quote = ""
    for index, char in enumerate(value):
        if char in {"'", '"'}:
            if quote == char:
                quote = ""
            elif not quote:
                quote = char
        elif char == "#" and not quote and (index == 0 or value[index - 1].isspace()):
            return value[:index].rstrip()
    return value.strip()


def _scalar(value: str) -> str:
    value = _strip_yaml_comment(value)
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _yaml_marker(value: str) -> Any:
    """Represent a gates section as present; its individual commands are unused."""
    if value == "":
        return {}
    if value.startswith("{"):
        return {"__present__": True}
    return {"__present__": True}


def _manifest_contract() -> str:
    ci = _load_manifest().get("ci")
    if isinstance(ci, Mapping):
        value = ci.get("contract")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _db_guard_pattern() -> str:
    db_guard = _load_manifest().get("db_guard")
    if isinstance(db_guard, Mapping):
        value = db_guard.get("pattern")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return _DEFAULT_DB_PATTERN


_BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9._/-]+$")


def _flow_mapping(value: str) -> dict[str, str]:
    """``{ owner: a, default_branch: b }`` -> its scalar pairs; ``{}`` if not one."""
    value = _strip_yaml_comment(value)
    if not (value.startswith("{") and value.endswith("}")):
        return {}
    result: dict[str, str] = {}
    for pair in value[1:-1].split(","):
        key, separator, raw = pair.partition(":")
        if separator and key.strip():
            result[key.strip()] = _scalar(raw.strip())
    return result


def _manifest_default_branch(repo: Path) -> str:
    """``repo.default_branch`` of ``<repo>/.apipe/pipeline.yaml``, or ``""``."""
    try:
        lines = (repo / ".apipe" / "pipeline.yaml").read_text(encoding="utf-8").splitlines()
        section = _minimal_pipeline_yaml(lines).get("repo")
    except (OSError, UnicodeDecodeError, TypeError, ValueError):
        return ""
    if isinstance(section, str):
        section = _flow_mapping(section)
    value = section.get("default_branch") if isinstance(section, Mapping) else None
    if isinstance(value, str) and _BRANCH_NAME_RE.match(value.strip()):
        return value.strip()
    return ""


class PushBaseDecodeError(ValueError):
    """A ref or branch name behind the push base is not UTF-8 (#613): refuse the push."""


def _origin_head_branch(repo: Path) -> str:
    """The branch ``refs/remotes/origin/HEAD`` points at, or ``""``."""
    import subprocess  # push_base only; no rule reaches this

    try:
        out = subprocess.run(
            ["git", "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"],
            cwd=str(repo), capture_output=True, text=True, timeout=20,
            encoding="utf-8",  # strict: the branch name picks the push's diff base
        )
    except UnicodeDecodeError as exc:  # fail closed: the caller refuses the push
        raise PushBaseDecodeError(f"git printed a ref name that is not UTF-8: {exc}") from exc
    except (OSError, subprocess.SubprocessError):
        return ""
    ref = out.stdout.strip()
    if out.returncode != 0 or not ref.startswith("origin/"):
        return ""
    branch = ref.removeprefix("origin/")
    return branch if _BRANCH_NAME_RE.match(branch) else ""


def _pr_base_branch(repo: Path) -> str:
    """The open PR's ``baseRefName`` for the checked-out branch, or ``""``."""
    import subprocess  # push_base only; no rule reaches this

    try:
        out = subprocess.run(
            ["gh", "pr", "view", "--json", "baseRefName", "--jq", ".baseRefName"],
            cwd=str(repo), capture_output=True, text=True, timeout=20,
            encoding="utf-8",  # strict: the base name picks the push's diff base
        )
    except UnicodeDecodeError as exc:  # fail closed: the caller refuses the push
        raise PushBaseDecodeError(f"gh printed a base name that is not UTF-8: {exc}") from exc
    except (OSError, subprocess.SubprocessError):
        return ""
    base = out.stdout.strip()
    return base if out.returncode == 0 and base else ""


def push_base(cwd: str) -> str:
    """The branch a push's diff gates compare against (#307).

    ``APIPE_PUSH_BASE``, else the open PR's base, else the pushed repository's
    manifest ``repo.default_branch``, else ``origin/HEAD``, else ``main``. A
    repository whose default branch is ``master`` has no ``origin/main``, so
    the first push of a new branch (no PR yet) must not assume one.
    """
    explicit = os.environ.get("APIPE_PUSH_BASE", "").strip()
    if explicit:
        return explicit
    repo = Path(cwd)
    return (_pr_base_branch(repo) or _manifest_default_branch(repo)
            or _origin_head_branch(repo) or "main")


def _db_name_allowed(name: str, pattern: str) -> bool:
    try:
        return bool(re.search(pattern, name))
    except re.error:
        return False


_GIT_OPTIONS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                           "--exec-path", "--config-env"}
# Push options whose value may be a separate word. `--force-with-lease`,
# `--signed` and the like take a value only as `--opt=value`, so they are
# plain flags here; treating them as value-taking swallowed `origin`.
_PUSH_OPTIONS_WITH_VALUE = {"--repo", "--push-option", "-o", "--receive-pack", "--exec",
                            "--recurse-submodules"}
_PUSH_ALL_REFS = {"--all", "--mirror", "--branches"}
# Long options of `git push -h` in git 2.43. git accepts any unambiguous prefix
# of a long option, so `--mir` is `--mirror`; an exact match wins over a longer
# option it prefixes (`--force` over `--force-with-lease`).
_GIT_PUSH_LONG_OPTIONS = (
    "--verbose", "--quiet", "--repo", "--all", "--branches", "--mirror", "--delete",
    "--tags", "--dry-run", "--porcelain", "--force",
    "--force-with-lease", "--no-force-with-lease",  # g0:allow:secrets #437 git option names, not credentials
    "--force-if-includes", "--no-force-if-includes",
    "--recurse-submodules", "--no-recurse-submodules",
    "--thin", "--no-thin",
    "--receive-pack", "--exec", "--set-upstream", "--progress", "--prune",
    "--no-verify", "--verify", "--follow-tags", "--no-follow-tags", "--signed",
    "--no-signed", "--atomic", "--no-atomic", "--push-option", "--ipv4", "--ipv6",
    "--help",
)


def _canonical_push_option(token: str) -> str | None:
    """The full long option a ``--x[=value]`` token means, or None when the
    prefix is ambiguous or unknown (callers then act conservatively)."""
    name = token.split("=", 1)[0]
    if name in _GIT_PUSH_LONG_OPTIONS:
        return name
    matches = [option for option in _GIT_PUSH_LONG_OPTIONS if option.startswith(name)]
    if matches:
        return matches[0] if len(matches) == 1 and len(name) > 2 else None
    if name.startswith("--no-") and len(name) > 5:
        # `--no-<opt>` negates a boolean option git does not list; resolve to <opt>.
        positive = _canonical_push_option("--" + name[5:])
        if (positive is not None and positive not in _PUSH_OPTIONS_WITH_VALUE
                and positive not in _PUSH_ALL_REFS):
            return positive
    return None
_GIT_NAMES = {"git", "git.exe", "git.cmd"}
_MAX_NESTING = 3
# The flag after which a shell takes its script as one word. Only that word is
# parsed again: other quoted text (a commit message) is data, not a command.
_SCRIPT_FLAGS = {"-c", "-lc", "-ic", "-Command", "-command", "/c", "/C", "/k", "/K"}


def _join_continuations(command: str, both: bool = False) -> str:
    """Fold line continuations: bash deletes backslash-newline (so ``ma\\<NL>in``
    is ``main``); a PowerShell backtick-newline continues the line.

    The tool is not known here, so a backquote at the end of a line has two
    readings: PowerShell joins the next line to this one; bash opens or closes
    a substitution and the next line is its own command. Joining can hide that
    command (``grep x `<NL>psql ...`` becomes arguments of ``grep``). With
    ``both`` the text is the joined reading, a newline, then the reading where
    the backquote is a line break, so a rule sees the command in either. The
    push checks do not use ``both``: they read the joined text and the text of
    ``_push_readings`` separately, because the plain second reading would
    refuse ``git push origin `<NL> HEAD:x`` in PowerShell, which is a valid
    push.
    """
    text = re.sub(r"\\\r?\n", "", command)
    joined = re.sub(r"`\r?\n", " ", text)
    if not both or joined == text:
        return joined
    return joined + "\n" + re.sub(r"`\r?\n", "\n", text)


def _push_readings(command: str) -> list[str]:
    """The texts a push check examines: the joined reading and, when a line
    ends in a backquote, the reading where bash ends that line.

    Joining can hide a push: a comment line that ends in a backquote swallows
    the next line in the joined reading, and bash runs it. In the second
    reading a line that ends in a backquote is emptied (the joined reading
    holds it, with its continuation), so a push split over a PowerShell
    continuation (``git push origin `<NL> HEAD:x``) is a whole push in the
    first reading and no push in the second. The one exception: a line that
    ends in a backquote and follows a comment line that ends in a backquote
    keeps its text, minus the backquote. The joined reading swallowed that
    line into the comment, so this reading is the only one that sees it; it
    may be a push that itself ends in a backquote. A comment starts at a ``#``
    at the start of a line, after whitespace or directly after an operator
    (``;`` ``&`` ``|`` ``(``), as in bash and PowerShell. A push split over a
    continuation right after such a comment is judged by its first line only,
    as on main (so a refspec-less push there is refused as ambiguous).
    """
    text = re.sub(r"\\\r?\n", "", command)
    joined = re.sub(r"`\r?\n", " ", text)
    if joined == text:
        return [joined]
    lines = text.split("\n")
    second: list[str] = []
    previous_swallowed = False  # the line before is a comment ending in a backquote
    for line in lines:
        stripped = line.rstrip("\r")
        final = stripped.endswith("`")
        if final:
            second.append(stripped[:-1] if previous_swallowed else "")
        else:
            second.append(line)
        previous_swallowed = final and _COMMENT_RE.search(stripped) is not None
    return [joined, "\n".join(second)]


# A `#` that starts a comment: at the start of a line, after whitespace or directly
# after an operator (`echo a;# c`, `true &&# c`, `(# c`).
_COMMENT_RE = re.compile(r"(^|[\s;&|(])#")


def _push_arguments(segment: list[str]) -> list[str] | None:
    """The arguments after ``push`` when this segment runs ``git ... push``.

    ``git`` may appear anywhere in the segment, not only as its first word:
    any launcher (``cmd /c``, ``timeout 60``, ``nice``, ``xargs``, ``wsl``,
    ``!``, ``then``, ``{``) can run it, and enumerating launchers fails open
    on the next one. A quoted ``git`` (commit-message text) is one token with
    spaces in it, so it never matches here.
    """
    for start, word in enumerate(segment):
        if not word.lower().endswith(("git", "git.exe", "git.cmd", "git\"", "git'",
                                      "git.exe\"", "git.exe'", "git.cmd\"", "git.cmd'")):
            continue  # cheap pre-filter before the path check
        if Path(word.strip("\"'")).name.lower() not in _GIT_NAMES:
            continue
        arguments = _arguments_after_push(segment, start + 1)
        if arguments is not None:
            return arguments
    return None


def _arguments_after_push(words: list[str], index: int) -> list[str] | None:
    """Skip git's global options from ``index``; the words after ``push``, if it follows."""
    while index < len(words):
        token = words[index]
        if token in _GIT_OPTIONS_WITH_VALUE:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        break
    if index < len(words) and words[index] == "push":
        return words[index + 1 :]
    return None


class _FromUnsplittable(list[str]):
    """Arguments of a push found in text that could not be split into commands."""


class _UnreadablePush(list[str]):
    """A push that may sit in a part of the text the guard cannot read (no arguments)."""


# `git ... push` in text, with the quotes and backslashes that join words removed.
_HIDDEN_PUSH_RE = re.compile(
    r"(?<![a-z0-9])git(?:\.exe|\.cmd)?(?![a-z0-9]).*?(?<![a-z0-9])push(?![a-z0-9])",
    re.IGNORECASE | re.DOTALL,
)
_HERE_STRING_OPEN_RE = re.compile(r"@(['\"])[ \t]*$")


def _strip_here_strings(text: str) -> str:
    """Drop the bodies of PowerShell here-strings (``@' ... '@``, ``@" ... "@``).

    The opener ends its line and the closer starts a line; the text after the
    closer stays. A here-string with no closer is left alone (nothing is hidden
    by guessing where it ends).
    """
    lines = text.split("\n")
    kept: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        opener = _HERE_STRING_OPEN_RE.search(line.rstrip("\r"))
        closer = None
        if opener:
            wanted = opener.group(1) + "@"
            closer = next((j for j in range(index + 1, len(lines))
                           if lines[j].startswith(wanted)), None)
        if opener is None or closer is None:
            kept.append(line)
            index += 1
            continue
        kept.append(line[:opener.start()] + " " + lines[closer][2:])
        index = closer + 1
    return "\n".join(kept)


def _split_readable(text: str) -> tuple[list[str], str]:
    """``(pieces, rest)``: the text cut at its unquoted separators up to an
    unterminated quote or a trailing backslash; ``rest`` starts there ("" when
    the whole text reads). Comments are cut as bash cuts them."""
    pieces: list[str] = []
    start = index = 0
    size = len(text)
    quote, quote_start = "", 0
    while index < size:
        char = text[index]
        if quote:
            if char == "\\" and quote == '"':
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char == "\\":
            if index + 1 >= size:
                pieces.append(text[start:index])
                return pieces, text[index:]
            index += 2
            continue
        elif char in "'\"":
            quote, quote_start = char, index
        elif char == "#" and (index == 0 or text[index - 1] in _COMMENT_STARTS):
            pieces.append(text[start:index])
            while index < size and text[index] not in _LINE_BREAKS:
                index += 1
            start = index
            continue
        elif char in ";|" or char in _LINE_BREAKS or (
                char == "&" and text[index - 1:index] not in ("<", ">")
                and text[index + 1:index + 2] != ">"):
            pieces.append(text[start:index])
            start = index + 1
        index += 1
    if quote:
        pieces.append(text[start:quote_start])
        return pieces, text[quote_start:]
    pieces.append(text[start:])
    return pieces, ""


def _hides_push(text: str) -> bool:
    """True when ``text`` could hold ``git ... push`` once quoting is read."""
    joined = re.sub(r"""["'\\]""", "", text)  # the shell joins `g"it"` into `git`
    return _HIDDEN_PUSH_RE.search(re.sub(r"[`$()]", " ", joined)) is not None


def _push_segments(text: str) -> tuple[list[list[str]], bool, bool]:
    """``(segments, text did not split, a push may hide in the unreadable part)``.

    Text that does not split (an unbalanced quote, a trailing backslash) is
    read again without the bodies of heredocs and PowerShell here-strings,
    which are data. If it still does not split, each piece up to the bad quote
    is read on its own and only the rest counts as unreadable: it matters only
    when a push could be hidden in it.
    """
    # A here-string's quotes can pair up by accident and swallow the lines after
    # it, so the text is read as written and again without those bodies.
    readings = [text]
    without_here_strings = _strip_here_strings(text)
    if without_here_strings != text:
        readings.append(without_here_strings)
    segments: list[list[str]] = []
    for reading in readings:
        try:
            segments.extend(_command_segments(reading, strict=True))
        except ValueError:
            if reading is readings[-1]:
                segments = []  # the text without here-string bodies decides
                break
    else:
        return segments, False, False
    # Heredoc bodies go first, so the marker line is read once, per piece.
    pieces, rest = _split_readable(_strip_heredoc_bodies(readings[-1]))
    unreadable = bool(rest) and _hides_push(rest)
    if rest and rest.strip() != "\\" and pieces:
        # The command that holds the bad quote has no end: its arguments may run
        # on into the rest, so it is read as one run of words, as it always was.
        tokens = _shell_tokens(pieces.pop() + rest)
        if tokens:
            segments.append(tokens)
    for piece in pieces:
        if not piece.strip():
            continue
        try:
            segments.extend(_command_segments(piece, strict=True))
        except ValueError:
            unreadable = unreadable or _hides_push(piece)
    return segments, True, unreadable


def _push_invocations(command: str, depth: int = 0) -> list[list[str]]:
    """Argument lists of every ``git push`` in a command line.

    The script word a shell is handed (``bash -c "..."``, ``pwsh -Command
    "..."``, ``cmd /c "..."``) is parsed again as a command, a few levels deep.
    Other quoted text, such as a commit message, is data and is not parsed.
    """
    found: list[list[str]] = []
    segments: list[tuple[list[str], bool]] = []
    for text in _push_readings(command):
        readable, unsplittable, unreadable_push = _push_segments(text)
        segments.extend((segment, unsplittable) for segment in readable)
        if unreadable_push:
            found.append(_UnreadablePush())
    for segment, unsplittable in segments:
        arguments = _push_arguments(segment)
        if arguments is not None:
            found.append(_FromUnsplittable(arguments) if unsplittable else arguments)
        if depth < _MAX_NESTING:
            for previous, token in zip(segment, segment[1:]):
                if previous in _SCRIPT_FLAGS and "git" in token and "push" in token:
                    found.extend(_push_invocations(token, depth + 1))
    if depth == 0:
        found.extend(_raw_push_arguments(command))
    return found


# A raw-text pass backs the structural one. Text handed to an interpreter
# (a heredoc piped to `bash`, `eval "..."`, `echo ... | bash`, `bash -ec`,
# PowerShell `iex`) is a command to the shell but data to a tokenizer, and
# enumerating interpreters fails open on the next one. So every `git ... push`
# anywhere in the raw text is evaluated, with no exemptions: deciding which
# spans are inert message text was itself bypassed twice in review (#177), so
# a message that names a push to the default branch is refused, exactly as
# the original `\bgit\s+push\b` rule refused it.
_RAW_SEPARATORS_RE = re.compile(r"[\n;&|]")
# Substitution syntax separates words (`"$(git push ...)"`, backticks).
# A `(` right after `@` is kept (PowerShell `@(...)` must reach the push check).
_RAW_WORD_BREAKS_RE = re.compile(r"[`)$]|(?<!@)\(")
# Quotes and backslashes join: the shell reads `m""ain`, `m'a'in`, `ma\in`
# and `o"rig"in` as `main` and `origin`, so they are deleted, not split on.
_RAW_JOINERS_RE = re.compile(r"""["'\\]""")
_RAW_WINDOW = 32  # words examined after each `git`; keeps the scan linear


_GLUED_GIT_RE = re.compile(r"(?:^|[^a-z0-9])git(?:\.exe|\.cmd)?$")


def _is_git_word(raw: str) -> bool:
    """True when a raw word names git: ``git``, ``g"it"``, ``\\git``, or a path
    ending in ``git``/``git.exe`` (``/usr/bin/git``, ``...\\cmd\\git.exe``).
    ``legit`` is not git, but a word with a non-alphanumeric prefix glued on
    is: ``x='git`` (an assignment later ``eval``-ed), ``'!git`` (an alias),
    ``--exec='git``."""
    unquoted = re.sub(r"""["']""", "", raw)
    basename = re.split(r"[\\/]", unquoted)[-1].lower()
    joined = _RAW_JOINERS_RE.sub("", unquoted).lower()
    return (basename in _GIT_NAMES or joined in _GIT_NAMES
            or bool(_GLUED_GIT_RE.search(joined)))


def _raw_push_arguments(command: str) -> list[list[str]]:
    """Argument lists of every ``git ... push`` in the raw text."""
    found: list[list[str]] = []
    pieces = [piece for reading in _push_readings(command)
              for piece in _RAW_SEPARATORS_RE.split(_RAW_WORD_BREAKS_RE.sub(" ", reading))]
    for piece in pieces:
        raw_words = piece.split()
        # A word that starts with `#` starts a shell comment: the rest of the
        # piece is not part of the command (`git push #c` is a bare push).
        # A quoted `#` is cut too, which only leaves fewer refspecs and so
        # errs toward refusing.
        for cut, word in enumerate(raw_words):
            if _RAW_JOINERS_RE.sub("", word).startswith("#"):
                raw_words = raw_words[:cut]
                break
        words = [_RAW_JOINERS_RE.sub("", word) for word in raw_words]
        for index, raw in enumerate(raw_words):
            if not _is_git_word(raw):
                continue
            arguments = _arguments_after_push(words[index + 1 : index + _RAW_WINDOW], 0)
            if arguments is not None:
                found.append(arguments)
    return found


def _refspec_destination(refspec: str) -> str:
    """The branch a refspec updates on the remote (``+src:dst``, ``:dst``, ``name``).

    git expands a destination of ``heads/x`` to ``refs/heads/x``, so both
    prefixes name the same branch.
    """
    spec = refspec.removeprefix("+")
    destination = spec.split(":", 1)[1] if ":" in spec else spec
    for prefix in ("refs/heads/", "heads/"):
        if destination.startswith(prefix):
            return destination[len(prefix):]
    return destination


def _push_positionals(arguments: list[str]) -> tuple[list[str], bool]:
    """Positional words of a push (remote, refspecs) and whether all refs go."""
    positional: list[str] = []
    repos: list[str] = []  # `--repo <remote>`: git then reads every positional as a refspec
    all_refs = False
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token.startswith("--") and len(token) > 2:
            option = _canonical_push_option(token)
            if option is None or option in _PUSH_ALL_REFS:
                all_refs = True  # ambiguous or unknown: it may cover every ref
            elif option == "--repo":
                if "=" in token:
                    repos.append(token.split("=", 1)[1])
                elif index + 1 < len(arguments):
                    repos.append(arguments[index + 1])
                    index += 2
                    continue
            elif option in _PUSH_OPTIONS_WITH_VALUE and "=" not in token:
                index += 2
                continue
        elif token in _PUSH_OPTIONS_WITH_VALUE:
            index += 2
            continue
        if not token.startswith("-"):
            positional.append(token)
        index += 1
    # Every `--repo` value leads the list like a positional remote, so a repeat
    # naming origin is still seen (git uses the last; erring toward blocking).
    return repos + positional, all_refs


# A word that is not literal text: a backquote, `$( )`, `<( )`, `>( )`, or a
# `$VAR`/`${VAR}`/`$env:X` expansion (a bare `$` is what `$(` leaves in a word).
# #691 adds what the shell expands before git sees the word: a bash brace list
# `{a,b}` or sequence `{a..b}`, a PowerShell `@(`, a glob (`*`, `?`, `[`) and a
# leading `~`. Words are matched after quote removal, so a quoted one is refused
# too (erring toward blocking). `HEAD~1` and `HEAD@{upstream}` stay literal.
_NON_LITERAL_WORD_RE = re.compile(
    r"[`$*?\[]|<\(|>\(|@\(|^~|\{[^{}]*(?:,|\.\.)[^{}]*\}")


def _check_default_branch_push(command: str) -> dict[str, str] | None:
    """Refuse a push that can update ``origin``'s default branch.

    Threat model (#591): an agent, not a hostile human, that writes
    ``git push origin $(...)`` or ``git push origin "$B"`` and so pushes to a
    protected branch without the guard seeing the name. A push whose remote or
    refspec contains a substitution or a variable is therefore refused outright
    (only in the structural reading: message text that merely mentions such a
    push is not widened). Accepted gaps: aliases and git config (``push.default``,
    ``remote.*.push``) set earlier in the session; a script file that runs a push.

    #691 extends the same refusal to brace expansion (``{main,x}``, ``{a..b}``),
    PowerShell ``@(...)``, globs (``*``, ``?``, ``[``) and a leading ``~``: no
    valid ref name contains them and no literal push in the repo uses them.
    Accepted gaps: expansions the guard's word splitter does not surface (an
    ``eval`` or a string built in another command) and a glob hidden by an
    escape the splitter already removed.

    Each ``git push`` in the line is parsed the way git reads it: git's own
    global options (``-C dir``, ``-c k=v``) come before ``push``, push options
    may come before or after the remote, and a refspec's destination is what
    lands on the remote (``+main``, ``HEAD:main``, ``x:refs/heads/main``,
    ``x:heads/main`` and ``:main`` all update main). If an option's value is
    miscounted, ``origin`` is still found among the positional words, so the
    rule errs toward blocking.
    """
    for arguments in _push_invocations(command):
        if isinstance(arguments, _UnreadablePush):
            continue  # _check_unreadable_push refuses it, after the rules that name it
        cause =(" The command has text the guard cannot split into commands (most "
                 "likely an unbalanced quote or a trailing backslash); run the push "
                 "in a separate command."
                 if isinstance(arguments, _FromUnsplittable) else "")
        positional, all_refs = _push_positionals(arguments)
        if any(_NON_LITERAL_WORD_RE.search(word) for word in positional):
            return _block(
                _RULE_DEFAULT_BRANCH,
                "refused a git push whose remote or refspec is not literal text (a "
                "substitution or variable can expand to main, HEAD:main or --all without "
                "the guard seeing it); write both literally, for example "
                "`git push origin HEAD:refs/heads/<branch>`." + cause,
            )
        if "origin" in positional:
            refspecs = positional[positional.index("origin") + 1 :]
        elif not positional:
            refspecs = []
        else:
            continue  # an explicit other remote
        if all_refs:
            return _block(
                _RULE_DEFAULT_BRANCH,
                "refused a git push of every branch to origin, which includes the default "
                "branch; push your feature branch and open a PR.",
            )
        if not refspecs:
            return _block(
                _RULE_DEFAULT_BRANCH,
                "refused an ambiguous git push to origin without an explicit non-default "
                "refspec; use `git push origin HEAD:refs/heads/<feature>` and open a PR."
                + cause,
            )
        for refspec in refspecs:
            branch = _refspec_destination(refspec)
            if branch in _DEFAULT_BRANCHES or (branch == "HEAD" and ":" not in refspec):
                return _block(
                    _RULE_DEFAULT_BRANCH,
                    f"refused a git push targeting origin/{branch}; push your feature branch "
                    "and open a PR (for example `git push origin HEAD:refs/heads/feat/x`).",
                )
    return None


def _check_unreadable_push(command: str) -> dict[str, str] | None:
    """Refuse a command whose unreadable part (an unbalanced quote, a trailing
    backslash) could hold a push. It runs after the rules that read the text
    (a target outside the workspace is refused as such); this one catches the rest."""
    if any(isinstance(arguments, _UnreadablePush) for arguments in _push_invocations(command)):
        return _block(
            _RULE_DEFAULT_BRANCH,
            "refused a command that may hide a git push: part of the text cannot be split "
            "into commands (most likely an unbalanced quote or a trailing backslash); "
            "run the push in a separate command.",
        )
    return None


def _shell_tokens(value: str, escapes: bool = True) -> list[str]:
    value = _shorten_long_words(value)
    try:
        # comments are cut by _logical_lines, as bash does
        return _split_line(_comment_free(value, escapes), escapes, punctuation=False)
    except ValueError:
        return value.split()


# G-C reads SQL words in data as if they ran (#308): an issue body passed on a
# quoted heredoc, or a grep pattern. Such text is set aside only when every
# command the line runs is in this list of commands that do not execute their
# input. Anything else (a DB client, a shell, an interpreter, xargs, an unknown
# script, a line that does not tokenize) keeps the whole text under check.
_INERT_COMMANDS = frozenset({
    "grep", "egrep", "fgrep", "rg", "ag", "ack", "findstr", "select-string", "sls",
    "git", "gh", "cat", "echo", "printf", "tee", "head", "tail", "wc", "sort",
    "uniq", "cut", "tr", "less", "more", "diff", "ls", "cd", "pwd", "true",
    "false", "jq", "mkdir", "touch", "get-content", "write-output", "set-content",
    "out-file", "add-content",
})
_SEARCH_COMMANDS = frozenset({
    "grep", "egrep", "fgrep", "rg", "ag", "ack", "findstr", "select-string", "sls",
})
# Command or process substitution runs whatever it encloses, quoted or not.
_SUBSTITUTION_RE = re.compile(r"\$\(|`|<\(|>\(")
_HEREDOC_MARKER_RE = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_]\w*)\1")


def _line_tokens(line: str) -> list[str]:
    """One line's shell tokens; raises ``ValueError`` when it does not tokenize."""
    import shlex

    lexer = shlex.shlex(line, posix=True, punctuation_chars=_SHELL_PUNCTUATION)
    lexer.whitespace_split = True
    lexer.commenters = ""  # bash and shlex disagree on `#` inside a word
    return list(lexer)


def _split_heredocs(command: str) -> tuple[str, list[tuple[bool, str]]]:
    """``(text without heredoc bodies, [(delimiter quoted, body), ...])``.

    A ``<<`` counts only when it is its own token (not inside quotes) and is
    the only one on its line; anything else raises ``ValueError``. Ending a
    body on a stripped line ends it no later than bash would.
    """
    kept: list[str] = []
    bodies: list[tuple[bool, str]] = []
    terminator, quoted, body = "", False, []
    for line in command.split("\n"):
        if terminator:
            if line.strip() == terminator:
                bodies.append((quoted, "\n".join(body)))
                terminator, body = "", []
            else:
                body.append(line)
            continue
        kept.append(line)
        if "<<" not in line:
            continue
        operators = [t for t in _line_tokens(_shorten_long_words(line)) if "<<" in t]
        markers = list(_HEREDOC_MARKER_RE.finditer(line))
        if operators != ["<<"] or len(markers) != 1:
            if operators or markers:
                raise ValueError("heredoc not recognised")
            continue
        if line.rstrip().endswith(("\\", "`")):
            # The command continues on the next line, which bash reads before
            # the body starts; joining that is not worth getting wrong.
            raise ValueError("heredoc marker on a continued line")
        quoted, terminator = bool(markers[0].group(1)), markers[0].group(2)
    if terminator:  # bash reads an unterminated body to the end of input
        bodies.append((quoted, "\n".join(body)))
    return "\n".join(kept), bodies


# Search options known not to run anything. Some search options do run a
# command (`rg --pre`, `rg --hostname-bin`, `git grep -O`), so an option not
# listed here keeps the whole line under check: an allowlist, not a denylist.
# Every ASCII letter and digit except the ones some search tool treats as an
# option that runs a command (`git grep -O`) or that no tool here documents.
_INERT_SEARCH_SHORT = frozenset(
    char for char in map(chr, range(48, 123)) if char.isalnum()
) - frozenset("koDJKOQWXY")
_INERT_SEARCH_LONG = frozenset({
    "--",
    "--line-number",
    "--ignore-case",
    "--smart-case",
    "--case-sensitive",
    "--fixed-strings",
    "--word-regexp",
    "--line-regexp",
    "--invert-match",
    "--only-matching",
    "--count",
    "--files-with-matches",
    "--files",
    "--recursive",
    "--hidden",
    "--no-ignore",
    "--glob",
    "--iglob",
    "--type",
    "--type-not",
    "--context",
    "--after-context",
    "--before-context",
    "--max-count",
    "--regexp",
    "--extended-regexp",
    "--perl-regexp",
    "--basic-regexp",
    "--include",
    "--exclude",
    "--exclude-dir",
    "--color",
    "--colour",
    "--no-heading",
    "--heading",
    "--with-filename",
    "--no-filename",
    "--null",
    "--json",
    "--multiline",
    "--max-depth",
    "--follow",
    "--text",
    "--binary",
    "--no-messages",
    "--quiet",
    "--silent",
    "--cached",
    "--untracked",
    "--no-index",
    "--full-name",
    "--and",
    "--or",
    "--not",
    "--all-match",
    "--threads",
    "--sort",
    "--max-columns",
    "--trim",
    "--vimgrep",
    "--stats",
    "-pattern",
    "-path",
    "-literalpath",
    "-simplematch",
    "-casesensitive",
    "-context",
    "-list",
    "-allmatches",
    "-notmatch",
    "-raw",
    "-quiet",
    "-encoding",
    "-include",
    "-exclude",
    "-culture",
    "-noemphasis",
})


def _inert_search_option(word: str) -> bool:
    name = word.split("=", 1)[0].lower()
    if name in _INERT_SEARCH_LONG:
        return True
    if word.startswith("--") or "=" in word:
        return False
    return len(word) > 1 and all(char in _INERT_SEARCH_SHORT for char in word[1:])


def _command_name(word: str) -> str:
    name = re.split(r"[/\\]", word)[-1].lower()
    for suffix in (".exe", ".cmd", ".bat"):
        name = name.removesuffix(suffix)
    return name


def _git_subcommand(arguments: list[str]) -> str:
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word in _GIT_OPTIONS_WITH_VALUE:
            index += 2
        elif word.startswith("-"):
            index += 1
        else:
            return word
    return ""


def _executed_segments(text: str) -> list[list[str]]:
    """Commands of ``text``, with redirect operands removed; ``ValueError`` if untokenizable."""
    segments: list[list[str]] = []
    for line in _shorten_long_words(text).splitlines():
        current: list[str] = []
        skip_next = False
        for token in _line_tokens(line):
            if token and all(char in _SHELL_PUNCTUATION for char in token):
                if any(char in token for char in ";|()\n") or not any(c in token for c in "<>"):
                    if current:
                        segments.append(current)
                    current, skip_next = [], False
                else:  # a redirect: its operand is a file name, not a command word
                    skip_next = True
                continue
            if skip_next:
                skip_next = False
                continue
            current.append(token)
        if current:
            segments.append(current)
    return segments


# `git` and `gh` are inert (their heredoc is data) only for subcommands known
# not to run another program with the heredoc as stdin. `git bisect run`,
# `git submodule foreach`, `git rebase -x`, `gh extension exec`, git `!`
# aliases and gh extensions do run one. An allowlist, not a denylist: aliases
# and extensions look like unknown subcommands, and a denylist fails open on
# the next executing one (#457).
_GIT_INERT_SUBCOMMANDS = frozenset({
    "commit", "tag", "notes", "hash-object", "apply", "log", "show", "diff",
    "status", "grep", "cat-file", "mktree", "commit-tree", "check-ignore",
    "check-attr", "rev-parse", "branch", "add", "push", "fetch", "ls-files",
    "ls-tree", "blame", "shortlog", "describe", "config",
})
_GH_INERT_SUBCOMMANDS = frozenset({"issue", "pr", "release", "gist", "api", "label", "repo"})
_GH_REPO_INERT = frozenset({"view", "list", "create"})


def _git_inert(arguments: list[str]) -> bool:
    sub = _git_subcommand(arguments)
    if sub not in _GIT_INERT_SUBCOMMANDS:
        return False
    # `git config --edit` starts an editor.
    return not (sub == "config" and any(word in ("--edit", "-e") for word in arguments))


def _gh_inert(arguments: list[str]) -> bool:
    words = [word for word in arguments if not word.startswith("-")]
    if not words or words[0] not in _GH_INERT_SUBCOMMANDS:
        return False
    # Every `gh pr` subcommand is allowed: none runs a user-chosen program.
    if words[0] == "repo":
        return len(words) > 1 and words[1] in _GH_REPO_INERT
    return True


def _executed_text(command: str) -> str | None:
    """The text a database rule should judge, or ``None`` to judge all of it.

    Heredoc bodies (whose delimiter is quoted, or which hold no substitution)
    and the arguments of a search command are data. They are dropped only when
    every command on the line is in ``_INERT_COMMANDS``: ``cat <<EOF | psql``
    or ``grep ... | psql`` still has its SQL judged.
    """
    try:
        outside, bodies = _split_heredocs(command)
        segments = _executed_segments(_join_continuations(outside, both=True))
    except ValueError:
        return None
    pieces: list[str] = []
    for segment in segments:
        index = _command_index(segment)
        if index >= len(segment):
            pieces.append(" ".join(segment))
            continue
        name = _command_name(segment[index])
        arguments = segment[index + 1:]
        if name not in _INERT_COMMANDS:
            return None
        if name == "git" and any(
            word.startswith(("-c", "--config", "--exec-path")) for word in arguments
        ):
            return None  # `git -c alias.x='!cmd'` runs a shell command
        if name == "git" and not _git_inert(arguments):
            return None
        if name == "gh" and not _gh_inert(arguments):
            return None
        search = name in _SEARCH_COMMANDS or (
            name == "git" and _git_subcommand(arguments) == "grep"
        )
        if not search:
            pieces.append(" ".join(segment))
            continue
        if not all(_inert_search_option(word) for word in arguments if word.startswith("-")):
            return None  # e.g. rg --pre/--hostname-bin, git grep -O run a command
        kept = [word for word in arguments if _SUBSTITUTION_RE.search(word)]
        pieces.append(" ".join(segment[: index + 1] + kept))
    for quoted, body in bodies:
        if not quoted and _SUBSTITUTION_RE.search(body):
            pieces.append(body)
    return "\n".join(pieces)


_GUARD_CONFIG_INERT_COMMANDS = _INERT_COMMANDS - {"git", "gh"}


def _heredoc_data_outside(command: str) -> str | None:
    """The command text minus its heredoc bodies, when the bodies are only data.

    ``None`` (judge the whole command) unless the command splits cleanly,
    every command outside the bodies is in ``_INERT_COMMANDS`` (so none reads
    its stdin as a program), and each body is quoted or holds no substitution.
    """
    try:
        outside, bodies = _split_heredocs(command)
        segments = _executed_segments(_join_continuations(outside, both=True))
    except ValueError:
        return None
    for quoted, body in bodies:
        if not quoted and _SUBSTITUTION_RE.search(body):
            return None
    for segment in segments:
        index = _command_index(segment)
        if index >= len(segment):
            continue
        name = _command_name(segment[index])
        # git and gh can run a program that reads stdin (`git bisect run`,
        # `git submodule foreach`, `git rebase -x`, aliases, `gh extension
        # exec`), so they are not inert for this rule.
        if name not in _GUARD_CONFIG_INERT_COMMANDS:
            return None
    if _GUARD_CONFIG_TEXT_RE.search(outside):
        return None  # a protected path outside the bodies: judge the whole command
    return outside


def _check_database(command: str) -> dict[str, str] | None:
    if not (_DESTRUCTIVE_SQL_RE.search(command) or _DESTRUCTIVE_CLI_RE.search(command)):
        return None
    executed = _executed_text(command)
    if executed is not None:
        command = executed
        if not (_DESTRUCTIVE_SQL_RE.search(command) or _DESTRUCTIVE_CLI_RE.search(command)):
            return None
    names = [
        match.group(1)
        for pattern in (
            _SQL_DATABASE_RE,
            _SQL_SCHEMA_RE,
            _SQL_TABLE_RE,
            _SQL_TRUNCATE_RE,
        )
        for match in pattern.finditer(command)
    ]
    for pattern in (
        _CLI_FLAG_DATABASE_RE,
        _CLI_POSITIONAL_DATABASE_RE,
    ):
        names.extend(match.group(1) for match in pattern.finditer(command))
    if not names:
        return _block(
            _RULE_DATABASE,
            "refused a destructive database operation whose target could not be parsed; "
            "state the database name explicitly and use a name matching test|ci.",
        )
    pattern = _db_guard_pattern()
    if not all(_db_name_allowed(_unquote(name), pattern) for name in names):
        return _block(
            _RULE_DATABASE,
            f"refused destructive database operation for {', '.join(map(_unquote, names))}; "
            f"the database name must match {pattern}. Use a dedicated test|ci database.",
        )
    return None


def _unquote(identifier: str) -> str:
    if len(identifier) >= 2 and (
        (identifier[0] == identifier[-1] == '"')
        or (identifier[0] == identifier[-1] == "`")
        or (identifier[0] == identifier[-1] == "]")
    ):
        return identifier[1:-1]
    return identifier


_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _on_windows() -> bool:
    """The platform seam: True when paths and quoting are read the Windows way.

    Called at each decision (never cached) so a test can force the Windows reading
    on any host.
    """
    return os.name == "nt"


def _looks_like_path(token: str) -> bool:
    """A remote NAME is a bare word; anything path-shaped addresses the filesystem."""
    # Accepted gap: a remote spelled `o:x` is read as a drive path here. Windows git
    # reads a one-letter `X:` prefix as a drive too, so the rare false positive only
    # affects a remote name git itself cannot use.
    if _on_windows() and ("\\" in token or _DRIVE_RE.match(token) or token in (".", "..")):
        # A bare `..` is the parent: the escape reading of `.\.` yields exactly that.
        return True
    if token.lower().startswith("file:"):
        return True
    return token.startswith(("/", "./", "../", "~")) or "/" in token


_SHELL_PUNCTUATION = "();<>|&\n"
_SHELL_SEPARATORS = {
    "&&", "||", "|&", ";", ";;", ";&", "|", "&", "(", ")", "<", ">", "<<", ">>", "<<<", "\n",
}
# Words that wrap a command rather than being one; the real command follows them.
_COMMAND_WRAPPERS = {"command", "env", "exec", "nohup", "sudo", "time"}
_ENV_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _strip_heredoc_bodies(command: str) -> str:
    """Drop heredoc bodies: a body is stdin data, never a command word."""
    terminator = ""
    kept: list[str] = []
    for line in command.split("\n"):
        if terminator:
            if line.strip() == terminator:
                terminator = ""
            continue
        kept.append(line)
        # `<<<` is a here-string (its word is data on this line), not a heredoc.
        marker = re.search(r"(?<!<)<<(?!<)-?\s*['\"]?([A-Za-z_]\w*)['\"]?", line)
        if marker:
            terminator = marker.group(1)
    return "\n".join(kept)


# shlex builds each token by repeated string concatenation, so its cost grows
# with the square of one word's length (a 1 MB word took ~20 s). A run of plain
# word characters this long is shortened before tokenizing. The run excludes
# every character with shell meaning AND the path characters `/` and `.`, so
# a path is never cut: cutting `./`*300 + `../outside` or
# `<pad>/profiles/x/skills/` changes where it points (#177 round 8). Only
# path-free runs (base64, tokens, padding, flag clusters) shrink, and they keep
# their first _LONG_WORD_KEEP characters, every distinct character of the rest
# (a flag cluster's meaning is its set of letters: `-<a*600>t` keeps its `t`,
# #177 round 9) and their last _LONG_WORD_TAIL characters.
# A path built from tiny segments still reaches shlex whole; its cost is
# bounded by _MAX_COMMAND_CHARS.
_LONG_WORD_RE = re.compile(r"""[^\s;&|<>()'"`\\$#/.]{512,}""")
_LONG_WORD_KEEP = 256
_LONG_WORD_TAIL = 64
# A command larger than this is refused rather than checked: the checks are
# super-linear on some shapes, and a hook that times out does not block. Most
# shapes take a few seconds at the cap; deep `a/a/a/...` paths can take longer
# in path resolution (as on origin/main), still far inside the hook timeout.
_MAX_COMMAND_CHARS = 256 * 1024
_RULE_SIZE = "G-Z"


# shlex also merges a run of punctuation into one token, with the same
# quadratic cost; no shell operator is longer than a few characters.
_LONG_PUNCTUATION_RE = re.compile(r"([;&|<>()])\1{8,}")


def _shorten_run(run: str) -> str:
    middle = run[_LONG_WORD_KEEP:-_LONG_WORD_TAIL]
    return (run[:_LONG_WORD_KEEP] + "".join(sorted(set(middle)))
            + run[-_LONG_WORD_TAIL:])


def _shorten_long_words(command: str) -> str:
    command = _LONG_PUNCTUATION_RE.sub(lambda m: m.group(0)[:8], command)
    return _LONG_WORD_RE.sub(lambda m: _shorten_run(m.group(0)), command)


_LINE_BREAKS = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85  ")
_COMMENT_STARTS = frozenset(" \t;&|()") | _LINE_BREAKS


_ANSI_C_SIMPLE = {
    "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n",
    "r": "\r", "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?",
}
_HEX_DIGITS = frozenset("0123456789abcdef")
_OCT_DIGITS = frozenset("01234567")


def _ansi_c_word(body: str) -> str:
    """The body of a ``$'...'`` quote as an equivalent POSIX single-quoted word.

    Escapes are decoded the way bash does, so a target such as ``$'\\x2fout'``
    reads as ``/out`` and not as a relative path. An escape that is not
    recognised stays as written, as in bash. A decoded NUL ends the string.
    """
    out: list[str] = []
    index, size = 0, len(body)
    while index < size:
        char = body[index]
        if char != "\\" or index + 1 >= size:
            out.append(char)
            index += 1
            continue
        nxt = body[index + 1]
        index += 2
        if nxt in _ANSI_C_SIMPLE:
            out.append(_ANSI_C_SIMPLE[nxt])
        elif nxt in "xuU":
            limit = {"x": 2, "u": 4, "U": 8}[nxt]
            end = index
            while end < size and end - index < limit and body[end].lower() in _HEX_DIGITS:
                end += 1
            if end == index:
                out.append("\\" + nxt)
            else:
                value = int(body[index:end], 16)
                if value > 0x10FFFF:
                    out.append("\\" + nxt)
                else:
                    out.append(chr(value))
                    index = end
        elif nxt in _OCT_DIGITS:
            end = index - 1
            while end < size and end - (index - 1) < 3 and body[end] in _OCT_DIGITS:
                end += 1
            out.append(chr(int(body[index - 1:end], 8) & 0xFF))
            index = end
        elif nxt == "c" and index < size:
            out.append(chr(ord(body[index]) & 0x1F))
            index += 1
        else:
            out.append("\\" + nxt)
    text = "".join(out)
    if "\x00" in text:
        text = text[: text.index("\x00")]
    return "'" + text.replace("'", "'\"'\"'") + "'"


# Threat model for the scanner below and everything built on it: the attacker is
# an agent writing a shell command that bash will run. The guard must not read
# as data what bash runs as a command (a comment, a quoted word, a `$'...'`
# word, a `#` inside a word are each decided here exactly as bash decides them,
# and no lexer is left to decide them differently), and anything ambiguous
# (an unterminated quote of any kind) refuses.
def _logical_lines(text: str, escapes: bool) -> list[str] | None:
    """Split ``text`` into lines, but not at a newline inside quotes.

    One linear left-to-right scan. Outside quotes a ``#`` that starts a word
    begins a comment up to the line break (quotes in it are ignored) and the
    comment text is removed from the returned lines; a ``#`` inside a word is
    ordinary. With ``escapes`` a backslash escapes the next character
    (backslash-newline is a continuation, not a break). An unquoted ``$'`` opens
    an ANSI-C quote, where a backslash escapes the next character and an
    unescaped ``'`` ends it; each such word is rewritten as a POSIX
    single-quoted word so shlex reads the same token boundaries as bash. That
    holds for ``escapes=False`` too: ANSI-C escaping is bash's own, independent
    of the Windows backslash-as-path reading, and ``$'...'`` is bash-only syntax
    that a cmd or PowerShell path does not use. Returns ``None`` when the text
    ends inside a quote, so the caller treats it exactly as unbalanced.
    """
    lines: list[str] = []
    buf: list[str] = []
    start = 0
    quote = ""
    index = 0
    size = len(text)
    while index < size:
        char = text[index]
        if quote == "'":
            if char == "'":
                quote = ""
        elif quote == '"':
            if escapes and char == "\\":
                index += 1
            elif char == '"':
                quote = ""
        elif escapes and char == "\\":
            index += 1
            if text.startswith("\r\n", index):
                index += 1
        elif char == "$" and text.startswith("'", index + 1):
            end = index + 2
            while end < size and text[end] != "'":
                end += 2 if text[end] == "\\" else 1
            if end >= size:
                return None
            buf.append(text[start:index])
            buf.append(_ansi_c_word(text[index + 2:end]))
            index = end
            start = end + 1
        elif char == "'" or char == '"':
            quote = char
        elif char == "#" and (index == 0 or text[index - 1] in _COMMENT_STARTS):
            buf.append(text[start:index])
            while index + 1 < size and text[index + 1] not in _LINE_BREAKS:
                index += 1
            start = index + 1
        elif char in _LINE_BREAKS:
            buf.append(text[start:index])
            lines.append("".join(buf))
            buf = []
            if text.startswith("\r\n", index):
                index += 1
            start = index + 1
        index += 1
    if quote:
        return None
    tail = "".join(buf) + text[start:]
    if tail:
        lines.append(tail)
    return lines


def _comment_free(text: str, escapes: bool) -> str:
    """``text`` with comments cut and ANSI-C words rewritten; ``ValueError`` if unbalanced."""
    lines = _logical_lines(text, escapes)
    if lines is None:
        raise ValueError("No closing quotation")
    return "\n".join(lines)


_SHLEX_SKIP_RE = re.compile(r"[ \t\r\n]*")
_SHLEX_PUNCT_RUN_RE = re.compile(r"[();<>|&]+")
# One run of word characters: everything that is not whitespace, punctuation,
# a quote or (with escapes) a backslash.
_SHLEX_WORD_RUN_RE = {
    True: re.compile(r"""[^ \t\r\n();<>|&'"\\]+"""),
    False: re.compile(r"""[^ \t\r\n();<>|&'"]+"""),
}
_SHLEX_PLAIN_WORD_RUN_RE = {
    True: re.compile(r"""[^ \t\r\n'"\\]+"""),
    False: re.compile(r"""[^ \t\r\n'"]+"""),
}
_SHLEX_DQ_STOP_RE = re.compile(r'["\\]')


def _split_line(line: str, escapes: bool, punctuation: bool = True) -> list[str]:
    """Tokens ``shlex.shlex(line, posix=True, punctuation_chars=_SHELL_PUNCTUATION)``
    yields with ``whitespace_split``, no commenters and, without ``escapes``,
    ``escape = escapedquotes = ""``; ``ValueError`` where shlex raises it.
    With ``punctuation=False`` shlex has no ``punctuation_chars``: ``a;b`` is
    one word.

    shlex grows a token by one-character string concatenation, so a long quoted
    argument costs the square of its length. This scans quoted spans and word
    runs in bulk and joins each token once, with the same token boundaries.
    """
    tokens: list[str] = []
    index = 0
    size = len(line)
    word_run = (_SHLEX_WORD_RUN_RE if punctuation else _SHLEX_PLAIN_WORD_RUN_RE)[escapes]
    stops = _SHELL_PUNCTUATION if punctuation else ""
    while True:
        index = _SHLEX_SKIP_RE.match(line, index).end()  # type: ignore[union-attr]
        if index >= size:
            return tokens
        if line[index] in stops:
            run = _SHLEX_PUNCT_RUN_RE.match(line, index)
            tokens.append(run.group())  # type: ignore[union-attr]
            index = run.end()  # type: ignore[union-attr]
            continue
        parts: list[str] = []
        while index < size:
            char = line[index]
            if char in " \t\r\n" or char in stops:
                break
            if char == "'" or (char == '"' and not escapes):
                end = line.find(char, index + 1)
                if end < 0:
                    raise ValueError("No closing quotation")
                parts.append(line[index + 1:end])
                index = end + 1
            elif char == '"':
                index += 1
                while True:
                    stop = _SHLEX_DQ_STOP_RE.search(line, index)
                    if stop is None:
                        raise ValueError("No closing quotation")
                    parts.append(line[index:stop.start()])
                    index = stop.end()
                    if stop.group() == '"':
                        break
                    if index >= size:
                        raise ValueError("No escaped character")
                    if line[index] not in '\\"':
                        parts.append("\\")
                    parts.append(line[index])
                    index += 1
            elif char == "\\" and escapes:
                if index + 1 >= size:
                    raise ValueError("No escaped character")
                parts.append(line[index + 1])
                index += 2
            else:
                run = word_run.match(line, index)
                parts.append(run.group())  # type: ignore[union-attr]
                index = run.end()  # type: ignore[union-attr]
        tokens.append("".join(parts))


def _command_segments(
    command: str, escapes: bool = True, strict: bool = False
) -> list[list[str]]:
    """Split a command line into one token list per command.

    Quoting has to be resolved before a word can be called a command word: a
    ``git`` or ``cd`` inside a commit message is data, and this repo's own
    commits talk about both.

    ``escapes=False`` makes the backslash an ordinary character: the reading of a
    Windows path with backslash separators, which POSIX parsing would mangle.
    """
    command = _shorten_long_words(command)
    try:
        tokens: list[str] = []
        # A newline is a command separator, but shlex eats it as whitespace:
        # tokenize line by line so `cd /out\n git status` is two commands.
        lines = _logical_lines(_strip_heredoc_bodies(command), escapes)
        if lines is None:
            raise ValueError("No closing quotation")
        for line in lines:
            # Split on whitespace and shell punctuation only: a word such as
            # `C:/Windows` or `HEAD:main` must stay one token. Comments are
            # already cut by _logical_lines.
            line_tokens = _split_line(line, escapes)
            if line_tokens:
                tokens.extend(line_tokens)
                tokens.append("\n")
    except ValueError:
        if strict:
            raise
        # Unbalanced quotes: one opaque segment, so a later real target still counts.
        return [_shell_tokens(command, escapes)]
    segments: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token in _SHELL_SEPARATORS:
            if current:
                segments.append(current)
            current = []
        else:
            current.append(token)
    if current:
        segments.append(current)
    return segments


def _command_index(segment: list[str]) -> int:
    """Index of the command a segment runs, past env assignments and wrappers."""
    index = 0
    while index < len(segment):
        token = segment[index]
        if _ENV_ASSIGNMENT_RE.match(token) or token in _COMMAND_WRAPPERS:
            index += 1
            while index < len(segment) and segment[index].startswith("-"):
                index += 1
            continue
        break
    return index


def _git_targets(command: str) -> list[tuple[str, str]]:
    """Return ``(condition, target)`` for git invocations that name a filesystem target."""
    # On Windows a backslash is a path separator for cmd/PowerShell but an escape for
    # Git Bash, and the command text does not say which shell runs it. Read it both
    # ways and check every target either reading yields: ambiguity refuses (fail
    # closed). The POSIX reading alone is what runs elsewhere.
    # The no-escape reading runs first so the escape reading can be compared with it.
    readings = (False, True) if _on_windows() else (True,)
    seen: set[tuple[str, str]] = set()
    targets: list[tuple[str, str]] = []
    plain: set[str] = set()  # targets of the no-escape (Windows path) reading
    for escapes in readings:
        try:
            segments = _command_segments(command, escapes, strict=True)
            broken = False
            extra: list[tuple[str, str]] = []
        except ValueError:
            segments = _command_segments(command, escapes)
            broken = True
            extra = [] if _quotes_balance(command, escapes) else _piece_targets(command, escapes)
        for condition, target in [*_git_targets_of(segments, escapes), *extra]:
            # An unbalanced quote leaves a target half-tokenized (`git -C "/out`
            # reads as the relative `"/out`), so a target that still carries a
            # quote character cannot be resolved: it is refused, not guessed.
            if broken and _QUOTE_RE.search(target):
                condition = _UNBALANCED_CONDITION
            if not escapes:
                plain.add(target)
            elif _emulating_windows() and _is_unescaped_path_spelling(target, plain):
                continue
            found = (condition, target)
            if found not in seen:
                seen.add(found)
                targets.append(found)
    return targets


_PATH_BACKSLASH_RE = re.compile(r"\\(?=[\w.])")


def _is_unescaped_path_spelling(target: str, plain: set[str]) -> bool:
    """True when ``target`` is only the escape reading of a Windows path spelling.

    ``C:\\ws\\sub`` read with escapes is ``C:wssub``, a path nobody typed. On a
    POSIX host that emulates Windows, such a target is skipped when the no-escape
    reading already yielded a spelling whose every backslash precedes a name
    character (``\\ ``, ``\\"`` and other real escapes keep the target checked).
    Native Windows keeps both readings unfiltered.
    """
    if ".." in re.split(r"[\\/]", target):
        # Stripping joined `.\.` into a real parent step the typed spelling lacks:
        # keep the target checked (fail closed).
        return False
    return any(
        "\\" in raw
        and raw.replace("\\", "") == target
        and len(_PATH_BACKSLASH_RE.findall(raw)) == raw.count("\\")
        for raw in plain
    )


def _piece_targets(command: str, escapes: bool) -> list[tuple[str, str]]:
    """Targets of a command whose quotes do not balance, read piece by piece.

    An unbalanced quote earlier in the line swallows a later git segment
    (``echo " ; git -C /out status``). The text is cut at every separator
    character, quoted or not, and each piece is read on its own: a piece that
    reads is checked as usual, and a piece that names git but cannot be read is
    refused. A piece without git (``echo don't``) is harmless data. Only used
    when the whole text does not balance; a quote spanning lines does.
    """
    targets: list[tuple[str, str]] = []
    text = _strip_heredoc_bodies(_join_continuations(command, both=True))
    for piece in re.split(r"[;&|\n]+", text):
        try:
            inner = _command_segments(piece, escapes, strict=True)
        except ValueError:
            if _GIT_BOUNDARY_RE.search(piece):
                targets.append((_UNBALANCED_CONDITION, piece.strip()[:80]))
            continue
        targets.extend(_git_targets_of(inner, escapes))
    return targets


def _quotes_balance(command: str, escapes: bool) -> bool:
    """True when the whole text (newlines as plain whitespace) tokenizes."""
    try:
        _split_line(
            _comment_free(_strip_heredoc_bodies(_shorten_long_words(command)), escapes),
            escapes,
            punctuation=False,
        )
    except ValueError:
        return False
    return True


_GIT_BOUNDARY_RE = re.compile(
    r"(?<![A-Za-z0-9])git(?:\.exe|\.cmd)?(?![A-Za-z0-9])", re.IGNORECASE
)
_QUOTE_RE = re.compile(r"""["']""")
_UNBALANCED_CONDITION = "git target with an unbalanced quote"
_GIT_COMMAND_NAMES = frozenset({"git", "git.exe", "git.cmd"})


def _is_git_command(word: str) -> bool:
    """``git``, ``git.exe`` or ``git.cmd``, with or without a path prefix (either separator)."""
    return re.split(r"[\\/]", word.lower())[-1] in _GIT_COMMAND_NAMES


_SCRIPT_FLAG_RE = re.compile(r"^-[A-Za-z]*c$")
_SCRIPT_WORDS = {"-command", "/c", "/k", "/r", "eval", "iex", "invoke-expression"}
_GIT_WORD_RE = re.compile(r"git", re.IGNORECASE)


def _script_tokens(segment: list[str]) -> list[str]:
    """Words a shell, ``cmd`` or PowerShell will parse again as a command line."""
    return [
        token
        for previous, token in zip(segment, segment[1:])
        if previous.lower() in _SCRIPT_WORDS or _SCRIPT_FLAG_RE.match(previous)
    ]


def _git_targets_of(
    segments: list[list[str]], escapes: bool = True, depth: int = 0
) -> list[tuple[str, str]]:
    commands = [
        (index, segment)
        for segment in segments
        if (index := _command_index(segment)) < len(segment)
    ]
    words = [segment[index].lower() for index, segment in commands]
    targets: list[tuple[str, str]] = []
    for segment in segments:
        # A launcher (`call`, `start "" git`, `cmd /c`, `xargs`, `sudo`, ...) can sit
        # before git, and listing launchers fails open on the next one, so git is
        # looked for at any position in the segment.
        for position, word in enumerate(segment):
            if _is_git_command(word):
                targets.extend(_git_arguments_targets(segment[position + 1 :]))
        # A script word handed to a shell is a command line of its own.
        for script in _script_tokens(segment):
            if not _GIT_WORD_RE.search(script):
                continue
            if depth >= _MAX_NESTING:
                targets.append((_UNBALANCED_CONDITION, script))
                continue
            try:
                inner = _command_segments(script, escapes, strict=True)
            except ValueError:
                targets.append((_UNBALANCED_CONDITION, script))
                continue
            targets.extend(_git_targets_of(inner, escapes, depth + 1))
    for (index, segment), word in zip(commands, words):
        if word == "cd" and (
            any(_is_git_command(w) for w in words)
            # The unbalanced-quote fallback is one opaque segment: `cd "x && git status`.
            or any(_is_git_command(t) for t in segment)
        ):
            target = next((t for t in segment[index + 1 :] if _looks_like_path(t)), "")
            if target:
                targets.append(("git after cd", target))
    return targets


def _git_arguments_targets(arguments: list[str]) -> list[tuple[str, str]]:
    targets: list[tuple[str, str]] = []
    for position, token in enumerate(arguments):
        if token == "-C" and position + 1 < len(arguments):
            targets.append(("git -C", arguments[position + 1]))
    verb = next((i for i, token in enumerate(arguments) if token == "push"), None)
    if verb is not None:
        for token in arguments[verb + 1 :]:
            if token.startswith("-"):
                continue
            if _looks_like_path(token):
                targets.append(("git push destination", token))
            break
    return targets


_MSYS_DRIVE_RE = re.compile(r"^/([A-Za-z])(?=/|$)")


def _msys_drive_path(target: str, windows: bool) -> str:
    """Git Bash spells ``C:/x`` as ``/c/x``; on Windows only, give the drive form.

    On POSIX ``/c/x`` is a real directory, so it is left alone. ``/mnt/c/...`` is
    WSL's spelling and WSL runs POSIX Python, where it is a real path too.
    """
    if not windows:
        return target
    match = _MSYS_DRIVE_RE.match(target)
    if match is None:
        return target
    return f"{match.group(1).upper()}:/{target[match.end():].lstrip('/')}"


def _file_url_path(target: str, windows: bool) -> str:
    """The filesystem path a ``file:`` URL names; any other target is returned as is.

    ``file:///x`` and ``file://localhost/x`` are ``/x`` (``file:///C:/x`` is
    ``C:/x`` on Windows). Any other host names a network share (``//host/x``),
    which is outside every workspace. ``file:x`` and ``file:/x`` are plain paths.
    """
    if target[:5].lower() != "file:":
        return target
    rest = target[5:]
    if not rest.startswith("//"):
        return unquote(rest)
    authority, slash, tail = rest[2:].partition("/")
    path = unquote(slash + tail)
    if windows and re.fullmatch(r"[A-Za-z][:|]", authority):
        # `file://C:/x` (one slash too few): Windows and browsers read the drive as
        # a drive, not as the host `C:` of a network share.
        return authority[0] + ":" + path
    if authority.lower() in ("", "localhost"):
        if windows and re.match(r"^/[A-Za-z]:", path):
            path = path[1:]
        return path
    return "//" + unquote(authority) + path


def _emulating_windows() -> bool:
    """The Windows reading is forced on a POSIX host (the test seam)."""
    return _on_windows() and os.name != "nt"


def _nt_contains(workspace: Path, target: str) -> tuple[str, bool]:
    """Resolve ``target`` against ``workspace`` with ntpath rules, on strings.

    Both separators count, a drive or UNC path is absolute, ``..`` is folded and
    the comparison is case-folded with a component boundary. A POSIX workspace has
    no drive, so any drive or UNC target is outside. Accepted gap: symlinks are
    not resolved here; native Windows (os.name == "nt") keeps the real resolve.
    """
    raw = _file_url_path(target, True)
    raw = os.path.expanduser(_msys_drive_path(raw, True))
    base = str(workspace)
    drive, rest = ntpath.splitdrive(raw)
    if drive or rest[:1] in ("\\", "/"):
        full = raw  # drive-qualified, UNC or rooted: absolute
    else:
        full = ntpath.join(base, raw)
    resolved = ntpath.normpath(full)
    norm = ntpath.normcase(resolved)
    root = ntpath.normcase(ntpath.normpath(base))
    prefix = root if root.endswith("\\") else root + "\\"
    return resolved, norm == root or norm.startswith(prefix)


def _resolve_target(workspace: Path, target: str) -> Path:
    target = _file_url_path(target, _on_windows())
    path = Path(os.path.expanduser(_msys_drive_path(target, _on_windows())))
    return path if path.is_absolute() else workspace / path


def _widen_to_project(workspace: Path) -> Path:
    """Widen a worktree workspace to the project checkout named by CLAUDE_PROJECT_DIR.

    The Claude adapter sets the workspace to the git toplevel of the shell's cwd, so
    inside ``<project>/.worktrees/x`` the sibling worktrees and the main checkout look
    like escapes. When the (resolved) workspace lies inside the project toplevel, the
    project toplevel becomes the boundary; it never grows beyond it. Unset, empty,
    missing or unrelated: the workspace is returned unchanged. No subprocess: the
    toplevel is the nearest ancestor of the resolved project dir holding ``.git``.

    No ancestor with ``.git`` means no checkout to widen to (#326): the workspace is
    returned unchanged, not the bare project dir. A ``.git`` found at a filesystem
    root, at the home directory or above it is a stray repository (a dotfiles repo,
    a drive-root ``.git``), not the project: it would make a whole home directory or
    drive the workspace, so it does not widen either.
    """
    raw = os.environ.get("CLAUDE_PROJECT_DIR", "").strip()
    if not raw:
        return workspace
    try:
        project = Path(os.path.expanduser(_msys_drive_path(raw, _on_windows()))).resolve()
        if not project.is_dir():
            return workspace
        top = next((c for c in (project, *project.parents) if (c / ".git").exists()), None)
        if top is None or _too_broad_to_widen(top):
            return workspace
        project = top
    except (OSError, RuntimeError, ValueError):
        return workspace
    return project if workspace.is_relative_to(project) else workspace


def _too_broad_to_widen(top: Path) -> bool:
    """A filesystem root, the home directory, or a directory above the home directory."""
    if top == top.parent:
        return True
    try:
        home = Path(os.path.expanduser("~")).resolve()
    except (OSError, RuntimeError):
        return False
    return top == home or top in home.parents


def _check_workspace_escape(command: str) -> dict[str, str] | None:
    """Refuse a git command aimed outside the worker's own workspace.

    ``workspace_kind=dir`` legitimately points at a shared clone, so a work tree
    at the workspace is not itself the violation: only a target that resolves out
    of the workspace is.
    """
    workspace = os.environ.get("HERMES_KANBAN_WORKSPACE", "").strip()  # g0:allow:secrets t_f213080e
    if not workspace or not re.search(r"\bgit\b", command, re.IGNORECASE):
        return None
    root = Path(workspace)
    if not (root / ".git").exists():
        # Not a clone: there is no repository to escape from (the scratch case).
        return None
    inside = _widen_to_project(root.resolve())
    for condition, target in _git_targets(command):
        if condition == _UNBALANCED_CONDITION:
            return _block(
                _RULE_WORKSPACE_ESCAPE,
                f"refused {target!r}: the command has an unbalanced quote or a script nested "
                "too deeply to read, so the git target cannot be resolved against the "
                "worker workspace. Quote the path completely.",
            )
        if _emulating_windows():
            resolved, within = _nt_contains(inside, target)
        else:
            resolved = _resolve_target(inside, target).resolve()
            within = resolved.is_relative_to(inside)
        if not within:
            hint = ""
            if (condition == "git after cd" and not os.path.isabs(target)
                    and not target.startswith("~")
                    and not re.match(r"^(?:[A-Za-z]:|/[A-Za-z](?:/|$))", target)):
                hint = (" A relative cd is resolved against the workspace root, not against "
                        "an earlier cd in the same command (that cd may fail); use an "
                        "absolute path or `git -C <absolute-dir>`.")
            return _block(
                _RULE_WORKSPACE_ESCAPE,
                f"refused {condition} {target!r}: it resolves to {resolved}, outside the "
                f"worker workspace {inside}. Run git against the workspace clone, or ask the "
                "planner for a card whose workspace is that directory." + hint,
            )
    # ponytail: known ceilings, all fail-open, none of them observed in practice.
    #   - not parsed (#218, accepted): `powershell -EncodedCommand`, backticks and
    #     `$(...)` substitutions, `python -c "os.system(...)"`, shell variables, and
    #     the `GIT_DIR` / `-c core.worktree` overrides.
    #   - native-Windows filesystem semantics (symlinks, case, 8.3 short names) are
    #     only confirmed on a Windows host; the forced reading on POSIX
    #     (`_on_windows` seam) models the parse and ntpath path arithmetic only.
    #   - a target behind an unexpanded shell variable (`git -C "$DIR"`, `cd "$DIR"`)
    #     resolves as a literal `$DIR`; upgrade with os.path.expandvars/os.environ.
    #   - `-c core.worktree=/outside` and --git-dir/--work-tree/GIT_DIR env overrides
    #     are not parsed; upgrade by scanning `-c` and `--git-dir`/`--work-tree` values.
    #   - `cd /outside && git -C /workspace ...` is refused even though the git target
    #     is in-workspace: the cd did change where the command runs. Deliberate; keep it
    #     unless a real in-workspace command of that shape shows up.
    #   - a work tree reached through a symlinked parent compares resolved paths only.
    #   Closed (#319): a mid-word `#` is no longer a comment for any lexer, and
    #   `$'...'` words are scanned as bash scans them. Still open: an ANSI-C
    #   escape that decodes differently from bash's locale-dependent handling
    #   (`\x` bytes above 0x7f are read as code points).
    return None


def _check_stated_evidence(args: Mapping[str, Any]) -> dict[str, str] | None:
    """Refuse a ``done`` that states nothing, on the local-only / no-contract path.

    Evidence is ``summary``, else ``result`` (the tool's documented fallback) —
    mirrors the install's own ``_gate_empty_completion``, which accepts either.
    """
    for field in ("summary", "result"):
        value = args.get(field)
        if isinstance(value, str) and value.strip():
            return None
    # ponytail: a non-empty summary of any length proves nothing about the work;
    # score it (length, changed files, evidence keys) when a repeatable quality
    # floor is worth the false positives.
    return _block(
        _RULE_EVIDENCE,
        "refused a completion with no stated evidence: summary (or result) is empty or "
        "whitespace-only on a local-only/no-contract card. State what changed and how it was "
        "verified; independent verification is the reviewer's job.",
    )


def _check_completion(args: Mapping[str, Any]) -> dict[str, str] | None:
    if not os.environ.get("HERMES_KANBAN_TASK", "").strip():
        return None
    contract = _manifest_contract()
    if not contract or contract == "local-only":
        return _check_stated_evidence(args)
    repo_contract = _PR_URL_RE.fullmatch(contract)
    if repo_contract:
        contract = repo_contract.group(1)
    if not _PR_REPO_RE.fullmatch(contract):
        return _block(
            _RULE_COMPLETION,
            f"cannot validate completion contract {contract!r}; expected OWNER/REPO.",
        )
    metadata = args.get("metadata")
    if not isinstance(metadata, Mapping):
        metadata = {}
    if metadata.get("ci_pending") is True:
        wait_plan = metadata.get("ci_wait_plan")
        if isinstance(wait_plan, str) and wait_plan.strip():
            return None
        return _block(
            _RULE_COMPLETION,
            "ci_pending requires a non-empty ci_wait_plan; record the wait cadence and "
            "heartbeat duty while CI runs.",
        )
    expected = (
        "exact-head evidence: metadata {pr: <n>, head_sha: <current PR head sha>, "
        "contract: \"<OWNER/REPO>\"} matching the current PR head; required check names "
        f"must use canonical names: {', '.join(_CANONICAL_REQUIRED_CHECKS)}; declared: "
        f"{', '.join(_CANONICAL_DECLARED_CHECKS)}"
    )
    changed_files = metadata.get("changed_files", [])
    needs_workflow_approval = _touches_enforcement_config(changed_files)
    if needs_workflow_approval and metadata.get("workflows_change_approved") is not True:
        return _block(
            _RULE_COMPLETION,
            "changed_files touches .github/workflows/** or the manifest gates: section; "
            "record workflows_change_approved: true after the out-of-band approval, then "
            f"provide {expected}.",
        )
    if metadata.get("contract") != contract:
        return _block(_RULE_COMPLETION, f"missing or mismatched contract; provide {expected}.")
    number = metadata.get("pr")
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        return _block(_RULE_COMPLETION, f"pr must be a positive integer; provide {expected}.")
    head_sha = metadata.get("head_sha")
    if not isinstance(head_sha, str) or not _SHA_RE.fullmatch(head_sha):
        return _block(_RULE_COMPLETION, f"head_sha must be a 40-character Git SHA; provide {expected}.")
    current_head = _current_pr_head(number)
    if current_head is None:
        # Outside a CI PR event there is no trusted local current-head source.
        # The board's completion_contract performs the authoritative exact-head
        # check immediately after this deterministic evidence-format gate.
        return None
    if current_head != head_sha:
        return _block(
            _RULE_COMPLETION,
            f"head_sha {head_sha} is stale; current PR head is {current_head}. Commit/push "
            f"fixes, wait for required checks, then provide {expected}.",
        )
    if needs_workflow_approval and metadata.get("workflows_change_approved") is not True:
        return _block(
            _RULE_COMPLETION,
            "workflows_change_approved: true is required after workflow/gates changes.",
        )
    return None


# User-extension code and config run inside the pipeline; changing them needs
# the owner's approval like workflows do. Own copy: the plugin is standalone.
_EXTENSION_DIRS = (".apipe/roles/", ".apipe/steps/", ".apipe/extensions/")


def _touches_enforcement_config(changed_files: Any) -> bool:
    if isinstance(changed_files, str):
        changed_files = [changed_files]
    if not isinstance(changed_files, (list, tuple, set)):
        return False
    for path in changed_files:
        normalized = str(path).replace("\\", "/")
        while normalized.startswith("./"):
            normalized = normalized[2:]
        if normalized.startswith(".github/workflows/"):
            return True
        if normalized.startswith(_EXTENSION_DIRS):
            return True
        if normalized in {".apipe/pipeline.yaml", ".apipe/pipeline.yml"}:
            return True
    return False


def _current_pr_head(number: int) -> str | None:
    """Return a trusted PR head when the host is running the PR's CI event.

    Standard GitHub Actions variables are host-supplied context, not network
    I/O. Local workers do not have them; in that case the platform's native
    ``completion_contract`` performs the authoritative exact-head check after
    this lightweight evidence-format gate.
    """
    ref = os.environ.get("GITHUB_REF", "")
    if ref not in {f"refs/pull/{number}/head", f"refs/pull/{number}/merge"}:
        return None
    head_sha = os.environ.get("GITHUB_SHA", "").strip().lower()
    return head_sha if _SHA_RE.fullmatch(head_sha) else None


# Tools that put caller-supplied bytes at a caller-named path. A rule wired
# into one of them only is a rule the others walk past, so the whole set is
# named here and `test_dispatch_reaches_the_rule_for_every_write_tool` asserts
# each one is actually routed.
_SKILL_WRITE_TOOLS = frozenset(
    {"write_file", "patch", "edit_file", "str_replace_editor"}
)

# A profile's installed copies live under <root>/profiles/<name>/{skills,plugins}/.
# Both trees are the mechanism's output and neither is an edit surface: the
# skills tree was the parent card's defect, and the plugins tree sat outside
# the rule for two unrelated reasons -- this pattern stopped at ``skills/``,
# and the manifest had no plugin row at all. The trailing tree segment is the
# boundary: a profile's memories, sessions, caches and state.db are its own
# working state, not installs, and guarding them would make the profile
# unusable.
_PROFILE_SKILL_PATH_RE = re.compile(
    r"(?<![\w-])profiles/[^/\s]+/(?:skills|plugins)(?:/|$)"
)

# A plugin may keep its own scratch below its own directory, and that subtree
# is working state, not an install. The carve-out is anchored to the profile's
# plugin tree -- the ``cache`` segment has to sit below
# ``profiles/<name>/plugins/<plugin>/`` -- and is never a substring test: by
# substring, ``profiles/<name>/plugins/cache/<file>`` (a plugin literally named
# cache, which IS an install) would be exempted, and so would any real install
# that happens to live under a directory named cache, which on this host is one
# `TMPDIR` away. A candidate carrying a ``..`` segment gets no carve-out,
# because ``.../cache/../x`` names a file outside the cache it reads as being
# inside.
_PROFILE_PLUGIN_CACHE_RE = re.compile(
    r"(?<![\w-])profiles/[^/\s]+/plugins/[^/\s]+/(?:[^/\s]+/)*cache(?:/|$)"
)

# A data flush through the shell (`>`, `>>`) names its destination inline, so
# it is matched by pattern. It is checked over the WHOLE command, across every
# stage, because it is not tied to a writer program: `sed -n 1,10p IN > OUT`
# writes through the redirect the moment OUT is the thing being protected,
# which is why a read-only sed with a redirect onto the profile tree is still
# a writer.
_SHELL_SKILL_WRITERS = (
    re.compile(r"(?<![\w>])>{1,2}(?!&)\s*\"?'?([^\s\"'|;]+)"),
)

# Writers whose destination is a *file argument* are read from the token
# stream instead of by pattern: a pattern cannot say which argument that is
# (`sed -i s/a/b/ /path` and `cp -t DIR SRC` differ in which operand is the
# thing being written, and both shapes' wrong-side guesses walked past a rule
# that read as correct). Each is parsed by its own manual semantics, below.
#
# `sed` is treated as a writer ONLY when the stage carries an in-place arm
# (`-i`, `--in-place[=SUFFIX]`, packed short clusters like `-is/a/b/`)
# and GNU's `-i~` suffix form). A sed with no in-place arm cannot modify
# its file argument, and the read-only probe a reviewer runs against the
# profile copy (`sed -n 1,10p <copy>`) must stay usable.
#
# `tee`'s default semantics *are* write, so it is unconditionally a writer
# (`tee -a` appends, the same class of difference as `>>`, which is already
# blocked).
_TOKEN_WRITERS = frozenset({"sed", "tee", "cp"})

# cp's dest-first arm: `-t DEST`, `-tDEST`, `--target-directory[=DEST]`
# name the destination; every remaining operand is a source. Without that
# arm the destination is the LAST operand (the GNU/BSD dest-last form).
#
# Short flags pack into one cluster (`-at DEST`, `-rtDEST`), so the arm is
# found by scanning the cluster's bytes rather than by an exact `-t` token.
# GNU getopt's cluster rule: a letter that takes an argument swallows the
# REST of its own token as that argument, so `-S`/`-b`/`-Z` end the scan
# before a later `t` (e.g. `-St.bak` is `-S t.bak`, not a target-directory).
_CP_DEST_LONG = "--target-directory"
_CP_DEST_SHORT = "t"
_CP_CLUSTER_ARG_SHORT = "SbZ"

# A command is a sequence of pipelines; each stage is an independent writer.
_COMMAND_SEPARATORS = re.compile(r"[|;&\n]+|&&|\|\|")

# Commands that write profile skill copies ON PURPOSE. The mechanism is the
# documented path for delivering a skill; refusing it would make the guard
# block its own remedy, which is a worse defect than the one it closes. The
# carve-out is anchored PER STAGE in `_stage_is_mechanism`, not by a substring
# of the whole command: a compound command that names the mechanism and then
# hand-writes a profile copy is exactly the shape a substring match wrongly
# exempts.
_MECHANISM_COMMAND = "scripts/sync-skills.sh"
_MECHANISM_BASENAME = "sync-skills.sh"
_MECHANISM_INTERPRETERS = frozenset({"bash", "sh", "dash", "ksh", "zsh", "source", "."})

_SKILL_WRITE_REFUSAL = (
    "refused a hand write to a profile's installed copy: {path}. "
    "Installed skills and plugins are the mechanism's output, not an edit "
    "surface -- a profile-local edit exists in no commit and is overwritten "
    "by the next sync, and it is the direction the drift check cannot see. "
    "Edit the source and run the mechanism instead: change `skills/<name>/` "
    "or `plugins/<name>/` in the repository, declare the destination in "
    "`.apipe/skills-to-profiles.tsv` (a profile with no row is never "
    "delivered or checked), then run `bash scripts/sync-skills.sh`. If this "
    "belongs in the repository, say so and open a card for it -- do not "
    "promote a local edit into an unvetted artifact. To bypass deliberately, "
    "set PIPELINE_GUARD_DISABLE=1."
)


def _check_profile_skill_write(
    *, command: str = "", path: Any = None
) -> dict[str, str] | None:
    """Block a hand write to a profile's installed skill or plugin copy.

    Two entry shapes: a write tool naming a ``path``, and a shell command
    whose writer names one. The rule is evaluated per command stage: the
    mechanism carve-out protects only the stage whose own command words are
    the mechanism, never a later stage that merely shares the command line
    with it. The refusal names the mechanism because a bare "no" leaves the
    caller with no way through, and a guard that blocks legitimate work is
    only tolerable if it says what to do instead.
    """
    if not command and not isinstance(path, str):
        return None

    for candidate in _profile_skill_targets(command=command, path=path):
        return _block(_RULE_PROFILE_SKILL, _SKILL_WRITE_REFUSAL.format(path=candidate))
    return None


def _profile_skill_targets(*, command: str, path: Any) -> list[str]:
    """Every path in this call that lands inside a profile's install tree."""
    if isinstance(path, str) and _is_profile_skill_path(path):
        return [path]
    if not command:
        return []

    return [
        target
        for target in dict.fromkeys(_shell_write_targets(command))
        if _is_profile_skill_path(target)
    ]


def _shell_write_targets(command: str) -> list[str]:
    """Every destination the shared write detection finds in a shell command."""
    found: list[str] = []
    # The redirect arm runs over the whole command, across every stage: a
    # redirect is not tied to a writer program, so even a read-only stage
    # whose redirect lands on the profile tree is a writer through it.
    for pattern in _SHELL_SKILL_WRITERS:
        for match in pattern.finditer(command):
            found.extend(_write_targets(match))
    for stage in _COMMAND_SEPARATORS.split(command):
        found.extend(_stage_write_targets(stage))
    return found


def _write_targets(match: re.Match[str]) -> list[str]:
    """The destination a redirect match names (group 1)."""
    return [match.group(1)]


def _stage_write_targets(stage: str) -> list[str]:
    """File arguments every token-stream writer in this stage names.

    Splitting on the pipeline/sequence separators first is what makes this
    sound: `cp` at the end of one stage is a different writer from `sed -i`
    at the start of the next, and a stage that never names a writer
    contributes nothing.

    The mechanism carve-out is anchored per stage: only a stage whose own
    command words invoke the mechanism is exempt, so a compound command that
    names the mechanism and then hand-writes is still evaluated stage by
    stage.
    """
    tokens = _shell_tokens(stage)
    if not tokens:
        return []
    if _stage_is_mechanism(tokens):
        return []
    writer = Path(tokens[0]).name
    if writer not in _TOKEN_WRITERS:
        return []
    if writer == "sed":
        return _sed_write_targets(tokens)
    if writer == "cp":
        return _cp_write_targets(tokens)
    return [token for token in tokens[1:] if not token.startswith("-")]


def _stage_is_mechanism(tokens: list[str]) -> bool:
    """True only when THIS stage's command words are the mechanism.

    Deliberately a token-level check, not a substring of the command: a
    stage that merely mentions the mechanism later (or after a separator)
    is not the mechanism.
    """
    lead = Path(tokens[0]).name
    if lead == _MECHANISM_BASENAME:
        return True
    interpreter = lead in _MECHANISM_INTERPRETERS
    if not interpreter:
        return False
    for token in tokens[1:]:
        if token.startswith("-"):
            continue
        if Path(token).name == _MECHANISM_BASENAME or _MECHANISM_COMMAND in token:
            return True
        # The interpreter's own script argument ends the interpreter words.
        break
    return False


# sed has one in-place arm; everything else a stage can carry is compatible
# with it. The byte after `i` distinguishes the bare flag from the packed
# forms: `-is…` (GNU treats the rest as the suffix), `-i~`, `-ie`, all name
# the same in-place writer, and so do `--in-place` and `--in-place=SUFFIX`.
def _sed_has_inplace_arm(tokens: list[str]) -> bool:
    for token in tokens[1:]:
        if token == "--":
            break
        if token.startswith("--in-place"):
            return True
        if token.startswith("-i") and not token.startswith("--"):
            return True
    return False


def _sed_write_targets(tokens: list[str]) -> list[str]:
    """sed file arguments, or nothing when the stage cannot write in place.

    Without the in-place arm sed is read-only: it cannot modify its file
    argument, and blocking it would refuse the exact read-only probe a
    reviewer runs against a profile copy. With the in-place arm the script
    and the file arguments are both conservatively collected: the packed
    shapes (`-is/a/b/ FILE`) also put the script inside a flag token, and
    over-collecting a script token that is not a profile path is harmless
    because the profile-path filter discards it.
    """
    if not _sed_has_inplace_arm(tokens):
        return []
    return [token for token in tokens[1:] if not token.startswith("-")]


def _cp_write_targets(tokens: list[str]) -> list[str]:
    """cp's destination per its own operand grammar.

    With the dest-first arm (`-t DEST`, `-tDEST`, `--target-directory[=DEST]`)
    the flagged directory is the destination and every other operand is a
    source. The short arm is read from the packed cluster: the `t` may sit
    inside `-at`, and the byte after it is the DIR when present, else the
    next token is. Without the arm the destination is the last operand
    (dest-last). The old pattern modeled only dest-last and captured the
    SOURCE on the dest-first shape.
    """
    operands: list[str] = []
    dest: str | None = None
    index = 1
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            operands.extend(tokens[index + 1 :])
            break
        if token.startswith("--"):
            if token == _CP_DEST_LONG and index + 1 < len(tokens):
                dest = tokens[index + 1]
                index += 1
            elif token.startswith(_CP_DEST_LONG + "="):
                dest = token[len(_CP_DEST_LONG) + 1 :]
            index += 1
            continue
        if token.startswith("-") and len(token) > 1:
            # A single-dash token is a cluster of short flags. Scan its bytes:
            # `t` names the destination, and a letter that takes an argument
            # ends the cluster (its own argument is the rest of the token).
            cluster = token[1:]
            for position, letter in enumerate(cluster):
                if letter == _CP_DEST_SHORT:
                    remainder = cluster[position + 1 :]
                    if remainder:
                        dest = remainder
                    elif index + 1 < len(tokens):
                        dest = tokens[index + 1]
                        index += 1
                    break
                if letter in _CP_CLUSTER_ARG_SHORT:
                    break
            index += 1
            continue
        operands.append(token)
        index += 1
    if dest is None:
        if not operands:
            return []
        dest = operands[-1]
    return [dest]


def _is_profile_skill_path(candidate: str) -> bool:
    """True for an installed-copy path, false for a review worktree.

    Both shapes are decided by the same anchored patterns rather than by a
    substring: an install is `profiles/<name>/{skills,plugins}/...`, and a
    review worktree is `profiles/<name>/cache/scratch/...`, whose trees belong
    to a checkout and are never loaded by the profile. A `cache/scratch` test
    for "anywhere in the string" would exempt a real install whose ancestor
    directory happened to be named that -- which is exactly what happened
    here while this rule was being written, because this host's TMPDIR is
    itself a scratch directory. The one deliberate carve-out, a plugin's own
    cache, is anchored the same way, and a path that walks back out of it with
    `..` is refused the carve-out.
    """
    normalized = str(candidate).replace("\\", "/").strip("\"'")
    if ".." not in normalized.split("/") and _PROFILE_PLUGIN_CACHE_RE.search(normalized):
        return False
    return bool(_PROFILE_SKILL_PATH_RE.search(normalized))


# --- G-E: the files that configure the guard ---------------------------------
#
# Threat model: an agent in the session's workspace tries to switch off or
# redirect its own guard by editing the files Claude Code reads it from
# (`.claude/settings.json`, `.claude/settings.local.json`, `.mcp.json`,
# `.claude/hooks/**`) or the installed role definitions (`.claude/agents/**`;
# editing qa-judge's instructions is the same self-weakening path). The owner,
# or `apipe install claude` run outside the session, changes them.
# Accepted gaps (also listed in docs/install-claude.md): user- and
# enterprise-level Claude Code settings (outside the repo); a script written
# first and run later; paths assembled at run time (variables,
# `os.path.join`, `$(...)`); `cd .claude && echo > settings.json`; a symlink
# created and written through in one shell command; bulk git operations that
# never name the path (`git checkout .`, `git restore .`, `git apply`,
# `git am`, `git reset --hard`, a merge or pull that changes the files);
# `find . -name settings.json -delete` (the name is not a start path);
# `rsync --remove-source-files` sources; Windows 8.3 names and alternate data
# streams; an `env` block set anywhere the doctor does not read.
_RULE_GUARD_CONFIG = "G-E"

_GUARD_CONFIG_PATH_RE = re.compile(
    r"(?:^|/)(?:\.claude(?:$|/(?:settings(?:\.local)?\.json$|hooks(?:/|$)|agents(?:/|$)))"
    r"|\.mcp\.json$)"
)
_GUARD_CONFIG_TEXT_RE = re.compile(
    r"[^\s\"'()=,;<>|&]*(?:\.claude[/\\](?:settings(?:\.local)?\.json|hooks|agents)"
    r"|\.mcp\.json)[^\s\"'()=,;<>|&]*",
    re.IGNORECASE,
)
_PLAIN_WRITERS = frozenset(
    {
        "rm", "mv", "install", "ln", "truncate", "unlink", "shred", "rmdir",  # db-guard:allow:db-name-unparseable #295 shell writer name, not SQL
        "set-content", "add-content", "out-file", "remove-item", "copy-item",
        "move-item", "new-item", "clear-content", "rename-item", "ri", "del",
        "erase", "ni", "sc", "ac", "mi", "cpi", "rni", "copy", "move", "ren",
    }
)
_INTERPRETER_WORD_RE = re.compile(
    r"(?<![\w.-])(?:python[\d.]*|pythonw|py|node|nodejs|perl|ruby|php|deno|bun|pwsh|powershell|sh|bash|zsh|dash|ksh)"
    r"(?:\.exe)?(?![\w-])",
    re.IGNORECASE,
)
_INTERPRETER_FLAG_RE = re.compile(
    _INTERPRETER_WORD_RE.pattern
    + r"[^\n]*?\s-(?:[a-z]*[cepr]|command|encodedcommand|-eval)(?=[\s'\"]|$)",
    re.IGNORECASE,
)

_GUARD_CONFIG_REFUSAL = (
    "refused a write to {path}: this file configures the pipeline guard "
    "(`.claude/settings.json`, `.claude/settings.local.json`, `.mcp.json`, "
    "`.claude/hooks/**` and the installed `.claude/agents/**`), and a "
    "constraint the agent can write is only a suggestion. The owner changes "
    "it, or `apipe install claude` run outside the agent session. Reading is "
    "allowed. To bypass deliberately, set PIPELINE_GUARD_DISABLE=1."
)


def _check_guard_config_write(
    *, command: str = "", path: Any = None
) -> dict[str, str] | None:
    """Block a write to the files that configure the guard (rule G-E)."""
    if isinstance(path, str):
        candidates = [path]
    elif command:
        candidates = _guard_config_shell_targets(command)
    else:
        return None
    for candidate in candidates:
        if _is_guard_config_path(candidate):
            return _block(_RULE_GUARD_CONFIG, _GUARD_CONFIG_REFUSAL.format(path=candidate))
    return None


_CONFIG_REDIRECT_RE = re.compile(r"""(?<!<)>{1,2}(?![&(])\s*["']?([^\s"'|;&<>]+)""")
_LIST_WRITERS = frozenset({"curl", "wget", "rsync", "ex", "vi", "vim", "nvim", "awk", "gawk"})
_GIT_PATH_VERBS = frozenset({"rm", "mv", "restore", "checkout", "stash", "reset", "clean"})


def _flag_values(rest: list[str]) -> list[str]:
    """Operands, plus the value glued to a flag (`-ofile`, `--output=file`)."""
    found: list[str] = []
    for token in rest:
        if not token.startswith("-"):
            found.append(token)
        elif token.startswith("--") and "=" in token:
            found.append(token.split("=", 1)[1])
        elif not token.startswith("--") and len(token) > 2:
            found.append(token[2:])
    return found


def _git_verb_operands(rest: list[str]) -> list[str]:
    index = 0
    while index < len(rest) and rest[index].startswith("-"):
        index += 2 if rest[index] in _GIT_OPTIONS_WITH_VALUE else 1
    if index >= len(rest) or rest[index] not in _GIT_PATH_VERBS:
        return []
    return [token for token in rest[index + 1:] if not token.startswith("-")]


def _find_targets(rest: list[str]) -> list[str]:
    """A `find` that deletes or execs a writer: its start paths are the targets."""
    lowered = [token.casefold() for token in rest]
    execs = any(t in ("-exec", "-execdir", "-ok", "-okdir") for t in lowered)
    if "-delete" not in lowered and not (execs and any(t in _PLAIN_WRITERS or t in ("tee", "cp", "sed") for t in lowered)):
        return []
    starts: list[str] = []
    for token in rest:
        if token.startswith(("-", "(", "!")):
            break
        starts.append(token)
    return starts


_CONFIG_WRITER_NAMES = (
    _PLAIN_WRITERS | _LIST_WRITERS
    | {"tee", "sed", "cp", "perl", "dd", "rsync", "find", "git", "sponge", "tar", "sort", "uniq"}
)

# GNU long options of uniq; getopt accepts any unambiguous prefix of them.
_UNIQ_LONG_OPTIONS = (
    "all-repeated", "count", "check-chars", "group", "ignore-case", "repeated",
    "skip-chars", "skip-fields", "unique", "zero-terminated", "help", "version",
)
_UNIQ_LONG_WITH_VALUE = frozenset({"check-chars", "skip-chars", "skip-fields"})


def _sort_output_targets(rest: list[str]) -> list[str]:
    """`sort -o F`, `-oF`, `-uo F`, `--output=F`, `--output F` and `--o...` abbreviations."""
    found: list[str] = []
    index = 0
    while index < len(rest):
        token = rest[index]
        index += 1
        if token == "--":
            break
        if token.startswith("--"):
            name, eq, value = token[2:].partition("=")
            # `output` is the only long option of sort that starts with `o`.
            if name and "output".startswith(name):
                if eq:
                    found.append(value)
                elif index < len(rest):
                    found.append(rest[index])
                    index += 1
            continue
        if not token.startswith("-") or len(token) < 2:
            continue
        for pos in range(1, len(token)):
            flag = token[pos]
            if flag in "okStT":  # these take a value: the rest of the token, else the next one
                value = token[pos + 1:]
                if not value and index < len(rest):
                    value = rest[index]
                    index += 1
                if flag == "o" and value:
                    found.append(value)
                break
    return found


def _uniq_output_targets(rest: list[str]) -> list[str]:
    """`uniq [opts] in out`: every operand after the first is a possible output."""
    operands: list[str] = []
    index = 0
    options_done = False
    while index < len(rest):
        token = rest[index]
        index += 1
        if options_done or token == "-" or not token.startswith("-"):
            operands.append(token)
        elif token == "--":
            options_done = True
        elif token.startswith("--"):
            name, eq, _ = token[2:].partition("=")
            matches = [opt for opt in _UNIQ_LONG_OPTIONS if opt.startswith(name)]
            if name in matches:
                matches = [name]
            if not eq and len(matches) == 1 and matches[0] in _UNIQ_LONG_WITH_VALUE:
                index += 1
        else:
            # A cluster ending in f/s/w takes the next token as its value.
            for pos in range(1, len(token)):
                if token[pos] in "fsw":
                    if pos == len(token) - 1:
                        index += 1
                    break
    return operands[1:]


def _writer_targets(name: str, tokens: list[str], position: int) -> list[str]:
    """Destinations the writer at ``tokens[position]`` names in its stage."""
    rest = tokens[position + 1:]
    operands = [token for token in rest if not token.startswith("-")]
    if name in _PLAIN_WRITERS or name in ("tee", "sponge"):
        return operands
    if name == "tar":
        extracting = any(re.match(r"^-[A-Za-z]*x", t) or t in ("--extract", "--get") for t in rest)
        old_style = bool(rest) and re.match(r"^[A-Za-z]*x[A-Za-z]*$", rest[0]) is not None
        return operands if extracting or old_style else []
    if name == "sed":
        return _sed_write_targets(tokens[position:])
    if name == "cp":
        return _cp_write_targets(tokens[position:])
    if name.startswith("perl"):
        return operands if any(re.match(r"^-[A-Za-z]*i", t) for t in rest) else []
    if name == "sort":
        return _sort_output_targets(rest)
    if name == "uniq":
        return _uniq_output_targets(rest)
    if name == "dd":
        return [token[3:] for token in rest if token.startswith("of=")]
    if name == "rsync":
        return operands[-1:]  # the destination; sources are only read
    if name in ("awk", "gawk"):
        return _flag_values(rest) if any("inplace" in t for t in rest) else []
    if name in _LIST_WRITERS:
        return _flag_values(rest)
    if name == "find":
        return _find_targets(rest)
    return _git_verb_operands(rest)


def _guard_config_shell_targets(command: str) -> list[str]:
    targets = list(_shell_write_targets(command))
    # The skill rule's redirect pattern needs a non-word byte before `>`, so
    # `echo x>.mcp.json` walks past it; this one does not.
    targets.extend(m.group(1) for m in _CONFIG_REDIRECT_RE.finditer(command))
    heredoc = "<<" in command
    for stage in _COMMAND_SEPARATORS.split(command):
        tokens = _shell_tokens(stage)
        # A writer may sit behind any wrapper (`sudo`, `env X=1`, `xargs -n1`,
        # `nice`, `find -exec`): look at every position, not just the first.
        for position, word in enumerate(tokens):
            name = Path(word).name.casefold()
            if name.endswith(".exe"):
                name = name[:-4]
            if name not in _CONFIG_WRITER_NAMES:
                continue
            # The first writer consumes the rest of the stage as its operands,
            # so stop here: scanning on would be quadratic on hostile input.
            targets.extend(_writer_targets(name, tokens, position))
            break
    # Interpreter one-liners and heredoc scripts carry their program as text,
    # and the stage split above is not quote-aware (`;` inside the script
    # would cut it), so the whole command is scanned: any protected path the
    # command names next to an interpreter's (or `sh -c`'s) `-c`/`-e` flag, or
    # in a command with a heredoc, counts as a write target. Over-blocks a
    # read-only one-liner on purpose; `python x.py` and
    # `python -m json.tool .mcp.json` carry no script text and stay allowed.
    # A heredoc whose every command is inert only feeds the body to stdin as
    # data (#395), so that branch scans the text outside the bodies; any other
    # shape keeps the whole-command scan.
    heredoc_text = command
    if heredoc:
        outside = _heredoc_data_outside(command)
        if outside is not None:
            heredoc_text = outside
    if _INTERPRETER_FLAG_RE.search(command) or (
        heredoc and _INTERPRETER_WORD_RE.search(heredoc_text)
    ):
        scan = command if _INTERPRETER_FLAG_RE.search(command) else heredoc_text
        targets.extend(m.group(0) for m in _GUARD_CONFIG_TEXT_RE.finditer(scan))
    elif heredoc and _heredoc_runs_substitution(command):
        # A backtick delimits a substitution, so it must not glue to the path.
        scan = command.replace("`", " ")
        targets.extend(m.group(0) for m in _GUARD_CONFIG_TEXT_RE.finditer(scan))
    return targets


_HEREDOC_SUBSTITUTION_RE = re.compile(r"\$\((?!\([^()]*\)\))|`")


def _heredoc_runs_substitution(command: str) -> bool:
    """True when an unquoted heredoc body holds `$(...)` or a backtick (#456).

    Bash runs a command substitution in a body whose delimiter is unquoted;
    `<(`/`>(` do not run there. A body under a quoted delimiter is data. When
    the heredocs cannot be split, any substitution in the command counts.
    """
    try:
        _, bodies = _split_heredocs(command)
    except ValueError:
        return _HEREDOC_SUBSTITUTION_RE.search(command) is not None
    return any(
        not quoted and _HEREDOC_SUBSTITUTION_RE.search(body) is not None
        for quoted, body in bodies
    )


def _is_guard_config_path(candidate: str) -> bool:
    """True when ``candidate`` names a guard configuration file in the workspace.

    Absolute forms (lexical and symlink-resolved, against the workspace and
    the process cwd) must land inside the workspace. A relative form is also
    matched by its own suffix, so `../.mcp.json` from a subdirectory is not
    missed. Comparison is case-insensitive (Windows, macOS) and handles
    `./`, `..`, `\\`, MSYS `/c/...` and `file:` spellings.
    """
    raw = str(candidate).strip().strip("\"'")
    if not raw:
        return False
    windows = _on_windows()
    path = Path(os.path.expanduser(_msys_drive_path(_file_url_path(raw, windows), windows)))
    if not path.is_absolute() and _GUARD_CONFIG_PATH_RE.search(_config_text(os.path.normpath(path))):
        return True
    workspace = os.environ.get("HERMES_KANBAN_WORKSPACE", "").strip() or os.getcwd()  # g0:allow:secrets t_f213080e
    try:
        inside = _config_text(Path(workspace).resolve()).rstrip("/")
    except (OSError, RuntimeError):
        return True  # cannot place the workspace: refuse rather than allow
    for base in dict.fromkeys([Path(workspace), Path(os.getcwd())]):
        full = path if path.is_absolute() else base / path
        forms = [Path(os.path.normpath(full))]
        try:
            forms.append(full.resolve())
        except (OSError, RuntimeError):
            pass
        for form in forms:
            text = _config_text(form)
            if text == inside or text.startswith(inside + "/"):
                if _GUARD_CONFIG_PATH_RE.search(text[len(inside):]):
                    return True
    return False


def _config_text(path: Any) -> str:
    text = str(path).replace("\\", "/").casefold()
    while "//" in text:
        text = text.replace("//", "/")
    if _on_windows():  # Windows ignores trailing dots and spaces in a name
        text = "/".join(part.rstrip(". ") or part for part in text.split("/"))
    return text


# Poll and search nudges (#424). A nudge, not a security boundary: `bash -c`,
# scripts and aliases evade it. The block is limited to a command word that is
# `sleep`, so `sleep` in a quoted argument, heredoc body, message or comment
# (all removed or kept as one token by _command_segments) never triggers it.
_POLL_COMMANDS = frozenset({"sleep", "start-sleep"})
_SHELL_KEYWORDS = frozenset({"do", "then", "else", "elif", "while", "until", "if", "!", "{", "time"})
_SEARCH_NUDGE_COMMANDS = frozenset({
    "grep", "rg", "find", "cat", "head", "select-string", "get-content",
})
_SED_QUIET_RE = re.compile(r"^-[A-Za-z]*n[A-Za-z]*$")
_NUDGE_TEXT = (
    "use the Grep/Read tools instead of shell grep/find/cat/head/sed -n; "
    "to find a symbol's callers use graph_references (apipe MCP)."
)


# Wrapper reader (#518). A copy of agentic_pipeline/command_wrappers.py: this
# module may import only the standard library (test_pipeline_guard), so it
# cannot import the shared one; tests/test_command_wrappers.py pins the two
# copies equal. Edit both.
MAX_WRAPPER_DEPTH = 8

_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_WRAPPERS = frozenset({"timeout", "env", "xargs", "nohup", "time", "command"})

# short option letters that take a value, long options that take a value
_TIMEOUT_SHORT, _TIMEOUT_LONG = "ks", ("--kill-after", "--signal")
_ENV_SHORT, _ENV_LONG = "uC", ("--unset", "--chdir")
_XARGS_SHORT = "InPLdasE"
_XARGS_LONG = ("--max-args", "--max-procs", "--max-lines", "--delimiter", "--arg-file",
               "--max-chars", "--eof")


def _word(token: str) -> str:
    base = re.split(r"[/\\]", token)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


def _skip_option(tokens: list[str], i: int, short: str, long: tuple[str, ...]) -> int:
    """Index after the option at ``tokens[i]`` (a token starting with ``-``)."""
    token = tokens[i]
    if token.startswith("--"):
        if "=" in token:
            return i + 1
        return i + 2 if token in long else i + 1
    for pos, ch in enumerate(token[1:], start=1):
        if ch in short:
            return i + 1 if pos < len(token) - 1 else i + 2
    return i + 1


def _skip_options(tokens: list[str], i: int, short: str, long: tuple[str, ...]) -> int:
    while i < len(tokens):
        token = tokens[i]
        if token == "--":
            return i + 1
        if not token.startswith("-") or token == "-":
            break
        i = _skip_option(tokens, i, short, long)
    return i


def _lookup_flag(token: str) -> bool:
    return token.startswith("-") and not token.startswith("--") and (
        "v" in token or "V" in token)


def command_from(tokens: list[str]) -> list[str]:
    """Tokens from the real command word on, past env assignments and wrappers.

    ``[]`` means no command is left or it cannot be resolved (``env -S``,
    ``command -v``, a missing ``timeout`` duration, nesting past the bound).
    """
    i = 0
    for _ in range(MAX_WRAPPER_DEPTH + 1):
        while i < len(tokens) and _ASSIGN.match(tokens[i]):
            i += 1
        if i >= len(tokens):
            return []
        word = _word(tokens[i])
        if word not in _WRAPPERS:
            return tokens[i:]
        i += 1
        if word in ("nohup", "time"):
            i = _skip_options(tokens, i, "", ())
        elif word == "command":
            if _lookup_before_operand(tokens, i):
                return []
            i = _skip_options(tokens, i, "", ())
        elif word == "xargs":
            i = _skip_options(tokens, i, _XARGS_SHORT, _XARGS_LONG)
        elif word == "timeout":
            i = _skip_options(tokens, i, _TIMEOUT_SHORT, _TIMEOUT_LONG)
            if i >= len(tokens):
                return []
            i += 1  # the DURATION operand
        else:  # env
            while i < len(tokens):
                token = tokens[i]
                if token == "--":
                    i += 1
                    break
                if token == "-S" or token.startswith("-S") and not token.startswith("--") \
                        or token.startswith("--split-string"):
                    return []
                if _ASSIGN.match(token):
                    i += 1
                elif token.startswith("-") and token != "-":
                    i = _skip_option(tokens, i, _ENV_SHORT, _ENV_LONG)
                else:
                    break
    return []


def _lookup_before_operand(tokens: list[str], i: int) -> bool:
    """True if a ``-v``/``-V`` option appears before the first non-option word."""
    while i < len(tokens) and tokens[i].startswith("-") and tokens[i] != "--":
        if _lookup_flag(tokens[i]):
            return True
        i += 1
    return False


def _segment_command(segment: list[str]) -> tuple[str, list[str]]:
    """Command word (lower case) and arguments of a segment, past keywords and wrappers."""
    start = 0
    while start < len(segment) and segment[start] in _SHELL_KEYWORDS:
        start += 1
    rest = segment[start:]
    for _ in range(8):  # alternate: `sudo timeout 5 sleep` needs both readers
        rest = command_from(rest)
        index = _command_index(rest)
        if index == 0:
            break
        rest = rest[index:]
    if not rest:
        return "", []
    return _command_name(rest[0]), rest[1:]


def _check_poll(command: str) -> dict[str, str] | None:
    for segment in _command_segments(command):
        name, _ = _segment_command(segment)
        if name in _POLL_COMMANDS:
            return _block(
                _RULE_POLL,
                "don't poll; you are notified when a background command finishes. "
                "Run the command in the background and end your turn, or use the "
                "apipe-dev tools (wsl_pytest, pr_state) that wait for you.",
            )
    return None


# Issue relationships written as text (#892). A help, not a security boundary:
# GitHub shows "Part of #12" in a body as no relationship, so `gh issue create`
# and `gh issue edit` are refused with the flags that set one. Whatever cannot
# be read (shell expansion, a missing, huge or generated body file, a command
# that does not parse) is allowed, and so is every error of the rule itself.
# The number may be a placeholder that the shell or a later step fills in:
# `#EPIC`, `#N`, `#<n>`, `#$n`, `#${n}`. A heading (`# Title`) is none of these.
#
# Its cost is bounded by design (#893), because a hook that runs out of time does
# not block: every pattern of the rule is linear (possessive repeats, so nothing
# is tried twice), a long line is judged only by its beginning, each body file is
# read once, and the text, files and substitutions of one command have a limit.
_MAX_LINE_CHARS = 2000
_MAX_JUDGED_CHARS = 256 * 1024  # one command: heredocs, body arguments and files together
def _issue_ref(name: str, word: str) -> str:
    """The pattern of one issue reference, with ``name`` for the rest of a placeholder
    such as `#EPIC` and ``word`` for the rest of a shell variable's name."""
    number = (
        r"#(?:\d++|\$\{[A-Za-z_]\w*+\}|\$[A-Za-z_]" + word + r"|\$\d|<[^<>\n]{1,40}+>"
        r"|(?-i:[A-Z]" + name + r"))"
    )
    return (
        r"(?:(?:[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100})?" + number +
        r"|https://github\.com/[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}/issues/\d++)"
    )


_ISSUE_REF = _issue_ref(r"[A-Z0-9_]*+", r"\w*+")  # where the whole item is matched
# After a relation word the reference only has to end before a letter, digit or
# `-`, so a name stops at its first `_`.
_LEADING_REF = _issue_ref(r"[A-Z0-9]*+", r"[A-Za-z0-9]*+")
# One list marker, quote mark, heading, checkbox, emphasis run or space; applied
# repeatedly, so a long run of them costs linear time.
_LINE_PREFIX_RE = re.compile(
    r"\s++|>|[-+*](?=\s)|\d{1,9}+[.)](?=\s)|#{1,6}+(?=\s)|\[[ xX]?+\](?=\s)|[*_~]++"
)
_SENTENCE_END_RE = re.compile(r"""[.!?]["')\]*_]*+\s++[*_~]*+""")
_RELATION_WORDS = r"(?:part of|parent|blocked by|depends on|blocks|blocking|needs|sub-issue of)"
_RELATION_RE = re.compile(
    _RELATION_WORDS +
    r"(?![\w-])[ \t:*_~]*+[\[<]?+" + _LEADING_REF + r"(?![A-Za-z0-9-])",
    re.IGNORECASE,
)
_WRAPPED_REF = r"[*_~]*+\[?+<?+" + _ISSUE_REF + r">?+(?:\](?:\([^()\s]*+\))?+)?+[*_~]*+"
_ITEM_MARKER = r"[ \t]*+(?:>[ \t]*+)*+(?:[-+*]|\d{1,9}+[.)])[ \t]++"
_ITEM_END = r"[ \t]*+(?:[.,;][ \t]*+)?+"
_BARE_REF_ITEM_RE = re.compile(_ITEM_MARKER + r"\[[ xX]?+\][ \t]++" + _WRAPPED_REF + _ITEM_END)
# `## Blocked by` on its own, and a list item under it that holds only references.
_RELATION_HEADING_RE = re.compile(
    r"[ \t]*+#{1,6}+[ \t]++[*_]*+" + _RELATION_WORDS + r"[*_ \t]*+(?::[*_ \t]*+)?+",
    re.IGNORECASE)
_REF_LIST_ITEM_RE = re.compile(
    _ITEM_MARKER + r"(?:\[[ xX]?+\][ \t]++)?+" + _WRAPPED_REF
    + r"(?:(?:[ \t]*+[,&][ \t]*+|[ \t]++(?:and[ \t]++)?+)" + _WRAPPED_REF + r")*+" + _ITEM_END
)
_FENCE_RE = re.compile(
    r"[ \t]*+(?:>[ \t]*+)*+(?:(?:[-+*]|\d{1,9}+[.)])[ \t]++)?+(`{3,}+|~{3,}+)(.*+)")
_BACKTICKS_RE = re.compile(r"`++")
_QUOTED_RE = re.compile(r'"[^"]*+"|“[^“”]*+”')


def _blank_code_spans(line: str) -> str:
    """``line`` with each inline code span replaced by ``x``."""
    runs = [(m.start(), m.end()) for m in _BACKTICKS_RE.finditer(line)]
    by_length: dict[int, list[int]] = {}
    for start, end in reversed(runs):
        by_length.setdefault(end - start, []).append(start)  # popped in line order
    kept: list[str] = []
    done = 0
    for start, end in runs:
        later = by_length[end - start]
        while later and later[-1] <= start:
            later.pop()
        if start < done or not later:
            continue
        kept.append(line[done:start] + "x")
        done = later[-1] + (end - start)
    return "".join(kept) + line[done:]


def _relationship_line(body: str) -> str | None:
    """The first line of an issue body that states a relationship as text, else ``None``."""
    fence = heading = ""
    for whole in body.splitlines():
        # A long line is judged by its beginning, and is never "only a reference".
        cut = len(whole) > _MAX_LINE_CHARS
        line = whole[:_MAX_LINE_CHARS]
        marker = _FENCE_RE.fullmatch(line)
        if fence:
            if marker and marker.group(1).startswith(fence) and not marker.group(2).strip():
                fence = ""
            continue
        if marker and not (marker.group(1)[0] == "`" and "`" in marker.group(2)):
            fence, heading = marker.group(1), ""
            continue
        text = _QUOTED_RE.sub("x", _blank_code_spans(line))
        if heading:
            if not line.strip():
                continue
            if not cut and _REF_LIST_ITEM_RE.fullmatch(text):
                return f"{heading} / {line.strip()}"
            heading = ""
        if not cut and _RELATION_HEADING_RE.fullmatch(text):
            heading = line.strip()
            continue
        if not cut and _BARE_REF_ITEM_RE.fullmatch(text):
            return line.strip()
        start = 0
        while prefix := _LINE_PREFIX_RE.match(text, start):
            start = prefix.end()
        starts = [start, *(m.end() for m in _SENTENCE_END_RE.finditer(text, start))]
        if any(_RELATION_RE.match(text, position) for position in starts):
            return line.strip()
    return None


# Marks a word the shell expands, so the rule does not take it for literal text.
_EXPANDS = "\x01"
_EXPANSION_STARTS = frozenset("({@*#?!$-_")
# `#$n`, `#${n}`, `#$1`: an issue number the shell fills in.
_PLACEHOLDER_EXPANSION_RE = re.compile(r"#\x01\$(?:\{[A-Za-z_]\w*+\}|[A-Za-z_]\w*+|\d)")


def _literal_text(marked: str) -> str | None:
    """``marked`` as text, unless the shell fills in more than issue numbers."""
    if _EXPANDS in _PLACEHOLDER_EXPANSION_RE.sub("#N", marked):
        return None
    return marked.replace(_EXPANDS, "")


# The shell reader of G-I. Its own, because the rule has to see what the security
# readers set aside: heredoc bodies with the command they feed, and the commands
# inside `$(...)` and backticks, also in double quotes. It is not a security
# parser: what it cannot read raises, and the rule then allows.
_SH_PLAIN_RE = re.compile(r"""[^ \t\r\n;&|<>()'"\\$`#]++""")
_SH_QUOTED_PLAIN_RE = re.compile(r'[^"\\$`]++')
_SH_OPERATOR_RE = re.compile(r"&&|\|\||\|&|;;&|;;|;&|<<<|<<-|<<|<>|<&|>>|>&|>\||&>>|&>|[;&|<>]")
_SH_DELIMITER_RE = re.compile(
    r"""[ \t]*+((?:'[^'\n]*+'|"[^"\n]*+"|\\.|[^ \t\r\n;&|<>()'"\\])++)""")
_SH_ANSI_C_RE = re.compile(r"\$'((?:[^'\\]++|\\.)*+)'", re.DOTALL)
_SH_BACKTICK_RE = re.compile(r"`((?:[^`\\]++|\\.)*+)`", re.DOTALL)
_SH_PARENTHESIS_RE = re.compile(r"[()]")
# What bash changes in the body of a heredoc with an unquoted delimiter.
_SH_HEREDOC_SPECIAL_RE = re.compile(r"\\([$`\\])|\\\n|(\$(?=[A-Za-z0-9_({@*#?!$-])|`)")
_MAX_SUBSTITUTION_DEPTH = 20
_MAX_SUBSTITUTIONS = 1000  # `$(...)` and backticks of one command


class _Heredoc:
    def __init__(self, delimiter: str, quoted: bool, dash: bool) -> None:
        self.delimiter, self.quoted, self.dash = delimiter, quoted, dash
        self.body = ""

    def marked(self) -> str:
        """The body as bash passes it on, with ``_EXPANDS`` where it expands."""
        if self.quoted:
            return self.body
        return _SH_HEREDOC_SPECIAL_RE.sub(
            lambda m: m.group(1) or (_EXPANDS + m.group(2) if m.group(2) else ""), self.body)


class _Command:
    """One command: its words, its heredocs, and the commands around it."""

    def __init__(self, parent: _Command | None) -> None:
        self.words: list[str] = []
        self.heredocs: list[_Heredoc] = []
        self.writes = False
        self.parent = parent  # the command whose `$(...)` or backticks hold this one
        self.consumer: _Command | None = None  # the command its output is piped to
        self._kind: str | None = None

    def kind(self) -> str:
        """``issue`` for `gh issue create`/`edit`, ``other`` for a command whose text is
        a pull request, a comment or a commit message, else ``""``. Read it once the
        command is complete."""
        if self._kind is None:
            self._kind = _kind_of(self)
        return self._kind


class _ShellReader:
    """The commands of a shell text, a substituted command before the one holding it."""

    def __init__(self, text: str, commands: list[_Command],
                 substitutions: list[None] | None = None) -> None:
        self.text = text
        self.commands = commands
        # one entry per substitution, shared with the readers of backtick texts
        self.substitutions: list[None] = [] if substitutions is None else substitutions

    def read(self, index: int, parent: _Command | None, depth: int, closer: str) -> int:
        """Read commands up to ``closer`` (``")"``, or ``""`` for the end of the text)."""
        if depth > _MAX_SUBSTITUTION_DEPTH:
            raise ValueError("substitutions nested too deeply")
        if depth:
            self.substitutions.append(None)
            if len(self.substitutions) > _MAX_SUBSTITUTIONS:
                raise ValueError("too many substitutions")
        text, size = self.text, len(self.text)
        current, piped = _Command(parent), None
        parts: list[str] = []
        in_word = redirected = False
        pending: list[_Heredoc] = []
        parens = 0

        def end_word() -> None:
            nonlocal in_word, redirected
            if in_word:
                if not redirected:  # a redirect target is not an argument
                    current.words.append("".join(parts))
                redirected = in_word = False
                parts.clear()

        def end_command(operator: str) -> None:
            nonlocal current, piped, redirected
            end_word()
            redirected = False
            if current.words or current.heredocs or current.writes:
                self.commands.append(current)
                if piped is not None:
                    piped.consumer = current
                piped = current if operator in ("|", "|&") else None
                current = _Command(parent)

        while index < size:
            char = text[index]
            plain = _SH_PLAIN_RE.match(text, index)
            if plain:
                parts.append(plain.group())
                in_word, index = True, plain.end()
            elif char in " \t\r":
                end_word()
                index += 1
            elif char == "\n":
                end_command("\n")
                index = self._heredoc_bodies(index + 1, pending, closer)
                pending = []
            elif char == "#":
                if in_word:
                    parts.append(char)
                    index += 1
                else:
                    end = text.find("\n", index)
                    index = size if end < 0 else end
            elif char == "\\":
                following = text[index + 1:index + 2]
                if following != "\n":
                    parts.append(following)
                    in_word = True
                index += 2
            elif char == "'":
                end = text.find("'", index + 1)
                if end < 0:
                    raise ValueError("No closing quotation")
                parts.append(text[index + 1:end])
                in_word, index = True, end + 1
            elif char == '"':
                in_word = True
                index = self._double_quoted(index + 1, parts, current, depth)
            elif char == "$":
                in_word = True
                index = self._dollar(index, parts, current, depth, quoted=False)
            elif char == "`":
                in_word = True
                index = self._backticks(index, parts, current, depth)
            elif char == "(":
                if not in_word and text.startswith("((", index):
                    index = self._arithmetic(index)
                else:
                    end_command("(")
                    parens += 1
                    index += 1
            elif char == ")":
                end_command(")")
                if not parens and closer == ")":
                    return index + 1
                parens -= 1
                index += 1
            else:
                operator = _SH_OPERATOR_RE.match(text, index).group()  # type: ignore[union-attr]
                index += len(operator)
                if "<" not in operator and ">" not in operator:
                    end_command(operator)
                    continue
                end_word()
                current.writes = current.writes or ">" in operator
                if operator in ("<<", "<<-"):
                    delimiter = _SH_DELIMITER_RE.match(text, index)
                    if delimiter is None:
                        raise ValueError("heredoc without a delimiter")
                    index, raw = delimiter.end(), delimiter.group(1)
                    heredoc = _Heredoc(re.sub(r"""['"\\]""", "", raw),
                                       any(c in raw for c in "'\"\\"), operator == "<<-")
                    current.heredocs.append(heredoc)
                    pending.append(heredoc)
                else:
                    redirected = True
        if closer:
            raise ValueError("unterminated substitution")
        end_command("")
        return index

    def _heredoc_bodies(self, index: int, pending: list[_Heredoc], closer: str) -> int:
        """Fill the heredocs that start at ``index``; bash reads one to the end of input."""
        text, size = self.text, len(self.text)
        for heredoc in pending:
            lines: list[str] = []
            while index < size:
                end = text.find("\n", index)
                end = size if end < 0 else end
                line = text[index:end]
                body = line.lstrip("\t") if heredoc.dash else line
                if body.rstrip("\r") == heredoc.delimiter:
                    index = end + 1
                    break
                # `EOF)`; no `delimiter + ")"`, which would copy a long one for every line
                if (closer and body.startswith(heredoc.delimiter)
                        and body.startswith(")", len(heredoc.delimiter))):
                    index += len(line) - len(body) + len(heredoc.delimiter)
                    break
                lines.append(body)
                index = end + 1
            heredoc.body = "\n".join(lines)
        return index

    def _double_quoted(self, index: int, parts: list[str], owner: _Command, depth: int) -> int:
        text, size = self.text, len(self.text)
        while index < size:
            plain = _SH_QUOTED_PLAIN_RE.match(text, index)
            if plain:
                parts.append(plain.group())
                index = plain.end()
                continue
            char = text[index]
            if char == '"':
                return index + 1
            if char == "$":
                index = self._dollar(index, parts, owner, depth, quoted=True)
            elif char == "`":
                index = self._backticks(index, parts, owner, depth)
            else:  # a backslash
                following = text[index + 1:index + 2]
                if following != "\n":
                    parts.append(following if following in ('$', '`', '"', "\\")
                                 else "\\" + following)
                index += 2
        raise ValueError("No closing quotation")

    def _dollar(self, index: int, parts: list[str], owner: _Command, depth: int,
                quoted: bool) -> int:
        text = self.text
        following = text[index + 1:index + 2]
        if text.startswith("$((", index):
            parts.append(_EXPANDS + "$((")
            return self._arithmetic(index + 1)
        if following == "(":
            first = len(self.commands)
            end = self.read(index + 2, owner, depth + 1, ")")
            body = _cat_heredoc_body(self.commands[first:])
            parts.append(_EXPANDS + "$()" if body is None else body)
            return end
        if following == "'" and not quoted:
            ansi = _SH_ANSI_C_RE.match(text, index)
            if ansi is None:
                raise ValueError("No closing quotation")
            parts.extend(_split_line(_ansi_c_word(ansi.group(1)), True))
            return ansi.end()
        if following and (following.isalnum() or following in _EXPANSION_STARTS
                          or (following == '"' and not quoted)):
            parts.append(_EXPANDS)
        parts.append("$")
        return index + 1

    def _backticks(self, index: int, parts: list[str], owner: _Command, depth: int) -> int:
        match = _SH_BACKTICK_RE.match(self.text, index)
        if match is None:
            raise ValueError("unterminated backtick")
        inner = match.group(1).replace("\\`", "`")
        _ShellReader(inner, self.commands, self.substitutions).read(0, owner, depth + 1, "")
        parts.append(_EXPANDS + "`")
        return match.end()

    def _arithmetic(self, index: int) -> int:
        """Index after the parentheses that open at ``index``; `<<` there is no heredoc."""
        level = 0
        for match in _SH_PARENTHESIS_RE.finditer(self.text, index):
            level += 1 if match.group() == "(" else -1
            if not level:
                return match.end()
        raise ValueError("unterminated arithmetic")


def _cat_heredoc_body(commands: list[_Command]) -> str | None:
    """The literal body when a substitution is ``cat <<EOF``, quoted delimiter or not."""
    if len(commands) != 1:
        return None
    only = commands[0]
    if only.words not in (["cat"], ["cat", "-"]) or only.writes or len(only.heredocs) != 1:
        return None
    return only.heredocs[0].marked().replace(_EXPANDS, "").rstrip("\n")


# `gh` flags that take a value, so that the value is not read as a flag or a verb.
_GH_ISSUE_VALUE_FLAGS = frozenset({
    "-R", "--repo", "-t", "--title", "-a", "--assignee", "-l", "--label", "-m", "--milestone",
    "-p", "--project", "-T", "--template", "--type", "--attach", "--recover", "--parent",
    "--blocked-by", "--blocking", "--add-label", "--remove-label", "--add-assignee",
    "--remove-assignee", "--add-project", "--remove-project", "--add-sub-issue",
    "--remove-sub-issue", "--add-blocked-by", "--remove-blocked-by", "--add-blocking",
    "--remove-blocking", "-b", "--body", "-F", "--body-file",
})
_GH_BODY_FLAGS = {"-b": "--body", "--body": "--body", "-F": "--body-file",
                  "--body-file": "--body-file"}


def _gh_words(arguments: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """``(positionals, [(--body or --body-file, value)])`` of ``gh`` arguments."""
    positionals: list[str] = []
    bodies: list[tuple[str, str]] = []
    index = 0
    while index < len(arguments):
        word = arguments[index]
        index += 1
        if not word.startswith("-") or word == "-":
            positionals.append(word)
            continue
        flag, separator, value = word.partition("=")
        if not word.startswith("--") and len(word) > 2:  # -bTEXT, -b=TEXT
            flag, value = word[:2], word[2:].removeprefix("=")
            separator = "="
        if flag not in _GH_ISSUE_VALUE_FLAGS:
            continue
        if not separator:
            if index >= len(arguments):
                break
            value = arguments[index]
            index += 1
        if flag in _GH_BODY_FLAGS:
            bodies.append((_GH_BODY_FLAGS[flag], value))
    return positionals, bodies


_GH_ISSUE_VERBS = {"create": "create", "new": "create", "edit": "edit"}


def _command_of(entry: _Command) -> tuple[str, list[str]]:
    words = entry.words
    return _segment_command(words[2:] if words[:1] == ["function"] else words)


def _issue_verb(name: str, positionals: list[str]) -> str:
    """``create`` or ``edit`` for a `gh issue` command that takes a body, else ``""``."""
    if name != "gh" or len(positionals) < 2 or positionals[0] != "issue":
        return ""
    return _GH_ISSUE_VERBS.get(positionals[1], "")


def _kind_of(entry: _Command) -> str:
    name, arguments = _command_of(entry)
    if name == "git":
        return "other" if _git_subcommand(arguments) == "commit" else ""
    positionals = _gh_words(arguments)[0] if name == "gh" else []
    if _issue_verb(name, positionals):
        return "issue"
    other = positionals[:1] == ["pr"] or positionals[:2] in (["issue", "comment"],
                                                             ["issue", "close"])
    return "other" if other else ""


def _belongs_elsewhere(entry: _Command) -> bool:
    """True when a heredoc of ``entry`` is provably not the body of an issue."""
    if (entry.words == ["cat"] and not entry.writes and entry.consumer is not None
            and entry.consumer.kind() == "other"):
        return True
    node: _Command | None = entry
    while node is not None and not node.kind():
        node = node.parent
    return node is not None and node.kind() == "other"


# GitHub caps a body at 65536 characters; a file over this is no issue body.
_MAX_BODY_BYTES = 256 * 1024
_MAX_BODY_FILES = 16  # read for one command
_MAX_CWD_CHARS = 4096  # beyond it a run of `cd`s is not followed
# Commands that, without an output redirect, cannot have written a body file.
_BODY_FILE_SAFE_BEFORE = frozenset({
    "cd", "pwd", "true", "echo", "printf", "cat", "ls", "grep", "rg", "head", "tail",
    "wc", "test", "[", "set", "export", "gh",
})


def _literal_path(word: str) -> bool:
    return bool(word) and not word.startswith("~") and not any(c in word for c in _EXPANDS + "*?[")


def _read_body_file(name: str, cwd: str | None) -> str | None:
    """The text of a readable, small, regular UTF-8 file, else ``None``."""
    if name == "-" or not _literal_path(name):
        return None
    path = Path(name)
    if not path.is_absolute():
        if cwd is None:
            return None
        path = Path(cwd) / path
    try:
        if not path.is_file():  # no FIFO, device or directory
            return None
        with path.open("rb") as handle:
            data = handle.read(_MAX_BODY_BYTES + 1)
        return None if len(data) > _MAX_BODY_BYTES else data.decode("utf-8")
    except (OSError, ValueError):
        return None


_ASSIGNMENT_RE = re.compile(r"([A-Za-z_]\w*+)\+?+=(.*+)", re.DOTALL)


def _appended_item(word: str) -> str | None:
    """A checklist item that is only a reference, in an assignment such as
    ``steps="$steps- [ ] #$n"``. Only the assigned variable may stand before it."""
    assignment = _ASSIGNMENT_RE.fullmatch(word)
    if assignment is None:
        return None
    name, value = assignment.groups()
    value = value.replace(_EXPANDS, "")
    for own in (f"${{{name}}}", f"${name}"):
        if value.startswith(own) and not re.match(r"\w", value[len(own):]):
            value = value[len(own):]
            break
    for line in re.split(r"\n|\\n", value):
        if len(line) <= _MAX_LINE_CHARS and _BARE_REF_ITEM_RE.fullmatch(line):
            return line.strip()
    return None


class _Bodies:
    """The body texts of one command: each source judged once, up to one total limit."""

    def __init__(self) -> None:
        self.left = _MAX_JUDGED_CHARS
        self.files: set[tuple[str | None, str]] = set()
        self.heredocs: set[_Heredoc] = set()

    def judge(self, text: str | None) -> str | None:
        """The relationship line of ``text``, as far as the limit reaches."""
        if text is None or not self.left:
            return None
        part = text[:self.left]
        self.left -= len(part)
        return _relationship_line(part)

    def file(self, name: str, cwd: str | None) -> str | None:
        key = (cwd, name)
        if not self.left or key in self.files or len(self.files) >= _MAX_BODY_FILES:
            return None
        self.files.add(key)
        return self.judge(_read_body_file(name, cwd))

    def heredoc(self, heredoc: _Heredoc) -> str | None:
        if not self.left or heredoc in self.heredocs:
            return None
        self.heredocs.add(heredoc)
        return self.judge(_literal_text(heredoc.marked()))


def _issue_relationship(command: str, cwd: str | None) -> tuple[str, str] | None:
    """``(verb, line)`` for the first issue text of ``command`` that states a relationship."""
    commands: list[_Command] = []
    _ShellReader(command, commands).read(0, None, 0, "")
    safe_to_read = True  # no earlier command can have written the body file
    first_verb = ""
    judged = _Bodies()
    for entry in commands:
        name, arguments = _command_of(entry)
        if name == "gh":
            positionals, bodies = _gh_words(arguments)
            verb = _issue_verb(name, positionals)
            first_verb = first_verb or verb
            for flag, value in bodies if verb else []:
                line = None
                if flag == "--body":
                    line = judged.judge(_literal_text(value))
                elif value != "-":
                    line = judged.file(value, cwd) if safe_to_read else None
                elif entry.heredocs:
                    line = judged.heredoc(entry.heredocs[-1])
                if line is not None:
                    return verb, line
        elif name == "cd":
            target = arguments[0] if len(arguments) == 1 else ""
            if not _literal_path(target) or target.startswith("-"):
                cwd = None
            elif os.path.isabs(target):
                cwd = target
            else:
                cwd = None if cwd is None else os.path.join(cwd, target)
            if cwd is not None and len(cwd) > _MAX_CWD_CHARS:
                cwd = None
        if entry.writes or name not in _BODY_FILE_SAFE_BEFORE:
            safe_to_read = False
    if not first_verb:
        return None
    # The command creates or edits an issue, perhaps through a function or a loop:
    # what it writes down anywhere may be the body.
    for entry in commands:
        if entry.heredocs and not _belongs_elsewhere(entry):
            for heredoc in entry.heredocs:
                line = judged.heredoc(heredoc)
                if line is not None:
                    return first_verb, line
        for word in entry.words:
            line = _appended_item(word)
            if line is not None:
                return first_verb, line
    return None


def _check_issue_relationships(command: str, cwd: Any = None) -> dict[str, str] | None:
    if "issue" not in command:
        return None
    try:
        found = _issue_relationship(command, cwd if isinstance(cwd, str) and cwd else None)
    except Exception:  # a help, not a boundary: it must never block on its own error
        logger.debug("pipeline-guard issue-relationship check skipped", exc_info=True)
        return None
    if found is None:
        return None
    verb, line = found
    shown = line.replace(_EXPANDS, "")
    shown = shown if len(shown) <= 120 else shown[:117] + "..."
    flags = ("--parent N, --blocked-by N or --blocking N" if verb == "create" else
             "--parent N, --add-sub-issue N, --add-blocked-by N or --add-blocking N")
    return _block(
        _RULE_ISSUE_LINKS,
        f"this issue body states a relationship as text, which GitHub does not show: '{shown}'. "
        f"Remove that line and set the relationship with `gh issue {verb}` {flags}; "
        "also give the issue its `type/` and `area/` labels.",
    )


def nudge(tool_name: str = "", args: Any = None) -> str | None:
    """A warning for a shell search/read command, else ``None``. Never a block."""
    if os.environ.get("PIPELINE_GUARD_DISABLE") == "1":  # g0:allow:secrets #311 env var name, not a credential
        return None
    if tool_name != "terminal" or not isinstance(args, Mapping):
        return None
    command = args.get("command")
    if not isinstance(command, str) or len(command) > _MAX_COMMAND_CHARS:
        return None
    for segment in _command_segments(command):
        name, arguments = _segment_command(segment)
        if name in _SEARCH_NUDGE_COMMANDS:
            if name == "cat" and ("<<" in command or ">" in command):
                continue  # `cat <<EOF > file` writes; it is not a read
            return _NUDGE_TEXT
        if name == "sed" and any(_SED_QUIET_RE.match(word) and "i" not in word
                                 for word in arguments):
            return _NUDGE_TEXT
    return None


def _on_pre_tool_call(tool_name: str = "", args: Any = None, *, issue_links: bool = True,
                      **_: Any) -> dict[str, str] | None:
    """Return a hard block directive, or ``None`` to allow the tool call.

    ``issue_links`` False leaves rule G-I out, for a caller that runs it later.
    """
    if os.environ.get("PIPELINE_GUARD_DISABLE") == "1":  # g0:allow:secrets #311 env var name, not a credential
        return None
    try:
        arguments = args if isinstance(args, Mapping) else {}
        if tool_name == "terminal":
            command = arguments.get("command", "")
            if not isinstance(command, str):
                return _block(
                    _RULE_DEFAULT_BRANCH,
                    "refused a terminal call without a readable command string.",
                )
            if len(command) > _MAX_COMMAND_CHARS:
                return _block(
                    _RULE_SIZE,
                    f"refused a {len(command)}-character command: over the "
                    f"{_MAX_COMMAND_CHARS}-character limit the guard can check in time. "
                    "Write large content to a file and pass the file instead.",
                )
            return (
                _check_default_branch_push(command)
                or _check_workspace_escape(command)
                or _check_database(command)
                or _check_profile_skill_write(command=command)
                or _check_guard_config_write(command=command)
                or _check_poll(command)
                or _check_unreadable_push(command)
                # Last: a help, so it never decides in place of a rule above.
                or (_check_issue_relationships(command, arguments.get("cwd"))
                    if issue_links else None)
            )
        if tool_name == "kanban_complete":
            return _check_completion(arguments)
        if tool_name in _SKILL_WRITE_TOOLS:
            return _check_profile_skill_write(
                path=arguments.get("path")
            ) or _check_guard_config_write(path=arguments.get("path"))
        return None
    except Exception:
        logger.warning("pipeline-guard rule raised; failing closed", exc_info=True)
        return dict(_INTERNAL_ERROR)


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
