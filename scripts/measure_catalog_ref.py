"""The card's required standalone measurement: symmetric gate evidence, one run.

Runs PR-#12's REAL secrets module through parse_diff + scan_secrets:
  URL-form ref      -> violations = 0
  bare-SHA ref      -> violations = 1   (the false positive this card removes)
  GitHub classic PAT-> violations = 1
  NPM _authToken    -> violations = 1
  Sentry auth token -> violations = 1
No gate rule is reimplemented here; the imports ARE the gate.
"""

from agentic_pipeline.g0 import parse_diff
from agentic_pipeline.secrets import scan_secrets


def diff_for(path: str, line: str) -> str:
    body = (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        f"@@ -0,0 +1,1 @@\n"
        f"+{line}\n"
    )
    return body


SHA = "c15ab9ab356fe4b14346c15d5f62da0ad1f2b02d"  # g0:allow:secrets t_b378626e
URL = (
    "https://github.com/janne022/skafferi/blob/"
    f"{SHA}/services/core/src/skafferi/features/shopping/check.py"
)

CASES = [
    ("URL-form ref", "catalog/entries/pypi/py-date-arithmetic.json", f'  "ref": "{URL}",'),
    ("bare-SHA ref", "catalog/entries/pypi/py-date-arithmetic.json", f'  "ref": "{SHA}",'),
    ("github PAT", "catalog/entries/npm/js-date-formatting.json", '  "github_pat": "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefghij",'),  # g0:allow:secrets t_b378626e
    ("npm _authToken", "catalog/entries/npm/js-date-formatting.json", '  "_authToken": "npm_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefghij",'),  # g0:allow:secrets t_b378626e
    ("sentry token", "catalog/entries/nuget/dotnet-json.json", '  "sentry_token": "sntrys_eyJpYXkiOiIyMDI0LTAxLTAxVDAwOjAwOjAwLjAwMFoifQ=="'),  # g0:allow:secrets t_b378626e
]

if __name__ == "__main__":
    print("=== t_b378626e symmetric evidence — parse_diff + scan_secrets on 5f2040b gate ===")
    for label, path, line in CASES:
        text = diff_for(path, line)
        files = parse_diff(text)
        assert len(files) == 1 and len(files[0].added) == 1, (label, "parse broken")
        res = scan_secrets(text)
        vio = len(res.violations)
        rules = [v.rule for v in res.violations]
        print(f"{label:15} {path}")
        print(f"  added-line: {' '.join(line.split())[:96]}")
        print(f"  -> violations={vio}  rules={rules}")
    expectation = {"URL-form ref": 0, "bare-SHA ref": 1, "github PAT": 1, "npm _authToken": 1, "sentry token": 1}
    ok = True
    for label, path, line in CASES:
        n = len(scan_secrets(diff_for(path, line)).violations)
        if n != expectation[label]:
            ok = False
            print(f"MISMATCH {label}: got {n}, expected {expectation[label]}")
    print("SYMMETRIC-EVIDENCE", "PASS" if ok else "FAIL")
