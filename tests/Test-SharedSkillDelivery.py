import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / 'scripts/daily-update'
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location('shared_delivery', SCRIPTS / 'shared-skill-delivery.py')
delivery = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(delivery)


def desktop_profile(root, skill_path):
    # Isolated package boundary, real probe and CLI. A distinct config selects each snapshot.
    modules = {
        'dsh-app-boot': '''
            exports.loadProfileDirectory = () => ({});
            exports.readProfilePatches = () => [];
            exports.composeEntries = () => JSON.parse(process.env.TEST_ENTRIES);
        ''',
        'cordis': '''
            exports.Context = class {
                fiber = {dispose(){}};
                plugin(_, config){ if (config) this.id = config.id; }
                get(){
                    const current = JSON.parse(process.env.TEST_SKILL);
                    const wrong = process.env.TEST_BROKEN === this.id;
                    if (wrong) current.invocation.userInvocable = false;
                    return {snapshot:()=>({complete:true, skills:[current]}), get:()=>current};
                }
            };
        ''',
        'dsh-scope': 'exports.createScope = ctx => ({ctx, dispose(){}});',
        'dsh-skill': 'exports.isUserInvocable = s => s.invocation.userInvocable;',
        'dsh-skill-filesystem': '',
    }
    for module, source in modules.items():
        entry = root / module / 'lib/index.js'
        entry.parent.mkdir(parents=True)
        entry.write_text(source, encoding='utf-8')
    skill = dict(name='current', source='user-dsh', path=str(skill_path), content='current skill',
                 invocation=dict(userInvocable=True, modelInvocable=False))

    def preset(name, disabled=False, provider_disabled=False):
        provider = dict(name='@deepseek-ai/dsh-skill-filesystem', config=dict(id=name), disabled=provider_disabled)
        return dict(name='@deepseek-ai/dsh-agent-preset', disabled=disabled, config=dict(id=name, plugins=[provider]))

    entries = [preset('standard'), preset('ptc'), preset('disabled', True), preset('without', False, True),
               dict(name='@deepseek-ai/dsh-agent-preset', config=dict(id='empty', plugins=[]))]
    return dict(DSH_PROFILE='desktop', DSH_HOME=str(root), DSH_INSTALL_DIR=str(root / 'desktop'),
                DSH_NODE_EXECUTABLE=shutil.which('node'), USERPROFILE=str(root), TEST_SKILL=json.dumps(skill),
                TEST_ENTRIES=json.dumps(entries), TEST_BROKEN='')


class DesktopProbeTests(unittest.TestCase):
    def test_menu_discovers_only_enabled_skill_presets_and_checks_each_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            env = desktop_profile(root, root / 'SKILL.md')
            for broken in ('', 'standard'):
                with self.subTest(broken=broken), patch.dict(os.environ, env, TEST_BROKEN=broken), \
                        patch('sys.stdout', new_callable=io.StringIO) as stream:
                    code = delivery.menu_cli(['--cwd', str(root), '--retired', 'former', '--active', 'current'])
                    summary = json.loads(stream.getvalue())
                    self.assertEqual(code, int(bool(broken)), summary)
                    self.assertEqual([(row['preset'], row['missing']) for row in summary['results']],
                                     [('ptc', []), ('standard', ['current'] if broken else [])])

    def test_auto_accepts_a_custom_provider_in_nested_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            env = desktop_profile(root, root / 'SKILL.md')
            preset = json.loads(env['TEST_ENTRIES'])[0]
            preset['config']['id'] = 'custom-profile'
            preset['config']['plugins'] = [dict(name='cordis:group', group=True, config=preset['config']['plugins'])]
            env['TEST_ENTRIES'] = json.dumps([dict(name='cordis:group', group=True, config=[preset])])
            with patch.dict(os.environ, env), patch('sys.stdout', new_callable=io.StringIO) as stream:
                code = delivery.menu_cli(['--cwd', str(root), '--retired', 'former', '--active', 'current'])
                self.assertEqual(code, 0, stream.getvalue())
                self.assertEqual([r['preset'] for r in json.loads(stream.getvalue())['results']], ['custom-profile'])

    def test_menu_requires_absent_retirements_and_visible_survivors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            modules = {
                'dsh-app-boot': '''
                    exports.loadProfileDirectory = () => ({});
                    exports.readProfilePatches = () => [];
                    exports.composeEntries = () => [{name:'@deepseek-ai/dsh-agent-preset',
                        config:{id:'demo', plugins:[{name:'@deepseek-ai/dsh-skill-filesystem'}]}}];
                ''',
                'cordis': '''
                    exports.Context = class {
                        fiber = {dispose(){}};
                        plugin(){}
                        get(){ return {snapshot:()=>JSON.parse(process.env.TEST_SNAPSHOT)}; }
                    };
                ''',
                'dsh-scope': 'exports.createScope = ctx => ({ctx, dispose(){}});',
                'dsh-skill': 'exports.isUserInvocable = s => s.invocation.userInvocable;',
                'dsh-skill-filesystem': '',
            }
            for module, source in modules.items():
                entry = root / module / 'lib/index.js'
                entry.parent.mkdir(parents=True)
                entry.write_text(source, encoding='utf-8')
            current = dict(name='current', source='user-dsh', invocation=dict(userInvocable=True, modelInvocable=False))
            old = dict(current, name='former', source='project')
            for skills, complete, expected in [([current], True, True), ([current, old], True, False),
                                              ([current], False, False), ([], True, False),
                                              ([dict(current, invocation={'userInvocable': False})], True, False),
                                              ([dict(current, source='project')], True, False)]:
                with self.subTest(skills=skills, complete=complete):
                    env = dict(os.environ, DSH_PROFILE='desktop', DSH_HOME=str(root),
                               DSH_INSTALL_DIR=str(root / 'desktop'),
                               TEST_SNAPSHOT=json.dumps(dict(complete=complete, skills=skills)))
                    result = subprocess.run(['node', str(SCRIPTS / 'probe-dsh-skill.mjs'),
                                             'demo', str(root), '--check-menu', '--retired', 'former,older',
                                             '--active', 'current'], capture_output=True, env=env, timeout=15)
                    self.assertEqual(result.returncode, 0 if expected else 1, result.stdout or result.stderr)
                    report = json.loads(result.stdout)
                    self.assertIs(report['ok'], expected)
                    if complete:
                        self.assertEqual(report['unexpected'], ['former'] if old in skills else [])
                        self.assertEqual(report['missing'], [] if current in skills else ['current'])
            # Exercise the public entry point with the real Node CLI and an isolated desktop profile.
            ledger = root / 'ledger.json'
            source = dict(id='pack', status='installed', skills=['current'],
                          last_guarded_install='2026-04-02T00:00:00Z',
                          deleted_skills=[dict(name='current', deleted_at='2026-04-01T00:00:00Z'),
                                          dict(name='former')])
            ledger.write_text(json.dumps(dict(sources=[source], deleted=[dict(name='former'),
                dict(skills=['.system/older'])])), encoding='utf-8-sig')
            env.update(DSH_NODE_EXECUTABLE=shutil.which('node'), USERPROFILE=str(root))
            for skills, ok in [([current], True), ([current, old], False),
                               ([current, dict(old, name='older')], False), ([], False)]:
                with self.subTest(menu=skills):
                    env['TEST_SNAPSHOT'] = json.dumps(dict(complete=True, skills=skills))
                    child = subprocess.run([sys.executable, '-B', str(SCRIPTS / 'shared-skill-delivery.py'),
                        'check-menu', '--preset', 'demo', '--cwd', str(root), '--ledger', str(ledger),
                        '--active', 'current'], capture_output=True, env=env, timeout=20)
                    self.assertEqual(child.returncode, 0 if ok else 1, child.stderr or child.stdout)
                    summary = json.loads(child.stdout)
                    self.assertEqual(summary['scope'], 'fresh-discovery')
                    self.assertEqual(summary['retired_count'], 2)
                    self.assertEqual(summary['restored'], ['current'])
                    self.assertIs(summary['ok'], ok)
                    self.assertEqual(summary['results'][0]['unexpected'], [s['name'] for s in skills[1:]])
                    self.assertEqual(summary['results'][0]['missing'], [] if skills else ['current'])
                    self.assertEqual(summary['results'][0]['user_only'], len(skills))

    def test_menu_refuses_ambiguous_history_and_partial_probe_output(self):
        source = dict(id='pack', status='installed', skills=['current'], deleted_skills=[dict(name='current')])
        pack = dict(id='one', status='installed', skills=['one'])
        for ledger in [dict(sources=[source], deleted=[dict(name='other')]),
                       dict(sources=[pack], deleted=[{}]), dict(sources=[pack], deleted=[dict(name='../other')]),
                       dict(sources=[pack], deleted=[dict(name='former', skills=['other'])]),
                       dict(sources=[], deleted=[dict(name='former')])]:
            with self.subTest(ledger=ledger), self.assertRaises(delivery.DeliveryError):
                delivery.menu_history(ledger)
        for payload in (b'', b'{}', b'{"ok":true}', b'not json', b'{"ok":true,"preset":"other"}'):
            with self.subTest(payload=payload), self.assertRaises(delivery.DeliveryError):
                delivery.menu_result(subprocess.CompletedProcess([], 0, payload), 'demo', ['former'], ['current'])

    def test_menu_refuses_ledger_drift_and_a_success_payload_with_failed_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            ledger = root / 'ledger.json'
            ledger.write_text(json.dumps(dict(sources=[dict(status='installed', skills=['current'])],
                                               deleted=[dict(name='former')])), encoding='utf-8')
            report = dict(ok=True, active=['current'], retired=['former'], preset='demo',
                          user_only=1, user_invocable=1, missing=[], unexpected=[])
            child = subprocess.CompletedProcess([], 0, json.dumps(report).encode())

            def probe(*args):
                ledger.write_text('{}', encoding='utf-8')
                return child

            with patch.object(delivery, 'run_dsh_probe', side_effect=probe), patch('sys.stdout', new_callable=io.StringIO) as stream:
                self.assertEqual(delivery.menu_cli(['--preset', 'demo', '--cwd', str(root),
                                                     '--ledger', str(ledger), '--active', 'current']), 1)
                self.assertEqual(json.loads(stream.getvalue())['reason'], 'menu-ledger-changed')
            child.returncode = 1
            with self.assertRaisesRegex(delivery.DeliveryError, 'inconsistent-menu-probe-result'):
                delivery.menu_result(child, 'demo', ['former'], ['current'])

    def test_both_desktop_patch_formats_reach_preset_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            boot = root / 'dsh-app-boot/lib/index.js'
            boot.parent.mkdir(parents=True)
            boot.write_text('''
                exports.loadProfileDirectory = () => ({});
                exports.readProfilePatches = (_, options) => {
                    const paths = options[process.env.PATCH_OPTION];
                    if (!Array.isArray(paths) || paths.length) throw Error('invalid-patch-paths');
                    return [];
                };
                exports.composeEntries = () => [];
            ''', encoding='utf-8')
            for key in ('overlays', 'overlayPaths'):
                with self.subTest(key=key):
                    env = dict(os.environ, DSH_PROFILE='desktop', DSH_HOME=str(root),
                               DSH_INSTALL_DIR=str(root / 'desktop'), PATCH_OPTION=key)
                    result = subprocess.run(['node', str(SCRIPTS / 'probe-dsh-skill.mjs'),
                                             'missing', str(root), 'fixture'], env=env,
                                            capture_output=True, text=True, timeout=15)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(json.loads(result.stdout), {'ok': False, 'reason': 'preset-unavailable'})


class GuardedSkillTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name).resolve()
        self.active = root / 'active'
        self.active.mkdir()
        self.manifest = root / 'manifest.json'
        self.patch = patch.multiple(delivery, EVIDENCE=root, ACTIVE=self.active)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.new = dict(name='current', active=str(self.active / 'current'), activated=True,
                        activated_payload_seal={}, had_existing=True)
        seal = dict(directory_count=1, file_count=2, tree_sha256='c' * 64)
        self.old = dict(name='former', active=str(self.active / 'former'), activated=False,
                        retired=True, had_existing=True, backup_moved=True, backup_seal=seal)
        retired = dict(name='former', tree_seal=seal, source_id='former-group', skill_md_sha256='b' * 64)
        survivor = dict(name='current', skill_md_sha256='a' * 64)
        self.receipt = dict(schema_version=1, status='succeeded', targets=['current'], target_scope='active',
                            active_root=str(self.active), decision=dict(decision='update'), transaction_id='t',
                            directory_records=[self.old, self.new],
                            catalog_verification=dict(skills=[dict(survivor, path='current')]),
                            merge_retirement=dict(retired=retired, survivors=[survivor]),
                            merge_retirement_verification=dict(
                                retired=dict(retired, active_absent=True, catalog_absent=True,
                                             ledger_live_coverage_absent=True, source_deleted_skills_recorded=True),
                                survivors=[survivor]))

    def load(self):
        self.manifest.write_text(json.dumps(self.receipt), encoding='utf-8')
        return delivery.GuardedSkill('current', self.manifest, 'cordis', self.active, False, True)

    def test_merge_verifies_only_the_surviving_update_in_either_order(self):
        for records in ([self.old, self.new], [self.new, self.old]):
            self.receipt['directory_records'] = records
            skill = self.load()
            self.assertFalse(skill.new_install)
            self.assertEqual(skill.sha256, 'a' * 64)

    def test_rejects_ambiguous_or_unbound_records(self):
        for records in ([], [self.new], [self.new, self.new], [self.old, self.new, self.new],
                        [dict(self.old, name='other'), self.new], [dict(self.old, activated=True), self.new],
                        [dict(self.old, active=self.new['active']), self.new], [self.old, dict(self.new, retired=True)],
                        [dict(self.old, backup_seal={}), self.new]):
            with self.subTest(records=records), self.assertRaises(delivery.DeliveryError):
                self.receipt['directory_records'] = records
                self.load()

    def test_rejects_missing_retirement_proof_or_survivor_mismatch(self):
        proof = self.receipt['merge_retirement_verification']
        for bad in (None, dict(proof, retired=dict(proof['retired'], active_absent=False)),
                    dict(proof, retired=dict(proof['retired'], catalog_absent=1)),
                    dict(proof, survivors=[]), dict(proof, survivors=[dict(name='current', skill_md_sha256='f' * 64)])):
            with self.subTest(proof=bad), self.assertRaises(delivery.DeliveryError):
                self.receipt['merge_retirement_verification'] = bad
                self.load()

    def test_declared_and_verified_retirement_need_the_original_identity(self):
        for section in ('merge_retirement', 'merge_retirement_verification'):
            self.receipt[section]['retired'].pop('source_id')
        with self.assertRaises(delivery.DeliveryError):
            self.load()

    def test_ordinary_transactions_still_require_a_single_record(self):
        self.receipt.pop('merge_retirement')
        self.receipt.pop('merge_retirement_verification')
        with self.assertRaises(delivery.DeliveryError):
            self.load()
        self.receipt['directory_records'] = [self.new]
        self.assertFalse(self.load().new_install)
        self.receipt['decision']['decision'] = 'install'
        self.new['had_existing'] = False
        self.assertTrue(self.load().new_install)


class MagpieFixture:
    def __init__(self, events):
        self.events = events
        self.selection = None

    def selected(self, skill):
        return self.selection

    def install(self, skill):
        self.events.append(('install', ('dsh',)))
        self.selection = ('dsh',)

    def distribute(self, skill, agents):
        self.events.append(('distribute', agents))
        self.selection = agents

    def verify_delivery(self, skill, agents):
        self.events.append(('readback', agents))
        return {name: 1 for name in agents}


class DeliveryStatusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.run = self.root / '20261215-020001'
        (self.run / 'delivery').mkdir(parents=True)
        self.source = self.root / 'active/current'
        self.source.mkdir(parents=True)
        (self.source / 'SKILL.md').write_text('current skill', encoding='utf-8')
        self.magpie = MagpieFixture([])
        self.magpie.selection = ('dsh',)
        self.agents = ['claude', 'dsh']
        self.enterContext(patch.multiple(delivery, ACTIVE=self.source.parent, EVIDENCE=self.root))
        self.create_transaction()

    def create_transaction(self, operation='install', commit='a' * 40):
        sys.path.insert(0, str(delivery.ROOT / 'modules/skill-supply-chain/implementation'))
        self.addCleanup(sys.path.pop, 0)
        from install_skill_guarded_tree import tree_content_seal
        self.tx = '1' * 32 if operation == 'install' else '2' * 32
        folder = self.root / 'skill-install-guarded' / ('install-20261215T020001-' + self.tx)
        folder.mkdir(parents=True)
        self.manifest = folder / 'manifest.json'
        self.operation = operation
        source = dict(id='example', repo='https://github.com/vendor/repo', upstream_path='skills/current')
        lines = ['Skill: `current`', 'Source repository: `https://github.com/vendor/repo`',
                 'Upstream path: `skills/current`', f'Guarded transaction evidence: `{folder}`',
                 f'Decision manifest: `{folder / "decision-manifest.json"}`']
        if commit:
            source['commit'] = commit
            lines.append(f'Commit or revision: `{commit}`')
        (self.source / 'SOURCE.md').write_text('\n'.join(lines), encoding='utf-8')
        self.digest = delivery.file_hash(self.source / 'SKILL.md')
        entry = dict(name='current', path='current', skill_md_sha256=self.digest)
        activation = dict(name='current', activated=True, had_existing=operation == 'update',
                          active=str(self.source), activated_payload_seal=tree_content_seal(self.source))
        decision = dict(skills=['current'], decision=operation, source=source)
        snapshot = folder / 'decision-manifest.json'
        snapshot.write_text(json.dumps(decision), encoding='utf-8')
        ledger = self.source.parent / '.downloaded-skills-source-state.json'
        ledger.write_text(json.dumps(dict(sources=[dict(id='example', repo=source['repo'],
                           skills=['current', 'sibling'], last_checked_commit='b' * 40)])), encoding='utf-8')
        receipt = dict(schema_version=1, status='succeeded', targets=['current'], target_scope='active',
                       active_root=str(self.source.parent), transaction_id=self.tx, decision=decision,
                       evidence=str(folder), directory_records=[activation], ledger=str(ledger),
                       completed_at=f'2026-12-15T0{self.tx[0]}:00:00Z', catalog_verification=dict(skills=[entry]),
                       decision_manifest_snapshot=dict(path=str(snapshot), sha256=delivery.file_hash(snapshot)))
        self.manifest.write_text(json.dumps(receipt), encoding='utf-8')

    def receipt(self, phase):
        counts = {'dsh': 1} if phase == 'register' else {'dsh': 1, 'claude': 1}
        status = {'register': 'dsh-verified', 'deliver': 'distributed', 'verify': 'verified'}[phase]
        row = dict(schema_version=1, receipt_kind='shared-skill-delivery', phase=phase, ok=True, status=status,
                   transaction_id=self.tx, transaction_manifest=str(self.manifest), name='current',
                   transaction_manifest_sha256=delivery.file_hash(self.manifest), guarded_operation=self.operation,
                   intended_agents=self.agents, verified_target_counts=counts, preset='cordis', cwd=str(self.root),
                   expected_model_invocable=False, expected_user_invocable=True, magpie_write_audit_status='not-observed',
                   dsh=dict(ok=True, source='user-dsh', path=str(self.source / 'SKILL.md'), sha256=self.digest,
                            preset='cordis', modelInvocable=False, userInvocable=True, bodyLoaded=True))
        if phase != 'verify':
            row['magpie_write_audits'] = []
        path = self.run / f'delivery/current-{phase}.json'
        path.write_text(json.dumps(row), encoding='utf-8')
        return path

    def status(self, *options, code=0):
        result = self.auto_command('status', '--preset', 'cordis', *options, code=code)
        self.assertFalse(any(event[0] in ('install', 'distribute') for event in self.magpie.events))
        return result

    def auto_command(self, mode, *options, code=0):
        argv = ['shared-skill-delivery.py', mode, '--run-directory', str(self.run),
                '--name', 'current', '--cwd', str(self.root), '--model-invocable', 'no',
                '--user-invocable', 'yes', '--agents', 'dsh,claude',
                '--transaction-manifest', str(self.manifest), *options]
        out = io.BytesIO()
        with patch.object(delivery, 'Magpie', return_value=self.magpie), patch.object(sys, 'argv', argv), \
                patch.object(sys, 'stdout', SimpleNamespace(buffer=out)):
            self.assertEqual(delivery.main(), code, out.getvalue())
        return json.loads(out.getvalue())

    def test_no_providers_or_secondary_policy_drift_stop_before_distribution(self):
        self.magpie.write_audits = []
        env = desktop_profile(self.root, self.source / 'SKILL.md')
        entries = json.loads(env['TEST_ENTRIES'])
        for name, change, reason in (
            ('empty', dict(TEST_ENTRIES=json.dumps(entries[2:])), 'no-enabled-skill-presets'),
            ('duplicate', dict(TEST_ENTRIES=json.dumps(entries + entries[:1])), 'invalid-preset-list'),
            ('policy', dict(TEST_BROKEN='standard'), 'dsh-acceptance-mismatch'),
        ):
            with self.subTest(name=name), patch.dict(os.environ, dict(env, **change)):
                failed = self.auto_command('deliver', '--receipt', name + '.json', code=1)
                self.assertEqual(failed['reason'], reason)
                self.assertEqual(self.magpie.selection, ('dsh',))
                self.assertFalse(any(e[0] in ('install', 'distribute') for e in self.magpie.events))

    def test_repeated_explicit_presets_cannot_silently_drop_first_policy(self):
        self.magpie.write_audits = []
        env = desktop_profile(self.root, self.source / 'SKILL.md')
        with patch.dict(os.environ, env, TEST_BROKEN='ptc'):
            result = self.auto_command('deliver', '--receipt', 'selected.json', '--preset', 'ptc',
                                       '--preset', 'standard', code=1)
        self.assertEqual(result['reason'], 'dsh-acceptance-mismatch')
        self.assertEqual(self.magpie.selection, ('dsh',))

    def test_auto_verify_and_resume_require_the_same_complete_preset_set(self):
        self.create_transaction('update')
        self.magpie.selection = tuple(self.agents)
        self.enterContext(patch.dict(os.environ, desktop_profile(self.root, self.source / 'SKILL.md')))
        receipt = 'delivery/current-verify.json'
        summary = self.auto_command('verify', '--receipt', receipt)
        self.assertEqual(summary['presets'], ['ptc', 'standard'])
        self.assertEqual(summary['dsh']['preset'], summary['preset'])
        self.assertEqual(summary['dsh'], summary['dsh_results'][0])
        self.assertEqual([r['preset'] for r in summary['dsh_results']], ['ptc', 'standard'])
        self.assertEqual(self.auto_command('status')['status'], 'verified')
        saved = json.loads((self.run / receipt).read_bytes())
        for results in (saved['dsh_results'][:1], [saved['dsh']] * 2,
                        [saved['dsh'], dict(saved['dsh_results'][1], sha256='a' * 64)]):
            with self.subTest(results=results):
                (self.run / receipt).write_text(json.dumps(dict(saved, dsh_results=results)), encoding='utf-8')
                self.assertEqual(self.auto_command('status', code=1)['status'], 'review-required')
        self.assertFalse(any(e[0] in ('install', 'distribute') for e in self.magpie.events))

    def test_dsh_registration_is_successful_and_next_phase_is_delivery(self):
        self.receipt('register')
        before = delivery.skills_inventory(self.root)
        result = self.status()
        self.assertTrue(result['ok'])
        self.assertEqual(result['status'], 'dsh-verified')
        self.assertEqual(result['next_phase'], 'deliver')
        self.assertEqual(result['individual_commit'], 'a' * 40)
        self.assertEqual(delivery.skills_inventory(self.root), before)

    def test_only_contiguous_receipts_advance_the_install(self):
        self.receipt('register')
        self.magpie.selection = tuple(self.agents)
        self.assertEqual(self.status(code=1)['status'], 'written-without-receipt')
        self.receipt('deliver')
        self.assertEqual(self.status()['next_phase'], 'verify')
        self.receipt('verify')
        result = self.status()
        self.assertEqual(result['status'], 'verified')
        self.assertIsNone(result['next_phase'])
        (self.run / 'delivery/current-deliver.json').unlink()
        self.assertIsNone(self.status(code=1)['next_phase'])

    def test_missing_registration_does_not_authorize_replay(self):
        self.assertEqual(self.status(code=1)['status'], 'written-without-receipt')
        self.magpie.selection = None
        result = self.status(code=1)
        self.assertEqual(result['status'], 'missing-receipt')
        self.assertIsNone(result['next_phase'])

    def test_update_needs_only_verify_and_never_inherits_group_commit(self):
        self.create_transaction('update', commit=None)
        self.magpie.selection = tuple(self.agents)
        self.assertEqual(self.status()['next_phase'], 'verify')
        self.receipt('verify')
        result = self.status()
        self.assertEqual(result['status'], 'verified')
        self.assertIsNone(result['individual_commit'])
        self.assertEqual(result['commit_source'], 'unknown')

    def guarded_link_update(self, *, indirect=False, extra_account=False):
        import _winapi
        from install_skill_guarded_tree import tree_content_seal
        root = self.root
        self.enterContext(patch.dict(os.environ, USERPROFILE=str(root), APPDATA=str(root / 'roaming'),
                          LOCALAPPDATA=str(root / 'local'), DSH_HOME=str(root / 'dsh'),
                          CODEX_HOME=str(root / 'codex'), CLAUDE_CONFIG_DIR=''))
        state = root / 'library.json'
        codex = root / 'codex/skills'
        codex.parent.mkdir()
        _winapi.CreateJunction(str(self.source.parent), str(codex))
        self.enterContext(patch.multiple(delivery, MAGPIE_STATE=state, CODEX_SKILLS=codex))
        library = root / 'library/skills/current'
        library.parent.mkdir(parents=True)
        if indirect:
            (root / 'alias').symlink_to(self.source, target_is_directory=True)
        library.symlink_to(root / 'alias' if indirect else self.source, target_is_directory=True)
        copies = ['antigravity']
        if extra_account:
            copies.append('claude-desktop')
            suffix = 'local-agent-mode-sessions/skills-plugin/org/account'
            desktop = root / 'local/Claude' / suffix
            store = root / 'local/Packages/Claude_extra/LocalCache/Local/Claude' / suffix
            for account in (desktop, store):
                account.mkdir(parents=True)
                (account / 'manifest.json').write_text(json.dumps(dict(skills=[dict(name='current', enabled=True)])),
                                                       encoding='utf-8')
        hosts = [*copies, 'codex']
        item = dict(name='current', source=dict(kind='folder', dir=str(self.source)), agents=hosts)
        state.write_text(json.dumps(dict(skills=[item], applied={k: dict(skills=['current']) for k in hosts})),
                         encoding='utf-8')
        before = delivery.magpie_audit_before(state, 'skill', 'current', hosts)
        self.assertTrue(before['ok'], before)
        self.assertTrue(codex.is_junction())
        old = root / 'previous'
        self.source.rename(old)
        self.source.mkdir()
        (self.source / 'SKILL.md').write_text('updated skill', encoding='utf-8')
        self.create_transaction('update')
        backup = self.manifest.parent / 'backups/active-skills/current'
        backup.parent.mkdir(parents=True)
        old.rename(backup)
        payload = root / '.gemini/config/skills/current'
        shutil.copytree(self.source, payload)
        (payload / delivery.MAGPIE_MARKER).touch()
        if extra_account:
            shutil.copytree(payload, desktop / 'skills/current')
            shutil.copytree(payload, store / 'skills/current')
            (store / 'skills/current/SKILL.md').write_text('other content', encoding='utf-8')
        doc = json.loads(self.manifest.read_bytes())
        info = self.source.stat()
        doc['directory_records'][0].update(backup=str(backup), backup_moved=True, backup_seal=tree_content_seal(backup),
            activated_payload_identity=dict(device=info.st_dev, inode=info.st_ino))
        result = dict(changed=copies, problems=[])
        doc['magpie_library'] = dict(status='present')
        doc['magpie_copy_sync'] = dict(status='synced', skills=[dict(result, name='current', copy_agents=copies)])
        self.manifest.write_text(json.dumps(doc), encoding='utf-8')
        return dict(before=before, result=result)

    def link_audit(self, request, code=1, *, guarded=True):
        argv = ['--transaction-manifest', str(self.manifest)] if guarded else []
        out = io.BytesIO()
        with patch.object(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(request).encode()))), \
                patch.object(sys, 'stdout', SimpleNamespace(buffer=out)):
            self.assertEqual(delivery.audit_cli('audit-after', argv), code, out.getvalue())
        return json.loads(out.getvalue())

    @unittest.skipUnless(os.name == 'nt', 'Windows Codex skills junction')
    def test_guarded_activation_explains_only_a_passive_unchanged_junction(self):
        request = self.guarded_link_update()
        refused = self.link_audit(request, guarded=False)
        self.assertEqual(refused['unreported_observed_hosts'], ['codex'])
        accepted = self.link_audit(request, code=0)
        self.assertEqual(accepted['status'], 'observed-within-scope')
        self.assertEqual(accepted['passive_link_hosts'], ['codex'])
        self.assertEqual(accepted['reported_changed_hosts'], ['antigravity'])
        self.assertEqual(accepted['unreported_observed_hosts'], [])
        self.assertEqual(accepted['changed_artifacts'], ['antigravity.skill', 'codex.skill'])
        self.assertEqual(accepted['activation_transaction_id'], self.tx)
        self.assertEqual(accepted['activation_manifest_sha256'], delivery.file_hash(self.manifest))

    @unittest.skipUnless(os.name == 'nt', 'Windows Codex skills junction')
    def test_passive_update_never_covers_unrelated_writes_or_bad_evidence(self):
        request = self.guarded_link_update()
        before = request['before']
        for result in (None, dict(changed=[], problems=[]), dict(changed=['antigravity', None], problems=[]),
                       dict(changed=['antigravity', 'codex'], problems=[])):
            with self.subTest(result=result):
                self.assertEqual(self.link_audit(dict(request, result=result))['status'], 'review-required')
        other_scope = dict(before, intended_agents=['antigravity'])
        self.assertEqual(self.link_audit(dict(request, before=other_scope))['unexpected_changed_hosts'], ['codex'])
        original = json.loads(self.manifest.read_bytes())
        record = original['directory_records'][0]
        for change in (dict(status='failed'), dict(magpie_copy_sync={'status': 'failed'}),
                       dict(directory_records=[dict(record, activated_payload_identity=dict(device=1, inode=1))]),
                       dict(directory_records=[dict(record, backup_moved=False)])):
            with self.subTest(change=change):
                self.manifest.write_text(json.dumps(dict(original, **change)), encoding='utf-8')
                self.assertEqual(self.link_audit(request)['unreported_observed_hosts'], ['codex'])
        self.manifest.write_text(json.dumps(original), encoding='utf-8')
        state = json.loads(delivery.MAGPIE_STATE.read_bytes())
        state['skills'][0]['source']['dir'] = str(self.root / 'wrong')
        delivery.MAGPIE_STATE.write_text(json.dumps(state), encoding='utf-8')
        self.assertEqual(self.link_audit(request)['activation_error'], 'magpie-source-or-local-state-mismatch')
        state['skills'][0]['source']['dir'] = str(self.source)
        delivery.MAGPIE_STATE.write_text(json.dumps(state), encoding='utf-8')
        for path in (self.root / '.gemini/config/skills/current', self.source, pathlib.Path(record['backup'])):
            with self.subTest(drift=path):
                (path / 'unexpected').touch()
                self.assertEqual(self.link_audit(request)['unreported_observed_hosts'], ['codex'])
                (path / 'unexpected').unlink()
        (self.root / '.claude.json').write_text('{}', encoding='utf-8')
        refused = self.link_audit(request)
        self.assertEqual(refused['unexpected_changed_hosts'], ['claude'])
        self.assertIn('claude.mcp', refused['unexpected_artifacts'])

    @unittest.skipUnless(os.name == 'nt', 'Windows Codex skills junction')
    def test_audited_store_account_must_have_verified_copy_coverage(self):
        request = self.guarded_link_update(extra_account=True)
        self.assertEqual(self.link_audit(request)['activation_error'], 'guarded-copy-coverage-mismatch')

    @unittest.skipUnless(os.name == 'nt', 'Windows Codex skills junction')
    def test_indirect_library_redirect_is_not_proof_of_passive_delivery(self):
        request = self.guarded_link_update(indirect=True)
        self.assertEqual(self.link_audit(request)['activation_error'], 'activation-library-redirected')

    @unittest.skipUnless(os.name == 'nt', 'Windows Codex skills junction')
    def test_even_an_identical_junction_replacement_is_not_passive(self):
        import _winapi
        request = self.guarded_link_update()
        link = delivery.CODEX_SKILLS
        link.rename(link.with_name('prior'))
        _winapi.CreateJunction(str(self.source.parent), str(link))
        self.assertEqual(self.link_audit(request)['activation_error'], 'activation-baseline-mismatch')
        link.rename(link.with_name('second'))
        _winapi.CreateJunction(str(self.root), str(link))
        self.assertIn('codex.skill', self.link_audit(request)['unavailable_artifacts'])

    def test_retained_local_source_binds_explicit_provenance_without_a_group_commit(self):
        self.create_transaction('update', None)
        self.magpie.selection = tuple(self.agents)
        from install_skill_guarded_tree import tree_content_seal
        receipt = json.loads(self.manifest.read_bytes())
        source = dict(id='local-retained-current', upstream_path='.', ref='retained-local')
        receipt['decision']['source'] = source
        snapshot = self.manifest.with_name('decision-manifest.json')
        snapshot.write_text(json.dumps(receipt['decision']), encoding='utf-8')
        receipt['decision_manifest_snapshot']['sha256'] = delivery.file_hash(snapshot)
        record = self.source / 'SOURCE.md'
        record.write_text('\n'.join(['Skill: `current`', 'Source type: local-candidate',
            'Source repository: `local candidate supplied by the user`', 'Ref: `retained-local`',
            'Upstream path: `.`', f'Guarded transaction evidence: `{self.manifest.parent}`',
            f'Decision manifest: `{snapshot}`']), encoding='utf-8')
        receipt['directory_records'][0]['activated_payload_seal'] = tree_content_seal(self.source)
        self.manifest.write_text(json.dumps(receipt), encoding='utf-8')
        self.receipt('verify')
        ledger = pathlib.Path(receipt['ledger'])
        owner = dict(id=source['id'], type='local-candidate', repo='local candidate', ref=source['ref'],
                     status='installed-by-guarded-wrapper', skills=['current'], last_checked_commit='f' * 40)
        ledger.write_text(json.dumps(dict(sources=[owner])), encoding='utf-8')
        result = self.status()
        self.assertEqual((result['status'], result['individual_commit']), ('verified', None))
        for change in [dict(type='github'), dict(ref='stale'), dict(repo='other')]:
            ledger.write_text(json.dumps(dict(sources=[dict(owner, **change)])), encoding='utf-8')
            self.assertEqual(self.status(code=1)['status'], 'review-required')

    def test_completed_run_is_superseded_only_by_an_intact_later_transaction(self):
        for phase in ('register', 'deliver', 'verify'):
            self.receipt(phase)
        original = self.manifest
        self.magpie.selection = tuple(self.agents)
        self.create_transaction('update', 'c' * 40)
        self.manifest = original
        old = self.status(code=1)
        self.assertEqual(old['status'], 'superseded')
        self.assertEqual(old['active_transaction_id'], self.tx)
        self.assertIsNone(old['individual_commit'])
        self.assertIsNone(old['next_phase'])
        (self.source / 'another.txt').write_text('unmanaged change', encoding='utf-8')
        self.assertEqual(self.status(code=1)['status'], 'review-required')

    def test_rejects_unresolved_writes_and_invalid_receipt_bindings(self):
        path = self.receipt('register')
        valid = json.loads(path.read_bytes())
        for change in [dict(transaction_id='f' * 32), dict(transaction_manifest_sha256='d' * 64),
                       dict(name='other'), dict(intended_agents=['dsh']), dict(ok=1), dict(phase='verify'),
                       dict(expected_user_invocable=1), dict(status='registered'), dict(status='pending', ok=False),
                       dict(verified_target_counts={'dsh': True}), dict(dsh=dict(valid['dsh'], sha256='b' * 64)),
                       dict(magpie_write_audit_status='review-required'),
                       dict(magpie_write_audits=[{'ok': False, 'status': 'review-required'}])]:
            with self.subTest(change=change):
                path.write_text(json.dumps(dict(valid, **change)), encoding='utf-8')
                self.assertIsNone(self.status(code=1)['next_phase'])

    def test_custom_receipts_must_be_unique_and_inside_the_run(self):
        original = self.receipt('register')
        custom = self.run / 'dsh.json'
        original.rename(custom)
        self.assertEqual(self.status('--register-receipt', 'dsh.json')['next_phase'], 'deliver')
        self.assertIsNone(self.status('--register-receipt', '../dsh.json', code=1)['next_phase'])
        self.receipt('register')
        self.assertIsNone(self.status('--register-receipt', 'dsh.json', code=1)['next_phase'])

    def test_snapshot_and_ledger_must_identify_one_active_source(self):
        self.receipt('register')
        ledger = self.source.parent / '.downloaded-skills-source-state.json'
        original = ledger.read_bytes()
        owner = json.loads(original)['sources'][0]
        for sources in [[dict(owner, id='different')], [dict(owner, skills='current')],
                        [dict(owner, status='deleted-by-user')], [owner, owner]]:
            with self.subTest(sources=sources):
                ledger.write_text(json.dumps({'sources': sources}), encoding='utf-8')
                self.assertIsNone(self.status(code=1)['individual_commit'])
        ledger.write_bytes(original)
        self.manifest.with_name('decision-manifest.json').write_text('{}', encoding='utf-8')
        self.assertIsNone(self.status(code=1)['individual_commit'])

    def test_selection_drift_and_inconsistent_stage_counts_block_resume(self):
        self.receipt('register')
        self.magpie.selection = ('antigravity', 'dsh')
        self.assertIsNone(self.status(code=1)['next_phase'])
        self.magpie.selection = tuple(self.agents)
        path = self.receipt('deliver')
        row = json.loads(path.read_bytes())
        row['verified_target_counts']['claude'] = 2
        path.write_text(json.dumps(row), encoding='utf-8')
        self.receipt('verify')
        self.assertIsNone(self.status(code=1)['next_phase'])

    def test_invalid_tree_or_unbound_history_does_not_offer_a_commit(self):
        self.receipt('register')
        (self.source / 'SKILL.md').write_text('drift', encoding='utf-8')
        self.assertIsNone(self.status(code=1)['individual_commit'])
        (self.source / 'SKILL.md').write_text('current skill', encoding='utf-8')
        self.magpie.selection = tuple(self.agents)
        self.assertIsNone(self.status(code=1)['individual_commit'])


class SharedSkillDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.skill = SimpleNamespace(name='fixture-skill', source=pathlib.Path('fixture-skill'),
                                     sha256='a' * 64, preset='cordis', cwd=pathlib.Path.cwd(),
                                     model_invocable=False, user_invocable=True, verify=lambda: None)
        self.events = []
        self.magpie = MagpieFixture(self.events)
        self.agents = ('claude', 'dsh')

    def probe(self, skill):
        self.events.append(('load', skill.preset))
        return dict(ok=True, source='user-dsh', path=str(skill.source.resolve() / 'SKILL.md'),
                    preset=skill.preset, sha256=skill.sha256, modelInvocable=False,
                    userInvocable=True, bodyLoaded=True)

    def test_register_checks_dsh_before_other_agents_can_receive_skill(self):
        result = delivery.advance('register', self.skill, self.agents, self.magpie, self.probe)
        self.assertEqual(result['status'], 'dsh-verified')
        self.assertEqual(self.events, [('install', ('dsh',)), ('readback', ('dsh',)), ('load', 'cordis')])
        self.events.clear()
        result = delivery.advance('deliver', self.skill, self.agents, self.magpie, self.probe)
        self.assertEqual(result['status'], 'distributed')
        self.assertEqual(self.events, [('readback', ('dsh',)), ('load', 'cordis'),
                                       ('distribute', self.agents), ('readback', self.agents)])
        self.events.clear()
        delivery.advance('deliver', self.skill, self.agents, self.magpie, self.probe)
        self.assertNotIn(('distribute', self.agents), self.events)

    def test_wrong_policy_stops_distribution_and_keeps_first_stage(self):
        def wrong_policy(skill):
            return dict(self.probe(skill), modelInvocable=True)

        self.magpie.selection = ('dsh',)
        with self.assertRaisesRegex(delivery.DeliveryError, 'dsh-acceptance-mismatch'):
            delivery.advance('deliver', self.skill, self.agents, self.magpie, wrong_policy)
        self.assertEqual(self.magpie.selection, ('dsh',))
        self.assertNotIn(('distribute', self.agents), self.events)

    def test_deliver_does_not_enroll_an_unregistered_skill(self):
        with self.assertRaisesRegex(delivery.DeliveryError, 'dsh-registration-required'):
            delivery.advance('deliver', self.skill, self.agents, self.magpie, self.probe)
        self.assertFalse(self.events)


