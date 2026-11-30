# North star

agentic-pipeline is a production line for software built by agents. The programmer
designs the line and judges what comes off it. They do not stand at every
station.

## What we believe

1. **Describe the product, not a goal.** A goal invites the shortest path to
   looking done. We state the finished product as strict requirements,
   invariants and acceptance tests, and the agent works through a funnel
   toward them.

2. **The programmer designs the line; agents run it.** The person writes the
   requirements and the rules, then judges the output. Stepping in by hand
   fixes one part and leaves the cause in place.

3. **A bad output is a station defect.** When something comes out wrong, we ask
   which station made it or let it through: the spec, the planner, the worker,
   verification, CI, QA, a gate or the tooling. We fix that station.
   Correcting the output by hand teaches the line nothing.

4. **Every station leaves a trace.** A defect we cannot trace to a station
   cannot be fixed at its source. The journal, the failure ledger, review
   findings and the intervention log are part of the product, not overhead.

5. **Inspect where the defect starts.** Cheap checks sit next to the station
   that can cause the problem: specification verification before dispatch,
   the protected test set during implementation, verification per milestone.
   Final QA is the last net, not the only one.

6. **QA repairs small things and always reports them.** QA may fix a simple
   error without stopping the line. Every finding is still recorded in a fixed
   form: what it was, where it was found, which station should have caught it,
   and how it was resolved. A fix that is not reported hides a pattern.

7. **The acceptance tests are the anchor.** The tests that define "done" belong
   to the person who wrote the requirements. An implementer never weakens
   them. A wrong test goes through an approved correction. A check that only
   confirms paperwork exists is worth less than one that runs the product.

8. **Constraints the agent can write are suggestions.** Approvals, identities
   and verdicts that matter must come from somewhere the agent cannot forge,
   such as credentials, separate processes or CI. Until they do, we say so
   plainly.

9. **Stop the line only for decisions.** People are interrupted for judgment:
   product direction, accepting a risk, a contradiction in the spec, an
   exhausted retry budget. Waiting on CI, retries and simple repairs never
   need a person.

10. **Tune from evidence, not from one incident.** Agents are not deterministic,
    so one bad run is a sample, not a pattern. We change a station when the
    trace data shows a repeated escape. Every rule must earn its place: a rule
    that never fires and never changes an outcome is removed.

11. **The line must run before it grows.** A new rule is only worth adding to a
    line that runs end to end. Closing the loop comes before more governance.

## How we measure progress

- **Interventions per feature, by station.** This should fall over time.
- **Escaped defects, by station and by how late they were found.** A defect
  found at QA that should have been caught at the spec counts against the
  spec station.
- **QA findings by class and resolution** (repaired in QA, sent back,
  follow-up, owner decision). Repeated classes point to the station to fix.
- **Rules that fired, and rules that never did.**

## How we decide

When a change is proposed, it should answer one of these questions with
evidence:

- Does it close the loop, so the line runs with fewer people at the stations?
- Does it make a station's defects visible or attributable?
- Does it move a check closer to where the defect starts?
- Does it remove a rule that the data shows does nothing?

A change that answers none of them waits.

The current plan that follows from this is in
[#265](https://github.com/janne022/agentic-pipeline/issues/265).
