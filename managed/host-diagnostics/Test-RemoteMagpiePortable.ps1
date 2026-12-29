#requires -Version 7.4
# Public entry + real RemoteStep; replace only SSH, HTTP download and Windows observation boundaries.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$evidence = 'D:/agents/run-evidence/remote-magpie-tests/' + [guid]::NewGuid().ToString('N')
$bin = Join-Path $evidence 'scripts'
$null = New-Item -ItemType Directory -Path $bin -Force
foreach ($name in @('Invoke-RemoteMagpiePortable.ps1','MagpiePortablePayload.ps1','Invoke-RemoteStep.ps1')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination (Join-Path $bin $name)
}
$bytes = Join-Path $evidence 'official.exe'
[IO.File]::WriteAllText($bytes, 'official-fixture-magpie', $utf8)
$sha = (Get-FileHash -LiteralPath $bytes -Algorithm SHA256).Hash.ToLowerInvariant()
$metadata = @{version='0.1.3616';assets=@{'magpie-windows-amd64.exe'=@{url='https://usemagpie.ai/files/v0.1.3616/magpie-windows-amd64.exe';size=23;sha256=$sha}}}
# File is 23 UTF-8 bytes, including no BOM/newline.
$metadata.assets.'magpie-windows-amd64.exe'.size = (Get-Item -LiteralPath $bytes).Length
$metadata | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $evidence 'metadata.json') -Encoding utf8
@'
param($Target,$ScriptPath,$OutputPath,$StdinScript,$TimeoutSeconds,[switch]$RequireRemoteContext)
$ErrorActionPreference = 'Stop'
$source = [IO.File]::ReadAllText($ScriptPath)
if ($RequireRemoteContext -and -not $source.StartsWith("if (`$env:CODEX_REMOTE_EXECUTION_TARGET -ne '$Target')")) { throw 'Missing first remote assertion' }
$stdinText = (& $StdinScript | Out-String)
if ($env:MAGPIE_TEST_INPROC -eq '1') {
    $prevIn = [Console]::In
    $prevOut = [Console]::Out
    $prevErr = [Console]::Error
    $prevTarget = [Environment]::GetEnvironmentVariable('CODEX_REMOTE_EXECUTION_TARGET', 'Process')
    $prevComp = [Environment]::GetEnvironmentVariable('COMPUTERNAME', 'Process')
    $outWriter = [IO.StringWriter]::new()
    $errWriter = [IO.StringWriter]::new()
    $remoteExit = 0
    try {
        [Environment]::SetEnvironmentVariable('CODEX_REMOTE_EXECUTION_TARGET', $(if ($env:MAGPIE_CASE -eq 'wrong-context') { 'study' } else { $Target }), 'Process')
        [Environment]::SetEnvironmentVariable('COMPUTERNAME', $(if ($env:MAGPIE_CASE -eq 'wrong-device') { 'OTHER' } else { 'FIXTURE-PC' }), 'Process')
        [Console]::SetIn([IO.StringReader]::new($stdinText))
        [Console]::SetOut($outWriter)
        [Console]::SetError($errWriter)
        $global:LASTEXITCODE = 0
        try {
            $rawRemote = @(& (Join-Path $PSScriptRoot 'remote-fixture.ps1') $ScriptPath)
            $remoteExit = [int]$global:LASTEXITCODE
            foreach ($item in $rawRemote) {
                if ($null -ne $item) { $outWriter.WriteLine([string]$item) }
            }
        } catch {
            $errWriter.WriteLine($_.Exception.Message)
            $remoteExit = 1
        }
    } finally {
        [Console]::SetIn($prevIn)
        [Console]::SetOut($prevOut)
        [Console]::SetError($prevErr)
        [Environment]::SetEnvironmentVariable('CODEX_REMOTE_EXECUTION_TARGET', $prevTarget, 'Process')
        [Environment]::SetEnvironmentVariable('COMPUTERNAME', $prevComp, 'Process')
        $global:LASTEXITCODE = 0
    }
    [IO.File]::WriteAllText($OutputPath, $outWriter.ToString())
    [IO.File]::WriteAllText($OutputPath+'.err', $errWriter.ToString())
    [IO.File]::WriteAllText((Join-Path $env:MAGPIE_CASE_ROOT 'transport.json'),(@{writeOperation=$RequireRemoteContext.IsPresent;target=$Target}|ConvertTo-Json))
    @{result=if($remoteExit -eq 0){'ok'}else{'failed'};target=$Target;exitCode=$remoteExit;stdout=$OutputPath} | ConvertTo-Json -Compress
    exit $remoteExit
}
$psi = [Diagnostics.ProcessStartInfo]::new((Join-Path $PSHOME 'pwsh.exe'))
foreach ($arg in @('-NoProfile','-File',(Join-Path $PSScriptRoot 'remote-fixture.ps1'),$ScriptPath)) { $psi.ArgumentList.Add($arg) }
$psi.UseShellExecute=$false
$psi.RedirectStandardInput=$true
$psi.RedirectStandardOutput=$true
$psi.RedirectStandardError=$true
$psi.StandardOutputEncoding=[Text.UTF8Encoding]::new($false)
$psi.StandardErrorEncoding=[Text.UTF8Encoding]::new($false)
[void]$psi.Environment.Remove('MAGPIE_TEST_INPROC')
$psi.Environment['CODEX_REMOTE_EXECUTION_TARGET']= if ($env:MAGPIE_CASE -eq 'wrong-context') { 'study' } else { $Target }
$psi.Environment['COMPUTERNAME']= if ($env:MAGPIE_CASE -eq 'wrong-device') { 'OTHER' } else { 'FIXTURE-PC' }
$p=[Diagnostics.Process]::Start($psi)
$outTask=$p.StandardOutput.ReadToEndAsync()
$errTask=$p.StandardError.ReadToEndAsync()
$p.StandardInput.Write($stdinText)
$p.StandardInput.Close()
if (-not $p.WaitForExit(20000)) { $p.Kill($true); throw 'Fixture remote timeout' }
[IO.File]::WriteAllText($OutputPath,$outTask.GetAwaiter().GetResult())
[IO.File]::WriteAllText($OutputPath+'.err',$errTask.GetAwaiter().GetResult())
[IO.File]::WriteAllText((Join-Path $env:MAGPIE_CASE_ROOT 'transport.json'),(@{writeOperation=$RequireRemoteContext.IsPresent;target=$Target}|ConvertTo-Json))
@{result=if($p.ExitCode -eq 0){'ok'}else{'failed'};target=$Target;exitCode=$p.ExitCode;stdout=$OutputPath} | ConvertTo-Json -Compress
exit $p.ExitCode
'@ | Set-Content -LiteralPath (Join-Path $bin 'Invoke-OfficeRemote.ps1') -Encoding utf8
@'
param([string]$Bootstrap)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
function Get-CimInstance {
    param($ClassName,$Filter)
    switch ($ClassName) {
        'Win32_ComputerSystem' { [pscustomobject]@{UserName='FIXTURE-PC\DesktopUser'} }
        'Win32_UserProfile' { [pscustomobject]@{LocalPath=$env:MAGPIE_CASE_ROOT} }
        'Win32_Process' {
            if ($Filter -eq "Name='explorer.exe'") {
                if ($env:MAGPIE_CASE -eq 'running-multi-explorer') {
                    @([pscustomobject]@{Name='explorer.exe';ProcessId=11;SessionId=3;ExecutablePath='C:\Windows\explorer.exe'},[pscustomobject]@{Name='explorer.exe';ProcessId=12;SessionId=3;ExecutablePath='C:\Windows\explorer.exe'})
                } elseif ($env:MAGPIE_CASE -eq 'multi-explorer-cross-session') {
                    @([pscustomobject]@{Name='explorer.exe';ProcessId=11;SessionId=3;ExecutablePath='C:\Windows\explorer.exe'},[pscustomobject]@{Name='explorer.exe';ProcessId=12;SessionId=4;ExecutablePath='C:\Windows\explorer.exe'})
                } else {
                    [pscustomobject]@{Name='explorer.exe';ProcessId=11;SessionId=3;ExecutablePath='C:\Windows\explorer.exe'}
                }
            }
            elseif ($Filter -eq 'ProcessId=11') { [pscustomobject]@{Name='explorer.exe';ProcessId=11;SessionId=3;ExecutablePath='C:\Windows\explorer.exe'} }
            elseif ($Filter -eq 'ProcessId=12' -and $env:MAGPIE_CASE -eq 'running-multi-explorer') { [pscustomobject]@{Name='explorer.exe';ProcessId=12;SessionId=3;ExecutablePath='C:\Windows\explorer.exe'} }
            elseif ($Filter -eq 'ProcessId=27496' -and $env:MAGPIE_CASE -like 'running-update-live*') {
                [pscustomobject]@{Name=if($env:MAGPIE_CASE -eq 'running-update-live-bad-name'){'cmd.exe'}else{'magpie.exe'};ProcessId=27496;SessionId=if($env:MAGPIE_CASE -eq 'running-update-live-bad-session'){0}else{3};ExecutablePath=if($env:MAGPIE_CASE -eq 'running-update-live-bad-path'){'D:\other\magpie.exe'}else{Join-Path $env:MAGPIE_CASE_ROOT 'app/magpie.exe'}}
            }
            elseif ($Filter -eq "Name='magpie.exe'" -and $env:MAGPIE_CASE -like 'running*') {
                if ($env:MAGPIE_CASE -like 'running-update*') {
                    [pscustomobject]@{Name='magpie.exe';ProcessId=14124;ParentProcessId=27496;SessionId=3;ExecutablePath=(Join-Path $env:MAGPIE_CASE_ROOT 'app/magpie.exe')}
                } else {
                    [pscustomobject]@{Name='magpie.exe';ProcessId=22;ParentProcessId=if($env:MAGPIE_CASE -eq 'running-wrong-parent'){99}elseif($env:MAGPIE_CASE -eq 'running-multi-explorer'){12}else{11};SessionId=if($env:MAGPIE_CASE -eq 'running-wrong-session'){0}else{3};ExecutablePath=if($env:MAGPIE_CASE -eq 'running-wrong-path'){'D:\other\magpie.exe'}else{Join-Path $env:MAGPIE_CASE_ROOT 'app/magpie.exe'}}
                }
            }
        }
        default { throw "Unexpected CIM class $ClassName" }
    }
}
function Invoke-CimMethod {
    param($InputObject,$MethodName)
    if ($MethodName -eq 'GetOwner') { return [pscustomobject]@{ReturnValue=0;Domain='FIXTURE-PC';User='DesktopUser'} }
    if ($MethodName -eq 'GetOwnerSid') {
        $sid = if ($InputObject.ProcessId -in @(22,14124) -and $env:MAGPIE_CASE -like '*wrong-owner') { 'S-1-5-21-1-2-3-1002' } else { 'S-1-5-21-1-2-3-1001' }
        if ($InputObject.ProcessId -eq 27496 -and $env:MAGPIE_CASE -eq 'running-update-live-bad-owner') { $sid='S-1-5-21-1-2-3-1002' }
        return [pscustomobject]@{ReturnValue=0;Sid=$sid}
    }
    throw "Unexpected CIM method $MethodName"
}
function Get-Item {
    [CmdletBinding()]param($LiteralPath,[switch]$Force)
    if ($LiteralPath -like 'Registry::*') {
        $key = [pscustomobject]@{}
        $key | Add-Member ScriptMethod GetValue { param($Name,$Default,$Options); return (Join-Path $env:MAGPIE_CASE_ROOT 'Desktop') }
        return $key
    }
    Microsoft.PowerShell.Management\Get-Item -LiteralPath $LiteralPath -Force:$Force
}
function curl.exe {
    $arguments = @($args)
    $output = $arguments[[Array]::IndexOf($arguments,'--output')+1]
    $log = Join-Path $env:MAGPIE_CASE_ROOT 'downloads.txt'
    Add-Content -LiteralPath $log -Value 'download'
    if ($env:MAGPIE_CASE -eq 'bad-hash') { [IO.File]::WriteAllText($output,'corrupted') }
    else { [IO.File]::Copy($env:MAGPIE_BYTES,$output,$true) }
    if ($env:MAGPIE_CASE -eq 'shortcut-race') {
        $shell=New-Object -ComObject WScript.Shell
        $link=$shell.CreateShortcut((Join-Path $env:MAGPIE_CASE_ROOT 'Desktop/Magpie.lnk'))
        $link.TargetPath='D:\other\magpie.exe'
        $link.Save()
    }
    $global:LASTEXITCODE=0
}
function Get-Process {
    param($Id)
    $started=([datetimeoffset]'2026-11-10T22:42:19.8046410+08:00').LocalDateTime
    if ($Id -eq 27496) { $started=if($env:MAGPIE_CASE -eq 'running-update-live-newer-parent'){$started.AddSeconds(30)}else{$started.AddMinutes(-70)} }
    [pscustomobject]@{HasExited=$false;Responding=($env:MAGPIE_CASE -ne 'running-unhealthy');StartTime=$started}
}
function Get-NetTCPConnection {
    param($State,$LocalPort)
    if ($env:MAGPIE_CASE -ne 'running-no-listener') { [pscustomobject]@{LocalAddress='127.0.0.1';LocalPort=3425;OwningProcess=if($env:MAGPIE_CASE -like 'running-update*'){14124}else{22}} }
}
& $Bootstrap
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
'@ | Set-Content -LiteralPath (Join-Path $bin 'remote-fixture.ps1') -Encoding utf8
@'
param($Entry,$Mode,$Root,$Metadata,$Case)
$ErrorActionPreference='Stop'
function Invoke-RestMethod {
    param($Uri,$TimeoutSec)
    if ($Uri -ne 'https://usemagpie.ai/api/latest') { throw "Unexpected metadata URL $Uri" }
    if ($Case -eq 'pinned') { throw 'Pinned verification must not fetch changing latest metadata' }
    $value = [IO.File]::ReadAllText($Metadata) | ConvertFrom-Json
    if ($Case -eq 'untrusted-url') { $value.assets.'magpie-windows-amd64.exe'.url='https://example.org/magpie.exe' }
    if ($Case -eq 'missing-hash') { $value.assets.'magpie-windows-amd64.exe'.sha256='' }
    $value
}
$extra=@{}
if ($Case -eq 'pinned') { $extra.ReleaseMetadataPath=$Metadata }
if ($Case -in @('require-running','running-required')) { $extra.RequireRunning=$true }
& $Entry -Mode $Mode -Target office -ExpectedComputerName FIXTURE-PC -InteractiveUser 'FIXTURE-PC\DesktopUser' -Architecture amd64 -InstallDirectory (Join-Path $Root 'app') -EvidenceRoot (Join-Path $Root 'evidence') @extra
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
'@ | Set-Content -LiteralPath (Join-Path $bin 'caller.ps1') -Encoding utf8
function Start-CaseProcess([string]$Mode,[string]$Case,[string]$Root) {
    $null=New-Item -ItemType Directory -Path (Join-Path $Root 'Desktop') -Force
    $psi=[Diagnostics.ProcessStartInfo]::new((Join-Path $PSHOME 'pwsh.exe'))
    foreach($arg in @('-NoProfile','-File',(Join-Path $bin 'caller.ps1'),(Join-Path $bin 'Invoke-RemoteMagpiePortable.ps1'),$Mode,$Root,(Join-Path $evidence 'metadata.json'),$Case)){ $psi.ArgumentList.Add($arg) }
    $psi.UseShellExecute=$false
    $psi.CreateNoWindow=$true
    $psi.RedirectStandardOutput=$true
    $psi.RedirectStandardError=$true
    $psi.StandardOutputEncoding=$utf8
    $psi.StandardErrorEncoding=$utf8
    [void]$psi.Environment.Remove('MAGPIE_TEST_INPROC')
    $psi.Environment['MAGPIE_CASE']=$Case
    $psi.Environment['MAGPIE_CASE_ROOT']=$Root
    $psi.Environment['MAGPIE_BYTES']=$bytes
    $p=[Diagnostics.Process]::Start($psi)
    [pscustomobject]@{
        process=$p
        outTask=$p.StandardOutput.ReadToEndAsync()
        errTask=$p.StandardError.ReadToEndAsync()
    }
}
function Complete-CaseProcess($Handle) {
    $p=$Handle.process
    try {
        if(-not $p.WaitForExit(30000)){ $p.Kill($true);throw 'Public entry timeout' }
        $text=$Handle.outTask.GetAwaiter().GetResult()
        $report=$null
        try{$report=$text|ConvertFrom-Json}catch{}
        [pscustomobject]@{exitCode=$p.ExitCode;report=$report;stdout=$text;stderr=$Handle.errTask.GetAwaiter().GetResult()}
    } finally {
        if(-not $p.HasExited){ try{ $p.Kill($true) }catch{} }
        $p.Dispose()
    }
}
function Invoke-CaseSubprocess([string]$Mode,[string]$Case,[string]$Root) {
    Complete-CaseProcess (Start-CaseProcess $Mode $Case $Root)
}

