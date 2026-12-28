import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import { createRequire } from 'node:module';
import path from 'node:path';
import { promisify } from 'node:util';
import { fileURLToPath, pathToFileURL } from 'node:url';
import vm from 'node:vm';
import { crc32, inflateRawSync } from 'node:zlib';

const RECONCILER_FILE = fileURLToPath(import.meta.url);
const SCRIPT_DIR = path.dirname(RECONCILER_FILE);
const DEFAULT_APP_DIR = 'D:/Apps/Google.Antigravity';
const DEFAULT_BACKUP_DIR = 'D:/Apps/Google.Antigravity.Local';
const DEFAULT_TOOLS_DIR = SCRIPT_DIR;
const DEFAULT_STATE_ROOT = path.join(DEFAULT_TOOLS_DIR, 'state');
const DEFAULT_EVIDENCE_ROOT = 'D:/agents/run-evidence/antigravity-addons';
const ZHCN_PACK_DIR = path.join(DEFAULT_TOOLS_DIR, 'desktop-zhcn-v3.0.8/antigravity汉化包/语言包');
const ZHCN_LIB_DIR = path.join(ZHCN_PACK_DIR, '核心程序/src/lib');
const PULSE_DIR = path.join(DEFAULT_TOOLS_DIR, 'pulse-v1.3.2');
const CONTEXT_DIR = path.join(DEFAULT_TOOLS_DIR, 'context-viewer-v0.8.8');

const CONTEXT_VENDOR_FILES = [
  'asar-engine.js', 'modules-config.js', 'modular-installer.js', 'install.js', 'restore.js',
  'meter-main.js', 'meter-core.js', 'meter-renderer.js', 'meter-collector.js', 'meter-storage.js',
  'meter-proxy.js', 'meter-cli-launcher.js', 'meter-context-unlock.js', 'meter-enhance.js',
  'meter-accounts.js', 'macos-binary-utils.js', 'local-api.js', 'attachment_scan.py',
  'i18n/zh-CN.json', 'i18n/i18n-runtime.js',
];

const DEFAULT_CONTEXT_MODULES = {
  schemaVersion: '0.8.8',
  modules: {
    meter: { enabled: true },
    chinese: { enabled: false, language: 'en', brandTitle: 'english' },
    proxy: { enabled: false },
  },
};

const require = createRequire(import.meta.url);

function sha256(buf) {
  return createHash('sha256').update(buf).digest('hex');
}

async function sha256File(filePath) {
  return sha256(await fsp.readFile(filePath));
}

function toPosix(p) {
  return p.replaceAll('\\', '/');
}

function countOccurrences(text, needle) {
  if (!needle) return 0;
  return text.split(needle).length - 1;
}

// ---------------------------------------------------------------------------
// Pure in-memory ASAR reader & writer
// ---------------------------------------------------------------------------

function unpackAsar(buffer) {
  if (buffer.length < 16) throw new Error('ASAR buffer too small');
  const marker = buffer.readUInt32LE(0);
  const headerSize = buffer.readUInt32LE(4);
  const payloadSize = buffer.readUInt32LE(8);
  const jsonSize = buffer.readUInt32LE(12);
  if (marker !== 4 || headerSize !== payloadSize + 4 || payloadSize - 4 - jsonSize < 0 || payloadSize - 4 - jsonSize > 3) {
    throw new Error('Unexpected ASAR header framing');
  }
  const header = JSON.parse(buffer.toString('utf8', 16, 16 + jsonSize));
  const body = buffer.subarray(8 + headerSize);
  return { header, body };
}

function walkAsar(node, prefix = '', out = new Map()) {
  for (const [name, entry] of Object.entries(node.files || {})) {
    const rel = prefix + name;
    if (entry.files) {
      walkAsar(entry, rel + '/', out);
    } else {
      out.set(rel, entry);
    }
  }
  return out;
}

function getAsarMember(body, entry) {
  if (!entry || entry.offset === undefined) throw new Error('Entry has no packed offset');
  const start = Number(entry.offset);
  return body.subarray(start, start + entry.size);
}

function buildIntegrity(data, blockSize = 4194304) {
  const hash = sha256(data);
  const blocks = [];
  if (data.length === 0) {
    blocks.push(hash);
  } else {
    for (let i = 0; i < data.length; i += blockSize) {
      blocks.push(sha256(data.subarray(i, Math.min(data.length, i + blockSize))));
    }
  }
  return { algorithm: 'SHA256', hash, blockSize, blocks };
}

function packAsarWithOverlay(officialBuffer, replacements, additions) {
  const { header, body } = unpackAsar(officialBuffer);
  const entries = walkAsar(header);
  const origMeta = new Map();
  for (const [rel, e] of entries.entries()) {
    origMeta.set(rel, {
      offset: e.offset,
      size: e.size,
      unpacked: Boolean(e.unpacked),
      link: e.link,
      executable: Boolean(e.executable),
    });
  }

  // Verify packed contiguous layout and rebuild packed stream in original offset order
  const packedEntries = [...entries.entries()]
    .filter(([, entry]) => entry.offset !== undefined && !entry.unpacked)
    .sort((a, b) => Number(a[1].offset) - Number(b[1].offset) || (a[1].size === 0 ? -1 : 1));

  const chunks = [];
  let sourceCursor = 0;
  let currentOffset = 0;

  for (const [rel, entry] of packedEntries) {
    const origStart = Number(entry.offset);
    const origSize = entry.size;
    if (origStart !== sourceCursor) {
      throw new Error(`Non-contiguous ASAR layout at ${rel}: expected ${sourceCursor}, got ${origStart}`);
    }
    const data = replacements.has(rel) ? replacements.get(rel) : body.subarray(origStart, origStart + origSize);
    entry.offset = String(currentOffset);
    entry.size = data.length;
    if (replacements.has(rel)) {
      const blockSize = entry.integrity?.blockSize || 4194304;
      entry.integrity = buildIntegrity(data, blockSize);
    }
    chunks.push(data);
    sourceCursor += origSize;
    currentOffset += data.length;
  }
  if (sourceCursor !== body.length) {
    throw new Error(`ASAR body tail mismatch: cursor=${sourceCursor}, len=${body.length}`);
  }

  for (const rel of [...additions.keys()].sort()) {
    if (entries.has(rel)) {
      throw new Error(`Addition collides with existing ASAR member: ${rel}`);
    }
    const data = additions.get(rel);
    const parts = rel.split('/');
    const leaf = parts.pop();
    let dirNode = header.files;
    for (const part of parts) {
      if (!dirNode[part]) dirNode[part] = { files: {} };
      dirNode = dirNode[part].files;
    }
    dirNode[leaf] = {
      size: data.length,
      offset: String(currentOffset),
      integrity: buildIntegrity(data, 4194304),
    };
    chunks.push(data);
    currentOffset += data.length;
  }

  const headerBytes = Buffer.from(JSON.stringify(header), 'utf8');
  const padded = (headerBytes.length + 3) & ~3;
  const prefix = Buffer.alloc(16 + padded, 0);
  prefix.writeUInt32LE(4, 0);
  prefix.writeUInt32LE(8 + padded, 4);
  prefix.writeUInt32LE(4 + padded, 8);
  prefix.writeUInt32LE(headerBytes.length, 12);
  headerBytes.copy(prefix, 16);

  const assembled = Buffer.concat([prefix, ...chunks]);

  // Independent structural & byte-for-byte readback check
  const { header: newHeader, body: newBody } = unpackAsar(assembled);
  const newEntries = walkAsar(newHeader);
  const expectedKeys = new Set([...entries.keys(), ...additions.keys()]);
  if (newEntries.size !== expectedKeys.size) {
    throw new Error(`ASAR entry count mismatch: expected ${expectedKeys.size}, got ${newEntries.size}`);
  }
  let unchangedCount = 0;
  for (const [rel, oldEntry] of origMeta.entries()) {
    const newEntry = newEntries.get(rel);
    if (!newEntry) throw new Error(`Missing member after repack: ${rel}`);
    if (oldEntry.unpacked !== Boolean(newEntry.unpacked) || oldEntry.link !== newEntry.link || oldEntry.executable !== Boolean(newEntry.executable)) {
      throw new Error(`Metadata flag drift for ${rel}`);
    }
    if (oldEntry.unpacked || oldEntry.link) {
      if (oldEntry.size !== newEntry.size) throw new Error(`Unpacked/link size drift for ${rel}`);
      continue;
    }
    const actual = getAsarMember(newBody, newEntry);
    if (replacements.has(rel)) {
      const expected = replacements.get(rel);
      if (!actual.equals(expected)) throw new Error(`Modified member mismatch: ${rel}`);
      if (newEntry.integrity?.hash !== sha256(actual)) throw new Error(`Modified member integrity hash mismatch: ${rel}`);
    } else {
      const orig = getAsarMember(body, oldEntry);
      if (!actual.equals(orig)) throw new Error(`Untouched member drifted: ${rel}`);
      unchangedCount++;
    }
  }
  for (const [rel, expected] of additions.entries()) {
    const newEntry = newEntries.get(rel);
    if (!newEntry) throw new Error(`Added member missing: ${rel}`);
    const actual = getAsarMember(newBody, newEntry);
    if (!actual.equals(expected)) throw new Error(`Added member mismatch: ${rel}`);
    if (newEntry.integrity?.hash !== sha256(actual)) throw new Error(`Added member integrity hash mismatch: ${rel}`);
  }

  return { buffer: assembled, unchangedCount };
}

function verifyNodeSyntax(code, stageDir, label) {
  new vm.Script(code, { filename: label });
  const checkFile = path.join(stageDir, 'syntax-' + label.replace(/[^a-zA-Z0-9._-]/g, '_'));
  fs.writeFileSync(checkFile, code, 'utf8');
  const res = spawnSync(process.execPath, ['--check', checkFile], { encoding: 'utf8', timeout: 15000 });
  if (res.status !== 0) {
    throw new Error(`node --check failed for ${label}: ${(res.stderr || '').trim()}`);
  }
}

// ---------------------------------------------------------------------------
// Layer 1: WSL guard (dist/wsl.js)
// ---------------------------------------------------------------------------

function applyWslLayer(origSource, stageDir) {
  const hideOld = '            timeout: 30000,\n        });\n        return decodeWslOutput(stdout);';
  const hideNew = '            timeout: 30000,\n            windowsHide: true,\n        });\n        return decodeWslOutput(stdout);';
  const listOld = "async function listWslDistros() {\n    const output = await execWsl(['--list', '--verbose']);";
  const listNew = [
    'async function listWslDistros() {',
    '    // Windows keeps the wsl.exe launcher even when WSL has been uninstalled.',
    '    // A distribution must be registered before querying that launcher.',
    '    if (!isWslAvailable()) {',
    '        return [];',
    '    }',
    '    try {',
    "        const { stdout } = await execFileAsync(path.join(path.dirname(exports.WSL_EXE), 'reg.exe'), [",
    "            'query', 'HKCU\\\\Software\\\\Microsoft\\\\Windows\\\\CurrentVersion\\\\Lxss', '/s', '/v', 'DistributionName',",
    "        ], { encoding: 'buffer', timeout: 2000, windowsHide: true });",
    '        if (!/\\bDistributionName[ \\t]+REG_SZ[ \\t]+\\S/.test(decodeWslOutput(stdout))) {',
    '            return [];',
    '        }',
    '    }',
    '    catch {',
    '        return [];',
    '    }',
    "    const output = await execWsl(['--list', '--verbose']);",
  ].join('\n');

  if (countOccurrences(origSource, hideOld) !== 1 || countOccurrences(origSource, listOld) !== 1) {
    return { status: 'skipped', reason: 'Upstream dist/wsl.js anchor changed or already guarded (IFEO host guard still active)' };
  }
  const patched = origSource.replace(hideOld, () => hideNew).replace(listOld, () => listNew);
  verifyNodeSyntax(patched, stageDir, 'dist/wsl.js');

  // Offline behavioral fixture
  const runCase = async ({ registry = null, platform = 'win32', launcherExists = true } = {}) => {
    const calls = [];
    const exp = {};
    const deps = {
      child_process: {
        execFile(exe, args, opts, cb) {
          const name = path.win32.basename(exe);
          calls.push([name, [...args], opts.windowsHide]);
          if (registry === null) return cb(new Error('absent'));
          if (name === 'reg.exe') return cb(null, { stdout: Buffer.from(registry) });
          cb(null, { stdout: Buffer.from('\uFEFF  NAME STATE VERSION\r\n* Ubuntu Running 2\r\n  Debian Stopped 1\r\n  docker-desktop Running 2\r\n', 'utf16le') });
        },
      },
      fs: { existsSync: () => launcherExists },
      crypto: {},
      electron: {},
      path: path.win32,
      string_decoder: {},
      util: { promisify },
      'js-yaml': {},
      './authBootstrap': {},
      './loginShellEnv': {},
      './loginShellPolicy': {
        LOGIN_SHELL_DROPPED_VARS: [],
        LOGIN_SHELL_INJECTED_ENV: {},
        LOGIN_SHELL_ENV_WAIT_SEC: 10,
        LOGIN_SHELLS_READING_STDIN: [],
      },
    };
    vm.runInNewContext(patched, {
      exports: exp,
      Buffer,
      process: { platform, env: { SystemRoot: 'C:\\Windows' } },
      require: (name) => {
        if (!Object.hasOwn(deps, name)) throw new Error(`Unexpected WSL require: ${name}`);
        return deps[name];
      },
    }, { filename: 'dist/wsl.js' });
    const distros = await exp.listWslDistros();
    return { calls, distros };
  };

  return {
    status: 'ready',
    source: patched,
    verifyAsync: async () => {
      const noDistro = await runCase({ registry: null });
      if (noDistro.distros.length !== 0 || noDistro.calls.length !== 1 || noDistro.calls[0][0] !== 'reg.exe' || noDistro.calls[0][2] !== true) {
        throw new Error('WSL noDistro behavioral gate failed');
      }
      const wsl2 = await runCase({ registry: '    DistributionName    REG_SZ    Ubuntu\r\n' });
      if (wsl2.distros.length !== 1 || wsl2.distros[0].name !== 'Ubuntu' || wsl2.calls.length !== 2 || wsl2.calls[1][0] !== 'wsl.exe' || wsl2.calls[1][2] !== true) {
        throw new Error('WSL registeredWsl2 behavioral gate failed');
      }
      const nonWin = await runCase({ platform: 'linux' });
      if (nonWin.distros.length !== 0 || nonWin.calls.length !== 0) {
        throw new Error('WSL nonWindows behavioral gate failed');
      }
    },
  };
}

// ---------------------------------------------------------------------------
// Layer 2: desktop-zhcn (3.0.8) + Antigravity 2.41+ native zh-CN i18n bridge
// ---------------------------------------------------------------------------

const LEGACY_HTTPS_URL = 'https://127.0.0.1:*/main.js';
const LEGACY_HTTP_URL = 'http://127.0.0.1:*/main.js';
const LANGUAGE_URLS = ['https://127.0.0.1:*/main.js*', 'http://127.0.0.1:*/main.js*'];

const ZIP_LOCAL_HEADER = Buffer.from([0x50, 0x4b, 0x03, 0x04]);
const MIN_UI_BUNDLE_BYTES = 500_000;
const MAX_UI_BUNDLE_BYTES = 50 * 1024 * 1024;
const MAX_AUX_ZIP_BYTES = 5 * 1024 * 1024;
const LEGACY_UI_MARKERS = ['New Conversation', 'Automations', 'Plugins', 'Settings'];
const I18N_UI_MARKERS = ['New Conversation', 'Plugins', 'Settings', 'chrome.i18n.getMessage(', '"enable-i18n"'];

function legacyLanguageRedirect(urls) {
  return `    electron_1.session.defaultSession.webRequest.onBeforeRequest(
        { urls: ['${urls.join("', '")}'] },
        (_details, callback) => {
            callback({ redirectURL: 'agy-zhcn://bundle/main.js' });
        }
    );`;
}

function languageRedirect(urls) {
  return `    electron_1.session.defaultSession.webRequest.onBeforeRequest(
        { urls: ['${urls.join("', '")}'] },
        (details, callback) => {
            try {
                if (new URL(details.url).pathname === '/main.js') {
                    callback({ redirectURL: 'agy-zhcn://bundle/main.js' });
                    return;
                }
            } catch (_urlErr) {}
            callback({});
        }
    );`;
}

const VENDOR_REDIRECT = legacyLanguageRedirect([LEGACY_HTTPS_URL]);
const LEGACY_HTTP_REDIRECT = legacyLanguageRedirect([LEGACY_HTTPS_URL, LEGACY_HTTP_URL]);
const MANAGED_REDIRECT = languageRedirect(LANGUAGE_URLS);

// Inspect the Windows branch used by the protocol handler, not just the current disk layout.
// Never open an arbitrary path supplied by an archive or its build record.
function languageStateIssue(scheme, dir, layer) {
  const bindings = [...scheme.matchAll(/^\s*if \(process\.platform === 'win32'\) return path\.join\(("(?:[^"\\]|\\.)*"), 'auto-learned-translations\.json'\);\s*$/gm)];
  if (bindings.length !== 1) return 'Localized UI state directory binding missing or ambiguous';
  const expected = toPosix(dir);
  const matches = (a, b) => typeof a === 'string' && (process.platform === 'win32' ? a.toLowerCase() === b.toLowerCase() : a === b);
  if (!matches(bindings[0][1], JSON.stringify(expected)) || (layer && !matches(layer.stateDir, expected))) {
    return 'Localized UI state directory mismatch between archive, build record and current root';
  }
  return null;
}

function languageLoaderIssue(scheme, constants, allowLegacy = false, { requiresQuery = false } = {}) {
  const source = `\n${scheme}\n`;
  const isManaged = source.includes(`\n${MANAGED_REDIRECT}\n`);
  const isLegacyHttp = allowLegacy && source.includes(`\n${LEGACY_HTTP_REDIRECT}\n`);
  const isLegacyHttps = allowLegacy && source.includes(`\n${VENDOR_REDIRECT}\n`);
  if (countOccurrences(scheme, '.onBeforeRequest') !== 1 || !(isManaged || isLegacyHttp || isLegacyHttps)) {
    return 'Unexpected desktop-zhcn onBeforeRequest registration';
  }
  const assignments = constants?.match(/^exports\.WINDOW_ORIGIN\b.*$/gm) ?? [];
  const origin = assignments.length === 1 && /^exports\.WINDOW_ORIGIN = '([^']+)';$/.exec(assignments[0])?.[1];
  const coveredOrigins = isLegacyHttps ? ['https://127.0.0.1'] : ['https://127.0.0.1', 'http://127.0.0.1'];
  if (!origin || !coveredOrigins.includes(origin)) return 'Desktop-zhcn redirect does not cover WINDOW_ORIGIN';
  if (requiresQuery && !isManaged) return 'Desktop-zhcn redirect does not cover versioned /main.js query string';
  return null;
}

async function scanEmbeddedZipEntries(fh, fileSize, targetNames) {
  const found = new Map();
  for (const name of targetNames) found.set(name, []);
  const seenOffsets = new Set();
  const maxNameLength = Math.max(...[...targetNames].map((n) => n.length));
  const chunkSize = 16 * 1024 * 1024;
  const overlap = 30 + maxNameLength + 32;
  for (let position = 0; position < fileSize; position += chunkSize - overlap) {
    const chunk = Buffer.alloc(Math.min(chunkSize, fileSize - position));
    const { bytesRead } = await fh.read(chunk, 0, chunk.length, position);
    const view = chunk.subarray(0, bytesRead);
    let idx = view.indexOf(ZIP_LOCAL_HEADER);
    while (idx >= 0) {
      if (idx + 30 <= view.length) {
        const nameLength = view.readUInt16LE(idx + 26);
        const nameEnd = idx + 30 + nameLength;
        if (nameLength > 0 && nameLength <= maxNameLength && nameEnd <= view.length) {
          const name = view.toString('latin1', idx + 30, nameEnd);
          if (targetNames.has(name)) {
            const offset = position + idx;
            if (!seenOffsets.has(offset)) {
              seenOffsets.add(offset);
              found.get(name).push({
                name,
                offset,
                flags: view.readUInt16LE(idx + 6),
                method: view.readUInt16LE(idx + 8),
                crc: view.readUInt32LE(idx + 14),
                compressedSize: view.readUInt32LE(idx + 18),
                size: view.readUInt32LE(idx + 22),
                nameLength,
                extraLength: view.readUInt16LE(idx + 28),
              });
            }
          }
        }
      }
      idx = view.indexOf(ZIP_LOCAL_HEADER, idx + 1);
    }
    if (position + chunk.length >= fileSize) break;
  }
  return found;
}

