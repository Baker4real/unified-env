'use strict';

const { spawnSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

// Data-driven drift detector and auto-repair orchestrator for repo-managed scripts
// deployed into D:\Codex\.codex\scripts. Driven by managed/codex-scripts/ownership.json
// and invoked automatically from .githooks/{post-commit,post-merge,post-checkout,post-rewrite}
// on the canonical main checkout, or manually via `--check` / `--apply`.

const DEFAULT_REPO_ROOT = path.resolve(__dirname, '..');
const DEFAULT_CODEX_ROOT = 'D:\\Codex\\.codex';
const DEFAULT_EVIDENCE_BASE = 'D:\\agents\\run-evidence';
const DEPLOYER_OWNER_RE = /^scripts\/Deploy-[A-Za-z0-9-]+\.ps1$/;

const DEPLOYER_SPECS = {
  'scripts/Deploy-HostDiagnostics.ps1': {
    buildArgs({ repoRoot, targetRoot, evidenceBase }) {
      return [
        '-NoProfile', '-NonInteractive',
        '-File', path.join(repoRoot, 'scripts', 'Deploy-HostDiagnostics.ps1'),
        '-Mode', 'Apply',
        '-SourceRoot', path.join(repoRoot, 'managed', 'host-diagnostics'),
        '-TargetRoot', targetRoot,
        '-EvidenceRoot', path.join(evidenceBase, 'host-diagnostics-deployment'),
        '-Summary',
      ];
    },
  },
  'scripts/Deploy-SkillInstallGuarded.ps1': {
    buildArgs({ repoRoot, codexRoot, evidenceBase, allowUncommitted, pythonPath }) {
      const args = [
        '-NoProfile', '-NonInteractive',
        '-File', path.join(repoRoot, 'scripts', 'Deploy-SkillInstallGuarded.ps1'),
        '-SourceRoot', path.join(repoRoot, 'modules', 'skill-supply-chain', 'implementation'),
        '-CodexRoot', codexRoot,
        '-EvidenceRoot', path.join(evidenceBase, 'skill-install-guarded-deployment'),
        '-Confirm:$false',
      ];
      if (pythonPath) args.push('-PythonPath', pythonPath);
      if (allowUncommitted) args.push('-AllowUncommittedSource');
      return args;
    },
  },
  'scripts/Deploy-RetiredSkillCleanup.ps1': {
    buildArgs({ repoRoot, codexRoot, evidenceBase }) {
      return [
        '-NoProfile', '-NonInteractive',
        '-File', path.join(repoRoot, 'scripts', 'Deploy-RetiredSkillCleanup.ps1'),
        '-SourceRoot', path.join(repoRoot, 'scripts'),
        '-CodexRoot', codexRoot,
        '-EvidenceRoot', path.join(evidenceBase, 'retired-skill-cleanup'),
        '-Confirm:$false',
      ];
    },
  },
  'scripts/Deploy-GitHubDefaultBranchSkillOverlay.ps1': {
    buildArgs({ repoRoot, codexRoot, evidenceBase }) {
      return [
        '-NoProfile', '-NonInteractive',
        '-File', path.join(repoRoot, 'scripts', 'Deploy-GitHubDefaultBranchSkillOverlay.ps1'),
        '-SourceRoot', path.join(repoRoot, 'scripts'),
        '-CodexRoot', codexRoot,
        '-EvidenceRoot', path.join(evidenceBase, 'github-default-branch-skill-policy'),
        '-Confirm:$false',
      ];
    },
  },
};

function normalizePathKey(value, platform = process.platform) {
  let resolved = path.resolve(value);
  try {
    resolved = fs.realpathSync.native(resolved);
  } catch {
    // Keep path.resolve result when path does not yet exist.
  }
  const trimmed = resolved.replace(/[\\/]+$/, '');
  return platform === 'win32' ? trimmed.toLowerCase() : trimmed;
}

function sha256File(filePath) {
  return crypto.createHash('sha256').update(fs.readFileSync(filePath)).digest('hex').toUpperCase();
}

function safeLstat(filePath) {
  try {
    return fs.lstatSync(filePath);
  } catch {
    return null;
  }
}

function runProcess(command, args, { cwd, env, timeoutMs = 120000 } = {}) {
  const result = spawnSync(command, args, {
    cwd,
    env,
    encoding: 'utf8',
    timeout: timeoutMs,
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  if (result.error) {
    return {
      ok: false,
      status: null,
      stdout: String(result.stdout || ''),
      stderr: String(result.stderr || ''),
      error: result.error.code || result.error.message,
    };
  }
  return {
    ok: result.status === 0,
    status: result.status,
    stdout: String(result.stdout || ''),
    stderr: String(result.stderr || ''),
    error: null,
  };
}

function readManagedEntries(repoRoot, registryPath = path.join(repoRoot, 'managed', 'codex-scripts', 'ownership.json')) {
  const raw = JSON.parse(fs.readFileSync(registryPath, 'utf8'));
  if (!raw || raw.artifactType !== 'env-governance.codex-scripts-ownership' || raw.schemaVersion !== 1 || !Array.isArray(raw.entries)) {
    throw new Error(`Invalid ownership registry schema: ${registryPath}`);
  }
  const entries = [];
  const unsupportedSet = new Set();
  for (const entry of raw.entries) {
    if (!entry || typeof entry.path !== 'string' || typeof entry.owner !== 'string') continue;
    if (typeof entry.source !== 'string' || !entry.source.trim()) continue;
    if (!DEPLOYER_OWNER_RE.test(entry.owner)) continue;
    if (!Object.prototype.hasOwnProperty.call(DEPLOYER_SPECS, entry.owner)) {
      unsupportedSet.add(entry.owner);
    }
    entries.push({
      path: entry.path,
      owner: entry.owner,
      source: entry.source,
    });
  }
  return { entries, unsupportedDeployers: [...unsupportedSet].sort() };
}

function detectDrift(repoRoot, targetRoot, entries) {
  const drifted = [];
  const unsafe = [];
  const byDeployer = new Map();

  for (const entry of entries) {
    const sourcePath = path.join(repoRoot, ...entry.source.split('/'));
    const targetPath = path.join(targetRoot, ...entry.path.split('/'));
    const sourceStat = safeLstat(sourcePath);
    if (!sourceStat || !sourceStat.isFile() || sourceStat.isSymbolicLink()) {
      unsafe.push({ path: entry.path, owner: entry.owner, source: entry.source, reason: 'source-missing-or-unsafe' });
      continue;
    }
    const sourceSha256 = sha256File(sourcePath);
    const targetStat = safeLstat(targetPath);
    let reason = null;
    let targetSha256 = null;
    if (!targetStat) {
      reason = 'missing';
    } else if (targetStat.isSymbolicLink() || !targetStat.isFile()) {
      unsafe.push({ path: entry.path, owner: entry.owner, source: entry.source, reason: 'target-not-regular-file' });
      continue;
    } else {
      targetSha256 = sha256File(targetPath);
      if (targetSha256 !== sourceSha256) reason = 'different';
    }
    if (reason) {
      const item = { path: entry.path, owner: entry.owner, source: entry.source, reason, sourceSha256, targetSha256 };
      drifted.push(item);
      if (!byDeployer.has(entry.owner)) byDeployer.set(entry.owner, []);
      byDeployer.get(entry.owner).push(item);
    }
  }

  return {
    entriesChecked: entries.length,
    drifted,
    unsafe,
    byDeployer,
  };
}

function findUncommittedSources(repoRoot, sourceRelPaths, gitRunner = (args) => runProcess('git', args, { cwd: repoRoot, timeoutMs: 10000 })) {
  const uniquePaths = [...new Set(sourceRelPaths)];
  if (uniquePaths.length === 0) return { ok: true, uncommitted: [] };
  const res = gitRunner(['-C', repoRoot, 'status', '--porcelain=v1', '-z', '--', ...uniquePaths]);
  if (!res.ok) return { ok: false, uncommitted: uniquePaths, error: res.error || res.stderr.trim() };
  const uncommitted = [];
  const records = res.stdout.split('\0');
  for (let i = 0; i < records.length; i += 1) {
    const record = records[i];
    if (record.length < 4) continue;
    const xy = record.slice(0, 2);
    uncommitted.push(record.slice(3));
    if (xy.includes('R') || xy.includes('C')) i += 1;
  }
  return { ok: true, uncommitted };
}

function evaluateHookGate({
  hookName,
  hookArgs = [],
  cwd = process.cwd(),
  expectedRepoRoot = DEFAULT_REPO_ROOT,
  targetRoot = path.join(DEFAULT_CODEX_ROOT, 'scripts'),
  env = process.env,
  platform = process.platform,
  gitRunner = (args) => runProcess('git', args, { cwd, timeoutMs: 10000 }),
}) {
  if (platform !== 'win32') return { allowed: false, reason: 'non-windows' };
  if (env.GITHUB_ACTIONS === 'true' || env.CI === 'true' || env.CI === '1') {
    return { allowed: false, reason: 'ci-environment' };
  }
  if (env.UNIFIED_ENV_SKIP_AUTO_SYNC === '1') return { allowed: false, reason: 'opt-out-env' };
  if (hookName === 'post-checkout' && String(hookArgs[2] ?? '') !== '1') {
    return { allowed: false, reason: 'file-checkout' };
  }

  const probe = gitRunner([
    '-C', cwd, 'rev-parse',
    '--show-toplevel', '--git-dir', '--git-common-dir', '--symbolic-full-name', 'HEAD',
  ]);
  if (!probe.ok) return { allowed: false, reason: 'git-rev-parse-failed' };
  const lines = probe.stdout.trim().split(/\r?\n/).map((line) => line.trim());
  if (lines.length < 4) return { allowed: false, reason: 'git-rev-parse-incomplete' };
  const [repoTop, gitDir, gitCommonDir, symbolicHead] = lines;

  if (normalizePathKey(repoTop, platform) !== normalizePathKey(expectedRepoRoot, platform)) {
    return { allowed: false, reason: 'non-canonical-repo' };
  }
  const resolvedGitDir = normalizePathKey(path.resolve(repoTop, gitDir), platform);
  const resolvedCommonDir = normalizePathKey(path.resolve(repoTop, gitCommonDir), platform);
  if (resolvedGitDir !== resolvedCommonDir) {
    return { allowed: false, reason: 'linked-worktree' };
  }
  if (symbolicHead !== 'refs/heads/main') {
    return { allowed: false, reason: 'non-main-branch' };
  }

  const targetStat = safeLstat(targetRoot);
  if (!targetStat || !targetStat.isDirectory() || targetStat.isSymbolicLink()) {
    return { allowed: false, reason: 'target-missing-or-unsafe' };
  }
  return { allowed: true, repoRoot: path.resolve(repoTop) };
}

function summarizeStderr(text) {
  const first = String(text || '').trim().split(/\r?\n/).find((line) => line.trim().length > 0);
  return first ? first.slice(0, 240) : '';
}

function syncManagedScripts({
  mode = 'check',
  hookName = '',
  hookArgs = [],
  cwd = process.cwd(),
  repoRoot = DEFAULT_REPO_ROOT,
  codexRoot = DEFAULT_CODEX_ROOT,
  targetRoot = null,
  evidenceBase = DEFAULT_EVIDENCE_BASE,
  registryPath = null,
  allowUncommitted = false,
  pythonPath = null,
  env = process.env,
  platform = process.platform,
  gitRunner = null,
  pwshRunner = null,
} = {}) {
  const effectiveTargetRoot = targetRoot || path.join(codexRoot, 'scripts');
  let activeRepoRoot = path.resolve(repoRoot);
  const runGit = gitRunner || ((args) => runProcess('git', args, { cwd: activeRepoRoot, env, timeoutMs: 10000 }));
  const runPwsh = pwshRunner || ((args) => runProcess('pwsh', args, { cwd: activeRepoRoot, env, timeoutMs: 120000 }));

  if (mode === 'hook') {
    const gate = evaluateHookGate({
      hookName,
      hookArgs,
      cwd,
      expectedRepoRoot: activeRepoRoot,
      targetRoot: effectiveTargetRoot,
      env,
      platform,
      gitRunner: gitRunner || ((args) => runProcess('git', args, { cwd, env, timeoutMs: 10000 })),
    });
    if (!gate.allowed) {
      return {
        schemaVersion: 1,
        mode,
        hookName,
        ok: true,
        status: 'skipped',
        reason: gate.reason,
        entriesChecked: 0,
        driftedCount: 0,
        deployed: [],
        skippedDeployers: [],
        failedDeployers: [],
      };
    }
    activeRepoRoot = gate.repoRoot;
  }

  const effectiveRegistry = registryPath || path.join(activeRepoRoot, 'managed', 'codex-scripts', 'ownership.json');
  const { entries, unsupportedDeployers } = readManagedEntries(activeRepoRoot, effectiveRegistry);
  const before = detectDrift(activeRepoRoot, effectiveTargetRoot, entries);

  if (mode === 'check') {
    const clean = before.drifted.length === 0 && before.unsafe.length === 0 && unsupportedDeployers.length === 0;
    return {
      schemaVersion: 1,
      mode,
      ok: clean,
      status: clean ? 'in-sync' : (before.unsafe.length > 0 || unsupportedDeployers.length > 0 ? 'error' : 'drift'),
      repoRoot: activeRepoRoot,
      targetRoot: effectiveTargetRoot,
      entriesChecked: before.entriesChecked,
      driftedCount: before.drifted.length,
      drifted: before.drifted,
      unsafe: before.unsafe,
      unsupportedDeployers,
    };
  }

  if (before.drifted.length === 0 && before.unsafe.length === 0 && unsupportedDeployers.length === 0) {
    return {
      schemaVersion: 1,
      mode,
      hookName: hookName || undefined,
      ok: true,
      status: 'in-sync',
      repoRoot: activeRepoRoot,
      targetRoot: effectiveTargetRoot,
      entriesChecked: before.entriesChecked,
      driftedCount: 0,
      deployed: [],
      skippedDeployers: [],
      failedDeployers: [],
      unsafe: [],
      unsupportedDeployers: [],
    };
  }

  const deployed = [];
  const skippedDeployers = [];
  const failedDeployers = [];

  const allSourcesByOwner = new Map();
  for (const entry of entries) {
    if (!allSourcesByOwner.has(entry.owner)) allSourcesByOwner.set(entry.owner, []);
    allSourcesByOwner.get(entry.owner).push(entry.source);
  }

  for (const [owner, items] of before.byDeployer.entries()) {
    const spec = DEPLOYER_SPECS[owner];
    if (!spec) {
      failedDeployers.push({ owner, files: items.map((x) => x.path), reason: 'unsupported-deployer' });
      continue;
    }
    if (mode === 'hook' && !allowUncommitted) {
      const ownerSources = allSourcesByOwner.get(owner) || items.map((x) => x.source);
      const dirtyCheck = findUncommittedSources(activeRepoRoot, ownerSources, runGit);
      if (!dirtyCheck.ok) {
        skippedDeployers.push({ owner, files: items.map((x) => x.path), reason: 'git-status-failed', detail: dirtyCheck.error });
        continue;
      }
      if (dirtyCheck.uncommitted.length > 0) {
        skippedDeployers.push({ owner, files: items.map((x) => x.path), reason: 'uncommitted-source', uncommitted: dirtyCheck.uncommitted });
        continue;
      }
    }

    const args = spec.buildArgs({
      repoRoot: activeRepoRoot,
      codexRoot,
      targetRoot: effectiveTargetRoot,
      evidenceBase,
      allowUncommitted,
      pythonPath,
    });
    const res = runPwsh(args);
    if (!res.ok) {
      failedDeployers.push({
        owner,
        files: items.map((x) => x.path),
        reason: res.error ? `launch-failed:${res.error}` : `exit-${res.status}`,
        detail: summarizeStderr(res.stderr || res.stdout),
      });
      continue;
    }
    deployed.push({ owner, files: items.map((x) => x.path) });
  }

  const after = detectDrift(activeRepoRoot, effectiveTargetRoot, entries);
  const skippedOwners = new Set(skippedDeployers.map((d) => d.owner));
  const remainingUnexplained = after.drifted.filter((item) => !skippedOwners.has(item.owner));
  const ok = failedDeployers.length === 0
    && remainingUnexplained.length === 0
    && after.unsafe.length === 0
    && unsupportedDeployers.length === 0;

  let status = 'synced';
  if (!ok) status = 'failed';
  else if (skippedDeployers.length > 0) status = deployed.length > 0 ? 'partial-skipped-uncommitted' : 'skipped-uncommitted';

  return {
    schemaVersion: 1,
    mode,
    hookName: hookName || undefined,
    ok,
    status,
    repoRoot: activeRepoRoot,
    targetRoot: effectiveTargetRoot,
    entriesChecked: before.entriesChecked,
    driftedCount: before.drifted.length,
    remainingDriftCount: after.drifted.length,
    deployed,
    skippedDeployers,
    failedDeployers,
    unsafe: after.unsafe,
    unsupportedDeployers,
  };
}

function parseCliArgs(argv, env = process.env) {
  const opts = {
    mode: 'check',
    hookName: '',
    hookArgs: [],
    repoRoot: DEFAULT_REPO_ROOT,
    codexRoot: env.UNIFIED_ENV_CODEX_ROOT || DEFAULT_CODEX_ROOT,
    targetRoot: null,
    evidenceBase: env.UNIFIED_ENV_EVIDENCE_BASE || DEFAULT_EVIDENCE_BASE,
    allowUncommitted: false,
    pythonPath: env.PYTHON_PATH || null,
    json: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--check') opts.mode = 'check';
    else if (arg === '--apply') opts.mode = 'apply';
    else if (arg === '--hook') {
      opts.mode = 'hook';
      opts.hookName = argv[++i] || '';
      opts.hookArgs = argv.slice(i + 1);
      break;
    } else if (arg === '--repo-root') opts.repoRoot = argv[++i];
    else if (arg === '--codex-root') opts.codexRoot = argv[++i];
    else if (arg === '--target-root') opts.targetRoot = argv[++i];
    else if (arg === '--evidence-base') opts.evidenceBase = argv[++i];
    else if (arg === '--python-path') opts.pythonPath = argv[++i];
    else if (arg === '--allow-uncommitted') opts.allowUncommitted = true;
    else if (arg === '--json') opts.json = true;
    else throw new Error(`Unknown argument: ${arg}`);
  }
  return opts;
}

function formatHookNotice(report) {
  const lines = [];
  if (report.deployed.length > 0) {
    const totalFiles = report.deployed.reduce((sum, d) => sum + d.files.length, 0);
    const names = report.deployed.map((d) => path.basename(d.owner)).join(', ');
    lines.push(`[auto-sync:${report.hookName}] 已自动同步 ${totalFiles} 项受管脚本至 ${report.targetRoot}（${names}）。`);
  }
  for (const skipped of report.skippedDeployers) {
    lines.push(`[auto-sync:${report.hookName}] 跳过 ${path.basename(skipped.owner)}（${skipped.reason}：${(skipped.uncommitted || skipped.files).join(', ')}）。`);
  }
  for (const failed of report.failedDeployers) {
    lines.push(`[auto-sync:${report.hookName}] 警告：${path.basename(failed.owner)} 同步失败（${failed.reason}${failed.detail ? `：${failed.detail}` : ''}）；可手动运行 node scripts/Sync-CodexManagedScripts.cjs --apply。`);
  }
  if (report.unsafe && report.unsafe.length > 0) {
    lines.push(`[auto-sync:${report.hookName}] 警告：发现不安全路径（${report.unsafe.map((u) => `${u.path}:${u.reason}`).join(', ')}）。`);
  }
  if (report.unsupportedDeployers && report.unsupportedDeployers.length > 0) {
    lines.push(`[auto-sync:${report.hookName}] 警告：ownership.json 包含未接入自动同步的部署器（${report.unsupportedDeployers.join(', ')}）。`);
  }
  return lines.join('\n');
}

function main(argv) {
  const opts = parseCliArgs(argv);
  const report = syncManagedScripts(opts);
  if (opts.mode === 'hook') {
    const notice = formatHookNotice(report);
    if (notice) console.error(notice);
    return 0;
  }
  console.log(JSON.stringify(report));
  return report.ok ? 0 : 1;
}

if (require.main === module) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (error) {
    const isHook = process.argv.includes('--hook');
    if (isHook) {
      console.error(`[auto-sync] 警告：自动同步异常（${error.message}）；可手动运行 node scripts/Sync-CodexManagedScripts.cjs --apply。`);
      process.exitCode = 0;
    } else {
      console.log(JSON.stringify({ schemaVersion: 1, ok: false, status: 'error', error: error.message }));
      process.exitCode = 1;
    }
  }
}

module.exports = {
  DEFAULT_CODEX_ROOT,
  DEFAULT_EVIDENCE_BASE,
  DEFAULT_REPO_ROOT,
  DEPLOYER_SPECS,
  detectDrift,
  evaluateHookGate,
  findUncommittedSources,
  formatHookNotice,
  normalizePathKey,
  parseCliArgs,
  readManagedEntries,
  syncManagedScripts,
};
