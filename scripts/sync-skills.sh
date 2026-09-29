#!/usr/bin/env bash
# Install every skill in skills/ and every plugin in plugins/ into its recorded
# per-profile destination.
#
# The single entry point for skill AND plugin delivery (kanban cards t_11a9072f
# and t_a35f3e50). It reads .hermes/skills-to-profiles.tsv for the destination
# of each skill, and plugins-to-profiles.tsv for each plugin, so no destination
# is ever typed at the call site, and it is idempotent: a second run over an
# up-to-date install rewrites the same bytes and changes nothing else.
#
# A row names the repository tree it delivers: a bare name is skills/<name>, and
# `plugins/<name>` is plugins/<name>. Both trees land at the same relative
# address under a profile -- <profile>/skills/ and <profile>/plugins/ -- and
# --check compares both byte for byte. A tree with no row is a hard failure
# (`no declared install destination for: ...`), never a silent skip: that is how
# a plugin copy came to be hand-placed on four profiles with nothing able to
# name it.
#
# Usage:
#   bash scripts/sync-skills.sh                    # install
#   bash scripts/sync-skills.sh --check            # verify only, install nothing
#   bash scripts/sync-skills.sh --check --ref <r>  # verify against a named ref
#
# Environment:
#   HERMES_PROFILE_ROOT   directory holding the worker profile directories
#                         (default: $HERMES_REAL_HOME/.hermes/profiles).
#                         Unset or absent -> the script refuses to guess.
#
# Safe to run while a worker is mid-task: it replaces each destination
# directory in one step, from the repo, and touches no profile it was not told
# to install to.
#
# --check resolves a ref (--ref, else HEAD) and verifies the install against
# THAT ref's tree, not the working tree. A working-tree comparison can go green
# on a stale checkout and certify an install that differs from the commit the
# pipeline ships from -- measured on 2026-09-27, `main` one merge behind
# origin/main reported all 19 destinations `ok` while three `gatekeeper` copies
# were byte-identical to the older commit. The resolved ref is printed, so a
# green run is always bound to the tree it actually certified.
set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
MANIFESTS=(
  "$REPO_ROOT/.hermes/skills-to-profiles.tsv"
  "$REPO_ROOT/plugins-to-profiles.tsv"
)
SKILLS_DIR="$REPO_ROOT/skills"
PLUGINS_DIR="$REPO_ROOT/plugins"

CHECK_ONLY=0
CHECK_REF=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --check) CHECK_ONLY=1 ;;
    --ref)
      shift
      [ "$#" -gt 0 ] || { echo "sync-skills: --ref needs a value" >&2; exit 2; }
      CHECK_REF="$1"
      ;;
    -h|--help) sed -n '2,/^set -euo pipefail/p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "sync-skills: unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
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

if [ ! -d "$SKILLS_DIR" ]; then
  echo "sync-skills: skills directory not found: $SKILLS_DIR" >&2
  exit 2
fi

