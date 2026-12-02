"""Find the real command word behind ``timeout``, ``env``, ``xargs`` and friends.

Pure and stdlib-only: the guard and the activity ledger both import it, so it
must never import anything from this package. It is a nudge-level reading (the
guard's poll block and search nudge, the ledger's misuse categories), not a
security boundary: ``bash -c``, ``$(...)``, scripts and aliases are not followed.
"""

from __future__ import annotations

import re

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
