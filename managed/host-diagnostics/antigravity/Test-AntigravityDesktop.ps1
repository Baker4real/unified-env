#Requires -Version 7.5
[CmdletBinding(DefaultParameterSetName='Smoke')]
param(
    [Parameter(Mandatory, ParameterSetName='Smoke')][ValidatePattern('\A[0-9a-fA-F]{64}\z')][string]$ExpectedArchiveSha256,
    [Parameter(ParameterSetName='Smoke')][string]$EvidenceRoot = 'D:/agents/run-evidence/antigravity-desktop',
    [Parameter(ParameterSetName='Smoke')][switch]$Restart,
    [Parameter(ParameterSetName='Smoke')][switch]$CheckContextViewer,
    [Parameter(Mandatory, ParameterSetName='ProcessSnapshot')][switch]$ProcessSnapshot,
    [Parameter(Mandatory, ParameterSetName='ProxySnapshot')][switch]$ProxySnapshot,
    [Parameter(ParameterSetName='ProxySnapshot')][int[]]$ProcessId,
    [Parameter(ParameterSetName='ProxySnapshot')][switch]$SkipNetwork,
    [Parameter(ParameterSetName='ProxySnapshot')][string]$LogPath,
    [Parameter(ParameterSetName='ProxySnapshot')][uri]$ControlProxy = 'http://127.0.0.1:17897'
)

$ErrorActionPreference = 'Stop'
$diagnostics = Split-Path -Parent $PSScriptRoot
. "$diagnostics/lib/AntigravityProcessIdentity.ps1"
$appRoot = 'D:\Apps\Google.Antigravity'
$app = Join-Path $appRoot 'Antigravity.exe'
$backend = Join-Path $appRoot 'resources/bin/language_server.exe'
$languageServerLog = Join-Path ([Environment]::GetFolderPath('ApplicationData')) 'Antigravity/logs/language_server.log'

function Get-WindowsHttpsProxy {
    $settings = Get-ItemProperty -LiteralPath 'HKCU:/Software/Microsoft/Windows/CurrentVersion/Internet Settings'
    if ($settings.ProxyEnable -ne 1) { return $null }
    $parts = @(([string]$settings.ProxyServer -split ';').Trim() | Where-Object { $_ })
    $https = $parts | Where-Object { $_ -match '^https\s*=' } | Select-Object -Last 1
    $value = if ($https) { ($https -split '=', 2)[1].Trim() }
        else { $parts | Where-Object { $_ -notlike '*=*' } | Select-Object -Last 1 }
    if (-not $value) { throw 'Windows has no supported manual HTTPS proxy selection.' }
    if ($value -notlike '*://*') { $value = 'http://' + $value }
    $uri = [uri]$value
    if ($uri.Scheme -notin @('http','https') -or -not $uri.IsLoopback -or $uri.UserInfo -or
        $uri.AbsolutePath -ne '/' -or $uri.Query -or $uri.Fragment) { throw 'This host smoke test requires a loopback HTTP(S) proxy.' }
    $uri
}

function Test-GoogleOAuthConnection([uri]$Proxy, [string]$NoProxy) {
    # Do not silently test the proxy when the backend would bypass it for this host.
    if ($Proxy -and $NoProxy -match '(?i)(?:^|,)\s*(?:\*|(?:\*?\.)?googleapis\.com|oauth2\.googleapis\.com)(?::443)?\s*(?:,|$)') {
        throw 'The process NO_PROXY bypasses the Google token endpoint.'
    }
    $handler = [Net.Http.HttpClientHandler]::new()
    $handler.AllowAutoRedirect = $false
    $handler.UseCookies = $false
    $handler.UseProxy = $null -ne $Proxy
    if ($Proxy) { $handler.Proxy = [Net.WebProxy]::new($Proxy) }
    $client = [Net.Http.HttpClient]::new($handler)
    $client.Timeout = [timespan]::FromSeconds(8)
    $client.MaxResponseContentBufferSize = 16KB
    $body = [Net.Http.StringContent]::new('grant_type=authorization_code', [Text.Encoding]::UTF8, 'application/x-www-form-urlencoded')
    try {
        $response = $client.PostAsync('https://oauth2.googleapis.com/token', $body).GetAwaiter().GetResult()
        try {
            $status = [int]$response.StatusCode
            if ($status -ne 400) { throw "Unexpected Google OAuth HTTP status $status." }
            $errorCode = ($response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json).error
            if ($errorCode -ne 'invalid_request') { throw 'Unexpected anonymous OAuth response.' }
            [pscustomobject]@{httpStatus=$status; oauthError='invalid_request'}
        } finally { $response.Dispose() }
    } finally { $body.Dispose(); $client.Dispose() }
}

