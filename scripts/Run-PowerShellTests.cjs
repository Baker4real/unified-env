'use strict';

const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const PROJECT_ROOT = path.resolve(__dirname, '..');
const TEST_DIRECTORY = path.join(PROJECT_ROOT, 'tests');
const REPORTS_DIRECTORY = path.join(PROJECT_ROOT, 'reports');
const MODULE_MANIFEST_PATH = path.join(PROJECT_ROOT, 'modules', 'manifest.json');
const POWERSHELL_EXECUTABLE = process.env.PWSH_PATH || 'pwsh';
// Kept exported for compatibility; git-status tests are now isolated via conflict groups rather than stalling all parallel workers.
const SERIAL_POWERSHELL_TESTS = new Set();
// Dispatch heaviest suites first in parallel mode so long suites do not sit at the tail leaving workers idle.
const HEAVY_POWERSHELL_PRIORITY = Object.freeze([
  'test-hostdiagnostics.ps1',
  'test-backupretentionvalidation.ps1',
  'test-projectlocalenvrebuilddryrunplan.ps1',
  'test-codexscriptsownershiplint.ps1',
  'test-backupretentionapplymanifest.ps1',
  'test-msixdesktopshortcut.ps1',
  'test-remotemagpieportable.ps1',
  'test-powershellarrayunwraplint.ps1',
  'test-publishgithubissuecomment.ps1',
  'test-precommitprivacyhook.ps1',
  'test-getcitesttiming.ps1',
  'test-invokeghread.ps1',
  'test-powershellparametercaselint.ps1',
  'test-getcifailuresummary.ps1',
  'test-antigravitydesktopcontracts.ps1',
  'test-safetreedeletecapability.ps1',
  'test-remotestep.ps1',
  'test-loopbackproxy.ps1',
  'test-remoteencoding.ps1',
  'test-wechatdevtoolsupdatediagnostic.ps1',
  'test-codexsafetreedeletephase3integration.ps1',
  'test-codexsafetreedeletephase1integration.ps1',
  'test-codexsafetreedeletedeployment.ps1',
  'test-codexsafetreedeletecrashsafety.ps1',
  'test-codexsafetreedelete.ps1',
  'test-codexsafetreedeletehashreuse.ps1',
  'test-codexsafetreedeletepurgebatch.ps1',
  'test-codexsafetreedeletepurgehashreuse.ps1',
  'test-codexsafetreedeleteparallelismbenchmark.ps1',
  'test-codexsafetreedeletecontrolplane.ps1',
  'test-codexsafetreedeleterealhistorybenchmark.ps1',
  'test-codexsafetreedeletestatus.ps1',
  'test-codexsafetreedeleterestore.ps1',
  'test-codexsafetreedeleteretiredevidenceroot.ps1',
  'test-codexsafetreedeletepolicymaintenance.ps1',
  'test-codexsafetreedeletearchivebatch.ps1',
  'test-codexsafetreedeletebatchhistoryscan.ps1',
  'test-codexsafetreedeletestatusjsonequivalence.ps1',
  'test-codexsafetreedeletestatusscope.ps1',
  'test-codexsafetreedeletegrace.ps1',
  'test-codexsafetreedeletebenchmark.ps1',
  'test-codexsafetreedeleteleafstreamset.ps1',
  'test-codexsafetreedeleteuncertainrecovery.ps1',
  'test-codexsafetreedeletehistorybenchmark.ps1',
  'test-codexsafetreedeleteparallelpurgecoordinator.ps1',
  'test-codexsafetreedeletenativepublishrace.ps1',
  'test-codexsafetreedeletequietwindow.ps1',
  'test-codexsafetreedeletemetricsevidence.ps1',
  'test-codexsafetreedeletenativeloading.ps1',
  'test-safecleanupjob.ps1',
  'test-codexstatepathrepairhardening.ps1',
  'test-codexhookproductionregistrationrepairhardening.ps1',
]);

