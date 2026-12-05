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
if run_gate; then
  echo "::error::the wheel's secrets gate passed a diff with a planted finding"
  exit 1
fi
echo "planted finding: gate failed as expected"
