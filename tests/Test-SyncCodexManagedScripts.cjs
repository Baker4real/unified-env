'use strict';

const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const PROJECT_ROOT = path.resolve(__dirname, '..');
const SCRIPT_PATH = path.join(PROJECT_ROOT, 'scripts', 'Sync-CodexManagedScripts.cjs');
const {
  DEPLOYER_SPECS,
  detectDrift,
  evaluateHookGate,
  findUncommittedSources,
  formatHookNotice,
  readManagedEntries,
  syncManagedScripts,
} = require(SCRIPT_PATH);

function makeDTempRoot(prefix) {
  const candidates = ['D:\\Codex\\temp', os.tmpdir()];
  for (const base of candidates) {
    if (/^d:\\/i.test(path.resolve(base))) {
      fs.mkdirSync(base, { recursive: true });
      return fs.mkdtempSync(path.join(base, prefix));
    }
  }
  const fallback = 'D:\\agents\\run-evidence\\sync-codex-scripts-tests';
  fs.mkdirSync(fallback, { recursive: true });
  return fs.mkdtempSync(path.join(fallback, prefix));
}

function cleanHookEnv(extra = {}) {
  const env = { ...process.env, ...extra };
  delete env.CI;
  delete env.GITHUB_ACTIONS;
  delete env.UNIFIED_ENV_SKIP_AUTO_SYNC;
  return env;
}

function sha256(filePath) {
  return crypto.createHash('sha256').update(fs.readFileSync(filePath)).digest('hex').toUpperCase();
}

function copyTree(src, dst) {
  fs.mkdirSync(dst, { recursive: true });
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    const s = path.join(src, entry.name);
    const d = path.join(dst, entry.name);
    if (entry.isDirectory()) copyTree(s, d);
    else if (entry.isFile()) fs.copyFileSync(s, d);
  }
}

// 1. Live registry coverage: every repo Deploy-*.ps1 owner with a source in ownership.json
// must be supported by Sync-CodexManagedScripts.cjs so new deployers never silently drift.
{
  const { entries, unsupportedDeployers } = readManagedEntries(PROJECT_ROOT);
  assert.deepEqual(unsupportedDeployers, [], `Unsupported deployers in ownership.json: ${unsupportedDeployers.join(', ')}`);
  assert.ok(entries.length >= 50, `Expected >= 50 repo-deployed entries, got ${entries.length}`);
  const owners = new Set(entries.map((e) => e.owner));
  for (const knownOwner of Object.keys(DEPLOYER_SPECS)) {
    assert.ok(owners.has(knownOwner), `Expected ownership.json to include ${knownOwner}`);
  }
}

// 2. Hook scripts must stay LF-only, BOM-free, and wire each lifecycle hook to Sync-CodexManagedScripts.cjs.
for (const hookName of ['post-commit', 'post-merge', 'post-checkout', 'post-rewrite']) {
  const hookPath = path.join(PROJECT_ROOT, '.githooks', hookName);
  const raw = fs.readFileSync(hookPath);
  assert.ok(!(raw.length >= 3 && raw[0] === 0xef && raw[1] === 0xbb && raw[2] === 0xbf), `${hookName} must not have UTF-8 BOM`);
  assert.ok(!raw.includes(0x0d), `${hookName} must stay LF-only`);
  const text = raw.toString('utf8');
  assert.match(text, new RegExp(`Sync-CodexManagedScripts\\.cjs" --hook ${hookName}\\b`), `${hookName} must invoke Sync-CodexManagedScripts.cjs`);
}

