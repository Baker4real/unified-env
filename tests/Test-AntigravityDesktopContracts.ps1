#Requires -Version 7.5
[CmdletBinding()]
param(
    [ValidateSet('Projection','QueryFailure','ProjectionAndQueryFailure','ProxyHealth')][string]$ProcessFixture,
    [string]$ProxyLogPath,
    [string]$ProjectionOutPath
)

$ErrorActionPreference = 'Stop'
$utf8 = [Text.UTF8Encoding]::new($false)
$diagnostics = Join-Path (Split-Path -Parent $PSScriptRoot) 'managed/host-diagnostics'
$desktopDiagnostic = Join-Path $diagnostics 'antigravity/Test-AntigravityDesktop.ps1'
$fixtureToken = 'synthetic-only-prefix--type=credential-fragment-fixture-tail'
$fixtureValue = 'synthetic-environment-value--fixture-tail'

if ($ProcessFixture -eq 'ProxyHealth') {
    & $desktopDiagnostic -ProxySnapshot -ProcessId $PID -SkipNetwork -LogPath $ProxyLogPath
    return
}

if ($ProcessFixture) {
    $appPath = 'D:\Apps\Google.Antigravity\Antigravity.exe'
    $cmdPath = Join-Path $env:SystemRoot 'System32/cmd.exe'
    $created = [datetime]::new(2026, 1, 1, 0, 0, 1, [DateTimeKind]::Utc)
    $argsById = @{
        4101 = ''
        4102 = ' --type=renderer --csrf_token=' + $fixtureToken
        4103 = ' "--import" preload.mjs --csrf_token=' + $fixtureToken
        4104 = ' --csrf_token=' + $fixtureToken + ' --metadata="value --type=not-a-switch" --type-renderer'
        4105 = ' --updated'
        4106 = ' --updated --import preload.mjs'
    }
    $fixtureState = @{ mode = if ($ProcessFixture -eq 'ProjectionAndQueryFailure') { 'Projection' } else { $ProcessFixture } }
    function Get-CimInstance {
        [CmdletBinding()]
        param($ClassName, $Filter, $Property)
        if ($fixtureState.mode -eq 'QueryFailure') {
            Write-Warning $fixtureToken
            Write-Information $fixtureValue
            throw $fixtureToken
        }
        if ($Filter -eq "ProcessId = 4200 AND Name = 'cmd.exe'") {
            return [pscustomobject]@{
                ProcessId=4200; SessionId=7; ExecutablePath=$cmdPath; CreationDate=$created.AddSeconds(-1)
                CommandLine=('"{0}" /d /s /c ""D:\Fixture with spaces\node.cmd" {1}"' -f $cmdPath, $fixtureToken)
            }
        }
        foreach ($number in 4101..4106) {
            [pscustomobject]@{
                ProcessId=$number; ParentProcessId=$(if ($number -eq 4103) { 4200 } else { 4000 })
                ExecutablePath=$appPath; SessionId=7; CreationDate=$created
                CommandLine=('"{0}"{1}' -f $appPath, $argsById[$number])
                Environment=@{FIXTURE_SECRET=$fixtureValue}
            }
        }
    }
    function Get-Process($Id) {
        [pscustomobject]@{Id=$Id; SessionId=7; Path=$appPath; StartTime=$created; MainWindowHandle=100; HasExited=$false}
    }
    if ($ProcessFixture -eq 'ProjectionAndQueryFailure') {
        $projOut = @(& $desktopDiagnostic -ProcessSnapshot 2>&1)
        $projErrors = @($projOut | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] })
        if ($projErrors.Count -gt 0) { throw 'Projection wrote unexpected stderr.' }
        [IO.File]::WriteAllText($ProjectionOutPath, (($projOut | ForEach-Object { [string]$_ }) -join "`n"), $utf8)
        $fixtureState.mode = 'QueryFailure'
        & $desktopDiagnostic -ProcessSnapshot
        return
    }
    & $desktopDiagnostic -ProcessSnapshot
    return
}

function Start-ExternalSubprocess([string]$Name, [string]$FileName, [string[]]$Arguments, [hashtable]$Environment = @{}) {
    $start = [Diagnostics.ProcessStartInfo]::new($FileName)
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.StandardOutputEncoding = $utf8
    $start.StandardErrorEncoding = $utf8
    foreach ($argument in $Arguments) { $start.ArgumentList.Add($argument) }
    foreach ($key in $Environment.Keys) { $start.Environment[$key] = $Environment[$key] }
    $child = [Diagnostics.Process]::Start($start)
    [pscustomobject]@{
        name = $Name
        process = $child
        stdoutTask = $child.StandardOutput.ReadToEndAsync()
        stderrTask = $child.StandardError.ReadToEndAsync()
    }
}

