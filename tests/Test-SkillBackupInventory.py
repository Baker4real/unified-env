import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/daily-update/inventory-skill-backups.py'


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.active = self.root / 'skills'
        self.evidence = self.root / 'run-evidence'
        self.source = self.active / 'demo/SOURCE.md'
        self.source.parent.mkdir(parents=True)

    def check(self, *args, complete=True):
        result = subprocess.run([sys.executable, '-B', '-I', SCRIPT, '--name', 'demo',
                                 '--active-root', self.active, '--evidence-root', self.evidence, *args],
                                cwd=self.root, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0 if complete else 2, result.stderr or result.stdout)
        self.assertEqual(result.stderr, b'')
        self.assertNotIn(b'private-fixture', result.stdout)
        report = json.loads(result.stdout)
        self.assertIs(report['complete'], complete)
        self.assertIs(report['deletion_authorized'], False)
        return report

    def transaction(self, i):
        return self.evidence / 'skill-install-guarded' / f'install-20261007T012505-{i:032x}'

    def record(self, root):
        return f'# Source Provenance\n\nSkill: `demo`\nGuarded transaction evidence: `{root}`\n'

    def snapshot(self, folder, name='demo'):
        folder.mkdir(parents=True)
        (folder / 'SKILL.md').write_text(f'---\nname: "{name}"\n---\n', encoding='utf-8')
        (folder / 'SOURCE.md').write_text(f'Skill: `{name}`\n', encoding='utf-8')
        return folder

    def test_first_install_has_no_backup_only_with_bound_success_evidence(self):
        root = self.transaction(1)
        root.mkdir(parents=True)
        self.source.write_text(self.record(root), encoding='utf-8')
        path = root / 'backups/active-skills/demo'
        record = dict(name='demo', active=str(self.active / 'demo'), backup=str(path),
                      had_existing=False, backup_moved=False, backup_seal=None, activated=True)
        tx = dict(schema_version=1, status='succeeded', transaction_id='1'.zfill(32),
                  target_scope='active', active_root=str(self.active), targets=['demo'],
                  decision={'decision': 'install'}, directory_records=[record])
        manifest = root / 'manifest.json'
        self.check(complete=False)
        for bad in [dict(tx, status='failed'), dict(tx, transaction_id='2' * 32),
                    dict(tx, decision={'decision': 'update'}), dict(tx, directory_records=[]),
                    dict(tx, directory_records=[dict(record, had_existing=True)]),
                    dict(tx, directory_records=[dict(record, backup=str(root))])]:
            manifest.write_text(json.dumps(bad), encoding='utf-8')
            self.check(complete=False)
        manifest.write_text(json.dumps(tx), encoding='utf-8')
        report = self.check()
        self.assertEqual(report['total'], 0)
        self.assertEqual(report['no_backup'], [{'name': 'demo', 'transaction': str(root)}])
        path.mkdir(parents=True)
        self.assertEqual(self.check(complete=False)['issues'][0]['reason'], 'skill-missing')

    def test_only_referenced_transactions_once_and_no_writes(self):
        first = self.transaction(1)
        second = self.evidence / 'daily-update/run/transactions' / self.transaction(2).name
        other = self.transaction(3)
        self.source.write_text('---\n'.join(map(self.record, [first, second, first])) +
                               f'Decision manifest: `{other}`\n', encoding='utf-8')
        paths = [self.snapshot(p / 'backups/active-skills/demo') for p in (first, second, other)]

        def state():
            return {p: p.read_bytes() if p.is_file() else None for p in self.root.rglob('*')}

        before = state()
        report = self.check()
        self.assertEqual(report['total'], 2)
        self.assertEqual({row['path'] for row in report['matches']}, set(map(str, paths[:2])))
        self.assertEqual(state(), before)

    def test_legacy_roots_are_opt_in_and_do_not_erase_source_gaps(self):
        transaction = self.evidence / 'legacy/install-old'
        old = self.snapshot(transaction / 'backups/active-skills/demo')
        candidate = self.snapshot(self.evidence / 'legacy/attempt-01/candidate')
        generic = self.snapshot(self.evidence / 'legacy/copy-before')
        self.source.write_text(f'Skill: demo\nLocal path: `{candidate}`\n', encoding='utf-8')
        self.assertEqual(self.check(complete=False)['total'], 0)
        report = self.check('--transaction', transaction, '--snapshot', candidate, '--snapshot', generic,
                            '--snapshot', old, complete=False)
        self.assertEqual(report['total'], 3)
        self.assertEqual({row['path'] for row in report['matches']}, set(map(str, (old, candidate, generic))))
        self.assertEqual([r['reason'] for r in report['issues']], ['missing-evidence'])

    def test_unverified_sources_keep_matches_but_bad_skill_names_do_not(self):
        missing = self.evidence / 'candidate'
        missing.mkdir(parents=True)
        (missing / 'SKILL.md').write_text('---\nname: demo\n---\n', encoding='utf-8')
        wrong = self.snapshot(self.evidence / 'wrong')
        (wrong / 'SOURCE.md').write_text('Skill: demo\n---\nSkill: other\n', encoding='utf-8')
        bad = self.snapshot(self.evidence / 'invalid')
        (bad / 'SKILL.md').write_bytes(b'\xffprivate-fixture')
        duplicate = self.snapshot(self.evidence / 'duplicate')
        (duplicate / 'SKILL.md').write_text('---\nname: other\nname: demo\n---\n', encoding='utf-8')
        other = self.snapshot(self.evidence / 'demo', 'other')
        report = self.check('--snapshot', missing, '--snapshot', wrong, '--snapshot', bad,
                            '--snapshot', duplicate, '--snapshot', other, complete=False)
        self.assertEqual(report['total'], 2)
        self.assertEqual({r['source'] for r in report['matches']}, {'source-missing', 'source-mismatch'})
        self.assertCountEqual([i['reason'] for i in report['issues']], [
            'source-missing', 'source-missing', 'source-mismatch', 'name-mismatch',
            'skill-unreadable', 'skill-unreadable'])

    def test_unbound_or_unsafe_roots_are_skipped_not_expanded(self):
        outside = self.root / 'private-fixture' / self.transaction(1).name
        disguised = self.transaction(2)
        for root in (outside, disguised):
            self.snapshot(root / 'backups/active-skills/demo')
        self.source.write_text('---\n'.join([
            self.record(outside), self.record(self.evidence / '..' / outside.relative_to(self.root)),
            self.record(disguised).replace('`demo`', '`other`'),
            f'Skill: demo\n```\nGuarded transaction evidence: `{disguised}`\n```\n',
            self.record(disguised) + f'Guarded transaction evidence: `{outside}`\n',
        ]), encoding='utf-8')
        report = self.check('--transaction', outside, '--snapshot', self.evidence, complete=False)
        self.assertEqual(report['total'], 0)
        self.assertEqual(len(report['issues']), 7)

    def test_junction_or_symlink_in_the_middle_blocks_the_probe(self):
        link = self.transaction(1)
        link.parent.mkdir(parents=True)
        outside = self.root / 'private-fixture'
        self.snapshot(outside / 'backups/active-skills/demo')
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
        else:
            link.symlink_to(outside, target_is_directory=True)
        self.source.write_text(self.record(link), encoding='utf-8')
        report = self.check(complete=False)
        self.assertEqual(report['total'], 0)
        self.assertEqual(report['issues'][0]['reason'], 'skill-unreadable')

    def test_output_limit_does_not_limit_multi_skill_verification(self):
        root = self.transaction(1)
        for name in ('demo', 'second'):
            self.snapshot(root / 'backups/active-skills' / name, name)
            folder = self.active / name
            folder.mkdir(exist_ok=True)
            (folder / 'SOURCE.md').write_text(self.record(root).replace('`demo`', f'`{name}`'), encoding='utf-8')
        report = self.check('--limit', '1', '--name', 'second', '--name', 'unknown',
                            '--snapshot', self.evidence / 'missing', complete=False)
        self.assertEqual((report['total'], report['issue_count']), (2, 2))
        self.assertEqual((report['matches_omitted'], report['issues_omitted']), (1, 1))
        self.assertEqual((len(report['matches']), len(report['issues'])), (1, 1))


if __name__ == '__main__':
    unittest.main()
