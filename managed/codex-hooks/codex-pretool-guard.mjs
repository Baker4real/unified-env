// Codex PreToolUse adapter over ../claude-hooks/claude-pretool-guard.mjs.
// Triggered from D:\Codex\.codex\hooks.json (PreToolUse, matcher "Bash"); Codex command_runner.rs sets
// CREATE_NO_WINDOW on Windows and wraps PowerShell hook exit codes directly.
// On Windows, Codex exec_command runs in PowerShell 7 while emitting canonical tool_name "Bash" with
// tool_input.command; this adapter translates Bash/PowerShell shell calls into Claude guard's PowerShell
// contract and emits Codex's pre-tool-use.command.output JSON (hookSpecificOutput.permissionDecision: "deny")
// on stdout with exit 0. Any parse or internal error fails open (empty stdout, exit 0) so a broken guard
// never locks out Codex.
import { spawnSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const SELF_PATH = fileURLToPath(import.meta.url)
const IS_MAIN = process.argv[1] && SELF_PATH.toLowerCase() === process.argv[1].toLowerCase()
const SELF_TEST = process.argv.includes('--self-test') || process.argv.includes('--codex-self-test')

if (IS_MAIN && process.argv.includes('--self-test') && !process.env.CODEX_GUARD_SUBTEST) {
  // Re-exec with closed stdin and --codex-self-test so claude-pretool-guard.mjs neither
  // exits early with its own --self-test suite nor blocks waiting on an open stdin pipe.
  const res = spawnSync(process.execPath, [SELF_PATH, '--codex-self-test'], {
    input: '',
    stdio: ['pipe', 'inherit', 'inherit'],
    env: { ...process.env, CODEX_GUARD_SUBTEST: '1' }
  })
  process.exit(res.status ?? 1)
}

const STDIN = IS_MAIN && !SELF_TEST ? readStdin() : ''

// Codex runs outside Claude Desktop's MSIX package; ensure MSIX-only rules never fire here.
delete process.env.CLAUDE_CODE_ENTRYPOINT

let evaluate = null
try {
  ;({ evaluate } = await import('../claude-hooks/claude-pretool-guard.mjs'))
} catch (err) {
  if (IS_MAIN && !SELF_TEST) {
    // Fail open if the shared guard module cannot be loaded so Codex is never locked out.
    process.exit(0)
  }
  throw err
}

function readStdin() {
  try {
    return readFileSync(0, 'utf8')
  } catch {
    return ''
  }
}

export function translatePayload(input) {
  if (!input || typeof input !== 'object') return null
  const name = String(input.tool_name || '').trim()
  const args = input.tool_input && typeof input.tool_input === 'object' ? input.tool_input : {}
  const cwd = String(input.cwd || '')

  if (name === 'Bash' || name === 'PowerShell') {
    const command = typeof args.command === 'string' ? args.command : ''
    if (!command) return null
    return {
      tool_name: 'PowerShell',
      tool_input: { command },
      cwd
    }
  }
  return null
}

export function decide(input, io) {
  const translated = translatePayload(input)
  if (!translated) return null
  const reason = io ? evaluate(translated, io) : evaluate(translated)
  if (!reason) return null
  return {
    hookSpecificOutput: {
      hookEventName: 'PreToolUse',
      permissionDecision: 'deny',
      permissionDecisionReason: reason
    }
  }
}

function runSelfTest() {
  const stubIo = {
    env: process.env,
    read: () => null,
    parameterError: () => null,
    excludedPortRanges: () => [{ start: 9356, end: 9455, administered: false }]
  }
  const cases = [
    [
      'deny Bash unquoted single-dash dot arg (magpie)',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: "& 'D:\\Apps\\magpie\\magpie.com' provider models ai -deepseek-v4.1-flash-1214" },
        cwd: 'D:\\repo'
      },
      true
    ],
    [
      'deny Bash unquoted single-dash dot arg (java -D)',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: 'java -Dfoo.bar=1 Main' },
        cwd: 'D:\\repo'
      },
      true
    ],
    [
      'allow Bash quoted single-dash dot arg',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: "& 'D:\\Apps\\magpie\\magpie.com' provider models ai '-deepseek-v4.1-flash-1214'" },
        cwd: 'D:\\repo'
      },
      false
    ],
    [
      'allow Bash double-dash dot flag and colon parameter',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: 'curl --http1.1 https://example.com; Get-Item -Path:foo.bar' },
        cwd: 'D:\\repo'
      },
      false
    ],
    [
      'deny Bash unquoted comma list',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: 'gh issue view 1 --json number,title' },
        cwd: 'D:\\repo'
      },
      true
    ],
    [
      'deny Bash rg wildcard path',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: 'rg -n foo "$env:APPDATA\\x\\*.js"' },
        cwd: 'D:\\repo'
      },
      true
    ],
    [
      'allow Bash rg -g glob',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: "rg -n foo D:\\agents\\projects\\home-network -g '*.js'" },
        cwd: 'D:\\repo'
      },
      false
    ],
    [
      'deny Bash Remove-Item -Recurse -Force',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: 'Remove-Item -Recurse -Force D:\\agents\\tmp\\foo' },
        cwd: 'D:\\repo'
      },
      true
    ],
    [
      'deny Bash trailing exit',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: 'Get-ChildItem .; exit 0' },
        cwd: 'D:\\repo'
      },
      true
    ],
    [
      'allow Bash python here-string with rm variable',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: "@'\n# host's check\nrm = 1\n'@ | python -" },
        cwd: 'D:\\repo'
      },
      false
    ],
    [
      'allow Bash HKCU write (non-MSIX host)',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: "Set-ItemProperty -LiteralPath 'HKCU:\\Software\\X' -Name a -Value 1" },
        cwd: 'D:\\repo'
      },
      false
    ],
    [
      'deny Bash MSIX OpenAI.Codex AppData junction',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: 'cmd /c mklink /J "C:\\Users\\Administrator\\AppData\\Local\\OpenAI\\Codex" "D:\\AppData-Moved\\Local\\OpenAI\\Codex"' },
        cwd: 'D:\\repo'
      },
      true
    ],
    [
      'allow Bash non-MSIX .codex junction',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: 'cmd /c mklink /J "C:\\Users\\Administrator\\.codex" "D:\\AppData-Moved\\UserProfile\\.codex"' },
        cwd: 'D:\\repo'
      },
      false
    ],
    [
      'deny Bash curl -o $null (Rule 30)',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: 'curl.exe -sS -o $null -w "%{http_code}" https://example.com' },
        cwd: 'D:\\repo'
      },
      true
    ],
    [
      'allow Bash curl -o NUL (Rule 30)',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: 'curl.exe -sS -o NUL -w "%{http_code}" https://example.com' },
        cwd: 'D:\\repo'
      },
      false
    ],
    [
      'deny Bash cli.bat auto --auto-port 9420 in excluded range (Rule 31)',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: 'cli.bat auto --project D:\\repo --auto-port 9420' },
        cwd: 'D:\\repo'
      },
      true
    ],
    [
      'allow Bash cli.bat auto --auto-port 15080 outside excluded range (Rule 31)',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: 'cli.bat auto --project D:\\repo --auto-port 15080' },
        cwd: 'D:\\repo'
      },
      false
    ],
    [
      'deny Bash Copy-Item -LiteralPath with wildcard (Rule 32)',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: "Copy-Item -LiteralPath (Join-Path $src 'study-health-guard\\*') -Destination $dst" },
        cwd: 'D:\\repo'
      },
      true
    ],
    [
      'allow Bash Get-ChildItem -LiteralPath with separate -Filter wildcard (Rule 32)',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        tool_input: { command: "Get-ChildItem -LiteralPath 'D:\\agents\\run-evidence' -Directory -Filter '*skill*'" },
        cwd: 'D:\\repo'
      },
      false
    ],
    [
      'allow unknown tool (apply_patch)',
      {
        hook_event_name: 'PreToolUse',
        tool_name: 'apply_patch',
        tool_input: { patch: '*** Begin Patch' },
        cwd: 'D:\\repo'
      },
      false
    ]
  ]
  let failed = 0
  for (const [label, payload, expectDeny] of cases) {
    const out = decide(payload, stubIo)
    const isDeny = Boolean(
      out &&
      out.hookSpecificOutput &&
      out.hookSpecificOutput.hookEventName === 'PreToolUse' &&
      out.hookSpecificOutput.permissionDecision === 'deny' &&
      typeof out.hookSpecificOutput.permissionDecisionReason === 'string' &&
      out.hookSpecificOutput.permissionDecisionReason.trim().length > 0
    )
    if (isDeny !== expectDeny) {
      failed++
      console.error(`FAIL [${label}]: got ${JSON.stringify(out)}, expectDeny=${expectDeny}`)
    }
  }
  console.log(`codex-pretool-guard self-test: ${cases.length - failed}/${cases.length} passed`)
  process.exit(failed ? 1 : 0)
}

function main() {
  try {
    const payload = JSON.parse(STDIN || '{}')
    const out = decide(payload)
    if (out) {
      process.stdout.write(JSON.stringify(out))
    }
  } catch {
    // Fail open on malformed input or internal errors.
  }
}

if (IS_MAIN) {
  if (SELF_TEST) {
    runSelfTest()
  } else {
    main()
  }
}
