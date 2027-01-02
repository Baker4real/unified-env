"""Behavior checks for the updater's pre-mutation runtime probes."""
import concurrent.futures
import contextlib
import importlib.util
import io
import json
import os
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

    def test_jsonl_binds_each_server_to_its_own_query(self):
        rows = [
            {'name': name, 'initialize': {'ok': True, 'protocol': '2024-11-05',
             'serverInfo': {'name': name.title(), 'version': '2.1.0'}},
             'toolsList': {'ok': True, 'count': 5}, 'query': {'ok': True, 'method': method}}
            for name, method in [('serena', 'find_file'), ('codegraph', 'codegraph_explore')]
        ]
        rows[1]['runtime'] = {'magpie_ok': True, 'pinned_version': '2.1.0',
                              'package_version': '2.1.0', 'cli_version': '2.1.0'}
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / 'mcp-smoke-result.json'

            def probe(records):
                path.write_text(''.join(json.dumps(r) + '\n' for r in records), encoding='utf-8')
                return runtime.read_mcp_result(path, 0, query=True)['ok']

            self.assertTrue(probe(rows))
            self.assertFalse(probe([rows]))
            self.assertFalse(probe([rows[0] | {'error': 'timeout'}, rows[1]]))
            self.assertFalse(probe([rows[0], rows[1] | {'ok': False}]))
            for invalid in (None, {'ok': True}, {'ok': 1, 'method': 'find_file'}, rows[1]['query']):
                self.assertFalse(probe([rows[0] | {'query': invalid}, rows[1]]))
            self.assertFalse(probe([rows[0] | {'initialize': rows[1]['initialize']}, rows[1]]))
            ambiguous = json.dumps(rows[0]).replace('"ok": true', '"ok": false, "ok": true')
            path.write_text(ambiguous + '\n' + json.dumps(rows[1]), encoding='utf-8')
            self.assertFalse(runtime.read_mcp_result(path, 0, query=True)['ok'])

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

    def test_previous_health_record_stops_before_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = pathlib.Path(tmp)
            old = directory / 'mcp-health.json'
            old.write_text('{}', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'use-new-mcp-evidence-directory'):
                runtime.check_mcp(directory, query=True)
            self.assertEqual(old.read_text(encoding='utf-8'), '{}')

    def test_hidden_runner_retains_child_failure(self):
        result = runtime.run_hidden([sys.executable, '-I', '-c', 'raise SystemExit(7)'], timeout=10)
        self.assertEqual(result['exit_code'], 7)
        self.assertEqual(result['status'], 'exited')

    def test_hidden_runner_reports_timeout(self):
        result = runtime.run_hidden([sys.executable, '-I', '-c', 'import time; time.sleep(10)'], timeout=0.1)
        self.assertEqual(result['status'], 'timeout')


