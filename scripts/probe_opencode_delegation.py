"""Opt-in, isolated OpenCode delegation probe; it contacts a model provider.

Run: python scripts/probe_opencode_delegation.py --live --scratch DIR
No existing OpenCode configuration or credentials are copied into the probe.
The output contains only version, outcome, and relationship checks; it does not
certify permissions, concurrency, crash recovery, or reviewer independence.
Permission settings are requested but not tested as an OS isolation boundary.
"""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET


def read_events(output):
    events = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(event, dict):
            return None
        events.append(event)
    return events


def delegation_receipt(output, marker):
    """Require a completed native task and a separate root response."""
    events = read_events(output)
    if (events is None or any(not isinstance(event.get('type'), str)
                              or ('part' in event and not isinstance(event['part'], dict))
                              or event.get('type') == 'error' for event in events)):
        return None
    for index, event in enumerate(events):
        part = event.get('part', {})
        if not isinstance(part, dict):
            return None
        if event.get('type') != 'tool_use' or part.get('tool') != 'task':
            continue
        state = part.get('state')
        if not isinstance(state, dict):
            return None
        metadata = state.get('metadata')
        task_input = state.get('input')
        output = state.get('output')
        if not isinstance(metadata, dict) or not isinstance(task_input, dict) or not isinstance(output, str):
            return None
        parent = event.get('sessionID')
        child = metadata.get('sessionId')
        if (state.get('status') != 'completed' or not isinstance(parent, str) or not parent
                or not isinstance(child, str) or not child
                or child == parent or metadata.get('parentSessionId') != parent
                or task_input.get('subagent_type') != 'explore'):
            continue
        try:
            task = ET.fromstring(output)
        except ET.ParseError:
            continue
        result = task.find('task_result')
        if (task.tag != 'task' or task.get('state') != 'completed' or task.get('id') != child
                or result is None or (result.text or '').strip() != marker):
            continue
        returned = False
        for later in events[index + 1:]:
            later_part = later.get('part', {})
            if not isinstance(later_part, dict):
                return None
            if later.get('sessionID') != parent:
                continue
            if later.get('type') == 'text' and isinstance(later_part.get('text'), str):
                returned |= marker in later_part['text']
            if later.get('type') == 'step_finish' and later_part.get('reason') == 'stop' and returned:
                return parent
    return None


def safe_scratch(path):
    """Reject scratch roots that can inherit repository or project configuration."""
    root = Path(path).resolve()
    for directory in (root, *root.parents):
        if any((directory / name).exists() for name in
               ('.git', '.opencode', 'opencode.json', 'opencode.jsonc', 'AGENTS.md', 'CLAUDE.md')):
            return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='allow the probe to call a model provider')
    parser.add_argument('--scratch', required=True, help='existing directory outside any repo or agent configuration')
    args = parser.parse_args()
    if not args.live:
        parser.error('--live is required: this probe contacts a model provider')
    if not Path(args.scratch).is_dir() or not safe_scratch(args.scratch):
        print(json.dumps({'result': 'unavailable', 'reason': 'scratch_not_isolated'}))
        return 2
    executable = shutil.which('opencode')
    if not executable:
        print(json.dumps({'result': 'unavailable', 'reason': 'opencode_not_found'}))
        return 2
    keep = ('PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'SYSTEMDRIVE')
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    try:
        with tempfile.TemporaryDirectory(prefix='hpipe-opencode-', dir=args.scratch) as temp:
            root = Path(temp).resolve()
            project = root / 'project'
            project.mkdir()
            for key, name in [('XDG_CONFIG_HOME', 'config'), ('XDG_DATA_HOME', 'data'),
                              ('XDG_CACHE_HOME', 'cache'), ('XDG_STATE_HOME', 'state'),
                              ('TEMP', 'temp'), ('TMP', 'temp')]:
                path = root / name
                path.mkdir(exist_ok=True)
                env[key] = str(path)
            config = {'snapshot': False, 'autoupdate': False,
                      'permission': {'read': 'deny', 'glob': 'deny', 'grep': 'deny', 'list': 'deny',
                                     'edit': 'deny', 'bash': 'deny', 'external_directory': 'deny',
                                     'webfetch': 'deny', 'websearch': 'deny',
                                     'task': {'*': 'deny', 'explore': 'allow'}}}
            (project / 'opencode.json').write_text(json.dumps(config), encoding='utf-8')
            version = subprocess.run([executable, '--version'], env=env, cwd=project,
                                     capture_output=True, text=True, timeout=30, check=True).stdout.strip()
            if not re.fullmatch(r'[0-9A-Za-z.+-]{1,64}', version):
                version = 'unavailable'
            marker = 'HPROBE_' + secrets.token_hex(8)
            command = [executable, 'run', '--pure', '--format', 'json', '--dir', str(project)]
            prompt = f'Delegate to the explore subagent: return {marker}. Summarize its result. Do not modify files or run commands.'
            run = subprocess.run([*command, prompt], env=env, cwd=project, capture_output=True,
                                 text=True, timeout=120)
            parent = delegation_receipt(run.stdout, marker)
            result = {'version': version, 'result': 'passed' if run.returncode == 0 and parent else 'failed',
                      'native_child_and_parent_distinct': bool(parent), 'root_exit_code': run.returncode,
                      'not_verified': ['permission_denial', 'concurrency', 'crash_recovery', 'reviewer_independence']}
            print(json.dumps(result))
            return 0 if result['result'] == 'passed' else 1
    except (OSError, subprocess.SubprocessError):
        print(json.dumps({'result': 'error', 'reason': 'probe_execution_failed'}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
