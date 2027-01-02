"""Exercise the daily probe through its production CLI; CI has no managed CodeGraph."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/daily-update/codegraph-lifecycle.py'
LAUNCHER = Path('D:/agents/tooling/codegraph/current/bin/codegraph.ps1')


class CodeGraphLifecycleTests(unittest.TestCase):
    def test_status_rejects_non_integer_pending_count(self):
        # JSON false compares equal to the expected zero in Python. It is not a count.
        module = runpy.run_path(str(SCRIPT))
        with tempfile.TemporaryDirectory() as work:
            def invalid_status(argv, *, cwd, **kwargs):
                state = {'projectPath': str(cwd), 'indexPath': str(cwd / '.codegraph'),
                         'initialized': True, 'fileCount': 1, 'nodeCount': 2, 'edgeCount': 1,
                         'version': '1.6.7', 'backend': 'node-sqlite',
                         'pendingChanges': {'added': 0, 'modified': False, 'removed': 0}}
                return subprocess.CompletedProcess(argv, 0, json.dumps(state).encode(), b'')

            with patch('subprocess.run', side_effect=invalid_status):
                with self.assertRaisesRegex(module['Blocked'], 'invalid-index-status'):
                    module['probe'](Path(work))

    def test_no_skip_or_target_override(self):
        result = subprocess.run([sys.executable, '-B', '-I', SCRIPT, '--skip-sync', '--path', '.'],
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {'ok': False, 'reason': 'unexpected-arguments'})

    def test_default_requires_managed_index_and_real_symbol_replacement(self):
        result = subprocess.run([sys.executable, '-B', '-I', SCRIPT], capture_output=True, timeout=200)
        self.assertEqual(result.stderr, b'')
        report = json.loads(result.stdout)
        if not LAUNCHER.is_file():
            self.assertEqual(result.returncode, 1)
            self.assertIs(report['ok'], False)
            self.assertEqual(report['reason'], 'managed-launcher-missing')
            return
        self.assertEqual(result.returncode, 0, report)
        self.assertIs(report['ok'], True)
        self.assertEqual(report['file_count'], 1)
        self.assertGreater(report['node_count'], 0)
        self.assertEqual(report['pending_before_sync'], 1)
        self.assertIs(report['new_found'], True)
        self.assertIs(report['old_removed'], True)
        self.assertNotEqual(report['invalid_option_exit'], 0)


if __name__ == '__main__':
    unittest.main()
