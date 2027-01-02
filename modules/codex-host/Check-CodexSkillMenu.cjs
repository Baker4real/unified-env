'use strict';

const { spawn, spawnSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { parseArgs } = require('node:util');

// UI evidence is supplied separately. A backend list is never a desktop capture.
function checkDesktop({identity, names, target}, evidence) {
  const unknown = reason => ({status: 'unverified', reason});
  if (!evidence || evidence.source !== 'desktop') return unknown('no-desktop-observation');
  if (!identity || evidence.identity !== identity) return unknown('different-build-workspace-or-skills');
  const rows = evidence.queries;
  const required = ['/', '/status', '@', '$', '/' + target, '@' + target, '$' + target];
  if (!rows || required.some(key => !Array.isArray(rows[key]) ||
      rows[key].some(id => typeof id !== 'string' || !id.trim()))) return unknown('incomplete-queries');
  if (evidence.atEnd !== true) return unknown('list-end-not-observed');
  const missing = names.filter(name => !rows.$.includes(name));
  const checks = {
    slashControl: rows['/'].includes('status') && rows['/status'].includes('status'),
    slashNamed: rows['/' + target].includes(target),
    atBareLocalCount: names.filter(id => rows['@'].includes(id)).length,
    atNamed: rows['@' + target].includes(target),
    dollarNamed: rows['$' + target].includes(target),
  };
  const ok = checks.slashControl && checks.atNamed && checks.dollarNamed && !missing.length;
  return {status: ok ? 'pass' : 'fail', source: 'provided-observation', ...checks,
    missingCount: missing.length, missing: missing.slice(0, 8)};
}

const {searchArgs} = require('./checked-search.cjs');
const literal = pattern => searchArgs({pattern}).pattern;
// Match short, bounded code paths, never a version number or a generated chunk ID.
// These are static indicators only. Unknown bundles require fresh inspection.
const rules = {
  atRegistration: literal('id:`skill:${') + '.{1,90}searchAliases:.{1,100}' + literal('triggers:["@"]'),
  slashFilter: literal('.triggers??["/"]).includes('),
  skillTrigger: literal('$:"skill-mention"'),
  atEmpty: 'workSkills:.{1,60}' + literal('.trim()') + '.{1,60}' + literal('.length>0') +
    '.{1,580}' + literal('if(!') + '.{1,100}' + literal('sections:[]'),
  dollarEmpty: literal('if(0===') + '.{1,8}' + literal('.length)return ') +
    '.{1,440}' + literal('.lastIndexOf("/skills/")') + '.{1,220}' + literal('.displayName)}('),
  visibility: literal('return e.enabled&&!("isPublic"in e&&!1===e.isPublic)'),
};

function recognize(report) {
  const absent = Object.entries(rules).filter(([, pattern]) => {
    const match = new RegExp(pattern);
    return !report.matches.some(row => !row.truncated && match.test(row.excerpt));
  }).map(([name]) => name);
  if (absent.length || report.omittedMatches !== 0 || report.missingUnpacked !== 0) {
    return {status: 'unverified', absent, omitted: report.omittedMatches, missingUnpacked: report.missingUnpacked};
  }
  return {status: 'recognized'};
}

function frontend(archive) {
  const {pattern} = searchArgs({pattern: Object.values(rules).join('|'), regex: true});
  const run = spawnSync('python', ['-B', '-I', 'D:/Dev/tools/asar-extract/asar_extract.py',
    'grep', archive, '--json', '--context', '0', '--max-output-bytes', '15000',
    '--max-match-bytes', '1000', '--max-files', '30', '--max-per-file', '25',
    '--paths', '[.]js$', '--', pattern],
  {windowsHide: true, encoding: 'utf8', timeout: 30000, maxBuffer: 20000});
  if (run.error || ![0, 1].includes(run.status)) return {status: 'unverified', reason: 'archive-search-failed'};
  try { return recognize(JSON.parse(run.stdout)); }
  catch { return {status: 'unverified', reason: 'invalid-search-result'}; }
}

function compare(installed, skills, target) {
  const local = skills.filter(row => row.scope === 'user' && row.pluginId == null);
  const paths = new Set(local.map(row => row.path));
  const missing = [...installed].filter(file => !paths.has(file));
  const extra = local.filter(row => !installed.has(row.path));
  const disabled = local.filter(row => !row.enabled);
  const names = local.filter(row => row.enabled && row.isPublic !== false).map(row => row.name).sort();
  const unique = paths.size === local.length && new Set(names).size === names.length;
  const ok = installed.size && unique && !missing.length && !extra.length && !disabled.length && names.includes(target);
  return {status: ok ? 'pass' : 'fail', installed: installed.size, total: skills.length, local: local.length,
    plugins: skills.filter(row => row.pluginId != null).length, system: skills.filter(row => row.scope === 'system').length,
    enabled: local.length - disabled.length, unique, eligible: names.length, names,
    missingCount: missing.length, extraCount: extra.length, disabledCount: disabled.length};
}

function canonical(file) {
  const resolved = fs.realpathSync.native(file);
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved;
}

function listSkills([exe, ...args], cwd, home) {
  return new Promise((resolve, reject) => {
    const child = spawn(exe, args, {cwd, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'],
      env: {...process.env, CODEX_HOME: home}});
    let expected = 1, bytes = 0, buffer = '', skills, problem;
    function stop(reason) {
      problem ??= reason;
      child.kill();
    }
    const timer = setTimeout(() => stop('timeout'), 15000);
    child.on('error', () => stop('launch'));
    child.stdin.on('error', () => stop('stdin'));
    child.stdout.on('error', () => stop('stdout'));
    child.on('close', code => {
      clearTimeout(timer);
      if (problem || code !== 0 || !skills) reject(new Error('skills-list: ' + (problem || 'exit-or-eof')));
      else resolve(skills);
    });
    const send = msg => child.stdin.write(JSON.stringify({jsonrpc: '2.0', ...msg}) + '\n');
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', chunk => {
      bytes += Buffer.byteLength(chunk);
      if (bytes > 8 * 1024 * 1024) return stop('output-limit');
      const lines = (buffer + chunk).split('\n');
      buffer = lines.pop();
      try {
        for (const line of lines) {
          const {id, result, error} = JSON.parse(line);
          if (id === undefined) continue; // notifications
          if (id !== expected || error || !result) return stop('response');
          if (expected === 1) {
            if (canonical(result.codexHome) !== canonical(home)) return stop('home');
            expected = 2;
            send({method: 'initialized'});
            send({id: 2, method: 'skills/list', params: {cwds: [cwd], forceReload: true}});
          } else {
            if (skills || !Array.isArray(result.data) || result.data.length !== 1) return stop('groups');
            const [group] = result.data;
            if (canonical(group.cwd) !== canonical(cwd) || !Array.isArray(group.errors) || group.errors.length ||
                !Array.isArray(group.skills)) return stop('workspace-or-load-error');
            skills = group.skills;
            child.stdin.end();
          }
        }
      } catch { stop('invalid-response'); }
    });
    send({id: 1, method: 'initialize', params: {clientInfo: {name: 'skill-menu-check', version: '1'},
      capabilities: {experimentalApi: true}}});
  });
}

