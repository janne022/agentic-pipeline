"""Behavior tests for the apipe-mcp stdio surface (kanban card t_7ba5a158).

One concept, two transports: every MCP tool is the `apipe` CLI operation with a
typed schema, so each tool's `results` is compared against the CLI's own stdout
rather than against a fixture the tool also wrote.

The card's acceptance items each have a test here: bounds with an explicit
omission marker (rows and UTF-8 bytes), a required scope, cancellation, a
missing snapshot that is reported rather than built, no write surface at all,
and a `tools/list` answer from a plain stdio client.
"""

from __future__ import annotations

import ast
import hashlib
import json
import queue
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from agentic_pipeline import cli, mcp_server
from agentic_pipeline.repo_graph import build_graph
from test_impact import _fixture_repo as _impact_fixture_repo  # a richer graph: contracts, unread lines

FIXTURE_RECORDS = {
    "docs/decisions/fixture-record.md": (
        "---\n"
        "key: fixture-record\n"
        "status: accepted\n"
        'decided_by: janne\n'
        "decided_at: 2026-09-25\n"
        'scope: "*"\n'
        "supersedes: none\n"
        "evidence: []\n"
        "---\n\n"
        "## Decision\n\nThe MCP surface ships read-only tools.\n\n"
        "## Why\nBecause navigation must not mutate the tree.\n\n"
        "## Rejected because\nNothing.\n\n"
        "## Revisit when\nNever.\n"
    ),
    "src/docs/decisions/src-record.md": (
        "---\n"
        "key: src-record\n"
        "status: proposed\n"
        "decided_by: janne\n"
        "decided_at: 2026-09-25\n"
        "scope: src\n"
        "supersedes: none\n"
        "evidence: []\n"
        "---\n\n"
        "## Decision\n\nA record that governs only src/.\n\n"
        "## Why\nBecause scope is per subtree.\n\n"
        "## Rejected because\nNothing.\n\n"
        "## Revisit when\nNever.\n"
    ),
}


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _fixture_repo(
    tmp_path: Path, *, dup_classes: int = 0, record_chars: int = 0, greet: bool = True
) -> Path:
    """A small git-tracked repo, optionally with N same-named classes or a
    single oversized decision record (both used as bound-overflow fixtures)."""

    repo = tmp_path / "fixture-repo"
    _write(
        repo / "src" / "app.py",
        "from .service import make_greeting\n\n"
        "def greet(name: str) -> str:\n"
        "    return make_greeting(name)\n\n"
        "def render() -> str:\n"
        "    return greet('Ada')\n"
        if greet
        else "def other(name: str) -> str:\n    return name\n",
    )
    _write(
        repo / "src" / "service.py",
        "def make_greeting(name: str) -> str:\n"
        "    return f'Hello {name}'\n",
    )
    _write(
        repo / "web" / "values.ts",
        "export function makeValue(): number {\n  return 1;\n}\n",
    )
    _write(repo / "src" / "README.md", "Service documentation.\n")
    for rel, text in FIXTURE_RECORDS.items():
        _write(repo / rel, text)
    if dup_classes:
        _write(
            repo / "src" / "dups.py",
            "".join(f"class Dup:\n    def run(self):\n        return {i}\n\n" for i in range(dup_classes)),
        )
    if record_chars:
        _write(
            repo / "docs" / "decisions" / "huge-record.md",
            "---\n"
            "key: huge-record\n"
            "status: accepted\n"
            "decided_by: janne\n"
            "decided_at: 2026-09-25\n"
            'scope: "*"\n'
            "supersedes: none\n"
            "evidence: []\n"
            "---\n\n"
            "## Decision\n\n" + "x" * record_chars + "\n",
        )
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Graph Test", "-c", "user.email=graph@example.invalid",
         "commit", "-q", "-m", "seed"],
        cwd=repo,
        check=True,
    )
    return repo


def _snapshot(tmp_path: Path, **kwargs) -> Path:
    """Build a snapshot: the MCP surface itself never builds one."""

    repo = _fixture_repo(tmp_path, **kwargs)
    build_graph(repo)
    return repo


def _cli_json(capsys, argv: list[str]):
    assert cli.main(argv) == 0
    return json.loads(capsys.readouterr().out)


def _tree(repo: Path) -> dict[str, str]:
    return {
        path.relative_to(repo).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(repo.rglob("*"))
        if path.is_file()
    }


class _StdioClient:
    """A plain JSON-RPC stdio client: no MCP library, just the wire."""

    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "agentic_pipeline.mcp_server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._next_id = 0

    def send(self, message: dict) -> None:
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None) -> dict:
        self._next_id += 1
        self.send({"jsonrpc": "2.0", "id": self._next_id, "method": method,
                   "params": params or {}})
        return self.recv()

    def call(self, name: str, arguments: dict) -> dict:
        return self.request("tools/call", {"name": name, "arguments": arguments})

    def recv(self, timeout: float = 60.0) -> dict:
        box: queue.Queue[str] = queue.Queue()
        threading.Thread(target=lambda: box.put(self.proc.stdout.readline()), daemon=True).start()
        line = box.get(timeout=timeout)
        assert line, "the server closed stdout without a reply"
        return json.loads(line)

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except (BrokenPipeError, ValueError):
            pass
        self.proc.wait(timeout=30)


@pytest.fixture
def client():
    client = _StdioClient()
    try:
        yield client
    finally:
        client.close()


