#requires -Version 7.4
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

$startedAt = (Get-Date).ToUniversalTime().ToString('o')
$comp = [string]$env:COMPUTERNAME
$identityOk = ($comp -eq 'PC-20250421IVIW')
$MB = 1048576L
$GB = 1073741824L
$now = Get-Date
$procs = @(Get-Process -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name -Unique | ForEach-Object { $_.ToLowerInvariant() })

function Get-DirBytes([string]$PathStr) {
    if (-not (Test-Path -LiteralPath $PathStr)) { return [int64]0 }
    $it = Get-Item -LiteralPath $PathStr -Force -ErrorAction SilentlyContinue
    if ($null -eq $it -or ($it.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return [int64]0 }
    if (-not $it.PSIsContainer) { return [int64]$it.Length }
    $sum = [int64]0
    foreach ($f in @(Get-ChildItem -LiteralPath $PathStr -Recurse -File -Force -ErrorAction SilentlyContinue)) {
        if (-not ($f.Attributes -band [IO.FileAttributes]::ReparsePoint)) { $sum += [int64]$f.Length }
    }
    return $sum
}

$vols = @(Get-Volume | Where-Object { $_.DriveLetter -and $_.DriveType -eq 'Fixed' -and $_.FileSystem -eq 'NTFS' } | Sort-Object DriveLetter)
$volumesOut = @()
$fixedDrives = @()
foreach ($v in $vols) {
    $dl = [string]$v.DriveLetter
    $fixedDrives += $dl
    $volumesOut += [pscustomobject]@{
        drive = $dl
        status = [string]$v.OperationalStatus
        total_bytes = [int64]$v.Size
        free_before_bytes = [int64]$v.SizeRemaining
        free_after_bytes = [int64]$v.SizeRemaining
        net_gain_bytes = [int64]0
    }
}

$candidates = [System.Collections.Generic.List[object]]::new()
function Add-Candidate([System.Collections.Generic.List[object]]$Sink, [string]$Target, [string]$Reason, [int64]$MinBytes, [string[]]$SkipIfRunning = @()) {
    foreach ($pn in $SkipIfRunning) {
        if ($procs -contains $pn.ToLowerInvariant()) { return }
    }
    if (-not (Test-Path -LiteralPath $Target)) { return }
    $sz = Get-DirBytes $Target
    if ($sz -lt $MinBytes) { return }
    $Sink.Add([pscustomobject]@{
        target = $Target
        status = 'would-recycle'
        reason = $Reason
        bytes = $sz
    })
}

$adm = 'C:\Users\Administrator'
$jyLink = "$adm\AppData\Local\JianyingPro"
$jyMoved = 'D:\AppData-Moved\Local\JianyingPro'
$jyItem = Get-Item -LiteralPath $jyLink -Force -ErrorAction SilentlyContinue
$jyRoot = if (($null -ne $jyItem -and ($jyItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) -and (Test-Path -LiteralPath $jyMoved)) { $jyMoved } else { $jyLink }
Add-Candidate $candidates "$jyRoot\User Data\Cache" 'JianyingPro cache' (50 * $MB) @('JianyingPro')
Add-Candidate $candidates "$jyRoot\User Data\Log" 'JianyingPro logs' (50 * $MB) @('JianyingPro')
Add-Candidate $candidates "$jyRoot\CEF\Cache" 'JianyingPro CEF cache' (50 * $MB) @('JianyingPro')
Add-Candidate $candidates "$adm\AppData\Roaming\Tencent\xwechat\log" 'WeChat 4.x logs' (100 * $MB) @('Weixin')
Add-Candidate $candidates "$adm\AppData\Roaming\Tencent\QQLive\Log" 'QQLive logs' (100 * $MB) @('QQLive', 'QQLiveService')
Add-Candidate $candidates "$adm\AppData\Roaming\Tencent\QQLive\Webkit3\Cache_pac" 'QQLive Webkit cache' (50 * $MB) @('QQLive')
Add-Candidate $candidates "$adm\AppData\Roaming\Tencent\QQ\STemp" 'QQ STemp cache' (50 * $MB) @('QQ')
Add-Candidate $candidates "$adm\AppData\Local\Microsoft\Edge\User Data\Default\Cache\Cache_Data" 'Edge browser cache' (100 * $MB) @('msedge')
Add-Candidate $candidates "$adm\AppData\Local\NuGet" 'NuGet cache' (100 * $MB) @()
Add-Candidate $candidates 'D:\UserData\.cache\nuget' 'Migrated NuGet cache' (100 * $MB) @()
Add-Candidate $candidates "$adm\AppData\Local\CrashDumps" 'CrashDumps' (50 * $MB) @()
Add-Candidate $candidates "$adm\AppData\Roaming\kingsoft\office6\cache" 'WPS office6 cache' (100 * $MB) @('wps', 'et', 'wpp')
Add-Candidate $candidates 'E:\ff636083d81fe66b1adc3b4b4e47b3ab' 'Office E: QQLive HLS cache' (100 * $MB) @('QQLive', 'QQLiveService', 'QQLiveLCService')

foreach ($wxRoot in @('E:\xwechat_files', "$adm\xwechat_files")) {
    if (Test-Path -LiteralPath $wxRoot) {
        foreach ($wx in @(Get-ChildItem -LiteralPath $wxRoot -Directory -ErrorAction SilentlyContinue)) {
            Add-Candidate $candidates (Join-Path $wx.FullName 'cache') 'WeChat 4.x cache subdir' (100 * $MB) @('Weixin')
        }
    }
}

# Superseded JianyingPro app versions (keep newest)
$jyApps = "$jyRoot\Apps"
if ((Test-Path -LiteralPath $jyApps) -and (-not ($procs -contains 'jianyingpro'))) {
    $vers = @(Get-ChildItem -LiteralPath $jyApps -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^\d+(\.\d+)+$' } | Sort-Object LastWriteTime -Descending)
    if ($vers.Count -gt 1) {
        foreach ($oldV in $vers[1..($vers.Count - 1)]) {
            Add-Candidate $candidates $oldV.FullName 'Superseded JianyingPro version' (50 * $MB) @('JianyingPro')
        }
    }
}

# D:\Codex\temp clean clock-countdown-* & D:\Codex\tmp\proc-macro-srv* older than 3d
if (Test-Path -LiteralPath 'D:\Codex\temp') {
    foreach ($d in @(Get-ChildItem -LiteralPath 'D:\Codex\temp' -Directory -ErrorAction SilentlyContinue)) {
        if ($d.Name -match '^clock-countdown-(real-install-check|installer-test|install-package)-' -and $d.LastWriteTime -lt $now.AddDays(-3)) {
            Add-Candidate $candidates $d.FullName 'Expired clock-countdown temp' (1 * $MB) @()
        }
    }
}
if (Test-Path -LiteralPath 'D:\Codex\tmp') {
    foreach ($d in @(Get-ChildItem -LiteralPath 'D:\Codex\tmp' -Directory -ErrorAction SilentlyContinue)) {
        if ($d.Name -like 'proc-macro-srv*' -and $d.LastWriteTime -lt $now.AddDays(-3)) {
            Add-Candidate $candidates $d.FullName 'Expired proc-macro-srv temp' (1 * $MB) @('rust-analyzer')
        }
    }
}

# Read-only EmptyCheck on all fixed NTFS drives (C, D, E; excludes removable USB)
$entry = 'D:\Codex\.codex\scripts\Invoke-ManagedRecycle.ps1'
$bins = @{}
if (Test-Path -LiteralPath $entry) {
    foreach ($dl in $fixedDrives) {
        $raw = @(& $entry -Mode EmptyCheck -DriveLetter $dl 2>&1 | ForEach-Object { [string]$_ })
        $line = ($raw | Where-Object { $_.Trim().StartsWith('{') } | Select-Object -Last 1)
        if ($line) {
            $ec = $line | ConvertFrom-Json
            $bins[$dl] = [pscustomobject]@{
                drive = $dl
                status = [string]$ec.status
                before_bytes = [int64]($ec.bin.PSObject.Properties['bytes']?.Value ?? 0)
                after_bytes = [int64]($ec.bin.PSObject.Properties['bytes']?.Value ?? 0)
                after_items = [int]($ec.bin.PSObject.Properties['items']?.Value ?? 0)
            }
        }
    }
}

$warnings = @()
$cVol = @($volumesOut | Where-Object { $_.drive -eq 'C' }) | Select-Object -First 1
if ($null -ne $cVol -and $cVol.free_after_bytes -lt (25 * $GB)) {
    $warnings += "office-c-low-free-gb:$([math]::Round($cVol.free_after_bytes / $GB, 2))"
}

$totalCandBytes = [int64]0
foreach ($c in $candidates) { $totalCandBytes += [int64]$c.bytes }

$res = [pscustomobject]@{
    schema_version = 1
    target = 'office'
    mode = 'audit'
    ok = $identityOk
    status = if (-not $identityOk) { 'failed' } elseif ($warnings.Count -gt 0) { 'warn' } else { 'clean' }
    identity_verified = $identityOk
    computer_name = $comp
    protected_paths_untouched = $true
    allowed_empty_drives = $fixedDrives
    freed_bytes = [int64]0
    cli_clean = @()
    recycled = [pscustomobject]@{
        attempted = $candidates.Count
        succeeded = 0
        failed = 0
        bytes = $totalCandBytes
        items = $candidates
    }
    recycle_bins = $bins
    volumes = $volumesOut
    alerts = @()
    warnings = $warnings
    started_at = $startedAt
    finished_at = (Get-Date).ToUniversalTime().ToString('o')
}
$global:LASTEXITCODE = 0
$res | ConvertTo-Json -Depth 6 -Compress
