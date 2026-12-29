Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$canonicalProjectRoot = 'D:\agents\projects\统一环境'
$runtimePath=Join-Path $projectRoot 'managed\codex-hooks\hooks\lib\CodexHookRuntime.ps1'
. $runtimePath
. (Join-Path $projectRoot 'tests\lib\CodexHookLegacyFixtureTestSupport.ps1')
$manifestPath=Join-Path $projectRoot 'managed\codex-hooks\manifest.json'
$managedRoot=Split-Path -Parent $manifestPath
$manifest=Get-Content -Raw -LiteralPath $manifestPath|ConvertFrom-Json -Depth 100
$hostManifest=Get-Content -Raw -LiteralPath (Join-Path $managedRoot 'host-preflight-manifest.json')|ConvertFrom-Json -Depth 100

function Assert-True([bool]$Condition,[string]$Message) { if(-not $Condition){throw $Message} }
function Assert-Throws([scriptblock]$Action,[string]$Pattern){try{&$Action;throw 'DID_NOT_THROW'}catch{if($_.Exception.Message -eq 'DID_NOT_THROW' -or $_.Exception.Message -notmatch $Pattern){throw "异常不匹配 [$Pattern]：$($_.Exception.Message)"}}}
function Assert-Bytes([byte[]]$Actual,[byte[]]$Expected,[string]$Message){if(([Convert]::ToHexString($Actual)) -cne ([Convert]::ToHexString($Expected))){throw $Message}}
function Start-NoWindowTestProcess([string]$FilePath,[string[]]$ArgumentList){
    $start=[Diagnostics.ProcessStartInfo]::new()
    $start.FileName=$FilePath
    $start.UseShellExecute=$false
    $start.CreateNoWindow=$true
    foreach($argument in $ArgumentList){[void]$start.ArgumentList.Add($argument)}
    $process=[Diagnostics.Process]::new()
    $process.StartInfo=$start
    try{Assert-True $process.Start() "fixture process 启动失败：$FilePath";return $process}catch{$process.Dispose();throw}
}

foreach ($name in @('Get-CodexHookSha256','Assert-CodexHookDPath','Invoke-CodexHookMutex','Write-CodexHookAtomicText','Invoke-CodexHookProcess','ConvertTo-CodexHookRedactedUri','Write-CodexHookLatestHealth')) { Assert-True ($null -ne (Get-Command $name -CommandType Function -ErrorAction SilentlyContinue)) "缺少接口：$name" }

