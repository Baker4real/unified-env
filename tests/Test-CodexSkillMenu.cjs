'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const menu = require('../modules/codex-host/Check-CodexSkillMenu.cjs');

const names = ['retro', ...Array.from({length: 79}, (_, i) => 'skill-' + i)];
const snapshot = { version: '1.2.3.4', identity: 'fixture-A', names, target: 'retro' };
function observed() {
  return { identity: snapshot.identity, source: 'desktop', atEnd: true, queries: {
    '/': ['status'], '/status': ['status'], '/retro': [], '@': [], '@retro': ['retro'],
    '$': [...names], '$retro': ['retro'],
  }};
}

test('80 eligible entries cannot stand in for a desktop observation of six', () => {
  const partial = observed();
  partial.queries.$ = names.slice(0, 6);
  const result = menu.checkDesktop(snapshot, partial);
  assert.equal(result.status, 'fail');
  assert.equal(result.missingCount, 74);
  assert.equal(menu.checkDesktop(snapshot, observed()).status, 'pass');
});

test('require current observations of both empty and named searches and the list end', () => {
  for (const sample of [undefined, {...observed(), identity: 'old-build'},
    {...observed(), source: 'backend'}, {...observed(), atEnd: false}]) {
    assert.equal(menu.checkDesktop(snapshot, sample).status, 'unverified');
  }
  for (const key of Object.keys(observed().queries)) {
    const sample = observed();
    delete sample.queries[key];
    assert.equal(menu.checkDesktop(snapshot, sample).status, 'unverified', key);
  }
  for (const key of ['/status', '@retro', '$retro']) {
    const sample = observed();
    sample.queries[key] = [];
    assert.equal(menu.checkDesktop(snapshot, sample).status, 'fail', key);
  }
  const swapped = observed();
  swapped.queries.$[79] = 'unrelated';
  assert.equal(menu.checkDesktop(snapshot, swapped).status, 'fail');
});

test('search options are lossless JSON, literal by default, with explicit regex validation', () => {
  const {searchArgs, commandArgs} = require('../modules/codex-host/checked-search.cjs');
  const q = searchArgs({pattern: '[exit code:', path: undefined, include: undefined});
  assert.deepEqual(q, JSON.parse(JSON.stringify(q)));
  assert.ok(new RegExp(q.pattern).test('[exit code: 1]'));
  assert.throws(() => searchArgs({pattern: '[exit code:', regex: true}), /invalid search regex/);
  assert.throws(() => searchArgs({pattern: "^s*[[?skills|^s*(?:skills|.*(?:/|\\)retro(?:/|\\)))", regex: true}), /invalid search regex/);
  assert.throws(() => searchArgs({pattern: 'x', include: null}), /include/);
  assert.equal(searchArgs({pattern: 'a.+b', regex: true}).pattern, 'a.+b');
  const opt = {description: 'check', command: 'pwd'};
  assert.deepEqual(commandArgs({...opt, workdir: undefined}), opt);
  assert.throws(() => commandArgs({...opt, workdir: 42}), /workdir/);
});

test('require distinct frontend evidence; do not promote incomplete searches or changed markers', () => {
  const report = {matches: [
    'id:`skill:${t.path}`,title:x,searchAliases:[t.name],description:d,triggers:["@"]',
    '(e.triggers??["/"]).includes(t)', '$:"skill-mention"',
    'workSkills:E}=e,C=b.trim(),T=f(C),w=C.length>0,A=w&&null==E;if(!w){return {sections:[]}}',
    'if(0===n.length)return e;let r=e.path.lastIndexOf("/skills/");return S.m(e,()=>e.displayName)}(rx,ry)',
    'return e.enabled&&!("isPublic"in e&&!1===e.isPublic)',
  ].map(excerpt => ({excerpt})), omittedMatches: 0, missingUnpacked: 0};
  assert.equal(menu.recognize(report).status, 'recognized');
  assert.equal(menu.recognize({...report, matches: report.matches.slice(1)}).status, 'unverified');
  assert.equal(menu.recognize({...report, omittedMatches: 2}).status, 'unverified');
  assert.equal(menu.recognize({...report, missingUnpacked: 1}).status, 'unverified');
  report.matches[4].excerpt = report.matches[4].excerpt.replace('/skills/', '/files/');
  assert.equal(menu.recognize(report).status, 'unverified');
});

test('compare canonical paths, not counts, and reject stale or disabled records', () => {
  const local = {name: 'retro', enabled: true, path: '/local/retro/SKILL.md', pluginId: null, scope: 'user'};
  const plugin = {...local, name: 'p:retro', path: '/plugin/retro/SKILL.md', pluginId: 'p'};
  const installed = new Set([local.path]);
  const report = menu.compare(installed, [local, plugin], 'retro');
  assert.equal(report.status, 'pass');
  assert.deepEqual(report.names, ['retro']);
  assert.equal(report.plugins, 1);
  for (const other of [{...local, enabled: false}, {...local, path: '/stale/retro/SKILL.md'}, plugin]) {
    assert.equal(menu.compare(installed, [other], 'retro').status, 'fail');
  }
  assert.equal(menu.compare(installed, [local, local], 'retro').status, 'fail');
  assert.equal(menu.compare(new Set(), [], 'retro').status, 'fail');
  assert.equal(menu.compare(installed, [{...local, isPublic: false}], 'retro').eligible, 0);
});

test('stdio requests the selected cwd with forceReload; protocol and child failures stay red', async () => {
  const peer = [
    `const lines = require('node:readline').createInterface({input:process.stdin});`,
    `const mode = process.argv[1];`,
    `lines.on('line', line => {`,
    `  const {id, method, params} = JSON.parse(line);`,
    `  if (method === 'initialize') console.log(JSON.stringify({id,result:{codexHome:process.cwd()}}));`,
    `  else if (method === 'skills/list' && params.forceReload && params.cwds[0] === process.cwd()) {`,
    `    const cwd = mode === 'wrong' ? '/' : process.cwd();`,
    `    const errors = mode === 'error' ? ['not for logging'] : [];`,
    `    console.log(JSON.stringify({id,result:{data:[{cwd,errors,skills:[]}]}}));`,
    `    if (mode === 'bad-exit') process.exitCode = 7;`,
    `  }`,
    `});`,
  ].join('\n');
  const probe = mode => menu.listSkills([process.execPath, '-e', peer, mode], process.cwd(), process.cwd());
  assert.deepEqual(await probe('ok'), []);
  for (const mode of ['wrong', 'error', 'bad-exit']) await assert.rejects(probe(mode), /skills-list/);
});

test('an update or workspace change invalidates old observations; missing UI cannot be green', () => {
  const input = {version: '1.0', cwd: '/a', home: '/h', names, target: 'retro'};
  const witness = {...observed(), identity: menu.identityOf(input)};
  for (const override of [{version: '2.0'}, {cwd: '/b'}, {names: names.slice(1)}]) {
    const changed = menu.identityOf({...input, ...override});
    assert.notEqual(changed, witness.identity);
  }
  const ok = {status: 'pass'}, unknown = {status: 'unverified'};
  assert.equal(menu.verdict(ok, {status: 'recognized'}, unknown), 'unverified');
  assert.equal(menu.verdict(ok, unknown, ok), 'unverified');
  assert.equal(menu.verdict(ok, {status: 'recognized'}, {status: 'fail'}), 'fail');
  assert.equal(menu.verdict(ok, {status: 'recognized'}, ok), 'pass');
});
