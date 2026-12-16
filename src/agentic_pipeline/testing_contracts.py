"""Small strict schema vocabulary for planner-owned testing contracts.

No schema inference or extra-field tolerance at this trust boundary. Validation
checks declarations, never certifies that a command or assertion actually ran.
"""
from __future__ import annotations

import re
import hashlib
import json
from pathlib import Path

from . import assets as _assets
from . import asvs as _asvs


class ContractError(ValueError):
    def __init__(self, code, field_path, expected_schema, provided):
        self.code = code
        self.field_path = field_path
        self.expected_schema = expected_schema
        self.provided_type = type(provided).__name__
        self.retryable = True
        self.required_action = ('re-plan the contract at the current schema_version; there is no automatic migration'
                                if code in ('MISSING_SCHEMA_VERSION', 'UNSUPPORTED_SCHEMA_VERSION')  # g0:allow:secrets #363 public refusal codes, not credentials
                                else 'correct the indicated field and resubmit the same contract')
        super().__init__(f'{code}: {field_path}: expected {expected_schema}; got {self.provided_type}')


class MissingSkillError(ContractError):
    """A testing skill that a strategy needs is in none of the places that can hold it."""

    def __init__(self, layer: str, tried: list[Path]) -> None:
        super().__init__('TESTING_SKILL_MISSING', '$.skills', f'testing-{layer}/SKILL.md', None)
        self.tried = [str(p) for p in tried]
        self.args = (f'TESTING_SKILL_MISSING: testing-{layer}/SKILL.md not found; looked at: {", ".join(self.tried)}',)


def skill_file(root: Path, layer: str) -> Path:
    """The ``testing-<layer>`` skill: the target's own ``skills/``, else the pipeline's (#666).

    The pipeline's skills come from its source checkout, or, in an installed wheel, from the copy the build
    packages under ``agentic_pipeline/assets/.claude/skills``. Nothing is found by walking up from the package.
    """
    rel = Path('skills') / f'testing-{layer}' / 'SKILL.md'
    tried = [Path(root) / rel]
    checkout = _assets.checkout_root()
    if checkout is not None:
        tried.append(checkout / rel)
    tried.append(_assets.package_data_dir() / '.claude' / rel)
    for path in tried:
        if path.is_file():
            return path
    raise MissingSkillError(layer, tried)


class _Optional(list):
    """Schema marker: key may be absent; if present it is a nonempty unique list."""


# Object fields are all required (except _Optional lists); no arbitrary keys. Lists are nonempty and unique.
ID = r'[A-Za-z][A-Za-z0-9_.:-]{0,127}'
CASE_ID = r'[A-Za-z][A-Za-z0-9_.:;-]{0,511}'
HASH = r'[0-9a-f]{64}'
SHA = r'[0-9a-f]{40}'
ZERO_HASH = '0' * 64


def contract_hash(contract: dict) -> str:
    """sha256 of the contract text without its ``contract_sha256`` field (#674).

    Canonical form: ``json.dumps(..., sort_keys=True, separators=(",", ":"))`` as UTF-8
    (``ensure_ascii`` default). ``approve-contract`` stores this value, never the file's own claim.
    Features approved before this change keep the hash they were approved with; no row is rewritten.
    """
    body = {k: v for k, v in contract.items() if k != 'contract_sha256'}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()

CORE_LAYERS = ('unit', 'integration', 'browser-e2e', 'bdd-acceptance', 'accessibility', 'visual-regression', 'security')
# Layers only an invariant's verification method can demand (#147); each has a testing-<layer> skill.
INVARIANT_LAYERS = ('property-based', 'concurrency', 'recovery', 'model-checking', 'infrastructure-experiment')
LAYERS = CORE_LAYERS + INVARIANT_LAYERS
HARNESS_CASE = 'owned-served-harness-proves-persistent-tenant-boundaries;browser-submission-persists-through-the-real-backend'
DB_CASE = 'evidence-controlled-engineering-delivery;real-postgresql-authorization-and-persistence-are-exercised'
SCHEMAS = {
    'requirement': {'id': ID, 'description': str, 'assurance': [{'kind': ('scenario', 'gate', 'review'), 'reference': str}]},
    'coverage': {'requirement_id': ID, 'case_ids': [CASE_ID], 'layer': LAYERS},
    'milestone': {'id': ID, 'requirements': [ID], 'case_ids': [CASE_ID]},
    'feature': {'id': ID, 'version': int, 'contract_sha256': HASH, 'requirements': ['requirement'], 'coverage': ['coverage'], 'milestones': ['milestone']},
    'strategy': {'milestone_id': ID, 'surfaces': [str], 'risk': ('low', 'high'), 'architecture': str,
                 'visible_behavior': bool, 'checks': [{'layer': LAYERS, 'skill_sha256': HASH, 'command_argv': [str],
                 'environment': str, 'case_ids': [CASE_ID], 'negative_controls': [str],
                 'invariant_ids': _Optional([ID])}]},
    'evidence': {'feature_id': ID, 'milestone_id': ID, 'repository': str, 'head_sha': SHA, 'dirty': bool,
                 'contract_sha256': HASH, 'harness_sha256': HASH, 'fixture_sha256': HASH,
                 'runner_sha256': HASH, 'run_id': ID, 'layer': LAYERS, 'environment': str,
                 'command_argv': [str], 'case_ids': [CASE_ID], 'exit_code': int,
                 'artifacts': [{'path': str, 'sha256': HASH}], 'skill_sha256': HASH},
}


