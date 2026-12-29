#requires -Version 7.4
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$repo = Split-Path -Parent $PSScriptRoot
$entry = Join-Path $repo 'managed/host-diagnostics/Get-TailscaleMeshDiagnostic.ps1'
$utf8 = [Text.UTF8Encoding]::new($false)
$evidence = 'D:/agents/run-evidence/tailscale-mesh-diagnostic-tests/' + [guid]::NewGuid().ToString('N')
$pathRoot = Join-Path $evidence 'path'
$null = New-Item -ItemType Directory -Path $pathRoot -Force

$statusFixture = [ordered]@{
    Peer = [ordered]@{
        'nodekey:fixture-relay' = [ordered]@{
            HostName = 'minmin-guai-office'
            DNSName = 'minmin-guai-office.fixture.ts.net.'
            Online = $true
            Active = $true
            Relay = 'lax'
            CurAddr = ''
            LastHandshake = '2026-11-10T12:00:00Z'
            RxBytes = 1234
            TxBytes = 5678
            PublicKey = 'fixture-node-key-must-not-be-emitted'
        }
        'nodekey:fixture-offline' = [ordered]@{
            HostName = 'zi-xi-shi'
            DNSName = 'zi-xi-shi.fixture.ts.net.'
            Online = $false
            Active = $false
            Relay = 'nyc'
            CurAddr = '192.0.2.20:41641'
            LastHandshake = '2026-11-10T11:00:00Z'
            RxBytes = 20
            TxBytes = 10
        }
    }
} | ConvertTo-Json -Depth 6 -Compress
[IO.File]::WriteAllText((Join-Path $pathRoot 'tailscale-status.json'), $statusFixture, $utf8)
$fakeTailscale = Join-Path $pathRoot 'tailscale.cmd'
[IO.File]::WriteAllText($fakeTailscale, (@(
    '@echo off'
    'if "%~1"=="status" goto status'
    'if "%~1"=="ping" goto ping'
    'exit /b 2'
    ':status'
    'type "%~dp0tailscale-status.json"'
    'exit /b 0'
    ':ping'
    'if "%~6"=="minmin-guai-office" goto relay'
    'if "%~6"=="zi-xi-shi" goto offline'
    'exit /b 2'
    ':relay'
    'echo pong from minmin-guai-office (192.0.2.10) via DERP(lax) in 961ms direct connection not established'
    'exit /b 1'
    ':offline'
    'echo ping zi-xi-shi timed out no reply'
    'exit /b 1'
) -join "`r`n") + "`r`n", $utf8)

$logPath = Join-Path $evidence 'tailscaled.log'
$logLines = [Collections.Generic.List[string]]::new()
$logLines.Add('2026/11/10 19:59:59 daemon started')
for ($index = 0; $index -lt 11; $index++) {
    $kind = if ($index % 2 -eq 0) { 'DERP connection read EOF' } else { 'wg: Handshake did not complete after 5 seconds, retrying' }
    $line = '2026/11/10 20:00:' + $index.ToString('00') + ' ' + $kind
    if ($index -eq 10) { $line += ' token=FIXTURE_SECRET_VALUE ' + ('x' * 2000) }
    $logLines.Add($line)
}
[IO.File]::WriteAllLines($logPath, $logLines, $utf8)

function Invoke-MeshEntry([string]$DiagnosticLogPath, [string[]]$ExtraArgs = @(), [switch]$Subprocess) {
    if ($Subprocess) {
        $psi = [Diagnostics.ProcessStartInfo]::new((Join-Path $PSHOME 'pwsh.exe'))
        foreach ($argument in (@('-NoProfile', '-NonInteractive', '-File', $entry, '-LogPath', $DiagnosticLogPath) + $ExtraArgs)) { $psi.ArgumentList.Add($argument) }
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.StandardOutputEncoding = $utf8
        $psi.StandardErrorEncoding = $utf8
        $psi.Environment['PATH'] = $pathRoot + [IO.Path]::PathSeparator + $env:PATH
        $process = [Diagnostics.Process]::Start($psi)
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(30000)) { $process.Kill($true); throw 'Mesh diagnostic entry timed out' }
        return [pscustomobject]@{
            exitCode = $process.ExitCode
            stdout = $stdout.GetAwaiter().GetResult()
            stderr = $stderr.GetAwaiter().GetResult()
        }
    }
    $splat = @{ LogPath = $DiagnosticLogPath }
    for ($i = 0; $i -lt $ExtraArgs.Count; $i++) {
        $tok = $ExtraArgs[$i]
        if ($tok -eq '-Json') {
            $splat.Json = $true
        } elseif ($tok -eq '-TargetHost' -and ($i + 1) -lt $ExtraArgs.Count) {
            $i++
            $splat.TargetHost = $ExtraArgs[$i]
        } else {
            return Invoke-MeshEntry $DiagnosticLogPath $ExtraArgs -Subprocess
        }
    }
    $savedPath = [Environment]::GetEnvironmentVariable('PATH', 'Process')
    $global:LASTEXITCODE = 0
    try {
        [Environment]::SetEnvironmentVariable('PATH', ($pathRoot + [IO.Path]::PathSeparator + $savedPath), 'Process')
        $raw = @(& $entry @splat 2>&1)
        $exitCode = [int]$global:LASTEXITCODE
        $outLines = [Collections.Generic.List[string]]::new()
        $errLines = [Collections.Generic.List[string]]::new()
        foreach ($item in $raw) {
            if ($item -is [System.Management.Automation.ErrorRecord]) { $errLines.Add($item.ToString()) }
            elseif ($null -ne $item) { $outLines.Add([string]$item) }
        }
        [pscustomobject]@{
            exitCode = $exitCode
            stdout = ($outLines -join "`r`n")
            stderr = ($errLines -join "`r`n")
        }
    } finally {
        [Environment]::SetEnvironmentVariable('PATH', $savedPath, 'Process')
        [Console]::OutputEncoding = $utf8
        $global:LASTEXITCODE = 0
    }
}

