'use strict';

const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const PROJECT_ROOT = path.resolve(__dirname, '..');
const MODULE_MANIFEST_PATH = path.join(PROJECT_ROOT, 'modules', 'manifest.json');
const PYTHON_EXECUTABLE = process.env.PYTHON_PATH || 'python';
const TEST_KINDS = Object.freeze(['python', 'node']);
// Dispatch heaviest suites first in parallel mode so long suites do not sit at the tail leaving workers idle.
const HEAVY_TEST_PRIORITY = Object.freeze([
  'tests/Test-SkillCandidateStaging.py',
  'modules/skill-supply-chain/tests/Test-CommitExactFiles.py',
  'tests/Test-CodexStatePolicy.py',
  'modules/skill-supply-chain/tests/Test-ExactSnapshot.py',
  'tests/Test-ElevatedUpdateContract.py',
  'tests/Test-RetiredProjectProcessRegistryPurger.py',
  'tests/Test-DailyUpdateStep.py',
  'modules/skill-supply-chain/tests/Test-SkillInstallGuarded.py',
  'modules/skill-supply-chain/tests/Test-SkillInstallGuardedSystemRepair.py',
  'modules/skill-supply-chain/tests/Test-SkillInstallGuardedSystemOverlay.py',
  'modules/skill-supply-chain/tests/Test-SystemProvenanceRepairPrepare.py',
  'tests/Test-PackageMetadataGate.py',
  'tests/Test-WarnRedMainCi.cjs',
  'tests/Test-DailyStorageCleanup.py',
  'modules/skill-supply-chain/tests/Test-SkillsRepoPreCommit.py',
  'tests/Test-DailyUpdateRuntime.py',
  'tests/Test-DailyUpdateFinalize.py',
  'tests/Test-GitWorktreeInventory.py',
  'managed/host-diagnostics/antigravity-addons/antigravity-addons.test.mjs',
  'tests/Test-RetroTranscriptAudit.py',
  'tests/Test-DailyUpdateEvidence.py',
  'tests/Test-CiFixtureShards.py',
  'tests/Test-DailyUpdateResume.py',
  'tests/Test-RetiredProjectThreadStateSanitizer.py',
  'tests/Test-RetiredProjectUsageEvidenceConfigPurger.py',
  'tests/Test-RetiredSkillCleanupDeployment.cjs',
  'tests/Test-GitHubDefaultBranchSkillOverlay.cjs',
]);
// Fixture tests that build temporary fixtures but launch a host script kept outside this repository,
// which CI runners do not have. They keep running locally; --exclude-host-bound reports each one with
// its reason instead of running it. Tests that read live host state belong in the host-live profile.
const SKILL_RESOURCE_CLOSURE = 'runs the resource closure script '
  + 'D:\\agents\\skills-manager\\skills\\skill-install-guard\\scripts\\skill_resource_closure.py '
  + 'from the skills repository';
const HOST_BOUND_TESTS = Object.freeze({
  'modules/skill-supply-chain/tests/Test-SkillInstallGuarded.py': SKILL_RESOURCE_CLOSURE,
  'modules/skill-supply-chain/tests/Test-SkillInstallGuardedBundled.py': SKILL_RESOURCE_CLOSURE,
  'modules/skill-supply-chain/tests/Test-SkillInstallGuardedCanonicalRename.py': SKILL_RESOURCE_CLOSURE,
  'modules/skill-supply-chain/tests/Test-SkillInstallGuardedDecision.py': SKILL_RESOURCE_CLOSURE,
  'modules/skill-supply-chain/tests/Test-SkillInstallGuardedLedger.py': SKILL_RESOURCE_CLOSURE,
  'modules/skill-supply-chain/tests/Test-SkillInstallGuardedMergeRetirement.py': SKILL_RESOURCE_CLOSURE,
  'modules/skill-supply-chain/tests/Test-SkillInstallGuardedPayload.py': SKILL_RESOURCE_CLOSURE,
  'modules/skill-supply-chain/tests/Test-SkillInstallGuardedSourceRecord.py': SKILL_RESOURCE_CLOSURE,
  'modules/skill-supply-chain/tests/Test-SkillInstallGuardedSystemOverlay.py': SKILL_RESOURCE_CLOSURE,
  'modules/skill-supply-chain/tests/Test-SkillInstallGuardedSystemRepair.py': SKILL_RESOURCE_CLOSURE,
  'modules/skill-supply-chain/tests/Test-SystemProvenanceRepairPrepare.py': SKILL_RESOURCE_CLOSURE,
  'tests/Test-RetiredSkillMenuSurface.cjs': 'anchors fixture gates and handle-bound deletion to the canonical checkout '
    + 'D:\\agents\\projects\\统一环境 and the fixed host PowerShell runtime',
});

