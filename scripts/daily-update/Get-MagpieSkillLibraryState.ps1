[CmdletBinding()]
param(
    [string]$LibraryPath = 'D:/UserData/.config/magpie/library.json',
    [string]$LibrarySkillsDir = 'D:/UserData/.config/magpie/library/skills',
    [string]$ActiveRoot = 'D:/agents/skills-manager/skills',
    [switch]$Json
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

$processes = @(
    Get-Process |
        Where-Object { $_.ProcessName -in @('magpie', 'magpie-bun') } |
        ForEach-Object { [ordered]@{ name = $_.ProcessName; pid = $_.Id; status = 'running' } }
)

$library = [ordered]@{
    status = 'missing'
    active_skill_count = 0
    system_skill_count = $null
    registered_skill_count = 0
    duplicate_registrations = @()
    stale_registrations = @()
    host_scoped_registrations = @()
    missing_in_library = @()
    broken_library_links = @()
    applied_hosts = @()
}

if (Test-Path -LiteralPath $LibraryPath -PathType Leaf) {
    try {
        if ((Get-Item -LiteralPath $LibraryPath -Force).Length -gt 8388608) {
            throw 'Oversized library.json.'
        }
        $rawText = [IO.File]::ReadAllText($LibraryPath, [Text.Encoding]::UTF8)
        if ([string]::IsNullOrWhiteSpace($rawText)) {
            throw 'Empty library.json.'
        }
        $doc = $rawText | ConvertFrom-Json
        if ($null -eq $doc) {
            throw 'Null library document.'
        }
        $skillsProp = $doc.PSObject.Properties['skills']
        if ($null -eq $skillsProp -or $null -eq $skillsProp.Value -or $skillsProp.Value -is [string]) {
            throw 'Missing skills array.'
        }
        # Project only skill names and applied host keys; never inspect mcp credentials.
        $registeredSet = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
        $duplicates = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
        $hostScopedSet = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
        $userHomeRoot = [Environment]::GetFolderPath('UserProfile')
        $hostSkillRoots = @{
            dsh = @(Join-Path $userHomeRoot '.dsh\skills')
            claude = @(Join-Path $userHomeRoot '.claude\skills')
            antigravity = @((Join-Path $userHomeRoot '.gemini\config\skills'), (Join-Path $userHomeRoot '.gemini\antigravity\skills'))
        }
        foreach ($entry in @($skillsProp.Value)) {
            if ($null -eq $entry) { throw 'Null skill entry.' }
            $entryName = [string]($entry.PSObject.Properties['name']?.Value)
            if ([string]::IsNullOrWhiteSpace($entryName)) { throw 'Skill entry missing name.' }
            if (-not $registeredSet.Add($entryName)) { [void]$duplicates.Add($entryName) }
            $agentsProp = $entry.PSObject.Properties['agents']
            $entryAgents = @(if ($null -ne $agentsProp -and $null -ne $agentsProp.Value) {
                $agentsProp.Value | Where-Object { $_ -is [string] -and -not [string]::IsNullOrWhiteSpace($_) }
            })
            $homeProp = $entry.PSObject.Properties['home']
            $homeDir = if ($null -ne $homeProp -and $null -ne $homeProp.Value) {
                $dirProp = $homeProp.Value.PSObject.Properties['dir']
                if ($null -ne $dirProp -and $null -ne $dirProp.Value) { [string]$dirProp.Value } else { '' }
            } else { '' }
            if ($entryAgents.Count -eq 1 -and -not [string]::IsNullOrWhiteSpace($homeDir) -and $hostSkillRoots.ContainsKey($entryAgents[0])) {
                $allowedRoots = $hostSkillRoots[$entryAgents[0]]
                $matchedHostRoot = $false
                foreach ($root in $allowedRoots) {
                    $expectedDir = Join-Path $root $entryName
                    if ($homeDir.TrimEnd('\','/').Equals($expectedDir.TrimEnd('\','/'), [StringComparison]::OrdinalIgnoreCase) -and
                        (Test-Path -LiteralPath (Join-Path $expectedDir 'SKILL.md') -PathType Leaf)) {
                        $matchedHostRoot = $true
                        break
                    }
                }
                if ($matchedHostRoot) { [void]$hostScopedSet.Add($entryName) }
            }
        }

        $appliedProp = $doc.PSObject.Properties['applied']
        $appliedHosts = @(if ($null -ne $appliedProp -and $null -ne $appliedProp.Value) {
            $appliedProp.Value.PSObject.Properties | ForEach-Object { $_.Name } | Sort-Object
        })

        if (-not (Test-Path -LiteralPath $ActiveRoot -PathType Container)) {
            throw 'Missing active root.'
        }
        $activeNames = @(
            Get-ChildItem -LiteralPath $ActiveRoot -Directory -Force |
                Where-Object {
                    -not $_.Name.StartsWith('.') -and
                    $_.Name -ne '_disabled-duplicates' -and
                    (Test-Path -LiteralPath (Join-Path $_.FullName 'SKILL.md') -PathType Leaf)
                } |
                ForEach-Object { $_.Name } |
                Sort-Object
        )

        # System skills come from their host, not the Magpie registration set.
        $systemRoot = Join-Path $ActiveRoot '.system'
        $library.system_skill_count = @(if (Test-Path -LiteralPath $systemRoot -PathType Container) {
            Get-ChildItem -LiteralPath $systemRoot -Directory -Force | Where-Object {
                Test-Path -LiteralPath (Join-Path $_.FullName 'SKILL.md') -PathType Leaf
            }
        }).Count
        $hostScoped = @($registeredSet | Where-Object { $_ -notin $activeNames -and $hostScopedSet.Contains($_) } | Sort-Object)
        $stale = @($registeredSet | Where-Object { $_ -notin $activeNames -and -not $hostScopedSet.Contains($_) } | Sort-Object)
        $missingInLib = @(foreach ($skillName in $activeNames) {
            if (-not $registeredSet.Contains($skillName)) { $skillName }
        })

        $brokenLinks = @(
            @(foreach ($skillName in $registeredSet) {
                $libEntryPath = Join-Path $LibrarySkillsDir $skillName
                $skillMdPath = Join-Path $libEntryPath 'SKILL.md'
                if (-not (Test-Path -LiteralPath $libEntryPath -PathType Container) -or
                    -not (Test-Path -LiteralPath $skillMdPath -PathType Leaf)) {
                    $skillName
                }
            }) | Sort-Object
        )

        $library.active_skill_count = $activeNames.Count
        $library.registered_skill_count = $registeredSet.Count
        $library.duplicate_registrations = @($duplicates | Sort-Object | Select-Object -First 20)
        $library.stale_registrations = @($stale | Select-Object -First 20)
        $library.host_scoped_registrations = @($hostScoped | Select-Object -First 20)
        $library.missing_in_library = @($missingInLib | Select-Object -First 20)
        $library.broken_library_links = @($brokenLinks | Select-Object -First 20)
        $library.applied_hosts = $appliedHosts
        $library.status = if ($missingInLib.Count + $brokenLinks.Count + $duplicates.Count + $stale.Count -eq 0) {
            'ok'
        } else { 'drift' }
    } catch {
        $library.status = 'unreadable-or-invalid'
    }
}

[ordered]@{
    schema_version = 1
    ok = ($library.status -eq 'ok')
    process_query_ok = $true
    running = ($processes.Count -gt 0)
    processes = $processes
    library = $library
} | ConvertTo-Json -Depth 5 -Compress
