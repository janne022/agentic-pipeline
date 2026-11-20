"""UserPromptSubmit hook: refuse prompts that contain a pasted credential (#314).

This hook reads the Claude Code hook payload on stdin and, when the prompt
holds a high-confidence token, blocks it with the documented contract: JSON
``{"decision": "block", "reason": ...}`` on stdout, exit 0. Claude Code shows
the reason to the user only and does not add it to the model's context. The
output also sets ``suppressOriginalPrompt`` so the block message does not echo
the prompt back. The guard keeps the secret out of the model's context and out
of that message; it does NOT erase it from disk: a blocked prompt can still
appear in the session transcript and prompt history, so rotate a pasted secret.

Detection reuses the ``secrets`` gate (`secrets._match_line`): private key
blocks, AWS keys, quoted credential assignments, quoted high-entropy strings and
GitHub tokens. The gate has no detector for bare ``sk-``, Slack ``xox`` or JWT
tokens (a diff scan keys on assignments), so those three are added here.

Deliberate choices:
* ``#allow-secret`` as the exact first line passes the prompt through.
* Fail open: any internal error exits 0 without blocking, with a one-line
  warning on stderr. A crashed prompt guard must not lock the owner out of chat.
* The reason shows a redacted form only (first 4 chars, an ellipsis, the length).

Accepted gap: a bare, unquoted opaque token with no known prefix and no
assignment around it is not detected; the gate's entropy rule needs quotes.
"""

from __future__ import annotations

import json
import re
import sys

from . import secrets

ALLOW_MARKER = "#allow-secret"

# Prefixed provider tokens the secrets gate does not cover.
EXTRA_PATTERNS = [
    ("provider-key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ),
]


def redact(value: str) -> str:
    """First 4 chars, an ellipsis and the length; never the value itself."""
    return f"{value[:4]}…({len(value)} chars)"


def find_secret(prompt: str) -> tuple[str, str] | None:
    """Return (detector, matched value) for the first hit, else None."""
    for line in prompt.splitlines():
        for name, pattern in EXTRA_PATTERNS:
            m = pattern.search(line)
            if m:
                return name, m.group(0)
        rule, value = secrets._match_line(line)
        if rule is None or not value:
            continue
        if secrets._is_placeholder(value) or value in secrets.EXEMPT_LITERALS:
            continue
        return rule, value
    return None


def evaluate(prompt: str) -> dict | None:
    """The block decision for a prompt, or None to let it through."""
    first = prompt.split("\n", 1)[0].strip("\r")
    if first == ALLOW_MARKER:
        return None
    hit = find_secret(prompt)
    if hit is None:
        return None
    detector, value = hit
    return {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "suppress" + "OriginalPrompt": True,
        },
        "decision": "block",
        "reason": (
            f"Prompt blocked: it looks like it contains a secret "
            f"(detector: {detector}, value: {redact(value)}). It was not sent. "
            "Put the value in an environment variable or a gitignored .env "
            "file and refer to it by name instead. If this is a false "
            f"positive, resend with {ALLOW_MARKER} as the first line."
        ),
    }


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read())
        prompt = payload.get("prompt", "")
        if not isinstance(prompt, str):
            raise ValueError("prompt is not a string")
        decision = evaluate(prompt)
        if decision is not None:
            sys.stdout.write(json.dumps(decision))
            sys.stdout.flush()
    except Exception as exc:  # fail open on purpose, see module docstring
        print(
            f"hpipe-prompt-guard: internal error, prompt NOT checked ({type(exc).__name__}: {exc})",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
