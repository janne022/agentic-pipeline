"""secrets gate — gitleaks-style scan on ADDED lines only (t_0b7d66f8 c7 section 4).

v1 = fixed pattern set, no external dependency. Allowlist pragma: g0:allow:secrets.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .g0 import DiffFile, Violation, parse_diff, PRAGMA_RE


@dataclass
class SecretsResult:
    violations: list[Violation] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def __iter__(self):
        return iter(self.violations)

    def __len__(self) -> int:
        return len(self.violations)


# (rule, pattern) — ordered; first match wins per line
PATTERNS = [
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws-key", re.compile(r"AKIA[0-9A-Z]{16}")),
    (
        "api-key",
        re.compile(
            r"(?:api[_-]?key|apikey|secret|token|password)"
            r"\s*[=:]\s*['\"]([^'\"]{8,})['\"]",
            re.I,
        ),
    ),
]

# values that are obviously not secrets
PLACEHOLDERS = re.compile(
    r"^(?:x+|\.+|\*+|<[^>]*>|\$\{[^}]*\}|\$[A-Z_]+|%[a-z]+%|your[_-]?api[_-]?key.*|"
    r"your[_-]?secret.*|your[_-]?token.*|changeme|placeholder|example|dummy|"
    r"test|sample|none|null|true|false|0+|xx|xxx)+$",
    re.I,
)

ENTROPY_MIN = 20
ENTROPY_THRESHOLD = 3.5  # bits/char for base64-ish charset variety


def _shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    freq: dict[str, int] = {}
    for c in s:
        freq[c] = freq.get(c, 0) + 1
    return -sum((n / len(s)) * math.log2(n / len(s)) for c, n in freq.items())


def _is_placeholder(value: str) -> bool:
    if PLACEHOLDERS.match(value):
        return True
    # value referencing config/env (not a literal)
    if re.match(r"^(?:os\.environ|env|config|settings|process\.env)", value):
        return True
    return False


def scan_secrets(diff_text: str) -> SecretsResult:
    """Scan ADDED lines only for secret-shaped literals.

    Allowlist pragma (t_0b7d66f8 c7 §4): `g0:allow:secrets` plus a reference
    (kanban task id or issue #) allows the hit WITH a note; a pragma without
    a reference is itself a violation (pragma-no-reference).
    """
    result = SecretsResult()
    files = parse_diff(diff_text)
    for f in files:
        for line_no, text in f.added:
            pm = PRAGMA_RE.search(text)
            if pm and pm.group(1) == "secrets":
                reference = pm.group(2).strip()
                if reference:
                    result.notes.append(
                        f"secrets: allowed hit at {f.path}:{line_no} "
                        f"(reference: {reference})"
                    )
                    continue
                result.violations.append(
                    Violation(
                        "pragma-no-reference", f.path, line_no, text.strip(),
                        gate="secrets",
                    )
                )
                continue
            rule, value = _match_line(text)
            if rule is None:
                continue
            if _is_placeholder(value or ""):
                continue
            result.violations.append(
                Violation(rule, f.path, line_no, _redact(text.strip()), gate="secrets")
            )
    return result


def _match_line(text: str) -> tuple[str | None, str | None]:
    for rule, pattern in PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        if rule == "api-key":
            value = m.group(1)
            if PLACEHOLDERS.match(value):
                return None, None
            return "api-key", value
        return rule, m.group(0)
    # high-entropy string literal >= 20 chars
    for m in re.finditer(r"['\"]([A-Za-z0-9+/=_-]{20,})['\"]", text):
        value = m.group(1)
        if _is_placeholder(value):
            continue
        if _shannon_entropy(value) >= ENTROPY_THRESHOLD:
            return "high-entropy", value
    return None, None


def _redact(text: str) -> str:
    """Keep the line recognizable without printing a full secret."""
    if len(text) > 24:
        return text[:16] + "..." + text[-4:]
    return text
