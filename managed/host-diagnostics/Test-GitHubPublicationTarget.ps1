#requires -Version 7.4
[CmdletBinding()]
param([string]$EvidenceRoot = 'D:/agents/run-evidence/github-publication-target-tests')

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$fixture = Join-Path ([IO.Path]::GetFullPath($EvidenceRoot)) ('case-' + [guid]::NewGuid().ToString('N'))
$null = [IO.Directory]::CreateDirectory($fixture)
$entry = Join-Path $PSScriptRoot 'Get-GitHubPublicationTarget.ps1'
$pwsh = Join-Path $PSHOME 'pwsh.exe'
$node = (Get-Command node.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$fakeGh = Join-Path $fixture 'fake-gh.cjs'
$runner = Join-Path $fixture 'run.ps1'
$cases = [Collections.Generic.List[object]]::new()

[IO.File]::WriteAllText($fakeGh, @'
const fs = require('fs');
const state = JSON.parse(fs.readFileSync(process.env.GITHUB_TARGET_TEST_STATE, 'utf8'));
const args = process.argv.slice(2);
const expected = ['api', '--hostname', 'github.com', '--method', 'GET', 'repos/Baker4real/kimi-switch-private', '--jq'];
if (args.length !== 8) {
  process.stderr.write('Unexpected argument count\n');
  process.exit(8);
}
for (let i = 0; i < expected.length; i++) {
  if (args[i] !== expected[i]) {
    process.stderr.write('Unexpected request\n');
    process.exit(8);
  }
}
fs.writeFileSync(state.callsPath, JSON.stringify(args), 'utf8');
if (state.mode === 'api-error') {
  process.stdout.write('fixture-sensitive-payload\n');
  process.stderr.write(String(state.ghStderr) + '\n');
  process.exit(Number(state.ghExitCode));
}
if (state.mode === 'invalid-json') {
  process.stdout.write('fixture-sensitive-payload\n');
  process.exit(0);
}
process.stdout.write(JSON.stringify(state.response) + '\n');
process.exit(0);
'@, $utf8)

[IO.File]::WriteAllText($runner, @'
$ErrorActionPreference = 'Stop'
$state = [IO.File]::ReadAllText($env:GITHUB_TARGET_TEST_STATE) | ConvertFrom-Json -AsHashtable
$parameters = @{ Repository = 'Baker4real/kimi-switch-private'; ExpectedOwner = 'Baker4real' }
if (-not $state.ContainsKey('pathRoot')) { $parameters.GhCommand = @($state.node, $state.fakeGh) }
if ($state.ContainsKey('visibility')) { $parameters.ExpectedVisibility = $state.visibility }
foreach ($key in $state.parameterOverrides.Keys) { $parameters[$key] = $state.parameterOverrides[$key] }
if ($state.ContainsKey('capture')) {
    # 代理在自己会话里卡门禁的写法：接住结果，再读 $LASTEXITCODE。
    $captured = @(& $state.entry @parameters)
    [Console]::Out.WriteLine((@{ captured = $captured; exitCode = $LASTEXITCODE } | ConvertTo-Json -Compress))
    exit 0
}
& $state.entry @parameters
exit $LASTEXITCODE
'@, $utf8)

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function New-CaseState([string]$Name, [hashtable]$Overrides = @{}) {
    $statePath = Join-Path $fixture ($Name + '.json')
    $callsPath = Join-Path $fixture ($Name + '.calls.json')
    $state = @{
        entry = $entry; pwsh = $pwsh; node = $node; fakeGh = $fakeGh; callsPath = $callsPath
        mode = 'ok'; visibility = 'public'; parameterOverrides = @{}
        ghStderr = 'fixture-sensitive-payload'; ghExitCode = 1
        response = @{ full_name = 'Baker4real/kimi-switch-private'; owner = @{ login = 'Baker4real' }; visibility = 'public'; private = $false; default_branch = 'main'; permissions = @{ push = $true } }
    }
    foreach ($key in $Overrides.Keys) { $state[$key] = $Overrides[$key] }
    if ($Overrides.ContainsKey('visibility') -and $null -eq $Overrides.visibility) { $state.Remove('visibility') }
    [IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json -Depth 8), $utf8)
    return @{ state = $state; statePath = $statePath; callsPath = $callsPath }
}

function Invoke-CaseInProcess([string]$Name, [hashtable]$Overrides = @{}) {
    $built = New-CaseState $Name $Overrides
    $state = $built.state
    $parameters = @{ Repository = 'Baker4real/kimi-switch-private'; ExpectedOwner = 'Baker4real' }
    if (-not $state.ContainsKey('pathRoot')) { $parameters.GhCommand = @($node, $fakeGh) }
    if ($state.ContainsKey('visibility')) { $parameters.ExpectedVisibility = $state.visibility }
    foreach ($key in $state.parameterOverrides.Keys) { $parameters[$key] = $state.parameterOverrides[$key] }
    $prevStateEnv = [Environment]::GetEnvironmentVariable('GITHUB_TARGET_TEST_STATE', 'Process')
    $prevPathEnv = [Environment]::GetEnvironmentVariable('PATH', 'Process')
    [Environment]::SetEnvironmentVariable('GITHUB_TARGET_TEST_STATE', $built.statePath, 'Process')
    if ($state.ContainsKey('pathRoot')) {
        [Environment]::SetEnvironmentVariable('PATH', ($state.pathRoot + [IO.Path]::PathSeparator + $prevPathEnv), 'Process')
    }
    $global:LASTEXITCODE = 0
    try {
        $raw = @(& $entry @parameters 2>&1)
        $exitCode = [int]$global:LASTEXITCODE
        $errRecords = @($raw | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] })
        $outLines = @($raw | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] } | ForEach-Object { [string]$_ })
        $err = ($errRecords | ForEach-Object { $_.ToString() }) -join "`n"
        $out = $outLines -join "`n"
        Assert-True (-not ($out + $err).Contains('fixture-sensitive-payload')) '预检泄露了原始 API 载荷。'
        Assert-True ([string]::IsNullOrWhiteSpace($err)) '预检应只返回结构化 JSON。'
        if ($state.ContainsKey('capture')) {
            return @{ result = @{ captured = $outLines; exitCode = $exitCode }; exitCode = 0; callsPath = $built.callsPath }
        }
        $result = $out | ConvertFrom-Json -AsHashtable
        return @{ result = $result; exitCode = $exitCode; callsPath = $built.callsPath }
    } finally {
        [Environment]::SetEnvironmentVariable('GITHUB_TARGET_TEST_STATE', $prevStateEnv, 'Process')
        if ($state.ContainsKey('pathRoot')) {
            [Environment]::SetEnvironmentVariable('PATH', $prevPathEnv, 'Process')
        }
        [Console]::OutputEncoding = $utf8
        $global:LASTEXITCODE = 0
    }
}

