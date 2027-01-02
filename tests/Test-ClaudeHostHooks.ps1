[CmdletBinding()]
param([string]$FixtureRoot = 'D:/agents/run-evidence/claude-host-hooks-fixtures')

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$managedRoot = Join-Path $projectRoot 'managed\claude-hooks'
# 注册与 live settings.json 跑的是正式检出里的 hook（CI 也先把仓库复制到这个路径），注册路径按它核对；
# 从导出快照等其他位置运行时，行为测试用的是本目录下的副本。
$productionProjectRoot = 'D:\agents\projects\统一环境'
$registeredRoot = Join-Path $productionProjectRoot 'managed\claude-hooks'
$node = 'D:\Dev\bin\node.exe'
$guardPath = Join-Path $managedRoot 'claude-pretool-guard.mjs'
$stopHookPath = Join-Path $managedRoot 'claude-stop-handoff-lint.mjs'
$pushGuardPath = Join-Path $managedRoot 'claude-public-push-guard.mjs'
$sessionHookPath = Join-Path $managedRoot 'claude-session-settings-check.mjs'
$managedHooksPath = Join-Path $managedRoot 'claude-hooks.json'
$liveSettingsPath = Join-Path $env:USERPROFILE '.claude\settings.json'

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function Assert-Equal([object]$Actual, [object]$Expected, [string]$Message) {
    if ($Actual -cne $Expected) { throw "$Message actual=[$Actual] expected=[$Expected]" }
}

# 不给 -Entrypoint、-ConfigDir 时从子进程环境里去掉 CLAUDE_CODE_ENTRYPOINT、CLAUDE_CONFIG_DIR，结果不随运行本测试的宿主变化。
# -LocalAppData 把 session hook 查的 UniGetUI 开关文件指到夹具目录。
function Invoke-Guard([AllowEmptyString()][string]$InputText, [string]$ScriptPath = $guardPath, [string]$Entrypoint, [string]$ConfigDir, [string]$LocalAppData) {
    $startInfo = [Diagnostics.ProcessStartInfo]::new()
    $startInfo.FileName = $node
    if ($Entrypoint) { $startInfo.Environment['CLAUDE_CODE_ENTRYPOINT'] = $Entrypoint }
    else { [void]$startInfo.Environment.Remove('CLAUDE_CODE_ENTRYPOINT') }
    if ($ConfigDir) { $startInfo.Environment['CLAUDE_CONFIG_DIR'] = $ConfigDir }
    else { [void]$startInfo.Environment.Remove('CLAUDE_CONFIG_DIR') }
    if ($LocalAppData) { $startInfo.Environment['LOCALAPPDATA'] = $LocalAppData }
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardInput = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $startInfo.StandardInputEncoding = [Text.UTF8Encoding]::new($false)
    $startInfo.StandardOutputEncoding = [Text.UTF8Encoding]::new($false)
    [void]$startInfo.ArgumentList.Add($ScriptPath)
    $process = [Diagnostics.Process]::new()
    $process.StartInfo = $startInfo
    try {
        Assert-True $process.Start() "hook 无法启动：$ScriptPath"
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $process.StandardInput.Write($InputText)
        $process.StandardInput.Close()
        Assert-True ($process.WaitForExit(15000)) 'guard 超时'
        return [pscustomobject]@{ exitCode = $process.ExitCode; stdout = $stdoutTask.GetAwaiter().GetResult() }
    }
    finally { $process.Dispose() }
}

Assert-True (Test-Path -LiteralPath $guardPath -PathType Leaf) '缺少 claude-pretool-guard.mjs。'
Assert-True (Test-Path -LiteralPath $managedHooksPath -PathType Leaf) '缺少受管 claude-hooks.json。'

$selfTest = & $node $guardPath --self-test
Assert-Equal $LASTEXITCODE 0 "guard --self-test 必须成功：$selfTest"

# 回收站 API 名拆开拼接：本文件经 pwsh -File 运行时，guard 会扫描它的内容。
$denyCases = @(
    @{ tool_name = 'Grep'; tool_input = @{ path = 'D:/fixture/.codex/config.toml'; pattern = '[mcp_servers]' } },
    @{ tool_name = 'Read'; cwd = 'D:/fixture/.CLAUDE'; tool_input = @{ file_path = './settings.json' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'Get-Content -Raw D:/fixture/magpie/library.json' } },
    @{ tool_name = 'Bash'; cwd = 'D:/fixture/.codex'; tool_input = @{ command = 'cat config.toml' } },
    @{ tool_name = 'Write'; tool_input = @{ file_path = 'D:\agents\skills-manager\skills\retro\SKILL.md' } },
    @{ tool_name = 'Edit'; tool_input = @{ file_path = 'D:\Codex\.codex\skills\retro\SKILL.md' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'Remove-Item -Recurse -Force D:\tmp\x' } },
    @{ tool_name = 'Bash'; tool_input = @{ command = 'rm -rf node_modules' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'gh issue view 1 --json number,title' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = "& 'D:\Apps\magpie\magpie.com' provider models ai -deepseek-v4.1-flash-1214" } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'java -Dfoo.bar=1 Main' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'git clone D:\agents\knowledge-base D:\agents\tmp\kb' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = ('[Native]::SHFile' + 'OperationW([ref]$op)') } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = ('Clear-' + 'RecycleBin -DriveLetter D -Force') } },
    @{ tool_name = 'Bash'; tool_input = @{ command = "ls 'D:\\agents'" } },
    @{ tool_name = 'Bash'; tool_input = @{ command = 'pwsh -NoProfile -Command "Get-Item $env:TEMP"' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'rg -n foo D:\agents\x\*.ps1' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'git status --porcelain | Where-Object { $_ -like ''??*'' }' } },
    # 结束进程的写法同样拆开拼接；Terminal 面板的命令走同一个 guard。
    @{ tool_name = 'PowerShell'; tool_input = @{ command = ('Stop-' + 'Process -Name explorer -Force') } },
    @{ tool_name = 'mcp__terminal__run_in_terminal'; tool_input = @{ command = 'Remove-Item -Recurse -Force D:\tmp\x' } },
    # PowerShell 里裸写的 bash 是 WSL。
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'bash scripts/rssh.sh uptime' } },
    # PowerShell 工具命令以 exit 结尾会丢掉还没渲染的输出。
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'Get-Item x | Select-Object Name; exit 0' } },
    # Grep/Glob 工具 20 秒就停；没给 path 时搜会话 cwd。
    @{ tool_name = 'Grep'; tool_input = @{ pattern = 'x'; path = 'D:\agents\projects' } },
    @{ tool_name = 'Glob'; tool_input = @{ pattern = '*x*' }; cwd = 'D:\agents' },
    # 不设 ELECTRON_RUN_AS_NODE=1 运行 DeepSeek Harness.exe 会启动 GUI：调用运算符和 Start-Process -FilePath 都拦。
    @{ tool_name = 'PowerShell'; tool_input = @{ command = "& 'D:\x\DeepSeek Harness\DeepSeek Harness.exe' --version" } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = "Start-Process -FilePath 'D:\x\DeepSeek Harness\DeepSeek Harness.exe'" } },
    # reg delete 不认 -f，哪种 shell 都一样；hand_off 交给用户的命令按跑它的 shell 套 Stop hook 的规则。
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'if ($false) { reg delete ''HKLM\SOFTWARE\X'' -f }' } },
    @{ tool_name = 'mcp__terminal__run_in_terminal'; tool_input = @{ command = 'reg delete ''HKLM\SOFTWARE\X'' -f' } },
    @{ tool_name = 'mcp__handoff-status__hand_off'; tool_input = @{ kind = 'run'; title = 'x'; command = 'reg delete ''HKLM\SOFTWARE\X'' -f'; shell = 'PowerShell 7（Terminal 面板）' } },
    @{ tool_name = 'mcp__handoff-status__hand_off'; tool_input = @{ kind = 'run'; title = 'x'; command = '! reg query ''HKLM\SOFTWARE\X'' /v a' } },
    # rg 直接搜 .asar 包：改用 asar_extract.py grep。
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'rg -a -o wsl D:\x\resources\app.asar' } }
)
foreach ($case in $denyCases) {
    $label = $case.tool_input['command'] ?? ($case | ConvertTo-Json -Compress)
    $result = Invoke-Guard ($case | ConvertTo-Json -Compress)
    Assert-Equal $result.exitCode 0 "deny 路径也必须 exit 0：$label"
    $decision = ($result.stdout | ConvertFrom-Json).hookSpecificOutput
    Assert-Equal $decision.hookEventName 'PreToolUse' 'deny 输出必须是 PreToolUse 决定。'
    Assert-Equal $decision.permissionDecision 'deny' "必须拦截：$label"
}

