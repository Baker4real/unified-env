import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import http from 'node:http';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { crc32, deflateRawSync } from 'node:zlib';
import {
  applyUpdaterLayer,
  applyWslLayer,
  detectAddonMarkers,
  detectHubLoadAnchor,
  inspectEmbeddedUiMetadata,
  languageLoaderIssue,
  packAsarWithOverlay,
  parseArgs,
  patchContextLocalApi,
  patchContextMeterCollector,
  patchContextMeterCore,
  patchContextMeterEnhance,
  patchContextMeterRenderer,
  patchContextMeterStorage,
  patchContextMeterUnlock,
  patchContextModulesConfig,
  patchNativeI18n,
  unpackAsar,
  verifyContextQuotaMatchingBehavior,
  walkAsar,
} from './reconcile-addons.mjs';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const RECONCILER = path.join(SCRIPT_DIR, 'reconcile-addons.mjs');
const OFFICIAL_DIR = 'D:/agents/run-evidence/antigravity-addons/20261121-desktop-2.34.0';
const OFFICIAL_ASAR = path.join(OFFICIAL_DIR, 'd-runtime-stage/rollback/app.asar');
const OFFICIAL_LS = path.join(OFFICIAL_DIR, 'd-runtime-stage/program/resources/bin/language_server.exe');
const EXPECTED_OFFICIAL_SHA = '8934adef0622c9271c92eea950a71848764a66f7b10023ccbd82e54b959adb0e';
const EXPECTED_LS_SHA = 'cc94d648c39a67c293d0fdc8befc51e953d1a8f55617bf49fff69885ba475db9';
const LAUNCHER_TEST = path.join(SCRIPT_DIR, '../antigravity/Test-AntigravityLauncher.ps1');
const VENDOR_ROOT = 'D:/agents/hosts/antigravity/addons';
const ALL_LAYERS = ['contextViewer', 'language', 'pulse', 'updater', 'wsl'];
const ALL_MARKERS = ['context-viewer-preload', 'context-viewer-utils', 'desktop-zhcn', 'pulse', 'taskbar-aumid', 'updater-relaunch', 'wsl'];

function sha256(buf) {
  return createHash('sha256').update(buf).digest('hex');
}

function sha256File(p) {
  return sha256(fs.readFileSync(p));
}

function buildSyntheticAsar(filesObj) {
  const header = { files: {} };
  const chunks = [];
  let offset = 0;
  for (const rel of Object.keys(filesObj).sort()) {
    const data = Buffer.isBuffer(filesObj[rel]) ? filesObj[rel] : Buffer.from(String(filesObj[rel]), 'utf8');
    const parts = rel.split('/');
    const leaf = parts.pop();
    let dir = header.files;
    for (const part of parts) {
      if (!dir[part]) dir[part] = { files: {} };
      dir = dir[part].files;
    }
    const digest = sha256(data);
    dir[leaf] = {
      size: data.length,
      offset: String(offset),
      integrity: { algorithm: 'SHA256', hash: digest, blockSize: 4194304, blocks: [digest] },
    };
    chunks.push(data);
    offset += data.length;
  }
  const headerBytes = Buffer.from(JSON.stringify(header), 'utf8');
  const padded = (headerBytes.length + 3) & ~3;
  const prefix = Buffer.alloc(16 + padded, 0);
  prefix.writeUInt32LE(4, 0);
  prefix.writeUInt32LE(8 + padded, 4);
  prefix.writeUInt32LE(4 + padded, 8);
  prefix.writeUInt32LE(headerBytes.length, 12);
  headerBytes.copy(prefix, 16);
  return Buffer.concat([prefix, ...chunks]);
}

function startMockLsServer({ htmlCsrfToken, acceptedTokens, onRpc }) {
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      if (req.method === 'GET' && req.url === '/') {
        const cfg = JSON.stringify({
          productName: 'antigravity',
          csrfToken: htmlCsrfToken,
          appVersion: '2.34.0',
          releaseChannel: 'stable',
          devMode: false,
        });
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
        res.end(`<!doctype html><html><head><script>window.__APP_CONFIG__ = ${cfg};</script></head><body></body></html>`);
        return;
      }
      if (req.method === 'POST' && req.url.startsWith('/exa.language_server_pb.LanguageServerService/')) {
        const method = req.url.slice('/exa.language_server_pb.LanguageServerService/'.length);
        const token = req.headers['x-codeium-csrf-token'] || '';
        const allowed = typeof acceptedTokens === 'function' ? acceptedTokens(method) : acceptedTokens;
        if (!token || !allowed.includes(token)) {
          res.writeHead(401, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ code: 'unauthenticated', message: 'unauthenticated: missing CSRF token' }));
          return;
        }
        let body = '';
        req.on('data', (c) => { body += c; });
        req.on('end', () => {
          const payload = onRpc ? onRpc(method, body ? JSON.parse(body) : {}, token) : {};
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify(payload));
        });
        return;
      }
      res.writeHead(404);
      res.end('not found');
    });
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      resolve({
        port,
        origin: `http://127.0.0.1:${port}`,
        close: () => new Promise((r) => server.close(() => r())),
      });
    });
    server.on('error', reject);
  });
}

function makeMockQuotaRpcs() {
  return (method) => {
    if (method === 'GetUserStatus') {
      return {
        userStatus: {
          email: 'fixture@example.invalid',
          planStatus: { planInfo: { planName: 'Google AI Pro' } },
          cascadeModelConfigData: {
            clientModelConfigs: [
              {
                label: 'Gemini 4 Neon (XHigh)',
                modelOrAlias: { model: 'MODEL_PLACEHOLDER_M417' },
                quotaInfo: {
                  remainingFraction: 0.85,
                  resetTime: new Date(Date.now() + 3600000).toISOString(),
                },
              },
            ],
          },
        },
      };
    }
    if (method === 'RetrieveUserQuotaSummary') return { response: {} };
    if (method === 'GetAvailableModels') return { models: {} };
    if (method === 'GetCascadeTrajectory') {
      return {
        numTotalSteps: 1,
        trajectory: {
          steps: [{ type: 'CORTEX_STEP_TYPE_USER_INPUT', userInput: { items: [{ text: 'hello' }] } }],
        },
      };
    }
    return {};
  };
}

async function verifyPatchedContextDistBehavior(distDir, tmpRoot) {
  const cjsRequire = createRequire(import.meta.url);
  const localApiPath = path.join(distDir, 'local-api.js');
  const collectorPath = path.join(distDir, 'meter-collector.js');
  delete cjsRequire.cache[cjsRequire.resolve(localApiPath)];
  delete cjsRequire.cache[cjsRequire.resolve(collectorPath)];
  const localApi = cjsRequire(localApiPath);
  const collector = cjsRequire(collectorPath);

  // 1. 2.34.0 empty HTML csrfToken + in-process authBootstrap match
  const srv1 = await startMockLsServer({ htmlCsrfToken: '', acceptedTokens: ['boot-tok-1'], onRpc: makeMockQuotaRpcs() });
  try {
    const api = await localApi.connect({
      origin: srv1.origin,
      authBootstrap: { getActiveLsBaseUrl: () => srv1.origin, getActiveLsCsrfToken: () => 'boot-tok-1' },
    });
    const res = await api.call('GetUserStatus', {});
    assert.equal(res.userStatus.email, 'fixture@example.invalid');
  } finally {
    await srv1.close();
  }

  // 2. authBootstrap origin mismatch fails closed when no daemon match
  const srv2 = await startMockLsServer({ htmlCsrfToken: '', acceptedTokens: ['wrong-tok'], onRpc: makeMockQuotaRpcs() });
  const emptyDaemon = await fsp.mkdtemp(path.join(tmpRoot, 'daemon-empty-'));
  try {
    await assert.rejects(
      () => localApi.connect({
        origin: srv2.origin,
        daemonDir: emptyDaemon,
        authBootstrap: { getActiveLsBaseUrl: () => `http://127.0.0.1:${srv2.port + 1}`, getActiveLsCsrfToken: () => 'wrong-tok' },
      }),
      /本地鉴权信息尚未就绪/,
    );
  } finally {
    await srv2.close();
  }

  // 3. daemon/hub_*.json live PID + exact port match (skips dead PID & wrong port) + fetchQuotaSnapshotFromHost
  const srv3 = await startMockLsServer({ htmlCsrfToken: '', acceptedTokens: ['daemon-tok-3'], onRpc: makeMockQuotaRpcs() });
  const matchDaemon = await fsp.mkdtemp(path.join(tmpRoot, 'daemon-match-'));
  try {
    await fsp.writeFile(path.join(matchDaemon, 'hub_dead.json'), JSON.stringify({ pid: 999999, httpPort: srv3.port, httpsPort: srv3.port - 1, csrfToken: 'dead-tok' }));
    await fsp.writeFile(path.join(matchDaemon, 'hub_other.json'), JSON.stringify({ pid: process.pid, httpPort: srv3.port + 10, httpsPort: srv3.port + 9, csrfToken: 'other-tok' }));
    await fsp.writeFile(path.join(matchDaemon, `hub_${srv3.port}.json`), JSON.stringify({ pid: process.pid, httpPort: srv3.port, httpsPort: srv3.port - 1, csrfToken: 'daemon-tok-3' }));
    collector.resetQuotaHostCacheForTest();
    const snap = await collector.fetchQuotaSnapshotFromHost({
      force: true,
      origin: srv3.origin,
      backendSource: 'electron-ipc',
      authBootstrap: null,
      daemonDir: matchDaemon,
      isPidAlive: (pid) => pid === process.pid,
    });
    assert.equal(snap.error, null, `unexpected quota error: ${snap.error}`);
    assert.equal(snap.errorKind, null);
    assert.ok(Array.isArray(snap.snapshot?.pools) && snap.snapshot.pools.length > 0, 'expected non-empty pools');
  } finally {
    await srv3.close();
  }

  // 4. Legacy 2.33.0 HTML csrfToken still works
  const srv4 = await startMockLsServer({ htmlCsrfToken: 'legacy-tok-4', acceptedTokens: ['legacy-tok-4'], onRpc: makeMockQuotaRpcs() });
  try {
    const api = await localApi.connect({ origin: srv4.origin, authBootstrap: null, daemonDir: emptyDaemon });
    const res = await api.call('GetUserStatus', {});
    assert.equal(res.userStatus.email, 'fixture@example.invalid');
  } finally {
    await srv4.close();
  }

  // 5. meter-collector.collect on 2.34.0 + 401 token rotation recovery
  let activeToken = 'scan-tok-v1';
  const srv5 = await startMockLsServer({ htmlCsrfToken: '', acceptedTokens: () => [activeToken], onRpc: makeMockQuotaRpcs() });
  try {
    const authBootstrap = { getActiveLsBaseUrl: () => srv5.origin, getActiveLsCsrfToken: () => activeToken };
    const first = await collector.collect(srv5.origin, '00000000-0000-0000-0000-000000000001', { force: true, authBootstrap });
    assert.equal(first.conversation, '00000000-0000-0000-0000-000000000001');
    activeToken = 'scan-tok-v2';
    const second = await collector.collect(srv5.origin, '00000000-0000-0000-0000-000000000002', { force: false, authBootstrap });
    assert.equal(second.conversation, '00000000-0000-0000-0000-000000000002');
  } finally {
    await srv5.close();
  }

  // 6. meter-renderer.js localStorage fallback + Config tab title-only trim invariants on real vendor file
  const rendererSrc = await fsp.readFile(path.join(distDir, 'meter-renderer.js'), 'utf8');
  const fallbackHits = rendererSrc.match(/agy_session_csrf_token/g) || [];
  assert.ok(fallbackHits.length >= 2, `expected >= 2 agy_session_csrf_token fallbacks, got ${fallbackHits.length}`);
  assert.ok(
    rendererSrc.includes('#enhance-preset-card,#client-brand-lang-card,#proxy-notun-drawer,.tech-drawer:has(#btn-toggle-colors)'),
    'real meter-renderer.js missing title-only Config tab CSS hide rule',
  );
  assert.equal(
    (rendererSrc.match(/id="btn-enhance-restart-ls"/g) || []).length,
    1,
    'real meter-renderer.js must keep exactly one relocated btn-enhance-restart-ls element',
  );
  assert.ok(rendererSrc.includes("'💬 自动中文会话标题'"), 'real meter-renderer.js missing trimmed card heading');
  assert.ok(rendererSrc.includes("'应用中文标题设置'"), 'real meter-renderer.js missing trimmed apply button label');
  assert.ok(
    !rendererSrc.includes('promptTier: submittedTier'),
    'real meter-renderer.js must omit promptTier from standalone Chinese title apply payload',
  );
  assert.ok(
    rendererSrc.includes('showEnhancePromptResult(true, resolveLsOk)') &&
      rendererSrc.includes('showEnhancePromptResult(false, resolveLsErr)') &&
      rendererSrc.includes('showEnhancePromptResult(false, resolveLsCatchErr)'),
    'real meter-renderer.js must mirror language server restart results into visible #enhance-prompt-result',
  );

  // 6b. Real extracted dist/meter-core.js + dist/meter-renderer.js zh-CN effort & unified Gemini Models pool matching
  const corePath = path.join(distDir, 'meter-core.js');
  delete cjsRequire.cache[cjsRequire.resolve(corePath)];
  const patchedCore = cjsRequire(corePath);
  const unifiedQuotaSnap = patchedCore.buildModelQuotaSnapshot({
    userStatusRes: {
      userStatus: {
        cascadeModelConfigData: {
          clientModelConfigs: [
            { label: 'Gemini Neon (XHigh)', modelId: 'gemini-4-neon-xhigh', modelOrAlias: { model: 'MODEL_PLACEHOLDER_M535' }, quotaInfo: { remainingFraction: 0.96 } },
            { label: 'Gemini Carbon (High)', modelId: 'gemini-4-carbon-high', modelOrAlias: { model: 'MODEL_PLACEHOLDER_M427' }, quotaInfo: { remainingFraction: 0.96 } },
            { label: 'Gemini Helium (XHigh)', modelId: 'gemini-helium-xhigh', modelOrAlias: { model: 'MODEL_PLACEHOLDER_M559' }, quotaInfo: { remainingFraction: 0.96 } },
            { label: 'Gemini Hydrogen (High)', modelId: 'gemini-4-hydrogen-high', modelOrAlias: { model: 'MODEL_PLACEHOLDER_M525' }, quotaInfo: { remainingFraction: 0.96 } },
            { label: 'Claude Opus 5.5 (High)', modelId: 'claude-opus-5-5-high', modelOrAlias: { model: 'MODEL_PLACEHOLDER_M402' }, quotaInfo: { remainingFraction: 0 } },
          ],
        },
      },
    },
    quotaSummaryRes: {
      response: {
        groups: [
          {
            displayName: 'Gemini Models',
            description: 'Models within this group: Gemini Neon, Gemini Carbon, Gemini Helium, Gemini Hydrogen',
            buckets: [{ bucketId: 'gemini-weekly', window: 'weekly', remainingFraction: 0.46 }],
          },
          {
            displayName: 'Claude and GPT models',
            description: 'Models within this group: Claude Opus 5.5',
            buckets: [{ bucketId: '3p-weekly', window: 'weekly', remainingFraction: 0 }],
          },
        ],
      },
    },
    currentModel: 'Gemini Neon 极高',
    fetchMeta: { fetchedAtMs: Date.now() },
  });
  assert.equal(unifiedQuotaSnap.activeStatus, 'available', 'real meter-core.js must match Gemini Neon 极高');
  assert.equal(unifiedQuotaSnap.badge.text, '46%');
  assert.equal(unifiedQuotaSnap.currentModel?.productLabel, 'Gemini Neon');

  const extractStart = rendererSrc.indexOf('  function extractHostSelectedModel() {');
  const extractEnd = rendererSrc.indexOf('\n  function buildInterceptorContext(', extractStart);
  assert.ok(extractStart > 0 && extractEnd > extractStart, 'real meter-renderer.js extractHostSelectedModel slice missing');
  const matchStart = rendererSrc.indexOf('    // 针对实时切换后的会话模型重新匹配池与模型');
  const matchEnd = rendererSrc.indexOf('\n    const lastOkMs = quotaState.lastSuccessAtMs', matchStart);
  assert.ok(matchStart > 0 && matchEnd > matchStart, 'real meter-renderer.js quota matching slice missing');
  const extractSrc = rendererSrc.slice(extractStart, extractEnd);
  const matchSrc = rendererSrc.slice(matchStart, matchEnd);
  const liveConfigs = [
    { label: 'Gemini Neon (XHigh)', modelId: 'gemini-4-neon-xhigh', modelOrAlias: { model: 'MODEL_PLACEHOLDER_M535' } },
    { label: 'Gemini Helium (XHigh)', modelId: 'gemini-helium-xhigh', modelOrAlias: { model: 'MODEL_PLACEHOLDER_M559' } },
    { label: 'Gemini Hydrogen (High)', modelId: 'gemini-4-hydrogen-high', modelOrAlias: { model: 'MODEL_PLACEHOLDER_M525' } },
    { label: 'Claude Opus 5.5 (High)', modelId: 'claude-opus-5-5-high', modelOrAlias: { model: 'MODEL_PLACEHOLDER_M402' } },
  ];
  const runRealExtractAndMatch = (text, attrs = {}, pools = unifiedQuotaSnap.pools, configs = liveConfigs) => {
    const trigger = {
      textContent: text,
      getAttribute: (k) => attrs[k] ?? null,
      querySelector: () => null,
      cloneNode: () => ({ textContent: text, querySelectorAll: () => [] }),
      getBoundingClientRect: () => ({ width: 120, height: 28 }),
      closest: () => null,
    };
    const eCtx = {
      document: { querySelectorAll: () => [trigger] },
      host: null,
      state: { cascadeModelConfigs: configs, scan: null },
      resolveStableModelId: patchedCore.resolveStableModelId,
      resolveStableModelKeyClient: (x) => patchedCore.resolveStableModelId(x, configs),
      groupProductSafe: (x) => patchedCore.groupModelProduct(x),
      result: null,
    };
    vm.runInNewContext(`${extractSrc}\nresult = extractHostSelectedModel();`, eCtx);
    if (!eCtx.result) return { extracted: null, matchedPool: null, matchedModel: null };
    const mCtx = { currentModelInput: eCtx.result, updatedPools: pools, core: patchedCore, matchedPool: null, matchedModel: null };
    vm.runInNewContext(`${matchSrc}\nthis.matchedPool = matchedPool; this.matchedModel = matchedModel;`, mCtx);
    return { extracted: eCtx.result, matchedPool: mCtx.matchedPool, matchedModel: mCtx.matchedModel };
  };
  const neonZh = runRealExtractAndMatch('Gemini Neon 极高 · 1M');
  assert.equal(neonZh.extracted.modelId, 'model_placeholder_m535');
  assert.equal(neonZh.extracted.productKey, 'product:google:gemini-neon');
  assert.equal(neonZh.matchedPool?.title, 'Gemini Models');
  assert.equal(neonZh.matchedModel?.productLabel, 'Gemini Neon');
  const neonEnExtra = runRealExtractAndMatch('Gemini Neon Extra');
  assert.equal(neonEnExtra.extracted.modelId, 'model_placeholder_m535');
  assert.equal(neonEnExtra.matchedPool?.title, 'Gemini Models');
  const hydroZh = runRealExtractAndMatch('Gemini Hydrogen 高', {}, unifiedQuotaSnap.pools, []);
  assert.equal(hydroZh.matchedPool?.title, 'Gemini Models');
  const orchDefault = runRealExtractAndMatch('Orchestrator Default (Gemini Pro)', {}, unifiedQuotaSnap.pools, []);
  assert.equal(orchDefault.matchedPool?.title, 'Gemini Models');
  const unselected = runRealExtractAndMatch('未选择模型', { 'data-model-selected': 'false' });
  assert.equal(unselected.extracted, null);
  const splitNegative = runRealExtractAndMatch('Gemini Neon 极高', {}, [
    { poolKey: 'shared_gemini_carbon', title: 'Gemini Carbon', models: [] },
    { poolKey: 'shared_gemini_main', title: 'Gemini Hydrogen', models: [] },
  ], []);
  assert.equal(splitNegative.matchedPool, null, 'split Gemini pools must fail closed for unmatched Gemini family');
  const nonGeminiNegative = runRealExtractAndMatch('Mystery Model 高', {}, unifiedQuotaSnap.pools, []);
  assert.equal(nonGeminiNegative.matchedPool, null, 'non-Gemini unknown model must not fall back into Gemini Models');
  // Build-time gate itself must pass on real patched files and reject unpatched vendor files
  verifyContextQuotaMatchingBehavior(await fsp.readFile(corePath, 'utf8'), rendererSrc);
  assert.throws(
    () => verifyContextQuotaMatchingBehavior(
      fs.readFileSync(path.join(VENDOR_ROOT, 'context-viewer-v0.8.8/meter-core.js'), 'utf8'),
      fs.readFileSync(path.join(VENDOR_ROOT, 'context-viewer-v0.8.8/meter-renderer.js'), 'utf8'),
    ),
    /Context quota behavioral gate failed/,
    'build-time gate must fail closed on unpatched context-viewer vendor files',
  );

  // 7. Production default state-dir redirection (no override seam) + bounded corrupt quarantine + bounded ELV-89 backup
  const asarEnginePath = path.join(distDir, 'asar-engine.js');
  const storagePath = path.join(distDir, 'meter-storage.js');
  delete cjsRequire.cache[cjsRequire.resolve(asarEnginePath)];
  delete cjsRequire.cache[cjsRequire.resolve(storagePath)];
  delete cjsRequire.cache[cjsRequire.resolve(collectorPath)];
  const asarEngine = cjsRequire(asarEnginePath);
  const patchedCollector = cjsRequire(collectorPath);

  const prevAgDirEnv = process.env.AG_DIR;
  delete process.env.AG_DIR;
  try {
    const expectedStateDir = asarEngine.getStateDir();
    assert.ok(!expectedStateDir.toLowerCase().includes('.gemini'), `expected D-drive/fixture stateDir, got ${expectedStateDir}`);
    const defaultLedgerPath = path.join(expectedStateDir, 'pricing_ledger_v1.json');

    // Corrupt all-zero ledger + corrupt .bak.json polled repeatedly produces at most 1 .corrupt.bak.json and 0 timestamped copies
    await fsp.mkdir(expectedStateDir, { recursive: true });
    await fsp.writeFile(defaultLedgerPath, Buffer.alloc(4096, 0));
    await fsp.writeFile(path.join(expectedStateDir, 'pricing_ledger_v1.bak.json'), Buffer.alloc(4096, 0));
    for (let i = 0; i < 15; i++) {
      const guarded = patchedCollector.loadPricingLedger();
      assert.equal(guarded.__corrupted, true);
      assert.equal(guarded.__unreadable, true);
    }
    const afterCorruptFiles = await fsp.readdir(expectedStateDir);
    const corruptCopies = afterCorruptFiles.filter((n) => n.includes('.corrupt'));
    assert.deepEqual(corruptCopies, ['pricing_ledger_v1.corrupt.bak.json']);

    // Replace with valid ledger containing keepalive_bound + explicit email + recent live_confirmed_account records
    await fsp.rm(path.join(expectedStateDir, 'pricing_ledger_v1.bak.json'), { force: true });
    const nowMs = Date.now();
    const validLedger = {
      version: '1.0.0',
      updatedAt: new Date(nowMs).toISOString(),
      calls: {
        call_keepalive: {
          timestamp: nowMs - 600000,
          isKeepalive: true,
          accountScopeKey: 'acct_0123456789abcdef',
          accountAttributionConfidence: 'keepalive_bound',
        },
        call_email: {
          timestamp: nowMs - 600000,
          accountEmail: 'fixture@example.invalid',
          accountScopeKey: 'acct_fedcba9876543210',
          accountAttributionConfidence: 'explicit_account_email',
        },
        call_recent_live: {
          timestamp: nowMs - 5000,
          liveObservedAtMs: nowMs - 5000,
          accountScopeKey: 'acct_0123456789abcdef',
          accountAttributionConfidence: 'live_confirmed_account',
        },
      },
    };
    await fsp.writeFile(defaultLedgerPath, JSON.stringify(validLedger, null, 2) + '\n', 'utf8');

    // First repair persists attributionRepairVersion on keepalive & email calls and writes 1 bounded .bak-pre-elv89.json
    const rep1 = patchedCollector.repairAndMigrateAccountLedger();
    assert.equal(rep1.ok, true);
    assert.ok(rep1.updatedCount >= 2, `expected updatedCount >= 2, got ${rep1.updatedCount}`);
    assert.equal(rep1.backupPath, `${defaultLedgerPath}.bak-pre-elv89.json`);
    const bakStat1 = await fsp.stat(rep1.backupPath);

    // Subsequent zero-change repair (even while recent live call has no attributionRepairVersion) writes ZERO new backups
    const rep2 = patchedCollector.repairAndMigrateAccountLedger();
    assert.equal(rep2.ok, true);
    assert.equal(rep2.updatedCount, 0);
    assert.equal(rep2.backupPath, null);
    const bakStat2 = await fsp.stat(`${defaultLedgerPath}.bak-pre-elv89.json`);
    assert.equal(bakStat2.mtimeMs, bakStat1.mtimeMs, 'Zero-change repair unexpectedly rewrote backup');

    // Forced repair still reuses the single bounded backup file without timestamp proliferation
    const rep3 = patchedCollector.repairAndMigrateAccountLedger({ force: true });
    assert.equal(rep3.ok, true);
    const elvBaks = (await fsp.readdir(expectedStateDir)).filter((n) => n.includes('bak-pre-elv89'));
    assert.deepEqual(elvBaks, ['pricing_ledger_v1.json.bak-pre-elv89.json']);
  } finally {
    if (prevAgDirEnv === undefined) delete process.env.AG_DIR;
    else process.env.AG_DIR = prevAgDirEnv;
  }

  // 6. Real extracted dist/meter-enhance.js & dist/meter-context-unlock.js Electron host-path discovery
  const hostAppRoot = await fsp.mkdtemp(path.join(tmpRoot, 'e2e-host-electron-'));
  const hostExe = path.join(hostAppRoot, 'Antigravity.exe');
  const hostLs = path.join(hostAppRoot, 'resources', 'bin', 'language_server.exe');
  const isolatedLocal = path.join(hostAppRoot, 'isolated-local');
  await fsp.mkdir(path.dirname(hostLs), { recursive: true });
  await fsp.writeFile(hostExe, 'stub-exe');
  await fsp.writeFile(hostLs, 'stub-host-ls');
  const enhancePath = path.join(distDir, 'meter-enhance.js');
  const unlockPath = path.join(distDir, 'meter-context-unlock.js');
  delete cjsRequire.cache[cjsRequire.resolve(enhancePath)];
  delete cjsRequire.cache[cjsRequire.resolve(unlockPath)];
  const origExecDesc = Object.getOwnPropertyDescriptor(process, 'execPath');
  const origVersDesc = Object.getOwnPropertyDescriptor(process, 'versions');
  try {
    Object.defineProperty(process, 'execPath', { value: hostExe, configurable: true });
    Object.defineProperty(process, 'versions', { value: { ...process.versions, electron: '35.0.0' }, configurable: true });
    const patchedEnhance = cjsRequire(enhancePath);
    const patchedUnlock = cjsRequire(unlockPath);
    assert.equal(
      patchedEnhance.resolveTargetBinaries({})[0].path,
      hostLs,
      'Real extracted dist/meter-enhance.js must prefer Electron host language_server.exe',
    );
    assert.equal(
      patchedEnhance.resolveTargetBinaries({ localAppData: isolatedLocal, homeDir: hostAppRoot })[0].path,
      path.join(isolatedLocal, 'Programs', 'antigravity', 'resources', 'bin', 'language_server.exe'),
      'Real extracted dist/meter-enhance.js must respect explicit isolated localAppData',
    );
    assert.deepEqual(
      patchedEnhance.resolveTargetBinaries({ backupDir: isolatedLocal }),
      [],
      'Real extracted dist/meter-enhance.js must fail closed on isolation signal without homeDir/localAppData',
    );
    assert.equal(
      patchedUnlock.detectTargetBinary(),
      hostLs,
      'Real extracted dist/meter-context-unlock.js must prefer Electron host language_server.exe',
    );
  } finally {
    if (origExecDesc) Object.defineProperty(process, 'execPath', origExecDesc);
    if (origVersDesc) Object.defineProperty(process, 'versions', origVersDesc);
  }
}