$previousPath = $env:PATH
$env:PATH = $pathRoot + [IO.Path]::PathSeparator + $previousPath
try {
    $resolved = Get-Command tailscale -CommandType Application | Select-Object -First 1
    if ($resolved.Source -ne $fakeTailscale) { throw "tailscale resolved to $($resolved.Source) instead of the fixture" }
} finally { $env:PATH = $previousPath }

$result = Invoke-MeshEntry $logPath -Subprocess
if ($result.exitCode -ne 0) { throw "Mesh diagnostic failed: $($result.stderr)" }
$report = $result.stdout | ConvertFrom-Json -ErrorAction Stop
if ($report.status -ne 'completed' -or $report.peers.Count -ne 2) { throw 'Mesh diagnostic did not return both default peers' }
$relay = @($report.peers | Where-Object targetHost -eq 'minmin-guai-office')[0]
if ($relay.status -ne 'ok' -or -not $relay.online -or -not $relay.active -or $relay.relay -ne 'lax' -or $relay.rx -ne 1234 -or $relay.tx -ne 5678) { throw 'Relay peer status projection is incorrect' }
if ($relay.ping.exitCode -ne 1 -or -not $relay.ping.pong -or -not $relay.ping.available -or $relay.ping.connectionType -ne 'relay' -or $relay.ping.directEstablished) { throw 'A pong with transport exit 1 was not reported as an available relay' }
$offline = @($report.peers | Where-Object targetHost -eq 'zi-xi-shi')[0]
if ($offline.ping.exitCode -ne 1 -or $offline.ping.pong -or $offline.ping.available -or $offline.ping.connectionType -ne 'unreachable' -or $offline.ping.directEstablished) { throw 'A no-pong response was not reported as unavailable' }
if ($report.log.logStatus -ne 'read' -or $report.log.derpEofCount -ne 6 -or $report.log.handshakeFailureCount -ne 5) { throw 'Daemon log error counts are incorrect' }
if ($report.log.firstErrorTime -ne '2026/11/10 20:00:00' -or $report.log.lastErrorTime -ne '2026/11/10 20:00:10') { throw 'Daemon log first/last error times are incorrect' }
if ($report.log.excerpts.Count -ne 8 -or @($report.log.excerpts | Where-Object { $_.Length -gt 240 }).Count -ne 0) { throw 'Daemon log excerpts exceeded their bound' }
if ($result.stdout.Contains('FIXTURE_SECRET_VALUE') -or $result.stdout.Contains('fixture-node-key-must-not-be-emitted') -or $result.stdout.Length -gt 8000) { throw 'Mesh diagnostic leaked fixture secrets or exceeded its output bound' }

$missingLog = Join-Path $evidence 'missing.log'
$missing = Invoke-MeshEntry $missingLog
$missingReport = $missing.stdout | ConvertFrom-Json -ErrorAction Stop
if ($missing.exitCode -ne 0 -or $missingReport.log.logStatus -ne 'not-found' -or $null -ne $missingReport.log.derpEofCount -or $null -ne $missingReport.log.handshakeFailureCount) { throw 'A missing daemon log was presented as a clean scan' }

$jsonSwitch = Invoke-MeshEntry $missingLog @('-Json')
$jsonSwitchReport = $jsonSwitch.stdout | ConvertFrom-Json -ErrorAction Stop
if ($jsonSwitch.exitCode -ne 0 -or $jsonSwitchReport.status -ne 'completed' -or $jsonSwitchReport.peers.Count -ne 2) { throw 'Compatibility -Json switch failed on Get-TailscaleMeshDiagnostic.ps1' }

[ordered]@{ status = 'passed'; cases = 4; evidence = $evidence } | ConvertTo-Json -Compress
