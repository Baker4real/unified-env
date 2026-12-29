"""The fixture matrices in ci.yml run every PowerShell suite of each module profile they cover in exactly one job
across both routine and full-scale dynamic matrix modes, and the job a docs-only change skips holds no suite that reads docs/."""
import ast
from pathlib import Path
import re
import subprocess
import textwrap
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
# Tracked report snapshots excluded by checkout_mode='sparse' (which strips /reports/).
TRACKED_REPORT_READ = re.compile(
    r"""reports[/\\](?:safe-tree-delete-(?:issue\d+|parallelism-benchmark)|env-inventory|backup-retention-dry-run)""",
    re.IGNORECASE,
)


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


def extract_safe_delete_matrices(jobs):
    """Parse ROUTINE_SAFE_DELETE_MATRIX and FULL_SCALE_SAFE_DELETE_MATRIX directly from changes' Python heredoc."""
    changes_job = jobs['changes']
    assert changes_job['outputs']['safe_delete_matrix'] == '${{ steps.classify.outputs.safe_delete_matrix }}'
    step = next(s for s in changes_job['steps'] if s.get('id') == 'classify')
    m = re.search(r"<<'PY'\n(.*?)\n\s*PY\b", step['run'], re.DOTALL)
    assert m is not None, 'changes classify step must embed a Python heredoc defining the safe-delete matrices'
    py_source = textwrap.dedent(m.group(1))
    tree = ast.parse(py_source)
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in ('ROUTINE_SAFE_DELETE_MATRIX', 'FULL_SCALE_SAFE_DELETE_MATRIX'):
                found[name] = ast.literal_eval(node.value)
    assert set(found) == {'ROUTINE_SAFE_DELETE_MATRIX', 'FULL_SCALE_SAFE_DELETE_MATRIX'}, (
        f'Missing safe-delete matrix definitions: {sorted(found)}'
    )
    return {
        'routine': found['ROUTINE_SAFE_DELETE_MATRIX'],
        'full-scale': found['FULL_SCALE_SAFE_DELETE_MATRIX'],
    }


def expand_fixture_entries(entries):
    """Expand any merged fixture entry carrying extra_module into (module, profile, name, only, skip, checkout_mode) specs."""
    expanded = []
    for entry in entries:
        expanded.append({
            'module': entry['module'],
            'profile': entry['profile'],
            'name': entry.get('name') or f"{entry['module']} fixtures",
            'only': entry.get('only') or None,
            'skip': entry.get('skip') or None,
            'checkout_mode': entry.get('checkout_mode'),
        })
        if entry.get('extra_module'):
            expanded.append({
                'module': entry['extra_module'],
                'profile': entry.get('extra_profile') or 'fixture',
                'name': f"{entry.get('name') or entry['module']} [extra:{entry['extra_module']}]",
                'only': None,
                'skip': None,
                'checkout_mode': entry.get('checkout_mode'),
            })
    return expanded


