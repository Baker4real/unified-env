[CmdletBinding()]
param([string]$FixtureRoot = 'D:/agents/run-evidence/quiet-window-fixtures')

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

# scripts\Get-CodexSafeTreeDeleteQuietWindow.ps1 逐条判定安静窗口的四个条件。检查一律带测试 seam，
# 不读生产状态根与生产 mutex。夹具 state root 与 git 仓库建一次后复用，各场景只增删单个文件，
# 不递归删除。
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$checkScript = Join-Path $projectRoot 'scripts\Get-CodexSafeTreeDeleteQuietWindow.ps1'
$pwsh = Join-Path $PSHOME 'pwsh.exe'
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
. (Join-Path $projectRoot 'scripts\lib\CodexSafeTreeDeleteGateHolder.ps1')

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function Remove-FileIfPresent([string]$Path) {
    if ([IO.File]::Exists($Path)) { [IO.File]::Delete($Path) }
}

$FixtureRoot = [IO.Path]::GetFullPath($FixtureRoot)
$stateRoot = Join-Path $FixtureRoot 'state-base'
$repo = Join-Path $FixtureRoot 'repo'
$mutexName = 'Local\CodexQuietWindowTest-{0}' -f [guid]::NewGuid().ToString('N')
[void][IO.Directory]::CreateDirectory($stateRoot)
if (-not (Test-Path -LiteralPath (Join-Path $repo '.git'))) {
    [void][IO.Directory]::CreateDirectory($repo)
    git -C $repo init -q -b main
    git -C $repo config core.autocrlf false
    [IO.File]::WriteAllText((Join-Path $repo 'tracked.txt'), "base`n", $utf8)
    git -C $repo add -- tracked.txt
    git -C $repo -c user.name=probe -c user.email=1+probe@users.noreply.github.com commit -q -m init
    Assert-True ($LASTEXITCODE -eq 0) '夹具仓库初始提交失败。'
}
$gitDirectory = @(git -C $repo rev-parse --absolute-git-dir)
Assert-True ($LASTEXITCODE -eq 0 -and $gitDirectory.Count -eq 1) '读不到夹具仓库的 git 目录。'
$markerPath = Join-Path $stateRoot 'maintenance.json'
$holderPath = Get-CodexSafeTreeDeleteGateHolderPath -StateRoot $stateRoot
$trackedPath = Join-Path $repo 'tracked.txt'
$untrackedPath = Join-Path $repo 'untracked.txt'
$indexLockPath = Join-Path ([string]$gitDirectory[0]) 'index.lock'
$seamArguments = @('-RepositoryRoot', $repo, '-StateRootForTest', $stateRoot, '-MutexNameForTest', $mutexName)

function Reset-Fixture {
    foreach ($path in @($markerPath, $holderPath, $untrackedPath, $indexLockPath)) { Remove-FileIfPresent $path }
    git -C $repo checkout -q -- tracked.txt
    Assert-True ($LASTEXITCODE -eq 0) '夹具仓库还原失败。'
}

function Start-CheckProcess([string]$Name, [string[]]$Arguments = $seamArguments, [string]$Command, [string]$GitCeiling = $null) {
    $psi = [Diagnostics.ProcessStartInfo]::new($pwsh)
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = $utf8
    $psi.StandardErrorEncoding = $utf8
    if ($null -ne $GitCeiling) {
        $psi.Environment['GIT_CEILING_DIRECTORIES'] = $GitCeiling
    }
    if ([string]::IsNullOrEmpty($Command)) {
        foreach ($arg in @('-NoProfile', '-NonInteractive', '-File', $checkScript) + $Arguments) {
            $psi.ArgumentList.Add($arg)
        }
    } else {
        foreach ($arg in @('-NoProfile', '-NonInteractive', '-Command', $Command)) {
            $psi.ArgumentList.Add($arg)
        }
    }
    $proc = [Diagnostics.Process]::Start($psi)
    return [pscustomobject]@{
        name = $Name
        process = $proc
        stdout = $proc.StandardOutput.ReadToEndAsync()
        stderr = $proc.StandardError.ReadToEndAsync()
    }
}