function Start-CaseProcess([string]$Name, [hashtable]$Overrides = @{}) {
    $built = New-CaseState $Name $Overrides
    $state = $built.state
    $psi = [Diagnostics.ProcessStartInfo]::new()
    $psi.FileName = $pwsh
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = $utf8
    $psi.StandardErrorEncoding = $utf8
    $psi.Environment['GITHUB_TARGET_TEST_STATE'] = $built.statePath
    if ($state.ContainsKey('pathRoot')) { $psi.Environment['PATH'] = $state.pathRoot + [IO.Path]::PathSeparator + $env:PATH }
    foreach ($argument in @('-NoProfile', '-NonInteractive', '-File', $runner)) { $psi.ArgumentList.Add($argument) }
    $process = [Diagnostics.Process]::Start($psi)
    return [pscustomobject]@{
        name = $Name
        process = $process
        stdout = $process.StandardOutput.ReadToEndAsync()
        stderr = $process.StandardError.ReadToEndAsync()
        callsPath = $built.callsPath
    }
}

function Complete-CaseProcess($Handle) {
    $process = $Handle.process
    try {
        if (-not $process.WaitForExit(15000)) { throw '预检测试超时。' }
        $out = $Handle.stdout.GetAwaiter().GetResult()
        $err = $Handle.stderr.GetAwaiter().GetResult()
        Assert-True (-not ($out + $err).Contains('fixture-sensitive-payload')) '预检泄露了原始 API 载荷。'
        Assert-True ([string]::IsNullOrWhiteSpace($err)) '预检应只返回结构化 JSON。'
        $result = $out | ConvertFrom-Json -AsHashtable
        return @{ result = $result; exitCode = $process.ExitCode; callsPath = $Handle.callsPath }
    } finally {
        if (-not $process.HasExited) { $process.Kill($true); $null = $process.WaitForExit(5000) }
        $process.Dispose()
    }
}

