[CmdletBinding()]
param([string]$FixtureRoot = 'D:/agents/run-evidence/pre-commit-privacy-fixtures')

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# .githooks/pre-commit 经真实 git commit 扫描暂存改动。夹具仓库建一次后保留复用（不递归删除），每轮提交后退回初始提交；
# 样例地址拼接写，本文件提交进公开仓库时不被自己拦下。
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$hooksPath = Join-Path $projectRoot '.githooks'
$utf8 = [Text.UTF8Encoding]::new($false)
$utf8Bom = [Text.UTF8Encoding]::new($true)
# hook 的中文提示按 UTF-8 输出，捕获时按 UTF-8 解码，结果不随运行机器的代码页变化。
[Console]::OutputEncoding = $utf8

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function Invoke-Commit([string]$Repo, [string]$Ack) {
    $ErrorActionPreference = 'Continue'
    $previous = $env:COMMIT_PRIVACY_ACK
    $env:COMMIT_PRIVACY_ACK = $Ack
    try {
        $output = git -C $Repo -c user.name=probe -c user.email=1+probe@users.noreply.github.com commit -q -m probe 2>&1 | Out-String
        return [pscustomobject]@{ exitCode = $LASTEXITCODE; output = $output }
    }
    finally { $env:COMMIT_PRIVACY_ACK = $previous }
}

function Set-StagedFile([string]$Repo, [string]$Name, [string]$Text) {
    [IO.File]::WriteAllText((Join-Path $Repo $Name), $Text, $utf8)
    git -C $Repo add -- $Name
    Assert-True ($LASTEXITCODE -eq 0) "git add $Name 失败。"
}

$repo = Join-Path $FixtureRoot 'projects/pre-commit-privacy-repo'
if (-not (Test-Path -LiteralPath (Join-Path $repo '.git'))) {
    [void][IO.Directory]::CreateDirectory($repo)
    git -C $repo init -q -b main
    git -C $repo config core.autocrlf false
    git -C $repo -c user.name=probe -c user.email=1+probe@users.noreply.github.com commit -q --allow-empty -m init
}
git -C $repo config core.hooksPath $hooksPath
$base = git -C $repo rev-parse HEAD
git -C $repo reset -q

$tailscaleLine = '- node: 100.' + "101.2.3`n"
Set-StagedFile $repo 'hosts.md' $tailscaleLine
$denied = Invoke-Commit $repo ''
Assert-True ($denied.exitCode -ne 0) "暂存改动含 Tailscale 地址时必须拒绝提交：$($denied.output)"
Assert-True ($denied.output -match 'fp=aec3a99b70）：hosts\.md:1' -and $denied.output -notmatch ('100\.' + '101\.2\.3')) "拒绝理由必须给指纹与位置并遮掩原值：$($denied.output)"
Assert-True ((git -C $repo rev-parse HEAD) -eq $base) '被拒绝的提交不能落地。'

$acknowledged = Invoke-Commit $repo 'aec3a99b70'
Assert-True ($acknowledged.exitCode -eq 0) "COMMIT_PRIVACY_ACK 给出指纹后必须放行：$($acknowledged.output)"
git -C $repo reset -q --soft $base

Set-StagedFile $repo 'hosts.md' "- node: <tailscale-ip>`n"
Set-StagedFile $repo 'AGENTS.md' "# probe`n"
$clean = Invoke-Commit $repo ''
Assert-True ($clean.exitCode -eq 0) "干净的暂存改动必须放行：$($clean.output)"
Assert-True ($clean.output -match 'AGENTS\.md 变更') "暂存 AGENTS.md 时必须提醒：$($clean.output)"
Assert-True ($clean.output.Contains('Magpie') -and $clean.output -notmatch 'Manual-Sync-AgentsMd') '项目规则变更不能指向已退役的全局同步命令。'
git -C $repo reset -q --soft $base
git -C $repo reset -q

$bomProbeNames = @('probe.ps1', 'NativeProbe.cs', 'workflow.yml')
foreach ($bomProbeName in $bomProbeNames) {
    [IO.File]::WriteAllText((Join-Path $repo $bomProbeName), "// probe`n", $utf8Bom)
}
git -C $repo add -- @bomProbeNames
Assert-True ($LASTEXITCODE -eq 0) "git add BOM probes 失败。"
$bomDenied = Invoke-Commit $repo ''
Assert-True ($bomDenied.exitCode -ne 0) "暂存带 UTF-8 BOM 的探针文件必须拒绝提交：$($bomDenied.output)"
Assert-True ($bomDenied.output -match 'UTF-8 BOM rejected in staged file\(s\):') "BOM 拒绝理由缺少标准前缀：$($bomDenied.output)"
foreach ($bomProbeName in $bomProbeNames) {
    Assert-True ($bomDenied.output -match ('UTF-8 BOM rejected in staged file\(s\):[^\r\n]*' + [regex]::Escape($bomProbeName))) "BOM 拒绝理由必须同时点名 $bomProbeName：$($bomDenied.output)"
}
Assert-True ((git -C $repo rev-parse HEAD) -eq $base) '带 UTF-8 BOM 的提交不能落地。'
git -C $repo reset -q
foreach ($bomProbeName in $bomProbeNames) {
    Remove-Item -LiteralPath (Join-Path $repo $bomProbeName) -Force
}