function identityOf({version, cwd, home, names, target}) {
  return createHash('sha256').update(JSON.stringify([version, cwd, home, names, target])).digest('hex');
}

function verdict(backend, indicators, desktop) {
  if (backend.status === 'fail' || desktop.status === 'fail') return 'fail';
  return backend.status === 'pass' && indicators.status === 'recognized' && desktop.status === 'pass'
    ? 'pass' : 'unverified';
}

function installedPackage() {
  const command = [
    "$ErrorActionPreference = 'Stop'",
    '$apps = @(Get-AppxPackage -Name OpenAI.Codex)',
    'if ($apps.Count -ne 1) { throw "ambiguous desktop" }',
    '$apps[0] | Select-Object Version, InstallLocation | ConvertTo-Json -Compress',
  ].join('; ');
  const result = spawnSync('pwsh', ['-NoProfile', '-NonInteractive', '-Command', command],
    {windowsHide: true, timeout: 10000, maxBuffer: 16384, encoding: 'utf8'});
  if (result.status !== 0) throw new Error('package-unavailable');
  const {Version: version, InstallLocation: root} = JSON.parse(result.stdout.trim());
  if (!path.isAbsolute(root) || !/^\d+(?:\.\d+){3}$/.test(version)) throw new Error('invalid-package');
  return {version, dir: path.join(root, 'app', 'resources')};
}

