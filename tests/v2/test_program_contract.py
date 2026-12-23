"""The durable program must not lose the user's original completion contract."""
import gzip
import hashlib
import json
import re
from pathlib import Path

DOCS = Path(__file__).resolve().parents[2] / 'docs' / 'pipeline-v2'


def test_original_rfc_and_every_section_18_obligation_survive():
    original = gzip.decompress((DOCS / 'rfc.original.md.gz').read_bytes())
    assert hashlib.sha256(original).hexdigest() == '554ce88c6f95c2641abdc3168845ec5da7f25f34ae20d705777bd82ce2be18a0'  # g0:allow:secrets docs/pipeline-v2/program.md verified public document digest
    section = original.decode().split('# 18. Program-level Definition of Done', 1)[1].split('# 19.', 1)[0]
    required = re.findall(r'^- \[ \] (.+)$', section, re.M)
    ledger = json.loads((DOCS / 'completion-ledger.json').read_text())
    actual = [r['requirement'] for r in ledger['requirements'] if r['source'] == 'RFC section 18']
    assert required and actual == required
    ids = [r['id'] for r in ledger['requirements']]
    assert len(ids) == len(set(ids))
    for item in ledger['requirements']:
        assert item['status'] in {'OPEN', 'IN_PROGRESS', 'VERIFIED', 'BLOCKED'}
        assert isinstance(item['evidence'], list)
        if item['status'] == 'VERIFIED':
            assert item['evidence'], f"No evidence for {item['id']}"


def test_quality_extension_is_not_discarded():
    ledger = json.loads((DOCS / 'completion-ledger.json').read_text())
    assert len([r for r in ledger['requirements'] if r['id'].startswith('QE-')]) == 6
    extension = (DOCS / 'testing-extension.md').read_text()
    for obligation in ['unit', 'integration', 'browser E2E', 'BDD', 'accessibility', 'visual regression', 'security']:
        assert obligation in extension


def test_readable_copy_preserves_original_requirements_and_identifiers():
    original = gzip.decompress((DOCS / 'rfc.original.md.gz').read_bytes()).decode()
    readable = (DOCS / 'rfc.md').read_text()
    # doc-stale front matter (#483) is metadata, not part of the document.
    readable = re.sub(r'\A---\n.*?\n---\n\n', '', readable, count=1, flags=re.S)
    readable = re.sub(r'^Repository note:.*\n\n', '', readable, count=1, flags=re.M)
    readable = re.sub(r' // g0:allow:secrets docs/pipeline-v2/program.md public (?:event|rejection) enum, not a credential', '', readable)
    readable = readable.replace('```jsonc\n', '```json\n', 1)
    assert readable == original