def _validate(schema, value, path):
    if isinstance(schema, str) and schema in SCHEMAS:
        return _validate(SCHEMAS[schema], value, path)
    valid = True
    if isinstance(schema, dict):
        if type(value) is not dict:
            valid = False
        else:
            for key in sorted(k for k in set(schema) - set(value) if not isinstance(schema[k], _Optional)):
                raise ContractError('MISSING_FIELD', f'{path}.{key}', repr(schema[key]), None)
            for key in sorted(set(value) - set(schema)):
                raise ContractError('UNKNOWN_FIELD', f'{path}.{key}', 'no additional fields', value[key])
            for key, rule in schema.items():
                if key not in value:
                    continue
                _validate(rule, value[key], f'{path}.{key}')
    elif isinstance(schema, list):
        if type(value) is not list or not value:
            valid = False
        else:
            if len({repr(item) for item in value}) != len(value):
                raise ContractError('DUPLICATE', path, 'unique entries', value)
            for index, item in enumerate(value):
                _validate(schema[0], item, f'{path}[{index}]')
    elif isinstance(schema, tuple):
        valid = type(value) is str and value in schema
    elif isinstance(schema, str):
        valid = type(value) is str and re.fullmatch(schema, value) is not None
    else:
        valid = type(value) is schema
        if schema is str:
            valid = valid and bool(value.strip())
        if schema is int:
            valid = valid and value >= 0
    if not valid:
        raise ContractError('INVALID_FIELD', path, repr(schema), value)


def validate_contract(kind: str, document: dict) -> dict:
    if kind not in SCHEMAS:
        raise ContractError('UNKNOWN_SCHEMA', '$', repr(tuple(SCHEMAS)), kind)
    _validate(SCHEMAS[kind], document, '$')
    if kind == 'feature':
        if document['version'] < 1:
            raise ContractError('INVALID_FIELD', '$.version', 'positive version', document['version'])
        ids = {r['id'] for r in document['requirements']}
        covered = {c['requirement_id'] for c in document['coverage']}
        assigned = {r for m in document['milestones'] for r in m['requirements']}
        if ids != covered or ids != assigned or len(ids) != len(document['requirements']):
            raise ContractError('COVERAGE_GAP', '$.coverage', 'every unique requirement covered and assigned exactly by ID', document['coverage'])
        cases = {c for row in document['coverage'] for c in row['case_ids']}
        if cases != {c for m in document['milestones'] for c in m['case_ids']}:
            raise ContractError('CASE_GAP', '$.milestones', 'assigned cases equal covered cases', document['milestones'])
        for requirement in document['requirements']:
            selected = {c for row in document['coverage'] if row['requirement_id'] == requirement['id'] for c in row['case_ids']}
            if any(a['reference'] not in selected for a in requirement['assurance']):
                raise ContractError('COVERAGE_GAP', '$.coverage', 'assurance references selected case or gate IDs', requirement['assurance'])
    return document


SCHEMA_VERSION = 2
WRITE_SURFACES = frozenset({'db', 'api', 'auth', 'controller'})
# Closed vocabulary of invariant verification methods -> the test layer each one requires.
# 'gate' and 'review' are verified outside the test layers and add none; 'test' and 'property'
# are the original v2 names, kept as aliases of unit and property-based.
METHOD_LAYERS = {'test': 'unit', 'unit': 'unit', 'integration': 'integration', 'security': 'security',
                 'property': 'property-based', 'property-based': 'property-based',
                 'concurrency': 'concurrency', 'browser': 'browser-e2e', 'recovery': 'recovery',
                 'model-checking': 'model-checking', 'infrastructure-experiment': 'infrastructure-experiment',
                 'gate': None, 'review': None}
INVARIANT_METHODS = tuple(METHOD_LAYERS)
# Planning-output fields live beside the strict feature schema; the controller strips
# them before validate_contract('feature', ...) and checks them here instead.
PLANNING_FIELDS = ('schema_version', 'invariants', 'architecture_notes', 'asvs')
MILESTONE_PLANNING_FIELDS = ('failure_case_ids',)
INVARIANT_SCHEMA = {'id': ID, 'statement': str, 'verification': INVARIANT_METHODS,
                    'milestone_ids': [ID], 'case_ids': [CASE_ID]}


