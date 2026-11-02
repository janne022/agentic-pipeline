@p1 @browser @db @security
Feature: Owned served harness proves persistent tenant boundaries
  Scenario: Browser submission persists through the real backend
    Given a run owns an isolated disposable PostgreSQL fixture with two tenants
    When tenant A persists a private value through the application boundary
    Then an independent read observes the persisted value for tenant A
    And tenant B cannot read or mutate that value through the least-privileged application role
    And desktop and mobile viewport and accessible controls are measured
