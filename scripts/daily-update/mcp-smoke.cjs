// One JSONL row per server. Only --query invokes tools, against this repository.
const { spawn, spawnSync } = require('child_process');
const fs = require('fs');
const path = require('path');
const { createInterface } = require('node:readline');

const outDir = process.argv[2];
const query = process.argv[3] === '--query';
const project = path.resolve(__dirname, '../..');
const target = 'scripts/daily-update/runtime-health.py';
if (!outDir || process.argv.length !== (query ? 4 : 3)) {
  console.error('usage: node mcp-smoke.cjs <outDir> [--query]');
  process.exit(2);
}
fs.mkdirSync(outDir, { recursive: true });

const pwsh = 'D:\\Dev\\runtimes\\PowerShell\\current\\pwsh.exe';
const launcher = 'D:\\agents\\tooling\\codegraph\\current\\bin\\codegraph.ps1';
const psArgs = ['-NoLogo', '-NoProfile', '-NonInteractive', '-File', launcher];
const cgArgs = [...psArgs, 'serve', '--mcp'];
const cgEnv = { CODEGRAPH_NO_DAEMON: '0', CODEGRAPH_TELEMETRY: '0' };

function readCommand(command, args, env = {}) {
  const child = spawnSync(command, args, { cwd: project, env: { ...process.env, ...env },
    windowsHide: true, timeout: 10000, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
  if (child.error || child.status !== 0) throw Error();
  return child.stdout;
}

function checkMagpie() {
  try {
    // Top-level fields describe this machine; shared may refer to a different host.
    const local = JSON.parse(readCommand('magpie.com', ['library', 'mcp', 'show', 'codegraph']));
    if (local?.name !== 'codegraph' || local.transport !== 'stdio') return 'codegraph-magpie-failed';
    if (local.command !== pwsh) return 'codegraph-command-mismatch';
    if (JSON.stringify(local.args) !== JSON.stringify(cgArgs)) return 'codegraph-args-mismatch';
    if (local.env?.CODEGRAPH_TELEMETRY !== cgEnv.CODEGRAPH_TELEMETRY) return 'codegraph-telemetry-mismatch';
    if (local.env.CODEGRAPH_NO_DAEMON !== cgEnv.CODEGRAPH_NO_DAEMON) return 'codegraph-daemon-mismatch';
    if (Object.keys(local.env).length !== Object.keys(cgEnv).length) return 'codegraph-env-mismatch';
  } catch {
    return 'codegraph-magpie-failed';
  }
}

const releaseVersion = /^(?:0|[1-9]\d{0,9})(?:\.(?:0|[1-9]\d{0,9})){2}$/;

function checkCodegraph() {
  const error = checkMagpie();
  if (error) return { error };
  let failure = 'codegraph-pin-invalid';
  try {
    const pins = fs.readFileSync(launcher, 'utf8').split(/\r?\n/).filter(line => /^\s*\$release\s*=/i.test(line));
    const pin = /^\s*\$release\s*=\s*(['"])([\d.]+)\1\s*(?:#.*)?$/i.exec(pins[0])?.[2];
    if (pins.length !== 1 || !releaseVersion.test(pin)) return { error: failure };

    failure = 'codegraph-package-mismatch';
    const packageName = '@colbymchenry/codegraph-win32-x64';
    // current only contains the launcher. Resolve its pinned release, not current/node_modules.
    const manifest = path.win32.join(path.win32.dirname(launcher), '../..', 'releases', pin, 'node_modules', packageName, 'package.json');
    const pkg = JSON.parse(fs.readFileSync(manifest, 'utf8'));
    if (pkg.name !== packageName || pkg.version !== pin) return { error: failure };

    failure = 'codegraph-cli-failed';
    const cli = readCommand(pwsh, [...psArgs, '--version'], cgEnv).replace(/\r?\n$/, '');
    if (cli !== pin) return { error: 'codegraph-cli-mismatch' };
    return { runtime: { magpie_ok: true, pinned_version: pin, package_version: pkg.version, cli_version: cli } };
  } catch {
    return { error: failure };
  }
}

async function probe(name, call) {
  if (name === 'codegraph') {
    const text = await call('codegraph_explore', { projectPath: project, query: 'check_magpie', maxFiles: 1 });
    return { method: 'codegraph_explore', ok: /^\*\*`check_magpie`\*\* \(function\) — defined at `scripts\/daily-update\/runtime-health\.py:\d+`/m.test(text)
      && /^\d+\s+def check_magpie\(/m.test(text) };
  }
  const instructions = await call('initial_instructions');
  const session = /session id is `([\w-]+)`/.exec(instructions)?.[1];
  if (!session) throw Error();
  const activated = await call('activate_project', { project, session });
  const config = (await call('get_current_config')).split(/\r?\n/);
  if (!activated.includes(` at ${project} is activated.`) || !config.includes(`Active project: ${path.basename(project)}`)
      || !config.includes('Language server status: ready')) throw Error();
  const { files } = JSON.parse(await call('find_file', { file_mask: path.basename(target), relative_path: path.posix.dirname(target) }));
  return { method: 'find_file', ok: Array.isArray(files) && files.length === 1 && files[0].replaceAll('\\', '/') === target };
}

async function smoke(name, cmd, args, env, timeoutMs) {
  let proc;
  try {
    proc = spawn(cmd, args, { cwd: project, env: { ...process.env, ...env }, stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true });
  } catch {
    return { name, error: 'launch-failed' };
  }
  const lines = createInterface({ input: proc.stdout, crlfDelay: Infinity });
  const replies = lines[Symbol.asyncIterator]();
  const row = { name };
  let id = 0;
  const stop = () => lines.close();
  proc.on('error', () => { row.error ??= 'launch-failed'; stop(); });
  proc.stdin.on('error', stop);
  const timer = setTimeout(() => { row.error = 'timeout'; stop(); }, timeoutMs);
  const send = obj => proc.stdin.write(JSON.stringify({ jsonrpc: '2.0', ...obj }) + '\n');
  async function request(method, params) {
    send({ id: ++id, method, params });
    while (true) {
      const { value, done } = await replies.next();
      if (done) throw Error();
      const msg = JSON.parse(value);
      if (msg.jsonrpc !== '2.0') throw Error();
      if (!('id' in msg) && typeof msg.method === 'string') continue; // asynchronous notification
      if (msg.id !== id || 'error' in msg || !msg.result) throw Error();
      return msg.result;
    }
  }
  try {
    const { protocolVersion, serverInfo } = await request('initialize', {
      protocolVersion: '2024-11-05', capabilities: {}, clientInfo: { name: 'daily-smoke', version: '1.0' }
    });
    const { name: server, version } = serverInfo;
    if (server.toLowerCase() !== name || typeof protocolVersion !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(protocolVersion)
        || typeof version !== 'string' || !releaseVersion.test(version)) throw Error();
    row.initialize = { ok: true, protocol: protocolVersion, serverInfo: { name: server, version } };
    send({ method: 'notifications/initialized' });
    const { tools } = await request('tools/list');
    if (!Array.isArray(tools) || !tools.length || !tools.every(t => typeof t.name === 'string' && t.name.trim())) throw Error();
    row.toolsList = { ok: true, count: tools.length };
    if (query) row.query = await probe(name, async (tool, args = {}) => {
      if (!tools.some(t => t.name === tool)) throw Error();
      // Raw MCP uses camelCase, not the Python SDK's server_info / is_error attributes.
      const result = await request('tools/call', { name: tool, arguments: args });
      // CodeGraph omits the optional isError flag on success; if present it must be false.
      if ('is_error' in result || ('isError' in result && result.isError !== false)
          || !Array.isArray(result.content) || result.content.length !== 1) throw Error();
      const block = result.content[0];
      if (block.type !== 'text' || typeof block.text !== 'string' || !block.text.trim()) throw Error();
      return block.text;
    });
  } catch {
    row.error ??= !row.initialize ? 'initialize-failed' : !row.toolsList ? 'list-failed' : 'query-failed';
  } finally {
    clearTimeout(timer);
    lines.close();
    proc.stdin.end();
    proc.kill();
  }
  return row;
}

(async () => {
  const serena = await smoke('serena', pwsh,
    ['-NoLogo', '-NoProfile', '-NonInteractive', '-File', 'D:\\Codex\\.codex\\scripts\\start-serena-mcp.ps1',
     'start-mcp-server', '--context=D:\\agents\\tooling\\serena\\contexts\\codex-file-tools.yml', '--project-from-cwd',
     '--enable-web-dashboard=true', '--open-web-dashboard=false'],
    {}, 120000);
  const { error, runtime } = query ? checkCodegraph() : {};
  const cg = error ? { name: 'codegraph', error } : await smoke('codegraph', pwsh, cgArgs, cgEnv, 60000);
  if (runtime) {
    cg.runtime = runtime;
    if (cg.initialize && cg.initialize.serverInfo.version !== runtime.pinned_version) cg.error = 'codegraph-server-mismatch';
  }
  const text = JSON.stringify(serena) + '\n' + JSON.stringify(cg) + '\n';
  fs.writeFileSync(path.join(outDir, 'mcp-smoke-result.json'), text, { encoding: 'utf8', flag: 'wx' });
  process.stdout.write(text);
  const bad = [serena, cg].some(r => r.error || !r.initialize?.ok || !r.toolsList?.ok || (query && !r.query?.ok));
  process.exitCode = bad ? 1 : 0;
})();
