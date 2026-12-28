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
$utf8 = [Text.UTF8Encoding]::new($false)
$FixtureRoot = [IO.Path]::GetFullPath($FixtureRoot)
[void][IO.Directory]::CreateDirectory($FixtureRoot)
$fakeGhPath = Join-Path $FixtureRoot 'fake-gh.ps1'
$statePath = Join-Path $FixtureRoot 'state.json'
$bodyPath = Join-Path $FixtureRoot 'body.md'
$bodyWithoutMarkerPath = Join-Path $FixtureRoot 'body-without-marker.md'
$marker = 'triage-brief:7:probe:2026-10-21'
$markerComment = '<!-- {0} -->' -f $marker

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

[IO.File]::WriteAllText($fakeGhPath, @'
$ErrorActionPreference = 'Stop'
# 替身 gh：只实现 Publish-GitHubIssueComment.ps1 用到的 REST 调用。输出一律 ASCII-only。
$statePath = $env:FAKE_GH_STATE
$utf8 = [Text.UTF8Encoding]::new($false)
$state = [IO.File]::ReadAllText($statePath, $utf8) | ConvertFrom-Json -AsHashtable
$method = $null
$path = $null
$jq = $null
$paginate = $false
$fields = @{}
for ($i = 1; $i -lt $args.Count; $i++) {
    $token = [string]$args[$i]
    if ($token -ceq '-X') { $i++; $method = [string]$args[$i] }
    elseif ($token -ceq '--paginate') { $paginate = $true }
    elseif ($token -ceq '--jq') { $i++; $jq = [string]$args[$i] }
    elseif ($token -ceq '-F' -or $token -ceq '-f') {
        $i++
        $pair = [string]$args[$i]
        $fields[$pair.Substring(0, $pair.IndexOf('='))] = $pair.Substring($pair.IndexOf('=') + 1)
    }
    else { $path = $token }
}
if ([string]$args[0] -cne 'api' -or $null -eq $path) { [Console]::Error.WriteLine('fake gh: unsupported call'); exit 2 }
# gh api 带字段时默认 POST。
if ($null -eq $method) { $method = $(if ($fields.Count -gt 0) { 'POST' } else { 'GET' }) }
$route = switch -Regex ($method + ' ' + $path) {
    '^GET repos/fixture/repo/issues/7$' { 'get-issue'; break }
    '^GET repos/fixture/repo/issues/7/comments\?per_page=100$' { 'list-comments'; break }
    '^POST repos/fixture/repo/issues/7/comments$' { 'post-comment'; break }
    '^POST repos/fixture/repo/issues/7/labels$' { 'add-label'; break }
    '^DELETE repos/fixture/repo/issues/7/labels/[^/]+$' { 'delete-label'; break }
    default { 'unsupported' }
}
$failure = @($state['failures'] | Where-Object { $_['route'] -eq $route -and $_['remaining'] -gt 0 }) | Select-Object -First 1
if ($null -ne $failure) { $failure['remaining'] = $failure['remaining'] - 1 }
$stdout = @()
$exitCode = 0
if ($null -eq $failure -or $failure['mode'] -eq 'eof-after') {
    switch ($route) {
        'get-issue' {
            $issue = [ordered]@{ number = $state['issue']['number']; state = 'open'; labels = @($state['issue']['labels'] | ForEach-Object { [ordered]@{ name = $_ } }) }
            $stdout = @($issue | ConvertTo-Json -Compress -Depth 4 -EscapeHandling EscapeNonAscii)
        }
        'list-comments' {
            if (-not $paginate -or $jq -cne '.[] | {html_url, body}') { [Console]::Error.WriteLine('fake gh: unexpected list options'); exit 3 }
            $stdout = @($state['comments'] | ForEach-Object { [ordered]@{ html_url = $_['html_url']; body = $_['body'] } | ConvertTo-Json -Compress -EscapeHandling EscapeNonAscii })
        }
        'post-comment' {
            $id = $state['nextId']
            $state['nextId'] = $id + 1
            $comment = [ordered]@{ html_url = ('https://github.com/fixture/repo/issues/7#issuecomment-{0}' -f $id); body = [IO.File]::ReadAllText($fields['body'].Substring(1), $utf8) }
            $state['comments'] = @($state['comments']) + @($comment)
            $stdout = @($comment | ConvertTo-Json -Compress -EscapeHandling EscapeNonAscii)
        }
        'add-label' {
            if ($state['issue']['labels'] -notcontains $fields['labels[]']) { $state['issue']['labels'] = @($state['issue']['labels']) + @($fields['labels[]']) }
            $stdout = @('[]')
        }
        'delete-label' {
            $label = [Uri]::UnescapeDataString($path.Substring($path.LastIndexOf('/') + 1))
            if ($state['issue']['labels'] -contains $label) { $state['issue']['labels'] = @($state['issue']['labels'] | Where-Object { $_ -ne $label }) }
            else { [Console]::Error.WriteLine('gh: Label does not exist (HTTP 404)'); $exitCode = 1 }
        }
        default { [Console]::Error.WriteLine('fake gh: unsupported route'); $exitCode = 2 }
    }
}
if ($null -ne $failure) {
    $stdout = @()
    [Console]::Error.WriteLine(('{0} "https://api.github.com/{1}": EOF' -f $method, $path))
    $exitCode = 1
}
$state['calls'] = @($state['calls']) + @($route)
[IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json -Depth 8 -EscapeHandling EscapeNonAscii), $utf8)
foreach ($line in $stdout) { [Console]::Out.WriteLine($line) }
exit $exitCode
'@, $utf8)
[IO.File]::WriteAllText($bodyPath, "> 测试评论`n`n第二段：含中文与 ``代码``。`n`n$markerComment`n", $utf8)
[IO.File]::WriteAllText($bodyWithoutMarkerPath, "> 没有 marker 的评论`n", $utf8)