async function createTestRoot(mode) {
  let base = os.tmpdir();
  if (process.platform === 'win32') {
    base = ['D:/agents/tmp', 'D:/Codex/temp'].find((dir) => fs.existsSync(dir));
    assert.ok(base, 'Antigravity fixtures require the managed D: temp directory');
    base = path.resolve(base);
    const parents = [base];
    while (path.dirname(parents[0]) !== parents[0]) parents.unshift(path.dirname(parents[0]));
    for (const dir of parents) {
      assert.ok(fs.lstatSync(dir).isDirectory(), `Expected an ordinary fixture directory: ${dir}`);
      assert.equal(fs.realpathSync(dir).toLowerCase(), dir.toLowerCase(), `Redirected fixture directory: ${dir}`);
    }
  }
  return fsp.mkdtemp(path.join(base, `antigravity-addons-${mode}-`));
}

function buildSyntheticZip(filesObj, prefix = 'MZ\x90\x00synthetic-pe-prefix') {
  const chunks = [Buffer.from(prefix, 'latin1')];
  for (const [name, content] of Object.entries(filesObj)) {
    const raw = Buffer.isBuffer(content) ? content : Buffer.from(String(content), 'utf8');
    const compressed = deflateRawSync(raw);
    const nameBuf = Buffer.from(name, 'latin1');
    const header = Buffer.alloc(30);
    header.writeUInt32LE(0x04034b50, 0);
    header.writeUInt16LE(20, 4);
    header.writeUInt16LE(0, 6);
    header.writeUInt16LE(8, 8);
    header.writeUInt32LE(crc32(raw), 14);
    header.writeUInt32LE(compressed.length, 18);
    header.writeUInt32LE(raw.length, 22);
    header.writeUInt16LE(nameBuf.length, 26);
    header.writeUInt16LE(0, 28);
    chunks.push(header, nameBuf, compressed);
  }
  return Buffer.concat(chunks);
}

function matchesWebRequestPattern(pattern, url) {
  const m = /^([a-z]+):\/\/([^/:]+):\*(\/.*)$/.exec(pattern);
  if (!m) return false;
  const escapedPath = m[3].replace(/[.+?^${}()|[\]\\]/g, '\\$&').replaceAll('*', '.*');
  const re = new RegExp(`^${m[1]}://${m[2].replaceAll('.', '\\.')}:\\d+${escapedPath}$`);
  return re.test(url);
}

function verifyLanguageRedirect(scheme) {
  const calls = [];
  const webRequest = { onBeforeRequest: (filter, listener) => calls.push({ filter, listener }) };
  const registrations = scheme.match(/^    electron_1\.session\.defaultSession\.webRequest\.onBeforeRequest\([\s\S]*?^    \);/gm);
  assert.equal(registrations?.length, 1);
  vm.runInNewContext(registrations[0], { electron_1: { session: { defaultSession: { webRequest } } }, URL });
  assert.equal(calls.length, 1);
  const { filter, listener } = calls[0];
  assert.deepEqual([...filter.urls].sort(), ['http://127.0.0.1:*/main.js*', 'https://127.0.0.1:*/main.js*']);
  for (const [url, expected, expectCallback] of [
    ['http://127.0.0.1:45001/main.js', ['agy-zhcn://bundle/main.js'], true],
    ['http://127.0.0.1:45001/main.js?v=2247c7df', ['agy-zhcn://bundle/main.js'], true],
    ['https://127.0.0.1:53322/main.js', ['agy-zhcn://bundle/main.js'], true],
    ['https://127.0.0.1:53322/main.js?v=2247c7df', ['agy-zhcn://bundle/main.js'], true],
    ['http://127.0.0.1:45001/main.js.map', [], true],
    ['http://127.0.0.1:45001/main.jsx', [], true],
    ['http://localhost:45001/main.js', [], false],
    ['https://example.org:53322/main.js', [], false],
    ['http://127.0.0.1:45001/sub/main.js', [], false],
    ['https://127.0.0.1:53322/other.js', [], false],
  ]) {
    const redirects = [];
    let callbackCount = 0;
    if (filter.urls.some((pattern) => matchesWebRequestPattern(pattern, url))) {
      listener({ url }, (result) => {
        callbackCount++;
        if (result?.redirectURL) redirects.push(result.redirectURL);
      });
    }
    assert.equal(callbackCount, expectCallback ? 1 : 0, `callback count for ${url}`);
    assert.deepEqual(redirects, expected, url);
  }
}

