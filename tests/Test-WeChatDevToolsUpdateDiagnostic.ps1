#Requires -Version 7.4
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$repo = Split-Path -Parent $PSScriptRoot
$entry = Join-Path $repo 'managed/host-diagnostics/Get-WeChatDevToolsUpdateDiagnostic.ps1'
$utf8 = [Text.UTF8Encoding]::new($false)
$fixture = Join-Path ([IO.Path]::GetTempPath()) ('wechat-update-diagnostic-' + [guid]::NewGuid().ToString('N'))
$testSince = [datetime]'2026-11-30T00:00:00+08:00'

function Invoke-Diagnostic([string]$InstallRoot, [string]$DataRoot, [datetime]$Since, [switch]$Subprocess) {
    if ($Subprocess) {
        $psi = [Diagnostics.ProcessStartInfo]::new((Join-Path $PSHOME 'pwsh.exe'))
        foreach ($argument in @('-NoProfile', '-NonInteractive', '-File', $entry, $InstallRoot, $DataRoot, '-Since', $Since.ToString('o'))) {
            $psi.ArgumentList.Add($argument)
        }
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.StandardOutputEncoding = $utf8
        $psi.StandardErrorEncoding = $utf8
        $process = [Diagnostics.Process]::Start($psi)
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(30000)) { $process.Kill($true); throw 'Diagnostic entry timed out' }
        return [pscustomobject]@{
            exitCode = $process.ExitCode
            stdout = $stdout.GetAwaiter().GetResult()
            stderr = $stderr.GetAwaiter().GetResult()
        }
    }
    $outWriter = [IO.StringWriter]::new()
    $errWriter = [IO.StringWriter]::new()
    $prevOut = [Console]::Out
    $prevErr = [Console]::Error
    $global:LASTEXITCODE = 0
    $exitCode = 0
    try {
        [Console]::SetOut($outWriter)
        [Console]::SetError($errWriter)
        try {
            $raw = @(& $entry $InstallRoot $DataRoot -Since $Since 2>&1)
            $exitCode = [int]$global:LASTEXITCODE
            foreach ($item in $raw) {
                if ($item -is [System.Management.Automation.ErrorRecord]) { $errWriter.WriteLine($item.ToString()) }
                elseif ($null -ne $item) { $outWriter.Write([string]$item) }
            }
        } catch {
            $exitCode = 1
            $errWriter.WriteLine($_.Exception.Message)
        }
    } finally {
        [Console]::SetOut($prevOut)
        [Console]::SetError($prevErr)
        [Console]::OutputEncoding = $utf8
        $global:LASTEXITCODE = 0
    }
    [pscustomobject]@{
        exitCode = $exitCode
        stdout = $outWriter.ToString()
        stderr = $errWriter.ToString()
    }
}