$pathRoot = Join-Path $fixture 'path-gh'
$null = [IO.Directory]::CreateDirectory($pathRoot)
$shim = Join-Path $pathRoot 'gh.ps1'
[IO.File]::WriteAllText($shim, "& '$($node.Replace("'", "''"))' '$($fakeGh.Replace("'", "''"))' @args`nexit `$LASTEXITCODE`n", $utf8)

$apiFailureSamples = @(
    @{ stderr = 'gh: fixture-sensitive-payload (HTTP 404)'; exitCode = 1; reason = 'http_404' }
    @{ stderr = 'Get "https://fixture-sensitive-payload@api.example.invalid/repos/x": EOF'; exitCode = 1; reason = 'network_eof' }
    @{ stderr = 'fixture-sensitive-payload: i/o timeout'; exitCode = 1; reason = 'network_timeout' }
    @{ stderr = 'proxyconnect tcp: dial tcp fixture-sensitive-payload: connectex: refused'; exitCode = 1; reason = 'network_connection' }
    @{ stderr = 'To get started with GitHub CLI, please run:  gh auth login'; exitCode = 4; reason = 'auth_required' }
)
$inProcessSamples = @(
    @{ visibility = 'public'; status = 'ready'; exitCode = 0 }
    @{ visibility = 'private'; status = 'mismatch'; exitCode = 2 }
)