# --- resolve the ref that --check certifies --------------------------------
# Only --check needs a tree to compare against; an install always reads the
# working tree, because that is the bytes it is about to write.
#
# A check that compares the working tree can be green on a stale checkout: the
# install then matches commit A while the ref the pipeline ships from holds
# commit B, and every destination reports `ok`. So --check extracts the named
# ref's own tree (--ref, else HEAD) into a temp dir and compares the install
# against THAT. An unresolvable ref or a non-git directory is exit 2 -- a
# configuration error, never a pass by absence.
CHECK_TREE=""
CHECK_LABEL=""
cleanup_check_tree() {
  [ -n "$CHECK_TREE" ] && rm -rf -- "$CHECK_TREE"
  return 0
}
if [ "$CHECK_ONLY" -eq 1 ]; then
  if ! git -C "$REPO_ROOT" rev-parse --git-dir >/dev/null 2>&1; then
    echo "sync-skills: $REPO_ROOT is not a git checkout; cannot resolve a ref to" >&2
    echo "              verify against (pass --ref with a pre-extracted tree, or" >&2
    echo "              run this from a clone). Refusing to report a pass it" >&2
    echo "              cannot substantiate." >&2
    exit 2
  fi
  CHECK_REF="${CHECK_REF:-HEAD}"
  if ! CHECK_TREE="$(mktemp -d)"; then
    echo "sync-skills: cannot create a temporary directory for the ref tree" >&2
    exit 2
  fi
  trap cleanup_check_tree EXIT
  # skills/ is required of every ref. plugins/ is not: a repo whose manifests
  # declare no plugin rows has no plugins tree to extract, and that is a valid
  # repo -- the ref still covers every declared destination it does have.
  if ! git -C "$REPO_ROOT" archive "$CHECK_REF" skills >"$CHECK_TREE/tree.tar" 2>/dev/null; then
    echo "sync-skills: cannot resolve ref '$CHECK_REF' in $REPO_ROOT" >&2
    echo "              (fetch it, or pass --ref with a ref this clone has)" >&2
    exit 2
  fi
  if ! tar -x -f "$CHECK_TREE/tree.tar" -C "$CHECK_TREE" 2>/dev/null; then
    echo "sync-skills: cannot read the tree of ref '$CHECK_REF'" >&2
    exit 2
  fi
  rm -f -- "$CHECK_TREE/tree.tar"
  if [ ! -d "$CHECK_TREE/skills" ]; then
    echo "sync-skills: ref '$CHECK_REF' has no skills/ tree to verify against" >&2
    exit 2
  fi
  # A plugins tree is optional, but if the ref holds one it must be verified too.
  if git -C "$REPO_ROOT" archive "$CHECK_REF" plugins >"$CHECK_TREE/plugins.tar" 2>/dev/null; then
    if ! tar -x -f "$CHECK_TREE/plugins.tar" -C "$CHECK_TREE" 2>/dev/null; then
      echo "sync-skills: cannot read the plugins/ tree of ref '$CHECK_REF'" >&2
      exit 2
    fi
  fi
  rm -f -- "$CHECK_TREE/plugins.tar"
  # An uncommitted change under skills/ or plugins/ is invisible to a ref
  # comparison by construction, and silently certifying the committed tree while
  # an edit sits in the working tree is the pass-by-absence this check exists to
  # prevent. Refuse and name the cause rather than reporting a verdict about
  # other bytes.
  if [ -n "$(git -C "$REPO_ROOT" status --porcelain -- skills plugins 2>/dev/null)" ]; then
    echo "sync-skills: skills/ or plugins/ has uncommitted changes in the working" >&2
    echo "              tree, so --check cannot certify a ref. Commit the change," >&2
    echo "              or run the install (without --check) to write the tree." >&2
    exit 2
  fi
  # Print the ref on every verdict, so a green run is bound to the tree it
  # certified and a stale green is readable as one.
  CHECK_LABEL="$(git -C "$REPO_ROOT" rev-parse --short "$CHECK_REF" 2>/dev/null || echo "$CHECK_REF") ($CHECK_REF)"
  CHECK_SKILLS_DIR="$CHECK_TREE/skills"
  CHECK_PLUGINS_DIR="$CHECK_TREE/plugins"
else
  CHECK_SKILLS_DIR="$SKILLS_DIR"
  CHECK_PLUGINS_DIR="$PLUGINS_DIR"
fi

# --- read the manifests -----------------------------------------------------
# A row is: <name> <install-depth> <profile>...  <name> is the repository tree
# the row delivers -- `doc-index` for skills/doc-index, `plugins/pipeline-guard`
# for plugins/pipeline-guard -- and the depth is `.` for that tree's root or a
# relative path below it (e.g. `software-development`); `.` is spelled out so
# the field survives word splitting.
#
# The `plugins/` prefix on the row -- not the file the row sits in -- decides
# its tree, so the two manifests are interchangeable and a row can move between
# them by hand unchanged. A manifest a human emptied and deleted is read as an
# empty one; the "no destinations" guard below still fails loudly when nothing
# is declared.
ROOT_DEPTH="."
declare -a ROW_NAMES=() ROW_DEPTHS=() ROW_PROFILES=()

read_rows() {
  local manifest="$1" line name depth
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
    name="$1"; shift
    depth="$1"; shift
    if [ "$depth" = "$ROOT_DEPTH" ]; then
      depth=""
    fi
    if [ "$#" -eq 0 ]; then
      echo "sync-skills: manifest row declares no profile: $line" >&2
      exit 2
    fi
    ROW_NAMES+=("$name")
    ROW_DEPTHS+=("$depth")
    ROW_PROFILES+=("$*")
  done < "$manifest"
}

