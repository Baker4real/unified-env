"""Behavior checks for the updater's pre-mutation runtime probes."""
import importlib.util
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('update_runtime', ROOT / 'scripts/daily-update/runtime-health.py')
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)


class RuntimeHealthTests(unittest.TestCase):
    def test_windows_cmd_launch_preserves_native_path(self):
        argv = runtime.shell_command('cmd', 'C:/Windows/System32/cmd.exe', 'python')
        self.assertEqual(argv, ['C:\\Windows\\System32\\cmd.exe', '/d', '/c', 'python --version'])

    def test_command_name_cannot_inject_shell_operators(self):
        with self.assertRaises(ValueError):
            runtime.shell_command('cmd', 'C:/Windows/System32/cmd.exe', 'python & echo unsafe')

    def test_success_exit_without_matching_version_fails(self):
        self.assertFalse(runtime.version_matches('python', 'Python 3.15.0\n', '3.15.1'))
        self.assertFalse(runtime.version_matches('python', '', '3.15.1'))
        self.assertFalse(runtime.version_matches('python', 'Python 3.15.1\nPython 3.15.0\n', '3.15.1'))
        self.assertTrue(runtime.version_matches('python', 'Python 3.15.1\r\n', '3.15.1'))

    def test_mcp_requires_both_fresh_named_protocol_results(self):
        good = [
            {'name': name, 'initialize': {'ok': True, 'protocol': '2024-11-05',
             'serverInfo': {'name': name, 'version': '1.0.0'}}, 'toolsList': {'ok': True, 'count': 1}}
            for name in ('serena', 'codegraph')
        ]
        self.assertTrue(runtime.validate_mcp_rows(good)['ok'])
        self.assertFalse(runtime.validate_mcp_rows(good[:1])['ok'])
        self.assertFalse(runtime.validate_mcp_rows([good[0], good[0]])['ok'])
        good[1]['toolsList']['count'] = 0
        self.assertFalse(runtime.validate_mcp_rows(good)['ok'])
        good[1]['toolsList']['count'] = 1
        good[1]['initialize'] = {'ok': True}
        self.assertFalse(runtime.validate_mcp_rows(good)['ok'])

    def test_mixed_node_and_npm_targets_are_not_silently_dropped(self):
        with mock.patch.object(runtime, 'fresh_environment', return_value={}):
            with self.assertRaisesRegex(ValueError, 'separate-expected-versions'):
                runtime.check_shells('node', '24.22.1', ['node', 'npm'])

    def test_node_accepts_optional_leading_v_in_expected_version(self):
        self.assertTrue(runtime.version_matches('node', 'v24.22.3\n', '24.22.3'))
        self.assertTrue(runtime.version_matches('node', 'v24.22.3\n', 'v24.22.3'))
        self.assertFalse(runtime.version_matches('npm', '11.12.1\n', 'v11.12.1'))
        with mock.patch.object(runtime, 'fresh_environment', return_value={'PATH': ''}), \
             mock.patch.object(runtime.shutil, 'which', side_effect=lambda name, path=None: 'pwsh.exe' if name == 'pwsh' else None), \
             mock.patch.object(runtime, 'run_hidden', return_value={'status': 'exited', 'exit_code': 0, 'stdout': 'v24.22.3\n', 'stderr': ''}):
            result = runtime.check_shells('node', 'v24.22.3', ['node'])
        self.assertEqual(result['expected_version'], '24.22.3')
        self.assertTrue(any(r['shell'] == 'powershell' and r['ok'] for r in result['checks']))

    def test_missing_or_stale_result_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = pathlib.Path(tmp) / 'result.json'
            self.assertFalse(runtime.read_mcp_result(file, 0)['ok'])
            file.write_text('{}\n', encoding='utf-8')
            self.assertFalse(runtime.read_mcp_result(file, file.stat().st_mtime_ns + 1)['ok'])

    def test_hidden_runner_retains_child_failure(self):
        result = runtime.run_hidden([sys.executable, '-I', '-c', 'raise SystemExit(7)'], timeout=10)
        self.assertEqual(result['exit_code'], 7)
        self.assertEqual(result['status'], 'exited')

    def test_hidden_runner_reports_timeout(self):
        result = runtime.run_hidden([sys.executable, '-I', '-c', 'import time; time.sleep(10)'], timeout=0.1)
        self.assertEqual(result['status'], 'timeout')