function Complete-CheckProcess($Handle) {
    $proc = $Handle.process
    try {
        if (-not $proc.WaitForExit(30000)) { $proc.Kill($true); throw "$($Handle.name) timed out" }
        $outText = $Handle.stdout.GetAwaiter().GetResult()
        $errText = $Handle.stderr.GetAwaiter().GetResult()
        $exitCode = $proc.ExitCode
    } finally {
        if (-not $proc.HasExited) { try { $proc.Kill($true) } catch {} }
        $proc.Dispose()
    }
    $lines = @($outText -split "`r?`n" | Where-Object { $_ -ne '' })
    Assert-True ($lines.Count -eq 1) ('检查应只输出一行 JSON（{0}）：stdout={1} stderr={2}' -f $Handle.name, ($lines -join ' | '), $errText)
    return [pscustomobject]@{ exitCode = $exitCode; result = ($lines[0] | ConvertFrom-Json -AsHashtable); text = $lines[0] }
}

function Invoke-CheckBatch([object[]]$Specs, [int]$MaxParallel = 4) {
    $results = @{}
    $active = [Collections.Generic.List[object]]::new()
    $next = 0
    try {
        while ($next -lt $Specs.Count -or $active.Count -gt 0) {
            while ($next -lt $Specs.Count -and $active.Count -lt $MaxParallel) {
                $s = $Specs[$next]
                $cmd = if ($s.ContainsKey('command')) { [string]$s.command } else { '' }
                $ceil = if ($s.ContainsKey('gitCeiling')) { [string]$s.gitCeiling } else { $null }
                $argsArr = if ($s.ContainsKey('arguments')) { [string[]]$s.arguments } else { $seamArguments }
                $active.Add((Start-CheckProcess $s.name $argsArr $cmd $ceil))
                $next++
            }
            $done = -1
            for ($i = 0; $i -lt $active.Count; $i++) {
                if ($active[$i].process.HasExited) { $done = $i; break }
            }
            if ($done -lt 0) { Start-Sleep -Milliseconds 15; continue }
            $h = $active[$done]
            $active.RemoveAt($done)
            $results[$h.name] = Complete-CheckProcess $h
        }
    } finally {
        foreach ($h in $active) {
            try { if (-not $h.process.HasExited) { $h.process.Kill($true) } } catch {}
            try { $h.process.Dispose() } catch {}
        }
    }
    return $results
}

function New-IsolatedState([string]$Tag) {
    $dir = Join-Path $FixtureRoot ('state-' + $Tag)
    [void][IO.Directory]::CreateDirectory($dir)
    foreach ($f in @('maintenance.json', 'gate-holder.json')) { Remove-FileIfPresent (Join-Path $dir $f) }
    return [pscustomobject]@{
        stateRoot = $dir
        mutexName = ('Local\CodexQuietWindowTest-{0}-{1}' -f $Tag, [guid]::NewGuid().ToString('N'))
        markerPath = (Join-Path $dir 'maintenance.json')
        holderPath = (Get-CodexSafeTreeDeleteGateHolderPath -StateRoot $dir)
    }
}

function New-IsolatedRepo([string]$Tag) {
    $dir = Join-Path $FixtureRoot ('repo-' + $Tag)
    if (-not (Test-Path -LiteralPath (Join-Path $dir '.git'))) {
        [void][IO.Directory]::CreateDirectory($dir)
        git -C $dir init -q -b main
        git -C $dir config core.autocrlf false
        [IO.File]::WriteAllText((Join-Path $dir 'tracked.txt'), "base`n", $utf8)
        git -C $dir add -- tracked.txt
        git -C $dir -c user.name=probe -c user.email=1+probe@users.noreply.github.com commit -q -m init
        Assert-True ($LASTEXITCODE -eq 0) "夹具仓库 $Tag 初始提交失败。"
    }
    $gDir = @(git -C $dir rev-parse --absolute-git-dir)
    Assert-True ($LASTEXITCODE -eq 0 -and $gDir.Count -eq 1) "读不到夹具仓库 $Tag 的 git 目录。"
    foreach ($p in @((Join-Path $dir 'untracked.txt'), (Join-Path ([string]$gDir[0]) 'index.lock'))) { Remove-FileIfPresent $p }
    git -C $dir checkout -q -- tracked.txt
    Assert-True ($LASTEXITCODE -eq 0) "夹具仓库 $Tag 还原失败。"
    return [pscustomobject]@{
        repo = $dir
        trackedPath = (Join-Path $dir 'tracked.txt')
        untrackedPath = (Join-Path $dir 'untracked.txt')
        indexLockPath = (Join-Path ([string]$gDir[0]) 'index.lock')
    }
}

