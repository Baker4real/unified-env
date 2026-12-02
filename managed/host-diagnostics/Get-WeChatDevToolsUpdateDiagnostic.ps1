#Requires -Version 7.4
<#
.SYNOPSIS
Reads WeChat DevTools updater evidence without reading login state or dumping logs.
.DESCRIPTION
Returns one bounded JSON object. InstallRoot and DataRoot are explicit inputs.
The updater log proves download and shell.openPath launch only. A separate NSIS
installer owns later UI, exit and write evidence; externalInstallerError remains
not-captured unless a separate installer record is supplied to another tool.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$InstallRoot,
    [Parameter(Mandatory)][string]$DataRoot,
    [datetime]$Since = (Get-Date).AddHours(-24)
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$utf8 = [Text.UTF8Encoding]::new($false)
$errors = [System.Collections.Generic.List[object]]::new()
$sinceOffset = [datetimeoffset]::new($Since)

function Get-LogTime([string]$Line) {
    $match = [regex]::Match($Line, '^\[(?<time>[^\]]{1,64})\]')
    if (-not $match.Success) { return $null }
    $parsed = [datetimeoffset]::MinValue
    $valid = [datetimeoffset]::TryParseExact(
        $match.Groups['time'].Value,
        'yyyy-MM-dd HH:mm:ss.fffzzz',
        [Globalization.CultureInfo]::InvariantCulture,
        [Globalization.DateTimeStyles]::None,
        [ref]$parsed
    )
    if ($valid) { return $parsed }
    return $null
}

$installItem = Get-Item -LiteralPath $InstallRoot -Force -ErrorAction Stop
$packagePath = Join-Path $installItem.FullName 'resources/app.asar.unpacked/package.json'
if (-not (Test-Path -LiteralPath $packagePath -PathType Leaf)) { throw "WeChat DevTools package manifest is missing: $packagePath" }
$package = [IO.File]::ReadAllText($packagePath) | ConvertFrom-Json -ErrorAction Stop
$installFiles = @(Get-ChildItem -LiteralPath $installItem.FullName -File -Recurse -Force -ErrorAction Stop)
$recentInstallFiles = @($installFiles | Where-Object { $_.LastWriteTime -ge $Since })
$latestInstallWrite = $installFiles | Sort-Object LastWriteTime -Descending | Select-Object -First 1

$dataItem = Get-Item -LiteralPath $DataRoot -Force -ErrorAction Stop
$userDataRoot = Join-Path $dataItem.FullName 'User Data'
$profileRoots = @(Get-ChildItem -LiteralPath $userDataRoot -Directory -Force -ErrorAction Stop)
$profileLogs = @(
    foreach ($profileRoot in $profileRoots) {
        $logRoot = Join-Path $profileRoot.FullName 'WeappLog/logs'
        if (-not (Test-Path -LiteralPath $logRoot -PathType Container)) { continue }
        $recentLogs = @(Get-ChildItem -LiteralPath $logRoot -File -Filter '*.log' -Force -ErrorAction Stop |
            Where-Object { $_.LastWriteTime -ge $Since -and $_.Length -gt 0 } |
            Sort-Object LastWriteTime -Descending | Select-Object -First 3)
        foreach ($log in $recentLogs) {
            [pscustomobject]@{ ProfileRoot = $profileRoot.FullName; Log = $log }
        }
    }
)
$selectedLogs = @($profileLogs | Sort-Object { $_.Log.LastWriteTime } -Descending | Select-Object -First 6)

