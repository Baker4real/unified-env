import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import venv


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/daily-update/package-metadata-gate.py'


def install_fixture(root, version, installer=b'pip\n'):
    """Minimal wheel layout, with no executable package or installation step."""
    info = f'demo_pkg-{version}.dist-info'
    rows = []
    for name, data in {
        'demo_pkg/leaf/data.txt': b'payload',
        info + '/METADATA': f'Name: demo-pkg\nVersion: {version}\n'.encode(),
        info + '/INSTALLER': installer,
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip('=')
        rows.append(f'{name},sha256={digest},{len(data)}\n')
    record = root / info / 'RECORD'
    record.write_text(''.join(rows) + info + '/RECORD,,\n', encoding='utf-8')
    return record


@unittest.skipUnless(os.name == 'nt', 'requires a real Windows security descriptor')
class WindowsGateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = Path(tmp.name) / 'venv'
        venv.EnvBuilder(with_pip=False).create(self.env)
        self.python = self.env / 'Scripts/python.exe'
        self.site = self.env / 'Lib/site-packages'
        self.record = install_fixture(self.site, '1.0.0')

    def invoke(self, *args, expected=0):
        p = subprocess.run([self.python, '-I', '-B', SCRIPT, *args], capture_output=True, timeout=30)
        self.assertEqual(p.returncode, expected, p.stdout[:120].decode() + p.stderr.decode(errors='replace'))
        self.assertNotIn(b'S-1-', p.stdout)
        self.assertNotIn(b'O:', p.stdout)
        self.assertNotIn(str(self.env).encode(), p.stdout)
        return json.loads(p.stdout)

    def snapshot(self, **kwargs):
        return self.invoke('snapshot', '--package', 'demo-pkg', '--version', '1.0.0', **kwargs)

    def save(self, label, state):
        p = self.env.parent / (label + '.json')
        data = json.dumps(state).encode()
        p.write_bytes(data)
        return ['--before', p, '--sha256', hashlib.sha256(data).hexdigest()]

    def stages(self):
        state = self.snapshot()
        before = self.save('snapshot', state)
        candidate = self.env / 'Lib' / state['candidate']
        rollback = self.env / 'Lib' / state['rollback']
        install_fixture(candidate, '1.1.0')
        install_fixture(rollback, '1.0.0')
        return ['preflight', *before, '--candidate', candidate, '--rollback', rollback,
                '--version', '1.1.0']

    def test_candidate_and_rollback_before_then_verify_real_files(self):
        ready = self.invoke(*self.stages())
        self.assertEqual(ready['status'], 'metadata-ready')
        self.assertTrue(ready['write_allowed'])
        before = self.save('ready', ready)
        # Simulate a completed replacement only inside this fixture.
        self.record.parent.rename(self.site / 'demo_pkg-1.1.0.dist-info')
        install_fixture(self.site, '1.1.0')
        after = self.invoke('verify', *before)
        self.assertEqual(after['status'], 'metadata-verified')
        self.assertEqual(after['version'], '1.1.0')
        self.assertFalse(after['write_allowed'])

    def test_cannot_claim_another_distributions_file(self):
        foreign = self.site / 'second-2.0.dist-info'
        foreign.mkdir()
        (foreign / 'RECORD').write_text('demo_pkg/leaf/data.txt,,\n', encoding='utf-8')
        self.assertEqual(self.snapshot(expected=1)['reason'], 'shared-ownership')

    def test_msi_or_unknown_installer_refused_even_with_matching_record(self):
        for installer in (b'msi\n', b'', b'unknown'):
            with self.subTest(installer=installer):
                install_fixture(self.site, '1.0.0', installer)
                self.assertEqual(self.snapshot(expected=1)['reason'], 'unmanaged-installer')

    def test_missing_claim_and_untracked_directory_are_both_blockers(self):
        path = self.site / 'demo_pkg/leaf/data.txt'
        path.unlink()
        self.assertEqual(self.snapshot(expected=1)['reason'], 'missing-entry')
        path.write_bytes(b'payload')
        (self.site / 'demo_pkg/extra').mkdir()
        self.assertEqual(self.snapshot(expected=1)['reason'], 'unowned-entry')

    def test_escape_duplicate_and_unhashed_record_refused(self):
        text = self.record.read_text(encoding='utf-8')
        for row, reason in (('../escape,,', 'unsafe-record-path'), ('demo_pkg/leaf/DATA.txt,,', 'duplicate-record'),
                            ('demo_pkg/leaf/data.txt:ads,,', 'unsafe-record-path')):
            with self.subTest(row=row):
                self.record.write_text(text + row + '\n', encoding='utf-8')
                self.assertEqual(self.snapshot(expected=1)['reason'], reason)
        self.record.write_text('demo_pkg/leaf/data.txt,,\n' + text.split('\n', 1)[1], encoding='utf-8')
        self.assertEqual(self.snapshot(expected=1)['reason'], 'record-mismatch')

    def test_hardlink_is_refused_even_if_bytes_match(self):
        os.link(self.site / 'demo_pkg/leaf/data.txt', self.env / 'outside')
        self.assertEqual(self.snapshot(expected=1)['reason'], 'hardlink')

    def test_junction_ancestor_is_never_followed(self):
        path = self.site / 'demo_pkg/leaf'
        moved = self.env / 'moved'
        path.rename(moved)
        subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', path, moved], capture_output=True, check=True)
        self.assertEqual(self.snapshot(expected=1)['reason'], 'reparse-point')

    def test_rollback_rehearsal_must_be_exact(self):
        args = self.stages()
        install_fixture(args[8], '1.0.0', b'pip')
        self.assertEqual(self.invoke(*args, expected=1)['reason'], 'rollback-mismatch')

    def test_no_foreign_rehearsal_or_modified_plan(self):
        args = self.stages()
        wrong = args.copy()
        wrong[6] = self.site
        self.assertEqual(self.invoke(*wrong, expected=1)['reason'], 'foreign-probe')
        args[2].write_bytes(b'{}')
        self.assertEqual(self.invoke(*args, expected=1)['reason'], 'baseline-hash-mismatch')

    def test_preflight_rechecks_live_baseline(self):
        args = self.stages()
        install_fixture(self.site, '1.0.0', b'pip')
        self.assertEqual(self.invoke(*args, expected=1)['reason'], 'baseline-drift')

    def test_probe_files_must_postdate_snapshot(self):
        stale = self.env / 'old'
        install_fixture(stale, '1.1.0')
        state = self.snapshot()
        dest = self.env / 'Lib' / state['candidate']
        stale.rename(dest)
        result = self.invoke('preflight', *self.save('snapshot', state), '--version', '1.1.0',
                             '--candidate', dest, '--rollback', self.env / 'Lib' / state['rollback'], expected=1)
        self.assertEqual(result['reason'], 'stale-probe')

    def test_post_install_cannot_accept_different_payload_with_valid_record(self):
        ready = self.invoke(*self.stages())
        self.record.parent.rename(self.site / 'demo_pkg-1.1.0.dist-info')
        install_fixture(self.site, '1.1.0', b'pip')
        response = self.invoke('verify', *self.save('ready', ready), expected=1)
        self.assertEqual(response['reason'], 'installed-payload-drift')

    def test_extra_manifest_keys_fail_closed(self):
        args = self.stages()
        snapshot = json.loads(args[2].read_bytes())
        snapshot['unchecked'] = True
        args[1:5] = self.save('tampered', snapshot)
        self.assertEqual(self.invoke(*args, expected=1)['reason'], 'invalid-schema')

    def test_metadata_or_original_files_missing_even_with_new_receipt_hash(self):
        args = self.stages()
        for key in ('owner', 'group', 'dacl', 'inheritance', 'all'):
            with self.subTest(field=key):
                state = json.loads(args[2].read_bytes())
                entry = 'demo_pkg-1.0.0.dist-info/INSTALLER'
                if key == 'all':
                    del state['entries'][entry]
                else:
                    state['entries'][entry][key] = '0' * 64
                result = self.invoke('preflight', *self.save(key, state), *args[5:], expected=1)
                self.assertEqual(result['reason'], 'rollback-mismatch')
                self.assertFalse(result['write_allowed'])

    def test_probe_bound_to_same_logon_and_interpreter(self):
        args = self.stages()
        for key in ('root', 'user', 'logon', 'elevation'):
            with self.subTest(field=key):
                state = json.loads(args[2].read_bytes())
                state['context'][key] = '0' * 64
                result = self.invoke('preflight', *self.save(key, state), *args[5:], expected=1)
                self.assertEqual(result['reason'], 'context-mismatch')

    def test_changed_installer_context_rejected_for_external_management(self):
        (self.env / 'Lib/EXTERNALLY-MANAGED').write_bytes(b'[externally-managed]')
        self.assertEqual(self.snapshot(expected=1)['reason'], 'externally-managed')

    def test_duplicate_venv_setting_does_not_mask_shared_site(self):
        with (self.env / 'pyvenv.cfg').open('a', encoding='utf-8') as config:
            config.write('\ninclude-system-site-packages = true\n')
        self.assertEqual(self.snapshot(expected=1)['reason'], 'shared-site')

    def test_snapshot_covers_original_directories_and_every_record_entry(self):
        state = self.snapshot()
        self.assertEqual(state['status'], 'snapshot')
        self.assertFalse(state['write_allowed'])
        self.assertEqual(set(state['entries']), {
            'demo_pkg', 'demo_pkg/leaf', 'demo_pkg/leaf/data.txt', 'demo_pkg-1.0.0.dist-info',
            'demo_pkg-1.0.0.dist-info/INSTALLER', 'demo_pkg-1.0.0.dist-info/METADATA',
            'demo_pkg-1.0.0.dist-info/RECORD',
        })
        for item in state['entries'].values():
            for field in ('owner', 'group', 'dacl', 'inheritance'):
                self.assertRegex(item[field], r'^[a-f0-9]{64}$')


class MetadataComparisonTests(unittest.TestCase):
    def test_equal_content_never_masks_owner_group_dacl_or_inheritance_changes(self):
        spec = importlib.util.spec_from_file_location('gate', SCRIPT)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        for kind in ('file', 'directory'):
            for field in ('owner', 'group', 'dacl', 'inheritance'):
                with self.subTest(kind=kind, field=field):
                    item = dict(kind=kind, owner='a', group='b', dacl='c', inheritance='d', sha256='same')
                    old = {'demo_pkg-1.0.0.dist-info': item}
                    new = {'demo_pkg-1.1.0.dist-info': dict(item, **{field: 'changed'})}
                    with self.assertRaisesRegex(gate.Refusal, 'metadata-drift-' + field):
                        gate.compare_layout(old, new, 'demo-pkg', '1.0.0', '1.1.0')


if __name__ == '__main__':
    unittest.main()