class AntigravityTargetTests(unittest.TestCase):
    def test_current_targets_are_accepted_and_retired_selections_fail_closed(self):
        active = ['dsh', 'claude', 'claude-desktop', 'codex', 'antigravity']
        sibling = {'name': 'sibling', 'agents': active}
        magpie = SimpleNamespace(read=lambda: {'skills': [sibling]}, entry=delivery.Magpie().entry)
        reference = SimpleNamespace(agents=None, like='sibling')
        self.assertEqual(delivery.enabled_agents(reference, magpie), tuple(sorted(active)))
        for retired in ('kimi', 'kimi-code', 'kimi-desktop', 'grok', 'zcode'):
            sibling['agents'] = [*active, retired]
            explicit = SimpleNamespace(agents=','.join(sibling['agents']))
            for selection in (reference, explicit):
                with self.subTest(agent=retired, selection=selection), self.assertRaisesRegex(
                        delivery.DeliveryError, 'unsupported-distribution-targets'):
                    delivery.enabled_agents(selection, magpie)

    def test_reuse_antigravity_distribution_and_resolve_config_path(self):
        state = {'skills': [{'name': 'sibling', 'agents': ['claude', 'antigravity']}]}
        magpie = SimpleNamespace(read=lambda: state, entry=delivery.Magpie().entry)
        args = SimpleNamespace(agents=None, like='sibling')
        self.assertEqual(delivery.enabled_agents(args, magpie), ('antigravity', 'claude', 'dsh'))
        home = pathlib.Path('fixture-home').absolute()
        with patch.dict(os.environ, USERPROFILE=str(home), DSH_HOME=str(home / '.dsh')):
            expected = home / '.gemini/config/skills/fixture-skill'
            self.assertEqual(delivery.consumer_paths('antigravity', 'fixture-skill'), [expected])

    def test_non_dsh_host_defaults_dsh_home_and_discovers_localappdata_runtime(self):
        with tempfile.TemporaryDirectory(dir='D:/Codex/temp' if os.name == 'nt' else None) as scratch:
            root = pathlib.Path(scratch)
            app_root = root / 'local/Programs/DeepSeek Harness'
            app_root.mkdir(parents=True)
            exe = app_root / 'DeepSeek Harness.exe'
            exe.write_bytes(b'MZ')
            clean_env = {k: v for k, v in os.environ.items()
                         if k not in ('DSH_HOME', 'DSH_PROFILE', 'DSH_NODE_EXECUTABLE', 'DSH_INSTALL_DIR')}
            clean_env['USERPROFILE'] = str(root / 'home')
            clean_env['LOCALAPPDATA'] = str(root / 'local')
            with patch.dict(os.environ, clean_env, clear=True):
                self.assertEqual(delivery.consumer_paths('dsh', 'fixture-skill'),
                                 [root / 'home/.dsh/skills/fixture-skill'])
                resolved = delivery.resolve_dsh_probe_env()
                self.assertEqual(resolved['DSH_HOME'], str(root / 'home/.dsh'))
                self.assertEqual(resolved['DSH_PROFILE'], 'desktop')
                self.assertEqual(resolved['DSH_NODE_EXECUTABLE'], str(exe))
                self.assertEqual(resolved['DSH_INSTALL_DIR'],
                                 str(app_root / 'resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host'))