$events = [System.Collections.Generic.List[object]]::new()
$markers = @(
    [pscustomobject]@{ Needle = '[updater] final download url'; Kind = 'download-completed' },
    [pscustomobject]@{ Needle = '[updater] start install'; Kind = 'install-started' },
    [pscustomobject]@{ Needle = '[updater] shell.openPath launched installer'; Kind = 'installer-launched' },
    [pscustomobject]@{ Needle = '[updater] quit app after installer launch'; Kind = 'app-quit-scheduled' }
)
foreach ($selected in $selectedLogs) {
    $stream = $null
    $reader = $null
    try {
        $stream = [IO.FileStream]::new($selected.Log.FullName, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete)
        $reader = [IO.StreamReader]::new($stream, $utf8, $true, 4096, $true)
        $lineNumber = 0
        while ($null -ne ($line = $reader.ReadLine())) {
            $lineNumber++
            if ($line.IndexOf('[updater]', [StringComparison]::OrdinalIgnoreCase) -lt 0) { continue }
            $matched = $false
            foreach ($marker in $markers) {
                if ($line.IndexOf($marker.Needle, [StringComparison]::OrdinalIgnoreCase) -lt 0) { continue }
                $timeValue = Get-LogTime $line
                $inWindow = $null -ne $timeValue -and $timeValue -ge $sinceOffset
                $installerName = $null
                $installerVersion = $null
                $installerPath = $null
                if ($marker.Kind -eq 'download-completed') {
                    $nameMatch = [regex]::Match($line, '(?i)(?<![A-Za-z0-9._-])wechat_devtools_(?<version>\d+(?:\.\d+){2})_win32_x64\.exe(?![A-Za-z0-9._-])')
                    if ($nameMatch.Success) {
                        $installerName = $nameMatch.Value
                        $installerVersion = $nameMatch.Groups['version'].Value
                        $installerPath = Join-Path (Join-Path $selected.ProfileRoot 'WeappCache/WeappApplication') $installerName
                    }
                }
                $events.Add([pscustomobject]@{
                    Kind = $marker.Kind
                    Time = if ($null -eq $timeValue) { $null } else { $timeValue.ToString('o') }
                    TimeValue = $timeValue
                    InWindow = $inWindow
                    LogPath = $selected.Log.FullName
                    Line = $lineNumber
                    InstallerPath = $installerPath
                    InstallerFileName = $installerName
                    InstallerVersion = $installerVersion
                })
                $matched = $true
                break
            }
            if (-not $matched -and ($line.IndexOf('fail', [StringComparison]::OrdinalIgnoreCase) -ge 0 -or $line.IndexOf('error', [StringComparison]::OrdinalIgnoreCase) -ge 0)) {
                $timeValue = Get-LogTime $line
                $inWindow = $null -ne $timeValue -and $timeValue -ge $sinceOffset
                $events.Add([pscustomobject]@{
                    Kind = 'updater-error'
                    Time = if ($null -eq $timeValue) { $null } else { $timeValue.ToString('o') }
                    TimeValue = $timeValue
                    InWindow = $inWindow
                    LogPath = $selected.Log.FullName
                    Line = $lineNumber
                })
            }
        }
    }
    catch {
        $errors.Add([pscustomobject]@{ Area = 'log'; Path = $selected.Log.FullName; Type = $_.Exception.GetType().Name })
    }
    finally {
        if ($null -ne $reader) { $reader.Dispose() }
        elseif ($null -ne $stream) { $stream.Dispose() }
    }
}

$stateEvents = @($events | Where-Object { $_.InWindow } | Sort-Object { $_.TimeValue })
$downloadEvent = @($stateEvents | Where-Object Kind -eq 'download-completed') | Select-Object -Last 1
$installer = $null
if ($null -ne $downloadEvent) {
    $installerPath = $downloadEvent.InstallerPath
    $exists = -not [string]::IsNullOrEmpty($installerPath) -and (Test-Path -LiteralPath $installerPath -PathType Leaf)
    $installer = [ordered]@{
        path = $installerPath
        fileName = $downloadEvent.InstallerFileName
        version = $downloadEvent.InstallerVersion
        exists = $exists
        length = $null
        creationTime = $null
        lastWriteTime = $null
        signatureStatus = 'not-captured'
        sha256 = $null
    }
    if ($exists) {
        $installerFile = Get-Item -LiteralPath $installerPath -Force -ErrorAction Stop
        $installer['length'] = $installerFile.Length
        $installer['creationTime'] = $installerFile.CreationTime.ToString('o')
        $installer['lastWriteTime'] = $installerFile.LastWriteTime.ToString('o')
        $installer['sha256'] = (Get-FileHash -LiteralPath $installerFile.FullName -Algorithm SHA256 -ErrorAction Stop).Hash
        try {
            $signature = Get-AuthenticodeSignature -LiteralPath $installerFile.FullName -ErrorAction Stop
            $installer['signatureStatus'] = [string]$signature.Status
        }
        catch {
            $installer['signatureStatus'] = 'unavailable'
            $errors.Add([pscustomobject]@{ Area = 'signature'; Path = $installerFile.FullName; Type = $_.Exception.GetType().Name })
        }
    }
}

