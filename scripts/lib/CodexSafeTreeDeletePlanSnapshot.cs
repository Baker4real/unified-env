using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.ExceptionServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using CodexHookGovernance;

namespace CodexSafeTreeDelete
{
    public sealed class PlanTreeSnapshotEntry
    {
        public string RelativePath { get; set; }

        public string Kind { get; set; }

        public string Sha256Hex { get; set; }

        public string VolumeSerialNumber { get; set; }

        public string FileIndex { get; set; }

        public long LogicalBytes { get; set; }

        public long HashedBytes { get; set; }

        public string[] StreamNames { get; set; }

        public uint NumberOfLinks { get; set; }

        public bool StreamSetCaptured { get; set; }

        public FileIdentityV2 IdentityV2 { get; set; }

        public string CapturedKind { get; set; }

        public bool DeleteAccessDenied { get; set; }
    }

    public sealed class PlanWalkerCheckpointEvent
    {
        public string Checkpoint { get; set; }

        public string Path { get; set; }

        public string RelativePath { get; set; }

        public string ObservedKind { get; set; }
    }

    public sealed class PlanTreeSnapshotTimings
    {
        public long TotalMs { get; set; }

        public long HashMs { get; set; }

        public long StreamSetMs { get; set; }
    }

    public sealed class PlanTreeSnapshotResult
    {
        public string RootVolumeSerialNumber { get; set; }

        public string RootFileIndex { get; set; }

        public List<PlanTreeSnapshotEntry> Entries { get; set; }

        public PlanTreeSnapshotTimings Timings { get; set; }
    }

    // #56 Wave A：Plan 阶段单遍 C# walker（docs/plans/2026-08-27-safe-tree-delete-
    // issue56-implementation.md §4.1）。与 PowerShell 三遍路径的合同对齐：
    // - file leaf：成功获取 safe lease 是该 leaf 的权威线性化点。lease 后先从同一句柄
    //   捕获 baseline {FileIdentityV2 稳定字段, streamNames, hardLinkCount}，触发
    //   after-file-baseline-captured-before-hash checkpoint，再 lease.ComputeSha256-
    //   FromHandle()（保留句柄复验），随后同句柄重捕获并逐项比较；capturedAtUtc 之外
    //   任一字段漂移均 throw，只有 pre/post 相等才输出 identity/hash/stream set。
    //   open 前同 kind 替换在 lease 线性化点之前，不伪称可检测（checkpoint 1 只证明
    //   file→directory/reparse 等 kind 漂移会在 open 时拒绝）。
    // - directory/'.' root：经 VerifiedDirectoryChainGuard 同句柄
    //   CaptureSafeTreeDeleteDirectoryStreamSet()（assembly-internal DTO，自包含
    //   FILE_STREAM_INFORMATION 解析与 pre/post identity/link 比对）。guard 句柄由
    //   VerifyDirectoryHandle 认证为普通目录（拒绝 reparse）——CapturedKind="directory"
    //   由此推导，与 PS 三遍的 per-path 观察为已知边界差异（记录于 plan §8）。
    // - junction：保留 per-path LeafStreamSetReader.CaptureLeafStreamSet(path) 重开
    //   （与 PS 第三遍同源）；SafeTreeDeleteReparseLeafLease 不暴露句柄；reparse data
    //   sha 仍走 ReparseDataSha256 现路径。
    // - 子项排序：稳定 OrderBy + CurrentCultureIgnoreCase，平局保持枚举序（复刻 PS
    //   Sort-Object Name；Apply walker 的 Array.Sort 不稳定，不能照搬）。
    // - timings：HashMs 含 junction reparse 哈希；StreamSetMs 含全部 stream-set 捕获
    //   （file leaf 的 FileIdentityV2 折算在内，单遍无法拆分）。
    public static class PlanTreeSnapshotBuilder
    {
        private static readonly string[] DefaultDataStreamNames = new string[] { "::$DATA" };

        private const string SnapshotName = "safe-delete plan snapshot";

        public const string CheckpointAfterEntryObservedBeforeOpen =
            "after-entry-observed-before-open";

        public const string CheckpointAfterFileBaselineCapturedBeforeHash =
            "after-file-baseline-captured-before-hash";

        private sealed class WalkerTimings
        {
            public long HashTicks;

            public long StreamSetTicks;
        }

        private sealed class ParallelWalkContext : IDisposable
        {
            public readonly int MaxWorkers;
            public int ActiveWorkers = 1;
            public readonly CancellationTokenSource Cancel = new CancellationTokenSource();

            public ParallelWalkContext(int maxWorkers)
            {
                MaxWorkers = maxWorkers;
            }

            public bool TryClaimSlot()
            {
                while (true)
                {
                    int current = Volatile.Read(ref ActiveWorkers);
                    if (current >= MaxWorkers)
                    {
                        return false;
                    }

                    if (Interlocked.CompareExchange(ref ActiveWorkers, current + 1, current) == current)
                    {
                        return true;
                    }
                }
            }

            public void ReleaseSlot()
            {
                Interlocked.Decrement(ref ActiveWorkers);
            }

            public void Dispose()
            {
                Cancel.Dispose();
            }
        }

        public static PlanTreeSnapshotResult Build(
            string path,
            string capabilityRoot,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string internalDirectoryJunctionTargetRoot)
        {
            return BuildCore(
                path,
                capabilityRoot,
                allowHardLinks,
                allowInternalDirectoryJunctions,
                internalDirectoryJunctionTargetRoot,
                null);
        }

        public static PlanTreeSnapshotResult BuildForTest(
            string path,
            string capabilityRoot,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string internalDirectoryJunctionTargetRoot,
            Action<string, PlanWalkerCheckpointEvent> checkpoint)
        {
            if (checkpoint == null)
            {
                throw new ArgumentNullException(nameof(checkpoint));
            }

            return BuildCore(
                path,
                capabilityRoot,
                allowHardLinks,
                allowInternalDirectoryJunctions,
                internalDirectoryJunctionTargetRoot,
                checkpoint);
        }