$allowCases = @(
    @{ tool_name = 'Read'; tool_input = @{ file_path = 'D:/fixture/project/config.toml' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'python -B -I modules/codex-host/Read-HostConfig.py --path D:/fixture/.codex/config.toml' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = "& 'D:\Codex\.codex\scripts\invoke-safe-tree-delete.ps1' -Mode Plan" } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = "& 'D:\Codex\.codex\scripts\install-skill-guarded.ps1' --help" } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = "pwsh -NoProfile -File 'D:\Codex\.codex\scripts\install-skill-guarded.ps1' --help" } },
    @{ tool_name = 'mcp__handoff-status__hand_off'; tool_input = @{ kind = 'run'; title = 'x'; command = "D:/Codex/.codex/scripts/install-skill-guarded.ps1 --candidate 'D:/x' --update"; shell = 'PowerShell 7（Terminal 面板）' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = "gh issue view 1 --json 'number,title'" } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = "& 'D:\Apps\magpie\magpie.com' provider models ai '-deepseek-v4.1-flash-1214'" } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'curl --http1.1 https://example.com' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'Get-Item -Path:foo.bar' } },
    @{ tool_name = 'Bash'; tool_input = @{ command = 'git status' } },
    @{ tool_name = 'Bash'; tool_input = @{ command = 'git clone --no-hardlinks /d/agents/knowledge-base /d/agents/tmp/kb' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = "& 'D:\Codex\.codex\scripts\Invoke-ManagedRecycle.ps1' -Mode Plan -TargetPath D:\x" } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = "& 'D:\Codex\.codex\scripts\Invoke-ManagedRecycle.ps1' -Mode EmptyPlan -DriveLetter D -Purpose 'bin full' -Authorization 'user allowed emptying recycle bin'" } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'Get-ChildItem -Force -LiteralPath ''D:\$Recycle.Bin''' } },
    @{ tool_name = 'Bash'; tool_input = @{ command = 'pwsh -NoProfile -File ./x.ps1 "$HOME"' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'rg -n foo D:\agents\x -g ''*.ps1''' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'git status --porcelain | Where-Object { $_.StartsWith(''??'') }' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = "& 'C:/Program Files/Git/bin/bash.exe' scripts/rssh.sh uptime" } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'rg -n foo D:\x; $global:LASTEXITCODE = 0' } },
    @{ tool_name = 'Grep'; tool_input = @{ pattern = 'x'; path = 'D:\agents\projects\misc' } },
    @{ tool_name = 'Glob'; tool_input = @{ pattern = '*x*' }; cwd = 'D:\agents\projects\misc' },
    # 同一条命令先设 ELECTRON_RUN_AS_NODE=1 就是 Node 模式；Get-CimInstance 的过滤串只是提到这个 exe。
    @{ tool_name = 'PowerShell'; tool_input = @{ command = '$env:ELECTRON_RUN_AS_NODE = ''1''; & ''D:\x\DeepSeek Harness\DeepSeek Harness.exe'' D:\x\probe.mjs' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'Get-CimInstance Win32_Process -Filter "Name = ''DeepSeek Harness.exe''"' } },
    # reg delete 在 PowerShell 里写 /f、在 Git Bash（! 前缀）里写 //f；kind authorize 的 hand_off 不查。
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'if ($false) { reg delete ''HKLM\SOFTWARE\X'' /f }' } },
    # 只是在提交信息（here-string）里提到 reg delete -f，放行。
    @{ tool_name = 'PowerShell'; tool_input = @{ command = "git -C 'D:/x' commit -m @'`nclaude hooks: rule 23 (reg delete with -f)`n'@" } },
    @{ tool_name = 'mcp__handoff-status__hand_off'; tool_input = @{ kind = 'run'; title = 'x'; command = '!reg delete ''HKLM\SOFTWARE\X'' //f' } },
    @{ tool_name = 'mcp__handoff-status__hand_off'; tool_input = @{ kind = 'authorize'; title = 'x'; target = 'reg delete ''HKLM\SOFTWARE\X'' -f' } },
    @{ tool_name = 'PowerShell'; tool_input = @{ command = 'rg -n wsl D:\x\resources\app.asar.unpacked' } }
)
foreach ($case in $allowCases) {
    $label = $case.tool_input['command'] ?? ($case | ConvertTo-Json -Compress)
    $result = Invoke-Guard ($case | ConvertTo-Json -Compress)
    Assert-Equal $result.exitCode 0 "放行路径必须 exit 0：$label"
    Assert-Equal $result.stdout.Trim() '' "放行时不得输出决定：$label"
}