class MagpieHealthTests(unittest.TestCase):
    def setUp(self):
        self.evidence = {
            'checked_at': '2026-12-12T02:07:10+08:00', 'channel': 'daily',
            'official': {'channel': 'daily', 'version': '0.1.6133', 'assets': {
                'magpie-windows-amd64.exe': {'size': 123, 'sha256': 'a' * 64}}},
            'old_version': 'magpie 0.1.6133', 'version': 'magpie 0.1.6133',
            'running_version': '0.1.6133', 'size': 123, 'sha256': 'A' * 64,
            'update_exit': 0, 'check_exit': 0,
            'check': '\u2713 magpie 0.1.6133 is up to date on the daily channel (daily is 0.1.6133)',
        }

    def cli(self, raw):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / 'evidence.json'
            path.write_text(raw, encoding='utf-8')
            child = subprocess.run([sys.executable, '-B', SPEC.origin, 'magpie', '--evidence', str(path)],
                                   capture_output=True, text=True, timeout=10)
        self.assertEqual(child.stderr, '')
        return child.returncode, json.loads(child.stdout)

    def test_daily_already_current_uses_that_checks_target(self):
        code, result = self.cli(json.dumps(self.evidence))
        self.assertEqual((code, result['ok'], result['status']), (0, True, 'up-to-date'))
        self.assertEqual((result['channel'], result['target_version']), ('daily', '0.1.6133'))
        self.assertNotIn('sha256', json.dumps(result))
        self.assertNotIn('magpie 0.1.6133', json.dumps(result))

    def test_invalid_or_ambiguous_documents_fail_without_echoing_input(self):
        valid = json.dumps(self.evidence)
        for raw in ('private-note', '{"update_exit":9,' + valid[1:], '{"x":NaN,' + valid[1:],
                    ' ' * 65536 + valid, '[' * 2000 + ']' * 2000):
            with self.subTest(length=len(raw)):
                code, result = self.cli(raw)
                self.assertEqual((code, result['ok'], result['status']), (2, False, 'invalid-input'))
                self.assertNotIn('private-note', json.dumps(result))

    def assert_status(self, status, **changes):
        result = runtime.check_magpie(self.evidence | changes)
        self.assertEqual(result['status'], status)
        self.assertIs(result['ok'], status in ('up-to-date', 'updated'))

    def test_both_exit_codes_must_be_observed_integers_and_zero(self):
        legacy = {k: self.evidence[k] for k in ('old_version', 'version', 'update_exit', 'check')}
        code, result = self.cli(json.dumps(legacy | {'ok': False, 'update_output': legacy['check']}))
        self.assertEqual((code, result['ok'], result['status']), (1, False, 'unknown'))
        for key in ('update_exit', 'check_exit'):
            self.assertEqual(runtime.check_magpie({key: 17})['status'], 'failed')
            self.assert_status('failed', **{key: 17})
            self.assert_status('failed', check='', **{key: 17})
            for value in (None, '0', False, 0.0):
                self.assert_status('unknown', **{key: value})

    def test_incomplete_or_invalid_facts_never_establish_success(self):
        for key in self.evidence:
            with self.subTest(key=key):
                partial = self.evidence.copy()
                del partial[key]
                self.assertEqual(runtime.check_magpie(partial)['status'], 'unknown')
                self.assert_status('unknown', **{key: None})
        for key in self.evidence['official']:
            self.assert_status('unknown', official=self.evidence['official'] | {key: None})
        self.assert_status('unknown', checked_at='2026-12-12T02:07:10')
        self.assert_status('unknown', checked_at='2026-12-12X02:07:10+08:00')
        self.assert_status('unknown', size=True)
        self.assert_status('unknown', sha256='not-a-hash')
        self.assert_status('asset-mismatch', sha256='b' * 64)
        self.assert_status('asset-mismatch', size=122)

    def test_recheck_must_bind_both_versions_and_both_channel_names(self):
        check = self.evidence['check']
        every = self.evidence['official'] | {'channel': 'every'}
        self.assert_status('up-to-date', channel='every', official=every, check=check.replace('daily', 'every'))
        self.assert_status('unknown', official=every)
        self.assert_status('unknown', channel='every')
        for invalid in (check.replace('daily', 'every'), check.replace('daily is', 'every is'),
                        check.replace('0.1.6133', '0x1x6133'), check.replace('6133', '61330', 1),
                        check + '\n' + check, 'unreadable'):
            with self.subTest(check=invalid):
                self.assert_status('unknown', check=invalid)
        changed = runtime.check_magpie(self.evidence | {'check': check.replace('is 0.1.6133', 'is 0.1.6250')})
        self.assertEqual((changed['status'], changed['target_version'], changed['recheck_target_version']),
                         ('unknown', '0.1.6133', '0.1.6250'))

    def test_updated_requires_newer_disk_and_matching_process(self):
        self.evidence = json.loads(json.dumps(self.evidence).replace('0.1.6133', '0.1.6241'))
        self.evidence['old_version'] = 'magpie 0.1.999'
        self.assert_status('updated')
        self.assert_status('pending-restart', running_version='0.1.999')
        self.assert_status('target-not-reached', version='magpie 0.1.62410')
        self.assert_status('unknown', version='magpie 0.1.6241+libraryscope.1')
        self.assert_status('unknown', version='magpie 0.1.6241\nmagpie 0.1.62410')
        self.assert_status('unknown', running_version='0.1.62410')
        self.assert_status('unknown', old_version='magpie 0.1.62410')


