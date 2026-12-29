"""Pre-UAC public entry must reject incomplete phases without starting any child update."""
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
STEP = ROOT / 'scripts/daily-update/daily-update-step.py'
LAUNCHER = ROOT / 'scripts/daily-update/Invoke-ElevatedUpdate.ps1'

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


class ElevatedTests(unittest.TestCase):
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
        pathlib.Path('D:/agents/run-evidence').mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir='D:/agents/run-evidence', prefix='elevation-contract-')
        self.addCleanup(self.temp.cleanup)
        self.run = pathlib.Path(self.temp.name) / '20261116-120000'
        self.run.mkdir()
        self.marker = self.run / 'unexpected.txt'
        self.script = self.run / 'update.ps1'
        self.script.write_text("param([string]$Mode='Prepare')\nSet-Content -LiteralPath '"+str(self.marker)+"' -Value unexpected", encoding='utf-8')
        self.spec = {'command_id': 'elevated-fixture', 'kind': 'powershell', 'script': str(self.script),
                     'parameters': {'Mode': 'Apply'}, 'phase': 'Apply', 'equals': {'ok': True, 'version': '1.2.3', 'status': 'activated'}}
        self.path = self.run / 'step.json'

    def invoke(self, *, receipt=None, standalone=False):
        self.path.write_text(json.dumps(self.spec), encoding='utf-8')
        receipt_arg = str(self.run / 'receipt.json') if receipt is None else str(receipt)
        if standalone:
            return subprocess.run([shutil.which('pwsh'), '-NoProfile', '-NonInteractive', '-File', str(LAUNCHER),
                                   '-Mode', 'Validate', '-Spec', str(self.path), '-Receipt', receipt_arg,
                                   '-Python', sys.executable], capture_output=True, text=True, encoding='utf-8',
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        params = {'Mode': 'Validate', 'Spec': str(self.path), 'Receipt': receipt_arg, 'Python': sys.executable}
        req = json.dumps({'script': str(LAUNCHER), 'params': params, 'cwd': str(ROOT)}, ensure_ascii=False)
        self._worker.stdin.write(req + '\n')
        self._worker.stdin.flush()
        line = self._worker.stdout.readline()
        if not line:
            err = self._worker.stderr.read() if self._worker.stderr else ''
            raise RuntimeError(f'pwsh worker exited unexpectedly: {err}')
        resp = json.loads(line)
        return subprocess.CompletedProcess([str(LAUNCHER)], resp['returncode'], resp['stdout'], resp['stderr'])

    def test_missing_phase_is_refused_before_uac_or_update(self):
        self.spec.pop('phase')
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.run/'receipt.json').exists())
        self.assertIn('pre-elevation-contract-rejected', result.stdout)

    def test_elevation_requires_target_version_and_success_predicates(self):
        self.spec['equals'] = {'ok': True}
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout).get("reason"), "activation-status-and-target-version-required")
        self.assertFalse(self.marker.exists())

    def test_legacy_version_key_reports_safe_reason_without_running_child(self):
        self.spec["equals"] = {"ok": True, "status": "updated", "new_version": "private-fixture"}
        self.path.write_text(json.dumps(self.spec), encoding="utf-8")
        result = subprocess.run([sys.executable, "-B", str(STEP), "validate", "--spec", str(self.path),
                                 "--require-phase"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 2)
        rejection = json.loads(result.stdout)
        self.assertEqual(rejection.get("error_code"), "activation-status-and-target-version-required")
        self.assertFalse(rejection["ok"])
        self.assertNotIn("private-fixture", result.stdout + result.stderr)
        self.assertFalse(self.marker.exists())

    def test_missing_script_argument_is_rejected_before_uac(self):
        self.script.write_text('param([Parameter(Mandatory)][string]$PackageName,[string]$Mode)', encoding='utf-8')
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.run/'receipt.json.launch.json').exists())

    def test_unknown_or_invalid_script_parameter_is_rejected_before_uac(self):
        self.script.write_text("param([ValidateSet('Prepare')][string]$Mode)", encoding='utf-8')
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.spec['parameters']['Unknown'] = 'x'
        self.script.write_text('param([string]$Mode)', encoding='utf-8')
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)

    def test_named_parameter_set_cannot_be_skipped_via_all_sets(self):
        self.script.write_text("param([ValidateSet('Apply')][string]$Mode,[Parameter(Mandatory,ParameterSetName='Target')][string]$PackageName)", encoding='utf-8')
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.marker.exists())

    def test_existing_lifecycle_sidecar_is_rejected_during_validation(self):
        (self.run/'receipt.json.launched.json').write_text('{"old":true}', encoding='utf-8')
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('launch-evidence-already-exists', result.stdout)
        self.assertFalse((self.run/'receipt.json.launch.json').exists())

    def test_duplicate_case_insensitive_mode_is_rejected(self):
        self.spec['parameters']['mode'] = 'Prepare'
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.marker.exists())

    def test_relative_receipt_is_refused_consistently(self):
        result = self.invoke(receipt='review-receipt.json')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((ROOT/'review-receipt.json.launch.json').exists())

    def test_explicit_apply_can_be_validated_without_executing_it(self):
        # Retain one standalone pwsh subprocess smoke covering the public CLI launcher contract.
        result = self.invoke(standalone=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value['phase'], 'Apply')
        self.assertEqual(value['status'], 'validated-not-elevated')
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.run/'receipt.json').exists())

    def test_rollback_validation_identifies_the_launching_runtime(self):
        self.spec["parameters"]["Mode"] = self.spec["phase"] = "Rollback"
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        shell = pathlib.Path(shutil.which("pwsh"))
        expected = hashlib.sha256(shell.read_bytes()).hexdigest()
        self.assertEqual(json.loads(result.stdout).get("pwsh_sha256"), expected)
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.run / "receipt.json").exists())


if __name__ == '__main__':
    unittest.main()
