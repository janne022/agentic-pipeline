"""Pure-local pipeline enforcement for Hermes tool calls.

The plugin deliberately imports only the standard library. Its rules use
synthetic completion evidence supplied by Hermes; it performs no network or
subprocess calls and reads only the optional repository manifest.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Mapping

logger = logging.getLogger(__name__)

_RULE_COMPLETION = "G-B2"
_RULE_DEFAULT_BRANCH = "G-A"
_RULE_DATABASE = "G-C"
_RULE_PROFILE_SKILL = "G-D"
_RULE_WORKSPACE_ESCAPE = "G-B3"
_RULE_EVIDENCE = "G-B4"
_INTERNAL_ERROR = {
    "action": "block",
    "message": "pipeline-guard internal error (fail-closed)",
}
_DEFAULT_BRANCHES = frozenset({"main", "master"})
_DEFAULT_DB_PATTERN = r"test|ci"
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
    "e2e",
)

_DESTRUCTIVE_SQL_RE = re.compile(
    r"\b(?:DROP\s+(?:DATABASE|SCHEMA|TABLE)|TRUNCATE(?:\s+TABLE)?|CREATE\s+DATABASE)\b",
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
    workspace = os.environ.get("HERMES_KANBAN_WORKSPACE", "").strip()
    if not workspace:
        return {}
    manifest_path = Path(workspace) / ".hermes" / "pipeline.yaml"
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


def _check_default_branch_push(command: str) -> dict[str, str] | None:
    for match in re.finditer(r"\bgit\s+push\b", command, re.IGNORECASE):
        tail = command[match.end() :].strip()
        tokens = _shell_tokens(tail)
        remote = "origin"
        refspecs: list[str] = []
        options_with_values = {"--repo", "--push-option", "-o", "--receive-pack", "--exec"}
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token in {"--repo", "--push-option", "-o", "--receive-pack", "--exec"}:
                index += 2
                continue
            if token.startswith("--") and "=" in token:
                index += 1
                continue
            if token.startswith("-"):
                index += 1
                continue
            remote = token
            refspecs = tokens[index + 1 :]
            break
        if remote != "origin":
            continue
        if not refspecs:
            return _block(
                _RULE_DEFAULT_BRANCH,
                "refused an ambiguous git push to origin without an explicit non-default "
                "refspec; use `git push origin HEAD:refs/heads/<feature>` and open a PR.",
            )
        branch, explicit_refspec = _origin_refspecs(tokens)
        if branch in _DEFAULT_BRANCHES or (
            branch == "HEAD" and not explicit_refspec
        ):
            return _block(
                _RULE_DEFAULT_BRANCH,
                f"refused a git push targeting origin/{branch}; push your feature branch and "
                "open a PR (for example `git push origin HEAD:refs/heads/feat/x`).",
            )
    return None


def _shell_tokens(value: str) -> list[str]:
    try:
        import shlex

        return shlex.split(value, comments=True, posix=True)
    except ValueError:
        return value.split()


def _origin_refspecs(tokens: list[str]) -> tuple[str, bool]:
    if not tokens or tokens[0] != "origin":
        return "", False
    for token in tokens[1:]:
        if token.startswith("-"):
            continue
        if ":" in token:
            _source, destination = token.split(":", 1)
            if destination.startswith("refs/heads/"):
                destination = destination.removeprefix("refs/heads/")
            return destination, True
        return token, True
    return "HEAD", False


def _check_database(command: str) -> dict[str, str] | None:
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
    if not all(re.search(pattern, _unquote(name)) for name in names):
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


def _looks_like_path(token: str) -> bool:
    """A remote NAME is a bare word; anything path-shaped addresses the filesystem."""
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
        marker = re.search(r"<<-?\s*['\"]?([A-Za-z_]\w*)['\"]?", line)
        if marker:
            terminator = marker.group(1)
    return "\n".join(kept)


def _command_segments(command: str) -> list[list[str]]:
    """Split a command line into one token list per command.

    Quoting has to be resolved before a word can be called a command word: a
    ``git`` or ``cd`` inside a commit message is data, and this repo's own
    commits talk about both.
    """
    try:
        import shlex

        tokens: list[str] = []
        # A newline is a command separator, but shlex eats it as whitespace:
        # tokenize line by line so `cd /out\n git status` is two commands.
        for line in _strip_heredoc_bodies(command).splitlines():
            lexer = shlex.shlex(line, posix=True, punctuation_chars=_SHELL_PUNCTUATION)
            lexer.commenters = "#"
            line_tokens = list(lexer)
            if line_tokens:
                tokens.extend(line_tokens)
                tokens.append("\n")
    except ValueError:
        # Unbalanced quotes: one opaque segment, so a later real target still counts.
        return [_shell_tokens(command)]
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
    commands = [
        (index, segment)
        for segment in _command_segments(command)
        if (index := _command_index(segment)) < len(segment)
    ]
    words = [segment[index].lower() for index, segment in commands]
    targets: list[tuple[str, str]] = []
    for (index, segment), word in zip(commands, words):
        if word == "git":
            arguments = segment[index + 1 :]
            for position, token in enumerate(arguments):
                if token == "-C" and position + 1 < len(arguments):
                    targets.append(("git -C", arguments[position + 1]))
            push = next((i for i, token in enumerate(arguments) if token == "push"), None)
            if push is not None:
                for token in arguments[push + 1 :]:
                    if token.startswith("-"):
                        continue
                    if _looks_like_path(token):
                        targets.append(("git push destination", token))
                    break
        elif word == "cd" and "git" in words:
            target = next((t for t in segment[index + 1 :] if _looks_like_path(t)), "")
            if target:
                targets.append(("git after cd", target))
    return targets


def _resolve_target(workspace: Path, target: str) -> Path:
    path = Path(os.path.expanduser(target))
    return path if path.is_absolute() else workspace / path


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
    inside = root.resolve()
    for condition, target in _git_targets(command):
        resolved = _resolve_target(inside, target).resolve()
        if not resolved.is_relative_to(inside):
            return _block(
                _RULE_WORKSPACE_ESCAPE,
                f"refused {condition} {target!r}: it resolves to {resolved}, outside the "
                f"worker workspace {inside}. Run git against the workspace clone, or ask the "
                "planner for a card whose workspace is that directory.",
            )
    # ponytail: known ceilings, all fail-open, none of them observed in practice.
    #   - a target behind an unexpanded shell variable (`git -C "$DIR"`, `cd "$DIR"`)
    #     resolves as a literal `$DIR`; upgrade with os.path.expandvars/os.environ.
    #   - `-c core.worktree=/outside` and --git-dir/--work-tree/GIT_DIR env overrides
    #     are not parsed; upgrade by scanning `-c` and `--git-dir`/`--work-tree` values.
    #   - `cd /outside && git -C /workspace ...` is refused even though the git target
    #     is in-workspace: the cd did change where the command runs. Deliberate; keep it
    #     unless a real in-workspace command of that shape shows up.
    #   - a work tree reached through a symlinked parent compares resolved paths only.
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
        if normalized in {".hermes/pipeline.yaml", ".hermes/pipeline.yml"}:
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

# A profile's installed skill copies live under <root>/profiles/<name>/skills/.
# The trailing ``skills/`` is the boundary: a profile's memories, sessions and
# caches are its own working state, not installs, and guarding them would make
# the profile unusable.
_PROFILE_SKILL_PATH_RE = re.compile(
    r"(?<![\w-])profiles/[^/\s]+/skills(?:/|$)"
)

# A shell can express the same hand write as a redirect, a `cp`, a `tee`, or a
# `sed -i` in place. The redirect and `cp` shapes are matched by pattern, one
# pattern per writer, so a match stays attributable to a named shape in the
# refusal evidence.
_SHELL_SKILL_WRITERS = (
    re.compile(r"(?<![\w>])>{1,2}(?!&)\s*\"?'?([^\s\"'|;]+)"),
    re.compile(r"\bcp\b(?P<opts>(?:\s+-{1,2}[^\s]+)*)\s+(?:-\S+\s+)*(.+?)"
               r"(?<![\s\\])\s+([^\s\"']+)(?:\s|$)"),
)

# In-place writers are read from the token stream instead of by pattern. Their
# destination is a *file argument*, and a pattern cannot say which argument that
# is: `sed -i s/a/b/ /path` and `sed -i -e 's/a/b/' /path` both have to yield
# `/path`, and a `sed -i` written as `\b-i\b` matches nothing at all, because a
# space and a hyphen are both non-word characters so there is no word boundary
# between them. A hand edit as `sed -i s/45/295/ <profile copy>` therefore walked
# straight past the rule while the pattern sat in the source looking correct.
_INPLACE_WRITERS = frozenset({"sed", "tee"})

# A command is a sequence of pipelines; each stage is an independent writer.
_COMMAND_SEPARATORS = re.compile(r"[|;&\n]+|&&|\|\|")

# Commands that write profile skill copies ON PURPOSE. The mechanism is the
# documented path for delivering a skill; refusing it would make the guard
# block its own remedy, which is a worse defect than the one it closes.
_MECHANISM_COMMANDS = ("scripts/sync-skills.sh",)

_SKILL_WRITE_REFUSAL = (
    "refused a hand write to a profile's installed skill copy: {path}. "
    "Installed skills are the mechanism's output, not an edit surface -- a "
    "profile-local edit exists in no commit and is overwritten by the next "
    "sync, and it is the direction the drift check cannot see. Edit the "
    "source and run the mechanism instead: change `skills/<name>/` in the "
    "repository, declare the destination in `.hermes/skills-to-profiles.tsv` "
    "(a profile with no row is never delivered or checked), then run "
    "`bash scripts/sync-skills.sh`. If this skill belongs in the repository, "
    "say so and open a card for it -- do not promote a local edit into an "
    "unvetted artifact. To bypass deliberately, set PIPELINE_GUARD_DISABLE=1."
)


def _check_profile_skill_write(
    *, command: str = "", path: Any = None
) -> dict[str, str] | None:
    """Block a hand write to a profile's installed skill copy.

    Two entry shapes: a write tool naming a ``path``, and a shell command
    whose writer names one. The refusal names the mechanism because a bare
    "no" leaves the caller with no way through, and a guard that blocks
    legitimate work is only tolerable if it says what to do instead.
    """
    if not command and not isinstance(path, str):
        return None
    if any(marker in command for marker in _MECHANISM_COMMANDS):
        return None

    for candidate in _profile_skill_targets(command=command, path=path):
        return _block(_RULE_PROFILE_SKILL, _SKILL_WRITE_REFUSAL.format(path=candidate))
    return None


def _profile_skill_targets(*, command: str, path: Any) -> list[str]:
    """Every path in this call that lands inside a profile's skills/ tree."""
    if isinstance(path, str) and _is_profile_skill_path(path):
        return [path]
    if not command:
        return []

    found: list[str] = []
    for pattern in _SHELL_SKILL_WRITERS:
        for match in pattern.finditer(command):
            found.extend(_write_targets(match))
    found.extend(_inplace_write_targets(command))
    return [target for target in dict.fromkeys(found) if _is_profile_skill_path(target)]