        private static PlanTreeSnapshotResult BuildCore(
            string path,
            string capabilityRoot,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string internalDirectoryJunctionTargetRoot,
            Action<string, PlanWalkerCheckpointEvent> checkpoint)
        {
            if (string.IsNullOrWhiteSpace(path))
            {
                throw new ArgumentException("path must be a non-empty directory path.", nameof(path));
            }

            if (string.IsNullOrWhiteSpace(capabilityRoot))
            {
                throw new ArgumentException(
                    "capabilityRoot must be a non-empty directory path.",
                    nameof(capabilityRoot));
            }

            if (allowInternalDirectoryJunctions &&
                string.IsNullOrWhiteSpace(internalDirectoryJunctionTargetRoot))
            {
                throw new InvalidOperationException(
                    SnapshotName + " 允许内部 junction 时必须提供 target root。");
            }

            string fullPath = Path.GetFullPath(path);
            string capabilityRootPath = Path.GetFullPath(capabilityRoot);
            string junctionTargetRoot = allowInternalDirectoryJunctions
                ? Path.GetFullPath(internalDirectoryJunctionTargetRoot)
                : null;

            Stopwatch totalWatch = Stopwatch.StartNew();
            WalkerTimings timings = new WalkerTimings();
            bool rootDeleteAccessDenied;
            VerifiedDirectoryChainGuard rootGuard = VerifiedDirectoryChainGuard.AcquireForPlan(
                capabilityRootPath,
                fullPath,
                out rootDeleteAccessDenied);
            try
            {
                List<PlanTreeSnapshotEntry> entries;
                if (checkpoint != null)
                {
                    entries = new List<PlanTreeSnapshotEntry>();
                    AddDirectoryNodeSerial(
                        fullPath,
                        ".",
                        rootGuard,
                        rootDeleteAccessDenied,
                        allowHardLinks,
                        allowInternalDirectoryJunctions,
                        junctionTargetRoot,
                        entries,
                        timings,
                        checkpoint);
                }
                else
                {
                    int maxWorkers = Math.Min(16, Math.Max(2, Environment.ProcessorCount));
                    using (ParallelWalkContext walkContext = new ParallelWalkContext(maxWorkers))
                    {
                        entries = ScanDirectoryNodeParallel(
                            fullPath,
                            ".",
                            rootGuard,
                            rootDeleteAccessDenied,
                            allowHardLinks,
                            allowInternalDirectoryJunctions,
                            junctionTargetRoot,
                            timings,
                            walkContext);
                    }
                }

                totalWatch.Stop();
                return new PlanTreeSnapshotResult
                {
                    RootVolumeSerialNumber = rootGuard.VolumeSerialNumber,
                    RootFileIndex = rootGuard.FileIndex,
                    Entries = entries,
                    Timings = new PlanTreeSnapshotTimings
                    {
                        TotalMs = totalWatch.ElapsedMilliseconds,
                        HashMs = (long)((double)Volatile.Read(ref timings.HashTicks) * 1000.0 / Stopwatch.Frequency),
                        StreamSetMs = (long)((double)Volatile.Read(ref timings.StreamSetTicks) * 1000.0 / Stopwatch.Frequency)
                    }
                };
            }
            finally
            {
                rootGuard.Dispose();
            }
        }

