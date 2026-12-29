"""Exercise the read-only daily receipt reader through its PowerShell CLI."""
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/daily-update/Read-DailyUpdateEvidence.ps1'

_PWSH_WORKER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::InputEncoding = $utf8
[Console]::OutputEncoding = $utf8
$baseLocation = (Get-Location).Path
$baseEnv = @{}
foreach ($entry in [Environment]::GetEnvironmentVariables().GetEnumerator()) {
    $baseEnv[[string]$entry.Key] = [string]$entry.Value
}
while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ($line -eq '__QUIT__') { break }
    $req = $line | ConvertFrom-Json -AsHashtable
    $scriptPath = [string]$req['script']
    $params = @{}
    if ($req.ContainsKey('params') -and $null -ne $req['params']) {
        foreach ($k in $req['params'].Keys) { $params[$k] = $req['params'][$k] }
    }
    $cwd = if ($req.ContainsKey('cwd') -and $req['cwd']) { [string]$req['cwd'] } else { $baseLocation }
    $origErr = [Console]::Error
    $errWriter = [IO.StringWriter]::new()
    $outText = ''
    $errText = ''
    $exitCode = 0
    try {
        Set-Location -LiteralPath $cwd
        [Console]::SetError($errWriter)
        $global:LASTEXITCODE = 0
        $raw = @(& {
            param($targetScript, $targetParams)
            & $targetScript @targetParams 2>&1
        } $scriptPath $params)
        $exitCode = if ($null -ne $global:LASTEXITCODE) { [int]$global:LASTEXITCODE } else { 0 }
        $outLines = [Collections.Generic.List[string]]::new()
        $errLines = [Collections.Generic.List[string]]::new()
        foreach ($item in $raw) {
            if ($item -is [Management.Automation.ErrorRecord]) {
                $errLines.Add($item.ToString())
            } else {
                $outLines.Add([string]$item)
            }
        }
        $outText = if ($outLines.Count -gt 0) { ($outLines -join "`r`n") + "`r`n" } else { '' }
        $ce = $errWriter.ToString()
        if ($ce) { $errLines.Add($ce) }
        $errText = ($errLines -join "`n")
    } catch {
        $exitCode = if ($global:LASTEXITCODE -and [int]$global:LASTEXITCODE -ne 0) { [int]$global:LASTEXITCODE } else { 1 }
        $errText = ($errWriter.ToString() + $_.ToString())
    } finally {
        [Console]::SetError($origErr)
        $errWriter.Dispose()
        $global:LASTEXITCODE = 0
        Set-Location -LiteralPath $baseLocation
        $currentEnv = [Environment]::GetEnvironmentVariables()
        foreach ($k in @($currentEnv.Keys)) {
            if (-not $baseEnv.ContainsKey([string]$k)) { [Environment]::SetEnvironmentVariable([string]$k, $null) }
        }
        foreach ($kv in $baseEnv.GetEnumerator()) {
            if ([Environment]::GetEnvironmentVariable($kv.Key) -cne $kv.Value) {
                [Environment]::SetEnvironmentVariable($kv.Key, $kv.Value)
            }
        }
    }
    $resp = [ordered]@{ returncode = $exitCode; stdout = $outText; stderr = $errText } | ConvertTo-Json -Compress
    [Console]::Out.WriteLine($resp)
    [Console]::Out.Flush()
}
"""


class EvidenceReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._worker = subprocess.Popen(
            [shutil.which('pwsh'), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', _PWSH_WORKER_SCRIPT],
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    @classmethod
    def tearDownClass(cls):
        proc = getattr(cls, '_worker', None)
        if proc is not None:
            cls._worker = None
            try:
                if proc.stdin and not proc.stdin.closed:
                    try:
                        proc.stdin.write('__QUIT__\n')
                        proc.stdin.flush()
                    except OSError:
                        pass
                    proc.stdin.close()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait(timeout=5)
            finally:
                for pipe in (proc.stdout, proc.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except OSError:
                            pass
        super().tearDownClass()

    def setUp(self):
        parent = pathlib.Path('D:/agents/run-evidence')
        parent.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix='daily-evidence-fixture-', dir=parent)
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)

    def receipt(self, name, units, canonical=False, absolute=False):
        path = self.root / name
        path.mkdir()
        manifest = path / 'scope-manifest.json'
        value = {'units': units}
        manifest.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        digest = hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
            separators=(',', ':')).encode('utf-8') if canonical else manifest.read_bytes()).hexdigest()
        hash_field = 'scope_manifest_canonical_sha256' if canonical else 'scope_manifest_sha256'
        (path / 'scope-checkpoint.json').write_text(json.dumps({'status': 'complete',
            'scope_manifest': str(manifest) if absolute else 'scope-manifest.json', hash_field: digest}), encoding='utf-8')
        for unit in units:
            refs = unit.get('evidence', [])
            for ref in [refs] if isinstance(refs, str) else refs:
                evidence = path / ref
                evidence.parent.mkdir(parents=True, exist_ok=True)
                evidence.write_text('{}', encoding='utf-8')
        (path / 'RESULT.md').write_text('# 需要用户裁决\n\n本次无新增裁决。\n\n# 结果\n\n通过\n'.replace('\\n', '\n'), encoding='utf-8')
        return path

    def invoke(self, path, previous=None, budget=6000, *, standalone=False):
        if standalone:
            args = [shutil.which('pwsh'), '-NoLogo', '-NoProfile', '-NonInteractive', '-File',
                    str(SCRIPT), '-RunDirectory', str(path), '-MaxTotalBytes', str(budget)]
            if previous:
                args.extend(['-PreviousRunDirectory', str(previous)])
            return subprocess.run(args, cwd=ROOT, capture_output=True, encoding='utf-8',
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        params = {'RunDirectory': str(path), 'MaxTotalBytes': int(budget)}
        if previous:
            params['PreviousRunDirectory'] = str(previous)
        req = json.dumps({'script': str(SCRIPT), 'params': params, 'cwd': str(ROOT)}, ensure_ascii=False)
        self._worker.stdin.write(req + '\n')
        self._worker.stdin.flush()
        line = self._worker.stdout.readline()
        if not line:
            err = self._worker.stderr.read() if self._worker.stderr else ''
            raise RuntimeError(f'pwsh worker exited unexpectedly: {err}')
        resp = json.loads(line)
        return subprocess.CompletedProcess([str(SCRIPT)], resp['returncode'], resp['stdout'], resp['stderr'])

    def test_only_changed_rows_and_fixed_budget(self):
        units = [{'id': 'item-' + str(i), 'status': 'complete', 'evidence': 'result.json'} for i in range(120)]
        before = self.receipt('before', units)
        units[-1] = {'id': 'item-119', 'status': 'blocked', 'evidence': 'blocked.json'}
        after = self.receipt('after', units)
        hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.root.rglob('*') if p.is_file()}
        # Retain one standalone pwsh subprocess smoke covering the full public CLI path.
        result = self.invoke(after, before, standalone=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertLessEqual(len(result.stdout.encode('utf-8')), 6000)
        value = json.loads(result.stdout)
        self.assertEqual(value['unchanged_count'], 119)
        self.assertEqual([r['id'] for r in value['changes']], ['item-119'])
        self.assertEqual(value['changes'][0]['status'], 'blocked')
        self.assertEqual(hashes, {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in hashes})

    def test_failed_checkpoint_with_all_units_processed_remains_readable_but_failed(self):
        units = [{'id': f'unit-{i}', 'status': 'processed', 'evidence': 'result.json'} for i in range(9)]
        path = self.receipt('conflict', units)
        checkpoint_path = path / 'scope-checkpoint.json'
        checkpoint = json.loads(checkpoint_path.read_text(encoding='utf-8'))
        checkpoint.update(status='failed', counts={'processed': 8, 'failed': 1,
            'pending': 0, 'skipped': 0, 'running': 0}, scope_total=9)
        checkpoint_path.write_text(json.dumps(checkpoint), encoding='utf-8')

        result = self.invoke(path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        value = json.loads(result.stdout)
        self.assertTrue(value['ok'])
        self.assertEqual(value['counts'], {'processed': 9})
        self.assertEqual(value['scope_status'], 'completed')
        self.assertEqual(value['checkpoint_status'], 'failed')
        self.assertTrue(value['checkpoint_conflict'])
        self.assertEqual(value['run_status'], 'failed')

    def test_hash_drift_is_rejected(self):
        path = self.receipt('drift', [])
        (path / 'scope-manifest.json').write_text('{"units":[] }', encoding='utf-8')
        result = self.invoke(path)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(json.loads(result.stdout)['ok'])

    def test_canonical_python_contract_and_absolute_manifest_reference(self):
        unit = {'id': '中文组件', 'status': 'manual-review', 'evidence': 'nested/finding.json',
                'last_observed_at': '2026-10-26T10:46:31.101961+08:00',
                'details': {'z': '安全审核', 'a': ['🙂', True, 1.5, None]}}
        path = self.receipt('canonical', [unit], canonical=True, absolute=True)
        result = self.invoke(path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value['receipt_contract'], 'canonical')
        self.assertEqual(value['changes'][0]['status'], 'manual-review')
        self.assertNotIn('安全审核', result.stdout)
        manifest = path / 'scope-manifest.json'
        data = json.loads(manifest.read_text(encoding='utf-8'))
        data['units'][0]['details']['a'][2] = 2.5
        manifest.write_text(json.dumps(data), encoding='utf-8')
        self.assertNotEqual(self.invoke(path).returncode, 0)

    def test_recorded_legacy_canonical_subset_contract(self):
        path = self.root / 'legacy'
        path.mkdir()
        binding = {'scope_id': 'legacy-test', 'required': ['closure'], 'owners': {'root': ['closure']}}
        scope = dict(binding, started_at='2026-10-21T02:02:44+08:00')
        (path / 'scope.json').write_text(json.dumps(scope), encoding='utf-8')
        digest = hashlib.sha256(json.dumps(binding, ensure_ascii=False, sort_keys=True,
            separators=(',', ':')).encode('utf-8')).hexdigest()
        checkpoint = {'scope_id': 'legacy-test', 'required_count': 1, 'scope_manifest_sha256': digest,
            'status': 'running', 'contracts': [{'id': 'closure', 'status': 'pending', 'evidence': []}]}
        (path / 'scope-checkpoint.json').write_text(json.dumps(checkpoint), encoding='utf-8')
        result = self.invoke(path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['receipt_contract'], 'legacy-canonical-subset')
        scope['owners']['root'] = []
        (path / 'scope.json').write_text(json.dumps(scope), encoding='utf-8')
        self.assertNotEqual(self.invoke(path).returncode, 0)

    def test_referenced_findings_change_without_status_change(self):
        units = [{'id': 'closure', 'status': 'blocked', 'evidence': 'closure.json'}]
        before = self.receipt('before', units)
        after = self.receipt('after', units)
        marker = 'fixture-sensitive-finding-detail'
        (after / 'closure.json').write_text(json.dumps({'findings': [marker]}), encoding='utf-8')
        result = self.invoke(after, before)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value['changed_count'], 1)
        self.assertEqual(value['unchanged_count'], 0)
        self.assertNotIn(marker, result.stdout + result.stderr)
        (after / 'closure.json').unlink()
        self.assertNotEqual(self.invoke(after).returncode, 0)

    def test_clock_only_changes_are_ignored_but_versions_are_not(self):
        unit = {'id': 'runtime', 'status': 'complete', 'version': '1.0.0',
                'evidence': 'runtime.json', 'observed_at': '2026-10-21T01:00:00+08:00'}
        before = self.receipt('before', [unit])
        after = self.receipt('after', [dict(unit, observed_at='2026-10-26T01:00:00+08:00')])
        value = json.loads(self.invoke(after, before).stdout)
        self.assertEqual(value['unchanged_count'], 1)
        upgraded = self.receipt('upgraded', [dict(unit, version='1.0.1')])
        value = json.loads(self.invoke(upgraded, before).stdout)
        self.assertEqual(value['changed_count'], 1)

    def test_valid_unknown_fields_are_hashed_without_being_echoed(self):
        marker = 'fixture-private-config-value'
        path = self.receipt('projection', [{'id': 'runtime', 'status': 'complete',
            'evidence': 'runtime.json', 'private_config': marker}])
        result = self.invoke(path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(marker, result.stdout + result.stderr)
        self.assertEqual(set(json.loads(result.stdout)['changes'][0]), {'id', 'status', 'evidence'})

    def test_decisions_are_prioritized_and_budget_omissions_are_explicit(self):
        units = [{'id': '组件-' + str(i), 'status': 'blocked', 'evidence': 'finding.json'} for i in range(80)]
        path = self.receipt('decisions', units)
        (path / 'RESULT.md').write_text('# 需要用户裁决\n\n请选择修复方案：' + '人工处理事项。' * 70 + '\n', encoding='utf-8')
        full = self.invoke(path)
        self.assertEqual(full.returncode, 0, full.stdout + full.stderr)
        value = json.loads(full.stdout)
        self.assertIsNotNone(value['decisions'])
        self.assertIn(value['decisions_status'], ['included', 'truncated'])
        self.assertGreater(value['omitted_count'], 0)
        self.assertLessEqual(len(full.stdout.encode('utf-8')), 6000)
        tight = self.invoke(path, budget=1200)
        self.assertEqual(tight.returncode, 0, tight.stdout + tight.stderr)
        value = json.loads(tight.stdout)
        self.assertLessEqual(len(tight.stdout.encode('utf-8')), 1200)
        self.assertEqual(value['decisions_status'], 'omitted-budget')
        self.assertGreater(value['decisions_omitted_rows'], 0)

    def test_manifest_and_evidence_references_cannot_escape_run(self):
        path = self.receipt('boundaries', [{'id': 'x', 'status': 'complete', 'evidence': 'safe.json'}])
        checkpoint_path = path / 'scope-checkpoint.json'
        checkpoint = json.loads(checkpoint_path.read_text(encoding='utf-8'))
        checkpoint['scope_manifest'] = '../scope-manifest.json'
        checkpoint_path.write_text(json.dumps(checkpoint), encoding='utf-8')
        self.assertNotEqual(self.invoke(path).returncode, 0)
        checkpoint['scope_manifest'] = 'scope-manifest.json'
        manifest = path / 'scope-manifest.json'
        manifest.write_text(json.dumps({'units': [{'id': 'x', 'status': 'complete', 'evidence': '../outside.json'}]}), encoding='utf-8')
        checkpoint['scope_manifest_sha256'] = hashlib.sha256(manifest.read_bytes()).hexdigest()
        checkpoint_path.write_text(json.dumps(checkpoint), encoding='utf-8')
        self.assertNotEqual(self.invoke(path).returncode, 0)

    def test_reparse_evidence_is_rejected(self):
        path = self.receipt('reparse', [{'id': 'x', 'status': 'complete', 'evidence': 'link/finding.json'}])
        target = path / 'target'
        (path / 'link').rename(target)
        try:
            (path / 'link').symlink_to(target, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        self.assertNotEqual(self.invoke(path).returncode, 0)

    def test_missing_checkpoint_is_not_empty_success(self):
        result = self.invoke(self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(json.loads(result.stdout)['ok'])

    def test_invalid_status_and_unknown_fields_are_not_echoed(self):
        secret = 'fixture-sensitive-marker'
        path = self.receipt('invalid', [{'id': 'item', 'status': secret, 'token': secret}])
        result = self.invoke(path)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(secret, result.stdout + result.stderr)

    def test_result_md_without_decision_section_reports_fixed_reason(self):
        path = self.receipt('missing-decision-heading', [{'id': 'a', 'status': 'processed', 'evidence': 'a.json'}])
        (path / 'RESULT.md').write_text('# 结果\n\n仅有摘要，没有裁决标题。\n', encoding='utf-8')
        result = self.invoke(path)
        self.assertNotEqual(result.returncode, 0)
        value = json.loads(result.stdout)
        self.assertFalse(value['ok'])
        self.assertEqual(value['status'], 'invalid-receipt-or-budget')
        self.assertEqual(value['reason'], 'decision-section-projection-failed')
        self.assertIn('需要用户裁决', value['next_action'])


class MagpieLibraryStepContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='magpie-step-contract-')
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)

    def _run_probe(self, active, lib_dir, cfg):
        pwsh = shutil.which('pwsh')
        self.assertTrue(pwsh, 'pwsh is required')
        result = subprocess.run([
            pwsh, '-NoProfile', '-File', str(ROOT / 'scripts/daily-update/Get-MagpieSkillLibraryState.ps1'),
            '-LibraryPath', str(cfg), '-LibrarySkillsDir', str(lib_dir), '-ActiveRoot', str(active),
        ], capture_output=True, text=True, encoding='utf-8', check=True)
        return json.loads(result.stdout)

    def test_top_level_ok_matches_library_status_and_passes_finalize_step_receipt(self):
        import datetime as dt
        import importlib.util

        active = self.root / 'active'
        (active / 'alpha').mkdir(parents=True)
        (active / 'alpha' / 'SKILL.md').write_text('---\nname: alpha\n---\n', encoding='utf-8')
        lib_dir = self.root / 'lib'
        (lib_dir / 'alpha').mkdir(parents=True)
        (lib_dir / 'alpha' / 'SKILL.md').write_text('---\nname: alpha\n---\n', encoding='utf-8')

        cfg_ok = self.root / 'library-ok.json'
        cfg_ok.write_text(json.dumps({'skills': [{'name': 'alpha'}]}), encoding='utf-8')
        cfg_drift = self.root / 'library-drift.json'
        cfg_drift.write_text(json.dumps({'skills': []}), encoding='utf-8')
        cfg_missing = self.root / 'library-missing.json'

        ok_out = self._run_probe(active, lib_dir, cfg_ok)
        drift_out = self._run_probe(active, lib_dir, cfg_drift)
        missing_out = self._run_probe(active, lib_dir, cfg_missing)

        self.assertIs(ok_out.get('ok'), True)
        self.assertEqual(ok_out['library']['status'], 'ok')
        self.assertIs(drift_out.get('ok'), False)
        self.assertEqual(drift_out['library']['status'], 'drift')
        self.assertIs(missing_out.get('ok'), False)
        self.assertEqual(missing_out['library']['status'], 'missing')

        scripts_dir = str(ROOT / 'scripts/daily-update')
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        finalize_spec = importlib.util.spec_from_file_location(
            'finalize_run_contract_test', ROOT / 'scripts/daily-update/finalize-run.py'
        )
        finalize_mod = importlib.util.module_from_spec(finalize_spec)
        finalize_spec.loader.exec_module(finalize_mod)

        step_spec = {
            'command_id': 'magpie-library-state',
            'kind': 'powershell',
            'script': str(ROOT / 'scripts/daily-update/Get-MagpieSkillLibraryState.ps1'),
            'parameters': {},
            'required_fields': ['ok', 'process_query_ok', 'running', 'processes', 'library.status'],
            'equals': {'ok': True, 'process_query_ok': True, 'library.status': 'ok'},
            'timeout_seconds': 60,
        }
        spec_bytes = json.dumps(step_spec).encode('utf-8')
        now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
        receipt = {
            'schema_version': 1,
            'command_id': 'magpie-library-state',
            'phase': None,
            'spec_sha256': hashlib.sha256(spec_bytes).hexdigest(),
            'started_at': (now - dt.timedelta(seconds=2)).isoformat(timespec='seconds'),
            'finished_at': (now - dt.timedelta(seconds=1)).isoformat(timespec='seconds'),
            'process_status': 'exited',
            'exit_code': 0,
            'timeout': False,
            'ok': True,
            'phase_ok': True,
            'output_present': True,
            'json_object': True,
            'required_fields_ok': True,
            'predicates_ok': True,
            'stdout_bytes': len(json.dumps(ok_out).encode('utf-8')),
            'stdout_sha256': hashlib.sha256(json.dumps(ok_out).encode('utf-8')).hexdigest(),
        }
        finalize_mod.check_step_receipt(receipt, spec_bytes, now)

        # Negative control: omitting ok=True from step spec must still be refused by finalize-run.py.
        bad_spec = dict(step_spec, equals={'process_query_ok': True, 'library.status': 'ok'})
        bad_spec_bytes = json.dumps(bad_spec).encode('utf-8')
        bad_receipt = dict(receipt, spec_sha256=hashlib.sha256(bad_spec_bytes).hexdigest())
        with self.assertRaises(finalize_mod.Refusal) as ctx:
            finalize_mod.check_step_receipt(bad_receipt, bad_spec_bytes, now)
        self.assertEqual(str(ctx.exception), 'step-business-ok-predicate-required')


if __name__ == '__main__':
    unittest.main()