$attemptAnchor = @($stateEvents | Where-Object { $_.Kind -in @('download-completed', 'install-started') }) | Select-Object -Last 1
$launchEvents = @($stateEvents | Where-Object Kind -eq 'installer-launched')
$errorEvents = @($stateEvents | Where-Object Kind -eq 'updater-error')
if ($null -ne $attemptAnchor) {
    $launchEvents = @($launchEvents | Where-Object { $_.TimeValue -ge $attemptAnchor.TimeValue })
    $errorEvents = @($errorEvents | Where-Object { $_.TimeValue -ge $attemptAnchor.TimeValue })
}
$launchObserved = $launchEvents.Count -gt 0
$updaterErrorObserved = $errorEvents.Count -gt 0
$installState = 'not-observed'
if ($null -ne $installer) {
    $installState = if ($installer['exists'] -and $installer['version'] -eq [string]$package.version) { 'version-matches' } else { 'not-confirmed' }
}
$updateStatus = if ($launchObserved -and $installState -eq 'version-matches') {
    'launch-succeeded-version-matches'
}
elseif ($launchObserved) {
    'launch-succeeded-install-not-confirmed'
}
elseif ($updaterErrorObserved) {
    'failed-before-launch'
}
elseif ($null -ne $attemptAnchor -and $attemptAnchor.Kind -eq 'install-started') {
    'install-started-launch-not-observed'
}
elseif ($null -ne $attemptAnchor -and $attemptAnchor.Kind -eq 'download-completed') {
    'download-completed-launch-not-observed'
}
elseif (@($stateEvents | Where-Object Kind -eq 'app-quit-scheduled').Count -gt 0) {
    'app-quit-scheduled-launch-not-observed'
}
else {
    'no-update-observed'
}
$result = [ordered]@{
    status = if ($errors.Count -eq 0) { 'ok' } else { 'incomplete' }
    observedAt = (Get-Date).ToString('o')
    install = [ordered]@{
        root = $installItem.FullName
        version = [string]$package.version
        recentWriteCount = $recentInstallFiles.Count
        latestWriteTime = if ($null -ne $latestInstallWrite) { $latestInstallWrite.LastWriteTime.ToString('o') } else { $null }
    }
    data = [ordered]@{
        root = $dataItem.FullName
        linkType = [string]$dataItem.LinkType
        target = @($dataItem.Target)
    }
    latestLogs = @($selectedLogs | ForEach-Object {
        [pscustomobject]@{ Path = $_.Log.FullName; Length = $_.Log.Length; LastWriteTime = $_.Log.LastWriteTime.ToString('o') }
    })
    update = [ordered]@{
        status = $updateStatus
        launchStatus = if ($launchObserved) { 'succeeded' } else { 'not-observed' }
        installState = $installState
        externalInstallerError = 'not-captured'
        installer = $installer
        events = @($events | Sort-Object { $_.TimeValue } | Select-Object -Last 40 | Select-Object Kind, Time, InWindow, LogPath, Line)
    }
    errors = @($errors | Select-Object -First 20)
}
$json = $result | ConvertTo-Json -Depth 8 -Compress
if ($utf8.GetByteCount($json) -gt 30000) { throw 'Diagnostic JSON exceeded the 30000-byte output budget' }
$global:LASTEXITCODE = 0
[Console]::Out.Write($json)
