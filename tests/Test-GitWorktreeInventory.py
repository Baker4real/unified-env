import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import git_worktree_inventory as inventory


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.repo = self.base / '项目 A'
        self.repo.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.git('init', '-q', '-b', 'main')
        self.source = self.repo / 'a file.txt'
        self.source.write_bytes(b'one')
        self.git('add', '--', self.source.name)
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 'commit', '-qm', 'initial')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo)

    def test_linked_tree_all_fetches_no_config_or_push_credentials(self):
        linked = self.base / 'outside scope'
        self.git('worktree', 'add', '--detach', '-q', str(linked))
        self.git('remote', 'add', 'upstream', 'git@github.com:Other/Source.git')
        self.git('remote', 'add', 'mirror', 'https://<user>@github.com/Owner/Copy.git')
        self.git('remote', 'set-url', '--push', 'mirror', 'https://example.invalid/private')
        self.git('remote', 'add', 'local', 'file:///private/fixture')
        report = inventory.scan([self.repo, self.repo])
        self.assertEqual(report['counts']['repositories'], 1)
        self.assertEqual(report['counts']['clean'], 2)
        self.assertEqual(inventory.compare(json.loads(json.dumps(report)), report)['changed'], [])
        self.assertEqual({r['marker'] for r in report['trees']}, {'dir', 'file'})
        for row in report['trees']:
            self.assertEqual(dict(row['fetch']), {'mirror': 'Owner/Copy', 'upstream': 'Other/Source', 'local': None})
            self.assertNotIn('<user>', json.dumps(row))
            self.assertNotIn('private', json.dumps(row))

    def test_broken_marker_and_nested_checkout_not_admin_directories(self):
        other = self.repo / 'nested'
        self.git('init', '-q', str(other))
        broken = self.repo / 'broken'
        broken.mkdir()
        (broken / '.git').write_bytes(b'gitdir: missing\n')
        fake = self.repo / '.git' / 'modules' / 'admin' / '.git'
        fake.mkdir(parents=True)
        report = inventory.scan([self.base, self.repo, self.base / 'absent'])
        self.assertEqual(report['counts']['worktrees'], 2)
        self.assertEqual(len(report['issues']), 2)
        self.assertFalse(report['complete'])
        self.assertEqual(report['counts']['fetch'], 0)

    def test_staged_unstaged_and_untracked_are_independent(self):
        self.source.write_bytes(b'two')
        self.git('add', '--', self.source.name)
        index = self.repo / '.git' / 'index'
        original = index.read_bytes()
        row = inventory.scan([self.repo])['trees'][0]
        self.assertEqual((row['state'], row['staged'], row['unstaged']), ('dirty', 1, 0))
        self.assertEqual(index.read_bytes(), original)
        self.source.write_bytes(b'three')
        (self.repo / 'not logged.txt').write_bytes(b'four')
        report = inventory.scan([self.repo])
        row = report['trees'][0]
        self.assertEqual((row['changes'], row['staged'], row['unstaged']), (2, 1, 1))
        self.assertNotIn('not logged', json.dumps(report))
        self.assertEqual(index.read_bytes(), original)

    def test_status_without_diff_is_not_clean_or_a_discard_instruction(self):
        (self.repo / 'extra').touch()
        row = inventory.scan([self.repo])['trees'][0]
        self.assertEqual((row['state'], row['staged'], row['unstaged']), ('dirty', 0, 0))

    def test_disappearing_untracked_path_is_unknown(self):
        real = inventory.git

        def vanished(root, *args, **kwargs):
            if args[0] == 'status':
                return b'?? vanished\0', 0
            return real(root, *args, **kwargs)

        with patch.object(inventory, 'git', vanished):
            result = inventory.scan([self.repo])
        self.assertEqual(result['trees'][0]['error'], 'changed-path-unavailable')
        self.assertFalse(result['complete'])

    def test_same_name_changed_bytes_and_added_repository_in_comparison(self):
        self.source.write_bytes(b'abc')
        before = inventory.scan([self.base])
        self.source.write_bytes(b'def')
        self.git('init', '-q', str(self.base / 'another'))
        after = inventory.scan([self.base])
        delta = inventory.compare(before, after)
        self.assertEqual(delta['changed'], [self.repo.as_posix()])
        self.assertEqual(delta['added'], [(self.base / 'another').as_posix()])
        self.assertEqual(inventory.compare(after, before)['missing'], delta['added'])

    def test_failed_diff_and_drift_are_not_clean(self):
        real = inventory.git

        def failed(root, *args, **kwargs):
            if args[0] == 'diff':
                raise inventory.ProbeError('diff')
            return real(root, *args, **kwargs)

        with patch.object(inventory, 'git', failed):
            result = inventory.scan([self.repo])
        self.assertEqual(result['counts']['unknown'], 1)
        self.assertFalse(result['complete'])
        self.assertEqual(result['counts']['clean'], 0)
        with patch.object(inventory, 'snapshot', side_effect=[('a', b''), ('b', b'')]):
            result = inventory.scan([self.repo])
        self.assertEqual(result['trees'][0]['state'], 'drift')
        self.assertFalse(result['complete'])

    def test_cli_does_not_inherit_caller_index_or_repository(self):
        env = dict(os.environ, GIT_DIR='missing', GIT_WORK_TREE='elsewhere', GIT_INDEX_FILE='missing.index')
        raw = subprocess.check_output([sys.executable, '-I', '-B', inventory.__file__, str(self.repo)], env=env)
        self.assertEqual(json.loads(raw)['counts']['clean'], 1)
        self.assertNotIn(str(self.repo), raw.decode())


if __name__ == '__main__':
    unittest.main()
