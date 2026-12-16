"""Advice on how checkable a planned contract is. Never blocks, never validates.

`lint(contract)` reads the same JSON shape as `validate_planning_outputs`
(requirements, coverage, milestones, invariants) and returns findings:
``{rule, severity, path, message, fix}``. Findings are sorted, so output is
deterministic. It tolerates malformed input (that is validation's job) and
skips what it cannot read.

Heuristics are conservative on purpose: a rule fires only on an unambiguous
signal. Rules and their signals:

- acceptance-not-checkable (schema): a requirement whose `assurance` has no
  `scenario` or `gate` entry, i.e. only `review` or nothing. A scenario names a
  covering case and a gate names a command; review is human judgment.
- requirement-no-negative-case (schema + name heuristic): none of the
  requirement's covered cases is a milestone `failure_case_ids` entry or has a
  negative word (reject, deny, forbid, refuse, invalid, unauthori[sz]ed, fail,
  error, negative, cross-tenant) in its id.
- transition-no-failure-mode: a requirement or invariant is a mutation when its
  milestone has a write surface (db/api/auth/controller; source "schema"), or,
  as a fallback, its text has a mutation verb such as create, update, delete,
  persist, approve, submit, transition (source "keyword"). It fires when none of
  its cases is a failure case of its milestones.
- vague-term: a sentence with a vague word (should, fast, quickly, user-friendly,
  robust, easy, simple, secure, scalable, efficient, seamless, intuitive,
  reliable, appropriate, as needed) and no digit or measure word (within, at
  most, at least, p95, percent, ms, seconds) in the same sentence.
- invariant-no-method: an invariant whose `verification` is absent or outside
  `METHOD_LAYERS` (validation also refuses this; lint says it in plain words).
- orphan-acceptance-case: a milestone case (or failure case) that no coverage
  row links to a requirement.
- layer-without-cases (#676): a layer the milestone's risk, surfaces, visible behaviour or invariants
  demand, in which none of the milestone's cases is declared. approve-contract refuses it
  (`layer_without_cases`); lint says it before approval.
- case-no-tagged-test (`run(..., root)` / ``--repo`` only; best effort text grep): a milestone
  slug case that no ``@pytest.mark.case("<slug>")`` under the repo names (#659).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .testing_contracts import METHOD_LAYERS, WRITE_SURFACES, ZERO_HASH, contract_hash, layer_gap_message, layer_gaps

RULES = ('acceptance-not-checkable', 'requirement-no-negative-case', 'transition-no-failure-mode',
         'vague-term', 'invariant-no-method', 'orphan-acceptance-case', 'layer-without-cases')
NEGATIVE_WORD = re.compile(r'reject|den(y|ied|ies)|forbid|refus|invalid|unauthori[sz]ed|fail|error|negative|cross-tenant', re.I)
MUTATION_WORD = re.compile(r'\b(create[sd]?|updat\w*|delet\w*|persist\w*|approv\w*|submit\w*|transition\w*|writ(e|es|ten)|merg\w*|remov\w*)\b', re.I)
VAGUE_WORD = re.compile(r'\b(should|fast|quick(ly)?|user-friendly|robust|easy|easily|simple|secure|scalable|efficient(ly)?|'
                        r'seamless(ly)?|intuitive|reliabl[ey]|appropriate(ly)?|as needed)\b', re.I)
MEASURE = re.compile(r'\d|\b(within|at most|at least|p\d\d|percent|ms|seconds?|minutes?)\b|%', re.I)


class LintError(ValueError):
    pass


def _list(value):
    return value if isinstance(value, list) else []


def _dicts(value):
    return [x for x in _list(value) if isinstance(x, dict)]


def _key(value):
    """A hashable id, or None: lint skips values it cannot hash instead of failing."""
    return value if isinstance(value, (str, int)) and not isinstance(value, bool) else None


def _str(value):
    return value if isinstance(value, str) else ''


def _finding(rule, severity, path, message, fix):
    return {'rule': rule, 'severity': severity, 'path': path, 'message': message, 'fix': fix}


def lint(contract: dict) -> list[dict]:
    if not isinstance(contract, dict):
        raise LintError('contract must be a JSON object')
    out: list[dict] = []
    milestones = _dicts(contract.get('milestones'))
    coverage = _dicts(contract.get('coverage'))
    cases_of: dict = {}
    for row in coverage:
        cases_of.setdefault(_key(row.get('requirement_id')), set()).update(c for c in _list(row.get('case_ids')) if isinstance(c, str))
    covered = set().union(*cases_of.values()) if cases_of else set()
    failure_of_ms = {_key(m.get('id')): {c for c in _list(m.get('failure_case_ids')) if isinstance(c, str)} for m in milestones}
    ms_of_req: dict = {}
    for m in milestones:
        for rid in _list(m.get('requirements')):
            ms_of_req.setdefault(_key(rid), []).append(m)

    def mutation(text, ms):
        if any({x for x in _list(m.get('surfaces')) if isinstance(x, str)} & WRITE_SURFACES for m in ms):
            return 'schema'
        return 'keyword' if MUTATION_WORD.search(text) else None

    for i, req in enumerate(_dicts(contract.get('requirements'))):
        path, rid, text = f'$.requirements[{i}]', req.get('id'), _str(req.get('description'))
        kinds = {_key(a.get('kind')) for a in _dicts(req.get('assurance'))}
        if not kinds & {'scenario', 'gate'}:
            out.append(_finding('acceptance-not-checkable', 'warn', f'{path}.assurance',
                                f'{rid}: no scenario or gate assurance, only review or none',
                                'add a scenario (case id) or gate (command) assurance that a machine can run'))
        ms = ms_of_req.get(_key(rid), [])
        cases = cases_of.get(_key(rid), set())
        failures = set().union(*[failure_of_ms.get(_key(m.get('id')), set()) for m in ms]) if ms else set()
        negative = any(c in failures or NEGATIVE_WORD.search(c) for c in cases)
        if not negative:
            out.append(_finding('requirement-no-negative-case', 'warn', path,
                                f'{rid}: no covered case is a failure, refusal or authorization-negative case',
                                'add a case that shows the bad input or forbidden actor is refused and list it in failure_case_ids'))
        source = mutation(text, ms)
        if source and not (cases & failures):
            out.append(_finding('transition-no-failure-mode', 'warn', path,
                                f'{rid}: changes state (detected by {source}) but none of its cases is a failure case',
                                'add a failure_case_ids entry for what happens when the change cannot complete'))
        out.extend(_vague(text, f'{path}.description'))

    for i, inv in enumerate(_dicts(contract.get('invariants'))):
        path, iid, text = f'$.invariants[{i}]', inv.get('id'), _str(inv.get('statement'))
        if _key(inv.get('verification')) not in METHOD_LAYERS:
            out.append(_finding('invariant-no-method', 'warn', f'{path}.verification',
                                f'{iid}: no known verification method',
                                f'set verification to one of: {", ".join(sorted(METHOD_LAYERS))}'))
        ms = [m for m in milestones if m.get('id') in _list(inv.get('milestone_ids'))]
        source = mutation(text, ms)
        failures = set().union(*[failure_of_ms.get(_key(m.get('id')), set()) for m in ms]) if ms else set()
        if source and not failures:
            out.append(_finding('transition-no-failure-mode', 'warn', path,
                                f'{iid}: constrains a state change (detected by {source}) but its milestones have no failure case',
                                'add failure_case_ids to the constrained milestones'))
        out.extend(_vague(text, f'{path}.statement'))

    for i, m in enumerate(milestones):
        for field in ('case_ids', 'failure_case_ids'):
            for j, c in enumerate(_list(m.get(field))):
                if isinstance(c, str) and c not in covered:
                    out.append(_finding('orphan-acceptance-case', 'info', f'$.milestones[{i}].{field}[{j}]',
                                        f'{c}: case is linked to no requirement',
                                        'add it to a coverage row for the requirement it proves, or drop it'))
    for mid, layer, why in layer_gaps(contract):
        index = next((i for i, m in enumerate(milestones) if m.get('id') == mid), 0)
        out.append(_finding('layer-without-cases', 'warn', f'$.milestones[{index}].case_ids',
                            layer_gap_message(mid, layer, why),
                            f'add a case to {mid}.case_ids and to a coverage row with layer "{layer}", '
                            f'or change risk/surfaces on purpose (approve-contract refuses this contract)'))
    stated = contract.get('contract_sha256')
    if isinstance(stated, str) and stated and stated != ZERO_HASH and stated != contract_hash(contract):
        computed = contract_hash(contract)
        out.append(_finding('contract-hash-mismatch', 'warn', '$.contract_sha256',
                            f'stated hash {stated} differs from the computed hash {computed}; approve-contract refuses it',
                            f'set contract_sha256 to {computed} or to the all-zero placeholder'))
    return sorted(out, key=lambda f: (f['path'], f['rule'], f['message']))


def _vague(text: str, path: str) -> list[dict]:
    found = []
    for sentence in re.split(r'(?<=[.;!?])\s+|\n', text):
        match = VAGUE_WORD.search(sentence)
        if match and not MEASURE.search(sentence):
            found.append(_finding('vague-term', 'info', path, f'"{match.group(0)}" with no number or measure: {sentence.strip()[:80]}',
                                  'state a measurable bound (a number, unit or exact observable result)'))
    return found


def render_text(findings: list[dict]) -> str:
    lines = [f'{f["severity"]:4} {f["rule"]} {f["path"]}: {f["message"]}\n     fix: {f["fix"]}' for f in findings]
    lines.append(f'{len(findings)} finding(s); advice only, nothing blocks')
    return '\n'.join(lines)


_CASE_MARK = re.compile(r'''mark\.case\(\s*(?:"([^"]+)"|'([^']+)')''')
_SKIP_DIRS = {'.git', '.venv', 'venv', 'node_modules', '.worktrees', '__pycache__', '.tox', 'site-packages'}


def tagged_cases(root: Path) -> set[str]:
    """Case slugs any ``@pytest.mark.case("...")`` under `root` names (best effort, a text grep)."""
    found: set[str] = set()
    for path in Path(root).rglob('*.py'):
        if _SKIP_DIRS & set(path.relative_to(root).parts):
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            continue
        found.update(a or b for a, b in _CASE_MARK.findall(text))
    return found


def untagged_cases(contract: dict, root: Path) -> list[dict]:
    """Info findings for milestone slug cases no test under `root` is tagged with (#659). Advice only."""
    tagged = tagged_cases(root)
    out = []
    for i, m in enumerate(_dicts(contract.get('milestones'))):
        for j, c in enumerate(_list(m.get('case_ids'))):
            if isinstance(c, str) and '::' not in c and c not in tagged:
                out.append(_finding('case-no-tagged-test', 'info', f'$.milestones[{i}].case_ids[{j}]',
                                    f'{c}: no test under the repo is tagged @pytest.mark.case("{c}")',
                                    f'tag the test that proves it with @pytest.mark.case("{c}"); verification fails a case no test is tagged with'))
    return out


def run(path: Path, as_json: bool, root: Path | None = None) -> tuple[int, str]:
    """Return (exit code, stdout text). 0 for any findings, 2 for unreadable input.

    With `root`, also advise on milestone cases that no test under it is tagged with.
    """
    try:
        contract = json.loads(Path(path).read_text(encoding='utf-8'))
        findings = lint(contract)
        if root is not None:
            findings = sorted(findings + untagged_cases(contract, Path(root)),
                              key=lambda f: (f['path'], f['rule'], f['message']))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:  # backstop; LintError and JSONDecodeError are ValueErrors
        return 2, f'apipe spec lint: {exc}'
    if as_json:
        return 0, json.dumps({'findings': findings, 'count': len(findings)}, sort_keys=True, indent=2)
    return 0, render_text(findings)