async function runUnitTests() {
  const tmpRoot = await createTestRoot('unit');
  try {
    // Unit 1: packAsarWithOverlay preserves untouched bytes & updates offsets cleanly
    const build = (updatedAt, version = '1', code = 'unchanged') => buildSyntheticAsar({
      'dist/meter-manifest.json': JSON.stringify({ version, updatedAt }),
      'dist/main.js': code,
    });
    const first = build('2026-01-01T00:00:00.000Z');
    const next = '2026-01-02T00:00:00.000Z';
    verifyTitleOnlyRebuild(first, build(next));
    assert.throws(() => verifyTitleOnlyRebuild(first, build(next, '2')), /meter-manifest/);
    assert.throws(() => verifyTitleOnlyRebuild(first, build(next, '1', 'changed')), /main\.js/);
    const baseAsar = buildSyntheticAsar({
      'package.json': '{"name":"antigravity","version":"2.99.0"}',
      'dist/alpha.js': 'console.log("alpha-orig");\n',
      'dist/beta.js': 'console.log("beta-untouched-bytes");\n',
      'dist/omega.js': 'console.log("omega-untouched");\n',
    });
    const replacements = new Map([
      ['dist/alpha.js', Buffer.from('console.log("alpha-longer-patched-payload");\n', 'utf8')],
    ]);
    const additions = new Map([
      ['dist/nested/added.json', Buffer.from('{"ok":true}\n', 'utf8')],
    ]);
    const packed = packAsarWithOverlay(baseAsar, replacements, additions);
    assert.equal(packed.unchangedCount, 3);
    const { header: h1, body: b1 } = unpackAsar(packed.buffer);
    const e1 = walkAsar(h1);
    assert.equal(e1.size, 5);
    assert.equal(
      b1.subarray(Number(e1.get('dist/beta.js').offset), Number(e1.get('dist/beta.js').offset) + e1.get('dist/beta.js').size).toString('utf8'),
      'console.log("beta-untouched-bytes");\n',
    );
    assert.equal(
      b1.subarray(Number(e1.get('dist/nested/added.json').offset), Number(e1.get('dist/nested/added.json').offset) + e1.get('dist/nested/added.json').size).toString('utf8'),
      '{"ok":true}\n',
    );
    console.log('UNIT PASS 1: packAsarWithOverlay replacement, addition, and untouched readback');

    // Unit 2: detectAddonMarkers detects all 7 markers (including escaped Lxss path, updater relaunch & taskbar AUMID) and empty on clean ASAR
    const cleanUnpacked = unpackAsar(baseAsar);
    assert.deepEqual(detectAddonMarkers(walkAsar(cleanUnpacked.header), cleanUnpacked.body), []);

    const patchedAsar = buildSyntheticAsar({
      'dist/customScheme.js': "callback({ redirectURL: 'agy-zhcn://bundle/main.js' });",
      'dist/preload.js': '// AGY_CONTEXT_CAPSULE_START\n// Antigravity Context Meter preload Injection Start\n',
      'dist/utils.js': '// Antigravity Context Meter utils Injection Start\n',
      'dist/updater.js': "electron_1.app.setAppUserModelId('com.google.antigravity');\nelectron_1.app.__zhcnUpdaterRelaunchHandedOff = true;\n",
      'dist/wsl.js': "const key = 'HKCU\\\\Software\\\\Microsoft\\\\Windows\\\\CurrentVersion\\\\Lxss';\n",
    });
    const patchedUnpacked = unpackAsar(patchedAsar);
    assert.deepEqual(
      detectAddonMarkers(walkAsar(patchedUnpacked.header), patchedUnpacked.body).sort(),
      ALL_MARKERS,
    );
    console.log('UNIT PASS 2: detectAddonMarkers detects all 7 markers accurately');

    // Unit 3: detectHubLoadAnchor handles 2.34.0, legacy, future signature, and refuses absent/ambiguous
    assert.equal(
      detectHubLoadAnchor('function f() {\n    void loadHubWindowUrl(win, url, { skipBootstrapMint });\n}'),
      '    void loadHubWindowUrl(win, url, { skipBootstrapMint });',
    );
    assert.equal(
      detectHubLoadAnchor('function f() {\n    void win.loadURL(url);\n}'),
      '    void win.loadURL(url);',
    );
    assert.equal(
      detectHubLoadAnchor('function f() {\n    void loadHubWindowUrl(win, url, { mode: "v3" });\n}'),
      '    void loadHubWindowUrl(win, url, { mode: "v3" });',
    );
    assert.equal(detectHubLoadAnchor('function f() {\n    void otherNav(win, url);\n}'), null);
    assert.equal(
      detectHubLoadAnchor('    void loadHubWindowUrl(win, url, { a: 1 });\n    void loadHubWindowUrl(win, url, { b: 2 });'),
      null,
    );
    console.log('UNIT PASS 3: detectHubLoadAnchor unique match and fail-closed refusal');

    // Unit 4: applyWslLayer passes offline behavioral fixture and degrades cleanly when anchor changes
    const syntheticWslJs = [
      '"use strict";',
      'const child_process = require("child_process");',
      'const fs = require("fs");',
      'const path = require("path");',
      'const { promisify } = require("util");',
      'const execFileAsync = promisify(child_process.execFile);',
      'exports.WSL_EXE = path.join(process.env.SystemRoot || "C:\\\\Windows", "System32", "wsl.exe");',
      'function isWslAvailable() { return process.platform === "win32" && fs.existsSync(exports.WSL_EXE); }',
      'function decodeWslOutput(buf) { return buf.includes(0) ? buf.toString("utf16le").replace(/^\\uFEFF/, "") : buf.toString("utf8"); }',
      'async function execWsl(args) {',
      '    const { stdout } = await execFileAsync(exports.WSL_EXE, args, {',
      '        encoding: "buffer",',
      '            timeout: 30000,',
      '        });',
      '        return decodeWslOutput(stdout);',
      '}',
      'async function listWslDistros() {',
      "    const output = await execWsl(['--list', '--verbose']);",
      '    return output.split(/\\r?\\n/).slice(1).map((line) => line.replace(/^\\*\\s*/, "").trim()).filter(Boolean).map((line) => {',
      '        const [name, state, version] = line.split(/\\s+/);',
      '        return { name, state, version: Number(version) };',
      '    }).filter((d) => d.version === 2 && !d.name.startsWith("docker-desktop"));',
      '}',
      'exports.listWslDistros = listWslDistros;',
    ].join('\n');
    const wslRes = applyWslLayer(syntheticWslJs, tmpRoot);
    assert.equal(wslRes.status, 'ready');
    await wslRes.verifyAsync();
    const syntheticWslJs241 = syntheticWslJs.replace(
      'const { promisify } = require("util");',
      [
        'const { promisify } = require("util");',
        'const electron_1 = require("electron");',
        'const string_decoder_1 = require("string_decoder");',
        'const authBootstrap_1 = require("./authBootstrap");',
        'const loginShellEnv_1 = require("./loginShellEnv");',
        'const loginShellPolicy_1 = require("./loginShellPolicy");',
        'const WSL_SKIPPED_ENV_VARS = new Set([...loginShellPolicy_1.LOGIN_SHELL_DROPPED_VARS, ...Object.keys(loginShellPolicy_1.LOGIN_SHELL_INJECTED_ENV)]);',
      ].join('\n'),
    );
    const wslRes241 = applyWslLayer(syntheticWslJs241, tmpRoot);
    assert.equal(wslRes241.status, 'ready');
    await wslRes241.verifyAsync();
    const wslUnexpectedReq = applyWslLayer(
      syntheticWslJs.replace('const { promisify } = require("util");', 'const { promisify } = require("util");\nrequire("./unknownModule");'),
      tmpRoot,
    );
    assert.equal(wslUnexpectedReq.status, 'ready');
    await assert.rejects(() => wslUnexpectedReq.verifyAsync(), /Unexpected WSL require: \.\/unknownModule/);
    const wslSkipped = applyWslLayer('exports.listWslDistros = async () => [];', tmpRoot);
    assert.equal(wslSkipped.status, 'skipped');
    console.log('UNIT PASS 4: applyWslLayer behavioral fixture, 2.41+ requires and anchor degradation');

    await verifyLanguageLoader(tmpRoot, syntheticWslJs);

    // Unit 5: parseArgs handles flags cleanly and rejects unknown flags
    const parsed = parseArgs(['reconcile', '--apply', '--from-backup', '--app-dir', 'D:/tmp/app']);
    assert.equal(parsed.command, 'reconcile');
    assert.equal(parsed.apply, true);
    assert.equal(parsed.fromBackup, true);
    assert.equal(parsed.appDir, 'D:/tmp/app');
    assert.throws(() => parseArgs(['status', '--bogus']), /Unknown argument/);
    console.log('UNIT PASS 5: parseArgs flag handling');

    // Unit 6: 2.34+ context-viewer CSRF & host-path patchers fail closed on missing anchors and resolve authBootstrap / daemon_hub / legacy HTML / Electron host paths
    assert.throws(() => patchContextLocalApi('module.exports = {};'), /Anchor local-api:/);
    assert.throws(() => patchContextMeterCollector('module.exports = {};'), /Anchor meter-collector:/);
    assert.throws(() => patchContextMeterCore('module.exports = {};'), /Anchor meter-core:/);
    assert.throws(() => patchContextMeterEnhance('module.exports = {};'), /Anchor meter-enhance:/);
    assert.throws(() => patchContextMeterRenderer('console.log(1);'), /Anchor meter-renderer:/);
    assert.throws(() => patchContextMeterStorage('module.exports = {};'), /Anchor meter-storage:/);
    assert.throws(() => patchContextMeterUnlock('module.exports = {};'), /Anchor meter-context-unlock:/);
    assert.throws(() => patchContextModulesConfig('module.exports = {};'), /Anchor modules-config:/);

    const syntheticLocalApi = `'use strict';
const fs = require('fs');
const path = require('path');
const http = require('http');
const https = require('https');
const getAppDataDir = () => '';
const isIsolatedTestPath = () => false;
const HANS_CANDIDATE_PORTS = [];
const LOOPBACK_ORIGIN_RE = /^https?:\\/\\/127\\.0\\.0\\.1:(\\d+)$/;
function normalizeLoopbackOrigin(raw) {
  if (!raw || typeof raw !== 'string') return null;
  try { const o = new URL(raw.trim()).origin; return LOOPBACK_ORIGIN_RE.test(o) ? o : null; } catch { return null; }
}
function parseExplicitPort(raw) { const n = Number(raw); return Number.isInteger(n) && n >= 1 && n <= 65535 ? n : null; }
function request(url, body, token) {
  return new Promise((resolve, reject) => {
    const req = (url.startsWith('https:') ? https : http).request(url, {
      agent: false, rejectUnauthorized: false, method: body ? 'POST' : 'GET',
      headers: body ? { 'Content-Type': 'application/json', 'Connect-Protocol-Version': '1', 'x-codeium-csrf-token': token } : {},
    }, (res) => {
      let text = ''; res.on('data', (c) => { text += c; });
      res.on('end', () => (res.statusCode === 200 ? resolve(text) : reject(new Error(\`HTTP \${res.statusCode}: \${text}\`))));
    });
    req.on('error', reject);
    req.end(body ? JSON.stringify(body) : undefined);
  });
}
function getDevToolsActivePort() { return null; }
function getCandidateCdpPorts() { return []; }
async function discoverAntigravityCdp() { throw new Error('no cdp'); }
function connectCdpWebSocket() {}
function createCdpClient() {}
async function extractAppConfigViaCdp() {
  const cfg = {
        expression:
          '(() => { try { if (!window.__APP_CONFIG__) return null; return { hasConfig: true, csrfToken: window.__APP_CONFIG__.csrfToken || "" }; } catch (e) { return null; } })()',
  };
  return cfg ? null : null;
}

/**
 * 解析并缓存或实时提取指定本地页面原点的 CSRF Token 并构造 RPC 客户端。
 */
async function connectOrigin(rawOrigin, page = null, origins = null, extraMeta = {}) {
  const origin = normalizeLoopbackOrigin(rawOrigin);
  if (!origin) {
    throw new Error('非法的本机回环页面地址');
  }
  let hasConfig = false;
  let token = null;
  try {
    const html = await request(origin + '/');
    const config = html.match(/window\\.__APP_CONFIG__\\s*=\\s*(\\{.*?\\})\\s*;/s);
    if (config) {
      hasConfig = true;
      token = JSON.parse(config[1]).csrfToken;
    }
  } catch (err) {
    if (!page || !page.webSocketDebuggerUrl) throw err;
  }

  if (!hasConfig && page && page.webSocketDebuggerUrl) {
    const cdpCfg = await extractAppConfigViaCdp(page);
    if (cdpCfg && cdpCfg.hasConfig) {
      hasConfig = true;
      token = cdpCfg.csrfToken;
    }
  }

  if (!hasConfig) {
    throw new Error('Antigravity 本地连接信息尚未就绪，请稍后重试');
  }
  if (!token) {
    throw new Error('Antigravity 本地鉴权信息尚未就绪，请稍后重试');
  }

  return {
    origin,
    page,
    ...(extraMeta.port ? { port: extraMeta.port } : {}),
    ...(Array.isArray(extraMeta.pages) ? { pages: extraMeta.pages } : {}),
    origins: Array.isArray(origins) && origins.length ? origins : [origin],
    call: async (method, body) =>
      JSON.parse(
        await request(\`\${origin}/exa.language_server_pb.LanguageServerService/\${method}\`, body, token)
      )
  };
}

/**
 * 连接到本地 Antigravity LanguageServerService。
 * 支持直接传入已知 \`options.origin\` 免 CDP/DevToolsActivePort 直连，亦可通过 CDP 发现所有运行窗口原点。
 */
async function connect(options = {}) {
  if (
    options &&
    options.origin !== undefined &&
    options.origin !== null &&
    String(options.origin).trim() !== ''
  ) {
    const explicitOrigin = normalizeLoopbackOrigin(options.origin);
    if (!explicitOrigin) {
      throw new Error('非法的本机回环页面地址');
    }
    return connectOrigin(explicitOrigin, null, [explicitOrigin]);
  }
  const { port, page, pages } = await discoverAntigravityCdp(options);
  const origins = Array.from(
    new Set((Array.isArray(pages) ? pages : [page]).map(item => normalizeLoopbackOrigin(item?.url)).filter(Boolean))
  );
  const targetOrigin = normalizeLoopbackOrigin(page.url);
  return connectOrigin(targetOrigin, page, origins, { port, pages });
}

module.exports = {
  connect,
  connectOrigin,
  normalizeLoopbackOrigin,
  parseExplicitPort,
  getAppDataDir,
  getDevToolsActivePort,
  getCandidateCdpPorts,
  discoverAntigravityCdp,
  connectCdpWebSocket,
  createCdpClient,
  HANS_CANDIDATE_PORTS
};`;

    const synthDir = path.join(tmpRoot, 'synth-csrf');
    await fsp.mkdir(synthDir, { recursive: true });
    const patchedLocalApiBuf = patchContextLocalApi(syntheticLocalApi);
    await fsp.writeFile(path.join(synthDir, 'local-api.js'), patchedLocalApiBuf);
    const cjsRequire = createRequire(import.meta.url);
    const synthApi = cjsRequire(path.join(synthDir, 'local-api.js'));

    const uSrv = await startMockLsServer({ htmlCsrfToken: '', acceptedTokens: ['u-boot-tok', 'u-daemon-tok'], onRpc: makeMockQuotaRpcs() });
    const uDaemon = await fsp.mkdtemp(path.join(tmpRoot, 'u-daemon-'));
    try {
      // authBootstrap match
      const c1 = await synthApi.connect({
        origin: uSrv.origin,
        authBootstrap: { getActiveLsBaseUrl: () => uSrv.origin, getActiveLsCsrfToken: () => 'u-boot-tok' },
      });
      assert.equal((await c1.call('GetUserStatus', {})).userStatus.email, 'fixture@example.invalid');
      // authBootstrap mismatch + empty daemon fails closed
      await assert.rejects(
        () => synthApi.connect({
          origin: uSrv.origin,
          daemonDir: uDaemon,
          authBootstrap: { getActiveLsBaseUrl: () => `http://127.0.0.1:${uSrv.port + 1}`, getActiveLsCsrfToken: () => 'u-boot-tok' },
        }),
        /本地鉴权信息尚未就绪/,
      );
      // daemon_hub live match (ignoring dead PID & wrong port)
      await fsp.writeFile(path.join(uDaemon, 'hub_dead.json'), JSON.stringify({ pid: 999999, httpPort: uSrv.port, csrfToken: 'dead' }));
      await fsp.writeFile(path.join(uDaemon, `hub_${uSrv.port}.json`), JSON.stringify({ pid: process.pid, httpPort: uSrv.port, csrfToken: 'u-daemon-tok' }));
      const c2 = await synthApi.connect({ origin: uSrv.origin, authBootstrap: null, daemonDir: uDaemon, isPidAlive: (p) => p === process.pid });
      assert.equal((await c2.call('GetUserStatus', {})).userStatus.email, 'fixture@example.invalid');
    } finally {
      await uSrv.close();
    }

    const syntheticRenderer = [
      "      const csrf = window.__APP_CONFIG__?.csrfToken; if (!csrf) throw new Error('后台尚未就绪');",
      "    const csrf = typeof window !== 'undefined' ? window.__APP_CONFIG__?.csrfToken : null;",
      '    .ctx-settings-card-actions{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:2px}',
      '          <div id="enhance-global-result-actions" class="unlock-result-actions" hidden>',
      '            <button id="btn-enhance-restart-ls" class="unlock-btn unlock-btn-secondary" type="button"',
      '              data-i18n="enhance.btn.restartLs">重启语言服务</button>',
      '            <button id="btn-enhance-restart-host" class="unlock-btn unlock-btn-primary" type="button"',
      '              data-i18n="models.restartBtn">重启客户端使设置生效</button>',
      '          </div>',
      '        <div class="ctx-settings-card-actions">',
      '          <button id="btn-enhance-apply-prompt" class="unlock-btn unlock-btn-primary" type="button"',
      '            data-i18n="enhance.btn.applyPrompt">应用提示词与标题设置</button>',
      '          <button id="btn-enhance-refresh" class="unlock-btn unlock-btn-secondary" type="button"',
      '            data-i18n="models.btn.refreshStatus">刷新状态</button>',
      '        </div>',
      "      'enhance.prompt.title': { 'zh-CN': '🧠 回答与工具使用规则', 'zh-TW': '🧠 回答與工具使用規則', en: '🧠 Response & Tool Usage Rules' },",
      "      'enhance.btn.applyPrompt': { 'zh-CN': '应用提示词与标题设置', 'zh-TW': '套用提示詞與標題設定', en: 'Apply Prompt & Title Settings' },",
      "      'enhance.btn.applyPromptBusy': { 'zh-CN': '正在写入提示词…', 'zh-TW': '正在寫入提示詞…', en: 'Writing prompt settings…' },",
      "      'enhance.result.appliedNeedRestartLs': { 'zh-CN': '✔ 提示词与标题配置已保存并写入磁盘（{tier} / 中文标题：{title}）。需重启后台语言服务或重开客户端以加载新指令；标题实际效果由模型生成，不保证必定中文。', 'zh-TW': '✔ 提示詞與標題設定已儲存並寫入磁碟（{tier} / 中文標題：{title}）。需重啟後台語言服務或重開用戶端以載入新指令；標題實際效果由模型生成，不保證必定中文。', en: '✔ Prompt & title settings written & saved ({tier} / Title: {title}). Language server or client restart required to reload. Title output depends on model.' },",
      "      'enhance.result.alreadyApplied': { 'zh-CN': '✔ 当前已是目标状态（{tier} / 中文标题：{title}），配置已确认保存，无需重复写入或重启。', 'zh-TW': '✔ 目前已是目標狀態（{tier} / 中文標題：{title}），設定已確認儲存，無需重複寫入或重啟。', en: '✔ Already at target state ({tier} / Title: {title}). Settings verified and saved; no write or restart needed.' },",
      "      const res = await invokeEnhanceApi('apply', {",
      '        promptTier: submittedTier,',
      '        chineseTitle: submittedTitle,',
      '        restartLanguageServer: false',
      '      });',
      '      if (!res || !res.ok) {',
      '        const errPayload = res;',
      "        showEnhanceResultBox(false, () => t('enhance.result.lsRestartFail', { err: resolveSettingsErrorText(errPayload, 'msg.unknownErr') }));",
      '        return;',
      '      }',
      '      const killedCount = Array.isArray(res.killed) ? res.killed.length : (Number(res.killed) || 0);',
      '      hasPendingLsReload = false;',
      '      const hostRestartFlag = needsRestartAfterApply;',
      "      showEnhanceResultBox(true, () => t('enhance.result.lsRestarted', { killed: killedCount }), { needsLsRestart: false, needsHostRestart: hostRestartFlag });",
      '      await refreshEnhanceStatus(false);',
      '    } catch (e) {',
      '      const rawErr = e?.message;',
      "      showEnhanceResultBox(false, () => t('enhance.result.lsRestartFail', { err: translateBackendText(rawErr) || t('msg.unknownErr') }));",
      '    if (!trigger) return null;',
      '',
      '    let effort = null;',
      "    const effortEl = trigger.querySelector?.('[data-testid=\"model-selector-effort-option\"]')",
      "      || trigger.querySelector?.('[data-effort]');",
      '    if (effortEl) {',
      "      effort = effortEl.getAttribute?.('data-effort') || effortEl.textContent?.trim() || null;",
      '    }',
      '',
      '    const clone = trigger.cloneNode ? trigger.cloneNode(true) : trigger;',
      "    const svgs = clone.querySelectorAll ? clone.querySelectorAll('svg, [aria-hidden=\"true\"]') : [];",
      '    if (svgs && svgs.forEach) svgs.forEach(s => s.remove());',
      "    const rawText = (clone.textContent || '').trim();",
      '    if (!rawText) return null;',
      '',
      '    const effortCaseMap = {',
      "      'extra high': 'Extra High',",
      "      xhigh: 'XHigh',",
      "      low: 'Low',",
      "      medium: 'Medium',",
      "      high: 'High',",
      "      extra: 'Extra',",
      "      minimal: 'Minimal',",
      "      max: 'Max'",
      '    };',
      '    let baseText = rawText;',
      '    const mParen = rawText.match(/^(.*?)\\s*\\((Extra High|XHigh|Low|Medium|High|Extra|Minimal|Max)\\)\\s*$/i);',
      '    if (mParen) {',
      '      baseText = mParen[1].trim() || rawText;',
      '      if (!effort) effort = mParen[2];',
      '    } else {',
      '      const mTrail = rawText.match(/^(.*?)\\s+(Extra High|XHigh|Low|Medium|High|Minimal|Max)\\s*$/i);',
      '      if (mTrail) {',
      '        baseText = mTrail[1].trim() || rawText;',
      '        if (!effort) effort = mTrail[2];',
      '      }',
      '    }',
      "    const normEffort = effort ? (effortCaseMap[String(effort).trim().toLowerCase()] || effort) : null;",
      "    const parenLabel = (normEffort && baseText && !baseText.includes('(')) ? `${baseText} (${normEffort})` : rawText;",
      '',
      '    const configs = state.cascadeModelConfigs || state.scan?.cascadeModelConfigs || [];',
      '    const resolveCand = (cand) => cand',
      "      ? (resolveStableModelKeyClient(cand) || (typeof resolveStableModelId === 'function' ? resolveStableModelId(cand, configs) : null))",
      '      : null;',
      '    const stableId = resolveCand(parenLabel) || resolveCand(rawText) || resolveCand(baseText);',
      '      // 2. 次级按共享额度池键归并当前账号目录内的模型',
      '      if (!matchedPool && core?.getSharedQuotaGroupKey) {',
      '        const probeInput = {',
      '          modelId: membersList[0]?.modelId || product.productKey,',
      "          label: product.productLabel || membersList[0]?.label || ''",
      '        };',
      '        const gKey = core.getSharedQuotaGroupKey(probeInput);',
      '        if (gKey) {',
      '          matchedPool = pools.find(p => p.poolKey === gKey) || null;',
      '        }',
      '      }',
      '          if (m.productKey && currentModelInput?.productKey && m.productKey === currentModelInput.productKey) {',
      '            matchedPool = p;',
      '            matchedModel = m;',
      '            break;',
      '          }',
      '        }',
      '        if (matchedPool) break;',
      '      }',
      '      if (!matchedPool && core?.getSharedQuotaGroupKey) {',
      '        const gKey = core.getSharedQuotaGroupKey(currentModelInput);',
      '        matchedPool = updatedPools.find(p => p.poolKey === gKey) || null;',
      '        if (matchedPool) matchedModel = matchedPool.models?.[0] || null;',
      '      }',
      '',
    ].join('\n');
    const patchedRenderer = patchContextMeterRenderer(syntheticRenderer).toString('utf8');
    assert.equal((patchedRenderer.match(/agy_session_csrf_token/g) || []).length, 2);
    assert.ok(patchedRenderer.includes('#enhance-preset-card,#client-brand-lang-card,#proxy-notun-drawer'));
    assert.ok(patchedRenderer.includes('💬 自动中文会话标题'));
    assert.equal((patchedRenderer.match(/id="btn-enhance-restart-ls"/g) || []).length, 1);
    assert.ok(!patchedRenderer.includes('promptTier: submittedTier'), 'Title-only apply must not submit promptTier');
    assert.ok(patchedRenderer.includes('showEnhancePromptResult(true, resolveLsOk)'));
    assert.ok(patchedRenderer.includes("'极高': 'XHigh'"));
    assert.ok(patchedRenderer.includes("data-model-selected') === 'false'"));
    assert.equal((patchedRenderer.match(/geminiPools\.length === 1/g) || []).length, 2);

    const syntheticCore = [
      'function getModelPoolKey(raw) {',
      "  if (!raw) return 'unknown';",
      "  const text = typeof raw === 'object' ? [raw.modelId, raw.model, raw.label, raw.poolKey].filter(Boolean).join(' ') : String(raw);",
      "  const s = String(text || '').toLowerCase().trim();",
      "  if (!s) return 'unknown';",
      "    if (s.includes('carbon') || s.includes('gemini-4-carbon') || s.includes('m670')) {",
      "      return 'gemini-4-carbon';",
      '    }',
      '    // 优先匹配 Argon / Orchestrator (Argon)，允许裸 gemini-pro-orchestrator 与已知变体但不吞并未知后缀',
      "    if (s.includes('argon') || s.includes('gemini-4-argon') || s.includes('m668') || /\\bgemini-pro-orchestrator(?:-(?:argon|g1(?:-pro)?))?(?![a-z0-9-])/.test(s)) {",
      "      return 'gemini-4-argon';",
      '    }',
      "    if (s.includes('hydrogen') || s.includes('gemini-4-hydrogen')) {",
      "      return 'gemini-4-hydrogen';",
      '    }',
      "  return s.replace(/[^a-z0-9_-]/g, '') || 'unknown';",
      '}',
      'function getSharedQuotaGroupKey(raw) {',
      '  const pk = getModelPoolKey(raw);',
      "  if (pk === 'gemini-4-hydrogen') return 'shared_gemini_main';",
      "    if (pk === 'gemini-4-argon') return 'shared_gemini_argon';",
      "    if (pk === 'gemini-4-carbon') return 'shared_gemini_carbon';",
      "    return pk && pk !== 'unknown' ? `shared_${pk}` : 'unknown';",
      '}',
      '  // 力度档位白名单（按长度降序排列，防止 Extra High / XHigh 被部分匹配为 High/Extra）',
      "  const EFFORT_WHITELIST = ['Extra High', 'XHigh', 'Low', 'Medium', 'High', 'Extra', 'Minimal', 'Max'];",
      '  // 预编译档位解析正则，避免 groupModelProduct 高频调用时重复编译 RegExp',
      "  const EFFORT_REGEX_PARTS = EFFORT_WHITELIST.map(e => e.replace(/\\s+/g, '\\\\s+')).join('|');",
      "  const EFFORT_PAREN_RE = new RegExp(`^(.+?)\\\\s*[\\\\(（](${EFFORT_REGEX_PARTS})[\\\\)）]\\\\s*$`, 'i');",
      "  const EFFORT_SUFFIX_RE = new RegExp(`^(.+?)\\\\s+(${EFFORT_REGEX_PARTS})\\\\s*$`, 'i');",
      '  function normalizeEffortValue(raw) {',
      "    if (typeof raw !== 'string') return null;",
      "    const s = raw.trim().replace(/[_-]+/g, ' ').replace(/\\s+/g, ' ').toLowerCase();",
      '    if (!s) return null;',
      "    if (s === 'x high' || s === 'xhigh') return 'XHigh';",
      '    for (const item of EFFORT_WHITELIST) { if (item.toLowerCase() === s) return item; }',
      '    return null;',
      '  }',
      '  function normalizeModelLookupName(v) { return String(v || "").toLowerCase().replace(/[^a-z0-9\\u4e00-\\u9fa5]+/g, ""); }',
      '  function groupModelProduct(config) {',
      "    let productLabel = String(typeof config === 'string' ? config : (config?.label || config?.modelId || '')).trim();",
      '    let effort = null;',
      '    const parenRe = EFFORT_PAREN_RE;',
      '    const suffixRe = EFFORT_SUFFIX_RE;',
      '    if (productLabel) {',
      '      const mParen = productLabel.match(parenRe);',
      '      if (mParen) { productLabel = mParen[1].trim(); effort = normalizeEffortValue(mParen[2]); }',
      '      else { const mSuffix = productLabel.match(suffixRe); if (mSuffix) { productLabel = mSuffix[1].trim(); effort = normalizeEffortValue(mSuffix[2]); } }',
      '    }',
      "    const slug = productLabel.toLowerCase().replace(/[^a-z0-9.\\u4e00-\\u9fa5]+/g, '-').replace(/^-+|-+$/g, '');",
      '    return { productKey: `product:google:${slug}`, productLabel, effort };',
      '  }',
      '  function findMatched(pools, targetInput) {',
      "      const targetStr = typeof targetInput === 'object' ? String(targetInput.modelId || targetInput.label || '') : String(targetInput || '');",
      '      const tLower = targetStr.trim().toLowerCase();',
      "      const tStripped = tLower.replace(/^model_/, '');",
      '      const tNorm = normalizeModelLookupName(targetStr);',
      '',
      '      for (const pool of pools) {',
      '        for (const m of pool.models) {',
      '          const allIds = [...m.modelIds, ...m.aliases].map(x => x.toLowerCase());',
      "          if (allIds.some(id => id === tLower || id.replace(/^model_/, '') === tStripped)) {",
      '            return { pool, model: m };',
      '          }',
      '          if (tNorm && normalizeModelLookupName(m.productLabel) === tNorm) {',
      '            return { pool, model: m };',
      '          }',
      '        }',
      '      }',
      '      const fallbackGroup = getSharedQuotaGroupKey(targetInput);',
      '      const byGroup = pools.find(p => p.poolKey === fallbackGroup);',
      '      if (byGroup) {',
      '        return { pool: byGroup, model: byGroup.models[0] || null };',
      '      }',
      '      return { pool: null, model: null };',
      '  }',
      '  module.exports = { getModelPoolKey, getSharedQuotaGroupKey, normalizeEffortValue, groupModelProduct, findMatched };',
    ].join('\n');
    const patchedCoreSrc = patchContextMeterCore(syntheticCore).toString('utf8');
    const coreMod = { exports: {} };
    vm.runInNewContext(patchedCoreSrc, { module: coreMod, exports: coreMod.exports });
    assert.equal(coreMod.exports.getModelPoolKey('Gemini Neon 极高'), 'gemini-4-neon');
    assert.equal(coreMod.exports.getSharedQuotaGroupKey('Gemini Neon 极高'), 'shared_gemini_neon');
    assert.equal(coreMod.exports.getSharedQuotaGroupKey('Gemini Helium 极高'), 'shared_gemini_helium');
    assert.equal(coreMod.exports.normalizeEffortValue('极高'), 'XHigh');
    assert.equal(coreMod.exports.normalizeEffortValue('最大'), 'Max');
    assert.equal(coreMod.exports.normalizeEffortValue('无'), 'None');
    assert.deepEqual({ ...coreMod.exports.groupModelProduct('Gemini Neon 极高 · 1M') }, {
      productKey: 'product:google:gemini-neon',
      productLabel: 'Gemini Neon',
      effort: 'XHigh',
    });
    const unifiedPools = [
      {
        poolKey: 'shared_gemini_carbon',
        title: 'Gemini Models',
        models: [
          { productKey: 'product:google:gemini-neon', productLabel: 'Gemini Neon', modelIds: ['gemini-4-neon-xhigh'], aliases: [] },
        ],
      },
      { poolKey: 'shared_3p_pool', title: 'Claude and GPT models', models: [] },
    ];
    assert.equal(coreMod.exports.findMatched(unifiedPools, 'Gemini Neon 极高').pool?.title, 'Gemini Models');
    assert.equal(coreMod.exports.findMatched(unifiedPools, 'Gemini Hydrogen 高').pool?.title, 'Gemini Models');
    assert.equal(coreMod.exports.findMatched(unifiedPools, 'Orchestrator Default (Gemini Pro)').pool?.title, 'Gemini Models');
    assert.equal(coreMod.exports.findMatched(unifiedPools, 'Mystery Model 高').pool, null);
    assert.equal(
      coreMod.exports.findMatched([
        { poolKey: 'shared_gemini_carbon', title: 'Gemini Carbon', models: [] },
        { poolKey: 'shared_gemini_main', title: 'Gemini Hydrogen', models: [] },
      ], 'Gemini Helium 极高').pool,
      null,
      'Split Gemini pools must fail closed rather than guessing a pool',
    );

    // Host Electron execPath discovery for meter-enhance and meter-context-unlock
    const hostAppRoot = await fsp.mkdtemp(path.join(tmpRoot, 'host-electron-app-'));
    const hostExe = path.join(hostAppRoot, 'Antigravity.exe');
    const hostLs = path.join(hostAppRoot, 'resources', 'bin', 'language_server.exe');
    const fallbackLocalApp = path.join(hostAppRoot, 'fallback-local');
    const fallbackLs = path.join(fallbackLocalApp, 'Programs', 'antigravity', 'resources', 'bin', 'language_server.exe');
    const isolatedLocalApp = path.join(hostAppRoot, 'isolated-local');
    await fsp.mkdir(path.dirname(hostLs), { recursive: true });
    await fsp.mkdir(path.dirname(fallbackLs), { recursive: true });
    await fsp.writeFile(hostExe, 'stub-exe');
    await fsp.writeFile(hostLs, 'stub-host-ls');
    await fsp.writeFile(fallbackLs, 'stub-fallback-ls');

    const syntheticEnhance = [
      'function resolveStandaloneAgyPath(localAppData) { return path.join(localAppData, "agy.exe"); }',
      'function resolveTargetBinaries(options = {}) {',
      '  const hasIsolationSignal = Boolean(options.backupDir || options.enhanceBackupDir || options.stateDir || options.skipProcessCheck || process.env.NODE_TEST_CONTEXT);',
      '  if (hasIsolationSignal && !(options.homeDir && options.localAppData)) return [];',
      '  const platform = options.platform || process.platform;',
      '  const home = options.homeDir || "C:\\\\Users\\\\fixture";',
      '  if (platform !== "win32") return [];',
      "  const localAppData = options.localAppData || process.env.LOCALAPPDATA || path.join(home, 'AppData', 'Local');",
      '',
      "  const desktopPath = path.join(localAppData, 'Programs', 'antigravity', 'resources', 'bin', 'language_server.exe');",
      "  const standalonePath = resolveStandaloneAgyPath(localAppData, home, 'win32');",
      "  const ideExtPath = path.join(localAppData, 'Programs', 'antigravity', 'resources', 'app', 'extensions', 'antigravity', 'bin', 'language_server_windows_x64.exe');",
      '  return [{ id: "desktop", path: desktopPath }, { id: "cli", path: standalonePath }];',
      '}',
      'module.exports = { resolveTargetBinaries };',
    ].join('\n');
    const patchedEnhanceSrc = patchContextMeterEnhance(syntheticEnhance).toString('utf8');
    const loadEnhanceInCtx = (procOverrides) => {
      const mod = { exports: {} };
      vm.runInNewContext(patchedEnhanceSrc, {
        module: mod,
        exports: mod.exports,
        fs,
        path,
        process: {
          platform: 'win32',
          execPath: hostExe,
          versions: { electron: '35.0.0' },
          env: { LOCALAPPDATA: fallbackLocalApp },
          ...procOverrides,
        },
      });
      return mod.exports;
    };
    const enhanceElectron = loadEnhanceInCtx({});
    assert.equal(enhanceElectron.resolveTargetBinaries({})[0].path, hostLs, 'Electron host language_server.exe should win over C: default');
    assert.equal(
      enhanceElectron.resolveTargetBinaries({ localAppData: isolatedLocalApp, homeDir: hostAppRoot })[0].path,
      path.join(isolatedLocalApp, 'Programs', 'antigravity', 'resources', 'bin', 'language_server.exe'),
      'Explicit isolated localAppData must not be bypassed by Electron execPath',
    );
    assert.deepEqual(Array.from(enhanceElectron.resolveTargetBinaries({ backupDir: isolatedLocalApp })), [], 'Isolation signal without homeDir/localAppData must still fail closed');
    const enhancePlainNode = loadEnhanceInCtx({ versions: {} });
    assert.equal(enhancePlainNode.resolveTargetBinaries({})[0].path, fallbackLs, 'Non-Electron runtime must keep default LOCALAPPDATA resolution');

    const syntheticUnlock = [
      'function detectTargetBinary(customPath) {',
      '  if (customPath) return customPath;',
      '  const home = "C:\\\\Users\\\\fixture";',
      '  const candidates = [];',
      "  if (process.platform === 'win32') {",
      "    const localAppData = process.env.LOCALAPPDATA || path.join(home, 'AppData', 'Local');",
      "    const programFiles = process.env.ProgramFiles || 'C:\\\\Program Files';",
      '    candidates.push(',
      "      path.join(localAppData, 'Programs', 'antigravity', 'resources', 'bin', 'language_server.exe'),",
      "      path.join(programFiles, 'antigravity', 'resources', 'bin', 'language_server.exe'),",
      "      path.join(programFiles, 'Google Antigravity', 'resources', 'bin', 'language_server.exe')",
      '    );',
      '  }',
      '  for (const p of candidates) { if (fs.existsSync(p)) return p; }',
      '  return null;',
      '}',
      'module.exports = { detectTargetBinary };',
    ].join('\n');
    const patchedUnlockSrc = patchContextMeterUnlock(syntheticUnlock).toString('utf8');
    const loadUnlockInCtx = (procOverrides) => {
      const mod = { exports: {} };
      vm.runInNewContext(patchedUnlockSrc, {
        module: mod,
        exports: mod.exports,
        fs,
        path,
        process: {
          platform: 'win32',
          execPath: hostExe,
          versions: { electron: '35.0.0' },
          env: { LOCALAPPDATA: fallbackLocalApp, ProgramFiles: path.join(hostAppRoot, 'no-pf') },
          ...procOverrides,
        },
      });
      return mod.exports;
    };
    assert.equal(loadUnlockInCtx({}).detectTargetBinary(), hostLs, 'Unlock detector must prefer Electron host language_server.exe');
    assert.equal(loadUnlockInCtx({ versions: {} }).detectTargetBinary(), fallbackLs, 'Non-Electron unlock detector must fall back to default paths');

    // verifyTitleOnlyRebuild ignores shifted offsets on untouched members and reports only content-changed files
    const makeManifestAsar = (updatedAt, extraA = 'alpha', extraB = 'beta-unchanged') => {
      const m = JSON.stringify({ version: '0.8.8', hostVersion: '2.42.0', updatedAt }, null, 2);
      return buildSyntheticAsar({
        'dist/a-growing.js': extraA,
        'dist/b-untouched.js': extraB,
        'dist/meter-manifest.json': m,
      });
    };
    verifyTitleOnlyRebuild(
      makeManifestAsar('2026-12-18T13:18:42.154Z'),
      makeManifestAsar('2026-12-18T13:36:38.444Z'),
    );
    assert.throws(
      () => verifyTitleOnlyRebuild(
        makeManifestAsar('2026-12-18T13:18:42.154Z', 'alpha', 'beta-unchanged'),
        makeManifestAsar('2026-12-18T13:36:38.444Z', 'alpha-extended-shifts-offset', 'beta-unchanged'),
      ),
      (err) => {
        assert.match(err.message, /Unexpected ASAR change: dist\/a-growing\.js$/);
        assert.doesNotMatch(err.message, /b-untouched/);
        return true;
      },
    );
    console.log('UNIT PASS 6: 2.34+ context-viewer CSRF, Electron host-path patchers & offset-agnostic ASAR diff');

    // Unit 7: applyUpdaterLayer behavioral fixture and anchor degradation
    const syntheticUpdaterJs = [
      '"use strict";',
      'var __importStar = (m) => m;',
      'const electron_updater_1 = require("electron-updater");',
      'const electron_1 = require("electron");',
      'const child_process_1 = require("child_process");',
      'let installingUpdate = false;',
      'async function quitAndInstall(isSilent = false) {',
      '    if (!electron_1.app.isPackaged) return;',
      '    if (installingUpdate) return;',
      '    const updater = electron_updater_1.autoUpdater;',
      "    if (process.platform === 'win32' && updater.installerPath) {",
      '        installingUpdate = true;',
      '        let launched = false;',
      '        try {',
      "            const { killLanguageServer } = await Promise.resolve().then(() => __importStar(require('./languageServer')));",
      '            await killLanguageServer();',
      '            electron_updater_1.autoUpdater.quitAndInstall(isSilent, true);',
      '            launched = Boolean(updater.quitAndInstallCalled);',
      '        }',
      '        finally {',
      '            if (!launched) installingUpdate = false;',
      '        }',
      '        return;',
      '    }',
      '    electron_updater_1.autoUpdater.quitAndInstall(isSilent, true);',
      '}',
      'exports.quitAndInstall = quitAndInstall;',
    ].join('\n');
    const updRes = applyUpdaterLayer(
      syntheticUpdaterJs,
      'D:/fixture/state/post-quit-hook.json',
      'D:/fixture/backup/LaunchAntigravity.exe',
      tmpRoot,
    );
    assert.equal(updRes.status, 'ready');
    await updRes.verifyAsync();
    const updSkipped = applyUpdaterLayer('exports.quitAndInstall = async () => {};', 'D:/h.json', 'D:/l.exe', tmpRoot);
    assert.equal(updSkipped.status, 'skipped');
    console.log('UNIT PASS 7: applyUpdaterLayer behavioral fixture and anchor degradation');

    // Unit 8: stale pending-apply.json from an older reconcilerSha256 invalidates pending-ready and rebuilds cleanly
    const fStale = await setupFixture(tmpRoot, 'unit8-stale-pending', false);
    const staleBaseAsar = buildSyntheticAsar({
      'package.json': JSON.stringify({ name: 'antigravity', version: '2.99.1' }),
      'dist/wsl.js': syntheticWslJs,
    });
    await fsp.writeFile(fStale.asarPath, staleBaseAsar);
    await fsp.writeFile(fStale.lsPath, 'synthetic ls for unit8');
    const stagedUnit8 = runCli(['reconcile', '--stage-only', ...fStale.commonArgs]);
    assert.equal(stagedUnit8.status, 'staged-pending');
    assert.equal(stagedUnit8.reconcilerSha256, sha256File(RECONCILER));
    assert.equal(runCli(['status', ...fStale.commonArgs]).status, 'pending-ready');

    const pendingJsonPath = path.join(fStale.stateRoot, 'pending-apply.json');
    const pendingAsarPath = path.join(fStale.stateRoot, 'pending-app.asar');
    const staleMeta = JSON.parse(await fsp.readFile(pendingJsonPath, 'utf8'));
    staleMeta.reconcilerSha256 = '0'.repeat(64);
    await fsp.writeFile(pendingJsonPath, JSON.stringify(staleMeta, null, 2) + '\n', 'utf8');
    await fsp.writeFile(pendingAsarPath, Buffer.from('stale-corrupt-pending-asar', 'utf8'));
    assert.equal(runCli(['status', ...fStale.commonArgs]).status, 'needs-reconcile');

    const rebuiltUnit8 = runCli(['reconcile', '--apply', ...fStale.commonArgs]);
    assert.equal(rebuiltUnit8.status, 'applied');
    assert.equal(sha256File(fStale.asarPath), stagedUnit8.combinedSha256);
    assert.ok(!fs.existsSync(pendingAsarPath));
    assert.ok(!fs.existsSync(pendingJsonPath));
    assert.equal(runCli(['status', ...fStale.commonArgs]).status, 'up-to-date');
    console.log('UNIT PASS 8: reconcilerSha256 mismatch invalidates stale pending-app.asar and rebuilds cleanly');

    if (process.platform === 'win32') {
      const fixture = await setupFixture(tmpRoot, 'synthetic-upgrade', false);
      const oldVersion = '2.98.0';
      const newVersion = '2.99.0';
      const archive = (version) => buildSyntheticAsar({
        'package.json': JSON.stringify({ name: 'antigravity', version }),
        'dist/wsl.js': syntheticWslJs,
      });
      const originalAsar = archive(oldVersion);
      await fsp.writeFile(fixture.asarPath, originalAsar);
      await fsp.writeFile(fixture.lsPath, 'synthetic old language server');
      const old = runCli(['reconcile', '--apply', ...fixture.commonArgs]);
      assert.equal(old.status, 'applied');
      assert.equal(sha256File(path.join(fixture.backupDir, `app.asar.${oldVersion}.original`)), sha256(originalAsar));

      // Surrogate for the NSIS overwrite. The fixture below holds the new ASAR open before Apply.
      const updatedAsar = archive(newVersion);
      const updatedLs = Buffer.from('synthetic new language server');
      await fsp.writeFile(fixture.asarPath, updatedAsar);
      await fsp.writeFile(fixture.lsPath, updatedLs);
      await verifyLockedUpdate(fixture, RECONCILER, newVersion, sha256(updatedAsar), sha256(updatedLs), ['wsl'], ['wsl']);
      assert.equal(sha256File(path.join(fixture.backupDir, `app.asar.${oldVersion}.original`)), sha256(originalAsar));
      await verifyReparseRefusal(tmpRoot, fixture);
      console.log('FIXTURE PASS: synthetic cross-version overwrite, real launcher probe, promotion, backups and reparse refusal');
    }
    console.log('ALL 8 UNIT TESTS PASSED');
  } finally {
    await fsp.rm(tmpRoot, { recursive: true, force: true }).catch(() => {});
  }
}

