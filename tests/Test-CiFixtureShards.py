"""The fixture matrices in ci.yml run every PowerShell suite of each module profile they cover in exactly one job,
and the job a docs-only change skips holds no suite that reads docs/."""
from pathlib import Path
import re
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/ci.yml'
RUNNER = ROOT / 'scripts/Run-PowerShellTests.cjs'
MANIFEST_RUNNER = ROOT / 'scripts/Run-ManifestTests.cjs'
FIXTURE_JOBS = ('fixtures', 'safe-delete-fixtures')
MANIFEST_JOB = 'python-node-fixtures'
DOCS_SKIPPABLE_JOB = 'safe-delete-fixtures'
# A suite reads docs/ when it names a path under it: 'docs/...', "docs\...", or Join-Path $root 'docs'.
DOCS_READ = re.compile(r"""['"/\\]docs[/\\]|['"]docs['"]""")


def list_suites(module, profile, only=None, skip=None):
    args = ['node', str(RUNNER), '--list', '--module', module, '--profile', profile]
    if only:
        args += ['--only', only]
    if skip:
        args += ['--skip', skip]
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=120)
    return result.returncode, result.stdout.splitlines(), result.stderr.strip()


def list_manifest_suites(only=None, skip=None):
    args = ['node', str(MANIFEST_RUNNER), '--list', '--exclude-host-bound']
    if only:
        args += ['--only', only]
    if skip:
        args += ['--skip', skip]
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=120)
    lines = [line for line in result.stdout.splitlines() if not line.startswith('Not run (host-bound): ')]
    return result.returncode, lines, result.stderr.strip()


def suite_file(label):
    """The tests/ file behind a label the runner lists (a file name, possibly followed by a case)."""
    return ROOT / 'tests' / re.match(r'\S+?\.ps1', label).group(0)


