[CmdletBinding()]
param([string]$FixtureRoot = 'D:/agents/run-evidence/github-issue-comment-fixtures')

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# scripts\Publish-GitHubIssueComment.ps1 对替身 gh 运行。替身按 FAKE_GH_STATE 指向的 JSON 模拟一个 issue 的
# 评论与标签，并按场景给某类请求注入 EOF：eof-before 表示请求没落地，eof-after 表示已落地但调用方只看到失败。
# 夹具目录复用，各场景只覆盖写单个文件，不递归删除。
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$publishScript = Join-Path $projectRoot 'scripts\Publish-GitHubIssueComment.ps1'
$pwsh = Join-Path $PSHOME 'pwsh.exe'
$nodeExe = (Get-Command -Name node -CommandType Application | Select-Object -First 1).Source
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$FixtureRoot = [IO.Path]::GetFullPath($FixtureRoot)
[void][IO.Directory]::CreateDirectory($FixtureRoot)
$fakeGhPath = Join-Path $FixtureRoot 'fake-gh.cjs'
$statePath = Join-Path $FixtureRoot 'state.json'
$bodyPath = Join-Path $FixtureRoot 'body.md'
$bodyWithoutMarkerPath = Join-Path $FixtureRoot 'body-without-marker.md'
$marker = 'triage-brief:7:probe:2026-10-21'
$markerComment = '<!-- {0} -->' -f $marker

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

