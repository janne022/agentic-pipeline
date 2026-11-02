@pipeline-v2 @required
Feature: Evidence-controlled engineering delivery
  The controller, not worker prose, decides whether approved behavior is verified.

  @lifecycle @integration
  Scenario: Partial public-page implementation cannot request final QA
    Given an approved feature requires public signup and tenant-scoped saved themes
    And only its public-page milestone is independently verified
    When the worker requests final feature review without a published PR
    Then final QA is refused with the missing milestones and PR identified
    And the controller schedules the earliest unfinished ready milestone
    And no substantive QA allowance is spent

  @ci @integration
  Scenario: Pending exact-head CI is a nonconsuming wait
    Given a fully implemented candidate has complete local evidence and a published PR
    And its required exact-head CI remains pending for thirty simulated minutes
    When repeated CI notifications and controller ticks are processed
    Then no source review or repair allowance is spent
    And no model worker is invoked merely to poll CI
    When the same head's required CI succeeds
    Then exactly one eligible final review is scheduled

  @recovery @integration
  Scenario Outline: Interrupted workers resume without declaring completion
    Given a worker owns a milestone lease and has saved candidate changes
    When the worker ends with <outcome> before a terminal receipt is persisted
    Then the lease is fenced and the candidate changes are preserved
    And a fresh bounded session resumes the same unfinished milestone
    And neither the milestone nor the feature is declared verified
    Examples:
      | outcome                     |
      | zero exit without protocol  |
      | crash after commit          |
      | runtime deadline            |

  @leases @security @integration
  Scenario: A stale or competing writer cannot advance work
    Given one worker holds the exclusive lease for a feature worktree
    When another worker requests a concurrent lease
    Then the second writer is refused
    When the first lease expires and a new worker acquires it
    Then the old lease cannot record evidence or advance the milestone

  @qa @integration
  Scenario: A genuine defect is repaired without administrative-budget deadlock
    Given a candidate previously encountered CI waits and rejected metadata
    And an authenticated independent reviewer finds stale unauthorized DM controls
    When the controller records the substantive source defect
    Then exactly one substantive review and one bounded repair are accounted for
    When the worker fixes the cited defect and required targeted checks pass on the new head
    And the original independent reviewer verifies the repair on that head
    Then the controller records targeted approval without erasing review history

  @bdd @negative-control
  Scenario Outline: Nonpassing or incomplete required acceptance fails closed
    Given a frozen contract selects mandatory acceptance scenarios
    When the actual BDD runner produces <bad-result>
    Then the acceptance gate refuses milestone verification
    Examples:
      | bad-result                         |
      | zero selected scenarios            |
      | an undefined step                  |
      | a pending step                     |
      | a skipped required scenario        |
      | a filtered-out mandatory scenario  |
      | a failed hook                      |

  @bdd @security @negative-control
  Scenario: A vacuous step cannot certify missing persistence
    Given a required scenario claims that data persists
    And its outcome step is deliberately replaced with a nonasserting success
    When the independent executor runs the required missing-persistence negative control
    Then the test-quality gate rejects the oracle even if the normal runner is green
    And no verified evidence receipt is issued

  @contract @security @integration
  Scenario: An implementation worker cannot weaken its frozen oracle
    Given acceptance scenarios and their harness were independently baselined and frozen
    When an implementation worker changes a required scenario or assertion to fit incomplete behavior
    Then verification is refused until an authorized contract change is recorded
    And prior affected evidence is invalidated rather than silently reused

  @browser @e2e @integration
  Scenario: A frontend preview does not prove a real served public route
    Given a disposable application has a frontend page but its actual server shadows that route
    When the browser executor opens the canonical served public URL
    Then the intended route marker and product behavior assertion fail
    And a passing frontend-only preview cannot satisfy the served-browser requirement

  @db @security @integration
  Scenario: Real PostgreSQL authorization and persistence are exercised
    Given a run owns an isolated disposable PostgreSQL fixture with two tenants
    When tenant A persists a private value through the application boundary
    Then an independent read observes the persisted value for tenant A
    And tenant B cannot read or mutate that value through the least-privileged application role
    When authorization is deliberately broken in the disposable negative control
    Then the security scenario fails for the violated tenant boundary

  @security @evidence @integration
  Scenario Outline: Evidence cannot substitute a weaker testing boundary
    Given a milestone explicitly requires <required-boundary>
    When the executor has only <weaker-boundary> evidence
    Then the controller refuses the corresponding requirement gate
    Examples:
      | required-boundary       | weaker-boundary      |
      | integration             | unit                 |
      | PostgreSQL RLS          | mocked database      |
      | real-served browser E2E | frontend preview     |
      | live external OAuth     | synthetic session    |

  @visual @a11y @browser
  Scenario: Behavioral green does not overrule independent visual refusal
    Given a high-risk UI candidate passes its behavioral scenarios
    And actual desktop and mobile artifacts are available
    When the independent reviewer rejects its visual or accessibility acceptance with concrete evidence
    Then the controller blocks product approval and merge eligibility

  @release @security @integration
  Scenario: A stale reviewed head cannot merge
    Given head A has complete acceptance, successful required CI and genuine independent approval
    When the PR head changes to B before the guarded merge request
    Then the controller refuses to merge B using head A's evidence
    And the new head requires applicable verification and approval

  @release @recovery @integration
  Scenario: A merge acknowledgement is not verified landing
    Given an eligible exact-head candidate is submitted to an authorized provider adapter
    When the provider acknowledges the merge request but the target content is not landed
    Then the feature remains unlanded
    When repository readback confirms the expected content including intended deletions on the target
    Then the controller records the actual landing SHA and verified outcome

  @evidence @security @integration
  Scenario: A corrupt artifact cannot satisfy a requirement
    Given an executor report references a content-addressed screenshot artifact
    When the artifact is missing or its bytes do not match its stored digest
    Then evidence admission fails and final QA remains ineligible

  @fixtures @security @integration
  Scenario: Cleanup preserves unrelated resources
    Given a test run owns a disposable database namespace and child server
    And an unrelated listener and a sentinel tenant exist
    When the run is interrupted and its cleanup recovery executes
    Then only the owned resources are cleaned
    And the unrelated listener and sentinel tenant remain intact
    And a production-like database target is refused before any write

  @models @integration
  Scenario: Codex-only routing is explicit and risk-aware
    Given the authorized model allowlist contains only the user's configured Codex models
    When the planner classifies a security-sensitive cross-layer milestone
    Then a strong authorized tier is selected with recorded rationale and actual model
    And CI waits and quota timing do not trigger substantive-failure escalation
    And no unauthorized provider fallback occurs

  @operations @integration
  Scenario: Shadow rollout and rollback preserve legacy work
    Given a disposable legacy board has historical runs, counters and an active-card sentinel
    When the new controller replays in shadow mode and a rollout is rehearsed
    And the operator executes the tested rollback
    Then historical events and counters remain unchanged
    And the active-card sentinel is intact
    And the legacy dispatch path can resume without invented approvals
