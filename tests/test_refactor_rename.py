r"""Behavior tests for ``apipe refactor rename`` (card t_d8a19365).

Fixtures carry deliberately odd formatting and alignment: the rewrite is a
concrete-syntax splice on identifier nodes, so only the identifier byte span
may change (D4.3). Block refusals, occurrence kinds, the prover, snapshot
discipline, and bounded output are pinned per D4.1-D4.5.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline.cli import main
from agentic_pipeline.repo_graph import build_graph, query_graph


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _seed_commit(repo: Path) -> None:
    # Mirror the real repo: the graph store lives under .apipe/ and stays
    # invisible to `git status --porcelain`, so a fixture yields exactly the
    # source files it wrote.
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / ".git" / "info").mkdir(parents=True, exist_ok=True)
    (repo / ".git" / "info" / "exclude").write_text(".apipe/\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Kanban Test",
         "-c", "user.email=kanban@example.invalid", "commit", "-q", "-m", "seed"],
        cwd=repo, check=True,
    )


def _status(repo: Path) -> str:
    return subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True
    ).stdout


def _diff(repo: Path) -> str:
    return subprocess.run(
        ["git", "diff"], cwd=repo, capture_output=True, text=True
    ).stdout


def _build(repo: Path):
    return build_graph(repo, incremental=False)


def _run(repo: Path, symbol: str, new_name: str, store, capsys, *extra: str):
    """Invoke the CLI once and return ``(exit_code, payload)``."""
    code = main([
        "refactor", "rename",
        "--repo", str(repo), "--store", str(store),
        "--symbol", symbol, "--to", new_name, *extra,
    ])
    return code, json.loads(capsys.readouterr().out)


SIMPLE = (
    "def add_bits(a, b):\n"
    "    return a + b\n\n"
    "def run(a, b):\n"
    "    return add_bits(a, b)\n"
)
SIMPLE_SYMBOL = "python:fixture-repo/src/alu.py#add_bits"


def _simple_repo(tmp_path: Path):
    repo = tmp_path / "fixture-repo"
    _write(repo / "src" / "alu.py", SIMPLE)
    _seed_commit(repo)
    return repo, _build(repo).store_path


# ---------------------------------------------------------------------------
# D4.1 — dry run is the default, --apply is the explicit write
# ---------------------------------------------------------------------------


class TestDryRunDefault:
    @pytest.mark.parametrize("force", [False, True])
    def test_foreign_repository_store_refuses_without_writing(self, tmp_path, capsys, force):
        repo, store = _simple_repo(tmp_path)
        other = tmp_path / "other" / "fixture-repo"
        _write(other / "src" / "alu.py", SIMPLE)
        _seed_commit(other)
        _build(other)
        before = {p: p.read_bytes() for root in (repo, other) for p in root.rglob("*") if p.is_file()}
        code, payload = _run(other, SIMPLE_SYMBOL, "sum_bits", store, capsys,
                             "--apply", *(["--force"] if force else []))
        assert code == 2
        assert payload["applied"] is False
        assert "repository" in payload["blocks"][0]["detail"]
        assert {p: p.read_bytes() for root in (repo, other) for p in root.rglob("*") if p.is_file()} == before

    def test_default_invocation_writes_nothing_and_prints_the_planned_edits(
        self, tmp_path: Path, capsys
    ) -> None:
        repo, store = _simple_repo(tmp_path)

        code, payload = _run(repo, SIMPLE_SYMBOL, "sum_bits", store, capsys)

        assert code == 0
        assert payload["applied"] is False
        assert payload["exit"] == "dry-run"
        assert _status(repo) == ""
        assert [(e["file"], e["line"]) for e in payload["edits"]] == [
            ("src/alu.py", 1),
            ("src/alu.py", 5),
        ]
        assert [(e["before_text"], e["after_text"]) for e in payload["edits"]] == [
            ("def add_bits(a, b):", "def sum_bits(a, b):"),
            ("    return add_bits(a, b)", "    return sum_bits(a, b)"),
        ]

    def test_apply_rewrites_definition_and_references_and_nothing_else(
        self, tmp_path: Path, capsys
    ) -> None:
        repo, store = _simple_repo(tmp_path)

        code, payload = _run(repo, SIMPLE_SYMBOL, "sum_bits", store, capsys, "--apply")

        assert code == 0
        assert payload["applied"] is True
        text = (repo / "src" / "alu.py").read_text(encoding="utf-8")
        assert text == SIMPLE.replace("add_bits", "sum_bits")
        # git diff shows only the two identifier lines.
        changed = [
            line for line in _diff(repo).splitlines()
            if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
        ]
        assert changed == [
            "-def add_bits(a, b):",
            "+def sum_bits(a, b):",
            "-    return add_bits(a, b)",
            "+    return sum_bits(a, b)",
        ]

    def test_dry_run_flag_outranks_apply(self, tmp_path: Path, capsys) -> None:
        repo, store = _simple_repo(tmp_path)

        code, payload = _run(
            repo, SIMPLE_SYMBOL, "sum_bits", store, capsys, "--apply", "--dry-run"
        )

        assert code == 0
        assert payload["applied"] is False
        assert _status(repo) == ""


# ---------------------------------------------------------------------------
# D4.3 — the rewrite is concrete syntax, not a text replace
# ---------------------------------------------------------------------------


class TestConcreteSyntaxEdit:
    def test_odd_alignment_survives_and_only_the_identifier_moves(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = tmp_path / "fixture-repo"
        # Deliberately odd: alignment runs, tabs-vs-spaces, a trailing comment
        # on the call line, and a string holding the bare name.
        _write(
            repo / "src" / "alu.py",
            "def add_bits(a, b):          # core gate\n"
            "    x     =     (a << 2) | b\n"
            "    return     x\n\n"
            "def run(a, b):\n"
            "    return add_bits(a, b)   # wrapper mentions add_bits\n",
        )
        _write(repo / "src" / "hint.py", 'HINT = "call add_bits twice"\n')
        _seed_commit(repo)
        store = _build(repo).store_path

        code, payload = _run(repo, SIMPLE_SYMBOL, "sum_bits", store, capsys, "--apply")

        assert code == 0
        text = (repo / "src" / "alu.py").read_text(encoding="utf-8")
        assert "def sum_bits(a, b):          # core gate\n" in text
        assert "    x     =     (a << 2) | b\n" in text
        # THE CST PROOF: the call is renamed, its trailing comment is NOT.
        assert "    return sum_bits(a, b)   # wrapper mentions add_bits\n" in text
        # the call-line comment and the string are both reported, never rewritten
        assert [(r["file"], r["kind"]) for r in payload["reported_only"]] == [
            ("src/alu.py", "comment"),
            ("src/hint.py", "string"),
        ]
        assert (repo / "src" / "hint.py").read_text(encoding="utf-8") == (
            'HINT = "call add_bits twice"\n'
        )

    def test_a_comment_on_the_definition_line_is_not_renamed(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = tmp_path / "fixture-repo"
        _write(
            repo / "src" / "alu.py",
            "def add_bits(a, b):  # keep add_bits in sync with docs\n"
            "    return a + b\n\n"
            "def run(a, b):\n"
            "    return add_bits(a, b)\n",
        )
        _seed_commit(repo)
        store = _build(repo).store_path

        code, payload = _run(repo, SIMPLE_SYMBOL, "sum_bits", store, capsys, "--apply")

        assert code == 0
        text = (repo / "src" / "alu.py").read_text(encoding="utf-8")
        assert text.startswith(
            "def sum_bits(a, b):  # keep add_bits in sync with docs\n"
        )
        assert [r["kind"] for r in payload["reported_only"]] == ["comment"]
        assert payload["reported_only"][0]["line"] == 1


# ---------------------------------------------------------------------------
# D4.3 — string / comment / doc / markdown occurrences are reported only
# ---------------------------------------------------------------------------


class TestReportedOnly:
    def test_string_comment_and_markdown_are_listed_and_untouched(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = tmp_path / "fixture-repo"
        _write(
            repo / "src" / "alu.py",
            "# leading add_bits note\n"
            "def add_bits(a, b):\n"
            '    """see add_bits docs"""\n'
            '    label = "add_bits here"\n'
            "    return a + b\n",
        )
        _write(repo / "docs.md", "See `add_bits` here.\n")
        _seed_commit(repo)
        store = _build(repo).store_path

        code, payload = _run(repo, SIMPLE_SYMBOL, "sum_bits", store, capsys, "--apply")

        assert code == 0
        assert sorted((r["file"], r["kind"]) for r in payload["reported_only"]) == [
            ("docs.md", "markdown"),
            ("src/alu.py", "comment"),
            ("src/alu.py", "docstring"),
            ("src/alu.py", "string"),
        ]
        lib = (repo / "src" / "alu.py").read_text(encoding="utf-8")
        assert "# leading add_bits note" in lib
        assert '"""see add_bits docs"""' in lib
        assert 'label = "add_bits here"' in lib
        assert "def sum_bits(a, b):" in lib
        assert (repo / "docs.md").read_text(encoding="utf-8") == "See `add_bits` here.\n"


# ---------------------------------------------------------------------------
# D4.2 — the four refusal conditions, and --force
# ---------------------------------------------------------------------------


class TestBlocks:
    def _setup(self, tmp_path: Path, alu: str, other: str = ""):
        repo = tmp_path / "fixture-repo"
        _write(repo / "src" / "alu.py", alu)
        if other:
            _write(repo / "src" / "other.py", other)
        _seed_commit(repo)
        return repo, _build(repo).store_path

    def test_low_confidence_reference_refuses(self, tmp_path: Path, capsys) -> None:
        """The bare name resolves in two files and the call edge is
        syntactic/0.6 — a name match that may not be this symbol."""
        repo, store = self._setup(
            tmp_path,
            "def patch(a):\n    return a\n\n\ndef run(a):\n    return patch(a)\n",
            "def patch(b):\n    return -b\n",
        )

        code, payload = _run(
            repo, "python:fixture-repo/src/alu.py#patch", "rename_me", store, capsys
        )

        assert code == 1
        assert [(b["reason"], b["symbol"], b["file"]) for b in payload["blocks"]] == [
            ("low_confidence", "patch", "src/other.py")
        ]
        assert "below 0.7" in payload["blocks"][0]["detail"]
        assert payload["blocks"][0]["next_step"]
        assert _status(repo) == ""

    def test_dynamic_reference_refuses(self, tmp_path: Path, capsys) -> None:
        repo, store = self._setup(
            tmp_path,
            "def delta(a):\n    return a\n",
            "import sys\n"
            "handler = getattr(sys.modules[__name__], 'delta')\n",
        )

        code, payload = _run(
            repo, "python:fixture-repo/src/alu.py#delta", "sigma", store, capsys
        )

        assert code == 1
        assert [(b["reason"], b["file"]) for b in payload["blocks"]] == [
            ("dynamic_reference", "src/other.py")
        ]
        assert payload["blocks"][0]["next_step"]
        assert _status(repo) == ""

    def test_name_collision_refuses(self, tmp_path: Path, capsys) -> None:
        repo, store = self._setup(
            tmp_path,
            "def delta(a):\n    return a\n",
            "def sigma(x):\n    return x\n",
        )

        code, payload = _run(
            repo, "python:fixture-repo/src/alu.py#delta", "sigma", store, capsys
        )

        assert code == 1
        assert [(b["reason"], b["file"]) for b in payload["blocks"]] == [
            ("name_collision", "src/other.py")
        ]
        assert _status(repo) == ""

    def test_public_symbol_block_requires_a_real_boundary_edge(
        self, tmp_path: Path, capsys
    ) -> None:
        """D4.2's fourth block: the graph records no contract boundary, so the
        check is INACTIVE and says so — it must not refuse on a guess."""
        repo, store = self._setup(
            tmp_path,
            "def delta(a):\n    return a\n",
            "def unrelated(x):\n    return x\n",
        )

        code, payload = _run(
            repo, "python:fixture-repo/src/alu.py#delta", "sigma", store, capsys
        )

        assert code == 0
        assert payload["exit"] == "dry-run"
        assert any(
            "cross-boundary check inactive" in note for note in payload["notes"]
        )
        assert "service=repo.name" in payload["notes"][0]

    def test_boundary_edge_on_the_symbol_refuses(self, tmp_path: Path, capsys) -> None:
        """With a PUBLISHES_TO edge recorded, the same rename refuses."""
        import agentic_pipeline.refactor_rename as rr

        repo, store = self._setup(tmp_path, "def delta(a):\n    return a\n")
        original = rr._boundary_edges
        rr._boundary_edges = lambda graph_path, node_id: (
            [{"type": "PUBLISHES_TO"}] if "delta" in node_id else []
        )
        try:
            code, payload = _run(
                repo, "python:fixture-repo/src/alu.py#delta", "sigma", store, capsys
            )
        finally:
            rr._boundary_edges = original

        assert code == 1
        assert payload["blocks"][0]["reason"] == "public_symbol"
        assert "PUBLISHES_TO" in payload["blocks"][0]["detail"]
        assert _status(repo) == ""

    def test_force_overrides_and_records_exactly_what_it_overrode(
        self, tmp_path: Path, capsys
    ) -> None:
        repo, store = self._setup(
            tmp_path,
            "def delta(a):\n    return a\n\ndef call():\n    return delta(1)\n",
        )

        code, payload = _run(
            repo, "python:fixture-repo/src/alu.py#delta", "sigma", store, capsys,
            "--force", "--apply",
        )

        assert code == 0
        assert payload["forced"] is True
        assert payload["overridden_blocks"] == [
            {"reason": "public_symbol",
             "symbol": "python:fixture-repo/src/alu.py#delta",
             "file": "src/alu.py"}
        ]
        text = (repo / "src" / "alu.py").read_text(encoding="utf-8")
        assert "def sigma(a):" in text
        assert "    return sigma(1)" in text

    def test_unknown_symbol_is_a_blocked_refusal(self, tmp_path: Path, capsys) -> None:
        repo, store = _simple_repo(tmp_path)

        code, payload = _run(
            repo, "python:fixture-repo/src/alu.py#nope", "x", store, capsys
        )

        assert code == 1
        assert payload["blocks"][0]["reason"] == "unknown_symbol"
        assert payload["blocks"][0]["next_step"]


# ---------------------------------------------------------------------------
# D4.4 — the rename proves itself
# ---------------------------------------------------------------------------


class TestVerification:
    def test_apply_reports_a_clean_proof(self, tmp_path: Path, capsys) -> None:
        repo, store = _simple_repo(tmp_path)

        code, payload = _run(repo, SIMPLE_SYMBOL, "sum_bits", store, capsys, "--apply")

        assert code == 0
        assert payload["verification"] == {
            "reindexed": True,
            "left_references": [],
            "edited_site_failures": [],
            "structural_delta": None,
        }

    def test_a_structural_change_is_reported_as_a_failure(
        self, tmp_path: Path, capsys, monkeypatch
    ) -> None:
        """The negative test: when the post-apply re-extraction reports a real
        node/edge delta for an affected file, the rename is a FAILURE with the
        file and both counts named."""
        import agentic_pipeline.refactor_rename as rr

        repo, store = _simple_repo(tmp_path)
        real = rr._affected_counts
        calls: list[str] = []

        def counted(store_path, files):
            counts = real(store_path, files)
            calls.append("after" if calls else "before")
            # the post-apply snapshot lost a node
            if calls[-1] == "after" and "src/alu.py" in counts:
                return {"src/alu.py": (counts["src/alu.py"][0] - 1,
                                       counts["src/alu.py"][1])}
            return counts

        monkeypatch.setattr(rr, "_affected_counts", counted)

        code = main([
            "refactor", "rename", "--repo", str(repo), "--store", str(store),
            "--symbol", SIMPLE_SYMBOL, "--to", "sum_bits", "--apply",
        ])
        payload = json.loads(capsys.readouterr().out)

        assert code == 0  # the rename ran; the PROOF failed
        verification = payload["verification"]
        assert verification["passed"] is False
        assert "src/alu.py" in verification["structural_delta"]
        assert "nodes" in verification["structural_delta"]

    def test_a_healthy_rename_is_not_a_structural_change(
        self, tmp_path: Path, capsys
    ) -> None:
        """Guards the negative test: a real rename really is count-stable."""
        repo, store = _simple_repo(tmp_path)
        before = __import__(
            "agentic_pipeline.refactor_rename", fromlist=["_affected_counts"]
        )._affected_counts(str(store), ["src/alu.py"])

        _run(repo, SIMPLE_SYMBOL, "sum_bits", store, capsys, "--apply")

        from agentic_pipeline.repo_graph.service import active_graph_store_path

        after = __import__(
            "agentic_pipeline.refactor_rename", fromlist=["_affected_counts"]
        )._affected_counts(str(active_graph_store_path(repo)), ["src/alu.py"])
        assert before == after


# ---------------------------------------------------------------------------
# D4.5 — snapshot discipline
# ---------------------------------------------------------------------------


class TestSnapshotDiscipline:
    def test_stale_file_refuses_naming_the_file_and_does_not_rebuild(
        self, tmp_path: Path, capsys
    ) -> None:
        repo, store = _simple_repo(tmp_path)
        state_file = Path(str(store) + ".state.json")
        state_before = state_file.read_text(encoding="utf-8")
        marker_before = sorted(
            p.name for p in (repo / ".apipe" / "graph").iterdir()
        )
        # Edit the very file the rename would touch, AFTER the snapshot.
        _write(
            repo / "src" / "alu.py",
            "def add_bits(a, b):\n    return a - b\n\n"
            "def run(a, b):\n    return add_bits(a, b)\n",
        )

        code, payload = _run(repo, SIMPLE_SYMBOL, "sum_bits", store, capsys, "--apply")

        assert code == 1
        assert [b["reason"] for b in payload["blocks"]] == ["stale_snapshot"]
        assert payload["blocks"][0]["file"] == "src/alu.py"
        assert "reindex" in payload["blocks"][0]["next_step"]
        # it must NOT rebuild, and must NOT write
        assert state_file.read_text(encoding="utf-8") == state_before
        assert sorted(p.name for p in (repo / ".apipe" / "graph").iterdir()) == \
            marker_before
        text = (repo / "src" / "alu.py").read_text(encoding="utf-8")
        assert "sum_bits" not in text

    def test_an_unrelated_dirty_file_does_not_block(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = tmp_path / "fixture-repo"
        _write(repo / "src" / "alu.py", SIMPLE)
        _write(repo / "src" / "other.py", "def untouched():\n    return 1\n")
        _seed_commit(repo)
        store = _build(repo).store_path
        _write(repo / "src" / "other.py", "def untouched():\n    return 2\n")

        code, payload = _run(repo, SIMPLE_SYMBOL, "sum_bits", store, capsys)

        assert code == 0
        assert payload["exit"] == "dry-run"

    def test_every_stale_affected_file_is_named(self, tmp_path: Path, capsys) -> None:
        repo = tmp_path / "fixture-repo"
        _write(repo / "src" / "alu.py", SIMPLE)
        _write(repo / "src" / "user.py",
               "from alu import add_bits\n\ndef go():\n    return add_bits(1, 2)\n")
        _seed_commit(repo)
        store = _build(repo).store_path
        _write(repo / "src" / "alu.py", SIMPLE.replace("a + b", "a - b"))
        _write(repo / "src" / "user.py", "from alu import add_bits\n\n"
               "def go():\n    return add_bits(1, 3)\n")

        code, payload = _run(repo, SIMPLE_SYMBOL, "sum_bits", store, capsys)

        assert code == 1
        stale = [b for b in payload["blocks"] if b["reason"] == "stale_snapshot"]
        assert {b["file"] for b in stale} == {"src/alu.py", "src/user.py"}


# ---------------------------------------------------------------------------
# bounded output
# ---------------------------------------------------------------------------


class TestBoundedDisplay:
    def test_a_large_result_set_is_capped_with_an_explicit_marker(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = tmp_path / "fixture-repo"
        lines = ["def add_bits(a, b):", "    return a + b", ""]
        for i in range(30):
            lines += [f"def caller_{i}(a, b):", "    return add_bits(a, b)", ""]
        _write(repo / "src" / "alu.py", "\n".join(lines) + "\n")
        _seed_commit(repo)
        store = _build(repo).store_path

        code, payload = _run(repo, SIMPLE_SYMBOL, "sum_bits", store, capsys)

        assert code == 0
        assert payload["applied"] is False
        assert payload["total_edits"] == 31
        assert len(payload["edits"]) == 20
        assert payload["truncated"] is True
        assert payload["truncation_note"] == "… 11 more edit(s) not shown"

    def test_a_capped_plan_still_applies_every_site(
        self, tmp_path: Path, capsys
    ) -> None:
        """The cap bounds the PRINTED rows, never the work."""
        repo = tmp_path / "fixture-repo"
        lines = ["def add_bits(a, b):", "    return a + b", ""]
        for i in range(25):
            lines += [f"def caller_{i}(a, b):", "    return add_bits(a, b)", ""]
        _write(repo / "src" / "alu.py", "\n".join(lines) + "\n")
        _seed_commit(repo)
        store = _build(repo).store_path

        _run(repo, SIMPLE_SYMBOL, "sum_bits", store, capsys, "--apply")

        text = (repo / "src" / "alu.py").read_text(encoding="utf-8")
        assert "add_bits" not in text
        assert text.count("sum_bits") == 26


class TestConsoleScript:
    """The real entry point must reach the rename.

    ``apipe`` is a console script that calls ``main()`` with NO argv, so a
    dispatch that only inspects a passed-in list is dead in production. The
    unit tests all pass an explicit argv and cannot see this.
    """

    def test_console_script_reaches_the_rename(self, tmp_path: Path) -> None:
        repo, _ = _simple_repo(tmp_path)
        proc = subprocess.run(
            ["uv", "run", "apipe", "refactor", "rename", "--repo", str(repo),
             "--symbol", SIMPLE_SYMBOL, "--to", "sum_bits"],
            cwd=Path(__file__).resolve().parent.parent,
            capture_output=True, text=True,
        )
        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["exit"] == "dry-run"
        assert payload["edits"]


# ---------------------------------------------------------------------------
# the graph fixture resolves the way the rename expects
# ---------------------------------------------------------------------------


class TestGraphFixtureBasics:
    def test_definition_and_reference_are_recorded(self, tmp_path: Path) -> None:
        repo, _ = _simple_repo(tmp_path)
        report = _build(repo)

        assert report.files_indexed == 1
        calls = [
            e for e in query_graph(report.store_path, "neighbors",
                                   "python:fixture-repo/src/alu.py")
            if e["type"] == "CALLS"
        ]
        assert len(calls) == 1
        assert calls[0]["span"] == [5, 5]

    def test_typescript_definition_and_call_are_renamed(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = tmp_path / "fixture-repo"
        _write(
            repo / "src" / "alu.ts",
            "export function addBits(a: number, b: number) {\n"
            "  return a + b;\n"
            "}\n\n"
            "export function run(a: number, b: number) {\n"
            "  return addBits(a, b);\n"
            "}\n",
        )
        _seed_commit(repo)
        store = _build(repo).store_path

        code, payload = _run(
            repo, "typescript:fixture-repo/src/alu.ts#addBits", "sumBits", store,
            capsys, "--apply",
        )

        assert code == 0
        text = (repo / "src" / "alu.ts").read_text(encoding="utf-8")
        assert "export function sumBits(a: number, b: number)" in text
        assert "return sumBits(a, b);" in text
        assert "addBits" not in text