function Get-ConditionOk($Check, [string]$Name) {
    $condition = @($Check.result['conditions'] | Where-Object { $_['name'] -eq $Name })
    Assert-True ($condition.Count -eq 1) ('缺少条件 {0}：{1}' -f $Name, $Check.text)
    return $condition[0]['ok']
}

function Assert-Quiet($Check, [string]$Scenario) {
    Assert-True ($Check.exitCode -eq 0 -and $Check.result['quiet'] -eq $true) ('{0}：应判定安静（exit {1}）：{2}' -f $Scenario, $Check.exitCode, $Check.text)
    Assert-True (@($Check.result['conditions']).Count -eq 4) ('{0}：应报告四个条件：{1}' -f $Scenario, $Check.text)
}

function Assert-OnlyFailing($Check, [string]$Name, [string]$Scenario) {
    Assert-True ($Check.exitCode -eq 1 -and $Check.result['quiet'] -eq $false) ('{0}：应判定不安静并以 1 退出（exit {1}）：{2}' -f $Scenario, $Check.exitCode, $Check.text)
    Assert-True ((Get-ConditionOk $Check $Name) -eq $false) ('{0}：{1} 应为 false：{2}' -f $Scenario, $Name, $Check.text)
    $others = @($Check.result['conditions'] | Where-Object { $_['name'] -ne $Name -and $_['ok'] -ne $true })
    Assert-True ($others.Count -eq 0) ('{0}：只有 {1} 应失败：{2}' -f $Scenario, $Name, $Check.text)
}

function Start-MarkerProcess([string]$CommentText) {
    # 命令行带标记文本但只是 sleep；pwsh 把 # 之后当注释。
    $startInfo = [Diagnostics.ProcessStartInfo]::new($pwsh)
    foreach ($argument in @('-NoProfile', '-NonInteractive', '-Command', ('Start-Sleep -Seconds 120 # ' + $CommentText))) {
        $startInfo.ArgumentList.Add($argument)
    }
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    return [Diagnostics.Process]::Start($startInfo)
}

function Stop-MarkerProcess($Process) {
    if ($null -ne $Process -and -not $Process.HasExited) {
        $Process.Kill()
        [void]$Process.WaitForExit(10000)
    }
}

function Get-AncestorFunctionText([string]$Path) {
    $tokens = $null
    $errors = $null
    $ast = [Management.Automation.Language.Parser]::ParseFile($Path, [ref]$tokens, [ref]$errors)
    Assert-True ($errors.Count -eq 0) ('{0} 解析失败。' -f $Path)
    $function = $ast.Find({
        param($node)
        $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -ceq 'Get-ProcessAncestorIds'
    }, $true)
    Assert-True ($null -ne $function) ('{0} 缺少 Get-ProcessAncestorIds。' -f $Path)
    return ($function.Extent.Text -replace "`r`n", "`n")
}

# 祖先链上溯与部署工具的 legacy drain 是同一份逻辑：这里只核对两份逐字一致，
# PID 复用与父链成环的行为由 Test-CodexSafeTreeDeleteDeployment.ps1 的 S12 覆盖。
$deployTool = Join-Path $projectRoot 'scripts\Deploy-CodexSafeTreeDelete.ps1'
Assert-True ((Get-AncestorFunctionText $checkScript) -ceq (Get-AncestorFunctionText $deployTool)) '安静窗口检查与部署工具的 Get-ProcessAncestorIds 不一致。'

$blocker = $null
$outsider = $null
$heldMutex = $null
Reset-Fixture

# Prepare isolated per-case state roots & dirty repos so independent scenarios run concurrently (max 4 workers).
$stMutex = New-IsolatedState 'mutex'
$stHolderLive = New-IsolatedState 'holder-live'
$stHolderStale = New-IsolatedState 'holder-stale'
$stMarker = New-IsolatedState 'marker'
$stBlocker = New-IsolatedState 'blocker'
$stOutsider = New-IsolatedState 'outsider'
$stNested = New-IsolatedState 'nested'
$repoTracked = New-IsolatedRepo 'tracked'
$repoUntracked = New-IsolatedRepo 'untracked'
$repoLock = New-IsolatedRepo 'lock'

