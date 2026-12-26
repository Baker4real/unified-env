import hashlib
import importlib.util
import json
import os
import pathlib
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('daily_summary', ROOT / 'scripts/daily-update/preflight-summary.py')
summary = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(summary)


class PreflightSummaryTests(unittest.TestCase):
    def test_proxy_verify_reobserves_once_and_keeps_failed_probe(self):
        proxy = 'http://127.0.0.1:32771'
        selected = dict(ok=True, proxy=proxy, status='resolved', three_faces_consistent=True)
        failed = dict(status='exited', exit_code=1, stdout='{"status":"unavailable","httpCode":0,"exitCode":7}')
        healthy = dict(status='exited', exit_code=0, stdout='{"status":"available","httpCode":204,"exitCode":0}')
        with patch.object(summary, 'live_proxy', side_effect=[selected, selected]), \
                patch.object(summary.runtime, 'run_hidden', side_effect=[failed, healthy]) as run:
            result = summary.verify_proxy()
        self.assertTrue(result['ok'])
        self.assertEqual(result['proxy'], proxy)
        self.assertEqual([x['exit_code'] for x in result['attempts']], [1, 0])
        self.assertEqual(run.call_args.args[0][-2:], ['-Proxy', proxy])
        self.assertTrue(pathlib.Path(run.call_args.args[0][0]).is_absolute())

    def test_proxy_verify_never_probes_ambiguity_or_accepts_failed_204(self):
        ambiguous = dict(ok=False, proxy=None, status='ambiguous-or-unavailable')
        resolved = dict(ok=True, proxy='http://127.0.0.1:32771', status='resolved')
        failed = dict(status='exited', exit_code=1, stdout='{"status":"available","httpCode":204,"exitCode":0}')
        with patch.object(summary, 'live_proxy', side_effect=[ambiguous, resolved]), \
                patch.object(summary.runtime, 'run_hidden', return_value=failed) as run:
            result = summary.verify_proxy()
        self.assertFalse(result['ok'])
        self.assertIsNone(result['proxy'])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(result['attempts'][0]['status'], 'ambiguous-or-unavailable')

    def test_only_loopback_listeners_enter_decision_and_sensitive_proxy_is_not_echoed(self):
        rows = [dict(state='Listen', address='127.0.0.1', port=17897, pid=123, process='verge-mihomo'),
                dict(state='Established', address='127.0.0.1', port=5000, pid=123, process='verge-mihomo'),
                dict(state='Listen', address='192.0.2.2', port=9000, pid=123, process='verge-mihomo')]
        report = summary.proxy_summary(rows, 'http://127.0.0.1:17897', 'http://127.0.0.1:17897')
        self.assertTrue(report['three_faces_consistent'])
        self.assertEqual(report['proxy'], 'http://127.0.0.1:17897')
        self.assertEqual(len(report['listeners']), 1)
        secret = summary.proxy_summary(rows, 'http://private:secret@host.example:123', None)
        self.assertNotIn('secret', str(secret))
        self.assertEqual(secret['git']['status'], 'invalid')

    def test_runtime_recipe_routes_npm_to_node_aliases(self):
        argv = summary.runtime_recipe('npm', '12.2.2')
        self.assertEqual(argv[argv.index('--runtime')+1], 'node')
        self.assertEqual(argv[argv.index('--aliases')+1:], ['npm','npx'])

    def test_budget_is_real_utf8_bytes_and_reports_omissions(self):
        result = dict(ok=True, interfaces=['很长的路径/'*50 for _ in range(100)], omitted_count=0)
        output = summary.bounded_json(result, 600)
        self.assertLessEqual(len(output.encode('utf-8'))+1, 600)
        self.assertGreater(result['omitted_count'], 0)

    def test_matching_configured_proxy_wins_among_listener_ports(self):
        rows = [dict(state='Listen', address='127.0.0.1', port=27605, pid=1, process='mihomo'),
                dict(state='Listen', address='127.0.0.1', port=17897, pid=2, process='verge-mihomo')]
        proxy = 'http://127.0.0.1:17897'
        report = summary.proxy_summary(rows, proxy, proxy)
        self.assertTrue(report['three_faces_consistent'])
        self.assertEqual(report['proxy'], proxy)

    def test_ambiguous_live_ports_are_not_guessed(self):
        rows = [dict(state='Listen', address='127.0.0.1', port=port, pid=123, process='mihomo') for port in (17897,17898)]
        result = summary.proxy_summary(rows, 'http://127.0.0.1:17897', 'http://127.0.0.1:17898')
        self.assertFalse(result['ok'])
        self.assertIsNone(result['proxy'])

    def test_wildcard_listener_resolves_loopback_proxy_and_keeps_selected_port_in_window(self):
        rows = [dict(state='Listen', address='127.0.0.1', port=27600 + i, pid=10, process='mihomo') for i in range(20)]
        rows.append(dict(state='Listen', address='0.0.0.0', port=17897, pid=20, process='verge-mihomo'))
        rows.append(dict(state='Listen', address='::', port=17897, pid=20, process='verge-mihomo'))
        proxy = 'http://127.0.0.1:17897'
        report = summary.proxy_summary(rows, proxy, proxy)
        self.assertTrue(report['ok'])
        self.assertTrue(report['three_faces_consistent'])
        self.assertEqual(report['proxy'], proxy)
        self.assertEqual(len(report['listeners']), 16)
        self.assertEqual(report['omitted_count'], 6)
        self.assertEqual(report['listeners'][0]['port'], 17897)

    def test_worktree_preserves_full_git_evidence_and_projects_renames_and_dirt_age(self):
        temp_root = 'D:/Codex/temp' if os.name == 'nt' else None
        with tempfile.TemporaryDirectory(dir=temp_root) as scratch:
            repo = pathlib.Path(scratch) / 'repo'
            run = pathlib.Path(scratch) / '20261119-020132'
            repo.mkdir()
            run.mkdir()
            env = dict(os.environ, GIT_AUTHOR_DATE='2026-11-17T15:00:00+08:00',
                       GIT_COMMITTER_DATE='2026-11-17T15:00:00+08:00')

            def git(*args):
                return subprocess.check_output(['git', '-C', str(repo), *args], env=env)

            git('init', '-q')
            (repo / 'before space.txt').write_text('keep\n', encoding='utf-8')
            git('add', '.')
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
                '-c', 'core.hooksPath=.git/hooks', 'commit', '-qm', 'baseline')
            git('mv', 'before space.txt', 'after space.txt')
            for index in range(34):
                (repo / f'草稿-{index:02d}.md').touch()
            command = [sys.executable, '-B', str(ROOT / 'scripts/daily-update/preflight-summary.py'),
                       '--max-bytes', '768', 'worktree', '--repo', str(repo), '--run-directory', str(run),
                       '--started-at', '2026-11-19T02:00:00+08:00']
            # A shell opens the redirection target before starting the CLI.
            collision = run.with_name('20261119-020132-collision')
            collision.mkdir()
            summary_path = collision / 'skills-worktree.json'
            summary_path.write_text('previous', encoding='utf-8')
            attempt = subprocess.run([str(collision) if arg == str(run) else arg for arg in command],
                                     capture_output=True)
            self.assertNotEqual(attempt.returncode, 0)
            self.assertEqual(json.loads(attempt.stdout)['reason'], 'worktree-output-exists')
            self.assertEqual(summary_path.read_text(encoding='utf-8'), 'previous')
            self.assertFalse((collision / 'skills-worktree.porcelain.z').exists())
            result = subprocess.run(command, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertLessEqual(len(result.stdout), 768)
            report = json.loads(result.stdout)
            self.assertEqual(report['counts'], {'R ': 1, '??': 34})
            self.assertTrue(report['dirty_age_gate_failed'])
            self.assertEqual(report['sample'][0], {'status': 'R ', 'path': 'after space.txt', 'from': 'before space.txt'})
            self.assertEqual(report['omitted_count'], 35 - len(report['sample']))
            full = (run / report['status_evidence']).read_bytes()
            self.assertEqual(full, git('status', '--porcelain=v1', '-z', '--untracked-files=all'))
            self.assertEqual(report['status_sha256'], hashlib.sha256(full).hexdigest())
            self.assertEqual((run / 'skills-worktree.json').read_bytes(), result.stdout)
            self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
            self.assertEqual((run / report['status_evidence']).read_bytes(), full)
            self.assertEqual((run / 'skills-worktree.json').read_bytes(), result.stdout)

    def test_final_cli_stdout_uses_budgeted_utf8_with_lf(self):
        result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/daily-update/preflight-summary.py'),
                                 '--max-bytes', '512', 'module', '--id', 'host-safety'], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLessEqual(len(result.stdout), 512)
        self.assertTrue(result.stdout.endswith(b'\n'))
        self.assertNotIn(b'\r\n', result.stdout)

    def test_execution_gate_verifies_unique_antigravity_executor_and_blocks_duplicates(self):
        temp_root = 'D:/Codex/temp' if os.name == 'nt' else None
        with tempfile.TemporaryDirectory(dir=temp_root) as scratch:
            root = pathlib.Path(scratch)
            home = root / 'home'
            sc_dir = home / '.gemini/config/sidecars/codex-ecosystem-update'
            sc_dir.mkdir(parents=True)
            valid_sidecar = {
                'builtin': 'schedule',
                'display_name': '隔天更新',
                'args': [
                    'CRON_TZ=Asia/Shanghai 0 2 * * 2,4,6',
                    'agentapi',
                    'new-conversation',
                    '--',
                    '执行「更新全部 Skills 及相关组件」，读取 D:/agents/projects/统一环境/docs/automation/daily-update-prompt.md 全文。',
                ],
                'agent_permissions': {
                    'workspace_uris': ['file:///d%3A/agents/projects/unified'],
                    'access_grants': ['command(pwsh)', 'command(python)'],
                },
            }

            def write_sidecar(payload):
                (sc_dir / 'sidecar.json').write_text(json.dumps(payload, ensure_ascii=False) + '\n', encoding='utf-8')

            write_sidecar(valid_sidecar)
            unrelated = home / '.gemini/config/sidecars/daily-inbox-digest'
            unrelated.mkdir(parents=True)
            (unrelated / 'sidecar.json').write_text('{"builtin":"schedule","display_name":"Daily Inbox"}\n', encoding='utf-8')
            cfg_path = home / '.gemini/config/config.json'
            valid_resolved = {
                'workspaceUris': ['file:///d%3A/agents/projects/unified'],
                'accessGrants': ['command(python)', 'command(pwsh)'],
            }
            cfg_path.write_text(json.dumps({
                'sidecars': {
                    'codex-ecosystem-update': {'enabled': True, 'resolvedPermissions': valid_resolved},
                    'daily-inbox-digest': {'enabled': True},
                }
            }), encoding='utf-8')

            dsh_sched = home / '.dsh/storages/schedule.json'
            dsh_sched.parent.mkdir(parents=True)
            task_id = summary.PAUSED_DSH_SCHEDULE
            paused_task = {'status': 'paused', 'target': {'kind': 'new'}, 'record': {
                'id': task_id, 'kind': 'rrule', 'title': '更新全部 Skills 及相关组件',
                'prompt': '读取 D:/agents/projects/统一环境/docs/automation/daily-update-prompt.md 全文',
            }}
            unrelated_task = {'status': 'active', 'record': {'title': 'Daily Inbox'}}

            def write_tasks(tasks, version=2, include_global=False):
                doc = {'unit': {'name': 'schedule', 'version': version}, 'tables': {'tasks': tasks}}
                if include_global:
                    doc['global'] = None
                dsh_sched.write_text(json.dumps(doc), encoding='utf-8')

            write_tasks({task_id: paused_task, 'inbox': unrelated_task})

            codex_home = root / 'codex'
            (codex_home / 'sqlite').mkdir(parents=True)
            (codex_home / 'automations/codex').mkdir(parents=True)
            (codex_home / 'automations/codex/automation.toml').write_text('id = "codex"\nstatus = "PAUSED"\n', encoding='utf-8')
            con = sqlite3.connect(codex_home / 'sqlite/codex.db')
            con.execute('CREATE TABLE automations (id TEXT PRIMARY KEY, status TEXT)')
            con.execute("INSERT INTO automations VALUES ('codex', 'PAUSED')")
            con.commit()
            con.close()

            retired_store = root / 'retired.sqlite'
            retired_store.write_bytes(b'stale data from a retired host')

            bin_dir = root / 'bin'
            bin_dir.mkdir()
            marker = root / 'schtasks-invoked.txt'
            if os.name == 'nt':
                shim = bin_dir / 'schtasks.cmd'
                shim.write_text(
                    f'@echo off\r\necho invoked > "{marker}"\r\necho "\\Cursor Daily Codex Ecosystem Update","N/A","Disabled"\r\n',
                    encoding='utf-8',
                )
            else:
                shim = bin_dir / 'schtasks'
                shim.write_text(
                    f'#!/bin/sh\necho invoked > "{marker}"\nprintf \'"\\\\Cursor Daily Codex Ecosystem Update","N/A","Disabled"\\n\'\n',
                    encoding='utf-8',
                )
                shim.chmod(shim.stat().st_mode | stat.S_IXUSR)

            env = dict(
                os.environ,
                USERPROFILE=str(home),
                DSH_HOME=str(home / '.dsh'),
                CODEX_HOME=str(codex_home),
                ZCODE_STORE_PATH=str(retired_store),
                PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
            )
            self.assertEqual(pathlib.Path(summary.shutil.which('schtasks', path=env['PATH'])).resolve(), shim.resolve())
            cli = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'scripts/daily-update/preflight-summary.py'), 'execution-gate'],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertTrue(marker.is_file())
            self.assertEqual(cli.returncode, 0, cli.stderr or cli.stdout)
            report = json.loads(cli.stdout)
            self.assertTrue(report['ok'])
            self.assertEqual(report['status'], 'unique-executor')
            self.assertEqual(report['executor'], 'antigravity')
            self.assertEqual(report['antigravity']['duplicate_enabled'], [])
            self.assertIs(report['antigravity']['enabled'], True)
            self.assertIs(report['antigravity']['executor_valid'], True)
            self.assertIs(report['antigravity']['permissions_synced'], True)
            self.assertEqual(report['antigravity']['missing_grant_count'], 0)
            self.assertNotIn('zcode', report)
            self.assertEqual(report['dsh']['active_same_scope_count'], 0)
            self.assertEqual(report['dsh']['paused_task_id'], task_id)
            self.assertEqual(report['dsh']['paused_task_status'], 'paused')

            def run_gate(cursor_state='Disabled'):
                return summary.execution_gate_summary(
                    home / '.gemini/config/sidecars', cfg_path, dsh_sched,
                    codex_home / 'sqlite/codex.db', codex_home / 'automations/codex/automation.toml',
                    cursor_state,
                )

            def assert_blocked(cursor_state='Disabled'):
                result = run_gate(cursor_state)
                self.assertFalse(result['ok'])
                self.assertEqual(result['status'], 'duplicate-daily-update')

            for ok_case, tasks in {
                'empty dsh tasks': {},
                'ended dsh task': {task_id: dict(paused_task, status='ended')},
            }.items():
                with self.subTest(ok_case=ok_case):
                    write_tasks(tasks)
                    res = run_gate()
                    self.assertTrue(res['ok'])
                    self.assertEqual(res['status'], 'unique-executor')

            with self.subTest(dsh_schema='v3-valid'):
                write_tasks({task_id: dict(paused_task, involvedSessionIds=[], deliveryHistory=[])}, version=3, include_global=True)
                res = run_gate()
                self.assertTrue(res['ok'])
                self.assertEqual(res['status'], 'unique-executor')
                self.assertEqual(res['dsh']['paused_task_status'], 'paused')

            with self.subTest(dsh_schema='v3-active-duplicate-blocked'):
                write_tasks({task_id: dict(paused_task, status='active')}, version=3, include_global=True)
                assert_blocked()

            for bad_version in (1, 4, True, '3'):
                with self.subTest(dsh_bad_version=bad_version):
                    write_tasks({task_id: paused_task}, version=bad_version)
                    with self.assertRaisesRegex(ValueError, 'unknown schedule format'):
                        run_gate()
                    bad_cli = subprocess.run(
                        [sys.executable, '-B', str(ROOT / 'scripts/daily-update/preflight-summary.py'), 'execution-gate'],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(bad_cli.returncode, 0)
                    self.assertEqual(json.loads(bad_cli.stdout), {
                        'ok': False, 'status': 'unknown', 'reason': 'unknown-schedule-format',
                    })

            write_tasks({task_id: paused_task, 'inbox': unrelated_task})
            assert_blocked('Ready')
            assert_blocked('UNKNOWN')
            toml = codex_home / 'automations/codex/automation.toml'
            toml.write_text('id = "codex"\nstatus = "ACTIVE"\n', encoding='utf-8')
            assert_blocked()
            toml.write_text('id = "codex"\nstatus = "PAUSED"\n', encoding='utf-8')
            for case, tasks in {
                'active paused id': {task_id: dict(paused_task, status='active')},
                'unknown status paused id': {task_id: {'record': paused_task['record']}},
                'legacy present': {task_id: paused_task, summary.RETIRED_DSH_SCHEDULE: unrelated_task},
                'active duplicate': {task_id: paused_task, 'clone': {'status': 'active', 'record': {'title': '隔天更新'}}},
                'active renamed duplicate': {task_id: paused_task, 'clone': {'status': 'active', 'record': {'title': paused_task['record']['title']}}},
                'unknown clone status': {task_id: paused_task, 'clone': {'record': {'title': '隔天更新'}}},
                'invalid record': {task_id: paused_task, 'clone': {'status': 'paused', 'record': None}},
            }.items():
                with self.subTest(dsh_case=case):
                    write_tasks(tasks)
                    assert_blocked()

            write_tasks({task_id: paused_task})
            for state in (
                {'enabled': False, 'resolvedPermissions': valid_resolved},
                {'enabled': 'true', 'resolvedPermissions': valid_resolved},
                {},
                {'enabled': True},
                {'enabled': True, 'resolvedPermissions': {'workspaceUris': [], 'accessGrants': ['command(pwsh)', 'command(python)']}},
                {'enabled': True, 'resolvedPermissions': {'workspaceUris': ['file:///d%3A/agents/projects/unified'], 'accessGrants': ['command(pwsh)']}},
            ):
                with self.subTest(antigravity_state=state):
                    cfg_path.write_text(json.dumps({'sidecars': {summary.KNOWN_AGY_SIDECAR: state}}), encoding='utf-8')
                    assert_blocked()
            cfg_path.write_text(json.dumps({'sidecars': {
                summary.KNOWN_AGY_SIDECAR: {'enabled': True, 'resolvedPermissions': valid_resolved},
            }}), encoding='utf-8')
            for bad_case, bad_sc in {
                'wrong builtin': dict(valid_sidecar, builtin='command'),
                'wrong prompt': dict(valid_sidecar, args=[*valid_sidecar['args'][:-1], 'other']),
                'multiline prompt': dict(valid_sidecar, args=[*valid_sidecar['args'][:-1], valid_sidecar['args'][-1] + '\nline2']),
                'missing separator': dict(valid_sidecar, args=['CRON_TZ=Asia/Shanghai 0 2 * * 2,4,6', 'agentapi', 'new-conversation', valid_sidecar['args'][-1]]),
            }.items():
                with self.subTest(sidecar_case=bad_case):
                    write_sidecar(bad_sc)
                    assert_blocked()
            write_sidecar(valid_sidecar)
            cfg_path.write_text(json.dumps({'sidecars': {
                summary.KNOWN_AGY_SIDECAR: {'enabled': True, 'resolvedPermissions': valid_resolved},
                unrelated.name: {'enabled': True},
            }}), encoding='utf-8')
            (unrelated / 'sidecar.json').write_text('{"display_name":"更新 Codex 生态组件"}', encoding='utf-8')
            assert_blocked()
            cfg_path.write_text(json.dumps({'sidecars': {
                summary.KNOWN_AGY_SIDECAR: {'enabled': True, 'resolvedPermissions': valid_resolved},
                unrelated.name: {},
            }}), encoding='utf-8')
            assert_blocked()


if __name__ == '__main__':
    unittest.main()
