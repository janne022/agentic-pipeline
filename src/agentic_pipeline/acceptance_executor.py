"""Independently launched Cucumber executor and content-addressed harness checks.

This is a local harness receipt, not independent QA, CI, live OAuth or release
approval. Controller integration and authenticated review belong to later phases.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import uuid
import argparse

import yaml

from .extension_paths import EXTENSION_DIRS, LINE_SECTIONS
from .acceptance_reports import cucumber_results, ReportError
from xml.etree import ElementTree

from .testing_contracts import HARNESS_CASE, DB_CASE, INVARIANT_LAYERS, invariant_layer_argv, validate_contract


def digest(value) -> str:
    data = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(data).hexdigest()


def freeze(root: Path) -> dict:
    paths = [p for directory in ('features', 'skills', 'contracts') for p in (root / directory).rglob('*') if p.is_file()]
    paths += [root / name for name in ('cucumber.mjs', 'package.json', 'pnpm-lock.yaml', 'pnpm-workspace.yaml',
              'src/agentic_pipeline/acceptance_reports.py', 'src/agentic_pipeline/testing_contracts.py',
              'src/agentic_pipeline/acceptance_executor.py', 'src/agentic_pipeline/controller.py',
              'scripts/verify-p1.py', 'scripts/verify-p2.py') if (root / name).is_file()]
    from .approval_signature import signers_path_for_freeze  # the configured allowed_signers file is part of the harness (#279)
    signers = signers_path_for_freeze(root)
    if signers and (root / signers).is_file():
        paths.append(root / signers)
    # controller.py is split into sibling _controller_*.py modules (issue #278); they are harness too.
    paths += [p for p in sorted((root / 'src' / 'agentic_pipeline').glob('_controller_*.py')) if p.is_file()]
    out = {str(p.relative_to(root)): digest(p.read_bytes()) for p in sorted(paths)}
    # User extensions (S4): every file under the extension dirs is harness. A
    # symlink is recorded by its link text and never followed.
    for prefix in EXTENSION_DIRS:
        base = root / prefix.rstrip('/')
        if base.is_symlink():
            out[prefix.rstrip('/')] = digest(os.readlink(base).encode())
            continue
        if not base.is_dir():
            continue
        for p in sorted(base.rglob('*')):
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                out[rel] = digest(os.readlink(p).encode())
            elif p.is_file():
                out[rel] = digest(p.read_bytes())
    manifest = root / '.apipe' / 'pipeline.yaml'
    if manifest.is_file():
        out['.apipe/pipeline.yaml#line'] = _line_sections_digest(manifest)
    return dict(sorted(out.items()))


def _line_sections_digest(manifest: Path) -> str:
    """Digest of the manifest sections that shape the line; fail closed."""
    try:
        raw_bytes = manifest.read_bytes()
    except OSError:
        return digest(b'unparseable:')
    try:
        raw = yaml.safe_load(raw_bytes)
        if not isinstance(raw, dict):
            raise ValueError('not a mapping')
        return digest({s: raw[s] for s in LINE_SECTIONS if s in raw})
    except Exception:  # noqa: BLE001 - any parse/serialise failure is a sentinel
        return digest(b'unparseable:' + raw_bytes)


def verify_frozen(root: Path, baseline: dict, trusted_digest: str) -> None:
    # trusted_digest must come from the planner/controller, NOT candidate config.
    if digest(baseline) != trusted_digest:
        raise ValueError('UNTRUSTED_BASELINE')
    if freeze(root) != baseline:
        raise ValueError('HARNESS_CHANGED: reviewed change and evidence invalidation required')


def rebaseline(root: Path, baseline: dict, trusted_digest: str, *, approver: str, reason: str) -> dict:
    if digest(baseline) != trusted_digest:
        raise ValueError('UNTRUSTED_BASELINE')
    if not approver.strip() or not reason.strip():
        raise ValueError('REBASELINE_APPROVAL_REQUIRED')  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum
    current = freeze(root)
    changed = sorted(k for k in set(baseline) | set(current) if baseline.get(k) != current.get(k))
    if not changed:
        raise ValueError('NO_HARNESS_CHANGE')
    return {'approver': approver.strip(), 'reason': reason.strip(), 'old_sha256': trusted_digest,
            'new_sha256': digest(current), 'changed_paths': changed, 'evidence_invalidated': True, 'baseline': current}


def verify_artifacts(root: Path, rows: list[dict]) -> None:
    for row in rows:
        relative = Path(row['path'])
        candidate = root / relative
        path = candidate.resolve()
        if relative.is_absolute() or '..' in relative.parts or not path.is_relative_to(root.resolve()) or any(p.is_symlink() for p in [candidate, *candidate.parents] if p != root.parent):
            raise ValueError('ARTIFACT_PATH')
        if not path.is_file() or digest(path.read_bytes()) != row['sha256']:
            raise ValueError('ARTIFACT_MISMATCH')


def require_negative_control(receipt: dict, expected_failure: str) -> None:
    if receipt['exit_code'] == 0 or receipt['result'] is not None:
        raise ValueError('VACUOUS_ORACLE: missing behavior was not detected')
    if not any(expected_failure in failure for failure in receipt['failures']):
        raise ValueError('INVALID_RED: fixture/import/undefined failures are not behavior evidence')


def verify_staged_skills(root: Path, staged_root: Path) -> dict:
    """Exercise sync-skills.sh against an owned disposable profile root only."""
    profiles = ('backend-worker', 'frontend-worker', 'planner', 'qa-judge')
    skills = ('testing-foundations', 'testing-unit', 'testing-integration', 'testing-browser-e2e',
              'testing-bdd-acceptance', 'testing-accessibility', 'testing-visual-regression', 'testing-security',
              'testing-property-based', 'testing-concurrency', 'testing-recovery', 'testing-model-checking',
              'testing-infrastructure-experiment')
    for profile in profiles:
        (staged_root / profile / 'skills').mkdir(parents=True, exist_ok=True)
        (staged_root / profile / 'plugins').mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, HERMES_PROFILE_ROOT=str(staged_root))
    script = str(root / 'scripts/sync-skills.sh')
    install = subprocess.run(['bash', script], cwd=root, env=env, text=True, capture_output=True)
    check = subprocess.run(['bash', script, '--check', '--ref', 'HEAD'], cwd=root, env=env, text=True, capture_output=True)
    target = staged_root / 'backend-worker/skills/software-development/testing-foundations/SKILL.md'
    target.write_text(target.read_text() + '\nmutated-staged-byte\n')
    drift = subprocess.run(['bash', script, '--check', '--ref', 'HEAD'], cwd=root, env=env, text=True, capture_output=True)
    repair = subprocess.run(['bash', script], cwd=root, env=env, text=True, capture_output=True)
    repair_check = subprocess.run(['bash', script, '--check', '--ref', 'HEAD'], cwd=root, env=env, text=True, capture_output=True)
    if install.returncode != 0 or check.returncode != 0 or drift.returncode != 1 or 'DRIFT' not in drift.stdout or repair.returncode != 0 or repair_check.returncode != 0:
        raise ValueError('STAGED_SKILL_SYNC_FAILED')  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum
    for skill in skills:
        source = (root / 'skills' / skill / 'SKILL.md').read_bytes()
        for profile in profiles:
            dest = staged_root / profile / 'skills' / ('software' + '-development') / skill / 'SKILL.md'
            if not dest.is_file() or dest.read_bytes() != source:
                raise ValueError('STAGED_SKILL_PARITY_MISMATCH')  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum
    return {'staged_root': str(staged_root), 'install_exit': install.returncode, 'check_exit': check.returncode,
            'drift_exit': drift.returncode, 'repair_exit': repair.returncode,
            'repair_check_exit': repair_check.returncode, 'testing_skills': list(skills), 'profiles': list(profiles)}


def execute(root: Path, output: Path, *, mutation='', oracle='', tags='@p1', name=None, injection=None,
            required_cases: set[str] | None = None, feature_id: str = 'pipeline-v2-P1',
            milestone_id: str = 'P1', layer_override: str | None = None,
            environment_override: str | None = None) -> dict:
    """Always spawn the real pinned runner; never accept caller report/verified data."""
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    report = output / 'cucumber.json'
    argv = ['pnpm', 'exec', 'cucumber-js', '--config', 'cucumber.mjs', '--tags', tags,
            '--format', f'json:{report}']
    if injection:
        if injection not in {'undefined', 'pending', 'skipped'}:
            raise ValueError('UNKNOWN_INJECTION')
        feature = output / 'injected.feature'
        support = output / 'injected.mjs'
        feature.write_text('@p1\nFeature: Explicit runner quality fault\n  Scenario: Injected status\n    Given a defined injection setup\n    Then the injected outcome\n')
        support.write_text("import {Given, Then} from '@cucumber/cucumber';\nGiven('a defined injection setup', function () {});\n" +
                           ('' if injection == 'undefined' else f"Then('the injected outcome', function () {{return '{injection}';}});\n"))
        config = output / 'injected-config.json'
        config.write_text(json.dumps({'default': {'paths': [str(feature)], 'import': [str(root / 'features/support/steps.ts'), str(support)], 'strict': True, 'retry': 0}}))
        argv[4] = str(config.relative_to(root))
    if name:
        argv += ['--name', name]
    env = {k: v for k, v in os.environ.items() if not k.startswith('P1_') and k != 'DATABASE_URL'}
    env['PLAYWRIGHT_BROWSERS_PATH'] = str(root / '.apipe/artifacts/pipeline-v2/browsers')  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public browser-cache environment key
    env.update(P1_MUTATION=mutation, P1_ORACLE=oracle, P1_ARTIFACTS=str(output))
    run = subprocess.run(argv, cwd=root, env=env, text=True, encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
    (output / 'runner.log').write_text(run.stdout)
    raw = json.loads(report.read_text())
    required = required_cases if required_cases is not None else {DB_CASE if name else HARNESS_CASE}
    try:
        result = cucumber_results(raw, required)
        if run.returncode:
            raise ReportError('RUNNER_EXIT', str(run.returncode))
        rejection = None
    except ReportError as exc:
        result, rejection = None, exc.code
    failures = [s['result'].get('error_message', '') for f in raw for c in f['elements'] for s in c['steps'] if s.get('result', {}).get('status') == 'failed']
    rows = [{'path': str(p.relative_to(output)), 'sha256': digest(p.read_bytes())} for p in sorted(output.rglob('*')) if p.is_file() and p.is_relative_to(output) and not p.is_symlink()]
    verify_artifacts(output, rows)
    receipt = {'run_id': 'run-' + str(uuid.uuid4()), 'command_argv': argv, 'exit_code': run.returncode,
               'result': result, 'rejection': rejection, 'failures': failures, 'artifacts': rows,
               'harness_sha256': digest(freeze(root)), 'head_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True, encoding="utf-8").strip(),
               'dirty': bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=root, text=True, encoding="utf-8").strip()),
               'scope': 'local-executor-not-QA-or-CI', 'auth': 'synthetic-session',  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public environment labels
               'visual_regression': 'NOT_MEASURED', 'accessibility': 'limited-label-and-geometry-only'}
    if result is not None:
        layer = layer_override or ('integration' if name else 'browser-e2e')
        environment = environment_override or ('postgresql-rls' if name else 'real-served-browser')
        # A typed execution record is not a verified controller/QA approval.
        receipt['evidence'] = validate_contract('evidence', {
            'feature_id': feature_id, 'milestone_id': milestone_id, 'repository': 'janne022/agentic-pipeline',  # g0:allow:secrets docs/pipeline-v2/program.md public repository and milestone identifiers
            'head_sha': receipt['head_sha'], 'dirty': receipt['dirty'],
            'contract_sha256': digest((root / 'features/pipeline-v2/delivery.feature').read_bytes()),
            'harness_sha256': receipt['harness_sha256'],
            'fixture_sha256': digest((root / 'features/support/fixture.ts').read_bytes()),
            'runner_sha256': digest({p: digest((root / p).read_bytes()) for p in ('cucumber.mjs', 'pnpm-lock.yaml')}),
            'run_id': receipt['run_id'], 'layer': layer,
            'environment': environment,
            'command_argv': argv, 'case_ids': result['scenario_ids'], 'exit_code': run.returncode,
            'artifacts': rows, 'skill_sha256': digest((root / 'skills' / f'testing-{layer}' / 'SKILL.md').read_bytes()),
        })
    (output / 'receipt.json').write_text(json.dumps(receipt, indent=2))
    return receipt


def _junit_counts(report: Path) -> dict:
    """Counts from a pytest JUnit report; any defect raises LAYER_REPORT_INVALID."""
    try:
        tree = ElementTree.parse(report)
        suites = [tree.getroot()] if tree.getroot().tag == 'testsuite' else list(tree.getroot().iter('testsuite'))
        if tree.getroot().tag not in {'testsuite', 'testsuites'} or not suites:
            raise ValueError('no testsuite')
        total = {k: sum(int(s.attrib.get(k, 0)) for s in suites) for k in ('tests', 'failures', 'errors', 'skipped')}
    except (OSError, ValueError, ElementTree.ParseError) as exc:
        raise ValueError('LAYER_REPORT_INVALID') from exc  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum
    return {'collected': total['tests'], 'failed': total['failures'], 'errors': total['errors'],
            'skipped': total['skipped'], 'passed': total['tests'] - total['failures'] - total['errors'] - total['skipped']}


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the child and everything it started: the process group on POSIX, the tree on Windows."""
    if os.name == 'posix':
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
    else:
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)], capture_output=True)
        proc.kill()