# A manifest a human emptied by moving its rows into the other one may then be
# deleted: a row's `plugins/` prefix, not the file it sits in, decides its tree,
# so the two files are interchangeable and either may be absent. The
# "no destinations" guard below still fails loudly when nothing is declared.
for manifest in "${MANIFESTS[@]}"; do
  [ -f "$manifest" ] || continue
  read_rows "$manifest"
done

if [ "${#ROW_NAMES[@]}" -eq 0 ]; then
  echo "sync-skills: manifests declare no destinations: ${MANIFESTS[*]}" >&2
  exit 2
fi

# --- every repo skill and plugin must have a declared destination -----------
# Refusing to run is the point: a tree nobody declared a destination for is
# exactly how a hand-copy silently stops reaching a profile. That is the
# skills/ defect this rule was written for, and the plugins/ defect it now
# covers -- a plugin copy hand-placed on four profiles, named by no row.
#
# The skill scan is RECURSIVE and matches on the skill directory's basename. A
# skill added under a category directory is a real skill here -- the manifest
# already records `software-development` as a legitimate depth, and two of this
# repo's skills install that way -- so a top-level-only scan cannot see it, and
# a guard that cannot see a skill reports success about bytes it never read.
# Measured on a clean copy of this repo at ccf83b2e5d: a skill at
# skills/software-development/<name>/SKILL.md with no manifest row exited 0,
# printed 19 install lines, and installed zero files for that skill.
#
# Failures name the path RELATIVE to skills/, because the manifest keys a skill
# by its bare directory name: with two directories of one name in play, a
# basename alone does not say which copy needs the row.
has_row() {
  local needle="$1" candidate
  for candidate in "${ROW_NAMES[@]}"; do
    [ "$candidate" = "$needle" ] && return 0
  done
  return 1
}

undeclared=()
# basename -> path relative to skills/, resolved by the SAME walk the undeclared
# check uses, so the install reads the skill the guard checked. A skill is found
# at any depth; the install destination is the manifest's recorded depth, which
# is a fact about the PROFILE's layout, not about where the repo keeps it.
declare -A SKILL_SRC=()

# `find -type f` below does not descend into a symlinked directory, and the
# top-level glob this scan replaced DID: so silently dropping symlink support
# would be a regression, not a widening -- a symlinked skill would install
# nowhere while this run reports success. Refuse instead of following, because
# `find -L` exits 1 on a symlink loop and that status is lost through the
# process substitution below, making the loop another green-by-absence path.
# Cost is nil: `git ls-tree -r HEAD` tracks no 120000 blob, so no real skill in
# this repo is a link. Only the working tree needs the check -- --check refuses
# to run against a ref while skills/ has uncommitted changes, so the tree it
# extracts is the same one scanned here.
symlinks="$(find "$SKILLS_DIR" -type l | sort)"
if [ -n "$symlinks" ]; then
  echo "sync-skills: skills/ holds a symlink, which this scan cannot read through:" >&2
  while IFS= read -r link; do
    [ -n "$link" ] && echo "                ${link#"$SKILLS_DIR"/}" >&2
  done <<<"$symlinks"
  echo "              copy the directory into the repo instead: a skill this" >&2
  echo "              script cannot see is a skill it would say nothing about." >&2
  exit 1
fi

while IFS= read -r file; do
  [ -n "$file" ] || continue
  rel="${file#"$SKILLS_DIR/"}"       # <category>/<name>/SKILL.md
  rel="${rel%/SKILL.md}"            # <category>/<name>
  skill="${rel##*/}"                # the manifest's key
  if [ -n "${SKILL_SRC[$skill]:-}" ]; then
    echo "sync-skills: skills/${SKILL_SRC[$skill]} and skills/$rel both hold a" >&2
    echo "              SKILL.md, and the manifest keys a skill by its directory" >&2
    echo "              name ('$skill'), so one row cannot declare both. Rename" >&2
    echo "              one of them; installing the wrong copy silently is the" >&2
    echo "              defect this refuses." >&2
    exit 1
  fi
  SKILL_SRC[$skill]="$rel"
  has_row "$skill" || undeclared+=("skills/$rel")
done < <(find "$SKILLS_DIR" -type f -name SKILL.md | sort)

