#!/usr/bin/env python3
"""Doc staleness: flag documentation that no longer matches the code.

janne's requirement (2026-09-27): a doc must be *deterministically* markable as
outdated, so an agent that changes a feature cannot silently leave its markdown
behind. A convention an agent can forget is not a check.

The mechanism, kept to the smallest thing that works: a doc declares which files it
describes, and records a fingerprint of them. If the files change and the fingerprint
does not, the doc is STALE. No AI, no prose reading -- arithmetic on content that is
already in git.

    ---
    doc_id: graph-projection
    kind: feature
    covers:                    # files this doc is the documentation FOR
      - src/agentic_pipeline/repo_graph/service.py
      - src/agentic_pipeline/repo_graph/store.py
    file_hashes:             # written by --stamp; names what changed
      - 1f0c2a9b7d3e src/agentic_pipeline/repo_graph/service.py
    fingerprint: sha256:9f2c...  # written by --stamp
    ---

`fingerprint` is over the CONTENT of `covers`, so it is reproducible from a clean
checkout with no network and no knowledge of the previous state.

Statuses:
    ok       fingerprint matches the current content of every covered file
    STALE    at least one covered file changed since the fingerprint was taken
    UNPINNED no fingerprint yet -- run --stamp
    BROKEN   a covered file does not exist (renamed or deleted)
    NOFILES  declares no `covers:` -- nothing to check, which is a doc bug
    exempt   a record of the past (docs/decisions/*.md, docs/releases/*.md and, in
             docs/pipeline-v2, the records of that program, see _RECORD) with no
             `covers:`: it says what was chosen, planned or measured then, so no later
             change makes it stale.
    template not a doc: the file named `_template.md`. Never checked, never stamped.

Exit 1 if anything is not `ok`, so it is a gate. --json for machines.

`--settle` (#867) is for a merge in progress: a document whose conflict is only in its
stamp lines (`file_hashes:` and `fingerprint:`), and that was `ok` in BOTH parents, is
stamped again from the merged tree; so is one that a clean merge left STALE. Each side
had checked its own change against the text. Every other conflict stays and is named.
Exit 0 with nothing left in conflict, 1 otherwise, 2 without a merge in progress.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

FM_KEYS = ("doc_id", "kind", "covers", "fingerprint", "status", "supersedes",
           "scope", "decided_by", "decided_at", "title")


def split_frontmatter(text):
    """Return (dict, body). Tolerates no frontmatter and CRLF."""
    if not text.startswith("---"):
        return {}, text
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?", text, re.S)
    if not m:
        return {}, text
    raw, body = m.group(1), text[m.end():]
    fm = {}
    key = None
    for line in raw.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        km = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if km:
            key = km.group(1)
            # Drop a trailing `# comment`, as YAML does. Without this the template's own
            # `covers:   # the files this doc is the documentation FOR` parsed as the
            # STRING "# the files ...", so its `- <path/to/module.py>` item was never a
            # covers entry at all -- and a copy of the template could not be recognised
            # as a placeholder (measured 2026-09-28).
            val = re.split(r"(?:^|\s)#", km.group(2), maxsplit=1)[0].strip()
            fm[key] = [] if val == "" else val
        elif key is not None and line.strip().startswith("-"):
            fm.setdefault(key, [])
            if isinstance(fm[key], list):
                fm[key].append(line.strip().lstrip("-").strip().strip("'\""))
    return fm, body


def _disk(root):
    """Reads a covered file from the work tree; None when it is not a file there."""
    def read(p):
        full = os.path.join(root, p)
        if not os.path.isfile(full):
            return None
        with open(full, "rb") as fh:
            return fh.read()
    return read


def fingerprint(paths, root=".", read=None):
    """sha256 over sorted (relpath, content) of every existing covered file.

    Missing files are RECORDED, not skipped: a deleted file must change the
    fingerprint, otherwise deleting the code leaves the doc looking fresh.
    """
    read = read or _disk(root)
    h = hashlib.sha256()
    for p in sorted(paths):
        data = read(p)
        h.update(p.encode())
        if data is None:
            h.update(b"\0MISSING")
        else:
            # LF-normalised. There is no .gitattributes here, so a CRLF checkout
            # (core.autocrlf=true) rewrites every covered file without changing what
            # anyone wrote; hashing the raw bytes then reports STALE on a machine
            # that edited nothing. Measured 2026-09-28: the rewrite flipped
            # 95276a9d... -> fe8feda0...  Normalising keeps "computable from a clean
            # checkout" true on both checkouts.
            h.update(hashlib.sha256(data.replace(b"\r\n", b"\n")).digest())
    return "sha256:" + h.hexdigest()


def _file_hashes(paths, root="."):
    """`<short hash> <path>` per covered file, LF-normalised like the fingerprint.

    Recorded so a stale doc can name what changed without git history (CI checks out
    with depth 1). The fingerprint alone decides the state.
    """
    out = []
    for p in sorted(paths):
        full = os.path.join(root, p)
        if os.path.isfile(full):
            with open(full, "rb") as fh:
                data = fh.read().replace(b"\r\n", b"\n")
            out.append(f"{hashlib.sha256(data).hexdigest()[:12]} {p}")
    return out


def _changed(fm, covers, root):
    """Covered files that differ from the recorded `file_hashes:`, or all of them
    when the stamp predates that key."""
    stated = fm.get("file_hashes")
    if not isinstance(stated, list) or not stated:
        return sorted(covers)
    old = {path: digest for digest, _, path in (e.partition(" ") for e in stated)}
    new = {path: digest for digest, _, path in
           (e.partition(" ") for e in _file_hashes(covers, root))}
    return sorted(p for p in old.keys() | new.keys() if old.get(p) != new.get(p))


def _covers(fm):
    """The `covers:` list, normalised: a bare scalar counts, empty entries drop."""
    covers = fm.get("covers") or []
    if isinstance(covers, str):
        covers = [covers]
    return [c for c in covers if c]


def _is_template(path):
    """The template is not a doc: its `covers:` name nothing. By file name only, so a
    doc cannot exempt itself; a copy with placeholders is a BROKEN doc."""
    return os.path.basename(path) == "_template.md"


# Below docs/. By path, not by a front-matter key: a document cannot exempt itself.
_RECORD = re.compile(r"(decisions|releases)/[^/]+|pipeline-v2/(p\d+-testing|progress|program|"
                     r"execution-briefs|inventory|testing-extension|decisions|rfc)\.md")


def _is_record(path, root="."):
    """Is this a record of the past? <root> may be the repository or docs/ itself."""
    rel = os.path.normpath(os.path.relpath(path, root)).replace("\\", "/")
    return bool(_RECORD.fullmatch(rel.removeprefix("docs/")))


def _read(path):
    """(frontmatter, body) with undecodable bytes tolerated."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        return split_frontmatter(fh.read())