        private static List<PlanTreeSnapshotEntry> ScanDirectoryNodeParallel(
            string directoryPath,
            string relativePath,
            VerifiedDirectoryChainGuard directoryGuard,
            bool deleteAccessDenied,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string junctionTargetRoot,
            WalkerTimings timings,
            ParallelWalkContext walkContext)
        {
            if (walkContext.Cancel.IsCancellationRequested)
            {
                return new List<PlanTreeSnapshotEntry>(0);
            }

            DirectoryInfo directoryInfo = new DirectoryInfo(directoryPath);
            if (!directoryInfo.Exists ||
                (directoryInfo.Attributes & FileAttributes.ReparsePoint) != 0 ||
                (directoryInfo.Attributes & FileAttributes.Directory) == 0)
            {
                throw new IOException(
                    SnapshotName + " snapshot 遇到非安全普通目录：" + directoryPath);
            }

            long dirStreamStart = Stopwatch.GetTimestamp();
            SafeTreeDeleteDirectoryStreamSet directoryStreamSet =
                directoryGuard.CaptureSafeTreeDeleteDirectoryStreamSet();
            Interlocked.Add(ref timings.StreamSetTicks, Stopwatch.GetTimestamp() - dirStreamStart);

            PlanTreeSnapshotEntry directoryEntry = new PlanTreeSnapshotEntry
            {
                RelativePath = relativePath,
                Kind = "directory",
                Sha256Hex = null,
                VolumeSerialNumber = directoryGuard.VolumeSerialNumber,
                FileIndex = directoryGuard.FileIndex,
                LogicalBytes = 0L,
                HashedBytes = 0L,
                StreamNames = directoryStreamSet.StreamNames,
                NumberOfLinks = directoryStreamSet.NumberOfLinks,
                StreamSetCaptured = true,
                IdentityV2 = null,
                CapturedKind = "directory",
                DeleteAccessDenied = deleteAccessDenied
            };

            FileSystemInfo[] children = directoryInfo.GetFileSystemInfos();
            if (children.Length == 0)
            {
                return new List<PlanTreeSnapshotEntry>(1) { directoryEntry };
            }

            List<FileSystemInfo> sortedChildren = children
                .OrderBy(child => child.Name, StringComparer.CurrentCultureIgnoreCase)
                .ToList();

            int childCount = sortedChildren.Count;
            List<PlanTreeSnapshotEntry>[] subtreeResults = new List<PlanTreeSnapshotEntry>[childCount];
            PlanTreeSnapshotEntry[] leafResults = new PlanTreeSnapshotEntry[childCount];
            Exception[] childErrors = new Exception[childCount];

            List<int> dirIndices = null;
            List<int> leafIndices = null;
            for (int i = 0; i < childCount; i++)
            {
                FileAttributes attributes = sortedChildren[i].Attributes;
                bool isReparse = (attributes & FileAttributes.ReparsePoint) != 0;
                bool isDirectory = (attributes & FileAttributes.Directory) != 0;
                if (!isReparse && isDirectory)
                {
                    if (dirIndices == null)
                    {
                        dirIndices = new List<int>();
                    }
                    dirIndices.Add(i);
                }
                else
                {
                    if (leafIndices == null)
                    {
                        leafIndices = new List<int>();
                    }
                    leafIndices.Add(i);
                }
            }

            List<Task> spawnedTasks = null;

            if (dirIndices != null && dirIndices.Count > 0 && !walkContext.Cancel.IsCancellationRequested)
            {
                if (dirIndices.Count == 1)
                {
                    int idx = dirIndices[0];
                    if (leafIndices != null && leafIndices.Count > 0 && walkContext.TryClaimSlot())
                    {
                        spawnedTasks = new List<Task>(1);
                        spawnedTasks.Add(Task.Run(() =>
                        {
                            try
                            {
                                ScanPlanSubdirEntry(
                                    idx,
                                    directoryPath,
                                    relativePath,
                                    sortedChildren,
                                    directoryGuard,
                                    allowHardLinks,
                                    allowInternalDirectoryJunctions,
                                    junctionTargetRoot,
                                    timings,
                                    walkContext,
                                    subtreeResults,
                                    childErrors);
                            }
                            finally
                            {
                                walkContext.ReleaseSlot();
                            }
                        }));
                    }
                    else
                    {
                        ScanPlanSubdirEntry(
                            idx,
                            directoryPath,
                            relativePath,
                            sortedChildren,
                            directoryGuard,
                            allowHardLinks,
                            allowInternalDirectoryJunctions,
                            junctionTargetRoot,
                            timings,
                            walkContext,
                            subtreeResults,
                            childErrors);
                    }
                }
                else
                {
                    int nextDirPos = -1;
                    Action spawnAvailableDirWorkers = () =>
                    {
                        while (!walkContext.Cancel.IsCancellationRequested)
                        {
                            int remaining = dirIndices.Count - (Volatile.Read(ref nextDirPos) + 1);
                            if (remaining <= 1 || !walkContext.TryClaimSlot())
                            {
                                break;
                            }
                            if (spawnedTasks == null)
                            {
                                spawnedTasks = new List<Task>();
                            }
                            spawnedTasks.Add(Task.Run(() =>
                            {
                                try
                                {
                                    while (!walkContext.Cancel.IsCancellationRequested)
                                    {
                                        int pos = Interlocked.Increment(ref nextDirPos);
                                        if (pos >= dirIndices.Count)
                                        {
                                            return;
                                        }
                                        ScanPlanSubdirEntry(
                                            dirIndices[pos],
                                            directoryPath,
                                            relativePath,
                                            sortedChildren,
                                            directoryGuard,
                                            allowHardLinks,
                                            allowInternalDirectoryJunctions,
                                            junctionTargetRoot,
                                            timings,
                                            walkContext,
                                            subtreeResults,
                                            childErrors);
                                    }
                                }
                                finally
                                {
                                    walkContext.ReleaseSlot();
                                }
                            }));
                        }
                    };

                    spawnAvailableDirWorkers();
                    while (!walkContext.Cancel.IsCancellationRequested)
                    {
                        if (Volatile.Read(ref walkContext.ActiveWorkers) < walkContext.MaxWorkers)
                        {
                            spawnAvailableDirWorkers();
                        }
                        int pos = Interlocked.Increment(ref nextDirPos);
                        if (pos >= dirIndices.Count)
                        {
                            break;
                        }
                        ScanPlanSubdirEntry(
                            dirIndices[pos],
                            directoryPath,
                            relativePath,
                            sortedChildren,
                            directoryGuard,
                            allowHardLinks,
                            allowInternalDirectoryJunctions,
                            junctionTargetRoot,
                            timings,
                            walkContext,
                            subtreeResults,
                            childErrors);
                    }
                }
            }

            if (leafIndices != null && leafIndices.Count > 0 && !walkContext.Cancel.IsCancellationRequested)
            {
                if (leafIndices.Count >= 4 && Volatile.Read(ref walkContext.ActiveWorkers) < walkContext.MaxWorkers)
                {
                    int nextLeafPos = -1;
                    int maxExtra = Math.Min(leafIndices.Count - 1, walkContext.MaxWorkers - 1);
                    List<Task> leafTasks = null;
                    for (int w = 0; w < maxExtra; w++)
                    {
                        if (!walkContext.TryClaimSlot())
                        {
                            break;
                        }
                        if (leafTasks == null)
                        {
                            leafTasks = new List<Task>();
                        }
                        leafTasks.Add(Task.Run(() =>
                        {
                            try
                            {
                                ProcessLeafWorkQueue(
                                    leafIndices,
                                    ref nextLeafPos,
                                    directoryPath,
                                    relativePath,
                                    sortedChildren,
                                    directoryGuard,
                                    allowHardLinks,
                                    allowInternalDirectoryJunctions,
                                    junctionTargetRoot,
                                    timings,
                                    walkContext,
                                    leafResults,
                                    childErrors);
                            }
                            finally
                            {
                                walkContext.ReleaseSlot();
                            }
                        }));
                    }

                    ProcessLeafWorkQueue(
                        leafIndices,
                        ref nextLeafPos,
                        directoryPath,
                        relativePath,
                        sortedChildren,
                        directoryGuard,
                        allowHardLinks,
                        allowInternalDirectoryJunctions,
                        junctionTargetRoot,
                        timings,
                        walkContext,
                        leafResults,
                        childErrors);

                    if (leafTasks != null)
                    {
                        Task.WhenAll(leafTasks).GetAwaiter().GetResult();
                    }
                }
                else
                {
                    for (int k = 0; k < leafIndices.Count; k++)
                    {
                        if (walkContext.Cancel.IsCancellationRequested)
                        {
                            break;
                        }
                        int idx = leafIndices[k];
                        try
                        {
                            leafResults[idx] = ScanPlanLeafChild(
                                directoryPath,
                                relativePath,
                                sortedChildren[idx],
                                directoryGuard,
                                allowHardLinks,
                                allowInternalDirectoryJunctions,
                                junctionTargetRoot,
                                timings,
                                null);
                        }
                        catch (Exception ex)
                        {
                            childErrors[idx] = ex;
                            walkContext.Cancel.Cancel();
                            break;
                        }
                    }
                }
            }

            if (spawnedTasks != null)
            {
                Task.WhenAll(spawnedTasks).GetAwaiter().GetResult();
            }

            for (int i = 0; i < childCount; i++)
            {
                if (childErrors[i] != null)
                {
                    ExceptionDispatchInfo.Capture(childErrors[i]).Throw();
                }
            }

            int totalCount = 1;
            for (int i = 0; i < childCount; i++)
            {
                if (leafResults[i] != null)
                {
                    totalCount++;
                }
                else if (subtreeResults[i] != null)
                {
                    totalCount += subtreeResults[i].Count;
                }
            }

            List<PlanTreeSnapshotEntry> merged = new List<PlanTreeSnapshotEntry>(totalCount);
            merged.Add(directoryEntry);
            for (int i = 0; i < childCount; i++)
            {
                if (leafResults[i] != null)
                {
                    merged.Add(leafResults[i]);
                }
                else if (subtreeResults[i] != null)
                {
                    merged.AddRange(subtreeResults[i]);
                }
            }

            return merged;
        }