// 3. Hook gate safety invariants: reject CI, opt-out, non-Windows, file checkout, non-canonical repo,
// linked worktrees, non-main branches, detached HEAD, and missing/symlink target directories.
{
  const scratch = makeDTempRoot('sync-gate-');
  try {
    const repo = path.join(scratch, 'repo');
    const target = path.join(scratch, 'scripts');
    const other = path.join(scratch, 'other');
    fs.mkdirSync(repo, { recursive: true });
    fs.mkdirSync(target, { recursive: true });
    fs.mkdirSync(other, { recursive: true });

    const okGit = () => ({ ok: true, stdout: `${repo}\n.git\n.git\nrefs/heads/main\n`, stderr: '' });
    const baseOpts = {
      hookName: 'post-commit',
      hookArgs: [],
      cwd: repo,
      expectedRepoRoot: repo,
      targetRoot: target,
      env: cleanHookEnv(),
      platform: 'win32',
      gitRunner: okGit,
    };

    assert.equal(evaluateHookGate(baseOpts).allowed, true);
    assert.deepEqual(evaluateHookGate({ ...baseOpts, platform: 'linux' }), { allowed: false, reason: 'non-windows' });
    assert.deepEqual(evaluateHookGate({ ...baseOpts, env: { ...baseOpts.env, GITHUB_ACTIONS: 'true' } }), { allowed: false, reason: 'ci-environment' });
    assert.deepEqual(evaluateHookGate({ ...baseOpts, env: { ...baseOpts.env, CI: 'true' } }), { allowed: false, reason: 'ci-environment' });
    assert.deepEqual(evaluateHookGate({ ...baseOpts, env: { ...baseOpts.env, UNIFIED_ENV_SKIP_AUTO_SYNC: '1' } }), { allowed: false, reason: 'opt-out-env' });
    assert.deepEqual(evaluateHookGate({ ...baseOpts, hookName: 'post-checkout', hookArgs: ['aaa', 'bbb', '0'] }), { allowed: false, reason: 'file-checkout' });
    assert.equal(evaluateHookGate({ ...baseOpts, hookName: 'post-checkout', hookArgs: ['aaa', 'bbb', '1'] }).allowed, true);
    assert.deepEqual(evaluateHookGate({ ...baseOpts, expectedRepoRoot: other }), { allowed: false, reason: 'non-canonical-repo' });
    assert.deepEqual(
      evaluateHookGate({ ...baseOpts, gitRunner: () => ({ ok: true, stdout: `${repo}\n${path.join(other, 'worktrees', 'wt')}\n${path.join(other, '.git')}\nrefs/heads/main\n`, stderr: '' }) }),
      { allowed: false, reason: 'linked-worktree' },
    );
    assert.deepEqual(
      evaluateHookGate({ ...baseOpts, gitRunner: () => ({ ok: true, stdout: `${repo}\n.git\n.git\nrefs/heads/feature\n`, stderr: '' }) }),
      { allowed: false, reason: 'non-main-branch' },
    );
    assert.deepEqual(
      evaluateHookGate({ ...baseOpts, gitRunner: () => ({ ok: true, stdout: `${repo}\n.git\n.git\nHEAD\n`, stderr: '' }) }),
      { allowed: false, reason: 'non-main-branch' },
    );
    assert.deepEqual(evaluateHookGate({ ...baseOpts, targetRoot: path.join(scratch, 'absent') }), { allowed: false, reason: 'target-missing-or-unsafe' });
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true, maxRetries: 3 });
  }
}