# Single-threaded resident STA Runspace for sequential in-process cases (Console, Env, and WScript.Shell COM are process/STA-bound).
$workerRunspace = [Management.Automation.Runspaces.RunspaceFactory]::CreateRunspace()
$workerRunspace.ApartmentState = [Threading.ApartmentState]::STA
$workerRunspace.ThreadOptions = [Management.Automation.Runspaces.PSThreadOptions]::ReuseThread
$workerRunspace.Open()
$workerRunnerScript = {
    param([string]$Bin, [string]$Mode, [string]$Case, [string]$Root, [string]$Metadata, [string]$BytesPath)
    $ErrorActionPreference = 'Stop'
    $utf8 = [Text.UTF8Encoding]::new($false)
    [Console]::OutputEncoding = $utf8
    $prevIn = [Console]::In
    $prevOut = [Console]::Out
    $prevErr = [Console]::Error
    $envKeys = @('MAGPIE_CASE','MAGPIE_CASE_ROOT','MAGPIE_BYTES','MAGPIE_TEST_INPROC','CODEX_REMOTE_EXECUTION_TARGET','COMPUTERNAME')
    $savedEnv = @{}
    foreach ($k in $envKeys) { $savedEnv[$k] = [Environment]::GetEnvironmentVariable($k, 'Process') }
    $outWriter = [IO.StringWriter]::new()
    $errWriter = [IO.StringWriter]::new()
    $exitCode = 0
    try {
        [Environment]::SetEnvironmentVariable('MAGPIE_CASE', $Case, 'Process')
        [Environment]::SetEnvironmentVariable('MAGPIE_CASE_ROOT', $Root, 'Process')
        [Environment]::SetEnvironmentVariable('MAGPIE_BYTES', $BytesPath, 'Process')
        [Environment]::SetEnvironmentVariable('MAGPIE_TEST_INPROC', '1', 'Process')
        [Console]::SetOut($outWriter)
        [Console]::SetError($errWriter)
        $global:LASTEXITCODE = 0
        try {
            $rawOut = @(& (Join-Path $Bin 'caller.ps1') (Join-Path $Bin 'Invoke-RemoteMagpiePortable.ps1') $Mode $Root $Metadata $Case)
            $exitCode = [int]$global:LASTEXITCODE
            foreach ($item in $rawOut) {
                if ($null -ne $item) { $outWriter.WriteLine([string]$item) }
            }
        } catch {
            $errWriter.WriteLine($_.Exception.Message)
            $exitCode = 1
        }
    } finally {
        [Console]::SetIn($prevIn)
        [Console]::SetOut($prevOut)
        [Console]::SetError($prevErr)
        [Console]::OutputEncoding = $utf8
        foreach ($k in $envKeys) { [Environment]::SetEnvironmentVariable($k, $savedEnv[$k], 'Process') }
        Remove-Item Function:\Invoke-RestMethod -ErrorAction SilentlyContinue
        $global:LASTEXITCODE = 0
    }
    $text = $outWriter.ToString()
    $report = $null
    try { $report = $text | ConvertFrom-Json } catch {}
    [pscustomobject]@{ exitCode = $exitCode; report = $report; stdout = $text; stderr = $errWriter.ToString() }
}
function Invoke-Case([string]$Mode,[string]$Case,[string]$Root) {
    $null = New-Item -ItemType Directory -Path (Join-Path $Root 'Desktop') -Force
    $ps = [powershell]::Create()
    try {
        $ps.Runspace = $workerRunspace
        [void]$ps.AddScript($workerRunnerScript).AddArgument($bin).AddArgument($Mode).AddArgument($Case).AddArgument($Root).AddArgument((Join-Path $evidence 'metadata.json')).AddArgument($bytes)
        $out = $ps.Invoke()
        if ($ps.HadErrors -and $out.Count -eq 0) {
            throw ($ps.Streams.Error[0].Exception.Message)
        }
        return $out[-1]
    } finally {
        $ps.Dispose()
    }
}
$script:fixtureShell = New-Object -ComObject WScript.Shell
function Copy-InstalledFixture([string]$SourceRoot,[string]$DestRoot,[Nullable[datetime]]$ExeWriteUtc=$null,[string]$LogTemplate=$null) {
    $destApp=Join-Path $DestRoot 'app'
    $destData=Join-Path $destApp 'data'
    $destDesktop=Join-Path $DestRoot 'Desktop'
    $null=New-Item -ItemType Directory -Path $destApp,$destData,$destDesktop -Force
    $destExe=Join-Path $destApp 'magpie.exe'
    [IO.File]::Copy((Join-Path $SourceRoot 'app/magpie.exe'),$destExe,$true)
    if($null -ne $ExeWriteUtc){ [IO.File]::SetLastWriteTimeUtc($destExe,[datetime]$ExeWriteUtc) }
    else { [IO.File]::SetLastWriteTimeUtc($destExe,(Get-Item -LiteralPath (Join-Path $SourceRoot 'app/magpie.exe')).LastWriteTimeUtc) }
    $link=$script:fixtureShell.CreateShortcut((Join-Path $destDesktop 'Magpie.lnk'))
    $link.TargetPath=$destExe
    $link.WorkingDirectory=$destApp
    $link.Save()
    [IO.File]::Copy((Join-Path $SourceRoot 'downloads.txt'),(Join-Path $DestRoot 'downloads.txt'),$true)
    if(-not [string]::IsNullOrEmpty($LogTemplate)){
        $destLogDir=Join-Path $destData 'logs'
        $null=New-Item -ItemType Directory -Path $destLogDir -Force
        $destLog=Join-Path $destLogDir 'app.log'
        [IO.File]::WriteAllText($destLog,$LogTemplate.Replace('__PORTABLE_LOG__',$destLog),$utf8)
    }
}
function Invoke-CaseBatch([object[]]$Specs) {
    $results=[object[]]::new($Specs.Count)
    # Keep 2 additional real dual-process boundary cases (bad-hash, untrusted-url) alongside first Install; start them before the resident worker mutates process env.
    $subprocessTags = @('bad-hash','untrusted-url')
    $subHandles = [Collections.Generic.List[object]]::new()
    try {
        for($i=0;$i -lt $Specs.Count;$i++){
            $spec=$Specs[$i]
            if($spec.tag -in $subprocessTags){
                $subHandles.Add([pscustomobject]@{index=$i;handle=(Start-CaseProcess $spec.mode $spec.case $spec.root)})
            }
        }
        for($i=0;$i -lt $Specs.Count;$i++){
            $spec=$Specs[$i]
            if($spec.tag -notin $subprocessTags){
                $results[$i]=Invoke-Case $spec.mode $spec.case $spec.root
            }
        }
        foreach($item in $subHandles){
            $results[$item.index]=Complete-CaseProcess $item.handle
        }
    } finally {
        foreach($item in $subHandles){
            try{ if(-not $item.handle.process.HasExited){ $item.handle.process.Kill($true) } }catch{}
            try{ $item.handle.process.Dispose() }catch{}
        }
    }
    ,$results
}
function Assert([bool]$Condition,[string]$Message){if(-not $Condition){[Console]::Error.WriteLine($Message);throw $Message}}
try {
$root=Join-Path $evidence 'success'
# Real dual-process boundary case 1: full Install with stdin JSON bundle, stdout JSON and exit 0.
$first=Invoke-CaseSubprocess Install success $root
Assert ($first.exitCode -eq 0) "Install failed: $($first.stdout) $($first.stderr)"
Assert ($first.report.status -eq 'installed' -and $first.report.asset.sha256 -eq $sha) 'Successful install must report verified official bytes'
Assert ((Get-Content -LiteralPath (Join-Path $root 'transport.json') -Raw | ConvertFrom-Json).writeOperation) 'Install must invoke RemoteStep with WriteOperation'
$verify=Invoke-Case Verify success $root
Assert ($verify.exitCode -eq 0 -and $verify.report.status -eq 'verified') 'Verify must read back the installation'
Assert (-not ((Get-Content -LiteralPath (Join-Path $root 'transport.json') -Raw | ConvertFrom-Json).writeOperation)) 'Verify must not request WriteOperation'
$exePath=Join-Path $root 'app/magpie.exe'
$linkPath=Join-Path $root 'Desktop/Magpie.lnk'
$exeTime=(Get-Item -LiteralPath $exePath).LastWriteTimeUtc
$linkHash=(Get-FileHash -LiteralPath $linkPath).Hash
$linkTime=(Get-Item -LiteralPath $linkPath).LastWriteTimeUtc
$repeat=Invoke-Case Install success $root
Assert ($repeat.exitCode -eq 0 -and $repeat.report.status -eq 'unchanged' -and $repeat.report.changes.Count -eq 0) "Repeat install must be a no-op: $($repeat.stdout)"
Assert (((Get-Item -LiteralPath $exePath).LastWriteTimeUtc -eq $exeTime) -and ((Get-Item -LiteralPath $linkPath).LastWriteTimeUtc -eq $linkTime) -and ((Get-FileHash -LiteralPath $linkPath).Hash -eq $linkHash)) 'Repeat install changed existing files'
Assert (@(Get-Content -LiteralPath (Join-Path $root 'downloads.txt')).Count -eq 1) 'Repeat install downloaded again'
$running=Invoke-Case Install running $root
Assert ($running.exitCode -eq 0 -and $running.report.status -eq 'unchanged' -and $running.report.processState -eq 'running-verified' -and $running.report.processes[0].parentPid -eq 11) "Healthy existing process must pass without relaunch: $($running.stdout)"
Assert ($running.report.changes.Count -eq 0 -and @(Get-Content -LiteralPath (Join-Path $root 'downloads.txt')).Count -eq 1) 'Already-running install performed writes'
$cases=4

# Build all independent test cases with isolated per-case roots and run them in parallel (max 4 workers).
$batchSpecs=[Collections.Generic.List[object]]::new()
function Add-BatchSpec([string]$Tag,[string]$Mode,[string]$Case,[string]$Root,[scriptblock]$Check,[hashtable]$Data=@{}) {
    $batchSpecs.Add([pscustomobject]@{tag=$Tag;mode=$Mode;case=$Case;root=$Root;check=$Check;data=$Data})
}

foreach($case in @('running-wrong-path','running-wrong-session','running-wrong-parent','running-unhealthy','running-no-listener')){
    $caseRoot=Join-Path $evidence ('ro-' + $case)
    Copy-InstalledFixture $root $caseRoot
    Add-BatchSpec $case 'Install' $case $caseRoot {
        param($result,$d)
        Assert ($result.exitCode -ne 0 -and $result.report.status -eq 'failed' -and $result.report.changes.Count -eq 0) "Unsafe process accepted: $($d.c) $($result.stdout)"
    } @{c=$case}
}

$empty=Join-Path $evidence 'plan-empty'
Add-BatchSpec 'plan-empty' 'Plan' 'success' $empty {
    param($plan,$d)
    Assert ($plan.exitCode -eq 0 -and $plan.report.status -eq 'planned' -and -not (Test-Path -LiteralPath (Join-Path $d.empty 'app'))) 'Plan must not create the target application directory'
} @{empty=$empty}

foreach($case in @('bad-hash','wrong-device','wrong-context','different-exe','directory-at-exe','unknown-directory','shortcut-conflict','data-conflict')){
    $caseRoot=Join-Path $evidence $case
    $app=Join-Path $caseRoot 'app'
    $null=New-Item -ItemType Directory -Path (Join-Path $caseRoot 'Desktop') -Force
    if($case -in @('different-exe','directory-at-exe','unknown-directory','data-conflict')){$null=New-Item -ItemType Directory -Path $app -Force}
    if($case -eq 'different-exe'){[IO.File]::WriteAllText((Join-Path $app 'magpie.exe'),'user-owned-executable')}
    if($case -eq 'directory-at-exe'){$null=New-Item -ItemType Directory -Path (Join-Path $app 'magpie.exe')}
    if($case -eq 'unknown-directory'){[IO.File]::WriteAllText((Join-Path $app 'unknown.txt'),'user-owned')}
    if($case -eq 'data-conflict'){Copy-Item -LiteralPath $bytes -Destination (Join-Path $app 'magpie.exe');[IO.File]::WriteAllText((Join-Path $app 'data'),'user-owned')}
    if($case -eq 'shortcut-conflict'){
        $shell=New-Object -ComObject WScript.Shell
        $link=$shell.CreateShortcut((Join-Path $caseRoot 'Desktop/Magpie.lnk'))
        $link.TargetPath='D:\other\magpie.exe'
        $link.Save()
    }
    Add-BatchSpec $case 'Install' $case $caseRoot {
        param($result,$d)
        Assert ($result.exitCode -ne 0 -and ($d.c -eq 'wrong-context' -or ($null -ne $result.report -and $result.report.status -eq 'failed'))) "Conflict accepted: $($d.c) $($result.stdout) $($result.stderr)"
        if($d.c -eq 'bad-hash'){
            Assert (-not (Test-Path -LiteralPath (Join-Path $d.ca 'magpie.exe')) -and -not (Test-Path -LiteralPath (Join-Path $d.cr 'Desktop/Magpie.lnk')) -and (Test-Path -LiteralPath $result.report.downloadPath)) 'Integrity failure must retain the failed download but never publish exe/shortcut'
        }else{
            Assert (($d.c -eq 'wrong-context' -or $result.report.changes.Count -eq 0) -and -not (Test-Path -LiteralPath (Join-Path $d.cr 'downloads.txt'))) "Conflict caused writes: $($d.c)"
        }
        if($d.c -eq 'different-exe'){Assert ([IO.File]::ReadAllText((Join-Path $d.ca 'magpie.exe')) -eq 'user-owned-executable') 'Existing different executable was overwritten'}
    } @{c=$case;cr=$caseRoot;ca=$app}
}

$raceRoot=Join-Path $evidence 'shortcut-race'
Add-BatchSpec 'shortcut-race' 'Install' 'shortcut-race' $raceRoot {
    param($race,$d)
    Assert ($race.exitCode -ne 0 -and $race.report.status -eq 'failed') 'Shortcut created during download must not be overwritten'
    $shell=New-Object -ComObject WScript.Shell
    Assert ($shell.CreateShortcut((Join-Path $d.raceRoot 'Desktop/Magpie.lnk')).TargetPath -eq 'D:\other\magpie.exe') 'Racing shortcut target was overwritten'
} @{raceRoot=$raceRoot}

$pinnedRoot=Join-Path $evidence 'ro-pinned'
Copy-InstalledFixture $root $pinnedRoot
Add-BatchSpec 'pinned' 'Verify' 'pinned' $pinnedRoot {
    param($pinned)
    Assert ($pinned.exitCode -eq 0 -and $pinned.report.status -eq 'verified') 'Pinned official metadata verification failed'
}

$reqRunRoot=Join-Path $evidence 'ro-require-running'
Copy-InstalledFixture $root $reqRunRoot
Add-BatchSpec 'require-running' 'Verify' 'require-running' $reqRunRoot {
    param($requireRunning)
    Assert ($requireRunning.exitCode -ne 0 -and $requireRunning.report.error -like 'Magpie is not running*' -and $requireRunning.report.changes.Count -eq 0) 'RequireRunning must fail read-only when absent'
}

$reqHealthyRoot=Join-Path $evidence 'ro-running-required'
Copy-InstalledFixture $root $reqHealthyRoot
Add-BatchSpec 'running-required' 'Verify' 'running-required' $reqHealthyRoot {
    param($requireHealthy)
    Assert ($requireHealthy.exitCode -eq 0 -and $requireHealthy.report.processState -eq 'running-verified' -and $requireHealthy.report.changes.Count -eq 0) 'RequireRunning did not accept a healthy existing process'
}

foreach($case in @('untrusted-url','missing-hash')){
    $invalidRoot=Join-Path $evidence $case
    Add-BatchSpec $case 'Install' $case $invalidRoot {
        param($invalid,$d)
        Assert ($invalid.exitCode -ne 0 -and -not (Test-Path -LiteralPath (Join-Path $d.ir 'transport.json')) -and -not (Test-Path -LiteralPath (Join-Path $d.ir 'app'))) "Invalid official metadata reached remote execution: $($d.c)"
    } @{c=$case;ir=$invalidRoot}
}

$junctionRoot=Join-Path $evidence 'reparse'
$redirectRoot=Join-Path $evidence 'redirect-target'
$null=New-Item -ItemType Directory -Path $junctionRoot,$redirectRoot -Force
$null=New-Item -ItemType Junction -Path (Join-Path $junctionRoot 'app') -Target $redirectRoot
Add-BatchSpec 'reparse' 'Install' 'success' $junctionRoot {
    param($junction,$d)
    Assert ($junction.exitCode -ne 0 -and @(Get-ChildItem -LiteralPath $d.redirectRoot -Force).Count -eq 0) 'Reparse installation path must be refused before writes'
} @{redirectRoot=$redirectRoot}

$startupTime=([datetimeoffset]'2026-11-10T22:42:20+08:00').LocalDateTime.ToString('yyyy/MM/dd HH:mm:ss',[Globalization.CultureInfo]::InvariantCulture)
$startupLineTemplate="$startupTime magpie 0.1.3616 started (app, pid 14124, windows/amd64); this log: __PORTABLE_LOG__"
$exeStartupUtc=([datetimeoffset]'2026-11-10T14:42:18.5219003Z').UtcDateTime

$updatedRoot=Join-Path $evidence 'ro-running-update-exited'
Copy-InstalledFixture $root $updatedRoot $exeStartupUtc ("unrelated-private-fixture-line`n$startupLineTemplate`n")
Add-BatchSpec 'running-update-exited' 'Verify' 'running-update-exited' $updatedRoot {
    param($updated)
    Assert ($updated.exitCode -eq 0 -and $updated.report.processState -eq 'running-verified' -and $updated.report.processes[0].parent -eq 'exited' -and $updated.report.processes[0].launchEvidence -eq 'portable-startup-log') "Self-updated process with corroborated startup log must verify: $($updated.stdout)"
    Assert ($updated.report.changes.Count -eq 0 -and $updated.stdout -notmatch 'unrelated-private-fixture-line') 'Update verification must be read-only and must not disclose unrelated logs'
}

# An exited parent never permits missing, truncated, duplicated or mismatched startup evidence.
$badLogs=[ordered]@{
    'no-startup'='unrelated-private-fixture-line'
    'wrong-pid'=$startupLineTemplate.Replace('pid 14124','pid 99999')
    'wrong-version'=$startupLineTemplate.Replace('0.1.3616','0.1.3598')
    'wrong-arch'=$startupLineTemplate.Replace('windows/amd64','windows/arm64')
    'wrong-path'=$startupLineTemplate.Replace('__PORTABLE_LOG__','D:\other\data\logs\app.log')
    'wrong-time'=$startupLineTemplate.Replace($startupTime,([datetimeoffset]'2026-11-10T23:42:20+08:00').LocalDateTime.ToString('yyyy/MM/dd HH:mm:ss',[Globalization.CultureInfo]::InvariantCulture))
    'truncated'="$startupTime magpie 0.1.3616 started (app, pid 14124"
    'duplicate'="$startupLineTemplate`n$startupLineTemplate"
}
foreach($name in $badLogs.Keys){
    $badLogRoot=Join-Path $evidence ('ro-badlog-' + $name)
    Copy-InstalledFixture $root $badLogRoot $exeStartupUtc ($badLogs[$name]+"`n")
    Add-BatchSpec ('badlog-' + $name) 'Verify' 'running-update-exited' $badLogRoot {
        param($invalid,$d)
        Assert ($invalid.exitCode -ne 0 -and $invalid.report.status -eq 'failed' -and $invalid.report.changes.Count -eq 0) "Invalid startup log accepted: $($d.n)"
        Assert ($invalid.stdout -notmatch 'unrelated-private-fixture-line') 'Private log content leaked'
    } @{n=$name}
}

foreach($case in @('running-wrong-owner','running-update-wrong-owner','running-update-live-bad-owner','running-update-live-bad-session','running-update-live-bad-name','running-update-live-bad-path','running-update-live-newer-parent')){
    $ownerRoot=Join-Path $evidence ('ro-' + $case)
    Copy-InstalledFixture $root $ownerRoot $exeStartupUtc ($startupLineTemplate+"`n")
    Add-BatchSpec $case 'Verify' $case $ownerRoot {
        param($invalid,$d)
        Assert ($invalid.exitCode -ne 0 -and $invalid.report.status -eq 'failed' -and $invalid.report.changes.Count -eq 0) "Invalid owner/live parent accepted: $($d.c) $($invalid.stdout)"
    } @{c=$case}
}

$liveParentRoot=Join-Path $evidence 'ro-running-update-live'
Copy-InstalledFixture $root $liveParentRoot $exeStartupUtc ($startupLineTemplate+"`n")
Add-BatchSpec 'running-update-live' 'Verify' 'running-update-live' $liveParentRoot {
    param($liveParent)
    Assert ($liveParent.exitCode -eq 0 -and $liveParent.report.processes[0].parent -eq 'magpie.exe' -and $liveParent.report.processes[0].launchEvidence -eq 'same-user-magpie-parent' -and $liveParent.report.changes.Count -eq 0) 'Healthy same-path same-owner same-session live Magpie parent must pass'
}

$futureRoot=Join-Path $evidence 'ro-future-binary'
Copy-InstalledFixture $root $futureRoot ([datetimeoffset]'2026-11-10T14:43:20Z').UtcDateTime ($startupLineTemplate+"`n")
Add-BatchSpec 'future-binary' 'Verify' 'running-update-exited' $futureRoot {
    param($futureBinary)
    Assert ($futureBinary.exitCode -ne 0 -and $futureBinary.report.error -eq 'Executable/process startup times conflict') 'Binary modified after process startup must not prove an exited parent'
}

$missingLogRoot=Join-Path $evidence 'missing-startup-log'
Copy-InstalledFixture $root $missingLogRoot $exeStartupUtc
Add-BatchSpec 'missing-startup-log' 'Verify' 'running-update-exited' $missingLogRoot {
    param($missingLog)
    Assert ($missingLog.exitCode -ne 0 -and $missingLog.report.error -eq 'Portable startup log is missing for exited parent' -and $missingLog.report.changes.Count -eq 0) 'Missing startup log must fail closed'
}

$multiExpRoot=Join-Path $evidence 'ro-running-multi-explorer'
Copy-InstalledFixture $root $multiExpRoot $exeStartupUtc ($startupLineTemplate+"`n")
Add-BatchSpec 'running-multi-explorer' 'Verify' 'running-multi-explorer' $multiExpRoot {
    param($multiExp)
    Assert ($multiExp.exitCode -eq 0 -and $multiExp.report.processState -eq 'running-verified' -and $multiExp.report.processes[0].parentPid -eq 12 -and $multiExp.report.processes[0].launchEvidence -eq 'interactive-explorer' -and $multiExp.report.changes.Count -eq 0) "Same-session multi-explorer (shell + /factory) must pass: $($multiExp.stdout)"
}

$crossSessRoot=Join-Path $evidence 'ro-multi-explorer-cross-session'
Copy-InstalledFixture $root $crossSessRoot $exeStartupUtc ($startupLineTemplate+"`n")
Add-BatchSpec 'multi-explorer-cross-session' 'Verify' 'multi-explorer-cross-session' $crossSessRoot {
    param($crossSess)
    Assert ($crossSess.exitCode -ne 0 -and $crossSess.report.error -eq 'Expected interactive Explorer processes to share one session' -and $crossSess.report.changes.Count -eq 0) "Cross-session explorers must fail closed: $($crossSess.stdout)"
}

$batchResults=Invoke-CaseBatch $batchSpecs.ToArray()
for($i=0;$i -lt $batchSpecs.Count;$i++){
    & $batchSpecs[$i].check $batchResults[$i] $batchSpecs[$i].data
    $cases++
}
[ordered]@{status='passed';cases=$cases;evidence=$evidence}|ConvertTo-Json -Compress
} finally {
    $workerRunspace.Close()
    $workerRunspace.Dispose()
}