        private static void ScanPlanSubdirEntry(
            int idx,
            string directoryPath,
            string relativePath,
            List<FileSystemInfo> sortedChildren,
            VerifiedDirectoryChainGuard directoryGuard,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string junctionTargetRoot,
            WalkerTimings timings,
            ParallelWalkContext walkContext,
            List<PlanTreeSnapshotEntry>[] subtreeResults,
            Exception[] childErrors)
        {
            if (walkContext.Cancel.IsCancellationRequested)
            {
                return;
            }
            FileSystemInfo child = sortedChildren[idx];
            string childPath = Path.Combine(directoryPath, child.Name);
            string childRelative = relativePath == "."
                ? child.Name
                : relativePath + "/" + child.Name;
            try
            {
                bool childDenied;
                VerifiedDirectoryChainGuard childGuard =
                    directoryGuard.AcquireChildDirectoryForPlan(childPath, out childDenied);
                try
                {
                    subtreeResults[idx] = ScanDirectoryNodeParallel(
                        childPath,
                        childRelative,
                        childGuard,
                        childDenied,
                        allowHardLinks,
                        allowInternalDirectoryJunctions,
                        junctionTargetRoot,
                        timings,
                        walkContext);
                }
                finally
                {
                    childGuard.Dispose();
                }
            }
            catch (Exception ex)
            {
                childErrors[idx] = ex;
                walkContext.Cancel.Cancel();
            }
        }

        private static void ProcessLeafWorkQueue(
            List<int> leafIndices,
            ref int nextLeafPos,
            string directoryPath,
            string relativePath,
            List<FileSystemInfo> sortedChildren,
            VerifiedDirectoryChainGuard directoryGuard,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string junctionTargetRoot,
            WalkerTimings timings,
            ParallelWalkContext walkContext,
            PlanTreeSnapshotEntry[] leafResults,
            Exception[] childErrors)
        {
            while (!walkContext.Cancel.IsCancellationRequested)
            {
                int pos = Interlocked.Increment(ref nextLeafPos);
                if (pos >= leafIndices.Count)
                {
                    return;
                }

                int idx = leafIndices[pos];
                try
                {
                    leafResults[idx] = ScanPlanLeafChild(
                        directoryPath,
                        relativePath,
                        sortedChildren[idx],
                        directoryGuard,
                        allowHardLinks,
                        allowInternalDirectoryJunctions,
                        junctionTargetRoot,
                        timings,
                        null);
                }
                catch (Exception ex)
                {
                    childErrors[idx] = ex;
                    walkContext.Cancel.Cancel();
                    return;
                }
            }
        }

        private static void AddDirectoryNodeSerial(
            string directoryPath,
            string relativePath,
            VerifiedDirectoryChainGuard directoryGuard,
            bool deleteAccessDenied,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string junctionTargetRoot,
            List<PlanTreeSnapshotEntry> entries,
            WalkerTimings timings,
            Action<string, PlanWalkerCheckpointEvent> checkpoint)
        {
            DirectoryInfo directoryInfo = new DirectoryInfo(directoryPath);
            if (!directoryInfo.Exists ||
                (directoryInfo.Attributes & FileAttributes.ReparsePoint) != 0 ||
                (directoryInfo.Attributes & FileAttributes.Directory) == 0)
            {
                throw new IOException(
                    SnapshotName + " snapshot 遇到非安全普通目录：" + directoryPath);
            }

            long dirStreamStart = Stopwatch.GetTimestamp();
            SafeTreeDeleteDirectoryStreamSet directoryStreamSet =
                directoryGuard.CaptureSafeTreeDeleteDirectoryStreamSet();
            Interlocked.Add(ref timings.StreamSetTicks, Stopwatch.GetTimestamp() - dirStreamStart);

            entries.Add(new PlanTreeSnapshotEntry
            {
                RelativePath = relativePath,
                Kind = "directory",
                Sha256Hex = null,
                VolumeSerialNumber = directoryGuard.VolumeSerialNumber,
                FileIndex = directoryGuard.FileIndex,
                LogicalBytes = 0L,
                HashedBytes = 0L,
                StreamNames = directoryStreamSet.StreamNames,
                NumberOfLinks = directoryStreamSet.NumberOfLinks,
                StreamSetCaptured = true,
                IdentityV2 = null,
                CapturedKind = "directory",
                DeleteAccessDenied = deleteAccessDenied
            });

            FileSystemInfo[] children = directoryInfo.GetFileSystemInfos();
            List<FileSystemInfo> sortedChildren = children
                .OrderBy(child => child.Name, StringComparer.CurrentCultureIgnoreCase)
                .ToList();

            for (int index = 0; index < sortedChildren.Count; index++)
            {
                FileSystemInfo child = sortedChildren[index];
                string childPath = Path.Combine(directoryPath, child.Name);
                string childRelative = relativePath == "."
                    ? child.Name
                    : relativePath + "/" + child.Name;
                FileAttributes attributes = child.Attributes;
                bool childIsReparse = (attributes & FileAttributes.ReparsePoint) != 0;
                bool childIsDirectory = (attributes & FileAttributes.Directory) != 0;
                string observedKind = childIsReparse
                    ? "directory-junction"
                    : (childIsDirectory ? "directory" : "file");

                if (checkpoint != null)
                {
                    checkpoint(
                        CheckpointAfterEntryObservedBeforeOpen,
                        new PlanWalkerCheckpointEvent
                        {
                            Checkpoint = CheckpointAfterEntryObservedBeforeOpen,
                            Path = childPath,
                            RelativePath = childRelative,
                            ObservedKind = observedKind
                        });
                }

                if (!childIsReparse && childIsDirectory)
                {
                    bool childDenied;
                    VerifiedDirectoryChainGuard childGuard =
                        directoryGuard.AcquireChildDirectoryForPlan(childPath, out childDenied);
                    try
                    {
                        AddDirectoryNodeSerial(
                            childPath,
                            childRelative,
                            childGuard,
                            childDenied,
                            allowHardLinks,
                            allowInternalDirectoryJunctions,
                            junctionTargetRoot,
                            entries,
                            timings,
                            checkpoint);
                    }
                    finally
                    {
                        childGuard.Dispose();
                    }

                    continue;
                }

                entries.Add(ScanPlanLeafChild(
                    directoryPath,
                    relativePath,
                    child,
                    directoryGuard,
                    allowHardLinks,
                    allowInternalDirectoryJunctions,
                    junctionTargetRoot,
                    timings,
                    checkpoint));
            }
        }

