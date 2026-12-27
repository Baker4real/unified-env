'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const PROJECT_ROOT = path.resolve(__dirname, '..');
const { githubSlug, mainCiWarning, runGh } = require(path.join(PROJECT_ROOT, 'scripts', 'Warn-RedMainCi.cjs'));

const REMOTE = 'https://github.com/o/r.git';
const PUSHED_OID = 'a'.repeat(40);
const ZERO_OID = '0'.repeat(40);
const refLine = (remoteRef, localOid = PUSHED_OID) => `refs/heads/topic ${localOid} ${remoteRef} ${ZERO_OID}\n`;
const MAIN_PUSH = refLine('refs/heads/main');
const RUN_LIST = ['run', 'list', '--repo', 'o/r', '--workflow', 'ci.yml', '--branch', 'main',
  '--status', 'completed', '--limit', '1', '--json', 'conclusion,headSha,displayTitle,url'];

function fakeGh(result) {
  const calls = [];
  return { calls, gh: (args) => { calls.push(args); return result; } };
}
const listed = (...runs) => ({ ok: true, stdout: JSON.stringify(runs) });
const ciRun = (conclusion) => ({
  conclusion, headSha: 'abcdef1234567890', displayTitle: 'docs: probe', url: 'https://github.com/o/r/actions/runs/1',
});

// The latest completed run on main did not pass: warn with its conclusion, short SHA, title and link.
for (const conclusion of ['failure', 'cancelled', 'timed_out', 'startup_failure']) {
  const { calls, gh } = fakeGh(listed(ciRun(conclusion)));
  const warning = mainCiWarning(REMOTE, MAIN_PUSH, gh);
  assert.ok(warning?.includes(`没通过（${conclusion}）：abcdef1 docs: probe`), `${conclusion}: ${warning}`);
  assert.ok(warning.includes('https://github.com/o/r/actions/runs/1'), warning);
  assert.deepEqual(calls, [RUN_LIST]);
}
assert.ok(mainCiWarning(REMOTE, refLine('refs/heads/topic') + MAIN_PUSH, fakeGh(listed(ciRun('failure'))).gh),
  'main pushed together with another ref');

// Passed, or no completed run yet: nothing to say.
for (const result of [listed(ciRun('success')), listed(ciRun('skipped')), listed()]) {
  assert.equal(mainCiWarning(REMOTE, MAIN_PUSH, fakeGh(result).gh), null, result.stdout);
}

// A push that does not update main on GitHub never asks gh.
for (const [remote, refLines] of [
  [REMOTE, refLine('refs/heads/topic')],
  [REMOTE, refLine('refs/heads/main', ZERO_OID)],
  [REMOTE, ''],
  ['D:/bare/r.git', MAIN_PUSH],
  ['https://gitlab.com/o/r.git', MAIN_PUSH],
]) {
  const { calls, gh } = fakeGh(listed(ciRun('failure')));
  assert.equal(mainCiWarning(remote, refLines, gh), null, `${remote} ${refLines}`);
  assert.equal(calls.length, 0, `${remote} ${refLines}`);
}
assert.equal(githubSlug('git@github.com:Baker4real/unified-env.git'), 'Baker4real/unified-env');

// A lookup that fails says why in one line instead of guessing.
assert.equal(mainCiWarning(REMOTE, MAIN_PUSH, fakeGh({ ok: false, reason: 'gh 退出码 4' }).gh),
  'pre-push：没查到 main 的 CI 状态（gh 退出码 4），这次不提醒。');
assert.match(mainCiWarning(REMOTE, MAIN_PUSH, fakeGh({ ok: true, stdout: 'not json' }).gh), /不是 JSON/);

// runGh against real processes: a hung gh is cut off at the limit, a failing one reports its exit code and the
// first stderr line, a missing one reports that it could not start.
const started = Date.now();
assert.deepEqual(runGh(['-e', 'setTimeout(() => {}, 60000)'], { command: process.execPath, timeoutMs: 1000 }),
  { ok: false, reason: 'gh 在 1 秒内没有返回' });
assert.ok(Date.now() - started < 15000, `timeout took ${Date.now() - started} ms`);
assert.deepEqual(
  runGh(['-e', 'process.stderr.write("not logged in\\nsecond line\\n"); process.exit(4)'], { command: process.execPath }),
  { ok: false, reason: 'gh 退出码 4：not logged in' });
assert.match(runGh([], { command: path.join(PROJECT_ROOT, 'no-such-gh.exe') }).reason, /^gh 无法启动：ENOENT/);

// Wiring: git runs .githooks/pre-push with the remote and the pushed refs on stdin. gh has no login here
// (empty GH_CONFIG_DIR, no token), so the hook must report that it could not look, and still exit 0.
const root = fs.mkdtempSync(path.join(os.tmpdir(), 'warn-red-main-ci-'));
try {
  const repo = path.join(root, 'repo');
  const refsPath = path.join(root, 'refs.txt');
  fs.writeFileSync(refsPath, MAIN_PUSH);
  assert.equal(spawnSync('git', ['init', '-q', repo], { windowsHide: true }).status, 0);
  const env = { ...process.env, GH_CONFIG_DIR: path.join(root, 'gh-config') };
  for (const name of ['GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN']) delete env[name];
  const hook = spawnSync('git', ['-C', repo, '-c', `core.hooksPath=${path.join(PROJECT_ROOT, '.githooks')}`,
    'hook', 'run', `--to-stdin=${refsPath}`, 'pre-push', '--', 'origin', REMOTE], { encoding: 'utf8', env, windowsHide: true });
  assert.equal(hook.status, 0, hook.stderr);
  assert.match(hook.stderr, /pre-push：没查到 main 的 CI 状态（gh /, hook.stderr);
} finally {
  fs.rmSync(root, { recursive: true, force: true, maxRetries: 3 });
}

