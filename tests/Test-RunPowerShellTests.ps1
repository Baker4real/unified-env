Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

$projectRoot = Split-Path -Parent $PSScriptRoot
$runnerPath = Join-Path $projectRoot 'scripts\Run-PowerShellTests.cjs'
$source = Get-Content -LiteralPath $runnerPath -Raw

function Get-SpawnCall([string]$StartMarker) {
    $start = $source.IndexOf($StartMarker, [StringComparison]::Ordinal)
    Assert-True ($start -ge 0) "Missing spawn call: $StartMarker"
    $end = $source.IndexOf('});', $start, [StringComparison]::Ordinal)
    Assert-True ($end -gt $start) "Unterminated spawn call: $StartMarker"
    return $source.Substring($start, $end + 3 - $start)
}

$versionProbe = Get-SpawnCall 'spawnSync(POWERSHELL_EXECUTABLE'
$testLaunch = Get-SpawnCall 'spawnSync(powershellExecutable'
$parallelLaunch = Get-SpawnCall 'spawn(powershellExecutable'
$hiddenOptionPattern = '(?m)^\s*windowsHide:\s*true,\s*$'

Assert-True ($versionProbe -match $hiddenOptionPattern) 'PowerShell version probe must hide its Windows console.'
Assert-True ($testLaunch -match $hiddenOptionPattern) 'PowerShell test launch must hide its Windows console.'
Assert-True ($parallelLaunch -match $hiddenOptionPattern) 'Parallel PowerShell test launch must hide its Windows console.'

function Invoke-RunnerList {
    param([Parameter(Mandatory)][string[]]$Arguments)
    $output = & node $runnerPath @Arguments 2>&1
    return [pscustomobject]@{
        exitCode = $LASTEXITCODE
        lines = @($output | ForEach-Object { [string]$_ })
    }
}

$fullList = Invoke-RunnerList -Arguments @('--list', '--module', 'host-safety', '--profile', 'fixture')
Assert-True ($fullList.exitCode -eq 0) '--list must succeed for host-safety fixture'
Assert-True ($fullList.lines.Count -gt 10) 'fixture list must contain suites'

$onlyPurge = Invoke-RunnerList -Arguments @('--list', '--module', 'host-safety', '--profile', 'fixture', '--only', 'Purge')
Assert-True ($onlyPurge.exitCode -eq 0) '--only must succeed'
Assert-True ($onlyPurge.lines.Count -gt 0 -and $onlyPurge.lines.Count -lt $fullList.lines.Count) '--only must select a strict subset'
Assert-True (@($onlyPurge.lines | Where-Object { $_ -notmatch 'Purge' }).Count -eq 0) '--only labels must all match the regex'

$skipPurge = Invoke-RunnerList -Arguments @('--list', '--module', 'host-safety', '--profile', 'fixture', '--skip', 'Purge')
Assert-True ($skipPurge.exitCode -eq 0) '--skip must succeed'
Assert-True (@($skipPurge.lines | Where-Object { $_ -match 'Purge' }).Count -eq 0) '--skip labels must not match the regex'
Assert-True ($skipPurge.lines.Count -eq ($fullList.lines.Count - $onlyPurge.lines.Count)) '--skip and --only must partition the full list'

$noMatch = Invoke-RunnerList -Arguments @('--list', '--module', 'host-safety', '--profile', 'fixture', '--only', 'NoSuchSuite-Zzz')
Assert-True ($noMatch.exitCode -eq 1) 'an empty --only selection must fail instead of silently running nothing'
Assert-True (($noMatch.lines -join ' ') -match 'No tests selected') 'empty selection must explain the failure'

$badRegex = Invoke-RunnerList -Arguments @('--list', '--module', 'host-safety', '--profile', 'fixture', '--only', '[')
Assert-True ($badRegex.exitCode -eq 1) 'an invalid --only regex must fail'

$jobsList = Invoke-RunnerList -Arguments @('--list', '--jobs', '4', '--module', 'shared')
Assert-True ($jobsList.exitCode -eq 0 -and $jobsList.lines.Count -gt 0) '--jobs 4 --list must succeed'

foreach ($badJobs in @(@('--jobs', '0', '--list'), @('--jobs', 'abc', '--list'), @('--jobs'))) {
    $res = Invoke-RunnerList -Arguments $badJobs
    Assert-True ($res.exitCode -eq 1) "invalid --jobs args ($($badJobs -join ' ')) must fail"
}