def _inplace_write_targets(command: str) -> list[str]:
    """File arguments of every in-place writer stage in `command`.

    Splitting on the pipeline/sequence separators first is what makes this
    sound: `cp` at the end of one stage is a different writer from `sed -i` at
    the start of the next, and a stage that never names a writer contributes
    nothing. Flags and scripts are skipped, and everything after the first bare
    non-flag token is a file.
    """
    targets: list[str] = []
    for stage in _COMMAND_SEPARATORS.split(command):
        tokens = _shell_tokens(stage)
        if not tokens:
            continue
        writer = Path(tokens[0]).name
        if writer not in _INPLACE_WRITERS:
            continue
        # `sed` takes one script before its file arguments; `tee` takes none.
        script_pending = writer == "sed"
        for token in tokens[1:]:
            if token.startswith("-"):
                continue
            if script_pending:
                script_pending = False
                continue
            targets.append(token)
    return targets


def _write_targets(match: re.Match[str]) -> list[str]:
    """The destination path(s) a single writer match names.

    The redirect and tee/sed patterns capture exactly one destination; `cp`
    captures the source and the destination last, so only the final group is
    the thing being written.
    """
    if match.re is _SHELL_SKILL_WRITERS[1]:
        return [match.group(match.lastindex or 0)]
    return [match.group(1)]


