#!/usr/bin/env bash
# Smoke test of a built wheel's gate entry (#429): `apipe gate secrets` run from
# the wheel, as a release-pinned repository's hook runs it, on a scratch
# repository. A clean diff must pass; a planted finding must fail.
# Usage: scripts/smoke_gate_wheel.sh <path-to-wheel>
set -euo pipefail
WHEEL="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT
cd "$SCRATCH"
git init -q -b main .
git config user.email smoke@example.invalid
git config user.name smoke
printf 'hello\n' > README.md
git add README.md
git commit -q -m base
BASE="$(git rev-parse HEAD)"
git checkout -q -b change

run_gate() {
  APIPE_DIFF_SOURCE="$BASE...HEAD" PYTHONUTF8=1 \
    uvx --from "$WHEEL" --python 3.12 apipe gate secrets
}

# Clean diff: expect pass.
printf 'more text\n' > notes.txt
git add notes.txt
git commit -q -m clean
if ! run_gate; then
  echo "::error::the wheel's secrets gate failed on a clean diff"
  exit 1
fi
echo "clean diff: gate passed"

# Planted finding, built at run time so no secret-shaped literal is in this file.
printf 'aws = "AKIA%s"\n' ABCDEFGHIJKLMNOP > leak.txt
git add leak.txt
git commit -q -m planted
# A finding is exit 1 (runner.run_checks: `1 if failed else 0`) AND a
# "FAIL: secrets" report line naming the planted file. A crash (traceback, usage
# error exit 2, or exit 1 without the report) is not a finding (#616).
set +e
PLANTED_OUT="$(run_gate 2>&1)"
PLANTED_RC=$?
set -e
if [ "$PLANTED_RC" -eq 0 ]; then
  echo "::error::the wheel's secrets gate passed a diff with a planted finding"
  exit 1
fi
# Matched without a pipe: under pipefail, `printf | grep -q` fails on a match when
# grep exits first and printf dies of SIGPIPE.
if [ "$PLANTED_RC" -ne 1 ] || [[ $PLANTED_OUT != *'FAIL: secrets'* ]] \
   || [[ $PLANTED_OUT != *'leak.txt'* ]]; then
  echo "::error::the wheel's secrets gate crashed on the planted run (exit $PLANTED_RC, no finding for leak.txt); output:"
  printf '%s\n' "$PLANTED_OUT"
  exit 1
fi
printf '%s\n' "$PLANTED_OUT"
echo "planted finding: gate failed as expected"