async function decodeEmbeddedZipEntry(fh, entry, { minBytes, maxBytes }) {
  if (entry.flags & 0b1001) return { reason: 'ZIP entry uses encryption or data descriptor' };
  if (entry.method !== 0 && entry.method !== 8) return { reason: `Unsupported ZIP compression method ${entry.method}` };
  if (entry.size < minBytes || entry.size > maxBytes) return { reason: `ZIP entry size out of range (${entry.size})` };
  if (entry.compressedSize > maxBytes) return { reason: `ZIP compressed size out of range (${entry.compressedSize})` };
  const data = Buffer.alloc(entry.compressedSize);
  const dataOffset = entry.offset + 30 + entry.nameLength + entry.extraLength;
  const { bytesRead } = await fh.read(data, 0, data.length, dataOffset);
  if (bytesRead !== entry.compressedSize) return { reason: 'Incomplete ZIP compressed data' };
  let buffer;
  try {
    buffer = entry.method === 8 ? inflateRawSync(data, { maxOutputLength: entry.size }) : Buffer.from(data);
  } catch (err) {
    return { reason: `ZIP inflate failed: ${err.message}` };
  }
  if (buffer.length !== entry.size) return { reason: 'Decompressed ZIP size mismatch' };
  if (crc32(buffer) !== entry.crc) return { reason: 'ZIP CRC32 mismatch' };
  return { buffer };
}

async function inspectEmbeddedUiMetadata(lsPath, { extractMain = false, checkCatalog = true } = {}) {
  const result = { buffer: null, source: null, hasZhCnCatalog: false, catalogReason: null, requiresQuery: false, uiFormat: null, reason: null };
  let fh;
  try {
    fh = await fsp.open(lsPath, 'r');
  } catch {
    result.reason = 'language_server.exe unavailable';
    return result;
  }
  try {
    const { size } = await fh.stat();
    const targets = new Set(['index.html']);
    if (checkCatalog) targets.add('i18n/zh-CN.json');
    if (extractMain) targets.add('main.js');
    const entries = await scanEmbeddedZipEntries(fh, size, targets);

    const indexCandidates = entries.get('index.html') || [];
    if (indexCandidates.length === 1) {
      const decodedIndex = await decodeEmbeddedZipEntry(fh, indexCandidates[0], { minBytes: 1, maxBytes: MAX_AUX_ZIP_BYTES });
      if (decodedIndex.buffer) {
        const html = decodedIndex.buffer.toString('utf8');
        const scriptMatch = html.match(/<script\b[^>]*\bsrc=["']([^"']*\/main\.js(?:\?[^"']*)?)["']/i);
        if (scriptMatch && scriptMatch[1].includes('?')) {
          result.requiresQuery = true;
        }
      }
    }

    if (checkCatalog) {
      const zhCandidates = entries.get('i18n/zh-CN.json') || [];
      if (zhCandidates.length === 0) {
        result.catalogReason = 'i18n/zh-CN.json missing';
      } else if (zhCandidates.length > 1) {
        result.catalogReason = `ambiguous i18n/zh-CN.json entries (${zhCandidates.length})`;
      } else {
        const decodedZh = await decodeEmbeddedZipEntry(fh, zhCandidates[0], { minBytes: 16, maxBytes: MAX_AUX_ZIP_BYTES });
        if (!decodedZh.buffer) {
          result.catalogReason = `i18n/zh-CN.json decode failed (${decodedZh.reason})`;
        } else {
          try {
            const parsed = JSON.parse(decodedZh.buffer.toString('utf8'));
            if (
              parsed &&
              typeof parsed === 'object' &&
              !Array.isArray(parsed) &&
              Object.values(parsed).some((item) => typeof item?.message === 'string' && /[\u4e00-\u9fff]/.test(item.message))
            ) {
              result.hasZhCnCatalog = true;
            } else {
              result.catalogReason = 'i18n/zh-CN.json contains no Chinese messages';
            }
          } catch {
            result.catalogReason = 'i18n/zh-CN.json is not valid JSON';
          }
        }
      }
    }

    if (extractMain) {
      const mainCandidates = entries.get('main.js') || [];
      if (mainCandidates.length !== 1) {
        result.reason = mainCandidates.length > 1
          ? `Ambiguous embedded main.js entries (${mainCandidates.length})`
          : 'Embedded main.js entry not found';
        return result;
      }
      const decodedMain = await decodeEmbeddedZipEntry(fh, mainCandidates[0], { minBytes: MIN_UI_BUNDLE_BYTES, maxBytes: MAX_UI_BUNDLE_BYTES });
      if (!decodedMain.buffer) {
        result.reason = decodedMain.reason;
        return result;
      }
      const text = decodedMain.buffer.toString('utf8');
      const missingLegacy = LEGACY_UI_MARKERS.filter((marker) => !text.includes(marker));
      const missingI18n = I18N_UI_MARKERS.filter((marker) => !text.includes(marker));
      const hasLegacy = missingLegacy.length === 0;
      const hasI18n = missingI18n.length === 0 && result.hasZhCnCatalog;
      if (!hasLegacy && !hasI18n) {
        const i18nDetail = missingI18n.length > 0
          ? `missing ${missingI18n.join(', ')}`
          : (result.catalogReason || 'zh-CN catalog unavailable');
        result.reason = `Embedded UI bundle failed marker validation (legacy missing: ${missingLegacy.join(', ')}; i18n: ${i18nDetail})`;
        return result;
      }
      result.buffer = decodedMain.buffer;
      result.source = 'embedded';
      result.uiFormat = hasLegacy ? 'legacy' : 'i18n';
    }
    return result;
  } finally {
    await fh.close();
  }
}

// Antigravity 2.41+ ships official i18n/zh-CN.json behind the enable-i18n flag.
// Enabling it synchronously avoids waiting on remote Mendel flags and localizes
// chrome.i18n.getMessage() strings before the first React render.
const I18N_OPTION_PROP = String.raw`,[\w$]+:(?:"[^"]*"|'[^']*'|[^,{}()]+(?:\([^()]*\))?)`;
const NATIVE_I18N_SET_ENABLED_GUARD =
  '((__i18n,__orig)=>(__i18n&&typeof(__orig=__i18n.setEnabled)==="function"&&(__i18n.setEnabled=(__en,__st)=>__en?__orig.call(__i18n,__en,__st):Promise.resolve(!1)),__i18n))';

function patchNativeI18n(buffer, { hasZhCnCatalog = false } = {}) {
  if (!hasZhCnCatalog) return { uiBuffer: buffer, nativeI18n: false };
  const source = buffer.toString('utf8');
  if (!source.includes('chrome.i18n.getMessage(') || !source.includes('"enable-i18n"')) {
    return { uiBuffer: buffer, nativeI18n: false };
  }
  // Antigravity 2.41.1 passes {enabled:fn(...),appConfigLocale:...}; 2.42.0 inserts ,storageService:aa();
  // 2.43.0 passes an identifier enabled:fa, appends ,autoSwitchMode:"post_tos", and attaches a reactive
  // watcher that may call controller.setEnabled(false, storage) when remote enable-i18n is off.
  const i18nInit = new RegExp(
    String.raw`(\b[\w$]+\(\{enabled:)([\w$]+(?:\([^()]*(?:\([^()]*\)[^()]*)*\))?)((?:${I18N_OPTION_PROP})*,appConfigLocale:window\.__APP_CONFIG__\?\.locale\|\|)(void 0)((?:${I18N_OPTION_PROP})*\}\))`,
    'g',
  );
  if (source.match(i18nInit)?.length !== 1) {
    return { uiBuffer: buffer, nativeI18n: false };
  }
  const patched = source.replace(
    i18nInit,
    (_m, open, _enabledExpr, mid, _voidZero, close) =>
      `${NATIVE_I18N_SET_ENABLED_GUARD}(${open}!0${mid}"zh-CN"${close})`,
  );
  return { uiBuffer: Buffer.from(patched, 'utf8'), nativeI18n: true };
}