def _id_list(value, path):
    if type(value) is not list or len(set(map(repr, value))) != len(value):
        raise ContractError('INVALID_FIELD', path, 'list of unique ids', value)
    for index, item in enumerate(value):
        _validate(ID, item, f'{path}[{index}]')
    return value


def is_security_relevant(contract: dict) -> bool:
    """True when the contract must carry an ``asvs`` mapping (#364).

    Security-relevant means a milestone with surface ``auth``, or an invariant whose
    ``verification`` is ``security`` (the method that demands the security layer in
    METHOD_LAYERS). Surfaces ``api``, ``db`` and ``controller`` alone do not trigger
    it, and neither does the omitted-surface default (``controller``).
    """
    for m in contract.get('milestones', []):
        if type(m) is dict and 'auth' in (m.get('surfaces') or []):
            return True
    return any(type(i) is dict and i.get('verification') == 'security' for i in contract.get('invariants', []))


def asvs_case_links(contract: dict) -> dict[str, set[str]]:
    """Acceptance cases per mapped id, read from the contract's own links.

    Requirement ids resolve through ``coverage[].case_ids``, invariant ids through
    their own ``case_ids``. Keys are the requirement/invariant ids named in
    ``asvs.mappings``; an id with no case maps to an empty set.
    """
    decl = contract.get('asvs')
    rows = decl.get('mappings', []) if type(decl) is dict else []
    req_cases: dict[str, set[str]] = {}
    for cov in contract.get('coverage', []):
        if type(cov) is dict and type(cov.get('requirement_id')) is str and type(cov.get('case_ids')) is list:
            req_cases.setdefault(cov.get('requirement_id'), set()).update(c for c in cov['case_ids'] if type(c) is str)
    inv_cases = {i['id']: {c for c in i.get('case_ids') or [] if type(c) is str}
                 for i in contract.get('invariants', []) if type(i) is dict and type(i.get('id')) is str}
    out: dict[str, set[str]] = {}
    for row in rows if type(rows) is list else []:
        if type(row) is not dict:
            continue
        for rid in row.get('requirement_ids') if type(row.get('requirement_ids')) is list else []:
            if type(rid) is str:
                out[rid] = req_cases.get(rid, set())
        for iid in row.get('invariant_ids') if type(row.get('invariant_ids')) is list else []:
            if type(iid) is str:
                out[iid] = inv_cases.get(iid, set())
    return out


def asvs_mapped_case_ids(contract: dict) -> list[str]:
    """Sorted case ids of every requirement and invariant that ``asvs.mappings`` names."""
    return sorted(set().union(*asvs_case_links(contract).values()))