function getOwners(manifest, moduleId) {
  if (!moduleId) return [{ id: 'shared', ...manifest.shared }, ...manifest.modules];
  const owner = moduleId === 'shared'
    ? { id: 'shared', ...manifest.shared }
    : manifest.modules.find((entry) => entry.id === moduleId);
  if (!owner) {
    throw new Error(`Unknown module: ${moduleId}`);
  }
  return [owner];
}

function findStaleHostBoundTests(manifest, hostBoundTests = HOST_BOUND_TESTS) {
  const manifestTests = new Set(getOwners(manifest, null).flatMap((owner) => (
    Object.values(owner.tests || {}).flatMap((profile) => TEST_KINDS.flatMap((kind) => profile[kind] || []))
  )));
  return Object.keys(hostBoundTests).filter((testPath) => !manifestTests.has(testPath));
}

function buildTestPlan(manifest, {
  moduleId = null,
  profileName = 'fixture',
  kinds = TEST_KINDS,
  excludeHostBound = false,
  hostBoundTests = HOST_BOUND_TESTS,
  onlyPattern = null,
  skipPattern = null,
} = {}) {
  const stale = findStaleHostBoundTests(manifest, hostBoundTests);
  if (stale.length > 0) {
    throw new Error(`Host-bound entry is not a manifest python or node test: ${stale.join(', ')}`);
  }

  const owners = getOwners(manifest, moduleId);
  if (moduleId && !owners[0].tests?.[profileName]) {
    throw new Error(`Unknown test profile for ${moduleId}: ${profileName}`);
  }
  const only = onlyPattern ? new RegExp(onlyPattern, 'i') : null;
  const skip = skipPattern ? new RegExp(skipPattern, 'i') : null;
  const plan = { run: [], hostBound: [] };
  for (const kind of kinds) {
    for (const owner of owners) {
      for (const testPath of owner.tests?.[profileName]?.[kind] ?? []) {
        if (only && !only.test(testPath)) continue;
        if (skip && skip.test(testPath)) continue;
        const reason = hostBoundTests[testPath];
        if (excludeHostBound && reason) {
          plan.hostBound.push({ kind, testPath, reason });
        } else {
          plan.run.push({ kind, testPath });
        }
      }
    }
  }
  if ((only || skip) && plan.run.length === 0 && plan.hostBound.length === 0) {
    throw new Error('No tests selected by the given --only/--skip filters');
  }
  return plan;
}

function orderParallelTests(tests) {
  const rank = new Map(HEAVY_TEST_PRIORITY.map((testPath, idx) => [testPath, idx]));
  return tests
    .map((test, idx) => ({ test, idx, priority: rank.has(test.testPath) ? rank.get(test.testPath) : HEAVY_TEST_PRIORITY.length }))
    .sort((left, right) => (left.priority - right.priority) || (left.idx - right.idx))
    .map(({ test }) => test);
}

function escapeWorkflowCommandData(text) {
  return text.replace(/%/g, '%25').replace(/\r/g, '%0D').replace(/\n/g, '%0A');
}

function reportHostBound(test) {
  const message = `Not run (host-bound): ${test.testPath} - ${test.reason}`;
  console.log(message);
  if (process.env.GITHUB_ACTIONS === 'true') {
    console.log(`::warning title=Host-bound test not run::${escapeWorkflowCommandData(message)}`);
  }
}

function getPythonExecutable() {
  const result = spawnSync(PYTHON_EXECUTABLE, [
    '-c',
    'import sys; print(sys.executable); print(sys.version.split()[0])',
  ], {
    cwd: PROJECT_ROOT,
    encoding: 'utf8',
    windowsHide: true,
  });
  if (result.error) {
    throw new Error(`Unable to start ${PYTHON_EXECUTABLE}: ${result.error.message}`);
  }

  const output = String(result.stdout || '').trim();
  const errorOutput = String(result.stderr || '').trim();
  if (result.status !== 0 || errorOutput) {
    throw new Error(`${PYTHON_EXECUTABLE} version probe failed: ${errorOutput || output || `exit code ${result.status ?? 'unknown'}`}`);
  }

  const [executable, version] = output.split(/\r?\n/);
  console.log(`Python ${version} at ${executable}`);
  return PYTHON_EXECUTABLE;
}

