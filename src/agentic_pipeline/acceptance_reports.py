"""Strict runner result normalization, not semantic test-oracle certification.

Only independently executed, source-pinned reports can become controller evidence.
These functions intentionally do not mint a verified receipt or trust suite totals.
"""
from __future__ import annotations

from collections import Counter
from xml.etree import ElementTree

from .testing_contracts import validate_contract


class ReportError(ValueError):
    """Machine-readable runner rejection; no lifecycle or QA-budget effect."""

    def __init__(self, code: str, detail: str):
        self.code = code
        self.field_path = 'report'
        self.retryable = True
        self.expected_schema = 'nonempty passing runner report'
        self.provided_type = 'invalid report'
        self.required_action = 'rerun the required selection and retain the actual runner report'
        super().__init__(f'{code}: {detail}')


def _selection(ids: list[str], required: set[str]) -> dict:
    if not ids:
        raise ReportError('EMPTY_SELECTION', 'no executable cases ran')
    if not required or any(not isinstance(i, str) or not i.strip() for i in required):
        raise ReportError('INVALID_SELECTION', 'required case IDs must be explicit and nonempty')
    duplicates = sorted(k for k, count in Counter(ids).items() if count > 1)
    if duplicates:
        raise ReportError('DUPLICATE', repr(duplicates))
    missing = sorted(required - set(ids))
    if missing:
        raise ReportError('MISSING_REQUIRED', repr(missing))
    return {'selected': len(ids), 'passed': len(ids), 'failed': 0, 'skipped': 0,
            'pending': 0, 'undefined': 0, 'scenario_ids': sorted(ids),
            'assurance': 'runner-results-only', 'oracle_verified': False}


def _passed(step: dict, *, binding: bool) -> None:
    if not isinstance(step, dict):
        raise ReportError('MALFORMED', 'step/hook must be an object')
    result = step.get('result')
    if not isinstance(result, dict) or result.get('status') != 'passed':
        raise ReportError('NONPASS', repr(result))
    if binding:
        match = step.get('match')
        if not isinstance(match, dict) or not isinstance(match.get('location'), str) or not match['location'].strip():
            raise ReportError('MISSING_BINDING', 'matched step source location is required')


def cucumber_results(report: list[dict], required: set[str]) -> dict:
    """Read Cucumber's JSON formatter output; required IDs are frozen pickles.

    Accept no skipped selected case, even if it is not in the mandatory subset.
    A Then keyword/source location is necessary, never proof of a real assertion.
    Outline examples are identified by their expanded Cucumber scenario IDs.
    """
    if not isinstance(report, list):
        raise ReportError('MALFORMED', 'Cucumber JSON must be a feature array')
    ids: list[str] = []
    for feature in report:
        if not isinstance(feature, dict) or not isinstance(feature.get('elements'), list):
            raise ReportError('MALFORMED', 'feature.elements must be an array')
        for case in feature['elements']:
            if not isinstance(case, dict) or case.get('type') not in {'scenario', 'background'}:
                raise ReportError('MALFORMED', 'unrecognized executable case type')
            steps = case.get('steps')
            if not isinstance(steps, list):
                raise ReportError('MALFORMED', 'case.steps must be an array')
            for hook_type in ('before', 'after'):
                hooks = case.get(hook_type, [])
                if not isinstance(hooks, list):
                    raise ReportError('MALFORMED', 'case hooks must be arrays')
                for hook in hooks:
                    _passed(hook, binding=False)
            for step in steps:
                hook = isinstance(step, dict) and step.get('hidden') is True and step.get('keyword') in {'Before', 'After', 'BeforeStep', 'AfterStep'}
                _passed(step, binding=case['type'] == 'scenario' and not hook)
            if case['type'] == 'background':
                continue
            sid = case.get('id')
            if not isinstance(sid, str) or not sid.strip():
                raise ReportError('MALFORMED', 'scenario ID is required')
            if case.get('keyword') == 'Scenario Outline' and isinstance(case.get('line'), int) and not sid.endswith(f";{case['line']}"):
                sid = f"{sid};{case['line']}"
            if not steps or not any(str(s.get('keyword', '')).strip() in {'Then', 'Alors', 'Så', 'Då', 'Dann', 'Entonces'} for s in steps):
                raise ReportError('MISSING_ORACLE', 'scenario must contain an explicit outcome step')
            ids.append(sid)
    return _selection(ids, required)


def junit_results(xml: str, required: set[str]) -> dict:
    """Read actual JUnit testcase elements rather than caller-controlled totals."""
    # ElementTree does not fetch external entities. Reject DTD/entity expansion
    # explicitly; report artifacts are untrusted input even in isolated runners.
    if '<!DOCTYPE' in xml.upper() or '<!ENTITY' in xml.upper():
        raise ReportError('MALFORMED', 'DTD/entity declarations are not allowed')
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise ReportError('MALFORMED', str(exc)) from exc
    if root.tag not in {'testsuite', 'testsuites'}:
        raise ReportError('MALFORMED', 'expected JUnit testsuite(s)')
    ids = []
    for case in root.iter('testcase'):
        name, classname = case.get('name'), case.get('classname')
        if not name or not classname:
            raise ReportError('MALFORMED', 'testcase name and classname are required')
        if any(item.tag in {'failure', 'error', 'skipped'} for item in case):
            raise ReportError('NONPASS', f'{classname}::{name}')
        if case.get('status', 'passed') not in {'passed', 'run'}:
            raise ReportError('NONPASS', f'{classname}::{name}')
        ids.append(f'{classname}::{name}')
    for suite in root.iter('testsuite'):
        if any(child.tag in {'error', 'failure'} for child in suite):
            raise ReportError('NONPASS', 'suite-level failure')
    return _selection(ids, required)
