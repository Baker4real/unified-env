#Requires -Version 7.5
<#
.SYNOPSIS
Validate host diagnostic tools. Explorer recovery uses isolated owned test processes.
#>
[CmdletBinding()]
param(
    [string]$EvidenceRoot = 'D:/agents/run-evidence/host-diagnostics-checks',
    [switch]$SkipLiveSnapshot,
    [string[]]$OnlySuites = @()
)
$ErrorActionPreference = 'Stop'
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$fullRoot = [IO.Path]::GetFullPath($EvidenceRoot)
if (-not $fullRoot.StartsWith('D:\',[StringComparison]::OrdinalIgnoreCase)) { throw 'EvidenceRoot must resolve to D drive.' }
$runRoot = Join-Path $fullRoot ([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') + '-' + [guid]::NewGuid().ToString('N').Substring(0,8))
[void][IO.Directory]::CreateDirectory($runRoot)
$files = @(
    'Read-BoundedProjection.ps1','Test-BoundedProjection.ps1',
    'Read-SessionDocument.ps1','Test-SessionDocument.ps1',
    'Get-GitHubPublicationTarget.ps1','Test-GitHubPublicationTarget.ps1',
    'screenshot-geometry.mjs','screenshot-geometry.test.mjs','Test-ScreenshotGeometry.ps1',
    'Invoke-CheckedPowerShell.ps1','Test-CheckedPowerShell.ps1',
    'BrowserPrivacyProbe.py','Test-BrowserPrivacyProbe.py',
    'Get-NvidiaDownloadStatus.ps1','Test-NvidiaDownloadStatus.ps1',
    'Get-VcpkgHealth.ps1','Test-VcpkgHealth.ps1',
    'Get-TaskbarSnapshot.ps1','Restart-ExplorerShell.ps1',
    'lib/ExplorerShellRecovery.ps1','Test-ExplorerShellRecovery.ps1',
    'lib/AntigravityProcessIdentity.ps1','Open-DesktopShortcut.ps1','lib/ProcessProxyReader.ps1',
    'Invoke-ManagedRecycle.ps1','Test-ManagedRecycle.ps1',
    'Get-ConsoleLaunchAudit.ps1','Test-ConsoleLaunchAudit.ps1','Watch-ConsoleWindows.ps1',
    'Get-WslState.ps1','Test-WslState.ps1','Watch-WslLaunch.ps1','Test-WslLaunch.ps1',
    'Get-LocalPerfSnapshot.ps1','Test-LocalPerfSnapshot.ps1',
    'Get-PowerAndCrashSnapshot.ps1','Test-PowerAndCrashSnapshot.ps1',
    'Protect-SensitiveLog.ps1','Test-ProtectSensitiveLog.ps1',
    'Request-KryptexBenchmarkReset.py','Test-RequestKryptexBenchmarkReset.py',
    'Invoke-RemoteStep.ps1','Invoke-RemotePython.ps1','Invoke-UuTerminalCommand.ps1',
    'codex_diagnostics.py','Test-CodexDiagnostics.py',
    'Invoke-RemoteMagpiePortable.ps1','MagpiePortablePayload.ps1','Test-RemoteMagpiePortable.ps1',
    'Get-TailscaleMeshDiagnostic.ps1','Get-WeChatDevToolsUpdateDiagnostic.ps1','Test-LoopbackProxy.ps1',
    'RemoteOperations.psm1','Get-SafeTreeDeleteCapability.ps1','Test-StudyLink.ps1',
    'Get-GitHubReleaseAsset.ps1','Read-StudyUuMarker.ps1',
    'Get-DisplayTopologySnapshot.ps1','Test-DisplayTopologySnapshot.ps1',
    'Test-HostDiagnostics.ps1'
)
function Get-Sha256Hex([string]$Path) {
    [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([IO.File]::ReadAllBytes($Path)))
}
$python =(Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$node = (Get-Command node.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$existingPyPaths = @(
    foreach ($file in $files) {
        if ([IO.Path]::GetExtension($file) -eq '.py') {
            $candidatePath = Join-Path $PSScriptRoot $file
            if ([IO.File]::Exists($candidatePath)) { $candidatePath }
        }
    }
)
$pySyntaxOk = @{}
if ($existingPyPaths.Count -gt 0) {
    $pyBatchJson = & $python -B -c "import ast, json, pathlib, sys`nout = {}`nfor p in sys.argv[1:]:`n    try:`n        ast.parse(pathlib.Path(p).read_text(encoding='utf-8'))`n        out[p] = True`n    except Exception:`n        out[p] = False`nprint(json.dumps(out))" @existingPyPaths 2>$null
    if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($pyBatchJson)) {
        $pySyntaxOk = $pyBatchJson | ConvertFrom-Json -AsHashtable
    }
}
$syntax = foreach ($file in $files) {
    $path = Join-Path $PSScriptRoot $file
    $tokens = $null; $parseErrors = $null
    if (-not [IO.File]::Exists($path)) {
        [pscustomobject]@{file=$file;status='missing';errors=@();sha256=$null}; continue
    }
    if ([IO.Path]::GetExtension($file) -eq '.py') {
        $ok = $pySyntaxOk.ContainsKey($path) -and [bool]$pySyntaxOk[$path]
        $parseErrors = if ($ok) { @() } else { @([pscustomobject]@{ErrorId='PythonSyntax';Extent=@{StartLineNumber=0}}) }
    }
    elseif ([IO.Path]::GetExtension($file) -eq '.mjs') {
        $null = & $node --check $path 2>$null
        $parseErrors = if ($LASTEXITCODE -eq 0) { @() } else { @([pscustomobject]@{ErrorId='NodeSyntax';Extent=@{StartLineNumber=0}}) }
    }
    else { [void][Management.Automation.Language.Parser]::ParseFile($path,[ref]$tokens,[ref]$parseErrors) }
    [pscustomobject]@{
        file=$file
        status=$(if ($parseErrors.Count -eq 0) { 'passed' } else { 'failed' })
        errors=@($parseErrors | ForEach-Object { @{id=$_.ErrorId;line=$_.Extent.StartLineNumber} })
        sha256=(Get-Sha256Hex $path)
    }
}
$suiteDefinitions = @(
    @{name='projection';file='Test-BoundedProjection.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'projection'))},
    @{name='session-document';file='Test-SessionDocument.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'session-document'))},
    @{name='github-target';file='Test-GitHubPublicationTarget.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'github-target'))},
    @{name='screenshot-geometry';file='Test-ScreenshotGeometry.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'screenshot-geometry'))},
    @{name='powershell';file='Test-CheckedPowerShell.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'powershell'))},
    @{name='nvidia';file='Test-NvidiaDownloadStatus.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'nvidia'))},
    @{name='vcpkg';file='Test-VcpkgHealth.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'vcpkg'))},
    @{name='explorer';file='Test-ExplorerShellRecovery.ps1';args=@('-EvidenceDirectory',(Join-Path $runRoot 'explorer'))},
    @{name='browser';file='Test-BrowserPrivacyProbe.py';args=@()},
    @{name='recycle';file='Test-ManagedRecycle.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'recycle'))},
    @{name='console';file='Test-ConsoleLaunchAudit.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'console'))},
    @{name='wsl-state';file='Test-WslState.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'wsl-state'))},
    @{name='wsl-launch';file='Test-WslLaunch.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'wsl-launch'))},
    @{name='local-perf';file='Test-LocalPerfSnapshot.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'local-perf'))},
    @{name='power-crash';file='Test-PowerAndCrashSnapshot.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'power-crash'))},
    @{name='display-topology';file='Test-DisplayTopologySnapshot.ps1';args=@('-EvidenceRoot',(Join-Path $runRoot 'display-topology'))},
    @{name='sensitive-log';file='Test-ProtectSensitiveLog.ps1';args=@()},
    @{name='benchmark-reset';file='Test-RequestKryptexBenchmarkReset.py';args=@()},
    @{name='codex-diagnostics';file='Test-CodexDiagnostics.py';args=@()}
)
if ($SkipLiveSnapshot) {
    foreach ($s in @($suiteDefinitions | Where-Object name -eq 'explorer')) { $s.args += '-SkipLiveSnapshot' }
    foreach ($s in @($suiteDefinitions | Where-Object name -eq 'recycle')) { $s.args += '-SkipLiveRecycle' }
}
if ($OnlySuites.Count -gt 0) {
    $requestedSuites = @($OnlySuites | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    if ($requestedSuites.Count -eq 0) {
        throw 'Empty or whitespace-only suite filter passed to -OnlySuites.'
    }
    $knownNames = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($def in $suiteDefinitions) { [void]$knownNames.Add([string]$def.name) }
    $unknownSuites = @($requestedSuites | Where-Object { -not $knownNames.Contains($_) })
    if ($unknownSuites.Count -gt 0) {
        throw ('Unknown diagnostic suite(s) in -OnlySuites: ' + ($unknownSuites -join ', '))
    }
    $selectedSet = [Collections.Generic.HashSet[string]]::new([string[]]$requestedSuites, [StringComparer]::OrdinalIgnoreCase)
    $suiteDefinitions = @($suiteDefinitions | Where-Object { $selectedSet.Contains([string]$_.name) })
}
$suites = [Collections.Generic.List[object]]::new()
function Start-DiagnosticSuiteProcess {
    param([Parameter(Mandatory)][int]$Index, [Parameter(Mandatory)][hashtable]$Suite)
    $isPython = [IO.Path]::GetExtension($Suite.file) -eq '.py'
    $runtime = if ($isPython) { $python } else { Join-Path $PSHOME 'pwsh.exe' }
    $psi = [Diagnostics.ProcessStartInfo]::new($runtime)
    $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = $utf8; $psi.StandardErrorEncoding = $utf8
    $entryArguments = if ($isPython) { @('-B',(Join-Path $PSScriptRoot $Suite.file)) } else { @('-NoProfile','-NonInteractive','-File',(Join-Path $PSScriptRoot $Suite.file)) }
    if ($isPython) { $psi.Environment['BROWSER_PROBE_TEST_ROOT'] = Join-Path $runRoot 'browser' }
    foreach ($argument in ($entryArguments + $Suite.args)) {
        $psi.ArgumentList.Add([string]$argument)
    }
    $child = [Diagnostics.Process]::Start($psi)
    return [pscustomobject]@{
        Kind = 'process'
        Index = $Index
        Suite = $Suite
        Process = $child
        StdoutTask = $child.StandardOutput.ReadToEndAsync()
        StderrTask = $child.StandardError.ReadToEndAsync()
    }
}
function Start-DiagnosticSuiteRunspace {
    param(
        [Parameter(Mandatory)][int]$Index,
        [Parameter(Mandatory)][hashtable]$Suite,
        [Parameter(Mandatory)][System.Management.Automation.Runspaces.RunspacePool]$Pool
    )
    $scriptPath = Join-Path $PSScriptRoot $Suite.file
    $ps = [powershell]::Create()
    $ps.RunspacePool = $Pool
    $null = $ps.AddScript({
        param([string]$TargetScript, [string[]]$ScriptArgs)
        $ErrorActionPreference = 'Stop'
        $global:LASTEXITCODE = 0
        $splat = @{}
        $i = 0
        while ($i -lt $ScriptArgs.Count) {
            $key = $ScriptArgs[$i].TrimStart('-')
            if ($i + 1 -lt $ScriptArgs.Count -and -not $ScriptArgs[$i + 1].StartsWith('-')) {
                $splat[$key] = $ScriptArgs[$i + 1]
                $i += 2
            } else {
                $splat[$key] = $true
                $i += 1
            }
        }
        $lines = @(& $TargetScript @splat)
        $code = if ($null -ne $global:LASTEXITCODE) { [int]$global:LASTEXITCODE } else { 0 }
        $global:LASTEXITCODE = 0
        [pscustomobject]@{
            ExitCode = $code
            Output = ($lines -join "`n")
        }
    }).AddArgument($scriptPath).AddArgument([string[]]@($Suite.args))
    return [pscustomobject]@{
        Kind = 'runspace'
        Index = $Index
        Suite = $Suite
        PowerShell = $ps
        AsyncResult = $ps.BeginInvoke()
    }
}
function Complete-DiagnosticSuiteResult {
    param(
        [Parameter(Mandatory)][hashtable]$Suite,
        [AllowEmptyString()][string]$Output,
        [AllowEmptyString()][string]$Stderr,
        [int]$ExitCode
    )
    $stdoutText = if ($null -ne $Output) { $Output } else { '' }
    $stderrText = if ($null -ne $Stderr) { $Stderr } else { '' }
    $reportPath = Join-Path $runRoot ($Suite.name + '-result.json')
    $parsed = $null; $jsonValid = $false
    try {
        if ([Text.Encoding]::UTF8.GetByteCount($stdoutText) -gt 65536) { throw 'suite-output-too-large' }
        $parsed = $stdoutText | ConvertFrom-Json -AsHashtable -ErrorAction Stop
        $jsonValid = ($parsed -is [Collections.IDictionary])
    } catch { $jsonValid = $false }
    if ($jsonValid) { [IO.File]::WriteAllText($reportPath,($parsed | ConvertTo-Json -Depth 20),$utf8) }
    $contractPassed = $false
    $passedChecks = 0; $skippedChecks = 0
    if ($jsonValid) {
        switch ($Suite.name) {
            'projection' {
                $passedChecks = @($parsed.checks | Where-Object status -EQ 'pass').Count
                $contractPassed = $parsed.status -eq 'pass' -and $parsed.sourcesUnchanged -eq $true -and
                    $passedChecks -gt 0 -and $passedChecks -eq @($parsed.checks).Count
            }
            'powershell' {
                $passedChecks = @($parsed.results | Where-Object status -EQ 'passed').Count
                $contractPassed = $parsed.status -eq 'passed' -and $parsed.failures -eq 0 -and
                    $passedChecks -gt 0 -and $passedChecks -eq $parsed.cases
            }
            { $_ -in 'sensitive-log', 'benchmark-reset', 'session-document', 'github-target', 'screenshot-geometry', 'wsl-state', 'wsl-launch', 'local-perf', 'power-crash', 'display-topology' } {
                $passedChecks = @($parsed.results | Where-Object passed -EQ $true).Count
                $contractPassed = $parsed.status -eq 'passed' -and $passedChecks -gt 0 -and
                    $passedChecks -eq @($parsed.results).Count -and $passedChecks -eq $parsed.cases
            }
            { $_ -in 'nvidia', 'console', 'vcpkg' } {
                $passedChecks = @($parsed.cases | Where-Object passed -EQ $true).Count
                $contractPassed = $parsed.passed -eq $true -and $passedChecks -gt 0 -and $passedChecks -eq @($parsed.cases).Count
            }
            'codex-diagnostics' {
                $passedChecks = if ($parsed.status -eq 'passed') { $parsed.cases } else { 0 }
                $contractPassed = $parsed.status -eq 'passed' -and $parsed.cases -gt 0 -and
                    $parsed.failures -eq 0 -and $parsed.errors -eq 0 -and $parsed.live_model_touched -eq $false
            }
            'browser' {
                $passedChecks = if ($parsed.status -eq 'passed') { $parsed.cases } else { 0 }
                $contractPassed = $parsed.status -eq 'passed' -and $parsed.cases -gt 0 -and
                    $parsed.failures -eq 0 -and $parsed.errors -eq 0 -and $parsed.browserTouched -eq $false
            }
            'recycle' {
                $passedChecks = @($parsed.results | Where-Object status -EQ 'passed').Count
                $skippedChecks = @($parsed.results | Where-Object status -EQ 'skipped').Count
                $live = @($parsed.results | Where-Object name -Like 'live recycle*')
                $expectedStatus = if ($SkipLiveSnapshot) { 'passed-with-skips' } else { 'passed' }
                $livePassed = $live.Count -eq 1 -and $(
                    if ($SkipLiveSnapshot) { $live[0].status -eq 'skipped' -and $live[0].reason -eq 'SkipLiveRecycle' -and $skippedChecks -eq 1 }
                    else { $live[0].status -eq 'passed' -and $skippedChecks -eq 0 }
                )
                $contractPassed = $parsed.status -eq $expectedStatus -and $parsed.failures -eq 0 -and $livePassed -and
                    $passedChecks -gt 0 -and $passedChecks + $skippedChecks -eq $parsed.cases
            }
            'explorer' {
                $passedChecks = @($parsed.Results | Where-Object Status -EQ 'passed').Count
                $skippedChecks = @($parsed.Results | Where-Object Status -EQ 'skipped').Count
                $liveSnapshot = @($parsed.Results | Where-Object Case -EQ 'RealReadOnlySnapshot')
                $isolated = @($parsed.Results | Where-Object Case -NE 'RealReadOnlySnapshot')
                $expectedStatus = if ($SkipLiveSnapshot) { 'passed-with-skips' } else { 'passed' }
                $snapshotPassed = $liveSnapshot.Count -eq 1 -and $(
                    if ($SkipLiveSnapshot) { $liveSnapshot[0].Status -eq 'skipped' -and $liveSnapshot[0].Reason -eq 'SkipLiveSnapshot' -and $skippedChecks -eq 1 }
                    else { $liveSnapshot[0].Status -eq 'passed' -and $skippedChecks -eq 0 }
                )
                $contractPassed = $parsed.Status -eq $expectedStatus -and $parsed.RealExplorerStopped -eq $false -and
                    $snapshotPassed -and $isolated.Count -eq 11 -and @($isolated | Where-Object Status -NE 'passed').Count -eq 0 -and
                    $parsed.PassedChecks -eq $passedChecks -and $parsed.SkippedChecks -eq $skippedChecks -and @($parsed.Children).Count -gt 0 -and
                    @($parsed.Children | Where-Object { $_.ProcessState -ne 'exited' -or $_.ExitCode -ne 0 }).Count -eq 0
            }
        }
    }
    $passed = $ExitCode -eq 0 -and $jsonValid -and $contractPassed -and [string]::IsNullOrWhiteSpace($stderrText)
    return [pscustomobject]@{
        name=$Suite.name;status=$(if (-not $passed) { 'failed' } elseif ($skippedChecks -gt 0) { 'passed-with-skips' } else { 'passed' });exitCode=$ExitCode
        passedChecks=$passedChecks;skippedChecks=$skippedChecks
        validJson=$jsonValid;contractPassed=$contractPassed;stderrBytes=[Text.Encoding]::UTF8.GetByteCount($stderrText)
        evidence=$(if ($jsonValid) { $reportPath } else { $null })
    }
}
function Complete-DiagnosticSuiteProcess {
    param([Parameter(Mandatory)]$Running)
    $Running.Process.WaitForExit()
    $output = $Running.StdoutTask.GetAwaiter().GetResult()
    $stderr = $Running.StderrTask.GetAwaiter().GetResult()
    $exitCode = $Running.Process.ExitCode
    $Running.Process.Dispose()
    Complete-DiagnosticSuiteResult -Suite $Running.Suite -Output $output -Stderr $stderr -ExitCode $exitCode
}
function Complete-DiagnosticSuiteRunspace {
    param([Parameter(Mandatory)]$Running)
    $ps = $Running.PowerShell
    $output = ''
    $stderr = ''
    $exitCode = 1
    try {
        $items = @($ps.EndInvoke($Running.AsyncResult))
        $errMessages = [Collections.Generic.List[string]]::new()
        foreach ($errRecord in $ps.Streams.Error) {
            $errMessages.Add($errRecord.ToString())
        }
        $stderr = $errMessages -join "`n"
        if ($ps.Streams.Error.Count -eq 0 -and -not $ps.HadErrors -and $items.Count -gt 0) {
            $last = $items[$items.Count - 1]
            $exitCode = [int]$last.ExitCode
            $output = [string]$last.Output
        } elseif ([string]::IsNullOrWhiteSpace($stderr)) {
            $stderr = 'runspace-suite-failed'
        }
    } catch {
        $stderr = $_.Exception.Message
        $exitCode = 1
    } finally {
        $ps.Dispose()
    }
    Complete-DiagnosticSuiteResult -Suite $Running.Suite -Output $output -Stderr $stderr -ExitCode $exitCode
}
if (@($syntax | Where-Object status -NE 'passed').Count -eq 0) {
    $orderedResults = [object[]]::new($suiteDefinitions.Count)
    # In live-desktop mode keep host-touching suites serial; under -SkipLiveSnapshot every suite is isolated.
    $serialNames = if ($SkipLiveSnapshot) { @() } else { @('explorer', 'recycle', 'console') }
    # Only pure read-only/strongly-isolated lightweight PowerShell suites without env/COM/Console stream/mutex mutation use RunspacePool.
    $pooledNames = @('projection', 'session-document', 'screenshot-geometry', 'sensitive-log')
    $priorityOrder = @(
        'powershell',
        'recycle',
        'explorer',
        'local-perf',
        'wsl-launch',
        'wsl-state',
        'console',
        'browser',
        'display-topology',
        'power-crash',
        'vcpkg',
        'github-target',
        'nvidia',
        'codex-diagnostics',
        'benchmark-reset'
    )
    $parallelIndices = [Collections.Generic.Queue[int]]::new()
    $pooledIndices = [Collections.Generic.Queue[int]]::new()
    $serialIndices = [Collections.Generic.List[int]]::new()
    $queued = [Collections.Generic.HashSet[int]]::new()
    foreach ($poolName in $pooledNames) {
        if ($poolName -in $serialNames) { continue }
        for ($idx = 0; $idx -lt $suiteDefinitions.Count; $idx++) {
            if ($suiteDefinitions[$idx].name -eq $poolName -and $queued.Add($idx)) {
                $pooledIndices.Enqueue($idx)
            }
        }
    }
    foreach ($heavyName in $priorityOrder) {
        if ($heavyName -in $serialNames) { continue }
        for ($idx = 0; $idx -lt $suiteDefinitions.Count; $idx++) {
            if ($suiteDefinitions[$idx].name -eq $heavyName -and $queued.Add($idx)) {
                $parallelIndices.Enqueue($idx)
            }
        }
    }
    for ($idx = 0; $idx -lt $suiteDefinitions.Count; $idx++) {
        if ($suiteDefinitions[$idx].name -in $serialNames) {
            $serialIndices.Add($idx)
        } elseif ($queued.Add($idx)) {
            $parallelIndices.Enqueue($idx)
        }
    }
    $runnerParallelJobs = 1
    if (-not [string]::IsNullOrWhiteSpace($env:CODEX_TEST_RUNNER_PARALLEL_JOBS)) {
        [void][int]::TryParse($env:CODEX_TEST_RUNNER_PARALLEL_JOBS, [ref]$runnerParallelJobs)
    }
    $maxParallel = if ($runnerParallelJobs -gt 1 -and ([Environment]::ProcessorCount -le 4 -or $runnerParallelJobs -ge [Environment]::ProcessorCount)) {
        2
    } else {
        [Math]::Max(1, [Math]::Min(5, [Environment]::ProcessorCount))
    }
    $runspacePool = $null
    if ($pooledIndices.Count -gt 0) {
        $runspacePool = [runspacefactory]::CreateRunspacePool(1, 1)
        $runspacePool.Open()
    }
    $activeRuns = [Collections.Generic.List[object]]::new()
    $activePoolRun = $null
    try {
        while ($parallelIndices.Count -gt 0 -or $pooledIndices.Count -gt 0 -or $activeRuns.Count -gt 0 -or $null -ne $activePoolRun) {
            if ($activeRuns.Count -eq 0 -and $parallelIndices.Count -gt 0 -and ($activeRuns.Count + $(if ($null -ne $activePoolRun) { 1 } else { 0 })) -lt $maxParallel) {
                $nextIdx = $parallelIndices.Dequeue()
                $activeRuns.Add((Start-DiagnosticSuiteProcess -Index $nextIdx -Suite $suiteDefinitions[$nextIdx]))
            }
            if ($null -eq $activePoolRun -and $pooledIndices.Count -gt 0 -and ($activeRuns.Count + 1) -le $maxParallel) {
                $nextPoolIdx = $pooledIndices.Dequeue()
                $activePoolRun = Start-DiagnosticSuiteRunspace -Index $nextPoolIdx -Suite $suiteDefinitions[$nextPoolIdx] -Pool $runspacePool
            }
            while ($parallelIndices.Count -gt 0 -and ($activeRuns.Count + $(if ($null -ne $activePoolRun) { 1 } else { 0 })) -lt $maxParallel) {
                $nextIdx = $parallelIndices.Dequeue()
                $activeRuns.Add((Start-DiagnosticSuiteProcess -Index $nextIdx -Suite $suiteDefinitions[$nextIdx]))
            }
            $completedAny = $false
            if ($null -ne $activePoolRun -and $activePoolRun.AsyncResult.IsCompleted) {
                $donePool = $activePoolRun
                $activePoolRun = $null
                $orderedResults[$donePool.Index] = Complete-DiagnosticSuiteRunspace -Running $donePool
                $completedAny = $true
            }
            for ($activeIdx = $activeRuns.Count - 1; $activeIdx -ge 0; $activeIdx--) {
                if ($activeRuns[$activeIdx].Process.HasExited) {
                    $doneRun = $activeRuns[$activeIdx]
                    $activeRuns.RemoveAt($activeIdx)
                    $orderedResults[$doneRun.Index] = Complete-DiagnosticSuiteProcess -Running $doneRun
                    $completedAny = $true
                }
            }
            if (-not $completedAny) {
                if ($activeRuns.Count -gt 0) {
                    [void]$activeRuns[0].Process.WaitForExit(15)
                } elseif ($null -ne $activePoolRun) {
                    [void]$activePoolRun.AsyncResult.AsyncWaitHandle.WaitOne(15)
                }
            }
        }
    } finally {
        if ($null -ne $activePoolRun) {
            try { $activePoolRun.PowerShell.Stop(); $activePoolRun.PowerShell.Dispose() } catch {}
        }
        foreach ($run in $activeRuns) {
            try { if (-not $run.Process.HasExited) { $run.Process.Kill($true) } } catch {}
            try { $run.Process.Dispose() } catch {}
        }
        if ($null -ne $runspacePool) {
            $runspacePool.Close()
            $runspacePool.Dispose()
        }
        [Console]::OutputEncoding = $utf8
    }
    foreach ($serialIdx in $serialIndices) {
        $serialRun = Start-DiagnosticSuiteProcess -Index $serialIdx -Suite $suiteDefinitions[$serialIdx]
        $orderedResults[$serialIdx] = Complete-DiagnosticSuiteProcess -Running $serialRun
    }
    foreach ($res in $orderedResults) {
        $suites.Add($res)
    }
}
$sourceStability = foreach ($item in $syntax) {
    $path = Join-Path $PSScriptRoot $item.file
    [pscustomobject]@{file=$item.file;unchanged=([IO.File]::Exists($path) -and $item.sha256 -eq (Get-Sha256Hex $path))}
}
$passed = @($syntax | Where-Object status -NE 'passed').Count -eq 0 -and
    @($sourceStability | Where-Object unchanged -NE $true).Count -eq 0 -and
    $suites.Count -eq $suiteDefinitions.Count -and @($suites | Where-Object { $_.status -notin @('passed','passed-with-skips') }).Count -eq 0
$totalPassed = [int]($suites | Measure-Object passedChecks -Sum).Sum
$totalSkipped = [int]($suites | Measure-Object skippedChecks -Sum).Sum
$report = [pscustomobject]@{
    status=$(if (-not $passed) { 'failed' } elseif ($totalSkipped -gt 0) { 'passed-with-skips' } else { 'passed' })
    passedChecks=$totalPassed;skippedChecks=$totalSkipped
    observedAtUtc=[DateTime]::UtcNow.ToString('o');runtime=$PSVersionTable.PSVersion.ToString()
    syntax=@($syntax);suites=@($suites);sourceStability=@($sourceStability);evidenceDirectory=$runRoot
}
$report | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $runRoot 'result.json') -Encoding utf8
[pscustomobject]@{status=$report.status;syntaxChecks=$syntax.Count;passedChecks=$totalPassed;skippedChecks=$totalSkipped;suites=@($suites);evidenceDirectory=$runRoot} | ConvertTo-Json -Depth 6 -Compress
if (-not $passed) { exit 1 }
