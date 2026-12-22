#requires -Version 7.4
[CmdletBinding()]
param(
    [ValidateCount(1, 16)]
    [ValidateNotNullOrEmpty()]
    [string[]]$TargetHost = @('minmin-guai-office', 'zi-xi-shi'),
    [string]$LogPath,
    [switch]$Json
)
$ErrorActionPreference = 'Stop'
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8

function Invoke-TailscaleProcess {
    param(
        [Parameter(Mandatory)][string[]]$Arguments,
        [int]$TimeoutMilliseconds = 8000
    )
    $tailscale = Get-Command tailscale -CommandType Application -ErrorAction Stop | Select-Object -First 1
    $psi = [Diagnostics.ProcessStartInfo]::new($tailscale.Source)
    foreach ($argument in $Arguments) { $psi.ArgumentList.Add($argument) }
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = $utf8
    $psi.StandardErrorEncoding = $utf8
    $process = [Diagnostics.Process]::Start($psi)
    try {
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        $timedOut = -not $process.WaitForExit($TimeoutMilliseconds)
        if ($timedOut) { $process.Kill($true) }
        $process.WaitForExit()
        [pscustomobject]@{
            exitCode = [int]$process.ExitCode
            stdout = $stdout.GetAwaiter().GetResult()
            stderr = $stderr.GetAwaiter().GetResult()
            timedOut = $timedOut
        }
    } finally {
        $process.Dispose()
    }
}

function Test-PingPong {
    param([Parameter(Mandatory)][object]$Ping)
    $text = [string]$Ping.stdout
    $pong = $text -match 'pong from'
    $connectionType = if (-not $pong) { 'unreachable' } elseif ($text -match 'via DERP' -or $text -match 'direct connection not established') { 'relay' } else { 'direct' }
    [pscustomobject]@{
        exitCode = $Ping.exitCode
        pong = [bool]$pong
        available = [bool]$pong
        connectionType = $connectionType
        directEstablished = $pong -and $connectionType -eq 'direct'
    }
}

function Find-TailscalePeer {
    param(
        [Parameter(Mandatory)][object]$Status,
        [Parameter(Mandatory)][string]$Name
    )
    if ($null -eq $Status.Peer) { return $null }
    foreach ($property in $Status.Peer.PSObject.Properties) {
        $peer = $property.Value
        $dnsName = ([string]$peer.DNSName).TrimEnd('.')
        $dnsHostName = if ($dnsName.Contains('.')) { $dnsName.Substring(0, $dnsName.IndexOf('.')) } else { $dnsName }
        if ($Name -ieq [string]$peer.HostName -or $Name -ieq $dnsName -or $Name -ieq $dnsHostName) { return $peer }
    }
    return $null
}

function Test-LoopbackProxyUrl {
    param([string]$Value)
    $uri = $null
    if (-not [Uri]::TryCreate($Value, [UriKind]::Absolute, [ref]$uri)) { return $false }
    return $uri.IsLoopback -and $uri.Scheme -in @('http', 'https', 'socks5', 'socks5h') -and
        [string]::IsNullOrEmpty($uri.UserInfo) -and [string]::IsNullOrEmpty($uri.Query) -and [string]::IsNullOrEmpty($uri.Fragment)
}

function Get-ServiceProxyEnvironment {
    $result = [ordered]@{ status = 'unavailable'; proxies = @() }
    try {
        $service = Get-ItemProperty -LiteralPath 'HKLM:/SYSTEM/CurrentControlSet/Services/Tailscale' -Name Environment -ErrorAction Stop
        $proxies = [Collections.Generic.List[object]]::new()
        foreach ($entry in @($service.Environment)) {
            $text = [string]$entry
            $separator = $text.IndexOf('=')
            if ($separator -le 0) { continue }
            $name = $text.Substring(0, $separator)
            if ($name -notin @('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy')) { continue }
            $value = $text.Substring($separator + 1)
            $projection = if (Test-LoopbackProxyUrl $value) { $value } else { '<set>' }
            $proxies.Add([pscustomobject]@{ name = $name; value = $projection })
            if ($proxies.Count -eq 12) { break }
        }
        $result.status = 'read'
        $result.proxies = @($proxies)
    } catch [Management.Automation.ItemNotFoundException] {
        $result.status = 'not-found'
    } catch {
        $result.status = 'unavailable'
    }
    [pscustomobject]$result
}

function Protect-LogExcerpt {
    param([string]$Line)
    $text = [regex]::Replace($Line, '(?i)tskey-[A-Za-z0-9_-]+', '<redacted>')
    $text = [regex]::Replace($text, '(?i)(bearer\s+)[^\s,;]+', '$1<redacted>')
    $text = [regex]::Replace($text, '(?i)((?:token|secret|password|passwd|api[_-]?key|auth[_-]?key|private[_-]?key|node[_-]?key|machine[_-]?key)\s*[=:]\s*)[^\s,;]+', '$1<redacted>')
    if ($text.Length -gt 240) { return $text.Substring(0, 240) }
    return $text
}

function Get-LogTimestamp {
    param([string]$Line)
    if ($Line -match '^(?<time>\d{4}[-/]\d{2}[-/]\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)') { return $Matches.time }
    return $null
}

function New-EmptyLogReport([string]$Path, [string]$Status) {
    [pscustomobject][ordered]@{
        logPath = $Path
        logStatus = $Status
        derpEofCount = $null
        handshakeFailureCount = $null
        firstErrorTime = $null
        lastErrorTime = $null
        scannedBytes = 0
        scannedLines = 0
        scanTruncated = $false
        excerpts = @()
    }
}

