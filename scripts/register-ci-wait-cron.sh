#!/usr/bin/env bash
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
hermes_home="${HERMES_HOME:-$HOME/.hermes}"
name="agentic-pipeline-ci-wait"
script="$hermes_home/scripts/ci-wait-tick.py"
mode="${1:---dry-run}"
if [[ "$mode" != "--dry-run" && "$mode" != "--apply" ]]; then
  printf 'usage: %s [--dry-run|--apply]\n' "$0" >&2
  exit 2
fi
printf 'repo=%s\nscript=%s\nschedule=every 5m\nname=%s\n' "$repo" "$script" "$name"
if [[ "$mode" == "--dry-run" ]]; then
  printf 'dry-run: no files or cron jobs changed\n'
  printf 'apply: %s --apply\n' "$0"
  exit 0
fi
mkdir -p "$(dirname "$script")"
cp "$repo/scripts/ci-wait-tick.py" "$script"
existing="$(hermes cron list --all)"
if [[ "$existing" == *"$name"* ]]; then
  printf 'already registered; left existing job unchanged\n'
  exit 0
fi
hermes cron create 'every 5m' --name "$name" --script "$(basename "$script")" --no-agent --deliver local
hermes cron list --all