try {
    $heldMutex = [Threading.Mutex]::new($false, $stMutex.mutexName)
    Assert-True (Write-CodexSafeTreeDeleteGateHolder -StateRoot $stHolderLive.stateRoot -Mode 'Apply') '写面包屑失败。'
    $staleHolder = '{"pid":' + $PID + ',"processStartUtc":"2000-01-01T00:00:00.0000000Z","mode":"Apply","acquiredAtUtc":"2000-01-01T00:00:00.0000000Z"}'
    [IO.File]::WriteAllText($stHolderStale.holderPath, $staleHolder, [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText($stMarker.markerPath, '{}', [Text.Encoding]::ASCII)
    $blocker = Start-MarkerProcess ('Run-PowerShellTests.cjs ' + $stBlocker.stateRoot)
    $outsider = Start-MarkerProcess 'Invoke-CodexSafeTreeDelete.ps1 -Mode Status'
    [IO.File]::WriteAllText($repoTracked.trackedPath, "changed`n", $utf8)
    [IO.File]::WriteAllText($repoUntracked.untrackedPath, "probe`n", $utf8)
    [IO.File]::WriteAllText($repoLock.indexLockPath, '', [Text.Encoding]::ASCII)

    $nestedCmd = '& ''{0}'' -NoProfile -NonInteractive -File ''{1}'' -RepositoryRoot ''{2}'' -StateRootForTest ''{3}'' -MutexNameForTest ''{4}''; exit $LASTEXITCODE # Run-PowerShellTests.cjs {3}' -f @(
        $pwsh, $checkScript, $repo, $stNested.stateRoot, $stNested.mutexName)

    $runnerParallelJobs = 1
    if (-not [string]::IsNullOrWhiteSpace($env:CODEX_TEST_RUNNER_PARALLEL_JOBS)) {
        [void][int]::TryParse($env:CODEX_TEST_RUNNER_PARALLEL_JOBS, [ref]$runnerParallelJobs)
    }
    $waveParallel = if ($runnerParallelJobs -gt 1 -and ([Environment]::ProcessorCount -le 4 -or $runnerParallelJobs -ge [Environment]::ProcessorCount)) { 2 } else { 4 }

    $wave1 = Invoke-CheckBatch @(
        @{ name = 'baseline'; arguments = $seamArguments }
        @{ name = 'mutex-held'; arguments = @('-RepositoryRoot', $repo, '-StateRootForTest', $stMutex.stateRoot, '-MutexNameForTest', $stMutex.mutexName) }
        @{ name = 'holder-live'; arguments = @('-RepositoryRoot', $repo, '-StateRootForTest', $stHolderLive.stateRoot, '-MutexNameForTest', $stHolderLive.mutexName) }
        @{ name = 'holder-stale'; arguments = @('-RepositoryRoot', $repo, '-StateRootForTest', $stHolderStale.stateRoot, '-MutexNameForTest', $stHolderStale.mutexName) }
        @{ name = 'maintenance-marker'; arguments = @('-RepositoryRoot', $repo, '-StateRootForTest', $stMarker.stateRoot, '-MutexNameForTest', $stMarker.mutexName) }
        @{ name = 'blocker-running'; arguments = @('-RepositoryRoot', $repo, '-StateRootForTest', $stBlocker.stateRoot, '-MutexNameForTest', $stBlocker.mutexName) }
        @{ name = 'outsider-running'; arguments = @('-RepositoryRoot', $repo, '-StateRootForTest', $stOutsider.stateRoot, '-MutexNameForTest', $stOutsider.mutexName) }
        @{ name = 'nested-ancestor'; command = $nestedCmd }
        @{ name = 'tracked-modified'; arguments = @('-RepositoryRoot', $repoTracked.repo, '-StateRootForTest', $stateRoot, '-MutexNameForTest', $mutexName) }
        @{ name = 'untracked-file'; arguments = @('-RepositoryRoot', $repoUntracked.repo, '-StateRootForTest', $stateRoot, '-MutexNameForTest', $mutexName) }
        @{ name = 'index-lock'; arguments = @('-RepositoryRoot', $repoLock.repo, '-StateRootForTest', $stateRoot, '-MutexNameForTest', $mutexName) }
        @{ name = 'non-git'; arguments = @('-RepositoryRoot', $stateRoot, '-StateRootForTest', $stateRoot, '-MutexNameForTest', $mutexName); gitCeiling = $FixtureRoot }
        @{ name = 'half-seam'; arguments = @('-RepositoryRoot', $repo, '-StateRootForTest', $stateRoot) }
    ) $waveParallel

    Assert-Quiet $wave1['baseline'] '基线'
    Assert-OnlyFailing $wave1['mutex-held'] 'gate-idle' 'deployment mutex 存在'
    Assert-OnlyFailing $wave1['holder-live'] 'gate-idle' '面包屑描述存活进程'
    Assert-Quiet $wave1['holder-stale'] 'stale 面包屑'
    Assert-OnlyFailing $wave1['maintenance-marker'] 'no-maintenance-marker' 'maintenance marker 在场'

    $checkBlocker = $wave1['blocker-running']
    Assert-OnlyFailing $checkBlocker 'no-managed-delete-or-test-runner-process' '测试 runner 进程'
    $processes = @(@($checkBlocker.result['conditions'] | Where-Object { $_['name'] -eq 'no-managed-delete-or-test-runner-process' })[0]['detail']['processes'])
    Assert-True ($processes.Count -eq 1 -and $processes[0]['processId'] -eq $blocker.Id -and $processes[0]['marker'] -eq 'Run-PowerShellTests.cjs') ('应只报出这个 runner 进程：{0}' -f $checkBlocker.text)
    Assert-True (-not $checkBlocker.text.Contains('Start-Sleep')) '输出不应回显命令行。'

    Assert-Quiet $wave1['outsider-running'] '范围外的入口进程'
    Assert-Quiet $wave1['nested-ancestor'] '祖先链里带标记的父进程'
    Assert-OnlyFailing $wave1['tracked-modified'] 'main-tree-clean' '已跟踪文件被修改'
    Assert-OnlyFailing $wave1['untracked-file'] 'main-tree-clean' '未跟踪文件'
    Assert-OnlyFailing $wave1['index-lock'] 'main-tree-clean' 'index.lock 在场'

    $checkNonGit = $wave1['non-git']
    Assert-True ($checkNonGit.exitCode -eq 2 -and $checkNonGit.result['quiet'] -eq $false) ('非 git 目录应以 2 退出：{0}' -f $checkNonGit.text)
    Assert-True ($null -eq (Get-ConditionOk $checkNonGit 'main-tree-clean')) ('非 git 目录时 main-tree-clean 应为 null：{0}' -f $checkNonGit.text)

    $checkHalfSeam = $wave1['half-seam']
    Assert-True ($checkHalfSeam.exitCode -eq 2 -and $checkHalfSeam.result['quiet'] -eq $false) ('测试 seam 只给一半时应以 2 退出：{0}' -f $checkHalfSeam.text)

    # Wave 2: verify quiet recovery after releasing mutex, stopping blocker, and restoring dirty repo.
    $heldMutex.Dispose()
    $heldMutex = $null
    Stop-MarkerProcess $blocker
    $blocker = $null
    Stop-MarkerProcess $outsider
    $outsider = $null
    git -C $repoTracked.repo checkout -q -- tracked.txt
    Assert-True ($LASTEXITCODE -eq 0) '夹具仓库 tracked 还原失败。'
    Remove-FileIfPresent $repoUntracked.untrackedPath
    Remove-FileIfPresent $repoLock.indexLockPath

    $wave2 = Invoke-CheckBatch @(
        @{ name = 'mutex-released'; arguments = @('-RepositoryRoot', $repo, '-StateRootForTest', $stMutex.stateRoot, '-MutexNameForTest', $stMutex.mutexName) }
        @{ name = 'blocker-stopped'; arguments = @('-RepositoryRoot', $repo, '-StateRootForTest', $stBlocker.stateRoot, '-MutexNameForTest', $stBlocker.mutexName) }
        @{ name = 'repo-restored'; arguments = @('-RepositoryRoot', $repoTracked.repo, '-StateRootForTest', $stateRoot, '-MutexNameForTest', $mutexName) }
    ) ([Math]::Min(3, $waveParallel))
    Assert-Quiet $wave2['mutex-released'] 'mutex 关闭后'
    Assert-Quiet $wave2['blocker-stopped'] 'runner 进程退出后'
    Assert-Quiet $wave2['repo-restored'] '工作树还原后'
} finally {
    if ($null -ne $heldMutex) { $heldMutex.Dispose() }
    Stop-MarkerProcess $blocker
    Stop-MarkerProcess $outsider
    foreach ($st in @($stHolderLive, $stHolderStale, $stMarker)) {
        Remove-FileIfPresent $st.holderPath
        Remove-FileIfPresent $st.markerPath
    }
    Remove-FileIfPresent $repoUntracked.untrackedPath
    Remove-FileIfPresent $repoLock.indexLockPath
    git -C $repoTracked.repo checkout -q -- tracked.txt 2>$null
    Reset-Fixture
}

'quiet window check: all checks passed'
