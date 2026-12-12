"""Run the production mirror checker against isolated, on-disk skills."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/daily-update/check-skill-mirrors.py'
GROUPS = {
    'animate/CHOREOGRAPH.md': ('emil-design-eng/CHOREOGRAPH.md', 'review-animations/CHOREOGRAPH.md',
                               'improve-animations/CHOREOGRAPH.md'),
    'animate/CHOREOGRAPH-RECIPES.md': ('emil-design-eng/CHOREOGRAPH-RECIPES.md',
                                       'review-animations/CHOREOGRAPH-RECIPES.md',
                                       'improve-animations/CHOREOGRAPH-RECIPES.md'),
    'to-spec/scripts/glossary_hits.py': ('to-tickets/scripts/glossary_hits.py',),
    'to-spec/scripts/pending_hits.py': ('to-tickets/scripts/pending_hits.py',),
}


class SkillMirrorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='skill-mirrors-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'fixture skills'
        for source, copies in GROUPS.items():
            for relative in (source, *copies):
                path = self.root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'private-fixture\r\n\x00\xff' + source.encode('ascii'))

    def run_cli(self, expected_code, *args):
        result = subprocess.run([sys.executable, '-B', '-I', str(SCRIPT), *args],
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, expected_code, result.stderr)
        self.assertEqual(result.stderr, b'')
        self.assertLess(len(result.stdout), 4096)
        self.assertNotIn(b'private-fixture', result.stdout)
        self.assertNotIn(b'skill-mirrors-', result.stdout)
        report = json.loads(result.stdout)
        self.assertIs(report['ok'], expected_code == 0)
        return result.stdout

    def invoke(self, expected_code, root=None):
        output = self.run_cli(expected_code, '--root', str(root or self.root))
        self.assertEqual(len(json.loads(output)['groups']), 4)
        return output

    def test_four_fixed_groups_of_independent_copies_are_stable_and_read_only(self):
        def snapshot():
            return {path: (path.read_bytes(), path.stat().st_mtime_ns)
                    for path in self.root.rglob('*') if path.is_file()}

        before = snapshot()
        output = self.invoke(0)
        self.assertEqual(output, self.invoke(0))
        self.assertEqual(snapshot(), before)
        for group, (source, copies) in zip(json.loads(output)['groups'], GROUPS.items(), strict=True):
            raw = before[self.root / source][0]
            fingerprint = dict(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest(), status='ok')
            self.assertTrue(group['ok'])
            self.assertEqual(group['authoritative'], dict(path=source, **fingerprint))
            self.assertEqual(group['mirrors'], [dict(path=path, **fingerprint) for path in copies])

    def test_equal_size_drift_uses_the_authority_not_a_majority_and_never_repairs(self):
        source = self.root / 'animate/CHOREOGRAPH.md'
        old = b'private-fixture' * 10000 + source.read_bytes()
        for mirror in GROUPS['animate/CHOREOGRAPH.md']:
            (self.root / mirror).write_bytes(old)
        changed = old[:-1] + b'!'
        source.write_bytes(changed)
        script = self.root / 'to-tickets/scripts/pending_hits.py'
        script.write_bytes(script.read_bytes().replace(b'\r\n', b'\n'))
        groups = json.loads(self.invoke(2))['groups']
        self.assertEqual([group['ok'] for group in groups], [False, True, True, False])
        self.assertEqual(groups[0]['authoritative']['sha256'], hashlib.sha256(changed).hexdigest())
        for mirror in groups[0]['mirrors']:
            self.assertEqual(mirror['status'], 'mismatch')
            self.assertEqual(mirror['sha256'], hashlib.sha256(old).hexdigest())
            self.assertEqual((self.root / mirror['path']).read_bytes(), old)
        self.assertEqual(groups[3]['mirrors'][0]['status'], 'mismatch')
        self.assertEqual(source.read_bytes(), changed)
        self.assertNotIn(b'\r', script.read_bytes())

    def link_directory(self, link, target):
        if os.name == 'nt':
            subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(link), str(target)],
                           check=True, capture_output=True, timeout=10)
        else:
            link.symlink_to(target, target_is_directory=True)

    def test_missing_empty_non_files_and_hardlinks_block_all_affected_groups(self):
        (self.root / 'animate/CHOREOGRAPH.md').unlink()
        (self.root / 'emil-design-eng/CHOREOGRAPH-RECIPES.md').unlink()
        directory = self.root / 'review-animations/CHOREOGRAPH.md'
        directory.unlink()
        directory.mkdir()
        alias = self.root / 'improve-animations/CHOREOGRAPH-RECIPES.md'
        alias.unlink()
        alias.hardlink_to(self.root / 'animate/CHOREOGRAPH-RECIPES.md')
        for owner in ('to-spec', 'to-tickets'):
            (self.root / owner / 'scripts/glossary_hits.py').write_bytes(b'')
        (self.root / 'to-tickets/scripts/pending_hits.py').write_bytes(b'')

        groups = json.loads(self.invoke(2))['groups']
        self.assertFalse(any(group['ok'] for group in groups))
        self.assertEqual(groups[0]['authoritative']['status'], 'missing')
        self.assertEqual(groups[0]['mirrors'][1]['status'], 'not-regular')
        self.assertEqual(groups[1]['mirrors'][0]['status'], 'missing')
        self.assertEqual(groups[1]['mirrors'][2]['status'], 'hardlink')
        self.assertEqual(groups[1]['authoritative']['status'], 'hardlink')
        self.assertEqual(groups[2]['authoritative']['status'], 'empty')
        self.assertEqual(groups[2]['mirrors'][0]['status'], 'empty')
        self.assertEqual(groups[3]['mirrors'][0]['status'], 'empty')

    def test_linked_parent_is_rejected_even_when_both_external_files_match(self):
        external = self.root.parent / 'external'
        scripts = self.root / 'to-tickets/scripts'
        scripts.rename(external)
        self.link_directory(scripts, external)
        groups = json.loads(self.invoke(2))['groups']
        self.assertEqual([group['ok'] for group in groups], [True, True, False, False])
        for group in groups[2:]:
            self.assertEqual(group['mirrors'][0]['status'], 'link')
            self.assertIsNone(group['mirrors'][0]['sha256'])

    def test_linked_leaf_never_fingerprints_its_target(self):
        mirror = self.root / 'review-animations/CHOREOGRAPH.md'
        outside = mirror.rename(self.root.parent / 'outside.md')
        try:
            mirror.symlink_to(outside)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 1314:  # No symlink privilege: exercise a leaf reparse point.
                raise
            external = self.root.parent / 'outside'
            external.mkdir()
            self.link_directory(mirror, external)
        groups = json.loads(self.invoke(2))['groups']
        self.assertEqual([group['ok'] for group in groups], [False, True, True, True])
        self.assertEqual(groups[0]['mirrors'][1]['status'], 'link')
        self.assertIsNone(groups[0]['mirrors'][1]['sha256'])

    def test_link_at_or_above_root_cannot_redirect_a_clean_tree(self):
        parent = self.root.parent / 'parent'
        parent.mkdir()
        tree = self.root.rename(parent / 'skills')
        self.link_directory(self.root, tree)
        alias = self.root.parent / 'alias'
        self.link_directory(alias, parent)
        for root in (self.root, alias / 'skills'):
            with self.subTest(root=root):
                groups = json.loads(self.invoke(2, root))['groups']
                for group in groups:
                    self.assertEqual(group['authoritative']['status'], 'link')
                    self.assertIsNone(group['authoritative']['sha256'])

    def test_invalid_or_ambiguous_arguments_never_echo_input_or_select_a_fallback(self):
        for args in ((), ('--root', ''), ('--root', self.root / 'animate/..'),
                     ('--root', self.root, '--root', self.root), ('--private-fixture', 'x' * 5000)):
            with self.subTest(option=args[:1]):
                report = json.loads(self.run_cli(2, *args))
                self.assertEqual(report['status'], 'invalid-arguments')


if __name__ == '__main__':
    unittest.main()
