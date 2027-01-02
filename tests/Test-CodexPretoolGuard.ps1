[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$managedRoot = Join-Path $projectRoot 'managed\codex-hooks'
$productionProjectRoot = 'D:\agents\projects\统一环境'
$registeredGuardPath = Join-Path $productionProjectRoot 'managed\codex-hooks\codex-pretool-guard.mjs'
$node = 'D:\Dev\bin\node.exe'
$pwsh = 'D:\Dev\runtimes\PowerShell\7.7.1\pwsh.exe'
$guardPath = Join-Path $managedRoot 'codex-pretool-guard.mjs'
$liveHooksPath = 'D:\Codex\.codex\hooks.json'

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function Assert-Equal([object]$Actual, [object]$Expected, [string]$Message) {
    if ($Actual -cne $Expected) { throw "$Message actual=[$Actual] expected=[$Expected]" }
}

function Invoke-CodexGuard([AllowEmptyString()][string]$InputText, [switch]$ViaPwsh) {
    $startInfo = [Diagnostics.ProcessStartInfo]::new()
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardInput = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $startInfo.StandardInputEncoding = [Text.UTF8Encoding]::new($false)
    $startInfo.StandardOutputEncoding = [Text.UTF8Encoding]::new($false)
    [void]$startInfo.Environment.Remove('CLAUDE_CODE_ENTRYPOINT')
    if ($ViaPwsh) {
        $startInfo.FileName = $pwsh
        [void]$startInfo.ArgumentList.Add('-NoProfile')
        [void]$startInfo.ArgumentList.Add('-Command')
        [void]$startInfo.ArgumentList.Add("$node $guardPath`nif (`$?) { exit 0 }`nif (`$LASTEXITCODE) { exit `$LASTEXITCODE }`nexit 1")
    } else {
        $startInfo.FileName = $node
        [void]$startInfo.ArgumentList.Add($guardPath)
    }
    $process = [Diagnostics.Process]::new()
    $process.StartInfo = $startInfo
    try {
        Assert-True $process.Start() "codex pretool guard 无法启动：$guardPath"
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        $process.StandardInput.Write($InputText)
        $process.StandardInput.Close()
        Assert-True ($process.WaitForExit(15000)) 'codex pretool guard 超时'
        return [pscustomobject]@{
            exitCode = $process.ExitCode
            stdout   = $stdoutTask.GetAwaiter().GetResult()
            stderr   = $stderrTask.GetAwaiter().GetResult()
        }
    } finally {
        $process.Dispose()
    }
}

Assert-True (Test-Path -LiteralPath $guardPath -PathType Leaf) '缺少 codex-pretool-guard.mjs。'

$selfTest = & $node $guardPath --self-test
Assert-Equal $LASTEXITCODE 0 "codex guard --self-test 必须成功：$selfTest"
Assert-True ($selfTest -match '20/20 passed') "self-test 用例计数不符：$selfTest"

# 验证经 pwsh -NoProfile -Command（与 Codex command_runner.rs Windows 实际调用链一致）的 deny / allow / 容错。
$viaPwsh = Test-Path -LiteralPath $pwsh -PathType Leaf

$denyCases = @(
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = "& 'D:\Apps\magpie\magpie.com' provider models ai -deepseek-v4.1-flash-1214" }; cwd = 'D:\agents\projects\misc' },
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = 'rg -n mcp D:/fixture/.codex/config.toml' }; cwd = 'D:/fixture' },
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = 'java -Dfoo.bar=1 Main' }; cwd = 'D:\agents\projects\misc' },
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = 'gh issue view 1 --json number,title' }; cwd = 'D:\agents\projects\misc' },
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = 'rg -n foo D:\agents\x\*.js' }; cwd = 'D:\agents\projects\misc' },
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = 'Remove-Item -Recurse -Force D:\tmp\x' }; cwd = 'D:\agents\projects\misc' },
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = 'Get-Item . ; exit 0' }; cwd = 'D:\agents\projects\misc' },
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = 'curl.exe -sS -o $null -w "%{http_code}" https://example.com' }; cwd = 'D:\agents\projects\misc' }
)
foreach ($case in $denyCases) {
    $res = Invoke-CodexGuard ($case | ConvertTo-Json -Depth 6 -Compress) -ViaPwsh:$viaPwsh
    Assert-Equal $res.exitCode 0 "deny 路径必须 exit 0，stderr=$($res.stderr)"
    $out = $res.stdout | ConvertFrom-Json
    Assert-Equal $out.hookSpecificOutput.hookEventName 'PreToolUse' 'hookEventName 必须为 PreToolUse'
    Assert-Equal $out.hookSpecificOutput.permissionDecision 'deny' "必须拦截：$($case.tool_input.command)"
    Assert-True (-not [string]::IsNullOrWhiteSpace($out.hookSpecificOutput.permissionDecisionReason)) 'deny 必须提供非空 permissionDecisionReason'
}

$dotRes = Invoke-CodexGuard ($denyCases[0] | ConvertTo-Json -Depth 6 -Compress) -ViaPwsh:$viaPwsh
$dotReason = ($dotRes.stdout | ConvertFrom-Json).hookSpecificOutput.permissionDecisionReason
Assert-True ($dotReason.Contains("'-deepseek-v4.1-flash-1214'")) '拦截理由必须包含单引号包裹建议'

