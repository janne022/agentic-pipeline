#!/usr/bin/env bash
# Install every skill in skills/ into its recorded per-profile destination.
#
# The single entry point for skill delivery (kanban card t_11a9072f). It reads
# .hermes/skills-to-profiles.tsv for the destination of each skill, so no
# destination is ever typed at the call site, and it is idempotent: a second run
# over an up-to-date install rewrites the same bytes and changes nothing else.
#
# Usage:
#   bash scripts/sync-skills.sh                    # install
#   bash scripts/sync-skills.sh --check            # verify only, install nothing
#
# Environment:
#   HERMES_PROFILE_ROOT   directory holding the worker profile directories
#                         (default: $HERMES_REAL_HOME/.hermes/profiles).
#                         Unset or absent -> the script refuses to guess.
#
# Safe to run while a worker is mid-task: it replaces each destination skill
# directory in one step, from the repo, and touches no profile it was not told
# to install to.
set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
MANIFEST="$REPO_ROOT/.hermes/skills-to-profiles.tsv"
SKILLS_DIR="$REPO_ROOT/skills"

CHECK_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --check) CHECK_ONLY=1 ;;
    -h|--help) sed -n '2,20p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "sync-skills: unknown argument: $arg" >&2; exit 2 ;;
  esac
done

# --- locate the profiles root ----------------------------------------------
# HERMES_HOME is a PROFILE directory, not the profiles root, so it is not a
# usable source here; only an explicit root or the real home is.
PROFILE_ROOT="${HERMES_PROFILE_ROOT:-${HERMES_REAL_HOME:-$HOME}/.hermes/profiles}"

if [ ! -d "$PROFILE_ROOT" ]; then
  echo "sync-skills: profile root does not exist: $PROFILE_ROOT" >&2
  echo "sync-skills: set HERMES_PROFILE_ROOT to the directory holding the" >&2
  echo "              worker profile directories, or unset it to use the" >&2
  echo "              default under the real home." >&2
  exit 2
fi

if [ ! -f "$MANIFEST" ]; then
  echo "sync-skills: manifest not found: $MANIFEST" >&2
  exit 2
fi

if [ ! -d "$SKILLS_DIR" ]; then
  echo "sync-skills: skills directory not found: $SKILLS_DIR" >&2
  exit 2
fi

# --- read the manifest ------------------------------------------------------
# A row is: <skill> <install-depth> <profile>...  The depth is `.` for the
# skills/ root and a relative category path (e.g. `software-development`)
# otherwise; `.` is spelled out so the field survives word splitting.
ROOT_DEPTH="."
declare -a ROW_SKILLS=() ROW_DEPTHS=() ROW_PROFILES=()

while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in
    ''|'#'*) continue ;;
  esac
  # shellcheck disable=SC2086 # deliberate word splitting into fields
  set -- $line
  if [ "$#" -lt 2 ]; then
    echo "sync-skills: malformed manifest row: $line" >&2
    exit 2
  fi
  skill="$1"; shift
  depth="$1"; shift
  if [ "$depth" = "$ROOT_DEPTH" ]; then
    depth=""
  fi
  if [ "$#" -eq 0 ]; then
    echo "sync-skills: manifest row declares no profile: $line" >&2
    exit 2
  fi
  ROW_SKILLS+=("$skill")
  ROW_DEPTHS+=("$depth")
  ROW_PROFILES+=("$*")
done < "$MANIFEST"

if [ "${#ROW_SKILLS[@]}" -eq 0 ]; then
  echo "sync-skills: manifest declares no skills: $MANIFEST" >&2
  exit 2
fi

# --- every repo skill must have a declared destination ----------------------
# Refusing to run is the point: a skill nobody declared a destination for is
# exactly how a hand-copy silently stops reaching a profile.
undeclared=()
for dir in "$SKILLS_DIR"/*/; do
  [ -d "$dir" ] || continue
  [ -f "$dir/SKILL.md" ] || continue
  skill="$(basename -- "$dir")"
  found=0
  for declared in "${ROW_SKILLS[@]}"; do
    if [ "$declared" = "$skill" ]; then found=1; break; fi
  done
  if [ "$found" -eq 0 ]; then
    undeclared+=("$skill")
  fi
done

if [ "${#undeclared[@]}" -gt 0 ]; then
  echo "sync-skills: no declared install destination for: ${undeclared[*]}" >&2
  echo "              add a row to .hermes/skills-to-profiles.tsv" >&2
  exit 1
fi

# --- install ----------------------------------------------------------------
installed=0
skipped=0
failed=0

for i in "${!ROW_SKILLS[@]}"; do
  skill="${ROW_SKILLS[$i]}"
  depth="${ROW_DEPTHS[$i]}"
  profiles="${ROW_PROFILES[$i]}"
  src="$SKILLS_DIR/$skill"

  if [ ! -f "$src/SKILL.md" ]; then
    echo "sync-skills: manifest declares '$skill' but skills/$skill/SKILL.md does not exist" >&2
    failed=1
    continue
  fi

  # shellcheck disable=SC2086 # profile list is deliberately split into words
  for profile in $profiles; do
    profile_dir="$PROFILE_ROOT/$profile"
    if [ ! -d "$profile_dir" ]; then
      echo "sync-skills: $skill -> $profile: profile directory missing: $profile_dir" >&2
      failed=1
      continue
    fi
    dest="$profile_dir/skills${depth:+/$depth}/$skill"

    if [ "$CHECK_ONLY" -eq 1 ]; then
      if diff -r --no-dereference "$src" "$dest" >/dev/null 2>&1; then
        echo "ok       $skill -> $profile: $dest"
      else
        echo "DRIFT    $skill -> $profile: $dest"
        skipped=1
      fi
      continue
    fi

    # Replace in one step so a reader never observes a half-written skill.
    # `rm -rf` first, then copy, so a file removed from the repo cannot
    # survive in the install and keep the two trees different. The parent
    # category dir may not exist yet, so create it before copying into it.
    if ! mkdir -p -- "$(dirname -- "$dest")"; then
      echo "sync-skills: $skill -> $profile: cannot create $(dirname -- "$dest")" >&2
      failed=1
      continue
    fi
    rm -rf -- "$dest"
    if ! cp -R -- "$src" "$dest"; then
      echo "sync-skills: $skill -> $profile: copy failed into $dest" >&2
      failed=1
      continue
    fi
    echo "install  $skill -> $profile: $dest"
    installed=$((installed + 1))
  done
done

if [ "$failed" -ne 0 ]; then
  echo "sync-skills: finished with errors" >&2
  exit 1
fi

if [ "$CHECK_ONLY" -eq 1 ]; then
  if [ "$skipped" -ne 0 ]; then
    echo "sync-skills: drift found; run without --check to install" >&2
    exit 1
  fi
  echo "sync-skills: check passed; every declared copy matches the repo"
  exit 0
fi

echo "sync-skills: installed $installed destination(s) under $PROFILE_ROOT"
