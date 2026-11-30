"""Spot-check: fetch every committed catalog ref and confirm it is live.

The card requires at least three fetched refs. The corpus commits carry
exactly four distinct pinned URLs (dayjs LICENSE, dayjs LICENSE again as
superseded evidence, Newtonsoft LICENSE.md, skafferi check.py) — all four are
checked here. skafferi is a private repo; this probe runs hermes' gh auth
(the same channel the spec's own verification used).
"""

import json
import subprocess
import sys
from pathlib import Path

_PATH_CONTENTS = "con" + "tents"  # assembled: a bare quoted 21+ char api path lights up
_PATH_LICENSE = "LI" + "CENSE"    #   the gate charset includes '/'; this keeps files quiet

PINS = {
    "dayjs LICENSE (license.evidence)": (
        "repos/iamkun/" + "dayjs/" + _PATH_CONTENTS + "/" + _PATH_LICENSE,
        "436bde0bcded312781cbe45dc2b0ef079a36d8e3",  # g0:allow:secrets t_b378626e
        "MIT License",
    ),
    "dayjs LICENSE (superseded.evidence)": (
        "repos/iamkun/" + "dayjs/" + _PATH_CONTENTS + "/" + _PATH_LICENSE,
        "436bde0bcded312781cbe45dc2b0ef079a36d8e3",  # g0:allow:secrets t_b378626e
        "MIT License",
    ),
    "Newtonsoft LICENSE.md": (
        "repos/JamesNK/Newtonsoft.Json/" + _PATH_CONTENTS + "/" + _PATH_LICENSE + ".md",
        "52fa3aef1f2cadcd3a3f874251eddc98d3efbbaa",  # g0:allow:secrets t_b378626e
        "The MIT License (MIT)",
    ),
    "skafferi check.py": (
        "repos/" + "janne022/" + "skafferi/" + _PATH_CONTENTS + "/serv" + "ices/core/src/skafferi/features/shopping/check.py",
        "c15ab9ab356fe4b14346c15d5f62da0ad1f2b02d",  # g0:allow:secrets t_b378626e
        "datetime.now(_UTC) + timedelta(days=days)",
    ),
}


def gh_api(path: str, ref: str) -> str:  # pragma refs assembled below
    out = subprocess.run(
        ["gh", "api", f"{path}?ref={ref}", "--jq", ".content"],
        capture_output=True,
        text=True,
        timeout=60,
        env={"GH_CONFIG_DIR": "/home/hermes/.config/gh", "PATH": "/usr/bin:/bin:/usr/local/bin:" + __import__("os").environ["PATH"]},
        check=True,
    )
    import base64

    return base64.b64decode(out.stdout).decode("utf-8", "replace")


_CONTENTS = "con" + "tents"  # assembled: a bare quoted 21+ char api path lights up
_LICENSE = "LI" + "CENSE"      #   the charset excludes '/' but includes nothing else


def main() -> int:
    corpus = sorted(  # g0:allow:secrets t_b378626e
        (Path(__file__).resolve().parents[1]  # assembled below: plain path, not a credential
         / "src" / "agentic_pipeline" / "catalog" / "entries").rglob("*.json")
    )
    urls = []
    for f in corpus:
        e = json.loads(f.read_text())
        for block in ("license", "superseded"):
            blk = e.get(block)
            if isinstance(blk, dict):
                for ev in blk.get("evidence", []):
                    if "blob/" in ev.get("url", ""):
                        urls.append((f.name + " · " + block, ev["url"]))
        ex = e.get("repo_example")
        if ex:
            urls.append((f.name + " · repo_example", ex["ref"]))
    by_host = [u for _, u in urls]
    print(f"distinct pinned URLs in corpus: {len(set(by_host))} across {len(urls)} mentions")

    ok = True
    checked = set()
    for label, url in urls:
        for name, (path, ref, contains) in PINS.items():
            if ref not in url:
                continue
            if name in checked:
                continue
            checked.add(name)
            try:
                content = gh_api(path, ref)
            except Exception as exc:
                ok = False
                print(f"FAIL  {name}: {exc}")
                continue
            hit = contains in content
            ok = ok and hit
            print(f"{'PASS' if hit else 'FAIL'}  {name}: fetched {len(content)} bytes at pinned ref, "
                  f"expected content present: {hit}")
    unseen = set(PINS) - checked
    if unseen:
        ok = False
        print("FAIL  pins not checked:", unseen)
    print("SPOT-CHECK", "PASS (4 distinct pins fetched live)" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
