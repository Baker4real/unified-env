"""Public CLI regression for immutable, single-process daily receipts."""
import concurrent.futures
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/daily-update/daily-update-step.py'
HOST_CHECKED = pathlib.Path('D:/Codex/.codex/scripts/Invoke-CheckedPowerShell.ps1')


def _load_step_module():
    spec = importlib.util.spec_from_file_location('daily_update_step_for_test', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_STEP_MOD = _load_step_module()


def _run_step_cli(*args):
    return subprocess.run(
        [sys.executable, '-B', str(SCRIPT), *map(str, args)],
        capture_output=True,
        text=True,
        encoding='utf-8',
    )


def _run_step_in_process(*args):
    stdout, stderr = io.StringIO(), io.StringIO()
    with mock.patch.object(sys, 'argv', [str(SCRIPT), *map(str, args)]), \
         contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = _STEP_MOD.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    return types.SimpleNamespace(returncode=code, stdout=stdout.getvalue(), stderr=stderr.getvalue())


class StepTests(unittest.TestCase):
    def setUp(self):
        pathlib.Path('D:/agents/run-evidence').mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir='D:/agents/run-evidence', prefix='step-fixture-')
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name) / '20261110-120000'
        self.root.mkdir()
        self._spec_seq = 0

    def _prepare_spec(self, source, **contract):
        spec = dict(command_id='fixture', kind='native', argv=[sys.executable, '-c', source],
                    required_fields=['ok'], equals={'ok': True})
        spec.update(contract)
        if spec['kind'] == 'powershell':
            spec.pop('argv', None)
        path = self.root / f'spec-{self._spec_seq}.json'
        self._spec_seq += 1
        path.write_text(json.dumps(spec), encoding='utf-8')
        return path, path.with_suffix('.receipt.json')

    def invoke(self, source, *, subprocess_cli=False, **contract):
        path, receipt = self._prepare_spec(source, **contract)
        runner = _run_step_cli if subprocess_cli else _run_step_in_process
        run = runner('run', '--spec', str(path), '--receipt', str(receipt))
        return run, json.loads(receipt.read_text(encoding='utf-8'))

    @staticmethod
    def _inner_pool_workers(default_cap):
        requested = os.environ.get('CODEX_UNITTEST_WORKERS', '').strip()
        if requested.isdigit() and int(requested) > 0:
            return max(1, min(default_cap, int(requested)))
        return max(1, min(default_cap, os.cpu_count() or 1))

    def invoke_parallel_cli(self, calls):
        prepared = [self._prepare_spec(source, **contract) for source, contract in calls]

        def execute_one(pair):
            path, receipt = pair
            run = _run_step_cli('run', '--spec', str(path), '--receipt', str(receipt))
            return run, json.loads(receipt.read_text(encoding='utf-8'))

        with concurrent.futures.ThreadPoolExecutor(max_workers=self._inner_pool_workers(min(len(prepared), 4))) as pool:
            return list(pool.map(execute_one, prepared))

    def test_failure_cannot_be_replaced_by_later_success(self):
        # Keep real subprocess CLI coverage for both failing and succeeding run entrypoints.
        failed, first = self.invoke('raise SystemExit(7)', subprocess_cli=True)
        passed, second = self.invoke('print(\'{"ok":true}\')', subprocess_cli=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(first['exit_code'], 7)
        self.assertFalse(first['ok'])
        self.assertEqual(passed.returncode, 0)
        self.assertTrue(second['ok'])

    def test_phase_contract_rejects_missing_mode_before_child_runs(self):
        marker = self.root / 'should-not-run.txt'
        script = self.root / 'phase.ps1'
        script.write_text("param([string]$Mode='Prepare')\nSet-Content -LiteralPath '" + str(marker) + "' -Value bad\n", encoding='utf-8')
        process, receipt = self.invoke('', kind='powershell', script=str(script), parameters={},
                                       phase='Apply', equals={'phase': 'Apply', 'ok': True})
        self.assertNotEqual(process.returncode, 0)
        self.assertFalse(marker.exists())
        self.assertEqual(receipt.get('error_code'), 'phase-mode-mismatch')

    def test_prepare_result_cannot_satisfy_apply_phase(self):
        process, receipt = self.invoke('print(\'{"ok":true,"phase":"Prepare"}\')', phase='Apply')
        self.assertNotEqual(process.returncode, 0)
        self.assertEqual(receipt.get('error_code'), 'phase-requires-powershell')

    @unittest.skipUnless(HOST_CHECKED.is_file(), 'host-installed Invoke-CheckedPowerShell is unavailable on CI')
    def test_apply_phase_requires_same_business_phase(self):
        bad_script = self.root / 'phase-output-bad.ps1'
        bad_script.write_text('param([string]$Mode)\n@{ok=$true;phase="Prepare"}|ConvertTo-Json -Compress', encoding='utf-8')
        good_script = self.root / 'phase-output-good.ps1'
        good_script.write_text('param([string]$Mode)\n@{ok=$true;phase=$Mode;version="7.7.0"}|ConvertTo-Json -Compress', encoding='utf-8')
        (bad_proc, bad_receipt), (good_proc, good_receipt) = self.invoke_parallel_cli([
            ('', dict(kind='powershell', script=str(bad_script), parameters={'Mode': 'Apply'}, phase='Apply')),
            ('', dict(kind='powershell', script=str(good_script), parameters={'Mode': 'Apply'}, phase='Apply',
                      equals={'ok': True, 'version': '7.7.0'})),
        ])
        self.assertNotEqual(bad_proc.returncode, 0)
        self.assertFalse(bad_receipt['phase_ok'])
        self.assertEqual(good_proc.returncode, 0, good_receipt)
        self.assertTrue(good_receipt['phase_ok'])

    def test_changed_script_is_rejected_before_execution(self):
        marker = self.root / 'script-executed.txt'
        script = self.root / 'changing.ps1'
        script.write_text("param([string]$Mode)\nSet-Content -LiteralPath '"+str(marker)+"' -Value bad", encoding='utf-8')
        spec = self.root / 'bound.json'
        spec.write_text(json.dumps({'command_id': 'bound', 'kind': 'powershell', 'script': str(script),
                                   'parameters': {'Mode': 'Apply'}, 'phase': 'Apply', 'equals': {'ok': True}}), encoding='utf-8')
        receipt = self.root / 'bound.receipt.json'
        child = subprocess.run([sys.executable, '-B', str(SCRIPT), 'run', '--spec', str(spec), '--receipt', str(receipt),
                                '--expected-script-sha256', '0'*64], capture_output=True)
        self.assertNotEqual(child.returncode, 0)
        self.assertFalse(marker.exists())
        self.assertFalse(json.loads(receipt.read_text())['ok'])

    def test_empty_and_business_false_are_failures(self):
        for source in ('pass', 'print(\'{"ok":false}\')'):
            with self.subTest(source=source):
                process, value = self.invoke(source)
                self.assertNotEqual(process.returncode, 0)
                self.assertFalse(value['ok'])

    def test_presence_accepts_false_and_zero_but_not_null(self):
        process, value = self.invoke('print(\'{"flag":false,"count":0}\')',
                                     required_fields=['flag', 'count'], equals={})
        self.assertEqual(process.returncode, 0, value)
        process, value = self.invoke('print(\'{"flag":null}\')', required_fields=['flag'], equals={})
        self.assertNotEqual(process.returncode, 0)

    @unittest.skipUnless(HOST_CHECKED.is_file(), 'host-installed Invoke-CheckedPowerShell is unavailable on CI')
    def test_checked_parameter_error(self):
        process, value = self.invoke('', kind='powershell', argv=[],
            script=str(ROOT / 'scripts/daily-update/Read-DailyUpdateEvidence.ps1'),
            parameters={'RunDirectory': str(self.root), 'MaxTotalBytes': 8000})
        self.assertNotEqual(process.returncode, 0)
        self.assertNotEqual(value['exit_code'], 0)

    def test_output_redaction(self):
        process, value = self.invoke('import sys; print(\'{"ok":true,"secret":"private-fixture"}\'); print("private-fixture", file=sys.stderr)')
        self.assertEqual(process.returncode, 0)
        self.assertNotIn('private-fixture', json.dumps(value) + process.stdout + process.stderr)

    def test_same_receipt_cannot_be_overwritten(self):
        self.invoke('raise SystemExit(8)')
        path = self.root / 'spec-0.receipt.json'
        before = path.read_bytes()
        result = subprocess.run([sys.executable, '-B', str(SCRIPT), 'run', '--spec', str(self.root / 'spec-0.json'),
                                 '--receipt', str(path)], capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(before, path.read_bytes())

    def test_receipt_cannot_target_another_run(self):
        other = pathlib.Path(self.tmp.name) / '20261109-213128'
        other.mkdir()
        marker = other / 'executed.txt'
        spec = self.root / 'cross-run.json'
        spec.write_text(json.dumps({'command_id': 'cross-run', 'kind': 'native',
            'argv': [sys.executable, '-c', f'import pathlib;pathlib.Path({str(marker)!r}).write_text("bad")']}), encoding='utf-8')
        receipt = other / 'receipt.json'
        result = subprocess.run([sys.executable, '-B', str(SCRIPT), 'run', '--spec', str(spec),
                                 '--receipt', str(receipt)], capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(marker.exists())
        self.assertFalse(receipt.exists())

    def test_timeout_and_type_mismatch_fail_closed(self):
        process, value = self.invoke('import time; time.sleep(3); print(\'{"ok":true}\')', timeout_seconds=1)
        self.assertNotEqual(process.returncode, 0)
        self.assertTrue(value['timeout'])
        process, value = self.invoke('print(\'{"ok":1}\')')
        self.assertNotEqual(process.returncode, 0)

    def test_null_predicate_requires_field_to_exist(self):
        process, value = self.invoke('print("{}")', required_fields=[], equals={'status': None})
        self.assertNotEqual(process.returncode, 0, value)
        process, value = self.invoke('print(\'{"status":null}\')', required_fields=[], equals={'status': None})
        self.assertEqual(process.returncode, 0, value)
        process, value = self.invoke('print(\'{"outer":{}}\')', required_fields=[], equals={'outer.status': None})
        self.assertNotEqual(process.returncode, 0, value)

    @unittest.skipUnless(HOST_CHECKED.is_file(), 'host-installed Invoke-CheckedPowerShell is unavailable on CI')
    def test_parameter_quotes_cannot_end_the_string(self):
        # PowerShell ends a single-quoted string at any of ' ‘ ’ ‚ ‛, so each must be doubled.
        script = self.root / 'echo.ps1'
        script.write_text('param([string]$Value)\n$bytes = [Text.Encoding]::UTF8.GetBytes($Value)\n'
                          '[ordered]@{ ok = $true; sha256 = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant() }'
                          ' | ConvertTo-Json -Compress\n', encoding='utf-8')
        marker_0 = self.root / 'injected-0.txt'
        marker_1 = self.root / 'injected-1.txt'
        cases = [
            (marker_0, 'a’; Set-Content -LiteralPath ' + str(marker_0) + ' -Value x; ’'),
            (marker_1, "it's ‘a‚‛’ and ''"),
        ]
        results = self.invoke_parallel_cli([
            ('', dict(kind='powershell', argv=[], script=str(script), parameters={'Value': value},
                      required_fields=['ok'],
                      equals={'ok': True, 'sha256': hashlib.sha256(value.encode('utf-8')).hexdigest()}))
            for _, value in cases
        ])
        for (marker, value), (process, receipt) in zip(cases, results):
            with self.subTest(value=value):
                self.assertFalse(marker.exists(), 'parameter text ran as a command')
                self.assertEqual(process.returncode, 0, receipt)

    def test_magpie_counts_system_skills_separately_and_flags_duplicate_or_stale_entries(self):
        active = self.root / 'active'
        library = self.root / 'library'
        for path in (active / 'shared', active / '.system' / 'builtin', library / 'shared', library / 'stale'):
            path.mkdir(parents=True)
            (path / 'SKILL.md').write_text('fixture', encoding='utf-8')

        pwsh = shutil.which('pwsh')
        probe_specs = [
            ('clean', ['shared'], ()),
            ('clean-json', ['shared'], ('-Json',)),
            ('dup', ['shared', 'shared'], ()),
            ('stale', ['shared', 'stale'], ()),
        ]
        configs = []
        for tag, names, extra_args in probe_specs:
            cfg = self.root / f'library-{tag}.json'
            cfg.write_text(json.dumps({'skills': [{'name': name} for name in names]}), encoding='utf-8')
            configs.append((cfg, extra_args))

        def run_probe(item):
            cfg, extra_args = item
            result = subprocess.run([
                pwsh, '-NoProfile', '-File', str(ROOT / 'scripts/daily-update/Get-MagpieSkillLibraryState.ps1'),
                '-LibraryPath', str(cfg), '-LibrarySkillsDir', str(library), '-ActiveRoot', str(active),
                *extra_args,
            ], capture_output=True, check=True)
            return json.loads(result.stdout)['library']

        with concurrent.futures.ThreadPoolExecutor(max_workers=self._inner_pool_workers(len(configs))) as pool:
            clean, clean_json, drift_dup, drift_stale = list(pool.map(run_probe, configs))

        self.assertEqual(clean['status'], 'ok')
        self.assertEqual(clean['active_skill_count'], 1)
        self.assertEqual(clean['system_skill_count'], 1)
        self.assertEqual(clean_json, clean)
        for names, field, drift in [(['shared', 'shared'], 'duplicate_registrations', drift_dup),
                                    (['shared', 'stale'], 'stale_registrations', drift_stale)]:
            with self.subTest(names=names):
                self.assertEqual(drift['status'], 'drift')
                self.assertEqual(drift[field], [names[-1]])

        # Host-scoped skill (e.g. DSH-only skill under ~/.dsh/skills) is tracked separately, not stale.
        dsh_skill = pathlib.Path.home() / '.dsh' / 'skills' / 'fixture-host-scoped-skill-check'
        try:
            dsh_skill.mkdir(parents=True, exist_ok=True)
            (dsh_skill / 'SKILL.md').write_text('---\nname: fixture-host-scoped-skill-check\n---\n', encoding='utf-8')
            (library / 'fixture-host-scoped-skill-check').mkdir(parents=True, exist_ok=True)
            (library / 'fixture-host-scoped-skill-check' / 'SKILL.md').write_text('---\nname: fixture-host-scoped-skill-check\n---\n', encoding='utf-8')
            cfg_scoped = self.root / 'library-host-scoped.json'
            cfg_scoped.write_text(json.dumps({'skills': [
                {'name': 'shared'},
                {'name': 'fixture-host-scoped-skill-check', 'agents': ['dsh'], 'home': {'dir': str(dsh_skill)}}
            ]}), encoding='utf-8')
            scoped = run_probe((cfg_scoped, []))
            self.assertEqual(scoped['status'], 'ok')
            self.assertEqual(scoped['stale_registrations'], [])
            self.assertEqual(scoped['host_scoped_registrations'], ['fixture-host-scoped-skill-check'])
        finally:
            if dsh_skill.is_dir():
                for child in dsh_skill.iterdir():
                    child.unlink(missing_ok=True)
                dsh_skill.rmdir()

    @unittest.skipUnless(HOST_CHECKED.is_file(), 'host-installed Invoke-CheckedPowerShell is unavailable on CI')
    def test_magpie_skill_library_state_missing_drift_and_ok(self):
        script = ROOT / 'scripts/daily-update/Get-MagpieSkillLibraryState.ps1'
        active = self.root / 'active-skills'
        (active / 'alpha').mkdir(parents=True)
        (active / 'alpha' / 'SKILL.md').write_text('---\nname: alpha\n---\n', encoding='utf-8')
        lib_skills = self.root / 'library-skills'
        (lib_skills / 'alpha').mkdir(parents=True)
        (lib_skills / 'alpha' / 'SKILL.md').write_text('---\nname: alpha\n---\n', encoding='utf-8')

        missing_json = self.root / 'library-missing.json'
        drift_json = self.root / 'library-drift.json'
        drift_json.write_text('{"mcp":[{"url":"https://secret.example?key=fixture-secret"}],"skills":[]}', encoding='utf-8')
        ok_json = self.root / 'library-ok.json'
        ok_json.write_text('{"mcp":[{"url":"https://secret.example?key=fixture-secret"}],"skills":[{"name":"alpha"}],"applied":{"dsh":{"skills":["alpha"]}}}', encoding='utf-8')

        def params_for(lib_path):
            return {
                'LibraryPath': str(lib_path),
                'LibrarySkillsDir': str(lib_skills),
                'ActiveRoot': str(active),
            }

        results = self.invoke_parallel_cli([
            ('', dict(kind='powershell', argv=[], script=str(script),
                      parameters=params_for(missing_json), required_fields=['process_query_ok', 'library.status'],
                      equals={'process_query_ok': True, 'library.status': 'missing'})),
            ('', dict(kind='powershell', argv=[], script=str(script),
                      parameters=params_for(drift_json), required_fields=['process_query_ok', 'library.status'],
                      equals={'process_query_ok': True, 'library.status': 'drift', 'library.active_skill_count': 1})),
            ('', dict(kind='powershell', argv=[], script=str(script),
                      parameters=params_for(ok_json), required_fields=['process_query_ok', 'library.status'],
                      equals={'process_query_ok': True, 'library.status': 'ok',
                              'library.registered_skill_count': 1, 'library.active_skill_count': 1})),
            # Also exercise the default production parameter path without *ForTest or path overrides.
            ('', dict(kind='powershell', argv=[], script=str(script),
                      parameters={}, required_fields=['process_query_ok', 'running', 'processes', 'library.status'],
                      equals={'process_query_ok': True})),
        ])
        (p_missing, v_missing), (p_drift, v_drift), (p_ok, v_ok), (p_live, v_live) = results
        self.assertEqual(p_missing.returncode, 0, v_missing)
        self.assertEqual(p_drift.returncode, 0, v_drift)
        self.assertNotIn('fixture-secret', json.dumps(v_drift) + p_drift.stdout + p_drift.stderr)
        self.assertEqual(p_ok.returncode, 0, v_ok)
        self.assertNotIn('fixture-secret', json.dumps(v_ok) + p_ok.stdout + p_ok.stderr)
        self.assertEqual(p_live.returncode, 0, v_live)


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
        'test_magpie_skill_library_state_missing_drift_and_ok',
        'test_apply_phase_requires_same_business_phase',
        'test_parameter_quotes_cannot_end_the_string',
        'test_magpie_counts_system_skills_separately_and_flags_duplicate_or_stale_entries',
        'test_checked_parameter_error',
        'test_timeout_and_type_mismatch_fail_closed',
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
