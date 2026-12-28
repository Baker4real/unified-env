"""Exercise single-candidate preflight without an installed skills manager."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/daily-update/check-skill-preflight.py'
HEADER = '---\nname: caller\ndescription: 测试单个候选技能。\n---\n'
SOURCE = 'Skill: `caller`\n'

# Only the two external tools are substituted in the test interpreter. There
# is no CLI flag, environment variable or candidate-relative import for this.
FIXTURE_CLI = '''
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location('preflight', sys.argv.pop(1))
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)
tools = Path(sys.argv.pop(1))
cli.STAGED = tools / 'Test-StagedSkillCandidate.py'
cli.CLOSURE = tools / 'skill_resource_closure.py'
raise SystemExit(cli.main())
'''
STAGED_TOOL = r'''
def evaluate_candidate(cand, name, active_root, fix_eol=False):
    assert name == 'caller' and cand.name == 'candidate' and fix_eol is False
    before = (active_root / name / 'SKILL.md').read_bytes()
    after = (cand / 'SKILL.md').read_bytes()
    issues = []
    if (b'\r\n' in before) != (b'\r\n' in after):
        issues.append('EOL drift in SKILL.md: private-fixture')
    return dict(ok=not issues, skill=name, problems=issues)
'''


class SkillPreflightTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='skill-preflight-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.active = self.root / 'skills'
        self.candidate = self.root / 'review' / 'candidate'
        self.tools = self.root / 'trusted tools'
        self.tools.mkdir()
        (self.tools / 'Test-StagedSkillCandidate.py').write_text(STAGED_TOOL, encoding='utf-8')
        # Recorded external API examples, not a second Markdown parser.
        (self.tools / 'skill_resource_closure.py').write_text('''
from types import SimpleNamespace

def is_fence_marker(line):
    return line.startswith('```')

def is_example_line(line):
    return line.startswith('Example:')

def has_placeholder(value):
    return '*' in value or '<' in value

def references_from_line(line, line_no):
    refs = {'`./idea.md`': 'idea.md', '[guide](GUIDE.md)': 'GUIDE.md',
            '`../owner/references/foo.md`': '../owner/references/foo.md',
            '`references/local.md`': 'references/local.md'}
    return [SimpleNamespace(value=refs[line], line=line_no)] if line in refs else []
''', encoding='utf-8')
        for folder in (self.active / 'caller', self.candidate):
            folder.mkdir(parents=True)
            (folder / 'SKILL.md').write_bytes(HEADER.encode())
            (folder / 'SOURCE.md').write_bytes(SOURCE.encode())

    def invoke(self, code, *extra, fixture_tools=True):
        args = ['--candidate', str(self.candidate), '--active-root', str(self.active), *extra]
        command = ['-c', FIXTURE_CLI, str(SCRIPT), str(self.tools)] if fixture_tools else [str(SCRIPT)]
        result = subprocess.run([sys.executable, '-B', '-I', *command, *args],
                                capture_output=True, cwd=self.candidate, timeout=15)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, b'')
        self.assertLessEqual(len(result.stdout), 6000)
        self.assertNotIn(b'private-fixture', result.stdout)
        self.assertNotIn(b'skill-preflight-', result.stdout)
        report = json.loads(result.stdout)
        self.assertIs(report['ok'], code == 0)
        self.assertEqual(report['finding_count'], len(report['findings']) + report['omitted_count'])
        self.assertLessEqual(len(report['findings']), 8)
        for item in report['findings']:
            self.assertTrue(item['fix'])
        return report

    def test_unchanged_historical_transient_sources_still_fail(self):
        for path in ('D:/Codex/tmp', r'd:\CODEX\.codex\tmp', 'D:/Codex/.tmp', self.candidate):
            with self.subTest(path=path):
                raw = f'Retrieval: `{path}/private-fixture`\n---\n{SOURCE}'.encode()
                for folder in (self.active / 'caller', self.candidate):
                    (folder / 'SOURCE.md').write_bytes(raw)
                item = self.invoke(2, fixture_tools=False)['findings'][0]
                self.assertEqual(item['code'], 'temporary-source')
                self.assertIn('SOURCE.md', item['fix'])
                self.assertEqual((self.candidate / 'SOURCE.md').read_bytes(), raw)

    def test_staged_gate_is_required_and_never_fixes_line_endings(self):
        edited = HEADER.replace('\n', '\r\n').encode()
        skill = self.candidate / 'SKILL.md'
        skill.write_bytes(edited)
        self.assertEqual(self.invoke(2)['findings'][0]['code'], 'eol-drift')
        self.assertEqual(skill.read_bytes(), edited)
        skill.write_bytes(HEADER.encode())
        self.assertEqual(self.invoke(0)['findings'], [])
        (self.tools / 'Test-StagedSkillCandidate.py').unlink()
        self.assertEqual(self.invoke(2)['findings'][0]['code'], 'checker-unavailable')

    def body(self, *lines):
        (self.candidate / 'SKILL.md').write_bytes((HEADER + '\n'.join(lines) + '\n').encode())

    def test_project_output_is_distinct_from_a_missing_bundled_resource(self):
        self.body('`./idea.md`', '[guide](GUIDE.md)', '`references/local.md`')
        findings = self.invoke(2)['findings']
        self.assertEqual([item['code'] for item in findings],
                         ['project-root-required', 'missing-resource', 'missing-resource'])
        self.assertIn('<project-root>/idea.md', findings[0]['fix'])
        self.assertEqual([item['line'] for item in findings], [5, 6, 7])
        self.body('`<project-root>/idea.md`', '[guide](GUIDE.md)', '`references/local.md`',
                  '```', '`./idea.md`', '```', 'Example: `./idea.md`')
        (self.candidate / 'GUIDE.md').write_bytes(b'guide')
        (self.candidate / 'references').mkdir()
        (self.candidate / 'references/local.md').write_bytes(b'local')
        self.invoke(0)

    def test_only_the_distributed_owner_can_satisfy_an_absolute_reference(self):
        relative = 'owner/references/foo.md'
        neighbor = self.candidate.parent / relative
        neighbor.parent.mkdir(parents=True)
        neighbor.write_bytes(b'staged only')
        guide = self.active / relative
        guide.parent.mkdir(parents=True)
        (self.active / 'owner/SKILL.md').write_bytes(HEADER.replace('caller', 'owner').encode())
        self.body('`../owner/references/foo.md`', f'[guide]({guide.as_posix()}#start)', f'`{guide}`')
        findings = self.invoke(2)['findings']
        self.assertEqual([item['code'] for item in findings],
                         ['relative-owner-reference', 'owner-not-ready', 'owner-not-ready'])
        self.assertIn('绝对路径', findings[0]['fix'])
        self.assertIn('先', findings[1]['fix'])
        self.assertEqual(findings[1]['reference'], relative)
        guide.write_bytes(b'distributed')
        self.assertEqual(self.invoke(2)['finding_count'], 1)
        self.body(f'[guide]({guide.as_posix()}#start)', f'`{guide}`')
        self.invoke(0)

    def test_bare_references_and_placeholders_have_distinct_meanings(self):
        self.body('./idea.md', '../owner/references/foo.md', '<project-root>/idea.md',
                  f'{self.active.as_posix()}/owner/references/<guide>.md',
                  f'{self.active.as_posix()}/owner/references/*.md')
        self.assertEqual([item['code'] for item in self.invoke(2)['findings']],
                         ['project-root-required', 'relative-owner-reference'])

    def test_only_a_direct_sibling_skill_entry_can_route_through_active(self):
        self.body('[owner](../owner/SKILL.md)', '`../owner/SKILL.md`')
        neighbor = self.candidate.parent / 'owner/SKILL.md'
        neighbor.parent.mkdir()
        neighbor.write_bytes(HEADER.replace('caller', 'owner').encode())
        self.assertEqual(self.invoke(2)['finding_count'], 2)
        owner = self.active / 'owner'
        owner.mkdir()
        (owner / 'SKILL.md').write_bytes(neighbor.read_bytes())
        self.invoke(0)
        (owner / 'references').mkdir()
        (owner / 'references/foo.md').write_bytes(b'present')
        self.body('`../owner/references/foo.md`', '`../../owner/SKILL.md`')
        self.assertEqual([item['code'] for item in self.invoke(2)['findings']],
                         ['relative-owner-reference', 'relative-owner-reference'])

    def test_candidate_and_active_root_cannot_supply_the_checker_or_shadow_imports(self):
        decoys = (self.candidate / 'install_skill_guarded_source_record.py',
                  self.candidate / 'yaml.py', self.candidate / 'Test-StagedSkillCandidate.py',
                  self.candidate / 'scripts/skill_resource_closure.py',
                  self.active / 'skill-install-guard/scripts/skill_resource_closure.py')
        for path in decoys:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("raise SystemExit('private-fixture')", encoding='utf-8')
        self.invoke(0)
        (self.tools / 'skill_resource_closure.py').unlink()
        self.assertEqual(self.invoke(2)['findings'][0]['code'], 'checker-unavailable')

    def test_bounded_report_and_invalid_arguments(self):
        self.body(*(['`./idea.md`'] * 120))
        result = self.invoke(2)
        self.assertEqual(result['finding_count'], 120)
        self.assertEqual(result['omitted_count'], 112)
        result = self.invoke(2, '--candidate', 'private-fixture', fixture_tools=False)
        self.assertEqual(result['findings'][0]['code'], 'invalid-arguments')

    def test_conflicting_source_identity_is_not_a_valid_update(self):
        (self.candidate / 'SOURCE.md').write_bytes(b'Skill: caller\nSkill: private-fixture\n')
        self.assertEqual(self.invoke(2)['findings'][0]['code'], 'invalid-source')

    def test_missing_active_target_reports_missing_update_input(self):
        import shutil
        shutil.rmtree(self.active / 'caller')
        (self.candidate / 'SOURCE.md').unlink()
        item = self.invoke(2, fixture_tools=False)['findings'][0]
        self.assertEqual(item['code'], 'missing-update-input')
        self.assertIn('install-skill-guarded.ps1', item['fix'])


if __name__ == '__main__':
    unittest.main()