function runCli(args, reconciler = RECONCILER) {
  const res = spawnSync(process.execPath, [reconciler, ...args], {
    encoding: 'utf8',
    timeout: 120000,
  });
  if (res.status !== 0) {
    throw new Error(`CLI failed (exit ${res.status}):\nSTDOUT:\n${res.stdout}\nSTDERR:\n${res.stderr}`);
  }
  const trimmed = res.stdout.trim();
  assert.ok(trimmed.startsWith('{') && trimmed.endsWith('}'), `Expected single JSON object on stdout, got:\n${res.stdout}`);
  assert.equal(trimmed.split(/\r?\n/).length, 1, `Expected single-line JSON on stdout, got:\n${res.stdout}`);
  return JSON.parse(trimmed);
}

function unpackAsarMember(asarBuf, relPath) {
  const { header, body } = unpackAsar(asarBuf);
  const entry = walkAsar(header).get(relPath);
  if (!entry) return null;
  const start = Number(entry.offset);
  return body.subarray(start, start + entry.size);
}

function replaceMemberInAsar(asarBuf, relPath, transformFn) {
  const orig = unpackAsarMember(asarBuf, relPath);
  assert.ok(orig, `Missing member: ${relPath}`);
  const next = Buffer.from(transformFn(orig.toString('utf8')), 'utf8');
  return packAsarWithOverlay(asarBuf, new Map([[relPath, next]]), new Map()).buffer;
}