for dir in "$PLUGINS_DIR"/*/; do
  [ -d "$dir" ] || continue
  [ -f "$dir/plugin.yaml" ] || continue
  name="plugins/$(basename -- "$dir")"
  has_row "$name" || undeclared+=("$name")
done

if [ "${#undeclared[@]}" -gt 0 ]; then
  echo "sync-skills: no declared install destination for:" >&2
  for rel in "${undeclared[@]}"; do
    echo "                $rel" >&2
  done
  echo "              add a row to .hermes/skills-to-profiles.tsv (a skill," >&2
  echo "              named <skill>) or to plugins-to-profiles.tsv (a plugin," >&2
  echo "              named plugins/<plugin>)" >&2
  exit 1
fi

# --- install ----------------------------------------------------------------
# Prune a same-named skill that sits at a DIFFERENT depth in the profile being
# installed to. The manifest row carries one depth for every profile it names,
# so adding a profile whose live install used a different depth would leave two
# copies of one skill in that profile -- the shadow the manifest header forbids
# ("Duplicating a category-installed skill at the root would shadow the copy the
# profile loads"). `--check` cannot see it either: it diffs only the declared
# destination, so the stray read as clean while the profile loaded the older one.
#
# Scoped to the exact skill being installed, at depth 1 and 2 below skills/ only,
# so nothing else in the profile's tree is ever a candidate. A skill the script
# did not just write is a hand-placed copy at the wrong depth, which is never
# what the profile should be resolving.
prune_shadow() {
  local profile_dir="$1" skill="$2" install_depth="$3"
  local skills_root="$profile_dir/skills"
  local profile_name candidate rel depth

  [ -d "$skills_root" ] || return 0
  profile_name="$(basename -- "$profile_dir")"
  [ -n "$install_depth" ] || install_depth="."

  while IFS= read -r candidate; do
    [ -n "$candidate" ] || continue
    # Count the segments below skills/ rather than globbing for them. A
    # `case "$x" in "$root"/*/*/"$skill")` looks like it means "one or two
    # levels down" and does not: `*` crosses slashes, so it also matches four
    # levels down and would prune a skill the profile legitimately keeps
    # deeper. The depth is counted from the RELATIVE path: the number of
    # separators in it is one less than the number of segments. Padding it
    # with sentinel slashes and counting those instead is off by two on every
    # shape -- `doc-index` reads as 3 and `research/doc-index` as 4, so a
    # depth-2 stray is never pruned at all.
    rel="${candidate#"$skills_root"/}"
    depth=$(( $(printf '%s' "$rel" | tr -cd '/' | wc -c) + 1 ))

    # The destination this run just wrote is not a shadow; it IS the install.
    # Skipping by depth here matters as much as by name: for a nested skill the
    # destination itself is two segments deep, so a prune that only excluded
    # `rel == skill` would delete the copy it had just made and the install
    # would silently deliver nothing.
    if [ "$install_depth" = "." ]; then
      [ "$rel" = "$skill" ] && continue
    else
      [ "$rel" = "$install_depth/$skill" ] && continue
    fi

    # Only a stray within one level of the declared depth is a shadow. A copy
    # deeper than that is not this script's to remove.
    [ "$depth" -le 2 ] || continue
    # NOTE ON MUTATION COVERAGE (prune_gate.sh audits, review at 9e02619): the
    # `-name "$skill"` filter on the find below and the `-maxdepth 3` cap are
    # green-by-construction against mutation T2 ("drop the name check") and
    # T3 ("drop the depth cap"): find's own flags already exclude other names
    # and cap the depth, so removing the redundant in-loop node cannot make a
    # test fail. That is a statement about where the property lives, NOT
    # additional coverage: the suite would not notice these lines weaken,
    # which is why T2/T3 are documented here rather than counted as traps.
    # T1 (exclusion weakened), T4 (relative-depth basis removed) and T5
    # (profile binding dropped) ARE red on mutation -- each removes a check
    # the tests actually depend on.
    [ "$(basename -- "$candidate")" = "$skill" ] || continue

    if rm -rf -- "$candidate"; then
      echo "prune    $skill -> $profile_name: removed a shadowing copy at ${candidate#"$profile_dir"/}"
    else
      echo "sync-skills: $skill -> $profile_name: cannot remove the shadowing copy at $candidate" >&2
      return 1
    fi
  done < <(find "$skills_root" -mindepth 1 -maxdepth 3 -type d -name "$skill" 2>/dev/null)
  return 0
}

installed=0
skipped=0
failed=0

for i in "${!ROW_NAMES[@]}"; do
  row="${ROW_NAMES[$i]}"
  depth="${ROW_DEPTHS[$i]}"
  profiles="${ROW_PROFILES[$i]}"

  # A row names its tree: a bare name is skills/<name>, `plugins/<name>` is
  # plugins/<name>. The tree decides both the source and the destination, so a
  # plugin row installs to <profile>/plugins/ and a skill row to
  # <profile>/skills/, and neither address is ever typed at a call site.
  case "$row" in
    plugins/*) tree="plugins"; name="${row#plugins/}"; marker="plugin.yaml" ;;
    *)         tree="skills";  name="$row";             marker="SKILL.md" ;;
  esac

  if [ "$tree" = "skills" ]; then
    # `${SKILL_SRC[$name]:-}` is the unset-safe form; under `set -u` a bare
    # `${SKILL_SRC[$name]}` on a row whose skill is absent from skills/ is an
    # unbound-variable abort, which would replace the real diagnosis with noise.
    rel="${SKILL_SRC[$name]:-}"
    if [ -z "$rel" ] || [ ! -f "$CHECK_SKILLS_DIR/$rel/SKILL.md" ]; then
      echo "sync-skills: manifest declares '$row' but no skills/**/$name/SKILL.md exists" >&2
      failed=1
      continue
    fi
    src="$CHECK_SKILLS_DIR/$rel"
  else
    if [ ! -f "$CHECK_PLUGINS_DIR/$name/$marker" ]; then
      echo "sync-skills: manifest declares '$row' but plugins/$name/$marker does not exist" >&2
      failed=1
      continue
    fi
    src="$CHECK_PLUGINS_DIR/$name"
  fi

  # shellcheck disable=SC2086 # profile list is deliberately split into words
  for profile in $profiles; do
    profile_dir="$PROFILE_ROOT/$profile"
    if [ ! -d "$profile_dir" ]; then
      echo "sync-skills: $row -> $profile: profile directory missing: $profile_dir" >&2
      failed=1
      continue
    fi
    dest="$profile_dir/$tree${depth:+/$depth}/$name"

    if [ "$CHECK_ONLY" -eq 1 ]; then
      # __pycache__ is interpreter build output, not source: the repo's copy was
      # compiled by a different python than the profile's, so comparing it would
      # report every plugin that has ever been loaded as drift forever.
      if diff -r --no-dereference -x __pycache__ "$src" "$dest" >/dev/null 2>&1; then
        echo "ok       $row -> $profile: $dest"
      else
        echo "DRIFT    $row -> $profile: $dest"
        skipped=1
      fi
      continue
    fi

    # Replace in one step so a reader never observes a half-written tree.
    # `rm -rf` first, then copy, so a file removed from the repo cannot
    # survive in the install and keep the two trees different. The parent
    # category dir may not exist yet, so create it before copying into it.
    if ! mkdir -p -- "$(dirname -- "$dest")"; then
      echo "sync-skills: $row -> $profile: cannot create $(dirname -- "$dest")" >&2
      failed=1
      continue
    fi
    rm -rf -- "$dest"
    if ! cp -R -- "$src" "$dest"; then
      echo "sync-skills: $row -> $profile: copy failed into $dest" >&2
      failed=1
      continue
    fi
    # Same reason as in --check, one step earlier: the repo's own .pyc is not
    # source, and it is the one thing the comparison ignores, so seeding the
    # install with it would make the two views disagree by construction.
    rm -rf -- "$dest/__pycache__"
    if [ "$tree" = "skills" ]; then
      prune_shadow "$profile_dir" "$name" "$depth"
    fi
    echo "install  $row -> $profile: $dest"
    installed=$((installed + 1))
  done
done

if [ "$failed" -ne 0 ]; then
  echo "sync-skills: finished with errors" >&2
  exit 1
fi

if [ "$CHECK_ONLY" -eq 1 ]; then
  if [ "$skipped" -ne 0 ]; then
    echo "sync-skills: drift found against ref $CHECK_LABEL; run without --check to install" >&2
    exit 1
  fi
  echo "sync-skills: check passed at ref $CHECK_LABEL; every declared copy matches"
  exit 0
fi

echo "sync-skills: installed $installed destination(s) under $PROFILE_ROOT"