function orderParallelCommands(commands) {
  const rank = new Map(HEAVY_POWERSHELL_PRIORITY.map((name, idx) => [name, idx]));
  return commands
    .map((command, idx) => {
      const base = command.scriptPath ? path.basename(command.scriptPath).toLowerCase() : '';
      return { command, idx, priority: rank.has(base) ? rank.get(base) : HEAVY_POWERSHELL_PRIORITY.length };
    })
    .sort((left, right) => (left.priority - right.priority) || (left.idx - right.idx))
    .map(({ command }) => command);
}
// Tests sharing a fixed reports/ fixture directory, lifecycle mutex, or git-status observation
// must not overlap each other under --jobs > 1, while still running in parallel with unrelated tests.
const POWERSHELL_CONFLICT_GROUPS = Object.freeze({
  'test-codexhookdeployment.ps1': 'codex-hook-deployment-test',
  'test-codexhookdirectoryguard.ps1': 'codex-hook-deployment-test',
  'test-codexhookinventory.ps1': 'codex-hook-deployment-test',
  'test-codexhookproductionfixtureconcurrency.ps1': 'codex-hook-deployment-test',
  'test-codexhookproductionregistrationrepair.ps1': 'codex-hook-deployment-test',
  'test-codexhookproductionregistrationrepairhardening.ps1': 'codex-hook-deployment-test',
  'test-codexhookruntime.ps1': 'codex-hook-health-test',
  'test-codexserenabehaviorhooks.ps1': 'codex-hook-health-test',
  'test-codexstatepathrepair.ps1': 'codex-state-path-repair-test',
  'test-codexstatepathrepairhardening.ps1': 'codex-state-path-repair-test',
  'test-codexsafetreedeletescratchresidue.ps1': 'reports-git-status',
  'test-codexsafetreedeleterealhistorybenchmark.ps1': 'reports-git-status',
  'test-reportartifactpublisher.ps1': 'reports-git-status',
});
// Tests from other modules that create transient non-gitignored directories under reports/.
// They may overlap one another freely, but must not overlap any 'reports-git-status' observer during cross-module runs.
const UNIGNORED_REPORTS_WRITERS = new Set([
  'test-powershellparametercaselint.ps1',
  'test-stagingmanifestlint.ps1',
  'test-codexscriptsownershiplint.ps1',
  'test-backupretentionvalidation.ps1',
  'test-backupretentionpolicy.ps1',
  'test-backupretentiondryrun.ps1',
  'test-backupretentionapplymanifest.ps1',
  'test-stalepathentrycleanupdryrun.ps1',
  'test-retiredprojectsnapshotsanitizer.ps1',
  'test-codexaccountswitchdependencyupdatedryrun.ps1',
  'test-codexfunctionalhookregistration.ps1',
  'test-codexstatepathrepair.ps1',
  'test-codexstatepathrepairhardening.ps1',
]);

function getConflictGroup(command) {
  if (!command || !command.scriptPath) return null;
  const baseName = path.basename(command.scriptPath).toLowerCase();
  return POWERSHELL_CONFLICT_GROUPS[baseName] || null;
}

function isUnignoredReportsWriter(command) {
  if (!command || !command.scriptPath) return false;
  return UNIGNORED_REPORTS_WRITERS.has(path.basename(command.scriptPath).toLowerCase());
}
const HARDENING_CASES = Object.freeze([
  'semantic-noop', 'crash-applying-deployed', 'crash-applied-before',
  'crash-applying-before', 'terminal-incompatible', 'third-hash-rejected',
  'postpublish-source-drift', 'postpublish-live-drift',
  'postpublish-static-and-registry-third', 'rollback-cas-race',
  'rollback-write-excluding-lease', 'forged-evidence', 'projection-summary',
]);
const STATE_PATH_REPAIR_HARDENING_CASES = Object.freeze([
  'I1', 'I2', 'I3', 'I4', 'I5', 'I6', 'I7', 'I8', 'I9', 'I10', 'I11', 'I12',
  'I13', 'I14', 'I15', 'I16', 'I17', 'I18', 'I19', 'I20', 'I21', 'I22', 'I23',
  'I24', 'I25', 'I26',
]);
// Ordered heaviest-first so the longest ControlPlane slice (Retry) starts at t=0.
const CONTROL_PLANE_SLICES = Object.freeze([
  'Retry', 'ProducerFencing', 'Reclaim', 'Core',
]);
const SAFE_TREE_DELETE_SLICES = Object.freeze([
  'Core', 'Extended',
]);
const HOST_DIAGNOSTICS_SLICES = Object.freeze([
  'Core', 'Extended',
]);
const PARAMETERIZED_TESTS = Object.freeze([
  {
    name: 'Test-CodexHookProductionRegistrationRepairHardening.ps1',
    paramName: '-Case',
    cases: HARDENING_CASES,
  },
  {
    name: 'Test-CodexStatePathRepairHardening.ps1',
    paramName: '-Case',
    cases: STATE_PATH_REPAIR_HARDENING_CASES,
  },
  {
    name: 'Test-CodexSafeTreeDeleteControlPlane.ps1',
    paramName: '-Slice',
    cases: CONTROL_PLANE_SLICES,
  },
  {
    name: 'Test-CodexSafeTreeDelete.ps1',
    paramName: '-Slice',
    cases: SAFE_TREE_DELETE_SLICES,
  },
  {
    name: 'Test-HostDiagnostics.ps1',
    paramName: '-Slice',
    cases: HOST_DIAGNOSTICS_SLICES,
  },
]);

