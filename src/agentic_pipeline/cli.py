"""cli — `apipe` console script: check / ci-template / init.

Exit codes 0 pass / 1 violation / 2 config error (check); 0 otherwise.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

def _findings_comment(args: argparse.Namespace) -> int:
    """Write the PR comment for a review. It posts nothing: the session posts it with `gh`."""
    from .review_findings import REPORT_MAX_BYTES, FindingsError, verdict_comment
    if not args.report_file or not args.head:
        print("apipe findings comment: needs --report-file <path|-> and --head <sha>", file=sys.stderr)
        return 2
    try:
        if args.report_file == "-":
            data = sys.stdin.buffer.read(REPORT_MAX_BYTES + 1)
        else:
            with open(args.report_file, "rb") as fh:
                data = fh.read(REPORT_MAX_BYTES + 1)
        text = verdict_comment(data, args.head)
        if args.out:
            args.out.write_bytes(text.encode("utf-8"))
        elif hasattr(sys.stdout, "buffer"):
            sys.stdout.buffer.write(text.encode("utf-8"))
        else:
            sys.stdout.write(text)
    except (FindingsError, OSError) as exc:
        print(f"apipe findings comment: {exc}", file=sys.stderr)
        return 2
    return 0


def _trace_cmd(args) -> int:
    import json
    from .traceability import TraceError, build_ledger, render_text
    try:
        ledger = build_ledger(args.db, args.feature)
    except TraceError as exc:
        print(f"apipe trace: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(ledger, sort_keys=True, indent=2) if args.as_json else render_text(ledger))
    if args.check and any(r["state"] != "verified" for r in ledger["requirements"]):
        return 1
    return 0

def _verification_seconds(raw: str) -> int:
    """``apipe run --verification-timeout``: a positive whole number of seconds with an upper bound (#841)."""
    from .belt import MAX_VERIFICATION_TIMEOUT

    if not (raw.isascii() and raw.isdigit() and len(raw) <= 9 and 0 < int(raw) <= MAX_VERIFICATION_TIMEOUT):
        raise argparse.ArgumentTypeError(
            f"{raw!r} is not a whole number of seconds from 1 to {MAX_VERIFICATION_TIMEOUT}")
    return int(raw)


def main(argv: list[str] | None = None) -> int:
    # The console script calls main() with no argv; read the real command
    # line before anything else looks at it.
    if argv is None:
        argv = sys.argv[1:]

    # `refactor` owns its own flag surface end to end, so its arguments never
    # pass through the top-level parser's option table.
    if argv and argv[0] == "refactor":
        from .refactor_rename import rename_main

        rest = list(argv[1:])
        return rename_main(rest[1:] if rest and rest[0] == "rename" else rest)

    if argv and argv[0] == "gate":
        # Same code path as the vendored `.apipe/pipeline/run_gate.py`.
        from .gate_entry import gate_cli_main

        return gate_cli_main(list(argv[1:]))

    if argv and argv[0] == "controller":
        from .controller import controller_cli_main

        return controller_cli_main(list(argv[1:]))

    if argv and argv[0] == "run-trace":
        from .run_trace import run_trace_main

        return run_trace_main(list(argv[1:]))

    if argv and argv[0] == "analytics":
        from .analytics.command import analytics_main

        return analytics_main(list(argv[1:]))

    if argv and argv[0] == "board":
        from .local_board import main as board_main

        return board_main(list(argv[1:]))

    if argv and argv[0] == "capabilities":
        from .capabilities import main as capabilities_main

        return capabilities_main(list(argv[1:]))

    if argv and argv[0] == "worktrees":
        from .worktrees import worktrees_main

        return worktrees_main(list(argv[1:]))

    if argv and argv[0] == "handoff":
        from .handoff import handoff_main

        return handoff_main(list(argv[1:]))

    if argv and argv[0] == "ticket":
        from .tickets import ticket_main

        return ticket_main(list(argv[1:]))

    if argv and argv[0] == "labels":
        from .labels import labels_main

        return labels_main(list(argv[1:]))

    if argv and argv[0] == "agent":
        from .agent_render import agent_cli_main

        return agent_cli_main(list(argv[1:]))

    if argv and argv[0] == "ext":
        from .extensions import ext_cli_main

        return ext_cli_main(list(argv[1:]))

    if argv and argv[0] == "flow":
        from .extensions import flow_cli_main

        return flow_cli_main(list(argv[1:]))

    if argv and argv[0] == "install":
        from .install_claude import install_cli_main

        return install_cli_main(list(argv[1:]))

    if argv and argv[0] == "update":
        from .station_update import update_main

        return update_main(list(argv[1:]))

    if argv and argv[0] == "opencode":
        from .opencode_adapter import opencode_cli_main

        return opencode_cli_main(list(argv[1:]))

    return _dispatch(build_parser().parse_args(argv))


def build_parser() -> argparse.ArgumentParser:
    """The ``apipe`` parser for the commands that do not parse their own arguments."""
    parser = argparse.ArgumentParser(prog="apipe")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("board", help="start the experimental local controller board")
    sub.add_parser("harnesses", help="report installed agent harness versions")
    sub.add_parser("worktrees", help="list git worktrees, classify, prune merged ones")
    sub.add_parser("handoff", help="print a bounded next-session brief (PRs, issues, worktrees, refusals)")
    sub.add_parser("ticket", help="durable task tickets: new, brief, check-report, list (docs/tickets.md)")
    sub.add_parser("labels", help="manage issue/PR labels: list, check, sync, suggest, apply")
    sub.add_parser("capabilities", help="report per-harness capabilities from the lifecycle contract table")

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
    p_init.add_argument("--gate-source", choices=("vendored", "release"), default=None,
                        dest="gate_source",
                        help="vendored (default): copy the gate code into .apipe/pipeline/; "
                             "release: pin a released wheel (needs --version and --sha256)")
    p_init.add_argument("--force", action="store_true",
                        help="replace the PR template and the proposals even when "
                             "the repository changed them")
    p_init.add_argument("--json", action="store_true", dest="as_json",
                        help="print detected facts and open settings as JSON; writes nothing")
    p_init.add_argument("--version", default=None, help="release version to pin, e.g. 1.2.3")
    p_init.add_argument("--sha256", default=None, help="sha256 of the pinned wheel")
    p_init.add_argument("--url", default=None,
                        help="https URL of the wheel (default: the GitHub release asset)")
    # `apipe gate <name>...` is dispatched above; listed here for --help only.
    sub.add_parser("gate", help="run generic gates as the vendored runner would: "
                                "apipe gate <name> [<name> ...]")

    p_docs = sub.add_parser("docs", help="generated per-service agent docs")
    docs_sub = p_docs.add_subparsers(dest="docs_command", required=True)
    p_docs_agents = docs_sub.add_parser(
        "agents", help="generate AGENTS.md per service"
    )
    p_docs_agents.add_argument("--repo", default=".", type=Path)
    docs_mode = p_docs_agents.add_mutually_exclusive_group()
    docs_mode.add_argument("--check", action="store_true",
                           help="exit 1 if generated files are stale (default)")
    docs_mode.add_argument("--write", action="store_true",
                           help="write the generated files")

    p_conv = sub.add_parser(
        "conventions",
        help="report declared toolchain defaults vs detected artifacts (advisory)",
    )
    p_conv.add_argument("--repo", default=".", type=Path)

    # Advisory only (card t_58efce76): reads and prints counts, never a gate and
    # never an entry in the ladder, so it cannot change `apipe check`'s verdict.
    p_ux = sub.add_parser(
        "ux-report",
        help="advisory flow-cost and clutter counts (NOT a gate)",
    )
    p_ux.add_argument("--repo", default=".", type=Path)
    p_ux.add_argument("--journeys-dir", default=None, type=Path,
                      help="override frontend.journeys_dir (relative to --repo)")
    p_ux.add_argument("--json", action="store_true", dest="as_json")

    p_graph = sub.add_parser("graph", help="build or query the local repository graph")
    graph_sub = p_graph.add_subparsers(dest="graph_command", required=True)
    p_graph_build = graph_sub.add_parser("build", help="build or refresh the graph")
    p_graph_build.add_argument("--repo", default=".", type=Path)
    p_graph_build.add_argument("--full", action="store_true", help="rebuild every file")
    p_graph_query = graph_sub.add_parser("query", help="query the latest snapshot")
    p_graph_query.add_argument("--repo", default=".", type=Path)
    p_graph_query.add_argument(
        "kind",
        choices=(
            "definition",
            "references",
            "imports",
            "neighbors",
            "cochange",
            "orphans",
            "documentation",
            "decision",
            "feature-map",
            "tests",
            "untested",
        ),
    )
    p_graph_query.add_argument("value", nargs="?", default="")

    # A group of its own, not an `init` subcommand: `init` scaffolds a repository
    # once; this regenerates a file from the manifest whenever the contracts change.
    p_arch = sub.add_parser("architecture", help="architecture contracts of the manifest")
    arch_sub = p_arch.add_subparsers(dest="architecture_command", required=True)
    p_arch_export = arch_sub.add_parser(
        "export", help="emit the contracts as import-linter or dependency-cruiser config"
    )
    p_arch_export.add_argument("--tool", default=None,
                               choices=("import-linter", "dependency-cruiser"),
                               help="default: by the language of the contracts' files")
    p_arch_export.add_argument("--output", type=Path, default=None,
                               help="write here instead of stdout; a file apipe did not "
                                    "generate, or an edited one, is kept")
    p_arch_export.add_argument("--force", action="store_true",
                               help="overwrite a generated --output file that was edited")
    p_arch_export.add_argument("--repo", default=".", type=Path)

    p_advise = sub.add_parser(
        "advise", help="read-only evidence bundle for a migration or architecture decision"
    )
    p_advise.add_argument(
        "--signal", required=True, choices=("typescript", "architecture"),
        help="which decision to gather evidence for",
    )
    p_advise.add_argument("--repo", default=".", type=Path)
    p_advise.add_argument("--json", action="store_true", help="emit the JSON contract")
    p_advise.add_argument(
        "--refresh", action="store_true",
        help="allow registry lookups for the typescript signal (offline by default)",
    )
    p_probe = sub.add_parser(
        "probe", help="report facts and decisions about a scope before work starts"
    )
    probe_sub = p_probe.add_subparsers(dest="probe_command", required=True)
    p_probe_facts = probe_sub.add_parser(
        "facts", help="scan a scope and report the facts the user must decide"
    )
    p_probe_facts.add_argument("--repo", default=".", type=Path)
    p_probe_facts.add_argument("--scope", required=True,
                               help="path prefix the probe is asked about")
    p_probe_facts.add_argument("--json", action="store_true", dest="as_json")
    # `probe decision` is deliberately NOT registered here. It reads the
    # record format owned by card t_f0d0f40b (PR #16, still in review);
    # advertising the subcommand before that format exists would send a
    # worker to a command that cannot parse a single file.

    p_md = sub.add_parser("merge-decision",
                          help="D-M1 verdict: mergeable / not yet / blocked")
    p_md.add_argument("--repo", required=True, help="owner/name on GitHub")
    p_md.add_argument("--pr", type=int, required=True)
    p_md.add_argument("--repo-path", type=Path, default=Path("."),
                      help="local checkout for the ladder (D-M1 d)")
    p_md.add_argument("--base", default="origin/main")
    _add_review_source(p_md)

    p_civ = sub.add_parser("ci-verdict", help="read current-head required CI evidence")
    p_civ.add_argument("--repo", required=True)
    p_civ.add_argument("--pr", type=int, required=True)

    p_ciw = sub.add_parser("ci-wait", help="begin or tick an opt-in native CI wait")
    ciw_sub = p_ciw.add_subparsers(dest="ciw_operation", required=True)
    p_ciw_begin = ciw_sub.add_parser("begin")
    p_ciw_begin.add_argument("--task", required=True)
    p_ciw_begin.add_argument("--pr-url", required=True)
    p_ciw_begin.add_argument("--reviewer", required=True)
    p_ciw_begin.add_argument("--delay", type=int, default=300)
    p_ciw_tick = ciw_sub.add_parser("tick")
    p_ciw_tick.add_argument("--limit", type=int, default=20)
    p_ciw_observe = ciw_sub.add_parser(
        "observe", help="read-only current-head CI receipt for one PR")
    p_ciw_observe.add_argument("repo", help="owner/name on GitHub")
    p_ciw_observe.add_argument("number", type=int, help="pull request number")

    p_dec = sub.add_parser(
        "decisions", help="read, write and check decision records"
    )
    dec_sub = p_dec.add_subparsers(dest="decisions_command", required=True)

    p_dec_list = dec_sub.add_parser("list", help="list decision records")
    p_dec_list.add_argument("--repo", default=".", type=Path)
    p_dec_list.add_argument("--status", choices=("proposed", "accepted",
                                                 "rejected", "superseded"))
    p_dec_list.add_argument("--scope", help="only records governing this path prefix")
    p_dec_list.add_argument("--json", action="store_true")

    p_dec_get = dec_sub.add_parser("get", help="print one record, body included")
    p_dec_get.add_argument("key")
    p_dec_get.add_argument("--repo", default=".", type=Path)
    p_dec_get.add_argument("--json", action="store_true")

    p_dec_set = dec_sub.add_parser("set", help="write a record beside its feature")
    p_dec_set.add_argument("key")
    p_dec_set.add_argument("--repo", default=".", type=Path)
    p_dec_set.add_argument("--status", required=True,
                           choices=("proposed", "accepted", "rejected"))
    p_dec_set.add_argument("--scope", required=True)
    p_dec_set.add_argument("--decided-by", required=True, dest="decided_by")
    p_dec_set.add_argument("--decision", required=True)
    p_dec_set.add_argument("--why", default="")
    p_dec_set.add_argument("--rejected-because", default="",
                           dest="rejected_because")
    p_dec_set.add_argument("--revisit-when", default="", dest="revisit_when")
    p_dec_set.add_argument("--supersedes", default=None)
    p_dec_set.add_argument("--evidence", action="append", default=None)
    p_dec_set.add_argument("--enforced-by", action="append", default=None, dest="enforced_by",
                           help="what enforces the decision, e.g. test:tests/t.py::test_x or "
                                "none:#123 (required for an accepted record; repeatable)")
    p_dec_set.add_argument("--decided-at", default=None, dest="decided_at",
                           help="ISO date; defaults to today")

    p_dec_index = dec_sub.add_parser("index", help="regenerate .apipe/decisions.json")
    p_dec_index.add_argument("--repo", default=".", type=Path)
    p_dec_index.add_argument("--write", action="store_true",
                             help="write the index; without it, report drift only")
    p_dec_index.add_argument("--json", action="store_true")

    p_dec_check = dec_sub.add_parser(
        "check", help="CI: index matches the files and every record is parseable"
    )
    p_dec_check.add_argument("--repo", default=".", type=Path)
    p_dec_check.add_argument("--json", action="store_true")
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
        help=(
            "traversal depth from a --file or --symbol seed (default 1). "
            "depth 0 is the seed alone; from a --file seed the first step is "
            "the file's own symbols, so 0 and 1 coincide"
        ),
    )

    p_deps = sub.add_parser(
        "deps", help="dependency decision evidence (.apipe/deps/)"
    )
    deps_sub = p_deps.add_subparsers(dest="deps_command", required=True)
    p_deps_scan = deps_sub.add_parser(
        "scan",
        help="verify decision records offline; --refresh re-queries sources",
    )
    p_deps_scan.add_argument("--repo", default=".", type=Path)
    p_deps_scan.add_argument(
        "--refresh", action="store_true",
        help="the ONLY network path: re-query popularity and advisories, "
             "rewrite .apipe/deps/*.json",
    )

    p_me = sub.add_parser("merge-exec",
                          help="execute the merge a mergeable verdict allows")
    p_me.add_argument("--repo", type=str, required=True)
    p_me.add_argument("--pr", type=int, required=True)
    p_me.add_argument("--repo-path", type=Path, default=Path("."))
    p_me.add_argument("--base", default="origin/main")
    _add_review_source(p_me)
    p_me.add_argument("--confirm", action="store_true",
                      help="actually run; without it, print the verdict only")
    p_me.add_argument(
        "--workflows-change-approved", action="store_true",  # g0:allow:secrets t_690fe63b
        dest="workflows_change_approved",  # g0:allow:secrets t_690fe63b
        help="D-M2: record @user's out-of-band approval for a diff that "
             "touches .github/workflows/** or the manifest gates: block",
    )

    p_impact = sub.add_parser(
        "impact",
        help="bounded blast-radius closure of a change (advisory review surface)",
    )
    p_impact.add_argument("--repo", default=".", type=Path)
    p_impact.add_argument("targets", nargs="+",
                          help="changed file paths or symbol ids/names")

    p_trace = sub.add_parser(
        "trace",
        help="read-only requirement-to-evidence ledger for a controller feature",
    )
    p_trace.add_argument("feature")
    p_trace.add_argument("--db", type=Path, default=Path(".apipe/artifacts/pipeline-v2/controller.db"),
                         help="controller database (opened read-only)")
    p_trace.add_argument("--json", action="store_true", dest="as_json")
    p_trace.add_argument("--check", action="store_true",
                         help="exit 1 when any requirement is not verified")

    p_run = sub.add_parser("run", help="drive one feature from intake to a merge decision, or to a verified merge (the belt)")
    p_run.add_argument("--feature", required=True)
    p_run.add_argument("--harness", default="claude")
    p_run.add_argument("--db", type=Path, default=Path(".apipe/artifacts/pipeline-v2/controller.db"))
    p_run.add_argument("--project", type=Path, default=None,
                       help="worktree to run in; default: the feature's recorded worktree "
                            "(a different directory is refused)")
    p_run.add_argument("--worker-wait-hours", type=float, default=4.0,
                       help="how long this run waits for a running worker before it exits waiting (default: 4). "
                            "Leaving earlier leaves the worker's worktree hold in place: only this process can "
                            "release it (#168)")
    p_run.add_argument("--ci-wait-hours", type=float, default=4.0,
                       help="how long this run waits for pending CI before it exits waiting (default: 4)")
    p_run.add_argument("--verification-timeout", type=_verification_seconds, default=None, metavar="SECONDS",
                       help="time limit of one verification run, a whole number of seconds up to 86400 "
                            "(default: 300)")
    p_run.add_argument("--json", action="store_true", dest="as_json")
    p_run.add_argument("--no-merge", action="store_true",
                       help="end with the merge decision although release.auto_merge is on")

    p_find = sub.add_parser(
        "findings",
        help="pattern report over qa-judge review findings, and the PR comment for one review",
    )
    p_find.add_argument("action", choices=["report", "comment"])
    p_find.add_argument("--report-file", help="comment: the reviewer's final message ('-' for stdin)")
    p_find.add_argument("--head", help="comment: the pull request's full head SHA")
    p_find.add_argument("--out", type=Path, help="comment: write the comment here instead of printing it")
    p_find.add_argument("--data", type=Path, default=Path("data/review-findings"))  # g0:allow:secrets #265 repo path, not a credential
    p_find.add_argument("--json", action="store_true", dest="as_json")
    p_find.add_argument("--from-controller", action="store_true",
                        help="aggregate structured defects stored in a controller database (needs --db)")
    p_find.add_argument("--db", type=Path, default=None, help="controller SQLite database for --from-controller")

    p_spec = sub.add_parser("spec", help="advice on writing checkable requirements")
    spec_sub = p_spec.add_subparsers(dest="spec_operation", required=True)
    p_lint = spec_sub.add_parser("lint", help="advisory findings for a planned contract (never blocks)")
    p_lint.add_argument("contract", type=Path)
    p_lint.add_argument("--json", action="store_true", dest="as_json")
    p_lint.add_argument("--repo", type=Path, default=None,
                        help="also advise on milestone cases no test under this repo is tagged with")

    p_feat =sub.add_parser("features", help="the feature registry")
    feat_sub = p_feat.add_subparsers(dest="features_operation", required=True)
    p_feat_readme = feat_sub.add_parser(
        "readme", help="check or rewrite the generated feature list in README.md"
    )
    p_feat_mode = p_feat_readme.add_mutually_exclusive_group()
    p_feat_mode.add_argument("--check", action="store_true", help="fail if README.md is stale (default)")
    p_feat_mode.add_argument("--write", action="store_true", help="rewrite the block in README.md")
    p_feat_readme.add_argument("--repo", type=Path, default=Path("."))

    p_report =sub.add_parser("report", help="reports over recorded activity")
    report_sub = p_report.add_subparsers(dest="report_operation", required=True)
    p_deleg = report_sub.add_parser(
        "delegation", help="which agent made how many tool calls and edits per session")
    p_deleg.add_argument("--repo", default=".", type=Path)
    p_deleg_pick = p_deleg.add_mutually_exclusive_group()
    p_deleg_pick.add_argument("--session", default=None, help="session id (default: most recent)")
    p_deleg_pick.add_argument("--all", action="store_true", dest="all_sessions",
                              help="combine every recorded session")
    p_guard = report_sub.add_parser(
        "guard", help="top guard refusals per rule (from the activity ledger)")
    p_guard.add_argument("--repo", default=".", type=Path)
    p_guard.add_argument("--session", default=None, help="session id (default: all sessions)")
    p_tools = report_sub.add_parser(
        "tools", help="shell-search and polling Bash calls per session (from the activity ledger)")
    p_tools.add_argument("--repo", default=".", type=Path)
    p_tools_pick = p_tools.add_mutually_exclusive_group()
    p_tools_pick.add_argument("--session", default=None, help="session id (default: most recent)")
    p_tools_pick.add_argument("--all", action="store_true", dest="all_sessions",
                              help="one row per recorded session")
    p_usage = report_sub.add_parser(
        "usage", help="calls per pipeline tool and role, and tools never called (activity ledger)")
    p_usage.add_argument("--since", default=None, help="only calls on or after YYYY-MM-DD (UTC)")
    p_usage.add_argument("--repo", default=".", type=Path)
    p_usage.add_argument("--json", action="store_true", dest="as_json")
    p_tour_rep = report_sub.add_parser(
        "tournaments", help="how often a prototype tournament changed the decision")
    p_tour_rep.add_argument("--since", default=None, help="only runs on or after YYYY-MM-DD")
    p_tour_rep.add_argument("--repo", default=".", type=Path)
    p_tour_rep.add_argument("--json", action="store_true", dest="as_json")

    p_tour = sub.add_parser("tournament", help="prototype tournament log")
    tour_sub = p_tour.add_subparsers(dest="tournament_operation", required=True)
    p_tour_log = tour_sub.add_parser("log", help="append one tournament record")
    p_tour_log.add_argument("--ticket", required=True)
    p_tour_log.add_argument("--issue", type=int, default=None)
    p_tour_log.add_argument("--options", required=True, help="A,B[,C]")
    p_tour_log.add_argument("--prior", required=True)
    p_tour_log.add_argument("--judge", required=True, help="one of the options, or NONE")
    p_tour_log.add_argument("--owner", required=True)
    p_tour_log.add_argument("--note", default=None)
    p_tour_log.add_argument("--repo", default=".", type=Path)

    p_routing = sub.add_parser("routing", help="read the effective model routing policy")
    routing_sub = p_routing.add_subparsers(dest="routing_operation", required=True)
    p_routing_show = routing_sub.add_parser("show", help="show stage/role -> model resolutions (read-only)")
    p_routing_show.add_argument("--repo", default=".", type=Path)
    p_routing_show.add_argument("--harness", default=None)
    p_routing_show.add_argument("--stage", default=None)
    p_routing_show.add_argument("--role", default=None)
    p_routing_show.add_argument("--json", action="store_true", dest="as_json")

    sub.add_parser(
        "controller",
        help="Pipeline 2.0 durable workflow controller, leases and recovery",
    )

    return parser