async function setupFixture(rootDir, name, installOfficial = true) {
  const base = path.join(rootDir, name);
  const appDir = path.join(base, 'app');
  const backupDir = path.join(base, 'backup');
  const stateRoot = path.join(base, 'state');
  const evidenceRoot = path.join(base, 'evidence');
  const asarPath = path.join(appDir, 'resources/app.asar');
  const lsPath = path.join(appDir, 'resources/bin/language_server.exe');
  await fsp.mkdir(path.dirname(lsPath), { recursive: true });
  const fixture = {
    base, appDir, backupDir, stateRoot, asarPath, lsPath,
    commonArgs: ['--app-dir', appDir, '--backup-dir', backupDir, '--state-root', stateRoot, '--evidence-root', evidenceRoot],
  };
  if (installOfficial) await installOfficialPayload(fixture);
  return fixture;
}

async function verifyLanguageLoader(tmpRoot, syntheticWslJs) {
  const lang = await setupFixture(tmpRoot, 'language-loader', false);
  await fsp.writeFile(lang.lsPath, 'synthetic language server');
  const oldScheme = `    electron_1.session.defaultSession.webRequest.onBeforeRequest(
        { urls: ['https://127.0.0.1:*/main.js'] },
        (_details, callback) => {
            callback({ redirectURL: 'agy-zhcn://bundle/main.js' });
        }
    );`;
  const httpOrigin = "exports.WINDOW_ORIGIN = 'http://127.0.0.1';";
  const httpsOrigin = "exports.WINDOW_ORIGIN = 'https://127.0.0.1';";
  const languageAsar = (scheme, origin, version = '2.40.0') => buildSyntheticAsar({
    'package.json': JSON.stringify({ version }),
    'dist/constants.js': `exports.FLAG = exports.WINDOW_ORIGIN = exports.DYNAMIC_PORT = void 0;\n${origin}`,
    'dist/customScheme.js': scheme,
    'dist/wsl.js': syntheticWslJs,
  });
  const langCli = path.join(lang.base, 'reconcile-addons.mjs');
  await fsp.copyFile(RECONCILER, langCli);
  const lib = path.join(lang.base, 'desktop-zhcn-v3.0.8/antigravity汉化包/语言包/核心程序/src/lib');
  await fsp.mkdir(lib, { recursive: true });
  await fsp.writeFile(path.join(lib, 'runtime-bundle.mjs'), `export const readEmbeddedWindowsUi = () => ({ source: 'embedded', buffer: Buffer.alloc(500000) });`);
  await fsp.writeFile(path.join(lib, 'translator.mjs'), 'export const loadDomTranslations = () => ({});');
  const titleUi = (modern) => `
    function Tq(a){var b=a?.annotations?.title?.trim();return a?.annotations?.coordinator?b||"Coordinator":b||a?.summary?.trim()||void 0}
    globalThis.__AGY_ZHCN_TRANSLATE_CHAPTER__ = title => title === 'Fixing UI bugs' ? '修复界面问题' : title;
    function mount(b,f){(0,${modern ? 'F' : 'E'}.useEffect)(()=>route({subscribeToRoute:m=>a.subscribe("onResolved",m),${modern ? 'subscribeToReach:l,' : ''}getCascadeIdParam:c,getBattleIdParam:d,dispatch:b.dispatch,deps:{updateConversationAnnotations:f,recordError:g,getStartingConversationIds:()=>ids(b.getState())${modern ? ',isConversationOffline:k' : ''}}}),[b,f])}
    globalThis.__AGY_ZHCN_BIND_TITLE_WATCHER__ = function(store, update) {
      store.subscribe(() => show(globalThis.__AGY_ZHCN_TRANSLATE_CHAPTER__(store.getState().summary)));
    };
  `;
  const setUi = source => fsp.writeFile(path.join(lib, 'localize-progress.mjs'),
    `export const createLocalizedBundleWithProgress = () => ({ buffer: Buffer.from(${JSON.stringify(source)}) });`);
  const vendorPatch = `
    electron_1.protocol.handle('agy-zhcn', async (request) => {
        const getAutoDictPath = () => {
            if (process.platform === 'win32') return path.join("D:/agents/hosts/antigravity/addons/state/language", 'auto-learned-translations.json');
        };
        const bundlePath = path.join(path.dirname(getAutoDictPath()), 'agy_zhcn_ui_main.js');
        return fsPromises.readFile(bundlePath);
    });
    const defaults = { onlineTranslate: false, titleWriteBack: false };
${oldScheme}
`;
  const setPatch = patch => fsp.writeFile(path.join(lib, 'patcher-d-hosted.mjs'),
    `export const patchCustomSchemeSource = source => source + ${JSON.stringify(patch)};`);
  await setPatch(vendorPatch);
  const cli = (...args) => runCli([...args, ...lang.commonArgs], langCli);
  for (const [version, origin] of [['2.40.0', httpOrigin], ['2.39.0', httpsOrigin]]) {
    await setUi(titleUi(version === '2.40.0'));
    await fsp.writeFile(lang.asarPath, languageAsar('"use strict";', origin, version));
    const built = cli('reconcile', '--apply');
    assert.equal(built.layers.language.status, 'applied', built.layers.language.reason);
    assert.deepEqual(built.layers.language.titleHooks, { selector: true, watcher: true });
    const generated = unpackAsarMember(await fsp.readFile(lang.asarPath), 'dist/customScheme.js').toString('utf8');
    verifyLanguageRedirect(generated);
    assert.equal(cli('status').status, 'up-to-date');
    const uiPath = path.join(lang.stateRoot, `language-${version}`, 'agy_zhcn_ui_main.js');
    const localized = await fsp.readFile(uiPath);
    const displayed = [];
    const effects = { useEffect: run => run() };
    let route;
    const ui = vm.createContext({
      F: effects, E: effects, c: null, d: null, g: null, k: null, l: null,
      route: config => { route = config; }, show: text => displayed.push(text),
    });
    vm.runInContext(localized.toString('utf8'), ui);
    const summary = Object.freeze({ summary: 'Fixing UI bugs' });
    assert.equal(ui.Tq(summary), '修复界面问题');
    assert.equal(ui.Tq({ annotations: { title: ' Fixing UI bugs ' }, summary: 'ignored' }), '修复界面问题');
    assert.equal(ui.Tq({ annotations: { title: '已有标题' }, summary: 'Fixing UI bugs' }), '已有标题');
    assert.equal(ui.Tq({ annotations: { coordinator: {} }, summary: 'Fixing UI bugs' }), 'Coordinator');
    assert.equal(ui.Tq({ summary: '   ' }), undefined);
    assert.equal(ui.Tq({ summary: 'Unlisted title' }), 'Unlisted title');
    assert.equal(summary.summary, 'Fixing UI bugs');
    const listeners = [];
    const store = { subscribe: fn => listeners.push(fn), getState: () => summary, dispatch: assert.fail };
    ui.mount(store, assert.fail);
    assert.equal(route.dispatch, store.dispatch);
    assert.equal(route.deps.updateConversationAnnotations, assert.fail);
    for (const notify of listeners) notify();
    assert.deepEqual(displayed, ['修复界面问题'], 'New conversation title should refresh once');
    await fsp.writeFile(uiPath, Buffer.alloc(localized.length));
    const damaged = cli('status');
    assert.equal(damaged.langUiExists, true);
    assert.equal(damaged.status, 'language-degraded', 'A damaged localized bundle must not count as installed');
    assert.match(damaged.languageIssue, /SHA-256/);
    await fsp.writeFile(uiPath, localized);
    assert.equal(cli('status').status, 'up-to-date');
  }
  // An unknown selector must not break the rest of the localized UI or bind blindly.
  const drift = titleUi(true).replace('?.coordinator?', '?.differentFlag?');
  await setUi(drift);
  await fsp.writeFile(lang.asarPath, languageAsar('"use strict";', httpOrigin, '2.41.0'));
  const drifted = cli('reconcile', '--apply');
  assert.equal(drifted.layers.language.status, 'applied');
  assert.deepEqual(drifted.layers.language.titleHooks, { selector: false, watcher: false });
  assert.equal(await fsp.readFile(path.join(lang.stateRoot, 'language-2.41.0/agy_zhcn_ui_main.js'), 'utf8'), drift);
  const oldAsar = languageAsar(oldScheme, httpOrigin);
  await fsp.writeFile(lang.asarPath, oldAsar);
  assert.equal(cli('reconcile', '--apply').status, 'refused-already-patched');
  cli('adopt');
  const stale = cli('status');
  assert.deepEqual(stale.markers, ['desktop-zhcn']);
  assert.equal(stale.langUiExists, true);
  assert.equal(stale.status, 'language-degraded', 'HTTP window cannot load an HTTPS-only Chinese bundle');
  assert.equal(cli('reconcile', '--apply').status, 'language-degraded');
  assert.equal(sha256File(lang.asarPath), sha256(oldAsar));
  for (const [scheme, origin, status] of [
    [oldScheme, httpsOrigin, 'up-to-date'],
    [oldScheme, `${httpsOrigin}\n${httpOrigin}`, 'language-degraded'],
    [oldScheme.replace('redirectURL:', 'wrongKey:'), httpsOrigin, 'language-degraded'],
    [`${oldScheme}\n${oldScheme}`, httpsOrigin, 'language-degraded'],
  ]) {
    await fsp.writeFile(lang.asarPath, languageAsar(scheme, origin, '2.39.0'));
    cli('adopt');
    assert.equal(cli('status').status, status);
  }
  console.log('FIXTURE PASS: HTTP and HTTPS desktop-zhcn registration, callback, exclusions and stale loader status');

  // 2.41+ native i18n ZIP extraction fallback, ?v= query-string redirect detection, and native zh-CN bootstrap
  const v241 = await setupFixture(tmpRoot, 'language-241-i18n', false);
  const v241Cli = path.join(v241.base, 'reconcile-addons.mjs');
  await fsp.copyFile(RECONCILER, v241Cli);
  const v241Lib = path.join(v241.base, 'desktop-zhcn-v3.0.8/antigravity汉化包/语言包/核心程序/src/lib');
  await fsp.mkdir(v241Lib, { recursive: true });
  // Simulate desktop-zhcn 3.0.8 returning null because 2.41.1 moved "Automations" into i18n/*.json
  await fsp.writeFile(path.join(v241Lib, 'runtime-bundle.mjs'), 'export const readEmbeddedWindowsUi = () => null;');
  await fsp.writeFile(path.join(v241Lib, 'translator.mjs'), 'export const loadDomTranslations = () => ({});');
  await fsp.writeFile(path.join(v241Lib, 'localize-progress.mjs'),
    'export const createLocalizedBundleWithProgress = (buf) => ({ buffer: Buffer.from(buf.toString("utf8") + "\\n/*overlay*/") });');
  await fsp.writeFile(path.join(v241Lib, 'patcher-d-hosted.mjs'),
    `export const patchCustomSchemeSource = source => source + ${JSON.stringify(vendorPatch)};`);
  const i18nMainBody = [
    'const labels = ["New Conversation", "Plugins", "Settings", "enable-i18n"];',
    'const msg = () => chrome.i18n.getMessage("2096247590136943930");',
    'function boot(T, Y, dRe, MQe) { var X=dRe({enabled:MQe(T,()=>Y.then(vb=>vb.storageService)),appConfigLocale:window.__APP_CONFIG__?.locale||void 0}); return X; }',
    titleUi(true),
    `/*${'x'.repeat(500_000)}*/`,
  ].join('\n');
  // Official 2.41.1 i18n/zh-CN.json encodes CJK with ASCII \uXXXX escapes
  const zhCatalog = '{"2096247590136943930":{"message":"\\u8bbe\\u7f6e"},"2164994203841288531":{"message":"\\u81ea\\u52a8\\u5316"}}';
  const versionedIndex = '<!doctype html><html><body><script src="/main.js?v=2247c7df"></script></body></html>';
  await fsp.writeFile(v241.lsPath, buildSyntheticZip({
    'index.html': versionedIndex,
    'i18n/zh-CN.json': zhCatalog,
    'main.js': i18nMainBody,
  }));
  await fsp.writeFile(v241.asarPath, languageAsar('"use strict";', httpOrigin, '2.41.1'));
  const v241Built = runCli(['reconcile', '--apply', ...v241.commonArgs], v241Cli);
  assert.equal(v241Built.layers.language.status, 'applied', v241Built.layers.language.reason);
  assert.equal(v241Built.layers.language.hasZhCnCatalog, true);
  assert.equal(v241Built.layers.language.nativeI18n, true);
  assert.deepEqual(v241Built.layers.language.titleHooks, { selector: true, watcher: true });
  verifyLanguageRedirect(unpackAsarMember(await fsp.readFile(v241.asarPath), 'dist/customScheme.js').toString('utf8'));
  const v241Status = runCli(['status', ...v241.commonArgs], v241Cli);
  assert.equal(v241Status.status, 'up-to-date');
  assert.deepEqual(v241Status.skippedLayers, v241Built.skippedLayers);
  assert.ok(!v241Status.skippedLayers.some((entry) => entry.layer === 'language' || entry.layer === 'wsl'));
  const v241Ui = await fsp.readFile(path.join(v241.stateRoot, 'language-2.41.1/agy_zhcn_ui_main.js'), 'utf8');
  verifyNativeI18nInBundle(v241Ui, true);
  // Move the complete state, not the archive. The bundle hash still matches at its new location.
  const movedRoot = path.join(v241.base, 'moved state');
  const movedCli = (...args) => runCli([...args, ...v241.commonArgs, '--state-root', movedRoot], v241Cli);
  const serve = async () => {
    const scheme = unpackAsarMember(await fsp.readFile(v241.asarPath), 'dist/customScheme.js').toString('utf8');
    let handler;
    let redirect;
    const protocol = { handle(name, cb) { assert.equal(name, 'agy-zhcn'); handler = cb; } };
    const webRequest = { onBeforeRequest(filter, cb) { redirect = cb; } };
    vm.runInNewContext(scheme, { URL, path, process: { platform: 'win32' }, fsPromises: { readFile: fsp.readFile },
      electron_1: { protocol, session: { defaultSession: { webRequest } } } });
    let url;
    redirect({ url: 'http://127.0.0.1:45001/main.js?v=2247c7df' }, result => { url = result.redirectURL; });
    assert.equal(url, 'agy-zhcn://bundle/main.js');
    return handler({ url });
  };
  const originalAsar = await fsp.readFile(v241.asarPath);
  assert.equal((await serve()).toString(), v241Ui);
  await fsp.rename(v241.stateRoot, movedRoot);
  await assert.rejects(serve(), { code: 'ENOENT' });
  const misplaced = movedCli('status');
  assert.equal(misplaced.langUiExists, true);
  assert.equal(misplaced.status, 'language-degraded', 'A matching bundle at the new root cannot fix a stale packed path');
  assert.match(misplaced.languageIssue, /state directory/i);
  const movedMeta = path.join(movedRoot, 'active-build.json');
  const originalMeta = await fsp.readFile(movedMeta);
  const relabeled = JSON.parse(originalMeta);
  relabeled.layers.language.stateDir = path.join(movedRoot, 'language-2.41.1').replaceAll('\\', '/');
  await fsp.writeFile(movedMeta, JSON.stringify(relabeled));
  assert.equal(movedCli('status').status, 'language-degraded', 'Relabeling the receipt cannot fix the actual loader');
  await fsp.writeFile(movedMeta, originalMeta);
  const movedPending = path.join(movedRoot, 'pending-apply.json');
  const movedAsar = path.join(movedRoot, 'pending-app.asar');
  await fsp.writeFile(movedAsar, originalAsar);
  await fsp.writeFile(movedPending, JSON.stringify({ ...JSON.parse(originalMeta), replaceTargetSha256: sha256(originalAsar) }));
  assert.equal(movedCli('status').status, 'language-degraded', 'Pending promotion must also reject the stale path');
  const backup = path.join(v241.backupDir, 'app.asar.2.41.1.original');
  const goodBackup = await fsp.readFile(backup);
  await fsp.writeFile(backup, languageAsar('/* unrelated */', httpOrigin, '2.41.1'));
  assert.equal(movedCli('reconcile', '--apply').status, 'refused-language-repair');
  assert.equal(sha256File(v241.asarPath), sha256(originalAsar));
  assert.deepEqual(await fsp.readFile(movedMeta), originalMeta);
  await fsp.writeFile(backup, goodBackup);
  const originalLs = await fsp.readFile(v241.lsPath);
  const mutatedUiLs = buildSyntheticZip({
    'index.html': versionedIndex,
    'i18n/zh-CN.json': zhCatalog,
    'main.js': i18nMainBody.replace('xxx', 'yyy'),
  }, 'MZ\x90\x00patched-prompt-slot');
  await fsp.writeFile(v241.lsPath, mutatedUiLs);
  assert.equal(movedCli('reconcile', '--apply').status, 'refused-language-repair');
  assert.equal(sha256File(v241.asarPath), sha256(originalAsar));
  assert.deepEqual(await fsp.readFile(movedMeta), originalMeta);
  await fsp.writeFile(v241.lsPath, originalLs);
  const movedLanguage = path.join(movedRoot, 'language-2.41.1');
  const sentinel = path.join(v241.base, 'redirected language');
  await fsp.rename(movedLanguage, sentinel);
  await fsp.symlink(sentinel, movedLanguage, 'junction');
  try {
    assert.equal(movedCli('reconcile', '--apply').status, 'refused-language-repair', 'Do not repair through a junction');
    assert.equal(sha256File(v241.asarPath), sha256(originalAsar));
    assert.deepEqual(await fsp.readFile(movedMeta), originalMeta);
  } finally {
    await fsp.unlink(movedLanguage);
    await fsp.rename(sentinel, movedLanguage);
  }
  await fsp.appendFile(v241.lsPath, 'changed outside UI');
  assert.equal(movedCli('status').status, 'language-server-changed');
  assert.match(movedCli('status').languageIssue, /state directory/i);
  assert.equal(movedCli('reconcile', '--apply').status, 'applied', 'Cold repair must not merely sync the LS hash');
  assert.equal((await serve()).toString(), v241Ui);
  assert.equal(movedCli('reconcile', '--apply').status, 'up-to-date');
  assert.ok(!fs.existsSync(movedPending) && !fs.existsSync(movedAsar));
  await fsp.writeFile(v241.asarPath, originalAsar);
  await fsp.writeFile(movedMeta, originalMeta);
  await fsp.writeFile(v241.lsPath, originalLs);
  assert.equal(movedCli('reconcile', '--from-backup', '--stage-only').status, 'staged-pending');
  assert.equal(movedCli('status').status, 'pending-ready');
  assert.equal(sha256File(v241.asarPath), sha256(originalAsar));
  assert.equal(movedCli('reconcile', '--apply').status, 'applied-from-pending');
  assert.equal((await serve()).toString(), v241Ui);
  await fsp.writeFile(v241.asarPath, originalAsar);
  await fsp.writeFile(movedMeta, originalMeta);
  await fsp.rename(movedRoot, v241.stateRoot);
  assert.equal(sha256File(v241.asarPath), sha256(originalAsar));
  assert.equal(runCli(['status', ...v241.commonArgs], v241Cli).status, 'up-to-date');
  assert.throws(() => verifyNativeI18nInBundle(v241Ui.replace('"zh-CN"', 'void 0'), true), /native zh-CN i18n/);
  verifyNativeI18nInBundle('/* legacy bundle without native i18n */', false);
  const i18nCalls = [];
  const i18nCtx = vm.createContext({
    window: { __APP_CONFIG__: {} },
    chrome: { i18n: { getMessage: () => '设置' } },
  });
  vm.runInContext(v241Ui, i18nCtx);
  i18nCtx.boot(null, null, (cfg) => { i18nCalls.push(cfg); return cfg; }, () => { throw new Error('MQe should not run'); });
  assert.deepEqual({ ...i18nCalls[0] }, { enabled: true, appConfigLocale: 'zh-CN' });
  i18nCtx.window.__APP_CONFIG__.locale = 'zh-TW';
  i18nCtx.boot(null, null, (cfg) => { i18nCalls.push(cfg); return cfg; }, () => { throw new Error('MQe should not run'); });
  assert.deepEqual({ ...i18nCalls[1] }, { enabled: true, appConfigLocale: 'zh-TW' });

  // Fixed-length binary patch outside embedded UI ZIP (e.g. meter-enhance title prompt) syncs languageServerSha256 without rewriting app.asar
  const asarShaBeforeLsSync = sha256File(v241.asarPath);
  const patchedPromptLs = buildSyntheticZip({
    'index.html': versionedIndex,
    'i18n/zh-CN.json': zhCatalog,
    'main.js': i18nMainBody,
  }, 'MZ\x90\x00patched-prompt-slot');
  await fsp.writeFile(v241.lsPath, patchedPromptLs);
  const lsChangedStatus = runCli(['status', ...v241.commonArgs], v241Cli);
  assert.equal(lsChangedStatus.status, 'language-server-changed');
  assert.equal(lsChangedStatus.languageIssue ?? null, null, 'Healthy active build must not report a languageIssue on language-server-changed');
  assert.equal(runCli(['reconcile', '--dry-run', ...v241.commonArgs], v241Cli).status, 'language-server-changed');
  const syncedLs = runCli(['reconcile', '--apply', ...v241.commonArgs], v241Cli);
  assert.equal(syncedLs.status, 'language-server-synced');
  assert.equal(syncedLs.languageServerSha256, sha256(patchedPromptLs));
  assert.equal(sha256File(v241.asarPath), asarShaBeforeLsSync, 'language-server-synced must not rewrite app.asar');
  assert.equal(runCli(['status', ...v241.commonArgs], v241Cli).status, 'up-to-date');

  // Negative control: mutating embedded main.js inside language_server.exe must fail closed and keep active-build.json unchanged
  const activeBeforeUiMutation = await fsp.readFile(path.join(v241.stateRoot, 'active-build.json'), 'utf8');
  await fsp.writeFile(v241.lsPath, mutatedUiLs);
  assert.equal(runCli(['status', ...v241.commonArgs], v241Cli).status, 'language-server-changed');
  const refusedUiDrift = runCli(['reconcile', '--apply', ...v241.commonArgs], v241Cli);
  assert.equal(refusedUiDrift.status, 'refused-language-server-ui-changed');
  assert.ok(refusedUiDrift.expectedEmbeddedUiSha256 && refusedUiDrift.actualEmbeddedUiSha256);
  assert.notEqual(refusedUiDrift.expectedEmbeddedUiSha256, refusedUiDrift.actualEmbeddedUiSha256);
  assert.equal(await fsp.readFile(path.join(v241.stateRoot, 'active-build.json'), 'utf8'), activeBeforeUiMutation);
  // Restore valid language_server.exe for subsequent legacy redirect check
  await fsp.writeFile(v241.lsPath, patchedPromptLs);

  // Legacy HTTP redirect without query wildcard must be flagged language-degraded against ?v= index.html
  const legacyHttpScheme = `    electron_1.session.defaultSession.webRequest.onBeforeRequest(
        { urls: ['https://127.0.0.1:*/main.js', 'http://127.0.0.1:*/main.js'] },
        (_details, callback) => {
            callback({ redirectURL: 'agy-zhcn://bundle/main.js' });
        }
    );`;
  await fsp.writeFile(v241.asarPath, languageAsar(legacyHttpScheme, httpOrigin, '2.41.1'));
  runCli(['adopt', ...v241.commonArgs], v241Cli);
  const v241Legacy = runCli(['status', ...v241.commonArgs], v241Cli);
  assert.equal(v241Legacy.status, 'language-degraded');
  assert.match(v241Legacy.languageIssue, /query string/);

  // Fail-closed: missing zh-CN catalog, duplicate main.js, or corrupt CRC must skip language layer
  const v241Bad = await setupFixture(tmpRoot, 'language-241-failclosed', false);
  const badLsNoCatalog = buildSyntheticZip({ 'index.html': versionedIndex, 'main.js': i18nMainBody });
  await fsp.writeFile(v241Bad.lsPath, badLsNoCatalog);
  await fsp.writeFile(v241Bad.asarPath, languageAsar('"use strict";', httpOrigin, '2.41.1'));
  const noCatRes = runCli(['reconcile', '--apply', ...v241Bad.commonArgs], v241Cli);
  assert.equal(noCatRes.layers.language.status, 'skipped');
  assert.match(noCatRes.layers.language.reason, /could not be extracted.*i18n\/zh-CN\.json missing/);
  const noCatStatus = runCli(['status', ...v241Bad.commonArgs], v241Cli);
  const noCatLangSkip = noCatStatus.skippedLayers.find((entry) => entry.layer === 'language');
  assert.ok(noCatLangSkip, 'Expected language skip entry in status.skippedLayers');
  assert.match(noCatLangSkip.reason, /i18n\/zh-CN\.json missing/);

  const corruptZip = Buffer.from(buildSyntheticZip({ 'index.html': versionedIndex, 'i18n/zh-CN.json': zhCatalog, 'main.js': i18nMainBody }));
  corruptZip[corruptZip.length - 1] ^= 0xff;
  await fsp.writeFile(v241Bad.lsPath, corruptZip);
  const corruptMeta = await inspectEmbeddedUiMetadata(v241Bad.lsPath, { extractMain: true });
  assert.equal(corruptMeta.buffer, null);
  assert.match(corruptMeta.reason, /CRC32|inflate/);

  const dupZip = Buffer.concat([
    buildSyntheticZip({ 'i18n/zh-CN.json': zhCatalog, 'main.js': i18nMainBody }),
    buildSyntheticZip({ 'main.js': i18nMainBody }, ''),
  ]);
  await fsp.writeFile(v241Bad.lsPath, dupZip);
  const dupMeta = await inspectEmbeddedUiMetadata(v241Bad.lsPath, { extractMain: true });
  assert.equal(dupMeta.buffer, null);
  assert.match(dupMeta.reason, /Ambiguous/);

  // Antigravity 2.42.0 inserts storageService:aa() between enabled and appConfigLocale
  const i18nMainBody242 = [
    'const labels = ["New Conversation", "Plugins", "Settings", "enable-i18n"];',
    'const msg = () => chrome.i18n.getMessage("1718811010499054215");',
    'function boot242(U, aa, x7e, b7e) { return x7e({enabled:b7e(U,aa),storageService:aa(),appConfigLocale:window.__APP_CONFIG__?.locale||void 0}); }',
  ].join('\n');
  const patched242Res = patchNativeI18n(Buffer.from(i18nMainBody242), { hasZhCnCatalog: true });
  assert.equal(patched242Res.nativeI18n, true);
  const patched242Str = patched242Res.uiBuffer.toString('utf8');
  verifyNativeI18nInBundle(patched242Str, true);
  assert.throws(() => verifyNativeI18nInBundle(patched242Str.replace('"zh-CN"', 'void 0'), true), /native zh-CN i18n/);
  const calls242 = [];
  const storageToken = { id: 'mock-storage' };
  const ctx242 = vm.createContext({
    window: { __APP_CONFIG__: {} },
    chrome: { i18n: { getMessage: () => '置顶此对话' } },
  });
  vm.runInContext(patched242Str, ctx242);
  ctx242.boot242(null, () => storageToken, (cfg) => { calls242.push(cfg); return cfg; }, () => { throw new Error('b7e should not run'); });
  assert.deepEqual({ ...calls242[0] }, { enabled: true, storageService: storageToken, appConfigLocale: 'zh-CN' });

  // Antigravity 2.43.0 passes enabled:fa (Promise variable), appends autoSwitchMode:"post_tos",
  // and wires a reactive experiment watcher that may invoke controller.setEnabled(false, storage).
  const i18nMainBody243 = [
    'const labels = ["New Conversation", "Plugins", "Settings", "enable-i18n"];',
    'const msg = () => chrome.i18n.getMessage("9040540959938526107");',
    'function boot243(U, aa, q7e, U6e) { let fa=U6e(U,aa,!1); let ua=q7e({enabled:fa,storageService:aa(),appConfigLocale:window.__APP_CONFIG__?.locale||void 0,autoSwitchMode:"post_tos"}); return ua; }',
  ].join('\n');
  const patched243Res = patchNativeI18n(Buffer.from(i18nMainBody243), { hasZhCnCatalog: true });
  assert.equal(patched243Res.nativeI18n, true);
  const patched243Str = patched243Res.uiBuffer.toString('utf8');
  verifyNativeI18nInBundle(patched243Str, true);
  assert.throws(() => verifyNativeI18nInBundle(patched243Str.replace('"zh-CN"', 'void 0'), true), /native zh-CN i18n/);
  assert.throws(() => verifyNativeI18nInBundle(patched243Str.replace('__i18n.setEnabled=', '__i18n.other='), true), /disable guard/);
  const calls243 = [];
  const setEnabledCalls243 = [];
  const ctx243 = vm.createContext({
    window: { __APP_CONFIG__: {} },
    chrome: { i18n: { getMessage: () => '归档此对话' } },
  });
  vm.runInContext(patched243Str, ctx243);
  const controller243 = ctx243.boot243(
    null,
    () => storageToken,
    (cfg) => {
      calls243.push(cfg);
      return {
        get locale() { return cfg.appConfigLocale; },
        setEnabled(enabled, storage) {
          setEnabledCalls243.push({ enabled, storage });
          return Promise.resolve(enabled);
        },
      };
    },
    () => Promise.resolve(false),
  );
  assert.deepEqual({ ...calls243[0] }, {
    enabled: true,
    storageService: storageToken,
    appConfigLocale: 'zh-CN',
    autoSwitchMode: 'post_tos',
  });
  assert.equal(controller243.locale, 'zh-CN');
  assert.equal(await controller243.setEnabled(false, storageToken), false);
  assert.equal(setEnabledCalls243.length, 0, 'Reactive setEnabled(false) must not disable forced native zh-CN i18n');
  assert.equal(await controller243.setEnabled(true, storageToken), true);
  assert.deepEqual(setEnabledCalls243, [{ enabled: true, storage: storageToken }]);

  // patchNativeI18n degrades cleanly when call shape drifts or catalog is absent
  assert.equal(patchNativeI18n(Buffer.from(i18nMainBody), { hasZhCnCatalog: false }).nativeI18n, false);
  assert.equal(patchNativeI18n(Buffer.from(i18nMainBody.replace('appConfigLocale:', 'otherLocale:')), { hasZhCnCatalog: true }).nativeI18n, false);

  // End-to-end drift detection: when official i18n/zh-CN.json exists but patchNativeI18n fails to match,
  // desktop-zhcn remains applied yet status surfaces language-degraded instead of silently reporting up-to-date.
  const v243Drift = await setupFixture(tmpRoot, 'language-243-native-i18n-drift', false);
  await fsp.writeFile(v243Drift.lsPath, buildSyntheticZip({
    'index.html': versionedIndex,
    'i18n/zh-CN.json': zhCatalog,
    'main.js': i18nMainBody.replace('appConfigLocale:', 'otherLocale:'),
  }));
  await fsp.writeFile(v243Drift.asarPath, languageAsar('"use strict";', httpOrigin, '2.43.0'));
  const v243Built = runCli(['reconcile', '--apply', ...v243Drift.commonArgs], v241Cli);
  assert.equal(v243Built.layers.language.status, 'applied', v243Built.layers.language.reason);
  assert.equal(v243Built.layers.language.hasZhCnCatalog, true);
  assert.equal(v243Built.layers.language.nativeI18n, false);
  const v243Status = runCli(['status', ...v243Drift.commonArgs], v241Cli);
  assert.equal(v243Status.status, 'language-degraded', 'Drifted native i18n signature with zh-CN catalog must not report up-to-date');
  assert.match(v243Status.languageIssue, /native i18n bootstrap anchor/i);

  // Subsequent equal-length language_server.exe patch must not hide an existing languageIssue behind language-server-changed.
  await fsp.writeFile(v243Drift.lsPath, buildSyntheticZip({
    'index.html': versionedIndex,
    'i18n/zh-CN.json': zhCatalog,
    'main.js': i18nMainBody.replace('appConfigLocale:', 'otherLocale:'),
  }, 'MZ\x90\x00patched-prompt-slot'));
  const v243LsChanged = runCli(['status', ...v243Drift.commonArgs], v241Cli);
  assert.equal(v243LsChanged.status, 'language-server-changed');
  assert.match(v243LsChanged.languageIssue || '', /native i18n bootstrap anchor/i);
  const v243DryRun = runCli(['reconcile', '--dry-run', ...v243Drift.commonArgs], v241Cli);
  assert.equal(v243DryRun.status, 'language-server-changed');
  assert.match(v243DryRun.languageIssue || '', /native i18n bootstrap anchor/i);

  assert.equal(languageLoaderIssue(legacyHttpScheme, httpOrigin, true, { requiresQuery: false }), null);
  assert.match(languageLoaderIssue(legacyHttpScheme, httpOrigin, true, { requiresQuery: true }), /query string/);
  console.log('FIXTURE PASS: 2.41+ embedded i18n extraction, ?v= query redirect, native zh-CN bootstrap and fail-closed gates');

  const partial = await setupFixture(tmpRoot, 'skipped-language', false);
  await fsp.writeFile(partial.lsPath, 'synthetic language server');
  for (const [origin, patch, reason] of [
    ["exports.WINDOW_ORIGIN = 'http://localhost';", vendorPatch, /WINDOW_ORIGIN/],
    [httpOrigin, vendorPatch.replace('redirectURL:', 'wrongKey:'), /onBeforeRequest/],
  ]) {
    await setPatch(patch);
    await fsp.writeFile(partial.asarPath, languageAsar('"use strict";', origin));
    const skipped = runCli(['reconcile', '--apply', ...partial.commonArgs], langCli);
    assert.deepEqual(skipped.appliedLayers, ['wsl']);
    assert.equal(skipped.layers.language.status, 'skipped');
    assert.match(skipped.layers.language.reason, reason);
    const activePath = path.join(partial.stateRoot, 'active-build.json');
    const activeHash = sha256File(activePath);
    const degraded = runCli(['status', ...partial.commonArgs], langCli);
    assert.equal(degraded.status, 'language-degraded', 'Skipping the language layer must not report a healthy build');
    assert.match(degraded.languageIssue, reason);
    assert.equal(runCli(['reconcile', '--apply', ...partial.commonArgs], langCli).status, 'language-degraded');
    assert.equal(sha256File(partial.asarPath), skipped.combinedSha256);
    assert.equal(sha256File(activePath), activeHash);
  }
  console.log('FIXTURE PASS: skipped language is reported without overwriting a working WSL layer');
}