def check_doc(path, root="."):
    fm, _body = _read(path)
    rel = os.path.relpath(path, root).replace("\\", "/")

    if _is_template(path):
        return {"doc": rel, "state": "template", "why": "template, not a doc"}

    if _is_record(path, root) and not _covers(fm):
        return {"doc": rel, "state": "exempt", "why": "record of the past, no `covers:`"}

    covers = _covers(fm)
    if not covers:
        return {"doc": rel, "state": "NOFILES", "why": "no `covers:` -- nothing to check"}
    missing = [c for c in covers if not os.path.isfile(os.path.join(root, c))]
    if missing:
        return {"doc": rel, "state": "BROKEN", "covers": len(covers),
                "missing": missing, "why": "covered file(s) do not exist"}
    stated = (fm.get("fingerprint") or "").strip()
    if not stated:
        return {"doc": rel, "state": "UNPINNED", "covers": len(covers),
                "why": "no fingerprint -- run with --stamp"}
    actual = fingerprint(covers, root)
    if actual != stated:
        return {"doc": rel, "state": "STALE", "covers": len(covers),
                "stated": stated, "actual": actual,
                "changed": _changed(fm, covers, root),
                "why": "covered code changed since this doc was last verified"}
    return {"doc": rel, "state": "ok", "covers": len(covers)}