$allowCases = @(
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = "& 'D:\Apps\magpie\magpie.com' provider models ai '-deepseek-v4.1-flash-1214'" }; cwd = 'D:\agents\projects\misc' },
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = 'curl --http1.1 https://example.com' }; cwd = 'D:\agents\projects\misc' },
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = 'curl.exe -sS -o NUL -w "%{http_code}" https://example.com' }; cwd = 'D:\agents\projects\misc' },
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = 'Get-Item -Path:foo.bar' }; cwd = 'D:\agents\projects\misc' },
    @{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = "rg -n foo D:\agents\projects\home-network -g '*.js'" }; cwd = 'D:\agents\projects\misc' },
    @{ hook_event_name = 'PreToolUse'; tool_name = 'apply_patch'; tool_input = @{ patch = '*** Begin Patch' }; cwd = 'D:\agents\projects\misc' }
)
foreach ($case in $allowCases) {
    $res = Invoke-CodexGuard ($case | ConvertTo-Json -Depth 6 -Compress) -ViaPwsh:$viaPwsh
    Assert-Equal $res.exitCode 0 "allow 路径必须 exit 0，stderr=$($res.stderr)"
    Assert-Equal $res.stdout.Trim() '' "allow 时必须返回空 stdout：$($case.tool_name)"
}

$malformed = Invoke-CodexGuard '{not-json' -ViaPwsh:$viaPwsh
Assert-Equal $malformed.exitCode 0 '畸形 JSON 必须 fail-open 并 exit 0'
Assert-Equal $malformed.stdout.Trim() '' '畸形 JSON 必须返回空 stdout'

# Rule 31 生产默认路径（无 seam）：经真实 pwsh 调用链查本机 netsh 排除端口拦截与空闲端口放行。
$netshLines = @(& netsh int ipv4 show excludedportrange protocol=tcp 2>$null)
$liveRanges = [System.Collections.Generic.List[pscustomobject]]::new()
foreach ($line in $netshLines) {
    if ($line -match '^\s*(\d{1,5})\s+(\d{1,5})(?:\s+(\*))?\s*$') {
        $liveRanges.Add([pscustomobject]@{ start = [int]$Matches[1]; end = [int]$Matches[2] })
    }
}
if ($liveRanges.Count -gt 0) {
    $blockedPort = $liveRanges[0].start
    $blockedRes = Invoke-CodexGuard (@{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = "cli.bat auto --project D:\repo --auto-port $blockedPort" }; cwd = 'D:\agents\projects\misc' } | ConvertTo-Json -Depth 6 -Compress) -ViaPwsh:$viaPwsh
    Assert-Equal $blockedRes.exitCode 0 'Codex Rule 31 生产路径 deny 必须 exit 0'
    $blockedOut = $blockedRes.stdout | ConvertFrom-Json
    Assert-Equal $blockedOut.hookSpecificOutput.permissionDecision 'deny' "Codex Rule 31 必须拦截本机排除端口 $blockedPort"
    Assert-True ($blockedOut.hookSpecificOutput.permissionDecisionReason.Contains("$($liveRanges[0].start)-$($liveRanges[0].end)")) 'Codex Rule 31 拒绝理由必须含排除段区间'

    $freePort = 15080
    while ($liveRanges.Where({ $freePort -ge $_.start -and $freePort -le $_.end }).Count -gt 0) { $freePort += 10 }
    $freeRes = Invoke-CodexGuard (@{ hook_event_name = 'PreToolUse'; tool_name = 'Bash'; tool_input = @{ command = "cli.bat auto --project D:\repo --auto-port $freePort" }; cwd = 'D:\agents\projects\misc' } | ConvertTo-Json -Depth 6 -Compress) -ViaPwsh:$viaPwsh
    Assert-Equal $freeRes.exitCode 0 'Codex Rule 31 生产路径 allow 必须 exit 0'
    Assert-Equal $freeRes.stdout.Trim() '' "Codex Rule 31 必须放行空闲端口 $freePort"
}

# 验证现役 D:\Codex\.codex\hooks.json 已以独立 PreToolUse group 注册该守卫（不与受管 serena-reminder 混在同组）。
if (Test-Path -LiteralPath $liveHooksPath -PathType Leaf) {
    $live = Get-Content -LiteralPath $liveHooksPath -Raw -Encoding utf8 | ConvertFrom-Json
    $expectedCommand = "$node $registeredGuardPath"
    $matchingGroups = @($live.hooks.PreToolUse | Where-Object {
        $_.matcher -ceq 'Bash' -and
        @($_.hooks).Count -eq 1 -and
        $_.hooks[0].type -ceq 'command' -and
        $_.hooks[0].command -ceq $expectedCommand
    })
    Assert-Equal $matchingGroups.Count 1 "live $liveHooksPath 必须以独立 PreToolUse(Bash) 单入口 group 注册 codex-pretool-guard.mjs"
}

Write-Output 'Test-CodexPretoolGuard passed.'
