[CmdletBinding()]
param([string]$FixtureRoot = 'D:/agents/run-evidence/powershell-array-unwrap-lint-fixtures')

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$repo = Split-Path -Parent $PSScriptRoot
$scriptPath = Join-Path $repo 'scripts\Invoke-PowerShellArrayUnwrapLint.ps1'
$utf8 = [System.Text.UTF8Encoding]::new($false)
# The lint prints UTF-8 and the repo path is Chinese; decode child stdout the same way.
[Console]::OutputEncoding = $utf8
# The fixture files are rewritten on every run and kept, so nothing here deletes a directory.
$FixtureRoot = [System.IO.Path]::GetFullPath($FixtureRoot)
[void][System.IO.Directory]::CreateDirectory($FixtureRoot)

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

$pwshPath = Join-Path $PSHOME 'pwsh.exe'

function Start-LintProcess([string[]]$File) {
    # Out of process, so the exit code and the single-JSON stdout contract are what callers see.
    $command = "& '{0}'" -f ($scriptPath -replace "'", "''")
    if ($File) { $command += ' -Path @({0})' -f (($File | ForEach-Object { "'" + ($_ -replace "'", "''") + "'" }) -join ',') }
    $psi = [Diagnostics.ProcessStartInfo]::new($pwshPath)
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = $utf8
    $psi.StandardErrorEncoding = $utf8
    foreach ($arg in @('-NoProfile', '-NonInteractive', '-Command', $command)) { $psi.ArgumentList.Add($arg) }
    $proc = [Diagnostics.Process]::Start($psi)
    return [pscustomobject]@{
        process = $proc
        stdout = $proc.StandardOutput.ReadToEndAsync()
        stderr = $proc.StandardError.ReadToEndAsync()
    }
}

function Complete-LintProcess($Handle) {
    $proc = $Handle.process
    try {
        if (-not $proc.WaitForExit(60000)) { $proc.Kill($true); throw 'Lint subprocess timed out' }
        $stdoutText = $Handle.stdout.GetAwaiter().GetResult()
        $exitCode = $proc.ExitCode
    } finally {
        if (-not $proc.HasExited) { try { $proc.Kill($true) } catch {} }
        $proc.Dispose()
    }
    $lines = @($stdoutText -split "`r?`n" | Where-Object { $_ -ne '' })
    Assert-True ($lines.Count -eq 1) "Lint must print exactly one JSON line, got $($lines.Count)"
    [pscustomobject]@{ exitCode = $exitCode; report = ($lines[0] | ConvertFrom-Json) }
}

function Invoke-LintBatch([object[]]$Specs, [int]$MaxParallel = 4) {
    $results = @{}
    $active = [Collections.Generic.List[object]]::new()
    $next = 0
    try {
        while ($next -lt $Specs.Count -or $active.Count -gt 0) {
            while ($next -lt $Specs.Count -and $active.Count -lt $MaxParallel) {
                $spec = $Specs[$next]
                $active.Add([pscustomobject]@{ name = $spec.name; handle = (Start-LintProcess $spec.files) })
                $next++
            }
            $done = -1
            for ($i = 0; $i -lt $active.Count; $i++) {
                if ($active[$i].handle.process.HasExited) { $done = $i; break }
            }
            if ($done -lt 0) { Start-Sleep -Milliseconds 15; continue }
            $item = $active[$done]
            $active.RemoveAt($done)
            $results[$item.name] = Complete-LintProcess $item.handle
        }
    } finally {
        foreach ($item in $active) {
            try { if (-not $item.handle.process.HasExited) { $item.handle.process.Kill($true) } } catch {}
            try { $item.handle.process.Dispose() } catch {}
        }
    }
    return $results
}

function Get-Listing($Report) {
    @($Report.findings | ForEach-Object { '{0}:{1} {2}' -f $_.path, $_.line, $_.detail })
}

