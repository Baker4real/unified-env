import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/daily-update/check-retired-skill.py'
NAME = 'fixture-skill'
BUNDLED = dict(name=NAME, skillId='bundled:' + NAME, source='anthropic', creatorType='anthropic')


class RetiredSkillTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.library = self.root / 'library.json'
        self.library.write_text('{"skills":[]}', encoding='utf-8')

    def check(self, *args, ok=True):
        proc = subprocess.run([sys.executable, '-B', '-I', SCRIPT, '--name', NAME,
                               '--library', self.library, *args], cwd=self.root, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, 0 if ok else 2, proc.stderr or proc.stdout)
        self.assertEqual(proc.stderr, b'')
        self.assertLess(len(proc.stdout), 512)
        self.assertNotIn(b'private-fixture', proc.stdout)
        result = json.loads(proc.stdout)
        self.assertIs(result['ok'], ok)
        return result

    def test_before_reports_only_registered_agents(self):
        agents = ['dsh', 'codex', 'claude', 'antigravity']
        rows = [dict(name='other', agents=['claude-desktop']), dict(name=NAME, agents=agents)]
        self.library.write_text(json.dumps(dict(skills=rows, unrelated='private-fixture')), encoding='utf-8')
        self.assertEqual(self.check('--before')['agents'], sorted(agents))

    def desktop(self, install, rows, *, payload=True):
        root = self.root / 'skills-plugin/private-fixture' / install
        skills = root / 'skills'
        skills.mkdir(parents=True)
        (root / 'manifest.json').write_text(json.dumps(dict(skills=rows)), encoding='utf-8')
        if payload:
            (skills / NAME).mkdir()
            (skills / NAME / 'SKILL.md').write_text('fixture', encoding='utf-8')
        return root

    def test_absent_and_bundled_are_both_clean_without_writing(self):
        first = self.desktop('empty', [], payload=False)
        second = self.desktop('builtin', [BUNDLED])

        def snapshot():
            return {p: p.read_bytes() if p.is_file() else None for p in self.root.rglob('*')}

        before = snapshot()
        result = self.check('--desktop', first, '--desktop', second)
        self.assertEqual((result['desktop_count'], result['bundled_count']), (2, 1))
        self.assertEqual(before, snapshot())

    def test_remaining_registration_is_not_a_clean_retirement(self):
        root = self.desktop('builtin', [BUNDLED])
        self.check('--before', ok=False)
        self.library.write_text(json.dumps(dict(skills=[dict(name=NAME.upper(), agents=['kimi'])])), encoding='utf-8')
        self.assertEqual(self.check('--desktop', root, ok=False)['reason'], 'still-registered')

    def test_before_rejects_ambiguous_or_unknown_agents(self):
        row = dict(name=NAME, agents=['dsh'])
        for rows in ([row, row], [dict(row, agents=['dsh', 'dsh'])], [dict(row, agents=['private-fixture'])],
                     [dict(row, agents=['dsh', 'kimi'])]):
            with self.subTest(rows=rows):
                self.library.write_text(json.dumps(dict(skills=rows)), encoding='utf-8')
                self.check('--before', ok=False)

    def test_all_three_origin_fields_must_match(self):
        for field in ('source', 'creatorType', 'skillId'):
            with self.subTest(field=field):
                root = self.desktop(field, [dict(BUNDLED, **{field: 'private-fixture'})])
                self.assertEqual(self.check('--desktop', root, ok=False)['reason'], 'desktop-origin-unverified')
        self.check('--desktop', self.desktop('unknown', [dict(name=NAME)]), ok=False)

    def test_marker_overrides_bundled_metadata_in_any_install(self):
        good = self.desktop('clean', [BUNDLED])
        bad = self.desktop('managed', [BUNDLED])
        marker = bad / 'skills' / NAME / '.magpie-library'
        marker.touch()
        result = self.check('--desktop', good, '--desktop', bad, ok=False)
        self.assertEqual(result['reason'], 'desktop-managed-copy')
        self.assertTrue(marker.is_file())

    def test_disk_and_manifest_must_agree(self):
        for root in (self.desktop('unlisted', []), self.desktop('missing', [BUNDLED], payload=False),
                     self.desktop('duplicate', [BUNDLED, BUNDLED]),
                     self.desktop('wrong-name', [dict(BUNDLED, name='other')], payload=False)):
            with self.subTest(install=root.name):
                self.assertEqual(self.check('--desktop', root, ok=False)['reason'], 'desktop-inventory-mismatch')
        empty = self.desktop('no-body', [BUNDLED], payload=False)
        (empty / 'skills' / NAME).mkdir()
        self.check('--desktop', empty, ok=False)

    @unittest.skipUnless(os.name == 'nt', 'requires a Windows junction')
    def test_desktop_junction_requires_verified_physical_path_only_for_desktop(self):
        root = self.desktop('clean', [], payload=False)
        link = root.parent.with_name('alias')
        subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', link, root.parent], check=True, capture_output=True)
        alias = link / root.name
        result = self.check('--desktop', alias, ok=False)
        self.assertEqual(result['reason'], 'desktop-path-reparse')
        self.assertIn('--desktop', result['hint'])
        self.assertIn('verified absolute physical directory', result['hint'])
        self.check('--desktop', root)

        self.library = alias / 'manifest.json'
        self.assertEqual(self.check('--desktop', root, ok=False),
                         dict(ok=False, reason='magpie-audit-unexpected-reparse'))

    def test_reparse_directory_does_not_prove_origin(self):
        root = self.desktop('linked', [BUNDLED], payload=False)
        link = root / 'skills' / NAME
        outside = self.desktop('other', [BUNDLED]) / 'skills' / NAME
        if os.name == 'nt':
            subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', link, outside], check=True, capture_output=True)
        else:
            link.symlink_to(outside, target_is_directory=True)
        self.check('--desktop', root, ok=False)

    def test_magpie_old_backup_directory_blocks_clean_retirement(self):
        clean = self.desktop('other-old', [], payload=False)
        (clean / 'skills' / '.other-skill.magpie-old').mkdir()
        self.check('--desktop', clean)

        for idx, folder in enumerate((f'.{NAME}.magpie-old', f'.{NAME.upper()}.magpie-old')):
            with self.subTest(folder=folder):
                dirty = self.desktop(f'stale-{idx}', [], payload=False)
                (dirty / 'skills' / folder).mkdir()
                (dirty / 'skills' / folder / 'SKILL.md').write_text('stale', encoding='utf-8')
                result = self.check('--desktop', dirty, ok=False)
                self.assertEqual(result['reason'], 'desktop-retired-magpie-old')

    def test_evidence_must_be_unambiguous_and_complete(self):
        root = self.desktop('clean', [], payload=False)
        self.check(ok=False)
        self.check('--desktop', root, '--desktop', root, ok=False)
        self.check('--desktop', root / '..' / 'clean', ok=False)
        self.check('--desktop', root, '--name', '../other', ok=False)
        for data in ('{}', '{"skills":[] ,"skills":[]}', '{"skills":[{}]}', '{"skills":[],"x":NaN}',
                     json.dumps(dict(skills=[dict(name=NAME + ' ')]))):
            with self.subTest(data=data):
                self.library.write_text(data, encoding='utf-8')
                self.check('--desktop', root, ok=False)


if __name__ == '__main__':
    unittest.main()