def validate_asvs_scope(contract: dict) -> list[str] | None:
    """Check the optional ``asvs`` declaration against the pinned ASVS list.

    Shape: ``{version, in_scope: [category], mappings: [{category,
    requirement_ids, invariant_ids, asvs_ids}]}``. Refuses a version other than
    the pinned one, unknown categories or ASVS ids, mappings outside the scope,
    unknown requirement/invariant ids and any in-scope category that no
    requirement or invariant maps to. Returns the in-scope categories (None when
    the contract declares no ASVS scope). This is coverage intent, not
    certification: it does not show the mapped cases pass.
    """
    if 'asvs' not in contract:
        return None
    decl = contract['asvs']
    if type(decl) is not dict or set(decl) != {'version', 'in_scope', 'mappings'}:
        raise ContractError('INVALID_FIELD', '$.asvs', 'object with exactly version, in_scope, mappings', decl)
    if decl['version'] != _asvs.PINNED_VERSION:
        raise ContractError('ASVS_VERSION_MISMATCH', '$.asvs.version', f'pinned ASVS version {_asvs.PINNED_VERSION}', decl['version'])  # g0:allow:secrets #148 public refusal code, not a credential
    try:
        known, known_ids = _asvs.categories(), _asvs.requirement_ids()
    except _asvs.AsvsError as exc:
        raise ContractError('ASVS_DATA_UNVERIFIED', '$.asvs', f'verified pinned ASVS data ({exc})', None) from exc  # g0:allow:secrets #148 public refusal code, not a credential
    scope = _id_list(decl['in_scope'], '$.asvs.in_scope')
    if not scope:
        raise ContractError('INVALID_FIELD', '$.asvs.in_scope', 'nonempty list of ASVS categories', scope)
    for cat in scope:
        if cat not in known:
            raise ContractError('ASVS_UNKNOWN_CATEGORY', '$.asvs.in_scope', 'category of pinned ASVS 5.0.0', cat)  # g0:allow:secrets #148 public refusal code, not a credential
    if type(decl['mappings']) is not list:
        raise ContractError('INVALID_FIELD', '$.asvs.mappings', 'list of mappings', decl['mappings'])
    req_ids = {r['id'] for r in contract.get('requirements', []) if type(r) is dict and 'id' in r}
    inv_ids = {i['id'] for i in contract.get('invariants', []) if type(i) is dict and 'id' in i}
    mapped = set()
    links = asvs_case_links(contract)
    for index, row in enumerate(decl['mappings']):
        path = f'$.asvs.mappings[{index}]'
        if type(row) is not dict or set(row) != {'category', 'requirement_ids', 'invariant_ids', 'asvs_ids'}:
            raise ContractError('INVALID_FIELD', path, 'object with exactly category, requirement_ids, invariant_ids, asvs_ids', row)
        if row['category'] not in known:
            raise ContractError('ASVS_UNKNOWN_CATEGORY', f'{path}.category', 'category of pinned ASVS 5.0.0', row['category'])  # g0:allow:secrets #148 public refusal code, not a credential
        if row['category'] not in scope:
            raise ContractError('ASVS_OUT_OF_SCOPE', f'{path}.category', 'a category listed in asvs.in_scope', row['category'])  # g0:allow:secrets #148 public refusal code, not a credential
        reqs = _id_list(row['requirement_ids'], f'{path}.requirement_ids')
        invs = _id_list(row['invariant_ids'], f'{path}.invariant_ids')
        for rid in reqs:
            if rid not in req_ids:
                raise ContractError('UNKNOWN_REQUIREMENT', f'{path}.requirement_ids', 'declared requirement ids', rid)
        for iid in invs:
            if iid not in inv_ids:
                raise ContractError('UNKNOWN_INVARIANT', f'{path}.invariant_ids', 'declared invariant ids', iid)
        for mid in (*reqs, *invs):
            if not links.get(mid):
                raise ContractError('ASVS_MAPPING_NO_CASE', f'{path}', f'an acceptance case covering mapped id {mid}', mid)  # g0:allow:secrets #364 public refusal code, not a credential
        for aid in _id_list(row['asvs_ids'], f'{path}.asvs_ids'):
            if aid not in known_ids:
                raise ContractError('ASVS_UNKNOWN_ID', f'{path}.asvs_ids', 'requirement id of pinned ASVS 5.0.0', aid)  # g0:allow:secrets #148 public refusal code, not a credential
            if aid != row['category'] and not aid.startswith(row['category'] + '.'):
                raise ContractError('ASVS_ID_OUTSIDE_CATEGORY', f'{path}.asvs_ids', f'id under {row["category"]}', aid)  # g0:allow:secrets #148 public refusal code, not a credential
        if reqs or invs:
            mapped.add(row['category'])
    for cat in scope:
        # a mapped section also covers its chapter, never the reverse
        if cat not in mapped and not any(m.startswith(cat + '.') for m in mapped):
            raise ContractError('ASVS_UNMAPPED_CATEGORY', '$.asvs.in_scope', 'unmapped in-scope ASVS category: map a requirement or invariant to it', cat)  # g0:allow:secrets #148 public refusal code, not a credential
    return list(scope)