$runnerPath = Join-Path $FixtureRoot 'run-case.ps1'
[IO.File]::WriteAllText($runnerPath, @'
param([string]$PublishScript, [string]$BodyPath, [string]$Marker, [string]$FakeGhPath, [string]$PwshPath, [switch]$UsePathGh)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$parameters = @{
    Number = 7
    BodyPath = $BodyPath
    Marker = $Marker
    Repository = 'fixture/repo'
    AddLabels = @('ready-for-agent')
    RemoveLabels = @('needs-triage')
    NoRetryDelayForTest = $true
}
if (-not $UsePathGh) {
    $parameters.GhCommandForTest = @($PwshPath, '-NoProfile', '-NonInteractive', '-File', $FakeGhPath)
}
& $PublishScript @parameters
exit $LASTEXITCODE
'@, $utf8)

$pathGhRoot = Join-Path $FixtureRoot 'path-gh'
[void][IO.Directory]::CreateDirectory($pathGhRoot)
$pathGhCmd = Join-Path $pathGhRoot 'gh.cmd'
[IO.File]::WriteAllText($pathGhCmd, ("@echo off`r`n`"{0}`" -NoProfile -NonInteractive -File `"{1}`" %*`r`nexit /b %ERRORLEVEL%`r`n" -f $pwsh, $fakeGhPath), $utf8)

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
    foreach ($arg in @('-NoProfile', '-NonInteractive', '-File', $runnerPath, '-PublishScript', $publishScript, '-BodyPath', $CaseBodyPath, '-Marker', $marker, '-FakeGhPath', $fakeGhPath, '-PwshPath', $pwsh)) {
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

function Invoke-PublishBatch([object[]]$Specs, [int]$MaxParallel = 4) {
    $results = @{}
    $active = [Collections.Generic.List[object]]::new()
    $next = 0
    try {
        while ($next -lt $Specs.Count -or $active.Count -gt 0) {
            while ($next -lt $Specs.Count -and $active.Count -lt $MaxParallel) {
                $s = $Specs[$next]
                $active.Add((Start-PublishProcess $s.name $s.statePath $s.bodyPath -UsePathGh:([bool]$s.usePathGh)))
                $next++
            }
            $done = -1
            for ($i = 0; $i -lt $active.Count; $i++) {
                if ($active[$i].process.HasExited) { $done = $i; break }
            }
            if ($done -lt 0) { Start-Sleep -Milliseconds 15; continue }
            $h = $active[$done]
            $active.RemoveAt($done)
            $results[$h.name] = Complete-PublishProcess $h
        }
    } finally {
        foreach ($h in $active) {
            try { if (-not $h.process.HasExited) { $h.process.Kill($true) } } catch {}
            try { $h.process.Dispose() } catch {}
        }
    }
    return $results
}

function Assert-Published($Run, [string]$Via, [string]$Scenario) {
    Assert-True ($Run.exitCode -eq 0 -and $Run.result['ok'] -eq $true -and $Run.result['commentVia'] -eq $Via) ('{0}：应成功且 commentVia={1}：{2}' -f $Scenario, $Via, $Run.text)
    $state = Get-FakeState $Run.statePath
    Assert-True ((Get-MarkerCount $state) -eq 1) ('{0}：带 marker 的评论应恰好一条：{1}' -f $Scenario, $Run.text)
    $labels = @($state['issue']['labels'])
    Assert-True ($labels -contains 'ready-for-agent' -and $labels -notcontains 'needs-triage' -and $labels -contains 'enhancement') ('{0}：标签不对：{1}' -f $Scenario, ($labels -join ','))
    return $state
}

# Verify PATH resolves gh to our shim before launching the parallel batch.
$previousPath = $env:PATH
$env:PATH = $pathGhRoot + [IO.Path]::PathSeparator + $env:PATH
try {
    $resolvedGh = Get-Command -Name gh | Select-Object -First 1
    Assert-True ($resolvedGh.Source -eq $pathGhCmd) ('gh 应解析到替身 {0}，实际是 {1}' -f $pathGhCmd, $resolvedGh.Source)
} finally {
    $env:PATH = $previousPath
}

# Prepare isolated per-scenario state files and execute independent scenarios in parallel (max 4 workers).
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

$wave1 = Invoke-PublishBatch @(
    @{ name = 'first'; statePath = $scenarioStates['first']; bodyPath = $bodyPath; usePathGh = $false }
    @{ name = 'get-eof'; statePath = $scenarioStates['get-eof']; bodyPath = $bodyPath; usePathGh = $false }
    @{ name = 'post-eof-after'; statePath = $scenarioStates['post-eof-after']; bodyPath = $bodyPath; usePathGh = $false }
    @{ name = 'post-eof-before'; statePath = $scenarioStates['post-eof-before']; bodyPath = $bodyPath; usePathGh = $false }
    @{ name = 'post-fail-twice'; statePath = $scenarioStates['post-fail-twice']; bodyPath = $bodyPath; usePathGh = $false }
    @{ name = 'get-fail-always'; statePath = $scenarioStates['get-fail-always']; bodyPath = $bodyPath; usePathGh = $false }
    @{ name = 'del-label-eof-after'; statePath = $scenarioStates['del-label-eof-after']; bodyPath = $bodyPath; usePathGh = $false }
    @{ name = 'dup-marker'; statePath = $scenarioStates['dup-marker']; bodyPath = $bodyPath; usePathGh = $false }
    @{ name = 'missing-marker'; statePath = $scenarioStates['missing-marker']; bodyPath = $bodyWithoutMarkerPath; usePathGh = $false }
    @{ name = 'path-gh'; statePath = $scenarioStates['path-gh']; bodyPath = $bodyPath; usePathGh = $true }
) 4

# 首次发布：发一条评论，加 ready-for-agent、删 needs-triage，不动其他标签；正文原样落地。
$run = $wave1['first']
$state = Assert-Published $run 'posted' '首次发布'
Assert-True ((Get-CallCount $state 'post-comment') -eq 1) '首次发布应只发一次评论。'
Assert-True ($run.result['commentUrl'] -eq 'https://github.com/fixture/repo/issues/7#issuecomment-100') ('commentUrl 不对：{0}' -f $run.text)
Assert-True (@($state['comments'])[0]['body'] -ceq [IO.File]::ReadAllText($bodyPath, $utf8)) '评论正文应与文件逐字一致。'

# 重跑：评论已在，不再发；标签已符合要求。
$rerun = Complete-PublishProcess (Start-PublishProcess 'rerun' $scenarioStates['first'] $bodyPath)
$state = Assert-Published $rerun 'already-present' '重跑'
Assert-True ((Get-CallCount $state 'post-comment') -eq 1) '重跑不应再发评论。'

# 读取 issue 时 EOF 一次：重试后照常完成。
$state = Assert-Published $wave1['get-eof'] 'posted' '读取 EOF 一次'
Assert-True ((Get-CallCount $state 'get-issue') -eq 3) '读取 EOF 后应重试一次（前后两次快照共 3 次读取）。'

# 发评论报 EOF 但请求已落地：回读看到 marker，不重发。
$state = Assert-Published $wave1['post-eof-after'] 'landed-despite-error' '发评论 EOF 但已落地'
Assert-True ((Get-CallCount $state 'post-comment') -eq 1) '已落地时不应重发。'

# 发评论报 EOF 且没落地：回读确认没有后重发一次。
$state = Assert-Published $wave1['post-eof-before'] 'posted-after-recheck' '发评论 EOF 且未落地'
Assert-True ((Get-CallCount $state 'post-comment') -eq 2) '未落地时应恰好重发一次。'

# 两次发评论都没落地：失败退出，不发第三次，也不改标签。
$run = $wave1['post-fail-twice']
$state = Get-FakeState $run.statePath
Assert-True ($run.exitCode -eq 1 -and $run.result['ok'] -eq $false -and $null -ne $run.result['error']) ('两次都失败时应以 1 退出并给出 error：{0}' -f $run.text)
Assert-True ((Get-CallCount $state 'post-comment') -eq 2 -and (Get-MarkerCount $state) -eq 0) '最多发两次评论。'
Assert-True (@($state['issue']['labels']) -contains 'needs-triage' -and (Get-CallCount $state 'add-label') -eq 0) '评论没发出时不应改标签。'

# 读取一直失败：重试用完后失败闭锁，不发评论。
$run = $wave1['get-fail-always']
$state = Get-FakeState $run.statePath
Assert-True ($run.exitCode -eq 1 -and $run.result['ok'] -eq $false) ('读取一直失败时应以 1 退出：{0}' -f $run.text)
Assert-True ((Get-CallCount $state 'get-issue') -eq 4 -and (Get-CallCount $state 'post-comment') -eq 0) '读取应重试 4 次后放弃，且不发评论。'

# 删标签报 EOF 但已生效：回读确认标签已不在，不再重试。
$state = Assert-Published $wave1['del-label-eof-after'] 'posted' '删标签 EOF 但已生效'
Assert-True ((Get-CallCount $state 'delete-label') -eq 1) '标签已删掉时不应重试删除。'

# 已有两条带同一 marker 的评论：拒绝处理，交给人。
$run = $wave1['dup-marker']
$state = Get-FakeState $run.statePath
Assert-True ($run.exitCode -eq 1 -and $run.result['ok'] -eq $false) ('重复 marker 时应以 1 退出：{0}' -f $run.text)
Assert-True ((Get-CallCount $state 'post-comment') -eq 0 -and (Get-CallCount $state 'delete-label') -eq 0) '重复 marker 时不应发评论或改标签。'

# 正文缺 marker：不调用 gh。
$run = $wave1['missing-marker']
Assert-True ($run.exitCode -eq 1 -and $run.result['ok'] -eq $false) ('正文缺 marker 时应以 1 退出：{0}' -f $run.text)
Assert-True (@((Get-FakeState $run.statePath)['calls']).Count -eq 0) '正文缺 marker 时不应调用 gh。'

# 生产路径：不带替身 seam 时按 PATH 解析 gh，命令只有 'gh' 一个元素，必须仍按数组取第一个元素。
$null = Assert-Published $wave1['path-gh'] 'posted' '不带 seam、按 PATH 解析 gh'

'publish github issue comment: all checks passed'
