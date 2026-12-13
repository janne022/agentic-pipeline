# Ticket 664-worker-prompt-followups: Belt worker prompt: real package test, one completion rule, size guard

issue: #664
branch: claude/664-worker-prompt-followups

## Goal
The belt worker prompt is tested on a real controller package, holds one completion rule, and cannot exceed the command-line limit (#664).

## Requirements
1. One test renders `worker_prompt` from a package built by the real Controller from an approved contract. Today tests/test_belt_worker_prompt.py uses a hand-built `FakeController.package_extra`, the same pattern that hid #663.
2. The prompt holds one completion rule. The appended package JSON still carries `completion_rule: "checkpoint, milestone_done, genuinely_blocked; NEVER feature_done from worker text"` next to the new rule (pushed head plus an open PR at that head).
3. The prompt is passed as one command-line argument, and it includes the whole contract's invariants and architecture notes. A prompt over the Linux single-argument limit (128 KiB) stops with a clear reason before a worker starts.

## Acceptance
- [ ] Test: the prompt rendered from a real Controller package contains the requirement text, the case layers and the marker rule.
- [ ] Test: the rendered prompt contains exactly one completion rule.
- [ ] Test: an oversized prompt stops the belt with a named reason, and no worker is started.

## Out of scope
Other belt follow-ups (#667, #669, #670); verification; the adapter permissions.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