function inventory(home) {
  const root = path.join(home, 'skills');
  const files = new Set();
  for (const entry of fs.readdirSync(root, {withFileTypes: true})) {
    if (entry.name.startsWith('.') || (!entry.isDirectory() && !entry.isSymbolicLink())) continue;
    const folder = path.join(root, entry.name);
    if (!fs.statSync(folder).isDirectory()) continue;
    const file = path.join(folder, 'SKILL.md');
    if (!fs.statSync(file, {throwIfNoEntry: false})?.isFile()) continue;
    const canonicalPath = canonical(file);
    if (files.has(canonicalPath)) throw new Error('duplicate-skill-path');
    files.add(canonicalPath);
  }
  if (!files.size) throw new Error('empty-inventory');
  return files;
}

async function main() {
  const {values} = parseArgs({options: {
    cwd: {type: 'string', default: process.cwd()}, home: {type: 'string', default: process.env.CODEX_HOME},
    target: {type: 'string', default: 'retro'}, observation: {type: 'string'},
  }});
  const {target} = values;
  if (!/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}$/.test(target)) throw new Error('invalid-target');
  const cwd = canonical(values.cwd), home = canonical(values.home ?? path.join(require('node:os').homedir(), '.codex'));
  const {version, dir} = installedPackage();
  const disk = inventory(home);
  const rows = await listSkills([path.join(dir, 'codex.exe'), 'app-server', '--stdio'], cwd, home);
  for (const row of rows) {
    if (typeof row.enabled !== 'boolean' || !row.name || typeof row.name !== 'string' || typeof row.scope !== 'string') {
      throw new Error('invalid-skill');
    }
    if (row.scope === 'user' && row.pluginId == null) row.path = canonical(row.path);
  }
  const {names, ...backend} = compare(disk, rows, target);
  const indicators = frontend(path.join(dir, 'webview.asar'));
  const identity = identityOf({version, cwd, home, names, target});
  let evidence;
  if (values.observation !== undefined) {
    if (fs.statSync(values.observation).size > 512 * 1024) throw new Error('observation-too-large');
    evidence = JSON.parse(fs.readFileSync(values.observation, 'utf8').replace(/^\uFEFF/, ''));
  }
  const desktop = checkDesktop({identity, names, target}, evidence);
  const end = installedPackage();
  if (end.version !== version || end.dir !== dir) throw new Error('package-changed');
  const status = verdict(backend, indicators, desktop);
  console.log(JSON.stringify({version, cwd, target, identity, backend, indicators, desktop, status}));
  process.exitCode = {pass: 0, fail: 1, unverified: 2}[status];
}

if (require.main === module) main().catch(error => {
  const reason = /^(?:[a-z-]+|skills-list: [a-z-]+)$/.test(error.message) ? error.message : 'invalid-input-or-runtime';
  console.log(JSON.stringify({status: 'fail', reason}));
  process.exitCode = 1;
});

module.exports = { checkDesktop, recognize, compare, listSkills, identityOf, verdict };