def validate_planning_outputs(contract: dict) -> None:
    """Refuse contracts whose risk, invariants or failure paths are not declared.

    Declarations only: this does not certify that a covering case exists in the
    repository or passes. No migration: any schema_version other than the current
    one is refused, so in-flight contracts must be re-planned.
    """
    version = contract.get('schema_version')
    if 'schema_version' not in contract:
        raise ContractError('MISSING_SCHEMA_VERSION', '$.schema_version', f'schema_version == {SCHEMA_VERSION}', None)  # g0:allow:secrets #147 public refusal code, not a credential
    if type(version) is not int or version != SCHEMA_VERSION:
        raise ContractError('UNSUPPORTED_SCHEMA_VERSION', '$.schema_version', f'schema_version == {SCHEMA_VERSION}; no automatic migration', version)  # g0:allow:secrets #147 public refusal code, not a credential
    if 'architecture_notes' in contract:
        _validate([str], contract['architecture_notes'], '$.architecture_notes')
    milestones = {m['id']: m for m in contract['milestones']}
    invariants = contract.get('invariants', [])
    if 'invariants' in contract and (type(invariants) is not list or not invariants):
        raise ContractError('INVALID_FIELD', '$.invariants', 'nonempty list of invariants', invariants)
    seen = set()
    guarded = set()
    for index, inv in enumerate(invariants):
        path = f'$.invariants[{index}]'
        if type(inv) is dict and 'case_ids' in inv and inv['case_ids'] == []:
            raise ContractError('INVARIANT_UNCOVERED', f'{path}.case_ids', 'at least one covering case', inv['case_ids'])
        _validate(INVARIANT_SCHEMA, inv, path)
        if inv['id'] in seen:
            raise ContractError('DUPLICATE', f'{path}.id', 'unique invariant id', inv['id'])
        seen.add(inv['id'])
        allowed = set()
        for mid in inv['milestone_ids']:
            if mid not in milestones:
                raise ContractError('UNKNOWN_MILESTONE', f'{path}.milestone_ids', 'declared milestone ids', mid)
            allowed |= set(milestones[mid].get('case_ids') or [])
            guarded.add(mid)
        if not set(inv['case_ids']) <= allowed:
            raise ContractError('INVARIANT_UNCOVERED', f'{path}.case_ids', 'cases assigned to the constrained milestones', inv['case_ids'])
    for mid, m in milestones.items():
        path = f'$.milestones[{mid}]'
        # Effective values: the controller defaults an omitted risk to high and omitted surfaces to controller.
        risk = m.get('risk', 'high')
        surfaces = m.get('surfaces', ['controller'])
        if risk == 'high' and mid not in guarded:
            raise ContractError('HIGH_RISK_NO_INVARIANT', f'{path}.risk', 'an invariant naming this high-risk milestone', mid)
        failure = m.get('failure_case_ids')
        if failure is not None:
            _validate([CASE_ID], failure, f'{path}.failure_case_ids')
            if not set(failure) <= set(m.get('case_ids') or []):
                raise ContractError('FAILURE_CASE_UNASSIGNED', f'{path}.failure_case_ids', 'subset of milestone case_ids', failure)  # g0:allow:secrets #147 public refusal code, not a credential
        if set(surfaces or []) & WRITE_SURFACES and not failure:
            raise ContractError('NO_FAILURE_PATH_CASE', f'{path}.failure_case_ids', 'failure-path case for mutation/write surface', failure)  # g0:allow:secrets #147 public refusal code, not a credential
    if 'asvs' not in contract and is_security_relevant(contract):
        raise ContractError('ASVS_MAPPING_REQUIRED', '$.asvs', 'asvs mapping for a contract with an auth surface or a security invariant', None)  # g0:allow:secrets #364 public refusal code, not a credential
    validate_asvs_scope(contract)
    for mid, layer, why in layer_gaps(contract):
        raise ContractError('layer_without_cases', f'$.milestones[{mid}].case_ids', layer_gap_message(mid, layer, why), None)


def require_boundary(required: str, observed: str) -> None:
    if required != observed:
        raise ContractError('BOUNDARY_MISMATCH', '$.environment', required, observed)


def admit_check(check: dict, observed: dict) -> None:
    """Compare independently observed results, not a worker's verified flag.

    This check is necessary, not sufficient: the executor must own the observed
    object and separately read report/artifact bytes and verify frozen provenance.
    """
    for field in ('layer', 'environment', 'skill_sha256'):
        if observed.get(field) != check[field]:
            raise ContractError('BOUNDARY_MISMATCH', f'$.{field}', check[field], observed.get(field))
    if not set(check['case_ids']).issubset(set(observed.get('case_ids', []))):
        raise ContractError('MISSING_REQUIRED', '$.case_ids', repr(check['case_ids']), observed.get('case_ids'))
    if observed.get('measurement') != 'measured' or type(observed.get('exit_code')) is not int or observed['exit_code'] != 0:
        raise ContractError('NOT_MEASURED_OR_FAILED', '$.measurement', 'measured successful execution', observed.get('measurement'))  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum


def invariant_layers(invariants, milestone: str) -> dict:
    """Map layer -> sorted invariant ids that demand it, for invariants constraining `milestone`.

    Refuses unknown verification methods (closed vocabulary, METHOD_LAYERS).
    """
    demanded: dict = {}
    for index, inv in enumerate(invariants or []):
        _validate(INVARIANT_SCHEMA, inv, f'$.invariants[{index}]')
        if milestone not in inv['milestone_ids']:
            continue
        layer = METHOD_LAYERS[inv['verification']]
        if layer is not None:
            demanded.setdefault(layer, set()).add(inv['id'])
    return {layer: sorted(ids) for layer, ids in demanded.items()}


def invariant_layer_argv(layer: str) -> list[str]:
    """The one trusted command of an invariant-driven layer (a pytest marker run)."""
    if layer not in INVARIANT_LAYERS:
        raise ContractError('UNKNOWN_LAYER', '$.layer', 'an invariant layer', layer)
    return ['uv', 'run', 'pytest', 'tests', '-q', '-m', layer]


_CASE_NODE = re.compile(r'([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)::([A-Za-z_][A-Za-z0-9_]*)')


def case_pytest_node(case_id: str, worktree: Path) -> str:
    """Map a contract case id `pkg.mod::test_name` to the pytest node `pkg/mod.py::test_name` (#656).

    Refuses with UNMAPPABLE_CASE, naming the case, when the id has no module::test shape or
    the test file does not exist in `worktree`; a plan never silently drops a case.
    """
    match = _CASE_NODE.fullmatch(case_id) if isinstance(case_id, str) else None
    if match is None:
        raise ContractError('UNMAPPABLE_CASE', '$.case_ids', f'case {case_id!r} as dotted.module::test_name', case_id)
    rel = match.group(1).replace('.', '/') + '.py'
    if not (Path(worktree) / rel).is_file():
        raise ContractError('UNMAPPABLE_CASE', '$.case_ids', f'case {case_id!r} to an existing test file ({rel})', case_id)
    return f'{rel}::{match.group(2)}'