def stamp(path, root="."):
    """Rewrite the fingerprint in place. Only the value changes.

    A template is never written to: its `fingerprint:` placeholder is the only thing
    telling an agent not to hand-write a value there. Returns (None, None) for one.
    """
    # newline="" both ways: stamping must not convert the doc's line endings.
    with open(path, encoding="utf-8", newline="") as fh:
        text = fh.read()
    fm, _ = split_frontmatter(text)
    if _is_template(path):
        return None, None
    covers = _covers(fm)
    if not covers:
        return None, "no `covers:` in frontmatter"
    missing = [c for c in covers if not os.path.isfile(os.path.join(root, c))]
    if missing:
        return None, f"covered file(s) do not exist: {', '.join(missing)}"
    value = fingerprint(covers, root)
    # Replace ONLY the key inside the frontmatter block. A bare `count=1` over the whole
    # file hits the first literal `fingerprint:` anywhere -- and docs/doc-standard.md
    # *documents* that key 8 times, so the stamp landed in the prose and the frontmatter
    # stayed empty. Measured 2026-09-27: STAMPED printed, then the check said UNPINNED.
    m = re.match(r"^(---\r?\n)(.*?)(\r?\n---\r?\n?)", text, re.S)
    if not m:
        return None, "no frontmatter block"
    eol = "\r\n" if "\r\n" in m.group(1) else "\n"
    lines, skipping = [], False
    for line in m.group(2).splitlines():
        if skipping and line.lstrip().startswith("-"):
            continue
        skipping = line.startswith("file_hashes:")
        if not skipping and not line.startswith("fingerprint:"):
            lines.append(line)
    lines.append("file_hashes:")
    lines += [f"  - {entry}" for entry in _file_hashes(covers, root)]
    lines.append(f"fingerprint: {value}")
    text = text[:m.start(2)] + eol.join(lines) + text[m.end(2):]
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    return value, None


# -- settling a merge (#867) --------------------------------------------------

_STAMP_ITEM = re.compile(r"\s*- [0-9a-f]{12} \S.*")
_STAMP_LINE = re.compile(r"fingerprint: sha256:[0-9a-f]{64}")
_REGULAR = ("100644", "100755")


def strip_stamps(text):
    """`text` without the lines `stamp` writes in its front matter. Only their exact
    shapes are removed, so nothing else can hide in them."""
    m = re.match(r"^(---\r?\n)(.*?)(\r?\n---\r?\n?)", text, re.S)
    if not m:
        return text
    lines, skipping = [], False
    for line in m.group(2).splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        if skipping and _STAMP_ITEM.fullmatch(bare):
            continue
        skipping = bare == "file_hashes:"
        if not skipping and not _STAMP_LINE.fullmatch(bare):
            lines.append(line)
    return text[:m.start(2)] + "".join(lines).rstrip("\r\n") + text[m.end(2):]


def _git(root, *args, ok=(0,)):
    done = subprocess.run(["git", "-c", f"core.hooksPath={os.devnull}", "--literal-pathspecs", *args],
                          cwd=root, capture_output=True, check=False)
    if done.returncode not in ok:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.decode(errors='replace').strip()}")
    return done


def blob(root, rev, path):
    """The bytes of the regular file `path` in the tree of `rev`, or None."""
    # exit 128: a path outside the repository
    for row in _git(root, "ls-tree", "-z", rev, "--", path, ok=(0, 128)).stdout.split(b"\0"):
        meta, _, name = row.partition(b"\t")
        if name == os.fsencode(path) and meta.split()[0].decode() in _REGULAR:
            return _git(root, "cat-file", "blob", meta.split()[2].decode()).stdout
    return None


def ok_at(root, rev, path):
    """Was the document `path` `ok` in the tree of `rev`? Read from git, not the work tree."""
    data = blob(root, rev, path)
    if data is None:
        return False
    fm, _ = split_frontmatter(data.decode("utf-8", errors="replace"))
    covers = _covers(fm)
    contents = {c: blob(root, rev, c) for c in covers}
    if not covers or any(v is None for v in contents.values()):
        return False
    return fm.get("fingerprint") == fingerprint(covers, read=contents.get)