Set-StagedFile $repo 'NativeProbe.cs' "internal static class NativeProbe {}`n"
$noBomClean = Invoke-Commit $repo ''
Assert-True ($noBomClean.exitCode -eq 0) "无 BOM 的 C# 暂存改动必须放行：$($noBomClean.output)"
git -C $repo reset -q --soft $base
git -C $repo reset -q
Remove-Item -LiteralPath (Join-Path $repo 'NativeProbe.cs') -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath (Join-Path $repo 'hosts.md') -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath (Join-Path $repo 'AGENTS.md') -Force -ErrorAction SilentlyContinue

# 用真实提交验证只读索引。违规片段分开构造，避免测试文件本身触发仓库的全量检查。
$wrong = '[Globalization.CultureInfo]::CurrentCulture.TextInfo.OEM' + 'CodePage'
$good = '[Console]::OutputEncoding'
$self = 'tests/Test-NoOemCaptureDecoding.ps1'
$probes = @('编码 示例.ps1', 'probe.psm1')
[void][IO.Directory]::CreateDirectory((Join-Path $repo 'tests'))
try {
    foreach ($name in $probes) {
        Set-StagedFile $repo $name "# header`n# private-probe $wrong`n"
        [IO.File]::WriteAllText((Join-Path $repo $name), $good, $utf8)
    }
    $badEncoding = Invoke-Commit $repo ''
    Assert-True ($badEncoding.exitCode -ne 0) '暂存区有错误编码建议、工作树已修正时仍须拒绝。'
    Assert-True ((git -C $repo rev-parse HEAD) -eq $base) '编码检查拒绝时不应落地提交。'
    foreach ($name in $probes) {
        Assert-True ($badEncoding.output.Contains("${name}:2")) "应指出违规文件及行号：$($badEncoding.output)"
        Set-StagedFile $repo $name $good
        [IO.File]::WriteAllText((Join-Path $repo $name), $wrong, $utf8)
    }
    Assert-True (-not $badEncoding.output.Contains('private-probe')) '不要回显源码。'
    Set-StagedFile $repo $self $wrong
    Set-StagedFile $repo 'note.md' $wrong
    $okEncoding = Invoke-Commit $repo ''
    Assert-True ($okEncoding.exitCode -eq 0) "已暂存正确编码，工作树、检查器本身和说明文件不得误拦：$($okEncoding.output)"
} finally {
    git -C $repo reset -q --soft $base
    git -C $repo reset -q
    foreach ($name in $probes + @($self, 'note.md')) {
        Remove-Item -LiteralPath (Join-Path $repo $name) -Force -ErrorAction SilentlyContinue
    }
}

# 与本机布局一致。仅从暂存区移除，验证工作树仍有原件也不能掩盖引用断裂。
$wiki = Join-Path $FixtureRoot 'knowledge-base/wiki/topics'
$page = Join-Path $wiki 'citation.md'
$source = '知识源 样例.py'
try {
    Set-StagedFile $repo $source "# retired script`n"
    $seed = Invoke-Commit $repo ''
    Assert-True ($seed.exitCode -eq 0) "建立来源夹具失败 $($seed.output)"
    $before = git -C $repo rev-parse HEAD
    [void][IO.Directory]::CreateDirectory($wiki)
    $relative = "../../../projects/pre-commit-privacy-repo/$source"
    [IO.File]::WriteAllText($page, "---`nsources: [`"$relative`"]`n---`n", $utf8)
    git -C $repo rm -q --cached -- $source
    Assert-True ($LASTEXITCODE -eq 0) '暂存删除失败。'
    $blocked = Invoke-Commit $repo ''
    Assert-True ($blocked.exitCode -ne 0 -and $blocked.output.Contains('kb-cited') -and $blocked.output.Contains($source) -and $blocked.output.Contains('wiki/topics/citation.md')) "知识库仍引用旧路径时必须拒绝并指出文件和页面 $($blocked.output)"
    Assert-True ((git -C $repo rev-parse HEAD) -eq $before) '被引用的删除不能落地。'

    # 同一份删除在 sources 已改指快照后放行。正文中的历史示例、网页和无关缺项都不算引用。
    [IO.File]::WriteAllText((Join-Path $wiki 'snapshot.txt'), "# retired script`n", $utf8)
    [IO.File]::WriteAllText($page, "---`nsources: [snapshot.txt, unrelated-missing.py, https://example.org/old.py]`n---`nsources: [`"$relative`"]`n", $utf8)
    $allowed = Invoke-Commit $repo ''
    Assert-True ($allowed.exitCode -eq 0) "已修正来源的删除应放行 $($allowed.output)"
    git -C $repo reset -q --soft $before

    # 暂存区中删除旧路径并新增内容相同的新路径，Git 默认视为改名。
    Set-StagedFile $repo 'replacement.py' "# retired script`n"
    Assert-True ((git -C $repo diff --cached --name-status -M) -match '^R100') '改名夹具未触发 Git 改名检测。'
    $absolute = Join-Path $repo $source
    [IO.File]::WriteAllText($page, "---`nsources:`n  - '$absolute'`n---`n", $utf8)
    $rename = Invoke-Commit $repo ''
    Assert-True ($rename.exitCode -ne 0 -and $rename.output.Contains('kb-cited')) "改名前的绝对路径仍被块列表引用，必须拒绝 $($rename.output)"
} finally {
    git -C $repo reset -q --soft $base
    git -C $repo reset -q
    foreach ($name in @($source, 'replacement.py')) {
        Remove-Item -LiteralPath (Join-Path $repo $name) -Force -ErrorAction SilentlyContinue
    }
}

'pre-commit privacy hook: all checks passed'
