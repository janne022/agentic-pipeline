#!/usr/bin/env bash
# Audit the board profiles' effective skill surface and prove it matches role.
#
# Kanban card t_8cd7f94d. The numbers this reproduces were what made the card:
# the default profile ships 88 live skills, every worker profile already has all
# of them PLUS a handful of extra repo/plugin skills, and each profile's
# `skills.disabled` deny-list was a byte-identical 33-entry copy. "Which skills
# does this role need?" therefore has to be measured, not counted from disk:
# `find -name SKILL.md` reports .archive/ too, which is exactly the discrepancy
# that made the profiles look skills-starved when they were not.
#
# Usage:
#   bash scripts/audit-profile-skills.sh            # audit and exit non-zero on findings
#   bash scripts/audit-profile-skills.sh --print    # additionally dump each deny-list
#
# Environment:
#   HERMES_PROFILE_ROOT          directory holding the worker profile directories
#                                (default: $HERMES_REAL_HOME/.hermes/profiles).
#   HERMES_DEFAULT_PROFILE_ROOT  the default profile's HOME, the directory that
#                                contains skills/ (default: the parent of
#                                HERMES_PROFILE_ROOT). Unset or absent -> exit 2.
#   HERMES_KANBAN_DB             kanban board DB used for the pinned-skill check.
#                                Unset, or a path that is not a file -> the check
#                                reports `skipped`, never `passed`.
#
# Exit codes:
#   0  no findings
#   1  at least one finding (a pinned skill denied, or identical deny-lists)
#   2  bad invocation (a path it was told to read does not exist)
#
# A stale deny-list entry -- a name that resolves to no installed skill -- is a
# cleanup item, NOT a failure: it denies nothing, so nothing is broken by it.
# It is printed under its own heading so the next prune pass has the list.
set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT_NAME="audit-profile-skills"  # g0:allow:secrets t_8cd7f94d env var name, not a secret

# --- arguments --------------------------------------------------------------
PRINT_DENY=0
for arg in "$@"; do
  case "$arg" in
    --print) PRINT_DENY=1 ;;
    -h|--help) sed -n '2,25p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "$SCRIPT_NAME: unknown argument: $arg" >&2; exit 2 ;;
  esac
done

# --- locate the roots -------------------------------------------------------
PROFILE_ROOT="${HERMES_PROFILE_ROOT:-${HERMES_REAL_HOME:-$HOME}/.hermes/profiles}"
DEFAULT_HOME="${HERMES_DEFAULT_PROFILE_ROOT:-$(dirname -- "$PROFILE_ROOT")}"

if [ ! -d "$PROFILE_ROOT" ]; then
  echo "$SCRIPT_NAME: profile root does not exist: $PROFILE_ROOT" >&2
  echo "              set ${HERMES_PROFILE_ROOT:-HERMES_PROFILE_ROOT} to the" >&2
  echo "              directory holding the worker profile directories." >&2
  exit 2
fi

if [ ! -d "$DEFAULT_HOME/skills" ]; then
  echo "$SCRIPT_NAME: default profile home has no skills/: $DEFAULT_HOME" >&2
  echo "              set HERMES_DEFAULT_PROFILE_ROOT to the directory holding" >&2
  echo "              the default profile's skills/ tree." >&2
  exit 2
fi

# --- helpers ----------------------------------------------------------------

