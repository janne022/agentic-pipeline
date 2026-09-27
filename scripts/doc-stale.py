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
      - src/hermes_pipeline/repo_graph/service.py
      - src/hermes_pipeline/repo_graph/store.py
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
            val = km.group(2).strip()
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
                h.update(hashlib.sha256(fh.read()).digest())
        else:
            h.update(b"\0MISSING")
    return "sha256:" + h.hexdigest()


def check_doc(path, root="."):
    with open(path, encoding="utf-8", errors="replace") as fh:
        fm, _body = split_frontmatter(fh.read())
    rel = os.path.relpath(path, root)

    # The template is not a doc: its `covers:` are placeholders that name nothing, so it
    # would report BROKEN forever. Measured 2026-09-27 on `uv run pytest` / the pulse
    # check. Exempt it by name -- one line, rather than inventing an "is a template" key
    # that then needs documenting.
    if os.path.basename(path).startswith("_"):
        return {"doc": rel, "state": "template", "why": "template, not a doc"}

    covers = fm.get("covers") or []
    if isinstance(covers, str):
        covers = [covers]
    covers = [c for c in covers if c]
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
                "why": "covered code changed since this doc was last verified"}
    return {"doc": rel, "state": "ok", "covers": len(covers)}


def stamp(path, root="."):
    """Rewrite the fingerprint in place. Only the value changes."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    fm, _ = split_frontmatter(text)
    covers = fm.get("covers") or []
    if isinstance(covers, str):
        covers = [covers]
    covers = [c for c in covers if c]
    if not covers:
        return None, "no `covers:` in frontmatter"
    value = fingerprint(covers, root)
    # Replace ONLY the key inside the frontmatter block. A bare `count=1` over the whole
    # file hits the first literal `fingerprint:` anywhere -- and docs/doc-standard.md
    # *documents* that key 8 times, so the stamp landed in the prose and the frontmatter
    # stayed empty. Measured 2026-09-27: STAMPED printed, then the check said UNPINNED.
    m = re.match(r"^(---\r?\n)(.*?)(\r?\n---\r?\n?)", text, re.S)
    if not m:
        return None, "no frontmatter block"
    block = m.group(2)
    if re.search(r"^fingerprint:.*$", block, re.M):
        block = re.sub(r"^fingerprint:.*$", f"fingerprint: {value}", block,
                       count=1, flags=re.M)
    else:
        block = block + f"\nfingerprint: {value}"
    text = text[:m.start(2)] + block + text[m.end(2):]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return value, None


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
            for dirpath, _d, files in os.walk(raw):
                docs += [os.path.join(dirpath, f) for f in files if f.endswith(".md")]
        elif raw.endswith(".md"):
            docs.append(raw)
    docs.sort()

    results, bad = [], 0
    for d in docs:
        if a.stamp:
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
        if r["state"] not in ("ok", "template"):
            bad += 1

    if a.json:
        print(json.dumps({"results": results, "not_ok": bad}, indent=2))
    else:
        for r in results:
            if a.stamp:
                print(f"{'STAMPED' if r['stamped'] else 'ERROR  '} {r['doc']} "
                      f"{r['stamped'] or r['error']}")
            else:
                print(f"{r['state']:9} {r['doc']}" + (f"  -- {r['why']}" if r.get("why") else ""))
        if not a.stamp:
            print(f"\n{len(results)} doc(s), {bad} not ok.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