$unwraps = Join-Path $FixtureRoot 'unwraps.ps1'
$clean = Join-Path $FixtureRoot 'clean.ps1'
$broken = Join-Path $FixtureRoot 'broken.ps1'
$commaLib = Join-Path $FixtureRoot 'comma-lib.ps1'
$commaCaller = Join-Path $FixtureRoot 'comma-caller.ps1'
$byteUnwrap = Join-Path $FixtureRoot 'byte-unwrap.ps1'
Assert-True (Test-Path -LiteralPath $scriptPath -PathType Leaf) "Missing lint script: $scriptPath"
[System.IO.File]::WriteAllText($unwraps, @'
param([string[]]$CommandForTest)
$command = $(if ($CommandForTest) { $CommandForTest } else { @('gh') })
$labels = $(if ($CommandForTest) { @() } else { 'a', 'b' })
$mode = $(switch ($CommandForTest.Count) { 0 { @('none') } default { 'some' } })
$nested = $(if ($CommandForTest) { if ($CommandForTest.Count -gt 1) { @($CommandForTest[1]) } })
$row = @{ items = $(try { @(Get-Item -LiteralPath $PSCommandPath) } catch { $null }) }
$all = $(foreach ($name in $CommandForTest) { @($name) })
$pair = $(if ($CommandForTest) { 'a', 'b' } else { 'c' })
'@, $utf8)
[System.IO.File]::WriteAllText($clean, @'
param([string[]]$CommandForTest)
$command = @(if ($CommandForTest) { $CommandForTest } else { 'gh' })
[string[]]$typed = $(if ($CommandForTest) { $CommandForTest } else { @('gh') })
$first = $(if ($CommandForTest) { [string]$CommandForTest[0] } else { $null })
$count = $(if (@($CommandForTest).Count -gt 0) { 1 } else { 0 })
$kept = $(if ($CommandForTest) { ,@($CommandForTest) } else { ,@() })
$bare = if ($CommandForTest) { @('a') } else { @() }
$typed += $(if ($CommandForTest) { @('x') })
$row = @{ first = $(if ($CommandForTest) { 'u' } else { $null }) }
exit $(if ($CommandForTest) { 1 } else { 0 })
'@, $utf8)
[System.IO.File]::WriteAllText($broken, "function Get-Broken {`n", $utf8)
[System.IO.File]::WriteAllText($commaLib, @'
function Get-CommaItems {
    $list = @('a', 'b')
    return ,$list
}
'@, $utf8)
[System.IO.File]::WriteAllText($commaCaller, @'
. (Join-Path $PSScriptRoot 'comma-lib.ps1')
function Get-LocalComma {
    $items = @('x')
    return ,$items
}
$badDotSourced = @(Get-CommaItems)
$badLocal = @(Get-LocalComma)
$goodDirect = Get-CommaItems
$goodPiped = @(Get-CommaItems | ForEach-Object { $_ })
'@, $utf8)
[System.IO.File]::WriteAllText($byteUnwrap, @'
param($snapshot)
$row = [pscustomobject][ordered]@{
    bytes = if ($snapshot.probe.safeToRead) { $snapshot.bytes } else { $null }
    casted = if ($snapshot.probe.safeToRead) { [byte[]]$snapshot.raw } else { $null }
    safeComma = if ($snapshot.probe.safeToRead) { ,$snapshot.bytes } else { $null }
    safeScalar = if ($snapshot.probe.safeToRead) { $snapshot.sha256 } else { $null }
}
$assigned = if ($snapshot.probe.safeToRead) { $snapshot.bytes } else { $null }
$safeBytes = $null
if ($snapshot.probe.safeToRead) { $safeBytes = $snapshot.bytes }
'@, $utf8)

$runs = Invoke-LintBatch @(
    @{ name = 'repo'; files = $null }
    @{ name = 'unwraps'; files = @($unwraps, $clean) }
    @{ name = 'clean'; files = @($clean) }
    @{ name = 'broken'; files = @($broken) }
    @{ name = 'comma'; files = @($commaCaller) }
    @{ name = 'byte'; files = @($byteUnwrap) }
) 4

# Each value is listed once, in line order. Line 2 has the shape that made Publish-GitHubIssueComment.ps1 call
# 'g' instead of 'gh' before 272fd4c.
$result = $runs['unwraps']
Assert-True ($result.exitCode -eq 1 -and $result.report.status -eq 'error') "Unwrapping values must exit 1 with status error, got $($result.exitCode)"
$expected = @(@(
    '2 $command = $(...) unwraps the array it outputs; use @(...)'
    '3 $labels = $(...) unwraps the array it outputs; use @(...)'
    '4 $mode = $(...) unwraps the array it outputs; use @(...)'
    '5 $nested = $(...) unwraps the array it outputs; use @(...)'
    '6 items = $(...) unwraps the array it outputs; use @(...)'
    '7 $all = $(...) unwraps the array it outputs; use @(...)'
    '8 $pair = $(...) unwraps the array it outputs; use @(...)'
) | ForEach-Object { '{0}:{1}' -f $unwraps, $_ })
$actual = Get-Listing $result.report
Assert-True (($actual -join "`n") -ceq ($expected -join "`n")) ("Unexpected findings:`n" + ($actual -join "`n"))
Assert-True ($result.report.files -eq 2 -and $result.report.errors -eq $expected.Count) "Counts: files $($result.report.files), errors $($result.report.errors)"
Assert-True (@($result.report.findings | Where-Object { $_.code -cne 'subexpression-array-unwrap' }).Count -eq 0) 'Every finding must carry the subexpression-array-unwrap code'

# @(...), an array-typed target, scalar output, @() inside a condition, ,@(...), the bare if form, +=, exit and a
# scalar hashtable value are clean.
$result = $runs['clean']
Assert-True ($result.exitCode -eq 0 -and $result.report.status -eq 'ok' -and @($result.report.findings).Count -eq 0) ("Clean file must pass:`n" + ((Get-Listing $result.report) -join "`n"))

# A file that does not parse fails instead of passing unchecked.
$result = $runs['broken']
$codes = @($result.report.findings | ForEach-Object { '{0}:{1}' -f $_.code, $_.path })
Assert-True ($result.exitCode -eq 1 -and ($codes -join ',') -ceq "parse-error:$broken") "A parse error must be reported, got: $($codes -join ',')"

# A function returning ,$array wrapped again at call site in @(Func ...) produces a 1-element nested array.
$commaRes = $runs['comma']
Assert-True ($commaRes.exitCode -eq 1 -and $commaRes.report.errors -eq 2) "Expected 2 double-wrapped-comma-return findings, got $($commaRes.report.errors)"
Assert-True (@($commaRes.report.findings | Where-Object { $_.code -cne 'double-wrapped-comma-return' }).Count -eq 0) 'Expected double-wrapped-comma-return code'
Assert-True ($commaRes.report.findings[0].line -eq 6 -and $commaRes.report.findings[1].line -eq 7) 'Expected findings on lines 6 and 7'

# Bare if/switch/try emitting byte[] or *.bytes inside a hashtable or assignment unrolls byte[] element-by-element in PS 7.
$byteRes = $runs['byte']
Assert-True ($byteRes.exitCode -eq 1 -and $byteRes.report.errors -eq 3) "Expected 3 byte-array-expression-unwrap findings, got $($byteRes.report.errors)"
Assert-True (@($byteRes.report.findings | Where-Object { $_.code -cne 'byte-array-expression-unwrap' }).Count -eq 0) 'Expected byte-array-expression-unwrap code'
Assert-True ((@($byteRes.report.findings | ForEach-Object { $_.line }) -join ',') -ceq '3,4,8') "Expected byte unwrap findings on lines 3,4,8, got $((@($byteRes.report.findings | ForEach-Object { $_.line }) -join ','))"

# The repository's tracked PowerShell is clean.
$result = $runs['repo']
Assert-True ($result.report.files -gt 0) 'The lint must check the tracked PowerShell files'
Assert-True ($result.exitCode -eq 0) ("Tracked PowerShell assigns `$(...) that unwraps an array:`n" + ((Get-Listing $result.report) -join "`n"))

[pscustomobject]@{
    ok = $true
    test = 'Test-PowerShellArrayUnwrapLint'
} | ConvertTo-Json -Compress