# Skill names loadable from a skills/ tree, skipping the dot-directories Hermes
# itself excludes (mirrors agent/skill_utils.EXCLUDED_SKILL_DIRS, so this script
# and the runtime agree on what "installed" means). A profile's skills/ root
# itself is not a skill.
#
# The name is the frontmatter `name:` field, NOT the directory name: Hermes
# indexes skills by frontmatter name, so `skills.disabled` is matched against
# that. Two skills on this host prove the distinction is load-bearing -- the
# directories `mlops/models/audiocraft` and `mlops/models/segment-anything`
# declare `audiocraft-audio-generation` and `segment-anything-model`. Reading
# directory names would report a live deny as stale and let a real one through.
skill_names() {
  find "$1" -name SKILL.md -not -path '*/.git/*' -not -path '*/.archive/*' \
    -not -path '*/.hub/*' -not -path '*/.curator_backups/*' -not -path '*/.locks/*' \
    -not -path '*/node_modules/*' -not -path '*/__pycache__/*' \
    -not -path '*/site-packages/*' -not -path '*/.venv/*' -not -path '*/venv/*' \
    -not -path '*/.tox/*' -not -path '*/.nox/*' -not -path '*/.pytest_cache/*' \
    -not -path '*/.mypy_cache/*' -not -path '*/.ruff_cache/*' 2>/dev/null |
    python3 -c '
import re
import sys
from pathlib import Path

names = set()
for line in sys.stdin:
    md = Path(line.strip())
    if md.parent.name == "skills":
        continue
    # The frontmatter block is bounded by the leading `---` pair; a name field
    # after it belongs to the body, not the header.
    name = ""
    with md.open(encoding="utf-8", errors="replace") as fh:
        if fh.readline().strip() == "---":
            for raw in fh:
                if raw.strip() == "---":
                    break
                m = re.match(r"^name:\s*(.+?)\s*$", raw)
                if m:
                    name = m.group(1).strip().strip("\"\x27")
                    break
    names.add(name or md.parent.name)
for n in sorted(names):
    print(n)
'
}

# SKILL.md files parked under .archive/, counted on their own so the number a
# reader compares against "live" is the archived tree and nothing else.
# A profile with no .archive/ at all is 0, not an error: under `set -o pipefail`
# a bare `find` on a missing directory fails the whole assignment and `set -e`
# exits the script with no output, so the miss is absorbed here explicitly.
archive_count() {
  if [ ! -d "$1/.archive" ]; then
    echo 0
    return 0
  fi
  local n
  n="$(find "$1/.archive" -name SKILL.md | wc -l | tr -d ' ')" || n=0
  echo "${n:-0}"
}

# Denied skill names, one per line, read the way the RUNTIME reads them.
#
# A real YAML parse, not a line scan, because `skills.disabled` has more than
# one live shape. `hermes_cli/config.py` lists the key in
# `_SCALAR_AS_ONE_ITEM_LIST_KEYS`, so a BARE SCALAR is a one-item list:
#
#     skills:
#       disabled: frontend-ux      <- a live denial
#
# An awk scan that only understands the `- item` block form reports that
# profile as DENIED 0, pinned_denied [] and exit 0 -- a silent green for a
# denial that is really in force. `skills.platform_disabled.<platform>` is
# unioned in for the same reason: `get_disabled_skills(config, platform)`
# counts those as disabled.
#
# Parsed with the stdlib-friendly minimal reader below rather than PyYAML: the
# script must run on a host with no third-party packages, and reading does not
# write, so the file's comments and ordering are never at risk.
disabled_names() {
  [ -f "$1" ] || return 0
  python3 - "$1" <<'PY'
import re
import sys

# A tiny reader for the two shapes this key can take. Not a general YAML
# parser: it recognizes a mapping key with either an inline scalar or an
# indented block sequence, which is every form `skills.disabled` and
# `skills.platform_disabled` are written in. Anything it does not understand
# contributes nothing, and the audit reports the resulting count so a reader
# can see a suspiciously small number rather than trusting it.
lines = open(sys.argv[1], encoding="utf-8", errors="replace").read().splitlines()

def _scalar(raw):
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1]
    return raw.strip()

# An inline value that is an empty or non-scalar YAML collection is not a name:
# `disabled: []` is an EMPTY list, and `disabled: [a, b]` is a flow sequence the
# scalar reader must not turn into the single name "[a, b]". `hermes_cli`'s
# `_normalize_skill_names` accepts a list, so the flow form is live config too.
def _inline_names(rest):
    """Names carried by an inline value: a scalar, or a flow sequence."""
    if rest in ("[]", "{}"):
        return []
    if rest.startswith("[") and rest.endswith("]"):
        inner = rest[1:-1].strip()
        if not inner:
            return []
        return [_scalar(part) for part in inner.split(",") if _scalar(part)]
    if rest.startswith("{") and rest.endswith("}"):
        return []
    return [_scalar(rest)]

