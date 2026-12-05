"""The dev MCP server's published tool specs: names, descriptions, schemas.

Data only, no server machinery and no entry-point import, so a library module
(`feature_surfaces`) can read the tool names without importing `dev_mcp`.
`dev_mcp` pairs each spec with its handler by name.
"""

from __future__ import annotations

from typing import Any

DEFAULT_MAX_BYTES = 4096
MIN_MAX_BYTES = 512
DEFAULT_GATES = ("secrets", "g0-laziness", "db-guard", "pr-checklist",
                 "supply-chain", "decision-citation")

_WORKTREE = {"type": "string", "description": "Absolute path of the worktree to act on."}
_MAX_BYTES = {"type": "integer", "minimum": MIN_MAX_BYTES, "default": DEFAULT_MAX_BYTES,
              "description": "UTF-8 byte cap on the returned JSON (lists are cut on whole rows)."}
_BASE = {"type": "string", "default": "main", "description": "Base branch; the diff is origin/<base>...HEAD."}
_FETCH = {"type": "boolean", "default": True, "description": "git fetch origin <base> first."}
_REPO = {"type": "string", "description": "OWNER/NAME for gh; default: the worktree's remote."}
_TAIL = {"type": "integer", "minimum": 0, "default": 12, "description": "Traceback lines kept per failure."}


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": {**properties, "max_bytes": _MAX_BYTES},
            "required": required, "additionalProperties": False}


#: (name, description, input schema), in listing order.
SPECS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    (
        "wsl_pytest",
        "Run pytest on a snapshot of the worktree (tracked + untracked files, LF) inside the "
        "hermes-runner WSL distro, as CI does. Returns exit code, pass/fail/skip/error counts, "
        "failing node ids and the last lines of each traceback. Use instead of `wsl ... pytest | tail`.",
        _schema({
            "worktree": _WORKTREE,
            "args": {"description": "pytest arguments, a list or one shell-quoted string. "
                                    "`-q -rfE` are added when missing.",
                     "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
            "timeout_s": {"type": "integer", "minimum": 1,
                          "description": "Wall-clock limit of the run in seconds (default "
                                         "APIPE_DEV_TEST_TIMEOUT_S, 1500); clamped so slot "
                                         "wait + run stays under 1700 s."},
            "tail_lines": _TAIL,
        }, ["worktree"]),
    ),
    (
        "pr_state",
        "One PR's state for its current head: head SHA, base, whether the local HEAD equals the "
        "head, mergeability, required and other checks (failing and pending named), acceptance "
        "checkbox counts, and the last qa-judge VERDICT line. Use instead of several `gh pr` calls.",
        _schema({"worktree": _WORKTREE, "pr": {"type": ["integer", "string"]}, "repo": _REPO},
                ["worktree", "pr"]),
    ),
    (
        "ci_failure",
        "Why CI failed: the failed jobs of a PR's failing runs (or of one run), with only the "
        "pytest summary, failure tails, gate findings and ##[error] lines from --log-failed.",
        _schema({
            "worktree": _WORKTREE,
            "pr_or_run": {"type": ["integer", "string"],
                          "description": "PR number, run id, `pr:N` or `run:ID`. Bare numbers of 8+ "
                                         "digits are run ids."},
            "repo": _REPO,
            "tail_lines": _TAIL,
        }, ["worktree", "pr_or_run"]),
    ),
    (
        "run_gates",
        "Run the diff gates via .apipe/pipeline/run_gate.py with "
        "APIPE_DIFF_SOURCE=refs/remotes/origin/<base>...HEAD. Returns the passing gate names and "
        "only the findings of the others. Pass `pr` (or `body_file`) so pr-checklist and "
        "decision-citation see the PR body.",
        _schema({
            "worktree": _WORKTREE,
            "base": _BASE,
            "gates": {"type": "array", "items": {"type": "string"}, "default": list(DEFAULT_GATES)},
            "pr": {"type": ["integer", "string"], "description": "Read the PR body from this PR."},
            "body_file": {"type": "string", "description": "Read the PR body from this file."},
            "repo": _REPO,
            "fetch": _FETCH,
        }, ["worktree"]),
    ),
    (
        "diff_summary",
        "The branch's change against its base: `git diff --stat` and the hunk headers per file. "
        "Read the files you need afterwards with Read offset/limit.",
        _schema({
            "worktree": _WORKTREE,
            "base": _BASE,
            "fetch": _FETCH,
            "max_hunks_per_file": {"type": "integer", "minimum": 1, "default": 15},
        }, ["worktree"]),
    ),
)

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _description, _schema_ in SPECS)