def _controller_db(path):
    """A minimal controller database with feature `f` (the test_corrections_list tool reads it)."""
    import sqlite3
    from contextlib import closing
    from agentic_pipeline import test_correction
    if path.exists():
        return
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE features (feature_id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO features VALUES ('f')")
        conn.executescript(test_correction.SCHEMA)
        conn.commit()


def _synthetic_impact(count: int) -> dict:
    """An `impact_closure`-shaped result with `count` items per list."""
    edge = {"src": "a", "dst": "b", "type": "CALLS", "resolved": "syntactic",
            "confidence": 0.5, "pass_name": "calls", "verified": False}
    return {
        "seeds": ["seed.py"],
        "closure_files": [f"pkg/file_{i}.py" for i in range(count)],
        "frontend_owners": [],
        "shared_kernel": [],
        "contracts_crossed": [],
        "contracts_in_scope": [],
        "unread_client_lines": [
            {"file": f"web/{i}.ts", "line": i, "reason": "path", "text": "x" * 160}
            for i in range(count)
        ],
        "backend_slices": [],
        "edges_used": [dict(edge, src=f"s{i}") for i in range(count)],
        "isolated": False,
        "advisory": "advisory",
        "caveat": "caveat",
    }


def _synthetic_documentation(count: int) -> dict:
    return {
        "node": "n", "file": "f.py",
        "documents": [{"path": f"docs/{i}.md", "decision": "d" * 100} for i in range(count)],
        "decisions": [{"key": f"k{i}", "status": "accepted", "decision": "d" * 100} for i in range(count)],
        "caveat": "caveat",
    }


class TestToolSurface:
    def test_listing_is_the_contract_minus_the_write_tools(self):
        names = [tool["name"] for tool in mcp_server.TOOLS]

        assert names == [
            "graph_definition",
            "graph_references",
            "graph_imports",
            "graph_neighbors",
            "decisions_list",
            "decisions_get",
            "test_corrections_list",
            "graph_impact",
            "graph_orphans",
            "graph_cochange",
            "graph_documentation",
        ]
        assert "decisions_set" not in names
        assert not any("rename" in name for name in names)

    def test_every_tool_carries_a_description_an_agent_can_route_on(self):
        for tool in mcp_server.TOOLS:
            assert tool["description"] and tool["description"].strip() == tool["description"]
            assert tool["inputSchema"]["type"] == "object"

    def test_every_tool_requires_the_scope_parameter(self):
        for tool in mcp_server.TOOLS:
            schema = tool["inputSchema"]
            assert "repo" in schema["required"], tool["name"]
            assert "repo" in schema["properties"], tool["name"]

    def test_static_surface_has_no_write_primitive(self):
        source = Path(mcp_server.__file__).read_text(encoding="utf-8")
        forbidden: set[str] = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                forbidden.add(node.func.attr)
        assert not forbidden & {
            "write_text", "write_bytes", "mkdir", "touch", "unlink", "rename",
            "replace", "rmtree", "remove", "system", "run", "Popen", "check_call",
        }


class TestCliEquivalence:
    """Every tool's `results` IS what the equivalent `apipe` call prints."""

    def test_graph_definition_matches_the_cli(self, tmp_path, capsys):
        repo = _snapshot(tmp_path)

        envelope = mcp_server.call_tool(
            "graph_definition", {"repo": str(repo), "symbol": "greet"}
        )

        assert envelope["results"] == _cli_json(
            capsys, ["graph", "query", "definition", "greet", "--repo", str(repo)]
        )

    def test_graph_references_matches_the_cli(self, tmp_path, capsys):
        repo = _snapshot(tmp_path)

        envelope = mcp_server.call_tool(
            "graph_references", {"repo": str(repo), "symbol": "greet"}
        )

        assert envelope["results"] == _cli_json(
            capsys, ["graph", "query", "references", "greet", "--repo", str(repo)]
        )

    def test_graph_imports_matches_the_cli(self, tmp_path, capsys):
        repo = _snapshot(tmp_path)
        symbol = "python:fixture-repo/src/app.py"

        envelope = mcp_server.call_tool(
            "graph_imports", {"repo": str(repo), "symbol": symbol}
        )

        assert envelope["results"] == _cli_json(
            capsys, ["graph", "query", "imports", symbol, "--repo", str(repo)]
        )

    def test_graph_neighbors_matches_the_cli(self, tmp_path, capsys):
        repo = _snapshot(tmp_path)
        symbol = "python:fixture-repo/src/app.py#greet"

        envelope = mcp_server.call_tool(
            "graph_neighbors", {"repo": str(repo), "symbol": symbol}
        )

        assert envelope["results"] == _cli_json(
            capsys, ["graph", "query", "neighbors", symbol, "--repo", str(repo)]
        )

    def test_decisions_list_matches_the_cli_including_the_status_filter(self, tmp_path, capsys):
        repo = _snapshot(tmp_path)

        envelope = mcp_server.call_tool(
            "decisions_list", {"repo": str(repo), "status": "proposed"}
        )

        assert envelope["results"] == _cli_json(
            capsys,
            ["decisions", "list", "--repo", str(repo), "--json", "--status", "proposed"],
        )

    def test_decisions_list_matches_the_cli_including_the_scope_filter(self, tmp_path, capsys):
        repo = _snapshot(tmp_path)

        envelope = mcp_server.call_tool(
            "decisions_list", {"repo": str(repo), "scope": "web"}
        )

        assert envelope["results"] == _cli_json(
            capsys, ["decisions", "list", "--repo", str(repo), "--json", "--scope", "web"]
        )
        assert [row["key"] for row in envelope["results"]] == ["fixture-record"]

    def test_decisions_get_matches_the_cli(self, tmp_path, capsys):
        repo = _snapshot(tmp_path)

        envelope = mcp_server.call_tool(
            "decisions_get", {"repo": str(repo), "key": "fixture-record"}
        )

        assert envelope["results"] == [
            _cli_json(capsys, ["decisions", "get", "fixture-record", "--repo", str(repo), "--json"])
        ]

    def test_a_malformed_record_is_reported_not_silently_dropped(self, tmp_path, capsys):
        repo = _snapshot(tmp_path)
        _write(repo / "docs" / "decisions" / "broken.md", "---\nkey: broken\n---\n\n## Decision\nx\n")

        envelope = mcp_server.call_tool("decisions_list", {"repo": str(repo)})

        assert envelope["errors"]
        assert envelope["results"] == _cli_json(
            capsys, ["decisions", "list", "--repo", str(repo), "--json"]
        )

    def test_unknown_key_names_the_cli_recovery_command(self, tmp_path):
        repo = _snapshot(tmp_path)

        with pytest.raises(mcp_server.ToolError) as exc:
            mcp_server.call_tool("decisions_get", {"repo": str(repo), "key": "nope"})

        assert "unknown decision key: nope" in str(exc.value)
        assert "apipe decisions list" in str(exc.value)


class TestProvenance:
    def test_edges_carry_resolved_and_confidence(self, tmp_path):
        repo = _snapshot(tmp_path)

        envelope = mcp_server.call_tool(
            "graph_neighbors",
            {"repo": str(repo), "symbol": "python:fixture-repo/src/app.py#greet"},
        )

        assert envelope["results"]
        for edge in envelope["results"]:
            assert edge["resolved"] in {"semantic", "syntactic", "declared"}
            assert 0.0 <= edge["confidence"] <= 1.0

    def test_decision_tools_carry_the_caveat(self, tmp_path):
        repo = _snapshot(tmp_path)

        listing = mcp_server.call_tool("decisions_list", {"repo": str(repo)})
        record = mcp_server.call_tool(
            "decisions_get", {"repo": str(repo), "key": "fixture-record"}
        )

        assert "evidence, not proof" in listing["caveat"]
        assert "evidence, not proof" in record["caveat"]
        assert "apipe decisions get fixture-record" in record["caveat"]


class TestScope:
    def test_a_call_without_a_scope_is_rejected_not_defaulted(self, tmp_path):
        repo = _snapshot(tmp_path)

        with pytest.raises(mcp_server.ToolError) as exc:
            mcp_server.call_tool("graph_definition", {"symbol": "greet"})

        assert "repo" in str(exc.value)
        assert "current directory" in str(exc.value)
        assert repo.exists()

    def test_an_empty_scope_is_rejected(self):
        with pytest.raises(mcp_server.ToolError):
            mcp_server.call_tool("decisions_list", {"repo": "   "})

    def test_a_scope_that_is_not_a_checkout_is_rejected(self, tmp_path):
        with pytest.raises(mcp_server.ToolError) as exc:
            mcp_server.call_tool(
                "graph_definition", {"repo": str(tmp_path / "absent"), "symbol": "greet"}
            )

        assert "does not exist" in str(exc.value)

    def test_a_missing_snapshot_names_the_build_command_and_builds_nothing(self, tmp_path):
        repo = _fixture_repo(tmp_path)

        with pytest.raises(mcp_server.ToolError) as exc:
            mcp_server.call_tool("graph_definition", {"repo": str(repo), "symbol": "greet"})

        assert f"apipe graph build --repo {repo}" in str(exc.value)
        assert not (repo / ".apipe" / "graph").exists()

    def test_two_repos_never_read_each_others_snapshot(self, tmp_path):
        one = _snapshot(tmp_path / "one")
        two = _snapshot(tmp_path / "two", greet=False)

        first = mcp_server.call_tool("graph_definition", {"repo": str(one), "symbol": "greet"})
        second = mcp_server.call_tool("graph_definition", {"repo": str(two), "symbol": "greet"})

        assert first["repo"] == str(one)
        assert second["repo"] == str(two)
        assert [node["id"] for node in first["results"]] == [
            "python:fixture-repo/src/app.py#greet"
        ]
        assert second["results"] == []


class TestBounds:
    def test_under_the_row_limit_is_not_truncated(self, tmp_path):
        repo = _snapshot(tmp_path, dup_classes=mcp_server.MAX_ROWS - 3)

        envelope = mcp_server.call_tool("graph_definition", {"repo": str(repo), "symbol": "Dup"})

        assert envelope["rows_returned"] == mcp_server.MAX_ROWS - 3
        assert envelope["truncated"] is False
        assert envelope["omitted"] == {"rows": 0, "bytes": 0}

    def test_over_the_row_limit_is_marked_with_the_omitted_count(self, tmp_path):
        repo = _snapshot(tmp_path, dup_classes=mcp_server.MAX_ROWS + 5)

        envelope = mcp_server.call_tool("graph_definition", {"repo": str(repo), "symbol": "Dup"})

        assert envelope["rows_returned"] == mcp_server.MAX_ROWS
        assert envelope["truncated"] is True
        assert envelope["omitted"]["rows"] == 5
        assert envelope["bounds"] == {
            "max_rows": mcp_server.MAX_ROWS,
            "max_bytes": mcp_server.BOUNDS["graph_definition"]["max_bytes"],
        }
        assert len(envelope["results"]) == mcp_server.MAX_ROWS

    def test_at_the_byte_limit_is_not_truncated(self):
        row = {"a": "x" * 10}
        budget = len(json.dumps(row, sort_keys=True).encode("utf-8"))

        kept, omitted_bytes, cancelled = mcp_server.bound_rows(
            [row, row], max_rows=10, max_bytes=budget * 2
        )

        assert (kept, omitted_bytes, cancelled) == ([row, row], 0, False)

    def test_over_the_byte_limit_is_marked_with_the_omitted_bytes(self):
        row = {"a": "x" * 10}
        budget = len(json.dumps(row, sort_keys=True).encode("utf-8"))

        kept, omitted_bytes, cancelled = mcp_server.bound_rows(
            [row, row, row], max_rows=10, max_bytes=budget * 2
        )

        assert kept == [row, row]
        assert omitted_bytes == budget
        assert cancelled is False

    def test_utf8_bytes_not_characters_set_the_byte_budget(self):
        row = {"a": "é" * 10}
        raw = json.dumps(row, sort_keys=True, ensure_ascii=False).encode("utf-8")
        characters = len(json.dumps(row, sort_keys=True, ensure_ascii=False))
        assert len(raw) > characters

        kept, omitted_bytes, _ = mcp_server.bound_rows(
            [row, row], max_rows=10, max_bytes=len(raw)
        )

        assert kept == [row]
        assert omitted_bytes == len(raw)
        assert characters <= len(raw)  # a character budget would have kept both

    def test_an_oversized_record_is_cut_to_a_marked_excerpt(self, tmp_path):
        repo = _snapshot(tmp_path, record_chars=200_000)

        envelope = mcp_server.call_tool("decisions_get", {"repo": str(repo), "key": "huge-record"})

        limit = 16 * 1024
        assert envelope["bounds"]["max_bytes"] == limit
        assert len(mcp_server.render(envelope).encode("utf-8")) <= limit
        assert envelope["truncated"] is True
        assert envelope["omitted"]["bytes"] > 190_000
        row = envelope["results"][0]
        assert row["key"] == "huge-record" and row["status"] == "accepted"
        assert row["truncated"] is True and row["omitted_chars"]["decision"] > 190_000
        assert "body_chars" in row["hint"] and "max_bytes" in row["hint"]
        assert "[... truncated," in row["decision"]
        assert "apipe decisions get huge-record" in envelope["caveat"]

    def test_a_larger_max_bytes_returns_more_and_is_clamped_to_the_cap(self, tmp_path):
        repo = _snapshot(tmp_path, record_chars=200_000)
        args = {"repo": str(repo), "key": "huge-record", "body_chars": 10**6}

        more = mcp_server.call_tool("decisions_get", {**args, "max_bytes": 40_000})
        clamped = mcp_server.call_tool("decisions_get", {**args, "max_bytes": 10**7})

        assert more["bounds"]["max_bytes"] == 40_000
        assert len(mcp_server.render(more).encode("utf-8")) <= 40_000
        assert len(more["results"][0]["decision"]) > 1500
        assert clamped["bounds"]["max_bytes"] == mcp_server.MAX_BYTES
        assert len(mcp_server.render(clamped).encode("utf-8")) <= mcp_server.MAX_BYTES

    @pytest.mark.parametrize("bad", [0, 10, -5, "big", True, 1.5])
    def test_an_unusable_max_bytes_is_refused(self, tmp_path, bad):
        repo = _snapshot(tmp_path)

        with pytest.raises(mcp_server.ToolError, match="max_bytes"):
            mcp_server.call_tool("decisions_list", {"repo": str(repo), "max_bytes": bad})

    def test_errors_outside_the_rows_cannot_exceed_the_bound(self, tmp_path, monkeypatch):
        """The cause of the 113 KB answer: one `errors` entry per unreadable
        decision file, none of it counted against `max_bytes`."""
        repo = _snapshot(tmp_path)
        real = mcp_server.decision_records.load_decisions

        def noisy(root):
            records, errors = real(root)
            return records, list(errors) + [f"docs/x{i}.md: " + "e" * 220 for i in range(500)]

        monkeypatch.setattr(mcp_server.decision_records, "load_decisions", noisy)

        envelope = mcp_server.call_tool("decisions_get", {"repo": str(repo), "key": "fixture-record"})

        assert len(mcp_server.render(envelope).encode("utf-8")) <= 16 * 1024
        assert envelope["truncated"] is True
        assert envelope["errors_omitted"] > 0
        assert envelope["results"][0]["key"] == "fixture-record"

    def test_the_real_repos_decisions_stay_under_the_bound(self):
        repo = Path(__file__).resolve().parents[1]
        records, _ = mcp_server.decision_records.load_decisions(repo)
        assert records
        for key in (records[0].key, "deterministic-ci-waits"):
            if key == "deterministic-ci-waits" and not any(r.key == key for r in records):
                continue
            envelope = mcp_server.call_tool("decisions_get", {"repo": str(repo), "key": key})
            assert len(mcp_server.render(envelope).encode("utf-8")) <= 16 * 1024
        listing = mcp_server.call_tool("decisions_list", {"repo": str(repo)})
        assert len(mcp_server.render(listing).encode("utf-8")) <= 16 * 1024

    def test_decisions_list_is_bounded_by_default(self, tmp_path):
        repo = _snapshot(tmp_path, record_chars=200_000)

        envelope = mcp_server.call_tool("decisions_list", {"repo": str(repo)})

        assert len(mcp_server.render(envelope).encode("utf-8")) <= 16 * 1024
        assert envelope["truncated"] is True

    @pytest.mark.parametrize("tool", sorted(mcp_server.BOUNDS))
    def test_every_tool_response_passes_the_total_size_check(self, tool, tmp_path, monkeypatch):
        repo = _snapshot(tmp_path)
        budget = mcp_server.BOUNDS[tool]["max_bytes"]
        big = {"id": "n", "pad": "p" * 2000}
        monkeypatch.setattr(mcp_server, "query_graph", lambda *a, **k: [dict(big) for _ in range(150)])
        monkeypatch.setattr(mcp_server, "impact_closure", lambda *a, **k: _synthetic_impact(150))
        monkeypatch.setitem(
            mcp_server._SPECS, "decisions_list",
            (lambda a, c: ([dict(big) for _ in range(150)], False, ["e" * 300] * 500),
             *mcp_server._SPECS["decisions_list"][1:]),
        )
        _controller_db(repo / "ctl.db")
        args = {"repo": str(repo), "symbol": "greet", "key": "fixture-record", "feature": "f", "db": "ctl.db",
                "targets": ["src/app.py"]}
        if tool == "graph_documentation":
            # The CLI returns a dict here; the patched store answers with one too.
            monkeypatch.setattr(mcp_server, "query_graph", lambda *a, **k: _synthetic_documentation(150))

        envelope = mcp_server.call_tool(tool, args)

        assert len(mcp_server.render(envelope).encode("utf-8")) <= budget
        assert envelope["bounds"]["max_bytes"] == budget


class TestCancellation:
    def test_a_cancelled_call_stops_mid_traversal(self):
        rows = [{"i": index} for index in range(50)]
        calls = {"n": 0}

        def is_cancelled() -> bool:
            calls["n"] += 1
            return calls["n"] > 3

        kept, omitted_bytes, cancelled = mcp_server.bound_rows(
            rows, max_rows=100, max_bytes=10**6, is_cancelled=is_cancelled
        )

        assert cancelled is True
        assert [row["i"] for row in kept] == [0, 1, 2]
        assert omitted_bytes == sum(
            len(json.dumps(row, sort_keys=True).encode("utf-8")) for row in rows[3:]
        )

    def test_a_cancelled_tool_call_returns_no_further_rows(self, tmp_path):
        repo = _snapshot(tmp_path, dup_classes=20)
        calls = {"n": 0}

        def is_cancelled() -> bool:
            calls["n"] += 1
            return calls["n"] > 3

        envelope = mcp_server.call_tool(
            "graph_definition", {"repo": str(repo), "symbol": "Dup"}, is_cancelled=is_cancelled
        )

        assert envelope["cancelled"] is True
        assert envelope["truncated"] is True
        assert 0 <= envelope["rows_returned"] < 20
        assert envelope["omitted"]["rows"] == 20 - envelope["rows_returned"]
        assert len(envelope["results"]) == envelope["rows_returned"]

    def test_a_call_cancelled_before_it_starts_returns_no_rows(self, tmp_path):
        repo = _snapshot(tmp_path, dup_classes=20)

        envelope = mcp_server.call_tool(
            "graph_definition", {"repo": str(repo), "symbol": "Dup"}, is_cancelled=lambda: True
        )

        assert envelope["results"] == []
        assert envelope["cancelled"] is True
        assert envelope["truncated"] is True


class TestNoWriteSurface:
    def test_no_tool_changes_a_single_byte_of_the_repo(self, tmp_path, monkeypatch):
        repo = _snapshot(tmp_path)
        _controller_db(repo / "ctl.db")
        before = _tree(repo)

        def deny(*_args, **_kwargs):
            raise AssertionError("a tool attempted a filesystem write")

        for name in ("write_text", "write_bytes", "mkdir", "touch", "unlink", "rename", "rmdir"):
            monkeypatch.setattr(Path, name, deny)

        calls = [
            ("graph_definition", {"repo": str(repo), "symbol": "greet"}),
            ("graph_references", {"repo": str(repo), "symbol": "greet"}),
            ("graph_imports", {"repo": str(repo), "symbol": "python:fixture-repo/src/app.py"}),
            ("graph_neighbors", {"repo": str(repo), "symbol": "python:fixture-repo/src/app.py#greet"}),
            ("decisions_list", {"repo": str(repo)}),
            ("decisions_get", {"repo": str(repo), "key": "fixture-record"}),
            ("test_corrections_list", {"repo": str(repo), "feature": "f", "db": "ctl.db"}),
            ("graph_impact", {"repo": str(repo), "targets": ["src/app.py"]}),
            ("graph_orphans", {"repo": str(repo)}),
            ("graph_cochange", {"repo": str(repo)}),
            ("graph_documentation", {"repo": str(repo), "node": "src/app.py"}),
        ]
        for name, arguments in calls:
            assert mcp_server.call_tool(name, arguments)["rows_returned"] >= 0

        assert _tree(repo) == before


class TestStdioTransport:
    def test_handshake_tools_list_and_ping(self, client):
        hello = client.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "plain-client", "version": "0"},
            },
        )

        assert hello["result"]["serverInfo"]["name"] == mcp_server.SERVER_NAME
        assert hello["result"]["protocolVersion"] == "2025-06-18"
        assert hello["result"]["capabilities"] == {"tools": {"listChanged": False}}

        listing = client.request("tools/list")["result"]["tools"]
        assert [tool["name"] for tool in listing] == [tool["name"] for tool in mcp_server.TOOLS]
        assert listing == list(mcp_server.TOOLS)

        assert client.request("ping")["result"] == {}

    def test_every_tool_answers_over_the_wire(self, client, tmp_path):
        repo = _snapshot(tmp_path)
        arguments = {
            "graph_definition": {"repo": str(repo), "symbol": "greet"},
            "graph_references": {"repo": str(repo), "symbol": "greet"},
            "graph_imports": {"repo": str(repo), "symbol": "python:fixture-repo/src/app.py"},
            "graph_neighbors": {"repo": str(repo), "symbol": "python:fixture-repo/src/app.py#greet"},
            "decisions_list": {"repo": str(repo)},
            "decisions_get": {"repo": str(repo), "key": "fixture-record"},
            "test_corrections_list": {"repo": str(repo), "feature": "f", "db": "ctl.db"},
            "graph_impact": {"repo": str(repo), "targets": ["src/app.py"]},
            "graph_orphans": {"repo": str(repo)},
            "graph_cochange": {"repo": str(repo)},
            "graph_documentation": {"repo": str(repo), "node": "src/app.py"},
        }
        _controller_db(repo / "ctl.db")

        for tool in mcp_server.TOOLS:
            response = client.call(tool["name"], arguments[tool["name"]])
            assert response["result"]["isError"] is False, response
            envelope = json.loads(response["result"]["content"][0]["text"])
            assert envelope["tool"] == tool["name"]
            assert envelope["repo"] == str(repo)

    def test_a_tool_error_is_an_mcp_error_result_not_a_crash(self, client):
        response = client.call("graph_definition", {"symbol": "greet"})

        assert response["result"]["isError"] is True
        assert "repo" in response["result"]["content"][0]["text"]
        assert client.request("ping")["result"] == {}

    def test_notifications_get_no_reply_and_unknown_methods_error(self, client):
        client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        # A short name on purpose: the secrets gate's entropy rule treats a
        # 20+ char slash-y literal as opaque material (card t_72f14378's edge).
        client.send({"jsonrpc": "2.0", "method": "no/such-method"})

        # The ordering guarantee is the assertion: if either notification had
        # produced a reply, the ping below is not the next frame.
        assert client.request("ping")["result"] == {}

        unknown = client.request("tools/nope")["error"]
        assert unknown["code"] == -32601

    def test_cancellation_over_the_wire_is_accepted_and_a_pre_call_cancel_is_ignored(
        self, client, tmp_path
    ):
        repo = _snapshot(tmp_path, dup_classes=mcp_server.MAX_ROWS + 5)

        client.send({
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": 99, "reason": "before the call exists"},
        })
        complete = json.loads(
            client.call("graph_definition", {"repo": str(repo), "symbol": "Dup"})["result"]
            ["content"][0]["text"]
        )
        assert complete["cancelled"] is False
        assert complete["rows_returned"] == mcp_server.MAX_ROWS

        # In flight: the cancel races the row loop, so the contract asserted
        # here is the race-free half — one reply, and a cancelled reply must
        # say how much it dropped.
        client.send({"jsonrpc": "2.0", "id": 77, "method": "tools/call",
                     "params": {"name": "graph_definition",
                                "arguments": {"repo": str(repo), "symbol": "Dup"}}})
        client.send({"jsonrpc": "2.0", "method": "notifications/cancelled",
                     "params": {"requestId": 77, "reason": "user pressed stop"}})
        raced = json.loads(client.recv()["result"]["content"][0]["text"])

        assert raced["tool"] == "graph_definition"
        if raced["cancelled"]:
            assert raced["truncated"] is True
            assert raced["omitted"]["rows"] is None or raced["omitted"]["rows"] > 0
        else:
            assert raced["rows_returned"] == mcp_server.MAX_ROWS
        assert client.request("ping")["result"] == {}