// End-to-end pre-push syntax gates via Git Bash (`git hook run pre-push`) on a real repo with
// HEAD~1..HEAD commits touching .py, .cjs and .ps1 files. Ensures hook CLI invocations stay valid
// (e.g. pwsh parameter passing) and validate committed HEAD bytes rather than dirty worktree files.
const gateRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'pre-push-syntax-gates-'));
try {
  const repo = path.join(gateRoot, 'repo');
  const refsPath = path.join(gateRoot, 'refs.txt');
  fs.writeFileSync(refsPath, refLine('refs/heads/topic'));
  const git = (...args) => {
    const res = spawnSync('git', ['-C', repo, ...args], { encoding: 'utf8', windowsHide: true });
    assert.equal(res.status, 0, `git ${args.join(' ')} failed: ${res.stderr}`);
    return res;
  };
  const runPrePush = () => spawnSync(
    'git',
    ['-C', repo, '-c', `core.hooksPath=${path.join(PROJECT_ROOT, '.githooks')}`,
      'hook', 'run', `--to-stdin=${refsPath}`, 'pre-push', '--', 'origin', REMOTE],
    { encoding: 'utf8', windowsHide: true },
  );

  fs.mkdirSync(path.join(repo, 'modules'), { recursive: true });
  fs.mkdirSync(path.join(repo, '.github', 'workflows'), { recursive: true });
  fs.mkdirSync(path.join(repo, 'scripts'), { recursive: true });
  assert.equal(spawnSync('git', ['init', '-q', repo], { windowsHide: true }).status, 0);
  git('config', 'user.name', 'Fixture');
  git('config', 'user.email', 'fixture@example.test');
  fs.writeFileSync(path.join(repo, 'modules', 'manifest.json'), '{}\n');
  fs.writeFileSync(path.join(repo, '.github', 'workflows', 'ci.yml'), 'name: CI\n');
  fs.writeFileSync(path.join(repo, 'scripts', 'Validate-ModuleBoundaries.cjs'), 'process.exit(0);\n');
  git('add', '-A');
  git('commit', '-q', '-m', 'base');

  fs.writeFileSync(path.join(repo, 'sample.py'), 'x = 1\n');
  fs.writeFileSync(path.join(repo, 'sample.cjs'), "'use strict';\nconst x = 1;\n");
  fs.writeFileSync(path.join(repo, 'sample.ps1'), '$x = 1\n');
  git('add', 'sample.py', 'sample.cjs', 'sample.ps1');
  git('commit', '-q', '-m', 'valid scripts');

  // Corrupt worktree copies (simulating another session's unsaved edits): pre-push inspects HEAD bytes and must pass.
  fs.writeFileSync(path.join(repo, 'sample.py'), 'def broken(:\n');
  fs.writeFileSync(path.join(repo, 'sample.cjs'), 'const x = ;\n');
  fs.writeFileSync(path.join(repo, 'sample.ps1'), 'if ($true {\n');
  const passRes = runPrePush();
  assert.equal(passRes.status, 0, `valid HEAD rejected despite clean commits: ${passRes.stderr}`);

  // Committed PowerShell syntax error in HEAD must fail closed.
  git('add', 'sample.ps1');
  git('commit', '-q', '-m', 'broken ps1');
  const badPs = runPrePush();
  assert.notEqual(badPs.status, 0, 'broken .ps1 in HEAD must fail pre-push');
  assert.match(badPs.stderr, /PowerShell syntax error in HEAD:sample\.ps1/, badPs.stderr);

  // Restore .ps1 and commit broken Python in HEAD -> must fail closed.
  fs.writeFileSync(path.join(repo, 'sample.ps1'), '$x = 2\n');
  git('add', 'sample.ps1', 'sample.py');
  git('commit', '-q', '-m', 'broken py');
  const badPy = runPrePush();
  assert.notEqual(badPy.status, 0, 'broken .py in HEAD must fail pre-push');
  assert.match(badPy.stderr, /SyntaxError/, badPy.stderr);

  // Restore .py and commit broken CommonJS in HEAD -> must fail closed.
  fs.writeFileSync(path.join(repo, 'sample.py'), 'x = 2\n');
  git('add', 'sample.py', 'sample.cjs');
  git('commit', '-q', '-m', 'broken cjs');
  const badCjs = runPrePush();
  assert.notEqual(badCjs.status, 0, 'broken .cjs in HEAD must fail pre-push');
  assert.match(badCjs.stderr, /SyntaxError/, badCjs.stderr);
} finally {
  fs.rmSync(gateRoot, { recursive: true, force: true, maxRetries: 3 });
}

console.log('PASS Test-WarnRedMainCi');