class DailyUpdateLedgerExportTests(unittest.TestCase):
    def test_sweep_input_only_lists_adopted_source_refs(self):
        def entry(repo, skills, status='updated-with-local-overlay'):
            return {'repo': f'https://github.com/example/{repo}.git', 'ref': 'main',
                    'last_checked_commit': 'a' * 40, 'status': status, 'skills': skills}

        ledger = {'sources': [entry('shared', ['active']),
                              entry('retired-group', ['historical'], 'deleted-by-user'),
                              entry('empty-group', [])],
                  'deleted': [entry('shared', ['old'], 'deleted-by-user'),
                              entry('retired-entry', ['renamed'], 'moved')]}
        with tempfile.TemporaryDirectory(dir='D:/Codex/temp' if sys.platform == 'win32' else None) as tmp:
            directory = pathlib.Path(tmp)
            source = directory / 'ledger.json'
            source.write_text(json.dumps(ledger), encoding='utf-8')
            result = subprocess.run(['node', str(ROOT / 'scripts/daily-update/gen-ledger-tsv.cjs'),
                                     tmp, str(source)], timeout=15, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = (directory / 'ledger-github-sources.tsv').read_text(encoding='utf-8').splitlines()
        self.assertEqual(rows, [f'example/shared\tmain\t{"a" * 40}\tupdated-with-local-overlay\tactive'])

    def test_old_sweep_input_with_retired_rows_makes_no_git_request(self):
        if sys.platform == 'win32':
            bash = pathlib.Path('C:/Program Files/Git/bin/bash.exe')
            if not bash.is_file():
                self.skipTest('the scheduled Git Bash runtime is unavailable')
        else:
            bash = shutil.which('bash')
            if not bash:
                self.skipTest('bash is unavailable')
        with tempfile.TemporaryDirectory(dir='D:/Codex/temp' if sys.platform == 'win32' else None) as tmp:
            directory = pathlib.Path(tmp)
            (directory / 'ledger-github-sources.tsv').write_text(
                'example/active\tmain\taaaa\tupdated\tactive\n'
                'example/old\tmain\t\tmoved\told\n', encoding='utf-8')
            # Any Git invocation is observable without using the network.
            wrapper = 'git() { echo unexpected-query >> "$probe"; return 1; }; export -f git; export probe="$1"; shift; exec bash "$@"'
            probe = directory / 'git-invoked.txt'
            result = subprocess.run([str(bash), '-c', wrapper, '_', probe.as_posix(),
                                     (ROOT / 'scripts/daily-update/sweep-lsremote.sh').as_posix(),
                                     directory.as_posix()], timeout=15, capture_output=True, text=True)
            self.assertFalse(probe.exists())
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('regenerate ledger-github-sources.tsv', result.stderr)

    def test_sweep_preserves_status_when_last_checked_commit_is_empty(self):
        bash = pathlib.Path('C:/Program Files/Git/bin/bash.exe') if sys.platform == 'win32' else shutil.which('bash')
        if not bash or not pathlib.Path(bash).is_file():
            self.skipTest('bash runtime is unavailable')
        with tempfile.TemporaryDirectory(dir='D:/Codex/temp' if sys.platform == 'win32' else None) as tmp:
            directory = pathlib.Path(tmp)
            (directory / 'ledger-github-sources.tsv').write_bytes(b'example/active\tmain\t\tupdated\tactive\r\n')
            sha = 'a' * 40
            wrapper = (
                f'''git() {{ test "$*" = 'ls-remote https://github.com/example/active refs/heads/main' || return 1; '''
                f'''printf '%s\\trefs/heads/main\\n' '{sha}'; }}; export -f git; exec bash "$@"'''
            )
            result = subprocess.run([str(bash), '-c', wrapper, '_',
                                     (ROOT / 'scripts/daily-update/sweep-lsremote.sh').as_posix(),
                                     directory.as_posix()], timeout=15, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((directory / 'lsremote-results.tsv').read_text(encoding='utf-8').splitlines(),
                             [f'example/active\tCHANGED\t{sha}\tmain\tupdated'])


if __name__ == '__main__':
    unittest.main()