        private static PlanTreeSnapshotEntry ScanPlanLeafChild(
            string directoryPath,
            string relativePath,
            FileSystemInfo child,
            VerifiedDirectoryChainGuard directoryGuard,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string junctionTargetRoot,
            WalkerTimings timings,
            Action<string, PlanWalkerCheckpointEvent> checkpoint)
        {
            string childPath = Path.Combine(directoryPath, child.Name);
            string childRelative = relativePath == "."
                ? child.Name
                : relativePath + "/" + child.Name;
            FileAttributes attributes = child.Attributes;
            bool childIsReparse = (attributes & FileAttributes.ReparsePoint) != 0;
            bool childIsDirectory = (attributes & FileAttributes.Directory) != 0;

            if (childIsReparse)
            {
                if (!allowInternalDirectoryJunctions || !childIsDirectory)
                {
                    throw new IOException(
                        SnapshotName + " snapshot 包含未授权 reparse point：" + childPath);
                }

                SafeTreeDeleteReparseLeafLease junctionLease = null;
                try
                {
                    long hashStart = Stopwatch.GetTimestamp();
                    junctionLease = directoryGuard.AcquireSafeTreeDeleteReparseLeafLease(childPath);
                    string junctionTarget = Path.GetFullPath(junctionLease.TargetPath);
                    if (!IsWithin(junctionTarget, junctionTargetRoot))
                    {
                        throw new IOException(
                            SnapshotName + " snapshot junction target 越界：" + childPath);
                    }

                    byte[] reparseSha256 = junctionLease.ReparseDataSha256;
                    Interlocked.Add(ref timings.HashTicks, Stopwatch.GetTimestamp() - hashStart);

                    LeafStreamSetV1 junctionStreamSet = CaptureStreamSet(childPath, timings);
                    return new PlanTreeSnapshotEntry
                    {
                        RelativePath = childRelative,
                        Kind = "directory-junction",
                        Sha256Hex = Convert.ToHexString(reparseSha256).ToLowerInvariant(),
                        VolumeSerialNumber = junctionLease.VolumeSerialNumber,
                        FileIndex = junctionLease.FileIndex,
                        LogicalBytes = 0L,
                        HashedBytes = junctionLease.ReparseDataLength,
                        StreamNames = junctionStreamSet.StreamNames,
                        NumberOfLinks = junctionStreamSet.NumberOfLinks,
                        StreamSetCaptured = true,
                        IdentityV2 = junctionStreamSet.Identity,
                        CapturedKind = CapturedKindOf(junctionStreamSet)
                    };
                }
                finally
                {
                    if (junctionLease != null)
                    {
                        junctionLease.Dispose();
                    }
                }
            }

            SafeTreeDeleteFileLease lease = directoryGuard.AcquireSafeTreeDeleteFileLease(
                childPath,
                allowHardLinks);
            try
            {
                long length = lease.InitialLength;
                string volumeSerialNumber = lease.VolumeSerialNumber;
                string fileIndex = lease.FileIndex;

                long baselineStart = Stopwatch.GetTimestamp();
                // AcquireSafeTreeDeleteFileLease already verified this handle is a regular non-reparse
                // file with exact default stream ["::$DATA"] and captured NumberOfLinks/size/lastWrite.
                LeafStreamSetV1 baseline = new LeafStreamSetV1
                {
                    Identity = FileIdentityReader.GetFileIdentityV2FromKnownInfo(
                        lease.Handle,
                        lease.InitialLength,
                        lease.InitialLastWriteFileTimeUtc),
                    StreamNames = DefaultDataStreamNames,
                    NumberOfLinks = lease.NumberOfLinks,
                    IsDirectory = false,
                    IsReparsePoint = false
                };
                Interlocked.Add(ref timings.StreamSetTicks, Stopwatch.GetTimestamp() - baselineStart);

                if (checkpoint != null)
                {
                    checkpoint(
                        CheckpointAfterFileBaselineCapturedBeforeHash,
                        new PlanWalkerCheckpointEvent
                        {
                            Checkpoint = CheckpointAfterFileBaselineCapturedBeforeHash,
                            Path = childPath,
                            RelativePath = childRelative,
                            ObservedKind = "file"
                        });
                }

                long hashStart = Stopwatch.GetTimestamp();
                byte[] sha256 = lease.ComputeSha256FromHandle();
                Interlocked.Add(ref timings.HashTicks, Stopwatch.GetTimestamp() - hashStart);

                long postStart = Stopwatch.GetTimestamp();
                LeafStreamSetV1 post = LeafStreamSetReader.CaptureLeafStreamSet(lease.Handle);
                Interlocked.Add(ref timings.StreamSetTicks, Stopwatch.GetTimestamp() - postStart);

                AssertFileLeafMetadataStable(childPath, childRelative, baseline, post);

                if (sha256 == null || sha256.Length != 32)
                {
                    throw new InvalidOperationException(
                        SnapshotName + " 必须返回 32 字节 SHA-256。");
                }

                return new PlanTreeSnapshotEntry
                {
                    RelativePath = childRelative,
                    Kind = "file",
                    Sha256Hex = Convert.ToHexString(sha256).ToLowerInvariant(),
                    VolumeSerialNumber = volumeSerialNumber,
                    FileIndex = fileIndex,
                    LogicalBytes = length,
                    HashedBytes = length,
                    StreamNames = post.StreamNames,
                    NumberOfLinks = post.NumberOfLinks,
                    StreamSetCaptured = true,
                    IdentityV2 = post.Identity,
                    CapturedKind = CapturedKindOf(post)
                };
            }
            finally
            {
                lease.Dispose();
            }
        }

