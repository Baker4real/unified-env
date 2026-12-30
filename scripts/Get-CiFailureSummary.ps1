<#
.SYNOPSIS
把一次 GitHub Actions run 的失败日志压成几行：每个失败 job 只留失败的测试、报错行和失败标记。只读。

.DESCRIPTION
读 gh run view <RunId> --json 的 job 列表和 gh run view <RunId> --log-failed 的日志；读取失败时按
docs/agents/issue-tracker.md「gh 报 EOF 时」退避重试。输出纯文本，第一行是 run 的名称、标题、状态和链接，
之后每个失败 job 一段，以 == <job> (<结论>) failed step: <步骤> 开头：
- 失败标记是 Run-PowerShellTests.cjs 打印的「<测试> failed with exit code N」，没有这一行时用第一条 ##[error] 行。
- 按失败测试的完整名称匹配 Running 和对应报错。只有 ##[error] 时从最近的 Running 开始。
  最多保留 3 条标记，共用 30 行报错额度（exception、error、fail、assert、traceback 和 PowerShell 的 | 行）。
  没有失败标记时给出最后 20 行。
- 去掉 ANSI 颜色（ESC 或字面的 ^[ 开头）和时间戳，每行最多 300 个字符。
没有失败的 job 时只输出 no failed jobs，不读日志。gh 重试用完仍失败时不输出摘要，错误写到 stderr，退出 1。
需要完整日志时另跑 gh run view <RunId> --log-failed。

.EXAMPLE
& D:/agents/projects/统一环境/scripts/Get-CiFailureSummary.ps1 -RunId 39623094219
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateRange(1, [long]::MaxValue)][long]$RunId,
    # 测试专用 seam（生产调用不传）：替身 gh 命令（可执行文件加前置参数）与零等待重试。
    [string[]]$GhCommandForTest,
    [switch]$NoRetryDelayForTest
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
# 按 UTF-8 解码 gh 的输出（日志和标题含中文）。
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
. (Join-Path $PSScriptRoot 'lib\GitHubCli.ps1')

$lineLimit = 300
$keyLineLimit = 30
$tailLimit = 20
$failureMarker = 'failed with exit code'
$keyLinePattern = '(?i)\b(exception|error|fail\w*|assert\w*|traceback)\b|^\s*(\d+\s+)?\||^Line \|'
$passingConclusions = @('success', 'skipped', 'neutral')

# --log-failed 的每行是「job<TAB>step<TAB>时间戳 文本」。返回 job 名和去掉时间戳、颜色、行尾空白并截断后的文本。
function Split-LogLine([string]$Line) {
    $parts = $Line.Split("`t", 3)
    if ($parts.Count -lt 3) { return $null }
    $text = $parts[2] -replace '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z ?', ''
    # 日志里的 ESC 可能是控制字符，也可能写成字面的 ^[（实测 run 39623094219 是后者）。
    $text = ($text -replace '(?:\x1b|\^\[)\[[0-9;]*[A-Za-z]', '').TrimEnd()
    if ($text.Length -gt $lineLimit) { $text = $text.Substring(0, $lineLimit) + '...' }
    return [pscustomobject]@{ job = $parts[0].TrimStart([char]0xFEFF); text = $text }
}

function Test-LeadingException([string]$Line, [string]$Next) {
    if (-not $Next.StartsWith('Running ') -or $Line -notmatch '^Exception: .*[/\\]([^/\\]+\.ps1):\d+\s*$') { return $false }
    $scriptName = $Matches[1]
    return $Next -ceq "Running $scriptName" -or $Next.StartsWith("Running $scriptName ", [StringComparison]::Ordinal)
}

