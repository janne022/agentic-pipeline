"""doc-stale.py must flag a doc whose code moved on, and stay quiet otherwise.

The whole feature rests on one property: change a covered file, the doc goes STALE.
If that ever silently stops happening the check is worse than useless -- it reports
"ok" for a doc that lies. So the mutation is asserted directly, not simulated.
"""
import importlib.util
import pathlib
import shutil
import subprocess
import sys

import pytest

_SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"
_TOOL = _SCRIPTS / "doc-stale.py"
_REPO = pathlib.Path(__file__).resolve().parent.parent

spec = importlib.util.spec_from_file_location("doc_stale", _TOOL)
assert spec is not None and spec.loader is not None
ds = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ds)

DOC = """---
doc_id: demo
kind: feature
covers:
  - src/demo.py
---

# Demo

What it does.
"""


def _write(tmp, code="VALUE = 1\n"):
    (tmp / "src").mkdir(parents=True, exist_ok=True)
    (tmp / "src" / "demo.py").write_text(code)
    d = tmp / "docs" / "demo.md"
    d.parent.mkdir(parents=True, exist_ok=True)
    d.write_text(DOC)
    return d


class TestDocStale:
    def test_unpinned_before_stamping(self, tmp_path):
        d = _write(tmp_path)
        assert ds.check_doc(d, str(tmp_path))["state"] == "UNPINNED"

    def test_ok_after_stamping(self, tmp_path):
        d = _write(tmp_path)
        ds.stamp(d, str(tmp_path))
        assert ds.check_doc(d, str(tmp_path))["state"] == "ok"

    def test_STALE_when_covered_code_changes(self, tmp_path):
        """The property the feature exists for."""
        d = _write(tmp_path)
        ds.stamp(d, str(tmp_path))
        (tmp_path / "src" / "demo.py").write_text("VALUE = 2\n")
        r = ds.check_doc(d, str(tmp_path))
        assert r["state"] == "STALE", r
        assert r["stated"] != r["actual"]

    def test_STALE_when_covered_file_is_deleted(self, tmp_path):
        """Deleting the code must not leave the doc looking fresh."""
        d = _write(tmp_path)
        ds.stamp(d, str(tmp_path))
        (tmp_path / "src" / "demo.py").unlink()
        assert ds.check_doc(d, str(tmp_path))["state"] == "BROKEN"

    def test_not_stale_when_an_uncovered_file_changes(self, tmp_path):
        """Only the files a doc claims to describe can make it stale."""
        d = _write(tmp_path)
        ds.stamp(d, str(tmp_path))
        (tmp_path / "src" / "other.py").write_text("X = 1\n")
        assert ds.check_doc(d, str(tmp_path))["state"] == "ok"

    def test_nofiles_is_flagged(self, tmp_path):
        p = tmp_path / "docs" / "bare.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# No frontmatter at all\n")
        assert ds.check_doc(p, str(tmp_path))["state"] == "NOFILES"

    def test_stamp_is_idempotent(self, tmp_path):
        d = _write(tmp_path)
        first, _ = ds.stamp(d, str(tmp_path))
        second, _ = ds.stamp(d, str(tmp_path))
        assert first == second

    def test_fingerprint_is_order_independent(self, tmp_path):
        (tmp_path / "src").mkdir(parents=True, exist_ok=True)
        (tmp_path / "src" / "a.py").write_text("A=1\n")
        (tmp_path / "src" / "b.py").write_text("B=1\n")
        assert (ds.fingerprint(["src/a.py", "src/b.py"], str(tmp_path))
                == ds.fingerprint(["src/b.py", "src/a.py"], str(tmp_path)))

    def test_cli_exits_nonzero_when_stale(self, tmp_path):
        d = _write(tmp_path)
        subprocess.run([sys.executable, str(_TOOL), "--stamp", str(d)],
                       cwd=tmp_path, capture_output=True)
        (tmp_path / "src" / "demo.py").write_text("VALUE = 99\n")
        p = subprocess.run([sys.executable, str(_TOOL), "docs"],
                           cwd=tmp_path, capture_output=True, text=True)
        assert p.returncode == 1, p.stdout
        assert "STALE" in p.stdout

    def test_frontmatter_without_trailing_newline_is_tolerated(self):
        fm, _ = ds.split_frontmatter("---\na: 1\nb: 2\n---body follows")
        assert fm == {"a": "1", "b": "2"}
    def test_stamp_writes_into_frontmatter_not_prose(self, tmp_path):
        """A doc that DOCUMENTS the fingerprint key must still be stamped correctly.

        Measured 2026-09-27: docs/doc-standard.md mentions `fingerprint:` eight times in
        its prose. A whole-file `re.sub(count=1)` replaced the first one in the BODY, so
        stamp() returned a value, the tool printed STAMPED, and the check then reported
        UNPINNED. The stamp has to be confined to the frontmatter block.
        """
        d = tmp_path / "docs" / "self.md"
        d.parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "src").mkdir(parents=True, exist_ok=True)
        (tmp_path / "src" / "m.py").write_text("X = 1\n")
        d.write_text(
            "---\ndoc_id: self\nkind: reference\ncovers:\n  - src/m.py\n---\n\n"
            "# Self\n\nThe key is written as `fingerprint: sha256:...` and stamped with\n"
            "`fingerprint: <stamped by --stamp>`. A prose mention looks like this:\n"
            "fingerprint: NOT_A_REAL_VALUE\n")
        val, err = ds.stamp(d, str(tmp_path))
        assert err is None and val
        assert ds.check_doc(d, str(tmp_path))["state"] == "ok"
        body = d.read_text().split("---", 2)[2]
        assert "NOT_A_REAL_VALUE" in body, "the prose must be left alone"
    def test_template_is_exempt(self, tmp_path):
        """`_template.md` has placeholder `covers:` that name nothing.

        Measured 2026-09-27: it reported BROKEN forever, which would make the gate
        permanently red and get it ignored -- a check that always fails is not a check.
        """
        d = tmp_path / "docs" / "_template.md"
        d.parent.mkdir(parents=True, exist_ok=True)
        d.write_text("---\ndoc_id: x\ncovers:\n  - <path/to/module.py>\n---\n\n# T\n")
        assert ds.check_doc(d, str(tmp_path))["state"] == "template"

    def test_template_does_not_fail_the_cli(self, tmp_path):
        d = tmp_path / "docs" / "_template.md"
        d.parent.mkdir(parents=True, exist_ok=True)
        d.write_text("---\ncovers:\n  - nope.py\n---\n")
        p = subprocess.run([sys.executable, str(_TOOL), "docs"],
                           cwd=tmp_path, capture_output=True, text=True)
        assert p.returncode == 0, p.stdout


