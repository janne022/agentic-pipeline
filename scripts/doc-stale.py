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
"""

import argparse
import hashlib
import json
import os
import re
import sys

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


def fingerprint(paths, root="."):
    """sha256 over sorted (relpath, content) of every existing covered file.

    Missing files are RECORDED, not skipped: a deleted file must change the
    fingerprint, otherwise deleting the code leaves the doc looking fresh.
    """
    h = hashlib.sha256()
    for p in sorted(paths):
        full = os.path.join(root, p)
        h.update(p.encode())
        if os.path.isfile(full):
            with open(full, "rb") as fh:
                # LF-normalised. There is no .gitattributes here, so a CRLF checkout
                # (core.autocrlf=true) rewrites every covered file without changing what
                # anyone wrote; hashing the raw bytes then reports STALE on a machine
                # that edited nothing. Measured 2026-09-28: the rewrite flipped
                # 95276a9d... -> fe8feda0...  Normalising keeps "computable from a clean
                # checkout" true on both checkouts.
                h.update(hashlib.sha256(fh.read().replace(b"\r\n", b"\n")).digest())
        else:
            h.update(b"\0MISSING")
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
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--root", default=".")
    a = ap.parse_args()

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
