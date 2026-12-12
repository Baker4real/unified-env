$ErrorActionPreference = "Stop"
$reader = Join-Path $PSScriptRoot "../scripts/Get-OfficeNetworkHealth.ps1"
function Assert-Equal($actual, $expected, $label) {
    if ($actual -cne $expected) { throw "$label expected $expected, got $actual" }
}

# A previous verification payload also changed the network adapter. Review new operations explicitly.
function Assert-ReadOnly($tree) {
    $allowed = @("Get-Date", "Get-Item", "Get-Content", "Get-ScheduledTask", "Get-ScheduledTaskInfo",
        "Test-Path", "Read-GuardText", "Get-ProbeStatus", "Get-PeakSummary", "ConvertFrom-Json",
        "ConvertTo-Json", "Where-Object")
    foreach ($cmd in $tree.FindAll({param($node) $node -is [Management.Automation.Language.CommandAst]}, $true)) {
        if ($cmd.GetCommandName() -notin $allowed) { throw "Unexpected diagnostic command: $($cmd.GetCommandName())" }
    }
}
$negative = $false
try { Assert-ReadOnly {Set-NetAdapterAdvancedProperty}.Ast } catch { $negative = $true }
Assert-Equal $negative $true "mutating cmdlet rejected"
Assert-ReadOnly ([Management.Automation.Language.Parser]::ParseFile($reader, [ref]$null, [ref]$null))

# Run the complete remote payload with only the task and filesystem boundaries replaced.
function Get-ScheduledTask {
    [pscustomobject]@{ State="Ready"; Actions=@(@{Arguments=$argumentsText}); Triggers=@(@{Repetition=@{Interval="PT5M"}}) }
}
function Get-ScheduledTaskInfo {
    [pscustomobject]@{ LastTaskResult=0; LastRunTime=$now.AddMinutes(-2); NextRunTime=$null }
}
function Get-Date { $now }
function Test-Path { param($LiteralPath) $files.ContainsKey((Split-Path $LiteralPath -Leaf)) }
function Get-Item {
    param($LiteralPath)
    $leaf = Split-Path $LiteralPath -Leaf
    if (!$files.ContainsKey($leaf)) { throw "missing $leaf" }
    [pscustomobject]@{Length=$files[$leaf].Length; Attributes=[IO.FileAttributes]::Normal}
}
function Get-Content { param($LiteralPath, [switch]$Raw, $Encoding) $files[(Split-Path $LiteralPath -Leaf)] }
function Read-Result {
    $files["state.json"] = $snapshot | ConvertTo-Json -Depth 6 -Compress
    & $reader | ConvertFrom-Json
}
$savedTarget = $env:CODEX_REMOTE_EXECUTION_TARGET
try {
    $env:CODEX_REMOTE_EXECUTION_TARGET = "office"
    $now = [datetime]"2026-12-12T18:40:00"
    $argumentsText = "-File Ensure-ProxyFailSafe.ps1"
    $event = @{at="2026-12-12T18:38:00";result="ok";probe=@{first=204;firstMs=300};extra="not-for-output"}
    $snapshot = @{version=1;fail=0;attempts=@();recent=@($event);recoveries=@()}
    $files = @{}
    $report = Read-Result
    Assert-Equal $report.status "healthy" "last successful probe"
    Assert-Equal ($null -eq $report.nextRun) $true "missing optional time"
    Assert-Equal (($report | ConvertTo-Json -Depth 6) -match "not-for-output") $false "redaction"
    $argumentsText = $null
    Assert-Equal (Read-Result).status "task-mismatch" "absent action arguments"
    $argumentsText = "-File Ensure-ProxyFailSafe.ps1"
    $event.at = "2026-12-12T18:18:00"
    Assert-Equal (Read-Result).status "stale" "old success despite zero task result"
    $event.at = "2026-12-12T18:38:00"
    $files["pause"] = ""
    Assert-Equal (Read-Result).status "paused" "operator pause"
    $files.Remove("pause")
    $files["error-last.json"] = @{at="2026-12-12T18:39:00"}|ConvertTo-Json
    Assert-Equal (Read-Result).status "error" "newer error"
    $files.Remove("error-last.json")
    Assert-Equal (Read-Result).peak.status "pending" "before scheduled window"
    $now = [datetime]"2026-12-14T10:35:00"
    Assert-Equal (Read-Result).peak.status "missing" "no sample after end"
    $peak = "peak-20261214.jsonl"
    $slots = foreach ($i in 0..11) {
        $paths = foreach ($label in "gateway","dns1","dns2") {
            @{path=$label; sent=12; got=11}
        }
        @{
            at = ([datetime]"2026-12-14T09:34:23").AddMinutes(5*$i).ToString("s")
            network = @{tcpSent=100+$i;tcpResent=$i;paths=$paths}
            web = @{first=204;second=200;direct=200}
        } | ConvertTo-Json -Depth 6 -Compress
    }
    $files[$peak] = ($slots[0..10] + $slots[0]) -join "`n"
    $partial = (Read-Result).peak
    Assert-Equal $partial.status "partial" "duplicate cannot replace missing slot"
    Assert-Equal $partial.samples 11 "unique slots"
    $files[$peak] = $slots -join "`n"
    $full = (Read-Result).peak
    Assert-Equal $full.status "complete" "scheduled slots"
    Assert-Equal $full.tcpSent 1266 "sum of denominators"
    Assert-Equal $full.tcpResent 66 "sum of retransmits"
    Assert-Equal $full.missed.gateway 12 "gateway loss independent of HTTP"
    Assert-Equal $full.webFailures 0 "ICMP does not imply HTTP failure"
    foreach ($bad in @("{", $slots[0].Replace("09:34", "08:34"), $slots[0].Replace("tcpSent", "absent"),
        $slots[0].Replace("direct", "absent"))) {
        $files[$peak] = $bad
        $rejected = $false
        try { $null = Read-Result } catch { $rejected = $true }
        Assert-Equal $rejected $true "invalid data rejected"
    }
} finally {
    $env:CODEX_REMOTE_EXECUTION_TARGET = $savedTarget
}
"office health checks passed"