function Complete-ExternalSubprocess($Handle) {
    $child = $Handle.process
    try {
        if (-not $child.WaitForExit(120000)) {
            $child.Kill($true)
            [void]$child.WaitForExit(5000)
            throw "Antigravity contract subprocess timed out: $($Handle.name)"
        }
        [pscustomobject]@{
            name = $Handle.name
            exitCode = $child.ExitCode
            stdout = $Handle.stdoutTask.GetAwaiter().GetResult()
            stderr = $Handle.stderrTask.GetAwaiter().GetResult()
        }
    } finally {
        if (-not $child.HasExited) { try { $child.Kill($true) } catch {} }
        $child.Dispose()
    }
}

$pwsh = Join-Path $PSHOME 'pwsh.exe'
$python = (Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$node = (Get-Command node.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$runTag = [guid]::NewGuid().ToString('N')
$projOutPath = Join-Path $env:TEMP ('antigravity-projection-' + $runTag + '.json')
$proxyLog = Join-Path $env:TEMP ('antigravity-proxy-health-' + $runTag + '.log')
$fixtureLines = @(
    'W1201 22:55:26.506881 116 cache.go:232] failed to get load code assist response: SYNTHETIC_PRIVATE_VALUE',
    'E1201 22:55:47.855558 99 server.go:1670] Failed to get OAuth token: oauth2.googleapis.com/token connectex SYNTHETIC_PRIVATE_VALUE',
    'ordinary private log line: SYNTHETIC_PRIVATE_VALUE'
)
[IO.File]::WriteAllLines($proxyLog, $fixtureLines, $utf8)

$credentialProxy = 'http://testuser:SYNTHETIC_PRIVATE_VALUE@127.0.0.1:17897/private?token=SYNTHETIC_PRIVATE_VALUE'
$proxyEnv = @{
    HTTP_PROXY = $credentialProxy
    HTTPS_PROXY = $credentialProxy
    ALL_PROXY = 'SYNTHETIC_PRIVATE_VALUE'
    NO_PROXY = 'localhost,oauth2.googleapis.com'
}

$asyncHandles = [Collections.Generic.List[object]]::new()
try {
    # Launch independent external subprocesses in parallel to overlap with main-thread Test-DesktopShortcut ($PID window binding).
    $projFailHandle = Start-ExternalSubprocess 'ProjectionAndQueryFailure' $pwsh @('-NoProfile', '-NonInteractive', '-File', $PSCommandPath, '-ProcessFixture', 'ProjectionAndQueryFailure', '-ProjectionOutPath', $projOutPath)
    $asyncHandles.Add($projFailHandle)
    $proxyHandle = Start-ExternalSubprocess 'ProxyHealth' $pwsh @('-NoProfile', '-NonInteractive', '-File', $PSCommandPath, '-ProcessFixture', 'ProxyHealth', '-ProxyLogPath', $proxyLog) $proxyEnv
    $asyncHandles.Add($proxyHandle)
    $launcherHandle = Start-ExternalSubprocess 'Test-AntigravityLauncher' $pwsh @('-NoProfile', '-NonInteractive', '-File', (Join-Path $diagnostics 'antigravity/Test-AntigravityLauncher.ps1'))
    $asyncHandles.Add($launcherHandle)
    $wslPatchHandle = Start-ExternalSubprocess 'test_wsl_patch' $python @('-B', '-I', (Join-Path $diagnostics 'antigravity/test_wsl_patch.py'))
    $asyncHandles.Add($wslPatchHandle)
    $quotaHealthHandle = Start-ExternalSubprocess 'test_quota_health' $node @((Join-Path $diagnostics 'antigravity/test_quota_health.cjs'))
    $asyncHandles.Add($quotaHealthHandle)

    # Keep Test-DesktopShortcut isolated on the main thread ($PID window binding); reuse its compiled AntigravityProcessIdentity for CustomizationStatus.
    & (Join-Path $diagnostics 'Test-DesktopShortcut.ps1')
    & (Join-Path $diagnostics 'antigravity/Test-AntigravityCustomizationStatus.ps1')

    $projFail = Complete-ExternalSubprocess $projFailHandle
    $projStdout = if ([IO.File]::Exists($projOutPath)) { [IO.File]::ReadAllText($projOutPath, $utf8) } else { '' }
    foreach ($stream in @($projStdout, $projFail.stdout, $projFail.stderr)) {
        foreach ($fragment in @($fixtureToken, $fixtureValue, 'credential-fragment-fixture-tail', 'not-a-switch', 'node.cmd', '--csrf_token')) {
            if ($stream.Contains($fragment, [StringComparison]::OrdinalIgnoreCase)) {
                throw 'Synthetic process data escaped to stdout or stderr.'
            }
        }
    }
    if (-not $projStdout) { throw 'The process snapshot did not succeed with clean stderr.' }
    $rows = $projStdout | ConvertFrom-Json -NoEnumerate
    if ($rows -isnot [array] -or $rows.Count -ne 6) { throw 'Expected one fixed JSON row per fixture process.' }
    $expectedFields = 'pid,ppid,identityVerified,hasMainWindow,isDesktopMain,hasElectronTypeSwitch,firstArgumentIsImport,parentInvokesNodeCmd'
    foreach ($row in $rows) {
        if (($row.PSObject.Properties.Name -join ',') -cne $expectedFields -or
            $row.pid -isnot [long] -or $row.ppid -isnot [long]) { throw 'A process snapshot row has an unexpected shape.' }
        foreach ($property in $row.PSObject.Properties | Select-Object -Skip 2) {
            if ($property.Value -isnot [bool]) { throw 'Process roles and switches must be booleans.' }
        }
    }
    $main, $renderer, $wrapper, $opaque, $updated, $mixed = $rows | Sort-Object pid
    if ($main.pid -ne 4101 -or -not $main.isDesktopMain -or
        $renderer.pid -ne 4102 -or -not $renderer.hasElectronTypeSwitch -or $renderer.isDesktopMain -or
        $wrapper.pid -ne 4103 -or $wrapper.ppid -ne 4200 -or -not $wrapper.firstArgumentIsImport -or
        -not $wrapper.parentInvokesNodeCmd -or $wrapper.isDesktopMain -or
        $opaque.pid -ne 4104 -or $opaque.hasElectronTypeSwitch -or $opaque.firstArgumentIsImport -or $opaque.isDesktopMain) {
        throw 'The process snapshot misclassified a Desktop, renderer, Node wrapper or opaque argument.'
    }
    if (-not $updated.isDesktopMain -or $mixed.isDesktopMain) {
        throw 'Only a sole --updated argument may identify a desktop launched by the updater.'
    }
    if ($projFail.exitCode -ne 1 -or $projFail.stdout -or -not $projFail.stderr.Contains('antigravity-process-query-failed')) {
        throw 'Process query failure did not return the fixed refusal with empty stdout.'
    }
    'Antigravity process snapshot checked fixed booleans and synthetic data exclusion on stdout and stderr, including query failure.'

    $proxyRun = Complete-ExternalSubprocess $proxyHandle
    foreach ($stream in @($proxyRun.stdout, $proxyRun.stderr)) {
        foreach ($fragment in @('SYNTHETIC_PRIVATE_VALUE', 'testuser', '/private', 'oauth2.googleapis.com/token')) {
            if ($stream.Contains($fragment, [StringComparison]::OrdinalIgnoreCase)) {
                throw 'Synthetic proxy credentials, paths or raw log lines escaped to output.'
            }
        }
    }
    if ($proxyRun.exitCode -ne 0 -or $proxyRun.stderr) { throw 'The proxy health fixture did not succeed with clean stderr.' }
    if ($utf8.GetByteCount($proxyRun.stdout) -gt 6000) { throw 'The proxy health output exceeded its budget.' }
    $health = $proxyRun.stdout | ConvertFrom-Json -ErrorAction Stop
    if ($health.status -ne 'partial' -or $health.recommendation -ne 'run-network-probe' -or
        @($health.processes).Count -ne 1 -or $health.processes[0].environmentStatus -ne 'read' -or
        $health.processes[0].proxy.HTTPS_PROXY.host -ne '127.0.0.1' -or
        $health.processes[0].proxy.HTTPS_PROXY.credentialsPresent -ne $true -or
        $health.processes[0].proxy.ALL_PROXY.status -ne 'unparseable' -or
        $health.processes[0].proxy.NO_PROXY.googleOAuthBypassed -ne $true -or
        $health.oauth.active.status -ne 'skipped' -or $null -ne $health.oauth.control -or
        $health.log.status -ne 'read' -or $health.log.scannedLines -ne 3 -or $health.log.matchingLines -ne 2 -or
        @($health.log.recent).Count -ne 2 -or $health.log.recent[0].category -ne 'load-code-assist-failed' -or
        $health.log.recent[1].category -ne 'oauth-tcp-timeout') {
        throw 'Proxy health did not preserve its redaction, bounded log or offline snapshot contract.'
    }
    'Antigravity proxy health checked real PEB projection, credential redaction, NO_PROXY detection and bounded log categories.'

    foreach ($subHandle in @($launcherHandle, $wslPatchHandle, $quotaHealthHandle)) {
        $subResult = Complete-ExternalSubprocess $subHandle
        if (-not [string]::IsNullOrWhiteSpace($subResult.stdout)) { Write-Output $subResult.stdout.TrimEnd("`r", "`n") }
        if ($subResult.exitCode -ne 0) {
            throw ("$($subResult.name) failed (exit=$($subResult.exitCode)): $($subResult.stderr)")
        }
    }
} finally {
    foreach ($h in $asyncHandles) {
        try { if (-not $h.process.HasExited) { $h.process.Kill($true) } } catch {}
        try { $h.process.Dispose() } catch {}
    }
    if ([IO.File]::Exists($projOutPath)) { [IO.File]::Delete($projOutPath) }
    if ([IO.File]::Exists($proxyLog)) { [IO.File]::Delete($proxyLog) }
}
