if ($env:CODEX_REMOTE_EXECUTION_TARGET -ne 'office') { throw 'Remote execution context required: office' }
$ErrorActionPreference = 'Stop'
if ($env:USERNAME -ne 'Administrator') { throw 'Unexpected office profile owner' }

# Use the installed Electron runtime to resolve the YAML parser inside app.asar.
$desktop = 'D:/Apps/DeepSeek Harness/DeepSeek Harness.exe'
$profilePath = Join-Path $env:USERPROFILE '.dsh/profiles/desktop/cordis.patch.yml'
$scriptText = @'
const fs = require('node:fs');
const manifest = 'D:/Apps/DeepSeek Harness/resources/app.asar/dsh/node_modules/@deepseek-ai/dsh/package.json';
const app = require('node:module').createRequire(manifest);
const {name, version} = app(manifest);
if (!process.versions.electron || name !== '@deepseek-ai/dsh') throw Error('unexpected installation');
const raw = fs.readFileSync(process.argv[1]);
const rows = app('yaml').parse(raw.toString('utf8'));
const providers = rows.filter(row => row.id === 'llm-pi-ai');
if (providers.length !== 1) throw Error('ambiguous adapter');
const {api, baseURL, models} = providers[0].config.providers['magpie-responses'];
const selected = rows.filter(row => row.id === 'agent-default-model')
  .map(({config}) => ({provider: config.provider, model: config.model, effort: config.reasoningEffort}));
const catalog = models.filter(model => model.id.startsWith('ai/'))
  .map(({id, contextWindow, maxTokens, reasoningEfforts}) => ({id, window: contextWindow, maxTokens, efforts: reasoningEfforts}));
const hash = require('node:crypto').createHash('sha256').update(raw).digest('hex');
const localGateway = /^http:\/\/127\.0\.0\.1:3425\/v1\/?$/.test(baseURL);
console.log(JSON.stringify({version, hash, api, localGateway, selected, models: catalog}));
'@
$start = [Diagnostics.ProcessStartInfo]::new($desktop)
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$start.Environment['ELECTRON_RUN_AS_NODE'] = '1'
$start.RedirectStandardOutput = $start.RedirectStandardError = $true
$start.StandardOutputEncoding = $start.StandardErrorEncoding = [Text.Encoding]::UTF8
foreach ($argValue in @('-e', $scriptText, '--', $profilePath)) { $start.ArgumentList.Add($argValue) }
$proc = [Diagnostics.Process]::Start($start)
try {
    $output = $proc.StandardOutput.ReadToEndAsync()
    # Never include raw parser errors: they may quote the private profile.
    $discard = $proc.StandardError.ReadToEndAsync()
    if (!$proc.WaitForExit(15000)) { $proc.Kill(); throw 'Desktop profile read timed out' }
    if ($proc.ExitCode -ne 0) { throw 'Desktop profile unreadable or adapter ambiguous' }
    $dsh = $output.Result | ConvertFrom-Json
} finally { $proc.Dispose() }

try {
    $live = Invoke-RestMethod -Uri 'http://127.0.0.1:3425/v1/models' -NoProxy -TimeoutSec 8 -MaximumRedirection 0
} catch { $live = $null }
$ok = $live.data -is [array]
$spec = @($live.data | Where-Object { $_.id -clike 'ai/*' } |
    Select-Object id, context_window, max_output_tokens, reasoning_levels)
if ($dsh.hash -ne (Get-FileHash -LiteralPath $profilePath).Hash) { throw 'Profile changed during observation' }
[ordered]@{
    computer = $env:COMPUTERNAME; observation = [guid]::NewGuid().ToString('D')
    dsh = $dsh; gatewayOK = $ok; gateway = @($spec | ForEach-Object { $_.id }); spec = $spec
} | ConvertTo-Json -Depth 8 -Compress