class FixtureShardTests(unittest.TestCase):
    # A failure lists every misplaced suite.
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.jobs = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))['jobs']
        cls.entries = [entry for job in FIXTURE_JOBS for entry in cls.jobs[job]['strategy']['matrix']['include']]
        cls.steps = {job: next(step for step in cls.jobs[job]['steps'] if step.get('name') == 'Run module fixture tests')
                     for job in FIXTURE_JOBS}

    def test_step_passes_entry_filters_to_runner(self):
        for job, step in self.steps.items():
            with self.subTest(job=job):
                self.assertEqual(step['env'], {'FIXTURE_ONLY': '${{ matrix.only }}', 'FIXTURE_SKIP': '${{ matrix.skip }}'})
                self.assertIn("'--only', $env:FIXTURE_ONLY", step['run'])
                self.assertIn("'--skip', $env:FIXTURE_SKIP", step['run'])

    def test_each_suite_runs_in_exactly_one_job(self):
        groups = {}
        for entry in self.entries:
            groups.setdefault((entry['module'], entry['profile']), []).append(entry)
        for (module, profile), entries in groups.items():
            with self.subTest(module=module, profile=profile):
                code, suites, error = list_suites(module, profile)
                self.assertEqual(code, 0, error)
                jobs = {suite: [] for suite in suites}
                for entry in entries:
                    name = entry.get('name') or f'{module} fixtures'
                    code, selected, error = list_suites(module, profile, entry.get('only'), entry.get('skip'))
                    self.assertEqual(code, 0, f'{name}: {error}')
                    for suite in selected:
                        jobs[suite].append(name)
                # [] means no job runs the suite; two names mean two jobs run it.
                self.assertEqual({suite: names for suite, names in jobs.items() if len(names) != 1}, {})

    def test_docs_only_change_skips_only_suites_that_read_no_docs(self):
        job = self.jobs[DOCS_SKIPPABLE_JOB]
        self.assertEqual(job['needs'], 'changes')
        self.assertEqual(job['if'], "needs.changes.outputs.docs_only != 'true'")
        readers = {}
        for entry in job['strategy']['matrix']['include']:
            code, suites, error = list_suites(entry['module'], entry['profile'], entry.get('only'), entry.get('skip'))
            self.assertEqual(code, 0, f"{entry['name']}: {error}")
            self.assertTrue(suites, f"{entry['name']} selects no suite")
            for suite in suites:
                if DOCS_READ.search(suite_file(suite).read_text(encoding='utf-8')):
                    readers.setdefault(entry['name'], []).append(suite)
        # A suite listed here reads docs/: move it into a shard of the fixtures job, which every change runs.
        self.assertEqual(readers, {})

    def test_python_node_manifest_shards_cover_every_suite_once(self):
        job = self.jobs[MANIFEST_JOB]
        step = next(s for s in job['steps'] if s.get('name') == 'Run manifest Python and Node fixture tests')
        self.assertEqual(step['env']['MANIFEST_ONLY'], '${{ matrix.only }}')
        self.assertEqual(step['env']['MANIFEST_SKIP'], '${{ matrix.skip }}')
        self.assertIn("'--only', $env:MANIFEST_ONLY", step['run'])
        self.assertIn("'--skip', $env:MANIFEST_SKIP", step['run'])
        code, all_suites, error = list_manifest_suites()
        self.assertEqual(code, 0, error)
        self.assertTrue(all_suites)
        seen = {suite: [] for suite in all_suites}
        for entry in job['strategy']['matrix']['include']:
            code, selected, error = list_manifest_suites(entry.get('only'), entry.get('skip'))
            self.assertEqual(code, 0, f"{entry['name']}: {error}")
            self.assertTrue(selected, f"{entry['name']} selects no manifest suite")
            for suite in selected:
                seen[suite].append(entry['name'])
        self.assertEqual({suite: names for suite, names in seen.items() if len(names) != 1}, {})

    def test_skill_supply_chain_python_runtime_is_real_directory(self):
        # install-skill-guarded.ps1 rejects any reparse point ancestor of D:\Dev\runtimes\python\3.15,
        # so the fixtures job's managed Python runtime for skill-supply-chain must be copied as a real directory.
        step = next(
            s for s in self.jobs['fixtures']['steps']
            if s.get('name') == 'Prepare managed Python runtime'
        )
        run_script = step['run']
        self.assertIn(r"D:\Dev\runtimes\python\3.15", run_script)
        self.assertRegex(run_script, r'(?i)\brobocopy\b.*\$managedPythonRoot')
        self.assertNotRegex(
            run_script,
            r'(?i)(?:-ItemType\s+(?:Junction|SymbolicLink)|\bmklink\b)',
            'skill-supply-chain Prepare managed Python runtime must not use a Junction or SymbolicLink',
        )

    def test_host_safety_python_diagnostics_no_overlap_with_fixture_profile(self):
        step = self.steps['fixtures']
        m = re.search(r"'--skip',\s*'([^']+)'", step['run'])
        self.assertIsNotNone(m, 'fixtures Run module fixture tests must skip overlapping diagnostics.python suites')
        skip_pattern = m.group(1)
        code, diag_all, err = list_manifest_suites()
        self.assertEqual(code, 0, err)
        fixture_set = set(diag_all)
        res_all = subprocess.run(
            ['node', str(MANIFEST_RUNNER), '--list', '--module', 'host-safety', '--profile', 'diagnostics', '--kind', 'python'],
            cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=120,
        )
        self.assertEqual(res_all.returncode, 0, res_all.stderr)
        diag_py = [line for line in res_all.stdout.splitlines() if line.strip()]
        res_sel = subprocess.run(
            ['node', str(MANIFEST_RUNNER), '--list', '--module', 'host-safety', '--profile', 'diagnostics', '--kind', 'python', '--skip', skip_pattern],
            cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=120,
        )
        self.assertEqual(res_sel.returncode, 0, res_sel.stderr)
        selected = [line for line in res_sel.stdout.splitlines() if line.strip()]
        # Every diagnostics.python suite must run in either python-node-fixtures or diagnostics (remote), never both or neither.
        overlap = sorted(set(selected) & fixture_set)
        missing = sorted(set(diag_py) - (set(selected) | fixture_set))
        self.assertEqual(overlap, [], f'Overlapping diagnostics.python suites run twice: {overlap}')
        self.assertEqual(missing, [], f'Uncovered diagnostics.python suites: {missing}')

    def test_total_jobs_within_github_free_concurrency_cap(self):
        # GitHub-hosted free concurrency limit is 20 concurrent jobs; keeping the total job expansion <= 20
        # prevents queueing delays when all shards fan out together.
        total_jobs = 0
        for job_def in self.jobs.values():
            matrix = job_def.get('strategy', {}).get('matrix', {})
            include = matrix.get('include')
            total_jobs += len(include) if isinstance(include, list) else 1
        self.assertLessEqual(total_jobs, 20, f'CI expands to {total_jobs} jobs (> 20 concurrency cap)')


if __name__ == '__main__':
    unittest.main()