$stdinBlocker = [Diagnostics.Process]::new()
$stdinInfo = [Diagnostics.ProcessStartInfo]::new()
$stdinInfo.FileName = 'D:\Dev\runtimes\PowerShell\7.7.1\pwsh.exe'
$stdinInfo.UseShellExecute = $false
$stdinInfo.CreateNoWindow = $true
$stdinInfo.RedirectStandardInput = $true
$stdinInfo.RedirectStandardOutput = $true
$stdinInfo.RedirectStandardError = $true
[void]$stdinInfo.ArgumentList.Add('-NoProfile')
[void]$stdinInfo.ArgumentList.Add('-Command')
[void]$stdinInfo.ArgumentList.Add('Start-Sleep -Seconds 30')
$stdinBlocker.StartInfo = $stdinInfo
$stdinPid = $null
try {
    Assert-True ($stdinBlocker.Start()) 'stdin blocker fixture 必须启动'
    $stdinPid = $stdinBlocker.Id
    $stdinStdout = $stdinBlocker.StandardOutput.ReadToEndAsync()
    $stdinStderr = $stdinBlocker.StandardError.ReadToEndAsync()
    [byte[]]$largeInput = New-Object byte[] (8MB)
    $stdinWrite = $stdinBlocker.StandardInput.BaseStream.WriteAsync($largeInput, 0, $largeInput.Length)
    $stdinWatch = [Diagnostics.Stopwatch]::StartNew()
    $stdinError = $null
    try {
        $null = Complete-CodexHookProcessWithBoundedDrain `
            -Process $stdinBlocker -StdoutTask $stdinStdout -StderrTask $stdinStderr `
            -TimeoutMilliseconds 1000 -ProcessName 'stdin blocker fixture' `
            -StdinTask $stdinWrite -StdinStream $stdinBlocker.StandardInput.BaseStream
    }
    catch { $stdinError = $_.Exception.Message }
    $stdinWatch.Stop()
    Assert-True (-not [string]::IsNullOrWhiteSpace($stdinError)) '不读 stdin 的 child 必须超时失败'
    Assert-True ($stdinWatch.ElapsedMilliseconds -ge 700 -and $stdinWatch.ElapsedMilliseconds -lt 4000) "stdin 写、进程等待和 drain 必须共用有界 deadline；actual=$($stdinWatch.ElapsedMilliseconds)"
    Assert-True ($stdinBlocker.HasExited -and $null -eq (Get-Process -Id $stdinPid -ErrorAction SilentlyContinue)) 'stdin 超时必须终止整个 child tree 并回收 PID'
}
finally {
    if (-not $stdinBlocker.HasExited) { try { $stdinBlocker.Kill($true); $stdinBlocker.WaitForExit(2000) | Out-Null } catch {} }
    $stdinBlocker.Dispose()
}

Assert-True (Assert-CodexHookRetiredCmdSourcesRemoved -ManagedRoot $managedRoot) '受管源码树必须零 .cmd 文件且全部 10 个已退役/历史 .cmd 均已移除'
$forbiddenWrapperTokens=@('C:\Program Files\nodejs','python313-official','D:\hermes-data\.npm-global\python.exe')
$activeWrappers=@($hostManifest.files|Where-Object{$_.lifecycle -ceq 'active' -and $_.relativePath -like 'hooks/*.cmd'})
Assert-True ($activeWrappers.Count -eq 0) 'host-preflight manifest 不得再保留任何现役 .cmd wrapper'
Assert-True (@($hostManifest.hooks | Where-Object { $_.lifecycle -ceq 'active' }).Count -eq 5) '必须验证全部 5 个现役 direct-managed-launcher hook'
foreach($owner in @($hostManifest.hooks | Where-Object { $_.lifecycle -ceq 'active' })){
    $expectedRuntime=[string]$hostManifest.runtimes.($owner.runtimeId)
    $expectedLauncherRuntime=[string]$hostManifest.runtimes.($owner.launcherRuntimeId)
    Assert-True ($null -eq $owner.wrapperPath) "现役 hook 不得再声明 .cmd wrapperPath：$($owner.id)"
    Assert-True ($owner.launcherRuntimeId -ceq 'python' -and $owner.commandPath -ceq $expectedLauncherRuntime -and $owner.launcherImplementationPath -ceq 'D:\Codex\.codex\hooks\lib\hidden-console-launcher.py') "现役 hook 必须通过受管 python.exe + hidden-console-launcher.py 启动：$($owner.id)"
    $renderedCommand = (@([string]$owner.commandPath) + @($owner.arguments)) -join ' '
    Assert-True ($renderedCommand.Contains($expectedLauncherRuntime + ' -I -S -B -X utf8 ' + [string]$owner.launcherImplementationPath + ' ' + $expectedRuntime)) "现役 hook 渲染命令必须锁定受管 python/launcher/runtime 链路：$($owner.id)"
    Assert-True ($renderedCommand.EndsWith(' ; exit $LASTEXITCODE', [StringComparison]::Ordinal)) "现役 hook 渲染命令必须末尾显式透传退出码：$($owner.id)"
    foreach($token in $forbiddenWrapperTokens){Assert-True (-not $renderedCommand.Contains($token)) "现役 hook 禁止旧 runtime：$token"}
}
$legacyWrapperTempRoot=Join-Path ([IO.Path]::GetTempPath()) ("codex-hook-runtime-legacy-" + [Guid]::NewGuid().ToString('N'))
try {
    [void][IO.Directory]::CreateDirectory($legacyWrapperTempRoot)
    $legacyRuntimeExpectations = [ordered]@{
        'hooks/codex-projectless-root-d.cmd' = @{ runtime = [string]$manifest.runtimes.python; hasPassThroughArgs = $true; hiddenLauncher = $false }
        'hooks/codex-provider-stability-guard.cmd' = @{ runtime = [string]$manifest.runtimes.pwsh; hasPassThroughArgs = $true; hiddenLauncher = $false }
        'hooks/serena-activate-guarded.cmd' = @{ runtime = [string]$manifest.runtimes.pwsh; hasPassThroughArgs = $true; hiddenLauncher = $false }
        'hooks/serena-dashboard-guard.cmd' = @{ runtime = [string]$manifest.runtimes.pwsh; hasPassThroughArgs = $true; hiddenLauncher = $false }
        'hooks/codex-state-preflight.cmd' = @{ runtime = [string]$hostManifest.runtimes.python; hasPassThroughArgs = $true; hiddenLauncher = $true }
        'hooks/codex-github-cli-guard.cmd' = @{ runtime = [string]$hostManifest.runtimes.pwsh; hasPassThroughArgs = $true; hiddenLauncher = $false }
        'hooks/serena-activation-reminder.cmd' = @{ runtime = [string]$hostManifest.runtimes.pwsh; hasPassThroughArgs = $false; hiddenLauncher = $true }
        'hooks/serena-cleanup-guarded.cmd' = @{ runtime = [string]$hostManifest.runtimes.pwsh; hasPassThroughArgs = $false; hiddenLauncher = $true }
        'hooks/serena-reminder-guarded.cmd' = @{ runtime = [string]$hostManifest.runtimes.pwsh; hasPassThroughArgs = $false; hiddenLauncher = $true }
    }
    foreach ($removedRelativePath in (Get-CodexHookRemovedLegacyCmdRelativePaths)) {
        $tempCmdPath = Join-Path $legacyWrapperTempRoot ($removedRelativePath.Replace('/', '\'))
        [void](Write-CodexHookLegacyCmdFixtureFile -Path $tempCmdPath -RelativePath $removedRelativePath)
        $legacyText = Get-Content -Raw -LiteralPath $tempCmdPath
        if ($removedRelativePath -ceq 'retired/codex-mobile-permission-guard.cmd') {
            Assert-True ($legacyText.Contains('python313-official') -and $legacyText.Contains('D:\hermes-data\.npm-global\python.exe')) '动态生成的 retired mobile guard 必须保留被禁止的历史 runtime 特征'
        } else {
            $spec = $legacyRuntimeExpectations[$removedRelativePath]
            Assert-True ($legacyText.Contains('"' + [string]$spec.runtime + '"')) "隔离临时目录动态生成的历史 wrapper 必须调用历史 runtime：$removedRelativePath"
            if ($spec.hasPassThroughArgs) {
                Assert-True ($legacyText -match '(?m)%\*\s*$') "历史 wrapper 样本必须保留 %*：$removedRelativePath"
            } else {
                Assert-True ($legacyText -notmatch '%\*') "历史 Serena behavior wrapper 样本不得接受外部参数：$removedRelativePath"
            }
            if ($spec.hiddenLauncher) {
                Assert-True ($legacyText.Contains('"' + [string]$hostManifest.runtimes.pythonw + '" -I -S -B -X utf8') -and $legacyText.Contains('lib\hidden-console-launcher.py')) "历史 hidden wrapper 样本必须保留 pythonw + hidden-console-launcher 特征：$removedRelativePath"
            }
            Assert-True ($legacyText -match '(?m)^exit /b %ERRORLEVEL%\s*$') "历史 wrapper 样本必须透传退出码：$removedRelativePath"
            foreach ($token in $forbiddenWrapperTokens) { Assert-True (-not $legacyText.Contains($token)) "历史 active wrapper 样本禁止退役 runtime：$token" }
        }
    }
} finally {
    if ([IO.Directory]::Exists($legacyWrapperTempRoot)) {
        Remove-Item -LiteralPath $legacyWrapperTempRoot -Recurse -Force
    }
}

$githubSource=Get-Content -Raw -LiteralPath (Join-Path $managedRoot 'hooks\codex-github-cli-guard.ps1')
Assert-True ($githubSource.Contains('[switch]$Repair') -and $githubSource.Contains('$ReadOnly = -not [bool]$Repair') -and $githubSource.Contains('-WriteHealth:$Repair')) 'GitHub guard 写入必须只由显式 Repair 参数授权'
Assert-True ([regex]::Matches($githubSource,'\.WaitOne\(1500\)').Count -eq 2) 'GitHub 两个 mutex 必须各使用 1500ms budget'
Assert-True (-not $githubSource.Contains('.WaitOne(5000)')) 'GitHub mutex 不得保留 5000ms budget'
Assert-True ($githubSource.Contains(". (Join-Path `$ScriptRoot 'lib\CodexHookRuntime.ps1')")) 'GitHub guard 必须从同一受管闭包加载 shared runtime'
Assert-True ($githubSource.Contains("Write-CodexHookLatestHealth -HookId 'github-cli'")) 'GitHub guard 必须写独立 latest health'
Assert-True ($githubSource.Contains('$GuardStopwatch.ElapsedMilliseconds')) 'GitHub health 必须记录真实 duration 而非常量'
Assert-True ([regex]::Matches($githubSource,"@\('auth', 'status'\)").Count -eq 1 -and $githubSource.Contains('$authProbe = if (-not $CheckAuth)')) 'GitHub quick 路径不得执行 auth/network probe'
Assert-True ($githubSource.Contains('$stdoutTask = $process.StandardOutput.ReadToEndAsync()') -and $githubSource.Contains('$stderrTask = $process.StandardError.ReadToEndAsync()')) 'Invoke-NativeProbe 必须在等待前持续 drain stdout/stderr'
Assert-True ($githubSource.Contains('function Wait-CodexGitHubNativeProbeDrain')) 'GitHub timeout/kill 后必须通过有界 drain helper 回收 stdout/stderr'
$providerHook=@($manifest.hooks|Where-Object id -ceq 'provider-stability')[0]
$dashboardHook=@($manifest.hooks|Where-Object id -ceq 'serena-dashboard')[0]
$mutexBudgetMs=1500
$validatorBudgetMs=1000
$streamDrainBudgetMs=250
$providerBudget=$mutexBudgetMs+(4*($validatorBudgetMs+$streamDrainBudgetMs))+2000
$dashboardBudget=$mutexBudgetMs+(7*($validatorBudgetMs+$streamDrainBudgetMs))+2000
Assert-True ([int]$providerHook.timeoutSeconds*1000 -ge $providerBudget) 'provider manifest timeout 必须覆盖 mutex、validator 与余量'
Assert-True ([int]$dashboardHook.timeoutSeconds*1000 -ge $dashboardBudget) 'dashboard manifest timeout 必须覆盖 mutex、7 次 validator（含 rollback）与 I/O 余量'
$githubEntryPath=Join-Path $managedRoot 'hooks\lib\CodexGitHubCliGuardEntry.ps1'
Assert-True (Test-Path -LiteralPath $githubEntryPath -PathType Leaf) 'GitHub guard 必须使用可独立验证的 published internal entry state machine'
Assert-True ($githubSource.Contains(". (Join-Path `$ScriptRoot 'lib\CodexGitHubCliGuardEntry.ps1')") -and $githubSource.Contains('Invoke-CodexGitHubCliGuardEntry -Operation')) 'GitHub production guard 必须调用同一受管闭包的 internal entry state machine'
$githubHarness=Join-Path $projectRoot 'tests\lib\Invoke-GitHubGuardEntryFixture.ps1'
Assert-True (Test-Path -LiteralPath $githubHarness -PathType Leaf) 'GitHub entry fixture harness 必须留在 tests/lib'
function Invoke-GitHubEntryFixture([string]$Case,[bool]$Json,[bool]$Strict){
    $args=@('-NoProfile','-File',$githubHarness,'-Case',$Case)
    if($Json){$args+='-Json'};if($Strict){$args+='-Strict'}
    Invoke-CodexHookProcess -FilePath 'D:\Dev\runtimes\PowerShell\7.7.1\pwsh.exe' -ArgumentList $args
}
$preFailure=Invoke-GitHubEntryFixture 'pre-payload' $true $false
Assert-True ($preFailure.exitCode -eq 0) '非 Strict JSON pre-payload failure 必须 fail-open'
$preJson=$preFailure.stdout|ConvertFrom-Json
Assert-True ($preJson.ok -eq $false -and $preJson.changed -eq $false -and $preJson.restartRequired -eq $false -and @($preJson.errors).Count -eq 1) 'pre-payload failure JSON 必须稳定且脱敏'
Assert-True (@($preFailure.stdout.Trim() -split "`r?`n").Count -eq 1) 'JSON failure stdout 必须严格一个对象'
$postFailure=Invoke-GitHubEntryFixture 'post-mutation' $true $false
$postJson=$postFailure.stdout|ConvertFrom-Json
Assert-True ($postJson.ok -eq $false -and $postJson.changed -eq $true -and $postJson.restartRequired -eq $true) 'post-mutation failure 必须保留真实 changed/restartRequired'
Assert-True (@($postJson.errors)[0] -ceq 'github-cli guard failed') 'post-mutation health 必须接收真实 state 且保留 generic guard error'
$healthFailure=Invoke-GitHubEntryFixture 'health-writer' $true $false
$healthJson=$healthFailure.stdout|ConvertFrom-Json
Assert-True ($healthFailure.exitCode -eq 0 -and $healthJson.ok -eq $false -and @($healthJson.errors)[0] -ceq 'health write failed') 'health writer failure 不得吞 JSON'
$strictFailure=Invoke-GitHubEntryFixture 'pre-payload' $true $true
Assert-True ($strictFailure.exitCode -ne 0 -and @($strictFailure.stdout.Trim() -split "`r?`n").Count -eq 1 -and ($strictFailure.stdout|ConvertFrom-Json).ok -eq $false) 'Strict failure 必须先输出一个失败 JSON 再非零退出'
$sessionFailure=Invoke-GitHubEntryFixture 'pre-payload' $false $false
Assert-True ($sessionFailure.exitCode -eq 0 -and [string]::IsNullOrWhiteSpace($sessionFailure.stdout)) '非 JSON SessionStart failure 必须 fail-open 且 stdout 不污染'
$successEntry=Invoke-GitHubEntryFixture 'success' $true $false
$successJson=$successEntry.stdout|ConvertFrom-Json
Assert-True ($successEntry.exitCode -eq 0 -and $successJson.ok -eq $true -and @($successJson.errors).Count -eq 0 -and @($successEntry.stdout.Trim() -split "`r?`n").Count -eq 1) 'JSON success stdout 必须严格一个对象且 errors 为稳定 array'

. $githubEntryPath
$checkOnlyHealthCalls=[ordered]@{count=0}
$checkOnlyPayload=@(Invoke-CodexGitHubCliGuardEntry -Operation {param($state)[ordered]@{ok=$true;errors=[string[]]@()}} -HealthWriter {param($state,$payload)$checkOnlyHealthCalls.count++} -WriteHealth:$false -Json)
Assert-True ($checkOnlyHealthCalls.count -eq 0 -and ($checkOnlyPayload|ConvertFrom-Json).ok -eq $true) 'GitHub CheckOnly internal entry 必须显式 writeHealth=false 且零 health 写入'

$runtimeSource=Get-Content -Raw -LiteralPath $runtimePath
$serenaSource=Get-Content -Raw -LiteralPath (Join-Path $managedRoot 'hooks\serena-activate-guarded.ps1')
Assert-True ($serenaSource.Contains("Write-CodexHookLatestHealth -HookId 'serena-activate'")) 'Serena activate 必须写独立 latest health'
Assert-True ($serenaSource.Contains('Assert-CodexSerenaSessionStartOutputBytes') -and $runtimeSource.Contains('function Assert-CodexSerenaSessionStartOutputBytes')) 'Serena activate 必须复用 shared strict SessionStart bytes validator'
Assert-True ($serenaSource.Contains('StandardOutput.BaseStream')) 'Serena activate 必须以 bytes 捕获 vendor stdout'
$serenaTokens=$null;$serenaErrors=$null;$serenaAst=[Management.Automation.Language.Parser]::ParseFile((Join-Path $managedRoot 'hooks\serena-activate-guarded.ps1'),[ref]$serenaTokens,[ref]$serenaErrors)
Assert-True ($serenaErrors.Count -eq 0 -and $null -eq $serenaAst.ParamBlock) 'Serena production CLI 不得暴露 public param table'
foreach($forbiddenCapability in @('AllowFixture','VendorPath','FixtureVendorScriptPath','RuntimePath','HealthRoot','codex-hook-serena-fixture','codex-hook-health-test')){Assert-True (-not $serenaSource.Contains($forbiddenCapability)) "Serena production CLI 不得包含 fixture/path override：$forbiddenCapability"}
Assert-Throws { Assert-CodexHookDPath 'C:\fixture\x' } '路径|D 盘'
Assert-True ((ConvertTo-CodexHookRedactedUri 'http://user:secret@example.com:8080/a?q=token#x') -ceq 'http://example.com:8080') 'URI 必须移除 user-info/path/query/fragment'
[byte[]]$reorderedSerenaOutput=[Text.UTF8Encoding]::new($false).GetBytes('{"hookSpecificOutput":{"additionalContext":"fixture context","hookEventName":"SessionStart"}}')
Assert-CodexSerenaSessionStartOutputBytes -Bytes $reorderedSerenaOutput
Assert-True ($runtimeSource.Contains('function Receive-CodexHookBoundedProcessStream')) 'shared runtime 必须在 timeout/kill 后使用有界 stdout/stderr drain helper'

$fixtureRoot=Join-Path $projectRoot 'reports\codex-hook-runtime-test'
$serenaFixtureRoot=Join-Path $projectRoot 'reports\codex-hook-serena-fixture'
$syntheticRoot=Join-Path $projectRoot 'reports\codex-hook-serena-synthetic'
$serenaHealthRoot=Join-Path $canonicalProjectRoot 'reports\codex-hook-health-test'
if(Test-Path -LiteralPath $fixtureRoot){Remove-Item -LiteralPath $fixtureRoot -Recurse -Force}
[IO.Directory]::CreateDirectory($fixtureRoot)|Out-Null
try{
$target=Join-Path $fixtureRoot 'config.toml';$backups=Join-Path $fixtureRoot 'backups';[IO.Directory]::CreateDirectory($backups)|Out-Null
[IO.File]::WriteAllText($target,"old=true`n",[Text.UTF8Encoding]::new($false));$old=[IO.File]::ReadAllBytes($target);$oldHash=Get-CodexHookSha256 $target
Assert-Throws { Write-CodexHookAtomicText -Path $target -Text 'bad' -Validator {throw 'invalid'} -BackupRoot $backups -ExpectedBeforeSha256 $oldHash } 'invalid'
Assert-Bytes ([IO.File]::ReadAllBytes($target)) $old 'validator 失败不得修改目标'
Assert-Throws { Write-CodexHookAtomicText -Path $target -Text 'new' -Validator {} -BackupRoot $backups -ExpectedBeforeSha256 ('0'*64) } '漂移'
Assert-Bytes ([IO.File]::ReadAllBytes($target)) $old '初始漂移不得修改目标'
$badBackup=Join-Path $fixtureRoot 'backup-is-file';[IO.File]::WriteAllText($badBackup,'x')
Assert-Throws { Write-CodexHookAtomicText -Path $target -Text 'new' -Validator {} -BackupRoot $badBackup -ExpectedBeforeSha256 $oldHash } '.'
Assert-Bytes ([IO.File]::ReadAllBytes($target)) $old '备份失败不得修改目标'
Assert-Throws { Write-CodexHookAtomicText -Path $target -Text 'new' -Validator {} -BackupRoot $backups -ExpectedBeforeSha256 $oldHash -TestBeforeReplace {throw 'replace injected'} } 'replace injected'
Assert-Bytes ([IO.File]::ReadAllBytes($target)) $old '替换失败不得修改目标'
$script:postValidatorCalls=0
Assert-Throws { Write-CodexHookAtomicText -Path $target -Text 'new' -Validator {param($p)$script:postValidatorCalls++;if($script:postValidatorCalls -eq 2){throw 'post-read invalid'}} -BackupRoot $backups -ExpectedBeforeSha256 $oldHash } 'post-read invalid'
Assert-Bytes ([IO.File]::ReadAllBytes($target)) $old 'post-read validator 失败必须从已验证 backup 恢复旧 bytes'
$script:blockedValidatorCalls=0
Assert-Throws { Write-CodexHookAtomicText -Path $target -Text 'new' -Validator {param($p)$script:blockedValidatorCalls++;if($script:blockedValidatorCalls -eq 2){throw 'post-read invalid'}} -BackupRoot $backups -ExpectedBeforeSha256 $oldHash -TestBeforeRollback {throw 'rollback injected'} } 'rollback-blocked'

[IO.File]::WriteAllText($target,'old',[Text.UTF8Encoding]::new($false))
$oldHash=Get-CodexHookSha256 $target
$script:concurrentValidatorCalls=0
Assert-Throws {
    Write-CodexHookAtomicText -Path $target -Text 'new' -Validator {
        param($p)
        $script:concurrentValidatorCalls++
        if($script:concurrentValidatorCalls -eq 2){throw 'postwrite invalid'}
    } -BackupRoot $backups -ExpectedBeforeSha256 $oldHash -TestBeforeRollback {
        param($p)
        [IO.File]::WriteAllText($p,'third-party',[Text.UTF8Encoding]::new($false))
    }
} 'rollback-blocked'
Assert-True ([IO.File]::ReadAllText($target) -ceq 'third-party') 'rollback CAS 必须保留第三方并发 bytes'
[IO.File]::WriteAllText($target,'old',[Text.UTF8Encoding]::new($false))
$oldHash=Get-CodexHookSha256 $target
$script:rollbackLeaseValidatorCalls=0
$rollbackLeaseWriter=[ordered]@{blocked=$false}
Assert-Throws {
    Write-CodexHookAtomicText -Path $target -Text 'new' -Validator {
        param($p)
        $script:rollbackLeaseValidatorCalls++
        if($script:rollbackLeaseValidatorCalls -eq 2){throw 'postwrite invalid'}
    } -BackupRoot $backups -ExpectedBeforeSha256 $oldHash -TestBeforeRollbackReplace {
        param($p)
        try {[IO.File]::WriteAllText($p,'third-party-after-rollback-hash',[Text.UTF8Encoding]::new($false))}catch{$rollbackLeaseWriter.blocked=$true}
    }
} 'postwrite invalid'
Assert-True $rollbackLeaseWriter.blocked 'rollback hash 后 target lease 必须阻止独立 writer'
Assert-True ([IO.File]::ReadAllText($target) -ceq 'old') 'rollback target lease 释放后必须恢复原 bytes'
[IO.File]::WriteAllText($target,'old',[Text.UTF8Encoding]::new($false))
$oldHash=Get-CodexHookSha256 $target
$script:replaceRaceValidatorCalls=0
$replaceRaceWriter=[ordered]@{blocked=$false}
Assert-Throws {
    Write-CodexHookAtomicText -Path $target -Text 'new' -Validator {
        param($p)
        $script:replaceRaceValidatorCalls++
        if($script:replaceRaceValidatorCalls -eq 2){throw 'postwrite invalid'}
    } -BackupRoot $backups -ExpectedBeforeSha256 $oldHash -TestBeforeRollbackReplace {
        param($p)
        try {[IO.File]::WriteAllText($p,'third-party-after-target-lease',[Text.UTF8Encoding]::new($false))}catch{$replaceRaceWriter.blocked=$true}
    }
} 'postwrite invalid'
Assert-True $replaceRaceWriter.blocked 'target lease 必须拒绝普通 writer；不把它误作绝对 CAS'
Assert-True ([IO.File]::ReadAllText($target) -ceq 'old') '普通 writer 被拒绝后 rollback 必须恢复原 bytes'
$rollbackHookIndex=$runtimeSource.IndexOf('if($TestBeforeRollbackReplace){&$TestBeforeRollbackReplace $full}')
$rollbackFinalCheckIndex=$runtimeSource.IndexOf("if((Get-CodexHookSha256 `$full) -cne `$expectedAfter){throw 'rollback live SHA-256 在 replace 前漂移。'}")
Assert-True ($rollbackHookIndex -ge 0 -and $rollbackFinalCheckIndex -gt $rollbackHookIndex) 'replace-race 检测窗口必须在 target lease 后、File.Replace 前重新验证 live bytes'
[IO.File]::WriteAllBytes($target,$old)
$oldHash=Get-CodexHookSha256 $target
$outside=Join-Path $fixtureRoot 'outside';[IO.Directory]::CreateDirectory($outside)|Out-Null;$junction=Join-Path $fixtureRoot 'junction'
try{$null=New-Item -ItemType Junction -Path $junction -Target $outside;Assert-Throws { Assert-CodexHookDPath (Join-Path $junction 'target.toml') -AllowMissingLeaf } 'reparse'}finally{if(Test-Path $junction){Remove-Item $junction -Force}}
$result=Write-CodexHookAtomicText -Path $target -Text "new=true`n" -Validator {param($p)if(-not(Get-Content -Raw $p)){throw 'empty'}} -BackupRoot $backups -ExpectedBeforeSha256 $oldHash
Assert-True $result.changed '首次写入应 changed'
Assert-True ((Get-CodexHookSha256 $result.backupPath) -ceq $oldHash) 'backup hash 必须等于旧 bytes'
$newHash=Get-CodexHookSha256 $target;$again=Write-CodexHookAtomicText -Path $target -Text "new=true`n" -Validator {} -BackupRoot $backups -ExpectedBeforeSha256 $newHash
Assert-True (-not $again.changed) '幂等写入 changed=false'

$marker=Join-Path $fixtureRoot 'mutex-ready.txt'
$holderCode='$m=[Threading.Mutex]::new($false,''Local\CodexRuntimeTestBusy'');[void]$m.WaitOne();[IO.File]::WriteAllText('''+$marker+''',''ready'');Start-Sleep -Seconds 3;[void]$m.ReleaseMutex();$m.Dispose()'
$holder=Start-NoWindowTestProcess -FilePath 'D:\Dev\runtimes\PowerShell\7.7.1\pwsh.exe' -ArgumentList @('-NoProfile','-Command',$holderCode)
try{for($i=0;$i -lt 40 -and -not(Test-Path $marker);$i++){Start-Sleep -Milliseconds 50};Assert-True (Test-Path $marker) 'mutex holder 未就绪';Assert-Throws { Invoke-CodexHookMutex -Name 'Local\CodexRuntimeTestBusy' -ScriptBlock {} } '超时'}finally{if(-not $holder.HasExited){$holder.Kill($true)};$holder.Dispose()}
$abandonedMarker=Join-Path $fixtureRoot 'mutex-abandoned-ready.txt'
$abandonedCode='$m=[Threading.Mutex]::new($false,''Local\CodexRuntimeTestAbandoned'');[void]$m.WaitOne();[IO.File]::WriteAllText('''+$abandonedMarker+''',''ready'');exit 0'
$abandoner=Start-NoWindowTestProcess -FilePath 'D:\Dev\runtimes\PowerShell\7.7.1\pwsh.exe' -ArgumentList @('-NoProfile','-Command',$abandonedCode)
try{for($i=0;$i -lt 40 -and -not(Test-Path $abandonedMarker);$i++){Start-Sleep -Milliseconds 50};Assert-True (Test-Path $abandonedMarker) 'abandoned holder 未就绪';$abandoner.WaitForExit();$taken=Invoke-CodexHookMutex -Name 'Local\CodexRuntimeTestAbandoned' -ScriptBlock {'taken'};Assert-True ($taken -ceq 'taken') 'abandoned mutex 必须被安全接管'}finally{if(-not $abandoner.HasExited){$abandoner.Kill($true)};$abandoner.Dispose()}
$process=Invoke-CodexHookProcess -FilePath 'D:\Dev\runtimes\PowerShell\7.7.1\pwsh.exe' -ArgumentList @('-NoProfile','-Command','[Console]::Out.Write("ok")')
Assert-True ($process.exitCode -eq 0 -and $process.stdout -ceq 'ok') 'process helper 必须捕获输出与退出码'

$serenaFixtureRoot=Join-Path $projectRoot 'reports\codex-hook-serena-fixture'
if(Test-Path -LiteralPath $serenaFixtureRoot){Remove-Item -LiteralPath $serenaFixtureRoot -Recurse -Force}
[IO.Directory]::CreateDirectory($serenaFixtureRoot)|Out-Null
$serenaFixtureScript=Join-Path $serenaFixtureRoot 'serena-hooks-fixture.ps1'
$fixtureSource=@'
$null=[Console]::In.ReadToEnd()
$valid="{`"hookSpecificOutput`":{`"hookEventName`":`"SessionStart`",`"additionalContext`":`"fixture context`"}}`r`n"
$child=$null
if($env:CODEX_SERENA_FIXTURE_MODE -ceq 'inherited'){
  $childStart=[Diagnostics.ProcessStartInfo]::new()
  $childStart.FileName='D:\Dev\runtimes\PowerShell\7.7.1\pwsh.exe'
  $childStart.UseShellExecute=$false
  $childStart.CreateNoWindow=$true
  [void]$childStart.ArgumentList.Add('-NoProfile')
  [void]$childStart.ArgumentList.Add('-Command')
  [void]$childStart.ArgumentList.Add('Start-Sleep -Seconds 15')
  $child=[Diagnostics.Process]::Start($childStart)
  if($null -eq $child){throw 'inherited-pipe child failed to start'}
  if(-not [string]::IsNullOrWhiteSpace($env:CODEX_SERENA_CHILD_PID_PATH)){
    [IO.File]::WriteAllText($env:CODEX_SERENA_CHILD_PID_PATH,[string]$child.Id,[Text.UTF8Encoding]::new($false))
  }
}
$output=switch($env:CODEX_SERENA_FIXTURE_MODE){'invalid'{'not-json'}'extra'{"${valid}EXTRA"}default{$valid}}
$bytes=[Text.UTF8Encoding]::new($false).GetBytes($output)
[Console]::OpenStandardOutput().Write($bytes,0,$bytes.Length)
'@
[IO.File]::WriteAllText($serenaFixtureScript,$fixtureSource,[Text.UTF8Encoding]::new($false))
$serenaScript=Join-Path $projectRoot 'tests\lib\Invoke-SerenaActivateFixture.ps1'
$serenaHealthRoot='D:\agents\projects\统一环境\reports\codex-hook-health-test'
$serenaChildPidPath=Join-Path $serenaFixtureRoot 'inherited-child.pid'
function Invoke-SerenaActivateFixture([string]$Mode){
    if(Test-Path -LiteralPath $serenaHealthRoot){Remove-Item -LiteralPath $serenaHealthRoot -Recurse -Force}
    $psi=[Diagnostics.ProcessStartInfo]::new();$psi.FileName='D:\Dev\runtimes\PowerShell\7.7.1\pwsh.exe';$psi.UseShellExecute=$false;$psi.CreateNoWindow=$true;$psi.RedirectStandardInput=$true;$psi.RedirectStandardOutput=$true;$psi.RedirectStandardError=$true
    foreach($arg in @('-NoProfile','-File',$serenaScript,'-VendorPath','D:\Dev\runtimes\PowerShell\7.7.1\pwsh.exe','-FixtureVendorScriptPath',$serenaFixtureScript,'-RuntimePath',$runtimePath,'-HealthRoot',$serenaHealthRoot,'-AllowFixture')){[void]$psi.ArgumentList.Add($arg)}
    $psi.Environment['CODEX_SERENA_FIXTURE_MODE']=$Mode;$psi.Environment['CODEX_SERENA_CHILD_PID_PATH']=$serenaChildPidPath
    $p=[Diagnostics.Process]::new();$p.StartInfo=$psi;$buffer=[IO.MemoryStream]::new()
    $watch=[Diagnostics.Stopwatch]::StartNew()
    try{Assert-True $p.Start() 'Serena fixture process 必须启动';$copy=$p.StandardOutput.BaseStream.CopyToAsync($buffer);$stderrTask=$p.StandardError.ReadToEndAsync();$p.StandardInput.Write('{"session_id":"redacted-session"}');$p.StandardInput.Close();Assert-True ($p.WaitForExit(10000)) 'Serena fixture process 必须结束';$copy.GetAwaiter().GetResult();$watch.Stop();return [pscustomobject]@{exitCode=$p.ExitCode;stdout=[byte[]]$buffer.ToArray();stderr=$stderrTask.GetAwaiter().GetResult();durationMs=[long]$watch.ElapsedMilliseconds}}finally{$watch.Stop();$buffer.Dispose();$p.Dispose()}
}
$validVendorBytes=[Text.UTF8Encoding]::new($false).GetBytes("{`"hookSpecificOutput`":{`"hookEventName`":`"SessionStart`",`"additionalContext`":`"fixture context`"}}`r`n")
$validActivate=@(Invoke-SerenaActivateFixture 'valid')[-1]
Assert-True ($validActivate.exitCode -eq 0) "合法 Serena activate fixture 必须成功：$($validActivate.stderr)"
Assert-Bytes $validActivate.stdout $validVendorBytes ("Serena activate 必须逐字节输出原 vendor JSON；actual={0}; expected={1}" -f [Convert]::ToHexString($validActivate.stdout),[Convert]::ToHexString($validVendorBytes))
$validHealth=Get-Content -Raw -LiteralPath (Join-Path $serenaHealthRoot 'serena-activate.json')|ConvertFrom-Json
Assert-True ($validHealth.ok -eq $true -and $validHealth.hookId -ceq 'serena-activate') 'Serena activate 合法输出后必须写独立成功 health'
foreach($mode in @('invalid','extra')){$failed=@(Invoke-SerenaActivateFixture $mode)[-1];Assert-True ($failed.exitCode -ne 0) "$mode vendor 输出必须 fail closed";Assert-True ($failed.stdout.Length -eq 0) "$mode vendor 输出不得污染 stdout";$failedHealth=Get-Content -Raw -LiteralPath (Join-Path $serenaHealthRoot 'serena-activate.json')|ConvertFrom-Json;Assert-True ($failedHealth.ok -eq $false) "$mode vendor 输出必须写脱敏失败 health"}
try{
    if(Test-Path -LiteralPath $serenaChildPidPath){Remove-Item -LiteralPath $serenaChildPidPath -Force}
    $inheritedPipe=@(Invoke-SerenaActivateFixture 'inherited')[-1]
    Assert-True ($inheritedPipe.exitCode -ne 0) 'vendor 已退出但后代继承 pipe 时必须 fail closed'
    Assert-True ($inheritedPipe.durationMs -lt 8000) "vendor inherited pipe drain 必须在 10 秒 manifest budget 前失败；actual=$($inheritedPipe.durationMs)"
    Assert-True ($inheritedPipe.stdout.Length -eq 0) 'bounded inherited-pipe failure 不得污染 stdout'
}finally{
    if(Test-Path -LiteralPath $serenaChildPidPath){
        $childIdText=(Get-Content -Raw -LiteralPath $serenaChildPidPath).Trim()
        $childProcess=Get-Process -Id $childIdText -ErrorAction SilentlyContinue
        if($null -ne $childProcess -and -not $childProcess.HasExited){$childProcess.Kill($true)}
        Remove-Item -LiteralPath $serenaChildPidPath -Force
    }
}
Assert-True ($serenaSource.Contains('Complete-CodexHookProcessWithBoundedDrain')) 'Serena activate 必须使用 shared bounded drain helper'
Assert-True (-not $serenaSource.Contains('$stdoutTask.GetAwaiter().GetResult()')) 'Serena activate 不得在 WaitForExit 后无界等待 stdout task'
Assert-True (-not $serenaSource.Contains('$stderrTask.GetAwaiter().GetResult()')) 'Serena activate 不得在 WaitForExit 后无界等待 stderr task'
Remove-Item -LiteralPath $serenaFixtureRoot -Recurse -Force

$syntheticRoot=Join-Path $projectRoot 'reports\codex-hook-serena-synthetic'
if(Test-Path -LiteralPath $syntheticRoot){Remove-Item -LiteralPath $syntheticRoot -Recurse -Force}
[IO.Directory]::CreateDirectory($syntheticRoot)|Out-Null
$syntheticHome=Join-Path $syntheticRoot '.serena'
function Invoke-SerenaVendor([string[]]$Arguments,[string]$InputJson){
    $psi=[Diagnostics.ProcessStartInfo]::new();$psi.FileName=[string]$manifest.runtimes.serenaHooks;$psi.UseShellExecute=$false;$psi.CreateNoWindow=$true;$psi.RedirectStandardInput=$true;$psi.RedirectStandardOutput=$true;$psi.RedirectStandardError=$true;$psi.Environment['SERENA_HOME']=$syntheticHome
    foreach($arg in $Arguments){[void]$psi.ArgumentList.Add($arg)}
    $p=[Diagnostics.Process]::new();$p.StartInfo=$psi
    try{$didStart=$p.Start();Assert-True $didStart 'Serena synthetic vendor 必须启动';$stdoutTask=$p.StandardOutput.ReadToEndAsync();$stderrTask=$p.StandardError.ReadToEndAsync();$p.StandardInput.Write($InputJson);$p.StandardInput.Close();Assert-True ($p.WaitForExit(10000)) 'Serena synthetic vendor 必须结束';return [pscustomobject]@{exitCode=$p.ExitCode;stdout=$stdoutTask.GetAwaiter().GetResult();stderr=$stderrTask.GetAwaiter().GetResult()}}finally{$p.Dispose()}
}
$syntheticSession='redacted-session'
$syntheticCodexSession='11111111-2222-4333-8444-555555555555'
$claudeAccept=@(Invoke-SerenaVendor @('auto-approve','--client=codex') '{"session_id":"claude-redacted","permission_mode":"acceptEdits","tool_name":"mcp__serena__get_symbols_overview"}')[-1]
$claudeAuto=@(Invoke-SerenaVendor @('auto-approve','--client=codex') '{"session_id":"claude-redacted","permission_mode":"auto","tool_name":"mcp__serena__get_symbols_overview"}')[-1]
$codexNoApprove=@(Invoke-SerenaVendor @('auto-approve','--client=codex') ("{`"session_id`":`"$syntheticCodexSession`",`"tool_name`":`"mcp__serena__get_symbols_overview`",`"tool_input`":{}}"))[-1]
Assert-True (($claudeAccept.stdout|ConvertFrom-Json).hookSpecificOutput.permissionDecision -ceq 'allow') 'Claude acceptEdits 对照必须返回 allow'
Assert-True (($claudeAuto.stdout|ConvertFrom-Json).hookSpecificOutput.permissionDecision -ceq 'allow') 'Claude auto 对照必须返回 allow'
Assert-True ($codexNoApprove.exitCode -eq 0 -and [string]::IsNullOrWhiteSpace($codexNoApprove.stdout)) 'Codex payload 不得产生 auto-approve allow'
$remindInput=[pscustomobject][ordered]@{session_id=$syntheticSession;tool_name='Bash';tool_input=[pscustomobject][ordered]@{command='rg -n hook file.ps1'}}|ConvertTo-Json -Compress -Depth 5
$remind1=@(Invoke-SerenaVendor @('remind','--client=codex') $remindInput)[-1]
$remind2=@(Invoke-SerenaVendor @('remind','--client=codex') $remindInput)[-1]
Assert-True ($remind1.exitCode -eq 0 -and [string]::IsNullOrWhiteSpace($remind1.stdout)) 'Serena remind 第一次不得 deny'
Assert-True ($remind2.exitCode -eq 0 -and [string]::IsNullOrWhiteSpace($remind2.stdout)) 'Serena remind 第二次不得 deny'
Assert-True (Test-Path -LiteralPath (Join-Path $syntheticHome "hook_data\$syntheticSession\tool_use_counter.pkl") -PathType Leaf) 'Serena remind 前两次必须在 fixture home 产生计数'
$remind3=@(Invoke-SerenaVendor @('remind','--client=codex') $remindInput)[-1]
Assert-True ($remind3.exitCode -eq 0 -and -not [string]::IsNullOrWhiteSpace($remind3.stdout)) 'Serena remind 第三次必须输出协议 JSON'
$remind3Json=$remind3.stdout|ConvertFrom-Json
Assert-True ($remind3Json.hookSpecificOutput.hookEventName -ceq 'PreToolUse') 'Serena remind 第三次必须输出合法 PreToolUse'
$activate=@(Invoke-SerenaVendor @('activate','--client=codex') ("{`"session_id`":`"$syntheticSession`"}"))[-1]
$activateJson=$activate.stdout|ConvertFrom-Json
Assert-True ($activate.exitCode -eq 0 -and $activateJson.hookSpecificOutput.hookEventName -ceq 'SessionStart' -and -not [string]::IsNullOrWhiteSpace($activateJson.hookSpecificOutput.additionalContext)) 'Serena vendor activate 必须输出合法 SessionStart additionalContext'
$cleanup=@(Invoke-SerenaVendor @('cleanup','--client=codex') ("{`"session_id`":`"$syntheticSession`"}"))[-1]
Assert-True ($cleanup.exitCode -eq 0 -and -not(Test-Path -LiteralPath (Join-Path $syntheticHome "hook_data\$syntheticSession"))) 'Serena vendor cleanup 必须清除 fixture session state'
Remove-Item -LiteralPath $syntheticRoot -Recurse -Force

$healthRoot=[IO.Path]::GetFullPath((Join-Path $canonicalProjectRoot 'reports\codex-hook-health-test'))
$reportsRoot=[IO.Path]::GetFullPath((Join-Path $canonicalProjectRoot 'reports') + '\')
Assert-True ($healthRoot.StartsWith($reportsRoot,[StringComparison]::OrdinalIgnoreCase) -and $healthRoot -ieq (Join-Path $reportsRoot 'codex-hook-health-test')) 'health fixture 必须严格位于项目 reports 固定目录'
try{
    if(Test-Path $healthRoot){Remove-Item $healthRoot -Recurse -Force}
    [IO.Directory]::CreateDirectory($healthRoot)|Out-Null
    function New-Health([string]$Id){[pscustomobject][ordered]@{hookId=$Id;runId=[guid]::NewGuid().ToString('N');startedAtUtc=[DateTime]::UtcNow.ToString('o');completedAtUtc=[DateTime]::UtcNow.ToString('o');durationMs=1;ok=$true;changed=$false;restartRequired=$false;errors=[string[]]@()}}
    $badHealth=New-Health 'provider-stability';$badHealth|Add-Member extra $true;Assert-Throws { Write-CodexHookLatestHealthCore -HookId 'provider-stability' -Payload $badHealth -HealthRoot $healthRoot -AllowFixtureRoot } 'schema'
    $reorderedHealth=[pscustomobject][ordered]@{errors=[string[]]@();restartRequired=$false;changed=$false;ok=$true;durationMs=[long]1;completedAtUtc=[DateTime]::UtcNow.ToString('o');startedAtUtc=[DateTime]::UtcNow.ToString('o');runId=[guid]::NewGuid().ToString('N');hookId='provider-stability'}
    $reorderedHealthOutput=@(Write-CodexHookLatestHealthCore -HookId 'provider-stability' -Payload $reorderedHealth -HealthRoot $healthRoot -AllowFixtureRoot)
    Assert-True ($reorderedHealthOutput.Count -eq 0) 'health schema 必须按属性集合接受合法重排 payload'
    foreach($invalidErrors in @('scalar',$null,1,[pscustomobject]@{bad=$true},[object[]]@('ok',1))){$invalid=New-Health 'provider-stability';$invalid.errors=$invalidErrors;Assert-Throws { Write-CodexHookLatestHealthCore -HookId 'provider-stability' -Payload $invalid -HealthRoot $healthRoot -AllowFixtureRoot } 'errors 类型'}
    $healthWorkerScript = @'
param($RuntimePath, $Root, $HookId)
. $RuntimePath
$payload = [pscustomobject][ordered]@{
    hookId = $HookId
    runId = [guid]::NewGuid().ToString('N')
    startedAtUtc = [DateTime]::UtcNow.ToString('o')
    completedAtUtc = [DateTime]::UtcNow.ToString('o')
    durationMs = 1
    ok = $true
    changed = $false
    restartRequired = $false
    errors = [string[]]@()
}
Write-CodexHookLatestHealthCore -HookId $HookId -Payload $payload -HealthRoot $Root -AllowFixtureRoot
'@
    $healthWorkers = @()
    foreach($id in @('provider-stability','serena-activate','serena-dashboard','github-cli')) {
        $worker = [Management.Automation.PowerShell]::Create()
        [void]$worker.AddScript($healthWorkerScript).AddArgument($runtimePath).AddArgument($healthRoot).AddArgument($id)
        $healthWorkers += [pscustomobject]@{
            hookId = $id
            worker = $worker
            async = $worker.BeginInvoke()
        }
    }
    try {
        foreach($healthWorker in $healthWorkers) {
            $workerOutput = @($healthWorker.worker.EndInvoke($healthWorker.async))
            Assert-True ($workerOutput.Count -eq 0) 'health writer 不得污染 stdout'
            Assert-True ($healthWorker.worker.Streams.Error.Count -eq 0) "health 并发 worker 失败：$($healthWorker.hookId) / $($healthWorker.worker.Streams.Error -join '; ')"
            Assert-True ($healthWorker.worker.InvocationStateInfo.State -ceq 'Completed') "health 并发 worker 必须完成：$($healthWorker.worker.InvocationStateInfo.State)"
        }
    } finally {
        foreach($healthWorker in $healthWorkers) {
            if (-not $healthWorker.async.IsCompleted) {
                try { $healthWorker.worker.Stop() } catch {}
            }
            $healthWorker.worker.Dispose()
        }
    }
    foreach($id in @('provider-stability','serena-activate','serena-dashboard','github-cli')){$path=Join-Path $healthRoot "$id.json";Assert-True (Test-Path $path) "health writer 必须隔离写入 $id.json";$doc=Get-Content -Raw $path|ConvertFrom-Json;Assert-True ($doc.hookId -ceq $id) 'health 文件不得交叉覆盖'}
    $single=New-Health 'provider-stability';$single.errors=[string[]]@('one');$healthOutput=@(Write-CodexHookLatestHealthCore -HookId 'provider-stability' -Payload $single -HealthRoot $healthRoot -AllowFixtureRoot);Assert-True ($healthOutput.Count -eq 0) 'single-error health 写入不得污染 stdout'
    foreach($id in @('provider-stability','serena-activate','serena-dashboard','github-cli')){$raw=Get-Content -Raw (Join-Path $healthRoot "$id.json");$json=[Text.Json.JsonDocument]::Parse($raw);try{Assert-True ($json.RootElement.GetProperty('errors').ValueKind -eq [Text.Json.JsonValueKind]::Array) 'health errors JSON token 必须稳定为 array'}finally{$json.Dispose()}}
    $reconcilerFixtureRoot=Join-Path $canonicalProjectRoot ('.scratch\host-hook-reconciliation-tests-'+[guid]::NewGuid().ToString('N'))
    $reconcilerCodexHome=Join-Path $reconcilerFixtureRoot 'runtime canary & path\.codex'
    $reconcilerHealth=Join-Path $reconcilerCodexHome 'run-evidence\codex-hook-health'
    [IO.Directory]::CreateDirectory($reconcilerCodexHome)|Out-Null
    [IO.Directory]::CreateDirectory((Join-Path $reconcilerCodexHome 'run-evidence'))|Out-Null
    [IO.File]::WriteAllText((Join-Path $reconcilerCodexHome '.codex-host-hook-reconciliation-fixture'),'codex-host-hook-reconciliation-fixture-v1',[Text.UTF8Encoding]::new($false))
    try{
        $positive=New-Health 'serena-activate'
        $null=Write-CodexHookLatestHealthCore -HookId 'serena-activate' -Payload $positive -HealthRoot $reconcilerHealth -AllowFixtureRoot
        Assert-True (Test-Path -LiteralPath (Join-Path $reconcilerHealth 'serena-activate.json') -PathType Leaf) 'reconciler health fixture 必须绑定同一 CodexHome marker'
        foreach($negative in @(
            (Join-Path $reconcilerCodexHome 'child\run-evidence\codex-hook-health'),
            (Join-Path $reconcilerCodexHome 'run-evidence\wrong-leaf'),
            'D:\Codex\projects\other-project\.scratch\host-hook-reconciliation-tests-00000000000000000000000000000000\case\.codex\run-evidence\codex-hook-health'
        )){
            Assert-Throws { Write-CodexHookLatestHealthCore -HookId 'serena-activate' -Payload $positive -HealthRoot $negative -AllowFixtureRoot } 'fixture root'
            Assert-True (-not(Test-Path -LiteralPath $negative)) "非法 health fixture 必须零写：$negative"
        }
        Remove-Item -LiteralPath $reconcilerHealth -Recurse -Force
        [IO.File]::WriteAllText((Join-Path $reconcilerCodexHome '.codex-host-hook-reconciliation-fixture'),'wrong-marker',[Text.UTF8Encoding]::new($false))
        Assert-Throws { Write-CodexHookLatestHealthCore -HookId 'serena-activate' -Payload $positive -HealthRoot $reconcilerHealth -AllowFixtureRoot } 'fixture root'
        Assert-True (-not(Test-Path -LiteralPath $reconcilerHealth)) '错误 marker 必须在任何 health 写入前拒绝'
    }finally{if(Test-Path -LiteralPath $reconcilerFixtureRoot){Remove-Item -LiteralPath $reconcilerFixtureRoot -Recurse -Force}}
    $astErrors=$null;$tokens=$null;[void][Management.Automation.Language.Parser]::ParseFile((Join-Path $projectRoot 'managed\codex-hooks\hooks\lib\CodexHookRuntime.ps1'),[ref]$tokens,[ref]$astErrors);Assert-True ($astErrors.Count -eq 0) 'runtime AST 必须合法'
}finally{
    if(Test-Path -LiteralPath $healthRoot){Remove-Item -LiteralPath $healthRoot -Recurse -Force}
}
}finally{
    if(Test-Path -LiteralPath $serenaHealthRoot){Remove-Item -LiteralPath $serenaHealthRoot -Recurse -Force}
    if(Test-Path -LiteralPath $fixtureRoot){Remove-Item -LiteralPath $fixtureRoot -Recurse -Force}
    if(Test-Path -LiteralPath $serenaFixtureRoot){Remove-Item -LiteralPath $serenaFixtureRoot -Recurse -Force}
    if(Test-Path -LiteralPath $syntheticRoot){Remove-Item -LiteralPath $syntheticRoot -Recurse -Force}
}
Assert-True (-not(Test-Path $healthRoot)) 'health fixture 必须在测试结束时清理'
$startJobViolations = [Collections.Generic.List[string]]::new()
foreach($testFile in Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.ps1' -File -Recurse) {
    if ($testFile.Name -ceq 'Test-HiddenConsoleHookLauncher.ps1') { continue }
    $testTokens = $null
    $testParseErrors = $null
    $testAst = [Management.Automation.Language.Parser]::ParseFile($testFile.FullName, [ref]$testTokens, [ref]$testParseErrors)
    Assert-True ($testParseErrors.Count -eq 0) "测试 AST 必须合法：$($testFile.FullName) / $($testParseErrors -join '; ')"
    foreach($commandAst in $testAst.FindAll({
        param($node)
        $node -is [Management.Automation.Language.CommandAst] -and $node.GetCommandName() -ceq 'Start-Job'
    }, $true)) {
        $startJobViolations.Add("$($testFile.FullName):$($commandAst.Extent.StartLineNumber)")
    }
}
Assert-True ($startJobViolations.Count -eq 0) "测试不得直接使用可能分配控制台的 Start-Job：$($startJobViolations -join ', ')"
'ok=True'
