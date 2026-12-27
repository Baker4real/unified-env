"""Resume uses the existing reader and binds its scope, never guesses the newest directory."""
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CLI = ROOT / 'scripts/daily-update/daily-update-resume.py'
WRAPPER = ROOT / 'scripts/daily-update/Resume-DailyUpdate.ps1'


class ResumeTests(unittest.TestCase):
    def setUp(self):
        pathlib.Path('D:/agents/run-evidence').mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir='D:/agents/run-evidence', prefix='resume-fixture-')
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.index = self.root / 'resume-index.json'
        for name in ('current', 'previous'):
            run = self.root / name
            run.mkdir()
            raw = json.dumps({'units': [{'id': 'check', 'status': 'pending', 'evidence': []}]}).encode()
            (run / 'scope-manifest.json').write_bytes(raw)
            (run / 'scope-checkpoint.json').write_text(json.dumps({'scope_manifest': 'scope-manifest.json',
                'scope_manifest_sha256': hashlib.sha256(raw).hexdigest()}), encoding='utf-8')
            (run / 'RESULT.md').write_text('# 需要用户裁决\n\n需核对兼容映射。\n\n# 结果\n', encoding='utf-8')

    def create(self):
        return subprocess.run([sys.executable, '-B', str(CLI), 'index', '--run-directory', str(self.root / 'current'),
            '--previous-run-directory', str(self.root / 'previous'), '--index-path', str(self.index)],
            capture_output=True, text=True, encoding='utf-8')

    def resume(self, budget=6000):
        return subprocess.run([shutil.which('pwsh'), '-NoProfile', '-File', str(WRAPPER),
            '-IndexPath', str(self.index), '-MaxTotalBytes', str(budget)], capture_output=True, text=True,
            encoding='utf-8', creationflags=subprocess.CREATE_NO_WINDOW)

    def test_correct_run_and_decisions_within_budget(self):
        created = self.create()
        self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
        result = self.resume()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        value = json.loads(result.stdout)
        self.assertTrue(value['ok'])
        self.assertEqual(pathlib.Path(value['run_directory']), self.root / 'current')
        self.assertEqual(value['resume']['unfinished_units'], ['check'])
        self.assertIn('兼容映射', result.stdout)
        self.assertLessEqual(len(result.stdout.encode()), 6000)

    def test_empty_unfinished_list_does_not_hide_historical_failure(self):
        run = self.root / 'current'
        raw = json.dumps({'units': [{'id': 'check', 'status': 'processed', 'evidence': []}]}).encode()
        (run / 'scope-manifest.json').write_bytes(raw)
        (run / 'scope-checkpoint.json').write_text(json.dumps({'scope_manifest': 'scope-manifest.json',
            'scope_manifest_sha256': hashlib.sha256(raw).hexdigest(), 'status': 'failed',
            'counts': {'processed': 0, 'failed': 1}}), encoding='utf-8')
        self.assertEqual(self.create().returncode, 0)
        result = self.resume(budget=2400)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        value = json.loads(result.stdout)
        self.assertTrue(value['ok'])
        self.assertEqual(value['resume']['unfinished_count'], 0)
        self.assertTrue(value['checkpoint_conflict'])
        self.assertEqual(value['run_status'], 'failed')

    def test_small_output_budget_does_not_invalidate_a_valid_receipt(self):
        self.assertEqual(self.create().returncode, 0)
        result = self.resume(budget=1650)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value['run_status'], 'incomplete')
        self.assertEqual(value['resume']['unfinished_units'], ['check'])
        self.assertIn(value['decisions_status'], ('omitted-budget', 'included'))
        if value['decisions_status'] == 'omitted-budget':
            self.assertGreater(value['decisions_omitted_rows'], 0)
            self.assertIsNone(value['decisions'])
        self.assertLessEqual(len(result.stdout.encode()), 1650)
        tiny = self.resume(budget=512)
        self.assertNotEqual(tiny.returncode, 0)
        self.assertEqual(json.loads(tiny.stdout)['status'], 'budget-too-small')
        self.assertLessEqual(len(tiny.stdout.encode()), 512)

    def test_scope_hash_drift_is_not_silent_empty_success(self):
        self.assertEqual(self.create().returncode, 0)
        with (self.root / 'current/scope-manifest.json').open('a') as handle:
            handle.write(' ')
        result = self.resume()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(json.loads(result.stdout)['ok'])
        self.assertEqual(json.loads(self.resume(budget=512).stdout)['status'], 'invalid-index-or-receipt')

    def test_many_pending_units_preserve_decisions_and_report_omission(self):
        run = self.root / 'current'
        raw = json.dumps({'units': [{'id': 'component-' + str(i) + '-pending-' + 'x' * 60,
                                    'status': 'pending', 'evidence': []} for i in range(90)]}).encode()
        (run / 'scope-manifest.json').write_bytes(raw)
        (run / 'scope-checkpoint.json').write_text(json.dumps({'scope_manifest': 'scope-manifest.json',
            'scope_manifest_sha256': hashlib.sha256(raw).hexdigest()}), encoding='utf-8')
        self.assertEqual(self.create().returncode, 0)
        result = self.resume()
        value = json.loads(result.stdout)
        self.assertEqual(result.returncode, 0, value)
        self.assertLessEqual(len(result.stdout.encode()), 6000)
        self.assertGreater(value['resume']['unfinished_omitted'], 0)
        self.assertEqual(value['resume']['unfinished_count'], 90)
        self.assertIn('兼容映射', result.stdout)

    def test_previous_drift_outside_path_and_unknown_schema_rejected(self):
        self.assertEqual(self.create().returncode, 0)
        original = self.index.read_bytes()
        for change in ({'run_directory': 'C:/Windows'}, {'schema_version': 99}, {'unexpected': 'private-fixture'}):
            value = json.loads(original)
            value.update(change)
            self.index.write_text(json.dumps(value), encoding='utf-8')
            result = self.resume()
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('private-fixture', result.stdout + result.stderr)
        self.index.write_bytes(original)
        (self.root / 'previous/RESULT.md').write_text('changed', encoding='utf-8')
        self.assertNotEqual(self.resume().returncode, 0)

    def test_non_object_unit_is_a_json_refusal(self):
        for units in (['check'], {'check': {'status': 'pending'}}):
            with self.subTest(units=units):
                (self.root / 'current/scope-manifest.json').write_text(json.dumps({'units': units}), encoding='utf-8')
                result = self.create()
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertFalse(json.loads(result.stdout)['ok'])

    def test_index_symlink_is_rejected(self):
        self.assertEqual(self.create().returncode, 0)
        real = self.root / 'real-index.json'
        self.index.rename(real)
        try:
            self.index.symlink_to(real)
        except OSError:
            self.skipTest('symlink privilege unavailable')
        self.assertNotEqual(self.resume().returncode, 0)

    def test_document_state_only_returns_reusable_pointer(self):
        state = self.root / 'document-state.json'
        state.write_text('{"schemaVersion":1,"documents":[]}', encoding='utf-8')
        result = subprocess.run([sys.executable, '-B', str(CLI), 'index', '--run-directory', str(self.root / 'current'),
            '--index-path', str(self.index), '--document-state', str(state)], capture_output=True)
        self.assertEqual(result.returncode, 0)
        result = self.resume()
        value = json.loads(result.stdout)
        self.assertEqual(value['resume']['document_state'], str(state))
        self.assertNotIn('documents', result.stdout)

    def test_index_surfaces_safe_reader_reason_when_result_lacks_decision_section(self):
        (self.root / 'current' / 'RESULT.md').write_text('# 结果\n\n无裁决小节。\n', encoding='utf-8')
        result = subprocess.run([sys.executable, '-B', str(CLI), 'index', '--run-directory', str(self.root / 'current'),
            '--index-path', str(self.index)], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 2)
        value = json.loads(result.stdout)
        self.assertEqual(value['status'], 'invalid-index-or-receipt')
        self.assertEqual(value['reason'], 'receipt-validation-failed:decision-section-projection-failed')

    def test_python_reader_matches_powershell_reader_contract(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('daily_resume_parity', CLI)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        py_out = mod.read_receipts(self.root / 'current', self.root / 'previous', 6000)
        ps_proc = subprocess.run([
            shutil.which('pwsh'), '-NoLogo', '-NoProfile', '-NonInteractive', '-File',
            str(ROOT / 'scripts/daily-update/Read-DailyUpdateEvidence.ps1'),
            '-RunDirectory', str(self.root / 'current'),
            '-PreviousRunDirectory', str(self.root / 'previous'),
            '-MaxTotalBytes', '6000',
        ], capture_output=True, text=True, encoding='utf-8', creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(ps_proc.returncode, 0, ps_proc.stdout + ps_proc.stderr)
        ps_out = json.loads(ps_proc.stdout)
        self.assertEqual(py_out, ps_out)


if __name__ == '__main__':
    unittest.main()