function isPowerShellTest(name) {
  return /^test-.*\.ps1$/i.test(name);
}

function getPowerShellExecutable() {
  const result = spawnSync(POWERSHELL_EXECUTABLE, [
    '-NoProfile',
    '-NonInteractive',
    '-Command',
    '$PSVersionTable.PSVersion.ToString()',
  ], {
    cwd: PROJECT_ROOT,
    encoding: 'utf8',
    windowsHide: true,
  });
  if (result.error) {
    throw new Error(`Unable to start ${POWERSHELL_EXECUTABLE}: ${result.error.message}`);
  }

  const output = String(result.stdout || '').trim();
  const errorOutput = String(result.stderr || '').trim();
  if (result.status !== 0 || errorOutput) {
    throw new Error(`${POWERSHELL_EXECUTABLE} version probe failed: ${errorOutput || output || `exit code ${result.status ?? 'unknown'}`}`);
  }

  const match = output.match(/^(\d+)\.(\d+)(?:\.\d+)?(?:-[0-9A-Za-z.-]+)?$/);
  if (!match) throw new Error(`Unable to determine the PowerShell version from: ${output}`);

  const major = Number(match[1]);
  const minor = Number(match[2]);
  if (major < 7 || (major === 7 && minor < 6)) {
    throw new Error(`PowerShell 7.6+ is required; found ${match[0]} at ${POWERSHELL_EXECUTABLE}`);
  }

  return POWERSHELL_EXECUTABLE;
}

function getModuleTestNames(moduleId, profileName) {
  const manifest = JSON.parse(fs.readFileSync(MODULE_MANIFEST_PATH, 'utf8'));
  const owner = moduleId === 'shared'
    ? { id: 'shared', ...manifest.shared }
    : manifest.modules.find((entry) => entry.id === moduleId);
  if (!owner) {
    throw new Error(`Unknown module: ${moduleId}`);
  }
  const profile = owner.tests?.[profileName];
  if (!profile) {
    throw new Error(`Unknown test profile for ${moduleId}: ${profileName}`);
  }

  return new Set(profile.powershell.map((testPath) => {
    const absolutePath = path.resolve(PROJECT_ROOT, testPath);
    if (path.dirname(absolutePath).toLowerCase() !== TEST_DIRECTORY.toLowerCase()) {
      throw new Error(`PowerShell module test must be a direct child of tests: ${testPath}`);
    }
    return path.basename(absolutePath).toLowerCase();
  }));
}

function buildCommands(moduleId = null, profileName = 'fixture', onlyPattern = null, skipPattern = null) {
  const selectedNames = moduleId ? getModuleTestNames(moduleId, profileName) : null;
  const parameterizedTestNames = new Set(PARAMETERIZED_TESTS.map((test) => test.name.toLowerCase()));
  const standardTests = fs.readdirSync(TEST_DIRECTORY, { withFileTypes: true })
    .filter((entry) => entry.isFile() && isPowerShellTest(entry.name))
    .map((entry) => entry.name)
    .filter((name) => !parameterizedTestNames.has(name.toLowerCase()))
    .filter((name) => !selectedNames || selectedNames.has(name.toLowerCase()))
    .sort((left, right) => left.localeCompare(right));

  if (selectedNames) {
    const discoveredNames = new Set([
      ...standardTests.map((name) => name.toLowerCase()),
      ...PARAMETERIZED_TESTS.map((test) => test.name.toLowerCase()),
    ]);
    const missing = [...selectedNames].filter((name) => !discoveredNames.has(name));
    if (missing.length > 0) {
      throw new Error(`Module test is not discoverable by the PowerShell runner: ${missing.join(', ')}`);
    }
  }

  const commands = [
    ...standardTests.map((name) => {
      const scriptPath = path.join(TEST_DIRECTORY, name);
      return {
        arguments: ['-NoProfile', '-NonInteractive', '-File', scriptPath],
        label: name,
        scriptPath,
      };
    }),
    ...PARAMETERIZED_TESTS
      .filter(({ name }) => !selectedNames || selectedNames.has(name.toLowerCase()))
      .flatMap(({ name, paramName = '-Case', cases }) => {
        const scriptPath = path.join(TEST_DIRECTORY, name);
        return cases.map((testCase) => ({
          arguments: ['-NoProfile', '-NonInteractive', '-File', scriptPath, paramName, testCase],
          label: `${name} ${paramName} ${testCase}`,
          scriptPath,
        }));
      }),
  ];
  const only = onlyPattern ? new RegExp(onlyPattern, 'i') : null;
  const skip = skipPattern ? new RegExp(skipPattern, 'i') : null;
  return commands.filter(({ label }) => {
    if (only && !only.test(label)) return false;
    if (skip && skip.test(label)) return false;
    return true;
  });
}

