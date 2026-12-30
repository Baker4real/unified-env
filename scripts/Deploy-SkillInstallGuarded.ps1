[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$SourceRoot = '',
    [string]$CodexRoot = 'D:\Codex\.codex',
    [string]$EvidenceRoot = 'D:\agents\run-evidence\skill-install-guarded-deployment',
    [string]$PythonPath = 'D:\Dev\runtimes\python\3.15\python.exe',
    [string]$TargetProfilePath = '',
    [switch]$AllowUncommittedSource
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($SourceRoot)) {
    $SourceRoot = Join-Path (Split-Path -Parent $PSScriptRoot) 'modules\skill-supply-chain\implementation'
}

function Resolve-DDrivePath {
    param([Parameter(Mandatory = $true)][string]$Value)
    $full = [System.IO.Path]::GetFullPath($Value)
    if (-not $full.StartsWith('D:\', [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "路径必须位于 D 盘：$full"
    }
    return $full.TrimEnd('\')
}

function Test-ReparsePoint {
    param([Parameter(Mandatory = $true)][string]$PathValue)
    if (-not (Test-Path -LiteralPath $PathValue)) { return $false }
    return ((Get-Item -LiteralPath $PathValue -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0
}

function Get-FileHashUpper {
    param([Parameter(Mandatory = $true)][string]$PathValue)
    return (Get-FileHash -LiteralPath $PathValue -Algorithm SHA256).Hash.ToUpperInvariant()
}

function Test-TargetProfile {
    param(
        [Parameter(Mandatory = $true)][string]$PathValue,
        [Parameter(Mandatory = $true)][string]$GeneratorPath,
        [Parameter(Mandatory = $true)][string]$InterpreterPath
    )
    $profilePath = Resolve-DDrivePath $PathValue
    if (-not (Test-Path -LiteralPath $profilePath -PathType Leaf) -or (Test-ReparsePoint $profilePath)) {
        throw "Target profile 必须是安全的 D 盘普通文件：$profilePath"
    }
    if ((Get-Item -LiteralPath $profilePath).Length -gt 65536) { throw 'Target profile 过大。' }
    $profile = Get-Content -LiteralPath $profilePath -Raw -Encoding utf8 | ConvertFrom-Json
    $required = @('schema_version', 'active_root', 'plugin_cache_root', 'ledger', 'catalog', 'closure_script', 'system_mode', 'system_root', 'system_skills')
    foreach ($field in $required) {
        if ($null -eq $profile.PSObject.Properties[$field]) { throw "Target profile 缺少字段：$field" }
    }
    if ($profile.schema_version -isnot [long] -or $profile.schema_version -ne 1 -or
        $profile.system_mode -isnot [string] -or $profile.system_mode -cne 'external') {
        throw 'Target profile schema 或 system_mode 不受支持。'
    }
    foreach ($field in @('active_root', 'plugin_cache_root', 'ledger', 'catalog', 'closure_script', 'system_root')) {
        if ($profile.$field -isnot [string] -or -not [IO.Path]::IsPathFullyQualified($profile.$field)) {
            throw "Target profile $field 必须是绝对路径。"
        }
    }
    $activeRoot = Resolve-DDrivePath ([string]$profile.active_root)
    $cacheRoot = Resolve-DDrivePath ([string]$profile.plugin_cache_root)
    $ledger = Resolve-DDrivePath ([string]$profile.ledger)
    $catalog = Resolve-DDrivePath ([string]$profile.catalog)
    $closure = Resolve-DDrivePath ([string]$profile.closure_script)
    foreach ($path in @($activeRoot, $cacheRoot)) {
        if (-not (Test-Path -LiteralPath $path -PathType Container) -or (Test-ReparsePoint $path)) { throw "Target profile 目录不可用：$path" }
    }
    foreach ($path in @($ledger, $closure)) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf) -or (Test-ReparsePoint $path)) { throw "Target profile 文件不可用：$path" }
    }
    $systemRoot = [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetFullPath($profile.system_root))
    if ($systemRoot -eq $activeRoot -or $systemRoot.StartsWith($activeRoot + '\', [StringComparison]::OrdinalIgnoreCase) -or
        $activeRoot.StartsWith($systemRoot + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw 'External system root 必须是独立的真实路径。'
    }
    if (-not (Test-Path -LiteralPath $systemRoot -PathType Container) -or (Test-ReparsePoint $systemRoot)) {
        throw "External system root 不可用：$systemRoot"
    }
    $marker = Join-Path $systemRoot '.codex-system-skills.marker'
    if (-not (Test-Path -LiteralPath $marker -PathType Leaf) -or (Test-ReparsePoint $marker)) {
        throw "External system marker 缺失或不是普通文件：$marker"
    }
    $systemSkills = $profile.system_skills
    if ($systemSkills -isnot [array] -or $systemSkills.Count -lt 1) { throw 'Target profile system_skills 必须是非空数组。' }
    foreach ($name in $systemSkills) {
        if ($name -isnot [string] -or $name -notmatch '^[a-z0-9][a-z0-9-]*$') { throw 'Target profile system skill 名称不合法。' }
        $path = Join-Path $systemRoot $name
        if (-not (Test-Path -LiteralPath $path -PathType Container) -or (Test-ReparsePoint $path)) {
            throw "External system skill 缺失或不是普通目录：$path"
        }
    }
    $previousNativePreference = $PSNativeCommandUseErrorActionPreference
    try {
        $PSNativeCommandUseErrorActionPreference = $false
        $catalogOutput = & $InterpreterPath -X utf8 -I $GeneratorPath --dry-run --active-root $activeRoot --plugin-cache-root $cacheRoot --ledger $ledger --output $catalog --closure-script $closure 2>&1 | Out-String
        $catalogExit = $LASTEXITCODE
    }
    finally { $PSNativeCommandUseErrorActionPreference = $previousNativePreference }
    if ($catalogExit -ne 0) { throw "Target profile catalog dry-run 失败，exit=$catalogExit" }
    $catalogResult = $catalogOutput.Trim() | ConvertFrom-Json
    if (-not $catalogResult.checks.scan_complete -or $catalogResult.checks.ledger.status -eq 'conflict' -or $catalogResult.checks.resource_closure.status -ne 'pass') {
        throw 'Target profile catalog、ledger 或 strict closure 未通过。'
    }
    [pscustomobject]@{
        status = 'passed'
        profileSha256 = Get-FileHashUpper $profilePath
        activeRoot = $activeRoot
        systemRoot = $systemRoot
        systemSkillCount = $systemSkills.Count
        catalogArtifactCount = $catalogResult.artifact_count
        closureFindingCount = $catalogResult.checks.resource_closure.finding_count
    }
}

function Get-FileIdentity {
    param([Parameter(Mandatory = $true)][string]$PathValue)
    if (-not (Test-Path -LiteralPath $PathValue -PathType Leaf)) { return $null }
    $item = Get-Item -LiteralPath $PathValue -Force
    return [ordered]@{
        length = [int64]$item.Length
        creationTimeUtcTicks = [int64]$item.CreationTimeUtc.Ticks
        lastWriteTimeUtcTicks = [int64]$item.LastWriteTimeUtc.Ticks
        attributes = [int]$item.Attributes
    }
}

function Get-SourceCommitState {
    # Sources inside a git work tree must match its HEAD as git status sees them: through git's clean filter or byte for
    # byte, since status leaves CRLF already committed alone while hash-object still normalizes it under core.autocrlf.
    param([Parameter(Mandatory = $true)][string[]]$PathValues)
    $previousNativePreference = $PSNativeCommandUseErrorActionPreference
    try {
    $PSNativeCommandUseErrorActionPreference = $false
    $inWorkTree = $false
    $uncommitted = @()
    foreach ($group in @($PathValues | Group-Object { Split-Path -Parent $_ })) {
        $directory = [string]$group.Name
        $inside = @(& git -C $directory rev-parse --is-inside-work-tree 2>$null)
        if ($LASTEXITCODE -ne 0 -or $inside -notcontains 'true') { continue }
        $inWorkTree = $true
        $names = @($group.Group | ForEach-Object { Split-Path -Leaf $_ })
        $treeLines = @(& git -C $directory ls-tree HEAD -- @names)
        if ($LASTEXITCODE -ne 0) { throw "无法读取部署源所在仓库的 HEAD：$directory" }
        $committed = @{}
        foreach ($line in $treeLines) {
            $entry, $name = $line -split "`t", 2
            $committed[$name] = ($entry -split ' ')[2]
        }
        $filtered = @(& git -C $directory hash-object -- @names)
        if ($LASTEXITCODE -ne 0 -or $filtered.Count -ne $names.Count) { throw "无法计算部署源的 git blob：$directory" }
        $unfiltered = @(& git -C $directory hash-object --no-filters -- @names)
        if ($LASTEXITCODE -ne 0 -or $unfiltered.Count -ne $names.Count) { throw "无法计算部署源的 git blob：$directory" }
        for ($index = 0; $index -lt $names.Count; $index++) {
            $blob = $committed[$names[$index]]
            if ($blob -cne $filtered[$index] -and $blob -cne $unfiltered[$index]) { $uncommitted += [string]$group.Group[$index] }
        }
    }
    return [pscustomobject]@{ inWorkTree = $inWorkTree; uncommitted = $uncommitted }
    }
    finally { $PSNativeCommandUseErrorActionPreference = $previousNativePreference }
}

function Write-JsonAtomic {
    param(
        [Parameter(Mandatory = $true)][string]$PathValue,
        [Parameter(Mandatory = $true)][object]$Value
    )
    if ($WhatIfPreference) { return }
    $parent = Split-Path -Parent $PathValue
    New-Item -ItemType Directory -Path $parent -Force | Out-Null
    $temp = Join-Path $parent ('.' + [IO.Path]::GetFileName($PathValue) + '.' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        $json = $Value | ConvertTo-Json -Depth 8
        [IO.File]::WriteAllText($temp, $json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
        Move-Item -LiteralPath $temp -Destination $PathValue -Force
    }
    finally {
        if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue }
    }
}

$sourceRootResolved = Resolve-DDrivePath $SourceRoot
$repositoryScriptsRootResolved = Resolve-DDrivePath $PSScriptRoot
$moduleImplementationRootResolved = Resolve-DDrivePath (Join-Path (Split-Path -Parent $PSScriptRoot) 'modules\skill-supply-chain\implementation')
$codexRootResolved = Resolve-DDrivePath $CodexRoot
$evidenceRootResolved = Resolve-DDrivePath $EvidenceRoot
$pythonPathResolved = Resolve-DDrivePath $PythonPath
$targetRoot = Join-Path $codexRootResolved 'scripts'
$sourceFiles = @(
    'skill_source_record.py',
    'generate_skill_catalog.py',
    'system_skill_provenance_repair.py',
    'system_package_identity.py',
    # Installer modules deploy before the entry that imports them.
    'install_skill_guarded_base.py',
    'install_skill_guarded_tree.py',
    'install_skill_guarded_activation.py',
    'install_skill_guarded_payload.py',
    'install_skill_guarded_source_record.py',
    'install_skill_guarded_bundled.py',
    'install_skill_guarded_closure.py',
    'install_skill_guarded_decision.py',
    'install_skill_guarded_ledger.py',
    'install_skill_guarded_rename.py',
    'install_skill_guarded_retirement.py',
    'install_skill_guarded_system_overlay.py',
    'install_skill_guarded_staging.py',
    'install_skill_guarded.py',
    'install-skill-guarded.ps1'
)
$evidenceDirectory = Join-Path $evidenceRootResolved ('deploy-' + (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssfffZ') + '-' + [guid]::NewGuid().ToString('N'))
$manifestPath = Join-Path $evidenceDirectory 'manifest.json'
$records = @()
$replaced = @()
$manifest = [ordered]@{
    schemaVersion = 1
    status = 'prepared'
    sourceRoot = $sourceRootResolved
    targetRoot = $targetRoot
    evidenceDirectory = $evidenceDirectory
    pythonPath = $pythonPathResolved
    yamlDependency = 'pending'
    sourceCommitCheck = 'pending'
    targetPreflight = 'not-requested'
    files = @()
    changed = @()
}

try {
    if (-not (Test-Path -LiteralPath $sourceRootResolved -PathType Container)) { throw "SourceRoot 不存在：$sourceRootResolved" }
    if (Test-ReparsePoint $sourceRootResolved) { throw "SourceRoot 不能是 reparse point：$sourceRootResolved" }
    $commandAdapterFile = 'install-skill-guarded.ps1'
    $sources = [ordered]@{}
    foreach ($relative in $sourceFiles) {
        $source = Join-Path $sourceRootResolved $relative
        $isCommandAdapter = $relative -ceq $commandAdapterFile
        if ($sourceRootResolved -ieq $repositoryScriptsRootResolved -and -not $isCommandAdapter) {
            $source = Join-Path $moduleImplementationRootResolved $relative
        }
        if ($isCommandAdapter -and $sourceRootResolved -ieq $moduleImplementationRootResolved -and -not (Test-Path -LiteralPath $source -PathType Leaf)) {
            $source = Join-Path $repositoryScriptsRootResolved $relative
        }
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "缺少部署源文件：$source" }
        if (Test-ReparsePoint $source) { throw "部署源文件不能是 reparse point：$source" }
        $sources[$relative] = $source
    }
    if ($AllowUncommittedSource) { $manifest.sourceCommitCheck = 'skipped' }
    else {
        $commitState = Get-SourceCommitState @($sources.Values)
        if ($commitState.uncommitted.Count) {
            throw "部署源有未提交的改动（与所在工作树的 HEAD 不一致）：$($commitState.uncommitted -join '、')。共享工作树里可能是别的会话的改动；从工作树外的 git archive 快照部署，或确认这些改动该上线后加 -AllowUncommittedSource。"
        }
        $manifest.sourceCommitCheck = if ($commitState.inWorkTree) { 'matches-head' } else { 'outside-work-tree' }
    }
    if (Test-ReparsePoint $codexRootResolved) { throw "CodexRoot 不能是 reparse point：$codexRootResolved" }
    if (-not (Test-Path -LiteralPath $pythonPathResolved -PathType Leaf)) { throw "受管 Python 不存在：$pythonPathResolved" }
    if (Test-ReparsePoint $pythonPathResolved) { throw "受管 Python 不能是 reparse point：$pythonPathResolved" }
    $pythonProbeArgs = @('-I', '-c', 'import yaml; assert callable(yaml.safe_load)')
    $previousNativePreference = $PSNativeCommandUseErrorActionPreference
    try {
        $PSNativeCommandUseErrorActionPreference = $false
        & $pythonPathResolved @pythonProbeArgs
        $pythonProbeExitCode = $LASTEXITCODE
    }
    finally { $PSNativeCommandUseErrorActionPreference = $previousNativePreference }
    if ($pythonProbeExitCode -ne 0) {
        throw "受管 Python 缺少 PyYAML 或 yaml.safe_load 不可用，拒绝部署 guarded skill wrapper：exit=$pythonProbeExitCode"
    }
    $manifest.yamlDependency = 'passed'
    if (-not [string]::IsNullOrWhiteSpace($TargetProfilePath)) {
        $targetPreflightResult = Test-TargetProfile -PathValue $TargetProfilePath -GeneratorPath ([string]$sources['generate_skill_catalog.py']) -InterpreterPath $pythonPathResolved
        $manifest.targetPreflight = 'passed'
        $manifest.targetPreflightEvidence = $targetPreflightResult
    }
    New-Item -ItemType Directory -Path $targetRoot -Force | Out-Null
    if (Test-ReparsePoint $targetRoot) { throw "目标 scripts 目录不能是 reparse point：$targetRoot" }
    New-Item -ItemType Directory -Path $evidenceDirectory -Force | Out-Null

    foreach ($relative in $sourceFiles) {
        $source = $sources[$relative]
        $target = Join-Path $targetRoot $relative
        if (Test-ReparsePoint $target) { throw "部署目标文件不能是 reparse point：$target" }
        $record = [ordered]@{
            relative = $relative
            source = $source
            target = $target
            sourceSha256 = Get-FileHashUpper $source
            beforeExists = Test-Path -LiteralPath $target -PathType Leaf
            beforeIdentity = Get-FileIdentity $target
            beforeSha256 = if (Test-Path -LiteralPath $target -PathType Leaf) { Get-FileHashUpper $target } else { $null }
            backup = $null
            backupIdentity = $null
            writtenIdentity = $null
            status = 'prepared'
        }
        if ($record.beforeSha256 -ceq $record.sourceSha256) { $record.status = 'unchanged' }
        $manifest.files += $record
    }
    $manifest.changed = @($manifest.files | Where-Object { [string]$_.status -cne 'unchanged' } | ForEach-Object { [string]$_.relative })
    Write-JsonAtomic -PathValue $manifestPath -Value $manifest

    foreach ($record in $manifest.files) {
        # A target that already holds its source's bytes is neither backed up nor rewritten.
        if ([string]$record.status -ceq 'unchanged') { continue }
        if (-not $PSCmdlet.ShouldProcess([string]$record.target, 'deploy guarded skill wrapper')) { continue }
        if ([bool]$record.beforeExists) {
            if ((Get-FileIdentity ([string]$record.target) | ConvertTo-Json -Compress) -ne ([string]($record.beforeIdentity | ConvertTo-Json -Compress))) {
                throw "部署目标 identity 在写入前漂移：$($record.target)"
            }
            if ((Get-FileHashUpper ([string]$record.target)) -ne [string]$record.beforeSha256) {
                throw "部署目标 hash 在写入前漂移：$($record.target)"
            }
            $backup = Join-Path $evidenceDirectory ('before-' + [IO.Path]::GetFileName([string]$record.target))
            Copy-Item -LiteralPath ([string]$record.target) -Destination $backup -Force
            $record.backup = $backup
            $record.backupIdentity = Get-FileIdentity $backup
        }
        elseif (Test-Path -LiteralPath ([string]$record.target)) {
            throw "部署目标在写入前从不存在变为已存在：$($record.target)"
        }
        $replaced += $record
        $temp = Join-Path $targetRoot ('.' + [IO.Path]::GetFileName([string]$record.target) + '.' + [guid]::NewGuid().ToString('N') + '.tmp')
        try {
            Copy-Item -LiteralPath ([string]$record.source) -Destination $temp -Force
            if ((Get-FileHashUpper $temp) -ne [string]$record.sourceSha256) { throw "临时部署指纹不一致：$temp" }
            if ([bool]$record.beforeExists) {
                Move-Item -LiteralPath $temp -Destination ([string]$record.target) -Force
            }
            else {
                [IO.File]::Move($temp, [string]$record.target, $false)
            }
            $record.writtenIdentity = Get-FileIdentity ([string]$record.target)
            if ((Get-FileHashUpper ([string]$record.target)) -ne [string]$record.sourceSha256) { throw "目标部署指纹不一致：$($record.target)" }
            $record.status = 'deployed'
        }
        finally {
            if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue }
        }
    }

    $manifest.status = if ($WhatIfPreference) { 'what-if' } else { 'succeeded' }
    $manifest.completedAt = (Get-Date).ToUniversalTime().ToString('o')
    Write-JsonAtomic -PathValue $manifestPath -Value $manifest
    [pscustomobject]@{
        ok = $true
        status = $manifest.status
        targetRoot = $targetRoot
        evidence = $evidenceDirectory
        pythonPath = $pythonPathResolved
        yamlDependency = $manifest.yamlDependency
        sourceCommitCheck = $manifest.sourceCommitCheck
        targetPreflight = $manifest.targetPreflight
        changed = $manifest.changed
        files = $manifest.files
    }
}
catch {
    $failure = $_.Exception.Message
    $rollbackErrors = @()
    foreach ($record in @($replaced | Sort-Object -Property relative -Descending)) {
        try {
            $currentIdentity = Get-FileIdentity ([string]$record.target)
            $currentHash = if ($currentIdentity) { Get-FileHashUpper ([string]$record.target) } else { $null }
            if ($record.writtenIdentity -and (
                ($currentIdentity | ConvertTo-Json -Compress) -ne ([string]($record.writtenIdentity | ConvertTo-Json -Compress)) -or
                $currentHash -ne [string]$record.sourceSha256
            )) {
                throw "部署目标在 rollback 前已被外部修改：$($record.target)"
            }
            if ($record.backup) {
                if (-not $record.writtenIdentity -and [bool]$record.beforeExists) {
                    if (-not $currentIdentity -or
                        ($currentIdentity | ConvertTo-Json -Compress) -ne ([string]($record.beforeIdentity | ConvertTo-Json -Compress)) -or
                        $currentHash -ne [string]$record.beforeSha256
                    ) {
                        throw "部署 rollback 前目标已偏离 baseline：$($record.target)"
                    }
                }
                if (-not (Test-Path -LiteralPath ([string]$record.backup) -PathType Leaf)) {
                    throw "部署 rollback backup 缺失：$($record.target)"
                }
                if ($record.backupIdentity -and ((Get-FileIdentity ([string]$record.backup) | ConvertTo-Json -Compress) -ne ([string]($record.backupIdentity | ConvertTo-Json -Compress)))) {
                    throw "部署 rollback backup identity 已漂移：$($record.target)"
                }
                if ((Get-FileHashUpper ([string]$record.backup)) -ne [string]$record.beforeSha256) {
                    throw "部署 rollback backup hash 已漂移：$($record.target)"
                }
                Copy-Item -LiteralPath ([string]$record.backup) -Destination ([string]$record.target) -Force
                if ((Get-FileHashUpper ([string]$record.target)) -ne [string]$record.beforeSha256) {
                    throw "部署目标 rollback hash 校验失败：$($record.target)"
                }
            }
            elseif ($record.writtenIdentity) {
                if (-not (Test-Path -LiteralPath ([string]$record.target) -PathType Leaf)) {
                    throw "部署 rollback 目标缺失：$($record.target)"
                }
                Remove-Item -LiteralPath ([string]$record.target) -Force
            }
        }
        catch { $rollbackErrors += "$($record.relative): $($_.Exception.Message)" }
    }
    $manifest.status = if ($rollbackErrors.Count) { 'rollback-failed' } else { 'rolled-back' }
    $manifest.error = $failure
    $manifest.rollbackErrors = $rollbackErrors
    $manifest.completedAt = (Get-Date).ToUniversalTime().ToString('o')
    if (Test-Path -LiteralPath $evidenceDirectory) { Write-JsonAtomic -PathValue $manifestPath -Value $manifest }
    throw
}
