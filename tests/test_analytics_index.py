"""The analytics index: events, the reader interface and `refresh` (#831)."""
from __future__ import annotations

import contextlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from agentic_pipeline.analytics import events, index


class FakeReader:
    name = "fake"

    def __init__(self, path: Path, rows: list[events.Event]):
        self.path, self.rows = path, rows

    def paths(self):
        return [self.path]

    def read(self):
        result = events.ReadResult(self.name, str(self.path))
        result.events = list(self.rows)
        return result


def _event(n: int, **extra) -> events.Event:
    return events.Event(id=f"fake:{n}", at=f"2026-12-01T00:00:{n % 60:02d}Z", source="fake",
                        station="worker", kind="stop", **extra)


def test_text_from_a_source_loses_control_characters_and_is_bounded():
    text = events.clean("a\x1b[31mred\r\nline\x00‮" + "x" * 1000)
    assert "\x1b" not in text and "\n" not in text and "\x00" not in text and "‮" not in text
    assert len(text) <= events.SUMMARY_MAX


def test_times_are_normalised_so_that_they_sort():
    a = events.timestamp("2026-12-01T01:00:00+01:00")
    assert a == events.timestamp("2026-12-01T00:00:00Z")
    assert events.timestamp("not a time") == ""


def test_refresh_rebuilds_the_same_index_and_leaves_no_temporary_file(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("x")
    reader = FakeReader(source, [_event(2), _event(1, files=("a.py",))])
    path = index.refresh(tmp_path, [reader])
    first = index.load(path)
    second = index.load(index.refresh(tmp_path, [reader]))
    assert [e.id for e in first.events] == ["fake:1", "fake:2"] == [e.id for e in second.events]
    assert first.events == second.events and first.links == second.links
    assert [p.name for p in path.parent.iterdir()] == ["index.db"]


def test_the_index_refreshes_only_when_a_source_changed(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("x")
    reader = FakeReader(source, [_event(1)])
    assert index.ensure(tmp_path, [reader]).refreshed
    assert not index.ensure(tmp_path, [reader]).refreshed
    source.write_text("xy")
    reader.rows.append(_event(2))
    again = index.ensure(tmp_path, [reader])
    assert again.refreshed and len(again.events) == 2


def test_the_fingerprint_covers_the_modules_the_readers_import(tmp_path, monkeypatch):
    names = {p.name for p in index.code_files()}
    assert {"readers.py", "run_trace.py", "review_findings.py", "role_names.py", "activity_ledger.py",
            "lease_clock.py"} <= names

    package = tmp_path / "pkg"
    (package / "sub").mkdir(parents=True)
    for name, text in {"__init__.py": "", "sub/__init__.py": "", "sub/reader.py": "from .. import a\nfrom .near import x\n",
                       "sub/near.py": "x = 1\n", "a.py": "def f():\n    import pkg.b\n", "b.py": "from pkg import c\n",
                       "c.py": "", "unused.py": ""}.items():
        (package / name).write_text(text, encoding="utf-8")
    found = index.imported(package, [package / "sub" / "reader.py"])
    assert {p.relative_to(package).as_posix() for p in found} == {
        "sub/reader.py", "sub/__init__.py", "sub/near.py", "a.py", "b.py", "c.py"}

    reader = FakeReader(tmp_path / "source.txt", [])
    monkeypatch.setattr(index, "code_files", lambda: tuple(found))
    before = index.fingerprint([reader])
    (package / "c.py").write_text("changed = True\n", encoding="utf-8")
    assert index.fingerprint([reader]) != before


def test_a_damaged_index_is_rebuilt(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("x")
    reader = FakeReader(source, [_event(1)])
    path = index.refresh(tmp_path, [reader])
    path.write_bytes(b"not a database")
    assert [e.id for e in index.ensure(tmp_path, [reader]).events] == ["fake:1"]


_SCRIPT = """
import sys, os
from pathlib import Path
from agentic_pipeline.analytics import events, index

class R:
    name = "fake"
    def paths(self): return []
    def read(self):
        r = events.ReadResult("fake", "-")
        r.events = [events.Event(id=f"fake:{i}", at="2026-12-01T00:00:00Z", source="fake",
                                 station="worker", kind="stop") for i in range(int(sys.argv[2]))]
        return r

if sys.argv[3] == "kill":
    index._swap = lambda *a: os._exit(9)
index.refresh(Path(sys.argv[1]), [R()])
"""


def _run(tmp_path: Path, count: int, mode: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", _SCRIPT, str(tmp_path), str(count), mode])


def test_a_killed_refresh_leaves_the_old_index_usable(tmp_path):
    assert _run(tmp_path, 3, "run").wait(timeout=120) == 0
    assert _run(tmp_path, 9, "kill").wait(timeout=120) == 9
    path = index.index_path(tmp_path)
    assert len(index.load(path).events) == 3
    with contextlib.closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_two_refreshes_at_once_leave_a_usable_index(tmp_path):
    procs = [_run(tmp_path, 2000, "run"), _run(tmp_path, 2000, "run")]
    assert [p.wait(timeout=180) for p in procs] == [0, 0]
    assert len(index.load(index.index_path(tmp_path)).events) == 2000


def test_the_reader_report_is_kept(tmp_path):
    class Gone(FakeReader):
        def read(self):
            result = events.ReadResult("gone", "nowhere", status="missing")
            result.skip("the file does not exist")
            return result

    loaded = index.load(index.refresh(tmp_path, [Gone(tmp_path / "nowhere", [])]))
    assert loaded.sources == [{"name": "gone", "path": "nowhere", "status": "missing", "read": {},
                               "skipped": {"the file does not exist": 1}}]
    assert json.dumps(loaded.sources)
