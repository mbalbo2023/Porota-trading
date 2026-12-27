"""Physical test retirement must never become a hidden pytest exclusion."""
from pathlib import Path
import json
import re

ROOT = Path(__file__).resolve().parents[1]


def test_removed_test_records_use_exact_sources_and_selectors():
    registry = json.loads((ROOT / 'docs/audit/RC6_323_REMOVED_TEST_SOURCE_CUSTODY.json').read_text())
    assert registry['schema'] == 'RC6_REMOVED_TEST_SOURCE_CUSTODY_V1'
    assert re.fullmatch('[a-f0-9]{40}', registry['source_commit'])
    seen = set()
    for entry in registry['files']:
        file = entry['path']
        assert re.fullmatch(r'tests/test_[a-zA-Z0-9_]+\.py', file)
        assert file not in seen
        seen.add(file)
        assert not (ROOT / file).exists(), file
        assert re.fullmatch('[a-f0-9]{40}', entry['source_git_blob'])
        assert re.fullmatch('[a-f0-9]{64}', entry['source_sha256'])
        assert entry['retirement_reason']
        assert (ROOT / entry['successor_boundary']).is_file()
        assert entry['base_nodeids']
        assert len(set(entry['base_nodeids'])) == len(entry['base_nodeids'])
        assert all(n.startswith(file + '::') and '*' not in n for n in entry['base_nodeids'])
    assert seen

def test_mixed_test_files_are_still_active_and_only_recorded_nodes_are_absent():
    import ast
    registry = json.loads((ROOT / 'docs/audit/RC6_323_REMOVED_TEST_SOURCE_CUSTODY.json').read_text())
    old = {row['nodeid'] for row in json.loads((ROOT / 'ops/policy/retired-release-tests.json').read_text())}
    for entry in registry.get('mixed_files', []):
        file = entry['path']
        assert re.fullmatch(r'tests/test_[a-zA-Z0-9_]+\.py', file)
        source = (ROOT / file).read_text()
        tree = ast.parse(source)
        active = set()
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name.startswith('test_'):
                active.add(file+'::'+node.name)
            elif isinstance(node, ast.ClassDef):
                active.update(file+'::'+node.name+'::'+child.name for child in node.body
                              if isinstance(child, ast.FunctionDef) and child.name.startswith('test_'))
        retired = set(entry['retired_base_nodeids'])
        assert active and retired and not active & retired and not old & retired
        assert entry['retirement_reason'] and (ROOT / entry['successor_boundary']).is_file()
        assert re.fullmatch('[a-f0-9]{40}', entry['source_git_blob'])
        assert re.fullmatch('[a-f0-9]{64}', entry['source_sha256'])