class FixtureShardTests(unittest.TestCase):
    # A failure lists every misplaced suite.
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.jobs = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))['jobs']
        cls.safe_delete_matrices = extract_safe_delete_matrices(cls.jobs)
        cls.fixtures_entries = cls.jobs['fixtures']['strategy']['matrix']['include']
        cls.steps = {job: next(step for step in cls.jobs[job]['steps'] if step.get('name') == 'Run module fixture tests')
                     for job in FIXTURE_JOBS}

    def test_step_passes_entry_filters_to_runner(self):
        self.assertEqual(
            self.jobs[DOCS_SKIPPABLE_JOB]['strategy']['matrix'],
            '${{ fromJSON(needs.changes.outputs.safe_delete_matrix) }}',
        )
        for job, step in self.steps.items():
            with self.subTest(job=job):
                self.assertEqual(step['env']['FIXTURE_ONLY'], '${{ matrix.only }}')
                self.assertEqual(step['env']['FIXTURE_SKIP'], '${{ matrix.skip }}')
                self.assertIn("'--only', $env:FIXTURE_ONLY", step['run'])
                self.assertIn("'--skip', $env:FIXTURE_SKIP", step['run'])
        fixtures_step = self.steps['fixtures']
        self.assertEqual(fixtures_step['env']['EXTRA_FIXTURE_MODULE'], '${{ matrix.extra_module }}')
        self.assertEqual(fixtures_step['env']['EXTRA_FIXTURE_PROFILE'], '${{ matrix.extra_profile }}')
        self.assertIn("if ($env:EXTRA_FIXTURE_MODULE)", fixtures_step['run'])
        self.assertIn("--module $env:EXTRA_FIXTURE_MODULE", fixtures_step['run'])

    def test_each_suite_runs_in_exactly_one_job(self):
        for mode_name, safe_entries in self.safe_delete_matrices.items():
            all_entries = expand_fixture_entries(self.fixtures_entries + safe_entries)
            groups = {}
            for entry in all_entries:
                groups.setdefault((entry['module'], entry['profile']), []).append(entry)
            for (module, profile), entries in groups.items():
                with self.subTest(mode=mode_name, module=module, profile=profile):
                    code, suites, error = list_suites(module, profile)
                    self.assertEqual(code, 0, error)
                    jobs = {suite: [] for suite in suites}
                    for entry in entries:
                        name = entry['name']
                        code, selected, error = list_suites(module, profile, entry['only'], entry['skip'])
                        self.assertEqual(code, 0, f'{name}: {error}')
                        self.assertTrue(selected, f'{mode_name}/{name} selects no suite')
                        for suite in selected:
                            jobs[suite].append(name)
                    # [] means no job runs the suite; two names mean two jobs run it.
                    self.assertEqual({suite: names for suite, names in jobs.items() if len(names) != 1}, {})

    def test_docs_only_change_skips_only_suites_that_read_no_docs(self):
        job = self.jobs[DOCS_SKIPPABLE_JOB]
        self.assertEqual(job['needs'], 'changes')
        self.assertEqual(job['if'], "needs.changes.outputs.docs_only != 'true'")
        for mode_name, safe_entries in self.safe_delete_matrices.items():
            with self.subTest(mode=mode_name):
                readers = {}
                for entry in safe_entries:
                    code, suites, error = list_suites(entry['module'], entry['profile'], entry.get('only') or None, entry.get('skip') or None)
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
        # so the fixtures job's managed Python runtime for skill-supply-chain must be copied as a real directory,
        # and its if: condition must cover the matrix entry carrying skill-supply-chain.
        skill_host = next(
            e for e in self.fixtures_entries
            if e.get('module') == 'skill-supply-chain' or e.get('extra_module') == 'skill-supply-chain'
        )
        expected_cond = f"matrix.module == '{skill_host['module']}'"
        step = next(
            s for s in self.jobs['fixtures']['steps']
            if s.get('name') == 'Prepare managed Python runtime'
        )
        self.assertIn(expected_cond, str(step.get('if', '')))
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

    def test_checkout_modes_are_supported_by_their_job(self):
        fixtures_allowed = {'sparse', 'sparse-ps1', 'sparse-env-reports', 'sparse-safe-delete-reports', 'full'}
        safe_delete_allowed = {'sparse', 'sparse-reports'}
        for entry in self.fixtures_entries:
            self.assertIn(entry.get('checkout_mode'), fixtures_allowed, f"Unsupported fixtures checkout_mode: {entry}")
        for mode_name, safe_entries in self.safe_delete_matrices.items():
            for entry in safe_entries:
                self.assertIn(
                    entry.get('checkout_mode'),
                    safe_delete_allowed,
                    f"Unsupported safe-delete checkout_mode in {mode_name}: {entry}",
                )

    def test_sparse_shards_read_no_tracked_reports(self):
        # checkout_mode='sparse' excludes /reports/; any suite reading frozen tracked snapshots must use sparse-reports/full.
        ps_sparse_violations = {}
        non_sparse_positive_hits = 0
        ps_groups = [('fixtures', expand_fixture_entries(self.fixtures_entries))] + [
            (mode_name, entries) for mode_name, entries in self.safe_delete_matrices.items()
        ]
        for group_name, entries in ps_groups:
            for entry in entries:
                code, suites, error = list_suites(
                    entry['module'], entry['profile'], entry.get('only') or None, entry.get('skip') or None
                )
                self.assertEqual(code, 0, f"{group_name}/{entry['name']}: {error}")
                for suite in suites:
                    text = suite_file(suite).read_text(encoding='utf-8', errors='replace')
                    if TRACKED_REPORT_READ.search(text):
                        if entry.get('checkout_mode') == 'sparse':
                            ps_sparse_violations.setdefault(f"{group_name}/{entry['name']}", []).append(suite)
                        else:
                            non_sparse_positive_hits += 1
        self.assertGreater(non_sparse_positive_hits, 0, 'TRACKED_REPORT_READ regex must match known report-reading suites')
        self.assertEqual(ps_sparse_violations, {}, f'Sparse PowerShell shard reads tracked reports/: {ps_sparse_violations}')

        manifest_sparse_violations = {}
        for entry in self.jobs[MANIFEST_JOB]['strategy']['matrix']['include']:
            if entry.get('checkout_mode') != 'sparse':
                continue
            code, suites, error = list_manifest_suites(entry.get('only'), entry.get('skip'))
            self.assertEqual(code, 0, f"{entry['name']}: {error}")
            for suite in suites:
                text = (ROOT / suite).read_text(encoding='utf-8', errors='replace')
                if TRACKED_REPORT_READ.search(text):
                    manifest_sparse_violations.setdefault(entry['name'], []).append(suite)
        self.assertEqual(manifest_sparse_violations, {}, f'Sparse manifest shard reads tracked reports/: {manifest_sparse_violations}')

    def test_total_jobs_within_github_free_concurrency_cap(self):
        # Routine commits stay at <= 14 total jobs (13 Windows) to avoid GitHub Free Windows VM burst queueing;
        # full-scale commits stay <= 16 total jobs (<= 20 overall free concurrency cap).
        self.assertEqual(set(self.jobs), {'changes', 'fixtures', MANIFEST_JOB, DOCS_SKIPPABLE_JOB})
        static_jobs = sum(
            len(job_def.get('strategy', {}).get('matrix', {}).get('include', []))
            if isinstance(job_def.get('strategy', {}).get('matrix'), dict)
            else 1
            for job_id, job_def in self.jobs.items()
            if job_id != DOCS_SKIPPABLE_JOB
        )
        for mode_name, safe_entries in self.safe_delete_matrices.items():
            total_jobs = static_jobs + len(safe_entries)
            with self.subTest(mode=mode_name, total_jobs=total_jobs):
                self.assertLessEqual(total_jobs, 20, f'{mode_name} expands to {total_jobs} jobs (> 20 cap)')
                if mode_name == 'routine':
                    self.assertLessEqual(total_jobs, 14, f'routine mode should stay <= 14 jobs, got {total_jobs}')


if __name__ == '__main__':
    unittest.main()