function Get-SafeAntigravityProxy($Values) {
    $safe = [ordered]@{}
    foreach ($key in @('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY')) {
        $value = [string]$Values[$key]
        if ([string]::IsNullOrWhiteSpace($value)) { $safe[$key] = @{status='unset'}; continue }
        $uri = $null
        if (-not [Uri]::TryCreate($value,[UriKind]::Absolute,[ref]$uri) -or
            $uri.Scheme -notin @('http','https','socks','socks4','socks4a','socks5','socks5h') -or
            $uri.Host -notmatch '\A[A-Za-z0-9.\-:\[\]]+\z') {
            $safe[$key] = @{status='unparseable'}
            continue
        }
        $safe[$key] = @{status='set';scheme=$uri.Scheme;host=$uri.Host;port=$uri.Port;credentialsPresent=($uri.UserInfo.Length -gt 0)}
    }
    $noProxy = [string]$Values['NO_PROXY']
    $safe['NO_PROXY'] = @{
        isSet = (-not [string]::IsNullOrWhiteSpace($noProxy))
        googleOAuthBypassed = ($noProxy -match '(?i)(?:^|,)\s*(?:\*|(?:\*?\.)?googleapis\.com|oauth2\.googleapis\.com)(?::443)?\s*(?:,|$)')
    }
    $safe
}

function Get-OAuthProbeResult([uri]$Proxy, [string]$NoProxy, [string]$Route) {
    $proxySummary = if ($Proxy) { @{scheme=$Proxy.Scheme;host=$Proxy.Host;port=$Proxy.Port} } else { $null }
    try {
        $result = Test-GoogleOAuthConnection $Proxy $NoProxy
        [pscustomobject]@{route=$Route;proxy=$proxySummary;status='reachable';httpStatus=$result.httpStatus;oauthError=$result.oauthError}
    } catch {
        [pscustomobject]@{route=$Route;proxy=$proxySummary;status='unreachable';httpStatus=$null;oauthError=$null}
    }
}

function Get-AntigravityProxyLogSummary([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return [pscustomobject]@{status='unavailable';scannedLines=0;matchingLines=0;recent=@()}
    }
    try {
        $lines = @(Get-Content -LiteralPath $Path -Tail 200 -ErrorAction Stop)
        $matchingLines = @($lines | Where-Object { $_ -match 'oauth2\.googleapis\.com/token|failed to get load code assist response|Failed to get OAuth token' })
        $recent = @($matchingLines | Select-Object -Last 4 | ForEach-Object {
            $stamp = if ($_ -match '^(?<stamp>[A-Z]\d{4} \d{2}:\d{2}:\d{2}\.\d{6})') { $Matches.stamp } else { $null }
            $category = if ($_ -match 'connectex') { 'oauth-tcp-timeout' }
                elseif ($_ -match 'Failed to get OAuth token') { 'oauth-token-refresh-failed' }
                elseif ($_ -match 'loadCodeAssist|load code assist') { 'load-code-assist-failed' }
                else { 'oauth-related-failure' }
            [pscustomobject]@{stamp=$stamp;category=$category}
        })
        [pscustomobject]@{status='read';scannedLines=$lines.Count;matchingLines=$matchingLines.Count;recent=$recent}
    } catch {
        [pscustomobject]@{status='unavailable';scannedLines=0;matchingLines=0;recent=@()}
    }
}

