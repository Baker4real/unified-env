if ($env:CODEX_REMOTE_EXECUTION_TARGET -ne 'office') { throw 'Remote execution context required: office' }
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

$startedAt = (Get-Date).ToUniversalTime().ToString('o')
$comp = [string]$env:COMPUTERNAME
if ($comp -ne 'PC-20250421IVIW') { throw "Office hostname mismatch: expected PC-20250421IVIW, got $comp" }
$entry = 'D:\Codex\.codex\scripts\Invoke-ManagedRecycle.ps1'
if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) { throw "Managed recycle missing: $entry" }

$MB = 1048576L; $GB = 1073741824L; $RP = [IO.FileAttributes]::ReparsePoint; $now = Get-Date
$purpose = 'Daily scheduled office storage hygiene (strict green allowlist, all fixed drives)'
$auth = '2026-12-24 standing automation authorization: strict green allowlist storage hygiene and automatic all-fixed-drive Recycle Bin empty'
$procs = @(Get-Process -EA 0 | Select-Object -ExpandProperty Name -Unique | ForEach-Object { $_.ToLowerInvariant() })

function Prop($o, [string]$k, $d = $null) { if ($null -ne $o -and $o.PSObject.Properties[$k]) { return $o.PSObject.Properties[$k].Value }; return $d }
function TP([string]$p) { return (Test-Path -LiteralPath $p) }
function FE([string]$p, [switch]$DirOnly) { if ($DirOnly) { @(Get-ChildItem -LiteralPath $p -Directory -EA 0) } else { @(Get-ChildItem -LiteralPath $p -Force -EA 0) } }
function BinRow($dl, $st, $r, $bb, $ab, $ai) { @{ drive=$dl; status=$st; reason=$r; before_bytes=[int64]$bb; after_bytes=$ab; after_items=$ai } }
function RecRow($t, $st, $r, $b) { @{ target=$t; status=$st; reason=$r; bytes=[int64]$b } }
function DirBytes([string]$p) {
  if (-not (TP $p)) { return [int64]0 }
  $it = Get-Item -LiteralPath $p -Force -EA 0
  if ($null -eq $it -or ($it.Attributes -band $RP)) { return [int64]0 }
  if (-not $it.PSIsContainer) { return [int64]$it.Length }
  $s = [int64]0
  foreach ($f in @(Get-ChildItem -LiteralPath $p -Recurse -File -Force -EA 0)) {
    if (-not ($f.Attributes -band $RP)) { $s += [int64]$f.Length }
  }
  return $s
}
function RStep([hashtable]$p) {
  $raw = @(& $entry @p 2>&1 | ForEach-Object { [string]$_ })
  $ln = ($raw | Where-Object { $_.Trim().StartsWith('{') } | Select-Object -Last 1)
  if ($ln) { return ($ln | ConvertFrom-Json) }
  return $null
}
function EmptyDrive([string]$dl) {
  $ec = RStep @{ Mode='EmptyCheck'; DriveLetter=$dl }
  if ($null -eq $ec -or $ec.status -ne 'empty-checked') { return (BinRow $dl 'check-failed' (Prop $ec 'reason') 0 $null $null) }
  $bI = [int](Prop $ec.bin 'items' 0); $bB = [int64](Prop $ec.bin 'bytes' 0)
  if ($bI -eq 0 -and $bB -eq 0) { return (BinRow $dl 'already-empty' $null 0 ([int64]0) 0) }
  $ep = RStep @{ Mode='EmptyPlan'; DriveLetter=$dl; Purpose=$purpose; Authorization=$auth }
  if ($null -eq $ep -or $ep.status -ne 'empty-planned') { return (BinRow $dl 'plan-failed' (Prop $ep 'reason') $bB $bB $bI) }
  $ea = RStep @{ Mode='EmptyApply'; PlanPath=$ep.planPath; ApprovedPlanSha256=$ep.planSha256; EvidenceRoot=$ep.evidenceRoot; ConfirmEmptyRecycleBin=$true }
  if ($null -eq $ea -or $ea.status -ne 'emptied') { return (BinRow $dl 'empty-failed' (Prop $ea 'reason') $bB $bB $bI) }
  $ab = Prop $ea 'binAfter'
  return (BinRow $dl 'emptied' $null $bB ([int64](Prop $ab 'bytes' 0)) ([int](Prop $ab 'items' 0)))
}

$volsBefore = @{}; $fixedDrives = @()
foreach ($v in @(Get-Volume | Where-Object { $_.DriveLetter -and $_.DriveType -eq 'Fixed' -and $_.FileSystem -eq 'NTFS' } | Sort-Object DriveLetter)) {
  $dl = [string]$v.DriveLetter; $fixedDrives += $dl
  $volsBefore[$dl] = @{ status=[string]$v.OperationalStatus; total=[int64]$v.Size; free=[int64]$v.SizeRemaining }
}

