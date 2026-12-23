"""The audit that fails a test writing into the real source tree (#680)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

import conftest
from tree_audit import TreeAudit


@pytest.fixture
def audit(tmp_path: Path) -> TreeAudit:
    for name in ("src", ".apipe"):
        (tmp_path / name).mkdir()
    return TreeAudit(tmp_path)


def test_write_and_delete_are_recorded(audit: TreeAudit, tmp_path: Path) -> None:
    probe = tmp_path / "src" / "probe.py"
    audit.hook("open", (str(probe), "w", 0))
    audit.hook("open", (str(probe), None, os.O_WRONLY | os.O_CREAT))
    audit.hook("os.remove", (str(probe), -1))
    audit.hook("os.rename", (str(tmp_path / "out"), str(probe), -1, -1))
    audit.hook("os.mkdir", (str(tmp_path / "src" / "new"), 0o777, -1))
    assert audit.drain() == [
        "open src/probe.py", "os.remove src/probe.py", "os.rename src/probe.py", "os.mkdir src/new",
    ]
    assert audit.drain() == []


def test_reads_caches_and_other_places_are_not_recorded(audit: TreeAudit, tmp_path: Path) -> None:
    audit.hook("open", (str(tmp_path / "src" / "a.py"), "r", os.O_RDONLY))
    audit.hook("open", (str(tmp_path / "src" / "__pycache__" / "a.pyc"), "wb", 0))
    audit.hook("open", (str(tmp_path / ".apipe" / "graph" / "store"), "w", 0))
    audit.hook("open", (str(tmp_path / "elsewhere.txt"), "w", 0))
    audit.hook("open", (3, "w", 0))
    audit.hook("os.mkdir", (str(tmp_path / "src"), 0o777, -1))
    audit.hook("os.remove", ("a.py", 7))
    assert audit.drain() == []


def test_the_suite_fails_a_test_that_writes_into_the_real_tree() -> None:
    # Raise the audit event only: nothing is written.
    real = Path(__file__).resolve().parents[1] / "src" / "never_written.py"
    sys.audit("open", str(real), "w", 0)
    with pytest.raises(pytest.fail.Exception, match="open src/never_written.py"):
        conftest._fail_on_tree_writes()
