#Requires -Version 7.5
[CmdletBinding()]
param(
    [string]$EvidenceRoot = 'D:/agents/run-evidence/host-diagnostics-fixtures',
    [ValidateSet('All', 'Core', 'Extended')][string]$Slice = 'All'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$projectRoot = Split-Path -Parent $PSScriptRoot
$entry = Join-Path $projectRoot 'managed/host-diagnostics/Test-HostDiagnostics.ps1'
$normalizedEvidencePrefix = [IO.Path]::GetFullPath($EvidenceRoot).TrimEnd('\') + '\'
if (-not $normalizedEvidencePrefix.StartsWith('D:\agents\run-evidence\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'EvidenceRoot must resolve under D:\agents\run-evidence\ (required by managed host diagnostics allowlists).'
}

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function Get-Sha256Hex([string]$Path) {
    [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([IO.File]::ReadAllBytes($Path)))
}

function Start-PublicScript([string]$Path, [string[]]$Arguments) {
    $psi = [Diagnostics.ProcessStartInfo]::new((Join-Path $PSHOME 'pwsh.exe'))
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = $utf8
    $psi.StandardErrorEncoding = $utf8
    foreach ($argument in (@('-NoProfile','-NonInteractive','-File',$Path) + $Arguments)) {
        $psi.ArgumentList.Add($argument)
    }
    $child = [Diagnostics.Process]::Start($psi)
    [pscustomobject]@{
        process = $child
        stdout = $child.StandardOutput.ReadToEndAsync()
        stderr = $child.StandardError.ReadToEndAsync()
        completed = $false
    }
}

function Complete-PublicScript($Handle) {
    $child = $Handle.process
    try {
        if (-not $child.WaitForExit(600000)) {
            $child.Kill($true)
            [void]$child.WaitForExit(5000)
            throw 'Host diagnostics public entry exceeded its test timeout.'
        }
        [pscustomobject]@{
            exitCode = $child.ExitCode
            stdout = $Handle.stdout.GetAwaiter().GetResult()
            stderr = $Handle.stderr.GetAwaiter().GetResult()
        }
    }
    finally {
        $Handle.completed = $true
        $child.Dispose()
    }
}

function Invoke-PublicScript([string]$Path, [string[]]$Arguments) {
    Complete-PublicScript (Start-PublicScript $Path $Arguments)
}

function Get-Excerpt([string]$Text, [int]$MaxChars = 4000) {
    if ($Text.Length -le $MaxChars) { return $Text }
    $Text.Substring(0,$MaxChars) + '...[' + ($Text.Length - $MaxChars) + ' more chars]'
}

# CI discards the evidence directory, so the message carries the stdout suite report and each failed suite's evidence.
function Format-DiagnosticsFailure($Result) {
    $lines = [Collections.Generic.List[string]]::new()
    $lines.Add('Managed host diagnostics failed: exit=' + $Result.exitCode)
    $lines.Add('report: ' + (Get-Excerpt $Result.stdout))
    try {
        $report = $Result.stdout | ConvertFrom-Json -ErrorAction Stop
        foreach ($suite in @($report.suites | Where-Object status -eq 'failed')) {
            if ($suite.evidence) {
                $evObj = Get-Content -LiteralPath $suite.evidence -Raw | ConvertFrom-Json -ErrorAction Stop
                if ($null -ne $evObj.PSObject.Properties['results']) {
                    $failedItems = @($evObj.results | Where-Object {
                        ($null -ne $_.PSObject.Properties['status'] -and $_.status -eq 'failed') -or
                        ($null -ne $_.PSObject.Properties['passed'] -and -not [bool]$_.passed)
                    })
                    if ($failedItems.Count -gt 0) {
                        $lines.Add('failed cases in ' + $suite.name + ': ' + (Get-Excerpt ($failedItems | ConvertTo-Json -Depth 10 -Compress)))
                    }
                }
                $detail = $evObj | ConvertTo-Json -Depth 20 -Compress
            } else {
                $detail = 'no JSON evidence'
            }
            $lines.Add('failed suite ' + $suite.name + ': ' + (Get-Excerpt $detail))
        }
    }
    catch { $lines.Add('suite evidence unavailable: ' + $_.Exception.Message) }
    if (-not [string]::IsNullOrWhiteSpace($Result.stderr)) { $lines.Add('stderr: ' + (Get-Excerpt $Result.stderr)) }
    $lines -join "`n"
}

Assert-True (Test-Path -LiteralPath $entry -PathType Leaf) 'The managed host diagnostics entry must exist.'
$deployEntry = Join-Path $projectRoot 'scripts/Deploy-HostDiagnostics.ps1'
Assert-True (Test-Path -LiteralPath $deployEntry -PathType Leaf) 'The host diagnostics deployment entry must exist.'
$sourceRoot = Split-Path -Parent $entry

# Keep Core + Extended an exact, disjoint partition of every suite in managed/host-diagnostics/Test-HostDiagnostics.ps1.
$coreSuiteNames = @(
    'powershell', 'local-perf', 'console', 'wsl-launch', 'wsl-state',
    'display-topology', 'power-crash', 'projection'
)
$extendedSuiteNames = @(
    'recycle', 'explorer', 'session-document', 'github-target',
    'sensitive-log', 'codex-diagnostics'
)
$managedTokens = $null; $managedParseErrors = $null
$managedAst = [Management.Automation.Language.Parser]::ParseFile($entry, [ref]$managedTokens, [ref]$managedParseErrors)
Assert-True ($managedParseErrors.Count -eq 0) 'Managed host diagnostics entry must parse cleanly.'
$suiteAssign = $managedAst.Find({
    param($node)
    $node -is [Management.Automation.Language.AssignmentStatementAst] -and
        $node.Left -is [Management.Automation.Language.VariableExpressionAst] -and
        $node.Left.VariablePath.UserPath -eq 'suiteDefinitions'
}, $true)
Assert-True ($null -ne $suiteAssign) 'Managed host diagnostics must define $suiteDefinitions.'
$declaredSuiteNames = @(
    foreach ($ht in @($suiteAssign.Right.FindAll({ param($n) $n -is [Management.Automation.Language.HashtableAst] }, $true))) {
        foreach ($kvp in $ht.KeyValuePairs) {
            if ($kvp.Item1 -is [Management.Automation.Language.StringConstantExpressionAst] -and $kvp.Item1.Value -eq 'name') {
                $valAst = $kvp.Item2.Find({ param($n) $n -is [Management.Automation.Language.StringConstantExpressionAst] }, $true)
                if ($null -ne $valAst) { $valAst.Value }
            }
        }
    }
)
Assert-True ($declaredSuiteNames.Count -ge 14) 'Managed host diagnostics must declare at least 14 suites.'
$partitionOverlap = @($coreSuiteNames | Where-Object { $_ -in $extendedSuiteNames })
Assert-True ($partitionOverlap.Count -eq 0) ('Diagnostic slices Core and Extended must be disjoint: ' + ($partitionOverlap -join ', '))
$partitionUnion = @($coreSuiteNames + $extendedSuiteNames | Sort-Object -Unique)
$declaredSorted = @($declaredSuiteNames | Sort-Object -Unique)
Assert-True (($partitionUnion -join ',') -ceq ($declaredSorted -join ',')) (
    'Diagnostic slices Core + Extended drifted from managed/host-diagnostics/Test-HostDiagnostics.ps1: slices=[' +
    ($partitionUnion -join ',') + '] declared=[' + ($declaredSorted -join ',') + ']'
)

# Guard against silent drift between scripts/Deploy-HostDiagnostics.ps1 ($allowlist) and managed/host-diagnostics/Test-HostDiagnostics.ps1 ($files).
function Get-DeclaredStringArray([Management.Automation.Language.Ast]$Ast, [string]$VarName) {
    $assign = $Ast.Find({
        param($node)
        $node -is [Management.Automation.Language.AssignmentStatementAst] -and
            $node.Left -is [Management.Automation.Language.VariableExpressionAst] -and
            $node.Left.VariablePath.UserPath -eq $VarName
    }, $true)
    Assert-True ($null -ne $assign) "Expected variable `$$VarName assignment in AST."
    @($assign.Right.FindAll({ param($n) $n -is [Management.Automation.Language.StringConstantExpressionAst] }, $true) | ForEach-Object Value)
}
$deployTokens = $null; $deployParseErrors = $null
$deployAst = [Management.Automation.Language.Parser]::ParseFile($deployEntry, [ref]$deployTokens, [ref]$deployParseErrors)
Assert-True ($deployParseErrors.Count -eq 0) 'Host diagnostics deployment script must parse cleanly.'
$deployAllowlist = @(Get-DeclaredStringArray $deployAst 'allowlist')
$managedFilesList = @(Get-DeclaredStringArray $managedAst 'files')
Assert-True ($deployAllowlist.Count -eq (@($deployAllowlist | Sort-Object -Unique)).Count) 'Deploy-HostDiagnostics.ps1 $allowlist must not contain duplicates.'
Assert-True ($managedFilesList.Count -eq (@($managedFilesList | Sort-Object -Unique)).Count) 'Test-HostDiagnostics.ps1 $files must not contain duplicates.'
Assert-True (((@($deployAllowlist | Sort-Object)) -join ',') -ceq ((@($managedFilesList | Sort-Object)) -join ',')) (
    'Allowlist drift between Deploy-HostDiagnostics.ps1 and managed/host-diagnostics/Test-HostDiagnostics.ps1: deploy=[' +
    ((@($deployAllowlist | Sort-Object)) -join ',') + '] managed=[' + ((@($managedFilesList | Sort-Object)) -join ',') + ']'
)

$runDeploymentAndCore = ($Slice -ceq 'All' -or $Slice -ceq 'Core')
$runExtended = ($Slice -ceq 'All' -or $Slice -ceq 'Extended')
$diagnosticsArgs = @('-EvidenceRoot', $EvidenceRoot)
if ($Slice -ceq 'All') {
    $diagnosticsArgs += '-SkipLiveSnapshot'
} elseif ($Slice -ceq 'Core') {
    $diagnosticsArgs += @('-OnlySuites', ($coreSuiteNames -join ','))
} else {
    $diagnosticsArgs += @('-SkipLiveSnapshot', '-OnlySuites', ($extendedSuiteNames -join ','))
}

$bundleCount = $null
$deploymentReport = $null
$deploymentResultPath = $null
$diagnosticsHandle = Start-PublicScript $entry $diagnosticsArgs
$result = $null
try {
if ($runDeploymentAndCore) {
$deployRoot = Join-Path $EvidenceRoot ('deployment-fixture-' + [guid]::NewGuid().ToString('N'))
$targetRoot = Join-Path $deployRoot 'target'
$deployEvidence = Join-Path $deployRoot 'evidence'
[void][IO.Directory]::CreateDirectory($targetRoot)
$sentinel = Join-Path $targetRoot 'unrelated.keep'
$previousFile = Join-Path $targetRoot 'Read-BoundedProjection.ps1'
[IO.File]::WriteAllText($sentinel,'unrelated fixture must remain unchanged',$utf8)
[IO.File]::WriteAllText($previousFile,'# previous managed fixture',$utf8)
$sentinelHash = Get-Sha256Hex $sentinel
$previousHash = Get-Sha256Hex $previousFile
function Invoke-DeployInProcess([hashtable]$Parameters) {
    $global:LASTEXITCODE = 0
    $lines = @(& $deployEntry @Parameters)
    [pscustomobject]@{
        exitCode = [int]$LASTEXITCODE
        stdout = ($lines -join "`n")
        stderr = ''
    }
}

# Deployment fixture checks run in parallel with the managed diagnostics child (separate roots, read-only source).

$check = Invoke-DeployInProcess @{SourceRoot=$sourceRoot;TargetRoot=$targetRoot;EvidenceRoot=$deployEvidence}
$checkReport = $check.stdout | ConvertFrom-Json -ErrorAction Stop
Assert-True ($check.exitCode -eq 1 -and $checkReport.mode -eq 'Check' -and $checkReport.status -eq 'drift') 'Default Check must expose drift without applying it.'
$bundleCount = $checkReport.files.Count
Assert-True ($bundleCount -ge 30 -and $checkReport.changedFiles -eq $bundleCount) 'Check must compare every allowlisted file.'
foreach ($required in @('Read-BoundedProjection.ps1','codex_diagnostics.py','Test-CodexDiagnostics.py','Test-HostDiagnostics.ps1')) {
    Assert-True (@($checkReport.files | Where-Object relative -eq $required).Count -eq 1) "Missing or duplicate diagnostic closure member: $required"
}
Assert-True (-not (Test-Path -LiteralPath $deployEvidence)) 'Check must not create an evidence directory.'
Assert-True ((Get-Sha256Hex $previousFile) -eq $previousHash -and (Get-ChildItem -LiteralPath $targetRoot -Recurse -File).Count -eq 2) 'Check must leave the target tree unchanged.'

$apply = Invoke-PublicScript $deployEntry @('-Mode','Apply','-SourceRoot',$sourceRoot,'-TargetRoot',$targetRoot,'-EvidenceRoot',$deployEvidence)
$applyReport = $apply.stdout | ConvertFrom-Json -ErrorAction Stop
Assert-True ($apply.exitCode -eq 0 -and $applyReport.status -eq 'deployed' -and $applyReport.writtenFiles -eq $bundleCount) 'Apply must publish the complete allowlist.'
$replaced = @($applyReport.files | Where-Object relative -eq 'Read-BoundedProjection.ps1')[0]
Assert-True ((Get-Sha256Hex $replaced.backupPath) -eq $previousHash) 'Apply must retain the original file as a verified backup.'
Assert-True ((Get-Sha256Hex $sentinel) -eq $sentinelHash) 'Apply must not modify files outside the allowlist.'
Assert-True ((Get-ChildItem -LiteralPath $targetRoot -Recurse -File).Count -eq ($bundleCount + 1)) 'Apply must not publish undeclared files.'
Assert-True (Test-Path -LiteralPath (Join-Path $applyReport.evidenceDirectory 'manifest.json') -PathType Leaf) 'Apply must save its deployment evidence.'
$after = Invoke-DeployInProcess @{SourceRoot=$sourceRoot;TargetRoot=$targetRoot}
$afterReport = $after.stdout | ConvertFrom-Json -ErrorAction Stop
Assert-True ($after.exitCode -eq 0 -and $afterReport.status -eq 'in-sync' -and $afterReport.changedFiles -eq 0) 'An independent Check must confirm every deployed source hash.'
$summary = Invoke-DeployInProcess @{SourceRoot=$sourceRoot;TargetRoot=$targetRoot;Summary=$true}
$summaryReport = $summary.stdout | ConvertFrom-Json -ErrorAction Stop
Assert-True ($summaryReport.status -eq 'in-sync' -and $summaryReport.changedFiles -eq 0 -and -not $summaryReport.PSObject.Properties.Name.Contains('files')) 'Summary must omit the full manifest while preserving status.'
$global:LASTEXITCODE = 1
$inProcSummary = (& $deployEntry -SourceRoot $sourceRoot -TargetRoot $targetRoot -Summary) | ConvertFrom-Json -ErrorAction Stop
Assert-True ($LASTEXITCODE -eq 0 -and $inProcSummary.status -eq 'in-sync') 'In-process Check must explicitly exit 0 and clear stale LASTEXITCODE.'
$only = Invoke-DeployInProcess @{SourceRoot=$sourceRoot;TargetRoot=$targetRoot;Only=@('Read-BoundedProjection.ps1,Test-BoundedProjection.ps1')}
$onlyReport = $only.stdout | ConvertFrom-Json -ErrorAction Stop
Assert-True ($only.exitCode -eq 0 -and $onlyReport.status -eq 'in-sync' -and $onlyReport.files.Count -eq 2) 'Only must restrict the deployment readback to the selected files.'
$unknownOnly = Invoke-DeployInProcess @{SourceRoot=$sourceRoot;TargetRoot=$targetRoot;Only=@('not-allowlisted.ps1')}
$unknownOnlyReport = $unknownOnly.stdout | ConvertFrom-Json -ErrorAction Stop
Assert-True ($unknownOnly.exitCode -eq 1 -and $unknownOnlyReport.status -eq 'failed' -and $unknownOnlyReport.error.Contains('Only')) 'Only must reject a name outside the allowlist.'
$failedSummary = Invoke-DeployInProcess @{SourceRoot=$sourceRoot;TargetRoot=$targetRoot;Only=@('not-allowlisted.ps1');Summary=$true}
$failedSummaryReport = $failedSummary.stdout | ConvertFrom-Json -ErrorAction Stop
Assert-True ($failedSummary.exitCode -eq 1 -and $failedSummaryReport.status -eq 'failed' -and "$($failedSummaryReport.error)".Contains('Only')) 'Summary must carry the failure message.'

$incompleteSource = Join-Path $deployRoot 'incomplete-source'
[void][IO.Directory]::CreateDirectory($incompleteSource)
$linkedTarget = Join-Path $deployRoot 'target-link'
New-Item -ItemType Junction -Path $linkedTarget -Target $targetRoot | Out-Null
$refusalCases = @(
    @{name='same-path';source=$sourceRoot;target=$sourceRoot;reason='must not be the same path or overlap'},
    @{name='missing-source';source=$incompleteSource;target=$targetRoot;reason='Missing allowlisted source'},
    @{name='reparse-ancestor';source=$sourceRoot;target=$linkedTarget;reason='Reparse point is not an allowed deployment path'}
)
foreach ($case in $refusalCases) {
    $refusedEvidence = Join-Path $deployRoot ($case.name + '-evidence')
    $refused = Invoke-DeployInProcess @{Mode='Apply';SourceRoot=$case.source;TargetRoot=$case.target;EvidenceRoot=$refusedEvidence}
    $refusedReport = $refused.stdout | ConvertFrom-Json -ErrorAction Stop
    Assert-True ($refused.exitCode -eq 1 -and $refusedReport.status -eq 'failed' -and $refusedReport.writtenFiles -eq 0 -and $refusedReport.error.Contains($case.reason)) ('Deployment must refuse ' + $case.name + ' before any replacement.')
    Assert-True (-not (Test-Path -LiteralPath $refusedEvidence)) ('Refused deployment must not create evidence for ' + $case.name + '.')
}
$unchanged = Invoke-DeployInProcess @{SourceRoot=$sourceRoot;TargetRoot=$targetRoot}
$unchangedReport = $unchanged.stdout | ConvertFrom-Json -ErrorAction Stop
Assert-True ($unchanged.exitCode -eq 0 -and $unchangedReport.status -eq 'in-sync') 'Refused deployments must leave the existing bundle unchanged.'
Assert-True ((Get-Sha256Hex $sentinel) -eq $sentinelHash) 'Refused deployments must not modify unrelated files.'
$deploymentReport = [ordered]@{
    status = 'passed'
    cases = @('default-check-is-read-only','apply-allowlist-backup-readback') + @($refusalCases.name)
    deploymentManifest = Join-Path $applyReport.evidenceDirectory 'manifest.json'
    sourceRoot = $sourceRoot
    targetRoot = $targetRoot
}
$deploymentResultPath = Join-Path $deployRoot 'deployment-result.json'
[IO.File]::WriteAllText($deploymentResultPath,($deploymentReport | ConvertTo-Json -Depth 4),$utf8)
}

$result = Complete-PublicScript $diagnosticsHandle
}
finally {
    if ($null -ne $diagnosticsHandle -and -not $diagnosticsHandle.completed) {
        try { if (-not $diagnosticsHandle.process.HasExited) { $diagnosticsHandle.process.Kill($true); [void]$diagnosticsHandle.process.WaitForExit(5000) } } catch {}
        try { $diagnosticsHandle.process.Dispose() } catch {}
    }
}
if ($result.exitCode -ne 0) { throw (Format-DiagnosticsFailure $result) }
Assert-True ([string]::IsNullOrWhiteSpace($result.stderr)) 'Managed host diagnostics wrote unexpected stderr.'
$report = $result.stdout | ConvertFrom-Json -ErrorAction Stop
$expectedReportStatus = if ($runExtended) { 'passed-with-skips' } else { 'passed' }
Assert-True ($report.status -eq $expectedReportStatus) ("Managed host diagnostics status mismatch for slice ${Slice}: expected=$expectedReportStatus actual=$($report.status)")
if ($runDeploymentAndCore) {
    Assert-True ($report.syntaxChecks -eq $bundleCount) 'The complete deployed bundle must pass syntax checks.'
} else {
    Assert-True ($report.syntaxChecks -ge 30) 'The complete deployed bundle must pass syntax checks.'
}
Assert-True (@($report.suites | Where-Object { $_.status -notin @('passed','passed-with-skips') }).Count -eq 0) 'A diagnostic suite failed.'
if ($Slice -ceq 'All') {
    Assert-True ($report.suites.Count -ge 14 -and @($report.suites | Where-Object name -eq 'codex-diagnostics').Count -eq 1) 'All managed diagnostic suites, including Codex, must run.'
} elseif ($Slice -ceq 'Core') {
    Assert-True ($report.suites.Count -eq $coreSuiteNames.Count) 'Core slice must run every Core diagnostic suite.'
} else {
    Assert-True ($report.suites.Count -eq $extendedSuiteNames.Count -and @($report.suites | Where-Object name -eq 'codex-diagnostics').Count -eq 1) 'Extended slice must run every Extended diagnostic suite, including Codex.'
}

$recycle = $null
if ($runExtended) {
    $explorerSuite = @($report.suites | Where-Object name -eq 'explorer')[0]
    $explorer = Get-Content -LiteralPath $explorerSuite.evidence -Raw | ConvertFrom-Json -ErrorAction Stop
    $skipped = @($explorer.Results | Where-Object Status -eq 'skipped')
    Assert-True ($skipped.Count -eq 1 -and $skipped[0].Case -eq 'RealReadOnlySnapshot' -and $skipped[0].Reason -eq 'SkipLiveSnapshot') 'Only the explicitly requested real snapshot may be skipped.'
    Assert-True (@($explorer.Results | Where-Object Status -eq 'passed').Count -eq 11) 'All isolated Explorer recovery cases must still pass.'
    $recycleSuite = @($report.suites | Where-Object name -eq 'recycle')[0]
    $recycle = Get-Content -LiteralPath $recycleSuite.evidence -Raw | ConvertFrom-Json -ErrorAction Stop
    $recycleSkipped = @($recycle.results | Where-Object status -eq 'skipped')
    Assert-True ($recycleSkipped.Count -eq 1 -and $recycleSkipped[0].name -like 'live recycle*' -and $recycleSkipped[0].reason -eq 'SkipLiveRecycle') 'CI must not touch the real Recycle Bin.'
    Assert-True ($recycle.failures -eq 0 -and @($recycle.results | Where-Object status -eq 'passed').Count -eq $recycle.cases - 1) 'All isolated managed recycle cases must still pass.'
    if ($env:GITHUB_ACTIONS -eq 'true' -and $env:RUNNER_ENVIRONMENT -eq 'github-hosted') {
        Assert-True ($recycle.binSettingsCheck.beforeCheck -eq $false -and $recycle.binSettingsCheck.afterCheck -eq $true) 'On a GitHub-hosted runner the passing Check case must start without bin settings and leave them created.'
    }
    # Local workstations already have BitBucket settings so $resetBinSettings is skipped locally; guard the CI contract structurally.
    $recycleTestSource = [IO.File]::ReadAllText((Join-Path $sourceRoot 'Test-ManagedRecycle.ps1'))
    $resetWindowMatch = [regex]::Match($recycleTestSource, '\$binSettingsCheck\.beforeCheck\s*=\s*Test-BinSettings(?<body>[\s\S]*?)\$binSettingsCheck\.afterCheck\s*=\s*Test-BinSettings')
    Assert-True $resetWindowMatch.Success 'Test-ManagedRecycle.ps1 must keep the beforeCheck/afterCheck BitBucket reset verification block.'
    Assert-True ([regex]::IsMatch($resetWindowMatch.Groups['body'].Value, '\bInvoke-EntrySubprocess\b')) 'Test-ManagedRecycle.ps1 must invoke Check via Invoke-EntrySubprocess after deleting BitBucket settings so shell32.dll per-process cache does not hide key recreation on CI.'
    Assert-True ($explorerSuite.skippedChecks -eq 1 -and $recycleSuite.skippedChecks -eq 1 -and $report.skippedChecks -eq 2) 'Skipped checks must be counted separately from passes.'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $explorer.EvidenceDirectory 'real-before.json'))) 'CI must not capture the real Explorer snapshot.'
    # Guard against regression to non-atomic Set-Content handshake publishing in Test-ExplorerShellRecovery.ps1 -Worker.
    $explorerTestSource = [IO.File]::ReadAllText((Join-Path $sourceRoot 'Test-ExplorerShellRecovery.ps1'))
    $workerBlockMatch = [regex]::Match($explorerTestSource, 'if\s*\(\$Worker\)\s*\{(?<body>[\s\S]*?)exit\s+71\s*\}')
    Assert-True $workerBlockMatch.Success 'Test-ExplorerShellRecovery.ps1 must retain the -Worker handshake block.'
    Assert-True ([regex]::IsMatch($workerBlockMatch.Groups['body'].Value, '\[IO\.File\]::Move\(\$tmpReportPath,\s*\$reportPath\)')) 'Test-ExplorerShellRecovery.ps1 -Worker must publish $reportPath atomically via [IO.File]::Move.'
    Assert-True (-not [regex]::IsMatch($workerBlockMatch.Groups['body'].Value, 'Set-Content\s+-LiteralPath\s+\$reportPath\b')) 'Test-ExplorerShellRecovery.ps1 -Worker must not write $reportPath non-atomically via Set-Content.'
    . (Join-Path $sourceRoot 'lib/ExplorerShellRecovery.ps1')
    $handshakeCheckDir = Join-Path $report.evidenceDirectory 'handshake-guard-check'
    [void][IO.Directory]::CreateDirectory($handshakeCheckDir)
    $emptyHandshake = Join-Path $handshakeCheckDir 'empty.json'
    $missingFieldHandshake = Join-Path $handshakeCheckDir 'missing-field.json'
    $validHandshake = Join-Path $handshakeCheckDir 'valid.json'
    [IO.File]::WriteAllText($emptyHandshake, '', $utf8)
    [IO.File]::WriteAllText($missingFieldHandshake, '{}', $utf8)
    [IO.File]::WriteAllText($validHandshake, '{"OwnerTokenSha256":"abc123"}', $utf8)
    foreach ($badHandshake in @($emptyHandshake, $missingFieldHandshake)) {
        $threwMalformed = $false
        try { [void](Read-ExplorerRecoveryHandshake -Path $badHandshake) }
        catch { $threwMalformed = ($_.Exception.Message -eq 'TestChildHandshakeMalformed') }
        Assert-True $threwMalformed "Read-ExplorerRecoveryHandshake must reject malformed/empty handshake with TestChildHandshakeMalformed: $badHandshake"
    }
    $parsedHandshake = Read-ExplorerRecoveryHandshake -Path $validHandshake
    Assert-True ($parsedHandshake.OwnerTokenSha256 -ceq 'abc123') 'Read-ExplorerRecoveryHandshake must return valid handshake objects.'

    # Guard against Windows PID reuse on already-exited test children aborting OwnedProcessCleanup and leaking live children.
    $pidReuseDir = Join-Path $report.evidenceDirectory 'pid-reuse-guard-check'
    [void][IO.Directory]::CreateDirectory($pidReuseDir)
    $prevExplorerToken = [Environment]::GetEnvironmentVariable('CODEX_EXPLORER_TEST_TOKEN')
    try {
        $guardToken = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
        $guardTokenHash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($guardToken)))
        [Environment]::SetEnvironmentVariable('CODEX_EXPLORER_TEST_TOKEN', $guardToken)
        $selfIdentity = Get-ExplorerRecoveryIdentity -TargetId $PID
        $reusedIdentity = [ordered]@{
            Id = $PID
            StartTimeUtc = '2000-01-01T00:00:00.0000000Z'
            StartTimeTicks = '1'
            ExePath = $selfIdentity.ExePath
            SessionId = $selfIdentity.SessionId
            UserSid = $selfIdentity.UserSid
        }
        $staleReportPath = Join-Path $pidReuseDir 'reused-handshake.json'
        Write-ExplorerRecoveryJson -Path $staleReportPath -Value ([ordered]@{
            OwnerTokenSha256 = $guardTokenHash
            ParentId = $PID
            Id = $PID
            StartTimeTicks = '1'
            ExePath = $selfIdentity.ExePath
            Ready = $true
        })
        $exitedStopPath = Join-Path $pidReuseDir 'exited-reused.stop'
        $exitedReusedSession = Join-Path $pidReuseDir 'session-exited-reused.json'
        Write-ExplorerRecoveryJson -Path $exitedReusedSession -Value ([ordered]@{
            SchemaVersion = 1; Kind = 'OwnedExplorerRecoveryTest'; IssuedAtUtc = [DateTimeOffset]::UtcNow.ToString('o')
            OwnerTokenSha256 = $guardTokenHash; TokenChannel = 'child process environment only'; Owner = $selfIdentity
            CurrentGeneration = 'exited-reused'; Ready = $true; DesktopResponding = $true; FailStartsRemaining = 0
            FolderWindows = 0; VisibleFileOperations = 0
            Children = @([ordered]@{
                Generation = 'exited-reused'; ProcessState = 'exited'; ExitCode = 0
                ReportPath = $staleReportPath; StopPath = $exitedStopPath; Identity = $reusedIdentity
            })
        })
        Close-ExplorerRecoveryTestSession -SessionPath $exitedReusedSession
        Assert-True (-not (Test-Path -LiteralPath $exitedStopPath)) 'Close-ExplorerRecoveryTestSession must not signal or stop an unrelated process reusing an exited child PID.'

        $runningStopPath = Join-Path $pidReuseDir 'running-reused.stop'
        $runningReusedSession = Join-Path $pidReuseDir 'session-running-reused.json'
        Write-ExplorerRecoveryJson -Path $runningReusedSession -Value ([ordered]@{
            SchemaVersion = 1; Kind = 'OwnedExplorerRecoveryTest'; IssuedAtUtc = [DateTimeOffset]::UtcNow.ToString('o')
            OwnerTokenSha256 = $guardTokenHash; TokenChannel = 'child process environment only'; Owner = $selfIdentity
            CurrentGeneration = 'running-reused'; Ready = $true; DesktopResponding = $true; FailStartsRemaining = 0
            FolderWindows = 0; VisibleFileOperations = 0
            Children = @(
                [ordered]@{
                    Generation = 'missing-running'; ProcessState = 'running'; ExitCode = $null
                    ReportPath = $staleReportPath; StopPath = (Join-Path $pidReuseDir 'missing.stop')
                    Identity = [ordered]@{
                        Id = 99999999; StartTimeUtc = '2000-01-01T00:00:00.0000000Z'; StartTimeTicks = '1'
                        ExePath = $selfIdentity.ExePath; SessionId = $selfIdentity.SessionId; UserSid = $selfIdentity.UserSid
                    }
                },
                [ordered]@{
                    Generation = 'running-reused'; ProcessState = 'running'; ExitCode = $null
                    ReportPath = $staleReportPath; StopPath = $runningStopPath; Identity = $reusedIdentity
                }
            )
        })
        $closeError = ''
        try { Close-ExplorerRecoveryTestSession -SessionPath $runningReusedSession }
        catch { $closeError = $_.Exception.Message }
        Assert-True ($closeError.Contains('TestChildExitedWithoutVerifiedExitCode') -and $closeError.Contains('TestChildOwnershipMismatch')) (
            "Close-ExplorerRecoveryTestSession must process every remaining child and still fail closed on unexited missing/reused PIDs; got: $closeError"
        )
        Assert-True (-not (Test-Path -LiteralPath $runningStopPath)) 'Close-ExplorerRecoveryTestSession must not signal a mismatched running PID.'
    }
    finally {
        [Environment]::SetEnvironmentVariable('CODEX_EXPLORER_TEST_TOKEN', $prevExplorerToken)
    }
}
if ($runDeploymentAndCore) {
    $powershellSuite = @($report.suites | Where-Object name -eq 'powershell')[0]
    $powershell = Get-Content -LiteralPath $powershellSuite.evidence -Raw | ConvertFrom-Json -ErrorAction Stop
    $runRootPrefix = [IO.Path]::GetFullPath($report.evidenceDirectory).TrimEnd('\') + '\'
    Assert-True ([IO.Path]::GetFullPath($powershell.fixture).StartsWith($runRootPrefix,[StringComparison]::OrdinalIgnoreCase)) 'PowerShell regression evidence must remain under the caller-supplied evidence root.'
}

$outputObj = [ordered]@{
    status = $report.status
    slice = $Slice
    suites = $report.suites.Count
    passedChecks = $report.passedChecks
    skippedChecks = $report.skippedChecks
}
if ($runExtended) {
    # False on a fresh runner means the passing Check/Plan cases created the bin settings themselves.
    $outputObj['recycleBinSettingsAtStart'] = $recycle.binSettingsAtStart
    # On a GitHub-hosted runner beforeCheck=false and afterCheck=true prove the query-first order; reset says the test removed them.
    $outputObj['recycleBinSettingsCheck'] = $recycle.binSettingsCheck
}
if ($runDeploymentAndCore) {
    $outputObj['deploymentChecks'] = $deploymentReport.cases.Count
    $outputObj['deploymentEvidence'] = $deploymentResultPath
}
$outputObj['evidenceDirectory'] = $report.evidenceDirectory
[pscustomobject]$outputObj | ConvertTo-Json -Compress