def _run(args, cwd):
    return subprocess.run([sys.executable, str(_TOOL), *args],
                          cwd=cwd, capture_output=True, text=True)


def _template_tree(tmp_path):
    """The repo's real template, plus a stamped doc that covers it -- doc-standard.md's shape."""
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    shutil.copy(_REPO / "docs" / "_template.md", docs / "_template.md")
    standard = docs / "standard.md"
    standard.write_text(
        "---\ndoc_id: standard\nkind: reference\ncovers:\n  - docs/_template.md\n---\n\n# S\n")
    ds.stamp(standard, str(tmp_path))
    return tmp_path


class TestStampLeavesTheTemplateAlone:
    """The template exemption must hold in BOTH paths, not just check_doc.

    Measured 2026-09-28 on this repo: with the exemption only in check_doc, the
    documented `docs --stamp` overwrote the template's `# NEVER hand-write this`
    placeholder, stamping the template alone left docs/doc-standard.md STALE (it covers
    the template), and a fresh copy of the template reported BROKEN forever on its
    placeholder `covers:` -- the same permanently-red gate, one step later.
    """

    def test_stamp_dir_leaves_the_template_byte_identical(self, tmp_path):
        _template_tree(tmp_path)
        template = tmp_path / "docs" / "_template.md"
        before = template.read_bytes()
        assert b"# NEVER hand-write this" in before, "fixture is not the real placeholder"
        p = _run(["docs", "--stamp"], tmp_path)
        assert p.returncode == 0, p.stdout
        assert template.read_bytes() == before, "--stamp rewrote the template"

    def test_stamping_the_template_alone_leaves_its_doc_fresh(self, tmp_path):
        _template_tree(tmp_path)
        _run(["docs/_template.md", "--stamp"], tmp_path)
        p = _run(["docs/standard.md"], tmp_path)
        assert p.returncode == 0, p.stdout
        assert "STALE" not in p.stdout

    def test_an_unedited_copy_of_the_template_fails_and_is_not_stamped(self, tmp_path):
        """Only the template's own path makes a template: a copy is a doc with no code."""
        _template_tree(tmp_path)
        copy = tmp_path / "docs" / "my-feature.md"
        shutil.copy(tmp_path / "docs" / "_template.md", copy)
        p = _run(["docs/my-feature.md", "--stamp"], tmp_path)
        assert p.returncode == 1, p.stdout
        assert copy.read_bytes() == (tmp_path / "docs" / "_template.md").read_bytes()
        p = _run(["docs/my-feature.md"], tmp_path)
        assert p.returncode == 1 and "BROKEN" in p.stdout, p.stdout