async function installOfficialPayload({ asarPath, lsPath }) {
  await fsp.copyFile(OFFICIAL_ASAR, asarPath);
  await fsp.copyFile(OFFICIAL_LS, lsPath);
}

function runUpgradeLauncher(root, reconciler) {
  return spawnSync('pwsh.exe', ['-NoProfile', '-NonInteractive', '-File', LAUNCHER_TEST,
    '-UpgradeFixtureRoot', root, '-ReconcilerPath', reconciler, '-NodeExe', process.execPath],
  { encoding: 'utf8', timeout: 120000 });
}

async function verifyReparseRefusal(tmpRoot, fixture) {
  const outside = await fsp.mkdtemp(path.join(tmpRoot, 'junction-sentinel-'));
  const sentinel = path.join(outside, 'sentinel.txt');
  const redirect = path.join(fixture.stateRoot, 'redirect');
  await fsp.writeFile(sentinel, 'outside fixture state');
  await fsp.symlink(outside, redirect, 'junction');
  try {
    const outer = runUpgradeLauncher(fixture.base, RECONCILER);
    assert.notEqual(outer.status, 0);
    assert.match(outer.stderr, /Launcher fixture contains a reparse point/);
    const inner = spawnSync(path.join(fixture.base, 'TestLauncher.exe'), ['--reconcile-fixture'], {
      encoding: 'utf8', timeout: 10000,
    });
    assert.notEqual(inner.status, 0);
    assert.match(inner.stderr, /Launcher fixture contains a reparse point/);
    assert.deepEqual(await fsp.readdir(outside), ['sentinel.txt']);
    assert.equal(await fsp.readFile(sentinel, 'utf8'), 'outside fixture state');
  } finally {
    await fsp.unlink(redirect);
  }
}