class McpQueryTests(unittest.TestCase):
    # Substitute only the external Windows processes and installed release files. Exercise the shipped CLI,
    # JSON-RPC client, files and exit handling, including on non-Windows CI.
    PRELOAD = r'''
const cp = require('node:child_process');
const original = cp.spawn;
const fs = require('node:fs');
const path = require('node:path');
const readFile = fs.readFileSync;
const managed = 'D:\\agents\\tooling\\codegraph\\';
fs.readFileSync = (file, ...args) => {
  if (typeof file === 'string' && file.startsWith(managed)) {
    file = path.join(process.env.MCP_BUNDLE, ...file.slice(managed.length).split('\\'));
  }
  return readFile(file, ...args);
};
const pwsh = "D:\\Dev\\runtimes\\PowerShell\\current\\pwsh.exe";
const cgArgs = ['-NoLogo', '-NoProfile', '-NonInteractive', '-File',
  "D:\\agents\\tooling\\codegraph\\current\\bin\\codegraph.ps1", 'serve', '--mcp'];
const cgEnv = { CODEGRAPH_NO_DAEMON: '0', CODEGRAPH_TELEMETRY: '0' };
cp.spawnSync = (exe, args, options) => {
  const mode = process.env.MCP_FIXTURE;
  if (exe === pwsh) {
    if (JSON.stringify(args) !== JSON.stringify([...cgArgs.slice(0, -2), '--version'])
        || options.env.CODEGRAPH_TELEMETRY !== '0') throw Error('unexpected version command');
    const stdout = mode === 'cli-drift' ? '1.0.1' : mode === 'cli-noise' ? 'private-note\n1.0.0' : '1.0.0\r\n';
    return {status: mode === 'cli-failed' ? 5 : 0, stdout, stderr:'private-note'};
  }
  if (exe !== 'magpie.com' || args.join(' ') !== 'library mcp show codegraph') throw Error('unexpected CLI');
  const config = {name: 'codegraph', transport: 'stdio', command: pwsh, args: cgArgs, env: cgEnv};
  const shared = {...config, command: 'private-note'};
  if (mode === 'bad-command') config.command = 'private-note';
  if (mode === 'bad-args') config.args = [...cgArgs.slice(0, -1), '--mcp\nprivate-note'];
  if (mode === 'bad-telemetry') config.env = {...cgEnv, CODEGRAPH_TELEMETRY:'1'};
  if (mode === 'bad-daemon') config.env = {...cgEnv, CODEGRAPH_NO_DAEMON:0};
  if (mode === 'extra-env') config.env = {...cgEnv, EXTRA:'private-note'};
  if (mode !== 'query') shared.command = pwsh;
  return { status: mode === 'magpie-failed' ? 4 : 0, stdout: JSON.stringify({...config, shared}), stderr:'private-note' };
};
if (process.env.MCP_FIXTURE === 'timeout') {
  const schedule = global.setTimeout;
  global.setTimeout = (fn, ms, ...args) => schedule(fn, ms === 60000 ? 150 : ms, ...args);
}
function server(name, mode) {
  const lines = require('node:readline').createInterface({input: process.stdin});
  const fixture = 'scripts/daily-update/runtime-health.py';
  const project = require('node:path').basename(process.cwd());
  const write = obj => process.stdout.write(JSON.stringify({jsonrpc:'2.0', ...obj}) + '\n');
  const tools = name === 'serena'
    ? ['initial_instructions', 'activate_project', 'get_current_config', 'find_file']
    : ['codegraph_explore'];
  lines.on('line', line => {
    const {id, method, params} = JSON.parse(line);
    if (method === 'notifications/initialized') return;
    const version = name !== 'codegraph' ? '2.1.0' : mode === 'old-server' ? '0.9.9'
      : mode === 'private-server' ? 'private-note' : '1.0.0';
    if (method === 'initialize') return write({id, result: {
      serverInfo: {name, version}, protocolVersion:'2024-11-05', capabilities:{tools:{}}}});
    if (method === 'tools/list') return write({id, result:{tools:tools.map(name => ({name}))}});
    if (method !== 'tools/call' || mode === 'legacy') process.exit(9);
    const args = params.arguments;
    if (tools.shift() !== params.name) process.exit(8);
    let text;
    switch (params.name) {
      case 'initial_instructions': text = 'Your Serena session id is `1234abcd`.'; break;
      case 'activate_project':
        if (args.project !== process.cwd() || args.session !== '1234abcd') process.exit(7);
        text = `The project with name '${project}' at ${args.project} is activated.`; break;
      case 'get_current_config':
        text = `Active project: ${project}\nLanguage server status: ready\n`;
        if (mode === 'wrong-project') text = 'Active project: unrelated\nLanguage server status: ready';
        break;
      case 'find_file':
        if (args.file_mask !== 'runtime-health.py' || args.relative_path !== 'scripts/daily-update') process.exit(6);
        text = JSON.stringify({files:[mode === 'wrong-path' ? `archive/${fixture}` : fixture.replaceAll('/', '\\')]}); break;
      case 'codegraph_explore':
        if (args.projectPath !== process.cwd() || args.query !== 'check_magpie') process.exit(5);
        text = '**`check_magpie`** (function) — defined at `' + fixture + ':124`\n124\tdef check_magpie(evidence):';
        if (mode === 'echo') text = `No results for check_magpie in ${fixture}`;
        if (mode === 'early-close') process.exit(0);
        if (mode === 'timeout') return;
        if (mode === 'rpc-error') return write({id, error:{message:'private-note'}});
        break;
    }
    write({method:'notifications/message', params:{data:'private-note'}});
    const result = {content:[{type:'text', text}], isError:mode === 'tool-error'};
    if (name === 'codegraph' && mode === 'query') delete result.isError;
    if (mode === 'sdk-fields') result.is_error = true;
    if (mode === 'invalid-flag') result.isError = 'false';
    if (mode === 'null-flag') result.isError = null;
    write({id:mode === 'wrong-id' ? id + 1 : id, result});
  });
}
cp.spawn = (exe, args, options) => {
  const isSerena = args.includes('start-mcp-server');
  if (!isSerena && process.env.MCP_FIXTURE === 'spawn-error') throw Error('private-note');
  if (!isSerena && process.env.MCP_FIXTURE === 'launch-telemetry') options.env.CODEGRAPH_TELEMETRY = '1';
  if (!isSerena && process.env.MCP_FIXTURE === 'launch-args') args = [...args, 'private-note'];
  if (!isSerena && process.env.MCP_FIXTURE === 'missing-artifact') process.exit(1);
  if (isSerena) {
    if (!/(?:^|[\\/])pwsh\.exe$/i.test(exe) || !args.includes('-File') || !args.some(a => /start-serena-mcp\.ps1$/i.test(a))) {
      throw Error('unexpected serena process');
    }
  } else {
    // Distinct fixture exits survive a rejected launch even when no JSONL was written.
    if (exe !== pwsh || JSON.stringify(args) !== JSON.stringify(cgArgs)) process.exit(81);
    if (options.env.CODEGRAPH_TELEMETRY !== '0') process.exit(82);
    if (options.env.CODEGRAPH_NO_DAEMON !== '0') process.exit(83);
  }
  const name = isSerena ? 'serena' : 'codegraph';
  return original(process.execPath, ['-e', `(${server})('${name}', '${process.env.MCP_FIXTURE}')`], options);
};
'''

    @classmethod
    def setUpClass(cls):
        cls._preload_dir = tempfile.TemporaryDirectory(prefix='mcp-query-preload-')
        cls._preload = pathlib.Path(cls._preload_dir.name) / 'fixture.cjs'
        cls._preload.write_text(cls.PRELOAD, encoding='utf-8')

    @classmethod
    def tearDownClass(cls):
        cls._preload_dir.cleanup()

    def probe(self, mode, target=None, *, expected_reason=None):
        with tempfile.TemporaryDirectory() as tmp:
            directory = pathlib.Path(tmp)
            package = directory / 'releases/1.0.0/node_modules/@colbymchenry/codegraph-win32-x64/package.json'
            package.parent.mkdir(parents=True)
            package.write_text(json.dumps({'name': 'other' if mode == 'wrong-package' else '@colbymchenry/codegraph-win32-x64',
                                           'version': '0.9.9' if mode == 'package-drift' else '1.0.0'}), encoding='utf-8')
            launcher = directory / 'current/bin/codegraph.ps1'
            launcher.parent.mkdir(parents=True)
            pin = "$release = '1.0.0'\n"
            if mode == 'ambiguous-pin':
                pin += "$release = '0.9.9'\n"
            launcher.write_text(pin, encoding='utf-8')
            cmd = [sys.executable, '-B', SPEC.origin, 'mcp', '--out-dir', str(directory / 'out')]
            if mode != 'legacy':
                cmd.append('--query')
            if target is not None:
                cmd.extend(['--expected-codegraph-version', target])
            child = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=15,
                                   env=dict(os.environ, NODE_OPTIONS=f'--require="{self._preload.as_posix()}"',
                                            MCP_FIXTURE=mode, MCP_BUNDLE=tmp))
            self.assertFalse(child.stderr, f'unexpected MCP stderr (exit {child.returncode})')
            self.assertTrue(child.stdout, f'no MCP status (exit {child.returncode})')
            result = json.loads(child.stdout)
            rejected = {81: 'codegraph-args-mismatch', 82: 'codegraph-telemetry-mismatch',
                        83: 'codegraph-daemon-mismatch'}
            reason = rejected.get(result.get('exit_code'), result.get('protocol', {}).get('reason'))
            self.assertEqual((child.returncode, reason), (int(expected_reason is not None), expected_reason))
            health, smoke = directory / 'out/mcp-health.json', directory / 'out/mcp-smoke-result.json'
            self.assertTrue(health.is_file(), 'missing-mcp-health')
            self.assertTrue(smoke.is_file(), 'missing-mcp-smoke-result')
            self.assertEqual(result, json.loads(health.read_text(encoding='utf-8')))
            raw = smoke.read_text(encoding='utf-8')
            self.assertEqual(len(raw.splitlines()), 2)
            for private in ('private-note', '1234abcd', 'def check_magpie'):
                self.assertFalse(private in raw + child.stdout, 'private probe data in MCP evidence')
            return child.returncode, result

    @staticmethod
    def _inner_pool_workers(default_cap):
        requested = os.environ.get('CODEX_UNITTEST_WORKERS', '').strip()
        if requested.isdigit() and int(requested) > 0:
            return max(1, min(default_cap, int(requested)))
        if os.environ.get('CODEX_TEST_PARALLEL_WORKER') == '1':
            return max(1, min(default_cap, 3))
        return max(1, min(default_cap, os.cpu_count() or 1))

    def test_optional_queries_run_through_the_managed_cli(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=self._inner_pool_workers(2)) as pool:
            f_query = pool.submit(self.probe, 'query')
            f_legacy = pool.submit(self.probe, 'legacy')
            code_q, result_q = f_query.result()
            code_l, result_l = f_legacy.result()
        self.assertEqual((code_q, result_q['ok'], result_q['query_ok']), (0, True, True))
        self.assertTrue(result_q['codegraph']['magpie_ok'])
        for source in ('expected_version', 'pinned_version', 'package_version', 'cli_version', 'server_version'):
            self.assertEqual(result_q['codegraph'][source], '1.0.0')
        self.assertEqual([r['query'] for r in result_q['protocol']['servers']], ['find_file', 'codegraph_explore'])
        self.assertEqual((code_l, result_l['ok']), (0, True))
        self.assertNotIn('query_ok', result_l)

    def test_probe_distinguishes_rejected_launch_from_missing_artifact(self):
        for mode, reason in [('launch-telemetry', 'codegraph-telemetry-mismatch'),
                             ('launch-args', 'codegraph-args-mismatch'),
                             ('missing-artifact', 'missing-or-invalid-result')]:
            with self.subTest(mode=mode), self.assertRaisesRegex(AssertionError, reason):
                self.probe(mode)

    def test_spawn_failure_has_a_safe_reason_and_two_rows(self):
        code, result = self.probe('spawn-error', expected_reason='launch-failed')
        self.assertEqual((code, result['ok'], result['query_ok']), (1, False, False))
        self.assertEqual(result['protocol'], {'ok': False, 'reason': 'launch-failed', 'server': 'codegraph'})

    def test_explicit_target_must_match_the_managed_release(self):
        code, result = self.probe('query', '1.0.1', expected_reason='codegraph-target-mismatch')
        self.assertEqual((code, result['query_ok'], result['protocol']['reason']),
                         (1, False, 'codegraph-target-mismatch'))
        code, result = self.probe('query', '1.0.0')
        self.assertEqual((code, result['codegraph']['expected_version'], result['codegraph']['ok']),
                         (0, '1.0.0', True))

    def test_magpie_launch_contract_uses_local_settings_only(self):
        modes = {'bad-command': 'codegraph-command-mismatch', 'bad-args': 'codegraph-args-mismatch',
                 'bad-telemetry': 'codegraph-telemetry-mismatch', 'bad-daemon': 'codegraph-daemon-mismatch',
                 'extra-env': 'codegraph-env-mismatch', 'magpie-failed': 'codegraph-magpie-failed'}
        self.assert_probe_failures(modes)

    def test_codegraph_query_requires_one_pinned_installed_cli_and_server_version(self):
        modes = {'ambiguous-pin': 'codegraph-pin-invalid', 'wrong-package': 'codegraph-package-mismatch',
                 'package-drift': 'codegraph-package-mismatch', 'cli-drift': 'codegraph-cli-mismatch',
                 'cli-failed': 'codegraph-cli-failed', 'cli-noise': 'codegraph-cli-mismatch',
                 'old-server': 'codegraph-server-mismatch', 'private-server': 'initialize-failed'}
        self.assert_probe_failures(modes)

    def assert_probe_failures(self, modes):
        with concurrent.futures.ThreadPoolExecutor(max_workers=self._inner_pool_workers(4)) as pool:
            futures = {mode: pool.submit(self.probe, mode, expected_reason=reason) for mode, reason in modes.items()}
            for mode, reason in modes.items():
                with self.subTest(mode=mode):
                    code, result = futures[mode].result()
                    self.assertEqual((code, result['ok'], result['query_ok']), (1, False, False))
                    self.assertEqual(result['protocol'], {'ok': False, 'reason': reason, 'server': 'codegraph'})

    def test_query_rejects_errors_unrelated_hits_and_missing_replies(self):
        modes = ('echo', 'wrong-path', 'wrong-project', 'early-close', 'wrong-id', 'timeout',
                 'rpc-error', 'tool-error', 'sdk-fields', 'invalid-flag', 'null-flag')
        workers = self._inner_pool_workers(4)
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(self.probe, mode, expected_reason='timeout' if mode == 'timeout' else 'query-failed')
                       for mode in modes]
            outcomes = [future.result() for future in futures]
        for mode, (code, result) in zip(modes, outcomes):
            with self.subTest(mode=mode):
                self.assertEqual((code, result['ok'], result['query_ok']), (1, False, False))
                self.assertNotEqual(result['exit_code'], 0)

    def test_child_timeout_cannot_be_rescued_by_a_complete_file(self):
        def timeout(argv, **kwargs):
            rows = [{'name': name, 'initialize': {'ok': True, 'protocol': '2024-11-05',
                     'serverInfo': {'name': name, 'version': '1.0.0'}}, 'toolsList': {'ok': True, 'count': 5},
                     'query': {'ok': True, 'method': method}}
                    for name, method in [('serena', 'find_file'), ('codegraph', 'codegraph_explore')]]
            rows[1]['runtime'] = {'magpie_ok': True, 'pinned_version': '1.0.0',
                                  'package_version': '1.0.0', 'cli_version': '1.0.0'}
            result_file = path / 'mcp-smoke-result.json'
            result_file.write_text('\n'.join(map(json.dumps, rows)), encoding='utf-8')
            # A synthetic child can finish within the Windows filesystem clock tick.
            fresh = result_file.stat().st_mtime_ns + 1_000_000_000
            os.utime(result_file, ns=(fresh, fresh))
            return {'status': 'timeout', 'exit_code': None}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(runtime, 'run_hidden', side_effect=timeout):
            path = pathlib.Path(tmp)
            result = runtime.check_mcp(path, query=True)
            self.assertTrue(result['protocol']['ok'])
            self.assertFalse(result['query_ok'])
            self.assertFalse(result['ok'])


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

    def cli_in_process(self, raw):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / 'evidence.json'
            path.write_text(raw, encoding='utf-8')
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.object(sys, 'argv', [SPEC.origin, 'magpie', '--evidence', str(path)]), \
                 contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = runtime.main()
        self.assertEqual(stderr.getvalue(), '')
        return code, json.loads(stdout.getvalue())

    def test_daily_already_current_uses_that_checks_target(self):
        code, result = self.cli(json.dumps(self.evidence))
        self.assertEqual((code, result['ok'], result['status']), (0, True, 'up-to-date'))
        self.assertEqual((result['channel'], result['target_version']), ('daily', '0.1.6133'))
        self.assertNotIn('sha256', json.dumps(result))
        self.assertNotIn('magpie 0.1.6133', json.dumps(result))

    def test_invalid_or_ambiguous_documents_fail_without_echoing_input(self):
        valid = json.dumps(self.evidence)
        cases = ('private-note', '{"update_exit":9,' + valid[1:], '{"x":NaN,' + valid[1:],
                 ' ' * 65536 + valid, '[' * 2000 + ']' * 2000)
        for index, raw in enumerate(cases):
            with self.subTest(length=len(raw)):
                code, result = self.cli(raw) if index == 0 else self.cli_in_process(raw)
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
        self.assert_status('up-to-date', channel='every', official=every, check='\u2713 magpie 0.1.6133 is the latest')
        self.assert_status('unknown', channel='daily', check='\u2713 magpie 0.1.6133 is the latest')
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

    def test_sweep_tagpin_reports_default_head_ahead_and_matching_tag(self):
        bash = pathlib.Path('C:/Program Files/Git/bin/bash.exe') if sys.platform == 'win32' else shutil.which('bash')
        if not bash or not pathlib.Path(bash).is_file():
            self.skipTest('bash runtime is unavailable')
        with tempfile.TemporaryDirectory(dir='D:/Codex/temp' if sys.platform == 'win32' else None) as tmp:
            directory = pathlib.Path(tmp)
            tag_sha = 'a' * 40
            main_sha = 'b' * 40
            (directory / 'ledger-github-sources.tsv').write_text(
                f'example/ahead\tv1.3.2\t{tag_sha}\tretained-local\tactive\n'
                f'example/synced\tv1.0.0\t{tag_sha}\tupdated\tactive\n'
                f'example/nohead\tv2.0.0\t{tag_sha}\tupdated\tactive\n',
                encoding='utf-8',
            )
            wrapper = (
                f"git() {{\n"
                f"  case \"$*\" in\n"
                f"    'ls-remote https://github.com/example/ahead refs/tags/v1.3.2^{{}}') printf '%s\\trefs/tags/v1.3.2^{{}}\\n' '{tag_sha}' ;;\n"
                f"    'ls-remote https://github.com/example/ahead HEAD refs/tags/*') printf '%s\\tHEAD\\n%s\\trefs/tags/v1.3.2\\n%s\\trefs/tags/v1.3.2^{{}}\\n' '{main_sha}' 'c' '{tag_sha}' ;;\n"
                f"    'ls-remote https://github.com/example/synced refs/tags/v1.0.0^{{}}') printf '%s\\trefs/tags/v1.0.0^{{}}\\n' '{tag_sha}' ;;\n"
                f"    'ls-remote https://github.com/example/synced HEAD refs/tags/*') printf '%s\\tHEAD\\n%s\\trefs/tags/v1.0.0\\n' '{tag_sha}' '{tag_sha}' ;;\n"
                f"    'ls-remote https://github.com/example/nohead refs/tags/v2.0.0^{{}}') printf '%s\\trefs/tags/v2.0.0^{{}}\\n' '{tag_sha}' ;;\n"
                f"    'ls-remote https://github.com/example/nohead HEAD refs/tags/*') printf '%s\\trefs/tags/v2.0.0\\n' '{tag_sha}' ;;\n"
                f"    *) return 0 ;;\n"
                f"  esac\n"
                f"}}; export -f git; exec bash \"$@\""
            )
            result = subprocess.run([str(bash), '-c', wrapper, '_',
                                     (ROOT / 'scripts/daily-update/sweep-lsremote.sh').as_posix(),
                                     directory.as_posix()], timeout=15, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                (directory / 'lsremote-results.tsv').read_text(encoding='utf-8').splitlines(),
                [
                    f'example/ahead\tTAGPIN\t{tag_sha}\tv1.3.2\tretained-local',
                    f'example/synced\tTAGPIN\t{tag_sha}\tv1.0.0\tupdated',
                    f'example/nohead\tTAGPIN\t{tag_sha}\tv2.0.0\tupdated',
                ],
            )
            self.assertEqual(
                (directory / 'tags-check.tmp').read_text(encoding='utf-8').splitlines(),
                [
                    f'example/ahead\tTAGPIN\t{tag_sha}\tv1.3.2\tretained-local\tlatest_tag=v1.3.2\tdefault_head={main_sha}\thead_differs=yes',
                    f'example/synced\tTAGPIN\t{tag_sha}\tv1.0.0\tupdated\tlatest_tag=v1.0.0\tdefault_head={tag_sha}\thead_differs=no',
                    f'example/nohead\tTAGPIN\t{tag_sha}\tv2.0.0\tupdated\tlatest_tag=v2.0.0\tdefault_head=unknown\thead_differs=unknown',
                ],
            )


