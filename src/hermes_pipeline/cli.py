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
                         help="diff file; default: git diff vs base branch")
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


def _read_diff(repo: Path, diff_path: Path | None) -> str:
    if diff_path is not None:
        return diff_path.read_text(encoding="utf-8")
    base = _default_branch(repo)
    spec = f"origin/{base}...HEAD" if base else "HEAD~1...HEAD"
    proc = subprocess.run(
        f"git diff --unified=0 {spec}", shell=True, cwd=repo,
        capture_output=True, text=True,
    )
    return proc.stdout if proc.returncode == 0 else ""


def _default_branch(repo: Path) -> str | None:
    proc = subprocess.run(
        "git symbolic-ref --short refs/remotes/origin/HEAD",
        shell=True, cwd=repo, capture_output=True, text=True,
    )
    ref = proc.stdout.strip()
    return ref.split("/")[-1] if ref else None


def _check(repo: Path, args) -> int:
    import json

    from .runner import run_checks

    diff = _read_diff(repo, args.diff)
    pr_body = args.pr_body.read_text(encoding="utf-8") if args.pr_body else None
    code = run_checks(
        repo, diff=diff, pr_body=pr_body, all_gates=args.all_gates,
        only=args.gates or None,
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