function getTestCommand(test, pythonExecutable) {
  const testFile = path.join(PROJECT_ROOT, ...test.testPath.split('/'));
  return test.kind === 'python'
    ? [pythonExecutable, ['-B', testFile]]
    : [process.execPath, [testFile]];
}

function run(test, pythonExecutable) {
  console.log(`Running ${test.testPath}`);
  const [executable, args] = getTestCommand(test, pythonExecutable);
  const result = spawnSync(executable, args, {
    cwd: PROJECT_ROOT,
    stdio: 'inherit',
    windowsHide: true,
  });

  if (result.error) throw result.error;
  return result.status;
}

function runParallel(tests, pythonExecutable, maxJobs) {
  if (tests.length === 0) return Promise.resolve([]);
  const childEnv = { ...process.env, CODEX_TEST_RUNNER_PARALLEL_JOBS: String(maxJobs) };
  if (tests.length > 1 && !childEnv.CODEX_UNITTEST_WORKERS) {
    const cpuCount = (typeof os.availableParallelism === 'function' ? os.availableParallelism() : os.cpus().length) || 4;
    childEnv.CODEX_UNITTEST_WORKERS = String(Math.max(1, Math.floor(cpuCount / maxJobs)));
  }
  return new Promise((resolve, reject) => {
    const failures = [];
    let nextIndex = 0;
    let activeCount = 0;
    let settled = false;

    const launchNext = () => {
      while (!settled && activeCount < maxJobs && nextIndex < tests.length) {
        const orderIndex = nextIndex;
        const test = tests[nextIndex];
        nextIndex += 1;
        activeCount += 1;
        const [executable, args] = getTestCommand(test, pythonExecutable);
        const child = spawn(executable, args, {
          cwd: PROJECT_ROOT,
          env: childEnv,
          stdio: ['ignore', 'pipe', 'pipe'],
          windowsHide: true,
        });
        const stdoutChunks = [];
        const stderrChunks = [];
        child.stdout.on('data', (chunk) => stdoutChunks.push(chunk));
        child.stderr.on('data', (chunk) => stderrChunks.push(chunk));
        child.on('error', (err) => {
          if (settled) return;
          settled = true;
          reject(err);
        });
        child.on('close', (code) => {
          if (settled) return;
          console.log(`Running ${test.testPath}`);
          if (stdoutChunks.length > 0) process.stdout.write(Buffer.concat(stdoutChunks));
          if (stderrChunks.length > 0) process.stderr.write(Buffer.concat(stderrChunks));
          if (code !== 0) {
            failures.push({ ...test, status: code, orderIndex });
          }
          activeCount -= 1;
          if (nextIndex >= tests.length && activeCount === 0) {
            failures.sort((left, right) => left.orderIndex - right.orderIndex);
            resolve(failures.map(({ orderIndex: _ignored, ...rest }) => rest));
          } else {
            launchNext();
          }
        });
      }
    };

    launchNext();
  });
}