def _dispatch(args: argparse.Namespace) -> int:
    if args.command == "routing":
        from .routing_cli import show_main
        return show_main(args.repo, args.harness, args.stage, args.role, args.as_json)

    if args.command == "harnesses":
        from .harness_inventory import main as inventory_main

        inventory_main()
        return 0
    if args.command == "merge-decision":
        return _merge_decision_cmd(args)
    if args.command == "merge-exec":
        return _merge_exec_cmd(args)
    if args.command == "ci-verdict":
        from .ci_verdict import verdict
        import json
        print(json.dumps(verdict(args.repo, args.pr), sort_keys=True))
        return 0
    if args.command == "ci-wait":
        from . import ci_wait
        import json
        if args.ciw_operation == "observe":
            # Read-only: the native gate consumes this receipt before review.
            return ci_wait.main(["observe", args.repo, str(args.number)])
        result = (ci_wait.begin(args.task, args.pr_url, args.reviewer, delay=args.delay)
                  if args.ciw_operation == "begin" else ci_wait.tick(limit=args.limit))
        print(json.dumps(result, sort_keys=True))
        return 0
    if args.command == "run":
        from .belt import run_cli
        return run_cli(args)
    if args.command == "probe":
        return _probe(args)
    if args.command == "trace":
        return _trace_cmd(args)
    if args.command == "findings":
        if args.action == "comment":
            return _findings_comment(args)
        from .review_findings import FindingsError, report_from_controller, report_main
        if args.from_controller:
            if args.db is None:
                print("apipe findings: --from-controller needs --db <path>", file=sys.stderr)
                return 2
            try:
                return report_from_controller(args.db, args.as_json)
            except FindingsError as exc:
                print(f"apipe findings: {exc}", file=sys.stderr)
                return 2
        return report_main(args.data, args.as_json)

    if args.command == "features":
        from .features_doc import readme_main
        return readme_main(args.repo.resolve(), args.write)

    if args.command == "spec":
        from .spec_lint import run as lint_run
        code, text = lint_run(args.contract, args.as_json, args.repo)
        print(text, file=sys.stderr if code else sys.stdout)
        return code

    if args.command == "tournament":
        from . import tournaments
        import json
        try:
            rec = tournaments.log_tournament(
                args.repo.resolve(), ticket=args.ticket, issue=args.issue,
                options=args.options.split(","), prior=args.prior,
                judge=args.judge, owner=args.owner, note=args.note)
        except ValueError as exc:
            print(f"apipe tournament: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(rec, sort_keys=True))
        return 0

    if args.command == "report" and args.report_operation == "tournaments":
        from . import tournaments
        import json
        from datetime import date
        try:
            since = date.fromisoformat(args.since) if args.since else None
        except ValueError:
            print("apipe report tournaments: --since must be YYYY-MM-DD", file=sys.stderr)
            return 2
        summary = tournaments.summarise(args.repo.resolve(), since)
        print(json.dumps(summary, sort_keys=True) if args.as_json
              else tournaments.format_summary(summary))
        return 0

    if args.command == "report" and args.report_operation == "usage":
        from .usage_report import usage_report_main

        return usage_report_main(args.repo.resolve(), args.since, args.as_json)

    if args.command == "report":
        from .activity_ledger import guard_report_main, report_main, tools_report_main

        if args.report_operation == "tools":
            return tools_report_main(args.repo.resolve(), args.session, args.all_sessions)
        if args.report_operation == "guard":
            return guard_report_main(args.repo.resolve(), args.session)
        return report_main(args.repo.resolve(), args.session, args.all_sessions)

    repo: Path = args.repo.resolve()
    if args.command == "check":
        return _check(args.repo.resolve(), args)
    if args.command == "ci-template":
        return _ci_template(args.repo.resolve())
    if args.command == "decisions":
        return _decisions(args)
    if args.command == "init":
        return _init(repo, args)
    if args.command == "docs":
        return _docs_agents(repo, args)
    if args.command == "conventions":
        return _conventions(repo)
    if args.command == "deps":
        return _deps_scan(repo, args)
    if args.command == "architecture":
        return _architecture_export(repo, args)
    if args.command == "advise":
        return _advise(repo, args)
    if args.command == "impact":
        return _impact(repo, args)
    if args.command == "ux-report":
        return _ux_report(repo, args)
    return _graph(repo, args)

def _docs_agents(repo: Path, args) -> int:
    """`apipe docs agents [--check|--write]`: gather inputs, call agentdocs."""
    from . import agentdocs, decisions as dec
    from .manifest import ManifestError, load_validate

    vendored: list[str] = []
    manifest_path = repo / ".apipe" / "pipeline.yaml"
    if manifest_path.is_file():
        try:
            vendored = list(load_validate(manifest_path).vendored)
        except ManifestError as e:
            for err in e.errors:
                print(f"config error: {err}", file=sys.stderr)
            return 2
    services = agentdocs.service_dirs(repo, agentdocs.EXCLUDED_DIRS)
    records, _errors = dec.load_decisions(repo)
    decisions = [
        {"id": r.key,
         "title": (r.decision.strip().splitlines() or [""])[0][:100],
         "scope": r.scope}
        for r in records if r.status == "accepted"
    ]
    if args.write:
        results, problems = agentdocs.write(
            repo, services, decisions, _agents_graph_summary(repo, services), vendored)
        if problems:
            for p in problems:
                print(f"error: {p}", file=sys.stderr)
            print("nothing written", file=sys.stderr)
            return 1
        for rel, state in results:
            print(f"{state}: {rel}")
        if note := agentdocs.private_note(repo):
            print(f"warning: {note}", file=sys.stderr)
        return 0
    problems = agentdocs.check(repo, services, decisions, vendored)
    if note := agentdocs.private_note(repo):
        print(f"note: {note}")
    if problems:
        for p in problems:
            print(p)
        print(f"stale agent docs; run: {agentdocs.FIX_COMMAND}")
        return 1
    print("agent docs up to date")
    return 0


def _agents_graph_summary(repo: Path, services: list[str]) -> dict | None:
    """Small sorted per-directory entry points and top imports from the repo
    graph snapshot; None when there is no snapshot or it cannot be read."""
    try:
        from collections import Counter

        from .agentdocs import targets
        from .repo_graph.service import active_graph_store_path, graph_facts

        store = active_graph_store_path(repo)
        if not store.is_file():
            return None
        facts = graph_facts(store)
        dirs = targets(services)
        entry_names = {"__main__.py", "main.py", "cli.py", "index.js", "index.ts",
                       "main.ts", "main.go", "main.rs", "Program.cs"}

        def owner(file: str) -> str:
            best = "."
            for d in dirs:
                if d != "." and (file == d or file.startswith(d + "/")) and                         (best == "." or len(d) > len(best)):
                    best = d
            return best

        files: dict[str, str] = {}
        entries: dict[str, set[str]] = {d: set() for d in dirs}
        for n in facts["nodes"]:
            f = n.get("file")
            if not f:
                continue
            f = str(f).replace("\\", "/")
            files[n["id"]] = f
            if f.rsplit("/", 1)[-1] in entry_names:
                entries[owner(f)].add(f)
        imports: dict[str, Counter] = {d: Counter() for d in dirs}
        for e in facts["edges"]:
            if e.get("type") == "DEPENDS_ON" and e.get("src") in files:
                imports[owner(files[e["src"]])][str(e["dst"])] += 1
        out = {}
        for d in dirs:
            top = sorted(imports[d].items(), key=lambda kv: (-kv[1], kv[0]))[:5]
            out[d] = {"entry_points": sorted(entries[d])[:5],
                      "imports": [name for name, _ in top]}
        return out
    except Exception:
        return None


def _architecture_export(repo: Path, args) -> int:
    """`apipe architecture export [--tool T] [--output PATH] [--force]`: exit 0, or 2 on a refusal."""
    from . import archexport, archgate
    from .manifest import ManifestError, load_validate

    manifest_path = repo / ".apipe" / "pipeline.yaml"
    try:
        spec = load_validate(manifest_path).architecture
    except ManifestError as e:
        for err in e.errors:
            print(f"config error: {err}", file=sys.stderr)
        return 2
    if spec is None:
        print("error: .apipe/pipeline.yaml has no architecture: section", file=sys.stderr)
        return 2
    files = archgate.tracked_files(repo)
    tsconfig = next((n for n in ("tsconfig.json", "jsconfig.json") if (repo / n).is_file()), None)
    try:
        tool = args.tool or archexport.choose_tool(spec, files)
        config = archexport.generate(spec, tool, files, tsconfig)
    except archexport.ExportError as e:
        for err in e.errors:
            print(f"error: {err}", file=sys.stderr)
        return 2
    if args.output is None:
        sys.stdout.write(config.text)
    else:
        out = args.output if args.output.is_absolute() else repo / args.output
        try:
            if out.exists() and not archexport.is_generated(out.read_bytes()):
                print(f"error: {out} was not generated by apipe; it is kept. Name another "
                      "--output, or move the file away first", file=sys.stderr)
                return 2
            if out.exists() and not args.force and not archexport.is_unedited(out.read_bytes()):
                print(f"error: {out} was edited since apipe generated it; it is kept. Put the "
                      "change in the manifest, or pass --force to overwrite it",
                      file=sys.stderr)
                return 2
            out.write_bytes(config.text.encode("utf-8"))
        except OSError as e:
            print(f"error: cannot write {out}: {e}", file=sys.stderr)
            return 2
    if files is None:
        print("warning: git lists no files here, so the languages of the contracts were "
              "not checked", file=sys.stderr)
    for note in config.notes:
        print(f"warning: not covered: {note}", file=sys.stderr)
    return 0


def _conventions(repo: Path) -> int:
    """`apipe conventions` — advisory report, exit 0/2 (D-V7: no exit 1)."""
    import sys as _sys

    from .conventions import run_conventions
    from .manifest import ManifestError

    try:
        return run_conventions(repo)
    except ManifestError as e:
        for err in e.errors:
            print(f"config error: {err}", file=_sys.stderr)
        return 2

def _decisions(args) -> int:
    from . import decisions as dec

    repo = args.repo.resolve()
    command = args.decisions_command

    try:
        if command == "list":
            return _decisions_list(dec, repo, args)
        if command == "get":
            return _decisions_get(dec, repo, args)
        if command == "set":
            return _decisions_set(dec, repo, args)
        if command == "index":
            return _decisions_index(dec, repo, args)
        return _decisions_check(dec, repo, args)
    except dec.DecisionError as e:
        print(f"decision error: {e}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"decision error: {e}", file=sys.stderr)
        return 2

def _decisions_list(dec, repo: Path, args) -> int:
    import json

    records, _errors = dec.load_decisions(repo)
    records = dec.filter_records(records, status=args.status, scope=args.scope)

    if args.json:
        print(json.dumps([r.to_json() for r in records], indent=2, sort_keys=True))
        return 0
    if not records:
        print("no decision records")
        return 0
    for record in records:
        print(f"{record.key}\t{record.status}\t{record.scope}\t{record.path}\t"
              f"{','.join(record.enforced_by) or '-'}")
    return 0

def _decisions_get(dec, repo: Path, args) -> int:
    import json

    records, _errors = dec.load_decisions(repo)
    match = next((r for r in records if r.key == args.key), None)
    if match is None:
        print(
            f"unknown decision key: {args.key} "
            f"({len(records)} record(s) found; run `apipe decisions list`)",
            file=sys.stderr,
        )
        return 3
    if args.json:
        print(json.dumps(match.to_json(), indent=2, sort_keys=True))
        return 0
    print(f"{match.key} [{match.status}] scope={match.scope} decided_by="
          f"{match.decided_by} on {match.decided_at}")
    print(f"path: {match.path}")
    print(f"enforced_by: {', '.join(match.enforced_by) or '(none named)'}")
    if match.superseded_by:
        print(f"superseded by: {match.superseded_by}")
    for section in dec.SECTIONS:
        print(f"\n## {section}\n\n{getattr(match, _section_attr(section))}")
    return 0

def _section_attr(section: str) -> str:
    return section.lower().replace(" ", "_")

def _decisions_set(dec, repo: Path, args) -> int:
    import datetime as dt

    path = dec.write_record(
        repo,
        args.key,
        status=args.status,
        decided_by=args.decided_by,
        decided_at=args.decided_at or dt.date.today().isoformat(),
        scope=args.scope,
        decision=args.decision,
        why=args.why,
        rejected_because=args.rejected_because,
        revisit_when=args.revisit_when,
        supersedes=args.supersedes,
        evidence=list(args.evidence or []),
        enforced_by=list(args.enforced_by or []),
    )
    # stdout stays clean for --json consumers: the follow-up hint is on stderr.
    print(f"wrote {path.relative_to(repo).as_posix()}")
    print(
        "next: `apipe decisions index --write` to refresh .apipe/decisions.json",
        file=sys.stderr,
    )
    return 0

def _decisions_index(dec, repo: Path, args) -> int:
    import json

    text = dec.index_text(repo)
    index = repo / dec.INDEX_REL
    current = index.read_text(encoding="utf-8") if index.exists() else None
    drift = current != text

    if args.write:
        from . import enforcers

        errors = enforcers.load_checked(repo)[1]
        if errors:
            for problem in errors:
                print(f"decision error: {problem}", file=sys.stderr)
            return 1
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_text(text, encoding="utf-8")
        print(f"wrote {dec.INDEX_REL} ({len(json.loads(text)['decisions'])} record(s))")
        return 0
    if args.json:
        print(json.dumps({"drift": drift, "index": str(index)}, sort_keys=True))
    elif drift:
        print(f"index drift: {dec.INDEX_REL} does not match the records; "
              f"run `apipe decisions index --write`")
    else:
        print(f"index matches the records ({dec.INDEX_REL})")
    return 1 if drift else 0

def _decisions_check(dec, repo: Path, args) -> int:
    import json

    from . import decisionscheck, enforcers
    from .citemplate import decision_step_findings

    records, errors = enforcers.load_checked(repo)
    problems = decisionscheck.problems(repo, records, errors)
    drift = len(problems) > len(errors)
    problems += decision_step_findings(repo)
    if problems:
        for problem in problems:
            print(f"decision error: {problem}", file=sys.stderr)
        if args.json:
            print(json.dumps({"ok": False, "drift": drift, "errors": problems},
                             indent=2, sort_keys=True))
        return 1
    if args.json:
        print(json.dumps({"ok": True, "drift": False, "records": len(records)},
                         indent=2, sort_keys=True))
    else:
        print(f"{len(records)} decision record(s): index matches the files")
    return 0

def _impact(repo: Path, args) -> int:
    import json

    from .impact import impact_closure
    from .repo_graph import GraphError

    try:
        result = impact_closure(repo, args.targets)
    except (GraphError, FileNotFoundError, OSError, ValueError) as exc:
        print(f"impact error: {exc}", file=sys.stderr)
        return 2
    if result["unread_client_lines"]:
        print(
            f"impact note: {len(result['unread_client_lines'])} client route "
            f"line(s) could not be read and join nothing — see "
            f"unread_client_lines (not independence)",
            file=sys.stderr,
        )
    print(json.dumps(result, sort_keys=True, default=str))
    return 0

def _add_review_source(parser) -> None:
    parser.add_argument("--feature", help="controller feature whose final QA receipt meets condition (b); "
                                          "without it (b) reads kanban provenance")
    parser.add_argument("--db", type=Path, help="with --feature: the controller database (read-only; default "
                                                ".apipe/artifacts/pipeline-v2/controller.db)")

def _review_source(args) -> dict:
    """The keyword naming the controller receipt, or nothing for the kanban path (#794)."""
    if args.feature is None:
        if args.db is not None:
            print(f"apipe {args.command}: --db needs --feature", file=sys.stderr)
            raise SystemExit(2)
        return {}
    from .mergeprovenance import ControllerReview
    db = args.db or Path(".apipe/artifacts/pipeline-v2/controller.db")
    return {"review_source": ControllerReview(db.resolve(), args.feature)}

def _merge_decision_cmd(args) -> int:
    import json

    from .mergedecide import MERGEABLE

    verdict = _decide(args.repo, args.pr, repo_path=args.repo_path.resolve(),
                      base=args.base, **_review_source(args))
    print(json.dumps(verdict.to_dict(), indent=2, sort_keys=True))
    return 0 if verdict.decision == MERGEABLE else 1

def _merge_exec_cmd(args) -> int:
    import json

    outcome = _merge_exec(args.repo, args.pr,
                          repo_path=args.repo_path.resolve(),
                          base=args.base, confirm=args.confirm,
                          workflows_change_approved=(
                              args.workflows_change_approved),
                          **_review_source(args))
    print(json.dumps(outcome, indent=2, sort_keys=True, default=str))
    return 0 if outcome.get("ok") else 3

def _decide(repo, number, **kwargs):
    """Test seam; production path is mergedecide.decide."""
    from .mergedecide import decide
    return decide(repo, number, **kwargs)

def _merge_exec(repo, number, **kwargs):
    """Test seam; production path is mergedecide.merge_exec."""
    from .mergedecide import merge_exec
    return merge_exec(repo, number, **kwargs)

def _deps_scan(repo: Path, args) -> int:
    import sys as _sys

    from .depsscan import run
    from .manifest import ManifestError, load_validate

    try:
        manifest = load_validate(repo / ".apipe" / "pipeline.yaml")
    except ManifestError as e:
        for err in e.errors:
            print(f"config error: {err}", file=_sys.stderr)
        return 2

    result = run(repo, manifest, refresh=args.refresh)
    for line in result.lines:
        print(line)
    for line in result.notes:
        print(f"note: {line}")
    if result.findings:
        print(f"findings: {len(result.findings)}")
        for v in result.findings:
            print(f"  {v.format()}")
    return result.exit_code

def _advise(repo: Path, args) -> int:
    import json

    from .advise import AdviceError, build_advice, current_typescript, render_bundle

    try:
        offline = not args.refresh
        toolchain = current_typescript(offline=offline) if args.signal == "typescript" else None
        bundle = build_advice(
            repo, args.signal, offline=offline, toolchain=toolchain,
        )
    except AdviceError as exc:
        print(f"advise error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"advise error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(bundle, indent=2, sort_keys=True) if args.json else render_bundle(bundle))
    return 0

def _probe(args) -> int:
    """`apipe probe <sub>` — report, never ask (D6.4)."""
    import json

    from .probe import collect_facts, render

    if args.probe_command != "facts":
        print(f"apipe: unknown probe command: {args.probe_command}", file=sys.stderr)
        return 2
    try:
        facts = collect_facts(args.repo.resolve(), args.scope)
    except ValueError as exc:
        print(f"apipe probe: {exc}", file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps({"facts": [f.as_dict() for f in facts]}, indent=2, sort_keys=True))
    else:
        print(render(facts, args.scope), end="")
    return 0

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
                "history_commits": report.history_commits,
                "cochange_pairs": report.cochange_pairs,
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
    from .runner import format_gate_report, print_report_line, run_checks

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
        print(f"apipe: {exc}", file=sys.stderr)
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
        print_report_line(line)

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
        (repo / ".apipe" / "artifacts" / "last-check.json").read_text(encoding="utf-8")
    )
    # A manifest that cannot be validated records WHY in the artifact and no
    # gate runs; print it too, or exit 2 reaches the caller with no reason.
    for error in artifact.get("errors", []):
        print(f"config error: {error}", file=sys.stderr)
    for gate in artifact["gates"]:
        # One implementation, shared with the vendored CI runner: see
        # `runner.format_gate_report`. Duplicating the format here is what let
        # the two surfaces disagree about what a run reported.
        for line in format_gate_report(gate):
            print_report_line(line)
    return code

def _artifact_path(repo: Path):
    path = repo / ".apipe" / "artifacts" / "last-check.json"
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
    from .citemplate import generate_workflow, missing_vendored_files
    from .init import VENDORED_MODULES
    from .manifest import ManifestError, load_validate

    try:
        manifest = load_validate(repo / ".apipe" / "pipeline.yaml")
    except ManifestError as e:
        for err in e.errors:
            print(f"config error: {err}", file=sys.stderr)
        return 2
    out = repo / ".github" / "workflows" / "pipeline.yml"
    out.parent.mkdir(parents=True, exist_ok=True)
    workflow = generate_workflow(manifest, repo)
    out.write_text(workflow, encoding="utf-8", newline="\n")
    print(f"wrote {out}")
    vendored = {f".apipe/pipeline/{n}" for n in (*VENDORED_MODULES, "run_gate.py")}
    for rel in missing_vendored_files(workflow, repo):
        advice = ("run `apipe init --repo .` and commit the file" if rel in vendored
                  else "apipe does not create this file; add it and commit it")
        print(f"warning: {rel} is missing but the generated workflow runs it; {advice}",
              file=sys.stderr)
    return 0

def _ux_report(repo: Path, args) -> int:
    """Advisory counts on stdout; 0 even with zero findings (NOT a gate).

    Exit 2 is reserved for a genuine config/usage error, matching `apipe`.
    """
    from .uxreport import UxReportError, build_report, render_human, render_json

    try:
        report = build_report(repo, journeys_dir=args.journeys_dir)
    except UxReportError as exc:
        print(f"apipe ux-report: {exc}", file=sys.stderr)
        return 2
    print(render_json(report) if args.as_json else render_human(report))
    return 0

def _init(repo: Path, args) -> int:
    from .init import init_repo
    from .manifest import ManifestError, parse_gate_source

    pin = {k: v for k, v in (("version", args.version), ("sha256", args.sha256),
                             ("url", args.url)) if v is not None}
    if args.as_json:
        if args.gate_source is not None or pin or args.force:
            print("apipe init: --json only reads; it takes no --gate-source, --version, "
                  "--sha256, --url or --force", file=sys.stderr)
            return 2
        from .init_facts import render_json

        sys.stdout.write(render_json(repo))
        return 0
    if args.gate_source != "release":
        if pin:
            print("apipe init: --version/--sha256/--url need --gate-source release",
                  file=sys.stderr)
            return 2
        return init_repo(repo, force=args.force)
    try:
        source = parse_gate_source({"mode": "release", **pin})
    except ManifestError as exc:
        for err in exc.errors:
            print(f"apipe init: {err}", file=sys.stderr)
        print("apipe init: --gate-source release needs a valid --version X.Y.Z and "
              "--sha256 <64 hex>", file=sys.stderr)
        return 2
    return init_repo(repo, source, force=args.force)
