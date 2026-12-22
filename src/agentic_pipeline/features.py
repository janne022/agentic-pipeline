"""Feature reach registry (issue #335).

One entry per user-visible feature, saying whether it reaches a target repo,
what wires it in, and where an agent can discover it. The test in
tests/test_features_registry.py checks it against the real surfaces in
feature_surfaces.py in both directions: a surface with no entry fails, and an
entry with no surface fails.

To add a feature: add one line to REGISTRY below, keeping ids sorted. Ids are
name-neutral (no product name) so a rename does not touch them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

Kind = Literal["cli", "mcp", "mcp-dev", "gate", "guard", "hook", "role", "skill"]
Reach = Literal["default", "opt-in", "checkout-only", "hermes-only", "internal"]
KINDS: tuple[str, ...] = ("cli", "mcp", "mcp-dev", "gate", "guard", "hook", "role", "skill")
REACHES: tuple[str, ...] = ("default", "opt-in", "checkout-only", "hermes-only", "internal")
FORBIDDEN_IN_ID = ("hermes", "apipe")
_GAP_RE = re.compile(r"#\d+")


@dataclass(frozen=True)
class Feature:
    id: str
    kind: Kind
    reach: Reach
    purpose: str
    wired_by: tuple[str, ...] = ()
    discoverable_in: tuple[str, ...] = ()
    used_by: tuple[str, ...] = ()
    reason: str = ""
    known_gap: str = ""
    flag: str = ""


def _f(id: str, reach: Reach, purpose: str, wired_by: tuple[str, ...] = (),
       discoverable_in: tuple[str, ...] = (), used_by: tuple[str, ...] = (),
       reason: str = "", known_gap: str = "", flag: str = "") -> Feature:
    kind = id.split(":", 1)[0]
    return Feature(id, kind, reach, purpose, wired_by, discoverable_in, used_by,  # type: ignore[arg-type]
                   reason, known_gap, flag)


# Sorted by id, one entry per line.
REGISTRY: tuple[Feature, ...] = (
    _f('cli:advise', 'default', 'Read-only evidence bundle for a migration or architecture decision.', known_gap='#335'),
    _f('cli:agent doctor', 'default', 'Check the role config against the manifest.', discoverable_in=('docs/install-claude.md',), used_by=('owner',)),
    _f('cli:agent init', 'default', 'Write the rendered role config for a harness.', discoverable_in=('docs/install-claude.md',), used_by=('owner',)),
    _f('cli:architecture export', 'default', 'Export the manifest architecture contracts for a target.', used_by=('owner',), known_gap='#335'),
    _f('cli:board', 'hermes-only', 'Experimental local controller board.', used_by=('owner',), reason='Front end of the Hermes controller.'),
    _f('cli:capabilities', 'internal', 'Report per-harness capabilities from the lifecycle contract table.', used_by=('maintainers',), reason='Maintainer report on the harness lifecycle table.'),
    _f('cli:check', 'default', 'Run the gate ladder against a diff.', wired_by=('vendored gate runner in generated CI workflow',), discoverable_in=('rules block in AGENTS.md',), used_by=('agents', 'CI')),
    _f('cli:ci-template', 'default', 'Generate .github/workflows/pipeline.yml from the manifest.', discoverable_in=('rules block in AGENTS.md', 'backend-worker and frontend-worker role prompts'), used_by=('agents', 'owner')),
    _f('cli:ci-verdict', 'hermes-only', 'Read current-head required CI evidence for a PR.', used_by=('orchestrator',), reason='Feeds the Hermes merge machinery only.'),
    _f('cli:ci-wait begin', 'hermes-only', 'Native CI wait (begin).', used_by=('orchestrator',), reason='Wait machinery for the Hermes controller flow; no target workflow calls it.', known_gap='#335'),
    _f('cli:ci-wait observe', 'hermes-only', 'Native CI wait (observe).', used_by=('orchestrator',), reason='Wait machinery for the Hermes controller flow; no target workflow calls it.', known_gap='#335'),
    _f('cli:ci-wait tick', 'hermes-only', 'Native CI wait (tick).', used_by=('orchestrator',), reason='Wait machinery for the Hermes controller flow; no target workflow calls it.', known_gap='#335'),
    _f('cli:controller', 'hermes-only', 'Durable workflow controller, leases and recovery.', used_by=('orchestrator',), reason='Hermes kanban controller; targets run no controller.', known_gap='#335'),
    _f('cli:conventions', 'default', 'Report declared toolchain defaults against detected artifacts (advisory).', known_gap='#335'),
    _f('cli:decisions check', 'default', 'Check the decision index matches the record files.', known_gap='#335'),
    _f('cli:decisions get', 'default', 'Print one decision record.', known_gap='#335'),
    _f('cli:decisions index', 'default', 'Regenerate .apipe/decisions.json.', known_gap='#335'),
    _f('cli:decisions list', 'default', 'List decision records.', known_gap='#335'),
    _f('cli:decisions set', 'default', 'Write a decision record beside its feature.', known_gap='#335'),
    _f('cli:deps scan', 'default', 'Verify dependency decision records offline.', known_gap='#335'),
    _f('cli:docs agents', 'default', 'Generate AGENTS.md per service.', known_gap='#335'),
    _f('cli:ext', 'default', 'Manage pipeline extensions.', known_gap='#335'),
    _f('cli:features readme', 'checkout-only', 'Check or rewrite the generated feature list in README.md.', used_by=('maintainers',), reason='Reads this repo README and the registry; a target has neither.'),
    _f('cli:findings', 'checkout-only', 'Pattern report over harvested qa-judge review findings.', used_by=('owner',), reason='Reads data/review-findings, which exists only in this checkout.', known_gap='#335'),
    _f('cli:flow', 'default', 'Run or inspect extension flows.', known_gap='#335'),
    _f('cli:gate', 'default', 'Run named diff gates from the installed package (release-mode gate_source).', wired_by=('release-mode steps in generated CI workflow', 'push gates in the guard hook'), discoverable_in=('docs/install-claude.md',), used_by=('CI', 'agents')),
    _f('cli:graph build', 'default', 'Build or refresh the local repository graph.', known_gap='#335'),
    _f('cli:graph query', 'default', 'Query the latest graph snapshot.', known_gap='#335'),
    _f('cli:graph view', 'default', 'Project the graph into agent-readable views.', known_gap='#335'),
    _f('cli:handoff', 'default', 'Print a bounded next-session brief (PRs, issues, worktrees, refusals).', discoverable_in=('docs/handoff.md',), used_by=('owner', 'orchestrator')),
    _f('cli:harnesses', 'internal', 'Report installed agent harness versions.', used_by=('maintainers',), reason='Maintainer inventory of local harness installs.'),
    _f('cli:impact', 'default', 'Bounded blast-radius closure of a change (advisory).', known_gap='#335'),
    _f('cli:init', 'default', 'Propose a manifest and vendor the gate modules.', discoverable_in=('docs/install-claude.md',), used_by=('owner',)),
    _f('cli:install claude', 'default', 'Install the Claude Code mode into a target repo.', discoverable_in=('docs/install-claude.md',), used_by=('owner',)),
    _f('cli:install doctor', 'default', 'Check an install.', discoverable_in=('docs/install-claude.md',), used_by=('owner',)),
    _f('cli:labels', 'default', 'Manage issue and PR labels: list, check, sync, suggest, apply.', known_gap='#335'),
    _f('cli:merge-decision', 'hermes-only', 'D-M1 merge verdict: mergeable, not yet or blocked.', used_by=('orchestrator',), reason='Part of the merge machinery of the Hermes controller flow; no target workflow calls it.', known_gap='#335'),
    _f('cli:merge-exec', 'hermes-only', 'Execute the merge a mergeable verdict allows.', used_by=('orchestrator',), reason='Part of the merge machinery of the Hermes controller flow; no target workflow calls it.', known_gap='#335'),
    _f('cli:opencode capabilities', 'internal', 'Report OpenCode version, operations and unsupported claims.', used_by=('maintainers',), reason='Adapter for the OpenCode harness used by pipeline runs.'),
    _f('cli:opencode config', 'internal', 'Print or write the OpenCode role configuration.', used_by=('maintainers',), reason='Adapter for the OpenCode harness used by pipeline runs.'),
    _f('cli:opencode version', 'internal', 'Read the installed OpenCode version.', used_by=('maintainers',), reason='Adapter for the OpenCode harness used by pipeline runs.'),
    _f('cli:probe facts', 'default', 'Report facts and decisions about a scope before work starts.', known_gap='#335'),
    _f('cli:refactor', 'default', 'Rename refactor with its own flag surface.', known_gap='#335'),
    _f('cli:report delegation', 'default', 'Which agent made how many tool calls and edits per session.', known_gap='#335'),
    _f('cli:report guard', 'default', 'Count guard refusals per rule from the activity ledger.', discoverable_in=('docs/activity-ledger.md',), used_by=('owner', 'maintainers')),
    _f('cli:report tools', 'default', 'Count shell-search and polling Bash calls per session from the activity ledger.', discoverable_in=('docs/activity-ledger.md',), used_by=('owner', 'maintainers')),
    _f('cli:report tournaments', 'default', 'Count how often a prototype tournament changed the decision.', used_by=('owner', 'maintainers'), known_gap='#335'),
    _f('cli:report usage', 'default', 'Count calls per pipeline tool and role from the activity ledger, and list tools never called.', discoverable_in=('docs/activity-ledger.md',), used_by=('owner', 'maintainers')),
    _f('cli:routing show', 'default', 'Show the effective model routing per stage and role (read-only, offline).', discoverable_in=('docs/model-routing.md',), used_by=('owner', 'maintainers')),
    _f('cli:run', 'hermes-only', 'Drive one feature from intake to a merge decision (the belt).', used_by=('orchestrator',), reason='Drives the Hermes controller; targets run no controller.', known_gap='#335'),
    _f('cli:run-trace note', 'hermes-only', 'Append an intervention, defect or observation to the run trace.', used_by=('orchestrator',), reason='Station attribution for Hermes-run work; targets keep no run trace.'),
    _f('cli:run-trace report', 'hermes-only', 'Print the run trace and station attribution summary.', used_by=('orchestrator',), reason='Station attribution for Hermes-run work; targets keep no run trace.'),
    _f('cli:spec lint', 'default', 'Advisory findings for a planned contract.', known_gap='#335'),
    _f('cli:ticket', 'default', 'Durable task tickets: bounded subagent briefs and fixed-shape report checks.', discoverable_in=('docs/tickets.md',), used_by=('owner', 'orchestrator')),
    _f('cli:tournament log', 'default', 'Append one prototype tournament record to the tournament log.', used_by=('owner', 'orchestrator'), known_gap='#335'),
    _f('cli:trace','hermes-only', 'Requirement-to-evidence ledger for a controller feature.', used_by=('orchestrator',), reason='Reads the controller database, which targets do not have.'),
    _f('cli:update', 'default', 'Update the installed station from its source.', known_gap='#335'),
    _f('cli:ux-report', 'default', 'Advisory flow-cost and clutter counts, not a gate.', known_gap='#335'),
    _f('cli:worktrees', 'default', 'List git worktrees, classify them, prune merged ones.', known_gap='#335'),
    _f('gate:architecture', 'opt-in', 'Declared architecture gate: fails a change that adds a dependency edge the manifest architecture contracts forbid.', wired_by=('vendored gate module', 'manifest architecture section'), discoverable_in=('docs/architecture-contracts.md',), used_by=('CI',), reason='Only runs when the manifest declares an architecture section; init never proposes it.', flag='architecture in the manifest'),
    _f('gate:build', 'default', 'Declared build gate, proposed by init when markers are found.', wired_by=('manifest gates block', 'generated CI workflow'), used_by=('CI',)),
    _f('gate:contract-drift', 'opt-in', 'Declared contract drift gate.', wired_by=('manifest gates block', 'generated CI workflow'), used_by=('CI',), reason='Only runs when the manifest declares it; init never proposes it.', flag='gates.contract_drift in the manifest'),
    _f('gate:contract-orphans', 'opt-in', 'Declared contract orphans gate.', wired_by=('vendored gate module', 'manifest gates block'), used_by=('CI',), reason='Only runs when the manifest declares it; init proposes it when it finds a contract file (for example an openapi file).', flag='gates.contract_orphans in the manifest'),
    _f('gate:db-guard', 'default', 'Generic diff gate db-guard.', wired_by=('vendored gate module', 'generated CI workflow'), discoverable_in=('docs/install-claude.md',), used_by=('CI',)),
    _f('gate:decision-citation', 'default', 'Generic diff gate decision-citation.', wired_by=('vendored gate module', 'generated CI workflow'), discoverable_in=('docs/install-claude.md',), used_by=('CI',)),
    _f('gate:doc-claims', 'opt-in', 'Declared doc-claims gate.', wired_by=('vendored gate module', 'manifest doc_claims block'), used_by=('CI',), reason='Only runs when the manifest declares it; init proposes it when it finds a decisions register.', flag='doc_claims in the manifest'),
    _f('gate:e2e', 'opt-in', 'Declared end-to-end gate.', wired_by=('manifest gates block', 'generated CI workflow'), used_by=('CI',), reason='Only runs when the manifest declares it; init never proposes it.', flag='gates.e2e in the manifest'),
    _f('gate:g0-laziness', 'default', 'Generic diff gate g0-laziness.', wired_by=('vendored gate module', 'generated CI workflow'), discoverable_in=('docs/install-claude.md',), used_by=('CI',)),
    _f('gate:lint', 'default', 'Declared lint gate, proposed by init when markers are found.', wired_by=('manifest gates block', 'generated CI workflow'), used_by=('CI',)),
    _f('gate:pr-checklist', 'default', 'Generic diff gate pr-checklist.', wired_by=('vendored gate module', 'generated CI workflow'), discoverable_in=('docs/install-claude.md',), used_by=('CI',)),
    _f('gate:secrets', 'default', 'Generic diff gate secrets.', wired_by=('vendored gate module', 'generated CI workflow'), discoverable_in=('docs/install-claude.md',), used_by=('CI',)),
    _f('gate:supply-chain', 'default', 'Generic diff gate supply-chain.', wired_by=('vendored gate module', 'generated CI workflow'), discoverable_in=('docs/install-claude.md',), used_by=('CI',)),
    _f('gate:typecheck', 'default', 'Declared typecheck gate, proposed by init when markers are found.', wired_by=('manifest gates block', 'generated CI workflow'), used_by=('CI',)),
    _f('gate:unit', 'default', 'Declared unit gate, proposed by init when markers are found.', wired_by=('manifest gates block', 'generated CI workflow'), used_by=('CI',)),
    _f('gate:unit-graph', 'opt-in', 'Declared unit-graph gate, the graph-indexing tests split out of unit.', wired_by=('manifest gates block', 'generated CI workflow'), used_by=('CI',), reason='Only runs when the manifest declares it; init never proposes it.', flag='gates.unit-graph in the manifest'),
    _f('hook:impeccable-PostToolUse', 'opt-in', 'impeccable PostToolUse hook.', wired_by=('install claude --design',), discoverable_in=('docs/design-workflow.md',), used_by=('every design session',), reason='Installed only with install claude --design.', flag='--design'),
    _f('hook:impeccable-SessionStart', 'opt-in', 'impeccable SessionStart hook.', wired_by=('install claude --design',), discoverable_in=('docs/design-workflow.md',), used_by=('every design session',), reason='Installed only with install claude --design.', flag='--design'),
    _f('hook:impeccable-Stop', 'opt-in', 'impeccable Stop hook.', wired_by=('install claude --design',), discoverable_in=('docs/design-workflow.md',), used_by=('every design session',), reason='Installed only with install claude --design.', flag='--design'),
    _f('hook:pipeline-guard', 'default', 'PreToolUse guard hook.', wired_by=("install claude writes it to the target's Claude settings",), discoverable_in=('rules block in AGENTS.md',), used_by=('every session',)),
    _f('mcp-dev:ci_failure', 'default', 'Summarise why CI failed.', wired_by=('mcp entry written by install claude',), discoverable_in=('AGENTS.md of this repo',), used_by=('orchestrating session',)),
    _f('mcp-dev:diff_summary', 'default', 'Summarise a branch diff.', wired_by=('mcp entry written by install claude',), discoverable_in=('AGENTS.md of this repo',), used_by=('orchestrating session',)),
    _f('mcp-dev:pr_state', 'default', "Summarise one PR's state for its head.", wired_by=('mcp entry written by install claude',), discoverable_in=('AGENTS.md of this repo',), used_by=('orchestrating session',)),
    _f('mcp-dev:run_gates', 'default', 'Run the diff gates and return findings.', wired_by=('mcp entry written by install claude',), discoverable_in=('AGENTS.md of this repo',), used_by=('orchestrating session',)),
    _f('mcp-dev:wsl_pytest', 'default', 'Run pytest in a WSL distro and return a bounded summary.', wired_by=('mcp entry written by install claude',), discoverable_in=('AGENTS.md of this repo',), used_by=('orchestrating session',), known_gap='#335'),
    _f('mcp:decisions_get', 'checkout-only', 'Read one decision record.', wired_by=('mcp entry written by install claude',), reason='No role lists mcp__apipe__* and no graph snapshot is built in a target.', known_gap='#335'),
    _f('mcp:decisions_list', 'checkout-only', 'List decision records.', wired_by=('mcp entry written by install claude',), reason='No role lists mcp__apipe__* and no graph snapshot is built in a target.', known_gap='#335'),
    _f('mcp:graph_cochange', 'checkout-only', 'List measured co-change pairs from the repo graph.', wired_by=('mcp entry written by install claude',), reason='No role lists mcp__apipe__* and no graph snapshot is built in a target.', known_gap='#335'),
    _f('mcp:graph_definition', 'checkout-only', 'Find a symbol definition in the repo graph.', wired_by=('mcp entry written by install claude',), reason='No role lists mcp__apipe__* and no graph snapshot is built in a target.', known_gap='#335'),
    _f('mcp:graph_documentation', 'checkout-only', 'List the documents and decisions governing a node.', wired_by=('mcp entry written by install claude',), reason='No role lists mcp__apipe__* and no graph snapshot is built in a target.', known_gap='#335'),
    _f('mcp:graph_impact', 'checkout-only', 'Trace the bounded blast radius of a change in the repo graph.', wired_by=('mcp entry written by install claude',), reason='No role lists mcp__apipe__* and no graph snapshot is built in a target.', known_gap='#335'),
    _f('mcp:graph_imports', 'checkout-only', 'List imports of a file from the repo graph.', wired_by=('mcp entry written by install claude',), reason='No role lists mcp__apipe__* and no graph snapshot is built in a target.', known_gap='#335'),
    _f('mcp:graph_neighbors', 'checkout-only', 'List graph neighbours of a node.', wired_by=('mcp entry written by install claude',), reason='No role lists mcp__apipe__* and no graph snapshot is built in a target.', known_gap='#335'),
    _f('mcp:graph_orphans', 'checkout-only', 'List files nothing references and nothing changes with.', wired_by=('mcp entry written by install claude',), reason='No role lists mcp__apipe__* and no graph snapshot is built in a target.', known_gap='#335'),
    _f('mcp:graph_references', 'checkout-only', 'Find references to a symbol in the repo graph.', wired_by=('mcp entry written by install claude',), reason='No role lists mcp__apipe__* and no graph snapshot is built in a target.', known_gap='#335'),
    _f('mcp:test_corrections_list', 'hermes-only', 'List open test-correction requests of a feature.', used_by=('orchestrator',), reason='Reads the controller database, which targets do not have.'),
    _f('role:backend-worker', 'default', 'Subagent role backend-worker.', wired_by=("install claude renders it into the target's agents directory",), discoverable_in=('rules block in AGENTS.md',), used_by=('orchestrating session',)),
    _f('role:designer', 'opt-in', 'Design phases 1-3 subagent.', wired_by=('install claude --design',), discoverable_in=('docs/design-workflow.md',), used_by=('orchestrating session',), reason='Installed only with install claude --design.', flag='--design'),
    _f('role:frontend-worker', 'default', 'Subagent role frontend-worker.', wired_by=("install claude renders it into the target's agents directory",), discoverable_in=('rules block in AGENTS.md',), used_by=('orchestrating session',)),
    _f('role:planner', 'default', 'Subagent role planner.', wired_by=("install claude renders it into the target's agents directory",), discoverable_in=('rules block in AGENTS.md',), used_by=('orchestrating session',)),
    _f('role:qa-judge', 'default', 'Subagent role qa-judge.', wired_by=("install claude renders it into the target's agents directory",), discoverable_in=('rules block in AGENTS.md',), used_by=('orchestrating session',)),
    _f('role:researcher', 'default', 'Subagent role researcher.', wired_by=("install claude renders it into the target's agents directory",), discoverable_in=('rules block in AGENTS.md',), used_by=('orchestrating session',)),
    _f('role:spec-verifier', 'default', 'Subagent role spec-verifier.', wired_by=("install claude renders it into the target's agents directory",), discoverable_in=('rules block in AGENTS.md',), used_by=('orchestrating session',)),
    _f('skill:abstraction-and-evaluation', 'checkout-only', 'First-party skill abstraction-and-evaluation.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:animate', 'opt-in', 'Vendored design skill animate.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:animation-performance', 'opt-in', 'Vendored design skill animation-performance.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:animation-vocabulary', 'opt-in', 'Vendored design skill animation-vocabulary.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:apple-design', 'opt-in', 'Vendored design skill apple-design.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:break-ui', 'opt-in', 'Vendored design skill break-ui.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:choreograph', 'opt-in', 'Vendored design skill choreograph.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:clean-architecture', 'checkout-only', 'First-party skill clean-architecture.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:doc-index', 'checkout-only', 'First-party skill doc-index.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:emil-design-eng', 'opt-in', 'Vendored design skill emil-design-eng.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:find-animation-opportunities', 'opt-in', 'Vendored design skill find-animation-opportunities.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:frontend-inspiration-sources', 'checkout-only', 'First-party skill frontend-inspiration-sources.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:frontend-ux', 'checkout-only', 'First-party skill frontend-ux.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:gatekeeper', 'hermes-only', 'Kanban-driven skill gatekeeper.', used_by=('Hermes profiles',), reason='Kanban-only; never rendered into the Claude skills directory.'),
    _f('skill:gestures', 'opt-in', 'Vendored design skill gestures.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:impeccable', 'opt-in', 'Vendored design skill impeccable.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:improve-animations', 'opt-in', 'Vendored design skill improve-animations.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:learn-taste', 'opt-in', 'Vendored design skill learn-taste.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:mobile-native', 'opt-in', 'Vendored design skill mobile-native.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:pick-ui-library', 'opt-in', 'Vendored design skill pick-ui-library.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:pipeline-init', 'checkout-only', 'First-party skill pipeline-init.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:pipeline-intake','hermes-only', 'Kanban-driven skill pipeline-intake.', used_by=('Hermes profiles',), reason='Kanban-only; never rendered into the Claude skills directory.'),
    _f('skill:pipeline-worker', 'hermes-only', 'Kanban-driven skill pipeline-worker.', used_by=('Hermes profiles',), reason='Kanban-only; never rendered into the Claude skills directory.'),
    _f('skill:remove-animations', 'opt-in', 'Vendored design skill remove-animations.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:repo-graph', 'checkout-only', 'First-party skill repo-graph.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:review-animations', 'opt-in', 'Vendored design skill review-animations.', wired_by=('install claude --design copies it',), discoverable_in=('docs/design-workflow.md',), used_by=('designer', 'frontend-worker'), reason='Copied into a target only with install claude --design.', flag='--design'),
    _f('skill:systems-under-the-hood', 'checkout-only', 'First-party skill systems-under-the-hood.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-accessibility', 'checkout-only', 'First-party skill testing-accessibility.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-bdd-acceptance', 'checkout-only', 'First-party skill testing-bdd-acceptance.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-browser-e2e', 'checkout-only', 'First-party skill testing-browser-e2e.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-concurrency', 'checkout-only', 'First-party skill testing-concurrency.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-foundations', 'checkout-only', 'First-party skill testing-foundations.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-infrastructure-experiment', 'checkout-only', 'First-party skill testing-infrastructure-experiment.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-integration', 'checkout-only', 'First-party skill testing-integration.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-model-checking', 'checkout-only', 'First-party skill testing-model-checking.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-property-based', 'checkout-only', 'First-party skill testing-property-based.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-recovery', 'checkout-only', 'First-party skill testing-recovery.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-security', 'checkout-only', 'First-party skill testing-security.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-unit', 'checkout-only', 'First-party skill testing-unit.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
    _f('skill:testing-visual-regression', 'checkout-only', 'First-party skill testing-visual-regression.', wired_by=('rendered into the Claude skills directory of this repo only',), reason='design_files copies only folders with a VENDORED.md, so first-party skills never reach a target.', known_gap='#335'),
)


def validate(registry: tuple[Feature, ...] | None = None) -> list[str]:
    """Return every schema problem in the registry; empty means valid."""
    reg = REGISTRY if registry is None else registry
    problems: list[str] = []
    ids = [x.id for x in reg]
    if ids != sorted(ids):
        problems.append("features.py: REGISTRY is not sorted by id")
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        problems.append(f"features.py: duplicate id {dup!r}")
    for x in reg:
        where = f"features.py: {x.id!r}"
        prefix, _, name = x.id.partition(":")
        if x.kind not in KINDS:
            problems.append(f"{where}: unknown kind {x.kind!r} (allowed: {', '.join(KINDS)})")
        elif prefix != x.kind or not name:
            problems.append(f"{where}: id must be '<kind>:<name>' with kind {x.kind!r}")
        low = x.id.lower()
        for bad in FORBIDDEN_IN_ID:
            if bad in low:
                problems.append(f"{where}: id contains {bad!r}; ids must be name-neutral")
        if x.reach not in REACHES:
            problems.append(f"{where}: unknown reach {x.reach!r} (allowed: {', '.join(REACHES)})")
            continue
        if not x.purpose.strip():
            problems.append(f"{where}: purpose is empty")
        if x.reach == "opt-in" and not x.flag.strip():
            problems.append(f"{where}: reach 'opt-in' requires flag")
        if x.reach != "opt-in" and x.flag:
            problems.append(f"{where}: flag is only valid with reach 'opt-in'")
        if x.reach != "default" and not x.reason.strip():
            problems.append(f"{where}: reach {x.reach!r} requires a reason")
        if x.known_gap and not _GAP_RE.fullmatch(x.known_gap):
            problems.append(f"{where}: known_gap must be an issue reference like '#335', got {x.known_gap!r}")
    return problems