# 一个失败 job 的日志里要保留的行。
function Select-JobLine([string[]]$Lines) {
    $markerIndex = [Array]::FindIndex($Lines, [Predicate[string]] { param($line) $line.Contains($failureMarker) })
    if ($markerIndex -lt 0) { $markerIndex = [Array]::FindIndex($Lines, [Predicate[string]] { param($line) $line.StartsWith('##[error]') }) }
    if ($markerIndex -lt 0) { return @($Lines | Select-Object -Last $tailLimit) }
    $markers = [Collections.Generic.List[string]]::new()
    for ($i = $markerIndex; $i -lt $Lines.Count -and $markers.Count -lt 3; $i++) {
        if ($Lines[$i].Contains($failureMarker) -or $Lines[$i].StartsWith('##[error]')) { $markers.Add($Lines[$i]) }
    }
    # 并发 runner 按完成顺序写输出，最后才按任务顺序汇总。只认完整标签（含 -Slice 等参数）。
    $starts = @(foreach ($marker in $markers) {
        $separator = $marker.IndexOf(" $failureMarker ", [StringComparison]::Ordinal)
        if ($separator -lt 1) { continue }
        $label = $marker.Substring(0, $separator)
        $index = [Array]::LastIndexOf($Lines, "Running $label", $markerIndex)
        if ($index -ge 0) { $index }
    })
    if (-not $Lines[$markerIndex].Contains($failureMarker)) {
        # 没有带测试名的失败标记时，维持普通 ##[error] 日志的上下文。
        $starts = @([Array]::FindLastIndex($Lines, $markerIndex, [Predicate[string]] { param($line) $line.StartsWith('Running ') }))
    }
    $selected = [Collections.Generic.List[string]]::new()
    foreach ($start in $starts) {
        $limit = [int][Math]::Floor($keyLineLimit / $starts.Count)
        if ($start -ge 0) { $selected.Add($Lines[$start]) }
        # GitHub 合并 stderr / stdout 时异常头可能恰好落在自己的 Running 前一行。
        if ($start -gt 0 -and (Test-LeadingException $Lines[$start - 1] $Lines[$start])) {
            $selected.Add($Lines[$start - 1])
            $limit--
        }
        $keyLines = @(for ($i = $start + 1; $i -lt $markerIndex; $i++) {
            if ($Lines[$i].StartsWith('Running ') -or $Lines[$i].StartsWith('Passed ')) { break }
            if ($Lines[$i] -match $keyLinePattern -and -not (Test-LeadingException $Lines[$i] $Lines[$i + 1])) { $Lines[$i] }
        })
        foreach ($line in @($keyLines | Select-Object -Last $limit)) { $selected.Add($line) }
    }
    foreach ($line in $markers) { $selected.Add($line) }
    return $selected.ToArray()
}

$ghCommand = @(if ($null -ne $GhCommandForTest -and $GhCommandForTest.Count -gt 0) { $GhCommandForTest } else { 'gh' })
$summary = [Collections.Generic.List[string]]::new()
try {
    $runFields = 'databaseId,name,displayTitle,status,conclusion,url,jobs'
    $run = (Invoke-GhWithRetry -GhCommand $ghCommand -Arguments @('run', 'view', [string]$RunId, '--json', $runFields) -NoRetryDelay:$NoRetryDelayForTest) -join "`n" | ConvertFrom-Json
    $jobs = @($run.jobs)
    $failedJobs = @($jobs | Where-Object { $_.conclusion -and $_.conclusion -notin $passingConclusions })
    $summary.Add(('run {0} {1}: {2} [{3}/{4}] {5}' -f $RunId, $run.name, $run.displayTitle, $run.status, $run.conclusion, $run.url))
    if ($failedJobs.Count -eq 0) {
        $summary.Add('no failed jobs')
    } else {
        $summary.Add(('failed jobs: {0} of {1}' -f $failedJobs.Count, $jobs.Count))
        $log = @(Invoke-GhWithRetry -GhCommand $ghCommand -Arguments @('run', 'view', [string]$RunId, '--log-failed') -NoRetryDelay:$NoRetryDelayForTest)
        $entries = @($log | ForEach-Object { Split-LogLine $_ } | Where-Object { $null -ne $_ })
        foreach ($job in $failedJobs) {
            $failedSteps = @($job.steps | Where-Object { $_.conclusion -and $_.conclusion -notin $passingConclusions } | ForEach-Object { $_.name })
            $summary.Add(('== {0} ({1}) failed step: {2}' -f $job.name, $job.conclusion, $(if ($failedSteps.Count -gt 0) { $failedSteps -join ', ' } else { '(none)' })))
            $jobLines = @($entries | Where-Object { $_.job -ceq $job.name } | ForEach-Object { $_.text })
            if ($jobLines.Count -eq 0) {
                $summary.Add('(no log lines for this job)')
                continue
            }
            foreach ($line in @(Select-JobLine $jobLines)) { $summary.Add($line) }
        }
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
$summary
exit 0