def merge_stripped(root, base, ours, theirs):
    """The three-way merge of three document texts without their stamps; None on a conflict."""
    with tempfile.TemporaryDirectory() as folder:
        names = []
        for name, text in (("ours", ours), ("base", base), ("theirs", theirs)):
            names.append(os.path.join(folder, name))
            with open(names[-1], "wb") as fh:
                fh.write(strip_stamps(text).encode("utf-8", "surrogateescape"))
        done = _git(root, "merge-file", "-p", *names, ok=range(128))
    return done.stdout.decode("utf-8", "surrogateescape") if done.returncode == 0 else None


def _inside(root, path):
    """A regular file of the work tree, reached through no link."""
    top = os.path.realpath(root)
    full = os.path.normpath(os.path.join(top, path))
    return full.startswith(top + os.sep) and os.path.isfile(full) and os.path.realpath(full) == full


def _conflict(root, path, stages):
    """(merged text, None) for a document only its stamps keep in conflict, else (None, why)."""
    if not path.endswith(".md"):
        return None, "not a document"
    if set(stages) != {"1", "2", "3"} or stages["2"][0] != stages["3"][0] or stages["2"][0] not in _REGULAR:
        return None, "added, deleted or changed in kind on one side"
    if not all(ok_at(root, rev, path) for rev in ("HEAD", "MERGE_HEAD")):
        return None, "the document was not ok in both parents"
    base, ours, theirs = (_git(root, "cat-file", "blob", stages[n][1]).stdout.decode("utf-8", "surrogateescape")
                          for n in "123")
    merged = merge_stripped(root, base, ours, theirs)
    if merged is None:
        a, b, c = (_covers(split_frontmatter(t)[0]) for t in (base, ours, theirs))
        return None, ("`covers:` conflicts" if b != a and c != a and b != c else "conflict in the text")
    return merged, None


def settle(root=".", paths=("docs",)):
    """Settle the merge in progress in `root`. Returns (stamped documents, {conflicted path: why})."""
    if _git(root, "rev-parse", "-q", "--verify", "MERGE_HEAD", ok=(0, 1)).returncode:
        raise RuntimeError(f"no merge in progress in {root}")
    unmerged = {}
    for row in _git(root, "ls-files", "-u", "-z").stdout.split(b"\0"):
        if row:
            meta, _, name = row.partition(b"\t")
            mode, oid, stage = meta.decode().split()
            unmerged.setdefault(os.fsdecode(name), {})[stage] = (mode, oid)
    kept, texts = {}, {}
    for path, stages in unmerged.items():
        merged, why = _conflict(root, path, stages)
        if why:
            kept[path] = why
        else:
            texts[path] = merged
    for path, text in texts.items():
        if not _inside(root, path):
            raise RuntimeError(f"{path} is not a regular file of the work tree")
        with open(os.path.join(root, path), "wb") as fh:
            fh.write(text.encode("utf-8", "surrogateescape"))
    docs = set(texts)
    for row in _git(root, "ls-files", "-s", "-z", "--", *paths).stdout.split(b"\0"):
        meta, _, name = row.partition(b"\t")
        path = os.fsdecode(name)
        if row and path.endswith(".md") and path not in unmerged and meta.split()[0].decode() in _REGULAR \
                and not _is_template(path):
            docs.add(path)

    def stampable(path):
        covers = _covers(_read(os.path.join(root, path))[0])
        return _inside(root, path) and bool(covers) and all(c not in kept and _inside(root, c) for c in covers)

    stamped = set()
    for _ in range(len(docs) + 1):  # a document may cover another one that is stamped here
        changed = False
        for path in sorted(docs):
            state = check_doc(os.path.join(root, path), root)["state"]
            if state != "ok" and (path in texts or state == "STALE") and stampable(path) \
                    and (path in texts or all(ok_at(root, rev, path) for rev in ("HEAD", "MERGE_HEAD"))):
                stamp(os.path.join(root, path), root)
                stamped.add(path)
                changed = True
        if not changed:
            break
    for path in texts:
        if path not in stamped or check_doc(os.path.join(root, path), root)["state"] != "ok":
            _git(root, "checkout", "-m", "--", path)  # back to the conflict
            kept[path] = "covers a file that is in conflict or not a file"
            stamped.discard(path)
    if stamped:
        _git(root, "add", "--", *sorted(stamped))
    return sorted(stamped), kept