        private static void AssertFileLeafMetadataStable(
            string childPath,
            string childRelative,
            LeafStreamSetV1 baseline,
            LeafStreamSetV1 post)
        {
            if (baseline == null || post == null)
            {
                throw new InvalidOperationException(
                    SnapshotName + " file leaf 捕获缺失：" + childPath);
            }
            if (!Equals(baseline.Identity, post.Identity))
            {
                throw new IOException(
                    SnapshotName + " file leaf metadata 漂移（pre/post identity）：" + childPath);
            }
            if (baseline.NumberOfLinks != post.NumberOfLinks)
            {
                throw new IOException(
                    SnapshotName + " file leaf metadata 漂移（pre/post hardlink 计数）：" + childPath);
            }
            if (!StreamNamesEqual(baseline.StreamNames, post.StreamNames))
            {
                throw new IOException(
                    SnapshotName + " file leaf metadata 漂移（pre/post 流集）：" + childRelative);
            }
        }

        private static bool StreamNamesEqual(string[] left, string[] right)
        {
            if (ReferenceEquals(left, right))
            {
                return true;
            }
            if (left == null || right == null || left.Length != right.Length)
            {
                return false;
            }
            for (int index = 0; index < left.Length; index++)
            {
                if (!string.Equals(left[index], right[index], StringComparison.Ordinal))
                {
                    return false;
                }
            }
            return true;
        }

        private static LeafStreamSetV1 CaptureStreamSet(string path, WalkerTimings timings)
        {
            long start = Stopwatch.GetTimestamp();
            LeafStreamSetV1 streamSet = LeafStreamSetReader.CaptureLeafStreamSet(path);
            Interlocked.Add(ref timings.StreamSetTicks, Stopwatch.GetTimestamp() - start);
            return streamSet;
        }

        private static string CapturedKindOf(LeafStreamSetV1 streamSet)
        {
            if (streamSet.IsReparsePoint)
            {
                return "directory-junction";
            }

            return streamSet.IsDirectory ? "directory" : "file";
        }

        private static bool IsWithin(string candidate, string parent)
        {
            string normalizedCandidate = Path.GetFullPath(candidate).TrimEnd(
                Path.DirectorySeparatorChar,
                Path.AltDirectorySeparatorChar);
            string normalizedParent = Path.GetFullPath(parent).TrimEnd(
                Path.DirectorySeparatorChar,
                Path.AltDirectorySeparatorChar);
            return string.Equals(
                    normalizedCandidate,
                    normalizedParent,
                    StringComparison.OrdinalIgnoreCase) ||
                normalizedCandidate.StartsWith(
                    normalizedParent + Path.DirectorySeparatorChar,
                    StringComparison.OrdinalIgnoreCase);
        }
    }

    public sealed class PlanDocumentWriteResult
    {
        public byte[] PlanJsonBytes { get; set; }

        public string PlanSha256 { get; set; }

        public long TotalEntries { get; set; }

        public long FileCount { get; set; }

        public long DirectoryCount { get; set; }

        public long LogicalBytes { get; set; }

        public long HashedBytes { get; set; }

        public bool HasDirectoryJunctions { get; set; }
    }

    public static class PlanDocumentWriter
    {
        private static readonly char[] InvalidFileNameChars = Path.GetInvalidFileNameChars();
        private static readonly UTF8Encoding Utf8NoBom = new UTF8Encoding(false);