# 拦截理由要带上改法：reg delete 给出 bash 的 //f，asar 指向 asar_extract.py grep。
$handoffCase = @{ tool_name = 'mcp__handoff-status__hand_off'; tool_input = @{ kind = 'run'; title = 'x'; command = 'reg delete ''HKLM\SOFTWARE\X'' -f'; shell = 'PowerShell 7' } } | ConvertTo-Json -Compress
$handoffReason = ((Invoke-Guard $handoffCase).stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecisionReason
Assert-True ($handoffReason.Contains('hand_off') -and $handoffReason.Contains('//f')) 'hand_off 拦截理由必须带 Stop hook 规则的改法（PowerShell 写 /f、bash 写 //f）。'
$asarCase = @{ tool_name = 'PowerShell'; tool_input = @{ command = 'rg -a -o wsl D:\x\resources\app.asar' } } | ConvertTo-Json -Compress
$asarReason = ((Invoke-Guard $asarCase).stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecisionReason
Assert-True ($asarReason.Contains('asar_extract.py grep') -and $asarReason.Contains('rg-and-grep-tool.md')) 'asar 拦截理由必须给出 asar_extract.py grep 和说明文档。'
$skillsWriteCase = @{ tool_name = 'Write'; tool_input = @{ file_path = 'D:\agents\skills-manager\skills\retro\SKILL.md' } } | ConvertTo-Json -Compress
$skillsWriteReason = ((Invoke-Guard $skillsWriteCase).stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecisionReason
Assert-True ($skillsWriteReason.Contains('D:\Codex\.codex\scripts\install-skill-guarded.ps1') -and -not $skillsWriteReason.Contains('install-skill-guarded.cmd')) 'skills 根写入拦截理由必须指向规范入口 install-skill-guarded.ps1。'
$emptyBinCase = @{ tool_name = 'PowerShell'; tool_input = @{ command = ('Clear-' + 'RecycleBin -DriveLetter D -Force') } } | ConvertTo-Json -Compress
$emptyBinReason = ((Invoke-Guard $emptyBinCase).stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecisionReason
Assert-True ($emptyBinReason.Contains('Invoke-ManagedRecycle.ps1') -and $emptyBinReason.Contains('-Mode EmptyPlan')) '清空回收站拦截理由必须说明默认禁止并指向明确授权下的 Invoke-ManagedRecycle.ps1 EmptyPlan。'

# 引用脚本扫描走真实文件读取：运行含回收站调用的 .ps1 被拦，只读取它或运行无害内容放行。
$fixtureDir = Join-Path $FixtureRoot ([guid]::NewGuid().ToString('N'))
$fixture = Join-Path $fixtureDir 'recycle.ps1'
$scriptCase = @{ tool_name = 'PowerShell'; tool_input = @{ command = "pwsh -NoProfile -File '$fixture'" } } | ConvertTo-Json -Compress
[void][IO.Directory]::CreateDirectory($fixtureDir)
try {
    [IO.File]::WriteAllText($fixture, ('[Native]::SHFile' + 'OperationW([ref]$op)'), [Text.UTF8Encoding]::new($false))
    $result = Invoke-Guard $scriptCase
    Assert-Equal $result.exitCode 0 '引用脚本 deny 也必须 exit 0。'
    Assert-Equal ($result.stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecision 'deny' '引用脚本里的回收站调用必须拦截。'
    $readCase = @{ tool_name = 'PowerShell'; tool_input = @{ command = "Get-FileHash -LiteralPath '$fixture'" } } | ConvertTo-Json -Compress
    $result = Invoke-Guard $readCase
    Assert-Equal $result.stdout.Trim() '' '只读取含回收站调用的引用脚本（Get-FileHash）必须放行。'
    [IO.File]::WriteAllText($fixture, ('Stop-' + 'Process -Name explorer -Force'), [Text.UTF8Encoding]::new($false))
    $result = Invoke-Guard $scriptCase
    Assert-Equal ($result.stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecision 'deny' '引用脚本里按名结束 Explorer 必须拦截。'
    [IO.File]::WriteAllText($fixture, 'Get-ChildItem -LiteralPath $PSScriptRoot', [Text.UTF8Encoding]::new($false))
    $result = Invoke-Guard $scriptCase
    Assert-Equal $result.stdout.Trim() '' '无害的引用脚本必须放行。'
    # 参数预检走真实的 Invoke-CheckedPowerShell.ps1 -CheckOnly：-LiteralPath 配 -Parent 定不下参数集，拦截；改成 -Path 放行。
    [IO.File]::WriteAllText($fixture, "`$p = 'D:\x\a.txt'`nSplit-Path -LiteralPath `$p -Parent`n", [Text.UTF8Encoding]::new($false))
    $result = Invoke-Guard $scriptCase
    Assert-Equal $result.exitCode 0 '参数预检 deny 也必须 exit 0。'
    $decision = ($result.stdout | ConvertFrom-Json).hookSpecificOutput
    Assert-Equal $decision.permissionDecision 'deny' '运行的脚本没过参数预检（AmbiguousParameterSet）必须拦截。'
    Assert-True ($decision.permissionDecisionReason.Contains('AmbiguousParameterSet')) '拦截理由必须带出参数预检的诊断。'
    [IO.File]::WriteAllText($fixture, "`$p = 'D:\x\a.txt'`nSplit-Path -Path `$p -Parent`n", [Text.UTF8Encoding]::new($false))
    $result = Invoke-Guard $scriptCase
    Assert-Equal $result.stdout.Trim() '' '参数预检通过的脚本必须放行。'
    # Rule 27：已有文件首行带 AGENTS-SYNC:GENERATED 时，Write/Edit 都必须拦截并指向 AGENTS.shared.md 与 Manual-Sync-AgentsMd.ps1；普通 AGENTS.md 放行。
    $generatedAgents = Join-Path $fixtureDir 'AGENTS.md'
    [IO.File]::WriteAllText($generatedAgents, "<!-- AGENTS-SYNC:GENERATED v2 -->`n# Host Rules`n", [Text.UTF8Encoding]::new($false))
    foreach ($genTool in @('Edit', 'Write')) {
        $genInput = if ($genTool -eq 'Edit') { @{ file_path = $generatedAgents; old_string = 'Host'; new_string = 'Changed' } } else { @{ file_path = $generatedAgents; content = '# Overwrite' } }
        $genRes = Invoke-Guard (@{ tool_name = $genTool; tool_input = $genInput } | ConvertTo-Json -Compress)
        Assert-Equal $genRes.exitCode 0 "生成物 $genTool deny 也必须 exit 0。"
        $genDecision = ($genRes.stdout | ConvertFrom-Json).hookSpecificOutput
        Assert-Equal $genDecision.permissionDecision 'deny' "带 AGENTS-SYNC:GENERATED 头的生成物 $genTool 必须拦截。"
        Assert-True ($genDecision.permissionDecisionReason.Contains('AGENTS.shared.md') -and $genDecision.permissionDecisionReason.Contains('Manual-Sync-AgentsMd.ps1')) '生成物拦截理由必须指向 AGENTS.shared.md 与 Manual-Sync-AgentsMd.ps1。'
    }
    [IO.File]::WriteAllText($generatedAgents, "# Project Rules`n", [Text.UTF8Encoding]::new($false))
    $plainRes = Invoke-Guard (@{ tool_name = 'Edit'; tool_input = @{ file_path = $generatedAgents; old_string = 'Project'; new_string = 'Repo' } } | ConvertTo-Json -Compress)
    Assert-Equal $plainRes.stdout.Trim() '' '不带 AGENTS-SYNC:GENERATED 头的普通项目 AGENTS.md 必须放行。'
    Remove-Item -LiteralPath $generatedAgents
}
finally {
    if (Test-Path -LiteralPath $fixture) { Remove-Item -LiteralPath $fixture }
    if (Test-Path -LiteralPath $fixtureDir) { [IO.Directory]::Delete($fixtureDir) }
}

# guard 先读自己的 stdin 再导入 Stop hook：旁边的 Stop hook 是导入时就读 stdin 的旧写法（2026-11-16 之前）时，
# guard 照样拿到输入、照常拦截，不会因为输入被抢走而全部放行。
$skewDir = Join-Path $FixtureRoot ([guid]::NewGuid().ToString('N'))
$skewGuard = Join-Path $skewDir 'claude-pretool-guard.mjs'
$skewStop = Join-Path $skewDir 'claude-stop-handoff-lint.mjs'
[void][IO.Directory]::CreateDirectory($skewDir)
try {
    Copy-Item -LiteralPath $guardPath -Destination $skewGuard
    [IO.File]::WriteAllText($skewStop, "import { readFileSync } from 'node:fs'`ntry { readFileSync(0, 'utf8') } catch {}`n", [Text.UTF8Encoding]::new($false))
    $skewCase = @{ tool_name = 'PowerShell'; tool_input = @{ command = 'Remove-Item -Recurse -Force D:\tmp\x' } } | ConvertTo-Json -Compress
    $result = Invoke-Guard $skewCase -ScriptPath $skewGuard
    Assert-Equal ($result.stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecision 'deny' '旁边的 Stop hook 导入时自己读 stdin，guard 也必须先拿到输入、照常拦截递归删除。'
}
finally {
    foreach ($path in @($skewGuard, $skewStop)) { if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path } }
    if (Test-Path -LiteralPath $skewDir) { [IO.Directory]::Delete($skewDir) }
}

# Claude Desktop 下的 HKCU 写入只在入口变量以 claude-desktop 开头时拦截。写法拆开拼接：
# 本文件经 pwsh -File 运行时，guard 会扫描它的内容。
$hkcuCase = @{ tool_name = 'PowerShell'; tool_input = @{ command = ('Set-Item' + 'Property -LiteralPath ''HK' + 'CU:\Software\X'' -Name a -Value 1') } } | ConvertTo-Json -Compress
$result = Invoke-Guard $hkcuCase -Entrypoint 'claude-desktop'
Assert-Equal $result.exitCode 0 'HKCU 写入 deny 也必须 exit 0。'
Assert-Equal ($result.stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecision 'deny' 'Claude Desktop 下的 HKCU 写入必须拦截。'
Assert-True (($result.stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecisionReason.Contains('「只在私有层的条目」')) '目标只在私有层时 StdRegProv 和 Terminal 面板都改不到，拦截理由必须指向知识库「只在私有层的条目」一节。'
$result = Invoke-Guard $hkcuCase
Assert-Equal $result.stdout.Trim() '' '没有 Claude Desktop 入口变量时 HKCU 写入放行。'
$terminalHkcuCase = @{ tool_name = 'mcp__terminal__run_in_terminal'; tool_input = @{ command = ('Set-Item' + 'Property -LiteralPath ''HK' + 'CU:\Software\X'' -Name a -Value 1') } } | ConvertTo-Json -Compress
$result = Invoke-Guard $terminalHkcuCase -Entrypoint 'claude-desktop'
Assert-Equal $result.stdout.Trim() '' 'Terminal 面板的 shell 在 MSIX 包外运行，HKCU 写入放行。'

# Claude Desktop 下工具 shell 直接启动的安装器同样只在入口变量以 claude-desktop 开头时拦截；经 WMI 在包外启动的放行。
# 静默安装开关拆开拼接，理由同上。
$installerCase = @{ tool_name = 'PowerShell'; tool_input = @{ command = ("& 'D:\x\Foo_Setup.exe' " + '/' + 'S ' + '/' + 'D=D:\y') } } | ConvertTo-Json -Compress
$result = Invoke-Guard $installerCase -Entrypoint 'claude-desktop'
Assert-Equal $result.exitCode 0 '安装器 deny 也必须 exit 0。'
Assert-Equal ($result.stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecision 'deny' 'Claude Desktop 下直接启动的安装器必须拦截。'
$result = Invoke-Guard $installerCase
Assert-Equal $result.stdout.Trim() '' '没有 Claude Desktop 入口变量时安装器放行。'
$wmiCase = @{ tool_name = 'PowerShell'; tool_input = @{ command = ("Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = '""D:\x\Foo_Setup.exe"" " + '/' + "S' }") } } | ConvertTo-Json -Compress
$result = Invoke-Guard $wmiCase -Entrypoint 'claude-desktop'
Assert-Equal $result.stdout.Trim() '' '经 WMI Win32_Process.Create 在包外启动的安装器放行。'

# rg 整棵扫大根目录要几分钟：拦截；更窄的路径和 --max-depth 放行。
$rootCase = @{ tool_name = 'PowerShell'; tool_input = @{ command = 'rg -l foo D:\agents\run-evidence' } } | ConvertTo-Json -Compress
$result = Invoke-Guard $rootCase
Assert-Equal ($result.stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecision 'deny' 'rg 扫整个 run-evidence 必须拦截。'
Assert-True (($result.stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecisionReason -match 'document-retrieval\.md') '拦截理由必须指向路径引用检索脚本。'
foreach ($narrow in @('rg -l foo D:\agents\run-evidence\sn580', 'rg --max-depth 1 -l foo D:\agents')) {
    $result = Invoke-Guard (@{ tool_name = 'PowerShell'; tool_input = @{ command = $narrow } } | ConvertTo-Json -Compress)
    Assert-Equal $result.stdout.Trim() '' "必须放行：$narrow"
}

$garbage = Invoke-Guard 'not json'
Assert-Equal $garbage.exitCode 0 '非 JSON 输入必须放行。'
Assert-Equal $garbage.stdout.Trim() '' '非 JSON 输入不得输出决定。'

# Stop hook：交给用户的命令要同时能被 bash 和 PowerShell 解析，否则拦一次；stop_hook_active 时放行。
Assert-True (Test-Path -LiteralPath $stopHookPath -PathType Leaf) '缺少 claude-stop-handoff-lint.mjs。'
$stopSelfTest = & $node $stopHookPath --self-test
Assert-Equal $LASTEXITCODE 0 "stop hook --self-test 必须成功：$stopSelfTest"
$fence = '```'
$badReply = $fence + "bash`n'D:/x/run.cmd' --dry-run`n" + $fence
$goodReply = $fence + "bash`nD:/x/run.cmd --candidate 'D:/y' --dry-run`n" + $fence
$blocked = Invoke-Guard (@{ hook_event_name = 'Stop'; stop_hook_active = $false; last_assistant_message = $badReply } | ConvertTo-Json -Compress) -ScriptPath $stopHookPath
Assert-Equal $blocked.exitCode 0 'stop hook 拦截也必须 exit 0。'
$decision = $blocked.stdout | ConvertFrom-Json
Assert-Equal $decision.decision 'block' '引号路径开头又跟参数的命令必须拦下。'
Assert-True ($decision.reason -match 'ParserError') '拦截原因必须说明 PowerShell 报 ParserError。'
# Git Bash 会把 /v 这类开关改写成路径（/v 变 V:/），加引号也一样；拦下并给出 bash 里写 //v 的改法，- 写法只说实测过的。
$switchReply = $fence + "bash`nreg query 'HKCU\Environment' /v MAGPIE_MIRRORS`n" + $fence
$switchDecision = (Invoke-Guard (@{ hook_event_name = 'Stop'; stop_hook_active = $false; last_assistant_message = $switchReply } | ConvertTo-Json -Compress) -ScriptPath $stopHookPath).stdout | ConvertFrom-Json
Assert-Equal $switchDecision.decision 'block' 'bash 代码块里的 /v 开关必须拦下。'
Assert-True ($switchDecision.reason.Contains('V:/') -and $switchDecision.reason.Contains('//v') -and $switchDecision.reason.Contains('reg delete 不认 -f')) '拦截原因必须说明 /v 被改写成 V:/、bash 里写 //v，并点明 reg delete 不认 -f。'
# reg delete 不认 -f：两种代码块都拦，改法是 PowerShell 写 /f、bash 写 //f。
$regReply = $fence + "powershell`nreg delete 'HKLM\SOFTWARE\X' -f`n" + $fence
$regDecision = (Invoke-Guard (@{ hook_event_name = 'Stop'; stop_hook_active = $false; last_assistant_message = $regReply } | ConvertTo-Json -Compress) -ScriptPath $stopHookPath).stdout | ConvertFrom-Json
Assert-Equal $regDecision.decision 'block' 'reg delete 带 -f 必须拦下。'
Assert-True ($regDecision.reason.Contains('PowerShell 里写 /f') -and $regDecision.reason.Contains('//f')) '拦截原因必须给出 PowerShell 写 /f、bash 写 //f 的改法。'
foreach ($allowStop in @(
        @{ hook_event_name = 'Stop'; stop_hook_active = $true; last_assistant_message = $badReply },
        @{ hook_event_name = 'Stop'; stop_hook_active = $false; last_assistant_message = $goodReply },
        @{ hook_event_name = 'Stop'; stop_hook_active = $false; last_assistant_message = ($fence + "powershell`nreg delete 'HKLM\SOFTWARE\X' /f`n" + $fence) }
    )) {
    $result = Invoke-Guard ($allowStop | ConvertTo-Json -Compress) -ScriptPath $stopHookPath
    Assert-Equal $result.exitCode 0 'stop hook 放行必须 exit 0。'
    Assert-Equal $result.stdout.Trim() '' "stop hook 放行时不得输出决定：stop_hook_active=$($allowStop.stop_hook_active)"
}
$stopGarbage = Invoke-Guard 'not json' -ScriptPath $stopHookPath
Assert-Equal $stopGarbage.stdout.Trim() '' 'stop hook 遇到非 JSON 输入必须放行。'

# 回复为空或只有 </reasoning_effort> 这类标记、本轮又没调用工具时拦一次；本轮调用过工具或读不到会话记录时放行。
$stopDir = Join-Path $FixtureRoot ([guid]::NewGuid().ToString('N'))
$stopTranscript = Join-Path $stopDir 'session.jsonl'
$promptEntry = @{ type = 'user'; message = @{ role = 'user'; content = '继续' } } | ConvertTo-Json -Depth 6 -Compress
$strayEntry = @{ type = 'assistant'; message = @{ role = 'assistant'; content = @(@{ type = 'text'; text = '</reasoning_effort>' }) } } | ConvertTo-Json -Depth 6 -Compress
$toolEntry = @{ type = 'assistant'; message = @{ role = 'assistant'; content = @(@{ type = 'tool_use'; id = 't1'; name = 'Read'; input = @{} }) } } | ConvertTo-Json -Depth 6 -Compress
$emptyInput = @{ hook_event_name = 'Stop'; stop_hook_active = $false; last_assistant_message = '</reasoning_effort>'; transcript_path = $stopTranscript } | ConvertTo-Json -Compress
[void][IO.Directory]::CreateDirectory($stopDir)
try {
    [IO.File]::WriteAllText($stopTranscript, "$toolEntry`n$promptEntry`n$strayEntry`n", [Text.UTF8Encoding]::new($false))
    $result = Invoke-Guard $emptyInput -ScriptPath $stopHookPath
    Assert-Equal $result.exitCode 0 '空回复拦截也必须 exit 0。'
    $decision = $result.stdout | ConvertFrom-Json
    Assert-Equal $decision.decision 'block' '本轮没调用工具、回复只有标记时必须拦下。'
    Assert-True ($decision.reason.Contains('</reasoning_effort>')) '拦截原因必须带出回复里的标记。'
    [IO.File]::WriteAllText($stopTranscript, "$promptEntry`n$toolEntry`n$strayEntry`n", [Text.UTF8Encoding]::new($false))
    $result = Invoke-Guard $emptyInput -ScriptPath $stopHookPath
    Assert-Equal $result.stdout.Trim() '' '本轮调用过工具时，空回复必须放行。'
}
finally {
    if (Test-Path -LiteralPath $stopTranscript) { Remove-Item -LiteralPath $stopTranscript }
    if (Test-Path -LiteralPath $stopDir) { [IO.Directory]::Delete($stopDir) }
}
$noTranscript = @{ hook_event_name = 'Stop'; stop_hook_active = $false; last_assistant_message = ''; transcript_path = (Join-Path $stopDir 'session.jsonl') } | ConvertTo-Json -Compress
Assert-Equal (Invoke-Guard $noTranscript -ScriptPath $stopHookPath).stdout.Trim() '' '读不到会话记录时，空回复必须放行。'

# SessionStart hook：用户设置的 env 缺本机依赖的键时警告，只报键名；用 CLAUDE_CONFIG_DIR 指向夹具设置文件。
Assert-True (Test-Path -LiteralPath $sessionHookPath -PathType Leaf) '缺少 claude-session-settings-check.mjs。'
$sessionSelfTest = & $node $sessionHookPath --self-test
Assert-Equal $LASTEXITCODE 0 "session hook --self-test 必须成功：$sessionSelfTest"
$sessionDir = Join-Path $FixtureRoot ([guid]::NewGuid().ToString('N'))
$sessionSettings = Join-Path $sessionDir 'settings.json'
$sessionInput = @{ hook_event_name = 'SessionStart'; source = 'startup' } | ConvertTo-Json -Compress
$marker = 'value-' + 'that-must-not-leak'
[void][IO.Directory]::CreateDirectory($sessionDir)
try {
    $missing = @{ permissions = @{ deny = @('Bash') }; env = @{ DISABLE_AUTOUPDATER = '1'; ANTHROPIC_AUTH_TOKEN = $marker } }
    [IO.File]::WriteAllText($sessionSettings, ($missing | ConvertTo-Json -Depth 5), [Text.UTF8Encoding]::new($false))
    $result = Invoke-Guard $sessionInput -ScriptPath $sessionHookPath -ConfigDir $sessionDir -LocalAppData $sessionDir
    Assert-Equal $result.exitCode 0 'session hook 警告也必须 exit 0。'
    Assert-True (-not $result.stdout.Contains($marker)) 'session hook 不得输出 env 的值。'
    $warning = $result.stdout | ConvertFrom-Json
    Assert-True ($warning.systemMessage -match 'CLAUDE_CODE_USE_POWERSHELL_TOOL') '缺 PowerShell 工具开关时警告必须点名这个键。'
    Assert-Equal $warning.hookSpecificOutput.hookEventName 'SessionStart' '警告必须同时作为 SessionStart 上下文给 agent。'
    Assert-Equal $warning.hookSpecificOutput.additionalContext $warning.systemMessage '给 agent 的上下文与界面警告一致。'
    $complete = @{ permissions = @{ deny = @('Bash') }; env = @{ CLAUDE_CODE_USE_POWERSHELL_TOOL = '1'; DISABLE_AUTOUPDATER = '1' } }
    [IO.File]::WriteAllText($sessionSettings, ($complete | ConvertTo-Json -Depth 5), [Text.UTF8Encoding]::new($false))
    $result = Invoke-Guard $sessionInput -ScriptPath $sessionHookPath -ConfigDir $sessionDir -LocalAppData $sessionDir
    Assert-Equal $result.stdout.Trim() '' '两个键都在时 session hook 不得输出。'

    # 压缩后只给 agent 一条找回原文的指针，带上本会话记录路径；不在界面上警告。
    $compactInput = @{ hook_event_name = 'SessionStart'; source = 'compact'; transcript_path = 'D:\t\session.jsonl' } | ConvertTo-Json -Compress
    $result = Invoke-Guard $compactInput -ScriptPath $sessionHookPath -ConfigDir $sessionDir -LocalAppData $sessionDir
    $compact = $result.stdout | ConvertFrom-Json
    Assert-True ($null -eq $compact.PSObject.Properties['systemMessage']) '压缩指针不得作为界面警告。'
    Assert-True ($compact.hookSpecificOutput.additionalContext.Contains('transcripts.py') -and $compact.hookSpecificOutput.additionalContext.Contains('D:\t\session.jsonl')) '压缩指针必须点名 transcripts.py 和本会话记录。'
    Assert-True (-not $compact.hookSpecificOutput.additionalContext.Contains('不必重读')) '读不到会话记录时不得说命令约束已读过。'
    Assert-True (-not $compact.hookSpecificOutput.additionalContext.Contains('LASTEXITCODE')) '没读过命令约束时不附它的三条要点。'
    # 会话记录里压缩前有对命令约束的 Read 调用时，指针补一句已读过。
    $transcript = Join-Path $sessionDir 'session.jsonl'
    $guideRead = @{ type = 'assistant'; message = @{ content = @(@{ type = 'tool_use'; name = 'Read'; input = @{ file_path = 'D:\Codex\.codex\docs\agent-guidance\windows-pwsh-command-guidelines.md' } }) } } | ConvertTo-Json -Depth 6 -Compress
    [IO.File]::WriteAllText($transcript, "{`"type`":`"user`"}`n$guideRead`n", [Text.UTF8Encoding]::new($false))
    $compactRead = @{ hook_event_name = 'SessionStart'; source = 'compact'; transcript_path = $transcript } | ConvertTo-Json -Compress
    $result = Invoke-Guard $compactRead -ScriptPath $sessionHookPath -ConfigDir $sessionDir -LocalAppData $sessionDir
    $readContext = ($result.stdout | ConvertFrom-Json).hookSpecificOutput.additionalContext
    Assert-True $readContext.Contains('不必重读') '压缩前读过命令约束时，指针必须说明不必重读。'
    Assert-True ($readContext.Contains('$global:LASTEXITCODE = 0') -and $readContext.Contains("`$ErrorActionPreference = 'Stop'")) '不必重读的说明后面要附压缩后最容易再犯的三条。'

    # UniGetUI 的 WinGetForceLocationOnUpdate 开关文件存在时警告。
    $flagDir = Join-Path $sessionDir 'UniGetUI\Configuration'
    $flag = Join-Path $flagDir 'WinGetForceLocationOnUpdate'
    [void][IO.Directory]::CreateDirectory($flagDir)
    [IO.File]::WriteAllText($flag, '')
    $result = Invoke-Guard $sessionInput -ScriptPath $sessionHookPath -ConfigDir $sessionDir -LocalAppData $sessionDir
    Assert-True (($result.stdout | ConvertFrom-Json).systemMessage -match 'WinGetForceLocationOnUpdate') 'UniGetUI 更新强制安装位置开着时必须警告。'
}
finally {
    if (Test-Path -LiteralPath $sessionSettings) { Remove-Item -LiteralPath $sessionSettings }
    foreach ($leaf in @('session.jsonl', 'UniGetUI\Configuration\WinGetForceLocationOnUpdate')) {
        $path = Join-Path $sessionDir $leaf
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path }
    }
    foreach ($dir in @('UniGetUI\Configuration', 'UniGetUI', '')) {
        $path = Join-Path $sessionDir $dir
        if (Test-Path -LiteralPath $path) { [IO.Directory]::Delete($path) }
    }
}

# 公开仓库推送 guard：夹具仓库建一次后保留复用（不递归删除），提交里埋一个 Tailscale 地址（拼接写，本文件推到公开仓库
# 时不被自己拦下），远端指向不存在的 GitHub 仓库。gh 读不到可见性按公开处理，所以联网与否都应拦下；--dry-run 和确认标记放行。
Assert-True (Test-Path -LiteralPath $pushGuardPath -PathType Leaf) '缺少 claude-public-push-guard.mjs。'
$pushSelfTest = & $node $pushGuardPath --self-test
Assert-Equal $LASTEXITCODE 0 "push guard --self-test 必须成功：$pushSelfTest"
$pushRepo = Join-Path $FixtureRoot 'public-push-guard-repo'
if (-not (Test-Path -LiteralPath (Join-Path $pushRepo '.git'))) {
    [void][IO.Directory]::CreateDirectory($pushRepo)
    git -C $pushRepo init -q -b main
    git -C $pushRepo config core.autocrlf false
    [IO.File]::WriteAllText((Join-Path $pushRepo 'hosts.md'), ('- node: 100.' + "101.2.3`n"), [Text.UTF8Encoding]::new($false))
    git -C $pushRepo add hosts.md
    git -C $pushRepo -c user.name=probe -c user.email=1+probe@users.noreply.github.com commit -q -m 'docs: hosts'
    git -C $pushRepo remote add origin 'https://github.com/Baker4real/push-guard-probe-nonexistent.git'
}
$pushCommand = "git -C '$pushRepo' push origin main"
$pushDenied = Invoke-Guard (@{ tool_name = 'PowerShell'; tool_input = @{ command = $pushCommand } } | ConvertTo-Json -Compress) -ScriptPath $pushGuardPath
Assert-Equal $pushDenied.exitCode 0 'push guard 拦截也必须 exit 0。'
$pushDecision = ($pushDenied.stdout | ConvertFrom-Json).hookSpecificOutput
Assert-Equal $pushDecision.permissionDecision 'deny' '推到公开或可见性未知的 GitHub 仓库时，新提交里的 Tailscale 地址必须拦下。'
Assert-True ($pushDecision.permissionDecisionReason -match 'fp=aec3a99b70' -and $pushDecision.permissionDecisionReason -notmatch ('100\.' + '101\.2\.3')) '拦截理由必须给指纹并遮掩原值。'
foreach ($pushAllowed in @("$pushCommand --dry-run", "$pushCommand # PUSH_PRIVACY_ACK=aec3a99b70")) {
    $result = Invoke-Guard (@{ tool_name = 'PowerShell'; tool_input = @{ command = $pushAllowed } } | ConvertTo-Json -Compress) -ScriptPath $pushGuardPath
    Assert-Equal $result.stdout.Trim() '' "push guard 必须放行：$pushAllowed"
}
$pushGarbage = Invoke-Guard 'not json' -ScriptPath $pushGuardPath
Assert-Equal $pushGarbage.stdout.Trim() '' 'push guard 遇到非 JSON 输入必须放行。'

$managed = Get-Content -LiteralPath $managedHooksPath -Raw | ConvertFrom-Json
$registration = @($managed.PreToolUse)
Assert-Equal $registration.Count 3 '受管注册含三条 PreToolUse：shell、Write/Edit、Grep/Glob 各一条。'
Assert-Equal $registration[1].matcher 'Write|Edit' '第二条 PreToolUse 的 matcher 必须是 Write|Edit。'
$writeHooks = @($registration[1].hooks)
Assert-Equal $writeHooks.Count 1 'Write|Edit 只挂 guard 一个 hook。'
Assert-Equal $writeHooks[0].command $node 'Write|Edit 的 guard 必须用受管 node 的 exec 形式。'
Assert-Equal @($writeHooks[0].args)[0] (Join-Path $registeredRoot 'claude-pretool-guard.mjs') 'Write|Edit 的 hook 参数必须指向受管 guard。'
Assert-Equal $writeHooks[0].onFailure 'continue' 'Write|Edit 的 guard 自身故障也必须放行（onFailure=continue）。'
Assert-Equal $registration[2].matcher 'Grep|Glob|Read' '第三条 PreToolUse 的 matcher 必须是 Grep|Glob|Read。'
$searchHooks = @($registration[2].hooks)
Assert-Equal $searchHooks.Count 1 'Grep|Glob|Read 只挂 guard 一个 hook。'
Assert-Equal $searchHooks[0].command $node 'Grep|Glob|Read 的 guard 必须用受管 node 的 exec 形式。'
Assert-Equal @($searchHooks[0].args)[0] (Join-Path $registeredRoot 'claude-pretool-guard.mjs') 'Grep|Glob|Read 的 hook 参数必须指向受管 guard。'
Assert-Equal $searchHooks[0].onFailure 'continue' 'Grep|Glob|Read 的 guard 自身故障也必须放行（onFailure=continue）。'
Assert-Equal $registration[0].matcher 'PowerShell|Bash|mcp__terminal__run_in_terminal' 'matcher 必须覆盖 PowerShell、Bash 与 Terminal 面板的 run_in_terminal。'
$hook = @($registration[0].hooks)[0]
Assert-Equal $hook.command $node 'hook 必须用受管 node 的 exec 形式。'
Assert-Equal @($hook.args)[0] (Join-Path $registeredRoot 'claude-pretool-guard.mjs') 'hook 参数必须指向受管 guard。'
Assert-Equal $hook.onFailure 'continue' 'guard 自身故障必须放行（onFailure=continue）。'
Assert-Equal @($registration[0].hooks).Count 2 'PreToolUse 只挂 guard 与 push guard 两个 hook。'
$pushHook = @($registration[0].hooks)[1]
Assert-Equal $pushHook.command $node 'push guard 必须用受管 node 的 exec 形式。'
Assert-Equal @($pushHook.args)[0] (Join-Path $registeredRoot 'claude-public-push-guard.mjs') 'push guard 参数必须指向受管脚本。'
Assert-Equal $pushHook.onFailure 'continue' 'push guard 自身故障必须放行（onFailure=continue）。'
Assert-Equal $pushHook.timeout 30 'push guard 要给流式扫描和 gh 可见性查询留 30 秒。'
$stopRegistration = @($managed.Stop)
Assert-Equal $stopRegistration.Count 1 '受管注册只含一条 Stop。'
$stopHook = @($stopRegistration[0].hooks)[0]
Assert-Equal $stopHook.command $node 'Stop hook 必须用受管 node 的 exec 形式。'
Assert-Equal @($stopHook.args)[0] (Join-Path $registeredRoot 'claude-stop-handoff-lint.mjs') 'Stop hook 参数必须指向受管 lint。'
$sessionRegistration = @($managed.SessionStart)
Assert-Equal $sessionRegistration.Count 1 '受管注册只含一条 SessionStart。'
$sessionHook = @($sessionRegistration[0].hooks)[0]
Assert-Equal $sessionHook.command $node 'SessionStart hook 必须用受管 node 的 exec 形式。'
Assert-Equal @($sessionHook.args)[0] (Join-Path $registeredRoot 'claude-session-settings-check.mjs') 'SessionStart hook 参数必须指向受管设置检查。'

if (-not $projectRoot.Equals($productionProjectRoot, [StringComparison]::OrdinalIgnoreCase)) {
    Write-Output "Test-ClaudeHostHooks: 本次从 $projectRoot 运行，不是正式检出，跳过 live settings.json 比对。"
} elseif (Test-Path -LiteralPath $liveSettingsPath -PathType Leaf) {
    $live = Get-Content -LiteralPath $liveSettingsPath -Raw | ConvertFrom-Json
    Assert-True ($null -ne $live.hooks) 'live settings.json 缺少 hooks。'
    $liveJson = ($live.hooks | ConvertTo-Json -Depth 10 -Compress)
    $managedJson = ($managed | ConvertTo-Json -Depth 10 -Compress)
    Assert-Equal $liveJson $managedJson 'live ~/.claude/settings.json 的 hooks 必须与受管 claude-hooks.json 一致。'
}

# Rule 31 生产默认路径（无 seam）：直接走真实 netsh 查询本机排除段，验证命中的排除端口被拦、排除段外端口放行。
$netshLines = @(& netsh int ipv4 show excludedportrange protocol=tcp 2>$null)
$liveRanges = [System.Collections.Generic.List[pscustomobject]]::new()
foreach ($line in $netshLines) {
    if ($line -match '^\s*(\d{1,5})\s+(\d{1,5})(?:\s+(\*))?\s*$') {
        $liveRanges.Add([pscustomobject]@{ start = [int]$Matches[1]; end = [int]$Matches[2] })
    }
}
if ($liveRanges.Count -gt 0) {
    $blockedPort = $liveRanges[0].start
    $blockedRes = Invoke-Guard (@{
        tool_name = 'PowerShell'
        tool_input = @{ command = "cli.bat auto --project D:\repo --auto-port $blockedPort" }
        cwd = 'D:\repo'
    } | ConvertTo-Json -Depth 6 -Compress)
    Assert-Equal $blockedRes.exitCode 0 'Rule 31 生产路径 deny 必须 exit 0。'
    $blockedOut = $blockedRes.stdout | ConvertFrom-Json
    Assert-Equal $blockedOut.hookSpecificOutput.permissionDecision 'deny' "Rule 31 生产路径必须拦截本机排除端口 $blockedPort。"
    Assert-True ($blockedOut.hookSpecificOutput.permissionDecisionReason.Contains("$($liveRanges[0].start)-$($liveRanges[0].end)")) 'Rule 31 拦截理由必须包含真实排除段范围。'

    $freePort = 15080
    while ($liveRanges.Where({ $freePort -ge $_.start -and $freePort -le $_.end }).Count -gt 0) { $freePort += 10 }
    $freeRes = Invoke-Guard (@{
        tool_name = 'PowerShell'
        tool_input = @{ command = "cli.bat auto --project D:\repo --auto-port $freePort" }
        cwd = 'D:\repo'
    } | ConvertTo-Json -Depth 6 -Compress)
    Assert-Equal $freeRes.exitCode 0 'Rule 31 生产路径 allow 必须 exit 0。'
    Assert-Equal $freeRes.stdout.Trim() '' "Rule 31 生产路径必须放行排除段外端口 $freePort。"
}

Write-Output 'Test-ClaudeHostHooks: OK'