async function verifyLockedUpdate(fixture, reconciler, version, officialSha, lsSha, layers, markers) {
  const activePath = path.join(fixture.stateRoot, 'active-build.json');
  const previousActiveSha = sha256File(activePath);
  const backupPath = path.join(fixture.backupDir, `app.asar.${version}.original`);
  const backupBefore = fs.existsSync(backupPath) ? fs.statSync(backupPath) : null;
  const before = runCli(['status', ...fixture.commonArgs], reconciler);
  assert.equal(before.status, 'needs-reconcile');
  assert.equal(before.version, version);
  assert.equal(before.currentAsarSha, officialSha);
  assert.equal(before.languageServerSha256, lsSha);
  assert.deepEqual(before.markers, []);

  const res = runUpgradeLauncher(fixture.base, reconciler);
  assert.equal(res.status, 0, `Locked update fixture failed (${res.error || res.status}): ${res.stderr}\n${res.stdout}`);
  const { staged, pendingStatus, retry, launcherWhileReopened, launcherWhileLocked, asarWhileLocked,
    pendingWhileLocked, activeWhileLocked, promotion, subsequentLaunch } = JSON.parse(res.stdout);
  assert.equal(staged.status, 'staged-pending-locked');
  assert.equal(pendingStatus.status, 'pending-ready');
  assert.equal(pendingStatus.currentAsarSha, officialSha);
  assert.deepEqual(pendingStatus.markers, []);
  assert.equal(staged.version, version);
  assert.equal(staged.officialSha256, officialSha);
  assert.equal(staged.replaceTargetSha256, officialSha);
  assert.equal(staged.languageServerSha256, lsSha);
  assert.deepEqual([...staged.appliedLayers].sort(), layers);
  assert.equal(retry.status, 'pending-still-locked');
  assert.equal(retry.combinedSha256, staged.combinedSha256);
  assert.equal(launcherWhileReopened, 'SkippedDesktopRunning');
  assert.equal(launcherWhileLocked, 'FailedOpen');
  assert.equal(asarWhileLocked, officialSha);
  assert.equal(pendingWhileLocked, staged.combinedSha256);
  assert.equal(activeWhileLocked, previousActiveSha);

  assert.equal(promotion, 'AppliedPending');
  assert.equal(subsequentLaunch, 'FastPathUpToDate');
  for (const name of ['pending-app.asar', 'pending-apply.json']) {
    assert.ok(!fs.existsSync(path.join(fixture.stateRoot, name)), `Launcher left ${name} behind`);
  }
  const active = JSON.parse(await fsp.readFile(activePath, 'utf8'));
  assert.equal(active.version, version);
  assert.equal(active.officialSha256, officialSha);
  assert.equal(active.languageServerSha256, lsSha);
  assert.equal(active.combinedSha256, staged.combinedSha256);
  assert.deepEqual([...active.appliedLayers].sort(), layers);
  const after = runCli(['status', ...fixture.commonArgs], reconciler);
  assert.equal(after.status, 'up-to-date');
  assert.equal(after.currentAsarSha, active.combinedSha256);
  assert.deepEqual([...after.markers].sort(), markers);
  assert.equal(sha256File(fixture.lsPath), lsSha);
  assert.equal(sha256File(backupPath), officialSha);
  if (backupBefore) {
    const backupAfter = fs.statSync(backupPath);
    assert.equal(backupAfter.ino, backupBefore.ino, 'Same-version backup was replaced');
    assert.equal(backupAfter.mtimeMs, backupBefore.mtimeMs, 'Same-version backup was rewritten');
  }
}

async function prepareE2eReconciler(root) {
  // The same source file runs beside the real vendor assets. Its state and payloads stay in the fixture.
  const tools = path.join(root, 'tools');
  await fsp.mkdir(tools);
  const reconciler = path.join(tools, 'reconcile-addons.mjs');
  await fsp.copyFile(RECONCILER, reconciler);
  for (const dir of ['desktop-zhcn-v3.0.8', 'pulse-v1.3.2', 'context-viewer-v0.8.8']) {
    const source = path.join(VENDOR_ROOT, dir);
    assert.ok((await fsp.lstat(source)).isDirectory(), `Expected local vendor directory: ${source}`);
    await fsp.symlink(source, path.join(tools, dir), 'junction');
  }
  return reconciler;
}