def _collect_test_ids(suite):
    ids = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            ids.extend(_collect_test_ids(item))
        else:
            test_id = item.id()
            if test_id.startswith('__main__.'):
                test_id = test_id[len('__main__.'):]
            ids.append(test_id)
    return ids


def _run_parallel_unittest():
    import re
    import time

    test_ids = _collect_test_ids(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]))
    heavy = (
        'test_sweep_tagpin_reports_default_head_ahead_and_matching_tag',
        'test_query_rejects_errors_unrelated_hits_and_missing_replies',
        'test_sweep_preserves_status_when_last_checked_commit_is_empty',
        'test_old_sweep_input_with_retired_rows_makes_no_git_request',
        'test_optional_queries_run_through_the_managed_cli',
    )
    rank = {name: index for index, name in enumerate(heavy)}
    test_ids.sort(key=lambda item: (rank.get(item.rsplit('.', 1)[-1], len(rank)), item))
    requested = os.environ.get('CODEX_UNITTEST_WORKERS', '').strip()
    max_workers = int(requested) if requested.isdigit() and int(requested) > 0 else min(4, os.cpu_count() or 1)
    workers = max(1, min(max_workers, len(test_ids)))
    if workers <= 1 or len(test_ids) <= 1:
        unittest.main()
        return

    shards = [test_ids[i::workers] for i in range(workers)]
    env = dict(os.environ)
    env['CODEX_TEST_PARALLEL_WORKER'] = '1'
    started = time.monotonic()

    def run_shard(shard):
        return subprocess.run(
            [sys.executable, '-B', str(pathlib.Path(__file__).resolve()), *shard],
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(run_shard, shards))

    ran_total = 0
    failed = False
    for shard, completed in zip(shards, results):
        combined = (completed.stdout or '') + (completed.stderr or '')
        match = re.search(r'^Ran (\d+) tests? in ', combined, re.MULTILINE)
        ran_shard = int(match.group(1)) if match else 0
        ran_total += ran_shard
        if completed.returncode != 0 or ran_shard != len(shard):
            failed = True
            sys.stderr.write(f'--- worker failed (exit={completed.returncode}, ran={ran_shard}/{len(shard)}) ---\n')
            sys.stderr.write(combined)
            if not combined.endswith('\n'):
                sys.stderr.write('\n')

    elapsed = time.monotonic() - started
    if failed or ran_total != len(test_ids):
        sys.stderr.write(f'FAILED (ran {ran_total}/{len(test_ids)} tests in {elapsed:.3f}s)\n')
        raise SystemExit(1)
    sys.stderr.write('.' * ran_total + '\n')
    sys.stderr.write('-' * 70 + '\n')
    sys.stderr.write(f'Ran {ran_total} tests in {elapsed:.3f}s\n\nOK\n')


if __name__ == '__main__':
    if len(sys.argv) == 1 and os.environ.get('CODEX_TEST_PARALLEL_WORKER') != '1':
        _run_parallel_unittest()
    else:
        unittest.main()