def _collect(key_re):
    """Names under a matching key: inline scalar, block sequence, or nested map."""
    out = []
    i = 0
    while i < len(lines):
        m = key_re.match(lines[i])
        if not m:
            i += 1
            continue
        indent = len(lines[i]) - len(lines[i].lstrip())
        rest = lines[i][indent:].split(":", 1)[1].strip()
        if rest and not rest.startswith("#"):
            # Inline form: `disabled: name` is a ONE-ITEM LIST, `disabled: []`
            # is empty, and a flow sequence contributes each of its items.
            out.extend(_inline_names(rest))
            i += 1
            continue
        i += 1
        # Block form: an indented sequence of scalars.
        while i < len(lines):
            line = lines[i]
            if not line.strip() or line.strip().startswith("#"):
                i += 1
                continue
            cur = len(line) - len(line.lstrip())
            if cur <= indent:
                break
            item = line.strip()
            if item.startswith("- "):
                out.append(_scalar(item[2:]))
            elif cur == indent + 2 and ":" in item:
                # A nested mapping (`platform_disabled:` then `cli:`) -- the
                # values under it are collected by the caller's own walk.
                pass
            i += 1
    return out

names = _collect(re.compile(r"^[ \t]*disabled:[ \t]*(.*)$"))
# `platform_disabled` at any nesting level, one entry per platform.
i = 0
while i < len(lines):
    if re.match(r"^[ \t]*platform_disabled:[ \t]*$", lines[i]):
        i += 1
        while i < len(lines):
            line = lines[i]
            if not line.strip() or line.strip().startswith("#"):
                i += 1
                continue
            cur = len(line) - len(line.lstrip())
            if cur == 0:
                break
            item = line.strip()
            if item.startswith("- "):
                names.append(_scalar(item[2:]))
            elif cur == 2 and item.endswith(":"):
                # A platform key: take everything under it as a sequence.
                i += 1
                while i < len(lines):
                    sub = lines[i]
                    if not sub.strip() or sub.strip().startswith("#"):
                        i += 1
                        continue
                    if len(sub) - len(sub.lstrip()) <= 2:
                        break
                    if sub.strip().startswith("- "):
                        names.append(_scalar(sub.strip()[2:]))
                    i += 1
                continue
            i += 1
        continue
    i += 1

seen = set()
for n in names:
    if n and n not in seen:
        seen.add(n)
        print(n)
PY
}

# Non-archived cards, one pinned skill per line. Read through the
# python3 stdlib `sqlite3` module rather than the `sqlite3` CLI: the CLI is not
# installed on every host, and a check that silently degrades to `skipped`
# because of a missing binary is a check nobody can rely on. python3 is already
# a hard dependency of this script.
#
# `done` is IN SCOPE. The card's constraint is "never deny a skill pinned on a
# non-archived card", and this used to filter `NOT IN ('done','archived')`,
# which checked strictly less than the constraint while claiming to check it --
# the round-5 finding. `archived` is the only status out of scope in both the
# card and this query.
pinned_skills() {
  local db="$1"
  [ -f "$db" ] || return 1
  python3 - "$db" <<'PY'
import json
import sqlite3
import sys

con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
try:
    rows = con.execute(
        "SELECT COALESCE(skills,'') FROM tasks "
        "WHERE status IS NULL OR status NOT IN ('archived')"
    ).fetchall()
except sqlite3.Error:
    # No such table, or a board written by a version that renamed it. Not a
    # verdict: the caller turns this into `skipped`, never `passed`.
    sys.exit(1)
names = set()
for (blob,) in rows:
    if not blob:
        continue
    try:
        names.update(json.loads(blob))
    except (json.JSONDecodeError, TypeError):
        continue
for name in sorted(n for n in names if isinstance(n, str) and n):
    print(name)
PY
}

# Is NEEDLE one whole line of LIST? Never `printf LIST | grep -q NEEDLE`: under
# `set -o pipefail`, `grep -q` exits on the first match, and if it does so
# before the writer has finished writing, the writer dies of SIGPIPE and the
# pipeline reports failure -- a real match read as "absent", only when the
# machine is loaded. A here-string has no writer process to lose that race.
has_line() {
  grep -qxF -- "$1" <<<"$2"
}

json_escape() {
  python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$1"
}