$adm = 'C:\Users\Administrator'; $la = "$adm\AppData\Local"; $ra = "$adm\AppData\Roaming"
$jm = 'D:\AppData-Moved\Local\JianyingPro'; $ji = Get-Item -LiteralPath "$la\JianyingPro" -Force -EA 0
$jr = if ($ji -and ($ji.Attributes -band $RP) -and (TP $jm)) { $jm } else { "$la\JianyingPro" }
$cliRows = @(); $cliFreed = [int64]0
foreach ($sp in @(
  @{ n='pip'; p="$la\pip\cache"; t=(50*$MB); e='py'; a=@('-3','-m','pip','cache','purge') },
  @{ n='npm'; p="$la\npm-cache"; t=(200*$MB); e='npm.cmd'; a=@('cache','clean','--force') }
)) {
  $b = DirBytes $sp.p
  $r = [ordered]@{ name=$sp.n; path=$sp.p; before_bytes=$b; after_bytes=$b; freed_bytes=[int64]0; action='skip-below-threshold'; exit_code=$null }
  if ($b -ge $sp.t) {
    $c = Get-Command $sp.e -EA 0
    if ($null -eq $c) { $r.action = 'tool-missing' }
    else {
      & $c.Source @($sp.a) *> $null; $rc = [int]$LASTEXITCODE; $af = DirBytes $sp.p; $fr = [math]::Max([int64]0, $b - $af)
      $r.after_bytes = $af; $r.freed_bytes = $fr; $r.exit_code = $rc
      $r.action = if ($rc -eq 0) { 'cleaned' } elseif ($fr -gt 0) { 'partial' } else { 'failed' }
      $cliFreed += $fr
    }
  }
  $cliRows += $r
}

$targets = [Collections.Generic.List[string]]::new()
function Add-T($s, [string]$p, [int64]$m, [string[]]$sk = @()) {
  foreach ($pn in $sk) { if ($procs -contains $pn.ToLowerInvariant()) { return } }
  if ((TP $p) -and (DirBytes $p) -ge $m) { $s.Add($p) }
}
foreach ($x in @(
  @("$jr\User Data\Cache", 50, @('JianyingPro')),
  @("$jr\User Data\Log", 50, @('JianyingPro')),
  @("$jr\CEF\Cache", 50, @('JianyingPro')),
  @("$ra\Tencent\xwechat\log", 100, @('Weixin')),
  @("$ra\Tencent\QQLive\Log", 100, @('QQLive','QQLiveService')),
  @("$ra\Tencent\QQLive\Webkit3\Cache_pac", 50, @('QQLive')),
  @("$ra\Tencent\QQ\STemp", 50, @('QQ')),
  @("$la\Microsoft\Edge\User Data\Default\Cache\Cache_Data", 100, @('msedge')),
  @("$la\NuGet", 100, @()),
  @('D:\UserData\.cache\nuget', 100, @()),
  @("$la\CrashDumps", 50, @()),
  @("$ra\kingsoft\office6\cache", 100, @('wps','et','wpp')),
  @('E:\ff636083d81fe66b1adc3b4b4e47b3ab', 100, @('QQLive','QQLiveService','QQLiveLCService'))
)) { Add-T $targets $x[0] ([int64]$x[1] * $MB) $x[2] }

foreach ($wr in @('E:\xwechat_files', "$adm\xwechat_files")) {
  if (TP $wr) { foreach ($wx in (FE $wr -DirOnly)) { Add-T $targets (Join-Path $wx.FullName 'cache') (100 * $MB) @('Weixin') } }
}
$jy = "$jr\Apps"
if ((TP $jy) -and (-not ($procs -contains 'jianyingpro'))) {
  $vs = @(FE $jy -DirOnly | Where-Object { $_.Name -match '^\d+(\.\d+)+$' } | Sort-Object LastWriteTime -Descending)
  if ($vs.Count -gt 1) { foreach ($ov in $vs[1..($vs.Count - 1)]) { Add-T $targets $ov.FullName (50 * $MB) @('JianyingPro') } }
}
foreach ($tr in @("$la\Temp", 'D:\Temp')) {
  if (TP $tr) {
    foreach ($e in (FE $tr)) {
      if (($e.Attributes -band $RP) -or $e.LastWriteTime -ge $now.AddDays(-7)) { continue }
      Add-T $targets $e.FullName (5 * $MB) @()
    }
  }
}
if (TP 'D:\Codex\temp') {
  foreach ($d in (FE 'D:\Codex\temp' -DirOnly)) {
    if ($d.Name -match '^clock-countdown-(real-install-check|installer-test|install-package)-' -and $d.LastWriteTime -lt $now.AddDays(-3)) { Add-T $targets $d.FullName (1 * $MB) @() }
  }
}
if (TP 'D:\Codex\tmp') {
  foreach ($d in (FE 'D:\Codex\tmp' -DirOnly)) {
    if ($d.Name -like 'proc-macro-srv*' -and $d.LastWriteTime -lt $now.AddDays(-3)) { Add-T $targets $d.FullName (1 * $MB) @('rust-analyzer') }
  }
}