def _is_profile_skill_path(candidate: str) -> bool:
    """True for an installed-copy path, false for a review worktree.

    Both shapes are decided by the same anchored pattern rather than by a
    substring: an install is `profiles/<name>/skills/...`, and a review
    worktree is `profiles/<name>/cache/scratch/...`, whose `skills/` belongs
    to a checkout and is never loaded by the profile. A `cache/scratch` test
    for "anywhere in the string" would exempt a real install whose ancestor
    directory happened to be named that -- which is exactly what happened
    here while this rule was being written, because this host's TMPDIR is
    itself a scratch directory.
    """
    return bool(_PROFILE_SKILL_PATH_RE.search(str(candidate).replace("\\", "/").strip("\"'")))


def _on_pre_tool_call(tool_name: str = "", args: Any = None, **_: Any) -> dict[str, str] | None:
    """Return a hard block directive, or ``None`` to allow the tool call."""
    if os.environ.get("PIPELINE_GUARD_DISABLE") == "1":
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
            return (
                _check_default_branch_push(command)
                or _check_workspace_escape(command)
                or _check_database(command)
                or _check_profile_skill_write(command=command)
            )
        if tool_name == "kanban_complete":
            return _check_completion(arguments)
        if tool_name in _SKILL_WRITE_TOOLS:
            return _check_profile_skill_write(path=arguments.get("path"))
        return None
    except Exception:
        logger.warning("pipeline-guard rule raised; failing closed", exc_info=True)
        return dict(_INTERNAL_ERROR)


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