function Read-TailscaleLog {
    param([string]$RequestedPath)
    $selectedPath = $RequestedPath
    if ([string]::IsNullOrWhiteSpace($selectedPath)) {
        try {
            $latest = Get-ChildItem -LiteralPath 'C:/ProgramData/Tailscale/Logs' -File -ErrorAction Stop |
                Sort-Object LastWriteTime -Descending | Select-Object -First 1
            if ($null -eq $latest) { return New-EmptyLogReport $null 'not-found' }
            $selectedPath = $latest.FullName
        } catch [Management.Automation.ItemNotFoundException] {
            return New-EmptyLogReport $null 'not-found'
        } catch {
            return New-EmptyLogReport $null 'unavailable'
        }
    }
    if (-not (Test-Path -LiteralPath $selectedPath -PathType Leaf)) {
        $status = if (Test-Path -LiteralPath $selectedPath) { 'unreadable' } else { 'not-found' }
        return New-EmptyLogReport $selectedPath $status
    }
    try {
        $stream = [IO.FileStream]::new($selectedPath, [IO.FileMode]::Open, [IO.FileAccess]::Read, ([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
        try {
            $length = $stream.Length
            $offset = [Math]::Max(0, $length - 1048576)
            $stream.Position = $offset
            $reader = [IO.StreamReader]::new($stream, $utf8, $true, 4096, $true)
            try { $text = $reader.ReadToEnd() } finally { $reader.Dispose() }
        } finally {
            $stream.Dispose()
        }
    } catch {
        return New-EmptyLogReport $selectedPath 'unreadable'
    }

    $lines = if ($text.Length -eq 0) { @() } else { @($text -split '\r\n|\n|\r') }
    if ($offset -gt 0 -and $lines.Count -gt 0) { $lines = @($lines | Select-Object -Skip 1) }
    $lineTruncated = $false
    if ($lines.Count -gt 4000) {
        $start = $lines.Count - 4000
        $lines = @($lines[$start..($lines.Count - 1)])
        $lineTruncated = $true
    }
    $derpEofCount = 0
    $handshakeFailureCount = 0
    $firstErrorTime = $null
    $lastErrorTime = $null
    $excerpts = [Collections.Generic.List[string]]::new()
    foreach ($line in $lines) {
        $derpEof = $line -match '(?i)\bderp\b.*\beof\b'
        $handshakeFailure = $line -match '(?i)handshake.*(?:failure|failed|fail|did not complete)\b'
        if (-not $derpEof -and -not $handshakeFailure) { continue }
        if ($derpEof) { $derpEofCount++ }
        if ($handshakeFailure) { $handshakeFailureCount++ }
        $timestamp = Get-LogTimestamp $line
        if ($null -ne $timestamp) {
            if ($null -eq $firstErrorTime) { $firstErrorTime = $timestamp }
            $lastErrorTime = $timestamp
        }
        if ($excerpts.Count -lt 8) { $excerpts.Add((Protect-LogExcerpt $line)) }
    }
    [pscustomobject][ordered]@{
        logPath = $selectedPath
        logStatus = 'read'
        derpEofCount = $derpEofCount
        handshakeFailureCount = $handshakeFailureCount
        firstErrorTime = $firstErrorTime
        lastErrorTime = $lastErrorTime
        scannedBytes = [long]($length - $offset)
        scannedLines = $lines.Count
        scanTruncated = $offset -gt 0 -or $lineTruncated
        excerpts = @($excerpts)
    }
}

$statusResult = $null
$statusJson = $null
$statusState = 'unavailable'
try {
    $statusResult = Invoke-TailscaleProcess -Arguments @('status', '--json')
    if ($statusResult.exitCode -eq 0) {
        $statusJson = ConvertFrom-Json $statusResult.stdout -ErrorAction Stop
        $statusState = 'read'
    }
} catch {
    $statusState = 'unavailable'
}

$peers = [Collections.Generic.List[object]]::new()
foreach ($target in $TargetHost) {
    $peer = if ($null -ne $statusJson) { Find-TailscalePeer -Status $statusJson -Name $target } else { $null }
    try {
        $pingResult = Invoke-TailscaleProcess -Arguments @('ping', '--c', '1', '--timeout', '3s', $target)
        $ping = Test-PingPong $pingResult
    } catch {
        $ping = [pscustomobject]@{ exitCode = $null; pong = $false; available = $false; connectionType = 'unreachable'; directEstablished = $false }
    }
    $peerStatus = if ($null -ne $peer) { 'ok' } elseif ($statusState -eq 'read') { 'not-found' } else { 'unavailable' }
    $peers.Add([pscustomobject][ordered]@{
        targetHost = $target
        status = $peerStatus
        online = if ($null -ne $peer) { [bool]$peer.Online } else { $null }
        active = if ($null -ne $peer) { [bool]$peer.Active } else { $null }
        relay = if ($null -ne $peer) { $peer.Relay } else { $null }
        curAddr = if ($null -ne $peer) { $peer.CurAddr } else { $null }
        lastHandshake = if ($null -ne $peer) { $peer.LastHandshake } else { $null }
        rx = if ($null -ne $peer) { $peer.RxBytes } else { $null }
        tx = if ($null -ne $peer) { $peer.TxBytes } else { $null }
        ping = $ping
    })
}

[ordered]@{
    status = 'completed'
    statusCollection = [ordered]@{ status = $statusState; exitCode = if ($null -ne $statusResult) { $statusResult.exitCode } else { $null } }
    peers = @($peers)
    serviceEnvironment = Get-ServiceProxyEnvironment
    log = Read-TailscaleLog -RequestedPath $LogPath
} | ConvertTo-Json -Depth 8 -Compress
