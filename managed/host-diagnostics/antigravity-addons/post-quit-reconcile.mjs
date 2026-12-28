// Silent post-quit hook for Antigravity third-party addons reconciliation.
// Invoked by Antigravity Electron updater (--relaunch) or will-quit (--post-quit) via state\post-quit-hook.json.
import fs from 'node:fs';
import path from 'node:path';
import { spawn } from 'node:child_process';

function compareVersionParts(a, b) {
  const maxLen = Math.max(a.length, b.length);
  for (let i = 0; i < maxLen; i += 1) {
    const va = Number.parseInt(a[i] ?? '0', 10) || 0;
    const vb = Number.parseInt(b[i] ?? '0', 10) || 0;
    if (va !== vb) return va > vb ? 1 : -1;
  }
  return 0;
}

function resolvePwshPath() {
  const current = 'D:\\Dev\\runtimes\\PowerShell\\current\\pwsh.exe';
  if (fs.existsSync(current)) return current;

  const root = 'D:\\Dev\\runtimes\\PowerShell';
  let bestPath = '';
  let bestParts = [];
  if (fs.existsSync(root)) {
    for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
      if (!entry.isDirectory() || !/^\d+(?:\.\d+)+$/.test(entry.name)) continue;
      const candidate = path.join(root, entry.name, 'pwsh.exe');
      if (!fs.existsSync(candidate)) continue;
      const parts = entry.name.split('.');
      if (!bestPath || compareVersionParts(parts, bestParts) > 0) {
        bestPath = candidate;
        bestParts = parts;
      }
    }
    if (bestPath) return bestPath;
  }

  const compat = 'C:\\Program Files\\PowerShell\\7\\pwsh.exe';
  if (fs.existsSync(compat)) return compat;
  return 'pwsh.exe';
}

const syncScript = 'D:\\agents\\hosts\\antigravity\\addons\\Sync-AntigravityAddons.ps1';
const extraArgs = process.argv.slice(2).some((a) => a.toLowerCase() === '--relaunch')
  ? ['-RelaunchAfterUpdate']
  : [];

const child = spawn(
  resolvePwshPath(),
  ['-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden', '-File', syncScript, '-Mode', 'PostQuit', '-Quiet', ...extraArgs],
  {
    detached: true,
    stdio: 'ignore',
    windowsHide: true,
  },
);
child.unref();