# --- inventory --------------------------------------------------------------
DEFAULT_LIVE="$(skill_names "$DEFAULT_HOME/skills")"
DEFAULT_ARCHIVED="$(archive_count "$DEFAULT_HOME/skills")"
DEFAULT_LIVE_COUNT="$(printf '%s\n' "$DEFAULT_LIVE" | grep -c . || true)"

mapfile -t PROFILES < <(
  find "$PROFILE_ROOT" -mindepth 1 -maxdepth 1 -type d -not -name '.*' |
    while read -r d; do
      # A profile the board does not use, or a tombstone, is not this audit's
      # business: `-name '.*'` already drops .deleted, and a directory with no
      # config.yaml is a leftover, not a configured profile. Reading such a
      # directory also makes the deny-list read below fail under `set -e`.
      [ -f "$d/config.yaml" ] && basename -- "$d"
    done | sort
)
if [ "${#PROFILES[@]}" -eq 0 ]; then
  echo "$SCRIPT_NAME: no configured profile directories under $PROFILE_ROOT" >&2
  exit 2
fi
PROFILE_DIRS=()
for p in "${PROFILES[@]}"; do
  PROFILE_DIRS+=("$PROFILE_ROOT/$p")
done

# --- the pinned-skill check -------------------------------------------------
# The one defect that breaks real work: a worker dispatched onto a card that
# pins a skill it can no longer load. `skipped` is a distinct third verdict on
# purpose -- a check that found nothing to compare has not passed.
#
# The pin set is the UNION over every board. A card on any board pins a skill
# for a worker on any profile, so reading ONE `HERMES_KANBAN_DB` let a second
# board's pin go unseen -- the pipeline board looked clean while a
# smart-migrator card pinned a skill planner denied. `HERMES_KANBAN_BOARDS_ROOT`
# is the honest input; the single-DB variable stays supported for a caller that
# genuinely has one board, and when both are set neither is discarded.
PINNED_FILE="$(mktemp)"
PINNED_STATUS="skipped"
PINNED_SOURCE=""
PINNED_BOARDS_JSON="[]"
trap 'rm -f "$PINNED_FILE"' EXIT

BOARD_DBS=()
if [ -n "${HERMES_KANBAN_BOARDS_ROOT:-}" ] &&
   [ -d "${HERMES_KANBAN_BOARDS_ROOT:-}" ]; then
  while read -r db; do
    [ -n "$db" ] && BOARD_DBS+=("$db")
  done < <(find "$HERMES_KANBAN_BOARDS_ROOT" -mindepth 2 -maxdepth 2 -name kanban.db |
    sort)
fi
if [ -n "${HERMES_KANBAN_DB:-}" ] && [ -f "${HERMES_KANBAN_DB:-}" ]; then
  already=0
  for known in "${BOARD_DBS[@]:-}"; do
    [ "$known" = "$HERMES_KANBAN_DB" ] && already=1
  done
  [ "$already" -eq 1 ] || BOARD_DBS+=("$HERMES_KANBAN_DB")
fi

if [ "${#BOARD_DBS[@]}" -gt 0 ]; then
  readable=0
  board_json=""
  board_sep=""
  for db in "${BOARD_DBS[@]}"; do
    # A board the reader cannot open is reported, never silently dropped: a
    # skipped board is a constraint nobody checked.
    if pinned_skills "$db" >>"$PINNED_FILE" 2>/dev/null; then
      readable=$((readable + 1))
    else
      echo "audit-profile-skills: note: board not readable, its pins were NOT checked: $db" >&2
    fi
    label="$(basename -- "$(dirname -- "$db")")"
    board_json+="${board_sep}$(json_escape "$label")"
    board_sep=", "
  done
  if [ "$readable" -gt 0 ]; then
    PINNED_STATUS="checked"
    PINNED_SOURCE="${#BOARD_DBS[@]} board(s)"
    PINNED_BOARDS_JSON="[$board_json]"
    # Union: the same skill pinned on several boards is one entry.
    sort -u "$PINNED_FILE" -o "$PINNED_FILE"
  fi
fi

