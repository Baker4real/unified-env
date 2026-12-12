# Office-only read payload for Invoke-RemoteStep. Never load or invoke the installed guard.
if ($env:CODEX_REMOTE_EXECUTION_TARGET -ne "office") { throw "Office remote context required" }
$ErrorActionPreference = "Stop"
$root = "D:\agents\run-evidence\office-guard-1212"
$taskName = "Codex Office Proxy FailSafe"
$observed = Get-Date

function Read-GuardText([string]$name) {
    $path = "$root\$name"
    $item = Get-Item -LiteralPath $path
    if ($item.Length -lt 1 -or $item.Length -gt 65536 -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Invalid guard file: $name"
    }
    Get-Content -LiteralPath $path -Raw -Encoding utf8
}

function Get-ProbeStatus {
    if ($task.Actions.Count -ne 1 -or [string]$task.Actions[0].Arguments -notmatch "(?i)\bEnsure-ProxyFailSafe\.ps1\b" -or
        $task.Triggers[0].Repetition.Interval -ne "PT5M") { return "task-mismatch" }
    if (Test-Path -LiteralPath "$root\pause") { return "paused" }
    if ($task.State -ne "Ready") { return "not-ready" }
    if ($info.LastTaskResult -ne 0) { return "task-failed" }
    if (Test-Path -LiteralPath "$root\error-last.json") {
        $failure = Read-GuardText "error-last.json" | ConvertFrom-Json
        if (!$failure.at -or [datetime]$failure.at -ge $when) { return "error" }
    }
    if (!$event -or $when -gt $observed -or ($observed - $when).TotalMinutes -gt 10 -or
        $when -lt $info.LastRunTime.AddSeconds(-2)) { return "stale" }
    if ($event.result -eq "ok" -and $event.probe.first -eq 204) { return "healthy" }
    return "review"
}

function Get-PeakSummary {
    $start = [datetime]"2026-12-14T09:30:00"
    $end = $start.AddHours(1)
    $name = "peak-20261214.jsonl"
    $summary = [ordered]@{
        status = "pending"; samples = 0; expected = 12; duplicates = 0
        tcpSent = 0L; tcpResent = 0L; webFailures = 0
        missed = @{gateway=0; dns1=0; dns2=0}
    }
    if ($observed -lt $start) { return $summary }
    $slots = @{}
    if (Test-Path -LiteralPath "$root\$name") {
        foreach ($line in (Read-GuardText $name) -split "\r?\n") {
            if (!$line.Trim()) { continue }
            $sample = $line | ConvertFrom-Json -AsHashtable
            $time = [datetime]$sample.at
            if ($time -lt $start -or $time -ge $end -or $time -gt $observed) { throw "Unexpected sample time" }
            $net = $sample.network
            foreach ($code in @($sample.web.first, $sample.web.second, $sample.web.direct)) {
                if ($code -isnot [long] -or ($code -ne 0 -and ($code -lt 100 -or $code -gt 599))) {
                    throw "Invalid HTTP measurement"
                }
            }
            foreach ($counter in @($net.tcpSent, $net.tcpResent)) {
                if ($counter -isnot [long] -or $counter -lt 0) { throw "Invalid TCP counter" }
            }
            if ($net.paths.Count -ne 3) { throw "Missing ping results" }
            $loss = @{}
            foreach ($path in $net.paths) {
                if (!$summary.missed.ContainsKey($path.path) -or $loss.ContainsKey($path.path) -or
                    $path.sent -isnot [long] -or $path.sent -ne 12 -or $path.got -isnot [long] -or $path.got -notin 0..12) {
                    throw "Invalid ping result"
                }
                $loss[$path.path] = 12 - $path.got
            }
            $slot = [Math]::Floor(($time - $start).TotalMinutes / 5)
            if ($slots.ContainsKey($slot)) { $summary.duplicates++; continue }
            $slots[$slot] = $true
            foreach ($key in $loss.Keys) { $summary.missed[$key] += $loss[$key] }
            $summary.tcpSent += $net.tcpSent
            $summary.tcpResent += $net.tcpResent
            if ($sample.web.first -ne 204 -or $sample.web.second -ne 200 -or $sample.web.direct -ne 200) {
                $summary.webFailures++
            }
        }
    }
    $summary.samples = $slots.Count
    $summary.status = if ($observed -lt $end) { "collecting" }
        elseif (!$slots.Count) { "missing" }
        elseif ($slots.Count -lt $summary.expected) { "partial" }
        else { "complete" }
    return $summary
}

$task = Get-ScheduledTask -TaskName $taskName -TaskPath "\"
$info = Get-ScheduledTaskInfo -TaskName $taskName -TaskPath "\"
$state = Read-GuardText "state.json" | ConvertFrom-Json -AsHashtable
if ($state.version -ne 1 -or $state.recent -isnot [array] -or $state.attempts -isnot [array]) {
    throw "Guard state schema mismatch"
}
$event = $state.recent[-1]
$when = if ($event.at) { [datetime]$event.at } else { [datetime]::MinValue }
[pscustomobject]@{
    status = Get-ProbeStatus
    peak = Get-PeakSummary
    observed = $observed
    nextRun = $info.NextRunTime
    lastRun = $info.LastRunTime
    lastProbe = if ($event.at) { $when }
    lastResult = if ($event.result -in @("ok","partial","watch","upstream","offline","cooldown","limit","recovered","failed","busy","not-eligible","helper-changed","attempting","recheck-cancel","duplicate")) { $event.result }
    attempts24h = @($state.attempts | Where-Object { $_ -gt $observed.AddHours(-24).Ticks }).Count
} | ConvertTo-Json -Depth 5 -Compress
