[CmdletBinding()]
param(
    [string]$LibraryPath = 'D:/Codex/.config/magpie/library.json',
    [string]$LibrarySkillsDir = 'D:/Codex/.config/magpie/library/skills',
    [string]$ActiveRoot = 'D:/agents/skills-manager/skills'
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
    registered_skill_count = 0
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
        foreach ($entry in @($skillsProp.Value)) {
            if ($null -eq $entry) { throw 'Null skill entry.' }
            $entryName = [string]($entry.PSObject.Properties['name']?.Value)
            if ([string]::IsNullOrWhiteSpace($entryName)) { throw 'Skill entry missing name.' }
            [void]$registeredSet.Add($entryName)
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
        $library.missing_in_library = @($missingInLib | Select-Object -First 20)
        $library.broken_library_links = @($brokenLinks | Select-Object -First 20)
        $library.applied_hosts = $appliedHosts
        $library.status = if ($missingInLib.Count -eq 0 -and $brokenLinks.Count -eq 0) { 'ok' } else { 'drift' }
    } catch {
        $library.status = 'unreadable-or-invalid'
    }
}

[ordered]@{
    schema_version = 1
    process_query_ok = $true
    running = ($processes.Count -gt 0)
    processes = $processes
    library = $library
} | ConvertTo-Json -Depth 5 -Compress