def execute_layer(root: Path, layer: str, command_argv: list[str], output: Path, *, timeout: float) -> dict:
    """Run one invariant-driven layer and judge it from its JUnit report and exit code.

    Only the trusted argv of `testing_contracts` runs, without a shell. Evidence is
    written to `output/layer-receipt.json` before any refusal is raised; a layer that
    ran no test, or only skipped ones, is a refusal, never a pass.
    """
    if layer not in INVARIANT_LAYERS:
        raise ValueError('LAYER_UNKNOWN')
    if list(command_argv) != invariant_layer_argv(layer):
        raise ValueError('LAYER_COMMAND_UNTRUSTED')  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    report = output / 'junit.xml'
    argv = [*invariant_layer_argv(layer), f'--junitxml={report}']
    try:
        source_sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True, encoding="utf-8", stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        source_sha = None
    # Same rule as `execute`: the flag is recorded, not refused here; the controller
    # and traceability treat a dirty receipt as unverifiable. Unknown counts as dirty.
    try:
        dirty = bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=root, text=True, encoding="utf-8", stderr=subprocess.DEVNULL).strip())
    except (OSError, subprocess.CalledProcessError):
        dirty = True
    refusal, exit_code, counts = None, None, None
    # Selection-narrowing pytest variables must not reach the child.
    env = {k: v for k, v in os.environ.items() if k not in {'PYTEST_ADDOPTS', 'PYTEST_PLUGINS'}}
    group = {'start_new_session': True} if os.name == 'posix' else {}
    with (output / 'runner.log').open('wb') as log:  # a file, never a pipe: a grandchild holding it cannot block the return
        proc = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **group)
        try:
            exit_code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            refusal = 'LAYER_TIMEOUT'
            _kill_tree(proc)
            proc.wait()
    if refusal is None:
        try:
            counts = _junit_counts(report)
        except ValueError:
            counts = None
        if counts is None:
            refusal = 'LAYER_COLLECTED_NO_TESTS' if exit_code == 5 else 'LAYER_REPORT_INVALID'  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum
        elif exit_code == 5 or counts['collected'] == 0:
            refusal = 'LAYER_COLLECTED_NO_TESTS'
        elif exit_code:
            refusal = 'LAYER_FAILED'
        elif counts['failed'] or counts['errors']:
            refusal = 'LAYER_REPORT_INVALID'  # exit 0 contradicts the report  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum
        elif counts['passed'] <= 0:
            refusal = 'LAYER_ALL_SKIPPED'
    evidence = {'layer': layer, 'command_argv': argv, 'exit_code': exit_code, 'counts': counts,
                'report_sha256': digest(report.read_bytes()) if report.is_file() else None,
                'source_sha': source_sha, 'dirty': dirty, 'refusal': refusal, 'scope': 'local-executor-not-QA-or-CI'}  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum
    (output / 'layer-receipt.json').write_text(json.dumps(evidence, indent=2))
    if refusal:
        raise ValueError(refusal)
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', action='store_true')
    parser.add_argument('--layer', choices=INVARIANT_LAYERS, help='run one invariant-driven layer instead of cucumber')
    parser.add_argument('--timeout', type=float, default=600)
    args = parser.parse_args()
    root = Path.cwd()
    output = root / '.apipe/artifacts/pipeline-v2' / str(uuid.uuid4())
    if args.layer:
        try:
            evidence = execute_layer(root, args.layer, invariant_layer_argv(args.layer), output, timeout=args.timeout)
            rejection = None
        except ValueError as exc:
            evidence, rejection = None, str(exc)
        print(json.dumps({'receipt': str(output / 'layer-receipt.json'), 'exit_code': evidence and evidence['exit_code'], 'rejection': rejection}))
        return 1 if rejection else 0
    receipt = execute(root, output, tags='@db' if args.db else '@p1',
                      name='^Real PostgreSQL authorization and persistence are exercised$' if args.db else None)
    print(json.dumps({'receipt': str(output / 'receipt.json'), 'exit_code': receipt['exit_code'], 'rejection': receipt['rejection']}))
    return 1 if receipt['rejection'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