PINNED_DENIED=()
if [ "$PINNED_STATUS" = "checked" ]; then
  while read -r skill; do
    [ -n "$skill" ] || continue
    for pdir in "${PROFILE_DIRS[@]}"; do
      name="$(basename -- "$pdir")"
      installed="$(skill_names "$pdir/skills")"
      denylist="$(disabled_names "$pdir/config.yaml" 2>/dev/null || true)"
      if has_line "$skill" "$installed"; then
        if has_line "$skill" "$denylist"; then
          PINNED_DENIED+=("$name|$skill")
        fi
      fi
    done
  done <"$PINNED_FILE"
fi

# --- identical deny-lists ---------------------------------------------------
# Four byte-identical copies is the defect the card found: it means the lists
# were copied rather than derived from a role, and the next reader cannot tell
# which entries are deliberate per role. Keyed by a digest, because a profile
# with an EMPTY deny-list yields an empty key and an associative array rejects
# that subscript -- two empty profiles are also a real "identical" finding.
declare -A SIG_PROFILES=()
for pdir in "${PROFILE_DIRS[@]}"; do
  name="$(basename -- "$pdir")"
  sig="$(disabled_names "$pdir/config.yaml" 2>/dev/null | sort |
    cksum | cut -d' ' -f1)"
  SIG_PROFILES["$sig"]="${SIG_PROFILES[$sig]:-}${SIG_PROFILES[$sig]:+ }$name"
done

IDENTICAL_GROUPS=()
for sig in "${!SIG_PROFILES[@]}"; do
  IFS=' ' read -r -a members <<<"${SIG_PROFILES[$sig]}"
  if [ "${#members[@]}" -gt 1 ]; then
    sorted="$(printf '%s\n' "${members[@]}" | sort | tr '\n' ' ' | sed 's/ $//')"
    IDENTICAL_GROUPS+=("$sorted")
  fi
done

# --- report -----------------------------------------------------------------
echo "$SCRIPT_NAME: default profile $DEFAULT_HOME"
echo "  live skills installed: $DEFAULT_LIVE_COUNT"
echo "  archived (inert) SKILL.md files: $DEFAULT_ARCHIVED"
echo
PROFILE_JSON=""
PROFILE_SEP=""
STALE_JSON=""
STALE_SEP=""
printf '%-18s %8s %8s %8s %8s\n' PROFILE LIVE DENIED ENABLED ARCHIVED
for pdir in "${PROFILE_DIRS[@]}"; do
  name="$(basename -- "$pdir")"
  live="$(skill_names "$pdir/skills")"
  live_count="$(printf '%s\n' "$live" | grep -c . || true)"
  denied=0
  while read -r entry; do
    [ -n "$entry" ] || continue
    if has_line "$entry" "$live"; then
      denied=$((denied + 1))
    fi
  done < <(disabled_names "$pdir/config.yaml" 2>/dev/null)
  stale=0
  while read -r entry; do
    [ -n "$entry" ] || continue
    if ! has_line "$entry" "$live"; then
      stale=$((stale + 1))
    fi
  done < <(disabled_names "$pdir/config.yaml" 2>/dev/null)
  archived="$(archive_count "$pdir/skills")"
  configured=0
  while read -r entry; do
    [ -n "$entry" ] || continue
    configured=$((configured + 1))
  done < <(disabled_names "$pdir/config.yaml" 2>/dev/null)
  printf '%-18s %8s %8s %8s %8s\n' "$name" "$live_count" "$denied" \
    "$((live_count - denied))" "$archived"
  printf '  skills.disabled entries: %s configured, %s installed-and-denied, %s stale\n' \
    "$configured" "$denied" "$stale"
  PROFILE_JSON+="${PROFILE_SEP}$(json_escape "$name"): {\"live\": $live_count, \"denied\": $denied, \"enabled\": $((live_count - denied)), \"archived\": $archived}"
  PROFILE_SEP=", "
  if [ "$PRINT_DENY" -eq 1 ] && [ "$denied" -gt 0 ]; then
    while read -r entry; do
      [ -n "$entry" ] || continue
      if has_line "$entry" "$live"; then
        printf '    - %s\n' "$entry"
      fi
    done < <(disabled_names "$pdir/config.yaml" 2>/dev/null)
  fi
done

