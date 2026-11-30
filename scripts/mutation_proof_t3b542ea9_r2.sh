#!/usr/bin/env bash
# Mutation proof for card t_3b542ea9, round 2 (review findings 1 and 2).
#
# Three attacks, each on the code that closes a BLOCKING review finding:
#   1. revert the rule interpolation in secrets.py   (finding 2: wrong rule)
#   2. drop notes from format_gate_report           (finding 1: CLI surface)
#   3. drop notes from run_gate main()              (finding 1: CI surface)
#
# Two bugs in the first version of this script are the reason for most of what
# follows, and both are the failure this card exists to remove:
#
#   * `cd "$(dirname "$0")"` put it in scripts/. Every mutation then failed to
#     apply, pytest collected ZERO items and exited looking fine, and the
#     "revert hash MATCH" compared the hash of three empty files to itself.
#     A proof that cannot fail is worse than no proof.
#   * attack 1 replaced only the FIRST of the two interpolations, so the
#     mutated code still printed `rule: {rule}` in the second half of the note
#     and the guard could not fail.
#
# So: the repo root is asserted, the collected-count is asserted, the exit code
# is read last, every mutation replaces ALL occurrences, and the revert is
# per-file and loud.
set -uo pipefail
cd "$(dirname "$0")/.."
if [ ! -f src/agentic_pipeline/secrets.py ]; then
  echo "FATAL: not at the repo root (no src/agentic_pipeline/secrets.py)"
  exit 8
fi

SECRETS=src/agentic_pipeline/secrets.py
RUNNER=src/agentic_pipeline/runner.py
INIT=src/agentic_pipeline/init.py

# The fix is COMMITTED first, so `git checkout --` restores exactly the fixed
# state and no patch juggling is needed. An earlier version captured the fix as
# a patch, deleted it in an EXIT trap, and then failed to re-apply it — losing
# the change under test. `git restore` from a commit that contains the fix
# cannot fail that way.
if ! git diff --quiet -- "$SECRETS" "$RUNNER" "$INIT"; then
  echo "FATAL: uncommitted changes in the files under test — commit first, or"
  echo "       the revert step restores pre-fix code and calls it a match."
  exit 8
fi
echo "fix is committed at $(git rev-parse --short HEAD); revert is git checkout --"

revendor() {
  uv run python -c "from pathlib import Path; from agentic_pipeline.init import vendor_pipeline; vendor_pipeline(Path('.'))" >/dev/null
}

run_tests() {
  # The collected-count line is ASSERTED, not just printed: a wrong test path
  # collects 0 items and exits 0, which looks exactly like a passing guard.
  local out rc
  out=$(uv run pytest -q \
    tests/test_secrets.py::TestEnumerateGitRefAllowlist::test_receipt_names_the_rule_that_actually_fired \
    tests/test_cli.py::TestNotesReachTheUser \
    tests/test_init.py::TestVendor::test_vendored_runner_prints_the_exemption_note \
    2>&1)
  rc=$?
  echo "$out" | grep -E '[0-9]+ (passed|failed)|no tests ran' | tail -1
  if ! echo "$out" | grep -qE '[1-9][0-9]* (passed|failed)'; then
    echo "ANTI-VACUITY: collected 0 items — this run settles nothing"
    return 9
  fi
  # exit code LAST, so a trailing grep/pipe cannot turn the run into a no-op
  return $rc
}

DETECTED=0
UNDETECTED=0

attack() {
  local name="$1" file="$2" from="$3" to="$4"
  local count baseline after rc
  count=$(grep -cF "$from" "$file")
  echo ""
  echo "=== ATTACK: $name ==="
  echo "anchor occurrences in $file: $count"
  if [ "$count" -eq 0 ]; then
    echo "RESULT: NO-OP MUTATION — anchor not found, proof invalid"
    exit 9
  fi
  baseline=$(cat "$file" | sha256sum | cut -c1-16)

  # ALL occurrences, not the first: a partial mutation can leave the property
  # under test intact and the guard looking green for the wrong reason.
  python3 - "$file" "$from" "$to" <<'PY'
import sys
path, frm, to = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(path, encoding="utf-8").read()
n = text.count(frm)
assert n >= 1, "anchor vanished"
open(path, "w", encoding="utf-8").write(text.replace(frm, to))
print(f"mutated {n} occurrence(s)")
PY
  # the vendored copy is generated; re-vendor so the mutation reaches CI's copy
  revendor

  echo "--- test run under mutation (expect FAIL) ---"
  run_tests
  rc=$?

  # Revert to the committed (fixed) state. The fix is in HEAD, so
  # `git checkout --` restores it exactly; per-file hash proves it did.
  git checkout -- "$file"
  revendor
  after=$(cat "$file" | sha256sum | cut -c1-16)

  if [ "$rc" -eq 0 ]; then
    echo "RESULT: NOT DETECTED (tests passed under mutation) — GUARD IS DECORATION"
    UNDETECTED=$((UNDETECTED + 1))
  else
    echo "RESULT: DETECTED (tests went red under mutation)"
    DETECTED=$((DETECTED + 1))
  fi
  echo "revert hash for $file: $after (baseline $baseline) $([ "$after" = "$baseline" ] && echo MATCH || echo MISMATCH)"
  if [ "$after" != "$baseline" ]; then
    echo "FATAL: revert of $file did not restore the baseline"
    exit 8
  fi
}

# Attack 1 must hit BOTH interpolations in the note. The original hardcoded the
# rule twice ("exempted high-entropy literal" and "(rule: high-entropy)"), and
# mutating only the first leaves "(rule: {rule})" intact — the receipt still
# names the real rule, so the guard is green for the wrong reason. That is
# exactly what the first run of this script reported as a false PASS.
attack "rule interpolation reverted to the hardcoded high-entropy" \
  "$SECRETS" '{rule} literal at' 'high-entropy literal at'
attack "rule in the receipt body reverted to high-entropy" \
  "$SECRETS" '(rule: {rule}; enumerated' '(rule: high-entropy; enumerated'

attack "notes dropped from format_gate_report" \
  "$RUNNER" '        lines.append(f"  note: {line}")' '        pass'

attack "notes dropped from run_gate main()" \
  "$INIT" '        for line in format_gate_report(gate):
            print(line)' '        pass'

echo ""
echo "=== SUMMARY: $DETECTED detected, $UNDETECTED undetected ==="
[ "$UNDETECTED" -eq 0 ] || exit 1