$procSpecs = @(
    @{ key = 'public-name-private'; overrides = @{} }
    @{ key = 'missing-permission-is-error'; overrides = @{ response = @{ full_name = 'Baker4real/kimi-switch-private'; owner = @{ login = 'Baker4real' }; visibility = 'public'; private = $false; default_branch = 'main' } } }
    @{ key = 'private-matches-confirmed-visibility'; overrides = @{ visibility = 'private'; response = @{ full_name = 'Baker4real/kimi-switch-private'; owner = @{ login = 'Baker4real' }; visibility = 'private'; private = $true; default_branch = 'main'; permissions = @{ push = $true } } } }
    @{ key = 'unconfirmed-visibility-is-observed'; overrides = @{ visibility = $null } }
    @{ key = 'visibility-mismatch'; overrides = @{ visibility = 'private' } }
    @{ key = 'owner-mismatch'; overrides = @{ response = @{ full_name = 'DifferentOwner/kimi-switch-private'; owner = @{ login = 'DifferentOwner' }; visibility = 'public'; private = $false; default_branch = 'main'; permissions = @{ push = $true } } } }
    @{ key = 'branch-mismatch'; overrides = @{ response = @{ full_name = 'Baker4real/kimi-switch-private'; owner = @{ login = 'Baker4real' }; visibility = 'public'; private = $false; default_branch = 'release'; permissions = @{ push = $true } } } }
    @{ key = 'write-permission-missing'; overrides = @{ response = @{ full_name = 'Baker4real/kimi-switch-private'; owner = @{ login = 'Baker4real' }; visibility = 'public'; private = $false; default_branch = 'main'; permissions = @{ push = $false } } } }
    @{ key = 'api-failure-is-redacted'; overrides = @{ mode = 'api-error' } }
) + @($apiFailureSamples | ForEach-Object {
    @{ key = ('api-failure-' + $_.reason); overrides = @{ mode = 'api-error'; ghStderr = $_.stderr; ghExitCode = $_.exitCode } }
}) + @(
    @{ key = 'invalid-json-is-redacted'; overrides = @{ mode = 'invalid-json' } }
    @{ key = 'inconsistent-visibility-is-error'; overrides = @{ response = @{ full_name = 'Baker4real/kimi-switch-private'; owner = @{ login = 'Baker4real' }; visibility = 'public'; private = $true; default_branch = 'main'; permissions = @{ push = $true } } } }
    @{ key = 'string-permission-is-error'; overrides = @{ response = @{ full_name = 'Baker4real/kimi-switch-private'; owner = @{ login = 'Baker4real' }; visibility = 'public'; private = $false; default_branch = 'main'; permissions = @{ push = 'false' } } } }
    @{ key = 'extra-fields-not-exposed'; overrides = @{ response = @{ full_name = 'Baker4real/kimi-switch-private'; owner = @{ login = 'Baker4real' }; visibility = 'public'; private = $false; default_branch = 'main'; permissions = @{ push = $true }; token = 'fixture-sensitive-payload' } } }
    @{ key = 'array-response-is-error'; overrides = @{ response = @('unexpected') } }
    @{ key = 'invalid-input-not-echoed'; overrides = @{ parameterOverrides = @{ Repository = 'https://fixture-sensitive-payload@example.invalid/Baker4real/repo' } } }
) + @($inProcessSamples | ForEach-Object {
    @{ key = ('in-process-capture-' + $_.status); overrides = @{ capture = $true; visibility = $_.visibility } }
}) + @(
    @{ key = 'production-gh-resolved-from-path'; overrides = @{ pathRoot = $pathRoot } }
)

$runResults = @{}
$runErrors = @{}
# Keep 2 real outer pwsh subprocess smokes (exit 0 PATH-resolved production path + exit 2 visibility-mismatch); run the other 21 cases in-process.
$subprocessKeys = @('production-gh-resolved-from-path', 'visibility-mismatch')
$active = [Collections.Generic.List[object]]::new()
try {
    foreach ($spec in $procSpecs) {
        if ($spec.key -in $subprocessKeys) {
            $active.Add((Start-CaseProcess $spec.key $spec.overrides))
        }
    }
    foreach ($spec in $procSpecs) {
        if ($spec.key -notin $subprocessKeys) {
            try {
                $runResults[$spec.key] = Invoke-CaseInProcess $spec.key $spec.overrides
            } catch {
                $runErrors[$spec.key] = $_.Exception.Message
            }
        }
    }
    foreach ($handle in $active) {
        try {
            $runResults[$handle.name] = Complete-CaseProcess $handle
        } catch {
            $runErrors[$handle.name] = $_.Exception.Message
        }
    }
} finally {
    foreach ($handle in $active) {
        try { if (-not $handle.process.HasExited) { $handle.process.Kill($true) } } catch {}
        try { $handle.process.Dispose() } catch {}
    }
}

function Get-CaseRun([string]$Name) {
    if ($runErrors.ContainsKey($Name)) { throw $runErrors[$Name] }
    return $runResults[$Name]
}

function Assert-Case([string]$Name, [scriptblock]$Check) {
    try { & $Check; $cases.Add(@{ name = $Name; status = 'passed' }) }
    catch { $cases.Add(@{ name = $Name; status = 'failed'; message = $_.Exception.Message }) }
}

Assert-Case 'public-name-private' {
    $run = Get-CaseRun 'public-name-private'
    Assert-True ($run.exitCode -eq 0 -and $run.result.status -eq 'ready' -and $run.result.ready) '公开仓库不应从名字被误判为私有。'
    Assert-True ($run.result.visibility -eq 'public' -and $run.result.repository -eq 'Baker4real/kimi-switch-private') '返回的仓库和可见性不正确。'
    Assert-True (Test-Path -LiteralPath $run.callsPath) '应通过固定 GET 请求获得元数据。'
}