echo
echo "skills.disabled entries that resolve to no installed skill (cleanup, not failures):"
STALE_TOTAL=0
for pdir in "${PROFILE_DIRS[@]}"; do
  name="$(basename -- "$pdir")"
  live="$(skill_names "$pdir/skills")"
  found=()
  while read -r entry; do
    [ -n "$entry" ] || continue
    if ! has_line "$entry" "$live"; then
      found+=("$entry")
    fi
  done < <(disabled_names "$pdir/config.yaml" 2>/dev/null)
  if [ "${#found[@]}" -gt 0 ]; then
    STALE_TOTAL=$((STALE_TOTAL + ${#found[@]}))
    printf '  %-18s %s\n' "$name" "${found[*]}"
    quoted=""
    inner_sep=""
    for entry in "${found[@]}"; do
      quoted+="${inner_sep}$(json_escape "$entry")"
      inner_sep=", "
    done
    STALE_JSON+="${STALE_SEP}$(json_escape "$name"): [${quoted}]"
    STALE_SEP=", "
  fi
done
if [ "$STALE_TOTAL" -eq 0 ]; then
  echo "  (none)"
fi

# --- findings ---------------------------------------------------------------
echo
PINNED_DENIED_JSON=""
if [ "${#PINNED_DENIED[@]}" -gt 0 ]; then
  echo "FINDING pinned-skill-denied: a non-archived card pins a skill that is denied here."
  PINNED_DENIED_JSON="["
  sep=""
  for pair in "${PINNED_DENIED[@]}"; do
    pname="${pair%%|*}"
    sname="${pair##*|}"
    PINNED_DENIED_JSON+="${sep}{\"profile\": $(json_escape "$pname"), \"skill\": $(json_escape "$sname")}"
    sep=", "
  done
  PINNED_DENIED_JSON+="]"
  for pair in "${PINNED_DENIED[@]}"; do
    pname="${pair%%|*}"
    sname="${pair##*|}"
    echo "  $pname denies '$sname', which ${PINNED_BOARDS_JSON} pins on a non-archived card"
  done
else
  PINNED_DENIED_JSON="[]"
fi

IDENTICAL_JSON=""
if [ "${#IDENTICAL_GROUPS[@]}" -gt 0 ]; then
  echo "FINDING identical-denylists: these profiles share a byte-identical deny-list."
  IDENTICAL_JSON="["
  sep=""
  for group in "${IDENTICAL_GROUPS[@]}"; do
    IDENTICAL_JSON+="${sep}{\"profiles\": [$(printf '%s' "$group" |
      tr ' ' '\n' | grep . | while read -r p; do printf '%s' "$(json_escape "$p"), "; done |
      sed 's/, $//')]}"
    sep=", "
  done
  IDENTICAL_JSON+="]"
  for group in "${IDENTICAL_GROUPS[@]}"; do
    echo "  identical: $group"
  done
else
  IDENTICAL_JSON="[]"
fi

echo
echo "AUDIT-JSON:$(python3 -c '
import json, sys

def obj(fragment):
    """Wrap a `key: value, ...` fragment into a JSON object.

    The shell accumulates the map without braces because a bash array cannot
    hold them without quoting the values into uselessness; the braces are added
    here, in the one place that has to be valid JSON.
    """
    fragment = fragment.strip()
    return json.loads("{" + fragment + "}") if fragment else {}

payload = {
    "default": {"live": int(sys.argv[1]), "archived": int(sys.argv[2])},
    "profiles": obj(sys.argv[3]),
    "pinned_check": sys.argv[4],
    "pinned_boards": json.loads(sys.argv[8]),
    "pinned_denied": json.loads(sys.argv[5]),
    "identical_denylists": json.loads(sys.argv[6]),
    "stale_deny_entries": obj(sys.argv[7]),
}
print(json.dumps(payload))
' "$DEFAULT_LIVE_COUNT" "$DEFAULT_ARCHIVED" "$PROFILE_JSON" "$PINNED_STATUS" \
  "$PINNED_DENIED_JSON" "$IDENTICAL_JSON" "$STALE_JSON" "$PINNED_BOARDS_JSON")"

if [ "${#PINNED_DENIED[@]}" -gt 0 ] || [ "${#IDENTICAL_GROUPS[@]}" -gt 0 ]; then
  echo "$SCRIPT_NAME: findings above must be resolved" >&2
  exit 1
fi
exit 0
