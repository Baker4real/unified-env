// Load the selected desktop preset's skill provider in an isolated Cordis scope.
// The installed SDK composes the same profile patches. Only skill code is mounted.
import { createHash } from 'node:crypto';
import { readFile, realpath } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, isAbsolute, join } from 'node:path';
import { pathToFileURL } from 'node:url';

const PRESET_SKILL_ROOT = "process.getBuiltinModule('node:path').join(process.getBuiltinModule('node:path').dirname(process.getBuiltinModule('node:module').createRequire(baseUrl).resolve('@deepseek-ai/dsh-agent-preset/package.json')), 'skills')";
const packageName = '@deepseek-ai/dsh-skill-filesystem';
const { DSH_INSTALL_DIR: install, DSH_HOME: home, DSH_PROFILE: profile } = process.env;
const [preset, cwd, name, ...args] = process.argv.slice(2);

function requireCondition(condition, code) {
  if (!condition) throw new Error(code);
}

function checkMenu(skills, isUserInvocable) {
  requireCondition(args.length === 4 && args[0] === '--retired' && args[2] === '--active', 'invalid-menu-arguments');
  const retired = args[1].split(',');
  const active = args[3].split(',');
  const all = [...retired, ...active];
  requireCondition(all.every(id => /^[a-z0-9]+(?:-[a-z0-9]+)*$/u.test(id)) && new Set(all).size === all.length,
    'invalid-menu-names');
  // Check all discovery sources, including project overrides. A manual skill need not be model-invocable.
  const discovered = new Set(skills.map(skill => skill.name));
  const menu = skills.filter(isUserInvocable);
  const visible = new Set(menu.filter(skill => skill.source === 'user-dsh').map(skill => skill.name));
  const unexpected = retired.filter(id => discovered.has(id));
  const missing = active.filter(id => !visible.has(id));
  return { ok: !unexpected.length && !missing.length, preset, retired, active, unexpected, missing,
    user_invocable: menu.length, user_only: menu.filter(skill => skill.invocation.modelInvocable === false).length };
}

function enabledRows(entries, name) {
  requireCondition(Array.isArray(entries), 'invalid-preset-entries');
  return entries.flatMap(row => {
    if (row.name !== name && row.group !== true) return [];
    if (row.disabled === true) return [];
    requireCondition(row.disabled == null || row.disabled === false, 'unknown-preset-activation');
    return row.group ? enabledRows(row.config, name) : [row];
  });
}

function skillProviders(row) {
  const providers = enabledRows(row.config.plugins, packageName);
  requireCondition(providers.length <= 1, 'ambiguous-filesystem-provider');
  return providers;
}

async function probe() {
  requireCondition(profile === 'desktop' && [install, home, cwd].every(p => p && isAbsolute(p)), 'desktop-profile-unavailable');
  const anchor = join(install, 'package.json');
  const resolve = createRequire(anchor).resolve;
  const dependencies = dirname(install);
  const load = id => import(pathToFileURL(join(dependencies, id.split('/').at(-1), 'lib', 'index.js')).href);
  const app = await load('@deepseek-ai/dsh-app-boot');
  const dir = join(home, 'profiles', profile);
  const loaded = app.loadProfileDirectory('dsh', dir, anchor);
  // Desktop SDKs use either overlays or overlayPaths for command-line patches.
  const patches = app.readProfilePatches('dsh', {
    name: profile, dir, installAnchor: anchor, home, overlays: [], overlayPaths: [],
  }, loaded);
  const entries = app.composeEntries([patches]);
  const presets = enabledRows(entries, '@deepseek-ai/dsh-agent-preset');
  if (preset === '--list-presets') {
    const ids = presets.filter(row => skillProviders(row).length).map(row => row.config.id).sort();
    requireCondition(ids.length > 0, 'no-enabled-skill-presets');
    requireCondition(new Set(ids).size === ids.length && ids.every(id => typeof id === 'string'
      && /^[a-z0-9]+(?:-[a-z0-9]+)*$/u.test(id)), 'invalid-preset-list');
    return { ok: true, presets: ids };
  }
  const rows = presets.filter(row => row.config?.id === preset);
  requireCondition(rows.length === 1, 'preset-unavailable');
  const providers = skillProviders(rows[0]);
  requireCondition(providers.length === 1, 'preset-filesystem-provider-unavailable');
  const declared = providers[0].config ?? {};
  const config = { ...declared, watch: false };
  config.customSkillDirs = (declared.customSkillDirs ?? []).map(root => {
    if (typeof root === 'string' && isAbsolute(root)) return root;
    requireCondition(root?.__jsExpr === PRESET_SKILL_ROOT, 'unknown-preset-directory-expression');
    return join(dirname(resolve('@deepseek-ai/dsh-agent-preset/package.json')), 'skills');
  });
  requireCondition(!JSON.stringify(config).includes('"__jsExpr"'), 'unknown-provider-expression');

  const { Context } = await load('@deepseek-ai/cordis');
  const { createScope } = await load('@deepseek-ai/dsh-scope');
  const { SkillRegistry, isUserInvocable } = await load('@deepseek-ai/dsh-skill');
  const filesystem = await load(packageName);
  const ctx = new Context();
  try {
    await ctx.plugin(SkillRegistry);
    const key = {};
    const scope = createScope(ctx, key);
    try {
      await scope.ctx.plugin(filesystem, config);
      const registry = ctx.get('skills');
      const options = { cwd, scope: key, signal: AbortSignal.timeout(25000) };
      const snapshot = await registry.snapshot(options);
      requireCondition(snapshot.complete === true, 'incomplete-discovery');
      if (name === '--check-menu') return checkMenu(snapshot.skills, isUserInvocable);
      const entry = snapshot.skills.find(skill => skill.name === name);
      requireCondition(entry?.source === 'user-dsh' && entry.path, 'skill-not-discovered-from-user-dsh');
      const definition = await registry.get(name, options);
      requireCondition(definition?.name === name && definition.path === entry.path && definition.source === entry.source && definition.content?.trim(), 'skill-body-unavailable');
      const { modelInvocable, userInvocable } = definition.invocation;
      requireCondition(typeof modelInvocable === 'boolean' && typeof userInvocable === 'boolean'
        && modelInvocable === entry.invocation.modelInvocable && userInvocable === entry.invocation.userInvocable, 'invocation-policy-mismatch');
      const sha256 = createHash('sha256').update(await readFile(entry.path)).digest('hex');
      return { ok: true, preset, source: entry.source, path: await realpath(entry.path), sha256, modelInvocable, userInvocable, bodyLoaded: true };
    } finally {
      await scope.dispose();
    }
  } finally {
    await ctx.fiber.dispose();
  }
}

try {
  const result = await probe();
  process.stdout.write(`${JSON.stringify(result)}\n`);
  if (!result.ok) process.exitCode = 1;
} catch (error) {
  const known = /^[a-z]+(?:-[a-z]+)+$/u.test(error?.message ?? '');
  process.stdout.write(`${JSON.stringify({ ok: false, reason: known ? error.message : 'dsh-runtime-probe-failed' })}\n`);
  process.exitCode = 1;
}
