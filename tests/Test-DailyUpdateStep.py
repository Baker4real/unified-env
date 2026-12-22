"""Public CLI regression for immutable, single-process daily receipts."""
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/daily-update/daily-update-step.py'
HOST_CHECKED = pathlib.Path('D:/Codex/.codex/scripts/Invoke-CheckedPowerShell.ps1')


class StepTests(unittest.TestCase):
    def setUp(self):
        pathlib.Path('D:/agents/run-evidence').mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir='D:/agents/run-evidence', prefix='step-fixture-')
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name) / '20261110-120000'
        self.root.mkdir()

    def invoke(self, source, **contract):
        spec = dict(command_id='fixture', kind='native', argv=[sys.executable, '-c', source],
                    required_fields=['ok'], equals={'ok': True})
        spec.update(contract)
        if spec['kind'] == 'powershell':
            spec.pop('argv', None)
        path = self.root / ('spec-' + str(len(list(self.root.glob('spec-*')))) + '.json')
        path.write_text(json.dumps(spec), encoding='utf-8')
        receipt = path.with_suffix('.receipt.json')
        run = subprocess.run([sys.executable, '-B', str(SCRIPT), 'run', '--spec', str(path),
                              '--receipt', str(receipt)], capture_output=True, text=True, encoding='utf-8')
        return run, json.loads(receipt.read_text(encoding='utf-8'))

    def test_failure_cannot_be_replaced_by_later_success(self):
        failed, first = self.invoke('raise SystemExit(7)')
        passed, second = self.invoke('print(\'{"ok":true}\')')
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
        script = self.root / 'phase-output.ps1'
        script.write_text('param([string]$Mode)\n@{ok=$true;phase="Prepare"}|ConvertTo-Json -Compress', encoding='utf-8')
        process, receipt = self.invoke('', kind='powershell', script=str(script),
                                       parameters={'Mode': 'Apply'}, phase='Apply')
        self.assertNotEqual(process.returncode, 0)
        self.assertFalse(receipt['phase_ok'])
        script.write_text('param([string]$Mode)\n@{ok=$true;phase=$Mode;version="7.7.0"}|ConvertTo-Json -Compress', encoding='utf-8')
        process, receipt = self.invoke('', kind='powershell', script=str(script),
                                       parameters={'Mode': 'Apply'}, phase='Apply',
                                       equals={'ok': True, 'version': '7.7.0'})
        self.assertEqual(process.returncode, 0, receipt)
        self.assertTrue(receipt['phase_ok'])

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
        marker = self.root / 'injected.txt'
        script = self.root / 'echo.ps1'
        script.write_text('param([string]$Value)\n$bytes = [Text.Encoding]::UTF8.GetBytes($Value)\n'
                          '[ordered]@{ ok = $true; sha256 = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant() }'
                          ' | ConvertTo-Json -Compress\n', encoding='utf-8')
        for value in ('a’; Set-Content -LiteralPath ' + str(marker) + ' -Value x; ’',
                      "it's ‘a‚‛’ and ''"):
            with self.subTest(value=value):
                process, receipt = self.invoke('', kind='powershell', argv=[], script=str(script),
                    parameters={'Value': value}, required_fields=['ok'],
                    equals={'ok': True, 'sha256': hashlib.sha256(value.encode('utf-8')).hexdigest()})
                self.assertFalse(marker.exists(), 'parameter text ran as a command')
                self.assertEqual(process.returncode, 0, receipt)

    def test_magpie_counts_system_skills_separately_and_flags_duplicate_or_stale_entries(self):
        active = self.root / 'active'
        library = self.root / 'library'
        config = self.root / 'library.json'
        for path in (active / 'shared', active / '.system' / 'builtin', library / 'shared', library / 'stale'):
            path.mkdir(parents=True)
            (path / 'SKILL.md').write_text('fixture', encoding='utf-8')

        def probe(names, extra_args=()):
            config.write_text(json.dumps({'skills': [{'name': name} for name in names]}), encoding='utf-8')
            result = subprocess.run([
                shutil.which('pwsh'), '-NoProfile', '-File', str(ROOT / 'scripts/daily-update/Get-MagpieSkillLibraryState.ps1'),
                '-LibraryPath', str(config), '-LibrarySkillsDir', str(library), '-ActiveRoot', str(active),
                *extra_args,
            ], capture_output=True, check=True)
            return json.loads(result.stdout)['library']

        clean = probe(['shared'])
        self.assertEqual(clean['status'], 'ok')
        self.assertEqual(clean['active_skill_count'], 1)
        self.assertEqual(clean['system_skill_count'], 1)
        self.assertEqual(probe(['shared'], ('-Json',)), clean)
        for names, field in [(['shared', 'shared'], 'duplicate_registrations'),
                             (['shared', 'stale'], 'stale_registrations')]:
            with self.subTest(names=names):
                drift = probe(names)
                self.assertEqual(drift['status'], 'drift')
                self.assertEqual(drift[field], [names[-1]])

    @unittest.skipUnless(HOST_CHECKED.is_file(), 'host-installed Invoke-CheckedPowerShell is unavailable on CI')
    def test_magpie_skill_library_state_missing_drift_and_ok(self):
        script = ROOT / 'scripts/daily-update/Get-MagpieSkillLibraryState.ps1'
        active = self.root / 'active-skills'
        (active / 'alpha').mkdir(parents=True)
        (active / 'alpha' / 'SKILL.md').write_text('---\nname: alpha\n---\n', encoding='utf-8')
        lib_skills = self.root / 'library-skills'
        (lib_skills / 'alpha').mkdir(parents=True)
        (lib_skills / 'alpha' / 'SKILL.md').write_text('---\nname: alpha\n---\n', encoding='utf-8')
        lib_json = self.root / 'library.json'
        base_params = {
            'LibraryPath': str(lib_json),
            'LibrarySkillsDir': str(lib_skills),
            'ActiveRoot': str(active),
        }
        process, value = self.invoke('', kind='powershell', argv=[], script=str(script),
            parameters=base_params, required_fields=['process_query_ok', 'library.status'],
            equals={'process_query_ok': True, 'library.status': 'missing'})
        self.assertEqual(process.returncode, 0, value)

        lib_json.write_text('{"mcp":[{"url":"https://secret.example?key=fixture-secret"}],"skills":[]}', encoding='utf-8')
        process, value = self.invoke('', kind='powershell', argv=[], script=str(script),
            parameters=base_params, required_fields=['process_query_ok', 'library.status'],
            equals={'process_query_ok': True, 'library.status': 'drift', 'library.active_skill_count': 1})
        self.assertEqual(process.returncode, 0, value)
        self.assertNotIn('fixture-secret', json.dumps(value) + process.stdout + process.stderr)

        lib_json.write_text('{"mcp":[{"url":"https://secret.example?key=fixture-secret"}],"skills":[{"name":"alpha"}],"applied":{"dsh":{"skills":["alpha"]}}}', encoding='utf-8')
        process, value = self.invoke('', kind='powershell', argv=[], script=str(script),
            parameters=base_params, required_fields=['process_query_ok', 'library.status'],
            equals={'process_query_ok': True, 'library.status': 'ok',
                    'library.registered_skill_count': 1, 'library.active_skill_count': 1})
        self.assertEqual(process.returncode, 0, value)
        self.assertNotIn('fixture-secret', json.dumps(value) + process.stdout + process.stderr)

        # Also exercise the default production parameter path without *ForTest or path overrides.
        process, live_val = self.invoke('', kind='powershell', argv=[], script=str(script),
            parameters={}, required_fields=['process_query_ok', 'running', 'processes', 'library.status'],
            equals={'process_query_ok': True})
        self.assertEqual(process.returncode, 0, live_val)


if __name__ == '__main__':
    unittest.main()
