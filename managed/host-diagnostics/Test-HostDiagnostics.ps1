#Requires -Version 7.5
<#
.SYNOPSIS
Validate host diagnostic tools. Explorer recovery uses isolated owned test processes.
#>
[CmdletBinding()]
param(
    [string]$EvidenceRoot = 'D:/agents/run-evidence/host-diagnostics-checks',
    [switch]$SkipLiveSnapshot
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
$python =(Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$node = (Get-Command node.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$existingPyPaths = @(
    foreach ($file in $files) {
        if ([IO.Path]::GetExtension($file) -eq '.py') {
            $candidatePath = Join-Path $PSScriptRoot $file
            if (Test-Path -LiteralPath $candidatePath -PathType Leaf) { $candidatePath }
        }
    }
)
$pySyntaxOk = @{}
if ($existingPyPaths.Count -gt 0) {
    $pyCheckScript = 'import ast, json, pathlib, sys; out = {}; ' +
        '[out.__setitem__(p, (ast.parse(pathlib.Path(p).read_text(encoding="utf-8")) or True)) for p in sys.argv[1:] if False]; '
    $pyBatchJson = & $python -B -c "import ast, json, pathlib, sys`nout = {}`nfor p in sys.argv[1:]:`n    try:`n        ast.parse(pathlib.Path(p).read_text(encoding='utf-8'))`n        out[p] = True`n    except Exception:`n        out[p] = False`nprint(json.dumps(out))" @existingPyPaths 2>$null
    if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($pyBatchJson)) {
        $pySyntaxOk = $pyBatchJson | ConvertFrom-Json -AsHashtable
    }
}
$syntax = foreach ($file in $files) {
    $path = Join-Path $PSScriptRoot $file
    $tokens = $null; $parseErrors = $null
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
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
        sha256=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash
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
    ($suiteDefinitions | Where-Object name -eq 'explorer').args += '-SkipLiveSnapshot'
    ($suiteDefinitions | Where-Object name -eq 'recycle').args += '-SkipLiveRecycle'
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
        Index = $Index
        Suite = $Suite
        Process = $child
        StdoutTask = $child.StandardOutput.ReadToEndAsync()
        StderrTask = $child.StandardError.ReadToEndAsync()
    }
}
function Complete-DiagnosticSuiteProcess {
    param([Parameter(Mandatory)]$Running)
    $suite = $Running.Suite
    $Running.Process.WaitForExit()
    $output = $Running.StdoutTask.GetAwaiter().GetResult()
    $stderr = $Running.StderrTask.GetAwaiter().GetResult()
    $exitCode = $Running.Process.ExitCode
    $Running.Process.Dispose()
    $reportPath = Join-Path $runRoot ($suite.name + '-result.json')
    $parsed = $null; $jsonValid = $false
    try {
        if ([Text.Encoding]::UTF8.GetByteCount($output) -gt 65536) { throw 'suite-output-too-large' }
        $parsed = $output | ConvertFrom-Json -AsHashtable -ErrorAction Stop
        $jsonValid = ($parsed -is [Collections.IDictionary])
    } catch { $jsonValid = $false }
    if ($jsonValid) { [IO.File]::WriteAllText($reportPath,($parsed | ConvertTo-Json -Depth 20),$utf8) }
    $contractPassed = $false
    $passedChecks = 0; $skippedChecks = 0
    if ($jsonValid) {
        switch ($suite.name) {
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
    $passed = $exitCode -eq 0 -and $jsonValid -and $contractPassed -and [string]::IsNullOrWhiteSpace($stderr)
    return [pscustomobject]@{
        name=$suite.name;status=$(if (-not $passed) { 'failed' } elseif ($skippedChecks -gt 0) { 'passed-with-skips' } else { 'passed' });exitCode=$exitCode
        passedChecks=$passedChecks;skippedChecks=$skippedChecks
        validJson=$jsonValid;contractPassed=$contractPassed;stderrBytes=[Text.Encoding]::UTF8.GetByteCount($stderr)
        evidence=$(if ($jsonValid) { $reportPath } else { $null })
    }
}
if (@($syntax | Where-Object status -NE 'passed').Count -eq 0) {
    $orderedResults = [object[]]::new($suiteDefinitions.Count)
    # In live-desktop mode keep host-touching suites serial; under -SkipLiveSnapshot every suite is isolated.
    $serialNames = if ($SkipLiveSnapshot) { @() } else { @('explorer', 'recycle', 'console') }
    $priorityOrder = @('powershell', 'recycle', 'explorer')
    $parallelIndices = [Collections.Generic.Queue[int]]::new()
    $serialIndices = [Collections.Generic.List[int]]::new()
    $queued = [Collections.Generic.HashSet[int]]::new()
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
    $maxParallel = [Math]::Max(1, [Math]::Min(4, [Environment]::ProcessorCount))
    $activeRuns = [Collections.Generic.List[object]]::new()
    while ($parallelIndices.Count -gt 0 -or $activeRuns.Count -gt 0) {
        while ($parallelIndices.Count -gt 0 -and $activeRuns.Count -lt $maxParallel) {
            $nextIdx = $parallelIndices.Dequeue()
            $activeRuns.Add((Start-DiagnosticSuiteProcess -Index $nextIdx -Suite $suiteDefinitions[$nextIdx]))
        }
        $completedAny = $false
        for ($activeIdx = $activeRuns.Count - 1; $activeIdx -ge 0; $activeIdx--) {
            if ($activeRuns[$activeIdx].Process.HasExited) {
                $doneRun = $activeRuns[$activeIdx]
                $activeRuns.RemoveAt($activeIdx)
                $orderedResults[$doneRun.Index] = Complete-DiagnosticSuiteProcess -Running $doneRun
                $completedAny = $true
            }
        }
        if (-not $completedAny -and $activeRuns.Count -gt 0) {
            [void]$activeRuns[0].Process.WaitForExit(25)
        }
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
    [pscustomobject]@{file=$item.file;unchanged=((Test-Path -LiteralPath $path -PathType Leaf) -and $item.sha256 -eq (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash)}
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
