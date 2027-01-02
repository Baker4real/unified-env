"""Exercise the one-skill staging CLI using only disposable local Git repositories."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/daily-update/stage-skill-candidates.py'
_SCRIPT_DIR = str(SCRIPT.parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
_STAGE_SPEC = importlib.util.spec_from_file_location('stage_skill_candidates_for_test', SCRIPT)
_STAGE_MOD = importlib.util.module_from_spec(_STAGE_SPEC)
_STAGE_SPEC.loader.exec_module(_STAGE_MOD)
EVIDENCE_ROOT = Path('D:/agents/run-evidence')
BASE_SKILL = b'# Sample\nupstream: old\none\ntwo\nthree\nfour\nlocal: old\n'
SOURCE = b'\xef\xbb\xbf# Source\r\n\r\nOriginal record.\r\n'


class SkillCandidateStagingTests(unittest.TestCase):
    @classmethod
    def _git_at(cls, repo, *args, input=None):
        return subprocess.run([
            'git', '-C', str(repo), '-c', 'core.longpaths=true', '-c', 'core.autocrlf=false',
            '-c', 'core.hooksPath=NUL', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
            *args,
        ], input=input, check=True, capture_output=True, timeout=30).stdout

    @classmethod
    def _write_at(cls, root, path, raw):
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(raw)

    @classmethod
    def _read_head_oid(cls, repo):
        head_file = repo / '.git' / 'HEAD'
        if head_file.is_file():
            head = head_file.read_text(encoding='ascii').strip()
            if head.startswith('ref: '):
                ref_file = repo / '.git' / head[5:].strip()
                if ref_file.is_file():
                    oid = ref_file.read_text(encoding='ascii').strip()
                    if len(oid) in (40, 64):
                        return oid
            elif len(head) in (40, 64):
                return head
        return cls._git_at(repo, 'rev-parse', 'HEAD').decode('ascii').strip()

    @classmethod
    def _commit_at(cls, repo):
        cls._git_at(repo, 'add', '--all')
        cls._git_at(repo, 'commit', '--quiet', '-m', 'Fixture')
        return cls._read_head_oid(repo)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
        cls._template_temp = tempfile.TemporaryDirectory(dir=EVIDENCE_ROOT, prefix='skill-staging-template-')
        cls._template_root = Path(cls._template_temp.name)
        cls._empty_repo_template = cls._template_root / 'empty-repo'
        cls._empty_repo_template.mkdir()
        cls._git_at(cls._empty_repo_template, 'init', '--quiet')

        cls._simple_repo_template = cls._template_root / 'simple-repo'
        shutil.copytree(cls._empty_repo_template, cls._simple_repo_template)
        cls._write_at(cls._simple_repo_template, 'pack/中文 skill/SKILL.md', BASE_SKILL)
        cls._simple_old = cls._commit_at(cls._simple_repo_template)
        cls._write_at(cls._simple_repo_template, 'pack/中文 skill/SKILL.md', BASE_SKILL.replace(b'upstream: old', b'upstream: new'))
        cls._simple_new = cls._commit_at(cls._simple_repo_template)

        cls._bro_template = None
        cls._vibe_template = None
        cls._mapped_templates = {}

    @classmethod
    def _get_bro_template(cls):
        if cls._bro_template is None:
            repo = cls._template_root / 'bro-repo'
            shutil.copytree(cls._empty_repo_template, repo)
            original = b'---\nname: bro\ndescription: "Explain"\nlicense: MIT\n---\n\nPrevious only.\n'
            incoming = original.replace(b'Explain', b'Explain text').replace(b'Previous only.', b'Also pasted text.')
            cls._write_at(repo, 'SKILL.md', original)
            cls._write_at(repo, 'README.md', b'Old docs')
            cls._write_at(repo, 'install.sh', b'Old installer')
            old = cls._commit_at(repo)
            cls._write_at(repo, 'SKILL.md', incoming)
            cls._write_at(repo, 'README.md', b'New docs')
            cls._write_at(repo, 'install.sh', b'New installer')
            new = cls._commit_at(repo)
            cls._bro_template = (repo, old, new, original, incoming)
        return cls._bro_template

    @classmethod
    def _get_mapped_template(cls, owner, sibling):
        key = (owner, sibling)
        if key not in cls._mapped_templates:
            repo = cls._template_root / f'mapped-{len(cls._mapped_templates)}'
            shutil.copytree(cls._empty_repo_template, repo)
            header = f'---\nname: {sibling}\nlicense: MIT\n---\n\n'.encode()
            cls._write_at(repo, f'skills/{owner}/SKILL.md', b'# Owner\n')
            cls._write_at(repo, f'skills/{sibling}/SKILL.md', header + BASE_SKILL)
            cls._write_at(repo, f'skills/{sibling}/LICENSE', b'unchanged license\n')
            old = cls._commit_at(repo)
            cls._mapped_templates[key] = (repo, old, header)
        return cls._mapped_templates[key]

    @classmethod
    def _get_vibe_template(cls):
        if cls._vibe_template is None:
            repo = cls._template_root / 'vibe-repo'
            shutil.copytree(cls._empty_repo_template, repo)
            upstream = repo / 'plugins/qima/skills/vibe-idea'
            cls._write_at(upstream, 'SKILL.md', BASE_SKILL)
            cls._write_at(upstream, 'references/idea.md', b'Idea checklist\n')
            for slug in ('interaction', 'architecture', 'design', 'prototype', 'implement'):
                name = f'vibe-{slug}'
                source = f'plugins/qima/skills/{name}'
                header = f'---\nname: {name}\ndescription: >-\n  Stage text\n  continues\n---\n\n'.encode()
                cls._write_at(repo / source, 'SKILL.md', header + BASE_SKILL.replace(b'# Sample', b'# ' + name.encode()))
                cls._write_at(repo / source, 'references/nested/note.md', b'Run /vibe-design\n')
            old = cls._commit_at(repo)
            cls._vibe_template = (repo, old)
        return cls._vibe_template

    @classmethod
    def tearDownClass(cls):
        cls._template_temp.cleanup()
        super().tearDownClass()

    def setUp(self):
        EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=EVIDENCE_ROOT, prefix='skill-staging-fixture-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.run = self.root / '20261119-120000'
        self.run.mkdir()
        self.active = self.root / 'active'
        self.active.mkdir()
        self.repo = self.root / 'local upstream'
        self._repo_materialized = False
        self._repo_seq = 0
        self.upstream = self.repo / 'pack' / '中文 skill'
        self.old_path = 'pack/中文 skill'
        self.local = self.active / 'sample'

    def _use_repo_template(self, template_dir):
        if self._repo_materialized or self.repo.exists():
            self._repo_seq += 1
            self.repo = self.root / f'local upstream-{self._repo_seq}'
        shutil.copytree(template_dir, self.repo)
        self._repo_materialized = True

    def _ensure_repo(self):
        if not self._repo_materialized:
            self._use_repo_template(self._empty_repo_template)

    def put(self, root, path, raw):
        root_norm = str(root).removeprefix('\\\\?\\')
        repo_norm = str(self.repo)
        if not self._repo_materialized and (root_norm == repo_norm or root_norm.startswith(repo_norm + os.sep)):
            self._ensure_repo()
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(raw)

    def git(self, *args, input=None):
        self._ensure_repo()
        return subprocess.run([
            'git', '-C', str(self.repo), '-c', 'core.longpaths=true', '-c', 'core.autocrlf=false',
            '-c', 'core.hooksPath=NUL', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
            *args,
        ], input=input, check=True, capture_output=True, timeout=30).stdout

    def commit(self):
        self.git('add', '--all')
        self.git('commit', '--quiet', '-m', 'Fixture')
        return self._read_head_oid(self.repo)

    def config(self, old, new, *, name='sample', mode='update', **fields):
        self._ensure_repo()
        value = dict(run_directory=str(self.run), repository=str(self.repo), active_root=str(self.active),
                     name=name, mode=mode, upstream_path=self.old_path, old_commit=old, new_commit=new)
        value.update(fields)
        path = self.run / f'config-{name}.json'
        path.write_text(json.dumps(value), encoding='utf-8')
        return path

    def invoke_subprocess(self, config, action='stage', *extra):
        return subprocess.run([sys.executable, '-B', str(SCRIPT), action, '--config', str(config), *extra],
                              capture_output=True, timeout=40)

    def invoke(self, config, action='stage', *extra):
        if threading.current_thread() is not threading.main_thread():
            return self.invoke_subprocess(config, action, *extra)
        raw_buf = io.BytesIO()
        err_buf = io.StringIO()
        fake_stdout = types.SimpleNamespace(buffer=raw_buf)
        old_stdout, old_stderr = sys.stdout, sys.stderr
        try:
            sys.stdout = fake_stdout
            sys.stderr = err_buf
            code = _STAGE_MOD.main([action, '--config', str(config), *[str(x) for x in extra]])
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
        return types.SimpleNamespace(returncode=code, stdout=raw_buf.getvalue(), stderr=err_buf.getvalue().encode('utf-8'))

    def simple_update(self):
        self._use_repo_template(self._simple_repo_template)
        self.put(self.local, 'SKILL.md', BASE_SKILL)
        self.put(self.local, 'SOURCE.md', SOURCE)
        return self._simple_old, self._simple_new

    def ready(self, config, status='staged', action='stage'):
        completed = self.invoke(config, action)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        result = json.loads(completed.stdout)
        self.assertTrue(result['ok'])
        self.assertEqual(result['status'], status)
        return result

    def blocked(self, config, status, action='stage'):
        completed = self.invoke(config, action)
        self.assertEqual(completed.returncode, 2, completed.stdout + completed.stderr)
        result = json.loads(completed.stdout)
        self.assertFalse(result['ok'])
        self.assertEqual(result['status'], status)
        return result

    def bind_source(self, owner, repo, old, new, resources):
        url = f'https://github.com/{repo}'
        group = dict(id=repo.replace('/', '-'), type='github', repo=url, ref='main', skills=[owner],
                     last_checked_commit=old, catalog_ref=old, resource_paths=resources)
        if owner == 'bro':
            group['path'] = self.old_path
        self.put(self.active, '.downloaded-skills-source-state.json', json.dumps({'sources': [group]}).encode())
        self.put(self.local, 'SOURCE.md', (
            f'# Source Provenance\n\nSkill: `{owner}`\nSource type: github\nSource repository: `{url}`\n'
            f'Upstream path: `{self.old_path}`\nRef: `main`\nCommit or revision: `{old}`\n').encode())
        self.put(self.repo, '.git/FETCH_HEAD', ''.join(
            f"{oid}\t\t'{oid}' of {url}\n" for oid in (old, new)).encode())

    def bro_update(self):
        repo_tpl, old, new, original, incoming = self._get_bro_template()
        self._use_repo_template(repo_tpl)
        self.local = self.active / 'bro'
        self.old_path = 'SKILL.md'
        self.original = original
        self.incoming = incoming
        self.put(self.local, 'SKILL.md', self.original.replace(b'Explain', '重述'.encode()).replace(b'\n', b'\r\n'))
        self.bind_source('bro', 'luchasarie/bro-skill', old, new, ['SKILL.md'])
        return old, new

    def test_bro_updates_pinned_blob_preserving_chinese_menu_and_active_eol(self):
        old, new = self.bro_update()
        cfg = self.config(old, new, name='bro')
        result = self.ready(cfg)
        self.assertEqual(result['changed_paths'], ['SKILL.md'])
        candidate = Path(result['candidate_path'])
        self.assertEqual({p.name for p in candidate.iterdir()}, {'SKILL.md', 'SOURCE.md'})
        self.assertEqual((candidate / 'SOURCE.md').read_bytes(), (self.local / 'SOURCE.md').read_bytes())
        expected = self.incoming.replace(b'Explain text', '重述'.encode()).replace(b'\n', b'\r\n')
        self.assertEqual((candidate / 'SKILL.md').read_bytes(), expected)
        binding = json.loads(Path(result['receipt_path']).read_bytes())['binding']
        for key, oid in (('old_blob', old), ('new_blob', new)):
            self.assertEqual(binding[key], self.git('rev-parse', oid + ':SKILL.md').decode().strip())
        self.ready(cfg, 'reused')
        self.ready(cfg, 'verified', 'verify')
        review = self.run / 'review/bro'
        self.put(review, 'SOURCE.md', (self.local / 'SOURCE.md').read_bytes())
        self.put(review, 'SKILL.md', expected.replace('重述'.encode(), '重述文字'.encode()))
        verified = self.invoke(cfg, 'verify', '--reviewed-candidate', str(review))
        self.assertEqual(verified.returncode, 0, verified.stdout)
        self.assertEqual(json.loads(verified.stdout)['status'], 'reviewed')
        self.put(review, 'SKILL.md', expected.replace(b'Also pasted text.', b'Local replacement.'))
        bad = self.invoke(cfg, 'verify', '--reviewed-candidate', str(review))
        self.assertEqual(json.loads(bad.stdout)['status'], 'single-file-review-drift')
        self.put(self.repo, '.git/FETCH_HEAD', b'')
        self.blocked(cfg, 'invalid-source-fetch', 'verify')

    def test_bro_file_mode_rejects_other_identity_path_install_and_provenance(self):
        old, new = self.bro_update()
        self.blocked(self.config(None, new, name='bro', mode='install'), 'invalid-single-file-update')
        self.blocked(self.config(old, new, name='other'), 'invalid-single-file-update')
        self.blocked(self.config(old, new, name='bro', upstream_path='README.md'), 'upstream-path-is-not-tree')
        cfg = self.config(old, new, name='bro')
        source = self.local / 'SOURCE.md'
        record = source.read_bytes()
        for changed in (record.replace(b'luchasarie/', b'not-the-owner/'),
                        record.replace(b'SKILL.md', b'README.md'), record.replace(old.encode(), new.encode()),
                        record + b'Skill: `other`\n'):
            source.write_bytes(changed)
            self.blocked(cfg, 'invalid-source-binding')
        source.write_bytes(record)
        self.bind_source('bro', 'luchasarie/bro-skill', old, new, ['SKILL.md', 'references'])
        self.blocked(cfg, 'single-file-scope-changed')
        self.bind_source('bro', 'luchasarie/bro-skill', old, new, ['SKILL.md'])
        ledger = self.active / '.downloaded-skills-source-state.json'
        ledger.write_bytes(ledger.read_bytes().replace(b'luchasarie/', b'other/'))
        self.blocked(cfg, 'invalid-source-binding')
        self.assertFalse((self.run / 'skills/staging/bro/receipt.json').exists())

    def test_bro_rejects_new_resources_changed_local_body_and_non_regular_blob(self):
        old, new = self.bro_update()
        local = (self.local / 'SKILL.md').read_bytes()
        self.put(self.local, 'SKILL.md', local + b'local overlay\r\n')
        self.blocked(self.config(old, new, name='bro'), 'single-file-overlay-conflict')
        self.put(self.local, 'SKILL.md', local)
        for data in (self.incoming.replace(b'name: bro', b'name: other'),
                     self.incoming + b'[Use this](README.md)\n', self.incoming + b'See `references/extra.md`\n',
                     self.incoming + b'Read `guide.md` before rewriting.\n'):
            self.put(self.repo, 'SKILL.md', data)
            changed = self.commit()
            self.bind_source('bro', 'luchasarie/bro-skill', old, changed, ['SKILL.md'])
            self.blocked(self.config(old, changed, name='bro'), 'invalid-single-file-skill')
        self.put(self.repo, 'SKILL.md', self.incoming)
        self.put(self.repo, 'references/extra.md', b'required guide')
        changed = self.commit()
        self.bind_source('bro', 'luchasarie/bro-skill', old, changed, ['SKILL.md'])
        self.blocked(self.config(old, changed, name='bro'), 'single-file-scope-changed')
        link = self.git('hash-object', '-w', '--stdin', input=b'README.md').decode().strip()
        self.git('update-index', '--add', '--cacheinfo', f'120000,{link},SKILL.md')
        self.git('commit', '--quiet', '-m', 'Link')
        linked = self.git('rev-parse', 'HEAD').decode().strip()
        self.bind_source('bro', 'luchasarie/bro-skill', old, linked, ['SKILL.md'])
        self.blocked(self.config(old, linked, name='bro'), 'unsupported-git-tree-entry')
        self.assertFalse((self.run / 'skills/staging/bro/receipt.json').exists())

    def test_bad_run_name_is_distinct_from_bad_git_metadata(self):
        old, new = self.simple_update()
        self.run = self.root / 'v2'
        self.run.mkdir()
        cfg = self.config(old, new)
        for action in ('stage', 'verify'):
            result = self.blocked(cfg, 'invalid-run-directory', action)
            self.assertNotIn(str(self.root), json.dumps(result))
        self.assertFalse((self.run / 'skills').exists())
        self.run = self.root / '20261119-120000-v2'
        self.run.mkdir()
        self.ready(self.config(old, new))

    def mapped_owner(self, owner='gsap-core', sibling='gsap-react', target='references/react.md'):
        repo_tpl, old, header = self._get_mapped_template(owner, sibling)
        self._use_repo_template(repo_tpl)
        self.local = self.active / owner
        self.old_path = f'skills/{owner}'
        self.upstream = self.repo / self.old_path
        self.sibling = self.repo / 'skills' / sibling
        self.target = target
        self.mapping = dict(schema_version=1, owner=owner, entries=[
            dict(name=sibling, upstream_path=f'skills/{sibling}', target=target)])
        self.header = header
        self.put(self.local, 'SKILL.md', b'# Owner\n')
        self.put(self.local, 'SOURCE.md', SOURCE)
        self.put(self.local, 'reference-map.json', json.dumps(self.mapping).encode())
        self.put(self.local, target, BASE_SKILL.replace(b'local: old', b'[Local link](../SKILL.md)'))
        return old

    def test_pstack_principle_only_layout_remains_usable_before_migration(self):
        old = self.mapped_owner('poteto-mode', 'principle-example', 'references/principles/example.md')
        self.put(self.local, 'playbooks/feature.md', b'Run /architect then /benchmark-checklist.\n')
        self.put(self.sibling, 'SKILL.md', self.header + BASE_SKILL.replace(b'# Sample', b'# Revised'))
        staged = self.ready(self.config(old, self.commit(), name='poteto-mode'))
        self.assertEqual(staged['changed_paths'], ['references/principles/example.md'])

    def test_pstack_mixed_layout_and_history_accept_normal_prose(self):
        self.mapped_owner('poteto-mode', 'principle-example', 'references/principles/example.md')
        for sibling, target in (('architect', 'references/design-shapes.md'),
                                ('benchmark-checklist', 'references/performance-evidence.md')):
            source = 'skills/' + sibling
            self.mapping['entries'].append(dict(name=sibling, upstream_path=source, target=target))
            self.put(self.repo / source, 'SKILL.md', f'---\nname: {sibling}\n---\n\n'.encode() + BASE_SKILL)
            self.put(self.local, target, BASE_SKILL)
        self.put(self.local, 'reference-map.json', json.dumps(self.mapping).encode())
        self.put(self.local, 'playbooks/example.md', b'## Why\nAsk the architect why. See /architect-review and /why-not.\n')
        old = self.commit()
        for sibling, title in (('architect', 'Architect'), ('benchmark-checklist', 'Benchmark checklist')):
            self.put(self.repo / 'skills' / sibling, 'SKILL.md', f'---\nname: {sibling}\n---\n\n# {title}\n'.encode())
        cfg = self.config(old, self.commit(), name='poteto-mode')
        self.assertEqual(self.ready(cfg)['changed_paths'], ['references/design-shapes.md', 'references/performance-evidence.md'])
        self.ready(cfg, 'verified', 'verify')

        old = self.mapped_owner('how', 'why', 'references/history.md')
        self.put(self.local, 'playbooks/example.md', b'## Why\nExample: tell me why this works. See /how and /why-not.\n'
                                                    b'How/why, [why](../playbooks/why.md), https://example.org/why.\n')
        self.put(self.sibling, 'SKILL.md', self.header + BASE_SKILL.replace(b'# Sample', b'# Why'))
        cfg = self.config(old, self.commit(), name='how')
        staged = self.ready(cfg)
        self.assertEqual(staged['changed_paths'], ['references/history.md'])
        self.assertTrue((Path(staged['candidate_path']) / self.target).read_bytes().startswith(b'# Why\n'))
        self.ready(cfg, 'reused')

    def test_pstack_history_does_not_mistake_questions_or_file_names_for_invocations(self):
        old = self.mapped_owner('how', 'why', 'references/history.md')
        self.put(self.local, 'playbooks/why.md', b'## Why skill names matter\nUse why to ask about intent.\n'
                 b'Tell the architect why. Why did the call fail? Example: `why` is a question.\n'
                 b'Run /how; read /why.md, docs/architect.md or ../why-not/SKILL.md.\n')
        self.ready(self.config(old, old, name='how'))

    def test_pstack_review_stops_stale_routes_across_the_two_owners(self):
        old = self.mapped_owner('how', 'why', 'references/history.md')
        cfg = self.config(old, old, name='how')
        candidate = Path(self.ready(cfg)['candidate_path'])
        review = self.run / 'review/how'
        for path in ('SKILL.md', 'SOURCE.md', 'reference-map.json', self.target):
            self.put(review, path, (candidate / path).read_bytes())
        for route in (b'Run /why.', b'`/architect`', b'Run the **architect** skill.', b'The **why** skill.',
                      b'Invoke `why`', b'Call architect.', b'2. `architect` for the shape.', b'Use /benchmark-checklist.',
                      b'[History](../why/SKILL.md)', b'..\\architect\\SKILL.md', b'Skill(name="why")'):
            with self.subTest(route=route):
                self.put(review, 'playbooks/example.md', route)
                result = self.invoke(cfg, 'verify', '--reviewed-candidate', str(review))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)['status'], 'reference-route-review-required')

    def test_pstack_extra_sources_cannot_swap_owners_or_paths(self):
        old = self.mapped_owner('how', 'why', 'references/history.md')
        cfg = self.config(old, old, name='how')
        for name, target in (('architect', 'references/design-shapes.md'), ('why', 'references/other.md'),
                             ('why-more', 'references/history.md')):
            entry = dict(name=name, upstream_path='skills/' + name, target=target)
            self.put(self.local, 'reference-map.json', json.dumps(self.mapping | dict(entries=[entry])).encode())
            self.blocked(cfg, 'invalid-reference-map')

    def test_only_sibling_changes_update_reference_and_preserve_local_link(self):
        old = self.mapped_owner()
        self.put(self.sibling, 'SKILL.md', self.header + BASE_SKILL.replace(b'upstream: old', b'upstream: new'))
        cfg = self.config(old, self.commit(), name='gsap-core')
        staged = self.ready(cfg)
        self.assertEqual(staged['changed_paths'], ['references/react.md'])
        self.assertEqual((Path(staged['candidate_path']) / self.target).read_bytes(),
                         b'# Sample\nupstream: new\none\ntwo\nthree\nfour\n[Local link](../SKILL.md)\n')
        self.assertIn(b'upstream: old', (self.local / self.target).read_bytes())
        self.ready(cfg, 'reused')
        self.ready(cfg, 'verified', 'verify')

    def test_emil_example_footer_is_bound_to_the_fetched_reference_body(self):
        for owner, name, target in (
                ('animate', 'animation-vocabulary', 'references/vocabulary.md'),
                ('improve-animations', 'find-animation-opportunities', 'references/opportunities/guide.md')):
            with self.subTest(owner=owner):
                old = self.mapped_owner(owner, name, target)
                self.put(self.local, target, BASE_SKILL.replace(b'# Sample', b'# Local'))
                footer = (f'\n---\n\nBefore/after examples and docs for this skill: '
                          f'https://aiforui.dev/skills/{name}\n').encode()
                self.put(self.sibling, 'SKILL.md', self.header + BASE_SKILL + footer)
                new = self.commit()
                self.bind_source(owner, 'emilkowalski/skills', old, new, [f'skills/{name}'])
                cfg = self.config(old, new, name=owner)
                staged = self.ready(cfg)
                candidate = Path(staged['candidate_path'])
                self.assertEqual((candidate / target).read_bytes(), (self.local / target).read_bytes() + footer)
                self.ready(cfg, 'verified', 'verify')
                review = self.run / 'review' / owner
                for file in ('SKILL.md', 'SOURCE.md', 'reference-map.json', target):
                    self.put(review, file, (candidate / file).read_bytes())
                result = self.invoke(cfg, 'verify', '--reviewed-candidate', str(review))
                self.assertEqual(result.returncode, 0, result.stdout)
                if owner == 'animate':
                    self.put(review, target, b'Unrelated replacement.\n' + footer)
                    result = self.invoke(cfg, 'verify', '--reviewed-candidate', str(review))
                    self.assertEqual(json.loads(result.stdout)['status'], 'reference-route-review-required')

    def test_emil_suffix_never_allows_other_routes_urls_files_or_unbound_text(self):
        name = 'animation-vocabulary'
        target = 'references/vocabulary.md'
        old = self.mapped_owner('animate', name, target)
        footer = b'\n---\n\nBefore/after examples and docs for this skill: https://aiforui.dev/skills/animation-vocabulary\n'
        self.put(self.local, target, BASE_SKILL + footer)
        self.blocked(self.config(old, old, name='animate'), 'reference-route-review-required')
        self.put(self.local, target, BASE_SKILL)
        self.put(self.sibling, 'SKILL.md', self.header + BASE_SKILL + footer)
        new = self.commit()
        cfg = self.config(old, new, name='animate')
        self.bind_source('animate', 'other/skills', old, new, ['skills/' + name])
        self.blocked(cfg, 'invalid-source-binding')
        self.bind_source('animate', 'emilkowalski/skills', old, new, ['skills/' + name])
        self.put(self.local, 'other.md', BASE_SKILL + footer)
        self.assertEqual(self.blocked(cfg, 'reference-route-review-required')['path'], 'other.md')
        self.put(self.local, 'other.md', BASE_SKILL)
        candidate = Path(self.ready(cfg)['candidate_path'])
        review = self.run / 'review/animate'
        for path in ('SOURCE.md', 'SKILL.md', 'reference-map.json'):
            self.put(review, path, (candidate / path).read_bytes())
        for bad in (footer.replace(b'aiforui.dev', b'aiforui.dev.invalid'), footer + b'Other text', footer * 2,
                    b'Run /animation-vocabulary.\n' + footer,
                    b'[Docs](https://aiforui.dev/skills/animation-vocabulary)\n',
                    b'Use `animation-vocabulary` now.\n', footer.replace(b'https:', b'http:')):
            with self.subTest(text=bad):
                self.put(review, target, BASE_SKILL + bad)
                result = self.invoke(cfg, 'verify', '--reviewed-candidate', str(review))
                self.assertEqual(result.returncode, 2)
                self.assertEqual(json.loads(result.stdout)['status'], 'reference-route-review-required')

    def test_exact_guide_mappings_merge_sibling_bodies_and_keep_local_resources(self):
        for owner, name, target in (
                ('improve-animations', 'find-animation-opportunities', 'references/opportunities/guide.md'),
                ('transitions-dev', 'transitions-polish', 'references/polish/guide.md')):
            with self.subTest(owner=owner):
                self.mapped_owner(owner, name, target)
                local_folder = Path('.') if owner == 'improve-animations' else Path('references/polish')
                resources = ({'CHOREOGRAPH.md': b'Upstream shared note\n', 'CHOREOGRAPH-RECIPES.md': b'Recipes\n'}
                             if owner == 'improve-animations' else
                             {'_root.css': b':root {}\n', 'LICENSE.txt': b'License terms\n',
                              '_refine-rules.md': b'Polish rules (transitions-polish) apply to tokens.\n'})
                for path, content in resources.items():
                    self.put(self.sibling, path, content)
                    self.put(self.local, local_folder / path, content)
                old = self.commit()
                self.put(self.sibling, 'SKILL.md', self.header + BASE_SKILL.replace(b'# Sample', b'# Updated'))
                cfg = self.config(old, self.commit(), name=owner)
                staged = self.ready(cfg)
                self.assertEqual(staged['changed_paths'], [target])
                candidate = Path(staged['candidate_path'])
                self.assertEqual((candidate / target).read_bytes(),
                                 b'# Updated\nupstream: old\none\ntwo\nthree\nfour\n[Local link](../SKILL.md)\n')
                for path, content in resources.items():
                    self.assertEqual((candidate / local_folder / path).read_bytes(), content)
                self.ready(cfg, 'verified', 'verify')

    def test_exact_guide_rejects_unmapped_names_resource_changes_and_incomplete_review(self):
        self.mapped_owner('transitions-dev', 'transitions-polish', 'references/polish/guide.md')
        self.put(self.sibling, '_root.css', b'original')
        self.put(self.local, 'references/polish/_root.css', b'local')
        old = self.commit()
        self.put(self.sibling, '_root.css', b'new')
        changed = self.config(old, self.commit(), name='transitions-dev')
        error = self.blocked(changed, 'reference-resources-changed')
        self.assertEqual(error['path'], 'skills/transitions-polish/_root.css')
        self.assertEqual((self.local / 'references/polish/_root.css').read_bytes(), b'local')

        cfg = self.config(old, old, name='transitions-dev')
        for sibling in ('transitions-polish-extra', 'find-animation-opportunities'):
            entry = dict(name=sibling, target=self.target, upstream_path=f'skills/{sibling}')
            self.put(self.local, 'reference-map.json', json.dumps(self.mapping | dict(entries=[entry])).encode())
            self.blocked(cfg, 'invalid-reference-map')
        self.put(self.local, 'reference-map.json', json.dumps(self.mapping).encode())
        staged = self.ready(cfg)
        review = self.run / 'review/transitions-dev'
        for path in ('SKILL.md', 'SOURCE.md', 'reference-map.json', self.target):
            self.put(review, path, (Path(staged['candidate_path']) / path).read_bytes())
        result = self.invoke(cfg, 'verify', '--reviewed-candidate', str(review))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'reference-resource-drift')

    def test_polish_label_does_not_suppress_an_actual_legacy_invocation(self):
        old = self.mapped_owner('transitions-dev', 'transitions-polish', 'references/polish/guide.md')
        path = 'references/polish/_refine-rules.md'
        self.put(self.local, path, b'Polish rules (transitions-polish)\nRun /transitions-polish.\n')
        err = self.blocked(self.config(old, old, name='transitions-dev'), 'reference-route-review-required')
        self.assertEqual(err['path'], path)

    def test_exact_reference_names_replay_headed_and_plain_bodies(self):
        for owner, sibling, target in (
                ('animate', 'animation-vocabulary', 'references/vocabulary.md'),
                ('sharpen', 'reframe', 'references/terminology.md'),
                ('create-verification-skill', 'maintain-verification-skill', 'references/maintenance.md')):
            with self.subTest(owner=owner):
                self.mapped_owner(owner, sibling, target)
                header = f'---\nname: {sibling}\ndescription: "Local"\n'.encode()
                if owner != 'animate':
                    header += b'disable-model-invocation: true\n'
                header += b'---\n\n'
                body = BASE_SKILL.removeprefix(b'# Sample\n') if owner == 'sharpen' else BASE_SKILL
                self.put(self.sibling, 'SKILL.md', header + body)
                self.put(self.local, target, body.replace(b'local: old', b'local: link'))
                old = self.commit()
                self.put(self.sibling, 'SKILL.md', header + body.replace(b'upstream: old', b'upstream: new'))
                cfg = self.config(old, self.commit(), name=owner)
                staged = self.ready(cfg)
                result = (Path(staged['candidate_path']) / target).read_bytes()
                self.assertTrue(result.startswith(b'upstream: new' if owner == 'sharpen' else b'# Sample\nupstream: new'))
                self.assertTrue(result.endswith(b'local: link\n'))
                self.ready(cfg, 'verified', 'verify')

    def vibe_owner(self):
        repo_tpl, old = self._get_vibe_template()
        self._use_repo_template(repo_tpl)
        self.local = self.active / 'vibe-idea'
        self.old_path = 'plugins/qima/skills/vibe-idea'
        self.upstream = self.repo / self.old_path
        self.put(self.local, 'SKILL.md', b'---\nname: vibe-idea\ndisable-model-invocation: true\n---\nRouter\n' + BASE_SKILL)
        self.put(self.local, 'SOURCE.md', SOURCE)
        self.put(self.local, 'references/idea.md', b'Idea checklist\n')
        self.mapping = dict(schema_version=1, owner='vibe-idea', entries=[])
        for slug in ('interaction', 'architecture', 'design', 'prototype', 'implement'):
            name = f'vibe-{slug}'
            source = f'plugins/qima/skills/{name}'
            stage = f'stages/{slug}'
            target = f'{stage}/guide.md'
            self.mapping['entries'].append(dict(name=name, upstream_path=source, target=target))
            self.put(self.local, target, BASE_SKILL.replace(b'# Sample', b'# Local heading'))
            self.put(self.local / stage, 'references/nested/note.md', b'See [Design](../../../design/guide.md)\n')
        self.put(self.local, 'reference-map.json', json.dumps(self.mapping).encode())
        return old

    def test_vibe_preserves_router_and_reference_links_when_one_stage_changes(self):
        old = self.vibe_owner()
        prototype = self.upstream.parent / 'vibe-prototype'
        self.put(prototype, 'SKILL.md', (prototype / 'SKILL.md').read_bytes().replace(b'local: old', b'new step'))
        cfg = self.config(old, self.commit(), name='vibe-idea')
        result = self.ready(cfg)
        self.assertEqual(result['changed_paths'], ['stages/prototype/guide.md'])
        candidate = Path(result['candidate_path'])
        self.assertEqual((candidate / 'stages/prototype/guide.md').read_bytes(),
                         b'# Local heading\nupstream: old\none\ntwo\nthree\nfour\nnew step\n')
        self.assertEqual((candidate / 'SKILL.md').read_bytes(), (self.local / 'SKILL.md').read_bytes())
        self.assertEqual((candidate / 'references/idea.md').read_bytes(), b'Idea checklist\n')
        self.assertEqual((candidate / 'stages/design/references/nested/note.md').read_bytes(),
                         b'See [Design](../../../design/guide.md)\n')
        self.ready(cfg, 'reused')
        self.ready(cfg, 'verified', 'verify')

    def test_vibe_stages_cannot_silently_fall_back_when_map_is_lost(self):
        old = self.vibe_owner()
        (self.local / 'reference-map.json').unlink()
        cfg = self.config(old, old, name='vibe-idea')
        self.blocked(cfg, 'missing-reference-map')
        self.assertFalse((self.run / 'skills').exists())

    def test_vibe_requires_exact_plugin_tree_and_all_stage_entries(self):
        old = self.vibe_owner()
        self.put(self.repo, 'skills/vibe-idea/SKILL.md', b'# Wrong short path\n')
        new = self.commit()
        self.blocked(self.config(old=new, new=new, name='vibe-idea', upstream_path='skills/vibe-idea'),
                     'invalid-reference-map')
        cfg = self.config(old, new, name='vibe-idea')
        first, *rest = self.mapping['entries']
        for entries in (rest, [first, first, *rest], [dict(first, upstream_path='skills/vibe-interaction'), *rest],
                        [dict(first, target='stages/design/guide.md'), *rest],
                        [dict(first, name='vibe-unknown'), *rest]):
            self.put(self.local, 'reference-map.json', json.dumps(self.mapping | dict(entries=entries)).encode())
            self.blocked(cfg, 'invalid-reference-map')
        self.put(self.local, 'reference-map.json', json.dumps(self.mapping).encode())
        self.put(self.upstream, 'references/next.md', b'Run /vibe-interaction.\n')
        self.blocked(self.config(old, self.commit(), name='vibe-idea'), 'reference-route-review-required')
        self.assertFalse((self.run / 'skills/staging/vibe-idea/receipt.json').exists())

    def test_vibe_resource_changes_and_missing_local_overlays_block(self):
        old = self.vibe_owner()
        filename = 'plugins/qima/skills/vibe-design/references/extra.md'
        self.put(self.repo, filename, b'new file')
        error = self.blocked(self.config(old, self.commit(), name='vibe-idea'), 'reference-resources-changed')
        self.assertEqual(error['path'], filename)
        cfg = self.config(old, old, name='vibe-idea')
        missing = 'stages/prototype/references/nested/note.md'
        (self.local / missing).unlink()
        error = self.blocked(cfg, 'missing-reference-resource')
        self.assertEqual(error['path'], missing)
        self.put(self.local, missing, b'Local link overlay\n')
        staged = self.ready(cfg)
        self.assertEqual(staged['changed_path_count'], 0)
        candidate = Path(staged['candidate_path'])
        review = self.run / 'review/vibe-idea'
        for item in candidate.rglob('*'):
            if item.is_file() and item.relative_to(candidate).as_posix() != missing:
                self.put(review, item.relative_to(candidate), item.read_bytes())
        result = self.invoke(cfg, 'verify', '--reviewed-candidate', str(review))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'reference-resource-drift')

    def test_mapped_reference_rejects_stale_route_but_not_history_or_new_names(self):
        old = self.mapped_owner()
        self.put(self.local, 'SOURCE.md', SOURCE + b'Previous source: skills/gsap-react\n')
        self.put(self.sibling, 'SKILL.md', self.header + BASE_SKILL.replace(b'one\n', b'use **gsap-react**\n'))
        bad = self.config(old, self.commit(), name='gsap-core')
        error = self.blocked(bad, 'reference-route-review-required')
        self.assertEqual(error['path'], self.target)
        self.put(self.sibling, 'SKILL.md', self.header.replace(b'MIT', b'ISC') + BASE_SKILL)
        self.put(self.repo, 'skills/gsap-react-extra/SKILL.md', b'# New independent skill\n')
        self.put(self.upstream, 'SKILL.md', b'# Owner\nSee gsap-react-extra.\n')
        new = self.commit()
        staged = self.ready(self.config(old, new, name='gsap-core'))
        self.assertEqual(staged['changed_paths'], ['SKILL.md'])
        extra = self.config(None, new, mode='install', name='gsap-react-extra', upstream_path='skills/gsap-react-extra')
        self.ready(extra)

    def test_mapped_reference_review_and_reuse_require_projection_and_complete_targets(self):
        old = self.mapped_owner('poteto-mode', 'principle-test', 'references/principles/test.md')
        self.put(self.sibling, 'SKILL.md', self.header + BASE_SKILL.replace(b'# Sample', b'# New title'))
        cfg = self.config(old, self.commit(), name='poteto-mode')
        staged = self.ready(cfg)
        candidate = Path(staged['candidate_path'])
        self.assertTrue((candidate / self.target).read_bytes().startswith(b'# New title\n'))
        review = self.run / 'review/poteto-mode'
        for path in ('SKILL.md', 'SOURCE.md', 'reference-map.json'):
            self.put(review, path, (candidate / path).read_bytes())

        def verify_review(status):
            result = self.invoke(cfg, 'verify', '--reviewed-candidate', str(review))
            self.assertEqual(result.returncode, 0 if status == 'reviewed' else 2, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout)['status'], status)

        verify_review('missing-reference-target')
        self.put(review, self.target, (candidate / self.target).read_bytes())
        self.put(review, 'playbooks/call.md', b'Run /principle-test.\n')
        verify_review('reference-route-review-required')
        self.put(review, 'playbooks/call.md', b'Read [Test](../references/principles/test.md).\n')
        verify_review('reviewed')
        self.put(review, 'reference-map.json', b'{}')
        verify_review('reference-map-drift')
        receipt = Path(staged['receipt_path'])
        record = json.loads(receipt.read_bytes())
        del record['binding']['reference_projection_sha256']
        receipt.write_text(json.dumps(record), encoding='utf-8')
        self.blocked(cfg, 'receipt-input-drift', 'verify')
        self.blocked(cfg, 'receipt-input-drift')

    def test_mapped_reference_conflict_missing_rename_and_resource_changes_block(self):
        old = self.mapped_owner()
        self.put(self.sibling, 'SKILL.md', self.header + BASE_SKILL.replace(b'local: old', b'local: changed'))
        cfg = self.config(old, self.commit(), name='gsap-core')
        self.assertEqual(self.blocked(cfg, 'text-merge-conflict')['path'], self.target)
        for content, status in ((BASE_SKILL, 'invalid-reference-source'),
                                (self.header.replace(b'gsap-react', b'gsap-other') + BASE_SKILL,
                                 'invalid-reference-identity')):
            self.put(self.sibling, 'SKILL.md', content)
            self.blocked(self.config(old, self.commit(), name='gsap-core'), status)
        self.put(self.sibling, 'SKILL.md', self.header + BASE_SKILL)
        self.put(self.sibling, 'assets/new.txt', b'new resource')
        self.blocked(self.config(old, self.commit(), name='gsap-core'), 'reference-resources-changed')
        self.sibling.rename(self.repo / 'skills/gsap-renamed')
        self.blocked(self.config(old, self.commit(), name='gsap-core'), 'missing-reference-source')
        self.assertFalse((self.run / 'skills/staging/gsap-core/receipt.json').exists())

    def test_mapped_reference_requires_precise_local_map_and_existing_target(self):
        old = self.mapped_owner()
        cfg = self.config(old, old, name='gsap-core')
        entry = self.mapping['entries'][0]
        for override in (dict(schema_version=True), dict(extra=True), dict(owner='poteto-mode'),
                         dict(entries=[]), dict(entries=[entry, entry]),
                         dict(entries=[dict(entry, upstream_path='skills/gsap-other')]),
                         dict(entries=[dict(entry, target='references/../SKILL.md')]),
                         dict(entries=[dict(entry, name='gsap-core')])):
            with self.subTest(override=override):
                self.put(self.local, 'reference-map.json', json.dumps(self.mapping | override).encode())
                self.blocked(cfg, 'invalid-reference-map')
        self.put(self.local, 'reference-map.json', json.dumps(self.mapping).encode())
        self.put(self.local, self.target, b'\xef\xbb\xbf')
        self.blocked(cfg, 'missing-reference-target')
        self.put(self.local, self.target, b'')
        self.blocked(cfg, 'missing-reference-target')
        (self.local / self.target).unlink()
        self.blocked(cfg, 'missing-reference-target')
        self.assertFalse((self.run / 'skills').exists())

    def test_reference_resource_mode_change_is_not_zero_payload(self):
        old = self.mapped_owner()
        self.git('update-index', '--chmod=+x', 'skills/gsap-react/LICENSE')
        tree = self.git('write-tree').decode().strip()
        new = self.git('commit-tree', tree, '-m', 'Mode-only change').decode().strip()
        self.blocked(self.config(old, new, name='gsap-core'), 'reference-resources-changed')

    def test_update_merges_the_literal_subtree_and_preserves_active_overlay_bytes(self):
        self.put(self.upstream, 'SKILL.md', BASE_SKILL)
        self.put(self.upstream, 'resources/retired.txt', b'retired\n')
        self.put(self.repo, '.gitattributes', b'*.bin export-ignore\n')
        self.put(self.repo, 'unrelated.md', b'outside skill subtree')
        old = self.commit()
        self.put(self.upstream, 'SKILL.md', BASE_SKILL.replace(b'upstream: old', b'upstream: new'))
        (self.upstream / 'resources/retired.txt').unlink()
        self.put(self.upstream, 'resources/- 参考 notes.bin', b'\xff\x00\r\n\x01')
        self.put(self.upstream, 'SOURCE.md', b'The upstream provenance must not replace the local record.\n')
        new = self.commit()
        self.put(self.local, 'SKILL.md', BASE_SKILL.replace(b'local: old', b'local: kept'))
        self.put(self.local, 'resources/retired.txt', b'retired\n')
        self.put(self.local, 'resources/local notes.md', b'Local only.\r\nNo final newline')
        self.put(self.local, 'SOURCE.md', SOURCE)
        self.put(self.active, 'neighbor/SKILL.md', b'unrelated active')

        completed = self.invoke(self.config(old, new))
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result['status'], 'staged')
        self.assertTrue(result['ok'])
        candidate, receipt = Path(result['candidate_path']), Path(result['receipt_path'])
        self.assertEqual(receipt, self.run / 'skills/staging/sample/receipt.json')
        self.assertTrue(candidate.is_relative_to(self.run))
        self.assertEqual({p.relative_to(candidate).as_posix(): p.read_bytes()
                          for p in candidate.rglob('*') if p.is_file()}, {
            'SKILL.md': b'# Sample\nupstream: new\none\ntwo\nthree\nfour\nlocal: kept\n',
            'SOURCE.md': SOURCE,
            'resources/- 参考 notes.bin': b'\xff\x00\r\n\x01',
            'resources/local notes.md': b'Local only.\r\nNo final newline',
        })
        self.assertEqual((self.local / 'SKILL.md').read_bytes(), BASE_SKILL.replace(b'local: old', b'local: kept'))
        self.assertEqual((self.local / 'SOURCE.md').read_bytes(), SOURCE)
        self.assertEqual((self.active / 'neighbor/SKILL.md').read_bytes(), b'unrelated active')
        self.assertTrue(receipt.is_file())

    def test_one_success_survives_next_candidates_conflict_and_partial_attempt(self):
        old, new = self.simple_update()
        first_config = self.config(old, new)
        first = self.ready(first_config)
        first_receipt = Path(first['receipt_path'])
        original_bytes = first_receipt.read_bytes()

        other = self.active / 'second'
        self.put(other, 'SKILL.md', BASE_SKILL.replace(b'upstream: old', b'upstream: incompatible'))
        self.put(other, 'SOURCE.md', SOURCE)
        second_config = self.config(old, new, name='second')
        abandoned = self.run / 'skills/staging/second/attempt-01/candidate'
        self.put(abandoned, 'sentinel', b'untrusted interrupted attempt')
        second_receipt = self.run / 'skills/staging/second/receipt.json'

        failure = self.blocked(second_config, 'text-merge-conflict')
        self.assertEqual(failure['path'], 'SKILL.md')
        self.assertFalse(second_receipt.exists())
        self.assertEqual(first_receipt.read_bytes(), original_bytes)
        self.assertEqual(self.ready(first_config, status='reused')['candidate_path'], first['candidate_path'])

        self.put(other, 'SKILL.md', BASE_SKILL)
        second = self.ready(second_config)
        self.assertEqual(Path(second['receipt_path']), second_receipt)
        self.assertNotEqual(Path(second['candidate_path']), abandoned)
        self.assertEqual((abandoned / 'sentinel').read_bytes(), b'untrusted interrupted attempt')
        self.assertEqual(first_receipt.read_bytes(), original_bytes)

    def test_zero_payload_update_preserves_active_mixed_crlf_but_rejects_new_drift(self):
        self.put(self.upstream, 'SKILL.md', BASE_SKILL)
        old = self.commit()
        self.put(self.repo, 'release-metadata.md', b'CLI-only release change\n')
        new = self.commit()
        mixed = BASE_SKILL.replace(b'one\n', b'one\r\n').replace(b'three\n', b'three\r\n')
        self.put(self.local, 'SKILL.md', mixed)
        self.put(self.local, 'SOURCE.md', SOURCE)
        cfg = self.config(old, new)
        staged = self.ready(cfg)
        candidate = Path(staged['candidate_path'])
        self.assertEqual((candidate / 'SKILL.md').read_bytes(), mixed)
        self.assertEqual(staged['changed_path_count'], 0)
        self.ready(cfg, status='verified', action='verify')

        review = self.run / 'review' / 'sample'
        self.put(review, 'SKILL.md', mixed.replace(b'\n', b'\r\n'))
        self.put(review, 'SOURCE.md', SOURCE)
        result = self.invoke(cfg, 'verify', '--reviewed-candidate', str(review))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'candidate-line-ending-crlf')

    def test_reviewed_copy_rejects_crlf_drift_and_preserves_official_crlf(self):
        self.put(self.upstream, 'SKILL.md', BASE_SKILL)
        official = b'official one\r\nofficial two\r\n'
        self.put(self.upstream, 'reference.md', official)
        cfg = self.config(None, self.commit(), mode='install')
        staged = self.ready(cfg)
        review = self.run / 'review' / 'sample'
        original = Path(staged['candidate_path'])
        receipt = Path(staged['receipt_path'])
        original_receipt = receipt.read_bytes()
        self.put(review, 'reference.md', official)
        self.put(review, 'SKILL.md', BASE_SKILL.replace(b'local: old', b'local: reviewed').replace(b'\n', b'\r\n'))
        result = self.invoke(cfg, 'verify', '--reviewed-candidate', str(review))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'candidate-line-ending-crlf')
        self.assertEqual(json.loads(result.stdout)['path'], 'SKILL.md')
        self.assertEqual(receipt.read_bytes(), original_receipt)
        self.assertEqual((original / 'SKILL.md').read_bytes(), BASE_SKILL)
        self.assertFalse(self.local.exists())

        self.put(review, 'SKILL.md', BASE_SKILL.replace(b'local: old', b'local: reviewed'))
        result = self.invoke(cfg, 'verify', '--reviewed-candidate', str(review))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        checked = json.loads(result.stdout)
        self.assertEqual(checked['status'], 'reviewed')
        self.assertEqual(Path(checked['candidate_path']), review)
        self.assertNotEqual(checked['candidate_tree_sha256'], staged['candidate_tree_sha256'])
        self.assertEqual((review / 'reference.md').read_bytes(), official)

    def test_decision_manifest_binds_full_commit_and_selected_payload(self):
        old, new = self.simple_update()
        cfg = self.config(old, new)
        staged = self.ready(cfg)
        original = Path(staged['candidate_path'])
        review = self.run / 'review' / 'sample'
        shutil.copytree(original, review)
        self.put(review, 'SKILL.md', b'Reviewed copy\n')
        review_args = ('--reviewed-candidate', str(review))
        checked = json.loads(self.invoke(cfg, 'verify', *review_args).stdout)
        manifest = self.run / 'decision.json'
        args = ('--decision-manifest', str(manifest))
        source = dict(commit=new, upstream_path=self.old_path)
        integrity = dict(tree_sha256=checked['candidate_tree_sha256'], skill_md_sha256=checked['skill_md_sha256'])
        decision = dict(skills=['sample'], source=source, candidate_integrity=integrity)
        staged_skill = hashlib.sha256((original / 'SKILL.md').read_bytes()).hexdigest()

        def verify(*extra, **changes):
            manifest.write_text(json.dumps(decision | changes), encoding='utf-8')
            result = self.invoke(cfg, 'verify', *args, *extra)
            return result.returncode, json.loads(result.stdout)['status']

        # actions-speedup: the wrong full object ID had the same first eight digits.
        wrong = new[:8] + ('0' if new[8] != '0' else '1') + new[9:]
        for change, status in [
            (dict(source=dict(source, commit=wrong)), 'decision-source-commit-mismatch'),
            (dict(source=dict(source, commit=new[:8])), 'decision-source-commit-mismatch'),
            (dict(source=dict(source, upstream_path='.')), 'decision-upstream-path-mismatch'),
            (dict(skills=['sample', 'other']), 'decision-skill-mismatch'),
            (dict(candidate_integrity=dict(integrity, tree_sha256=staged['candidate_tree_sha256'])),
             'decision-tree-mismatch'),
            (dict(candidate_integrity=dict(integrity, skill_md_sha256=staged_skill)), 'decision-skill-md-mismatch'),
        ]:
            with self.subTest(change=change):
                self.assertEqual(verify(*review_args, **change), (2, status))
        self.assertEqual(verify(*review_args), (0, 'reviewed'))
        self.assertEqual(verify(), (2, 'decision-tree-mismatch'))
        original_integrity = dict(tree_sha256=staged['candidate_tree_sha256'], skill_md_sha256=staged_skill)
        self.assertEqual(verify(candidate_integrity=original_integrity), (0, 'verified'))

    def test_decision_manifest_is_verify_only_and_same_run(self):
        cfg = self.config(*self.simple_update())
        manifest = self.run / 'decision.json'
        manifest.write_text('{}', encoding='utf-8')
        for action, path in [('stage', manifest), ('verify', self.root / 'decision.json')]:
            result = self.invoke(cfg, action, '--decision-manifest', str(path))
            self.assertEqual((result.returncode, json.loads(result.stdout)['status']),
                             (2, 'invalid-decision-manifest-path'))
        self.assertFalse((self.run / 'skills/staging').exists())

    def test_replay_refuses_config_active_and_candidate_drift_without_overwriting(self):
        old, new = self.simple_update()
        cfg = self.config(old, new)
        first = self.ready(cfg)
        receipt, candidate = Path(first['receipt_path']), Path(first['candidate_path'])
        receipt_bytes = receipt.read_bytes()
        record = json.loads(receipt_bytes)
        self.assertEqual(record['binding']['old_commit'], old)
        self.assertEqual(record['binding']['new_commit'], new)
        self.assertEqual(record['binding']['upstream_path'], self.old_path)
        self.assertEqual(record['candidate_payload']['tree_sha256'], first['candidate_tree_sha256'])
        self.assertEqual(self.ready(cfg, status='verified', action='verify')['candidate_path'], str(candidate))

        self.blocked(self.config(new, old), 'receipt-input-drift')
        self.config(old, new)
        self.put(self.local, 'resources/active drift.md', b'local drift')
        self.blocked(cfg, 'active-payload-drift')
        (self.local / 'resources/active drift.md').unlink()
        (self.local / 'resources').rmdir()
        (candidate / 'new-empty-dir').mkdir()
        self.blocked(cfg, 'candidate-payload-drift', action='verify')
        self.assertTrue((candidate / 'new-empty-dir').is_dir())
        (candidate / 'new-empty-dir').rmdir()
        self.put(candidate, 'SOURCE.md', b'modified after staging')
        self.blocked(cfg, 'candidate-payload-drift')
        self.assertEqual((candidate / 'SOURCE.md').read_bytes(), b'modified after staging')
        self.assertEqual(receipt.read_bytes(), receipt_bytes)

    def test_unknown_commit_and_mutable_ref_never_publish(self):
        old, new = self.simple_update()
        self.blocked(self.config('HEAD', new), 'full-commit-id-required')
        failure = self.blocked(self.config('1' * 40, new), 'git-failed')
        self.assertNotEqual(failure['git_exit_code'], 0)
        self.assertFalse((self.run / 'skills').exists())
        self.ready(self.config(old, new))

    def test_install_stages_a_root_subtree_with_long_names_and_bounds_the_listing(self):
        long_path = '/'.join(['references'] + [f'folder-{n}-' + 'a' * 64 for n in range(4)] + ['`usage`.md'])
        self.put(self.repo, 'SKILL.md', BASE_SKILL)
        self.put(Path('\\\\?\\' + str(self.repo)), long_path, b'Long resource with no final newline')
        for n in range(12):
            self.put(self.repo, f'references/short-{n}.txt', b'ordinary resource\r\n')
        new = self.commit()
        config = self.config(None, new, mode='install', upstream_path='.')
        completed = self.invoke(config)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        result = json.loads(completed.stdout)
        candidate = Path(result['candidate_path'])
        candidate_disk = Path('\\\\?\\' + str(candidate))
        self.assertGreater(len(str(candidate / long_path)), 260)
        self.assertEqual((candidate_disk / long_path).read_bytes(), b'Long resource with no final newline')
        self.assertEqual((candidate / 'references/short-11.txt').read_bytes(), b'ordinary resource\r\n')
        self.assertGreater(result['omitted_path_count'], 0)
        self.assertLessEqual(len(result['changed_paths']), 8)
        self.assertLessEqual(len(completed.stdout), 8192)
        self.assertFalse((candidate / 'SOURCE.md').exists())
        self.assertFalse(self.local.exists())
        self.put(self.local, 'SKILL.md', b'appeared after staging')
        self.blocked(config, 'active-payload-drift', action='verify')
        self.assertEqual((self.local / 'SKILL.md').read_bytes(), b'appeared after staging')

    def test_binary_two_sided_conflict_publishes_no_receipt(self):
        self.put(self.upstream, 'SKILL.md', BASE_SKILL)
        self.put(self.upstream, 'image.bin', b'\x00base')
        old = self.commit()
        self.put(self.upstream, 'image.bin', b'\x00upstream')
        new = self.commit()
        self.put(self.local, 'SKILL.md', BASE_SKILL)
        self.put(self.local, 'SOURCE.md', SOURCE)
        self.put(self.local, 'image.bin', b'\x00local')
        result = self.blocked(self.config(old, new), 'binary-merge-conflict')
        self.assertEqual(result['path'], 'image.bin')
        self.assertFalse((self.run / 'skills/staging/sample/receipt.json').exists())
        self.assertEqual((self.local / 'image.bin').read_bytes(), b'\x00local')

    def test_git_symlink_and_unsafe_windows_names_are_refused_before_an_attempt(self):
        blob = self.git('hash-object', '-w', '--stdin', input=BASE_SKILL).strip()
        base_entry = b'100644 blob ' + blob + b'\tSKILL.md\0'
        cases = {
            b'120000 blob ' + blob + b'\tlink\0': 'unsupported-git-tree-entry',
            b'100644 blob ' + blob + b'\tCON.txt\0': 'unsafe-path',
            b'100644 blob ' + blob + b'\tline\nbreak\0': 'unsafe-path',
            b'100644 blob ' + blob + b'\tcase\0' + b'100644 blob ' + blob + b'\tCASE\0': 'case-colliding-path',
        }
        for special_entry, status in cases.items():
            with self.subTest(status=status, entry=special_entry):
                tree = self.git('mktree', '-z', input=base_entry + special_entry).decode('ascii').strip()
                commit = self.git('commit-tree', tree, '-m', 'Synthetic staging fixture').decode('ascii').strip()
                self.blocked(self.config(None, commit, mode='install', upstream_path='.'), status)
                self.assertFalse((self.run / 'skills').exists())

    def test_reparse_in_active_or_staging_path_cannot_be_followed(self):
        old, new = self.simple_update()
        cfg = self.config(old, new)
        other = self.root / 'outside'
        other.mkdir()

        def junction(path):
            if os.name == 'nt':
                import _winapi
                _winapi.CreateJunction(str(other), str(path))
            else:
                path.symlink_to(other, target_is_directory=True)

        active_link = self.local / 'resources'
        junction(active_link)
        self.blocked(cfg, 'reparse-path')
        self.assertEqual(list(other.iterdir()), [])
        self.assertTrue(active_link.is_junction())
        active_link.rmdir()
        junction(self.run / 'skills')
        self.blocked(cfg, 'reparse-path')
        self.assertEqual(list(other.iterdir()), [])
        self.assertTrue((self.run / 'skills').is_junction())

    def test_large_unrelated_tree_does_not_expand_the_selected_subtree(self):
        blob = self.git('hash-object', '-w', '--stdin', input=BASE_SKILL).strip()
        entry = b'100644 blob ' + blob + b'\t'
        large_tree = self.git('mktree', '-z', input=b''.join(
            entry + f'outside-{n:05}\0'.encode('ascii') for n in range(10001))).strip()
        skill_tree = self.git('mktree', '-z', input=entry + b'SKILL.md\0').strip()
        root_tree = self.git('mktree', '-z', input=(
            b'040000 tree ' + large_tree + b'\tunrelated\0'
            b'040000 tree ' + skill_tree + b'\tselected\0')).decode('ascii').strip()
        commit = self.git('commit-tree', root_tree, '-m', 'Large Git object fixture').decode('ascii').strip()
        result = self.ready(self.config(None, commit, mode='install', upstream_path='selected'))
        candidate = Path(result['candidate_path'])
        self.assertEqual([p.name for p in candidate.iterdir()], ['SKILL.md'])
        self.blocked(self.config(None, commit, name='wide', mode='install', upstream_path='.'),
                     'git-tree-listing-limit')
        self.assertFalse((self.run / 'skills/staging/wide').exists())

    def test_concurrent_same_skill_staging_publishes_one_receipt(self):
        old, new = self.simple_update()
        cfg = self.config(old, new)
        with ThreadPoolExecutor(max_workers=2) as workers:
            children = list(workers.map(self.invoke, (cfg, cfg)))
        for child in children:
            self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
        first, second = [json.loads(child.stdout) for child in children]
        self.assertEqual({first['status'], second['status']}, {'staged', 'reused'})
        self.assertEqual(first['receipt_path'], second['receipt_path'])
        self.assertEqual(first['candidate_path'], second['candidate_path'])
        self.assertEqual(self.ready(cfg, status='verified', action='verify')['candidate_path'], first['candidate_path'])

    def test_ambiguous_config_or_receipt_schema_blocks_replay(self):
        old, new = self.simple_update()
        cfg = self.config(old, new)
        original = cfg.read_text(encoding='utf-8')
        cfg.write_text(original[:-1] + ',"mode":"update"}', encoding='utf-8')
        self.blocked(cfg, 'invalid-or-missing-json')
        self.assertFalse((self.run / 'skills').exists())

        cfg.write_text(original, encoding='utf-8')
        receipt = Path(self.ready(cfg)['receipt_path'])
        record = json.loads(receipt.read_bytes())
        record['schema_version'] = True
        receipt.write_text(json.dumps(record), encoding='utf-8')
        self.blocked(cfg, 'invalid-receipt', action='verify')

    def test_existing_receipt_and_exhausted_attempts_are_left_untouched(self):
        old, new = self.simple_update()
        cfg = self.config(old, new)
        scope = self.run / 'skills/staging/sample'
        for n in range(1, 9):
            self.put(scope, f'attempt-{n:02}/abandoned', bytes([n]))
        self.blocked(cfg, 'attempt-limit-reached')
        self.assertEqual(sorted(p.name for p in scope.iterdir()), [f'attempt-{n:02}' for n in range(1, 9)])
        for n in range(1, 9):
            self.assertEqual((scope / f'attempt-{n:02}/abandoned').read_bytes(), bytes([n]))
        self.put(scope, 'receipt.json', b'{')
        self.blocked(cfg, 'invalid-or-missing-json')
        self.assertEqual((scope / 'receipt.json').read_bytes(), b'{')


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
    test_ids = _collect_test_ids(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]))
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
            [sys.executable, '-B', str(Path(__file__).resolve()), *shard],
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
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