Assert-Case 'missing-permission-is-error' {
    $run = Get-CaseRun 'missing-permission-is-error'
    Assert-True ($run.exitCode -eq 1 -and $run.result.status -eq 'error' -and -not $run.result.ready) '缺少权限信息应关闭发布判定。'
    Assert-True ($run.result.errorCode -eq 'invalid_repository_metadata') '应返回稳定的元数据错误代码。'
}

Assert-Case 'private-matches-confirmed-visibility' {
    $run = Get-CaseRun 'private-matches-confirmed-visibility'
    Assert-True ($run.exitCode -eq 0 -and $run.result.ready -and $run.result.visibility -eq 'private') '已确认的私有目标应匹配。'
}

Assert-Case 'unconfirmed-visibility-is-observed' {
    $run = Get-CaseRun 'unconfirmed-visibility-is-observed'
    Assert-True ($run.exitCode -eq 0 -and $run.result.status -eq 'observed' -and -not $run.result.ready) '未给可见性预期时只能报告观察结果。'
    Assert-True ($null -eq $run.result.expected.visibility) '不得从名称补出可见性预期。'
}

Assert-Case 'visibility-mismatch' {
    $run = Get-CaseRun 'visibility-mismatch'
    Assert-True ($run.exitCode -eq 2 -and $run.result.status -eq 'mismatch' -and -not $run.result.ready) '公开与私有不符时必须非成功退出。'
    Assert-True ($run.result.reasons -contains 'visibility_mismatch' -and $run.result.visibility -eq 'public') '应保留真实可见性并标出错配原因。'
}

Assert-Case 'owner-mismatch' {
    $run = Get-CaseRun 'owner-mismatch'
    Assert-True ($run.exitCode -eq 2 -and -not $run.result.ready -and $run.result.reasons -contains 'owner_mismatch' -and $run.result.reasons -contains 'repository_mismatch') '转移后的仓库应明确报告身份不匹配。'
}

Assert-Case 'branch-mismatch' {
    $run = Get-CaseRun 'branch-mismatch'
    Assert-True ($run.exitCode -eq 2 -and -not $run.result.ready -and $run.result.reasons -contains 'branch_mismatch') '默认分支变化必须非成功退出。'
}

Assert-Case 'write-permission-missing' {
    $run = Get-CaseRun 'write-permission-missing'
    Assert-True ($run.exitCode -eq 2 -and -not $run.result.ready -and $run.result.reasons -contains 'write_permission_missing') '只有读取权限时不得报告 ready。'
}

Assert-Case 'api-failure-is-redacted' {
    $run = Get-CaseRun 'api-failure-is-redacted'
    Assert-True ($run.exitCode -eq 1 -and $run.result.status -eq 'error' -and -not $run.result.ready -and $run.result.errorCode -eq 'github_api_failed') 'API 失败必须返回稳定错误且不泄露原始载荷。'
    Assert-True ((@($run.result.reasons) -join ',') -eq 'unclassified,gh_exit_1') '无法归类的 gh 失败只回报 unclassified 和退出码。'
}

Assert-Case 'api-failure-reason-classes' {
    foreach ($sample in $apiFailureSamples) {
        $run = Get-CaseRun ('api-failure-' + $sample.reason)
        Assert-True ($run.exitCode -eq 1 -and $run.result.errorCode -eq 'github_api_failed') "$($sample.reason): gh 失败必须返回 github_api_failed。"
        Assert-True ((@($run.result.reasons) -join ',') -eq "$($sample.reason),gh_exit_$($sample.exitCode)") "$($sample.reason): reasons 应为类别加 gh 退出码。"
    }
}

Assert-Case 'invalid-json-is-redacted' {
    $run = Get-CaseRun 'invalid-json-is-redacted'
    Assert-True ($run.exitCode -eq 1 -and $run.result.status -eq 'error' -and $run.result.errorCode -eq 'github_query_or_json_failed') 'JSON 解析失败必须关闭判定。'
}