        public static PlanDocumentWriteResult ValidateAndSerialize(
            PlanTreeSnapshotResult snapshot,
            string generationId,
            string createdAtUtc,
            string expiresAtUtc,
            string policyPath,
            string policySha256,
            string policyEntryId,
            string targetPath,
            string capabilityRoot,
            bool allowInternalDirectoryJunctions,
            string rootDeletionPurpose,
            FileIdentityV2 retiredEvidenceRootIdentity)
        {
            if (snapshot == null || snapshot.Entries == null)
            {
                throw new ArgumentNullException(nameof(snapshot));
            }

            List<PlanTreeSnapshotEntry> entries = snapshot.Entries;
            bool isEmptyProjectState = string.Equals(
                rootDeletionPurpose, "empty-project-state", StringComparison.Ordinal);

            long fileCount = 0L;
            long directoryCount = 0L;
            long logicalBytes = 0L;
            long hashedBytes = 0L;
            bool hasDirectoryJunctions = false;
            List<string> deniedDirs = null;
            List<string> topLevelEntries = new List<string>();

            // Pass 1: target tree policy & directory delete access (matching PS order).
            for (int i = 0; i < entries.Count; i++)
            {
                PlanTreeSnapshotEntry entry = entries[i];
                string kind = entry.Kind;
                if (string.Equals(kind, "directory-junction", StringComparison.Ordinal))
                {
                    hasDirectoryJunctions = true;
                    if (!allowInternalDirectoryJunctions)
                    {
                        throw new InvalidOperationException(
                            "safe-delete tree manifest 包含未授权的 directory junction。");
                    }
                }
                else if (string.Equals(kind, "file", StringComparison.Ordinal))
                {
                    fileCount++;
                    if (isEmptyProjectState)
                    {
                        throw new InvalidOperationException(
                            "safe-delete 空项目状态树不得包含文件。");
                    }
                }
                else if (string.Equals(kind, "directory", StringComparison.Ordinal))
                {
                    directoryCount++;
                    if (entry.DeleteAccessDenied)
                    {
                        if (deniedDirs == null)
                        {
                            deniedDirs = new List<string>();
                        }
                        deniedDirs.Add(entry.RelativePath);
                    }
                }

                logicalBytes += entry.LogicalBytes;
                hashedBytes += entry.HashedBytes;
                if (!string.Equals(entry.RelativePath, ".", StringComparison.Ordinal) &&
                    entry.RelativePath.IndexOf('/') < 0)
                {
                    topLevelEntries.Add(entry.RelativePath);
                }
            }

            if (deniedDirs != null && deniedDirs.Count > 0)
            {
                int deniedCount = deniedDirs.Count;
                int listCount = Math.Min(20, deniedCount);
                StringBuilder listed = new StringBuilder();
                for (int i = 0; i < listCount; i++)
                {
                    if (i > 0) { listed.Append('、'); }
                    listed.Append(deniedDirs[i]);
                }
                string omittedText = deniedCount > 20
                    ? "，另有 " + (deniedCount - 20).ToString(CultureInfo.InvariantCulture) + " 个未列出"
                    : string.Empty;
                throw new InvalidOperationException(
                    "safe-delete 当前进程对 " + deniedCount.ToString(CultureInfo.InvariantCulture) +
                    " 个计划目录拿不到 Purge 删除目录所需的 READ_CONTROL、WRITE_DAC 与 DELETE " +
                    "访问（ERROR_ACCESS_DENIED），Plan 在改动前拒绝：" + listed + omittedText +
                    "（相对目标路径，. 是目标本身）。目录 owner " +
                    "不是当前用户时（常见是提权进程创建的 BUILTIN\\Administrators），在提权上下文执行，或先把 owner 改回当前用户。");
            }

            // Pass 2: validate capture invariants (matching FromCaptures helpers).
            HashSet<string> seenFileIds = new HashSet<string>(StringComparer.Ordinal);
            HashSet<string> seenStreamLeaves = new HashSet<string>(StringComparer.Ordinal);
            for (int i = 0; i < entries.Count; i++)
            {
                PlanTreeSnapshotEntry entry = entries[i];
                string relativePath = entry.RelativePath;
                string kind = entry.Kind;

                if (string.Equals(kind, "file", StringComparison.Ordinal))
                {
                    if (!seenFileIds.Add(relativePath))
                    {
                        throw new InvalidOperationException(
                            "safe-delete plan fileIdentitiesV2 relativePath 重复：" + relativePath);
                    }
                    if (string.Equals(relativePath, ".", StringComparison.Ordinal))
                    {
                        throw new InvalidOperationException(
                            "fileIdentitiesV2 不得使用根目录 relativePath。");
                    }
                    AssertValidRelativePath(relativePath, "safe-delete plan fileIdentitiesV2");
                    if (entry.IdentityV2 == null ||
                        entry.IdentityV2.FileId128 == null ||
                        entry.IdentityV2.FileId128.Length != 16)
                    {
                        throw new InvalidOperationException(
                            "safe-delete plan fileIdentitiesV2 FileId128 必须是 16 字节。");
                    }
                    if (entry.IdentityV2.LastWriteTimeUtc.Kind != DateTimeKind.Utc ||
                        entry.IdentityV2.CapturedAtUtc.Kind != DateTimeKind.Utc)
                    {
                        throw new InvalidOperationException("FileIdentityV2 时间必须是 UTC。");
                    }
                }

                if (!seenStreamLeaves.Add(relativePath))
                {
                    throw new InvalidOperationException(
                        "safe-delete plan leafStreamSetV1 relativePath 重复：" + relativePath);
                }
                AssertValidRelativePath(relativePath, "safe-delete plan leafStreamSetV1");
                if (!string.Equals(entry.CapturedKind, kind, StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "safe-delete plan leafStreamSetV1 leaf kind 漂移：" + relativePath);
                }
                string[] streamNames = entry.StreamNames ?? Array.Empty<string>();
                if (string.Equals(kind, "file", StringComparison.Ordinal) &&
                    !(streamNames.Length == 1 && string.Equals(streamNames[0], "::$DATA", StringComparison.Ordinal)))
                {
                    throw new InvalidOperationException(
                        "safe-delete plan leafStreamSetV1 file leaf 不得携带命名流：" + relativePath);
                }
                if (string.Equals(kind, "directory-junction", StringComparison.Ordinal) &&
                    streamNames.Length != 0)
                {
                    throw new InvalidOperationException(
                        "safe-delete plan leafStreamSetV1 junction leaf 不得携带命名流：" + relativePath);
                }
            }

            if (retiredEvidenceRootIdentity != null)
            {
                if (retiredEvidenceRootIdentity.FileId128 == null ||
                    retiredEvidenceRootIdentity.FileId128.Length != 16)
                {
                    throw new InvalidOperationException(
                        "safe-delete plan fileIdentitiesV2 FileId128 必须是 16 字节。");
                }
                if (retiredEvidenceRootIdentity.LastWriteTimeUtc.Kind != DateTimeKind.Utc ||
                    retiredEvidenceRootIdentity.CapturedAtUtc.Kind != DateTimeKind.Utc)
                {
                    throw new InvalidOperationException("FileIdentityV2 时间必须是 UTC。");
                }
            }

            // Pass 3: serialize compact strict JSON directly using PowerShell-equivalent escaping.
            int estimatedCapacity = Math.Max(4096, entries.Count * 420);
            StringBuilder sb = new StringBuilder(estimatedCapacity);
            sb.Append("{\"artifactType\":\"env-governance.codex-safe-tree-delete-plan\",\"schemaVersion\":1,\"generationId\":");
            StatusCanonicalJson.WriteJsonString(sb, generationId);
            sb.Append(",\"createdAtUtc\":");
            StatusCanonicalJson.WriteJsonString(sb, createdAtUtc);
            sb.Append(",\"expiresAtUtc\":");
            StatusCanonicalJson.WriteJsonString(sb, expiresAtUtc);
            sb.Append(",\"policyPath\":");
            StatusCanonicalJson.WriteJsonString(sb, policyPath);
            sb.Append(",\"policySha256\":");
            StatusCanonicalJson.WriteJsonString(sb, policySha256);
            sb.Append(",\"policyEntryId\":");
            StatusCanonicalJson.WriteJsonString(sb, policyEntryId);
            sb.Append(",\"targetPath\":");
            StatusCanonicalJson.WriteJsonString(sb, targetPath);
            sb.Append(",\"capabilityRoot\":");
            StatusCanonicalJson.WriteJsonString(sb, capabilityRoot);

            // treeManifest
            sb.Append(",\"treeManifest\":{\"schemaVersion\":2,\"rootIdentity\":[");
            StatusCanonicalJson.WriteJsonString(sb, snapshot.RootVolumeSerialNumber);
            sb.Append(',');
            StatusCanonicalJson.WriteJsonString(sb, snapshot.RootFileIndex);
            sb.Append("],\"entries\":[");
            for (int i = 0; i < entries.Count; i++)
            {
                if (i > 0) { sb.Append(','); }
                PlanTreeSnapshotEntry entry = entries[i];
                sb.Append("{\"relativePath\":");
                StatusCanonicalJson.WriteJsonString(sb, entry.RelativePath);
                sb.Append(",\"kind\":");
                StatusCanonicalJson.WriteJsonString(sb, entry.Kind);
                sb.Append(",\"sha256\":");
                if (string.Equals(entry.Kind, "directory", StringComparison.Ordinal))
                {
                    sb.Append("null");
                }
                else
                {
                    StatusCanonicalJson.WriteJsonString(sb, entry.Sha256Hex);
                }
                sb.Append(",\"identity\":[");
                StatusCanonicalJson.WriteJsonString(sb, entry.VolumeSerialNumber);
                sb.Append(',');
                StatusCanonicalJson.WriteJsonString(sb, entry.FileIndex);
                sb.Append("]}");
            }
            sb.Append("]}");

            // fileIdentitiesV2
            sb.Append(",\"fileIdentitiesV2\":[");
            bool firstIdentity = true;
            for (int i = 0; i < entries.Count; i++)
            {
                PlanTreeSnapshotEntry entry = entries[i];
                if (!string.Equals(entry.Kind, "file", StringComparison.Ordinal))
                {
                    continue;
                }
                if (!firstIdentity) { sb.Append(','); }
                firstIdentity = false;
                WriteFileIdentityV2Record(sb, entry.RelativePath, entry.IdentityV2);
            }
            if (retiredEvidenceRootIdentity != null)
            {
                if (!firstIdentity) { sb.Append(','); }
                WriteFileIdentityV2Record(sb, ".", retiredEvidenceRootIdentity);
            }
            sb.Append(']');

            // leafStreamSetV1
            sb.Append(",\"leafStreamSetV1\":{\"schemaVersion\":1,\"consumptionBoundary\":{");
            sb.Append("\"apply\":\"apply-locked-preflight\",");
            sb.Append("\"purge\":\"purge-locked-preflight\",");
            sb.Append("\"streamDrift\":\"fail-closed\",");
            sb.Append("\"leafDrift\":\"fail-closed\",");
            sb.Append("\"requiresTreeManifestReverification\":\"always\"},\"leaves\":[");
            for (int i = 0; i < entries.Count; i++)
            {
                if (i > 0) { sb.Append(','); }
                PlanTreeSnapshotEntry entry = entries[i];
                sb.Append("{\"relativePath\":");
                StatusCanonicalJson.WriteJsonString(sb, entry.RelativePath);
                sb.Append(",\"kind\":");
                StatusCanonicalJson.WriteJsonString(sb, entry.Kind);
                sb.Append(",\"streamNames\":[");
                string[] streamNames = entry.StreamNames ?? Array.Empty<string>();
                for (int s = 0; s < streamNames.Length; s++)
                {
                    if (s > 0) { sb.Append(','); }
                    StatusCanonicalJson.WriteJsonString(sb, streamNames[s]);
                }
                sb.Append("],\"hardLinkCount\":");
                sb.Append(((long)entry.NumberOfLinks).ToString(CultureInfo.InvariantCulture));
                sb.Append('}');
            }
            sb.Append("]}");

            // summary
            sb.Append(",\"summary\":{\"fileCount\":");
            sb.Append(fileCount.ToString(CultureInfo.InvariantCulture));
            sb.Append(",\"directoryCount\":");
            sb.Append(directoryCount.ToString(CultureInfo.InvariantCulture));
            sb.Append(",\"topLevelEntries\":[");
            for (int i = 0; i < topLevelEntries.Count; i++)
            {
                if (i > 0) { sb.Append(','); }
                StatusCanonicalJson.WriteJsonString(sb, topLevelEntries[i]);
            }
            sb.Append("]}}");

            byte[] planBytes = Utf8NoBom.GetBytes(sb.ToString());
            string planSha256 = Convert.ToHexString(SHA256.HashData(planBytes)).ToLowerInvariant();
            return new PlanDocumentWriteResult
            {
                PlanJsonBytes = planBytes,
                PlanSha256 = planSha256,
                TotalEntries = entries.Count,
                FileCount = fileCount,
                DirectoryCount = directoryCount,
                LogicalBytes = logicalBytes,
                HashedBytes = hashedBytes,
                HasDirectoryJunctions = hasDirectoryJunctions
            };
        }