try {
    $installRoot = Join-Path $fixture 'install'
    $packageRoot = Join-Path $installRoot 'resources/app.asar.unpacked'
    $dataRoot = Join-Path $fixture 'local-data'
    $profileRoot = Join-Path $dataRoot 'User Data/fixture-profile'
    $logRoot = Join-Path $profileRoot 'WeappLog/logs'
    $installerRoot = Join-Path $profileRoot 'WeappCache/WeappApplication'
    foreach ($directory in @($packageRoot, $logRoot, $installerRoot)) {
        $null = New-Item -ItemType Directory -Path $directory -Force
    }
    $packagePath = Join-Path $packageRoot 'package.json'
    [IO.File]::WriteAllText($packagePath, '{"name":"微信开发者工具","version":"2.02.2609240"}', $utf8)
    $oldFile = Join-Path $installRoot 'old.exe'
    [IO.File]::WriteAllText($oldFile, 'old', $utf8)
    $oldTime = [datetime]'2026-11-01T00:00:00+08:00'
    Get-Item -LiteralPath $packagePath, $oldFile | ForEach-Object { $_.LastWriteTime = $oldTime }

    $installerPath = Join-Path $installerRoot 'wechat_devtools_2.02.2611301_win32_x64.exe'
    [IO.File]::WriteAllText($installerPath, 'fixture-installer', $utf8)
    $logPath = Join-Path $logRoot 'update.log'
    $logLines = @(
        ('[2026-12-01 22:55:14.596+08:00][INFO][2.02.2609240][MAIN] [updater] final download url https://example.test/wechat_devtools_2.02.2611301_win32_x64.exe ' + $installerPath)
        '[2026-12-01 22:55:15.848+08:00][INFO][2.02.2609240][MAIN] [updater] start install'
        '[2026-12-01 22:55:16.460+08:00][INFO][2.02.2609240][MAIN] [updater] shell.openPath launched installer'
        '[2026-12-01 22:55:16.461+08:00][INFO][2.02.2609240][MAIN] [updater] quit app after installer launch'
        '[2026-12-01 22:55:17.000+08:00][INFO] access_token=fixture-secret-must-not-leak'
    )
    [IO.File]::WriteAllLines($logPath, $logLines, $utf8)
    $restartLog = Join-Path $logRoot 'restart.log'
    [IO.File]::WriteAllText($restartLog, '[2026-12-02 09:25:53.590+08:00][INFO][MAIN] restart without updater events', $utf8)
    [IO.File]::WriteAllText((Join-Path $logRoot 'empty-a.log'), '', $utf8)
    [IO.File]::WriteAllText((Join-Path $logRoot 'empty-b.log'), '', $utf8)

    $run = Invoke-Diagnostic -InstallRoot $installRoot -DataRoot $dataRoot -Since $testSince -Subprocess
    if ($run.exitCode -ne 0) { throw "Diagnostic failed: $($run.stderr)" }
    $report = $run.stdout | ConvertFrom-Json -ErrorAction Stop
    if ($report.status -ne 'ok') { throw "Unexpected status: $($report.status)" }
    if ($report.install.version -ne '2.02.2609240') { throw 'Installed package version was not read' }
    if ($report.install.recentWriteCount -ne 0) { throw 'Old installation files were counted as recent writes' }
    if ($report.update.launchStatus -ne 'succeeded') { throw "Updater launch marker was not recognized: $($run.stdout)" }
    if ($report.update.status -ne 'launch-succeeded-install-not-confirmed') { throw 'Updater launch and installation outcome were not separated' }
    if ($report.update.installState -ne 'not-confirmed') { throw 'Installer launch was incorrectly treated as installation success' }
    if ($report.update.externalInstallerError -ne 'not-captured') { throw 'External installer error boundary was not explicit' }
    if ($report.update.installer.version -ne '2.02.2611301') { throw 'Downloaded installer version was not recognized' }
    $expectedHash = (Get-FileHash -LiteralPath $installerPath -Algorithm SHA256).Hash
    if ($report.update.installer.sha256 -ne $expectedHash) { throw 'Installer hash does not match the fixture' }
    if (@($report.update.events).Count -ne 4) { throw 'Expected exactly four structured updater events' }
    if ($run.stdout.Contains('fixture-secret-must-not-leak') -or $run.stdout.Contains('access_token=')) { throw 'Raw log secret leaked into the diagnostic output' }
    if ($utf8.GetByteCount($run.stdout) -gt 30000) { throw 'Diagnostic output exceeded its budget' }
    if ($run.stdout.EndsWith("`r") -or $run.stdout.EndsWith("`n")) { throw 'Diagnostic JSON output appended an unbudgeted newline' }

    $noLaunchDataRoot = Join-Path $fixture 'no-launch-data'
    $noLaunchLogRoot = Join-Path $noLaunchDataRoot 'User Data/no-launch-profile/WeappLog/logs'
    $null = New-Item -ItemType Directory -Path $noLaunchLogRoot -Force
    $noLaunchLog = Join-Path $noLaunchLogRoot 'update.log'
    [IO.File]::WriteAllText($noLaunchLog, '[2026-12-01 22:55:16.000+08:00][ERROR][MAIN] [updater] download failed', $utf8)
    $noLaunchRun = Invoke-Diagnostic -InstallRoot $installRoot -DataRoot $noLaunchDataRoot -Since $testSince
    if ($noLaunchRun.exitCode -ne 0) { throw "No-launch diagnostic failed: $($noLaunchRun.stderr)" }
    $noLaunchReport = $noLaunchRun.stdout | ConvertFrom-Json -ErrorAction Stop
    if ($noLaunchReport.update.launchStatus -ne 'not-observed') { throw 'An absent launch was reported as observed' }
    if ($noLaunchReport.update.status -ne 'failed-before-launch') { throw 'Updater failure was not separated from external installer failure' }
    if ($noLaunchReport.update.installState -ne 'not-observed') { throw 'A failed download produced an installation state' }
    if (@($noLaunchReport.update.events).Count -ne 1 -or $noLaunchReport.update.events[0].Kind -ne 'updater-error') { throw 'Structured updater error event was not retained' }

    $hostileDataRoot = Join-Path $fixture 'hostile-data'
    $hostileLogRoot = Join-Path $hostileDataRoot 'User Data/hostile-profile/WeappLog/logs'
    $null = New-Item -ItemType Directory -Path $hostileLogRoot -Force
    $hostileLog = Join-Path $hostileLogRoot 'update.log'
    [IO.File]::WriteAllText($hostileLog, '[access_token=fixture-event-secret][INFO] [updater] shell.openPath launched installer', $utf8)
    $hostileRun = Invoke-Diagnostic -InstallRoot $installRoot -DataRoot $hostileDataRoot -Since $testSince
    if ($hostileRun.exitCode -ne 0) { throw "Hostile-prefix diagnostic failed: $($hostileRun.stderr)" }
    if ($hostileRun.stdout.Contains('fixture-event-secret') -or $hostileRun.stdout.Contains('access_token=')) { throw 'A matched event leaked its unvalidated first field' }
    $hostileReport = $hostileRun.stdout | ConvertFrom-Json -ErrorAction Stop
    if ($hostileReport.update.status -ne 'no-update-observed' -or $hostileReport.update.launchStatus -ne 'not-observed') { throw 'An event with no valid timestamp drove current-window state' }
    if (@($hostileReport.update.events).Count -ne 1 -or $null -ne $hostileReport.update.events[0].Time) { throw 'Malformed event time was not withheld and normalized to null' }

    $staleDataRoot = Join-Path $fixture 'stale-data'
    $staleLogRoot = Join-Path $staleDataRoot 'User Data/stale-profile/WeappLog/logs'
    $null = New-Item -ItemType Directory -Path $staleLogRoot -Force
    $staleLog = Join-Path $staleLogRoot 'update.log'
    [IO.File]::WriteAllLines($staleLog, @(
        '[2020-01-01 00:00:00.000+08:00][INFO][MAIN] [updater] shell.openPath launched installer'
        '[2026-12-02 09:25:53.590+08:00][INFO][MAIN] ordinary recent restart line'
    ), $utf8)
    $staleRun = Invoke-Diagnostic -InstallRoot $installRoot -DataRoot $staleDataRoot -Since $testSince
    if ($staleRun.exitCode -ne 0) { throw "Stale-event diagnostic failed: $($staleRun.stderr)" }
    $staleReport = $staleRun.stdout | ConvertFrom-Json -ErrorAction Stop
    if ($staleReport.update.status -ne 'no-update-observed' -or $staleReport.update.launchStatus -ne 'not-observed') { throw 'An old launch event in a recently-written log drove current-window state' }

    $downloadOnlyDataRoot = Join-Path $fixture 'download-only-data'
    $downloadOnlyLogRoot = Join-Path $downloadOnlyDataRoot 'User Data/download-only-profile/WeappLog/logs'
    $null = New-Item -ItemType Directory -Path $downloadOnlyLogRoot -Force
    [IO.File]::WriteAllLines((Join-Path $downloadOnlyLogRoot 'update.log'), @(
        '[2026-12-01 22:55:10.000+08:00][INFO][MAIN] [updater] shell.openPath launched installer'
        '[2026-12-01 22:55:14.596+08:00][INFO][MAIN] [updater] final download url https://example.test/wechat_devtools_2.02.2611301_win32_x64.exe'
    ), $utf8)
    $downloadOnlyRun = Invoke-Diagnostic -InstallRoot $installRoot -DataRoot $downloadOnlyDataRoot -Since $testSince
    $downloadOnlyReport = $downloadOnlyRun.stdout | ConvertFrom-Json -ErrorAction Stop
    if ($downloadOnlyRun.exitCode -ne 0 -or $downloadOnlyReport.update.status -ne 'download-completed-launch-not-observed') { throw 'Download-only progress was mislabeled as no update observed' }

    $installOnlyDataRoot = Join-Path $fixture 'install-only-data'
    $installOnlyLogRoot = Join-Path $installOnlyDataRoot 'User Data/install-only-profile/WeappLog/logs'
    $null = New-Item -ItemType Directory -Path $installOnlyLogRoot -Force
    [IO.File]::WriteAllLines((Join-Path $installOnlyLogRoot 'update.log'), @(
        '[2026-12-01 22:55:10.000+08:00][INFO][MAIN] [updater] shell.openPath launched installer'
        '[2026-12-01 22:55:15.848+08:00][INFO][MAIN] [updater] start install'
    ), $utf8)
    $installOnlyRun = Invoke-Diagnostic -InstallRoot $installRoot -DataRoot $installOnlyDataRoot -Since $testSince
    $installOnlyReport = $installOnlyRun.stdout | ConvertFrom-Json -ErrorAction Stop
    if ($installOnlyRun.exitCode -ne 0 -or $installOnlyReport.update.status -ne 'install-started-launch-not-observed') { throw 'Install-started progress was mislabeled as no update observed' }

    $maliciousNameDataRoot = Join-Path $fixture 'malicious-name-data'
    $maliciousNameLogRoot = Join-Path $maliciousNameDataRoot 'User Data/malicious-name-profile/WeappLog/logs'
    $null = New-Item -ItemType Directory -Path $maliciousNameLogRoot -Force
    [IO.File]::WriteAllLines((Join-Path $maliciousNameLogRoot 'update.log'), @(
        '[2026-12-01 22:55:10.000+08:00][INFO][MAIN] [updater] shell.openPath launched installer'
        '[2026-12-01 22:55:14.596+08:00][INFO][MAIN] [updater] final download url https://example.test/wechat_devtools_1access_token_fixture_filename_secret_win32_x64.exe'
    ), $utf8)
    $maliciousNameRun = Invoke-Diagnostic -InstallRoot $installRoot -DataRoot $maliciousNameDataRoot -Since $testSince
    $maliciousNameReport = $maliciousNameRun.stdout | ConvertFrom-Json -ErrorAction Stop
    if ($maliciousNameRun.exitCode -ne 0) { throw "Malicious-filename diagnostic failed: $($maliciousNameRun.stderr)" }
    if ($maliciousNameRun.stdout.Contains('fixture_filename_secret') -or $maliciousNameRun.stdout.Contains('access_token')) { throw 'An installer filename leaked raw log content' }
    if ($maliciousNameReport.update.status -ne 'download-completed-launch-not-observed') { throw 'A download without a parseable installer name borrowed an older launch event' }
    if ($null -ne $maliciousNameReport.update.installer.fileName -or $null -ne $maliciousNameReport.update.installer.path) { throw 'A non-canonical installer filename was emitted' }

    $quitOnlyDataRoot = Join-Path $fixture 'quit-only-data'
    $quitOnlyLogRoot = Join-Path $quitOnlyDataRoot 'User Data/quit-only-profile/WeappLog/logs'
    $null = New-Item -ItemType Directory -Path $quitOnlyLogRoot -Force
    [IO.File]::WriteAllText((Join-Path $quitOnlyLogRoot 'update.log'), '[2026-12-01 22:55:16.461+08:00][INFO][MAIN] [updater] quit app after installer launch', $utf8)
    $quitOnlyRun = Invoke-Diagnostic -InstallRoot $installRoot -DataRoot $quitOnlyDataRoot -Since $testSince
    $quitOnlyReport = $quitOnlyRun.stdout | ConvertFrom-Json -ErrorAction Stop
    if ($quitOnlyRun.exitCode -ne 0 -or $quitOnlyReport.update.status -ne 'app-quit-scheduled-launch-not-observed') { throw 'Quit-only updater activity was mislabeled as no update observed' }

    [ordered]@{ status = 'passed'; cases = 8 } | ConvertTo-Json -Compress
}
finally {
    if (Test-Path -LiteralPath $fixture) {
        $resolved = (Resolve-Path -LiteralPath $fixture).Path
        $tempFull = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
        if (-not $resolved.StartsWith($tempFull, [StringComparison]::OrdinalIgnoreCase) -or -not ([IO.Path]::GetFileName($resolved)).StartsWith('wechat-update-diagnostic-', [StringComparison]::Ordinal)) {
            throw "Refusing to remove unexpected fixture path: $resolved"
        }
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
