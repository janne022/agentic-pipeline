"""cli — `hpipe` console script: check / ci-template / init.

Exit codes 0 pass / 1 violation / 2 config error (check); 0 otherwise.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hpipe")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="run the gate ladder")
    p_check.add_argument("--repo", default=".", type=Path)
    p_check.add_argument("--diff", type=Path, default=None,
                         help="diff file; default: resolved from the base branch")
    p_check.add_argument("--base", default=None,
                         help="base ref for the diff (default: resolved; no HEAD~1 fallback)")
    p_check.add_argument("--diff-source", default=None, dest="diff_source",
                         help="CI path: name the diff explicitly, e.g. "
                              "origin/main...HEAD or a path to a .patch file")
    p_check.add_argument("--pr-body", type=Path, default=None)
    p_check.add_argument("--all", action="store_true", dest="all_gates")
    p_check.add_argument("gates", nargs="*", help="run only these gates")

    p_ci = sub.add_parser("ci-template", help="generate .github/workflows/pipeline.yml")
    p_ci.add_argument("--repo", default=".", type=Path)

    p_init = sub.add_parser("init", help="propose a manifest, vendor the gates")
    p_init.add_argument("--repo", default=".", type=Path)

    p_graph = sub.add_parser("graph", help="build or query the local repository graph")
    graph_sub = p_graph.add_subparsers(dest="graph_command", required=True)
    p_graph_build = graph_sub.add_parser("build", help="build or refresh the graph")
    p_graph_build.add_argument("--repo", default=".", type=Path)
    p_graph_build.add_argument("--full", action="store_true", help="rebuild every file")
    p_graph_query = graph_sub.add_parser("query", help="query the latest snapshot")
    p_graph_query.add_argument("--repo", default=".", type=Path)
    p_graph_query.add_argument(
        "kind",
        choices=("definition", "references", "imports", "neighbors"),
    )
    p_graph_query.add_argument("value", nargs="?", default="")

    p_graph_view = graph_sub.add_parser(
        "view",
        help="project the graph into the agent-readable views",
    )
    p_graph_view.add_argument("--repo", default=".", type=Path)
    p_graph_view.add_argument(
        "--out",
        default=None,
        type=Path,
        help="write the projection to this file instead of stdout",
    )
    p_graph_view.add_argument(
        "--build",
        action="store_true",
        help="build the snapshot first if one does not exist",
    )
    # Scope. A whole-repository projection is large, so an agent that wants to
    # understand one service should be able to ask for that service's
    # neighbourhood instead of paying for the entire graph and discarding most
    # of it.
    scope = p_graph_view.add_argument_group(
        "scope (narrow the projection to part of the graph)"
    )
    scope.add_argument(
        "--service",
        default=None,
        help="only include nodes and edges inside this service",
    )
    scope.add_argument(
        "--file",
        default=None,
        help="only include this file and what it reaches",
    )
    scope.add_argument(
        "--symbol",
        default=None,
        help="only include this symbol and its direct callers and callees",
    )
    scope.add_argument(
        "--depth",
        type=int,
        default=None,
        help="traversal depth from a --file or --symbol seed (default 1)",
    )

    args = parser.parse_args(argv)
    repo: Path = args.repo.resolve()

    if args.command == "check":
        return _check(repo, args)
    if args.command == "ci-template":
        return _ci_template(repo)
    if args.command == "init":
        return _init(repo)
    return _graph(repo, args)


def _graph(repo: Path, args) -> int:
    import json

    from .graph_view import GraphViewError
    from .repo_graph import GraphError, build_graph, query_graph
    from .repo_graph.service import active_graph_store_path

    try:
        if args.graph_command == "build":
            report = build_graph(repo, incremental=not args.full)
            print(json.dumps({
                "backend": report.backend,
                "mode": report.mode,
                "snapshot": report.snapshot_id,
                "store": str(report.store_path),
                "files_indexed": report.files_indexed,
                "nodes_indexed": report.nodes_indexed,
                "edges_indexed": report.edges_indexed,
                "files_changed": list(report.files_changed),
                "files_removed": list(report.files_removed),
            }, sort_keys=True))
        elif args.graph_command == "view":
            _graph_view(repo, args)
        else:
            store = active_graph_store_path(repo)
            print(json.dumps(
                query_graph(store, args.kind, args.value),
                sort_keys=True,
            ))
    except (GraphError, GraphViewError, FileNotFoundError, OSError, ValueError) as exc:
        print(f"graph error: {exc}", file=sys.stderr)
        return 2
    return 0


def _graph_view(repo: Path, args) -> None:
    """Emit the agent-readable projection as JSON.

    The same command is both the way a human inspects the graph and the way the
    artifact is produced, so the view can never drift from a hand-copied
    fixture. ``--out`` writes the file the view reads; without it the JSON goes
    to stdout for an agent to consume directly.
    """
    import json

    from .graph_view import project_graph

    projection = project_graph(
        repo,
        build=args.build,
        service=args.service,
        file=args.file,
        symbol=args.symbol,
        depth=args.depth,
    )
    payload = json.dumps(projection, indent=2, sort_keys=True)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload + "\n", encoding="utf-8")
        print(
            f"wrote {args.out} "
            f"({projection['coverage']['files']} files, "
            f"{len(projection['contracts'])} contracts, "
            f"{projection['coverage']['degraded']} degraded)",
            file=sys.stderr,
        )
        return
    print(payload)


def _check(repo: Path, args) -> int:
    import json

    from .diffsource import (
        STATE_EMPTY,
        DiffCommandError,
        DiffResolutionError,
        read_diff,
    )
    from .runner import run_checks

    # Read the diff BEFORE any gate runs, and fail loudly if it cannot be
    # read. A gate ladder that scanned nothing must never look like one that
    # found nothing (card t_2f933f3c).
    try:
        receipt = read_diff(
            repo,
            diff_path=args.diff,
            base_flag=args.base,
            diff_source=args.diff_source,
        )
    except (DiffResolutionError, DiffCommandError) as exc:
        print(f"hpipe: {exc}", file=sys.stderr)
        command = getattr(exc, "command", None)
        if command:
            print(f"command: {command}", file=sys.stderr)
        rc = getattr(exc, "returncode", None)
        if rc is not None:
            print(f"exit: {rc}", file=sys.stderr)
        print("no gate ran: there is no diff to scan.", file=sys.stderr)
        _write_failed_diff_artifact(repo, exc)
        return 2

    for line in receipt.summary_lines():
        print(line)

    # EMPTY is a distinct state from PASS: the branch genuinely has no changes
    # against the base. That is a fact about the branch, not a clean scan, so
    # it is reported on its own and no diff-scanning gate is asked to pass it.
    if receipt.state == STATE_EMPTY:
        _write_empty_artifact(repo, receipt)
        print("no gate ran: there is nothing to scan (EMPTY is not a pass).")
        return 0

    pr_body = args.pr_body.read_text(encoding="utf-8") if args.pr_body else None
    code = run_checks(
        repo, diff=receipt.text, pr_body=pr_body, all_gates=args.all_gates,
        only=args.gates or None, diff_receipt=receipt,
    )
    artifact = json.loads(
        (repo / ".hermes" / "artifacts" / "last-check.json").read_text()
    )
    for gate in artifact["gates"]:
        print(f"{gate['status']}: {gate['name']}")
        for line in gate["violations"]:
            print(f"  {line}")
        for line in gate["warnings"]:
            print(f"  WARNING: {line}")
    return code


def _artifact_path(repo: Path):
    path = repo / ".hermes" / "artifacts" / "last-check.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _write_empty_artifact(repo: Path, receipt) -> None:
    """A receipt is written even when no gate ran, so the artifact never shows
    a green ladder that was never executed."""
    import json

    _artifact_path(repo).write_text(json.dumps(
        {"exit_code": 0, "gates": [], "stopped_early": False,
         "diff": receipt.to_dict()},
        indent=2, sort_keys=True,
    ))


def _write_failed_diff_artifact(repo: Path, exc) -> None:
    """The diff could not be obtained: record WHY, with no gate results. A
    reader must never find a gate-less artifact and assume a clean ladder."""
    import json

    receipt = getattr(exc, "receipt", None)
    payload = receipt.to_dict() if hasattr(receipt, "to_dict") else {
        "state": "ERROR", "source": "none", "base": None, "files": [],
        "added_lines": 0, "removed_lines": 0, "trail": [],
    }
    payload.update({
        "state": "ERROR",
        "error": str(exc),
        "command": getattr(exc, "command", None) or payload.get("command"),
        "returncode": getattr(exc, "returncode", None),
        "trail": list(getattr(exc, "trail", []) or payload.get("trail") or []),
    })
    _artifact_path(repo).write_text(json.dumps(
        {"exit_code": 2, "gates": [], "stopped_early": False, "diff": payload},
        indent=2, sort_keys=True,
    ))


def _ci_template(repo: Path) -> int:
    from .citemplate import generate_workflow
    from .manifest import ManifestError, load_validate

    try:
        manifest = load_validate(repo / ".hermes" / "pipeline.yaml")
    except ManifestError as e:
        for err in e.errors:
            print(f"config error: {err}", file=sys.stderr)
        return 2
    out = repo / ".github" / "workflows" / "pipeline.yml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(generate_workflow(manifest))
    print(f"wrote {out}")
    return 0


def _init(repo: Path) -> int:
    from .init import init_repo

    return init_repo(repo)