[IO.File]::WriteAllText($fakeGhPath, @'
'use strict';
const fs = require('node:fs');
// 替身 gh：只实现 Publish-GitHubIssueComment.ps1 用到的 REST 调用。输出一律 ASCII-only。
const statePath = process.env.FAKE_GH_STATE;
const state = JSON.parse(fs.readFileSync(statePath, 'utf8'));
const args = process.argv.slice(2);
let method = null;
let reqPath = null;
let jq = null;
let paginate = false;
const fields = Object.create(null);
for (let i = 1; i < args.length; i++) {
  const token = args[i];
  if (token === '-X') { method = args[++i]; }
  else if (token === '--paginate') { paginate = true; }
  else if (token === '--jq') { jq = args[++i]; }
  else if (token === '-F' || token === '-f') {
    const pair = args[++i];
    const eq = pair.indexOf('=');
    fields[pair.slice(0, eq)] = pair.slice(eq + 1);
  }
  else { reqPath = token; }
}
if (args[0] !== 'api' || reqPath === null) {
  fs.writeSync(2, 'fake gh: unsupported call\n');
  process.exit(2);
}
// gh api 带字段时默认 POST。
if (method === null) { method = Object.keys(fields).length > 0 ? 'POST' : 'GET'; }
const target = method + ' ' + reqPath;
let route = 'unsupported';
if (/^GET repos\/fixture\/repo\/issues\/7$/.test(target)) route = 'get-issue';
else if (/^GET repos\/fixture\/repo\/issues\/7\/comments\?per_page=100$/.test(target)) route = 'list-comments';
else if (/^POST repos\/fixture\/repo\/issues\/7\/comments$/.test(target)) route = 'post-comment';
else if (/^POST repos\/fixture\/repo\/issues\/7\/labels$/.test(target)) route = 'add-label';
else if (/^DELETE repos\/fixture\/repo\/issues\/7\/labels\/[^/]+$/.test(target)) route = 'delete-label';

const toAsciiJson = (obj) => JSON.stringify(obj).replace(/[^\x00-\x7f]/g, (c) => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'));
const failure = (state.failures || []).find((f) => f.route === route && f.remaining > 0) || null;
if (failure) { failure.remaining -= 1; }
let stdoutLines = [];
let exitCode = 0;
if (!failure || failure.mode === 'eof-after') {
  switch (route) {
    case 'get-issue': {
      const issue = { number: state.issue.number, state: 'open', labels: state.issue.labels.map((name) => ({ name })) };
      stdoutLines = [toAsciiJson(issue)];
      break;
    }
    case 'list-comments': {
      if (!paginate || jq !== '.[] | {html_url, body}') {
        fs.writeSync(2, 'fake gh: unexpected list options\n');
        process.exit(3);
      }
      stdoutLines = state.comments.map((c) => toAsciiJson({ html_url: c.html_url, body: c.body }));
      break;
    }
    case 'post-comment': {
      const id = state.nextId;
      state.nextId = id + 1;
      const body = fs.readFileSync(fields.body.slice(1), 'utf8');
      const comment = { html_url: `https://github.com/fixture/repo/issues/7#issuecomment-${id}`, body };
      state.comments.push(comment);
      stdoutLines = [toAsciiJson(comment)];
      break;
    }
    case 'add-label': {
      const lbl = fields['labels[]'];
      if (!state.issue.labels.includes(lbl)) { state.issue.labels.push(lbl); }
      stdoutLines = ['[]'];
      break;
    }
    case 'delete-label': {
      const label = decodeURIComponent(reqPath.slice(reqPath.lastIndexOf('/') + 1));
      if (state.issue.labels.includes(label)) {
        state.issue.labels = state.issue.labels.filter((item) => item !== label);
      } else {
        fs.writeSync(2, 'gh: Label does not exist (HTTP 404)\n');
        exitCode = 1;
      }
      break;
    }
    default: {
      fs.writeSync(2, 'fake gh: unsupported route\n');
      exitCode = 2;
      break;
    }
  }
}
if (failure) {
  stdoutLines = [];
  fs.writeSync(2, `${method} "https://api.github.com/${reqPath}": EOF\n`);
  exitCode = 1;
}
state.calls.push(route);
fs.writeFileSync(statePath, toAsciiJson(state), 'utf8');
if (stdoutLines.length > 0) {
  fs.writeSync(1, stdoutLines.join('\n') + '\n');
}
process.exit(exitCode);
'@, $utf8)
[IO.File]::WriteAllText($bodyPath, "> 测试评论`n`n第二段：含中文与 ``代码``。`n`n$markerComment`n", $utf8)
[IO.File]::WriteAllText($bodyWithoutMarkerPath, "> 没有 marker 的评论`n", $utf8)

$runnerPath = Join-Path $FixtureRoot 'run-case.ps1'
[IO.File]::WriteAllText($runnerPath, @'
param([string]$PublishScript, [string]$BodyPath, [string]$Marker, [string]$FakeGhPath, [string]$NodePath, [switch]$UsePathGh)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$parameters = @{
    Number = 7
    BodyPath = $BodyPath
    Marker = $Marker
    Repository = 'fixture/repo'
    AddLabels = @('ready-for-agent')
    RemoveLabels = @('needs-triage')
}
if (-not $UsePathGh) {
    $parameters.GhCommandForTest = @($NodePath, $FakeGhPath)
    $parameters.NoRetryDelayForTest = $true
}
& $PublishScript @parameters
exit $LASTEXITCODE
'@, $utf8)

$pathGhRoot = Join-Path $FixtureRoot 'path-gh'
[void][IO.Directory]::CreateDirectory($pathGhRoot)
$pathGhCmd = Join-Path $pathGhRoot 'gh.cmd'
[IO.File]::WriteAllText($pathGhCmd, ("@echo off`r`n`"{0}`" `"{1}`" %*`r`nexit /b %ERRORLEVEL%`r`n" -f $nodeExe, $fakeGhPath), $utf8)

function Set-FakeState([string]$TargetStatePath = $statePath, [object[]]$Comments = @(), [object[]]$Failures = @()) {
    $state = [ordered]@{
        issue = [ordered]@{ number = 7; labels = @('enhancement', 'needs-triage') }
        comments = @($Comments)
        nextId = 100
        failures = @($Failures)
        calls = @()
    }
    [IO.File]::WriteAllText($TargetStatePath, ($state | ConvertTo-Json -Depth 8 -EscapeHandling EscapeNonAscii), $utf8)
}

function Get-FakeState([string]$TargetStatePath = $statePath) {
    return ([IO.File]::ReadAllText($TargetStatePath, $utf8) | ConvertFrom-Json -AsHashtable)
}

function Get-CallCount($State, [string]$Route) {
    return @($State['calls'] | Where-Object { $_ -eq $Route }).Count
}

function Get-MarkerCount($State) {
    return @($State['comments'] | Where-Object { ([string]$_['body']).Contains($markerComment) }).Count
}

function Invoke-PublishInProcess([string]$TargetStatePath, [string]$CaseBodyPath = $bodyPath) {
    $previousState = $env:FAKE_GH_STATE
    $origErr = [Console]::Error
    $errWriter = [IO.StringWriter]::new()
    $env:FAKE_GH_STATE = $TargetStatePath
    $parameters = @{
        Number = 7
        BodyPath = $CaseBodyPath
        Marker = $marker
        Repository = 'fixture/repo'
        AddLabels = @('ready-for-agent')
        RemoveLabels = @('needs-triage')
        GhCommandForTest = @($nodeExe, $fakeGhPath)
        NoRetryDelayForTest = $true
    }
    try {
        [Console]::SetError($errWriter)
        $global:LASTEXITCODE = 0
        $rawOut = @(& $publishScript @parameters 2>&1)
        $exitCode = if ($null -ne $global:LASTEXITCODE) { [int]$global:LASTEXITCODE } else { 0 }
    } finally {
        [Console]::SetError($origErr)
        $errWriter.Dispose()
        $env:FAKE_GH_STATE = $previousState
    }
    $lines = @($rawOut | Where-Object { $_ -isnot [Management.Automation.ErrorRecord] } | ForEach-Object { [string]$_ } | Where-Object { $_ -ne '' })
    Assert-True ($lines.Count -eq 1) ('脚本应只输出一行 JSON：{0}' -f ($lines -join ' | '))
    return [pscustomobject]@{ exitCode = $exitCode; result = ([string]$lines[0] | ConvertFrom-Json -AsHashtable); text = [string]$lines[0]; statePath = $TargetStatePath }
}

function Start-PublishProcess([string]$Name, [string]$TargetStatePath, [string]$CaseBodyPath = $bodyPath, [switch]$UsePathGh) {
    $psi = [Diagnostics.ProcessStartInfo]::new($pwsh)
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = $utf8
    $psi.StandardErrorEncoding = $utf8
    $psi.Environment['FAKE_GH_STATE'] = $TargetStatePath
    if ($UsePathGh) {
        $psi.Environment['PATH'] = $pathGhRoot + [IO.Path]::PathSeparator + $env:PATH
    }
    foreach ($arg in @('-NoProfile', '-NonInteractive', '-File', $runnerPath, '-PublishScript', $publishScript, '-BodyPath', $CaseBodyPath, '-Marker', $marker, '-FakeGhPath', $fakeGhPath, '-NodePath', $nodeExe)) {
        $psi.ArgumentList.Add($arg)
    }
    if ($UsePathGh) { $psi.ArgumentList.Add('-UsePathGh') }
    $proc = [Diagnostics.Process]::Start($psi)
    return [pscustomobject]@{
        name = $Name
        statePath = $TargetStatePath
        process = $proc
        stdout = $proc.StandardOutput.ReadToEndAsync()
        stderr = $proc.StandardError.ReadToEndAsync()
    }
}

function Complete-PublishProcess($Handle) {
    $proc = $Handle.process
    try {
        if (-not $proc.WaitForExit(30000)) { $proc.Kill($true); throw "$($Handle.name) timed out" }
        $outText = $Handle.stdout.GetAwaiter().GetResult()
        $exitCode = $proc.ExitCode
    } finally {
        if (-not $proc.HasExited) { try { $proc.Kill($true) } catch {} }
        $proc.Dispose()
    }
    $lines = @($outText -split "`r?`n" | Where-Object { $_ -ne '' })
    Assert-True ($lines.Count -eq 1) ('脚本应只输出一行 JSON：{0}' -f ($lines -join ' | '))
    return [pscustomobject]@{ exitCode = $exitCode; result = ([string]$lines[0] | ConvertFrom-Json -AsHashtable); text = [string]$lines[0]; statePath = $Handle.statePath }
}

function Assert-Published($Run, [string]$Via, [string]$Scenario) {
    Assert-True ($Run.exitCode -eq 0 -and $Run.result['ok'] -eq $true -and $Run.result['commentVia'] -eq $Via) ('{0}：应成功且 commentVia={1}：{2}' -f $Scenario, $Via, $Run.text)
    $state = Get-FakeState $Run.statePath
    Assert-True ((Get-MarkerCount $state) -eq 1) ('{0}：带 marker 的评论应恰好一条：{1}' -f $Scenario, $Run.text)
    $labels = @($state['issue']['labels'])
    Assert-True ($labels -contains 'ready-for-agent' -and $labels -notcontains 'needs-triage' -and $labels -contains 'enhancement') ('{0}：标签不对：{1}' -f $Scenario, ($labels -join ','))
    return $state
}

# Verify PATH resolves gh to our shim before launching the production PATH subprocess.
$previousPath = $env:PATH
$env:PATH = $pathGhRoot + [IO.Path]::PathSeparator + $env:PATH
try {
    $resolvedGh = Get-Command -Name gh | Select-Object -First 1
    Assert-True ($resolvedGh.Source -eq $pathGhCmd) ('gh 应解析到替身 {0}，实际是 {1}' -f $pathGhCmd, $resolvedGh.Source)
} finally {
    $env:PATH = $previousPath
}

# Prepare isolated per-scenario state files; overlap the single outer pwsh PATH E2E run with in-process seam runs.
$duplicate = [ordered]@{ html_url = 'https://github.com/fixture/repo/issues/7#issuecomment-1'; body = $markerComment }
$scenarioStates = [ordered]@{
    'first' = Join-Path $FixtureRoot 'state-first.json'
    'get-eof' = Join-Path $FixtureRoot 'state-get-eof.json'
    'post-eof-after' = Join-Path $FixtureRoot 'state-post-eof-after.json'
    'post-eof-before' = Join-Path $FixtureRoot 'state-post-eof-before.json'
    'post-fail-twice' = Join-Path $FixtureRoot 'state-post-fail-twice.json'
    'get-fail-always' = Join-Path $FixtureRoot 'state-get-fail-always.json'
    'del-label-eof-after' = Join-Path $FixtureRoot 'state-del-label-eof-after.json'
    'dup-marker' = Join-Path $FixtureRoot 'state-dup-marker.json'
    'missing-marker' = Join-Path $FixtureRoot 'state-missing-marker.json'
    'path-gh' = Join-Path $FixtureRoot 'state-path-gh.json'
}
Set-FakeState $scenarioStates['first']
Set-FakeState $scenarioStates['get-eof'] -Failures @([ordered]@{ route = 'get-issue'; mode = 'eof-before'; remaining = 1 })
Set-FakeState $scenarioStates['post-eof-after'] -Failures @([ordered]@{ route = 'post-comment'; mode = 'eof-after'; remaining = 1 })
Set-FakeState $scenarioStates['post-eof-before'] -Failures @([ordered]@{ route = 'post-comment'; mode = 'eof-before'; remaining = 1 })
Set-FakeState $scenarioStates['post-fail-twice'] -Failures @([ordered]@{ route = 'post-comment'; mode = 'eof-before'; remaining = 5 })
Set-FakeState $scenarioStates['get-fail-always'] -Failures @([ordered]@{ route = 'get-issue'; mode = 'eof-before'; remaining = 99 })
Set-FakeState $scenarioStates['del-label-eof-after'] -Failures @([ordered]@{ route = 'delete-label'; mode = 'eof-after'; remaining = 1 })
Set-FakeState $scenarioStates['dup-marker'] -Comments @($duplicate, $duplicate)
Set-FakeState $scenarioStates['missing-marker']
Set-FakeState $scenarioStates['path-gh']

$pathGhHandle = Start-PublishProcess 'path-gh' $scenarioStates['path-gh'] $bodyPath -UsePathGh
try {
    # 首次发布：发一条评论，加 ready-for-agent、删 needs-triage，不动其他标签；正文原样落地。
    $run = Invoke-PublishInProcess $scenarioStates['first']
    $state = Assert-Published $run 'posted' '首次发布'
    Assert-True ((Get-CallCount $state 'post-comment') -eq 1) '首次发布应只发一次评论。'
    Assert-True ($run.result['commentUrl'] -eq 'https://github.com/fixture/repo/issues/7#issuecomment-100') ('commentUrl 不对：{0}' -f $run.text)
    Assert-True (@($state['comments'])[0]['body'] -ceq [IO.File]::ReadAllText($bodyPath, $utf8)) '评论正文应与文件逐字一致。'

    # 重跑：评论已在，不再发；标签已符合要求。
    $rerun = Invoke-PublishInProcess $scenarioStates['first']
    $state = Assert-Published $rerun 'already-present' '重跑'
    Assert-True ((Get-CallCount $state 'post-comment') -eq 1) '重跑不应再发评论。'

    # 读取 issue 时 EOF 一次：重试后照常完成。
    $state = Assert-Published (Invoke-PublishInProcess $scenarioStates['get-eof']) 'posted' '读取 EOF 一次'
    Assert-True ((Get-CallCount $state 'get-issue') -eq 3) '读取 EOF 后应重试一次（前后两次快照共 3 次读取）。'

    # 发评论报 EOF 但请求已落地：回读看到 marker，不重发。
    $state = Assert-Published (Invoke-PublishInProcess $scenarioStates['post-eof-after']) 'landed-despite-error' '发评论 EOF 但已落地'
    Assert-True ((Get-CallCount $state 'post-comment') -eq 1) '已落地时不应重发。'

    # 发评论报 EOF 且没落地：回读确认没有后重发一次。
    $state = Assert-Published (Invoke-PublishInProcess $scenarioStates['post-eof-before']) 'posted-after-recheck' '发评论 EOF 且未落地'
    Assert-True ((Get-CallCount $state 'post-comment') -eq 2) '未落地时应恰好重发一次。'

    # 两次发评论都没落地：失败退出，不发第三次，也不改标签。
    $run = Invoke-PublishInProcess $scenarioStates['post-fail-twice']
    $state = Get-FakeState $run.statePath
    Assert-True ($run.exitCode -eq 1 -and $run.result['ok'] -eq $false -and $null -ne $run.result['error']) ('两次都失败时应以 1 退出并给出 error：{0}' -f $run.text)
    Assert-True ((Get-CallCount $state 'post-comment') -eq 2 -and (Get-MarkerCount $state) -eq 0) '最多发两次评论。'
    Assert-True (@($state['issue']['labels']) -contains 'needs-triage' -and (Get-CallCount $state 'add-label') -eq 0) '评论没发出时不应改标签。'

    # 读取一直失败：重试用完后失败闭锁，不发评论。
    $run = Invoke-PublishInProcess $scenarioStates['get-fail-always']
    $state = Get-FakeState $run.statePath
    Assert-True ($run.exitCode -eq 1 -and $run.result['ok'] -eq $false) ('读取一直失败时应以 1 退出：{0}' -f $run.text)
    Assert-True ((Get-CallCount $state 'get-issue') -eq 4 -and (Get-CallCount $state 'post-comment') -eq 0) '读取应重试 4 次后放弃，且不发评论。'

    # 删标签报 EOF 但已生效：回读确认标签已不在，不再重试。
    $state = Assert-Published (Invoke-PublishInProcess $scenarioStates['del-label-eof-after']) 'posted' '删标签 EOF 但已生效'
    Assert-True ((Get-CallCount $state 'delete-label') -eq 1) '标签已删掉时不应重试删除。'

    # 已有两条带同一 marker 的评论：拒绝处理，交给人。
    $run = Invoke-PublishInProcess $scenarioStates['dup-marker']
    $state = Get-FakeState $run.statePath
    Assert-True ($run.exitCode -eq 1 -and $run.result['ok'] -eq $false) ('重复 marker 时应以 1 退出：{0}' -f $run.text)
    Assert-True ((Get-CallCount $state 'post-comment') -eq 0 -and (Get-CallCount $state 'delete-label') -eq 0) '重复 marker 时不应发评论或改标签。'

    # 正文缺 marker：不调用 gh。
    $run = Invoke-PublishInProcess $scenarioStates['missing-marker'] $bodyWithoutMarkerPath
    Assert-True ($run.exitCode -eq 1 -and $run.result['ok'] -eq $false) ('正文缺 marker 时应以 1 退出：{0}' -f $run.text)
    Assert-True (@((Get-FakeState $run.statePath)['calls']).Count -eq 0) '正文缺 marker 时不应调用 gh。'

    # 生产路径：不带替身 seam 时按 PATH 解析 gh，命令只有 'gh' 一个元素，必须仍按数组取第一个元素。
    $pathGhRun = Complete-PublishProcess $pathGhHandle
    $null = Assert-Published $pathGhRun 'posted' '不带 seam、按 PATH 解析 gh'
} finally {
    if ($null -ne $pathGhHandle -and -not $pathGhHandle.process.HasExited) {
        try { $pathGhHandle.process.Kill($true) } catch {}
    }
    if ($null -ne $pathGhHandle) {
        try { $pathGhHandle.process.Dispose() } catch {}
    }
}

'publish github issue comment: all checks passed'