def test_a_crlf_checkout_is_not_stale(tmp_path):
    """core.autocrlf rewrites every covered file; that is not an edit to the subject."""
    d = _write(tmp_path)                       # src/demo.py == "VALUE = 1\n"
    ds.stamp(d, str(tmp_path))
    (tmp_path / "src" / "demo.py").write_bytes(b"VALUE = 1\r\n")
    assert ds.check_doc(d, str(tmp_path))["state"] == "ok"


def test_decision_record_without_covers_is_exempt(tmp_path):
    d = tmp_path / "docs" / "decisions" / "pick-x.md"
    d.parent.mkdir(parents=True)
    d.write_text("---\ndoc_id: pick-x\nstatus: accepted\n---\n\n# Pick X\n")
    assert ds.check_doc(d, str(tmp_path))["state"] == "exempt"
    assert _run(["docs"], tmp_path).returncode == 0


def test_decisions_dir_elsewhere_is_not_exempt(tmp_path):
    for sub in ("guide", "other"):
        d = tmp_path / "docs" / sub / "decisions" / "x.md"
        d.parent.mkdir(parents=True)
        d.write_text("---\ndoc_id: x\n---\n\n# X\n")
        assert ds.check_doc(d, str(tmp_path))["state"] == "NOFILES"


@pytest.mark.parametrize("rel", [
    "releases/v1.0.0.md", "pipeline-v2/p3-testing.md", "pipeline-v2/progress.md",
    "pipeline-v2/program.md", "pipeline-v2/decisions.md", "pipeline-v2/execution-briefs.md",
    "pipeline-v2/inventory.md", "pipeline-v2/testing-extension.md", "pipeline-v2/rfc.md"])
def test_record_of_the_past_is_exempt_only_without_covers(tmp_path, rel):
    d = tmp_path / "docs" / rel
    d.parent.mkdir(parents=True)
    d.write_text("# Record\n")
    assert ds.check_doc(d, str(tmp_path))["state"] == "exempt"
    assert ds.check_doc(d, str(tmp_path / "docs"))["state"] == "exempt"
    d.write_text(DOC)  # declares covers: src/demo.py, which does not exist
    assert ds.check_doc(d, str(tmp_path))["state"] == "BROKEN"


@pytest.mark.parametrize("rel", [
    "release.md", "releases.md", "pipeline-v2/rfc-notes.md", "pipeline-v2/operator-runbook.md", "program.md",
    "progress.md", "guide/releases/x.md", "other/pipeline-v2/progress.md"])
def test_documents_that_look_like_records_are_not_exempt(tmp_path, rel):
    d = tmp_path / "docs" / rel
    d.parent.mkdir(parents=True)
    d.write_text("# Not a record\n")
    assert ds.check_doc(d, str(tmp_path))["state"] == "NOFILES"


def test_cli_drift_fails_and_restamp_passes(tmp_path):
    d = _write(tmp_path)
    assert _run(["docs", "--stamp"], tmp_path).returncode == 0
    assert _run(["docs"], tmp_path).returncode == 0
    (tmp_path / "src" / "demo.py").write_text("VALUE = 2\n")
    drifted = _run(["docs"], tmp_path)
    assert drifted.returncode == 1 and "STALE" in drifted.stdout
    assert _run([str(d.relative_to(tmp_path)), "--stamp"], tmp_path).returncode == 0
    assert _run(["docs"], tmp_path).returncode == 0


def test_failure_names_doc_changed_file_and_stamp_command(tmp_path):
    _write(tmp_path)
    (tmp_path / "src" / "same.py").write_text("S = 1\n")
    d = tmp_path / "docs" / "demo.md"
    d.write_text(DOC.replace("  - src/demo.py\n", "  - src/demo.py\n  - src/same.py\n"))
    assert _run(["docs", "--stamp"], tmp_path).returncode == 0
    (tmp_path / "src" / "demo.py").write_text("VALUE = 2\n")
    p = _run(["docs"], tmp_path)
    assert p.returncode == 1
    assert "docs/demo.md" in p.stdout
    assert "changed: src/demo.py" in p.stdout
    assert "src/same.py" not in p.stdout
    assert "correct the text first, then stamp: " in p.stdout
    assert "uv run python scripts/doc-stale.py --stamp docs/demo.md" in p.stdout