        private static void WriteFileIdentityV2Record(
            StringBuilder sb,
            string relativePath,
            FileIdentityV2 identity)
        {
            sb.Append("{\"relativePath\":");
            StatusCanonicalJson.WriteJsonString(sb, relativePath);
            sb.Append(",\"volumeSerialNumber\":");
            sb.Append(identity.VolumeSerialNumber.ToString(CultureInfo.InvariantCulture));
            sb.Append(",\"fileId128\":");
            StatusCanonicalJson.WriteJsonString(sb, Convert.ToBase64String(identity.FileId128));
            sb.Append(",\"fileSize\":");
            sb.Append(identity.FileSize.ToString(CultureInfo.InvariantCulture));
            sb.Append(",\"lastWriteTimeUtc\":");
            StatusCanonicalJson.WriteJsonString(
                sb,
                new DateTimeOffset(identity.LastWriteTimeUtc).ToString("o", CultureInfo.InvariantCulture));
            sb.Append(",\"capturedAtUtc\":");
            StatusCanonicalJson.WriteJsonString(
                sb,
                new DateTimeOffset(identity.CapturedAtUtc).ToString("o", CultureInfo.InvariantCulture));
            sb.Append('}');
        }

        private static void AssertValidRelativePath(string relativePath, string scope)
        {
            if (string.Equals(relativePath, ".", StringComparison.Ordinal))
            {
                return;
            }
            if (string.IsNullOrWhiteSpace(relativePath) ||
                relativePath.StartsWith("/", StringComparison.Ordinal) ||
                relativePath.EndsWith("/", StringComparison.Ordinal) ||
                relativePath.IndexOf('\\') >= 0 ||
                relativePath.IndexOf(':') >= 0)
            {
                throw new InvalidOperationException(scope + " relativePath 非法。");
            }
            string[] segments = relativePath.Split('/');
            for (int i = 0; i < segments.Length; i++)
            {
                string segment = segments[i];
                if (string.IsNullOrWhiteSpace(segment) ||
                    string.Equals(segment, ".", StringComparison.Ordinal) ||
                    string.Equals(segment, "..", StringComparison.Ordinal) ||
                    segment.IndexOfAny(InvalidFileNameChars) >= 0 ||
                    segment.EndsWith(" ", StringComparison.Ordinal) ||
                    segment.EndsWith(".", StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(scope + " relativePath 含不安全路径段。");
                }
            }
        }
    }
}
