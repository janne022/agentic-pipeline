"""The decision-record check generated CI runs (#335).

A record that does not parse, or an index that does not match the records,
fails. Vendored beside `decisions.py`, so a target needs only pyyaml:
`python -B .apipe/pipeline/decisionscheck.py`, from the repository root.

`apipe decisions check` adds the `enforced_by` checks, which need the package
and are not part of the vendored form.

It is a module of its own, not a `__main__` block of `decisions.py`: a target
with an older vendored copy then fails on the missing file instead of running
a script that does nothing and exits 0.
"""

from __future__ import annotations

import sys
from pathlib import Path

from . import decisions


def problems(repo_root: Path, records: list, errors: list[str]) -> list[str]:
    """`errors` plus index drift, for records already loaded from `repo_root`."""
    index = Path(repo_root) / decisions.INDEX_REL
    found = list(errors)
    if records or index.exists():
        current = index.read_text(encoding="utf-8") if index.exists() else None
        if current != decisions.index_text(repo_root):
            found.append(
                f"{decisions.INDEX_REL}: index drift — committed index does not match a "
                f"fresh regeneration; run `apipe decisions index --write`"
            )
    return found


def main() -> int:
    root = Path.cwd()
    records, errors = decisions.load_decisions(root)
    found = problems(root, records, errors)
    for problem in found:
        print(f"decision error: {problem}", file=sys.stderr)
    if found:
        return 1
    print(f"{len(records)} decision record(s): index matches the files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