#: What to do about each failing state before stamping.
_NEXT_STEP = {
    "STALE": "read it against the code",
    "UNPINNED": "read it against the code",
    "BROKEN": "point `covers:` at the files the text describes now",
    "NOFILES": "add `covers:` naming the files the text describes",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*", default=["docs"])
    ap.add_argument("--stamp", action="store_true", help="recompute fingerprints")
    ap.add_argument("--settle", action="store_true", help="settle the stamps of a merge in progress")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--root", default=".")
    a = ap.parse_args()

    if a.settle:
        try:
            settled, kept = settle(a.root, a.paths)
        except RuntimeError as exc:
            print(exc, file=sys.stderr)
            return 2
        for path in settled:
            print(f"SETTLED {path}")
        for path, why in sorted(kept.items()):
            print(f"CONFLICT {path} -- {why}")
        return 1 if kept else 0

    docs = []
    for raw in a.paths:
        if os.path.isdir(raw):
            found = [os.path.join(dirpath, f) for dirpath, _d, files in os.walk(raw)
                     for f in files if f.endswith(".md")]
            if not found:
                ap.error(f"no .md file under: {raw}")
            docs += found
        elif raw.endswith(".md") and os.path.isfile(raw):
            docs.append(raw)
        else:
            # A gate pointed at nothing must not pass.
            ap.error(f"not a directory or a .md file: {raw}")
    docs.sort()

    results, bad = [], 0
    for d in docs:
        if a.stamp:
            # Skip templates here too, or the documented `--stamp` writes to a file the
            # check then refuses to read as a doc -- and rewriting the template moves
            # doc-standard.md's fingerprint, because it covers the template.
            skip = ("template, not a doc" if _is_template(d) else
                    "record of the past, no `covers:`"
                    if _is_record(d, a.root) and not _covers(_read(d)[0]) else "")
            if skip:
                results.append({"doc": d, "skipped": skip})
                continue
            val, err = stamp(d, a.root)
            results.append({"doc": d, "stamped": val, "error": err})
            if err:
                bad += 1
            continue
        r = check_doc(d, a.root)
        results.append(r)
        # `template` is neither ok nor a problem: it is not a doc. Counting it would make
        # the gate permanently red, and a check that always fails is a check that gets
        # ignored.
        if r["state"] not in ("ok", "template", "exempt"):
            bad += 1

    if a.json:
        print(json.dumps({"results": results, "not_ok": bad}, indent=2))
    else:
        for r in results:
            if a.stamp:
                if r.get("skipped"):
                    print(f"SKIPPED {r['doc']} {r['skipped']}")
                else:
                    print(f"{'STAMPED' if r['stamped'] else 'ERROR  '} {r['doc']} "
                          f"{r['stamped'] or r['error']}")
            else:
                print(f"{r['state']:9} {r['doc']}" + (f"  -- {r['why']}" if r.get("why") else ""))
                for changed in r.get("changed", []):
                    print(f"            changed: {changed}")
                for missing in r.get("missing", []):
                    print(f"            missing: {missing}")
                if r["state"] in _NEXT_STEP:
                    root = "" if a.root == "." else f" --root {a.root}"
                    print(f"            next: {_NEXT_STEP[r['state']]}; "
                          "correct the text first, then stamp: "
                          f"uv run python scripts/doc-stale.py{root} --stamp {r['doc']}")
        if not a.stamp:
            print(f"\n{len(results)} doc(s), {bad} not ok.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