class MagpieReadbackTests(unittest.TestCase):
    def scratch(self):
        return tempfile.TemporaryDirectory(dir='D:/Codex/temp' if os.name == 'nt' else None)

    def test_idempotent_delivery_receipt_does_not_reclassify_prior_writes(self):
        with self.scratch() as scratch:
            root = pathlib.Path(scratch)
            run = root / '20261121-000000-fixture'
            run.mkdir()
            skill = SimpleNamespace(name='fixture-skill', source=root / 'skill', preset='cordis', cwd=root,
                                    sha256='a' * 64, transaction='fixture', manifest=root / 'manifest.json',
                                    manifest_sha256='b' * 64, model_invocable=True, user_invocable=True,
                                    new_install=True, operation='install', verify=lambda: None)
            magpie = MagpieFixture([])
            magpie.selection = ('antigravity', 'dsh')
            magpie.write_audits = []
            observed = dict(ok=True, preset='cordis', source='user-dsh', path=str(skill.source / 'SKILL.md'),
                            sha256=skill.sha256, modelInvocable=True, userInvocable=True, bodyLoaded=True)
            argv = ['shared-skill-delivery.py', 'deliver', '--run-directory', str(run), '--receipt', 'receipt.json',
                    '--transaction-manifest', str(skill.manifest), '--name', skill.name, '--preset', skill.preset,
                    '--cwd', str(root), '--model-invocable', 'yes', '--user-invocable', 'yes', '--agents', 'dsh,antigravity']
            with patch.object(delivery, 'EVIDENCE', root), patch.object(delivery, 'Magpie', return_value=magpie), \
                    patch.object(delivery, 'GuardedSkill', return_value=skill), \
                    patch.object(delivery, 'probe_dsh', return_value=observed), patch.object(sys, 'argv', argv), \
                    patch.object(sys, 'stdout', SimpleNamespace(buffer=io.BytesIO())):
                self.assertEqual(delivery.main(), 0)
            receipt = json.loads((run / 'receipt.json').read_text(encoding='utf-8'))
            self.assertEqual(receipt['magpie_write_audit_status'], 'not-observed')
            self.assertEqual(receipt['magpie_write_audits'], [])
            self.assertTrue(receipt['ok'])  # Only current delivery readback passed.

    def profile_environment(self, root):
        return patch.dict(os.environ, USERPROFILE=str(root), APPDATA=str(root / 'roaming'),
                          LOCALAPPDATA=str(root / 'local'), DSH_HOME=str(root / 'dsh'),
                          CODEX_HOME=str(root / 'codex'), CLAUDE_CONFIG_DIR='')

    def test_official_binary_is_rejected_before_starting_library_writer(self):
        with self.scratch() as scratch:
            root = pathlib.Path(scratch)
            executable = root / delivery.MAGPIE_SCOPE_EXE.name
            executable.touch()
            magpie = delivery.Magpie(state=root / 'magpie/library.json', executable=executable)
            official = SimpleNamespace(returncode=0, stdout=b'magpie v0.1.4652\n')
            with patch.dict(os.environ, XDG_CONFIG_HOME=str(root)), \
                    patch.object(delivery.subprocess, 'run', return_value=official) as version, \
                    patch.object(delivery.subprocess, 'Popen') as writer:
                with self.assertRaisesRegex(delivery.DeliveryError, 'magpie-scoped-writer-unavailable'):
                    with magpie.endpoint():
                        self.fail('an official binary offered an unscoped write')
            self.assertEqual(version.call_args.args[0], [str(executable.resolve()), '--version'])
            writer.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows cross-process file locking')
    def test_scoped_mcp_refuses_to_start_a_second_writer_for_the_same_state(self):
        import msvcrt

        with self.scratch() as scratch:
            root = pathlib.Path(scratch)
            state = root / 'library.json'
            state.write_text('{}', encoding='utf-8')
            script = SCRIPTS / 'shared-skill-delivery.py'
            program = '''
import pathlib, runpy, sys
script, state = map(pathlib.Path, sys.argv[1:])
sys.path.insert(0, str(script.parent))
m = runpy.run_path(str(script))
magpie = m['Magpie'](state=state)
def unexpected():
    raise RuntimeError('writer started while the Library lock was held')
magpie.endpoint = unexpected
try:
    magpie.set_mcp_agents(['fixture-server'], ['antigravity'], True)
except m['DeliveryError'] as err:
    assert str(err) == 'magpie-scoped-write-busy', str(err)
else:
    raise AssertionError('second writer did not report contention')
'''
            with (root / 'library.scoped.lock').open('a+b') as lock:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                result = subprocess.run([sys.executable, '-B', '-c', program, str(script), str(state)],
                                        capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))

    def test_scoped_mcp_cli_records_missing_writer_receipt_without_retry(self):
        with self.scratch() as scratch, self.profile_environment(pathlib.Path(scratch)):
            root = pathlib.Path(scratch)
            run = root / '20261121-000000-fixture'
            run.mkdir()
            state = root / 'library.json'
            state.write_text('{}', encoding='utf-8')
            magpie = delivery.Magpie(state=state)
            events = []

            @delivery.contextlib.contextmanager
            def endpoint():
                def post(route, payload):
                    events.append((route, payload))
                    raise delivery.DeliveryError('magpie-scoped-library-request-failed')
                yield post

            magpie.endpoint = endpoint
            argv = ['shared-skill-delivery.py', 'scoped-mcp', '--run-directory', str(run), '--receipt', 'mcp.json',
                    '--agents', 'antigravity', '--servers', 'fixture-server', '--enable']
            with patch.object(delivery, 'EVIDENCE', root), patch.object(delivery, 'Magpie', return_value=magpie), \
                    patch.object(sys, 'argv', argv), patch.object(sys, 'stdout', SimpleNamespace(buffer=io.BytesIO())):
                self.assertEqual(delivery.main(), 1)
            self.assertEqual(events, [('servers/agents-some', {'names': ['fixture-server'],
                                                               'agents': ['antigravity'], 'on': True})])
            receipt = json.loads((run / 'mcp.json').read_bytes())
            self.assertEqual(receipt['intended_agents'], ['antigravity'])
            self.assertEqual(receipt['magpie_write_audit_status'], 'review-required')
            audit, = receipt['magpie_write_audits']
            self.assertEqual((audit['kind'], audit['result_complete']), ('mcp', False))

    def test_distribution_records_unplanned_host_and_refuses_success(self):
        with self.scratch() as scratch, self.profile_environment(pathlib.Path(scratch)):
            root = pathlib.Path(scratch)
            state = root / 'library.json'
            skill = SimpleNamespace(name='fixture-skill', source=root / 'source', verify=lambda: None)
            entry = {'name': skill.name, 'source': {'kind': 'folder', 'dir': str(skill.source)}, 'agents': ['dsh']}
            state.write_text(json.dumps({'skills': [entry]}), encoding='utf-8')
            desktop_mcp = root / 'local/Claude-3p/claude_desktop_config.json'
            desktop_mcp.parent.mkdir(parents=True)
            desktop_mcp.write_text('{}', encoding='utf-8')
            magpie = delivery.Magpie(state=state)

            @delivery.contextlib.contextmanager
            def endpoint():
                def post(operation, payload):
                    self.assertEqual((operation, payload['agents']), ('skills/agents', ['antigravity', 'dsh']))
                    entry['agents'] = payload['agents']
                    state.write_text(json.dumps({'skills': [entry]}), encoding='utf-8')
                    target = root / '.gemini/config/skills/fixture-skill'
                    target.mkdir(parents=True)
                    (target / 'SKILL.md').write_text('fixture', encoding='utf-8')
                    desktop_mcp.write_text('{"fixture": "private-canary"}', encoding='utf-8')
                    return {'result': {'changed': ['antigravity', 'claude-desktop'], 'problems': []}}
                yield post

            magpie.endpoint = endpoint
            with self.assertRaisesRegex(delivery.DeliveryError, 'magpie-write-audit-needs-review'):
                magpie.distribute(skill, ('antigravity', 'dsh'))
            audit, = magpie.write_audits
            self.assertEqual(audit['reported_changed_hosts'], ['antigravity', 'claude-desktop'])
            self.assertEqual(audit['unexpected_changed_hosts'], ['claude-desktop'])
            self.assertIn('claude-desktop.mcp', audit['changed_artifacts'])
            self.assertNotIn('private-canary', json.dumps(audit))

    def audit_cli(self, state, *argv, stdin=None):
        stdout = io.BytesIO()
        request = io.BytesIO(json.dumps(stdin).encode('utf-8'))
        with patch.object(delivery, 'MAGPIE_STATE', state), patch.object(sys, 'argv', ['shared-skill-delivery.py', *argv]), \
                patch.object(sys, 'stdin', SimpleNamespace(buffer=request)), \
                patch.object(sys, 'stdout', SimpleNamespace(buffer=stdout)):
            code = delivery.main()
        return code, json.loads(stdout.getvalue())

    def test_gui_mcp_audit_reconciles_report_and_fingerprints(self):
        with self.scratch() as scratch, self.profile_environment(pathlib.Path(scratch)):
            root = pathlib.Path(scratch)
            state = root / 'library.json'
            state.write_text('{"mcp":[{"url":"private-url-canary"}]}', encoding='utf-8')
            antigravity = root / '.gemini/config/mcp_config.json'
            antigravity.parent.mkdir(parents=True)
            antigravity.write_text('{}', encoding='utf-8')
            manifest = root / 'local/Claude-3p/local-agent-mode-sessions/skills-plugin/org/account/manifest.json'
            manifest.parent.mkdir(parents=True)
            manifest.write_text('{"skills":[]}', encoding='utf-8')

            code, before = self.audit_cli(state, 'audit-before', '--kind', 'mcp', '--agents', 'antigravity')
            self.assertEqual((code, before['status']), (0, 'preflight-ready'))
            self.assertIn('antigravity-mcp-and-skill-files-shared-with-agy-if-installed', before['limitations'])
            self.assertNotIn('private-url-canary', json.dumps(before))
            antigravity.write_text('{"mcpServers":{}}', encoding='utf-8')
            result = {'changed': ['antigravity'], 'problems': []}
            code, after = self.audit_cli(state, 'audit-after', stdin={'before': before, 'result': result})
            self.assertEqual((code, after['status']), (0, 'observed-within-scope'))
            self.assertEqual(after['changed_artifacts'], ['antigravity.mcp'])

            manifest.write_text('{"skills":[{"name":"unrelated-fixture-skill"}]}', encoding='utf-8')
            result['changed'].append('claude-desktop')
            code, after = self.audit_cli(state, 'audit-after', stdin={'before': before, 'result': result})
            self.assertEqual((code, after['status']), (1, 'review-required'))
            self.assertEqual(after['unexpected_changed_hosts'], ['claude-desktop'])
            self.assertEqual(after['unexpected_artifacts'], ['claude-desktop.manifest'])
            self.assertNotIn('unrelated-fixture-skill', json.dumps(after))

    def test_gui_audit_keeps_other_host_changes_when_profile_inventory_fails(self):
        with self.scratch() as scratch, self.profile_environment(pathlib.Path(scratch)):
            root = pathlib.Path(scratch)
            state = root / 'library.json'
            state.write_text('{}', encoding='utf-8')
            profiles = root / 'dsh/profiles'
            profiles.mkdir(parents=True)
            code, before = self.audit_cli(state, 'audit-before', '--kind', 'mcp', '--agents', 'antigravity')
            self.assertEqual(code, 0)
            target = root / '.gemini/config/mcp_config.json'
            target.parent.mkdir(parents=True)
            target.write_text('{}', encoding='utf-8')
            original = pathlib.Path.iterdir

            def iterdir(path):
                if path == profiles:
                    raise PermissionError('fixture-denied')
                return original(path)

            with patch.object(pathlib.Path, 'iterdir', iterdir):
                code, after = self.audit_cli(state, 'audit-after', stdin={
                    'before': before, 'result': {'changed': ['antigravity'], 'problems': []},
                })
            self.assertEqual((code, after['status']), (1, 'review-required'))
            self.assertEqual(after['unavailable_artifacts'], ['dsh.mcp'])
            self.assertEqual(after['changed_artifacts'], ['antigravity.mcp'])

    def test_gui_skill_audit_keeps_unknown_and_unreported_writes_pending(self):
        with self.scratch() as scratch, self.profile_environment(pathlib.Path(scratch)):
            root = pathlib.Path(scratch)
            state = root / 'library.json'
            state.write_text('{}', encoding='utf-8')
            code, before = self.audit_cli(state, 'audit-before', '--kind', 'skill', '--name', 'fixture-skill', '--agents', 'dsh')
            self.assertEqual(code, 0)
            target = root / 'dsh/skills/fixture-skill'
            target.mkdir(parents=True)
            (target / 'SKILL.md').write_text('fixture payload', encoding='utf-8')
            (target / 'helper.cmd').write_text('@echo off\n', encoding='utf-8')
            for result, code_expected, unreported, unknown in (
                (None, 1, ['dsh'], 0),
                ({'changed': [], 'problems': []}, 1, ['dsh'], 0),
                ({'changed': ['antigravity', 'dsh', None], 'problems': []}, 1, [], 1),
                ({'changed': ['dsh'], 'problems': []}, 0, [], 0),
            ):
                with self.subTest(result=result):
                    code, after = self.audit_cli(state, 'audit-after', stdin={'before': before, 'result': result})
                    self.assertEqual((code, after['result_complete']), (code_expected, result is not None))
                    self.assertEqual(after['changed_artifacts'], ['dsh.skill'])
                    self.assertEqual(after['unreported_observed_hosts'], unreported)
                    self.assertEqual(after['unknown_reported_host_count'], unknown)
                    self.assertEqual(after['unverified_reported_hosts'],
                                     ['antigravity'] if unknown else [])
            result = {'changed': ['dsh'], 'problems': [{'agent': 'dsh', 'error': 'private-canary'}]}
            code, after = self.audit_cli(state, 'audit-after', stdin={'before': before, 'result': result})
            self.assertEqual((code, after['status'], after['reason']),
                             (1, 'input-invalid', 'invalid-magpie-audit-projection'))
            self.assertFalse(after['result_complete'])
            self.assertEqual(after['changed_artifacts'], ['dsh.skill'])
            self.assertNotIn('private-canary', json.dumps(after))

    def test_desktop_copied_payload_requires_enabled_manifest_entry(self):
        with self.scratch() as scratch:
            root = pathlib.Path(scratch)
            source = root / 'active/fixture-skill'
            source.mkdir(parents=True)
            (source / 'SKILL.md').write_text('expected fixture', encoding='utf-8')
            account = root / 'desktop-account'
            target = account / 'skills/fixture-skill'
            shutil.copytree(source, target)
            (target / '.magpie-library').touch()
            skill = SimpleNamespace(source=source, name='fixture-skill')
            manifest = account / 'manifest.json'
            manifest.write_text('{"skills":[]}', encoding='utf-8')
            with self.assertRaisesRegex(delivery.DeliveryError, 'desktop-skill-not-enabled'):
                delivery.verify_target(target, skill, source, agent='claude-desktop')
            manifest.write_text('{"skills":[{"name":"fixture-skill","enabled":true}]}', encoding='utf-8')
            delivery.verify_target(target, skill, source, agent='claude-desktop')

    def test_install_audits_before_receipt_acknowledgement(self):
        with self.scratch() as scratch, self.profile_environment(pathlib.Path(scratch)):
            root = pathlib.Path(scratch)
            state = root / 'library.json'
            state.write_text('{"skills":[]}', encoding='utf-8')
            skill = SimpleNamespace(name='fixture-skill', source=root / 'source', verify=lambda: None)
            magpie = delivery.Magpie(state=state)

            @delivery.contextlib.contextmanager
            def endpoint():
                def post(operation, payload):
                    if operation == 'skills/probe':
                        return {'kind': 'folder', 'candidates': [{'name': skill.name, 'path': ''}]}
                    self.assertEqual((operation, payload['agents']), ('skills/install', ['dsh']))
                    target = root / 'dsh/skills/fixture-skill'
                    target.mkdir(parents=True)
                    (target / 'SKILL.md').write_text('fixture', encoding='utf-8')
                    return {'mcp': [{'url': 'private-url-canary'}], 'result': {
                        'changed': ['dsh'], 'installed': [], 'backup': 'private-backup-canary',
                        'problems': [{'agent': 'dsh', 'error': 'private-command-canary'}],
                    }}
                yield post

            magpie.endpoint = endpoint
            with self.assertRaisesRegex(delivery.DeliveryError, 'magpie-install-not-acknowledged'):
                magpie.install(skill)
            audit, = magpie.write_audits
            self.assertFalse(audit['ok'])
            self.assertEqual(audit['problem_hosts'], ['dsh'])
            self.assertTrue(audit['backup_reported'])
            self.assertEqual(audit['changed_artifacts'], ['dsh.skill'])
            self.assertNotIn('canary', json.dumps(audit))

    def test_recover_only_same_source_orphan_library_link(self):
        with self.scratch() as scratch, self.profile_environment(pathlib.Path(scratch)):
            root = pathlib.Path(scratch)
            state = root / 'library.json'
            state.write_text('{"skills":[]}', encoding='utf-8')
            source = root / 'active/fixture-skill'
            source.mkdir(parents=True)
            skill = SimpleNamespace(source=source, name=source.name, verify=lambda: None)
            magpie = delivery.Magpie(state=state)
            link = magpie.library_root / skill.name
            link.parent.mkdir(parents=True)
            try:
                link.symlink_to(source, target_is_directory=True)
            except OSError as error:
                if os.name == 'nt' and error.winerror == 1314:
                    self.skipTest('fixture cannot create Windows symlinks')
                raise
            calls = []

            @delivery.contextlib.contextmanager
            def endpoint():
                def post(operation, payload):
                    calls.append(operation)
                    if operation == 'skills/probe':
                        return {'kind': 'folder', 'candidates': [{'name': skill.name, 'path': ''}]}
                    self.assertEqual(payload['agents'], ['dsh'])
                    entry = {'name': skill.name, 'source': {'kind': 'folder', 'dir': str(source)}, 'agents': ['dsh']}
                    state.write_text(json.dumps({'skills': [entry]}), encoding='utf-8')
                    return {'result': {'installed': [skill.name], 'changed': [], 'problems': []}}
                yield post

            magpie.endpoint = endpoint
            magpie.install(skill)
            self.assertEqual(calls, ['skills/probe', 'skills/install'])
            state.write_text('{"skills":[]}', encoding='utf-8')
            conflict = SimpleNamespace(source=root / 'another', name=source.name, verify=lambda: None)
            with self.assertRaisesRegex(delivery.DeliveryError, 'magpie-initial-registration-conflict'):
                magpie.install(conflict)
            self.assertEqual(calls, ['skills/probe', 'skills/install'])

    def test_guarded_skill_binds_declared_bundled_skills(self):
        with self.scratch() as scratch:
            root = pathlib.Path(scratch).resolve()
            active = root / 'active'
            skill = active / 'top-skill'
            skill.mkdir(parents=True)
            (skill / 'SKILL.md').write_text('body', encoding='utf-8')
            tx_dir = root / 'evidence'
            tx_dir.mkdir(parents=True)
            manifest = tx_dir / 'manifest.json'
            digest = delivery.file_hash(skill / 'SKILL.md')
            payload = dict(
                schema_version=1,
                status='succeeded',
                targets=['top-skill'],
                target_scope='active',
                active_root=str(active),
                transaction_id='t' * 32,
                decision=dict(
                    decision='update',
                    bundled_skills=[dict(path='subskills/a', name='sub-a')],
                ),
                directory_records=[dict(name='top-skill', active=str(skill), activated=True,
                                        had_existing=True, activated_payload_seal='s')],
                catalog_verification=dict(skills=[
                    dict(path='top-skill', name='top-skill', skill_md_sha256=digest),
                    dict(path='top-skill/subskills/a', name='sub-a', skill_md_sha256='x' * 64),
                ]),
            )
            manifest.write_text(json.dumps(payload), encoding='utf-8')
            with patch.object(delivery, 'ACTIVE', active), patch.object(delivery, 'EVIDENCE', root):
                bound = delivery.GuardedSkill('top-skill', manifest, 'cordis', root, True, True)
                self.assertEqual(bound.sha256, digest)
                payload['catalog_verification']['skills'].pop()
                manifest.write_text(json.dumps(payload), encoding='utf-8')
                with self.assertRaisesRegex(delivery.DeliveryError, 'catalog-does-not-bind-skill'):
                    delivery.GuardedSkill('top-skill', manifest, 'cordis', root, True, True)

    def test_menu_history_accepts_bundled_skill_paths(self):
        ledger = dict(
            sources=[dict(id='pack', status='updated-with-local-overlay',
                          skills=['top-skill', 'top-skill/subskills/brand-mark'],
                          last_guarded_install='2026-12-21T00:00:00+00:00')],
            deleted=[dict(name='retired-skill')],
        )
        retired, restored = delivery.menu_history(ledger)
        self.assertEqual(retired, ['retired-skill'])
        self.assertEqual(restored, [])


if __name__ == '__main__':
    unittest.main()