function snapshotReportsEntries(reportsDirectory = REPORTS_DIRECTORY) {
  if (!fs.existsSync(reportsDirectory)) return new Set();
  return new Set(fs.readdirSync(reportsDirectory));
}

function findLeakedReportsEntries(beforeEntries, afterEntries) {
  return [...afterEntries]
    .filter((name) => !beforeEntries.has(name))
    .sort((left, right) => left.localeCompare(right));
}

function hasUtf8Bom(filePath) {
  let fd;
  try {
    fd = fs.openSync(filePath, 'r');
    const prefix = Buffer.alloc(3);
    const bytesRead = fs.readSync(fd, prefix, 0, 3, 0);
    return bytesRead === 3 && prefix[0] === 0xef && prefix[1] === 0xbb && prefix[2] === 0xbf;
  } finally {
    if (fd !== undefined) fs.closeSync(fd);
  }
}

function run(command, powershellExecutable) {
  if (command.scriptPath && hasUtf8Bom(command.scriptPath)) {
    throw new Error(`${command.label} has a UTF-8 BOM (EF BB BF); save as UTF-8 without BOM`);
  }
  console.log(`Running ${command.label}`);
  const beforeReports = snapshotReportsEntries();
  const startedAt = process.hrtime.bigint();
  const result = spawnSync(powershellExecutable, command.arguments, {
    cwd: PROJECT_ROOT,
    stdio: 'inherit',
    windowsHide: true,
  });

  if (result.error) throw result.error;
  const seconds = (Number(process.hrtime.bigint() - startedAt) / 1e9).toFixed(1);
  if (result.status !== 0) {
    throw new Error(`${command.label} failed with exit code ${result.status ?? 'unknown'} after ${seconds}s`);
  }
  const leakedReports = findLeakedReportsEntries(beforeReports, snapshotReportsEntries());
  if (leakedReports.length > 0) {
    throw new Error(`${command.label} leaked untracked artifact(s) under reports/: ${leakedReports.join(', ')}`);
  }
  console.log(`Passed ${command.label} in ${seconds}s`);
}

