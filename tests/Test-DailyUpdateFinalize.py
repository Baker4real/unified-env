"""Exercise the managed publisher against isolated workstation evidence."""
import contextlib
import datetime as dt
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts/daily-update'
EVIDENCE = pathlib.Path('D:/agents/run-evidence')
TAIPEI = dt.timezone(dt.timedelta(hours=8))

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load_script_module(module_name, file_name):
    spec = importlib.util.spec_from_file_location(module_name, SCRIPTS / file_name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_step_main(argv):
    with mock.patch.object(sys, 'argv', [str(SCRIPTS / 'daily-update-step.py'), *argv]):
        return _FINALIZE_MOD.step.main()


_FINALIZE_MOD = _load_script_module('daily_finalize_for_test', 'finalize-run.py')
_IN_PROCESS_MAINS = {
    'finalize-run.py': _FINALIZE_MOD.main,
    'daily-update-resume.py': _FINALIZE_MOD.resume.main,
    'daily-update-step.py': _run_step_main,
}


def put(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_script_subprocess(name, *args):
    result = subprocess.run([sys.executable, '-B', str(SCRIPTS / name), *map(str, args)],
                            capture_output=True, text=True, encoding='utf-8', timeout=60)
    return result, json.loads(result.stdout) if result.stdout else None


def run_script(name, *args):
    entry = _IN_PROCESS_MAINS.get(name)
    if entry is None:
        return run_script_subprocess(name, *args)
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = entry([str(a) for a in args])
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    out = stdout.getvalue()
    err = stderr.getvalue()
    result = types.SimpleNamespace(returncode=code, stdout=out, stderr=err)
    return result, json.loads(out) if out else None


class FinalizeTests(unittest.TestCase):
    def setUp(self):
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        fixture = tempfile.TemporaryDirectory(prefix='finalize-fixture-', dir=EVIDENCE)
        self.addCleanup(fixture.cleanup)
        self.collection = pathlib.Path(fixture.name) / 'daily-codex-ecosystem-update'
        self.collection.mkdir()
        self.latest = self.collection / 'LATEST.md'
        self.now = dt.datetime.now(dt.UTC)

    def receipt(self, label, *, units=None, counts=None, completed_at=None, started_at=None, status='completed',
                include_office=True, include_dsh=True, include_home_network=True, include_storage=True,
                include_office_v2rayn_sync=True, required='health'):
        start = (started_at or self.now).astimezone(TAIPEI)
        run = self.collection / (start.strftime('%Y%m%d-%H%M%S') + '-' + label)
        run.mkdir()
        (run / 'RESULT.md').write_bytes(f'# 需要用户裁决\r\n\r\n无\r\n\r\n# {label}\r\n'.encode())
        put(run / 'health.json', {'ok': True, 'status': 'verified'})
        if units is None:
            units = [{'id': 'health', 'status': 'processed', 'evidence': ['health.json'],
                      'checks': [{'path': 'health.json', 'equals': {'ok': True, 'status': 'verified'}}]},
                     {'id': 'optional', 'status': 'skipped', 'evidence': []}]
        manifest = {'required_units': [required], 'optional_units': ['optional'], 'units': units}
        if include_dsh:
            for target in ('home', 'office'):
                unit_id = f'{target}-dsh-plugins'
                manifest['required_units'].append(unit_id)
                file = unit_id + '.json'
                put(run / file, {'run_id': run.name, 'target': target, 'ok': True, 'status': 'verified',
                    'inventory_complete': True, 'installed': ['dsh-gpt-image-playground', 'sidebar'],
                    'plugins': [{'name': 'dsh-gpt-image-playground', 'enabled_before': True, 'enabled': True,
                                 'version': '0.2.13', 'latest': '0.2.13', 'verified': True,
                                 'web': '0.9.11', 'web_latest': '0.9.11', 'assets_verified': True, 'live': True},
                                {'name': 'sidebar', 'enabled_before': False, 'enabled': False,
                                 'version': '0.33.0', 'latest': '0.33.0', 'verified': True}]})
                units.append({'id': unit_id, 'status': 'processed', 'evidence': [file],
                              'checks': [{'path': file, 'equals': {'ok': True, 'status': 'verified'}}]})
        if include_home_network:
            manifest['required_units'].append('home-network-patrol')
            put(run / 'home-network-patrol.json', {
                'schema_version': 1, 'mode': 'read-only', 'ok': True, 'status': 'healthy',
                'summary': {'devices_checked': 3, 'devices_ok': 3, 'critical_count': 0, 'warning_count': 0}})
            units.append({'id': 'home-network-patrol', 'status': 'processed', 'evidence': ['home-network-patrol.json'],
                          'checks': [{'path': 'home-network-patrol.json', 'equals': {'ok': True, 'mode': 'read-only'}}]})
        if include_storage:
            for target, drives in (('home', ['C', 'D', 'E', 'F', 'G']), ('office', ['C', 'D', 'E'])):
                unit_id = f'{target}-storage-cleanup'
                manifest['required_units'].append(unit_id)
                file = unit_id + '.json'
                put(run / file, {
                    'schema_version': 1, 'run_id': run.name, 'target': target, 'mode': 'apply',
                    'ok': True, 'status': 'clean', 'identity_verified': True,
                    'protected_paths_untouched': True, 'allowed_empty_drives': drives,
                    'freed_bytes': 0,
                    'recycle_bins': {
                        dl: {'status': 'already-empty', 'after_bytes': 0, 'after_items': 0}
                        for dl in drives
                    },
                    'volumes': [
                        {'drive': dl, 'total_bytes': 200, 'free_before_bytes': 40, 'free_after_bytes': 40, 'net_gain_bytes': 0}
                        for dl in drives
                    ]})
                units.append({'id': unit_id, 'status': 'processed', 'evidence': [file],
                              'checks': [{'path': file, 'equals': {'ok': True, 'mode': 'apply'}}]})
        if include_office_v2rayn_sync:
            manifest['required_units'].append('office-v2rayn-rules-sync')
            put(run / 'office-v2rayn-rules-sync.json', {
                'schema_version': 1, 'ok': True, 'mode': 'apply', 'changed': False,
                'applyResult': {'status': 'already-in-sync', 'managedSha256': 'a' * 64}})
            units.append({'id': 'office-v2rayn-rules-sync', 'status': 'processed',
                          'evidence': ['office-v2rayn-rules-sync.json'],
                          'checks': [{'path': 'office-v2rayn-rules-sync.json', 'equals': {'ok': True, 'mode': 'apply'}}]})
        if include_office:
            manifest['required_units'].append('office-inventory')
            put(run / 'office-inventory.json', {
                'ok': True, 'status': 'verified', 'target': 'office', 'run_id': run.name,
                'identity_verified': True, 'inventory_complete': True, 'unresolved': 0,
                'eligible_updates': 0, 'verified_updates': 0})
            units.append({'id': 'office-inventory', 'status': 'processed', 'evidence': ['office-inventory.json'],
                          'checks': [{'path': 'office-inventory.json', 'equals': {'ok': True, 'status': 'verified'}}]})
        if counts is None:
            counts = {'processed': len(manifest['required_units']), 'failed': 0, 'pending': 0, 'skipped': 1, 'running': 0}
        digest = put(run / 'scope-manifest.json', manifest)
        self.checkpoint(run, digest, counts, completed_at, status)
        return run

    def checkpoint(self, run, digest, counts=None, completed_at=None, status='completed'):
        counts = counts or {'processed': 8, 'failed': 0, 'pending': 0, 'skipped': 1, 'running': 0}
        put(run / 'scope-checkpoint.json', {'finalize_schema_version': 1,
            'scope_manifest': 'scope-manifest.json', 'scope_manifest_sha256': digest, 'status': status,
            'counts': counts, 'scope_total': sum(counts.values()), 'completed_at': (completed_at or self.now).isoformat()})

    def test_home_only_scope_cannot_publish_even_with_a_green_checkpoint(self):
        run = self.receipt('home-only', include_office=False)
        self.index(run)
        self.assertEqual(self.assert_refused(run)['reason'], 'office-inventory-required')
        self.assertFalse(self.latest.exists())

    def test_office_proof_must_cover_this_run_and_all_eligible_updates(self):
        run = self.receipt('office-proof')
        path = run / 'office-inventory.json'
        proof = json.loads(path.read_bytes())
        for change in ({'target': 'home'}, {'run_id': 'another-run'}, {'identity_verified': False},
                       {'inventory_complete': False}, {'unresolved': 1}, {'eligible_updates': 1},
                       {'verified_updates': False}, {'eligible_updates': -1, 'verified_updates': -1}):
            with self.subTest(change=change):
                put(path, {**proof, **change})
                self.index(run, replace=True)
                self.assertEqual(self.assert_refused(run)['reason'], 'office-inventory-unverified')
                self.assertFalse(self.latest.exists())
        put(path, dict(proof, eligible_updates=2, verified_updates=2))
        self.index(run, replace=True)
        result, value = self.finalize(run)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(value['status'], 'published')

    def test_office_proof_must_be_checked_not_just_attached(self):
        run = self.receipt('office-unchecked')
        path = run / 'scope-manifest.json'
        manifest = json.loads(path.read_bytes())
        office = next(u for u in manifest['units'] if u['id'] == 'office-inventory')
        office['evidence'].append('health.json')
        office['checks'] = [{'path': 'health.json', 'equals': {'ok': True}}]
        self.checkpoint(run, put(path, manifest))
        self.index(run)
        self.assertEqual(self.assert_refused(run)['reason'], 'office-inventory-unverified')
        self.assertFalse(self.latest.exists())

    def test_dsh_inventory_cannot_be_omitted_from_a_successful_run(self):
        run = self.receipt('no-dsh', include_dsh=False)
        self.index(run)
        self.assertEqual(self.assert_refused(run)['reason'], 'dsh-inventory-required')

    def test_home_network_patrol_cannot_be_omitted_from_a_successful_run(self):
        run = self.receipt('no-home-net', include_home_network=False)
        self.index(run)
        self.assertEqual(self.assert_refused(run)['reason'], 'home-network-patrol-required')
        self.assertFalse(self.latest.exists())

    def test_home_network_patrol_proof_must_verify_read_only_and_zero_criticals(self):
        run = self.receipt('home-net-proof')
        path = run / 'home-network-patrol.json'
        proof = json.loads(path.read_bytes())
        put(path, {**proof, 'mode': 'write'})
        self.index(run, replace=True)
        self.assertEqual(self.assert_refused(run)['reason'], 'business-predicate-mismatch')
        for change in (
            {'schema_version': 2},
            {'status': 'unknown-ok'},
            {'summary': {'devices_checked': 3, 'devices_ok': 2, 'critical_count': 0, 'warning_count': 0}},
            {'summary': {'devices_checked': 3, 'devices_ok': 3, 'critical_count': 1, 'warning_count': 0}},
        ):
            with self.subTest(change=change):
                put(path, {**proof, **change})
                self.index(run, replace=True)
                self.assertEqual(self.assert_refused(run)['reason'], 'home-network-patrol-unverified')
                self.assertFalse(self.latest.exists())
        put(path, dict(proof, status='warn'))
        self.index(run, replace=True)
        result, value = self.finalize(run)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(value['status'], 'published')

    def test_storage_cleanup_cannot_be_omitted_from_a_successful_run(self):
        run = self.receipt('no-storage', include_storage=False)
        self.index(run)
        self.assertEqual(self.assert_refused(run)['reason'], 'storage-cleanup-required')
        self.assertFalse(self.latest.exists())

    def test_storage_cleanup_proof_enforces_schema_all_fixed_drives_and_empty_bins(self):
        run = self.receipt('storage-proof')
        path = run / 'home-storage-cleanup.json'
        proof = json.loads(path.read_bytes())
        put(path, {**proof, 'mode': 'audit'})
        self.index(run, replace=True)
        self.assertEqual(self.assert_refused(run)['reason'], 'business-predicate-mismatch')
        for change in (
            {'schema_version': 2},
            {'target': 'office'},
            {'run_id': 'wrong-run'},
            {'status': 'unknown-ok'},
            {'identity_verified': False},
            {'protected_paths_untouched': False},
            {'allowed_empty_drives': ['C', 'D']},
            {'allowed_empty_drives': ['C', 'D', 'E', 'F', 'G', 'H']},
            {'freed_bytes': -1},
            {'volumes': [{'drive': 'C'}]},
            {'recycle_bins': {**proof['recycle_bins'], 'F': {'status': 'emptied', 'after_bytes': 123}}},
        ):
            with self.subTest(change=change):
                put(path, {**proof, **change})
                self.index(run, replace=True)
                self.assertEqual(self.assert_refused(run)['reason'], 'storage-cleanup-unverified')
                self.assertFalse(self.latest.exists())
        put(path, dict(proof, status='warn', freed_bytes=1024))
        self.index(run, replace=True)
        result, value = self.finalize(run)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(value['status'], 'published')

    def test_dsh_inventory_checks_both_versions_and_disabled_plugins(self):
        run = self.receipt('dsh')
        path = run / 'office-dsh-plugins.json'
        proof = json.loads(path.read_bytes())
        app, other = proof['plugins']
        for change in ({'target': 'home'}, {'run_id': 'wrong'}, {'inventory_complete': False},
                       {'plugins': [app]}, {'plugins': [app, app]}, {'plugins': [app, dict(other, enabled=True)]},
                       {'plugins': [dict(app, web='0.9.10'), other]}, {'plugins': [dict(app, live=False), other]},
                       {'plugins': [dict(app, latest='0.2.14'), other]}, {'plugins': [dict(app, assets_verified=False), other]},
                       {'plugins': [dict(app, web=None, web_latest=None), other]},
                       {'plugins': [dict(app, local_only=True, link_verified=True, integrity_verified=True, web='0.8.1'), other]},
                       {'plugins': [app, dict(other, local_only=True, link_verified=False, integrity_verified=True)]}):
            with self.subTest(change=change):
                put(path, {**proof, **change})
                self.index(run, replace=True)
                self.assertEqual(self.assert_refused(run)['reason'], 'dsh-inventory-unverified')
                self.assertFalse(self.latest.exists())
        put(path, dict(proof, installed=['sidebar'], plugins=[other]))
        home = dict(proof, target='home', installed=[app['name'], '@local/bridge'], plugins=[
            dict(app, enabled_before=False, enabled=False, live=False),
            {'name': '@local/bridge', 'version': '1.0.0', 'local_only': True, 'link_verified': True,
             'integrity_verified': True, 'enabled_before': True, 'enabled': True, 'verified': True}])
        put(run / 'home-dsh-plugins.json', home)
        self.index(run, replace=True)
        result, value = self.finalize(run)
        self.assertEqual(result.returncode, 0, value)

    def test_codex_plugin_scope_requires_enabled_versions_not_just_green_exit(self):
        unit = {'id': 'codex-plugins', 'status': 'processed', 'evidence': ['health.json', 'post-refresh.json'],
                'checks': [{'path': 'health.json', 'equals': {'ok': True, 'status': 'verified'}},
                           {'path': 'post-refresh.json', 'equals': {'ok': True, 'status': 'healthy'}}]}
        optional = {'id': 'optional', 'status': 'skipped', 'evidence': []}
        def plugin_run(label):
            run = self.receipt(label, units=[unit, optional], required='codex-plugins')
            put(run / 'post-refresh.json', {'ok': True, 'status': 'healthy', 'schema_version': 1,
                'phase': 'Check', 'checks': {key: True for key in ('menu', 'closure', 'catalog', 'system_provenance')}})
            return run

        run = plugin_run('plugins')
        self.index(run)
        proc, result = self.finalize(run)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn('codex-plugin-adoption-unverified', json.dumps(result))
        self.assertFalse(self.latest.exists())

        row = {'plugin_id': 'chrome@openai-bundled', 'source_version': '1.2.3',
               'marketplace_version': '1.2.3', 'enabled_version': '1.2.3', 'cache_version': '1.2.3'}
        observed = {'schema_version': 1, 'ok': True, 'status': 'verified',
                    'registered_package': 'OpenAI.Codex_26.1117.3838.0_x64__2p2nqsd0c76g0',
                    'appx_version': '26.1117.3838.0', 'enabled_count': 1, 'adopted_count': 1,
                    'pending_count': 0, 'primary_runtime_checked': False, 'bundled': [row], 'primary_runtime': []}
        good = plugin_run('plugins-proof')
        put(good / 'health.json', observed)
        self.index(good)
        proc, result = self.finalize(good)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(result['ok'])

    def index(self, run, previous=None, replace=False, document_state=None):
        args = ['--previous-run-directory', previous] if previous else []
        if document_state:
            args.extend(['--document-state', document_state])
        if replace:
            args.append('--replace')
        result, value = run_script('daily-update-resume.py', 'index', '--run-directory', run,
                                   '--index-path', run / 'resume-index.json', *args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return value

    def finalize(self, run, *flags):
        return run_script('finalize-run.py', *self.finalize_args(run, *flags))

    @staticmethod
    def finalize_args(run, *flags):
        return ['--run-directory', str(run), '--index-path', str(run / 'resume-index.json'), *map(str, flags)]

    def assert_refused(self, run, *flags):
        result, value = self.finalize(run, *flags)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse(value['ok'])
        return value

    def legacy_latest(self, completed):
        run = self.receipt('legacy-latest', completed_at=completed)
        path = run / 'scope-checkpoint.json'
        checkpoint = json.loads(path.read_bytes())
        checkpoint['last_observed_at'] = checkpoint.pop('completed_at')
        checkpoint.pop('finalize_schema_version')
        put(path, checkpoint)
        self.latest.write_bytes((run / 'RESULT.md').read_bytes())
        return run

    def step_receipt(self, label, output, equals=None, *, receipt_as_json=False):
        check = {'path': 'step-receipt.json', 'spec': 'step-spec.json'}
        if receipt_as_json:
            check = {'path': 'step-receipt.json', 'equals': {'ok': True}}
        run = self.receipt(label, units=[
            {'id': 'health', 'status': 'processed', 'evidence': ['step-spec.json', 'step-receipt.json'], 'checks': [check]},
            {'id': 'optional', 'status': 'skipped', 'evidence': []},
        ])
        spec = run / 'step-spec.json'
        put(spec, {'command_id': 'fixture-health', 'kind': 'native', 'required_fields': ['ok'],
                   'equals': equals or {}, 'argv': [sys.executable, '-B', '-c', f'print({json.dumps(output)!r})']})
        result, receipt = run_script('daily-update-step.py', 'run', '--spec', spec, '--receipt', run / 'step-receipt.json')
        self.assertEqual(receipt['ok'], result.returncode == 0, result.stderr)
        manifest_sha = hashlib.sha256((run / 'scope-manifest.json').read_bytes()).hexdigest()
        self.checkpoint(run, manifest_sha, completed_at=dt.datetime.now(dt.UTC))
        self.index(run)
        return run, receipt

    def test_real_step_receipt_with_bound_positive_business_predicate_is_accepted(self):
        run, receipt = self.step_receipt('step-verified', {'ok': True}, {'ok': True})
        self.assertTrue(receipt['ok'])
        result, value = self.finalize(run)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(value['status'], 'published')
        self.assertEqual(self.latest.read_bytes(), (run / 'RESULT.md').read_bytes())

    def test_shape_only_step_receipt_cannot_masquerade_as_business_evidence(self):
        run, receipt = self.step_receipt('shape-only-json', {'ok': False}, receipt_as_json=True)
        self.assertTrue(receipt['ok'], 'the step wrapper can pass a required-fields-only contract')
        self.assertEqual(receipt['exit_code'], 0)
        result, value = self.finalize(run)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse(value['ok'])
        self.assertFalse(self.latest.exists())

    def test_publishes_exact_report_once_and_keeps_same_day_winner(self):
        first = self.receipt('first')
        self.index(first)
        result, value = self.finalize(first)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(value['status'], 'published')
        self.assertEqual(value['local_date'], self.now.astimezone(TAIPEI).date().isoformat())
        self.assertEqual(value['counts'], {'processed': 8, 'failed': 0, 'pending': 0, 'skipped': 1, 'running': 0})
        expected = (first / 'RESULT.md').read_bytes()
        self.assertEqual(self.latest.read_bytes(), expected)
        original_mtime = self.latest.stat().st_mtime_ns
        second = self.receipt('second')
        self.index(second)
        for run in (first, second):
            result, value = self.finalize(run)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(value['status'], 'already-published')
            self.assertEqual(self.latest.read_bytes(), expected)
            self.assertEqual(self.latest.stat().st_mtime_ns, original_mtime)

    def test_unsuccessful_or_contradictory_receipts_cannot_replace_previous_latest(self):
        legacy = self.legacy_latest(self.now - dt.timedelta(days=1))
        before = self.latest.read_bytes()
        default_unit = {'id': 'health', 'status': 'processed', 'evidence': ['health.json'],
                        'checks': [{'path': 'health.json', 'equals': {'ok': True}}]}
        optional = {'id': 'optional', 'status': 'skipped', 'evidence': []}
        for label, spec in (
            ('failed-checkpoint', {'status': 'failed'}),
            ('missing-success', {'units': [dict(default_unit, status='pending'), optional]}),
            ('failed-count', {'counts': {'processed': 1, 'failed': 1, 'pending': 0, 'skipped': 1, 'running': 0}}),
        ):
            with self.subTest(label=label):
                run = self.receipt(label, **spec)
                self.index(run, legacy)
                value = self.assert_refused(run, '--legacy-latest-run-directory', legacy)
                self.assertEqual(value['reason'], 'unsuccessful-or-conflicting-receipt')
                self.assertEqual(self.latest.read_bytes(), before)

    def test_failed_machine_json_cannot_satisfy_unrelated_positive_predicate(self):
        run = self.receipt('failed-business')
        put(run / 'health.json', {'ok': False, 'status': 'verified'})
        self.index(run)
        self.assertEqual(self.assert_refused(run)['reason'], 'business-evidence-failed')
        self.assertFalse(self.latest.exists())

    def test_checkpoint_evidence_has_to_be_covered_by_the_index(self):
        run = self.receipt('unbound-checkpoint-evidence')
        put(run / 'other.json', {'ok': True})
        path = run / 'scope-checkpoint.json'
        checkpoint = json.loads(path.read_bytes())
        checkpoint['evidence_refs'] = ['RESULT.md', 'other.json']
        put(path, checkpoint)
        self.index(run)
        self.assertEqual(self.assert_refused(run)['reason'], 'index-content-drift')
        self.assertFalse(self.latest.exists())

    def test_mutated_evidence_after_index_is_refused(self):
        run = self.receipt('index-drift')
        self.index(run)
        put(run / 'health.json', {'ok': True, 'status': 'verified', 'new': 'drift'})
        self.assert_refused(run)
        self.assertFalse(self.latest.exists())

    def test_shape_only_and_business_failed_step_receipts_are_refused(self):
        for label, equals, reason in (('shape-only', {}, 'business-predicates-required'),
                                      ('business-failed', {'ok': True}, 'step-receipt-not-successful')):
            with self.subTest(label=label):
                run, receipt = self.step_receipt(label, {'ok': False}, equals)
                self.assertEqual(receipt['ok'], not equals)
                self.assertEqual(self.assert_refused(run)['reason'], reason)
                self.assertFalse(self.latest.exists())

    def test_reindexed_spec_cannot_be_substituted_for_the_executed_spec(self):
        run, receipt = self.step_receipt('substituted-spec', {'ok': True}, {'ok': True})
        self.assertTrue(receipt['ok'])
        spec_path = run / 'step-spec.json'
        spec = json.loads(spec_path.read_bytes())
        spec['timeout_seconds'] = 5
        put(spec_path, spec)
        self.index(run, replace=True)
        self.assertEqual(self.assert_refused(run)['reason'], 'step-spec-binding-mismatch')
        self.assertFalse(self.latest.exists())

    def test_completion_day_uses_the_clock_with_offset_across_midnight(self):
        midnight = self.now.astimezone(TAIPEI).replace(hour=0, minute=0, second=0, microsecond=0)
        if midnight == self.now:
            self.skipTest('exact midnight clock tick')
        previous = midnight - dt.timedelta(seconds=1)
        older = self.receipt('older', completed_at=previous.astimezone(dt.UTC))
        self.index(older)
        self.assertEqual(self.assert_refused(older)['reason'], 'completion-outside-current-day')
        run = self.receipt('started-before-midnight', completed_at=midnight.astimezone(dt.UTC), started_at=previous)
        self.index(run)
        result, value = self.finalize(run)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(value['local_date'], midnight.date().isoformat())
        self.assertFalse(run.name.startswith(midnight.strftime('%Y%m%d')))

    def test_bootstrap_requires_explicit_matching_legacy_winner_and_preserves_its_day(self):
        legacy = self.legacy_latest(self.now)
        run = self.receipt('same-day-legacy')
        self.index(run, legacy)
        before = self.latest.read_bytes()
        self.assertEqual(self.assert_refused(run)['reason'], 'explicit-legacy-publication-required')
        result, value = self.finalize(run, '--legacy-latest-run-directory', legacy)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(value['status'], 'already-published')
        self.assertEqual(value['published_run_id'], legacy.name)
        self.assertEqual(self.latest.read_bytes(), before)

    def test_locked_latest_preserves_old_bytes_until_same_run_retries_with_refreshed_index(self):
        legacy = self.legacy_latest(self.now - dt.timedelta(days=1))
        run = self.receipt('retry-publisher')
        competing = self.receipt('competing-publisher')
        self.index(run, legacy)
        self.index(competing, legacy)
        with self.latest.open('rb') as old_latest:
            old_bytes = old_latest.read()
            self.assertEqual(self.assert_refused(run, '--legacy-latest-run-directory', legacy)['error_type'],
                             'PermissionError')
            self.assertEqual(self.latest.read_bytes(), old_bytes)
        self.assertEqual(self.assert_refused(competing)['reason'], 'same-day-publication-pending')
        state = run / 'document-reads.json'
        put(state, {'schemaVersion': 1, 'documents': []})
        self.index(run, legacy, replace=True, document_state=state)
        result, value = self.finalize(run)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(value['status'], 'published')
        self.assertEqual(self.latest.read_bytes(), (run / 'RESULT.md').read_bytes())

    def shared_delivery(self, label, receipts, checked):
        stages = {'register': 'dsh-verified', 'deliver': 'distributed', 'verify': 'verified'}
        paths = [f'delivery-{i}.json' for i in range(len(receipts))]
        checks = [{'path': paths[i], 'equals': {'ok': True, 'status': stages[receipts[i]['phase']]}} for i in checked]
        run = self.receipt(label, units=[
            {'id': 'health', 'status': 'processed', 'evidence': paths, 'checks': checks},
            {'id': 'optional', 'status': 'skipped', 'evidence': []},
        ])
        for path, receipt in zip(paths, receipts):
            defaults = {'schema_version': 1, 'receipt_kind': 'shared-skill-delivery', 'name': 'fixture-skill',
                        'transaction_id': 'a' * 32, 'intended_agents': ['dsh'], 'ok': True,
                        'status': stages[receipt['phase']]}
            put(run / path, dict(defaults, **receipt))
        self.index(run)
        return run

    def test_checked_register_and_pending_delivery_do_not_close_a_processed_unit(self):
        pending = {'phase': 'deliver', 'ok': False, 'status': 'pending'}
        run = self.shared_delivery('delivery-pending', [{'phase': 'register'}, pending], checked=[0])
        self.assertEqual(self.assert_refused(run)['reason'], 'shared-skill-delivery-incomplete')
        self.assertFalse(self.latest.exists())

    def test_checked_dsh_only_deliver_retry_closes_the_same_transaction(self):
        pending = {'phase': 'deliver', 'ok': False, 'status': 'pending'}
        run = self.shared_delivery('delivery-retried', [{'phase': 'register'}, pending, {'phase': 'deliver'}], checked=[2])
        result, value = self.finalize(run)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(value['status'], 'published')
        self.assertEqual(self.latest.read_bytes(), (run / 'RESULT.md').read_bytes())

    def test_checked_verify_closes_an_existing_skill_update(self):
        verify = {'phase': 'verify', 'guarded_operation': 'update', 'transaction_manifest_sha256': 'b' * 64}
        run = self.shared_delivery('update-verified', [verify], checked=[0])
        result, value = self.finalize(run)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(value['status'], 'published')

    def test_verify_cannot_replace_a_new_skill_distribution(self):
        for label, receipts, reason in (
            ('verify-install', [{'phase': 'verify', 'guarded_operation': 'install'}],
             'shared-skill-delivery-incomplete'),
            ('verify-mismatched', [{'phase': 'register'}, {'phase': 'verify', 'guarded_operation': 'update',
              'transaction_manifest_sha256': 'b' * 64}], 'shared-skill-operation-conflict'),
            ('verify-unbound-update', [{'phase': 'verify', 'guarded_operation': 'update'}],
             'invalid-shared-skill-delivery-stage'),
        ):
            with self.subTest(label=label):
                run = self.shared_delivery(label, receipts, checked=[len(receipts) - 1])
                self.assertEqual(self.assert_refused(run)['reason'], reason)
                self.assertFalse(self.latest.exists())

    def test_delivery_checks_bind_each_transaction_and_target_set(self):
        for label, retry, checked, reason in (
            ('different-transaction', {'transaction_id': 'b' * 32}, [1], 'shared-skill-delivery-incomplete'),
            ('different-agents', {'intended_agents': ['codex', 'dsh']}, [1], 'shared-skill-delivery-target-conflict'),
            ('unchecked-success', {}, [0], 'shared-skill-delivery-incomplete'),
        ):
            with self.subTest(label=label):
                run = self.shared_delivery(label, [{'phase': 'register'}, dict(retry, phase='deliver')], checked)
                self.assertEqual(self.assert_refused(run)['reason'], reason)
                self.assertFalse(self.latest.exists())

    def test_idempotent_retry_does_not_close_an_unreviewed_magpie_write(self):
        pending = {'phase': 'deliver', 'ok': False, 'status': 'pending',
                   'magpie_write_audit_status': 'review-required',
                   'magpie_write_audits': [{'status': 'review-required', 'ok': False,
                                           'unexpected_changed_hosts': ['claude-desktop']}]}
        retry = {'phase': 'deliver', 'magpie_write_audit_status': 'not-observed', 'magpie_write_audits': []}
        run = self.shared_delivery('delivery-scope-violation', [pending, retry], checked=[1])
        self.assertEqual(self.assert_refused(run)['reason'], 'shared-skill-magpie-write-review-required')
        self.assertFalse(self.latest.exists())

    def test_unidentified_pending_receipt_is_refused_even_with_a_successful_retry(self):
        pending = {'phase': 'deliver', 'ok': False, 'status': 'pending', 'transaction_id': None}
        run = self.shared_delivery('unidentified-delivery', [pending, {'phase': 'deliver'}], checked=[1])
        self.assertEqual(self.assert_refused(run)['reason'], 'invalid-shared-skill-delivery-identity')
        self.assertFalse(self.latest.exists())

    def test_concurrent_successes_consume_only_one_day_slot(self):
        first = self.receipt('parallel-one')
        second = self.receipt('parallel-two')
        self.index(first)
        self.index(second)
        commands = [[sys.executable, '-B', str(SCRIPTS / 'finalize-run.py'), *self.finalize_args(run)]
                    for run in (first, second)]
        with subprocess.Popen(commands[0], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8') as one:
            with subprocess.Popen(commands[1], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8') as two:
                outcomes = []
                for process in (one, two):
                    stdout, stderr = process.communicate(timeout=60)
                    self.assertEqual(process.returncode, 0, stdout + stderr)
                    outcomes.append(json.loads(stdout))
        self.assertCountEqual([value['status'] for value in outcomes], ['published', 'already-published'])
        winner = outcomes[0]['published_run_id']
        self.assertEqual(outcomes[1]['published_run_id'], winner)
        self.assertEqual(self.latest.read_bytes(), (self.collection / winner / 'RESULT.md').read_bytes())

    def test_cli_subprocess_entrypoint_indexes_publishes_and_refuses(self):
        good = self.receipt('cli-good')
        idx_res, idx_val = run_script_subprocess(
            'daily-update-resume.py', 'index', '--run-directory', good, '--index-path', good / 'resume-index.json')
        self.assertEqual(idx_res.returncode, 0, idx_res.stdout + idx_res.stderr)
        self.assertTrue(idx_val['ok'])
        pub_res, pub_val = run_script_subprocess('finalize-run.py', *self.finalize_args(good))
        self.assertEqual(pub_res.returncode, 0, pub_res.stdout + pub_res.stderr)
        self.assertEqual(pub_val['status'], 'published')
        bad = self.receipt('cli-bad', include_office=False)
        bad_idx, _ = run_script_subprocess(
            'daily-update-resume.py', 'index', '--run-directory', bad, '--index-path', bad / 'resume-index.json')
        self.assertEqual(bad_idx.returncode, 0, bad_idx.stdout + bad_idx.stderr)
        ref_res, ref_val = run_script_subprocess('finalize-run.py', *self.finalize_args(bad))
        self.assertEqual(ref_res.returncode, 2, ref_res.stdout + ref_res.stderr)
        self.assertEqual(ref_val['reason'], 'office-inventory-required')


    def test_office_v2rayn_rules_sync_is_required_and_verified(self):
        missing = self.receipt('no-v2rayn-sync', include_office_v2rayn_sync=False)
        self.index(missing)
        self.assertEqual(self.assert_refused(missing)['reason'], 'office-v2rayn-rules-sync-required')

        bad = self.receipt('bad-v2rayn-sync')
        put(bad / 'office-v2rayn-rules-sync.json', {
            'schema_version': 1, 'ok': True, 'mode': 'apply',
            'applyResult': {'status': 'applied', 'hashMatchesExpected': False, 'proxyHealthy': True,
                            'singboxHasUuDirect': True, 'singboxHasOpenAi': True}})
        self.index(bad, replace=True)
        self.assertEqual(self.assert_refused(bad)['reason'], 'office-v2rayn-rules-sync-unverified')

        good = self.receipt('good-v2rayn-sync')
        put(good / 'office-v2rayn-rules-sync.json', {
            'schema_version': 1, 'ok': True, 'mode': 'apply',
            'applyResult': {'status': 'applied', 'hashMatchesExpected': True, 'proxyHealthy': True,
                            'singboxHasUuDirect': True, 'singboxHasOpenAi': True}})
        self.index(good, replace=True)
        result, payload = run_script('finalize-run.py', *self.finalize_args(good))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(payload['status'], 'published')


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
    import concurrent.futures
    import re
    import time

    test_ids = _collect_test_ids(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]))
    heavy = (
        'test_concurrent_successes_consume_only_one_day_slot',
        'test_storage_cleanup_proof_enforces_schema_all_fixed_drives_and_empty_bins',
        'test_cli_subprocess_entrypoint_indexes_publishes_and_refuses',
        'test_dsh_inventory_checks_both_versions_and_disabled_plugins',
        'test_office_proof_must_cover_this_run_and_all_eligible_updates',
        'test_shape_only_and_business_failed_step_receipts_are_refused',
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