// 4. Uncommitted-source guard in hook mode: skip any deployer whose bundle has uncommitted edits
// while still syncing other clean deployers.
{
  const scratch = makeDTempRoot('sync-dirty-');
  try {
    const repo = path.join(scratch, 'repo');
    const codexRoot = path.join(scratch, 'codex');
    const targetRoot = path.join(codexRoot, 'scripts');
    fs.mkdirSync(path.join(repo, 'managed', 'host-diagnostics'), { recursive: true });
    fs.mkdirSync(path.join(repo, 'scripts'), { recursive: true });
    fs.mkdirSync(targetRoot, { recursive: true });

    fs.writeFileSync(path.join(repo, 'managed', 'host-diagnostics', 'a.ps1'), 'source-a\n');
    fs.writeFileSync(path.join(repo, 'scripts', 'retired-skill-menu-surface.cjs'), 'source-b\n');
    fs.writeFileSync(path.join(targetRoot, 'a.ps1'), 'stale-a\n');
    fs.writeFileSync(path.join(targetRoot, 'retired-skill-menu-surface.cjs'), 'stale-b\n');

    const registryPath = path.join(scratch, 'ownership.json');
    fs.writeFileSync(registryPath, JSON.stringify({
      artifactType: 'env-governance.codex-scripts-ownership',
      schemaVersion: 1,
      entries: [
        { path: 'a.ps1', owner: 'scripts/Deploy-HostDiagnostics.ps1', source: 'managed/host-diagnostics/a.ps1' },
        { path: 'retired-skill-menu-surface.cjs', owner: 'scripts/Deploy-RetiredSkillCleanup.ps1', source: 'scripts/retired-skill-menu-surface.cjs' },
      ],
    }));

    const pwshCalls = [];
    const fakeGit = (args) => {
      if (args.includes('rev-parse')) {
        return { ok: true, stdout: `${repo}\n.git\n.git\nrefs/heads/main\n`, stderr: '' };
      }
      if (args.includes('status')) {
        if (args.includes('managed/host-diagnostics/a.ps1')) {
          return { ok: true, stdout: ' M managed/host-diagnostics/a.ps1\0', stderr: '' };
        }
        return { ok: true, stdout: '', stderr: '' };
      }
      throw new Error(`Unexpected git args: ${args.join(' ')}`);
    };
    const fakePwsh = (args) => {
      pwshCalls.push(args);
      // Simulate Deploy-RetiredSkillCleanup updating target.
      fs.copyFileSync(
        path.join(repo, 'scripts', 'retired-skill-menu-surface.cjs'),
        path.join(targetRoot, 'retired-skill-menu-surface.cjs'),
      );
      return { ok: true, status: 0, stdout: '{"ok":true}', stderr: '' };
    };

    const report = syncManagedScripts({
      mode: 'hook',
      hookName: 'post-commit',
      cwd: repo,
      repoRoot: repo,
      codexRoot,
      targetRoot,
      evidenceBase: path.join(scratch, 'evidence'),
      registryPath,
      env: cleanHookEnv(),
      platform: 'win32',
      gitRunner: fakeGit,
      pwshRunner: fakePwsh,
    });
    assert.equal(report.ok, true);
    assert.equal(report.status, 'partial-skipped-uncommitted');
    assert.equal(report.deployed.length, 1);
    assert.equal(report.deployed[0].owner, 'scripts/Deploy-RetiredSkillCleanup.ps1');
    assert.equal(report.skippedDeployers.length, 1);
    assert.equal(report.skippedDeployers[0].owner, 'scripts/Deploy-HostDiagnostics.ps1');
    assert.equal(report.skippedDeployers[0].reason, 'uncommitted-source');
    assert.equal(pwshCalls.length, 1);
    assert.equal(fs.readFileSync(path.join(targetRoot, 'a.ps1'), 'utf8'), 'stale-a\n');
    assert.equal(fs.readFileSync(path.join(targetRoot, 'retired-skill-menu-surface.cjs'), 'utf8'), 'source-b\n');
    const notice = formatHookNotice(report);
    assert.match(notice, /已自动同步 1 项受管脚本/);
    assert.match(notice, /跳过 Deploy-HostDiagnostics\.ps1/);

    // Rename record parsing sanity check.
    const renamed = findUncommittedSources(repo, ['x.ps1'], () => ({
      ok: true,
      stdout: 'R  new.ps1\0old.ps1\0 M y.ps1\0',
      stderr: '',
    }));
    assert.deepEqual(renamed, { ok: true, uncommitted: ['new.ps1', 'y.ps1'] });
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true, maxRetries: 3 });
  }
}