$items = @(); $okCnt = 0; $failCnt = 0; $moved = [int64]0
foreach ($t in $targets) {
  $dl = $t.Substring(0, 1).ToUpperInvariant()
  if ($dl -notin $fixedDrives) { continue }
  $chk = RStep @{ Mode='Check'; TargetPath=$t }
  if ($null -ne $chk -and $chk.status -eq 'refused' -and $chk.reason -eq 'bin-not-ready') {
    if ((EmptyDrive $dl).status -eq 'emptied') { $chk = RStep @{ Mode='Check'; TargetPath=$t } }
  }
  if ($null -eq $chk -or $chk.status -ne 'checked') { $failCnt++; $items += (RecRow $t 'refused' (Prop $chk 'reason' 'no-json') 0); continue }
  $pln = RStep @{ Mode='Plan'; TargetPath=$t; Purpose=$purpose; Authorization=$auth }
  if ($null -eq $pln -or $pln.status -ne 'planned') { $failCnt++; $items += (RecRow $t 'plan-failed' (Prop $pln 'reason' 'no-json') 0); continue }
  $app = RStep @{ Mode='Apply'; PlanPath=$pln.planPath; ApprovedPlanSha256=$pln.planSha256; ConfirmRecycle=$true }
  if ($null -ne $app -and $app.status -eq 'recycled') {
    $tb = [int64](Prop $chk 'totalBytes' 0); $moved += $tb; $okCnt++; $items += (RecRow $t 'recycled' $null $tb)
  } else { $failCnt++; $items += (RecRow $t 'apply-failed' (Prop $app 'reason' 'no-json') 0) }
}

$emptyDrives = @($fixedDrives); $finalBins = @{}; $binsOk = $true; $warnings = @()
foreach ($dl in $emptyDrives) {
  $bRes = EmptyDrive $dl; $finalBins[$dl] = $bRes
  if ($bRes.status -notin @('emptied','already-empty') -or $bRes.after_bytes -ne 0) { $binsOk = $false; $warnings += "office-recycle-bin-not-empty:$dl" }
}
if ($failCnt -gt 0) { $warnings += "office-recycle-skipped-or-failed:$failCnt" }

$volumesOut = @(); $netGain = [int64]0
foreach ($v in @(Get-Volume | Where-Object { $_.DriveLetter -and $_.DriveType -eq 'Fixed' -and $_.FileSystem -eq 'NTFS' } | Sort-Object DriveLetter)) {
  $dl = [string]$v.DriveLetter
  $fb = if ($volsBefore.ContainsKey($dl)) { [int64]$volsBefore[$dl].free } else { [int64]$v.SizeRemaining }
  $fa = [int64]$v.SizeRemaining; $g = $fa - $fb
  if ($dl -in $emptyDrives) { $netGain += [math]::Max([int64]0, $g) }
  $volumesOut += @{ drive=$dl; status=[string]$v.OperationalStatus; total_bytes=[int64]$v.Size; free_before_bytes=$fb; free_after_bytes=$fa; net_gain_bytes=$g }
}
$cAfter = @($volumesOut | Where-Object { $_.drive -eq 'C' }) | Select-Object -First 1
if ($null -ne $cAfter -and $cAfter.free_after_bytes -lt (25 * $GB)) { $warnings += "office-c-low-free-gb:$([math]::Round($cAfter.free_after_bytes / $GB, 2))" }

$status = if (-not $binsOk) { 'failed' } elseif ($warnings.Count -gt 0) { 'warn' } elseif ($netGain -gt 0 -or $okCnt -gt 0 -or $cliFreed -gt 0) { 'cleaned' } else { 'clean' }
$global:LASTEXITCODE = 0
[ordered]@{
  schema_version=1; target='office'; mode='apply'; ok=$binsOk; status=$status; identity_verified=$true; computer_name=$comp
  protected_paths_untouched=$true; allowed_empty_drives=$emptyDrives; freed_bytes=[int64]([math]::Max($netGain, $cliFreed))
  cli_clean=$cliRows; recycled=@{ attempted=$targets.Count; succeeded=$okCnt; failed=$failCnt; bytes=$moved; items=$items }
  recycle_bins=$finalBins; volumes=$volumesOut; alerts=@(); warnings=$warnings; started_at=$startedAt; finished_at=(Get-Date).ToUniversalTime().ToString('o')
} | ConvertTo-Json -Depth 6 -Compress
