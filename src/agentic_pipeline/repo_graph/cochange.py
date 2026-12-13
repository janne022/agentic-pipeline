"""Co-change and per-file history measured from the repository's own commits.

Squash-safe by construction: a commit's file set is the union the squash kept,
so no SHA, ancestry or decay model is needed — two files are coupled because
commits touched them together, and the count is the measurement.

One ``git log`` pass, derived rows only: the store keeps pairs and dates, never
a commit log, so a snapshot does not grow with history.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import subprocess

# \x01 opens a commit record, \x02 separates the SHA from the committer date.
_LOG_FORMAT = "\x01%H\x02%cI"


@dataclass(frozen=True)
class History:
    """``commits`` counted, undirected pair weights, and last change per path."""

    commits: int = 0
    pairs: dict[tuple[str, str], int] = field(default_factory=dict)
    last_changed: dict[str, tuple[str, str]] = field(default_factory=dict)


def storable_path(path: str) -> str:
    """The text stored for a path: lone surrogates become ``\\udcXX`` escapes.

    ``History`` holds paths decoded with surrogateescape, which neither SQLite
    text nor UTF-8 JSON can encode. Stored, a byte ``0xE9`` reads ``\\udce9``:
    still distinct per byte, never a crash, and never equal to a valid path.
    """

    return path.encode("utf-8", errors="backslashreplace").decode("utf-8")


def read_history(repo: Path | str) -> History:
    """Read every non-merge commit's file set in one pass.

    Merge commits carry no file list without ``-m``/``--cc`` and are excluded
    rather than guessed at. A repository without git history yields an empty
    History, which the orphan queue then refuses to answer from.
    """

    # quotePath=false: git otherwise prints non-ASCII bytes as octal escapes, so
    # two names differing only in non-UTF-8 bytes would both be ASCII text.
    proc = subprocess.run(
        [
            "git", "-c", "core.quotePath=false",
            "log", "--no-merges", "--name-only", f"--pretty=format:{_LOG_FORMAT}",
        ],
        cwd=repo,
        capture_output=True,
    )
    if proc.returncode != 0:
        return History()
    # surrogateescape keeps every undecodable byte as a distinct lone surrogate
    # (#619), so such paths stay distinct instead of collapsing to U+FFFD (#558).
    stdout = proc.stdout.decode("utf-8", errors="surrogateescape")

    pairs: dict[tuple[str, str], int] = {}
    last_changed: dict[str, tuple[str, str]] = {}
    commits = 0
    for record in stdout.split("\x01"):
        if not record.strip():
            continue
        header, _, body = record.partition("\n")
        sha, _, date = header.partition("\x02")
        files = sorted({line.strip() for line in body.splitlines() if line.strip()})
        if not files:
            continue
        commits += 1
        for path in files:
            # Git walks newest first, so the first sighting is the last change.
            last_changed.setdefault(path, (sha.strip(), date.strip()))
        for index, src in enumerate(files):
            for dst in files[index + 1:]:
                pairs[(src, dst)] = pairs.get((src, dst), 0) + 1
    return History(commits=commits, pairs=pairs, last_changed=last_changed)