// 5. Real CLI multi-deployer end-to-end check -> apply -> check against the actual repo deployers
// (Deploy-HostDiagnostics, Deploy-SkillInstallGuarded, Deploy-RetiredSkillCleanup, Deploy-GitHubDefaultBranchSkillOverlay)
// into an isolated D-drive CodexRoot. Cleans up temp CodexRoot and newly created evidence runs in finally.
{
  const scratch = makeDTempRoot('sync-e2e-');
  const codexRoot = path.join(scratch, 'codex');
  const targetRoot = path.join(codexRoot, 'scripts');
  const evidenceBase = 'D:\\agents\\run-evidence';
  const evidenceSubdirs = [
    'host-diagnostics-deployment',
    'skill-install-guarded-deployment',
    'retired-skill-cleanup',
    'github-default-branch-skill-policy',
  ];
  const beforeEvidence = new Map();
  for (const sub of evidenceSubdirs) {
    const dir = path.join(evidenceBase, sub);
    beforeEvidence.set(sub, new Set(fs.existsSync(dir) ? fs.readdirSync(dir) : []));
  }
  try {
    const { entries } = readManagedEntries(PROJECT_ROOT);
    for (const entry of entries) {
      const dst = path.join(targetRoot, ...entry.path.split('/'));
      fs.mkdirSync(path.dirname(dst), { recursive: true });
      fs.copyFileSync(path.join(PROJECT_ROOT, ...entry.source.split('/')), dst);
    }

    // Inject 1 drift per deployer (4 total).
    const mutated = [
      'Get-TaskbarSnapshot.ps1',
      'install_skill_guarded_activation.py',
      'retired-skill-menu-surface.cjs',
      'Apply-GitHubDefaultBranchSkillOverlay.cjs',
    ];
    for (const rel of mutated) {
      fs.appendFileSync(path.join(targetRoot, ...rel.split('/')), '\n# injected drift\n');
    }

    const checkBefore = spawnSync(process.execPath, [
      SCRIPT_PATH, '--check', '--codex-root', codexRoot, '--evidence-base', evidenceBase,
    ], { encoding: 'utf8', windowsHide: true });
    assert.equal(checkBefore.status, 1, `Expected check exit 1 on drift: ${checkBefore.stdout} ${checkBefore.stderr}`);
    const beforeReport = JSON.parse(checkBefore.stdout);
    assert.equal(beforeReport.status, 'drift');
    assert.equal(beforeReport.driftedCount, 4);

    const applyRes = spawnSync(process.execPath, [
      SCRIPT_PATH, '--apply', '--allow-uncommitted', '--codex-root', codexRoot, '--evidence-base', evidenceBase,
    ], { encoding: 'utf8', windowsHide: true, timeout: 120000 });
    assert.equal(applyRes.status, 0, `Expected apply exit 0: ${applyRes.stdout} ${applyRes.stderr}`);
    const applyReport = JSON.parse(applyRes.stdout);
    assert.equal(applyReport.ok, true);
    assert.equal(applyReport.status, 'synced');
    assert.equal(applyReport.deployed.length, 4);
    assert.equal(applyReport.remainingDriftCount, 0);

    const checkAfter = spawnSync(process.execPath, [
      SCRIPT_PATH, '--check', '--codex-root', codexRoot, '--evidence-base', evidenceBase,
    ], { encoding: 'utf8', windowsHide: true });
    assert.equal(checkAfter.status, 0, `Expected check exit 0 after apply: ${checkAfter.stdout} ${checkAfter.stderr}`);
    const afterReport = JSON.parse(checkAfter.stdout);
    assert.equal(afterReport.status, 'in-sync');
    assert.equal(afterReport.driftedCount, 0);
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true, maxRetries: 3 });
    for (const sub of evidenceSubdirs) {
      const dir = path.join(evidenceBase, sub);
      if (!fs.existsSync(dir)) continue;
      const seen = beforeEvidence.get(sub);
      for (const name of fs.readdirSync(dir)) {
        if (!seen.has(name) && name.startsWith('deploy-')) {
          fs.rmSync(path.join(dir, name), { recursive: true, force: true, maxRetries: 3 });
        }
      }
    }
  }
}

