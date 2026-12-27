"""Permanent parity for the literal module inventory optimization."""
import random
import re

import rc4_module_inventory as inventory


def _old_matches(text, modules):
    return {
        name for name in modules
        if re.search(
            r'(?<![A-Za-z0-9_])' + re.escape(name) + r'(?:\.py)?(?![A-Za-z0-9_])',
            text)}


def test_reference_tokens_preserve_exact_ascii_boundaries_and_literal_fallback():
    names = {
        'foo', 'bar', 'foo_bar', 'a1', '2', '_', 'fooBar',
        'foo.bar', 'foo+bar', 'foo-py', 'foo[bar]', 'niño', 'é',
        'fooé', '中', 'a.b', 'a?b', '.hidden',
    }
    words, fallback = inventory._reference_index(names)
    assert words == {'foo', 'bar', 'foo_bar', 'a1', '2', '_', 'fooBar'}
    assert set(fallback) == names - words
    for text in (
        '', 'foo', 'foo.py', 'foo.pyc', 'foo.py_suffix', 'foox', 'xfoo',
        'foo_bar', 'foo-Bar', 'fooBar', 'Foo', 'foo foo foo',
        'éfoo中', 'fooé', 'foo\u0301', 'foo.bar', 'xfoo.bary',
        '\x00foo\nbar\t2', 'foo+bar foo[bar] a?b .hidden',
        'x.foo', 'x.hidden', 'niño.pyc', 'ñniñoé', 'foo-py.py_suffix',
    ):
        assert inventory._referenced_modules(text, words, fallback) == _old_matches(text, names)
    assert inventory._referenced_modules('foo.py_suffix', words, fallback) == {'foo'}
    assert inventory._referenced_modules('xfoo', words, fallback) == set()
    assert inventory._referenced_modules('éfoo中', words, fallback) == {'foo'}


def test_reference_matcher_parity_seeded_mixed_unicode_and_punctuation():
    rng = random.Random(4126)
    alphabet = 'abcXYZ01_+-.[]?é中\u0301 \n\t'
    names = {''.join(rng.choice(alphabet.strip()) for _ in range(rng.randrange(1, 9)))
             for _ in range(145)}
    words, fallback = inventory._reference_index(names)
    names_ordered = sorted(names)
    for _ in range(80):
        chunks = [
            rng.choice(names_ordered) + rng.choice(('', '.py', '.pyx', 'a', '_'))
            if rng.random() < .65 else rng.choice(alphabet)
            for _ in range(70)]
        text = ''.join(chunks)
        assert inventory._referenced_modules(text, words, fallback) == _old_matches(text, names)


def test_inventory_fixture_preserves_rows_refs_classes_and_collision_map(tmp_path, monkeypatch):
    for name, text in {
        'entrypoint.py': 'import aa_core\n',
        'aa_core.py': 'import aa_helper\n',
        'aa_helper.py': '',
        'cli.py': '',
        'scheduled.py': '',
        'fixture.py': '',
        'foo-bar.py': '',
        'niño.py': '',
        'orphan.py': '',
    }.items():
        (tmp_path / name).write_text(text, encoding='utf-8')
    for folder in ('scripts', 'systemd', 'tests'):
        (tmp_path / folder).mkdir()
    (tmp_path / 'scripts' / 'run.sh').write_bytes(b'cli.pyc foo-bar.py \xff')
    (tmp_path / 'systemd' / 'timer.service').write_text('scheduled.py\néniño中', encoding='utf-8')
    (tmp_path / 'tests' / 'test_fixture.py').write_text('fixture.py\nfoo-bar.py', encoding='utf-8')
    # Historical file scope includes only top-level scripts/systemd and Python
    # tests, not nested content or non-Python test files.
    (tmp_path / 'tests' / 'notes.md').write_text('orphan', encoding='utf-8')
    (tmp_path / 'scripts' / 'nested').mkdir()
    (tmp_path / 'scripts' / 'nested' / 'ignored').write_text('orphan', encoding='utf-8')
    fast = inventory.build(tmp_path)
    monkeypatch.setattr(inventory, '_referenced_modules',
                        lambda text, words, fallback: _old_matches(text, words | set(fallback)))
    slow = inventory.build(tmp_path)
    assert fast == slow
    rows, collisions = fast
    by_name = {r['module']: r for r in rows}
    assert by_name['orphan']['status'] == 'REVIEW_REQUIRED'
    assert by_name['aa_helper']['status'] == 'RUNTIME_ACTIVE'
    assert by_name['foo-bar']['references'] == ['scripts/run.sh', 'tests/test_fixture.py']
    assert by_name['niño']['status'] == 'SCHEDULER_ACTIVE'
    assert collisions == {'aa': ['aa_core', 'aa_helper']}
