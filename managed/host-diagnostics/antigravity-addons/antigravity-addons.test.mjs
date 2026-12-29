import { spawn } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const dir = path.dirname(fileURLToPath(import.meta.url));

function runBuffered(command, args, timeoutMs = 30000) {
  return new Promise((resolve) => {
    const child = spawn(command, args, { stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
    const stdout = [];
    const stderr = [];
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      try { child.kill(); } catch {}
    }, timeoutMs);
    child.stdout.on('data', (chunk) => stdout.push(chunk));
    child.stderr.on('data', (chunk) => stderr.push(chunk));
    child.on('error', (err) => {
      clearTimeout(timer);
      stderr.push(Buffer.from(String(err.message || err) + '\n', 'utf8'));
      resolve({ status: 1, stdout: Buffer.concat(stdout), stderr: Buffer.concat(stderr) });
    });
    child.on('close', (code) => {
      clearTimeout(timer);
      if (timedOut) {
        stderr.push(Buffer.from(`Timed out after ${timeoutMs}ms\n`, 'utf8'));
      }
      resolve({
        status: timedOut ? 1 : (code ?? 1),
        stdout: Buffer.concat(stdout),
        stderr: Buffer.concat(stderr),
      });
    });
  });
}

const tasks = [
  runBuffered(process.execPath, [path.join(dir, 'test-reconcile-addons.mjs'), '--unit'], 30000),
];
if (process.platform === 'win32') {
  tasks.push(
    runBuffered('pwsh.exe', ['-NoProfile', '-NonInteractive', '-File', path.join(dir, 'Test-AntigravityUpdateTarget.ps1')], 30000)
  );
}

const results = await Promise.all(tasks);
for (const res of results) {
  if (res.stdout.length > 0) process.stdout.write(res.stdout);
  if (res.stderr.length > 0) process.stderr.write(res.stderr);
}
const failed = results.find((res) => res.status !== 0);
process.exit(failed ? failed.status : 0);
