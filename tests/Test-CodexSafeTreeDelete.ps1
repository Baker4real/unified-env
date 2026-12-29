[CmdletBinding()]
param(
    [ValidateSet('All', 'Core', 'Extended')][string]$Slice = 'All'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$projectRoot = Split-Path -Parent $PSScriptRoot
$productionEntryPath = Join-Path $projectRoot 'scripts\Invoke-CodexSafeTreeDelete.ps1'
$entryPath = Join-Path $PSScriptRoot 'Invoke-CodexSafeTreeDeleteFixture.ps1'
$hostSafetyLibraryPath = Join-Path $projectRoot 'scripts\lib\CodexHostSafety.ps1'
$safeTreeDeleteLibraryPath = Join-Path $projectRoot 'scripts\lib\CodexSafeTreeDelete.ps1'
$productionPolicyPath = Join-Path $projectRoot 'managed\safe-tree-delete\policy.json'
$fixtureRoot = Join-Path $projectRoot ("reports\safe-tree-delete-test-{0}" -f ([guid]::NewGuid().ToString('N')))
$targetPath = Join-Path $fixtureRoot 'candidate'
# 两个深度 0 构建产物根直接放在 fixture 根下（深度 1），由 fixture 条目逐个精确 deny：结构规则 3 要求嵌套 root
# 被父条目精确覆盖，规则 1 又要求该 deny 不深于父条目的最小后代深度（#84）。
$rootTargetParent = $fixtureRoot
$rootTargetPath = Join-Path $rootTargetParent 'root-target-build-output'
$rollbackRootParent = $fixtureRoot
$rollbackRootTarget = Join-Path $rollbackRootParent 'rollback-build-output'
$rollbackSiblingPath = Join-Path $rollbackRootParent 'rollback-must-survive.txt'
$evidenceRoot = Join-Path $fixtureRoot 'evidence'
$policyPath = Join-Path $fixtureRoot 'policy.json'
$invalidProjectRootPolicyPath = Join-Path $fixtureRoot 'invalid-project-root-policy.json'
$invalidStateRootPolicyPath = Join-Path $fixtureRoot 'invalid-state-root-policy.json'
$invalidProjectStateBuildOutputPolicyPath = Join-Path $fixtureRoot 'invalid-project-state-build-output-policy.json'
$invalidEmptyProjectStateRootPolicyPath = Join-Path $fixtureRoot 'invalid-empty-project-state-root-policy.json'
$invalidRetiredProjectRootPolicyPath = Join-Path $fixtureRoot 'invalid-retired-project-root-policy.json'
$invalidSchemaTypePolicyPath = Join-Path $fixtureRoot 'invalid-schema-type-policy.json'
$invalidDepthTypePolicyPath = Join-Path $fixtureRoot 'invalid-depth-type-policy.json'
$emptyProjectStateParent = Join-Path 'D:\Codex\projects' ('.safe-tree-delete-project-state-test-{0}' -f ([guid]::NewGuid().ToString('N')))
$emptyProjectStateTarget = Join-Path $emptyProjectStateParent '.codex'
$emptyProjectStateChild = Join-Path $emptyProjectStateTarget 'skill-state'
$emptyProjectStateFile = Join-Path $emptyProjectStateChild 'must-survive.txt'
$retiredProjectRoot = Join-Path 'D:\Codex\projects' ('.safe-tree-delete-retired-project-test-{0}' -f ([guid]::NewGuid().ToString('N')))
$retiredProjectChild = Join-Path $retiredProjectRoot 'nested'
$retiredProjectFile = Join-Path $retiredProjectChild 'payload.txt'
$retiredProjectQuarantinePath = $null
$unlistedRetiredProjectRoot = Join-Path 'D:\Codex\projects' ('.safe-tree-delete-unlisted-project-test-{0}' -f ([guid]::NewGuid().ToString('N')))
$unicodeProjectStem = '.safe-tree-delete-unicode-project-test-{0}-' -f ([guid]::NewGuid().ToString('N'))
$unicodeNfcProjectRoot = Join-Path 'D:\Codex\projects' ($unicodeProjectStem + [string][char]0x00E9)
$unicodeNfdProjectRoot = Join-Path 'D:\Codex\projects' ($unicodeProjectStem + 'e' + [string][char]0x0301)
$unicodeNfdProjectFile = Join-Path $unicodeNfdProjectRoot 'must-survive.txt'
$largeSparseTargetPath = Join-Path $fixtureRoot 'large-sparse-candidate'
$largeSparseFilePath = Join-Path $largeSparseTargetPath 'large-zero.bin'
$largeSparseQuarantinePath = $null
$deletePendingProbePath = Join-Path $fixtureRoot 'delete-pending-probe'
$linkAwareTargetPath = Join-Path $fixtureRoot 'link-aware-build-output'
$linkAwarePolicyPath = Join-Path $fixtureRoot 'link-aware-policy.json'
$linkAwareExternalPath = Join-Path $fixtureRoot 'link-aware-external'
$linkAwareExternalFile = Join-Path $linkAwareExternalPath 'must-survive.txt'
$linkAwareJunctionPath = Join-Path $linkAwareTargetPath 'linked-package'
$linkAwareInternalPath = Join-Path $linkAwareTargetPath '.store\package'
$linkAwareHardLinkPath = Join-Path $linkAwareTargetPath 'shared-cache.bin'
$linkAwareDescendantPath = Join-Path $linkAwareTargetPath 'descendant'

function Assert-True {
    param([Parameter(Mandatory)][bool]$Condition, [Parameter(Mandatory)][string]$Message)
    if (-not $Condition) { throw $Message }
}

function Assert-Throws {
    param([Parameter(Mandatory)][scriptblock]$Action, [Parameter(Mandatory)][string]$Message)
    try { & $Action | Out-Null } catch { return $_.Exception.Message }
    throw $Message
}

function Get-ExceptionChainText {
    param([Parameter(Mandatory)][Exception]$Exception)

    $parts = [Collections.Generic.List[string]]::new()
    $current = $Exception
    while ($null -ne $current) {
        $nativeErrorCode = if ($current.PSObject.Properties.Name -contains 'NativeErrorCode') {
            "; NativeErrorCode=$($current.NativeErrorCode)"
        } else { '' }
        $parts.Add("$($current.GetType().FullName): $($current.Message)$nativeErrorCode")
        $current = $current.InnerException
    }
    return $parts -join ' -> '
}

Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using Microsoft.Win32.SafeHandles;

public static class CodexSafeDeleteSparseFixture
{
    private const uint FsctlSetSparse = 0x000900C4;
    private const uint GenericRead = 0x80000000;
    private const uint GenericWrite = 0x40000000;
    private const uint DeleteAccess = 0x00010000;
    private const uint OpenExisting = 3;
    private const uint OpenAlways = 4;
    private const uint FileAttributeNormal = 0x00000080;
    private const uint FileFlagBackupSemantics = 0x02000000;
    private const uint FileFlagOpenReparsePoint = 0x00200000;
    private const int FileDispositionInfo = 4;

    [StructLayout(LayoutKind.Sequential)]
    private struct NativeFileDispositionInfo
    {
        [MarshalAs(UnmanagedType.U1)]
        public bool DeleteFile;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool DeviceIoControl(
        SafeFileHandle device,
        uint controlCode,
        IntPtr inputBuffer,
        uint inputBufferSize,
        IntPtr outputBuffer,
        uint outputBufferSize,
        out uint bytesReturned,
        IntPtr overlapped);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern SafeFileHandle CreateFileW(
        string fileName,
        uint desiredAccess,
        FileShare shareMode,
        IntPtr securityAttributes,
        uint creationDisposition,
        uint flagsAndAttributes,
        IntPtr templateFile);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SetFileInformationByHandle(
        SafeFileHandle fileHandle,
        int fileInformationClass,
        ref NativeFileDispositionInfo fileInformation,
        uint bufferSize);

    public static void CreateZeroFile(string path, long length)
    {
        using (FileStream stream = new FileStream(path, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.None))
        {
            uint bytesReturned;
            if (!DeviceIoControl(
                stream.SafeFileHandle,
                FsctlSetSparse,
                IntPtr.Zero,
                0,
                IntPtr.Zero,
                0,
                out bytesReturned,
                IntPtr.Zero))
            {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Unable to mark the large-file fixture sparse.");
            }
            stream.SetLength(length);
            stream.Flush(true);
        }
    }

    public static long WaitForDeleteShare(string path, int timeoutMilliseconds)
    {
        Stopwatch stopwatch = Stopwatch.StartNew();
        while (stopwatch.ElapsedMilliseconds < timeoutMilliseconds)
        {
            using (SafeFileHandle handle = CreateFileW(
                path,
                DeleteAccess,
                FileShare.Read | FileShare.Write | FileShare.Delete,
                IntPtr.Zero,
                OpenExisting,
                FileAttributeNormal | FileFlagOpenReparsePoint,
                IntPtr.Zero))
            {
                if (!handle.IsInvalid)
                {
                    return stopwatch.ElapsedMilliseconds;
                }
                int error = Marshal.GetLastWin32Error();
                if (error != 5 && error != 32)
                {
                    throw new Win32Exception(error, "Unable to probe DELETE sharing for the sparse fixture.");
                }
            }
            Thread.Sleep(50);
        }
        throw new TimeoutException("The sparse fixture did not release DELETE sharing within the test timeout.");
    }

    public static int ProbeNamedStreamOpenWhileDeletePending(string directoryPath)
    {
        using (SafeFileHandle directoryHandle = CreateFileW(
            directoryPath,
            GenericRead | DeleteAccess,
            FileShare.Read,
            IntPtr.Zero,
            OpenExisting,
            FileFlagBackupSemantics | FileFlagOpenReparsePoint,
            IntPtr.Zero))
        {
            if (directoryHandle.IsInvalid)
            {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Unable to open the delete-pending stream probe directory.");
            }

            NativeFileDispositionInfo disposition = new NativeFileDispositionInfo { DeleteFile = true };
            if (!SetFileInformationByHandle(
                directoryHandle,
                FileDispositionInfo,
                ref disposition,
                checked((uint)Marshal.SizeOf<NativeFileDispositionInfo>())))
            {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Unable to mark the stream probe directory delete-pending.");
            }

            try
            {
                using (SafeFileHandle streamHandle = CreateFileW(
                    directoryPath + ":delete-pending-probe",
                    GenericWrite,
                    FileShare.Read | FileShare.Write | FileShare.Delete,
                    IntPtr.Zero,
                    OpenAlways,
                    FileAttributeNormal | FileFlagOpenReparsePoint,
                    IntPtr.Zero))
                {
                    return streamHandle.IsInvalid ? Marshal.GetLastWin32Error() : 0;
                }
            }
            finally
            {
                disposition.DeleteFile = false;
                if (!SetFileInformationByHandle(
                    directoryHandle,
                    FileDispositionInfo,
                    ref disposition,
                    checked((uint)Marshal.SizeOf<NativeFileDispositionInfo>())))
                {
                    throw new Win32Exception(Marshal.GetLastWin32Error(), "Unable to cancel delete-pending for the stream probe directory.");
                }
            }
        }
    }
}
'@

function Remove-TestTree {
    param([Parameter(Mandatory)][string]$Path)
    if (-not [IO.Directory]::Exists($Path)) { return }
    $snapshot = Get-CodexHookCapabilityDirectoryTreeSnapshot `
        -Path $Path `
        -CapabilityRoot (Split-Path -Parent $Path) `
        -AllowedExactPaths @($Path) `
        -Name 'safe-delete test cleanup snapshot'
    Remove-CodexHookCapabilityDirectoryTree `
        -Path $Path `
        -CapabilityRoot (Split-Path -Parent $Path) `
        -AllowedExactPaths @($Path) `
        -ExpectedRootIdentity @($snapshot.rootIdentity) `
        -ExpectedTreeManifest $snapshot `
        -Scope 'safe-delete test cleanup'
}

function New-InterruptedPurgeFixture {
    param([Parameter(Mandatory)][string]$Path)

    [void][IO.Directory]::CreateDirectory($Path)
    [IO.File]::WriteAllText(
        (Join-Path $Path 'already-purged.txt'),
        'already-purged',
        [Text.UTF8Encoding]::new($false))
    [IO.File]::WriteAllText(
        (Join-Path $Path 'still-present.txt'),
        'still-present',
        [Text.UTF8Encoding]::new($false))
    $plan = & $entryPath `
        -Mode Plan `
        -TargetPath $Path `
        -CapabilityRoot $fixtureRoot `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $apply = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$plan.planPath) `
        -ApprovedPlanSha256 ([string]$plan.planSha256) `
        -ConfirmApply `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $transaction = Get-Content -Raw -LiteralPath ([string]$apply.transactionPath) |
        ConvertFrom-Json -Depth 32 -DateKind String
    $transaction.status = 'purging'
    $transaction.updatedAtUtc = [datetimeoffset]::UtcNow.ToString('o', [Globalization.CultureInfo]::InvariantCulture)
    $runDirectory = Split-Path -Parent ([string]$apply.transactionPath)
    Set-CodexHookCapabilityJson `
        -Path ([string]$apply.transactionPath) `
        -Document $transaction `
        -CapabilityRoot $runDirectory `
        -AllowedExactPaths @([string]$apply.transactionPath) `
        -Scope 'safe-delete partial purge fixture'
    [IO.File]::Delete((Join-Path ([string]$apply.quarantinePath) 'already-purged.txt'))
    $transactionSnapshot = Get-CodexHookCapabilityFileSnapshot `
        -Path ([string]$apply.transactionPath) `
        -CapabilityRoot $runDirectory `
        -AllowedExactPaths @([string]$apply.transactionPath) `
        -Name 'safe-delete partial purge fixture transaction'
    return [pscustomobject][ordered]@{
        targetPath = $Path
        quarantinePath = [string]$apply.quarantinePath
        transactionPath = [string]$apply.transactionPath
        transactionSha256 = [string]$transactionSnapshot.sha256
        remainingPath = Join-Path ([string]$apply.quarantinePath) 'still-present.txt'
    }
}

. $hostSafetyLibraryPath
. $safeTreeDeleteLibraryPath

$gitIgnoreLines = @([IO.File]::ReadAllLines((Join-Path $projectRoot '.gitignore')))
Assert-True (
    $gitIgnoreLines -ccontains 'reports/safe-tree-delete-test-*/'
) 'safe-delete fixture 必须被 Git 精确忽略，避免仓库 watcher 扫描大文件'

[void][IO.Directory]::CreateDirectory($targetPath)
$payloadPath = Join-Path $targetPath 'payload.txt'
[IO.File]::WriteAllText($payloadPath, 'keep-until-apply', [Text.UTF8Encoding]::new($false))
[IO.File]::SetAttributes($payloadPath, [IO.FileAttributes]::ReadOnly)
[void][IO.Directory]::CreateDirectory($rootTargetPath)
[IO.File]::WriteAllText((Join-Path $rootTargetPath 'root-payload.txt'), 'root-target', [Text.UTF8Encoding]::new($false))
[void][IO.Directory]::CreateDirectory($rollbackRootTarget)
[IO.File]::WriteAllText((Join-Path $rollbackRootTarget 'rollback-payload.txt'), 'rollback-target', [Text.UTF8Encoding]::new($false))
[IO.File]::WriteAllText($rollbackSiblingPath, 'must-survive', [Text.UTF8Encoding]::new($false))
[void][IO.Directory]::CreateDirectory($emptyProjectStateChild)
[void][IO.Directory]::CreateDirectory($retiredProjectChild)
[IO.File]::WriteAllText($retiredProjectFile, 'retired-project-payload', [Text.UTF8Encoding]::new($false))
[void][IO.Directory]::CreateDirectory($unicodeNfdProjectRoot)
[IO.File]::WriteAllText($unicodeNfdProjectFile, 'unicode-must-survive', [Text.UTF8Encoding]::new($false))
$policy = [pscustomobject][ordered]@{
    artifactType = 'env-governance.codex-safe-tree-delete-policy'
    schemaVersion = 3
    entries = @(
        [pscustomobject][ordered]@{
            id = 'fixture'
            capabilityRoot = $fixtureRoot
            minimumDescendantDepth = 1
            rootDeletionPurpose = 'none'
            deniedExactPaths = @($evidenceRoot, $rootTargetPath, $rollbackRootTarget)
        },
        [pscustomobject][ordered]@{
            id = 'fixture-root-target'
            capabilityRoot = $rootTargetPath
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'rebuildable-build-output'
            deniedExactPaths = @()
        },
        [pscustomobject][ordered]@{
            id = 'fixture-root-rollback'
            capabilityRoot = $rollbackRootTarget
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'rebuildable-build-output'
            deniedExactPaths = @()
        },
        [pscustomobject][ordered]@{
            id = 'fixture-empty-project-state'
            capabilityRoot = $emptyProjectStateTarget
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'empty-project-state'
            deniedExactPaths = @()
        },
        [pscustomobject][ordered]@{
            id = 'fixture-retired-project-root'
            capabilityRoot = $retiredProjectRoot
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'retired-project-root'
            deniedExactPaths = @()
        },
        [pscustomobject][ordered]@{
            id = 'fixture-unicode-retired-project-root'
            capabilityRoot = $unicodeNfcProjectRoot
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'retired-project-root'
            deniedExactPaths = @()
        }
    )
}
[IO.File]::WriteAllText($policyPath, ($policy | ConvertTo-Json -Depth 10), [Text.UTF8Encoding]::new($false))

$runAllSlices = ($Slice -ceq 'All')
try {
if ($runAllSlices -or $Slice -ceq 'Core') {
    Assert-True ([IO.File]::Exists($productionEntryPath)) '生产安全删除 CLI 必须存在'
    Assert-True ([IO.File]::Exists($entryPath)) '安全删除 fixture CLI 必须存在'
    $productionCommand = Get-Command -Name $productionEntryPath
    foreach ($forbiddenParameter in @('Fixture', 'FixturePolicyPath', 'FixtureEvidenceRoot', 'PolicyPath', 'EvidenceRoot')) {
        Assert-True (-not $productionCommand.Parameters.ContainsKey($forbiddenParameter)) "生产 CLI 不得暴露 $forbiddenParameter"
    }

    [void][IO.Directory]::CreateDirectory($deletePendingProbePath)
    $deletePendingStreamOpenError = [CodexSafeDeleteSparseFixture]::ProbeNamedStreamOpenWhileDeletePending(
        $deletePendingProbePath)
    Assert-True `
        ($deletePendingStreamOpenError -ne 0) `
        'delete-pending 目录必须拒绝原生 CreateFileW 新建 named stream'
    Assert-True ([IO.Directory]::Exists($deletePendingProbePath)) '取消 delete-pending 后必须保留探针目录'
    Assert-True `
        (@(Get-Item -LiteralPath $deletePendingProbePath -Stream * -Force -ErrorAction Stop | Where-Object {
            $_.Stream -cne ':$DATA'
        }).Count -eq 0) `
        'delete-pending 原生 stream 打开拒绝不得落入 ADS'

    $productionPolicy = Get-Content -LiteralPath $productionPolicyPath -Raw | ConvertFrom-Json -Depth 32
    Assert-True ($productionPolicy.schemaVersion -eq 4) '生产策略必须使用 schema v4'
    $legacyTempEntries = @($productionPolicy.entries | Where-Object { $_.id -ceq 'codex-legacy-temp' })
    Assert-True ($legacyTempEntries.Count -eq 1) '生产策略必须唯一声明 legacy temp capability root'
    $legacyTempEntry = $legacyTempEntries[0]
    Assert-True ($legacyTempEntry.capabilityRoot -ceq 'D:\Codex\.tmp') 'legacy temp capability root 必须精确指向 D:\Codex\.tmp'
    Assert-True ($legacyTempEntry.minimumDescendantDepth -eq 1) 'legacy temp capability root 不得删除根目录自身'
    Assert-True ($legacyTempEntry.rootDeletionPurpose -ceq 'none') 'legacy temp capability root 不得声明 root 删除用途'
    $dotnetCacheEntries = @($productionPolicy.entries | Where-Object {
        $_.id -ceq 'dotnet-bundle-extraction-cache'
    })
    Assert-True ($dotnetCacheEntries.Count -eq 1) '生产策略必须唯一声明 .NET bundle extraction cache capability root'
    $dotnetCacheEntry = $dotnetCacheEntries[0]
    Assert-True `
        ($dotnetCacheEntry.capabilityRoot -ceq 'D:\Codex\temp\.net') `
        '.NET bundle extraction cache capability root 必须精确指向 D:\Codex\temp\.net'
    Assert-True `
        ($dotnetCacheEntry.minimumDescendantDepth -eq 1 -and
            $dotnetCacheEntry.rootDeletionPurpose -ceq 'none') `
        '.NET bundle extraction cache capability 不得授权删除根目录自身'
    Assert-True `
        (@($dotnetCacheEntry.deniedExactPaths).Count -eq 1 -and
            $dotnetCacheEntry.deniedExactPaths[0] -ceq 'D:\Codex\temp\.net\CodexProviderSync') `
        '.NET bundle extraction cache capability 必须精确拒绝 CodexProviderSync'
    $userTempEntries = @($productionPolicy.entries | Where-Object { $_.id -ceq 'codex-user-temp' })
    Assert-True ($userTempEntries.Count -eq 1) '生产策略必须唯一声明 user temp capability root'
    $userTempEntry = $userTempEntries[0]
    Assert-True `
        ($userTempEntry.capabilityRoot -ceq 'D:\Codex\temp') `
        'user temp capability root 必须精确指向 D:\Codex\temp'
    Assert-True `
        ($userTempEntry.minimumDescendantDepth -eq 1 -and
            $userTempEntry.rootDeletionPurpose -ceq 'none') `
        'user temp capability 不得授权删除根目录自身'
    Assert-True `
        (@($userTempEntry.deniedExactPaths).Count -eq 1 -and
            $userTempEntry.deniedExactPaths[0] -ceq 'D:\Codex\temp\.net') `
        'user temp capability 必须精确拒绝 .net 子树，改走专用 .NET cache 条目'
    $memoriesEntries = @($productionPolicy.entries | Where-Object { $_.id -ceq 'codex-memories' })
    Assert-True ($memoriesEntries.Count -eq 1) '生产策略必须唯一声明 codex memories capability root'
    $memoriesEntry = $memoriesEntries[0]
    Assert-True `
        ($memoriesEntry.capabilityRoot -ceq 'D:\Codex\.codex\memories') `
        'codex memories capability root 必须精确指向 D:\Codex\.codex\memories'
    Assert-True `
        ($memoriesEntry.minimumDescendantDepth -eq 2 -and
            $memoriesEntry.rootDeletionPurpose -ceq 'none') `
        'codex memories capability 不得授权删除根目录或一级子目录自身'
    Assert-True `
        (@($memoriesEntry.deniedExactPaths).Count -eq 1 -and
            $memoriesEntry.deniedExactPaths[0] -ceq 'D:\Codex\.codex\memories\extensions\ad_hoc') `
        'codex memories capability 必须精确拒绝 extensions\ad_hoc 子树（notes 永不删除）'
    $productionPolicyExpectations = @(
        [pscustomobject]@{
            id = 'codex-managed-temp'
            capabilityRoot = 'D:\Codex\.codex\tmp'
            minimumDescendantDepth = 2
            rootDeletionPurpose = 'none'
        },
        [pscustomobject]@{
            id = 'environment-hook-pycache'
            capabilityRoot = 'D:\agents\projects\统一环境\managed\codex-hooks\hooks\__pycache__'
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'rebuildable-build-output'
        },
        [pscustomobject]@{
            id = 'environment-hook-lib-pycache'
            capabilityRoot = 'D:\agents\projects\统一环境\managed\codex-hooks\hooks\lib\__pycache__'
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'rebuildable-build-output'
        },
        [pscustomobject]@{
            id = 'environment-scripts-pycache'
            capabilityRoot = 'D:\agents\projects\统一环境\scripts\__pycache__'
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'rebuildable-build-output'
        },
        [pscustomobject]@{
            id = 'environment-tests-pycache'
            capabilityRoot = 'D:\agents\projects\统一环境\tests\__pycache__'
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'rebuildable-build-output'
        },
        [pscustomobject]@{
            id = 'environment-retired-project-state'
            capabilityRoot = 'D:\agents\projects\统一环境\.codex'
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'empty-project-state'
        },
        [pscustomobject]@{
            id = 'environment-remote-attachments'
            capabilityRoot = 'D:\agents\projects\统一环境\.codex-remote-attachments'
            minimumDescendantDepth = 1
            rootDeletionPurpose = 'none'
        },
        [pscustomobject]@{
            id = 'codex-visualizations'
            capabilityRoot = 'D:\Codex\.codex\visualizations'
            minimumDescendantDepth = 1
            rootDeletionPurpose = 'none'
        }
    )
    foreach ($expectedPolicyEntry in $productionPolicyExpectations) {
        $matchingPolicyEntries = @($productionPolicy.entries | Where-Object {
            $_.id -ceq $expectedPolicyEntry.id
        })
        Assert-True ($matchingPolicyEntries.Count -eq 1) "生产策略必须唯一声明 $($expectedPolicyEntry.id) capability root"
        $matchingPolicyEntry = $matchingPolicyEntries[0]
        Assert-True `
            ($matchingPolicyEntry.capabilityRoot -ceq $expectedPolicyEntry.capabilityRoot) `
            "$($expectedPolicyEntry.id) capability root 路径不匹配"
        Assert-True `
            ($matchingPolicyEntry.minimumDescendantDepth -eq $expectedPolicyEntry.minimumDescendantDepth) `
            "$($expectedPolicyEntry.id) minimumDescendantDepth 不匹配"
        Assert-True `
            ($matchingPolicyEntry.rootDeletionPurpose -ceq $expectedPolicyEntry.rootDeletionPurpose) `
            "$($expectedPolicyEntry.id) rootDeletionPurpose 不匹配"
        Assert-True `
            (@($matchingPolicyEntry.deniedExactPaths).Count -eq 0) `
            "$($expectedPolicyEntry.id) 不得隐含额外 denylist"
    }
    $productionEmptyProjectStateEntries = @($productionPolicy.entries | Where-Object {
        $_.rootDeletionPurpose -ceq 'empty-project-state'
    })
    Assert-True `
        ($productionEmptyProjectStateEntries.Count -eq 1 -and
            $productionEmptyProjectStateEntries[0].id -ceq 'environment-retired-project-state') `
        '生产策略必须全局唯一声明本项目 empty-project-state'
    $productionRetiredProjectEntries = @($productionPolicy.entries | Where-Object {
        $_.rootDeletionPurpose -ceq 'retired-project-root'
    })
    Assert-True `
        ($productionRetiredProjectEntries.Count -eq 0) `
        '完成退役删除后，生产策略不得残留 retired-project-root 授权'
    $productionRetiredEvidenceEntries = @($productionPolicy.entries | Where-Object {
        $_.rootDeletionPurpose -ceq 'retired-evidence-root'
    })
    Assert-True `
        ($productionRetiredEvidenceEntries.Count -eq 0) `
        '完成退役证据删除后，生产策略不得残留 retired-evidence-root 授权'
    $retiredCCSwitchEntries = @($productionPolicy.entries | Where-Object {
        $_.id -in @('cc-switch-rust-target', 'cc-switch-node-modules')
    })
    Assert-True `
        ($retiredCCSwitchEntries.Count -eq 0) `
        'CC Switch 已退役，生产策略不得保留其专用构建输出授权'
    $linkAwareProductionExpectations = @(
        [pscustomobject]@{
            id = 'codex-account-switch-rust-target'
            root = 'D:\Codex\projects\codex-account-switch\src-tauri\target'
            junctions = $false
        },
        [pscustomobject]@{
            id = 'serena-python-venv'
            root = 'D:\agents\projects\serena\.venv'
            junctions = $false
        },
        [pscustomobject]@{
            id = 'kimi-switch-rust-target'
            root = 'D:\agents\projects\kimi-switch\target'
            junctions = $false
        }
    )
    foreach ($expectedLinkAwareEntry in $linkAwareProductionExpectations) {
        $matchingLinkAwareEntries = @($productionPolicy.entries | Where-Object {
            $_.id -ceq $expectedLinkAwareEntry.id
        })
        Assert-True `
            ($matchingLinkAwareEntries.Count -eq 1) `
            "生产策略必须唯一声明 $($expectedLinkAwareEntry.id)"
        $matchingLinkAwareEntry = $matchingLinkAwareEntries[0]
        Assert-True `
            ($matchingLinkAwareEntry.capabilityRoot -ceq $expectedLinkAwareEntry.root -and
                $matchingLinkAwareEntry.minimumDescendantDepth -eq 0 -and
                $matchingLinkAwareEntry.rootDeletionPurpose -ceq 'rebuildable-build-output' -and
                $matchingLinkAwareEntry.allowHardLinks -eq $true -and
                $matchingLinkAwareEntry.allowInternalDirectoryJunctions -eq $expectedLinkAwareEntry.junctions) `
            "$($expectedLinkAwareEntry.id) link-aware 授权必须精确匹配"
    }
    $accountSwitchPlainBuildOutputExpectations = @(
        [pscustomobject]@{
            id = 'codex-account-switch-node-modules'
            root = 'D:\Codex\projects\codex-account-switch\node_modules'
        },
        [pscustomobject]@{
            id = 'codex-account-switch-dist'
            root = 'D:\Codex\projects\codex-account-switch\dist'
        },
        [pscustomobject]@{
            id = 'codex-account-switch-tauri-gen'
            root = 'D:\Codex\projects\codex-account-switch\src-tauri\gen'
        },
        [pscustomobject]@{
            id = 'kimi-switch-dist'
            root = 'D:\agents\projects\kimi-switch\dist'
        }
    )
    foreach ($expectedPlainBuildOutputEntry in $accountSwitchPlainBuildOutputExpectations) {
        $matchingPlainBuildOutputEntries = @($productionPolicy.entries | Where-Object {
            $_.id -ceq $expectedPlainBuildOutputEntry.id
        })
        Assert-True `
            ($matchingPlainBuildOutputEntries.Count -eq 1) `
            "生产策略必须唯一声明 $($expectedPlainBuildOutputEntry.id)"
        $matchingPlainBuildOutputEntry = $matchingPlainBuildOutputEntries[0]
        Assert-True `
            ($matchingPlainBuildOutputEntry.capabilityRoot -ceq $expectedPlainBuildOutputEntry.root -and
                $matchingPlainBuildOutputEntry.minimumDescendantDepth -eq 0 -and
                $matchingPlainBuildOutputEntry.rootDeletionPurpose -ceq 'rebuildable-build-output' -and
                $matchingPlainBuildOutputEntry.allowHardLinks -ne $true -and
                $matchingPlainBuildOutputEntry.allowInternalDirectoryJunctions -ne $true) `
            "$($expectedPlainBuildOutputEntry.id) 普通构建输出授权必须精确匹配且拒绝链接"
    }
    $attachmentRootError = Assert-Throws -Message '生产策略必须拒绝删除 remote attachments 根' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath 'D:\agents\projects\统一环境\.codex-remote-attachments' `
            -CapabilityRoot 'D:\agents\projects\统一环境\.codex-remote-attachments' `
            -FixturePolicyPath $productionPolicyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($attachmentRootError -match '最小后代深度') 'remote attachments 根拒绝必须返回稳定原因'
    $invalidSchemaTypePolicy = [pscustomobject][ordered]@{
        artifactType = 'env-governance.codex-safe-tree-delete-policy'
        schemaVersion = '3'
        entries = @([pscustomobject][ordered]@{
            id = 'invalid-schema-type'
            capabilityRoot = $fixtureRoot
            minimumDescendantDepth = 1
            rootDeletionPurpose = 'none'
            deniedExactPaths = @($evidenceRoot)
        })
    }
    [IO.File]::WriteAllText(
        $invalidSchemaTypePolicyPath,
        ($invalidSchemaTypePolicy | ConvertTo-Json -Depth 10),
        [Text.UTF8Encoding]::new($false))
    $schemaTypeError = Assert-Throws -Message '字符串 schemaVersion 必须失败关闭' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $targetPath `
            -CapabilityRoot $fixtureRoot `
            -FixturePolicyPath $invalidSchemaTypePolicyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($schemaTypeError -match 'schemaVersion.*JSON integer') 'schemaVersion 类型拒绝必须返回稳定原因'
    $invalidDepthTypePolicy = [pscustomobject][ordered]@{
        artifactType = 'env-governance.codex-safe-tree-delete-policy'
        schemaVersion = 3
        entries = @([pscustomobject][ordered]@{
            id = 'invalid-depth-type'
            capabilityRoot = $rootTargetPath
            minimumDescendantDepth = 0.4
            rootDeletionPurpose = 'rebuildable-build-output'
            deniedExactPaths = @()
        })
    }
    [IO.File]::WriteAllText(
        $invalidDepthTypePolicyPath,
        ($invalidDepthTypePolicy | ConvertTo-Json -Depth 10),
        [Text.UTF8Encoding]::new($false))
    $depthTypeError = Assert-Throws -Message '小数 minimumDescendantDepth 必须失败关闭' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $rootTargetPath `
            -CapabilityRoot $rootTargetPath `
            -FixturePolicyPath $invalidDepthTypePolicyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($depthTypeError -match 'minimumDescendantDepth.*JSON integer') `
        'minimumDescendantDepth 类型拒绝必须返回稳定原因'
    $planResult = & $entryPath `
        -Mode Plan `
        -TargetPath $targetPath `
        -CapabilityRoot $fixtureRoot `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot

    Assert-True ($planResult.planned -eq $true) 'Plan 必须返回 planned=true'
    Assert-True ([IO.File]::Exists([string]$planResult.planPath)) 'Plan 必须发布受管计划文件'
    Assert-True ([string]$planResult.planSha256 -match '^[0-9a-f]{64}$') 'Plan 必须返回精确 SHA-256 capability'
    Assert-True ([IO.Directory]::Exists($targetPath)) 'Plan 必须保持目标只读不变'

    $unconfirmedApply = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$planResult.planPath) `
        -ApprovedPlanSha256 ([string]$planResult.planSha256) `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($unconfirmedApply.refusalReason -ceq 'confirm-apply-required') 'Apply 缺少确认必须结构化拒绝'
    Assert-True ([IO.Directory]::Exists($targetPath)) '未确认 Apply 不得修改目标'

    $wrongHashError = Assert-Throws -Message '错误计划哈希必须失败关闭' -Action {
        & $entryPath `
            -Mode Apply `
            -PlanPath ([string]$planResult.planPath) `
            -ApprovedPlanSha256 ('0' * 64) `
            -ConfirmApply `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($wrongHashError -match 'hash|SHA-256|尚未实现') '错误哈希拒绝必须返回稳定原因'
    Assert-True ([IO.Directory]::Exists($targetPath)) '错误计划哈希不得修改目标'

    $applyResult = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$planResult.planPath) `
        -ApprovedPlanSha256 ([string]$planResult.planSha256) `
        -ConfirmApply `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($applyResult.quarantined -eq $true) 'Apply 必须返回 quarantined=true'
    Assert-True (-not [IO.Directory]::Exists($targetPath)) 'Apply 必须原子移除原目标命名'
    Assert-True ([IO.Directory]::Exists([string]$applyResult.quarantinePath)) 'Apply 必须保留可恢复隔离目录'
    $quarantinedPayload = Join-Path ([string]$applyResult.quarantinePath) 'payload.txt'
    Assert-True ([IO.File]::ReadAllText($quarantinedPayload) -ceq 'keep-until-apply') '隔离目录必须完整保留 payload'
    Assert-True (([IO.File]::GetAttributes($quarantinedPayload) -band [IO.FileAttributes]::ReadOnly) -ne 0) '隔离不得改写 ReadOnly 属性'

    $unconfirmedPurge = & $entryPath `
        -Mode Purge `
        -TransactionPath ([string]$applyResult.transactionPath) `
        -ApprovedTransactionSha256 ([string]$applyResult.transactionSha256) `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($unconfirmedPurge.refusalReason -ceq 'confirm-purge-required') 'Purge 缺少确认必须结构化拒绝'
    Assert-True ([IO.Directory]::Exists([string]$applyResult.quarantinePath)) '未确认 Purge 不得清理隔离目录'

    $wrongTransactionError = Assert-Throws -Message '错误 transaction 哈希必须失败关闭' -Action {
        & $entryPath `
            -Mode Purge `
            -TransactionPath ([string]$applyResult.transactionPath) `
            -ApprovedTransactionSha256 ('0' * 64) `
            -ConfirmPurge `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($wrongTransactionError -match 'hash|SHA-256|尚未实现') '错误 transaction 哈希拒绝必须返回稳定原因'
    Assert-True ([IO.Directory]::Exists([string]$applyResult.quarantinePath)) '错误 transaction 哈希不得清理隔离目录'

    $purgeResult = & $entryPath `
        -Mode Purge `
        -TransactionPath ([string]$applyResult.transactionPath) `
        -ApprovedTransactionSha256 ([string]$applyResult.transactionSha256) `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($purgeResult.purged -eq $true) 'Purge 必须返回 purged=true'
    Assert-True (-not [IO.Directory]::Exists([string]$applyResult.quarantinePath)) 'Purge 必须清理精确隔离目录'
    Assert-True ($purgeResult.recoverable -eq $false) 'Purge 后必须明确标记不可恢复'

    [void][IO.Directory]::CreateDirectory($largeSparseTargetPath)
    [CodexSafeDeleteSparseFixture]::CreateZeroFile($largeSparseFilePath, [int64]2147483648)
    $largeSparseItem = Get-Item -LiteralPath $largeSparseFilePath -Force
    Assert-True ($largeSparseItem.Length -eq [int64]2147483648) '大文件 fixture 逻辑长度必须精确为 2 GiB'
    Assert-True (
        ($largeSparseItem.Attributes -band [IO.FileAttributes]::SparseFile) -ne 0
    ) '大文件 fixture 必须保留 NTFS SparseFile 属性'

    $largeSparsePlan = & $entryPath `
        -Mode Plan `
        -TargetPath $largeSparseTargetPath `
        -CapabilityRoot $fixtureRoot `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($largeSparsePlan.planned -eq $true) 'Plan 必须支持 2 GiB sparse 普通文件'
    Assert-True ([IO.File]::Exists($largeSparseFilePath)) '大文件 Plan 必须保持目标文件存在'
    $largeSparsePlanDocument = Get-Content -Raw -LiteralPath ([string]$largeSparsePlan.planPath) |
        ConvertFrom-Json -Depth 128
    $largeSparseEntries = @($largeSparsePlanDocument.treeManifest.entries | Where-Object {
        $_.relativePath -ceq 'large-zero.bin' -and $_.kind -ceq 'file'
    })
    Assert-True ($largeSparseEntries.Count -eq 1) '大文件 Plan manifest 必须唯一记录 sparse 文件'
    Assert-True (
        [string]$largeSparseEntries[0].sha256 -ceq 'a7c744c13cc101ed66c29f672f92455547889cc586ce6d44fe76ae824958ea51'
    ) '2 GiB sparse 零文件必须匹配独立固定 SHA-256'
    $deleteShareWaitMilliseconds = [CodexSafeDeleteSparseFixture]::WaitForDeleteShare($largeSparseFilePath, 30000)
    Assert-True ($deleteShareWaitMilliseconds -lt 30000) '大文件 fixture 必须在有界等待内允许 DELETE share'

    try {
        $largeSparseApply = & $entryPath `
            -Mode Apply `
            -PlanPath ([string]$largeSparsePlan.planPath) `
            -ApprovedPlanSha256 ([string]$largeSparsePlan.planSha256) `
            -ConfirmApply `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    } catch {
        throw "大文件 Apply 失败：$(Get-ExceptionChainText -Exception $_.Exception)"
    }
    $largeSparseQuarantinePath = [string]$largeSparseApply.quarantinePath
    Assert-True ($largeSparseApply.quarantined -eq $true) 'Apply 必须隔离包含 2 GiB sparse 文件的目录'
    Assert-True (-not [IO.Directory]::Exists($largeSparseTargetPath)) '大文件 Apply 后原目标必须不存在'
    Assert-True ([IO.Directory]::Exists($largeSparseQuarantinePath)) '大文件 Apply 必须保留 quarantine'

    $largeSparsePurge = & $entryPath `
        -Mode Purge `
        -TransactionPath ([string]$largeSparseApply.transactionPath) `
        -ApprovedTransactionSha256 ([string]$largeSparseApply.transactionSha256) `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($largeSparsePurge.purged -eq $true) 'Purge 必须删除包含 2 GiB sparse 文件的 quarantine'
    Assert-True (-not [IO.Directory]::Exists($largeSparseQuarantinePath)) '大文件 Purge 后不得残留 quarantine'

    $partialPurge = New-InterruptedPurgeFixture `
        -Path (Join-Path $fixtureRoot 'partial-purge-candidate')
    $partialPurgeResult = & $entryPath `
        -Mode Purge `
        -TransactionPath ([string]$partialPurge.transactionPath) `
        -ApprovedTransactionSha256 ([string]$partialPurge.transactionSha256) `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($partialPurgeResult.purged -eq $true) '显式 Purge 必须恢复 purging transaction 的部分删除状态'
    Assert-True (-not [IO.Directory]::Exists([string]$partialPurge.quarantinePath)) '部分删除恢复后不得残留 quarantine'

    $partialDrift = New-InterruptedPurgeFixture `
        -Path (Join-Path $fixtureRoot 'partial-purge-content-drift')
    [IO.File]::WriteAllText(
        [string]$partialDrift.remainingPath,
        'content-drift',
        [Text.UTF8Encoding]::new($false))
    $partialDriftError = Assert-Throws -Message 'purging transaction 内容漂移必须失败关闭' -Action {
        & $entryPath `
            -Mode Purge `
            -TransactionPath ([string]$partialDrift.transactionPath) `
            -ApprovedTransactionSha256 ([string]$partialDrift.transactionSha256) `
            -ConfirmPurge `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($partialDriftError -match 'IdentityMismatch|漂移') 'purging transaction 内容漂移必须返回稳定原因'
    Assert-True ([IO.Directory]::Exists([string]$partialDrift.quarantinePath)) '内容漂移拒绝必须保留 quarantine 现场'
    Assert-True ([IO.File]::ReadAllText([string]$partialDrift.remainingPath) -ceq 'content-drift') '内容漂移拒绝不得修改现场文件'

    $partialUnexpected = New-InterruptedPurgeFixture `
        -Path (Join-Path $fixtureRoot 'partial-purge-unplanned-node')
    $unexpectedPath = Join-Path ([string]$partialUnexpected.quarantinePath) 'unplanned.txt'
    [IO.File]::WriteAllText($unexpectedPath, 'unplanned', [Text.UTF8Encoding]::new($false))
    $partialUnexpectedError = Assert-Throws -Message 'purging transaction 未计划节点必须失败关闭' -Action {
        & $entryPath `
            -Mode Purge `
            -TransactionPath ([string]$partialUnexpected.transactionPath) `
            -ApprovedTransactionSha256 ([string]$partialUnexpected.transactionSha256) `
            -ConfirmPurge `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($partialUnexpectedError -match 'fileIdentitiesV2 缺少|漂移') 'purging transaction 未计划节点必须返回稳定原因'
    Assert-True ([IO.File]::Exists($unexpectedPath)) '未计划节点拒绝必须原样保留现场'

    $partialReplacement = New-InterruptedPurgeFixture `
        -Path (Join-Path $fixtureRoot 'partial-purge-file-replacement')
    $replacementPath = Join-Path ([string]$partialReplacement.quarantinePath) 'replacement.tmp'
    [IO.File]::WriteAllText($replacementPath, 'still-present', [Text.UTF8Encoding]::new($false))
    [IO.File]::Move($replacementPath, [string]$partialReplacement.remainingPath, $true)
    $partialReplacementError = Assert-Throws -Message 'purging transaction 同内容文件替换必须失败关闭' -Action {
        & $entryPath `
            -Mode Purge `
            -TransactionPath ([string]$partialReplacement.transactionPath) `
            -ApprovedTransactionSha256 ([string]$partialReplacement.transactionSha256) `
            -ConfirmPurge `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($partialReplacementError -match 'identity|漂移') 'purging transaction 文件 identity 漂移必须返回稳定原因'
    Assert-True ([IO.File]::Exists([string]$partialReplacement.remainingPath)) '文件 identity 漂移拒绝必须保留替换文件'

    $partialRootReplacement = New-InterruptedPurgeFixture `
        -Path (Join-Path $fixtureRoot 'partial-purge-root-replacement')
    $parkedQuarantine = '{0}.parked' -f ([string]$partialRootReplacement.quarantinePath)
    [IO.Directory]::Move([string]$partialRootReplacement.quarantinePath, $parkedQuarantine)
    [void][IO.Directory]::CreateDirectory([string]$partialRootReplacement.quarantinePath)
    [IO.File]::WriteAllText(
        (Join-Path ([string]$partialRootReplacement.quarantinePath) 'still-present.txt'),
        'still-present',
        [Text.UTF8Encoding]::new($false))
    $partialRootReplacementError = Assert-Throws -Message 'purging transaction quarantine root 替换必须失败关闭' -Action {
        & $entryPath `
            -Mode Purge `
            -TransactionPath ([string]$partialRootReplacement.transactionPath) `
            -ApprovedTransactionSha256 ([string]$partialRootReplacement.transactionSha256) `
            -ConfirmPurge `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($partialRootReplacementError -match 'identity|漂移') 'purging transaction root identity 漂移必须返回稳定原因'
    Assert-True ([IO.Directory]::Exists([string]$partialRootReplacement.quarantinePath)) 'root identity 漂移拒绝必须保留替换目录'
    Assert-True ([IO.Directory]::Exists($parkedQuarantine)) 'root identity 漂移拒绝不得触及原隔离目录'

    $partialTargetReappeared = New-InterruptedPurgeFixture `
        -Path (Join-Path $fixtureRoot 'partial-purge-target-reappeared')
    [void][IO.Directory]::CreateDirectory([string]$partialTargetReappeared.targetPath)
    [IO.File]::WriteAllText(
        (Join-Path ([string]$partialTargetReappeared.targetPath) 'new-owner.txt'),
        'new-owner',
        [Text.UTF8Encoding]::new($false))
    $partialTargetReappearedError = Assert-Throws -Message 'purging transaction 原目标重新出现必须失败关闭' -Action {
        & $entryPath `
            -Mode Purge `
            -TransactionPath ([string]$partialTargetReappeared.transactionPath) `
            -ApprovedTransactionSha256 ([string]$partialTargetReappeared.transactionSha256) `
            -ConfirmPurge `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($partialTargetReappearedError -match '重新出现') 'purging transaction 原目标重新出现必须返回稳定原因'
    Assert-True ([IO.Directory]::Exists([string]$partialTargetReappeared.targetPath)) '原目标重新出现拒绝不得触及新目录'
    Assert-True ([IO.Directory]::Exists([string]$partialTargetReappeared.quarantinePath)) '原目标重新出现拒绝必须保留 quarantine'
}

if ($runAllSlices -or $Slice -ceq 'Extended') {
    $rootParentEscapeError = Assert-Throws -Message 'minimumDescendantDepth=0 不得授权父目录' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $rootTargetParent `
            -CapabilityRoot $rootTargetPath `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($rootParentEscapeError -match 'capability root 内') '精确 root 策略必须拒绝父目录逃逸'

    $rollbackPlan = & $entryPath `
        -Mode Plan `
        -TargetPath $rollbackRootTarget `
        -CapabilityRoot $rollbackRootTarget `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $rollbackPlanDocument = Get-Content -Raw -LiteralPath ([string]$rollbackPlan.planPath) | ConvertFrom-Json -Depth 128
    $rollbackQuarantinePath = Join-Path `
        $rollbackRootParent `
        ('.codex-safe-delete-{0}.quarantine' -f ([string]$rollbackPlanDocument.generationId))
    $rollbackError = Assert-Throws -Message 'root-target rename 后故障必须回滚' -Action {
        & $entryPath `
            -Mode Apply `
            -PlanPath ([string]$rollbackPlan.planPath) `
            -ApprovedPlanSha256 ([string]$rollbackPlan.planSha256) `
            -ConfirmApply `
            -FixtureFailAfterRename `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($rollbackError -match 'fixture failure after rename') 'root-target 故障注入必须返回原始失败'
    Assert-True ([IO.Directory]::Exists($rollbackRootTarget)) 'root-target rollback 必须恢复原目录'
    Assert-True (-not [IO.Directory]::Exists($rollbackQuarantinePath)) 'root-target rollback 不得残留 quarantine'
    Assert-True (
        [IO.File]::ReadAllText((Join-Path $rollbackRootTarget 'rollback-payload.txt')) -ceq 'rollback-target'
    ) 'root-target rollback 必须完整恢复 payload'
    Assert-True ([IO.File]::ReadAllText($rollbackSiblingPath) -ceq 'must-survive') 'root-target rollback 不得触及同级文件'
    $rollbackTransactionPath = Join-Path (Split-Path -Parent ([string]$rollbackPlan.planPath)) 'transaction.json'
    $rollbackTransaction = Get-Content -Raw -LiteralPath $rollbackTransactionPath | ConvertFrom-Json -Depth 32
    Assert-True ($rollbackTransaction.status -ceq 'rolled-back') 'root-target rollback 必须发布 rolled-back transaction'

    $rootPlan = & $entryPath `
        -Mode Plan `
        -TargetPath $rootTargetPath `
        -CapabilityRoot $rootTargetPath `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($rootPlan.planned -eq $true) 'minimumDescendantDepth=0 必须允许精确 capability root 计划'
    $rootApply = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$rootPlan.planPath) `
        -ApprovedPlanSha256 ([string]$rootPlan.planSha256) `
        -ConfirmApply `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($rootApply.quarantined -eq $true) '精确 capability root 必须可隔离'
    Assert-True (-not [IO.Directory]::Exists($rootTargetPath)) '精确 capability root 隔离后原路径必须不存在'
    Assert-True ([IO.Directory]::Exists([string]$rootApply.quarantinePath)) '精确 capability root 必须保留同父隔离目录'
    $rootPurge = & $entryPath `
        -Mode Purge `
        -TransactionPath ([string]$rootApply.transactionPath) `
        -ApprovedTransactionSha256 ([string]$rootApply.transactionSha256) `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($rootPurge.purged -eq $true) '精确 capability root 必须可完成 purge'
    Assert-True (-not [IO.Directory]::Exists([string]$rootApply.quarantinePath)) '精确 capability root purge 后不得残留隔离目录'

    $invalidRetiredProjectRootPolicy = [pscustomobject][ordered]@{
        artifactType = 'env-governance.codex-safe-tree-delete-policy'
        schemaVersion = 3
        entries = @([pscustomobject][ordered]@{
            id = 'invalid-retired-project-root'
            capabilityRoot = $retiredProjectChild
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'retired-project-root'
            deniedExactPaths = @()
        })
    }
    [IO.File]::WriteAllText(
        $invalidRetiredProjectRootPolicyPath,
        ($invalidRetiredProjectRootPolicy | ConvertTo-Json -Depth 10),
        [Text.UTF8Encoding]::new($false))
    $invalidRetiredProjectRootError = Assert-Throws -Message '项目子目录不得声明为退役项目根' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $retiredProjectChild `
            -CapabilityRoot $retiredProjectChild `
            -FixturePolicyPath $invalidRetiredProjectRootPolicyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($invalidRetiredProjectRootError -match '必须精确指向项目根') `
        '退役项目根路径形状拒绝必须返回稳定原因'
    $retiredProjectDescendantError = Assert-Throws -Message '退役项目根 capability 不得授权后代作为独立目标' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $retiredProjectChild `
            -CapabilityRoot $retiredProjectRoot `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($retiredProjectDescendantError -match '精确.*root') `
        '退役项目根后代拒绝必须返回稳定原因'
    $unlistedRetiredProjectError = Assert-Throws -Message '未登记项目根必须拒绝' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $unlistedRetiredProjectRoot `
            -CapabilityRoot $unlistedRetiredProjectRoot `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($unlistedRetiredProjectError -match 'allowlist') `
        '未登记项目根拒绝必须返回稳定原因'
    $unicodeProjectError = Assert-Throws -Message 'Unicode 规范化不同的项目根必须视为不同路径' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $unicodeNfdProjectRoot `
            -CapabilityRoot $unicodeNfdProjectRoot `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($unicodeProjectError -match 'allowlist') `
        'Unicode 规范化不同的未登记项目根必须返回 allowlist 拒绝'
    Assert-True `
        ([IO.File]::ReadAllText($unicodeNfdProjectFile) -ceq 'unicode-must-survive') `
        'Unicode 规范化路径拒绝不得修改未登记项目内容'
    $retiredProjectPlan = & $entryPath `
        -Mode Plan `
        -TargetPath $retiredProjectRoot `
        -CapabilityRoot $retiredProjectRoot `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($retiredProjectPlan.planned -eq $true) '精确登记的退役项目根必须可生成计划'
    Assert-True ($retiredProjectPlan.fileCount -eq 1) '退役项目根计划必须包含普通项目文件'
    Assert-True ([IO.File]::ReadAllText($retiredProjectFile) -ceq 'retired-project-payload') '退役项目根 Plan 不得修改内容'
    $retiredProjectApply = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$retiredProjectPlan.planPath) `
        -ApprovedPlanSha256 ([string]$retiredProjectPlan.planSha256) `
        -ConfirmApply `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $retiredProjectQuarantinePath = [string]$retiredProjectApply.quarantinePath
    Assert-True ($retiredProjectApply.quarantined -eq $true) '精确登记的退役项目根必须可隔离'
    Assert-True (-not [IO.Directory]::Exists($retiredProjectRoot)) '退役项目根隔离后原路径必须不存在'
    Assert-True ([IO.Directory]::Exists($retiredProjectQuarantinePath)) '退役项目根必须保留同父隔离目录'
    $retiredProjectPurge = & $entryPath `
        -Mode Purge `
        -TransactionPath ([string]$retiredProjectApply.transactionPath) `
        -ApprovedTransactionSha256 ([string]$retiredProjectApply.transactionSha256) `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($retiredProjectPurge.purged -eq $true) '精确登记的退役项目根必须可完成 purge'
    Assert-True (-not [IO.Directory]::Exists($retiredProjectQuarantinePath)) '退役项目根 purge 后不得残留隔离目录'

    Set-Content -LiteralPath $emptyProjectStateChild -Stream 'retired-state' -Value 'hidden-state' -NoNewline
    $emptyProjectStateNamedStreams = @(Get-Item -LiteralPath $emptyProjectStateChild -Stream * -ErrorAction Stop | Where-Object {
        $_.Stream -cne ':$DATA'
    })
    Assert-True ($emptyProjectStateNamedStreams.Count -eq 1) 'ADS fixture 必须真实创建一个目录 named stream'
    $emptyProjectStateStreamError = Assert-Throws -Message '带 ADS 的项目状态根必须拒绝 Plan' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $emptyProjectStateTarget `
            -CapabilityRoot $emptyProjectStateTarget `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($emptyProjectStateStreamError -match 'alternate data stream') `
        '项目状态 ADS 拒绝必须返回稳定原因'
    Assert-True `
        ((Get-Content -LiteralPath $emptyProjectStateChild -Stream 'retired-state' -Raw) -ceq 'hidden-state') `
        '项目状态 ADS 拒绝必须原样保留 named stream'
    Remove-Item -LiteralPath $emptyProjectStateChild -Stream 'retired-state' -Force

    $emptyProjectStatePlan = & $entryPath `
        -Mode Plan `
        -TargetPath $emptyProjectStateTarget `
        -CapabilityRoot $emptyProjectStateTarget `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($emptyProjectStatePlan.planned -eq $true) '空项目状态根必须可生成受管计划'
    Assert-True ($emptyProjectStatePlan.fileCount -eq 0) '空项目状态计划不得包含文件'
    Assert-True ([IO.Directory]::Exists($emptyProjectStateChild)) '空项目状态 Plan 必须保持子目录不变'
    $emptyProjectStateDescendantError = Assert-Throws -Message '空项目状态 capability 不得授权后代作为独立目标' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $emptyProjectStateChild `
            -CapabilityRoot $emptyProjectStateTarget `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($emptyProjectStateDescendantError -match '精确.*root') `
        '空项目状态后代拒绝必须返回稳定原因'
    Set-Content -LiteralPath $emptyProjectStateChild -Stream 'retired-state' -Value 'apply-drift' -NoNewline
    $emptyProjectStateApplyStreamError = Assert-Throws -Message 'Plan 后新增 ADS 必须拒绝 Apply' -Action {
        & $entryPath `
            -Mode Apply `
            -PlanPath ([string]$emptyProjectStatePlan.planPath) `
            -ApprovedPlanSha256 ([string]$emptyProjectStatePlan.planSha256) `
            -ConfirmApply `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($emptyProjectStateApplyStreamError -match 'alternate data stream') `
        'Apply ADS 漂移拒绝必须返回稳定原因'
    Assert-True ([IO.Directory]::Exists($emptyProjectStateTarget)) 'Apply ADS 漂移拒绝不得隔离原目标'
    Assert-True `
        ((Get-Content -LiteralPath $emptyProjectStateChild -Stream 'retired-state' -Raw) -ceq 'apply-drift') `
        'Apply ADS 漂移拒绝必须原样保留 named stream'
    Remove-Item -LiteralPath $emptyProjectStateChild -Stream 'retired-state' -Force
    $emptyProjectStateApply = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$emptyProjectStatePlan.planPath) `
        -ApprovedPlanSha256 ([string]$emptyProjectStatePlan.planSha256) `
        -ConfirmApply `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($emptyProjectStateApply.quarantined -eq $true) '空项目状态根必须可隔离'
    Assert-True (-not [IO.Directory]::Exists($emptyProjectStateTarget)) '空项目状态 Apply 后原路径必须不存在'
    $emptyProjectStateQuarantineChild = Join-Path ([string]$emptyProjectStateApply.quarantinePath) 'skill-state'
    Set-Content -LiteralPath $emptyProjectStateQuarantineChild -Stream 'retired-state' -Value 'purge-drift' -NoNewline
    $emptyProjectStatePurgeStreamError = Assert-Throws -Message 'Apply 后新增 ADS 必须拒绝 Purge' -Action {
        & $entryPath `
            -Mode Purge `
            -TransactionPath ([string]$emptyProjectStateApply.transactionPath) `
            -ApprovedTransactionSha256 ([string]$emptyProjectStateApply.transactionSha256) `
            -ConfirmPurge `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($emptyProjectStatePurgeStreamError -match 'alternate data stream') `
        'Purge ADS 漂移拒绝必须返回稳定原因'
    Assert-True ([IO.Directory]::Exists([string]$emptyProjectStateApply.quarantinePath)) 'Purge ADS 漂移拒绝必须保留 quarantine'
    Assert-True `
        ((Get-Content -LiteralPath $emptyProjectStateQuarantineChild -Stream 'retired-state' -Raw) -ceq 'purge-drift') `
        'Purge ADS 漂移拒绝必须原样保留 named stream'
    Remove-Item -LiteralPath $emptyProjectStateQuarantineChild -Stream 'retired-state' -Force

    $emptyProjectStateFinalGuardError = Assert-Throws -Message 'Purge 预检后新增 ADS 必须在最终目录 guard 内失败关闭' -Action {
        & $entryPath `
            -Mode Purge `
            -TransactionPath ([string]$emptyProjectStateApply.transactionPath) `
            -ApprovedTransactionSha256 ([string]$emptyProjectStateApply.transactionSha256) `
            -ConfirmPurge `
            -FixtureBeforeDirectoryTreeDelete {
                param([string]$QuarantinePath)
                $childPath = Join-Path $QuarantinePath 'skill-state'
                Set-Content -LiteralPath $childPath -Stream 'retired-state' -Value 'final-guard-drift' -NoNewline
            } `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($emptyProjectStateFinalGuardError -match 'alternate data stream') `
        "最终目录 guard ADS 拒绝必须返回稳定原因：$emptyProjectStateFinalGuardError"
    Assert-True `
        ([IO.Directory]::Exists([string]$emptyProjectStateApply.quarantinePath)) `
        '最终目录 guard ADS 拒绝必须保留 quarantine'
    Assert-True `
        ((Get-Content -LiteralPath $emptyProjectStateQuarantineChild -Stream 'retired-state' -Raw) -ceq 'final-guard-drift') `
        '最终目录 guard ADS 拒绝必须原样保留 named stream'
    Remove-Item -LiteralPath $emptyProjectStateQuarantineChild -Stream 'retired-state' -Force
    $emptyProjectStatePurgingTransaction = Get-CodexHookCapabilityFileSnapshot `
        -Path ([string]$emptyProjectStateApply.transactionPath) `
        -CapabilityRoot (Split-Path -Parent ([string]$emptyProjectStateApply.transactionPath)) `
        -AllowedExactPaths @([string]$emptyProjectStateApply.transactionPath) `
        -Name 'safe-delete final guard retry transaction'
    $emptyProjectStatePurge = & $entryPath `
        -Mode Purge `
        -TransactionPath ([string]$emptyProjectStateApply.transactionPath) `
        -ApprovedTransactionSha256 ([string]$emptyProjectStatePurgingTransaction.sha256) `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($emptyProjectStatePurge.purged -eq $true) '空项目状态根必须可完成 purge'
    Assert-True (-not [IO.Directory]::Exists([string]$emptyProjectStateApply.quarantinePath)) '空项目状态 purge 后不得残留隔离目录'

    [void][IO.Directory]::CreateDirectory($emptyProjectStateChild)
    [IO.File]::WriteAllText($emptyProjectStateFile, 'must-survive', [Text.UTF8Encoding]::new($false))
    $nonEmptyProjectStateError = Assert-Throws -Message '含文件的项目状态根必须拒绝 Plan' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $emptyProjectStateTarget `
            -CapabilityRoot $emptyProjectStateTarget `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($nonEmptyProjectStateError -match '不得包含文件') `
        '含文件项目状态拒绝必须返回稳定原因'
    Assert-True ([IO.File]::ReadAllText($emptyProjectStateFile) -ceq 'must-survive') '含文件项目状态拒绝必须原样保留文件'

    $invalidProjectStateBuildOutputPolicy = [pscustomobject][ordered]@{
        artifactType = 'env-governance.codex-safe-tree-delete-policy'
        schemaVersion = 3
        entries = @([pscustomobject][ordered]@{
            id = 'invalid-project-state-build-output'
            capabilityRoot = $emptyProjectStateTarget
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'rebuildable-build-output'
            deniedExactPaths = @()
        })
    }
    [IO.File]::WriteAllText(
        $invalidProjectStateBuildOutputPolicyPath,
        ($invalidProjectStateBuildOutputPolicy | ConvertTo-Json -Depth 10),
        [Text.UTF8Encoding]::new($false))
    $projectStateBuildOutputError = Assert-Throws -Message '项目 .codex 不得冒充可重建构建产物' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $emptyProjectStateTarget `
            -CapabilityRoot $emptyProjectStateTarget `
            -FixturePolicyPath $invalidProjectStateBuildOutputPolicyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($projectStateBuildOutputError -match '不得声明为可重建构建产物') `
        '项目 .codex 用途混淆必须返回稳定原因'
    Assert-True ([IO.File]::ReadAllText($emptyProjectStateFile) -ceq 'must-survive') '用途混淆拒绝不得修改项目状态文件'

    $invalidEmptyProjectStateRootPolicy = [pscustomobject][ordered]@{
        artifactType = 'env-governance.codex-safe-tree-delete-policy'
        schemaVersion = 3
        entries = @([pscustomobject][ordered]@{
            id = 'invalid-empty-project-state-root'
            capabilityRoot = 'D:\agents\projects\统一环境\.codex-remote-attachments'
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'empty-project-state'
            deniedExactPaths = @()
        })
    }
    [IO.File]::WriteAllText(
        $invalidEmptyProjectStateRootPolicyPath,
        ($invalidEmptyProjectStateRootPolicy | ConvertTo-Json -Depth 10),
        [Text.UTF8Encoding]::new($false))
    $invalidEmptyProjectStateRootError = Assert-Throws -Message '非 .codex 根不得声明 empty-project-state' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath 'D:\agents\projects\统一环境\.codex-remote-attachments' `
            -CapabilityRoot 'D:\agents\projects\统一环境\.codex-remote-attachments' `
            -FixturePolicyPath $invalidEmptyProjectStateRootPolicyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($invalidEmptyProjectStateRootError -match '必须精确指向项目 .codex 根') `
        '非 .codex empty-project-state 拒绝必须返回稳定原因'

    $rootDeleteError = Assert-Throws -Message 'capability root 自身必须拒绝' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $fixtureRoot `
            -CapabilityRoot $fixtureRoot `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($rootDeleteError -match '最小后代深度') 'minimumDescendantDepth=1 必须继续拒绝 root 删除'

    $invalidProjectRootPolicy = [pscustomobject][ordered]@{
        artifactType = 'env-governance.codex-safe-tree-delete-policy'
        schemaVersion = 3
        entries = @([pscustomobject][ordered]@{
            id = 'invalid-project-root'
            capabilityRoot = 'D:\Codex\projects\unsafe-workspace'
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'rebuildable-build-output'
            deniedExactPaths = @()
        })
    }
    [IO.File]::WriteAllText(
        $invalidProjectRootPolicyPath,
        ($invalidProjectRootPolicy | ConvertTo-Json -Depth 10),
        [Text.UTF8Encoding]::new($false))
    $projectRootPolicyError = Assert-Throws -Message 'minimumDescendantDepth=0 不得授权项目根' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath 'D:\Codex\projects\unsafe-workspace' `
            -CapabilityRoot 'D:\Codex\projects\unsafe-workspace' `
            -FixturePolicyPath $invalidProjectRootPolicyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($projectRootPolicyError -match '必须位于项目根之下') `
        "项目根授权拒绝必须返回稳定原因，实际为：$projectRootPolicyError"

    $invalidStateRootPolicy = [pscustomobject][ordered]@{
        artifactType = 'env-governance.codex-safe-tree-delete-policy'
        schemaVersion = 3
        entries = @([pscustomobject][ordered]@{
            id = 'invalid-state-root'
            capabilityRoot = 'D:\Codex\.codex\skills'
            minimumDescendantDepth = 0
            rootDeletionPurpose = 'rebuildable-build-output'
            deniedExactPaths = @()
        })
    }
    [IO.File]::WriteAllText(
        $invalidStateRootPolicyPath,
        ($invalidStateRootPolicy | ConvertTo-Json -Depth 10),
        [Text.UTF8Encoding]::new($false))
    $stateRootPolicyError = Assert-Throws -Message 'depth=0 不得授权 Codex 状态根' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath 'D:\Codex\.codex\skills' `
            -CapabilityRoot 'D:\Codex\.codex\skills' `
            -FixturePolicyPath $invalidStateRootPolicyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($stateRootPolicyError -match '必须位于项目根之下') '状态根授权必须失败关闭'

    $denylistError = Assert-Throws -Message 'denylist 子树必须拒绝' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $evidenceRoot `
            -CapabilityRoot $fixtureRoot `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($denylistError -match 'denylist') 'denylist 拒绝必须返回稳定原因'

    $driftTarget = Join-Path $fixtureRoot 'drift-candidate'
    [void][IO.Directory]::CreateDirectory($driftTarget)
    $driftOriginal = Join-Path $driftTarget 'a-original.txt'
    [IO.File]::WriteAllText($driftOriginal, 'original', [Text.UTF8Encoding]::new($false))
    $driftPlan = & $entryPath `
        -Mode Plan `
        -TargetPath $driftTarget `
        -CapabilityRoot $fixtureRoot `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $driftAdded = Join-Path $driftTarget 'z-added-after-plan.txt'
    [IO.File]::WriteAllText($driftAdded, 'drift', [Text.UTF8Encoding]::new($false))
    $driftError = Assert-Throws -Message '计划后树漂移必须拒绝' -Action {
        & $entryPath `
            -Mode Apply `
            -PlanPath ([string]$driftPlan.planPath) `
            -ApprovedPlanSha256 ([string]$driftPlan.planSha256) `
            -ConfirmApply `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True ($driftError -match 'fileIdentitiesV2 缺少|漂移') '树漂移拒绝必须返回稳定原因'
    Assert-True ([IO.File]::Exists($driftOriginal) -and [IO.File]::Exists($driftAdded)) '树漂移拒绝必须发生在任何删除前'

    $batchParent = Join-Path $fixtureRoot 'batch-parent'
    $batchA = Join-Path $batchParent 'old-a'
    $batchB = Join-Path $batchParent 'old-b'
    $batchC = Join-Path $batchParent 'old-c'
    $batchD = Join-Path $batchParent 'old-d-partial-purge'
    foreach ($path in @($batchA, $batchB, $batchC)) {
        [void][IO.Directory]::CreateDirectory($path)
        [IO.File]::WriteAllText((Join-Path $path 'payload.txt'), $path, [Text.UTF8Encoding]::new($false))
    }
    $unicodeRecoveryStem = 'unicode-recovery-'
    $unicodeRecoveryNfcTarget = Join-Path $batchParent ($unicodeRecoveryStem + [string][char]0x00E9)
    $unicodeRecoveryNfdTarget = Join-Path $batchParent ($unicodeRecoveryStem + 'e' + [string][char]0x0301)
    [void][IO.Directory]::CreateDirectory($unicodeRecoveryNfcTarget)
    [IO.File]::WriteAllText(
        (Join-Path $unicodeRecoveryNfcTarget 'payload.txt'),
        'unicode-recovery-payload',
        [Text.UTF8Encoding]::new($false))
    $unicodeRecoveryPlan = & $entryPath `
        -Mode Plan `
        -TargetPath $unicodeRecoveryNfcTarget `
        -CapabilityRoot $fixtureRoot `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $unicodeRecoveryApply = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$unicodeRecoveryPlan.planPath) `
        -ApprovedPlanSha256 ([string]$unicodeRecoveryPlan.planSha256) `
        -ConfirmApply `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $unicodeRecoveryResult = & $entryPath `
        -Mode BatchPurge `
        -TargetPaths @($unicodeRecoveryNfdTarget) `
        -CapabilityRoot $fixtureRoot `
        -ConfirmApply `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($unicodeRecoveryResult.completed -eq $true) 'Unicode 恢复隔离测试必须完成'
    Assert-True ($unicodeRecoveryResult.purgedCount -eq 0) 'Unicode 规范化不同的目标不得 purge 既有 transaction'
    Assert-True ($unicodeRecoveryResult.recoveredCount -eq 0) 'Unicode 规范化不同的目标不得恢复既有 transaction'
    Assert-True ($unicodeRecoveryResult.alreadyAbsentCount -eq 1) '缺失的 Unicode 近似目标必须报告 already-absent'
    Assert-True ([IO.Directory]::Exists([string]$unicodeRecoveryApply.quarantinePath)) 'Unicode 近似目标不得触及既有 quarantine'
    $unicodeRecoveryPurge = & $entryPath `
        -Mode Purge `
        -TransactionPath ([string]$unicodeRecoveryApply.transactionPath) `
        -ApprovedTransactionSha256 ([string]$unicodeRecoveryApply.transactionSha256) `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($unicodeRecoveryPurge.purged -eq $true) 'Unicode 恢复隔离夹具必须可受管清理'
    $batchPrePlan = & $entryPath `
        -Mode Plan `
        -TargetPath $batchA `
        -CapabilityRoot $fixtureRoot `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $batchPreApply = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$batchPrePlan.planPath) `
        -ApprovedPlanSha256 ([string]$batchPrePlan.planSha256) `
        -ConfirmApply `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($batchPreApply.quarantined -eq $true) 'batch fixture 必须能制造已 quarantine 未 purge 的中间态'
    Assert-True ([IO.Directory]::Exists([string]$batchPreApply.quarantinePath)) 'batch fixture 必须保留待恢复 quarantine'
    $batchPartial = New-InterruptedPurgeFixture -Path $batchD
    Assert-True ([IO.Directory]::Exists([string]$batchPartial.quarantinePath)) 'batch fixture 必须制造 purging 部分删除中间态'

    $unconfirmedBatch = & $entryPath `
        -Mode BatchPurge `
        -TargetPaths @($batchA, $batchB, $batchC, $batchD) `
        -CapabilityRoot $fixtureRoot `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($unconfirmedBatch.refusalReason -ceq 'confirm-apply-and-purge-required') 'BatchPurge 缺少确认必须结构化拒绝'
    Assert-True ([IO.Directory]::Exists($batchB) -and [IO.Directory]::Exists($batchC)) '未确认 BatchPurge 不得删除新目标'
    Assert-True ([IO.Directory]::Exists([string]$batchPreApply.quarantinePath)) '未确认 BatchPurge 不得清理既有 quarantine'

    $batchACaseVariant = $batchA.ToLowerInvariant()
    Assert-True ($batchACaseVariant -cne $batchA) 'batch mixed-case fixture 必须真实改变路径大小写'
    $batchResult = & $entryPath `
        -Mode BatchPurge `
        -TargetPaths @($batchACaseVariant, $batchB, $batchC, $batchD) `
        -CapabilityRoot $fixtureRoot `
        -ConfirmApply `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($batchResult.completed -eq $true) 'BatchPurge 必须完成批量清理'
    Assert-True ($batchResult.targetCount -eq 4) 'BatchPurge 必须报告全部目标数'
    Assert-True ($batchResult.purgedCount -eq 4) 'BatchPurge 必须 purge 新目标和恢复目标'
    Assert-True ($batchResult.recoveredCount -eq 2) 'BatchPurge 必须恢复 quarantined 与 purging transaction'
    Assert-True (-not [IO.Directory]::Exists($batchA)) 'BatchPurge 后原 batchA 不得存在'
    Assert-True (-not [IO.Directory]::Exists($batchB)) 'BatchPurge 后原 batchB 不得存在'
    Assert-True (-not [IO.Directory]::Exists($batchC)) 'BatchPurge 后原 batchC 不得存在'
    Assert-True (-not [IO.Directory]::Exists($batchD)) 'BatchPurge 后原 batchD 不得存在'
    Assert-True (-not [IO.Directory]::Exists([string]$batchPreApply.quarantinePath)) 'BatchPurge 必须清理既有 quarantine'
    Assert-True (-not [IO.Directory]::Exists([string]$batchPartial.quarantinePath)) 'BatchPurge 必须清理 purging 部分删除 quarantine'

    # already-absent 防御性复核回归（2026-08 BatchPurge 首目标 Exists 瞬态假阴性误判修复）。
    # 诚实约束：瞬态假阴性无法稳定复现，红→绿不可行；此处固定两层语义：
    # 1) 真缺席目标经复核后仍必须精确返回 already-absent（响应字段不变）；
    # 2) 存在目标照常 planned-applied-purged（复核不得把存在误判为缺席或反向）。
    # 复核函数本身的存在/缺席/父枚举/非目录叶子路径由下方直接单测覆盖；
    # 模拟瞬态需要生产注入钩子，按 anti-overdefense 不加（no correct seam）。
    $batchMixedAbsentTarget = Join-Path $batchParent 'never-created-absent-target'
    $batchMixedPresentA = Join-Path $batchParent 'recheck-present-a'
    $batchMixedPresentB = Join-Path $batchParent 'recheck-present-b'
    foreach ($batchMixedPresentPath in @($batchMixedPresentA, $batchMixedPresentB)) {
        [void][IO.Directory]::CreateDirectory($batchMixedPresentPath)
        [IO.File]::WriteAllText(
            (Join-Path $batchMixedPresentPath 'payload.txt'),
            $batchMixedPresentPath,
            [Text.UTF8Encoding]::new($false))
    }
    Assert-True (-not [IO.Directory]::Exists($batchMixedAbsentTarget)) 'already-absent 回归夹具必须真缺席'
    $batchMixedResult = & $entryPath `
        -Mode BatchPurge `
        -TargetPaths @($batchMixedAbsentTarget, $batchMixedPresentA, $batchMixedPresentB) `
        -CapabilityRoot $fixtureRoot `
        -ConfirmApply `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($batchMixedResult.completed -eq $true) '含真缺席目标的批量必须完成'
    Assert-True ($batchMixedResult.targetCount -eq 3) '含缺席目标的批量必须报告全部目标数'
    Assert-True ($batchMixedResult.alreadyAbsentCount -eq 1) '真缺席目标复核后仍必须报 already-absent'
    Assert-True ($batchMixedResult.purgedCount -eq 2) '存在目标不得被复核误判为缺席'
    $batchMixedAbsentEntries = @($batchMixedResult.results |
        Where-Object targetPath -ceq $batchMixedAbsentTarget)
    Assert-True ($batchMixedAbsentEntries.Count -ge 1) '批量结果必须包含缺席目标条目'
    $batchMixedAbsentEntry = $batchMixedAbsentEntries[0]
    Assert-True ([string]$batchMixedAbsentEntry.action -ceq 'already-absent') '缺席条目 action 字段必须保持 already-absent'
    Assert-True ($batchMixedAbsentEntry.purged -eq $false) '缺席条目 purged 必须保持 false'
    Assert-True ($null -eq $batchMixedAbsentEntry.transactionPath) '缺席条目 transactionPath 必须保持 null'
    foreach ($batchMixedPresentEntry in @($batchMixedResult.results |
        Where-Object { $_.targetPath -ceq $batchMixedPresentA -or $_.targetPath -ceq $batchMixedPresentB })) {
        Assert-True ([string]$batchMixedPresentEntry.action -ceq 'planned-applied-purged') '存在条目必须照常 planned-applied-purged'
        Assert-True ($batchMixedPresentEntry.purged -eq $true) '存在条目必须 purged=true'
        Assert-True (-not [string]::IsNullOrEmpty([string]$batchMixedPresentEntry.transactionPath)) '存在条目必须携带 transaction'
    }
    Assert-True (-not [IO.Directory]::Exists($batchMixedPresentA)) '复核批量后存在目标 A 不得残留'
    Assert-True (-not [IO.Directory]::Exists($batchMixedPresentB)) '复核批量后存在目标 B 不得残留'

    # 省略 CapabilityRoot：与 Check 一样为每个目标自动解析唯一条目（目标可已 quarantine 或缺席），全部目标须
    # 同属一条；解析不出或分属多条时，在写任何 evidence 之前抛出固定原文。
    $autoRootPresent = Join-Path $batchParent 'auto-root-present'
    $autoRootQuarantined = Join-Path $batchParent 'auto-root-quarantined'
    $autoRootAbsent = Join-Path $batchParent 'auto-root-absent'
    foreach ($autoRootPath in @($autoRootPresent, $autoRootQuarantined)) {
        [void][IO.Directory]::CreateDirectory($autoRootPath)
        [IO.File]::WriteAllText((Join-Path $autoRootPath 'payload.txt'), $autoRootPath, [Text.UTF8Encoding]::new($false))
    }
    $autoRootPlan = & $entryPath `
        -Mode Plan `
        -TargetPath $autoRootQuarantined `
        -CapabilityRoot $fixtureRoot `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $autoRootApply = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$autoRootPlan.planPath) `
        -ApprovedPlanSha256 ([string]$autoRootPlan.planSha256) `
        -ConfirmApply `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($autoRootApply.quarantined -eq $true -and -not [IO.Directory]::Exists($autoRootQuarantined)) (
        '自动解析夹具必须先制造已 quarantine 的目标')
    $autoRootResult = & $entryPath `
        -Mode BatchPurge `
        -TargetPaths @($autoRootPresent, $autoRootQuarantined, $autoRootAbsent) `
        -ConfirmApply `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($autoRootResult.completed -eq $true -and
        $autoRootResult.purgedCount -eq 2 -and
        $autoRootResult.recoveredCount -eq 1 -and
        $autoRootResult.alreadyAbsentCount -eq 1) (
        "省略 CapabilityRoot 的 BatchPurge 必须 purge 存在目标、接续 quarantine 目标并报告缺席目标：$($autoRootResult | ConvertTo-Json -Compress -Depth 6)")
    Assert-True (-not [IO.Directory]::Exists($autoRootPresent) -and
        -not [IO.Directory]::Exists([string]$autoRootApply.quarantinePath)) '省略 CapabilityRoot 的 BatchPurge 不得残留目标或 quarantine'

    $evidenceEntryCountBeforeAutoRefusal = @([IO.Directory]::GetFileSystemEntries($evidenceRoot)).Count
    $autoRootRefusals = @(
        @{
            label = '目标分属多条'
            targets = @((Join-Path $batchParent 'auto-root-mixed'), $rootTargetPath)
            pattern = '^safe-delete BatchPurge 的目标分属多条 policy 条目（fixture、fixture-root-target），须按 capability root 分批调用。$'
        },
        @{
            label = '没有合法条目'
            targets = @((Join-Path (Split-Path -Parent $fixtureRoot) 'auto-root-outside'))
            pattern = '^safe-delete BatchPurge 无法为目标自动解析 CapabilityRoot（no-capability-root）：'
        }
    )
    foreach ($autoRootRefusal in $autoRootRefusals) {
        $autoRootRefusalMessage = $null
        try {
            & $entryPath `
                -Mode BatchPurge `
                -TargetPaths $autoRootRefusal.targets `
                -ConfirmApply `
                -ConfirmPurge `
                -FixturePolicyPath $policyPath `
                -FixtureEvidenceRoot $evidenceRoot | Out-Null
        } catch {
            $autoRootRefusalMessage = [string]$_.Exception.Message
        }
        Assert-True ($null -ne $autoRootRefusalMessage -and $autoRootRefusalMessage -match $autoRootRefusal.pattern) (
            "省略 CapabilityRoot 且$($autoRootRefusal.label)时必须拒绝，实际：$autoRootRefusalMessage")
    }
    Assert-True (@([IO.Directory]::GetFileSystemEntries($evidenceRoot)).Count -eq $evidenceEntryCountBeforeAutoRefusal) (
        '自动解析拒绝不得写入 evidence')

    $multiRootPresent = Join-Path $batchParent 'auto-multi-root-present'
    [void][IO.Directory]::CreateDirectory($multiRootPresent)
    [IO.File]::WriteAllText((Join-Path $multiRootPresent 'payload.txt'), 'multi-root', [Text.UTF8Encoding]::new($false))
    [void][IO.Directory]::CreateDirectory($rootTargetPath)
    [IO.File]::WriteAllText((Join-Path $rootTargetPath 'payload.txt'), 'multi-root-2', [Text.UTF8Encoding]::new($false))
    $multiRootConflictMessage = $null
    try {
        & $entryPath `
            -Mode BatchPurge `
            -TargetPaths @($multiRootPresent, $rootTargetPath) `
            -CapabilityRoot $fixtureRoot `
            -AllowMultipleCapabilityRoots `
            -ConfirmApply `
            -ConfirmPurge `
            -FixturePolicyPath $policyPath `
            -FixtureEvidenceRoot $evidenceRoot | Out-Null
    } catch {
        $multiRootConflictMessage = [string]$_.Exception.Message
    }
    Assert-True ($multiRootConflictMessage -ceq 'BatchPurge 模式不能同时指定 CapabilityRoot 与 AllowMultipleCapabilityRoots。') (
        "CapabilityRoot 与 AllowMultipleCapabilityRoots 同时指定时必须拒绝，实际：$multiRootConflictMessage")
    $multiRootResult = & $entryPath `
        -Mode BatchPurge `
        -TargetPaths @($multiRootPresent, $rootTargetPath) `
        -AllowMultipleCapabilityRoots `
        -ConfirmApply `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($multiRootResult.completed -eq $true -and
        $multiRootResult.purgedCount -eq 2 -and
        -not [IO.Directory]::Exists($multiRootPresent) -and
        -not [IO.Directory]::Exists($rootTargetPath)) (
        "显式 AllowMultipleCapabilityRoots 的 BatchPurge 必须单次完成跨条目目标清理：$($multiRootResult | ConvertTo-Json -Compress -Depth 6)")

    # 复核函数直接单测：存在目录、真缺席、父枚举旁证、父目录缺失、同名文件叶子。
    $recheckUnitPresent = Join-Path $batchParent 'recheck-unit-present'
    $recheckUnitFile = Join-Path $batchParent 'recheck-unit-file.txt'
    $recheckUnitAbsent = Join-Path $batchParent 'recheck-unit-absent'
    $recheckUnitOrphan = Join-Path (Join-Path $batchParent 'recheck-unit-orphan') 'missing-child'
    [void][IO.Directory]::CreateDirectory($recheckUnitPresent)
    [IO.File]::WriteAllText($recheckUnitFile, 'not-a-dir', [Text.UTF8Encoding]::new($false))
    Assert-True (Test-CodexSafeTreeDeleteTargetDirPresentAfterRecheck -TargetPath $recheckUnitPresent) '复核函数必须立即确认存在目录'
    Assert-True (-not (Test-CodexSafeTreeDeleteTargetDirPresentAfterRecheck -TargetPath $recheckUnitAbsent)) '复核函数必须确认真缺席目录'
    Assert-True (-not (Test-CodexSafeTreeDeleteTargetDirPresentAfterRecheck -TargetPath $recheckUnitFile)) '复核不得把同名文件提升为存在目录'
    Assert-True (Test-CodexSafeTreeDeleteTargetDirListedInParent -TargetPath $recheckUnitPresent) '父枚举旁证必须命中存在目录'
    Assert-True (Test-CodexSafeTreeDeleteTargetDirListedInParent -TargetPath ($recheckUnitPresent + '\')) '尾部分隔符不得破坏父枚举旁证的 parent/leaf 语义'
    Assert-True (-not (Test-CodexSafeTreeDeleteTargetDirListedInParent -TargetPath $recheckUnitAbsent)) '父枚举旁证不得命中缺席目录'
    Assert-True (-not (Test-CodexSafeTreeDeleteTargetDirListedInParent -TargetPath $recheckUnitOrphan)) '父目录缺失时旁证必须返回未见'
    Assert-True (-not (Test-CodexSafeTreeDeleteTargetDirListedInParent -TargetPath $recheckUnitFile)) '父枚举旁证不得把同名文件误判为目录'
    [IO.File]::Delete($recheckUnitFile)
    [void][IO.Directory]::Delete($recheckUnitPresent)

    # stale quarantined 事务 + 目标实际存在（Find-CodexSafeTreeDeleteRecoverableTransaction
    # 存在性判定复核化的回归）：目标存在时必须跳过该事务、不得恢复
    # （瞬态 Exists 假阴性下会误报 recovered-purged 但真实目标树未删——
    # 同族缺陷的非瞬态语义固定；假阴性本身不可稳定复现）。断言走正常
    # planned-applied-purged、recoveredCount=0、旧 quarantine 不被触碰。
    $staleTxnTarget = Join-Path $batchParent 'stale-quarantine-target'
    [void][IO.Directory]::CreateDirectory($staleTxnTarget)
    [IO.File]::WriteAllText(
        (Join-Path $staleTxnTarget 'payload.txt'),
        'stale-txn-payload',
        [Text.UTF8Encoding]::new($false))
    $staleTxnPlan = & $entryPath `
        -Mode Plan `
        -TargetPath $staleTxnTarget `
        -CapabilityRoot $fixtureRoot `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $staleTxnApply = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$staleTxnPlan.planPath) `
        -ApprovedPlanSha256 ([string]$staleTxnPlan.planSha256) `
        -ConfirmApply `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($staleTxnApply.quarantined -eq $true) 'stale 事务夹具必须制造 quarantined 中间态'
    Assert-True (-not [IO.Directory]::Exists($staleTxnTarget)) 'Apply 后原目标必须已隔离'
    [void][IO.Directory]::CreateDirectory($staleTxnTarget)
    [IO.File]::WriteAllText(
        (Join-Path $staleTxnTarget 'rebuilt-payload.txt'),
        'rebuilt',
        [Text.UTF8Encoding]::new($false))
    $staleTxnBatch = & $entryPath `
        -Mode BatchPurge `
        -TargetPaths @($staleTxnTarget) `
        -CapabilityRoot $fixtureRoot `
        -ConfirmApply `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($staleTxnBatch.completed -eq $true) 'stale 事务场景批量必须完成'
    Assert-True ($staleTxnBatch.recoveredCount -eq 0) '目标实际存在时不得恢复 stale quarantined 事务'
    Assert-True ($staleTxnBatch.purgedCount -eq 1) '重建目标必须走正常 purge'
    Assert-True (@($staleTxnBatch.results).Count -eq 1) 'stale 事务场景必须只有单目标条目'
    Assert-True ([string]@($staleTxnBatch.results)[0].action -ceq 'planned-applied-purged') 'stale 事务场景必须走正常 planned-applied-purged'
    Assert-True (-not [IO.Directory]::Exists($staleTxnTarget)) '重建目标批量后不得残留'
    Assert-True ([IO.Directory]::Exists([string]$staleTxnApply.quarantinePath)) '正常 purge 不得触碰旧 quarantine'
    $staleTxnPurge = & $entryPath `
        -Mode Purge `
        -TransactionPath ([string]$staleTxnApply.transactionPath) `
        -ApprovedTransactionSha256 ([string]$staleTxnApply.transactionSha256) `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($staleTxnPurge.purged -eq $true) '旧 quarantine 事务必须可受管清理'

    # 并行 Purge 分支对不含文件的顶层分支（含整树纯空目录）的回归覆盖。
    # C# coordinator 按文件枚举分组，纯空目录分支不产生分组；PowerShell 侧必须在
    # 根删除前按 manifest 先叶后根补删空目录，否则根 guard 的 empty 断言会让
    # BatchPurge 稳定失败。不得注入 DirectoryDeleteCheckpointForTest 等测试钩子，
    # 否则 Test-CodexSafeTreeDeleteParallelPurgeEligible 会禁用并行路径，测不到缺陷。
    $emptyTreeTarget = Join-Path $fixtureRoot 'parallel-empty-dir-tree'
    [void][IO.Directory]::CreateDirectory((Join-Path $emptyTreeTarget 'branch-a\nested\deep'))
    [void][IO.Directory]::CreateDirectory((Join-Path $emptyTreeTarget 'branch-b'))
    $emptyTreeBatch = & $entryPath `
        -Mode BatchPurge `
        -TargetPaths @($emptyTreeTarget) `
        -CapabilityRoot $fixtureRoot `
        -ConfirmApply `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($emptyTreeBatch.completed -eq $true) '纯空目录树 BatchPurge 必须完成（并行 purge 空目录补删）'
    Assert-True ($emptyTreeBatch.purgedCount -eq 1) '纯空目录树必须作为单个目标完成 purge'
    Assert-True (-not [IO.Directory]::Exists($emptyTreeTarget)) '纯空目录树 BatchPurge 后原 target 不得存在'
    foreach ($emptyTreeItem in @($emptyTreeBatch.results)) {
        Assert-True ($emptyTreeItem.purged -eq $true) '纯空目录树每个目标必须 purged=true'
        $emptyTreeTransaction = Get-Content -Raw -LiteralPath ([string]$emptyTreeItem.transactionPath) |
            ConvertFrom-Json -Depth 32 -DateKind String
        Assert-True ([string]$emptyTreeTransaction.status -ceq 'purged') '纯空目录树 transaction 必须终结为 purged'
        Assert-True (-not [IO.Directory]::Exists([string]$emptyTreeTransaction.quarantinePath)) '纯空目录树 quarantine 不得残留'
    }

    # manifest 仅 '.' 的边界：target 本身是完全空目录（无子目录、无文件）。
    $bareEmptyTarget = Join-Path $fixtureRoot 'parallel-bare-empty-dir'
    [void][IO.Directory]::CreateDirectory($bareEmptyTarget)
    $bareEmptyBatch = & $entryPath `
        -Mode BatchPurge `
        -TargetPaths @($bareEmptyTarget) `
        -CapabilityRoot $fixtureRoot `
        -ConfirmApply `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($bareEmptyBatch.completed -eq $true) '仅根空目录（manifest 只有 "."）BatchPurge 必须完成'
    Assert-True ($bareEmptyBatch.purgedCount -eq 1) '仅根空目录必须作为单个目标完成 purge'
    Assert-True (-not [IO.Directory]::Exists($bareEmptyTarget)) '仅根空目录 BatchPurge 后原 target 不得存在'

    $mixedTreeTarget = Join-Path $fixtureRoot 'parallel-mixed-tree'
    [void][IO.Directory]::CreateDirectory((Join-Path $mixedTreeTarget 'with-files\inner'))
    [IO.File]::WriteAllText(
        (Join-Path $mixedTreeTarget 'with-files\inner\payload.txt'),
        'mixed-payload',
        [Text.UTF8Encoding]::new($false))
    [void][IO.Directory]::CreateDirectory((Join-Path $mixedTreeTarget 'empty-branch\a\b'))
    $mixedTreeBatch = & $entryPath `
        -Mode BatchPurge `
        -TargetPaths @($mixedTreeTarget) `
        -CapabilityRoot $fixtureRoot `
        -ConfirmApply `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($mixedTreeBatch.completed -eq $true) '含纯空目录顶层分支的混合树 BatchPurge 必须完成'
    Assert-True ($mixedTreeBatch.purgedCount -eq 1) '混合树必须作为单个目标完成 purge'
    Assert-True (-not [IO.Directory]::Exists($mixedTreeTarget)) '混合树 BatchPurge 后原 target 不得存在'
    foreach ($mixedTreeItem in @($mixedTreeBatch.results)) {
        Assert-True ($mixedTreeItem.purged -eq $true) '混合树每个目标必须 purged=true'
        $mixedTreeTransaction = Get-Content -Raw -LiteralPath ([string]$mixedTreeItem.transactionPath) |
            ConvertFrom-Json -Depth 32 -DateKind String
        Assert-True ([string]$mixedTreeTransaction.status -ceq 'purged') '混合树 transaction 必须终结为 purged'
        Assert-True (-not [IO.Directory]::Exists([string]$mixedTreeTransaction.quarantinePath)) '混合树 quarantine 不得残留'
    }

    # resume-from-purging：复现并行 purge 已删完全部文件、目录阶段中断的现场
    #（quarantine 只剩空目录，transaction 停在 purging）。
    $resumeEmptyTarget = Join-Path $fixtureRoot 'parallel-resume-empty-dirs'
    [void][IO.Directory]::CreateDirectory((Join-Path $resumeEmptyTarget 'empty-branch\a\b'))
    [void][IO.Directory]::CreateDirectory((Join-Path $resumeEmptyTarget 'with-files'))
    [IO.File]::WriteAllText(
        (Join-Path $resumeEmptyTarget 'with-files\payload.txt'),
        'resume-payload',
        [Text.UTF8Encoding]::new($false))
    $resumeEmptyPlan = & $entryPath `
        -Mode Plan `
        -TargetPath $resumeEmptyTarget `
        -CapabilityRoot $fixtureRoot `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $resumeEmptyApply = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$resumeEmptyPlan.planPath) `
        -ApprovedPlanSha256 ([string]$resumeEmptyPlan.planSha256) `
        -ConfirmApply `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $resumeEmptyTransaction = Get-Content -Raw -LiteralPath ([string]$resumeEmptyApply.transactionPath) |
        ConvertFrom-Json -Depth 32 -DateKind String
    $resumeEmptyTransaction.status = 'purging'
    $resumeEmptyTransaction.updatedAtUtc = [datetimeoffset]::UtcNow.ToString(
        'o',
        [Globalization.CultureInfo]::InvariantCulture)
    Set-CodexHookCapabilityJson `
        -Path ([string]$resumeEmptyApply.transactionPath) `
        -Document $resumeEmptyTransaction `
        -CapabilityRoot (Split-Path -Parent ([string]$resumeEmptyApply.transactionPath)) `
        -AllowedExactPaths @([string]$resumeEmptyApply.transactionPath) `
        -Scope 'safe-delete parallel resume fixture transaction'
    [IO.File]::Delete((Join-Path ([string]$resumeEmptyApply.quarantinePath) 'with-files\payload.txt'))
    $resumeEmptyBatch = & $entryPath `
        -Mode BatchPurge `
        -TargetPaths @($resumeEmptyTarget) `
        -CapabilityRoot $fixtureRoot `
        -ConfirmApply `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($resumeEmptyBatch.completed -eq $true) 'purging 中断只剩空目录的 quarantine 必须可恢复完成'
    Assert-True ($resumeEmptyBatch.recoveredCount -eq 1) 'purging 中间态必须按 recovered-purged 恢复'
    Assert-True (-not [IO.Directory]::Exists($resumeEmptyApply.quarantinePath)) '恢复后 quarantine 空目录树不得残留'
    Assert-True (-not [IO.Directory]::Exists($resumeEmptyTarget)) '恢复后原 target 不得存在'
    $resumeEmptyFinalTransaction = Get-Content -Raw -LiteralPath ([string]$resumeEmptyApply.transactionPath) |
        ConvertFrom-Json -Depth 32 -DateKind String
    Assert-True ([string]$resumeEmptyFinalTransaction.status -ceq 'purged') 'purging 中断恢复后 transaction 必须终结为 purged'

    # 并行路径自证：BatchPurge 响应不透出 parallelPurge 信息，且在不推荐并行的卷上
    # 会静默退回本来就正确的串行路径，前面的 BatchPurge 用例无法证明走了并行分支。
    # 这里用 Plan→Apply→Purge 手动序列，并在 Purge 阶段注入 NTFS capabilities（只覆盖
    # capabilities 检测结果，identity/hash/journal 门槛全部真实执行），断言纯空目录
    # 树确实由 ParallelPurgeCoordinator 处理后仍能补删完成。
    $purgeModeTarget = Join-Path $fixtureRoot 'parallel-purge-mode-empty-tree'
    [void][IO.Directory]::CreateDirectory((Join-Path $purgeModeTarget 'branch-a\nested\deep'))
    [void][IO.Directory]::CreateDirectory((Join-Path $purgeModeTarget 'branch-b'))
    $purgeModePlan = & $entryPath `
        -Mode Plan `
        -TargetPath $purgeModeTarget `
        -CapabilityRoot $fixtureRoot `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $purgeModeApply = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$purgeModePlan.planPath) `
        -ApprovedPlanSha256 ([string]$purgeModePlan.planSha256) `
        -ConfirmApply `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot
    $purgeModeCaps = [CodexSafeTreeDelete.FileSystemCapabilities]::FromDetection('NTFS', $false, $true)
    $purgeModeResult = & $entryPath `
        -Mode Purge `
        -TransactionPath ([string]$purgeModeApply.transactionPath) `
        -ApprovedTransactionSha256 ([string]$purgeModeApply.transactionSha256) `
        -ConfirmPurge `
        -FixturePolicyPath $policyPath `
        -FixtureEvidenceRoot $evidenceRoot `
        -FixtureFileSystemCapabilities $purgeModeCaps
    Assert-True ($purgeModeResult.purged -eq $true) 'Purge 模式纯空目录树必须成功'
    Assert-True ([bool]$purgeModeResult.parallelPurge.used) 'Purge 模式纯空目录树必须走 ParallelPurgeCoordinator（并行路径自证）'
    Assert-True (-not [IO.Directory]::Exists($purgeModeTarget)) 'Purge 模式纯空目录树原 target 不得存在'
    Assert-True (-not [IO.Directory]::Exists([string]$purgeModeApply.quarantinePath)) 'Purge 模式纯空目录树 quarantine 不得残留'

    $junctionTarget = Join-Path $fixtureRoot 'junction-candidate'
    $junctionExternal = Join-Path $fixtureRoot 'junction-external'
    $junctionPath = Join-Path $junctionTarget 'linked'
    [void][IO.Directory]::CreateDirectory($junctionTarget)
    [void][IO.Directory]::CreateDirectory($junctionExternal)
    [IO.File]::WriteAllText((Join-Path $junctionExternal 'must-survive.txt'), 'outside', [Text.UTF8Encoding]::new($false))
    $junctionOutput = & $env:ComSpec /d /c mklink /J $junctionPath $junctionExternal 2>&1
    if ($LASTEXITCODE -ne 0) { throw "无法创建 safe-delete junction fixture：$junctionOutput" }
    try {
        $junctionError = Assert-Throws -Message 'reparse 子树必须拒绝' -Action {
            & $entryPath `
                -Mode Plan `
                -TargetPath $junctionTarget `
                -CapabilityRoot $fixtureRoot `
                -FixturePolicyPath $policyPath `
                -FixtureEvidenceRoot $evidenceRoot
        }
        Assert-True ($junctionError -match 'reparse') 'reparse 拒绝必须返回稳定原因'
        Assert-True ([IO.File]::Exists((Join-Path $junctionExternal 'must-survive.txt'))) 'reparse 拒绝不得触及外部内容'
    } finally {
        & $env:ComSpec /d /c rmdir $junctionPath | Out-Null
    }

    [void][IO.Directory]::CreateDirectory($linkAwareTargetPath)
    [void][IO.Directory]::CreateDirectory($linkAwareExternalPath)
    [IO.File]::WriteAllText(
        $linkAwareExternalFile,
        'must-survive',
        [Text.UTF8Encoding]::new($false))
    $linkAwarePolicy = [pscustomobject][ordered]@{
        artifactType = 'env-governance.codex-safe-tree-delete-policy'
        schemaVersion = 4
        entries = @(
            [pscustomobject][ordered]@{
                id = 'fixture-link-aware-build-output'
                capabilityRoot = $linkAwareTargetPath
                minimumDescendantDepth = 0
                rootDeletionPurpose = 'rebuildable-build-output'
                allowHardLinks = $true
                allowInternalDirectoryJunctions = $true
                deniedExactPaths = @()
            }
        )
    }
    [IO.File]::WriteAllText(
        $linkAwarePolicyPath,
        ($linkAwarePolicy | ConvertTo-Json -Depth 10),
        [Text.UTF8Encoding]::new($false))

    [void][IO.Directory]::CreateDirectory($linkAwareDescendantPath)
    $linkAwareDescendantError = Assert-Throws -Message 'link-aware policy 不得授权独立删除 root 后代' -Action {
        & $entryPath `
            -Mode Plan `
            -TargetPath $linkAwareDescendantPath `
            -CapabilityRoot $linkAwareTargetPath `
            -FixturePolicyPath $linkAwarePolicyPath `
            -FixtureEvidenceRoot $evidenceRoot
    }
    Assert-True `
        ($linkAwareDescendantError -match 'link-aware.*精确 capability root') `
        'link-aware 后代目标拒绝必须返回稳定原因'

    [void](New-Item -ItemType Junction -Path $linkAwareJunctionPath -Target $linkAwareExternalPath)
    try {
        $externalJunctionError = Assert-Throws -Message 'link-aware policy 必须拒绝越界 junction target' -Action {
            & $entryPath `
                -Mode Plan `
                -TargetPath $linkAwareTargetPath `
                -CapabilityRoot $linkAwareTargetPath `
                -FixturePolicyPath $linkAwarePolicyPath `
                -FixtureEvidenceRoot $evidenceRoot
        }
        Assert-True `
            ($externalJunctionError -match 'junction.*target|target.*junction|越界') `
            '越界 junction target 拒绝必须返回稳定原因'
        Assert-True ([IO.File]::Exists($linkAwareExternalFile)) '越界 junction 拒绝不得触及外部内容'
    } finally {
        if ([IO.Directory]::Exists($linkAwareJunctionPath)) {
            & $env:ComSpec /d /c rmdir $linkAwareJunctionPath | Out-Null
        }
    }

    [void][IO.Directory]::CreateDirectory($linkAwareInternalPath)
    [IO.File]::WriteAllText(
        (Join-Path $linkAwareInternalPath 'package.json'),
        '{"name":"fixture"}',
        [Text.UTF8Encoding]::new($false))
    [void](New-Item -ItemType Junction -Path $linkAwareJunctionPath -Target $linkAwareInternalPath)
    [void](New-Item -ItemType HardLink -Path $linkAwareHardLinkPath -Target $linkAwareExternalFile)
    $linkAwarePlan = & $entryPath `
        -Mode Plan `
        -TargetPath $linkAwareTargetPath `
        -CapabilityRoot $linkAwareTargetPath `
        -FixturePolicyPath $linkAwarePolicyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($linkAwarePlan.planned -eq $true) 'link-aware build output 必须可生成计划'
    $linkAwarePlanDocument = Get-Content -Raw -LiteralPath ([string]$linkAwarePlan.planPath) |
        ConvertFrom-Json -Depth 128
    Assert-True `
        ([long]$linkAwarePlanDocument.treeManifest.schemaVersion -eq 2) `
        'link-aware 计划必须使用 tree manifest schema v2'
    Assert-True `
        (@($linkAwarePlanDocument.treeManifest.entries | Where-Object kind -ceq 'directory-junction').Count -eq 1) `
        'link-aware 计划必须把内部 junction 记录为不遍历的叶节点'
    $linkAwareApply = & $entryPath `
        -Mode Apply `
        -PlanPath ([string]$linkAwarePlan.planPath) `
        -ApprovedPlanSha256 ([string]$linkAwarePlan.planSha256) `
        -ConfirmApply `
        -FixturePolicyPath $linkAwarePolicyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($linkAwareApply.quarantined -eq $true) 'link-aware build output 必须可隔离'
    $linkAwarePurge = & $entryPath `
        -Mode Purge `
        -TransactionPath ([string]$linkAwareApply.transactionPath) `
        -ApprovedTransactionSha256 ([string]$linkAwareApply.transactionSha256) `
        -ConfirmPurge `
        -FixturePolicyPath $linkAwarePolicyPath `
        -FixtureEvidenceRoot $evidenceRoot
    Assert-True ($linkAwarePurge.purged -eq $true) 'link-aware build output 必须可 purge'
    Assert-True (-not [IO.Directory]::Exists($linkAwareTargetPath)) 'link-aware purge 后目标根不得存在'
    Assert-True `
        ([IO.File]::ReadAllText($linkAwareExternalFile) -ceq 'must-survive') `
        '删除 hard link 目录项不得触及外部源文件'
}

    if ($runAllSlices) {
        [pscustomobject][ordered]@{ ok = $true; suite = 'CodexSafeTreeDelete'; slices = 12 }
    } else {
        [pscustomobject][ordered]@{ ok = $true; suite = 'CodexSafeTreeDelete'; slice = $Slice; slices = 6 }
    }
} finally {
    if ([IO.Directory]::Exists($linkAwareJunctionPath)) {
        & $env:ComSpec /d /c rmdir $linkAwareJunctionPath | Out-Null
    }
    if ([IO.File]::Exists($linkAwareHardLinkPath)) {
        [IO.File]::Delete($linkAwareHardLinkPath)
    }
    if ([IO.File]::Exists($largeSparseFilePath)) {
        [IO.File]::SetAttributes($largeSparseFilePath, [IO.FileAttributes]::Normal)
        [IO.File]::Delete($largeSparseFilePath)
    }
    if (-not [string]::IsNullOrWhiteSpace($largeSparseQuarantinePath)) {
        $quarantinedSparsePath = Join-Path $largeSparseQuarantinePath 'large-zero.bin'
        if ([IO.File]::Exists($quarantinedSparsePath)) {
            [IO.File]::SetAttributes($quarantinedSparsePath, [IO.FileAttributes]::Normal)
            [IO.File]::Delete($quarantinedSparsePath)
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($retiredProjectQuarantinePath)) {
        Remove-TestTree -Path $retiredProjectQuarantinePath
    }
    Remove-TestTree -Path $retiredProjectRoot
    Remove-TestTree -Path $unicodeNfcProjectRoot
    Remove-TestTree -Path $unicodeNfdProjectRoot
    Remove-TestTree -Path $emptyProjectStateParent
    Remove-TestTree -Path $fixtureRoot
}