function runParallel(commands, powershellExecutable, maxJobs) {
  if (commands.length === 0) return Promise.resolve();
  for (const command of commands) {
    if (command.scriptPath && hasUtf8Bom(command.scriptPath)) {
      throw new Error(`${command.label} has a UTF-8 BOM (EF BB BF); save as UTF-8 without BOM`);
    }
  }
  const effectiveJobs = Math.min(maxJobs, commands.length);
  const beforeReports = snapshotReportsEntries();
  return new Promise((resolve, reject) => {
    const failures = [];
    const pending = commands.map((command, orderIndex) => ({
      command,
      orderIndex,
      conflictGroup: getConflictGroup(command),
      writesUnignoredReports: isUnignoredReportsWriter(command),
    }));
    const activeGroups = new Set();
    let activeUnignoredReportsWriters = 0;
    let activeCount = 0;
    let settled = false;

    const launchNext = () => {
      while (!settled && activeCount < effectiveJobs && pending.length > 0) {
        const pickIndex = pending.findIndex((item) => {
          if (item.conflictGroup && activeGroups.has(item.conflictGroup)) return false;
          if (item.conflictGroup === 'reports-git-status' && activeUnignoredReportsWriters > 0) return false;
          if (item.writesUnignoredReports && activeGroups.has('reports-git-status')) return false;
          return true;
        });
        if (pickIndex === -1) break;
        const { command, orderIndex, conflictGroup, writesUnignoredReports } = pending.splice(pickIndex, 1)[0];
        if (conflictGroup) activeGroups.add(conflictGroup);
        if (writesUnignoredReports) activeUnignoredReportsWriters += 1;
        activeCount += 1;
        const startedAt = process.hrtime.bigint();
        const child = spawn(powershellExecutable, command.arguments, {
          cwd: PROJECT_ROOT,
          env: { ...process.env, CODEX_TEST_RUNNER_PARALLEL_JOBS: String(effectiveJobs) },
          stdio: ['ignore', 'pipe', 'pipe'],
          windowsHide: true,
        });
        const stdoutChunks = [];
        const stderrChunks = [];
        child.stdout.on('data', (chunk) => stdoutChunks.push(chunk));
        child.stderr.on('data', (chunk) => stderrChunks.push(chunk));
        child.on('error', (error) => {
          if (settled) return;
          settled = true;
          reject(error);
        });
        child.on('close', (code) => {
          if (settled) return;
          const seconds = (Number(process.hrtime.bigint() - startedAt) / 1e9).toFixed(1);
          console.log(`Running ${command.label}`);
          if (stdoutChunks.length > 0) process.stdout.write(Buffer.concat(stdoutChunks));
          if (stderrChunks.length > 0) process.stderr.write(Buffer.concat(stderrChunks));
          if (code !== 0) {
            failures.push({
              orderIndex,
              message: `${command.label} failed with exit code ${code ?? 'unknown'} after ${seconds}s`,
            });
          } else {
            console.log(`Passed ${command.label} in ${seconds}s`);
          }
          if (conflictGroup) activeGroups.delete(conflictGroup);
          if (writesUnignoredReports) activeUnignoredReportsWriters -= 1;
          activeCount -= 1;
          if (pending.length === 0 && activeCount === 0) {
            if (failures.length > 0) {
              failures.sort((left, right) => left.orderIndex - right.orderIndex);
              reject(new Error(failures.map((item) => item.message).join('\n')));
              return;
            }
            const leakedReports = findLeakedReportsEntries(beforeReports, snapshotReportsEntries());
            if (leakedReports.length > 0) {
              reject(new Error(`Parallel PowerShell batch leaked untracked artifact(s) under reports/: ${leakedReports.join(', ')}`));
              return;
            }
            resolve();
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
  const options = { list: false, module: null, profile: 'fixture', only: null, skip: null, jobs: 1 };
  let profileWasSet = false;
  let jobsWasSet = false;
  for (let index = 0; index < args.length; index += 1) {
    const argument = args[index];
    if (argument === '--list') {
      if (options.list) throw new Error('--list may only be specified once');
      options.list = true;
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
        throw new Error(`${argument} requires a label regex`);
      }
      const key = argument === '--only' ? 'only' : 'skip';
      if (options[key]) throw new Error(`${argument} may only be specified once`);
      try {
        new RegExp(args[index], 'i');
      } catch {
        throw new Error(`${argument} received an invalid regex: ${args[index]}`);
      }
      options[key] = args[index];
    } else {
      throw new Error('Usage: node scripts/Run-PowerShellTests.cjs [--list] [--jobs <n>] [--module <id> [--profile <name>]] [--only <labelRegex>] [--skip <labelRegex>]');
    }
  }
  if (profileWasSet && !options.module) {
    throw new Error('--profile requires --module');
  }
  return options;
}

async function main(args) {
  const options = parseArguments(args);
  const commands = buildCommands(options.module, options.profile, options.only, options.skip);
  if ((options.only || options.skip) && commands.length === 0) {
    throw new Error('No tests selected by the given --only/--skip filters');
  }
  if (options.list) {
    for (const command of commands) console.log(command.label);
    return;
  }
  const powershellExecutable = getPowerShellExecutable();

  if (options.jobs <= 1 || commands.length <= 1) {
    for (const command of commands) run(command, powershellExecutable);
    return;
  }
  const serialCommands = commands.filter((command) => (
    command.scriptPath && SERIAL_POWERSHELL_TESTS.has(path.basename(command.scriptPath).toLowerCase())
  ));
  const parallelCommands = orderParallelCommands(commands.filter((command) => (
    !command.scriptPath || !SERIAL_POWERSHELL_TESTS.has(path.basename(command.scriptPath).toLowerCase())
  )));
  for (const command of serialCommands) run(command, powershellExecutable);
  await runParallel(parallelCommands, powershellExecutable, options.jobs);
}

module.exports = {
  HEAVY_POWERSHELL_PRIORITY,
  POWERSHELL_CONFLICT_GROUPS,
  SERIAL_POWERSHELL_TESTS,
  buildCommands,
  findLeakedReportsEntries,
  getConflictGroup,
  hasUtf8Bom,
  orderParallelCommands,
  parseArguments,
  runParallel,
  snapshotReportsEntries,
};

if (require.main === module) {
  Promise.resolve()
    .then(() => main(process.argv.slice(2)))
    .catch((error) => {
      console.error(error.message);
      process.exitCode = 1;
    });
}