Assert-True ($source.Contains('findLeakedReportsEntries(')) 'run() must check for leaked reports/ entries after each test'
$leakProbe = & node -e "const r = require(process.argv[1]); const a = r.findLeakedReportsEntries(new Set(['keep']), new Set(['keep', 'leaked-dir'])); const b = r.findLeakedReportsEntries(new Set(['keep']), new Set(['keep'])); console.log(JSON.stringify({ a, b }));" $runnerPath 2>&1
Assert-True ($LASTEXITCODE -eq 0) "reports leak helper probe failed: $($leakProbe -join ' ')"
$leakObj = ($leakProbe -join "`n") | ConvertFrom-Json
Assert-True (@($leakObj.a).Count -eq 1 -and $leakObj.a[0] -eq 'leaked-dir') 'findLeakedReportsEntries must return newly created entries under reports/'
Assert-True (@($leakObj.b).Count -eq 0) 'findLeakedReportsEntries must ignore pre-existing entries under reports/'

Assert-True ($source.Contains('hasUtf8Bom(')) 'run() must reject PowerShell test scripts saved with a UTF-8 BOM before spawning pwsh'
$bomProbeDir = Join-Path ([System.IO.Path]::GetTempPath()) ("runner-bom-probe-" + [guid]::NewGuid().ToString('N'))
[void][System.IO.Directory]::CreateDirectory($bomProbeDir)
try {
    $withBomPath = Join-Path $bomProbeDir 'with-bom.ps1'
    $noBomPath = Join-Path $bomProbeDir 'no-bom.ps1'
    [System.IO.File]::WriteAllText($withBomPath, "'probe'`n", [System.Text.UTF8Encoding]::new($true))
    [System.IO.File]::WriteAllText($noBomPath, "'probe'`n", [System.Text.UTF8Encoding]::new($false))
    $bomProbe = & node -e "const r = require(process.argv[1]); console.log(JSON.stringify({ withBom: r.hasUtf8Bom(process.argv[2]), noBom: r.hasUtf8Bom(process.argv[3]) }));" $runnerPath $withBomPath $noBomPath 2>&1
    Assert-True ($LASTEXITCODE -eq 0) "hasUtf8Bom probe failed: $($bomProbe -join ' ')"
    $bomObj = ($bomProbe -join "`n") | ConvertFrom-Json
    Assert-True ([bool]$bomObj.withBom -and -not [bool]$bomObj.noBom) 'hasUtf8Bom must detect EF BB BF and pass UTF-8 without BOM'
}
finally {
    if (Test-Path -LiteralPath $bomProbeDir) {
        Remove-Item -LiteralPath $bomProbeDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

$conflictProbe = & node -e "const r = require(process.argv[1]); console.log(JSON.stringify({ serial: [...r.SERIAL_POWERSHELL_TESTS].sort(), scratchResidue: r.getConflictGroup({ scriptPath: 'tests/Test-CodexSafeTreeDeleteScratchResidue.ps1' }), realHistory: r.getConflictGroup({ scriptPath: 'tests/Test-CodexSafeTreeDeleteRealHistoryBenchmark.ps1' }), publisher: r.getConflictGroup({ scriptPath: 'tests/Test-ReportArtifactPublisher.ps1' }), deploy: r.getConflictGroup({ scriptPath: 'tests/Test-CodexHookDeployment.ps1' }), dirGuard: r.getConflictGroup({ scriptPath: 'tests/Test-CodexHookDirectoryGuard.ps1' }), repair: r.getConflictGroup({ scriptPath: 'tests/Test-CodexStatePathRepairHardening.ps1' }), healthA: r.getConflictGroup({ scriptPath: 'tests/Test-CodexHookRuntime.ps1' }), healthB: r.getConflictGroup({ scriptPath: 'tests/Test-CodexSerenaBehaviorHooks.ps1' }), isolated: r.getConflictGroup({ scriptPath: 'tests/Test-DDrivePolicyDocs.ps1' }) }));" $runnerPath 2>&1
Assert-True ($LASTEXITCODE -eq 0) "conflict group probe failed: $($conflictProbe -join ' ')"
$conflictObj = ($conflictProbe -join "`n") | ConvertFrom-Json
Assert-True (@($conflictObj.serial).Count -eq 0) 'SERIAL_POWERSHELL_TESTS must no longer stall all parallel workers'
Assert-True ($conflictObj.scratchResidue -eq 'reports-git-status' -and $conflictObj.realHistory -eq 'reports-git-status' -and $conflictObj.publisher -eq 'reports-git-status') 'reports-git-status group must isolate git-status and report-publisher tests'
Assert-True ($conflictObj.deploy -eq 'codex-hook-deployment-test' -and $conflictObj.dirGuard -eq 'codex-hook-deployment-test') 'codex-hook-deployment-test group must serialize colliding tests'
Assert-True ($conflictObj.healthA -eq 'codex-hook-health-test' -and $conflictObj.healthB -eq 'codex-hook-health-test') 'codex-hook-health-test group must serialize colliding tests'
Assert-True ($conflictObj.repair -eq 'codex-state-path-repair-test') 'codex-state-path-repair-test group must serialize parameterized repair cases'
Assert-True ($null -eq $conflictObj.isolated) 'unrelated tests must not carry a conflict group'

'ok=True'
