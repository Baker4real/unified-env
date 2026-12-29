#Requires -Version 7.5
[CmdletBinding()]
param([string]$EvidenceRoot = 'D:/agents/run-evidence/display-topology-snapshot-tests')

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

$runRoot = Join-Path ([IO.Path]::GetFullPath($EvidenceRoot)) ([guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($runRoot)
$entry = Join-Path $PSScriptRoot 'Get-DisplayTopologySnapshot.ps1'
$checked = Join-Path $PSScriptRoot 'Invoke-CheckedPowerShell.ps1'
$cases = [Collections.Generic.List[object]]::new()

function Check([string]$Name, [scriptblock]$Body) {
    try {
        & $Body
        $cases.Add([pscustomobject]@{ name = $Name; passed = $true })
    } catch {
        $cases.Add([pscustomobject]@{ name = $Name; passed = $false; reason = $_.Exception.Message })
    }
}

function Assert([bool]$Condition, [string]$Reason) {
    if (-not $Condition) { throw $Reason }
}

function Start-ScriptSubprocess([string]$ScriptPath, [string[]]$Arguments) {
    $psi = [Diagnostics.ProcessStartInfo]::new((Join-Path $PSHOME 'pwsh.exe'))
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = $utf8
    $psi.StandardErrorEncoding = $utf8
    foreach ($arg in @('-NoProfile', '-NonInteractive', '-File', $ScriptPath) + $Arguments) {
        $psi.ArgumentList.Add($arg)
    }
    $child = [Diagnostics.Process]::Start($psi)
    return [pscustomobject]@{
        process = $child
        stdoutTask = $child.StandardOutput.ReadToEndAsync()
        stderrTask = $child.StandardError.ReadToEndAsync()
        completed = $false
    }
}

function Complete-ScriptSubprocess($Handle) {
    $child = $Handle.process
    try {
        if (-not $child.WaitForExit(30000)) {
            $child.Kill($true)
            [void]$child.WaitForExit(5000)
            throw 'display-topology-snapshot-timeout'
        }
        return [pscustomobject]@{
            exitCode = $child.ExitCode
            stdout = $Handle.stdoutTask.GetAwaiter().GetResult()
            stderr = $Handle.stderrTask.GetAwaiter().GetResult()
        }
    } finally {
        $Handle.completed = $true
        $child.Dispose()
    }
}

function Invoke-ScriptInProcess([string]$ScriptPath, [hashtable]$Parameters) {
    $outWriter = [IO.StringWriter]::new()
    $errWriter = [IO.StringWriter]::new()
    $prevOut = [Console]::Out
    $prevErr = [Console]::Error
    $global:LASTEXITCODE = 0
    $exitCode = 0
    $outLines = [Collections.Generic.List[string]]::new()
    $errLines = [Collections.Generic.List[string]]::new()
    try {
        [Console]::SetOut($outWriter)
        [Console]::SetError($errWriter)
        Set-StrictMode -Off
        $raw = @(& $ScriptPath @Parameters 2>&1)
        $exitCode = if ($null -ne $global:LASTEXITCODE) { [int]$global:LASTEXITCODE } else { 0 }
        foreach ($item in $raw) {
            if ($item -is [Management.Automation.ErrorRecord]) { $errLines.Add($item.ToString()) }
            elseif ($null -ne $item) { $outLines.Add([string]$item) }
        }
        if ($exitCode -eq 0 -and $errLines.Count -gt 0) { $exitCode = 1 }
    } catch {
        $exitCode = 1
        $errLines.Add($_.Exception.Message)
    } finally {
        Set-StrictMode -Version Latest
        [Console]::SetOut($prevOut)
        [Console]::SetError($prevErr)
        [Console]::OutputEncoding = $utf8
        $global:LASTEXITCODE = 0
    }
    return [pscustomobject]@{
        exitCode = $exitCode
        stdout = $outWriter.ToString() + ($outLines -join "`n")
        stderr = $errWriter.ToString() + ($errLines -join "`n")
    }
}

# Start the read-only live CLI subprocess first so static preflight and fixture checks overlap with it.
$liveHandle = Start-ScriptSubprocess -ScriptPath $entry -Arguments @('-Hours', '24', '-MaxEvents', '10')
try {

Check 'passes-checked-powershell-static-preflight' {
    $res = Invoke-ScriptInProcess -ScriptPath $checked -Parameters @{ ScriptPath = $entry; CheckOnly = $true }
    Assert ($res.exitCode -eq 0) ('preflight-exit-' + $res.exitCode + ':' + $res.stderr)
}

Check 'synthetic-virtual-only-with-dp-surprise-removal' {
    $fxPath = Join-Path $runRoot 'fx-virtual-only.json'
    $fx = [ordered]@{
        activePaths = @(
            [ordered]@{
                tech = 'INDIRECT_VIRTUAL'
                friendlyName = 'S2719DGF'
                adapterPath = '\\?\ROOT#DISPLAY#0001'
                monitorPath = '\\?\DISPLAY#DELD0E6#1&15ecd195&0&UID256'
                desktopRes = '3168x1440'
                activeSignalRes = '3168x1440'
                currentHz = 144.0
            }
        )
        pnpSurpriseRemovals = @(
            [ordered]@{ time = '2026-12-15 20:42:41.956'; id = 1010; message = 'DISPLAY\SAM72B0\5&30a33deb&1&UID4353 surprise removed' },
            [ordered]@{ time = '2026-12-15 20:44:47.632'; id = 1010; message = 'DISPLAY\DELD0E6\1&15ecd195&0&UID256 surprise removed' }
        )
        audio = [ordered]@{
            defaultName = 'Speakers'
            defaultInterface = 'Realtek(R) Audio'
            activeRenderEndpoints = @(
                [ordered]@{ name = 'Speakers'; iface = 'Realtek(R) Audio'; isDefault = $true }
            )
        }
    }
    [IO.File]::WriteAllText($fxPath, ($fx | ConvertTo-Json -Depth 6), $utf8)
    $res = Invoke-ScriptInProcess -ScriptPath $entry -Parameters @{ FixtureJsonPathForTest = $fxPath }
    Assert ($res.exitCode -eq 0) ('fx-exit-' + $res.exitCode + ':' + $res.stderr)
    $j = $res.stdout | ConvertFrom-Json -ErrorAction Stop
    Assert ($j.schemaVersion -eq 1 -and $j.status -eq 'complete' -and $j.mode -eq 'fixture') 'fx-header-invalid'
    Assert ($j.diagnostics.onlyVirtualActive -eq $true) 'expected-onlyVirtualActive-true'
    Assert ($j.diagnostics.physicalActiveCount -eq 0 -and $j.diagnostics.virtualActiveCount -eq 1) 'expected-0-phys-1-virt'
    Assert ($j.diagnostics.recentPhysicalSurpriseRemovals -eq 1) ('expected-1-phys-removal-got-' + $j.diagnostics.recentPhysicalSurpriseRemovals)
    Assert ($j.diagnostics.hdmiAudioHijackSuspected -eq $false) 'expected-hdmiAudioHijackSuspected-false'
}

Check 'synthetic-hdmi21-with-audio-hijack-detected' {
    $fxPath = Join-Path $runRoot 'fx-hdmi-hijack.json'
    $fx = [ordered]@{
        activePaths = @(
            [ordered]@{
                tech = 'HDMI'
                friendlyName = 'Odyssey G7'
                adapterPath = '\\?\PCI#VEN_10DE&DEV_2C05'
                monitorPath = '\\?\DISPLAY#SAM72C1#5&30a33deb&1&UID4352'
                desktopRes = '3840x2160'
                activeSignalRes = '3840x2160'
                currentHz = 165.0
                colorEncoding = 'RGB'
                bpc = 10
                hdrEnabled = $true
            }
        )
        pnpSurpriseRemovals = @()
        audio = [ordered]@{
            defaultName = 'Odyssey G7'
            defaultInterface = 'NVIDIA High Definition Audio'
            activeRenderEndpoints = @(
                [ordered]@{ name = 'Odyssey G7'; iface = 'NVIDIA High Definition Audio'; isDefault = $true },
                [ordered]@{ name = 'Speakers'; iface = 'Realtek(R) Audio'; isDefault = $false }
            )
        }
    }
    [IO.File]::WriteAllText($fxPath, ($fx | ConvertTo-Json -Depth 6), $utf8)
    $res = Invoke-ScriptInProcess -ScriptPath $entry -Parameters @{ FixtureJsonPathForTest = $fxPath }
    Assert ($res.exitCode -eq 0) ('fx-hdmi-exit-' + $res.exitCode + ':' + $res.stderr)
    $j = $res.stdout | ConvertFrom-Json -ErrorAction Stop
    Assert ($j.diagnostics.onlyVirtualActive -eq $false) 'expected-onlyVirtualActive-false'
    Assert ($j.diagnostics.physicalActiveCount -eq 1 -and $j.diagnostics.virtualActiveCount -eq 0) 'expected-1-phys-0-virt'
    Assert ($j.diagnostics.hdmiAudioHijackSuspected -eq $true) 'expected-hdmiAudioHijackSuspected-true'
}

# Production default path test without passing ANY *ForTest seam parameter
Check 'live-readonly-default-paths-without-fortest-seams' {
    $res = Complete-ScriptSubprocess $liveHandle
    Assert ($res.exitCode -eq 0) ('live-exit-' + $res.exitCode + ':' + $res.stderr)
    Assert ([string]::IsNullOrWhiteSpace($res.stderr)) ('live-stderr:' + $res.stderr)
    Assert ([Text.Encoding]::UTF8.GetByteCount($res.stdout) -lt 32768) 'live-output-too-large'

    $j = $res.stdout | ConvertFrom-Json -ErrorAction Stop
    Assert ($j.schemaVersion -eq 1 -and $j.status -eq 'complete' -and $j.mode -eq 'live') 'live-header-invalid'
    Assert ($j.recentEvents.pnpSurpriseRemovals.status -in @('ok', 'empty', 'access-denied')) 'live-pnp-status-invalid'
    Assert ($j.recentEvents.displayConfigCalls.status -in @('ok', 'empty', 'access-denied')) 'live-disp-status-invalid'
    Assert ($j.recentEvents.kernelPowerTransitions.status -in @('ok', 'empty', 'access-denied')) 'live-kp-status-invalid'
    Assert ($null -ne $j.diagnostics) 'live-diagnostics-missing'
    foreach ($p in @($j.activePaths | Where-Object { $null -ne $_ })) {
        if ($p.activeSignalRes) {
            Assert ($p.activeSignalRes -match '^\d{3,5}x\d{3,5}$') ('invalid-activeSignalRes:' + $p.activeSignalRes)
        }
    }
}
} finally {
    if ($null -ne $liveHandle -and -not $liveHandle.completed) {
        try { if (-not $liveHandle.process.HasExited) { $liveHandle.process.Kill($true); [void]$liveHandle.process.WaitForExit(5000) } } catch {}
        try { $liveHandle.process.Dispose() } catch {}
    }
}

$results = @($cases)
[pscustomobject]@{
    status = if (@($results | Where-Object { -not $_.passed }).Count -eq 0) { 'passed' } else { 'failed' }
    cases = $results.Count
    results = $results
    evidenceDirectory = $runRoot
} | ConvertTo-Json -Depth 8 -Compress
if (@($results | Where-Object { -not $_.passed }).Count -gt 0) { exit 1 }