_CASE_SLUG = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.;-]*')
CASE_PLUGIN = 'apipe_cases'
#: holds only apipe_cases.py (stdlib + pytest), so putting it on PYTHONPATH cannot shadow target modules
CASE_PLUGIN_DIR = Path(__file__).resolve().parent / 'pytest_plugin'


def case_layers(contract: dict | None) -> dict[str, str]:
    """Case id -> the layer its `coverage` entry declares (the first declaration wins)."""
    out: dict[str, str] = {}
    for row in (contract or {}).get('coverage') or []:
        if isinstance(row, dict) and isinstance(row.get('layer'), str):
            for case in row.get('case_ids') or []:
                if isinstance(case, str):
                    out.setdefault(case, row['layer'])
    return out


def case_layer_sets(contract: dict | None) -> dict[str, list[str]]:
    """Case id -> every layer a `coverage` row declares it in, in order (#676)."""
    out: dict[str, list[str]] = {}
    for row in (contract or {}).get('coverage') or []:
        if isinstance(row, dict) and isinstance(row.get('layer'), str):
            for case in row.get('case_ids') or []:
                if isinstance(case, str) and row['layer'] not in out.setdefault(case, []):
                    out[case].append(row['layer'])
    return out


def case_run_layers(case: str, declared: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """The layers a case runs in, given the layers its coverage rows name (#682).

    The one rule `layer_gaps` (approval) and `bind_milestone_cases` (verification) share. A slug runs in each
    declared layer (none: no layer, the binder refuses it). A `dotted.module::test` node runs in each declared
    layer, and in `unit` when no row names a layer for it.
    """
    names = [declared] if isinstance(declared, str) else list(declared or [])
    if '::' in case and not names:
        return ['unit']
    return names


def bind_milestone_cases(strategy: dict, case_ids: list[str], worktree: Path,
                         layers: dict[str, str | list[str]] | None = None) -> dict:
    """The strategy with the milestone's own cases run, each in the check of its layer (#656, #659, #676, #682).

    A case runs in the check of each layer `layers` (see `case_layer_sets`; `case_layers` gives one) lists
    for it (`case_run_layers`). A `dotted.module::test` id is a pytest node: with no declared layer it runs in
    the unit check (first check if no unit); one whose declared layers have no check refuses with UNMAPPABLE_CASE.
    A slug is selected by the `apipe_cases` plugin (`--case`), which fails the run for a slug no test is tagged
    with. A slug with no layer, or no layer with a check, refuses with UNMAPPABLE_CASE naming it.
    A check given both nodes and slugs runs one pytest argv with both.
    A check no case reaches refuses with `layer_without_cases`: it would run a default case of the pipeline.
    A bound check keeps its layer and environment; its argv becomes one pytest run of its cases and
    its case ids those cases. Other checks keep their commands, so per-layer diagnosis is unchanged.
    pytest exits 4/5 for a node it cannot find or collect, which fails the check.
    """
    checks = [dict(c) for c in strategy.get('checks') or []]
    if not checks:
        return strategy
    layers = layers or {}
    case_ids = list(case_ids or [])
    unit = next((i for i, c in enumerate(checks) if c.get('layer') == 'unit'), 0)
    per_check: dict[int, list[str]] = {}
    for case in case_ids:
        if isinstance(case, str) and '::' in case:
            case_pytest_node(case, worktree)  # refuses an unmappable node now, naming it
            declared = case_run_layers(case, layers.get(case))
            if declared == ['unit'] and not layers.get(case):
                indexes = [unit]
            else:
                indexes = [i for i, c in enumerate(checks) if c.get('layer') in declared]
                if not indexes:
                    raise ContractError('UNMAPPABLE_CASE', '$.checks', f'a {declared[0]!r} check for case {case!r}', case)
        else:
            if not isinstance(case, str) or not _CASE_SLUG.fullmatch(case):
                raise ContractError('UNMAPPABLE_CASE', '$.case_ids', f'case {case!r} as dotted.module::test_name or a case slug', case)
            declared = case_run_layers(case, layers.get(case))
            if not declared:
                raise ContractError('UNMAPPABLE_CASE', '$.coverage', f'case {case!r} with a coverage layer', case)
            indexes = [i for i, c in enumerate(checks) if c.get('layer') in declared]
            if not indexes:
                raise ContractError('UNMAPPABLE_CASE', '$.checks', f'a {declared[0]!r} check for case {case!r}', case)
        for index in indexes:
            per_check.setdefault(index, []).append(case)
    # #676: a check with no case would run the pipeline's own default command (DB_CASE, HARNESS_CASE, tests/v2),
    # which proves nothing about the target. Approval refuses the contract; this refuses a stored one. A check
    # whose command was set by someone else (not `default_layer_argv`) keeps it.
    for index, check in enumerate(checks):
        layer = check.get('layer')
        if (index not in per_check and layer not in INVARIANT_LAYERS and isinstance(layer, str)
                and layer in LAYERS
                and (check.get('command_argv') == default_layer_argv(layer)
                     or (layer == 'bdd-acceptance'
                         and check.get('command_argv') in [list(a) for a in BDD_RUNNER_ARGV.values()]))):
            raise ContractError('layer_without_cases', '$.checks',
                                f"a case of this milestone in layer {check.get('layer')!r}; the strategy demands "
                                f"that layer and the contract gives it none", None)
    # The target's own environment runs the tests (its dependencies must import); only the case plugin's
    # directory, which holds nothing else, reaches the child, through `env` because scrub_verifier_env
    # drops PYTHON*. `env` is POSIX: belt verification is Linux-only (#276), so no Windows support here.
    base = ['env', f'PYTHONPATH={CASE_PLUGIN_DIR}', 'uv', 'run', '--project', str(worktree), 'python', '-m', 'pytest']
    for index, cases in per_check.items():
        if any('::' not in c for c in cases):
            argv = [*base, '-p', CASE_PLUGIN, '-q']
            for c in cases:
                argv += ['--case', case_pytest_node(c, worktree) if '::' in c else c]
        else:
            argv = [*base, '-q', *(case_pytest_node(c, worktree) for c in cases)]
        checks[index]['command_argv'] = argv
        checks[index]['case_ids'] = list(cases)
    return {**strategy, 'checks': checks}


def demanded_layers(surfaces: list[str], risk: str, visible_behavior: bool,
                    invariant_demand: dict | None = None) -> dict[str, list[str]]:
    """Layer -> why it is demanded (risk, surfaces, visible behaviour, invariants) for one milestone (#676).

    `invariant_demand` is what `invariant_layers` returns. The one place that decides which layers a
    milestone needs; `resolve_strategy` builds its checks from it and approval refuses a layer with no case.
    """
    surfaces = list(surfaces or [])
    why: dict[str, list[str]] = {'unit': ['every milestone']}
    for s in surfaces:
        if s in WRITE_SURFACES:
            why.setdefault('integration', []).append(f'surface {s}')
    if 'bdd' in surfaces:
        why['bdd-acceptance'] = ['surface bdd']
    for layer in ('browser-e2e', 'accessibility', 'visual-regression'):
        if 'ui' in surfaces:
            why.setdefault(layer, []).append('surface ui')
        if visible_behavior:
            why.setdefault(layer, []).append('visible behaviour')
    if risk == 'high':
        why.setdefault('security', []).append('risk high')
    for s in surfaces:
        if s in ('db', 'auth'):
            why.setdefault('security', []).append(f'surface {s}')
    for layer, ids in (invariant_demand or {}).items():
        why.setdefault(layer, []).extend(f'invariant {i}' for i in ids)
    return why


def layer_gaps(contract: dict) -> list[tuple[str, str, list[str]]]:
    """(milestone id, layer, reasons) for each demanded layer in which the milestone has no case (#676).

    A case is in a layer when its coverage row says so; a `module::test` id with no coverage layer is a unit case
    (`case_run_layers`, shared with `bind_milestone_cases`); an invariant-driven layer (a marker run) is met by the demanding
    invariant's cases. Tolerant of malformed input: what it cannot read is skipped, validation refuses it.
    """
    layers_of = case_layer_sets(contract)
    invariants = [i for i in (contract.get('invariants') or []) if isinstance(i, dict)]
    out = []
    for m in contract.get('milestones') or []:
        if not isinstance(m, dict) or not isinstance(m.get('id'), str):
            continue
        surfaces = m.get('surfaces', ['controller'])
        if not isinstance(surfaces, list) or not surfaces or not all(isinstance(s, str) for s in surfaces):
            continue
        try:
            inv_demand = invariant_layers(invariants, m['id'])
        except (ContractError, KeyError, TypeError):
            continue
        cases = [c for c in (m.get('case_ids') or []) if isinstance(c, str)]
        for layer, why in demanded_layers(surfaces, m.get('risk', 'high'), bool(m.get('visible_behavior', False)),
                                          inv_demand).items():
            have = {c for c in cases if layer in case_run_layers(c, layers_of.get(c))}
            if layer in INVARIANT_LAYERS:
                have |= {c for i in invariants if i.get('id') in inv_demand.get(layer, []) for c in i.get('case_ids') or []}
            if not have:
                out.append((m['id'], layer, list(dict.fromkeys(why))))
    return out


def layer_gap_message(milestone: str, layer: str, why: list[str]) -> str:
    return (f'milestone {milestone} demands the {layer} layer ({", ".join(why)}) but none of its case_ids is in that '
            f'layer: add a case to {milestone}.case_ids and to a coverage row with layer "{layer}", or change '
            f'{milestone} risk/surfaces/invariants deliberately')


#: The command a target's declared `conventions.bdd_runner` (manifest, #536) gives the bdd-acceptance layer.
#: The runner reads its feature paths from its own config; `auto`, `other`, `none` and an undeclared runner
#: have no portable argv, so they keep the pipeline's own harness (this repo).
BDD_RUNNER_ARGV = {
    'cucumber-js': ['pnpm', 'exec', 'cucumber-js'],
    'pytest-bdd': ['uv', 'run', 'pytest', '-q'],
    'reqnroll': ['dotnet', 'test'],
}


def default_layer_argv(layer: str, bdd_runner: str | None = None) -> list[str]:
    """The command `resolve_strategy` gives a layer before any contract case is bound to it.

    It runs the pipeline's own cases (tests/v2, DB_CASE, HARNESS_CASE), which say nothing about a target.
    A target that declares a `bdd_runner` gets that runner's argv for `bdd-acceptance` instead (#418).
    """
    if layer == 'bdd-acceptance' and bdd_runner in BDD_RUNNER_ARGV:
        return list(BDD_RUNNER_ARGV[bdd_runner])
    if layer == 'unit':
        return ['uv', 'run', 'pytest', 'tests/v2', '-q']
    if layer in INVARIANT_LAYERS:
        return invariant_layer_argv(layer)
    return ['uv', 'run', 'python', '-m', 'agentic_pipeline.acceptance_executor'] + (['--db'] if layer in {'integration', 'security'} else [])


def resolve_strategy(root: Path, milestone: str, surfaces: list[str], risk: str,
                     architecture: str, visible_behavior: bool, invariants: list | None = None,
                     bdd_runner: str | None = None) -> tuple[dict, dict]:
    """Resolve required layers and load candidate skill text, not installed copies.

    `bdd_runner` is the target manifest's `conventions.bdd_runner`; see `default_layer_argv`.

    `invariants` is the contract's invariant list; the layer named by the verification
    method of each invariant on this milestone is unioned with the risk/surface layers.
    """
    if not surfaces or set(surfaces) - {'domain', 'db', 'api', 'ui', 'bdd', 'auth', 'controller'}:
        raise ContractError('UNKNOWN_SURFACE', '$.surfaces', 'known changed surfaces', surfaces)
    demanded = invariant_layers(invariants, milestone)
    layers = set(demanded_layers(surfaces, risk, visible_behavior, demanded))
    skills = {}
    for layer in ['foundations', *sorted(layers)]:
        path = skill_file(root, layer)
        text = path.read_text()
        for section in ('Applicability', 'Repository tooling and fixtures', 'Assertion strength and negative paths',
                        'Isolation and cleanup', 'Required evidence', 'Forbidden shortcuts', 'Deterministic gate'):
            if f'## {section}' not in text:
                raise ContractError('INVALID_SKILL', str(path), section, text)
        skills[layer] = text
    environments = {'unit': 'python-unit', 'integration': 'postgresql-rls', 'browser-e2e': 'real-served-browser',
                    'bdd-acceptance': 'cucumber', 'accessibility': 'served-ax-keyboard',
                    'visual-regression': 'reviewed-visual-baseline', 'security': 'postgresql-rls',
                    'property-based': 'python-property', 'concurrency': 'concurrent-interleaving',
                    'recovery': 'crash-restart', 'model-checking': 'bounded-model-checker',
                    'infrastructure-experiment': 'disposable-infrastructure'}
    def _argv(layer):
        return default_layer_argv(layer, bdd_runner)

    def _cases(layer):
        if layer in INVARIANT_LAYERS:
            return sorted({c for inv in invariants if inv['id'] in demanded[layer] for c in inv['case_ids']})
        return ['tests.v2.test_testing_contracts::test_evidence_cannot_substitute_weaker_layers_or_environments'] if layer == 'unit' else [DB_CASE if layer in {'integration', 'security'} else HARNESS_CASE]

    checks = [{'layer': layer, 'skill_sha256': hashlib.sha256(skills[layer].encode()).hexdigest(),
               'command_argv': _argv(layer),
               'environment': environments[layer],
               'case_ids': _cases(layer),
               'negative_controls': ['missing-persistence', 'broken-authorization'] if layer in {'integration', 'security', 'bdd-acceptance'} else ['preview' if layer == 'browser-e2e' else 'missing-required-measurement'],
               **({'invariant_ids': demanded[layer]} if layer in demanded else {})}
              for layer in sorted(layers)]
    strategy = {'milestone_id': milestone, 'surfaces': surfaces, 'risk': risk, 'architecture': architecture,
                'visible_behavior': visible_behavior, 'checks': checks}
    validate_contract('strategy', strategy)
    return strategy, skills