class TestPackaging:
    def test_server_version_matches_the_package_and_the_script_is_declared(self):
        import tomllib

        pyproject = tomllib.loads(
            (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
        )

        assert pyproject["project"]["version"] == mcp_server.SERVER_VERSION
        assert pyproject["project"]["scripts"]["apipe-mcp"] == "agentic_pipeline.mcp_server:main"

    def test_readme_documents_every_tool_the_registration_and_the_versioning_rule(self):
        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")

        assert "mcp_servers" in readme
        assert "apipe-mcp" in readme
        for tool in mcp_server.TOOLS:
            assert tool["name"] in readme
        assert "additive" in readme
        assert mcp_server.SERVER_NAME in readme


_IMPACT_KEYS = {
    "seed": "seeds", "contract_crossed": "contracts_crossed",
    "unread_client_line": "unread_client_lines", "shared_kernel": "shared_kernel",
    "backend_slice": "backend_slices", "frontend_owner": "frontend_owners",
    "contract_in_scope": "contracts_in_scope", "closure_file": "closure_files",
    "edge_used": "edges_used",
}
_SCREEN = "web/src/screens/ShoppingScreen.tsx"
_QUERY_TOOLS = ["graph_impact", "graph_orphans", "graph_cochange", "graph_documentation"]
_QUERY_ARGS = [
    ("graph_impact", {"targets": ["src/app.py"]}),
    ("graph_orphans", {}),
    ("graph_cochange", {}),
    ("graph_documentation", {"node": "src/app.py"}),
]


def _impact_from_rows(envelope: dict) -> dict:
    """Rebuild the CLI's dict from the rows and the fields beside them."""
    result: dict = {key: [] for key in _IMPACT_KEYS.values()}
    for row in envelope["results"]:
        result[_IMPACT_KEYS[row["kind"]]].append(row["value"])
    result["isolated"] = envelope["isolated"]
    result["advisory"] = envelope["advisory"]
    result["caveat"] = envelope["caveat"]
    return result


def _documentation_from_rows(envelope: dict) -> dict:
    rows = envelope["results"]

    def strip(row: dict) -> dict:
        return {k: v for k, v in row.items() if k != "kind"}

    return {
        "node": envelope["node"], "file": envelope["file"],
        "documents": [strip(r) for r in rows if r["kind"] == "document"],
        "decisions": [strip(r) for r in rows if r["kind"] == "decision"],
        "caveat": envelope["caveat"],
    }


class TestGraphQueryTools:
    """graph_impact, graph_orphans, graph_cochange, graph_documentation."""

    # -- parity with the CLI ------------------------------------------------

    def test_graph_impact_rows_rebuild_the_cli_result(self, tmp_path, capsys):
        repo = _impact_fixture_repo(tmp_path)
        assert cli.main(["impact", _SCREEN, "--repo", str(repo)]) == 0
        cli_result = json.loads(capsys.readouterr().out)

        envelope = mcp_server.call_tool(
            "graph_impact", {"repo": str(repo), "targets": [_SCREEN], "max_bytes": mcp_server.MAX_BYTES}
        )

        assert envelope["truncated"] is False
        assert _impact_from_rows(envelope) == cli_result
        # the fixture really exercises the lists the rows carry
        assert cli_result["contracts_crossed"] and cli_result["unread_client_lines"]
        assert cli_result["edges_used"] and cli_result["backend_slices"]

    def test_graph_impact_rows_carry_kind_and_provenance_and_the_depth_bound(self, tmp_path):
        repo = _impact_fixture_repo(tmp_path)

        envelope = mcp_server.call_tool(
            "graph_impact", {"repo": str(repo), "targets": [_SCREEN], "max_bytes": mcp_server.MAX_BYTES}
        )

        assert envelope["bounds"]["max_depth"] == 1
        assert envelope["bounds"]["max_rows"] == mcp_server.MAX_ROWS
        assert "not proof of independence" in envelope["caveat"]
        for row in envelope["results"]:
            assert set(row) == {"kind", "provenance", "value"}
            assert row["kind"] in _IMPACT_KEYS
            assert "resolved" in row["provenance"] and "pass_name" in row["provenance"]
        kinds = {row["kind"] for row in envelope["results"]}
        assert {"contract_crossed", "unread_client_line", "closure_file", "edge_used"} <= kinds
        syntactic = [r for r in envelope["results"] if r["kind"] == "edge_used"
                     and r["provenance"]["resolved"] == "syntactic"]
        assert syntactic and all(r["provenance"]["verified"] is False for r in syntactic)

    @pytest.mark.parametrize("value", [None, "src/app.py"])
    def test_graph_cochange_matches_the_cli(self, tmp_path, capsys, value):
        repo = _snapshot(tmp_path)
        argv = ["graph", "query", "cochange"] + ([value] if value else []) + ["--repo", str(repo)]
        arguments = {"repo": str(repo)} | ({"path": value} if value else {})

        envelope = mcp_server.call_tool("graph_cochange", arguments)

        expected = _cli_json(capsys, argv)
        assert envelope["results"] == expected
        assert expected, "the fixture history must record at least one pair"
        assert "not proof" in envelope["caveat"]

    def test_graph_orphans_matches_the_cli_and_carries_the_caveat(self, tmp_path, capsys):
        repo = _snapshot(tmp_path)

        envelope = mcp_server.call_tool("graph_orphans", {"repo": str(repo)})

        expected = _cli_json(capsys, ["graph", "query", "orphans", "--repo", str(repo)])
        assert envelope["results"] == expected
        assert "not proof of dead code" in envelope["caveat"]

    def test_graph_documentation_rows_rebuild_the_cli_result(self, tmp_path, capsys):
        repo = _snapshot(tmp_path)
        node = "src/app.py"

        envelope = mcp_server.call_tool("graph_documentation", {"repo": str(repo), "node": node})

        expected = _cli_json(capsys, ["graph", "query", "documentation", node, "--repo", str(repo)])
        assert _documentation_from_rows(envelope) == expected
        assert expected["documents"] and expected["decisions"]
        assert {row["kind"] for row in envelope["results"]} == {"document", "decision"}

    def test_an_unknown_symbol_gives_the_cli_answer_not_a_traceback(self, tmp_path, capsys):
        repo = _snapshot(tmp_path)

        cochange = mcp_server.call_tool("graph_cochange", {"repo": str(repo), "path": "no/such.py"})
        docs = mcp_server.call_tool("graph_documentation", {"repo": str(repo), "node": "no/such.py"})

        assert cochange["results"] == _cli_json(
            capsys, ["graph", "query", "cochange", "no/such.py", "--repo", str(repo)])
        assert _documentation_from_rows(docs) == _cli_json(
            capsys, ["graph", "query", "documentation", "no/such.py", "--repo", str(repo)])
        assert docs["results"] == []

    # -- truncation ---------------------------------------------------------

    @pytest.mark.parametrize("tool", _QUERY_TOOLS)
    def test_output_over_max_bytes_is_cut_on_whole_rows_and_marked(self, tool, tmp_path, monkeypatch):
        repo = _snapshot(tmp_path)
        if tool == "graph_impact":
            monkeypatch.setattr(mcp_server, "impact_closure", lambda *a, **k: _synthetic_impact(60))
            full = mcp_server.impact_rows(_synthetic_impact(60))
        elif tool == "graph_documentation":
            monkeypatch.setattr(mcp_server, "query_graph", lambda *a, **k: _synthetic_documentation(60))
            full = mcp_server._documentation_rows(_synthetic_documentation(60))[0]
        else:
            full = [{"src": f"a{i}", "dst": f"b{i}", "count": i, "pad": "p" * 100} for i in range(120)]
            monkeypatch.setattr(mcp_server, "query_graph", lambda *a, **k: list(full))
        arguments = {"repo": str(repo), "targets": ["src/app.py"], "node": "n"}

        envelope = mcp_server.call_tool(tool, arguments | {"max_bytes": mcp_server.MIN_BYTES})

        assert len(mcp_server.render(envelope).encode("utf-8")) <= mcp_server.MIN_BYTES
        assert envelope["bounds"]["max_bytes"] == mcp_server.MIN_BYTES
        assert envelope["truncated"] is True
        assert 0 < envelope["rows_returned"] < len(full)
        assert envelope["omitted"]["rows"] == len(full) - envelope["rows_returned"]
        assert envelope["omitted"]["bytes"] > 0
        assert envelope["results"] == full[: envelope["rows_returned"]]  # whole rows, in order
        if tool == "graph_impact":
            assert envelope["isolated"] is False  # fields beside the rows survive a cut

    def test_the_default_is_16_kib_and_max_bytes_is_clamped_to_64_kib(self, tmp_path):
        repo = _snapshot(tmp_path)

        for tool, args in _QUERY_ARGS:
            default = mcp_server.call_tool(tool, {"repo": str(repo)} | args)
            raised = mcp_server.call_tool(tool, {"repo": str(repo), "max_bytes": 10**9} | args)
            assert default["bounds"]["max_bytes"] == 16 * 1024, tool
            assert raised["bounds"]["max_bytes"] == 64 * 1024, tool

    # -- refusals -----------------------------------------------------------

    @pytest.mark.parametrize("tool,args", _QUERY_ARGS)
    def test_no_snapshot_is_a_typed_refusal_and_builds_nothing(self, tool, args, tmp_path):
        repo = _fixture_repo(tmp_path)

        with pytest.raises(mcp_server.ToolError) as exc:
            mcp_server.call_tool(tool, {"repo": str(repo)} | args)

        assert f"apipe graph build --repo {repo}" in str(exc.value)
        assert not (repo / ".apipe" / "graph").exists()

    @pytest.mark.parametrize("tool,args", _QUERY_ARGS)
    def test_a_corrupt_store_is_a_typed_refusal(self, tool, args, tmp_path):
        from agentic_pipeline.repo_graph.service import active_graph_store_path

        repo = _snapshot(tmp_path)
        active_graph_store_path(repo).write_bytes(b"this is not a graph store" * 100)

        with pytest.raises(mcp_server.ToolError):
            mcp_server.call_tool(tool, {"repo": str(repo)} | args)

    def test_an_unknown_impact_target_is_a_typed_refusal(self, tmp_path):
        repo = _snapshot(tmp_path)

        with pytest.raises(mcp_server.ToolError) as exc:
            mcp_server.call_tool("graph_impact", {"repo": str(repo), "targets": ["no/such/file.py"]})

        assert "no snapshot match" in str(exc.value)

    @pytest.mark.parametrize("targets", [
        None, [], "src/app.py", [""], ["  "], [1], ["src/app.py", None], {"a": "b"}, [["src/app.py"]],
    ])
    def test_impact_targets_must_be_a_non_empty_list_of_strings(self, targets, tmp_path):
        repo = _snapshot(tmp_path)
        arguments = {"repo": str(repo)} | ({} if targets is None else {"targets": targets})

        with pytest.raises(mcp_server.ToolError) as exc:
            mcp_server.call_tool("graph_impact", arguments)

        assert "targets" in str(exc.value)

    @pytest.mark.parametrize("tool,name", [("graph_cochange", "path"), ("graph_documentation", "node")])
    def test_a_wrongly_typed_optional_argument_is_refused(self, tool, name, tmp_path):
        repo = _snapshot(tmp_path)

        with pytest.raises(mcp_server.ToolError) as exc:
            mcp_server.call_tool(tool, {"repo": str(repo), name: 7})

        assert name in str(exc.value)

    @pytest.mark.parametrize("tool", _QUERY_TOOLS)
    def test_every_query_tool_requires_the_scope_and_refuses_a_bad_max_bytes(self, tool, tmp_path):
        repo = _snapshot(tmp_path)

        with pytest.raises(mcp_server.ToolError):
            mcp_server.call_tool(tool, {"targets": ["src/app.py"]})
        with pytest.raises(mcp_server.ToolError):
            mcp_server.call_tool(tool, {"repo": str(repo), "targets": ["src/app.py"], "max_bytes": 5})

    def test_the_new_tools_are_registered_where_the_repo_tracks_surfaces(self):
        from agentic_pipeline import feature_surfaces

        ids = feature_surfaces.mcp_ids()

        assert {f"mcp:{tool}" for tool in _QUERY_TOOLS} <= ids