function parseArguments(args) {
  const options = {
    list: false,
    module: null,
    profile: 'fixture',
    kinds: TEST_KINDS,
    excludeHostBound: false,
    jobs: 1,
    only: null,
    skip: null,
  };
  let profileWasSet = false;
  let kindWasSet = false;
  let jobsWasSet = false;
  for (let index = 0; index < args.length; index += 1) {
    const argument = args[index];
    if (argument === '--list') {
      if (options.list) throw new Error('--list may only be specified once');
      options.list = true;
    } else if (argument === '--exclude-host-bound') {
      if (options.excludeHostBound) throw new Error('--exclude-host-bound may only be specified once');
      options.excludeHostBound = true;
    } else if (argument === '--jobs') {
      index += 1;
      if (index >= args.length || args[index].startsWith('--')) {
        throw new Error('--jobs requires a positive integer');
      }
      if (jobsWasSet) throw new Error('--jobs may only be specified once');
      if (!/^[1-9]\d*$/.test(args[index])) {
        throw new Error(`Invalid --jobs value: ${args[index]} (expected positive integer)`);
      }
      options.jobs = Number(args[index]);
      jobsWasSet = true;
    } else if (argument === '--only' || argument === '--skip') {
      index += 1;
      if (index >= args.length || args[index].startsWith('--')) {
        throw new Error(`${argument} requires a path regex`);
      }
      const key = argument === '--only' ? 'only' : 'skip';
      if (options[key]) throw new Error(`${argument} may only be specified once`);
      try {
        new RegExp(args[index], 'i');
      } catch {
        throw new Error(`${argument} received an invalid regex: ${args[index]}`);
      }
      options[key] = args[index];
    } else if (argument === '--kind') {
      index += 1;
      if (index >= args.length || args[index].startsWith('--')) {
        throw new Error('--kind requires python or node');
      }
      if (kindWasSet) throw new Error('--kind may only be specified once');
      if (!TEST_KINDS.includes(args[index])) {
        throw new Error(`Unknown test kind: ${args[index]} (expected python or node)`);
      }
      options.kinds = [args[index]];
      kindWasSet = true;
    } else if (argument === '--module') {
      index += 1;
      if (index >= args.length || args[index].startsWith('--')) {
        throw new Error('--module requires a module id');
      }
      if (options.module) throw new Error('--module may only be specified once');
      options.module = args[index];
    } else if (argument === '--profile') {
      index += 1;
      if (index >= args.length || args[index].startsWith('--')) {
        throw new Error('--profile requires a profile name');
      }
      if (profileWasSet) throw new Error('--profile may only be specified once');
      options.profile = args[index];
      profileWasSet = true;
    } else {
      throw new Error('Usage: node scripts/Run-ManifestTests.cjs [--list] [--exclude-host-bound] [--jobs <n>] [--only <regex>] [--skip <regex>] [--kind <python|node>] [--module <id> [--profile <name>]]');
    }
  }
  if (profileWasSet && !options.module) {
    throw new Error('--profile requires --module');
  }
  return options;
}

function reportSummary(plan, failures) {
  for (const test of plan.hostBound) reportHostBound(test);

  console.log(`Manifest tests: ${plan.run.length - failures.length} passed, ${failures.length} failed, ${plan.hostBound.length} not run (host-bound)`);
  for (const failure of failures) {
    console.error(`FAILED ${failure.testPath} (exit code ${failure.status ?? 'unknown'})`);
  }
  if (failures.length > 0) process.exitCode = 1;
}

async function main(args) {
  const options = parseArguments(args);
  const manifest = JSON.parse(fs.readFileSync(MODULE_MANIFEST_PATH, 'utf8'));
  const plan = buildTestPlan(manifest, {
    moduleId: options.module,
    profileName: options.profile,
    kinds: options.kinds,
    excludeHostBound: options.excludeHostBound,
    onlyPattern: options.only,
    skipPattern: options.skip,
  });
  if (options.list) {
    for (const test of plan.run) console.log(test.testPath);
    for (const test of plan.hostBound) reportHostBound(test);
    return;
  }

  const pythonExecutable = plan.run.some((test) => test.kind === 'python') ? getPythonExecutable() : null;
  const failures = [];
  if (options.jobs <= 1) {
    for (const test of plan.run) {
      const status = run(test, pythonExecutable);
      if (status !== 0) failures.push({ ...test, status });
    }
  } else {
    const serialTests = plan.run.filter((test) => test.testPath === 'tests/Test-ModuleBoundaries.cjs');
    const parallelTests = orderParallelTests(plan.run.filter((test) => test.testPath !== 'tests/Test-ModuleBoundaries.cjs'));
    for (const test of serialTests) {
      const status = run(test, pythonExecutable);
      if (status !== 0) failures.push({ ...test, status });
    }
    const parallelFailures = await runParallel(parallelTests, pythonExecutable, options.jobs);
    failures.push(...parallelFailures);
  }
  reportSummary(plan, failures);
}

if (require.main === module) {
  Promise.resolve()
    .then(() => main(process.argv.slice(2)))
    .catch((error) => {
      console.error(error.message);
      process.exitCode = 1;
    });
}

module.exports = {
  HEAVY_TEST_PRIORITY,
  HOST_BOUND_TESTS,
  buildTestPlan,
  findStaleHostBoundTests,
  orderParallelTests,
};