// 6. Real git hook wiring (production default path via git commit + .githooks/post-commit):
// (a) A foreign fixture repo pointing core.hooksPath to PROJECT_ROOT/.githooks MUST skip cleanly without touching target.
// (b) A canonical main checkout committing a managed host-diagnostics change MUST auto-repair the drifted target via Deploy-HostDiagnostics.ps1.
{
  const scratch = makeDTempRoot('sync-git-hook-');
  try {
    // 6a: foreign fixture repo pointing to PROJECT_ROOT/.githooks
    const foreignRepo = path.join(scratch, 'foreign-repo');
    const foreignCodex = path.join(scratch, 'foreign-codex');
    const foreignScripts = path.join(foreignCodex, 'scripts');
    fs.mkdirSync(foreignRepo, { recursive: true });
    fs.mkdirSync(foreignScripts, { recursive: true });
    fs.writeFileSync(path.join(foreignScripts, 'sentinel.txt'), 'untouched');
    assert.equal(spawnSync('git', ['init', '-q', '-b', 'main', foreignRepo], { windowsHide: true }).status, 0);
    const foreignHook = spawnSync('git', [
      '-C', foreignRepo,
      '-c', `core.hooksPath=${path.join(PROJECT_ROOT, '.githooks')}`,
      'hook', 'run', 'post-commit',
    ], {
      encoding: 'utf8',
      env: cleanHookEnv({ UNIFIED_ENV_CODEX_ROOT: foreignCodex, UNIFIED_ENV_EVIDENCE_BASE: path.join(scratch, 'foreign-evidence') }),
      windowsHide: true,
    });
    assert.equal(foreignHook.status, 0, foreignHook.stderr);
    assert.equal(foreignHook.stderr.trim(), '', `Foreign repo hook must stay silent, got: ${foreignHook.stderr}`);
    assert.equal(fs.readFileSync(path.join(foreignScripts, 'sentinel.txt'), 'utf8'), 'untouched');

    // 6b: self-contained canonical main repo running real `git commit` -> `.githooks/post-commit` -> real `Deploy-HostDiagnostics.ps1`
    const canonRepo = path.join(scratch, 'canon-repo');
    const canonCodex = path.join(scratch, 'canon-codex');
    const canonScripts = path.join(canonCodex, 'scripts');
    const canonEvidence = path.join(scratch, 'canon-evidence');
    fs.mkdirSync(path.join(canonRepo, '.githooks'), { recursive: true });
    fs.mkdirSync(path.join(canonRepo, 'scripts'), { recursive: true });
    fs.mkdirSync(path.join(canonRepo, 'managed', 'codex-scripts'), { recursive: true });
    copyTree(path.join(PROJECT_ROOT, 'managed', 'host-diagnostics'), path.join(canonRepo, 'managed', 'host-diagnostics'));
    copyTree(path.join(PROJECT_ROOT, 'managed', 'host-diagnostics'), canonScripts);
    fs.copyFileSync(path.join(PROJECT_ROOT, '.githooks', 'post-commit'), path.join(canonRepo, '.githooks', 'post-commit'));
    fs.copyFileSync(SCRIPT_PATH, path.join(canonRepo, 'scripts', 'Sync-CodexManagedScripts.cjs'));
    fs.copyFileSync(path.join(PROJECT_ROOT, 'scripts', 'Deploy-HostDiagnostics.ps1'), path.join(canonRepo, 'scripts', 'Deploy-HostDiagnostics.ps1'));
    fs.writeFileSync(path.join(canonRepo, 'managed', 'codex-scripts', 'ownership.json'), JSON.stringify({
      artifactType: 'env-governance.codex-scripts-ownership',
      schemaVersion: 1,
      entries: [
        { path: 'Get-TaskbarSnapshot.ps1', owner: 'scripts/Deploy-HostDiagnostics.ps1', source: 'managed/host-diagnostics/Get-TaskbarSnapshot.ps1' },
      ],
    }, null, 2));

    const gitCanon = (args, extraEnv = {}) => {
      const res = spawnSync('git', ['-C', canonRepo, ...args], {
        encoding: 'utf8',
        env: cleanHookEnv({ UNIFIED_ENV_CODEX_ROOT: canonCodex, UNIFIED_ENV_EVIDENCE_BASE: canonEvidence, ...extraEnv }),
        windowsHide: true,
        timeout: 120000,
      });
      assert.equal(res.status, 0, `git ${args.join(' ')} failed: ${res.stdout} ${res.stderr}`);
      return res;
    };
    gitCanon(['init', '-q', '-b', 'main']);
    gitCanon(['config', 'user.name', 'Fixture']);
    gitCanon(['config', 'user.email', 'fixture@example.test']);
    gitCanon(['config', 'core.hooksPath', '.githooks']);
    gitCanon(['add', '.']);
    const initialCommit = gitCanon(['commit', '-q', '-m', 'init']);
    assert.equal(initialCommit.stderr.trim(), '', `Initial in-sync commit should stay silent: ${initialCommit.stderr}`);

    // Now edit a managed host-diagnostics script and commit: post-commit must auto-deploy it!
    const editedSource = path.join(canonRepo, 'managed', 'host-diagnostics', 'Get-TaskbarSnapshot.ps1');
    const deployedTarget = path.join(canonScripts, 'Get-TaskbarSnapshot.ps1');
    const hashBefore = sha256(deployedTarget);
    fs.appendFileSync(editedSource, '\n# auto-sync-hook-probe\n');
    gitCanon(['add', 'managed/host-diagnostics/Get-TaskbarSnapshot.ps1']);
    const syncCommit = gitCanon(['commit', '-q', '-m', 'update taskbar snapshot']);
    assert.match(syncCommit.stderr, /\[auto-sync:post-commit\] 已自动同步 1 项受管脚本/, syncCommit.stderr);
    assert.equal(sha256(deployedTarget), sha256(editedSource), 'post-commit must sync target byte-identically to committed source');
    assert.notEqual(sha256(deployedTarget), hashBefore);
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true, maxRetries: 3 });
  }
}

console.log('PASS: Sync-CodexManagedScripts unit, multi-deployer e2e, and git post-commit hook wiring');