if ($PSCmdlet.ParameterSetName -eq 'ProxySnapshot') {
    . "$diagnostics/lib/ProcessProxyReader.ps1"
    Initialize-ProxyReader
    if ($ProcessId -and $ProcessId.Count -gt 5) { throw 'antigravity-proxy-process-limit' }
    $targets = if ($ProcessId) {
        @(foreach ($targetId in @($ProcessId | Select-Object -Unique)) {
            Get-Process -Id $targetId -ErrorAction Stop
        })
    } else {
        $sessionId = (Get-Process -Id $PID -ErrorAction Stop).SessionId
        $main = @(Get-AntigravityObservedProcess $app $sessionId | Where-Object isDesktopMain)
        if ($main.Count -ne 1) { throw 'antigravity-proxy-main-count' }
        $rows = [Collections.Generic.List[object]]::new()
        $rows.Add((Get-Process -Id $main[0].pid -ErrorAction Stop))
        $backendRows = @(Get-CimInstance -ClassName Win32_Process -Filter "Name = 'language_server.exe' AND SessionId = $sessionId" `
            -Property ProcessId,SessionId,ExecutablePath,CreationDate -ErrorAction Stop |
            Where-Object { $_.ExecutablePath -ieq $backend } | Sort-Object CreationDate | Select-Object -First 4)
        foreach ($row in $backendRows) { $rows.Add((Get-Process -Id $row.ProcessId -ErrorAction Stop)) }
        @($rows)
    }
    if ($targets.Count -eq 0 -or $targets.Count -gt 5) { throw 'antigravity-proxy-process-count' }

    $windowsProxy = Get-WindowsHttpsProxy
    $windowsSummary = if ($windowsProxy) {
        @{enabled=$true;scheme=$windowsProxy.Scheme;host=$windowsProxy.Host;port=$windowsProxy.Port}
    } else { @{enabled=$false;scheme=$null;host=$null;port=$null} }
    $rawById = @{}
    $processRows = @(foreach ($target in $targets) {
        $row = [ordered]@{name=$target.ProcessName;pid=$target.Id;startedAtUtc=$null;environmentStatus='unavailable';proxy=$null;matchesWindowsProxy=$false}
        try {
            $startedUtc = $target.StartTime.ToUniversalTime()
            $row.startedAtUtc = $startedUtc.ToString('o')
            $values = [HostDiagnostics.ProxyReader]::ReadProxy($target.Id,$startedUtc.ToFileTimeUtc())
            $rawById[[int]$target.Id] = $values
            $row.proxy = Get-SafeAntigravityProxy $values
            $expected = if ($windowsProxy) { $windowsProxy.GetLeftPart([UriPartial]::Authority) } else { '' }
            $row.matchesWindowsProxy = ([string]$values['HTTPS_PROXY'] -ieq $expected)
            $row.environmentStatus = 'read'
        } catch { }
        [pscustomobject]$row
    })
    $primary = @($processRows | Where-Object { $_.name -eq 'language_server' -and $_.environmentStatus -eq 'read' } | Select-Object -First 1)
    if ($primary.Count -eq 0) { $primary = @($processRows | Where-Object environmentStatus -EQ 'read' | Select-Object -First 1) }
    $primaryValues = if ($primary.Count -eq 1) { $rawById[[int]$primary[0].pid] } else { $null }
    $activeProxy = $null
    $activeRaw = if ($primaryValues) { [string]$primaryValues['HTTPS_PROXY'] } else { '' }
    $activeValid = $true
    if ($activeRaw) {
        $activeValid = [Uri]::TryCreate($activeRaw,[UriKind]::Absolute,[ref]$activeProxy) -and $activeProxy.Scheme -in @('http','https')
    }
    $active = if ($SkipNetwork) {
        [pscustomobject]@{route=$(if ($activeRaw) {'proxy'} else {'direct'});proxy=$null;status='skipped';httpStatus=$null;oauthError=$null}
    } elseif (-not $primaryValues -or -not $activeValid) {
        [pscustomobject]@{route='invalid-or-unavailable';proxy=$null;status='unreachable';httpStatus=$null;oauthError=$null}
    } else {
        Get-OAuthProbeResult $activeProxy ([string]$primaryValues['NO_PROXY']) $(if ($activeProxy) {'proxy'} else {'direct'})
    }
    $control = $null
    if (-not $SkipNetwork) {
        $sameProxy = $activeProxy -and $activeProxy.GetLeftPart([UriPartial]::Authority) -ieq $ControlProxy.GetLeftPart([UriPartial]::Authority)
        $control = if ($sameProxy -and $active.status -ne 'unreachable') { $active }
            else { Get-OAuthProbeResult $ControlProxy '' 'control' }
    }
    $recommendation = if ($SkipNetwork) { 'run-network-probe' }
        elseif ($active.status -eq 'reachable') { 'none' }
        elseif ($primaryValues -and $primaryValues['NO_PROXY'] -match '(?i)(?:^|,)\s*(?:\*|(?:\*?\.)?googleapis\.com|oauth2\.googleapis\.com)(?::443)?\s*(?:,|$)') { 'remove-google-oauth-no-proxy-bypass' }
        elseif ($control -and $control.status -eq 'reachable' -and -not $windowsProxy) { 'enable-windows-proxy-and-cold-restart' }
        elseif ($control -and $control.status -eq 'reachable') { 'cold-restart-antigravity' }
        else { 'check-clash-proxy-and-current-node' }
    $status = if ($SkipNetwork -and $primaryValues) { 'partial' } elseif ($active.status -eq 'reachable') { 'healthy' } else { 'unhealthy' }
    $report = [pscustomobject]@{
        status=$status
        windowsProxy=$windowsSummary
        processes=$processRows
        oauth=@{active=$active;control=$control}
        log=$(if ($LogPath) { Get-AntigravityProxyLogSummary $LogPath } else { Get-AntigravityProxyLogSummary $languageServerLog })
        recommendation=$recommendation
    }
    $json = $report | ConvertTo-Json -Depth 8 -Compress
    if ([Text.Encoding]::UTF8.GetByteCount($json) -gt 6000) { throw 'antigravity-proxy-output-budget-exceeded' }
    $json
    if ($status -eq 'unhealthy') { exit 1 }
    return
}

if ($PSCmdlet.ParameterSetName -eq 'ProcessSnapshot') {
    $snapshot = @(Get-AntigravityProcessSnapshot -ExecutablePath $app)
    return ConvertTo-Json -InputObject $snapshot -Compress
}

. "$diagnostics/lib/ProcessProxyReader.ps1"
$archive = Join-Path $appRoot 'resources/app.asar'
$archiveHash = (Get-FileHash -LiteralPath $archive).Hash
if ($archiveHash -ine $ExpectedArchiveSha256) { throw 'Antigravity archive differs from the expected build.' }
$version = (Get-Item -LiteralPath $app).VersionInfo.ProductVersion
$shortcut = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'Google Antigravity.lnk'
$launcher = 'D:\Apps\Google.Antigravity.Local\LaunchAntigravity.exe'
$mainLog = Join-Path ([Environment]::GetFolderPath('ApplicationData')) 'Antigravity/logs/main.log'
$wslProbe = Join-Path $diagnostics 'Watch-WslLaunch.ps1'
$wslState = (& (Join-Path $diagnostics 'Get-WslState.ps1')) | ConvertFrom-Json
$wslFeature = @($wslState.windowsFeatures | Where-Object FeatureName -eq 'Microsoft-Windows-Subsystem-Linux')
if ($wslState.status -ne 'complete' -or $wslFeature.Count -ne 1 -or $wslFeature[0].State -ne 'Disabled' -or
    @($wslState.distributions).Count -ne 0 -or @($wslState.wslAppx).Count -ne 0 -or @($wslState.wslProcesses).Count -ne 0 -or
    (Test-Path -LiteralPath (Join-Path $env:ProgramFiles 'WSL/wsl.exe') -PathType Leaf) -or
    -not (Test-Path -LiteralPath (Join-Path $env:SystemRoot 'System32/wsl.exe') -PathType Leaf)) {
    throw 'The WSL installer-stub scenario requires the Windows launcher with WSL disabled and no runtime or distributions.'
}
if (-not [IO.Path]::IsPathFullyQualified($EvidenceRoot)) { throw 'Evidence requires an absolute D drive path.' }
$root = [IO.Path]::GetFullPath($EvidenceRoot)
if ([IO.Path]::GetPathRoot($root) -ine 'D:\' -or $root.Substring(2).Contains(':')) { throw 'Evidence requires an ordinary D drive path.' }
for ($parent = $root; $parent; $parent = [IO.Path]::GetDirectoryName($parent)) {
    if (Test-Path -LiteralPath $parent) {
        $item = Get-Item -LiteralPath $parent -Force
        if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Evidence path contains a file or reparse point.'
        }
    }
}
$run = Join-Path $root ([guid]::NewGuid().ToString('N'))
$watchDirectory = Join-Path $run 'wsl-launches'

$proxy = Get-WindowsHttpsProxy
$owner = [guid]::NewGuid().ToString('N')
$ownerHash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($owner))).ToLowerInvariant()
$watch = Start-ThreadJob -ArgumentList $wslProbe, $watchDirectory, $owner -ScriptBlock {
    param($probe, $outputDirectory, $proof)
    $env:DSH_WSL_WATCH_OWNER_TOKEN = $proof
    try { & $probe -EvidenceDirectory $outputDirectory -DurationSeconds 18 -PollMilliseconds 125 }
    finally { Remove-Item Env:DSH_WSL_WATCH_OWNER_TOKEN -ErrorAction SilentlyContinue }
}
try {
    $monitorLog = Join-Path $watchDirectory 'events.jsonl'
    $watchDeadline = [datetime]::UtcNow.AddSeconds(7)
    while (-not [IO.File]::Exists($monitorLog) -and $watch.State -notin @('Failed','Completed') -and [datetime]::UtcNow -lt $watchDeadline) {
        Start-Sleep -Milliseconds 120
    }
    if (-not [IO.File]::Exists($monitorLog)) { throw 'WSL launch monitor did not become ready.' }
    $mode = if ($Restart) { 'Restart' } else { 'Open' }
    $window = & (Join-Path $diagnostics 'Open-DesktopShortcut.ps1') -Mode $mode -ShortcutPath $shortcut -ExpectedTarget $launcher -ExecutablePath $app -TimeoutSeconds 12
    if ($window.status -ne 'ready') { throw 'A fresh Antigravity process is required. Use Restart for an authorized open instance.' }
    $appProcess = Get-Process -Id $window.processId
    $created = $appProcess.StartTime.ToUniversalTime()
    if ($appProcess.Path -ine $app -or $created -ne ([datetimeoffset]$window.startedAt).UtcDateTime) {
        throw 'The Antigravity process identity changed after launch.'
    }
    $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $($appProcess.Id) AND Name = 'language_server.exe'" `
        -Property ProcessId, SessionId, ExecutablePath, CreationDate |
        Where-Object { $_.SessionId -eq $appProcess.SessionId -and $_.ExecutablePath -ieq $backend -and $_.CreationDate.ToUniversalTime() -ge $created })
    if ($children.Count -ne 1) { throw 'The fresh application did not start its Windows login backend.' }
    $backendProcess = Get-Process -Id $children[0].ProcessId
    Initialize-ProxyReader
    foreach ($process in @($appProcess, $backendProcess)) {
        $values = [HostDiagnostics.ProxyReader]::ReadProxy($process.Id, $process.StartTime.ToFileTimeUtc())
        if ([string]$values['HTTPS_PROXY'] -ine $(if ($proxy) { $proxy.GetLeftPart([UriPartial]::Authority) } else { '' })) {
            throw 'The new desktop processes did not inherit the active Windows HTTPS proxy.'
        }
    }
    $oauth = Test-GoogleOAuthConnection $proxy ([string]$values['NO_PROXY'])
    if ((Get-WindowsHttpsProxy) -ne $proxy) { throw 'Windows proxy selection changed during the check.' }
    if (-not (Wait-Job -Job $watch -Timeout 24)) { throw 'WSL launch monitoring did not finish.' }
    $monitor = Receive-Job -Job $watch -ErrorAction Stop | ConvertFrom-Json
    if ($monitor.status -ne 'complete' -or $monitor.ownerTokenSha256 -cne $ownerHash -or $monitor.eventCount -ne 0 -or
        ([datetime]$monitor.endedAt).ToUniversalTime() -lt $created.AddSeconds(3)) {
        throw 'A WSL launch was seen or the post-launch observation window was incomplete.'
    }
    $log = Get-Item -LiteralPath $mainLog
    if ($log.LastWriteTimeUtc -lt $created) { throw 'Antigravity did not produce a fresh startup log.' }
    $recentWslErrors = @(foreach ($line in Get-Content -LiteralPath $mainLog -Tail 300) {
        if ($line -match '^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})\].*(Failed to list WSL distros|wsl\.exe --list --verbose)') {
            if ([datetime]::ParseExact($Matches[1], 'yyyy-MM-dd HH:mm:ss.fff', [Globalization.CultureInfo]::InvariantCulture).ToUniversalTime() -ge $created.AddMilliseconds(-1)) { 1 }
        }
    })
    if ($recentWslErrors.Count -ne 0) { throw 'The fresh Antigravity log records a WSL probe failure.' }
    $appProcess.Refresh()
    if ((Get-FileHash -LiteralPath $archive).Hash -ine $archiveHash -or $appProcess.HasExited -or
        $appProcess.MainWindowHandle -eq 0 -or -not $appProcess.Responding -or $backendProcess.HasExited) {
        throw 'Antigravity lost its window or backend, or its archive changed during verification.'
    }
    $quotaHealth = $null
    if ($CheckContextViewer) {
        $quotaProbe = Join-Path $PSScriptRoot 'Get-AntigravityQuotaHealth.cjs'
        $quotaDeadline = [datetime]::UtcNow.AddSeconds(15)
        do {
            $probeRaw = & node $quotaProbe 2>&1
            $probeExit = $LASTEXITCODE
            $probeText = ($probeRaw | Out-String).Trim()
            if ($probeText) {
                try { $quotaHealth = $probeText | ConvertFrom-Json } catch { $quotaHealth = $null }
            }
            if ($probeExit -eq 0 -and $null -ne $quotaHealth -and $quotaHealth.ok) { break }
            Start-Sleep -Milliseconds 500
        } while ([datetime]::UtcNow -lt $quotaDeadline)
        if ($null -eq $quotaHealth -or -not $quotaHealth.ok) {
            $errDetail = if ($quotaHealth -and $quotaHealth.accounts -and $quotaHealth.accounts.lastQuotaError) {
                $quotaHealth.accounts.lastQuotaError
            } else { 'backend-or-accounts-unhealthy' }
            throw "Context Viewer quota health check failed: $errDetail"
        }
    }
    $report = [pscustomobject]@{
        status='passed'; version=$version; archiveSha256=$archiveHash; shortcut=$shortcut
        appPid=$appProcess.Id; backendPid=$backendProcess.Id; launchUtc=$created.ToString('o')
        proxyPort=$(if ($proxy) { $proxy.Port } else { $null }); oauth=$oauth
        wslStartsObserved=0; wslStartupErrors=0; monitorStartedUtc=$monitor.startedAt; monitorEndedUtc=$monitor.endedAt
        contextViewerQuota=$quotaHealth
        processState='running_handed_off'; evidenceDirectory=$run
    }
    $json = $report | ConvertTo-Json -Depth 4
    [IO.File]::WriteAllText((Join-Path $run 'result.json'), $json)
    $json
} finally {
    if ($watch.State -notin @('Completed','Failed','Stopped')) { Stop-Job -Job $watch }
    Remove-Job -Job $watch
}