// The translated UI lives outside app.asar. A title-only rebuild may refresh
// the meter timestamp, but must preserve all other archive contents.
function verifyTitleOnlyRebuild(before, after) {
  const manifest = 'dist/meter-manifest.json';
  if (before.equals(after)) return;
  const old = unpackAsarMember(before, manifest)?.toString('utf8');
  const next = unpackAsarMember(after, manifest)?.toString('utf8');
  assert.ok(old && next, `Missing ${manifest}`);
  const stamp = /("updatedAt"\s*:\s*")\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z"/g;
  assert.equal(old.match(stamp)?.length, 1, manifest);
  assert.equal(next.match(stamp)?.length, 1, manifest);
  assert.ok(old.replace(stamp, '') === next.replace(stamp, ''), `Unexpected ${manifest} change`);
  const expected = replaceMemberInAsar(before, manifest, () => next);
  if (expected.equals(after)) return;
  const leftUnpacked = unpackAsar(expected);
  const rightUnpacked = unpackAsar(after);
  const left = walkAsar(leftUnpacked.header);
  const right = walkAsar(rightUnpacked.header);
  const stripOffset = (entry) => {
    if (!entry) return null;
    const { offset: _offset, ...rest } = entry;
    return rest;
  };
  const memberEqual = (name) => {
    const l = left.get(name);
    const r = right.get(name);
    if (!l || !r) return false;
    if (JSON.stringify(stripOffset(l)) !== JSON.stringify(stripOffset(r))) return false;
    if (!l.unpacked && l.offset !== undefined && !r.unpacked && r.offset !== undefined) {
      const lBytes = leftUnpacked.body.subarray(Number(l.offset), Number(l.offset) + l.size);
      const rBytes = rightUnpacked.body.subarray(Number(r.offset), Number(r.offset) + r.size);
      return lBytes.equals(rBytes);
    }
    return true;
  };
  const changed = [...new Set([...left.keys(), ...right.keys()])].filter((name) => !memberEqual(name));
  assert.fail(`Unexpected ASAR change: ${changed.slice(0, 5).join(', ') || 'archive bytes'}`);
}

function verifyOfflineTitleRefresh(bundle) {
  const timers = [];
  const ui = vm.createContext({
    document: { readyState: 'loading', addEventListener() {} },
    setTimeout: fn => timers.push(fn),
  });
  const overlay = bundle.lastIndexOf(';(() => {');
  assert.ok(overlay > 0);
  vm.runInContext(bundle.slice(overlay), ui, { timeout: 2000 });
  // Run the generated selector and binding, using no application or private data.
  const host = bundle.slice(0, overlay);
  const selectors = [...host.matchAll(/function ([\w$]+)\([\w$]+\)\{var [\w$]+=[\w$]+\?\.annotations\?\.title\?\.trim\(\);return [\w$]+\?\.annotations\?\.coordinator\?[^\n]{1,120}function displayTitle\(title\) \{[\s\S]{1,600}?\?\.summary\?\.trim\(\)\|\|void 0\)\}/g)];
  assert.equal(selectors.length, 1, 'Expected one translated conversation selector');
  const select = vm.runInContext(`(${selectors[0][0]})`, ui, { timeout: 1000 });
  for (const [raw, expected] of [['Fixing UI bugs', '修复界面问题'], ['Updating settings', '更新设置'],
    ['Reviewing code', '审查代码'], ['已有标题', '已有标题'], ['Unlisted title', 'Unlisted title']]) {
    assert.equal(select({ summary: raw }), expected);
    assert.equal(select({ annotations: { title: raw }, summary: 'ignored' }), expected);
  }
  assert.equal(select({ annotations: { coordinator: {} } }), 'Coordinator');
  const bindings = [...host.matchAll(/dispatch:(\(globalThis\.__AGY_ZHCN_BIND_TITLE_WATCHER__\?\.\(([\w$]+),([\w$]+)\),\2\.dispatch\)),deps:\{updateConversationAnnotations:\3,/g)];
  assert.equal(bindings.length, 1, 'Expected one conversation watcher binding');
  const [, expression, storeName, updateName] = bindings[0];
  const bind = vm.runInContext(`(${storeName},${updateName})=>${expression}`, ui, { timeout: 1000 });
  const summaries = {};
  const listeners = [];
  const store = {
    getState: () => ({ trajectorySummaries: { summaries } }),
    subscribe: fn => listeners.push(fn), dispatch: assert.fail,
  };
  assert.equal(bind(store, assert.fail), store.dispatch);
  bind(store, assert.fail);
  assert.equal(listeners.length, 1);
  summaries.one = Object.freeze({ summary: 'Fixing UI bugs' });
  listeners[0]();
  timers.shift()(); // Store debounce
  assert.equal(ui.__AGY_ZHCN_TRANSLATE_VALUE__(summaries.one.summary), '修复界面问题');
  assert.equal(timers.length, 1, 'New title must refresh the document');
  timers.shift()();
  listeners[0]();
  timers.shift()();
  assert.equal(timers.length, 0, 'Unchanged title must not refresh the document');
}

function verifyNativeI18nInBundle(bundle, expectedEnabled) {
  if (!expectedEnabled) return;
  const prop = String.raw`,[\w$]+:(?:"[^"]*"|'[^']*'|[^,{}()]+(?:\([^()]*\))?)`;
  const calls = bundle.match(new RegExp(
    String.raw`\b[\w$]+\(\{enabled:!0(?:${prop})*,appConfigLocale:window\.__APP_CONFIG__\?\.locale\|\|"zh-CN"(?:${prop})*\}\)`,
    'g',
  ));
  assert.equal(calls?.length, 1, 'Expected exactly one synchronous native zh-CN i18n bootstrap call');
  assert.ok(
    bundle.includes('__i18n.setEnabled=(__en,__st)=>__en?__orig.call(__i18n,__en,__st):Promise.resolve(!1)'),
    'Expected native i18n reactive disable guard in bundle',
  );
}

function checkInstalledTitles() {
  const status = runCli(['status'], path.join(VENDOR_ROOT, 'reconcile-addons.mjs'));
  const pending = status.status === 'pending-ready';
  assert.ok(
    pending || status.status === 'up-to-date',
    status.languageIssue ? `${status.status}: ${status.languageIssue}` : status.status,
  );
  const state = path.join(VENDOR_ROOT, 'state');
  const record = JSON.parse(fs.readFileSync(path.join(state, pending ? 'pending-apply.json' : 'active-build.json'), 'utf8'));
  assert.equal(record.version, status.version);
  assert.match(record.version, /^\d+\.\d+\.\d+$/);
  const dir = path.join(state, `language-${record.version}`);
  const bundle = fs.readFileSync(path.join(dir, 'agy_zhcn_ui_main.js'));
  assert.equal(sha256(bundle), record.layers.language.uiSha256);
  const settings = JSON.parse(fs.readFileSync(path.join(dir, 'settings.json'), 'utf8'));
  assert.equal(settings.onlineTranslate, false);
  assert.equal(settings.titleWriteBack, false);
  const bundleText = bundle.toString('utf8');
  verifyOfflineTitleRefresh(bundleText);
  const hasZhCnCatalog = Boolean(record.layers?.language?.hasZhCnCatalog);
  const nativeI18n = Boolean(record.layers?.language?.nativeI18n);
  if (hasZhCnCatalog) {
    assert.equal(nativeI18n, true, 'Official i18n/zh-CN.json catalog is present; nativeI18n must be enabled');
  }
  verifyNativeI18nInBundle(bundleText, nativeI18n);
  if (pending) {
    const current = fs.readFileSync('D:/Apps/Google.Antigravity/resources/app.asar');
    const candidate = fs.readFileSync(path.join(state, 'pending-app.asar'));
    assert.equal(sha256(current), record.replaceTargetSha256);
    assert.equal(sha256(candidate), record.combinedSha256);
    verifyTitleOnlyRebuild(current, candidate);
  }
  console.log(JSON.stringify({ version: status.version, status: status.status, offlineTitles: 'passed', nativeI18n, comparedArchives: pending }));
}

async function runE2eTests() {
  assert.equal(process.platform, 'win32', 'The offline update rehearsal uses a Windows file share lock');
  const baseline = JSON.parse(await fsp.readFile(path.join(OFFICIAL_DIR, 'official-baseline.json'), 'utf8'));
  assert.equal(baseline.status, 'verified');
  assert.equal(baseline.installerVersion, '2.34.0');
  assert.equal(baseline.signedBy, 'Google LLC');
  const manifest = new Map(baseline.members.map(({ relative, sha256: sha }) => [relative, sha]));
  assert.equal(manifest.get('resources/app.asar'), EXPECTED_OFFICIAL_SHA);
  assert.equal(manifest.get('resources/bin/language_server.exe'), EXPECTED_LS_SHA);
  assert.equal(sha256File(OFFICIAL_ASAR), EXPECTED_OFFICIAL_SHA, 'Official 2.34.0 ASAR fixture hash mismatch');
  assert.equal(sha256File(OFFICIAL_LS), EXPECTED_LS_SHA, 'Official 2.34.0 language server fixture hash mismatch');

  const tmpRoot = await createTestRoot('e2e');
  try {
    const reconciler = await prepareE2eReconciler(tmpRoot);
    const cli = (args) => runCli(args, reconciler);
    // Test 1: Full 4-layer reconcile on official 2.34.0
    const f1 = await setupFixture(tmpRoot, 'case1-full');
    const st0 = cli(['status', ...f1.commonArgs]);
    assert.equal(st0.status, 'needs-reconcile');
    assert.equal(st0.version, '2.34.0');

    const r1 = cli(['reconcile', '--apply', ...f1.commonArgs]);
    assert.equal(r1.status, 'applied');
    assert.deepEqual([...r1.appliedLayers].sort(), ALL_LAYERS);
    assert.equal(r1.skippedLayers.length, 0);
    assert.equal(r1.unchangedPackedMembers, 784, 'Expected exact unchanged packed members count for 2.34.0');

    const backupFile = path.join(f1.backupDir, 'app.asar.2.34.0.original');
    assert.equal(sha256File(backupFile), EXPECTED_OFFICIAL_SHA, 'Immutable backup SHA mismatch');

    const patchedAsarPath = path.join(f1.appDir, 'resources/app.asar');
    assert.equal(sha256File(patchedAsarPath), r1.combinedSha256);

    const langUi = path.join(f1.stateRoot, 'language-2.34.0/agy_zhcn_ui_main.js');
    assert.ok(fs.existsSync(langUi), 'Localized UI bundle missing');
    const langSettings = JSON.parse(fs.readFileSync(path.join(f1.stateRoot, 'language-2.34.0/settings.json'), 'utf8'));
    assert.equal(langSettings.onlineTranslate, false);
    assert.equal(langSettings.titleWriteBack, false);
    verifyOfflineTitleRefresh(await fsp.readFile(langUi, 'utf8'));

    const ctxModules = JSON.parse(fs.readFileSync(path.join(f1.stateRoot, 'context/modules.json'), 'utf8'));
    assert.equal(ctxModules.modules.meter.enabled, true);
    assert.equal(ctxModules.modules.chinese.enabled, false);
    assert.equal(ctxModules.modules.proxy.enabled, false);

    const customSchemeSrc = unpackAsarMember(fs.readFileSync(patchedAsarPath), 'dist/customScheme.js').toString('utf8');
    verifyLanguageRedirect(customSchemeSrc);
    assert.ok(customSchemeSrc.includes('post-quit-hook.json'), 'Hook path not redirected to D: stateRoot');
    assert.ok(customSchemeSrc.includes('__zhcnUpdaterRelaunchHandedOff'), 'will-quit duplicate guard missing');
    assert.ok(!customSchemeSrc.includes('agy_zhcn_autofollow_hook.json'), 'Old userData hook path still present');
    const updaterSrc = unpackAsarMember(fs.readFileSync(patchedAsarPath), 'dist/updater.js').toString('utf8');
    assert.ok(updaterSrc.includes('__zhcnUpdaterRelaunchHandedOff'), 'Updater relaunch hand-off missing');
    assert.ok(updaterSrc.includes('setAppUserModelId') && updaterSrc.includes('com.google.antigravity'), 'Updater canonical AUMID binding missing');
    assert.ok(updaterSrc.includes('setAppDetails'), 'Updater window relaunch details binding missing');
    assert.ok(!fs.existsSync(path.join(r1.stageDir, '.work')), '.work staging dir was not cleaned up');
    assert.ok(fs.existsSync(path.join(r1.stageDir, 'result.json')), 'Audit receipt missing');

    // Extract dist/* from the reconciled 2.34.0 ASAR and verify 2.34+ CSRF auth behavior end-to-end
    const extractedDist = path.join(tmpRoot, 'case1-extracted-dist');
    const reconciledBuf = await fsp.readFile(patchedAsarPath);
    const { header: recHeader, body: recBody } = unpackAsar(reconciledBuf);
    for (const [rel, entry] of walkAsar(recHeader)) {
      if (rel.startsWith('dist/') && !entry.unpacked && entry.offset !== undefined) {
        const dest = path.join(extractedDist, rel.slice('dist/'.length));
        await fsp.mkdir(path.dirname(dest), { recursive: true });
        await fsp.writeFile(dest, recBody.subarray(Number(entry.offset), Number(entry.offset) + entry.size));
      }
    }
    // The collector has a secondary status read that omits fixture options.
    const previousMeterTestMode = process.env.AG_METER_TEST_MODE;
    process.env.AG_METER_TEST_MODE = '1';
    try {
      await verifyPatchedContextDistBehavior(extractedDist, tmpRoot);
    } finally {
      if (previousMeterTestMode === undefined) delete process.env.AG_METER_TEST_MODE;
      else process.env.AG_METER_TEST_MODE = previousMeterTestMode;
    }
    console.log('E2E PASS 1: full 4-layer reconcile + 2.34+ CSRF auth gate on official 2.34.0');

    // Test 2: Idempotency fast-path
    const mtimeBefore = fs.statSync(patchedAsarPath).mtimeMs;
    const st1 = cli(['status', ...f1.commonArgs]);
    assert.equal(st1.status, 'up-to-date');
    assert.deepEqual(st1.skippedLayers, []);
    assert.deepEqual([...st1.markers].sort(), ALL_MARKERS);
    const r2 = cli(['reconcile', '--apply', ...f1.commonArgs]);
    assert.equal(r2.status, 'up-to-date');
    assert.equal(fs.statSync(patchedAsarPath).mtimeMs, mtimeBefore, 'Up-to-date fast-path mutated app.asar');
    console.log('E2E PASS 2: idempotency fast-path');

    // Test 3: Double-patch refusal when active-build.json is missing
    await fsp.rm(path.join(f1.stateRoot, 'active-build.json'));
    const r3 = cli(['reconcile', '--apply', ...f1.commonArgs]);
    assert.equal(r3.status, 'refused-already-patched');
    assert.equal(sha256File(patchedAsarPath), r1.combinedSha256, 'Refused run mutated app.asar');
    console.log('E2E PASS 3: double-patch refusal');

    // Test 4: Clean rebuild from immutable backup
    const r4 = cli(['reconcile', '--from-backup', '--apply', ...f1.commonArgs]);
    assert.equal(r4.status, 'applied');
    assert.equal(r4.officialSha256, EXPECTED_OFFICIAL_SHA);
    assert.equal(r4.replaceTargetSha256, r1.combinedSha256);
    assert.deepEqual([...r4.appliedLayers].sort(), ALL_LAYERS);
    assert.equal(cli(['status', ...f1.commonArgs]).status, 'up-to-date');
    console.log('E2E PASS 4: clean rebuild from immutable backup');

    // Test 5: Stage-only + instant pending promotion
    const f2 = await setupFixture(tmpRoot, 'case2-pending');
    const r5 = cli(['reconcile', '--stage-only', ...f2.commonArgs]);
    assert.equal(r5.status, 'staged-pending');
    assert.equal(sha256File(f2.asarPath), EXPECTED_OFFICIAL_SHA, 'stage-only touched live app.asar');
    assert.ok(fs.existsSync(path.join(f2.stateRoot, 'pending-app.asar')));
    assert.ok(fs.existsSync(path.join(f2.stateRoot, 'pending-apply.json')));
    assert.equal(cli(['status', ...f2.commonArgs]).status, 'pending-ready');

    const r5b = cli(['reconcile', '--apply', ...f2.commonArgs]);
    assert.equal(r5b.status, 'applied-from-pending');
    assert.equal(sha256File(f2.asarPath), r5.combinedSha256);
    assert.ok(!fs.existsSync(path.join(f2.stateRoot, 'pending-app.asar')));
    assert.ok(!fs.existsSync(path.join(f2.stateRoot, 'pending-apply.json')));
    assert.equal(cli(['status', ...f2.commonArgs]).status, 'up-to-date');
    console.log('E2E PASS 5: stage-only and instant pending promotion');

    // Test 6: Fail-closed per-layer degradation when an upstream anchor breaks
    const f3 = await setupFixture(tmpRoot, 'case3-degrade');
    const brokenAsarPath = path.join(f3.appDir, 'resources/app.asar');
    const mutatedBuf = replaceMemberInAsar(fs.readFileSync(brokenAsarPath), 'dist/utils.js', (src) => {
      const needle = '    void loadHubWindowUrl(win, url, { skipBootstrapMint });';
      assert.ok(src.includes(needle), 'Fixture anchor missing');
      return src.replace(needle, '    void unknownUpstreamNavV99(win, url);');
    });
    await fsp.writeFile(brokenAsarPath, mutatedBuf);

    const r6 = cli(['reconcile', '--apply', ...f3.commonArgs]);
    assert.equal(r6.status, 'applied');
    assert.deepEqual([...r6.appliedLayers].sort(), ['language', 'pulse', 'updater', 'wsl']);
    assert.equal(r6.skippedLayers.length, 1);
    assert.equal(r6.skippedLayers[0].layer, 'contextViewer');
    console.log('E2E PASS 6: fail-closed per-layer degradation');

    // Reinstall the verified official bytes over the patched 2.34.0 fixture, then simulate the NSIS relaunch lock.
    await installOfficialPayload(f1);
    await verifyLockedUpdate(f1, reconciler, '2.34.0', EXPECTED_OFFICIAL_SHA, EXPECTED_LS_SHA, ALL_LAYERS, ALL_MARKERS);
    console.log('E2E PASS 7: signed 2.34.0 payload overwrite, lock, all four layers promoted, original backup preserved');

    console.log('ALL 7 E2E RECONCILER TESTS PASSED');
  } finally {
    await fsp.rm(tmpRoot, { recursive: true, force: true }).catch(() => {});
  }
}

async function main() {
  const args = new Set(process.argv.slice(2));
  if (args.has('--check-titles')) return checkInstalledTitles();
  const unitOnly = args.has('--unit');
  const e2eOnly = args.has('--e2e');
  if (!e2eOnly) await runUnitTests();
  if (!unitOnly) await runE2eTests();
}

main().catch((err) => {
  console.error(err.stack || err.message || String(err));
  process.exitCode = 1;
});
