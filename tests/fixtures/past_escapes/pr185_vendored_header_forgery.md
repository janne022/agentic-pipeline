# Past escape: vendored path forged through the `diff --git` header

- PR: #185 (`claude/vendored-trees`), review round 1, finding `185.1.1`
  (blocking, class security, `data/review-findings/labels.jsonl`).
- Escaped in commit: `32a4a5d33f` (`feat(gates): manifest vendored: list ...`).
  `g0.py` read the path with `head.split(" b/", 1)[-1]`.
- Fixed in: `399f38772c` (`fix(gates): derive diff file paths from ---/+++ and
  rename lines, not the diff --git split`).
- What escaped: a file `src/q b/skills/imp/evil.py` parsed as
  `skills/imp/evil.py`, matched the vendored entry `skills/imp`, and was dropped
  from `secrets`, `g0-laziness` and `db-guard`.
- Excerpt: `pr185_vendored_header_forgery.diff`, the real header shape git emits.
  `{ADDED}` is the added line; the test fills it in. The finding does not record
  the original added line, so the test uses a fake credential of the same
  shape as a real key (built in the test so this PR's diff does not trip
  `secrets`). It is not a real credential.
- Test: `tests/test_past_escapes.py`.