Assert-Case 'inconsistent-visibility-is-error' {
    $run = Get-CaseRun 'inconsistent-visibility-is-error'
    Assert-True ($run.exitCode -eq 1 -and $run.result.errorCode -eq 'invalid_repository_metadata') '可见性字段矛盾时应报错。'
}

Assert-Case 'string-permission-is-error' {
    $run = Get-CaseRun 'string-permission-is-error'
    Assert-True ($run.exitCode -eq 1 -and -not $run.result.ready -and $run.result.errorCode -eq 'invalid_repository_metadata') '字符串权限不得按 PowerShell 真值转成允许写入。'
}

Assert-Case 'extra-fields-not-exposed' {
    $run = Get-CaseRun 'extra-fields-not-exposed'
    Assert-True ($run.exitCode -eq 0 -and $run.result.ready -and -not $run.result.ContainsKey('token')) '只允许回报发布目标字段白名单。'
}

Assert-Case 'array-response-is-error' {
    $run = Get-CaseRun 'array-response-is-error'
    Assert-True ($run.exitCode -eq 1 -and $run.result.errorCode -eq 'invalid_repository_metadata') '仓库元数据必须是对象。'
}

Assert-Case 'invalid-input-not-echoed' {
    $run = Get-CaseRun 'invalid-input-not-echoed'
    Assert-True ($run.exitCode -eq 1 -and $run.result.errorCode -eq 'invalid_arguments' -and -not (Test-Path -LiteralPath $run.callsPath)) '无效仓库参数应在网络调用之前被拒绝。'
}

Assert-Case 'in-process-capture' {
    foreach ($sample in $inProcessSamples) {
        $run = Get-CaseRun ('in-process-capture-' + $sample.status)
        $captured = @($run.result.captured)
        Assert-True ($captured.Count -eq 1) "$($sample.status): 同一会话里调用应接住一行 JSON，实际接住 $($captured.Count) 行。"
        $result = $captured[0] | ConvertFrom-Json -AsHashtable
        Assert-True ($result.status -eq $sample.status -and $run.result.exitCode -eq $sample.exitCode) "$($sample.status): 同一会话里应拿到状态和退出码。"
    }
}

# 生产路径：不传 GhCommand，按 PATH 解析 gh。PATH 最前面放转发到替身的 gh.ps1（jq 表达式含引号和管道，
# 经 gh.cmd 的 %* 会被 cmd 重新解析），并先确认解析到它，免得真 gh 发请求。
Assert-Case 'production-gh-resolved-from-path' {
    $previousPath = $env:PATH
    $env:PATH = $pathRoot + [IO.Path]::PathSeparator + $env:PATH
    try { $resolved = Get-Command -Name gh | Select-Object -First 1 } finally { $env:PATH = $previousPath }
    Assert-True ($resolved.Source -eq $shim) ('gh 应解析到替身 {0}，实际是 {1}' -f $shim, $resolved.Source)
    $run = Get-CaseRun 'production-gh-resolved-from-path'
    Assert-True ($run.exitCode -eq 0 -and $run.result.status -eq 'ready' -and (Test-Path -LiteralPath $run.callsPath)) '不传 GhCommand 时应按 PATH 解析 gh 并得到 ready。'
}

$failed = @($cases | Where-Object status -eq 'failed').Count
$summary = [ordered]@{
    status = $(if ($failed -eq 0) { 'passed' } else { 'failed' })
    cases = $cases.Count
    results = @($cases | ForEach-Object {
        $item = [ordered]@{ name = $_.name; passed = ($_.status -eq 'passed') }
        if ($_.ContainsKey('message')) { $item.message = $_.message }
        [pscustomobject]$item
    })
}
[IO.File]::WriteAllText((Join-Path $fixture 'result.json'), ($summary | ConvertTo-Json -Depth 6), $utf8)
$summary | ConvertTo-Json -Depth 5 -Compress
if ($failed -gt 0) { exit 1 }
exit 0