// desktop-zhcn 3.0.8 only recognizes the selector before coordinator conversations.
function patchConversationTitles(buffer) {
  const source = buffer.toString('utf8');
  const titleHooks = { selector: false, watcher: false };
  const selector = /(function [\w$]+\(([\w$]+)\)\{var ([\w$]+)=\2\?\.annotations\?\.title\?\.trim\(\);return \2\?\.annotations\?\.coordinator\?\3\|\|"Coordinator":)(\3\|\|\2\?\.summary\?\.trim\(\)\|\|void 0)\}/g;
  if (source.match(selector)?.length !== 1 || !source.includes('__AGY_ZHCN_TRANSLATE_CHAPTER__ =')) {
    return { uiBuffer: buffer, titleHooks };
  }
  // Only wrap the ordinary conversation branch. Keep the host's precedence and defaults.
  function displayTitle(title) {
    if (!title || /[\u4e00-\u9fff]/.test(title)) return title;
    const zh = globalThis.__AGY_ZHCN_TRANSLATE_CHAPTER__?.(title);
    return typeof zh === 'string' && /[\u4e00-\u9fff]/.test(zh) ? zh : title;
  }
  const patched = source.replace(selector, `$1(${displayTitle})($4)}`);
  titleHooks.selector = true;
  // Bind inside the existing effect. React aliases and the optional reach/offline
  // fields vary across builds. Verify that dispatch and getState use the same store.
  const route = /getCascadeIdParam:[\w$]+,getBattleIdParam:[\w$]+,dispatch:([\w$]+)\.dispatch,deps:\{updateConversationAnnotations:([\w$]+),recordError:[\w$]+,getStartingConversationIds:\(\)=>[\w$]+\(\1\.getState\(\)\)/g;
  if (patched.match(route)?.length !== 1 || !patched.includes('__AGY_ZHCN_BIND_TITLE_WATCHER__ =') ||
      patched.includes('__AGY_ZHCN_BIND_TITLE_WATCHER__?.(')) {
    return { uiBuffer: Buffer.from(patched), titleHooks };
  }
  // In display-only mode the store keeps the original title. Caching the Chinese
  // result as the input would schedule another DOM walk on every store change.
  const cache = '__processedConvTitleMap.set(cascadeId, zhTitle);';
  const deduped = countOccurrences(patched, cache) === 1
    ? patched.replace(cache, `if (__zhcnSettings?.titleWriteBack === true) ${cache}`)
    : patched;
  const bound = deduped.replace(route, (match, store, update) =>
    match.replace(`dispatch:${store}.dispatch`, () =>
      `dispatch:(globalThis.__AGY_ZHCN_BIND_TITLE_WATCHER__?.(${store},${update}),${store}.dispatch)`));
  titleHooks.watcher = true;
  return { uiBuffer: Buffer.from(bound), titleHooks };
}

async function extractEmbeddedUiFromHost({ appAsarPath, lsPath, checkCatalog = true }) {
  let embedded = null;
  const runtimeBundlePath = path.join(ZHCN_LIB_DIR, 'runtime-bundle.mjs');
  if (fs.existsSync(runtimeBundlePath)) {
    const prevPack = process.env.AGY_LANGUAGE_PACK;
    process.env.AGY_LANGUAGE_PACK = ZHCN_PACK_DIR;
    try {
      const { readEmbeddedWindowsUi } = await import(pathToFileURL(runtimeBundlePath).href);
      embedded = await readEmbeddedWindowsUi({ appAsarPath }, { log: () => {} });
    } finally {
      if (prevPack === undefined) delete process.env.AGY_LANGUAGE_PACK;
      else process.env.AGY_LANGUAGE_PACK = prevPack;
    }
  }
  const vendorValid = Boolean(embedded && embedded.source === 'embedded' && embedded.buffer && embedded.buffer.length >= MIN_UI_BUNDLE_BYTES);
  const embeddedMeta = await inspectEmbeddedUiMetadata(lsPath, { extractMain: !vendorValid, checkCatalog });
  if (!vendorValid && embeddedMeta.buffer) {
    embedded = { buffer: embeddedMeta.buffer, source: 'embedded' };
  }
  return { embedded, embeddedMeta };
}

async function applyLanguageLayer({ appAsarPath, hostVersion, origCustomScheme, origLoadingOverlay, constants, stateRoot, postQuitHookPath, stageDir }) {
  const fromLib = (name) => import(pathToFileURL(path.join(ZHCN_LIB_DIR, name)).href);
  const prevPack = process.env.AGY_LANGUAGE_PACK;
  const prevState = process.env.AGY_ZHCN_STATE_DIR;
  process.env.AGY_LANGUAGE_PACK = ZHCN_PACK_DIR;
  process.env.AGY_ZHCN_STATE_DIR = stageDir;
  try {
    const { loadDomTranslations } = await fromLib('translator.mjs');
    const { createLocalizedBundleWithProgress } = await fromLib('localize-progress.mjs');
    const { patchCustomSchemeSource, patchLoadingOverlaySource } = await fromLib('patcher-d-hosted.mjs');

    const lsPath = path.join(path.dirname(appAsarPath), 'bin', 'language_server.exe');
    const { embedded, embeddedMeta } = await extractEmbeddedUiFromHost({ appAsarPath, lsPath, checkCatalog: true });
    if (!embedded || embedded.source !== 'embedded' || !embedded.buffer || embedded.buffer.length < MIN_UI_BUNDLE_BYTES) {
      const detail = embeddedMeta.reason ? `: ${embeddedMeta.reason}` : '';
      return { status: 'skipped', reason: `Embedded UI bundle could not be extracted from language_server.exe${detail}` };
    }
    const dictionary = await loadDomTranslations();
    const localized = await createLocalizedBundleWithProgress(embedded.buffer, dictionary, { skipCoverage: true, log: () => {} });
    if (!localized || !localized.buffer || localized.buffer.equals(embedded.buffer)) {
      return { status: 'skipped', reason: 'Localization produced no changes against embedded UI bundle' };
    }
    const { uiBuffer: titledBuffer, titleHooks } = patchConversationTitles(localized.buffer);
    const { uiBuffer, nativeI18n } = patchNativeI18n(titledBuffer, { hasZhCnCatalog: embeddedMeta.hasZhCnCatalog });
    const uiStagePath = path.join(stageDir, 'agy_zhcn_ui_main.js');
    await fsp.writeFile(uiStagePath, uiBuffer);
    const uiCheck = spawnSync(process.execPath, ['--check', uiStagePath], { encoding: 'utf8', timeout: 30000 });
    if (uiCheck.status !== 0) {
      throw new Error(`Localized UI bundle syntax check failed: ${(uiCheck.stderr || '').trim()}`);
    }

    const versionStateDir = toPosix(path.join(stateRoot, `language-${hostVersion}`));
    let patchedScheme = replaceUniqueAnchor(patchCustomSchemeSource(origCustomScheme), VENDOR_REDIRECT, MANAGED_REDIRECT, 'desktop-zhcn onBeforeRequest');

    const defaultStateLiteral = '"D:/agents/hosts/antigravity/addons/state/language"';
    if (countOccurrences(patchedScheme, defaultStateLiteral) !== 1) {
      throw new Error('Unexpected state directory literal count in patched customScheme.js');
    }
    patchedScheme = patchedScheme.replace(defaultStateLiteral, () => JSON.stringify(versionStateDir));

    const oldHookExpr = "path.join(electron_1.app.getPath('userData'), 'agy_zhcn_autofollow_hook.json')";
    if (countOccurrences(patchedScheme, oldHookExpr) === 1 && postQuitHookPath) {
      patchedScheme = patchedScheme.replace(oldHookExpr, () => JSON.stringify(toPosix(postQuitHookPath)));
    }

    const willQuitAnchor = "            electron_1.app.on('will-quit', () => {\n                try {";
    const willQuitGuarded = "            electron_1.app.on('will-quit', () => {\n                if (electron_1.app.__zhcnUpdaterRelaunchHandedOff) return;\n                try {";
    if (countOccurrences(patchedScheme, willQuitAnchor) === 1) {
      patchedScheme = patchedScheme.replace(willQuitAnchor, () => willQuitGuarded);
    }

    const issue = languageLoaderIssue(patchedScheme, constants, false, { requiresQuery: embeddedMeta.requiresQuery })
      || languageStateIssue(patchedScheme, versionStateDir);
    if (issue) throw new Error(issue);
    if (!patchedScheme.includes('onlineTranslate: false, titleWriteBack: false')) {
      throw new Error('Patched customScheme.js missing offline defaults');
    }
    verifyNodeSyntax(patchedScheme, stageDir, 'dist/customScheme.js');

    let patchedOverlay = null;
    if (origLoadingOverlay !== null) {
      const candidateOverlay = patchLoadingOverlaySource(origLoadingOverlay);
      if (candidateOverlay !== origLoadingOverlay) {
        verifyNodeSyntax(candidateOverlay, stageDir, 'dist/loadingOverlay.js');
        patchedOverlay = candidateOverlay;
      }
    }

    return {
      status: 'applied',
      version: '3.0.8',
      customScheme: patchedScheme,
      loadingOverlay: patchedOverlay,
      uiBuffer,
      titleHooks,
      hasZhCnCatalog: Boolean(embeddedMeta.hasZhCnCatalog),
      nativeI18n,
      uiSha256: sha256(uiBuffer),
      embeddedUiSha256: sha256(embedded.buffer),
      stateDir: versionStateDir,
    };
  } finally {
    if (prevPack === undefined) delete process.env.AGY_LANGUAGE_PACK; else process.env.AGY_LANGUAGE_PACK = prevPack;
    if (prevState === undefined) delete process.env.AGY_ZHCN_STATE_DIR; else process.env.AGY_ZHCN_STATE_DIR = prevState;
  }
}

// ---------------------------------------------------------------------------
// Layer 3: pulse (1.3.2, embed-only)
// ---------------------------------------------------------------------------

function applyPulseLayer(officialBuffer, origPreload, stageDir) {
  const pulse = require(path.join(PULSE_DIR, 'install-context-capsule.js'));
  const payload = fs.readFileSync(path.join(PULSE_DIR, 'context-capsule-payload.js'), 'utf8');
  new vm.Script(payload, { filename: 'context-capsule-payload.js' });

  if (!origPreload.includes('const electron_1 = require("electron");') || !origPreload.includes('electron_1.webFrame.executeJavaScript')) {
    return { status: 'skipped', reason: 'Upstream dist/preload.js missing electron_1/webFrame anchors' };
  }

  const patchedBuf = pulse.patchAsarBufferInMemory(officialBuffer, payload, { embedOnly: true });
  const { header, body } = unpackAsar(patchedBuf);
  const preloadEntry = walkAsar(header).get('dist/preload.js');
  const pulsePreload = getAsarMember(body, preloadEntry).toString('utf8');
  if (!pulsePreload.startsWith(origPreload)) {
    throw new Error('Pulse preload transform did not append cleanly to official preload.js');
  }
  const snippet = pulsePreload.slice(origPreload.length);
  if (!snippet.includes(pulse.CAPSULE_START) || !snippet.includes(pulse.CAPSULE_END) || snippet.includes(pulse.HOT_LOADER_TAG)) {
    throw new Error('Pulse snippet failed embed-only marker checks');
  }

  // Offline behavioral fixture
  const script = new vm.Script(snippet, { filename: 'pulse-loader.js' });
  const expectedPayloadSha = sha256(Buffer.from(payload, 'utf8'));
  for (const readyState of ['loading', 'complete']) {
    const observed = [];
    const events = {};
    const timers = {};
    script.runInNewContext({
      electron_1: { webFrame: { executeJavaScript: (val) => { observed.push(sha256(Buffer.from(String(val), 'utf8'))); } } },
      document: { readyState, addEventListener: (n, cb) => { events[n] = cb; } },
      window: { addEventListener: (n, cb) => { events[n] = cb; } },
      setTimeout: (cb, delay) => { timers[delay] = cb; },
    });
    if (observed.length !== (readyState === 'loading' ? 0 : 1)) throw new Error(`Pulse immediate count mismatch (${readyState})`);
    if (readyState === 'loading') events.DOMContentLoaded();
    events.load();
    timers[600]();
    timers[2000]();
    if (observed.length !== 4 || !observed.every((h) => h === expectedPayloadSha)) {
      throw new Error(`Pulse delivery fixture mismatch (${readyState})`);
    }
  }
  verifyNodeSyntax(origPreload + snippet, stageDir, 'dist/preload-pulse.js');
  return {
    status: 'applied',
    version: pulse.INSTALLER_VERSION || '1.3.2',
    payloadSha256: expectedPayloadSha,
    snippet,
  };
}

// ---------------------------------------------------------------------------
// Layer 4: context-viewer (0.8.8, meter-only, resilient anchor)
// ---------------------------------------------------------------------------

function replaceUniqueAnchor(text, oldStr, newStr, label) {
  const count = countOccurrences(text, oldStr);
  if (count !== 1) {
    throw new Error(`Anchor ${label} matched ${count} times (expected 1)`);
  }
  return text.replace(oldStr, () => newStr);
}

function patchContextLocalApi(raw) {
  const text = Buffer.isBuffer(raw) ? raw.toString('utf8') : String(raw);
  const newline = text.includes('\r\n') ? '\r\n' : '\n';
  let norm = text.replace(/\r\n/g, '\n');

  norm = replaceUniqueAnchor(
    norm,
    "const fs = require('fs');\nconst path = require('path');\n",
    "const fs = require('fs');\nconst os = require('os');\nconst path = require('path');\n",
    'local-api:require-os',
  );

  norm = replaceUniqueAnchor(
    norm,
    "        expression:\n          '(() => { try { if (!window.__APP_CONFIG__) return null; return { hasConfig: true, csrfToken: window.__APP_CONFIG__.csrfToken || \"\" }; } catch (e) { return null; } })()',\n",
    "        expression:\n          '(() => { try { const cfg = window.__APP_CONFIG__; const tok = (cfg && cfg.csrfToken) || (window.localStorage && window.localStorage.getItem(\"agy_session_csrf_token\")) || \"\"; if (!cfg && !tok) return null; return { hasConfig: Boolean(cfg || tok), csrfToken: tok }; } catch (e) { return null; } })()',\n",
    'local-api:cdp-expr',
  );

  const oldConnectBlock = `/**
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

  const newConnectBlock = `function isPidAlive(pid) {
  const num = Number(pid);
  if (!Number.isInteger(num) || num <= 0) return false;
  try {
    process.kill(num, 0);
    return true;
  } catch (e) {
    return e?.code === 'EPERM';
  }
}

function loadOptionalAuthBootstrap() {
  try {
    return require('./authBootstrap');
  } catch {
    return null;
  }
}

function resolveAuthBootstrapCsrfToken(rawOrigin, options = {}) {
  const origin = normalizeLoopbackOrigin(rawOrigin);
  if (!origin) return null;
  const authMod = options && options.authBootstrap !== undefined
    ? options.authBootstrap
    : loadOptionalAuthBootstrap();
  if (!authMod || typeof authMod !== 'object') return null;
  try {
    const token = typeof authMod.getActiveLsCsrfToken === 'function'
      ? String(authMod.getActiveLsCsrfToken() || '').trim()
      : '';
    if (!token) return null;
    let activeBase = typeof authMod.getActiveLsBaseUrl === 'function'
      ? normalizeLoopbackOrigin(authMod.getActiveLsBaseUrl())
      : null;
    if (!activeBase && typeof authMod.getActiveLsPort === 'function') {
      const port = parseExplicitPort(authMod.getActiveLsPort());
      if (port) activeBase = \`https://127.0.0.1:\${port}\`;
    }
    if (!activeBase || activeBase !== origin) return null;
    return token;
  } catch {
    return null;
  }
}

function resolveDaemonHubCsrfToken(rawOrigin, options = {}) {
  const origin = normalizeLoopbackOrigin(rawOrigin);
  if (!origin) return null;
  const inIsolatedTest =
    Boolean(options && (options.appDataDir || options.platform)) ||
    process.env.AG_METER_TEST_MODE === '1' ||
    isIsolatedTestPath(process.env.APPDATA) ||
    isIsolatedTestPath(process.env.AG_METER_STATE_DIR);
  if (inIsolatedTest && !options?.daemonDir && !options?.homeDir) {
    return null;
  }
  const daemonDir = options?.daemonDir || path.join(options?.homeDir || os.homedir(), '.gemini', 'antigravity', 'daemon');
  const checkAlive = typeof options?.isPidAlive === 'function' ? options.isPidAlive : isPidAlive;
  const matches = [];
  try {
    if (!fs.existsSync(daemonDir)) return null;
    const files = fs.readdirSync(daemonDir);
    for (const name of files) {
      if (!/^hub_.*\\.json$/i.test(name)) continue;
      const filePath = path.join(daemonDir, name);
      try {
        const st = fs.statSync(filePath);
        const raw = JSON.parse(fs.readFileSync(filePath, 'utf8'));
        const csrfToken = typeof raw?.csrfToken === 'string' ? raw.csrfToken.trim() : '';
        if (!csrfToken) continue;
        if (!checkAlive(raw?.pid)) continue;
        const httpsPort = parseExplicitPort(raw?.httpsPort);
        const httpPort = parseExplicitPort(raw?.httpPort);
        const originMatches =
          (httpsPort && origin === \`https://127.0.0.1:\${httpsPort}\`) ||
          (httpPort && origin === \`http://127.0.0.1:\${httpPort}\`);
        if (!originMatches) continue;
        matches.push({ csrfToken, mtimeMs: Number(st.mtimeMs) || 0 });
      } catch { }
    }
  } catch {
    return null;
  }
  if (matches.length === 0) return null;
  matches.sort((a, b) => b.mtimeMs - a.mtimeMs);
  return matches[0].csrfToken;
}

function extractCsrfTokenFromHtml(html) {
  if (typeof html !== 'string' || !html) return { hasConfig: false, token: '' };
  const config = html.match(/window\\.__APP_CONFIG__\\s*=\\s*(\\{.*?\\})\\s*;/s);
  if (!config) return { hasConfig: false, token: '' };
  try {
    const parsed = JSON.parse(config[1]);
    const token = typeof parsed?.csrfToken === 'string' ? parsed.csrfToken.trim() : '';
    return { hasConfig: true, token };
  } catch {
    return { hasConfig: false, token: '' };
  }
}

/**
 * 解析指定本地回环页面原点的 CSRF Token：
 * 1. Antigravity 2.34+ 主进程内存 authBootstrap（与 origin 精确匹配）
 * 2. GET / 页面 HTML 中的 window.__APP_CONFIG__.csrfToken（兼容 2.33 及以下）
 * 3. CDP 页面内 window.__APP_CONFIG__.csrfToken / localStorage agy_session_csrf_token
 * 4. ~/.gemini/antigravity/daemon/hub_*.json 存活语言服务（按 origin 精确匹配端口与存活 PID）
 */
async function resolveOriginCsrfToken(rawOrigin, options = {}) {
  const origin = normalizeLoopbackOrigin(rawOrigin);
  if (!origin) {
    throw new Error('非法的本机回环页面地址');
  }
  const bootToken = resolveAuthBootstrapCsrfToken(origin, options);
  if (bootToken) {
    return { origin, token: bootToken, source: 'auth_bootstrap', hasConfig: true };
  }

  let hasConfig = false;
  let token = '';
  let htmlErr = null;
  const page = options?.page || null;
  try {
    const html = typeof options?.fetchHtml === 'function'
      ? await options.fetchHtml(origin)
      : await request(origin + '/');
    const parsed = extractCsrfTokenFromHtml(html);
    if (parsed.hasConfig) {
      hasConfig = true;
      token = parsed.token;
    }
  } catch (err) {
    htmlErr = err;
  }

  if (token) {
    return { origin, token, source: 'html_app_config', hasConfig: true };
  }

  if (page && page.webSocketDebuggerUrl) {
    const cdpCfg = await extractAppConfigViaCdp(page);
    if (cdpCfg && cdpCfg.hasConfig) {
      hasConfig = true;
      if (typeof cdpCfg.csrfToken === 'string' && cdpCfg.csrfToken.trim()) {
        token = cdpCfg.csrfToken.trim();
        return { origin, token, source: 'cdp_app_config', hasConfig: true };
      }
    }
  }

  const daemonToken = resolveDaemonHubCsrfToken(origin, options);
  if (daemonToken) {
    return { origin, token: daemonToken, source: 'daemon_hub', hasConfig: true };
  }

  if (!hasConfig && htmlErr) {
    throw htmlErr;
  }
  if (!hasConfig) {
    throw new Error('Antigravity 本地连接信息尚未就绪，请稍后重试');
  }
  throw new Error('Antigravity 本地鉴权信息尚未就绪，请稍后重试');
}

/**
 * 解析并缓存或实时提取指定本地页面原点的 CSRF Token 并构造 RPC 客户端。
 */
async function connectOrigin(rawOrigin, page = null, origins = null, extraMeta = {}, options = {}) {
  const { origin, token } = await resolveOriginCsrfToken(rawOrigin, {
    ...(options && typeof options === 'object' ? options : {}),
    page
  });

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
    return connectOrigin(explicitOrigin, null, [explicitOrigin], {}, options);
  }
  const { port, page, pages } = await discoverAntigravityCdp(options);
  const origins = Array.from(
    new Set((Array.isArray(pages) ? pages : [page]).map(item => normalizeLoopbackOrigin(item?.url)).filter(Boolean))
  );
  const targetOrigin = normalizeLoopbackOrigin(page.url);
  return connectOrigin(targetOrigin, page, origins, { port, pages }, options);
}

module.exports = {
  connect,
  connectOrigin,
  resolveOriginCsrfToken,
  resolveAuthBootstrapCsrfToken,
  resolveDaemonHubCsrfToken,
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

  norm = replaceUniqueAnchor(norm, oldConnectBlock, newConnectBlock, 'local-api:connect-block');
  return Buffer.from(norm.replace(/\n/g, newline), 'utf8');
}

function patchContextMeterStorage(raw) {
  const text = Buffer.isBuffer(raw) ? raw.toString('utf8') : String(raw);
  const newline = text.includes('\r\n') ? '\r\n' : '\n';
  let norm = text.replace(/\r\n/g, '\n');

  const oldQuarantine = `    let quarantinePath = null;
    if (options.quarantineCorrupt !== false) {
      try {
        const stamp = new Date().toISOString().replace(/[:.]/g, '-');
        quarantinePath = resolved.replace(/\\.json$/i, '') + \`.corrupt.\${stamp}.json\`;
        fsImpl.copyFileSync(resolved, quarantinePath);
      } catch {}
    }`;

  const newQuarantine = `    let quarantinePath = null;
    if (options.quarantineCorrupt !== false) {
      try {
        quarantinePath = resolved.replace(/\\.json$/i, '') + '.corrupt.bak.json';
        let shouldCopy = true;
        if (typeof fsImpl.statSync === 'function' && fsImpl.existsSync(quarantinePath)) {
          try {
            const srcSt = fsImpl.statSync(resolved);
            const qSt = fsImpl.statSync(quarantinePath);
            if (srcSt && qSt && srcSt.size === qSt.size && Number(qSt.mtimeMs) >= Number(srcSt.mtimeMs)) {
              shouldCopy = false;
            }
          } catch {}
        }
        if (shouldCopy) {
          fsImpl.copyFileSync(resolved, quarantinePath);
        }
      } catch {}
    }`;

  norm = replaceUniqueAnchor(norm, oldQuarantine, newQuarantine, 'meter-storage:bounded-quarantine');
  return Buffer.from(norm.replace(/\n/g, newline), 'utf8');
}

function patchContextModulesConfig(raw) {
  const text = Buffer.isBuffer(raw) ? raw.toString('utf8') : String(raw);
  const newline = text.includes('\r\n') ? '\r\n' : '\n';
  let norm = text.replace(/\r\n/g, '\n');

  const oldCorruptBak = 'const bakPath = `${cfgPath}.corrupt.${Date.now()}.bak`;';
  if (countOccurrences(norm, oldCorruptBak) !== 2) {
    throw new Error(`Anchor modules-config:corrupt-bak expected 2 matches, found ${countOccurrences(norm, oldCorruptBak)}`);
  }
  norm = norm.replaceAll(oldCorruptBak, 'const bakPath = `${cfgPath}.corrupt.bak`;');
  return Buffer.from(norm.replace(/\n/g, newline), 'utf8');
}

function patchContextMeterCollector(raw) {
  const text = Buffer.isBuffer(raw) ? raw.toString('utf8') : String(raw);
  const newline = text.includes('\r\n') ? '\r\n' : '\n';
  let norm = text.replace(/\r\n/g, '\n');

  norm = replaceUniqueAnchor(
    norm,
    "const { normalizeLoopbackOrigin } = require('./local-api');\n",
    "const { normalizeLoopbackOrigin, resolveOriginCsrfToken } = require('./local-api');\n",
    'meter-collector:import-resolveOriginCsrfToken',
  );

  const oldCollectAuth = `      let token = !options.force ? csrfTokenByOrigin.get(origin) : null;
      if (!token) {
        const html = await request(origin, null, null, null, signal);
        if (isSuperseded()) return { version: PROJECT_VERSION, conversation: id, abortedStale: true, scannedAt: Date.now(), errors: [] };
        token = JSON.parse(html.match(/window.__APP_CONFIG__ = (.*?);/)[1]).csrfToken;
        csrfTokenByOrigin.set(origin, token);
      }
      const call = async (method, body) => {
        try {
          return await request(origin, method, body, token, signal);
        } catch (err) {
          if (err && /HTTP 40[13]/.test(String(err.message || '')) && !signal?.aborted) {
            csrfTokenByOrigin.delete(origin);
            const html = await request(origin, null, null, null, signal);
            token = JSON.parse(html.match(/window.__APP_CONFIG__ = (.*?);/)[1]).csrfToken;
            csrfTokenByOrigin.set(origin, token);
            return await request(origin, method, body, token, signal);
          }
          throw err;
        }
      };`;

  const newCollectAuth = `      const resolveToken = async () => {
        const resolved = await resolveOriginCsrfToken(origin, {
          fetchHtml: () => request(origin, null, null, null, signal),
          ...(options.authBootstrap !== undefined ? { authBootstrap: options.authBootstrap } : {}),
          ...(options.daemonDir !== undefined ? { daemonDir: options.daemonDir } : {}),
          ...(options.homeDir !== undefined ? { homeDir: options.homeDir } : {}),
          ...(options.isPidAlive !== undefined ? { isPidAlive: options.isPidAlive } : {})
        });
        return resolved.token;
      };
      let token = !options.force ? csrfTokenByOrigin.get(origin) : null;
      if (!token) {
        token = await resolveToken();
        if (isSuperseded()) return { version: PROJECT_VERSION, conversation: id, abortedStale: true, scannedAt: Date.now(), errors: [] };
        csrfTokenByOrigin.set(origin, token);
      }
      const call = async (method, body) => {
        try {
          return await request(origin, method, body, token, signal);
        } catch (err) {
          if (err && /HTTP 40[13]/.test(String(err.message || '')) && !signal?.aborted) {
            csrfTokenByOrigin.delete(origin);
            token = await resolveToken();
            csrfTokenByOrigin.set(origin, token);
            return await request(origin, method, body, token, signal);
          }
          throw err;
        }
      };`;

  norm = replaceUniqueAnchor(norm, oldCollectAuth, newCollectAuth, 'meter-collector:collect-auth');

  norm = replaceUniqueAnchor(
    norm,
    "        const connector = typeof options.connect === 'function' ? options.connect : require('./local-api').connect;\n        const api = await connector(options.origin ? { origin: options.origin } : undefined);\n",
    "        const connector = typeof options.connect === 'function' ? options.connect : require('./local-api').connect;\n        const connectOpts = {\n          ...(options.origin ? { origin: options.origin } : {}),\n          ...(options.authBootstrap !== undefined ? { authBootstrap: options.authBootstrap } : {}),\n          ...(options.daemonDir !== undefined ? { daemonDir: options.daemonDir } : {}),\n          ...(options.homeDir !== undefined ? { homeDir: options.homeDir } : {}),\n          ...(options.isPidAlive !== undefined ? { isPidAlive: options.isPidAlive } : {})\n        };\n        const api = await connector(Object.keys(connectOpts).length ? connectOpts : undefined);\n",
    'meter-collector:quota-connect',
  );

  norm = replaceUniqueAnchor(
    norm,
    "    const { connect } = require('./local-api');\n    const api = await connect(options.origin ? { origin: options.origin } : undefined);\n",
    "    const { connect } = require('./local-api');\n    const connectOpts = {\n      ...(options.origin ? { origin: options.origin } : {}),\n      ...(options.authBootstrap !== undefined ? { authBootstrap: options.authBootstrap } : {}),\n      ...(options.daemonDir !== undefined ? { daemonDir: options.daemonDir } : {}),\n      ...(options.homeDir !== undefined ? { homeDir: options.homeDir } : {}),\n      ...(options.isPidAlive !== undefined ? { isPidAlive: options.isPidAlive } : {})\n    };\n    const api = await connectorOrConnect(connect, connectOpts);\n".replace(
      'const api = await connectorOrConnect(connect, connectOpts);',
      'const api = await connect(Object.keys(connectOpts).length ? connectOpts : undefined);',
    ),
    'meter-collector:status-connect',
  );

  const oldLedgerPathFn = `function getPricingLedgerPath(overridePathOrDir) {
  if (overridePathOrDir) {
    if (overridePathOrDir.endsWith('.json')) return overridePathOrDir;
    return path.join(overridePathOrDir, 'pricing_ledger_v1.json');
  }
  if (process.env.AG_DIR) {
    return path.join(process.env.AG_DIR, 'pricing_ledger_v1.json');
  }
  const home = process.env.USERPROFILE || os.homedir();
  return path.join(home, '.gemini', 'antigravity', 'pricing_ledger_v1.json');
}`;

  const newLedgerPathFn = `function resolveMeterAddonDataDir(overridePathOrDir) {
  if (overridePathOrDir && String(overridePathOrDir).endsWith('.json')) {
    return overridePathOrDir;
  }
  const home = process.env.USERPROFILE || os.homedir();
  const defaultAgDir = path.join(home, '.gemini', 'antigravity');
  if (overridePathOrDir) {
    const normOverride = path.resolve(overridePathOrDir);
    const normDefault = path.resolve(defaultAgDir);
    const isDefaultHost = process.platform === 'win32'
      ? normOverride.toLowerCase() === normDefault.toLowerCase()
      : normOverride === normDefault;
    if (!isDefaultHost || process.env.AG_DIR) {
      return overridePathOrDir;
    }
  } else if (process.env.AG_DIR) {
    return process.env.AG_DIR;
  }
  if (process.platform === 'win32') {
    try {
      const { getStateDir } = require('./asar-engine');
      if (typeof getStateDir === 'function') {
        return getStateDir();
      }
    } catch {}
  }
  return defaultAgDir;
}

function getPricingLedgerPath(overridePathOrDir) {
  const target = resolveMeterAddonDataDir(overridePathOrDir);
  if (String(target).endsWith('.json')) return target;
  return path.join(target, 'pricing_ledger_v1.json');
}`;

  norm = replaceUniqueAnchor(norm, oldLedgerPathFn, newLedgerPathFn, 'meter-collector:ledger-state-dir');

  const oldRollingBak = `  // 正常落盘数据建立自动滚动备份，供损坏时恢复
  if (!readRes.corrupted) {
    try {
      if (!fsImpl.existsSync(bakPath) || Math.random() < 0.1) {
        fsImpl.copyFileSync(p, bakPath);
      }
    } catch { }
  }`;

  const newRollingBak = `  // 正常落盘数据建立自动滚动备份，供损坏时恢复（同目录临时文件 + rename 原子替换）
  if (!readRes.corrupted) {
    try {
      if (!fsImpl.existsSync(bakPath) || Math.random() < 0.1) {
        if (typeof fsImpl.renameSync === 'function') {
          const tmpBak = \`\${bakPath}.\${process.pid}.\${Date.now()}.tmp\`;
          try {
            fsImpl.copyFileSync(p, tmpBak);
            fsImpl.renameSync(tmpBak, bakPath);
          } catch (bakErr) {
            try { if (fsImpl.existsSync(tmpBak)) fsImpl.unlinkSync(tmpBak); } catch {}
            throw bakErr;
          }
        } else {
          fsImpl.copyFileSync(p, bakPath);
        }
      }
    } catch { }
  }`;

  norm = replaceUniqueAnchor(norm, oldRollingBak, newRollingBak, 'meter-collector:atomic-rolling-bak');

  const oldRepairKeepaliveEmail = `      // 显式保留用户/实验硬绑定的账号记录（keepalive / explicit email），其余均依据权威时间戳严格复核
      if (copy.isKeepalive && curScope && copy.accountAttributionConfidence === 'keepalive_bound') {
        copy.attributionRepairVersion = CURRENT_ATTRIBUTION_REPAIR_VERSION;
        nextCalls[k] = copy;
        continue;
      }
      if (copy.accountEmail && typeof copy.accountEmail === 'string' && copy.accountEmail.includes('@')) {
        copy.accountScopeKey = buildAccountScopeKey(copy.accountEmail);
        copy.accountAttributionConfidence = 'explicit_account_email';
        copy.accountAttributionEvidence = copy.accountAttributionEvidence || 'call_account_email';
        delete copy.unattributedReason;
        copy.attributionRepairVersion = CURRENT_ATTRIBUTION_REPAIR_VERSION;
        nextCalls[k] = copy;
        if (curScope !== copy.accountScopeKey) updatedCount++;
        continue;
      }`;

  const newRepairKeepaliveEmail = `      // 显式保留用户/实验硬绑定的账号记录（keepalive / explicit email），其余均依据权威时间戳严格复核
      if (copy.isKeepalive && curScope && copy.accountAttributionConfidence === 'keepalive_bound') {
        if (rec.attributionRepairVersion !== CURRENT_ATTRIBUTION_REPAIR_VERSION) updatedCount++;
        copy.attributionRepairVersion = CURRENT_ATTRIBUTION_REPAIR_VERSION;
        nextCalls[k] = copy;
        continue;
      }
      if (copy.accountEmail && typeof copy.accountEmail === 'string' && copy.accountEmail.includes('@')) {
        copy.accountScopeKey = buildAccountScopeKey(copy.accountEmail);
        copy.accountAttributionConfidence = 'explicit_account_email';
        copy.accountAttributionEvidence = copy.accountAttributionEvidence || 'call_account_email';
        delete copy.unattributedReason;
        if (curScope !== copy.accountScopeKey || rec.attributionRepairVersion !== CURRENT_ATTRIBUTION_REPAIR_VERSION) updatedCount++;
        copy.attributionRepairVersion = CURRENT_ATTRIBUTION_REPAIR_VERSION;
        nextCalls[k] = copy;
        continue;
      }`;

  norm = replaceUniqueAnchor(norm, oldRepairKeepaliveEmail, newRepairKeepaliveEmail, 'meter-collector:elv89-version-persist');

  const oldElv89Backup = `    const after = summarizeCounts(nextCalls);
    let backupPath = null;
    if (!dryRun && fs.existsSync(resolvedLedgerPath)) {
      const tsTag = backupSuffix || \`\${Date.now()}\`;
      backupPath = \`\${resolvedLedgerPath}.bak-pre-elv89-\${tsTag}\`;
      fs.copyFileSync(resolvedLedgerPath, backupPath);
    }

    if (!dryRun && (updatedCount > 0 || force)) {`;

  const newElv89Backup = `    const after = summarizeCounts(nextCalls);
    let backupPath = null;

    if (!dryRun && (updatedCount > 0 || force)) {
      if (fs.existsSync(resolvedLedgerPath)) {
        backupPath = backupSuffix
          ? \`\${resolvedLedgerPath}.bak-pre-elv89-\${backupSuffix}\`
          : \`\${resolvedLedgerPath}.bak-pre-elv89.json\`;
        const tmpElvBak = \`\${backupPath}.\${process.pid}.\${Date.now()}.tmp\`;
        try {
          fs.copyFileSync(resolvedLedgerPath, tmpElvBak);
          fs.renameSync(tmpElvBak, backupPath);
        } catch {
          try { if (fs.existsSync(tmpElvBak)) fs.unlinkSync(tmpElvBak); } catch {}
          fs.copyFileSync(resolvedLedgerPath, backupPath);
        }
      }`;

  norm = replaceUniqueAnchor(norm, oldElv89Backup, newElv89Backup, 'meter-collector:elv89-bounded-backup');

  const oldCustomPlanPath = `function getCustomPlanPath(overridePathOrDir) {
  if (overridePathOrDir) {
    if (overridePathOrDir.endsWith('.json')) return overridePathOrDir;
    return path.join(overridePathOrDir, 'custom_plan_v1.json');
  }
  if (process.env.AG_DIR) {
    return path.join(process.env.AG_DIR, 'custom_plan_v1.json');
  }
  const home = process.env.USERPROFILE || os.homedir();
  return path.join(home, '.gemini', 'antigravity', 'custom_plan_v1.json');
}`;

  const newCustomPlanPath = `function getCustomPlanPath(overridePathOrDir) {
  const target = resolveMeterAddonDataDir(overridePathOrDir);
  if (String(target).endsWith('.json')) return target;
  return path.join(target, 'custom_plan_v1.json');
}`;

  norm = replaceUniqueAnchor(norm, oldCustomPlanPath, newCustomPlanPath, 'meter-collector:custom-plan-state-dir');

  norm = replaceUniqueAnchor(
    norm,
    "    const home = process.env.USERPROFILE || os.homedir();\n    const agDir = targetDir && !targetDir.endsWith('.json') ? targetDir : (process.env.AG_DIR || path.join(home, '.gemini', 'antigravity'));\n    const archivePathV2 = path.join(agDir, 'token_usage_archive_v2.json');\n",
    "    const archiveDir = resolveMeterAddonDataDir(targetDir && !targetDir.endsWith('.json') ? targetDir : null);\n    const archivePathV2 = path.join(archiveDir, 'token_usage_archive_v2.json');\n",
    'meter-collector:custom-plan-archive-dir',
  );

  norm = replaceUniqueAnchor(
    norm,
    "  const archivePathV1 = path.join(agDir, 'token_usage_archive_v1.json');\n  const archivePathV2 = path.join(agDir, 'token_usage_archive_v2.json');\n",
    "  const archiveDir = options.agDir ? agDir : resolveMeterAddonDataDir(agDir);\n  const archivePathV1 = path.join(archiveDir, 'token_usage_archive_v1.json');\n  const archivePathV2 = path.join(archiveDir, 'token_usage_archive_v2.json');\n",
    'meter-collector:history-archive-dir',
  );

  norm = replaceUniqueAnchor(
    norm,
    "  const bakPathV1 = path.join(agDir, 'token_usage_archive_v1.bak.json');\n",
    "  const bakPathV1 = path.join(archiveDir, 'token_usage_archive_v1.bak.json');\n",
    'meter-collector:history-archive-bak-v1',
  );

  norm = replaceUniqueAnchor(
    norm,
    "  const bakPathV2 = path.join(agDir, 'token_usage_archive_v2.bak.json');\n",
    "  const bakPathV2 = path.join(archiveDir, 'token_usage_archive_v2.bak.json');\n",
    'meter-collector:history-archive-bak-v2',
  );

  const oldNeedsRepair = `      const preRepairCalls = (loadPricingLedger(agDir).calls || {});
      const needsAttributionRepair = Object.values(preRepairCalls).some(rec =>
        rec &&
        typeof rec === 'object' &&
        rec.attributionRepairVersion !== CURRENT_ATTRIBUTION_REPAIR_VERSION &&
        isValidAccountScopeKey(rec.accountScopeKey) &&
        rec.accountAttributionConfidence !== 'unattributed'
      );`;

  const newNeedsRepair = `      const preRepairCalls = (loadPricingLedger(agDir).calls || {});
      const nowRepairCheckMs = Date.now();
      const needsAttributionRepair = Object.values(preRepairCalls).some(rec => {
        if (!rec || typeof rec !== 'object') return false;
        if (rec.attributionRepairVersion === CURRENT_ATTRIBUTION_REPAIR_VERSION) return false;
        if (!isValidAccountScopeKey(rec.accountScopeKey) || rec.accountAttributionConfidence === 'unattributed') return false;
        if (rec.accountAttributionConfidence === 'live_confirmed_account') {
          const obsMs = Number(rec.liveObservedAtMs) || (rec.updatedAt ? Date.parse(rec.updatedAt) : NaN) || Number(rec.timestamp);
          if (Number.isFinite(obsMs) && (nowRepairCheckMs - obsMs) >= 0 && (nowRepairCheckMs - obsMs) < 180000) {
            return false;
          }
        }
        return true;
      });`;

  norm = replaceUniqueAnchor(norm, oldNeedsRepair, newNeedsRepair, 'meter-collector:skip-live-window-repair-check');

  return Buffer.from(norm.replace(/\n/g, newline), 'utf8');
}

function patchContextMeterCore(raw) {
  const text = Buffer.isBuffer(raw) ? raw.toString('utf8') : String(raw);
  const newline = text.includes('\r\n') ? '\r\n' : '\n';
  let norm = text.replace(/\r\n/g, '\n');

  norm = replaceUniqueAnchor(
    norm,
    `    if (s.includes('carbon') || s.includes('gemini-4-carbon') || s.includes('m670')) {
      return 'gemini-4-carbon';
    }
    // 优先匹配 Argon / Orchestrator (Argon)，允许裸 gemini-pro-orchestrator 与已知变体但不吞并未知后缀
    if (s.includes('argon') || s.includes('gemini-4-argon') || s.includes('m668') || /\\bgemini-pro-orchestrator(?:-(?:argon|g1(?:-pro)?))?(?![a-z0-9-])/.test(s)) {
      return 'gemini-4-argon';
    }
    if (s.includes('hydrogen') || s.includes('gemini-4-hydrogen')) {
      return 'gemini-4-hydrogen';
    }`,
    `    if (s.includes('neon') || s.includes('gemini-4-neon')) {
      return 'gemini-4-neon';
    }
    if (s.includes('helium') || s.includes('gemini-helium')) {
      return 'gemini-helium';
    }
    if (s.includes('carbon') || s.includes('gemini-4-carbon') || s.includes('m670')) {
      return 'gemini-4-carbon';
    }
    // 优先匹配 Argon / Orchestrator (Argon)，允许裸 gemini-pro-orchestrator 与已知变体但不吞并未知后缀
    if (s.includes('argon') || s.includes('gemini-4-argon') || s.includes('m668') || /\\bgemini-pro-orchestrator(?:-(?:argon|g1(?:-pro)?))?(?![a-z0-9-])/.test(s)) {
      return 'gemini-4-argon';
    }
    if (s.includes('hydrogen') || s.includes('gemini-4-hydrogen')) {
      return 'gemini-4-hydrogen';
    }
    if (s.includes('orchestrator') && s.includes('gemini pro')) {
      return 'gemini-4-carbon';
    }`,
    'meter-core:pool-key-neon-helium',
  );

  norm = replaceUniqueAnchor(
    norm,
    `    if (pk === 'gemini-4-argon') return 'shared_gemini_argon';
    if (pk === 'gemini-4-carbon') return 'shared_gemini_carbon';
    return pk && pk !== 'unknown' ? \`shared_\${pk}\` : 'unknown';`,
    `    if (pk === 'gemini-4-argon') return 'shared_gemini_argon';
    if (pk === 'gemini-4-carbon') return 'shared_gemini_carbon';
    if (pk === 'gemini-4-neon') return 'shared_gemini_neon';
    if (pk === 'gemini-helium') return 'shared_gemini_helium';
    return pk && pk !== 'unknown' ? \`shared_\${pk}\` : 'unknown';`,
    'meter-core:shared-group-neon-helium',
  );

  norm = replaceUniqueAnchor(
    norm,
    `  // 力度档位白名单（按长度降序排列，防止 Extra High / XHigh 被部分匹配为 High/Extra）
  const EFFORT_WHITELIST = ['Extra High', 'XHigh', 'Low', 'Medium', 'High', 'Extra', 'Minimal', 'Max'];
  // 预编译档位解析正则，避免 groupModelProduct 高频调用时重复编译 RegExp
  const EFFORT_REGEX_PARTS = EFFORT_WHITELIST.map(e => e.replace(/\\s+/g, '\\\\s+')).join('|');`,
    `  // 力度档位白名单（按长度降序排列，防止 Extra High / XHigh 被部分匹配为 High/Extra）
  const EFFORT_WHITELIST = ['Extra High', 'XHigh', 'Low', 'Medium', 'High', 'Extra', 'Minimal', 'Max'];
  const EFFORT_ZH_MAP = {
    '极高': 'XHigh',
    '極高': 'XHigh',
    '超高': 'XHigh',
    '最大': 'Max',
    '高': 'High',
    '中': 'Medium',
    '低': 'Low',
    '无': 'None',
    '無': 'None'
  };
  // 预编译档位解析正则，避免 groupModelProduct 高频调用时重复编译 RegExp
  const EFFORT_REGEX_PARTS = [...EFFORT_WHITELIST, 'None', ...Object.keys(EFFORT_ZH_MAP)].map(e => e.replace(/\\s+/g, '\\\\s+')).join('|');`,
    'meter-core:effort-zh-regex',
  );

  norm = replaceUniqueAnchor(
    norm,
    `  function normalizeEffortValue(raw) {
    if (typeof raw !== 'string') return null;
    const s = raw.trim().replace(/[_-]+/g, ' ').replace(/\\s+/g, ' ').toLowerCase();
    if (!s) return null;
    if (s === 'x high' || s === 'xhigh') return 'XHigh';`,
    `  function normalizeEffortValue(raw) {
    if (typeof raw !== 'string') return null;
    const s = raw.trim().replace(/[_-]+/g, ' ').replace(/\\s+/g, ' ').toLowerCase();
    if (!s) return null;
    if (EFFORT_ZH_MAP[s]) return EFFORT_ZH_MAP[s];
    if (s === 'none') return 'None';
    if (s === 'x high' || s === 'xhigh') return 'XHigh';`,
    'meter-core:normalize-effort-zh',
  );

  norm = replaceUniqueAnchor(
    norm,
    `    if (productLabel) {
      const mParen = productLabel.match(parenRe);`,
    `    if (productLabel) {
      productLabel = productLabel.replace(/\\s*[·•]\\s*\\d+(?:\\.\\d+)?[kKmM]\\s*$/, '').trim();
      const mParen = productLabel.match(parenRe);`,
    'meter-core:group-strip-context-suffix',
  );

  norm = replaceUniqueAnchor(
    norm,
    `      const tNorm = normalizeModelLookupName(targetStr);

      for (const pool of pools) {
        for (const m of pool.models) {
          const allIds = [...m.modelIds, ...m.aliases].map(x => x.toLowerCase());
          if (allIds.some(id => id === tLower || id.replace(/^model_/, '') === tStripped)) {
            return { pool, model: m };
          }
          if (tNorm && normalizeModelLookupName(m.productLabel) === tNorm) {
            return { pool, model: m };
          }
        }
      }
      const fallbackGroup = getSharedQuotaGroupKey(targetInput);
      const byGroup = pools.find(p => p.poolKey === fallbackGroup);
      if (byGroup) {
        return { pool: byGroup, model: byGroup.models[0] || null };
      }
      return { pool: null, model: null };`,
    `      const tNorm = normalizeModelLookupName(targetStr);
      const targetGroup = groupModelProduct(targetInput);
      const tProdKey = String(targetInput?.productKey || targetGroup?.productKey || '').trim().toLowerCase();
      const tGroupNorm = normalizeModelLookupName(targetGroup?.productLabel || '');

      for (const pool of pools) {
        for (const m of pool.models) {
          const allIds = [...m.modelIds, ...m.aliases].map(x => x.toLowerCase());
          if (allIds.some(id => id === tLower || id.replace(/^model_/, '') === tStripped)) {
            return { pool, model: m };
          }
          if (tProdKey && m.productKey && String(m.productKey).toLowerCase() === tProdKey) {
            return { pool, model: m };
          }
          const mNorm = normalizeModelLookupName(m.productLabel);
          if (mNorm && ((tNorm && mNorm === tNorm) || (tGroupNorm && mNorm === tGroupNorm))) {
            return { pool, model: m };
          }
        }
      }
      const fallbackGroup = getSharedQuotaGroupKey(targetInput);
      const byGroup = pools.find(p => p.poolKey === fallbackGroup);
      if (byGroup) {
        return { pool: byGroup, model: byGroup.models[0] || null };
      }
      if (typeof fallbackGroup === 'string' && fallbackGroup.startsWith('shared_gemini_')) {
        const geminiPools = pools.filter(p => String(p.poolKey || '').startsWith('shared_gemini_') || /\\bgemini\\b/i.test(String(p.title || '')));
        if (geminiPools.length === 1) {
          return { pool: geminiPools[0], model: geminiPools[0].models[0] || null };
        }
      }
      return { pool: null, model: null };`,
    'meter-core:unified-gemini-pool-fallback',
  );

  return Buffer.from(norm.replace(/\n/g, newline), 'utf8');
}

function patchContextMeterRenderer(raw) {
  const text = Buffer.isBuffer(raw) ? raw.toString('utf8') : String(raw);
  const newline = text.includes('\r\n') ? '\r\n' : '\n';
  let norm = text.replace(/\r\n/g, '\n');

  norm = replaceUniqueAnchor(
    norm,
    "      const csrf = window.__APP_CONFIG__?.csrfToken; if (!csrf) throw new Error('后台尚未就绪');\n",
    "      let csrf = window.__APP_CONFIG__?.csrfToken || ''; if (!csrf) { try { csrf = window.localStorage?.getItem('agy_session_csrf_token') || ''; } catch {} } if (!csrf) throw new Error('后台尚未就绪');\n",
    'meter-renderer:requestPoll-csrf',
  );

  norm = replaceUniqueAnchor(
    norm,
    "    const csrf = typeof window !== 'undefined' ? window.__APP_CONFIG__?.csrfToken : null;\n",
    "    let csrf = typeof window !== 'undefined' ? (window.__APP_CONFIG__?.csrfToken || '') : '';\n    if (!csrf && typeof window !== 'undefined') { try { csrf = window.localStorage?.getItem('agy_session_csrf_token') || ''; } catch {} }\n",
    'meter-renderer:fetchAvailableModels-csrf',
  );

  // Trim the Config tab down to the standalone Auto Chinese Title controls while keeping all DOM IDs intact for scripts.
  norm = replaceUniqueAnchor(
    norm,
    "    .ctx-settings-card-actions{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:2px}\n",
    "    .ctx-settings-card-actions{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:2px}\n" +
    "    #enhance-preset-card,#client-brand-lang-card,#proxy-notun-drawer,.tech-drawer:has(#btn-toggle-colors),#enhance-prompt-card .ctx-plain-help,#enhance-prompt-badge,#enhance-prompt-card .ctx-enhance-stat:has(#enhance-stat-prompt),#enhance-prompt-card .ctx-enhance-stat:has(#enhance-stat-slots),#enhance-tier-grid,#enhance-tier-matrix,#enhance-hallucination-note,#enhance-details-drawer{display:none!important}\n",
    'meter-renderer:settings-title-only-css',
  );

  norm = replaceUniqueAnchor(
    norm,
    `          <div id="enhance-global-result-actions" class="unlock-result-actions" hidden>
            <button id="btn-enhance-restart-ls" class="unlock-btn unlock-btn-secondary" type="button"
              data-i18n="enhance.btn.restartLs">重启语言服务</button>
            <button id="btn-enhance-restart-host" class="unlock-btn unlock-btn-primary" type="button"
              data-i18n="models.restartBtn">重启客户端使设置生效</button>
          </div>`,
    `          <div id="enhance-global-result-actions" class="unlock-result-actions" hidden>
            <button id="btn-enhance-restart-host" class="unlock-btn unlock-btn-primary" type="button"
              data-i18n="models.restartBtn">重启客户端使设置生效</button>
          </div>`,
    'meter-renderer:move-restart-ls-source',
  );

  norm = replaceUniqueAnchor(
    norm,
    `        <div class="ctx-settings-card-actions">
          <button id="btn-enhance-apply-prompt" class="unlock-btn unlock-btn-primary" type="button"
            data-i18n="enhance.btn.applyPrompt">应用提示词与标题设置</button>
          <button id="btn-enhance-refresh" class="unlock-btn unlock-btn-secondary" type="button"
            data-i18n="models.btn.refreshStatus">刷新状态</button>
        </div>`,
    `        <div class="ctx-settings-card-actions">
          <button id="btn-enhance-apply-prompt" class="unlock-btn unlock-btn-primary" type="button"
            data-i18n="enhance.btn.applyPrompt">应用中文标题设置</button>
          <button id="btn-enhance-restart-ls" class="unlock-btn unlock-btn-secondary" type="button"
            data-i18n="enhance.btn.restartLs">重启语言服务</button>
          <button id="btn-enhance-refresh" class="unlock-btn unlock-btn-secondary" type="button"
            data-i18n="models.btn.refreshStatus">刷新状态</button>
        </div>`,
    'meter-renderer:move-restart-ls-target',
  );

  norm = replaceUniqueAnchor(
    norm,
    "      'enhance.prompt.title': { 'zh-CN': '🧠 回答与工具使用规则', 'zh-TW': '🧠 回答與工具使用規則', en: '🧠 Response & Tool Usage Rules' },\n",
    "      'enhance.prompt.title': { 'zh-CN': '💬 自动中文会话标题', 'zh-TW': '💬 自動中文工作階段標題', en: '💬 Auto Chinese Chat Titles' },\n",
    'meter-renderer:title-only-card-heading',
  );

  norm = replaceUniqueAnchor(
    norm,
    "      'enhance.btn.applyPrompt': { 'zh-CN': '应用提示词与标题设置', 'zh-TW': '套用提示詞與標題設定', en: 'Apply Prompt & Title Settings' },\n" +
    "      'enhance.btn.applyPromptBusy': { 'zh-CN': '正在写入提示词…', 'zh-TW': '正在寫入提示詞…', en: 'Writing prompt settings…' },\n",
    "      'enhance.btn.applyPrompt': { 'zh-CN': '应用中文标题设置', 'zh-TW': '套用中文標題設定', en: 'Apply Chinese Title Setting' },\n" +
    "      'enhance.btn.applyPromptBusy': { 'zh-CN': '正在写入中文标题设置…', 'zh-TW': '正在寫入中文標題設定…', en: 'Writing Chinese title setting…' },\n",
    'meter-renderer:title-only-apply-labels',
  );

  norm = replaceUniqueAnchor(
    norm,
    "      'enhance.result.appliedNeedRestartLs': { 'zh-CN': '✔ 提示词与标题配置已保存并写入磁盘（{tier} / 中文标题：{title}）。需重启后台语言服务或重开客户端以加载新指令；标题实际效果由模型生成，不保证必定中文。', 'zh-TW': '✔ 提示詞與標題設定已儲存並寫入磁碟（{tier} / 中文標題：{title}）。需重啟後台語言服務或重開用戶端以載入新指令；標題實際效果由模型生成，不保證必定中文。', en: '✔ Prompt & title settings written & saved ({tier} / Title: {title}). Language server or client restart required to reload. Title output depends on model.' },\n" +
    "      'enhance.result.alreadyApplied': { 'zh-CN': '✔ 当前已是目标状态（{tier} / 中文标题：{title}），配置已确认保存，无需重复写入或重启。', 'zh-TW': '✔ 目前已是目標狀態（{tier} / 中文標題：{title}），設定已確認儲存，無需重複寫入或重啟。', en: '✔ Already at target state ({tier} / Title: {title}). Settings verified and saved; no write or restart needed.' },\n",
    "      'enhance.result.appliedNeedRestartLs': { 'zh-CN': '✔ 自动中文标题配置已写入磁盘（{title}）。请点击「重启语言服务」或重开客户端以生效。', 'zh-TW': '✔ 自動中文標題設定已寫入磁碟（{title}）。請點擊「重啟語言服務」或重開用戶端以生效。', en: '✔ Chinese title setting written ({title}). Click Restart Language Server or reopen Antigravity.' },\n" +
    "      'enhance.result.alreadyApplied': { 'zh-CN': '✔ 自动中文标题已是目标状态（{title}），无需重复写入或重启。', 'zh-TW': '✔ 自動中文標題已是目標狀態（{title}），無需重複寫入或重啟。', en: '✔ Chinese title is already at target state ({title}); no write or restart needed.' },\n",
    'meter-renderer:title-only-result-labels',
  );

  norm = replaceUniqueAnchor(
    norm,
    `      const res = await invokeEnhanceApi('apply', {
        promptTier: submittedTier,
        chineseTitle: submittedTitle,
        restartLanguageServer: false
      });`,
    `      const res = await invokeEnhanceApi('apply', {
        chineseTitle: submittedTitle,
        restartLanguageServer: false
      });`,
    'meter-renderer:title-only-apply-payload',
  );

  norm = replaceUniqueAnchor(
    norm,
    `      if (!res || !res.ok) {
        const errPayload = res;
        showEnhanceResultBox(false, () => t('enhance.result.lsRestartFail', { err: resolveSettingsErrorText(errPayload, 'msg.unknownErr') }));
        return;
      }
      const killedCount = Array.isArray(res.killed) ? res.killed.length : (Number(res.killed) || 0);
      hasPendingLsReload = false;
      const hostRestartFlag = needsRestartAfterApply;
      showEnhanceResultBox(true, () => t('enhance.result.lsRestarted', { killed: killedCount }), { needsLsRestart: false, needsHostRestart: hostRestartFlag });
      await refreshEnhanceStatus(false);
    } catch (e) {
      const rawErr = e?.message;
      showEnhanceResultBox(false, () => t('enhance.result.lsRestartFail', { err: translateBackendText(rawErr) || t('msg.unknownErr') }));`,
    `      if (!res || !res.ok) {
        const errPayload = res;
        const resolveLsErr = () => t('enhance.result.lsRestartFail', { err: resolveSettingsErrorText(errPayload, 'msg.unknownErr') });
        showEnhancePromptResult(false, resolveLsErr);
        showEnhanceResultBox(false, resolveLsErr);
        return;
      }
      const killedCount = Array.isArray(res.killed) ? res.killed.length : (Number(res.killed) || 0);
      hasPendingLsReload = false;
      const hostRestartFlag = needsRestartAfterApply;
      const resolveLsOk = () => t('enhance.result.lsRestarted', { killed: killedCount });
      showEnhancePromptResult(true, resolveLsOk);
      showEnhanceResultBox(true, resolveLsOk, { needsLsRestart: false, needsHostRestart: hostRestartFlag });
      await refreshEnhanceStatus(false);
    } catch (e) {
      const rawErr = e?.message;
      const resolveLsCatchErr = () => t('enhance.result.lsRestartFail', { err: translateBackendText(rawErr) || t('msg.unknownErr') });
      showEnhancePromptResult(false, resolveLsCatchErr);
      showEnhanceResultBox(false, resolveLsCatchErr);`,
    'meter-renderer:restart-ls-prompt-result',
  );

  norm = replaceUniqueAnchor(
    norm,
    `    if (!trigger) return null;

    let effort = null;
    const effortEl = trigger.querySelector?.('[data-testid="model-selector-effort-option"]')
      || trigger.querySelector?.('[data-effort]');
    if (effortEl) {
      effort = effortEl.getAttribute?.('data-effort') || effortEl.textContent?.trim() || null;
    }

    const clone = trigger.cloneNode ? trigger.cloneNode(true) : trigger;
    const svgs = clone.querySelectorAll ? clone.querySelectorAll('svg, [aria-hidden="true"]') : [];
    if (svgs && svgs.forEach) svgs.forEach(s => s.remove());
    const rawText = (clone.textContent || '').trim();
    if (!rawText) return null;

    const effortCaseMap = {
      'extra high': 'Extra High',
      xhigh: 'XHigh',
      low: 'Low',
      medium: 'Medium',
      high: 'High',
      extra: 'Extra',
      minimal: 'Minimal',
      max: 'Max'
    };
    let baseText = rawText;
    const mParen = rawText.match(/^(.*?)\\s*\\((Extra High|XHigh|Low|Medium|High|Extra|Minimal|Max)\\)\\s*$/i);
    if (mParen) {
      baseText = mParen[1].trim() || rawText;
      if (!effort) effort = mParen[2];
    } else {
      const mTrail = rawText.match(/^(.*?)\\s+(Extra High|XHigh|Low|Medium|High|Minimal|Max)\\s*$/i);
      if (mTrail) {
        baseText = mTrail[1].trim() || rawText;
        if (!effort) effort = mTrail[2];
      }
    }
    const normEffort = effort ? (effortCaseMap[String(effort).trim().toLowerCase()] || effort) : null;
    const parenLabel = (normEffort && baseText && !baseText.includes('(')) ? \`\${baseText} (\${normEffort})\` : rawText;

    const configs = state.cascadeModelConfigs || state.scan?.cascadeModelConfigs || [];
    const resolveCand = (cand) => cand
      ? (resolveStableModelKeyClient(cand) || (typeof resolveStableModelId === 'function' ? resolveStableModelId(cand, configs) : null))
      : null;
    const stableId = resolveCand(parenLabel) || resolveCand(rawText) || resolveCand(baseText);`,
    `    if (!trigger) return null;
    if (trigger.getAttribute?.('data-model-selected') === 'false') return null;

    let effort = null;
    const effortEl = trigger.querySelector?.('[data-testid="model-selector-effort-option"]')
      || trigger.querySelector?.('[data-effort]');
    if (effortEl) {
      effort = effortEl.getAttribute?.('data-effort') || effortEl.textContent?.trim() || null;
    }

    const clone = trigger.cloneNode ? trigger.cloneNode(true) : trigger;
    const svgs = clone.querySelectorAll ? clone.querySelectorAll('svg, [aria-hidden="true"]') : [];
    if (svgs && svgs.forEach) svgs.forEach(s => s.remove());
    const rawText = (clone.textContent || '').trim();
    if (!rawText) return null;

    const cleanedText = rawText.replace(/\\s*[·•]\\s*\\d+(?:\\.\\d+)?[kKmM]\\s*$/, '').trim() || rawText;
    const effortCaseMap = {
      'extra high': 'Extra High',
      xhigh: 'XHigh',
      low: 'Low',
      medium: 'Medium',
      high: 'High',
      extra: 'Extra',
      minimal: 'Minimal',
      max: 'Max',
      none: 'None',
      '极高': 'XHigh',
      '極高': 'XHigh',
      '超高': 'XHigh',
      '最大': 'Max',
      '高': 'High',
      '中': 'Medium',
      '低': 'Low',
      '无': 'None',
      '無': 'None'
    };
    const effortPattern = 'Extra High|XHigh|Low|Medium|High|Extra|Minimal|Max|None|极高|極高|超高|最大|高|中|低|无|無';
    let baseText = cleanedText;
    const mParen = cleanedText.match(new RegExp(\`^(.*?)\\\\s*[\\\\(（](\${effortPattern})[\\\\)）]\\\\s*$\`, 'i'));
    if (mParen) {
      baseText = mParen[1].trim() || cleanedText;
      if (!effort) effort = mParen[2];
    } else {
      const mTrail = cleanedText.match(new RegExp(\`^(.*?)\\\\s+(\${effortPattern})\\\\s*$\`, 'i'));
      if (mTrail) {
        baseText = mTrail[1].trim() || cleanedText;
        if (!effort) effort = mTrail[2];
      }
    }
    const normEffort = effort ? (effortCaseMap[String(effort).trim().toLowerCase()] || effort) : null;
    const parenLabel = (normEffort && baseText && !baseText.includes('(')) ? \`\${baseText} (\${normEffort})\` : cleanedText;

    const configs = state.cascadeModelConfigs || state.scan?.cascadeModelConfigs || [];
    const resolveCand = (cand) => cand
      ? (resolveStableModelKeyClient(cand) || (typeof resolveStableModelId === 'function' ? resolveStableModelId(cand, configs) : null))
      : null;
    const altEffortLabels = (baseText && !baseText.includes('('))
      ? (normEffort === 'Extra' || normEffort === 'Extra High'
        ? [\`\${baseText} (XHigh)\`, \`\${baseText} (Extra High)\`, \`\${baseText} (Extra)\`]
        : (normEffort === 'XHigh' ? [\`\${baseText} (Extra High)\`, \`\${baseText} (Extra)\`] : []))
      : [];
    const exactConfigCandidates = Array.from(new Set([parenLabel, ...altEffortLabels, cleanedText, baseText].filter(Boolean)));
    let stableId = null;
    if (Array.isArray(configs) && configs.length > 0) {
      for (const cand of exactConfigCandidates) {
        const candLower = String(cand).trim().toLowerCase();
        const cfgHit = configs.filter(c => {
          const lbl = String(c?.label || '').trim().toLowerCase();
          const mId = String(c?.modelId || '').trim().toLowerCase();
          const alias = String(c?.modelOrAlias?.model || '').trim().toLowerCase();
          return lbl === candLower || mId === candLower || alias === candLower;
        });
        if (cfgHit.length === 1) {
          stableId = resolveCand(cand);
          break;
        }
      }
    }
    if (!stableId) {
      stableId = resolveCand(parenLabel) || resolveCand(cleanedText) || resolveCand(baseText);
    }`,
    'meter-renderer:host-selected-model-zh-effort',
  );

  norm = replaceUniqueAnchor(
    norm,
    `      // 2. 次级按共享额度池键归并当前账号目录内的模型
      if (!matchedPool && core?.getSharedQuotaGroupKey) {
        const probeInput = {
          modelId: membersList[0]?.modelId || product.productKey,
          label: product.productLabel || membersList[0]?.label || ''
        };
        const gKey = core.getSharedQuotaGroupKey(probeInput);
        if (gKey) {
          matchedPool = pools.find(p => p.poolKey === gKey) || null;
        }
      }`,
    `      // 2. 次级按共享额度池键归并当前账号目录内的模型
      if (!matchedPool && core?.getSharedQuotaGroupKey) {
        const probeInput = {
          modelId: membersList[0]?.modelId || product.productKey,
          label: product.productLabel || membersList[0]?.label || ''
        };
        const gKey = core.getSharedQuotaGroupKey(probeInput);
        if (gKey) {
          matchedPool = pools.find(p => p.poolKey === gKey) || null;
          if (!matchedPool && typeof gKey === 'string' && gKey.startsWith('shared_gemini_')) {
            const geminiPools = pools.filter(p => String(p.poolKey || '').startsWith('shared_gemini_') || /\\bgemini\\b/i.test(String(p.title || '')));
            if (geminiPools.length === 1) matchedPool = geminiPools[0];
          }
        }
      }`,
    'meter-renderer:product-quota-unified-gemini-fallback',
  );

  norm = replaceUniqueAnchor(
    norm,
    `          if (m.productKey && currentModelInput?.productKey && m.productKey === currentModelInput.productKey) {
            matchedPool = p;
            matchedModel = m;
            break;
          }
        }
        if (matchedPool) break;
      }
      if (!matchedPool && core?.getSharedQuotaGroupKey) {
        const gKey = core.getSharedQuotaGroupKey(currentModelInput);
        matchedPool = updatedPools.find(p => p.poolKey === gKey) || null;
        if (matchedPool) matchedModel = matchedPool.models?.[0] || null;
      }`,
    `          const derivedProdKey = currentModelInput?.productKey || (core?.groupModelProduct ? core.groupModelProduct(currentModelInput).productKey : '');
          if (m.productKey && derivedProdKey && m.productKey === derivedProdKey) {
            matchedPool = p;
            matchedModel = m;
            break;
          }
        }
        if (matchedPool) break;
      }
      if (!matchedPool && core?.getSharedQuotaGroupKey) {
        const gKey = core.getSharedQuotaGroupKey(currentModelInput);
        matchedPool = updatedPools.find(p => p.poolKey === gKey) || null;
        if (!matchedPool && typeof gKey === 'string' && gKey.startsWith('shared_gemini_')) {
          const geminiPools = updatedPools.filter(p => String(p.poolKey || '').startsWith('shared_gemini_') || /\\bgemini\\b/i.test(String(p.title || '')));
          if (geminiPools.length === 1) matchedPool = geminiPools[0];
        }
        if (matchedPool) matchedModel = matchedPool.models?.[0] || null;
      }`,
    'meter-renderer:quota-unified-gemini-fallback',
  );

  return Buffer.from(norm.replace(/\n/g, newline), 'utf8');
}

function patchContextMeterEnhance(raw) {
  const text = Buffer.isBuffer(raw) ? raw.toString('utf8') : String(raw);
  const newline = text.includes('\r\n') ? '\r\n' : '\n';
  let norm = text.replace(/\r\n/g, '\n');

  const oldWinTargets = `  const localAppData = options.localAppData || process.env.LOCALAPPDATA || path.join(home, 'AppData', 'Local');

  const desktopPath = path.join(localAppData, 'Programs', 'antigravity', 'resources', 'bin', 'language_server.exe');
  const standalonePath = resolveStandaloneAgyPath(localAppData, home, 'win32');
  const ideExtPath = path.join(localAppData, 'Programs', 'antigravity', 'resources', 'app', 'extensions', 'antigravity', 'bin', 'language_server_windows_x64.exe');`;

  const newWinTargets = `  const localAppData = options.localAppData || process.env.LOCALAPPDATA || path.join(home, 'AppData', 'Local');
  const useHostExecDir = !hasIsolationSignal && !options.localAppData && !options.homeDir &&
    process.platform === 'win32' && Boolean(process.versions && process.versions.electron && process.execPath);
  const hostExecDir = useHostExecDir ? path.dirname(process.execPath) : '';
  const hostDesktopPath = hostExecDir ? path.join(hostExecDir, 'resources', 'bin', 'language_server.exe') : '';
  const hostIdeExtPath = hostExecDir ? path.join(hostExecDir, 'resources', 'app', 'extensions', 'antigravity', 'bin', 'language_server_windows_x64.exe') : '';

  const desktopPath = (hostDesktopPath && fs.existsSync(hostDesktopPath))
    ? hostDesktopPath
    : path.join(localAppData, 'Programs', 'antigravity', 'resources', 'bin', 'language_server.exe');
  const standalonePath = resolveStandaloneAgyPath(localAppData, home, 'win32');
  const ideExtPath = (hostIdeExtPath && fs.existsSync(hostIdeExtPath))
    ? hostIdeExtPath
    : path.join(localAppData, 'Programs', 'antigravity', 'resources', 'app', 'extensions', 'antigravity', 'bin', 'language_server_windows_x64.exe');`;

  norm = replaceUniqueAnchor(norm, oldWinTargets, newWinTargets, 'meter-enhance:win-host-exec-path');
  return Buffer.from(norm.replace(/\n/g, newline), 'utf8');
}

function patchContextMeterUnlock(raw) {
  const text = Buffer.isBuffer(raw) ? raw.toString('utf8') : String(raw);
  const newline = text.includes('\r\n') ? '\r\n' : '\n';
  let norm = text.replace(/\r\n/g, '\n');

  const oldWinDetect = `  if (process.platform === 'win32') {
    const localAppData = process.env.LOCALAPPDATA || path.join(home, 'AppData', 'Local');
    const programFiles = process.env.ProgramFiles || 'C:\\\\Program Files';
    candidates.push(
      path.join(localAppData, 'Programs', 'antigravity', 'resources', 'bin', 'language_server.exe'),
      path.join(programFiles, 'antigravity', 'resources', 'bin', 'language_server.exe'),
      path.join(programFiles, 'Google Antigravity', 'resources', 'bin', 'language_server.exe')
    );`;

  const newWinDetect = `  if (process.platform === 'win32') {
    if (process.versions && process.versions.electron && process.execPath) {
      candidates.push(path.join(path.dirname(process.execPath), 'resources', 'bin', 'language_server.exe'));
    }
    const localAppData = process.env.LOCALAPPDATA || path.join(home, 'AppData', 'Local');
    const programFiles = process.env.ProgramFiles || 'C:\\\\Program Files';
    candidates.push(
      path.join(localAppData, 'Programs', 'antigravity', 'resources', 'bin', 'language_server.exe'),
      path.join(programFiles, 'antigravity', 'resources', 'bin', 'language_server.exe'),
      path.join(programFiles, 'Google Antigravity', 'resources', 'bin', 'language_server.exe')
    );`;

  norm = replaceUniqueAnchor(norm, oldWinDetect, newWinDetect, 'meter-context-unlock:win-host-exec-path');
  return Buffer.from(norm.replace(/\n/g, newline), 'utf8');
}

function detectHubLoadAnchor(utilsSource) {
  const explicitCandidates = [
    '    void loadHubWindowUrl(win, url, { skipBootstrapMint });',
    '    void win.loadURL(url);',
  ];
  for (const cand of explicitCandidates) {
    if (countOccurrences(utilsSource, cand) === 1) return cand;
  }
  const regex = /^    void (?:loadHubWindowUrl\(win,\s*url[^;\r\n]*\)|win\.loadURL\(url\));$/gm;
  const matches = utilsSource.match(regex) || [];
  if (matches.length === 1) return matches[0];
  return null;
}

function verifyContextQuotaMatchingBehavior(coreSrc, rendererSrc) {
  const coreMod = { exports: {} };
  vm.runInNewContext(
    coreSrc,
    {
      module: coreMod,
      exports: coreMod.exports,
      console: { log() {}, warn() {}, error() {} },
      Date,
      Math,
      RegExp,
      Object,
      Array,
      Map,
      Set,
      Number,
      String,
      Boolean,
      JSON,
      Intl,
      isNaN,
      parseFloat,
      parseInt,
    },
    { filename: 'dist/meter-core.js' },
  );
  const core = coreMod.exports;
  if (typeof core?.buildModelQuotaSnapshot !== 'function' || typeof core?.groupModelProduct !== 'function') {
    throw new Error('Context quota behavioral gate: patched meter-core.js missing exports');
  }

  const unifiedSnap = core.buildModelQuotaSnapshot({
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
  if (unifiedSnap.activeStatus !== 'available' || unifiedSnap.badge?.text !== '46%' || unifiedSnap.currentModel?.productLabel !== 'Gemini Neon') {
    throw new Error(`Context quota behavioral gate failed on meter-core.js: ${JSON.stringify({ status: unifiedSnap.activeStatus, badge: unifiedSnap.badge?.text, model: unifiedSnap.currentModel?.productLabel })}`);
  }

  const extractStart = rendererSrc.indexOf('  function extractHostSelectedModel() {');
  const extractEnd = rendererSrc.indexOf('\n  function buildInterceptorContext(', extractStart);
  const matchStart = rendererSrc.indexOf('    // 针对实时切换后的会话模型重新匹配池与模型');
  const matchEnd = rendererSrc.indexOf('\n    const lastOkMs = quotaState.lastSuccessAtMs', matchStart);
  if (extractStart < 0 || extractEnd <= extractStart || matchStart < 0 || matchEnd <= matchStart) {
    throw new Error('Context quota behavioral gate: meter-renderer.js extract/match slices missing');
  }
  const extractSrc = rendererSrc.slice(extractStart, extractEnd);
  const matchSrc = rendererSrc.slice(matchStart, matchEnd);
  const liveConfigs = [
    { label: 'Gemini Neon (XHigh)', modelId: 'gemini-4-neon-xhigh', modelOrAlias: { model: 'MODEL_PLACEHOLDER_M535' } },
    { label: 'Gemini Helium (XHigh)', modelId: 'gemini-helium-xhigh', modelOrAlias: { model: 'MODEL_PLACEHOLDER_M559' } },
    { label: 'Gemini Hydrogen (High)', modelId: 'gemini-4-hydrogen-high', modelOrAlias: { model: 'MODEL_PLACEHOLDER_M525' } },
  ];
  const runCase = (text, attrs = {}, pools = unifiedSnap.pools, configs = liveConfigs) => {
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
      resolveStableModelId: core.resolveStableModelId,
      resolveStableModelKeyClient: (x) => core.resolveStableModelId(x, configs),
      groupProductSafe: (x) => core.groupModelProduct(x),
      result: null,
    };
    vm.runInNewContext(`${extractSrc}\nresult = extractHostSelectedModel();`, eCtx, { filename: 'dist/meter-renderer-extract.js' });
    if (!eCtx.result) return { extracted: null, matchedPool: null, matchedModel: null };
    const mCtx = { currentModelInput: eCtx.result, updatedPools: pools, core, matchedPool: null, matchedModel: null };
    vm.runInNewContext(`${matchSrc}\nthis.matchedPool = matchedPool; this.matchedModel = matchedModel;`, mCtx, { filename: 'dist/meter-renderer-match.js' });
    return { extracted: eCtx.result, matchedPool: mCtx.matchedPool, matchedModel: mCtx.matchedModel };
  };

  const zhNeon = runCase('Gemini Neon 极高 · 1M');
  if (zhNeon.extracted?.modelId !== 'model_placeholder_m535' || zhNeon.matchedPool?.title !== 'Gemini Models' || zhNeon.matchedModel?.productLabel !== 'Gemini Neon') {
    throw new Error('Context quota behavioral gate failed on Gemini Neon 极高 · 1M');
  }
  const enExtra = runCase('Gemini Neon Extra');
  if (enExtra.extracted?.modelId !== 'model_placeholder_m535' || enExtra.matchedPool?.title !== 'Gemini Models') {
    throw new Error('Context quota behavioral gate failed on Gemini Neon Extra');
  }
  const zhHydro = runCase('Gemini Hydrogen 高', {}, unifiedSnap.pools, []);
  if (zhHydro.matchedPool?.title !== 'Gemini Models') {
    throw new Error('Context quota behavioral gate failed on unified Gemini Hydrogen 高');
  }
  const unselected = runCase('未选择模型', { 'data-model-selected': 'false' });
  if (unselected.extracted !== null) {
    throw new Error('Context quota behavioral gate failed on data-model-selected=false');
  }
  const splitNegative = runCase('Gemini Neon 极高', {}, [
    { poolKey: 'shared_gemini_carbon', title: 'Gemini Carbon', models: [] },
    { poolKey: 'shared_gemini_main', title: 'Gemini Hydrogen', models: [] },
  ], []);
  if (splitNegative.matchedPool !== null) {
    throw new Error('Context quota behavioral gate failed: split Gemini pools must fail closed');
  }
  const nonGeminiNegative = runCase('Mystery Model 高', {}, unifiedSnap.pools, []);
  if (nonGeminiNegative.matchedPool !== null) {
    throw new Error('Context quota behavioral gate failed: non-Gemini model fell into Gemini Models');
  }
}

async function applyContextViewerLayer({ hostVersion, origUtils, origPreload, stateRoot, stageDir }) {
  const installer = require(path.join(CONTEXT_DIR, 'modular-installer.js'));
  const currentAnchor = detectHubLoadAnchor(origUtils);
  if (!currentAnchor) {
    return { status: 'skipped', reason: 'Unable to find a unique hub window navigation anchor in dist/utils.js' };
  }

  const meter = installer.generateMeterUtilsCode();
  const edits = [
    ['"use strict";', '"use strict";\n' + meter.headerProxyHook],
    ['function setupNodeWrapper(env) {', 'function setupNodeWrapper(env) {' + meter.nodeWrapperHook],
    ["titleBarStyle: 'hidden',", "titleBarStyle: 'hidden'," + meter.menuBarOption],
    [currentAnchor, meter.windowLoadHook + currentAnchor],
    ['function createWindow(url, storageManager, options) {', 'function createWindow(url, storageManager, options) {' + meter.storageFallback],
    ['wins[0].focus();', 'wins[0].focus();' + meter.focusHook],
    ['createWindow(`${constants_1.WINDOW_ORIGIN}:${port}/`);', 'const _mWin = createWindow(`${constants_1.WINDOW_ORIGIN}:${port}/`);' + meter.createHook],
  ];

  let patchedUtils = origUtils;
  for (const [anchor, replacement] of edits) {
    if (countOccurrences(patchedUtils, anchor) !== 1) {
      return { status: 'skipped', reason: `Anchor not unique in dist/utils.js: ${anchor}` };
    }
    patchedUtils = patchedUtils.replace(anchor, () => replacement);
  }
  if (patchedUtils.includes(installer.TAGS.PROXY_START)) {
    throw new Error('Unexpected ProxyNoTun injection present in meter-only utils.js');
  }
  verifyNodeSyntax(patchedUtils, stageDir, 'dist/utils.js');

  const preloadSnippet = installer.generateMeterPreloadCode();
  if (preloadSnippet.includes(installer.TAGS.CHINESE_START)) {
    throw new Error('Unexpected Chinese injection in meter-only preload snippet');
  }
  verifyNodeSyntax(origPreload + preloadSnippet, stageDir, 'dist/preload-context.js');

  // Offline preload fixture
  const exposed = new Map();
  const invoked = [];
  const decorator = [];
  vm.runInNewContext(preloadSnippet, {
    electron_1: {
      contextBridge: { exposeInMainWorld: (n, api) => exposed.set(n, api) },
      ipcRenderer: { invoke: (...a) => invoked.push(a) },
      webFrame: { executeJavaScript: (c) => { decorator.push(c); return Promise.resolve(); } },
    },
  });
  const api = exposed.get('contextMeterAPI');
  if (!api || typeof api.scan !== 'function') throw new Error('contextMeterAPI.scan missing in preload fixture');
  api.scan('fixture-conv', true);
  if (invoked.length !== 1 || invoked[0][0] !== 'context-meter:scan') throw new Error('contextMeterAPI.scan IPC mismatch');
  if (decorator.length !== 1 || !decorator[0].includes('__JETSKI_LS_CLIENT_DECORATOR__')) {
    throw new Error('Main-world decorator bootstrap missing');
  }

  // Build 21 overlay files purely from D:\agents\hosts\antigravity\addons\context-viewer-v0.8.8
  const contextStateWin = path.win32.normalize(path.join(stateRoot, 'context'));
  const oldStateLine = "  const dir = path.join(base, 'AntigravityContextMeter');";
  const newStateLine = `  const dir = process.platform === 'win32' ? ${JSON.stringify(contextStateWin)} : path.join(base, 'AntigravityContextMeter');`;
  const oldVendorAnchor = '    void win.loadURL(url);';

  const additions = new Map();
  for (const rel of CONTEXT_VENDOR_FILES) {
    let raw = await fsp.readFile(path.join(CONTEXT_DIR, rel));
    if (rel === 'asar-engine.js') {
      const txt = raw.toString('utf8');
      if (countOccurrences(txt, oldStateLine) !== 1) throw new Error('Unexpected asar-engine.js state line');
      raw = Buffer.from(txt.replace(oldStateLine, () => newStateLine), 'utf8');
    } else if (rel === 'modular-installer.js') {
      const txt = raw.toString('utf8');
      if (countOccurrences(txt, oldVendorAnchor) === 1) {
        raw = Buffer.from(txt.replace(oldVendorAnchor, () => currentAnchor), 'utf8');
      }
    } else if (rel === 'install.js') {
      const txt = raw.toString('utf8');
      if (countOccurrences(txt, oldVendorAnchor) === 2) {
        raw = Buffer.from(txt.replaceAll(oldVendorAnchor, () => currentAnchor), 'utf8');
      }
    } else if (rel === 'local-api.js') {
      raw = patchContextLocalApi(raw);
      verifyNodeSyntax(raw.toString('utf8'), stageDir, 'dist/local-api.js');
    } else if (rel === 'meter-storage.js') {
      raw = patchContextMeterStorage(raw);
      verifyNodeSyntax(raw.toString('utf8'), stageDir, 'dist/meter-storage.js');
    } else if (rel === 'modules-config.js') {
      raw = patchContextModulesConfig(raw);
      verifyNodeSyntax(raw.toString('utf8'), stageDir, 'dist/modules-config.js');
    } else if (rel === 'meter-core.js') {
      raw = patchContextMeterCore(raw);
      verifyNodeSyntax(raw.toString('utf8'), stageDir, 'dist/meter-core.js');
    } else if (rel === 'meter-collector.js') {
      raw = patchContextMeterCollector(raw);
      verifyNodeSyntax(raw.toString('utf8'), stageDir, 'dist/meter-collector.js');
    } else if (rel === 'meter-renderer.js') {
      raw = patchContextMeterRenderer(raw);
      verifyNodeSyntax(raw.toString('utf8'), stageDir, 'dist/meter-renderer.js');
    } else if (rel === 'meter-enhance.js') {
      raw = patchContextMeterEnhance(raw);
      verifyNodeSyntax(raw.toString('utf8'), stageDir, 'dist/meter-enhance.js');
    } else if (rel === 'meter-context-unlock.js') {
      raw = patchContextMeterUnlock(raw);
      verifyNodeSyntax(raw.toString('utf8'), stageDir, 'dist/meter-context-unlock.js');
    }
    additions.set(`dist/${rel}`, raw);
  }
  const manifestJson = JSON.stringify({
    version: '0.8.8',
    hostVersion,
    updatedAt: new Date().toISOString(),
  }, null, 2);
  additions.set('dist/meter-manifest.json', Buffer.from(manifestJson, 'utf8'));

  verifyContextQuotaMatchingBehavior(
    additions.get('dist/meter-core.js').toString('utf8'),
    additions.get('dist/meter-renderer.js').toString('utf8'),
  );

  // Offline mount behavioral fixture (BrowserWindow + BaseWindow)
  const meterMain = additions.get('dist/meter-main.js').toString('utf8');
  const sliceBetween = (src, a, b) => {
    const i = src.indexOf(a);
    const j = src.indexOf(b, i + a.length);
    if (i < 0 || j <= i) throw new Error(`Fixture slice missing: ${a}`);
    return src.slice(i, j);
  };
  const mountStart = '    (0, previewViewers_1.registerPreviewViewer)(hubContents);';
  if (countOccurrences(patchedUtils, mountStart) === 1) {
    const mount = sliceBetween(patchedUtils, mountStart, '\n    return win;');
    const fn1 = sliceBetween(meterMain, 'function getWindowWebContents(win) {', '\n/**');
    const fn2 = sliceBetween(meterMain, 'async function ensureMeterInjected(win, options = {}) {', '\nexports.ensureMeterInjected');
    const fn3 = sliceBetween(meterMain, 'exports.installContextMeter = function (win) {', '\n\ntry {');
    for (const baseWindow of [true, false]) {
      const events = [];
      const handlers = {};
      const winHandlers = {};
      const hubContents = {
        on: (n, fn) => { handlers[n] = fn; },
        getURL: () => 'https://127.0.0.1:19999/',
        executeJavaScript: async (v) => { events.push(['inject', v]); },
      };
      const win = {
        on: (n, fn) => { winHandlers[n] = fn; },
        loadURL: (u) => { events.push(['navigate', u]); },
      };
      if (baseWindow) Object.defineProperty(win, 'webContents', { get: () => hubContents });
      else win.webContents = hubContents;
      const sandbox = {
        exports: {}, process: { platform: 'win32' }, win, hubContents, options: {}, url: 'https://127.0.0.1:19999/',
        boundWindows: new WeakSet(), boundWebContents: new WeakSet(),
        registerIpcOnce: () => { events.push(['register-ipc']); },
        syncWindowOverlayHeight: () => {}, getMeterSource: () => 'fixture-meter-source',
        previewViewers_1: { registerPreviewViewer: () => { events.push(['preview']); } },
        loadHubWindowUrl: (_w, u) => { events.push(['navigate', u]); },
        require: (n) => { if (n !== './meter-main') throw new Error(n); return sandbox.exports; },
      };
      vm.runInNewContext([fn1, fn2, fn3, mount].join('\n'), sandbox);
      handlers['did-finish-load']();
      await Promise.resolve();
      if (!events.some((e) => e[0] === 'register-ipc') || !events.some((e) => e[0] === 'inject' && e[1] === 'fixture-meter-source')) {
        throw new Error(`Context mount fixture failed (baseWindow=${baseWindow})`);
      }
    }
  }

  return {
    status: 'applied',
    version: '0.8.8',
    anchor: currentAnchor.trim(),
    csrfPatched: true,
    utils: patchedUtils,
    preloadSnippet,
    additions,
  };
}

// ---------------------------------------------------------------------------
// Layer 5: updater relaunch hand-off & Windows taskbar AUMID alignment (dist/updater.js)
// ---------------------------------------------------------------------------

const CANONICAL_APP_USER_MODEL_ID = 'com.google.antigravity';

function applyUpdaterLayer(origSource, postQuitHookPath, launcherPath, stageDir) {
  if (!postQuitHookPath || !launcherPath) {
    return { status: 'skipped', reason: 'postQuitHookPath or launcherPath missing' };
  }
  const newline = origSource.includes('\r\n') ? '\r\n' : '\n';
  const norm = origSource.replace(/\r\n/g, '\n');
  const electronAnchor = 'const electron_1 = require("electron");';
  const anchor = [
    '            await killLanguageServer();',
    '            electron_updater_1.autoUpdater.quitAndInstall(isSilent, true);',
    '            launched = Boolean(updater.quitAndInstallCalled);',
  ].join('\n');

  if (countOccurrences(norm, electronAnchor) !== 1 || countOccurrences(norm, anchor) !== 1) {
    return { status: 'skipped', reason: 'Upstream dist/updater.js electron or quitAndInstall anchor changed' };
  }

  const aumidLiteral = JSON.stringify(CANONICAL_APP_USER_MODEL_ID);
  const hookLiteral = JSON.stringify(toPosix(postQuitHookPath));
  const launcherLiteral = JSON.stringify(toPosix(launcherPath));
  const electronReplacement = [
    'const electron_1 = require("electron");',
    '(() => {',
    "    if (process.platform !== 'win32' || !electron_1 || !electron_1.app) return;",
    `    const aumid = ${aumidLiteral};`,
    `    const launcherExe = ${launcherLiteral};`,
    '    try {',
    "        if (typeof electron_1.app.setAppUserModelId === 'function') {",
    '            electron_1.app.setAppUserModelId(aumid);',
    '        }',
    '    } catch (_agyAumidErr) {}',
    "    if (typeof electron_1.app.on === 'function') {",
    "        electron_1.app.on('browser-window-created', (_event, win) => {",
    '            try {',
    "                if (!win || win.isDestroyed?.() || typeof win.setAppDetails !== 'function') return;",
    "                const _agyFs = require('fs');",
    "                const _agyPath = require('path');",
    '                const winPath = _agyPath.win32 || _agyPath;',
    '                const details = { appId: aumid };',
    "                if (typeof process.execPath === 'string' && process.execPath) {",
    '                    details.appIconPath = winPath.normalize(process.execPath);',
    '                    details.appIconIndex = 0;',
    '                }',
    '                if (launcherExe && _agyFs.existsSync(launcherExe)) {',
    '                    const normLauncher = winPath.normalize(launcherExe);',
    '                    details.relaunchCommand = `"${normLauncher}"`;',
    "                    details.relaunchDisplayName = 'Antigravity';",
    '                }',
    '                win.setAppDetails(details);',
    '            } catch (_agyWinDetailsErr) {}',
    '        });',
    '    }',
    '})();',
  ].join('\n');
  const replacement = [
    '            await killLanguageServer();',
    '            let __agyDelegatedHook = null;',
    '            const __agyPrevAutoRun = updater.autoRunAppAfterInstall;',
    '            try {',
    "                const fs = require('fs');",
    `                const hookFile = ${hookLiteral};`,
    `                const launcherExe = ${launcherLiteral};`,
    '                if (hookFile && launcherExe && fs.existsSync(hookFile) && fs.existsSync(launcherExe)) {',
    "                    const hook = JSON.parse(fs.readFileSync(hookFile, 'utf8'));",
    "                    if (hook && typeof hook.nodePath === 'string' && hook.nodePath && typeof hook.daemonScript === 'string' && hook.daemonScript && fs.existsSync(hook.nodePath) && fs.existsSync(hook.daemonScript)) {",
    "                        __agyDelegatedHook = { cmd: hook.nodePath, args: [hook.daemonScript, '--relaunch'] };",
    '                        updater.autoRunAppAfterInstall = false;',
    '                    }',
    "                    else if (hook && typeof hook.vbsPath === 'string' && hook.vbsPath && fs.existsSync(hook.vbsPath)) {",
    "                        __agyDelegatedHook = { cmd: 'wscript.exe', args: ['//B', '//NoLogo', hook.vbsPath, '--relaunch'] };",
    '                        updater.autoRunAppAfterInstall = false;',
    '                    }',
    '                }',
    '            }',
    '            catch (_agyHookReadErr) {',
    '                __agyDelegatedHook = null;',
    '            }',
    '            electron_updater_1.autoUpdater.quitAndInstall(isSilent, __agyDelegatedHook === null);',
    '            launched = Boolean(updater.quitAndInstallCalled);',
    '            if (launched && __agyDelegatedHook !== null) {',
    '                try {',
    '                    const child = (0, child_process_1.spawn)(__agyDelegatedHook.cmd, __agyDelegatedHook.args, {',
    '                        detached: true,',
    "                        stdio: 'ignore',",
    '                        windowsHide: true,',
    '                    });',
    '                    child.unref();',
    '                    if (electron_1.app) {',
    '                        electron_1.app.__zhcnUpdaterRelaunchHandedOff = true;',
    '                    }',
    '                }',
    '                catch (_agyHookSpawnErr) {',
    '                    updater.autoRunAppAfterInstall = __agyPrevAutoRun;',
    '                }',
    '            }',
    '            else if (!launched && __agyDelegatedHook !== null) {',
    '                updater.autoRunAppAfterInstall = __agyPrevAutoRun;',
    '            }',
  ].join('\n');

  const patched = norm
    .replace(electronAnchor, () => electronReplacement)
    .replace(anchor, () => replacement)
    .replace(/\n/g, newline);
  verifyNodeSyntax(patched, stageDir, 'dist/updater.js');

  const runFixture = async ({ filesPresent, installSucceeds, hookMode = 'node' }) => {
    const spawns = [];
    const quitCalls = [];
    let assignedAumid = null;
    let capturedAppDetails = null;
    const appListeners = new Map();
    const appObj = {
      isPackaged: true,
      getVersion: () => '2.35.0',
      quit: () => {},
      setAppUserModelId(id) {
        assignedAumid = id;
      },
      on(ev, cb) {
        appListeners.set(ev, cb);
      },
    };
    const autoUpdater = {
      installerPath: 'C:\\updater\\Antigravity-x64.exe',
      autoRunAppAfterInstall: true,
      quitAndInstallCalled: false,
      on: () => {},
      quitAndInstall(isSilent, isForceRunAfter) {
        quitCalls.push([isSilent, isForceRunAfter, this.autoRunAppAfterInstall]);
        this.quitAndInstallCalled = installSucceeds;
      },
    };
    const hookFiles = hookMode === 'vbs'
      ? ['D:/tools/post-quit-reconcile.vbs']
      : ['D:/tools/bin/node.exe', 'D:/tools/post-quit-reconcile.mjs'];
    const hookPayload = hookMode === 'vbs'
      ? { vbsPath: 'D:/tools/post-quit-reconcile.vbs' }
      : { nodePath: 'D:/tools/bin/node.exe', daemonScript: 'D:/tools/post-quit-reconcile.mjs' };
    const existing = new Set(
      filesPresent
        ? [toPosix(postQuitHookPath), toPosix(launcherPath), ...hookFiles]
        : [],
    );
    const exp = {};
    const deps = {
      'electron-updater': { autoUpdater },
      electron: { app: appObj, Menu: { getApplicationMenu: () => null }, dialog: {} },
      path,
      './types': { UpdateState: { Idle: 'idle', CheckingForUpdates: 'checking', AvailableForDownload: 'avail', Downloading: 'dl', Ready: 'ready' } },
      child_process: {
        spawn(cmd, args, opts) {
          spawns.push([cmd, args, opts]);
          return { unref() {} };
        },
      },
      './services/settingsService': { SettingKey: {} },
      './utils': { getHubWindows: () => [], getHubWebContents: () => null, getFocusedHubWindow: () => null },
      './languageServer': { killLanguageServer: async () => {} },
      fs: {
        existsSync: (p) => existing.has(toPosix(String(p))),
        readFileSync: () => JSON.stringify(hookPayload),
      },
    };
    vm.runInNewContext(patched, {
      exports: exp,
      require: (name) => {
        if (!Object.hasOwn(deps, name)) throw new Error(`Unexpected updater require: ${name}`);
        return deps[name];
      },
      process: {
        platform: 'win32',
        arch: 'x64',
        pid: 1234,
        execPath: 'D:\\Apps\\Google.Antigravity\\Antigravity.exe',
        env: {},
      },
      console: { log() {}, warn() {}, error() {} },
      setTimeout,
      clearInterval,
      setInterval,
    }, { filename: 'dist/updater.js' });
    const onWinCreated = appListeners.get('browser-window-created');
    if (onWinCreated) {
      onWinCreated({}, {
        isDestroyed: () => false,
        setAppDetails(d) {
          capturedAppDetails = d;
        },
      });
    }
    await exp.quitAndInstall(false);
    return { spawns, quitCalls, appObj, autoUpdater, assignedAumid, capturedAppDetails };
  };

  const expectedNormLauncher = (path.win32 || path).normalize(launcherPath);

  return {
    status: 'ready',
    source: patched,
    verifyAsync: async () => {
      const delegated = await runFixture({ filesPresent: true, installSucceeds: true, hookMode: 'node' });
      if (
        delegated.assignedAumid !== CANONICAL_APP_USER_MODEL_ID ||
        !delegated.capturedAppDetails ||
        delegated.capturedAppDetails.appId !== CANONICAL_APP_USER_MODEL_ID ||
        delegated.capturedAppDetails.relaunchCommand !== `"${expectedNormLauncher}"` ||
        delegated.capturedAppDetails.relaunchDisplayName !== 'Antigravity' ||
        delegated.capturedAppDetails.appIconPath !== 'D:\\Apps\\Google.Antigravity\\Antigravity.exe' ||
        delegated.capturedAppDetails.appIconIndex !== 0 ||
        delegated.quitCalls.length !== 1 ||
        delegated.quitCalls[0][1] !== false ||
        delegated.quitCalls[0][2] !== false ||
        delegated.spawns.length !== 1 ||
        delegated.spawns[0][0] !== 'D:/tools/bin/node.exe' ||
        delegated.spawns[0][1][0] !== 'D:/tools/post-quit-reconcile.mjs' ||
        !delegated.spawns[0][1].includes('--relaunch') ||
        delegated.appObj.__zhcnUpdaterRelaunchHandedOff !== true
      ) {
        throw new Error('Updater delegated Node relaunch or taskbar AUMID behavioral gate failed');
      }

      const delegatedVbs = await runFixture({ filesPresent: true, installSucceeds: true, hookMode: 'vbs' });
      if (
        delegatedVbs.spawns.length !== 1 ||
        delegatedVbs.spawns[0][0] !== 'wscript.exe' ||
        !delegatedVbs.spawns[0][1].includes('--relaunch') ||
        delegatedVbs.appObj.__zhcnUpdaterRelaunchHandedOff !== true
      ) {
        throw new Error('Updater delegated legacy VBS fallback behavioral gate failed');
      }

      const fallback = await runFixture({ filesPresent: false, installSucceeds: true });
      if (
        fallback.assignedAumid !== CANONICAL_APP_USER_MODEL_ID ||
        !fallback.capturedAppDetails ||
        fallback.capturedAppDetails.appId !== CANONICAL_APP_USER_MODEL_ID ||
        fallback.capturedAppDetails.relaunchCommand !== undefined ||
        fallback.quitCalls.length !== 1 ||
        fallback.quitCalls[0][1] !== true ||
        fallback.quitCalls[0][2] !== true ||
        fallback.spawns.length !== 0 ||
        Boolean(fallback.appObj.__zhcnUpdaterRelaunchHandedOff)
      ) {
        throw new Error('Updater missing-hook fallback behavioral gate failed');
      }

      const aborted = await runFixture({ filesPresent: true, installSucceeds: false });
      if (
        aborted.spawns.length !== 0 ||
        aborted.autoUpdater.autoRunAppAfterInstall !== true ||
        Boolean(aborted.appObj.__zhcnUpdaterRelaunchHandedOff)
      ) {
        throw new Error('Updater aborted-install rollback behavioral gate failed');
      }
    },
  };
}

// ---------------------------------------------------------------------------
// File helpers & atomic swap
// ---------------------------------------------------------------------------

async function writeFileAtomic(targetPath, content) {
  await fsp.mkdir(path.dirname(targetPath), { recursive: true });
  const tmp = `${targetPath}.${process.pid}.${Date.now()}.tmp`;
  await fsp.writeFile(tmp, content);
  try {
    await fsp.rename(tmp, targetPath);
  } catch (err) {
    await fsp.rm(tmp, { force: true }).catch(() => {});
    throw err;
  }
}

async function swapAsarAtomically(targetAsar, candidateBuffer, expectedOriginalSha, expectedCandidateSha) {
  const currentSha = await sha256File(targetAsar);
  if (currentSha !== expectedOriginalSha) {
    throw new Error(`Target app.asar changed during build: expected ${expectedOriginalSha}, found ${currentSha}`);
  }
  const dir = path.dirname(targetAsar);
  const token = `${process.pid}-${Date.now()}`;
  const staged = path.join(dir, `.app.asar.reconcile-new-${token}.tmp`);
  const displaced = path.join(dir, `.app.asar.reconcile-old-${token}.tmp`);

  await fsp.writeFile(staged, candidateBuffer);
  if (await sha256File(staged) !== expectedCandidateSha) {
    await fsp.rm(staged, { force: true }).catch(() => {});
    throw new Error('Staged app.asar SHA-256 mismatch before swap');
  }

  try {
    await fsp.rename(targetAsar, displaced);
  } catch (err) {
    await fsp.rm(staged, { force: true }).catch(() => {});
    err.isLockError = ['EBUSY', 'EPERM', 'EACCES'].includes(err.code);
    throw err;
  }

  try {
    await fsp.rename(staged, targetAsar);
    if (await sha256File(targetAsar) !== expectedCandidateSha) {
      throw new Error('Installed app.asar SHA-256 verification failed');
    }
  } catch (err) {
    await fsp.rm(targetAsar, { force: true }).catch(() => {});
    await fsp.rename(displaced, targetAsar).catch(() => {});
    await fsp.rm(staged, { force: true }).catch(() => {});
    throw err;
  }

  await fsp.rm(displaced, { force: true }).catch(() => {});
}

function detectAddonMarkers(entries, body) {
  const markers = [];
  const check = (rel, needle, tag) => {
    const e = entries.get(rel);
    if (e && !e.unpacked && e.offset !== undefined) {
      if (getAsarMember(body, e).includes(Buffer.from(needle, 'utf8'))) markers.push(tag);
    }
  };
  check('dist/customScheme.js', 'agy-zhcn://bundle/main.js', 'desktop-zhcn');
  check('dist/preload.js', 'AGY_CONTEXT_CAPSULE_START', 'pulse');
  check('dist/preload.js', 'Antigravity Context Meter preload Injection Start', 'context-viewer-preload');
  check('dist/utils.js', 'Antigravity Context Meter utils Injection Start', 'context-viewer-utils');
  check('dist/updater.js', '__zhcnUpdaterRelaunchHandedOff', 'updater-relaunch');
  check('dist/updater.js', CANONICAL_APP_USER_MODEL_ID, 'taskbar-aumid');
  check('dist/wsl.js', 'HKCU\\\\Software\\\\Microsoft\\\\Windows\\\\CurrentVersion\\\\Lxss', 'wsl');
  return markers;
}

async function readJsonSafe(filePath) {
  try {
    return JSON.parse(await fsp.readFile(filePath, 'utf8'));
  } catch {
    return null;
  }
}

function parseArgs(argv) {
  const opts = {
    command: argv[0] || 'status',
    appDir: DEFAULT_APP_DIR,
    backupDir: DEFAULT_BACKUP_DIR,
    stateRoot: DEFAULT_STATE_ROOT,
    evidenceRoot: DEFAULT_EVIDENCE_ROOT,
    apply: false,
    stageOnly: false,
    dryRun: false,
    fromBackup: false,
    officialSha256: null,
  };
  for (let i = 1; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--app-dir') opts.appDir = argv[++i];
    else if (a === '--backup-dir') opts.backupDir = argv[++i];
    else if (a === '--state-root') opts.stateRoot = argv[++i];
    else if (a === '--evidence-root') opts.evidenceRoot = argv[++i];
    else if (a === '--apply') opts.apply = true;
    else if (a === '--stage-only') opts.stageOnly = true;
    else if (a === '--dry-run') opts.dryRun = true;
    else if (a === '--from-backup') opts.fromBackup = true;
    else if (a === '--official-sha256') opts.officialSha256 = argv[++i];
    else throw new Error(`Unknown argument: ${a}`);
  }
  return opts;
}

// ---------------------------------------------------------------------------
// Main commands
// ---------------------------------------------------------------------------

// Missing components can be recreated. Never follow a link or junction to read or repair a bundle.
async function ordinaryFilePath(file) {
  const nodes = [path.resolve(file)];
  while (path.dirname(nodes[0]) !== nodes[0]) nodes.unshift(path.dirname(nodes[0]));
  for (const node of nodes) {
    try {
      const stat = await fsp.lstat(node);
      if (node === nodes.at(-1) ? !stat.isFile() : !stat.isDirectory()) return false;
    } catch (error) {
      return error.code === 'ENOENT';
    }
  }
  return true;
}

async function pendingMatches(pending, stateRoot, version, langUiPath) {
  const buffer = await fsp.readFile(path.join(stateRoot, 'pending-app.asar')).catch(() => null);
  if (!buffer || pending.version !== version || sha256(buffer) !== pending.combinedSha256) return false;
  const { header, body } = unpackAsar(buffer);
  const entry = walkAsar(header).get('dist/customScheme.js');
  const scheme = entry && !entry.unpacked ? getAsarMember(body, entry).toString('utf8') : '';
  const layer = pending.layers?.language;
  if (layer?.status !== 'applied') return !scheme.includes('agy-zhcn://bundle/main.js');
  return !languageStateIssue(scheme, path.dirname(langUiPath), layer) &&
    typeof layer.uiSha256 === 'string' && (await sha256File(langUiPath).catch(() => null)) === layer.uiSha256;
}

async function inspectLive(opts) {
  const reconcilerSha256 = await sha256File(RECONCILER_FILE);
  const appAsarPath = path.join(opts.appDir, 'resources/app.asar');
  const lsPath = path.join(opts.appDir, 'resources/bin/language_server.exe');
  const asarBuf = await fsp.readFile(appAsarPath);
  const currentAsarSha = sha256(asarBuf);
  const lsSha = fs.existsSync(lsPath) ? await sha256File(lsPath) : null;
  const { header, body } = unpackAsar(asarBuf);
  const entries = walkAsar(header);
  const pkg = JSON.parse(getAsarMember(body, entries.get('package.json')).toString('utf8'));
  const markers = detectAddonMarkers(entries, body);
  const active = await readJsonSafe(path.join(opts.stateRoot, 'active-build.json'));
  const pending = await readJsonSafe(path.join(opts.stateRoot, 'pending-apply.json'));
  const pendingAsarExists = fs.existsSync(path.join(opts.stateRoot, 'pending-app.asar'));

  const langUiPath = path.join(opts.stateRoot, `language-${pkg.version}`, 'agy_zhcn_ui_main.js');
  const safeUiPath = /^\d+\.\d+\.\d+$/.test(pkg.version) && await ordinaryFilePath(langUiPath);
  const langUiExists = safeUiPath && fs.existsSync(langUiPath);

  let state = 'needs-reconcile';
  let languageIssue;
  let repairLanguage = false;
  const pendingTargetSha = pending ? (pending.replaceTargetSha256 || pending.officialSha256) : null;
  const activeMatchesAsar = Boolean(active && active.combinedSha256 === currentAsarSha);
  const activeMatchesLive = Boolean(activeMatchesAsar && active.languageServerSha256 === lsSha);
  const activeMatchesLsChanged = Boolean(
    activeMatchesAsar &&
    lsSha &&
    active.languageServerSha256 &&
    active.languageServerSha256 !== lsSha
  );
  if (
    pending &&
    pendingAsarExists &&
    pendingTargetSha === currentAsarSha &&
    pending.languageServerSha256 === lsSha &&
    pending.reconcilerSha256 === reconcilerSha256 &&
    safeUiPath && await pendingMatches(pending, opts.stateRoot, pkg.version, langUiPath)
  ) {
    state = 'pending-ready';
  } else if (activeMatchesLive || activeMatchesLsChanged) {
    if (entries.has('dist/customScheme.js') || entries.has('dist/constants.js')) {
      if (!markers.includes('desktop-zhcn') || active.layers?.language?.status === 'skipped') {
        languageIssue = active.layers?.language?.reason || 'Desktop-zhcn loader missing';
      } else {
        const scheme = getAsarMember(body, entries.get('dist/customScheme.js')).toString('utf8');
        const constants = entries.get('dist/constants.js');
        const requiresQuery = !`\n${scheme}\n`.includes(`\n${MANAGED_REDIRECT}\n`) && fs.existsSync(lsPath)
          ? (await inspectEmbeddedUiMetadata(lsPath, { extractMain: false, checkCatalog: false })).requiresQuery
          : false;
        languageIssue = languageLoaderIssue(scheme,
          constants && !constants.unpacked ? getAsarMember(body, constants).toString('utf8') : null, true, { requiresQuery });
        const layer = active.layers?.language;
        if (!languageIssue && layer?.status === 'applied') {
          languageIssue = !safeUiPath ? 'Unsafe localized UI state directory or file' : languageStateIssue(scheme, path.dirname(langUiPath), layer);
          if (!languageIssue && !langUiExists) languageIssue = 'Localized UI bundle missing';
          if (!languageIssue && (await sha256File(langUiPath).catch(() => null)) !== layer.uiSha256) {
            languageIssue = 'Localized UI bundle SHA-256 unavailable or mismatched';
          }
          repairLanguage = Boolean(languageIssue);
          if (!languageIssue && layer.hasZhCnCatalog === true && layer.nativeI18n !== true) {
            languageIssue = 'Native zh-CN i18n catalog is present but native i18n bootstrap anchor did not match';
          }
        } else if (!languageIssue && !langUiExists) {
          languageIssue = 'Localized UI bundle missing';
        }
      }
    }
    state = activeMatchesLive
      ? (languageIssue ? 'language-degraded' : 'up-to-date')
      : 'language-server-changed';
  } else if (markers.length > 0) {
    state = 'already-patched-untracked';
  }

  const skippedLayers = (activeMatchesLive || activeMatchesLsChanged) && Array.isArray(active.skippedLayers) ? active.skippedLayers : [];

  return {
    state,
    version: pkg.version,
    reconcilerSha256,
    appAsarPath,
    currentAsarSha,
    languageServerSha256: lsSha,
    markers,
    skippedLayers,
    langUiExists,
    safeUiPath,
    languageIssue,
    repairLanguage,
    activeBuild: active,
    pendingApply: pending && pendingAsarExists ? pending : null,
    asarBuf,
    header,
    body,
    entries,
  };
}

async function cmdAdopt(opts) {
  const info = await inspectLive(opts);
  const record = {
    schemaVersion: 1,
    version: info.version,
    reconcilerSha256: info.reconcilerSha256,
    officialSha256: opts.officialSha256 || null,
    combinedSha256: info.currentAsarSha,
    languageServerSha256: info.languageServerSha256,
    appliedLayers: info.markers,
    skippedLayers: [],
    adoptedAt: new Date().toISOString(),
  };
  await writeFileAtomic(path.join(opts.stateRoot, 'active-build.json'), JSON.stringify(record, null, 2) + '\n');
  return { status: 'adopted', activeBuild: record };
}

async function verifyLanguageServerEmbeddedUiUnchanged(info, stateRoot) {
  const active = info.activeBuild;
  const langLayer = active?.layers?.language;
  if (!langLayer || langLayer.status !== 'applied' || typeof langLayer.embeddedUiSha256 !== 'string') {
    return { ok: false, reason: 'Active build lacks verified language layer embeddedUiSha256 baseline' };
  }
  if (!info.markers.includes('desktop-zhcn') || !info.langUiExists) {
    return { ok: false, reason: 'Desktop-zhcn marker or localized UI bundle missing' };
  }
  const langUiPath = path.join(stateRoot, `language-${info.version}`, 'agy_zhcn_ui_main.js');
  const actualUiSha = await sha256File(langUiPath).catch(() => null);
  if (!actualUiSha || actualUiSha !== langLayer.uiSha256) {
    return { ok: false, reason: 'Localized UI bundle SHA-256 unavailable or mismatched' };
  }
  const lsPath = path.join(path.dirname(info.appAsarPath), 'bin', 'language_server.exe');
  const schemeEntry = info.entries.get('dist/customScheme.js');
  const constantsEntry = info.entries.get('dist/constants.js');
  if (schemeEntry && !schemeEntry.unpacked) {
    const scheme = getAsarMember(info.body, schemeEntry).toString('utf8');
    const constants = constantsEntry && !constantsEntry.unpacked
      ? getAsarMember(info.body, constantsEntry).toString('utf8')
      : null;
    const requiresQuery = !`\n${scheme}\n`.includes(`\n${MANAGED_REDIRECT}\n`) && fs.existsSync(lsPath)
      ? (await inspectEmbeddedUiMetadata(lsPath, { extractMain: false, checkCatalog: false })).requiresQuery
      : false;
    const issue = languageLoaderIssue(scheme, constants, true, { requiresQuery });
    if (issue) return { ok: false, reason: issue };
  }
  const { embedded, embeddedMeta } = await extractEmbeddedUiFromHost({
    appAsarPath: info.appAsarPath,
    lsPath,
    checkCatalog: true,
  });
  if (!embedded || embedded.source !== 'embedded' || !embedded.buffer || embedded.buffer.length < MIN_UI_BUNDLE_BYTES) {
    const detail = embeddedMeta.reason ? `: ${embeddedMeta.reason}` : '';
    return { ok: false, reason: `Embedded UI bundle could not be extracted from language_server.exe${detail}` };
  }
  const actualEmbeddedSha = sha256(embedded.buffer);
  if (actualEmbeddedSha !== langLayer.embeddedUiSha256) {
    return {
      ok: false,
      reason: 'Embedded UI bundle SHA-256 changed in language_server.exe',
      expectedEmbeddedUiSha256: langLayer.embeddedUiSha256,
      actualEmbeddedUiSha256: actualEmbeddedSha,
    };
  }
  return { ok: true, embeddedUiSha256: actualEmbeddedSha };
}

async function cmdReconcile(opts) {
  const info = await inspectLive(opts);
  // A moved loader is still a tracked patch. Never overlay it a second time or merely
  // refresh the server hash: rebuild only against its exact, unmodified original.
  const repair = info.repairLanguage && opts.apply && !opts.dryRun && !opts.stageOnly && !opts.fromBackup;
  if (repair) opts = { ...opts, fromBackup: true };
  if (!opts.fromBackup) {
    if (info.state === 'up-to-date' || info.state === 'language-degraded') {
      return { status: info.state, version: info.version, combinedSha256: info.currentAsarSha, markers: info.markers, languageIssue: info.languageIssue };
    }
    if (info.state === 'language-server-changed') {
      if (!opts.apply || opts.stageOnly || opts.dryRun) {
        return {
          status: 'language-server-changed',
          version: info.version,
          combinedSha256: info.currentAsarSha,
          languageServerSha256: info.languageServerSha256,
          markers: info.markers,
          languageIssue: info.languageIssue,
        };
      }
      const check = await verifyLanguageServerEmbeddedUiUnchanged(info, opts.stateRoot);
      if (!check.ok) {
        return {
          status: 'refused-language-server-ui-changed',
          version: info.version,
          currentAsarSha: info.currentAsarSha,
          languageServerSha256: info.languageServerSha256,
          reason: check.reason,
          expectedEmbeddedUiSha256: check.expectedEmbeddedUiSha256 ?? null,
          actualEmbeddedUiSha256: check.actualEmbeddedUiSha256 ?? null,
          markers: info.markers,
        };
      }
      const synced = {
        ...info.activeBuild,
        languageServerSha256: info.languageServerSha256,
        languageServerSyncedAt: new Date().toISOString(),
      };
      await writeFileAtomic(path.join(opts.stateRoot, 'active-build.json'), JSON.stringify(synced, null, 2) + '\n');
      return {
        status: 'language-server-synced',
        version: info.version,
        combinedSha256: info.currentAsarSha,
        languageServerSha256: info.languageServerSha256,
        embeddedUiSha256: check.embeddedUiSha256,
        markers: info.markers,
      };
    }
    if (info.state === 'pending-ready' && opts.apply && !opts.stageOnly && !opts.dryRun) {
      const pendingPath = path.join(opts.stateRoot, 'pending-app.asar');
      const pendingMeta = info.pendingApply;
      try {
        const pendingBuf = await fsp.readFile(pendingPath);
        if (sha256(pendingBuf) === pendingMeta.combinedSha256) {
          await swapAsarAtomically(info.appAsarPath, pendingBuf, info.currentAsarSha, pendingMeta.combinedSha256);
          const promoted = { ...pendingMeta, promotedAt: new Date().toISOString() };
          await writeFileAtomic(path.join(opts.stateRoot, 'active-build.json'), JSON.stringify(promoted, null, 2) + '\n');
          await fsp.rm(pendingPath, { force: true }).catch(() => {});
          await fsp.rm(path.join(opts.stateRoot, 'pending-apply.json'), { force: true }).catch(() => {});
          return { status: 'applied-from-pending', ...promoted };
        }
      } catch (err) {
        if (err.isLockError) {
          return { status: 'pending-still-locked', version: info.version, combinedSha256: pendingMeta.combinedSha256 };
        }
        // Corrupt/mismatched pending artifact falls through to fresh rebuild
      }
    }
    if (info.state === 'already-patched-untracked') {
      return { status: 'refused-already-patched', version: info.version, currentAsarSha: info.currentAsarSha, markers: info.markers };
    }
  }

  let sourceBuf = info.asarBuf;
  let sourceHeader = info.header;
  let sourceBody = info.body;
  let sourceEntries = info.entries;
  let officialSha = info.currentAsarSha;
  let backupPath = path.join(opts.backupDir, `app.asar.${info.version}.original`);

  if (opts.fromBackup) {
    if (repair && (!info.safeUiPath || !await ordinaryFilePath(path.join(opts.stateRoot, 'context/modules.json')) ||
        !await ordinaryFilePath(backupPath) || info.activeBuild.version !== info.version ||
        !Array.isArray(info.activeBuild.appliedLayers) || !info.activeBuild.appliedLayers.includes('language') ||
        !(await fsp.lstat(backupPath).catch(() => null))?.isFile())) {
      return { status: 'refused-language-repair', reason: 'Unsafe path, missing tracked build or missing official backup' };
    }
    if (!fs.existsSync(backupPath)) {
      throw new Error(`Official backup not found for --from-backup: ${backupPath}`);
    }
    sourceBuf = await fsp.readFile(backupPath);
    officialSha = sha256(sourceBuf);
    if (repair && officialSha !== info.activeBuild.officialSha256) {
      return { status: 'refused-language-repair', reason: 'Official backup SHA-256 mismatch' };
    }
    const unpacked = unpackAsar(sourceBuf);
    sourceHeader = unpacked.header;
    sourceBody = unpacked.body;
    sourceEntries = walkAsar(sourceHeader);
    const backupMarkers = detectAddonMarkers(sourceEntries, sourceBody);
    if (backupMarkers.length > 0) {
      throw new Error(`Backup archive already contains addon markers: ${backupMarkers.join(', ')}`);
    }
  }

  const runStamp = new Date().toISOString().replace(/[-:]/g, '').replace(/\.\d+Z$/, 'Z');
  const stageDir = path.join(opts.evidenceRoot, `sync-${runStamp}-v${info.version}`);
  const workDir = path.join(stageDir, '.work');
  await fsp.mkdir(workDir, { recursive: true });
  try {
    return await executeReconcile({ opts, info, sourceBuf, sourceBody, sourceEntries, officialSha, backupPath, stageDir, workDir, repair });
  } finally {
    await fsp.rm(workDir, { recursive: true, force: true }).catch(() => {});
  }
}

async function executeReconcile({ opts, info, sourceBuf, sourceBody, sourceEntries, officialSha, backupPath, stageDir, workDir, repair }) {

  // Immutable official backup (never overwrite existing version backup)
  if (!opts.dryRun && !opts.fromBackup) {
    await fsp.mkdir(opts.backupDir, { recursive: true });
    if (!fs.existsSync(backupPath)) {
      await fsp.writeFile(backupPath, sourceBuf, { flag: 'wx' });
    }
  } else if (opts.dryRun && !opts.fromBackup) {
    backupPath = null;
  }

  const readTextMember = (rel) => {
    const e = sourceEntries.get(rel);
    return e && !e.unpacked ? getAsarMember(sourceBody, e).toString('utf8') : null;
  };

  const replacements = new Map();
  const additions = new Map();
  const layers = {};

  // Layer 1: WSL guard
  try {
    const origWsl = readTextMember('dist/wsl.js');
    if (!origWsl) {
      layers.wsl = { status: 'skipped', reason: 'dist/wsl.js absent' };
    } else {
      const res = applyWslLayer(origWsl, workDir);
      if (res.status === 'ready') {
        await res.verifyAsync();
        replacements.set('dist/wsl.js', Buffer.from(res.source, 'utf8'));
        layers.wsl = { status: 'applied', sha256: sha256(Buffer.from(res.source, 'utf8')) };
      } else {
        layers.wsl = res;
      }
    }
  } catch (err) {
    layers.wsl = { status: 'skipped', reason: `WSL gate error: ${err.message}` };
  }

  // Layer 2: desktop-zhcn
  let langResult = null;
  const postQuitHookPath = path.join(opts.stateRoot, 'post-quit-hook.json');
  try {
    const origScheme = readTextMember('dist/customScheme.js');
    const origOverlay = readTextMember('dist/loadingOverlay.js');
    if (!origScheme) {
      layers.language = { status: 'skipped', reason: 'dist/customScheme.js absent' };
    } else {
      langResult = await applyLanguageLayer({
        appAsarPath: info.appAsarPath,
        hostVersion: info.version,
        origCustomScheme: origScheme,
        origLoadingOverlay: origOverlay,
        constants: readTextMember('dist/constants.js'),
        stateRoot: opts.stateRoot,
        postQuitHookPath,
        stageDir: workDir,
      });
      if (langResult.status === 'applied') {
        replacements.set('dist/customScheme.js', Buffer.from(langResult.customScheme, 'utf8'));
        if (langResult.loadingOverlay !== null) {
          replacements.set('dist/loadingOverlay.js', Buffer.from(langResult.loadingOverlay, 'utf8'));
        }
        layers.language = {
          status: 'applied',
          version: langResult.version,
          stateDir: langResult.stateDir,
          titleHooks: langResult.titleHooks,
          hasZhCnCatalog: Boolean(langResult.hasZhCnCatalog),
          nativeI18n: langResult.nativeI18n,
          uiSha256: langResult.uiSha256,
          embeddedUiSha256: langResult.embeddedUiSha256,
        };
      } else {
        layers.language = langResult;
      }
    }
  } catch (err) {
    layers.language = { status: 'skipped', reason: `Language gate error: ${err.message}` };
  }

  // Layer 3: pulse
  const origPreload = readTextMember('dist/preload.js');
  let pulseSnippet = '';
  try {
    if (!origPreload) {
      layers.pulse = { status: 'skipped', reason: 'dist/preload.js absent' };
    } else {
      const res = applyPulseLayer(sourceBuf, origPreload, workDir);
      if (res.status === 'applied') {
        pulseSnippet = res.snippet;
        layers.pulse = { status: 'applied', version: res.version, payloadSha256: res.payloadSha256 };
      } else {
        layers.pulse = res;
      }
    }
  } catch (err) {
    layers.pulse = { status: 'skipped', reason: `Pulse gate error: ${err.message}` };
  }

  // Layer 4: context-viewer (meter-only)
  let contextPreloadSnippet = '';
  try {
    const origUtils = readTextMember('dist/utils.js');
    if (!origUtils || !origPreload) {
      layers.contextViewer = { status: 'skipped', reason: 'dist/utils.js or dist/preload.js absent' };
    } else {
      const res = await applyContextViewerLayer({
        hostVersion: info.version,
        origUtils,
        origPreload,
        stateRoot: opts.stateRoot,
        stageDir: workDir,
      });
      if (res.status === 'applied') {
        replacements.set('dist/utils.js', Buffer.from(res.utils, 'utf8'));
        contextPreloadSnippet = res.preloadSnippet;
        for (const [k, v] of res.additions.entries()) additions.set(k, v);
        layers.contextViewer = {
          status: 'applied',
          version: res.version,
          anchor: res.anchor,
          addedFiles: res.additions.size,
        };
      } else {
        layers.contextViewer = res;
      }
    }
  } catch (err) {
    layers.contextViewer = { status: 'skipped', reason: `ContextViewer gate error: ${err.message}` };
  }

  // Combine dist/preload.js in canonical order: official + context + pulse
  if (origPreload && (contextPreloadSnippet || pulseSnippet)) {
    const combinedPreload = origPreload + contextPreloadSnippet + pulseSnippet;
    verifyNodeSyntax(combinedPreload, workDir, 'dist/preload.js');
    replacements.set('dist/preload.js', Buffer.from(combinedPreload, 'utf8'));
  }

  // Layer 5: updater relaunch hand-off
  const launcherPath = path.join(opts.backupDir, 'LaunchAntigravity.exe');
  try {
    const origUpdater = readTextMember('dist/updater.js');
    if (!origUpdater) {
      layers.updater = { status: 'skipped', reason: 'dist/updater.js absent' };
    } else {
      const res = applyUpdaterLayer(origUpdater, postQuitHookPath, launcherPath, workDir);
      if (res.status === 'ready') {
        await res.verifyAsync();
        replacements.set('dist/updater.js', Buffer.from(res.source, 'utf8'));
        layers.updater = { status: 'applied', sha256: sha256(Buffer.from(res.source, 'utf8')) };
      } else {
        layers.updater = res;
      }
    }
  } catch (err) {
    layers.updater = { status: 'skipped', reason: `Updater gate error: ${err.message}` };
  }

  const appliedLayers = Object.entries(layers).filter(([, v]) => v.status === 'applied').map(([k]) => k);
  const skippedLayers = Object.entries(layers).filter(([, v]) => v.status !== 'applied').map(([k, v]) => ({ layer: k, reason: v.reason }));

  if (repair) {
    const previous = info.activeBuild.layers.language;
    const current = layers.language;
    if (info.activeBuild.appliedLayers.some(name => !appliedLayers.includes(name)) ||
        !current.uiSha256 || current.uiSha256 !== previous.uiSha256 ||
        !current.embeddedUiSha256 || current.embeddedUiSha256 !== previous.embeddedUiSha256 ||
        (previous.nativeI18n && !current.nativeI18n) ||
        await sha256File(info.appAsarPath) !== info.currentAsarSha ||
        await sha256File(path.join(opts.appDir, 'resources/bin/language_server.exe')) !== info.languageServerSha256) {
      return { status: 'refused-language-repair', reason: 'Host, UI fingerprint or previously applied layers changed' };
    }
  }

  if (appliedLayers.length === 0) {
    const abortReceipt = {
      status: 'aborted-no-layers',
      version: info.version,
      officialSha256: officialSha,
      layers,
      stageDir,
    };
    await writeFileAtomic(path.join(stageDir, 'result.json'), JSON.stringify(abortReceipt, null, 2) + '\n');
    return abortReceipt;
  }

  const { buffer: combinedBuffer, unchangedCount } = packAsarWithOverlay(sourceBuf, replacements, additions);
  const combinedSha = sha256(combinedBuffer);

  // Persist runtime state files (only when not dry-run)
  if (!opts.dryRun) {
    if (langResult && langResult.status === 'applied') {
      const langDir = path.join(opts.stateRoot, `language-${info.version}`);
      await writeFileAtomic(path.join(langDir, 'agy_zhcn_ui_main.js'), langResult.uiBuffer);
      const langSettingsPath = path.join(langDir, 'settings.json');
      if (!fs.existsSync(langSettingsPath)) {
        await writeFileAtomic(langSettingsPath, JSON.stringify({
          schemaVersion: 1,
          autoFollow: 'off',
          onlineTranslate: false,
          titleWriteBack: false,
        }) + '\n');
      }
    }
    if (layers.contextViewer?.status === 'applied') {
      const ctxSettingsPath = path.join(opts.stateRoot, 'context/modules.json');
      if (!fs.existsSync(ctxSettingsPath)) {
        await writeFileAtomic(ctxSettingsPath, JSON.stringify(DEFAULT_CONTEXT_MODULES, null, 2) + '\n');
      }
    }
  }

  const buildRecord = {
    schemaVersion: 1,
    version: info.version,
    reconcilerSha256: info.reconcilerSha256,
    officialSha256: officialSha,
    replaceTargetSha256: info.currentAsarSha,
    combinedSha256: combinedSha,
    languageServerSha256: info.languageServerSha256,
    appliedLayers,
    skippedLayers,
    layers,
    unchangedPackedMembers: unchangedCount,
    backupPath,
    stageDir,
    builtAt: new Date().toISOString(),
  };

  let finalStatus = 'dry-run-verified';
  if (!opts.dryRun) {
    if (opts.stageOnly) {
      await writeFileAtomic(path.join(opts.stateRoot, 'pending-app.asar'), combinedBuffer);
      await writeFileAtomic(path.join(opts.stateRoot, 'pending-apply.json'), JSON.stringify(buildRecord, null, 2) + '\n');
      finalStatus = 'staged-pending';
    } else if (opts.apply) {
      try {
        await swapAsarAtomically(info.appAsarPath, combinedBuffer, info.currentAsarSha, combinedSha);
        await writeFileAtomic(path.join(opts.stateRoot, 'active-build.json'), JSON.stringify(buildRecord, null, 2) + '\n');
        await fsp.rm(path.join(opts.stateRoot, 'pending-app.asar'), { force: true }).catch(() => {});
        await fsp.rm(path.join(opts.stateRoot, 'pending-apply.json'), { force: true }).catch(() => {});
        finalStatus = 'applied';
      } catch (err) {
        if (err.isLockError) {
          await writeFileAtomic(path.join(opts.stateRoot, 'pending-app.asar'), combinedBuffer);
          await writeFileAtomic(path.join(opts.stateRoot, 'pending-apply.json'), JSON.stringify(buildRecord, null, 2) + '\n');
          finalStatus = 'staged-pending-locked';
        } else {
          throw err;
        }
      }
    }
  }

  const receipt = { status: finalStatus, ...buildRecord };
  await writeFileAtomic(path.join(stageDir, 'result.json'), JSON.stringify(receipt, null, 2) + '\n');
  return receipt;
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  let result;
  if (opts.command === 'status') {
    const info = await inspectLive(opts);
    result = {
      status: info.state,
      version: info.version,
      currentAsarSha: info.currentAsarSha,
      languageServerSha256: info.languageServerSha256,
      markers: info.markers,
      skippedLayers: info.skippedLayers,
      langUiExists: info.langUiExists,
      languageIssue: info.languageIssue,
      hasPending: Boolean(info.pendingApply),
    };
  } else if (opts.command === 'adopt') {
    result = await cmdAdopt(opts);
  } else if (opts.command === 'reconcile') {
    result = await cmdReconcile(opts);
  } else {
    throw new Error(`Unknown command: ${opts.command}`);
  }
  console.log(JSON.stringify(result));
}

export {
  CANONICAL_APP_USER_MODEL_ID,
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
};

const isMainModule = Boolean(process.argv[1]) && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMainModule) {
  main().catch((err) => {
    console.error(err.stack || err.message || String(err));
    process.exitCode = 1;
  });
}