@pytest.mark.parametrize("state, step", [
    ("UNPINNED", "next: read it against the code; correct the text first, then stamp: "),
    ("BROKEN", "next: point `covers:` at the files the text describes now; "
               "correct the text first, then stamp: "),
    ("NOFILES", "next: add `covers:` naming the files the text describes; "
                "correct the text first, then stamp: "),
])
def test_every_failing_state_prints_a_next_step(tmp_path, state, step):
    d = _write(tmp_path)
    if state == "BROKEN":
        (tmp_path / "src" / "demo.py").unlink()
    elif state == "NOFILES":
        d.write_text("# Demo\n")
    p = _run(["docs"], tmp_path)
    assert p.returncode == 1 and p.stdout.startswith(state), p.stdout
    assert step + "uv run python scripts/doc-stale.py --stamp docs/demo.md" in p.stdout


def test_ok_doc_prints_no_next_step(tmp_path):
    _write(tmp_path)
    assert _run(["docs", "--stamp"], tmp_path).returncode == 0
    p = _run(["docs"], tmp_path)
    assert p.returncode == 0 and "next:" not in p.stdout, p.stdout


def test_stale_stamp_without_file_hashes_still_names_the_covers(tmp_path):
    d = _write(tmp_path)
    old = ds.fingerprint(["src/demo.py"], str(tmp_path))
    d.write_text(DOC.replace("  - src/demo.py\n", f"  - src/demo.py\nfingerprint: {old}\n"))
    (tmp_path / "src" / "demo.py").write_text("VALUE = 2\n")
    r = ds.check_doc(d, str(tmp_path))
    assert r["state"] == "STALE"
    assert r["changed"] == ["src/demo.py"]


def test_same_result_for_crlf_and_lf(tmp_path):
    results = []
    for i, eol in enumerate((b"\n", b"\r\n")):
        root = tmp_path / str(i)
        d = _write(root)
        (root / "src" / "demo.py").write_bytes(b"VALUE = 1" + eol)
        d.write_bytes(DOC.encode().replace(b"\n", eol))
        value, err = ds.stamp(d, str(root))
        assert err is None
        raw = d.read_bytes()
        # stamping keeps the document's own line endings
        assert raw.count(b"\r\n") == (raw.count(b"\n") if eol == b"\r\n" else 0)
        results.append((value, ds.check_doc(d, str(root))["state"],
                        raw.replace(b"\r\n", b"\n")))
    assert results[0] == results[1]


def test_restamp_replaces_the_file_hashes(tmp_path):
    d = _write(tmp_path)
    ds.stamp(d, str(tmp_path))
    (tmp_path / "src" / "demo.py").write_text("VALUE = 2\n")
    ds.stamp(d, str(tmp_path))
    fm, body = ds.split_frontmatter(d.read_text())
    assert len(fm["file_hashes"]) == 1
    assert "What it does." in body
    assert ds.check_doc(d, str(tmp_path))["state"] == "ok"


def test_a_path_that_does_not_exist_fails_the_gate(tmp_path):
    p = _run(["no-such-dir"], tmp_path)
    assert p.returncode != 0


def test_a_placeholder_in_covers_does_not_make_a_document_a_template(tmp_path):
    d = _write(tmp_path)
    d.write_text(DOC.replace("  - src/demo.py\n", "  - src/demo.py\n  - <path/to/module.py>\n"))
    assert ds.check_doc(d, str(tmp_path))["state"] == "BROKEN"
    assert _run(["docs"], tmp_path).returncode == 1


@pytest.mark.parametrize("args", [["docs"], ["docs", "--stamp"]])
def test_a_directory_without_documents_fails(tmp_path, args):
    (tmp_path / "docs" / "sub").mkdir(parents=True)
    (tmp_path / "docs" / "sub" / "notes.txt").write_text("x")
    p = _run(args, tmp_path)
    assert p.returncode != 0
    assert "no .md file" in p.stderr


def test_stamp_over_a_tree_skips_exempt_records(tmp_path):
    _write(tmp_path)
    record = tmp_path / "docs" / "releases" / "v1.md"
    record.parent.mkdir()
    record.write_text("# v1\n")
    p = _run(["docs", "--stamp"], tmp_path)
    assert p.returncode == 0, p.stdout
    assert "SKIPPED docs" in p.stdout and "record of the past" in p.stdout
    assert record.read_text() == "# v1\n"


def test_stamp_refuses_a_missing_covered_file(tmp_path):
    d = _write(tmp_path)
    (tmp_path / "src" / "demo.py").unlink()
    p = _run(["docs", "--stamp"], tmp_path)
    assert p.returncode == 1 and "src/demo.py" in p.stdout, p.stdout
    assert d.read_text() == DOC
