using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.ExceptionServices;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using CodexHookGovernance;
using Microsoft.Win32.SafeHandles;

namespace CodexSafeTreeDelete
{
    public static class StrictJsonValidator
    {
        private struct PathSegment
        {
            public string Property;
            public int Index;
        }

        public static void AssertStrictJsonText(string jsonText)
        {
            if (jsonText == null)
            {
                throw new ArgumentNullException(nameof(jsonText));
            }

            JsonDocumentOptions options = new JsonDocumentOptions
            {
                AllowTrailingCommas = false,
                CommentHandling = JsonCommentHandling.Disallow,
                MaxDepth = 128
            };

            JsonDocument document;
            try
            {
                document = JsonDocument.Parse(jsonText, options);
            }
            catch (JsonException ex)
            {
                throw new InvalidOperationException("严格 JSON 词法校验失败：" + ex.Message);
            }

            try
            {
                List<PathSegment> pathStack = new List<PathSegment>(16);
                Stack<HashSet<string>> setPool = new Stack<HashSet<string>>(16);
                WalkUniqueProperties(document.RootElement, pathStack, setPool);
            }
            finally
            {
                document.Dispose();
            }
        }

        private static void WalkUniqueProperties(
            JsonElement element,
            List<PathSegment> pathStack,
            Stack<HashSet<string>> setPool)
        {
            if (element.ValueKind == JsonValueKind.Object)
            {
                HashSet<string> seen = setPool.Count > 0
                    ? setPool.Pop()
                    : new HashSet<string>(StringComparer.Ordinal);
                try
                {
                    foreach (JsonProperty property in element.EnumerateObject())
                    {
                        string propertyName = property.Name;
                        if (!seen.Add(propertyName))
                        {
                            throw new InvalidOperationException(
                                "重复 JSON 属性：" + FormatDuplicatePath(pathStack, propertyName));
                        }

                        JsonValueKind valueKind = property.Value.ValueKind;
                        if (valueKind == JsonValueKind.Object || valueKind == JsonValueKind.Array)
                        {
                            pathStack.Add(new PathSegment { Property = propertyName });
                            WalkUniqueProperties(property.Value, pathStack, setPool);
                            pathStack.RemoveAt(pathStack.Count - 1);
                        }
                    }
                }
                finally
                {
                    seen.Clear();
                    setPool.Push(seen);
                }
            }
            else if (element.ValueKind == JsonValueKind.Array)
            {
                int index = 0;
                foreach (JsonElement item in element.EnumerateArray())
                {
                    JsonValueKind itemKind = item.ValueKind;
                    if (itemKind == JsonValueKind.Object || itemKind == JsonValueKind.Array)
                    {
                        pathStack.Add(new PathSegment { Property = null, Index = index });
                        WalkUniqueProperties(item, pathStack, setPool);
                        pathStack.RemoveAt(pathStack.Count - 1);
                    }
                    index++;
                }
            }
        }

        private static string FormatDuplicatePath(List<PathSegment> pathStack, string duplicateProperty)
        {
            StringBuilder sb = new StringBuilder("$");
            for (int i = 0; i < pathStack.Count; i++)
            {
                PathSegment seg = pathStack[i];
                if (seg.Property != null)
                {
                    sb.Append('.');
                    sb.Append(seg.Property);
                }
                else
                {
                    sb.Append('[');
                    sb.Append(seg.Index.ToString(CultureInfo.InvariantCulture));
                    sb.Append(']');
                }
            }
            sb.Append('.');
            sb.Append(duplicateProperty);
            return sb.ToString();
        }
    }

    public sealed class ApplyTreeSnapshotEntry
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
    }

    public sealed class ApplyTreeSnapshotResult
    {
        public string RootVolumeSerialNumber { get; set; }

        public string RootFileIndex { get; set; }

        public List<ApplyTreeSnapshotEntry> Entries { get; set; }
    }

    public sealed class ApplySessionHashCoordinator
    {
        private const uint GenericRead = 0x80000000;
        private const uint FileWriteAttributes = 0x0100;
        private const uint DeleteAccess = 0x00010000;
        private const uint OpenExisting = 3;
        private const uint FileAttributeNormal = 0x00000080;
        private const uint FileFlagOpenReparsePoint = 0x00200000;

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern SafeFileHandle CreateFileW(
            string fileName,
            uint desiredAccess,
            FileShare shareMode,
            IntPtr securityAttributes,
            uint creationDisposition,
            uint flagsAndAttributes,
            IntPtr templateFile);

        private readonly Dictionary<string, FileIdentityV2> expectedIdentities;
        private readonly SessionHashCache sessionCache;
        private readonly bool reuseEnabled;

        public ApplySessionHashCoordinator(
            Dictionary<string, FileIdentityV2> expectedIdentities,
            SessionHashCache sessionCache,
            bool reuseEnabled)
        {
            this.expectedIdentities = expectedIdentities
                ?? throw new ArgumentNullException(nameof(expectedIdentities));
            this.sessionCache = sessionCache
                ?? throw new ArgumentNullException(nameof(sessionCache));
            this.reuseEnabled = reuseEnabled;
        }

        public bool TryReuseFile(
            string literalPath,
            string relativePath,
            bool allowHardLinks,
            out byte[] sha256,
            out string volumeSerialNumber,
            out string fileIndex,
            out long length,
            out LeafStreamSetV1 streamSet)
        {
            return TryReuseFile(
                literalPath,
                relativePath,
                allowHardLinks,
                true,
                out sha256,
                out volumeSerialNumber,
                out fileIndex,
                out length,
                out streamSet);
        }

        private static readonly string[] DefaultDataStreamNames = new string[] { "::$DATA" };

        internal bool TryReuseFile(
            string literalPath,
            string relativePath,
            bool allowHardLinks,
            bool captureStreamSet,
            out byte[] sha256,
            out string volumeSerialNumber,
            out string fileIndex,
            out long length,
            out LeafStreamSetV1 streamSet)
        {
            sha256 = null;
            volumeSerialNumber = null;
            fileIndex = null;
            length = 0L;
            streamSet = null;
            if (!reuseEnabled || sessionCache.Count == 0)
            {
                return false;
            }

            FileIdentityV2 expected = RequireExpected(relativePath);
            SafeFileHandle handle = OpenLeaseEquivalent(literalPath);
            try
            {
                string verifiedVol;
                string verifiedIdx;
                uint numberOfLinks;
                long fileSize;
                long lastWriteFt;
                VerifiedDirectoryChainGuard.VerifySafeTreeDeleteFileWithInfo(
                    handle,
                    literalPath,
                    allowHardLinks,
                    out verifiedVol,
                    out verifiedIdx,
                    out numberOfLinks,
                    out fileSize,
                    out lastWriteFt);
                FileIdentityV2 current = FileIdentityReader.GetFileIdentityV2FromKnownInfo(
                    handle,
                    fileSize,
                    lastWriteFt);
                if (current != expected)
                {
                    throw WrapIdentityMismatch(relativePath, expected, current);
                }

                byte[] cached;
                if (!sessionCache.TryGet(current, out cached))
                {
                    return false;
                }

                volumeSerialNumber = verifiedVol;
                fileIndex = verifiedIdx;
                length = current.FileSize;
                sha256 = cached;
                if (captureStreamSet)
                {
                    // VerifySafeTreeDeleteFileWithInfo already verified exact single default stream ["::$DATA"]
                    // on this FileShare.Read handle denying write/delete.
                    streamSet = new LeafStreamSetV1
                    {
                        Identity = current,
                        StreamNames = DefaultDataStreamNames,
                        NumberOfLinks = numberOfLinks,
                        IsDirectory = false,
                        IsReparsePoint = false
                    };
                }
                return true;
            }
            finally
            {
                handle.Dispose();
            }
        }

        public byte[] HashFromLease(
            string relativePath,
            SafeTreeDeleteFileLease lease)
        {
            FileIdentityV2 ignored;
            return HashFromLeaseInternal(relativePath, lease, out ignored);
        }

        internal byte[] HashFromLeaseInternal(
            string relativePath,
            SafeTreeDeleteFileLease lease,
            out FileIdentityV2 currentIdentity)
        {
            if (lease == null)
            {
                throw new ArgumentNullException(nameof(lease));
            }

            FileIdentityV2 expected = RequireExpected(relativePath);
            FileIdentityV2 current = FileIdentityReader.GetFileIdentityV2FromKnownInfo(
                lease.Handle,
                lease.InitialLength,
                lease.InitialLastWriteFileTimeUtc);
            if (current != expected)
            {
                throw WrapIdentityMismatch(relativePath, expected, current);
            }

            currentIdentity = current;
            byte[] cached;
            if (reuseEnabled && sessionCache.TryGet(current, out cached))
            {
                return cached;
            }

            byte[] hash = lease.ComputeSha256FromHandle();
            if (reuseEnabled)
            {
                sessionCache.Set(current, hash);
            }

            return hash;
        }

        private FileIdentityV2 RequireExpected(string relativePath)
        {
            FileIdentityV2 expected;
            if (!expectedIdentities.TryGetValue(relativePath, out expected) || expected == null)
            {
                throw new InvalidOperationException(
                    "safe-delete apply fileIdentitiesV2 缺少：" + relativePath);
            }

            return expected;
        }

        private static InvalidOperationException WrapIdentityMismatch(
            string relativePath,
            FileIdentityV2 expected,
            FileIdentityV2 actual)
        {
            return new InvalidOperationException(
                "safe-delete apply IdentityMismatch：" + relativePath,
                new IdentityMismatchException(expected, actual));
        }

        private static SafeFileHandle OpenLeaseEquivalent(string literalPath)
        {
            string fullPath = Path.GetFullPath(literalPath);
            SafeFileHandle handle = CreateFileW(
                ToExtendedPath(fullPath),
                GenericRead | FileWriteAttributes | DeleteAccess,
                FileShare.Read,
                IntPtr.Zero,
                OpenExisting,
                FileAttributeNormal | FileFlagOpenReparsePoint,
                IntPtr.Zero);
            if (handle.IsInvalid)
            {
                int error = Marshal.GetLastWin32Error();
                handle.Dispose();
                throw new Win32Exception(
                    error,
                    "Unable to open the file for Apply hash-reuse identity verification.");
            }

            return handle;
        }

        private static string ToExtendedPath(string path)
        {
            if (path.StartsWith(@"\\?\", StringComparison.Ordinal))
            {
                return path;
            }

            if (path.StartsWith(@"\\", StringComparison.Ordinal))
            {
                return @"\\?\UNC\" + path.Substring(2);
            }

            return @"\\?\" + path;
        }
    }

    public static class ApplyTreeSnapshotBuilder
    {
        private static readonly string[] DefaultDataStreamArrayStatic = new string[] { "::$DATA" };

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

        public static ApplyTreeSnapshotResult Build(
            string path,
            string capabilityRoot,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string internalDirectoryJunctionTargetRoot,
            ApplySessionHashCoordinator coordinator)
        {
            return Build(
                path,
                capabilityRoot,
                allowHardLinks,
                allowInternalDirectoryJunctions,
                internalDirectoryJunctionTargetRoot,
                coordinator,
                true);
        }

        public static ApplyTreeSnapshotResult Build(
            string path,
            string capabilityRoot,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string internalDirectoryJunctionTargetRoot,
            ApplySessionHashCoordinator coordinator,
            bool captureStreamSets)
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

            if (coordinator == null)
            {
                throw new ArgumentNullException(nameof(coordinator));
            }

            if (allowInternalDirectoryJunctions &&
                string.IsNullOrWhiteSpace(internalDirectoryJunctionTargetRoot))
            {
                throw new InvalidOperationException(
                    "safe-delete apply snapshot 允许内部 junction 时必须提供 target root。");
            }

            string fullPath = Path.GetFullPath(path);
            string capabilityRootPath = Path.GetFullPath(capabilityRoot);
            string junctionTargetRoot = allowInternalDirectoryJunctions
                ? Path.GetFullPath(internalDirectoryJunctionTargetRoot)
                : null;

            int maxWorkers = Math.Min(16, Math.Max(2, Environment.ProcessorCount));
            using (ParallelWalkContext walkContext = new ParallelWalkContext(maxWorkers))
            {
                VerifiedDirectoryChainGuard rootGuard = VerifiedDirectoryChainGuard.Acquire(
                    capabilityRootPath,
                    fullPath,
                    false);
                try
                {
                    List<ApplyTreeSnapshotEntry> entries = ScanDirectoryNode(
                        fullPath,
                        ".",
                        rootGuard,
                        allowHardLinks,
                        allowInternalDirectoryJunctions,
                        junctionTargetRoot,
                        coordinator,
                        captureStreamSets,
                        walkContext);
                    return new ApplyTreeSnapshotResult
                    {
                        RootVolumeSerialNumber = rootGuard.VolumeSerialNumber,
                        RootFileIndex = rootGuard.FileIndex,
                        Entries = entries
                    };
                }
                finally
                {
                    rootGuard.Dispose();
                }
            }
        }

        private static List<ApplyTreeSnapshotEntry> ScanDirectoryNode(
            string directoryPath,
            string relativePath,
            VerifiedDirectoryChainGuard directoryGuard,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string junctionTargetRoot,
            ApplySessionHashCoordinator coordinator,
            bool captureStreamSets,
            ParallelWalkContext walkContext)
        {
            if (walkContext.Cancel.IsCancellationRequested)
            {
                return new List<ApplyTreeSnapshotEntry>(0);
            }

            DirectoryInfo directoryInfo = new DirectoryInfo(directoryPath);
            if (!directoryInfo.Exists ||
                (directoryInfo.Attributes & FileAttributes.ReparsePoint) != 0 ||
                (directoryInfo.Attributes & FileAttributes.Directory) == 0)
            {
                throw new IOException(
                    "safe-delete apply snapshot 遇到非安全普通目录：" + directoryPath);
            }

            SafeTreeDeleteDirectoryStreamSet directoryStreamSet = captureStreamSets
                ? directoryGuard.CaptureSafeTreeDeleteDirectoryStreamSet()
                : null;

            ApplyTreeSnapshotEntry directoryEntry = new ApplyTreeSnapshotEntry
            {
                RelativePath = relativePath,
                Kind = "directory",
                Sha256Hex = null,
                VolumeSerialNumber = directoryGuard.VolumeSerialNumber,
                FileIndex = directoryGuard.FileIndex,
                LogicalBytes = 0L,
                HashedBytes = 0L,
                StreamNames = directoryStreamSet == null ? null : directoryStreamSet.StreamNames,
                NumberOfLinks = directoryStreamSet == null ? 0u : directoryStreamSet.NumberOfLinks,
                StreamSetCaptured = directoryStreamSet != null,
                IdentityV2 = null
            };

            FileSystemInfo[] children = directoryInfo.GetFileSystemInfos();
            if (children.Length == 0)
            {
                return new List<ApplyTreeSnapshotEntry>(1) { directoryEntry };
            }

            List<FileSystemInfo> sortedChildren = children
                .OrderBy(child => child.Name, StringComparer.CurrentCultureIgnoreCase)
                .ToList();

            int childCount = sortedChildren.Count;
            List<ApplyTreeSnapshotEntry>[] subtreeResults = new List<ApplyTreeSnapshotEntry>[childCount];
            ApplyTreeSnapshotEntry[] leafResults = new ApplyTreeSnapshotEntry[childCount];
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
                                ScanSubdirEntry(
                                    idx,
                                    directoryPath,
                                    relativePath,
                                    sortedChildren,
                                    directoryGuard,
                                    allowHardLinks,
                                    allowInternalDirectoryJunctions,
                                    junctionTargetRoot,
                                    coordinator,
                                    captureStreamSets,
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
                        ScanSubdirEntry(
                            idx,
                            directoryPath,
                            relativePath,
                            sortedChildren,
                            directoryGuard,
                            allowHardLinks,
                            allowInternalDirectoryJunctions,
                            junctionTargetRoot,
                            coordinator,
                            captureStreamSets,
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
                                        ScanSubdirEntry(
                                            dirIndices[pos],
                                            directoryPath,
                                            relativePath,
                                            sortedChildren,
                                            directoryGuard,
                                            allowHardLinks,
                                            allowInternalDirectoryJunctions,
                                            junctionTargetRoot,
                                            coordinator,
                                            captureStreamSets,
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
                        ScanSubdirEntry(
                            dirIndices[pos],
                            directoryPath,
                            relativePath,
                            sortedChildren,
                            directoryGuard,
                            allowHardLinks,
                            allowInternalDirectoryJunctions,
                            junctionTargetRoot,
                            coordinator,
                            captureStreamSets,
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
                                    coordinator,
                                    captureStreamSets,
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
                        coordinator,
                        captureStreamSets,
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
                            leafResults[idx] = ScanLeafChild(
                                directoryPath,
                                relativePath,
                                sortedChildren[idx],
                                directoryGuard,
                                allowHardLinks,
                                allowInternalDirectoryJunctions,
                                junctionTargetRoot,
                                coordinator,
                                captureStreamSets);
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

            List<ApplyTreeSnapshotEntry> merged = new List<ApplyTreeSnapshotEntry>(totalCount);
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

        private static void ScanSubdirEntry(
            int idx,
            string directoryPath,
            string relativePath,
            List<FileSystemInfo> sortedChildren,
            VerifiedDirectoryChainGuard directoryGuard,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string junctionTargetRoot,
            ApplySessionHashCoordinator coordinator,
            bool captureStreamSets,
            ParallelWalkContext walkContext,
            List<ApplyTreeSnapshotEntry>[] subtreeResults,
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
                VerifiedDirectoryChainGuard childGuard =
                    directoryGuard.AcquireChildDirectory(childPath);
                try
                {
                    subtreeResults[idx] = ScanDirectoryNode(
                        childPath,
                        childRelative,
                        childGuard,
                        allowHardLinks,
                        allowInternalDirectoryJunctions,
                        junctionTargetRoot,
                        coordinator,
                        captureStreamSets,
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
            ApplySessionHashCoordinator coordinator,
            bool captureStreamSets,
            ParallelWalkContext walkContext,
            ApplyTreeSnapshotEntry[] leafResults,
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
                    leafResults[idx] = ScanLeafChild(
                        directoryPath,
                        relativePath,
                        sortedChildren[idx],
                        directoryGuard,
                        allowHardLinks,
                        allowInternalDirectoryJunctions,
                        junctionTargetRoot,
                        coordinator,
                        captureStreamSets);
                }
                catch (Exception ex)
                {
                    childErrors[idx] = ex;
                    walkContext.Cancel.Cancel();
                    return;
                }
            }
        }

        private static ApplyTreeSnapshotEntry ScanLeafChild(
            string directoryPath,
            string relativePath,
            FileSystemInfo child,
            VerifiedDirectoryChainGuard directoryGuard,
            bool allowHardLinks,
            bool allowInternalDirectoryJunctions,
            string junctionTargetRoot,
            ApplySessionHashCoordinator coordinator,
            bool captureStreamSets)
        {
            string childPath = Path.Combine(directoryPath, child.Name);
            string childRelative = relativePath == "."
                ? child.Name
                : relativePath + "/" + child.Name;
            FileAttributes attributes = child.Attributes;

            if ((attributes & FileAttributes.ReparsePoint) != 0)
            {
                if (!allowInternalDirectoryJunctions ||
                    (attributes & FileAttributes.Directory) == 0)
                {
                    throw new IOException(
                        "safe-delete apply snapshot 包含未授权 reparse point：" + childPath);
                }

                SafeTreeDeleteReparseLeafLease junctionLease = null;
                try
                {
                    junctionLease = directoryGuard.AcquireSafeTreeDeleteReparseLeafLease(childPath);
                    string junctionTarget = Path.GetFullPath(junctionLease.TargetPath);
                    if (!IsWithin(junctionTarget, junctionTargetRoot))
                    {
                        throw new IOException(
                            "safe-delete apply snapshot junction target 越界：" + childPath);
                    }

                    return new ApplyTreeSnapshotEntry
                    {
                        RelativePath = childRelative,
                        Kind = "directory-junction",
                        Sha256Hex = Convert.ToHexString(junctionLease.ReparseDataSha256)
                            .ToLowerInvariant(),
                        VolumeSerialNumber = junctionLease.VolumeSerialNumber,
                        FileIndex = junctionLease.FileIndex,
                        LogicalBytes = 0L,
                        HashedBytes = junctionLease.ReparseDataLength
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

            byte[] sha256;
            string volumeSerialNumber;
            string fileIndex;
            long length;
            long hashedBytes;
            LeafStreamSetV1 streamSet = null;
            if (coordinator.TryReuseFile(
                childPath,
                childRelative,
                allowHardLinks,
                captureStreamSets,
                out sha256,
                out volumeSerialNumber,
                out fileIndex,
                out length,
                out streamSet))
            {
                hashedBytes = 0L;
            }
            else
            {
                SafeTreeDeleteFileLease lease = directoryGuard.AcquireSafeTreeDeleteFileLease(
                    childPath,
                    allowHardLinks);
                try
                {
                    length = lease.InitialLength;
                    volumeSerialNumber = lease.VolumeSerialNumber;
                    fileIndex = lease.FileIndex;
                    FileIdentityV2 currentIdentity;
                    sha256 = coordinator.HashFromLeaseInternal(childRelative, lease, out currentIdentity);
                    hashedBytes = length;
                    if (captureStreamSets)
                    {
                        streamSet = new LeafStreamSetV1
                        {
                            Identity = currentIdentity,
                            StreamNames = DefaultDataStreamArrayStatic,
                            NumberOfLinks = lease.NumberOfLinks,
                            IsDirectory = false,
                            IsReparsePoint = false
                        };
                    }
                }
                finally
                {
                    lease.Dispose();
                }
            }

            if (sha256 == null || sha256.Length != 32)
            {
                throw new InvalidOperationException(
                    "safe-delete apply snapshot 必须返回 32 字节 SHA-256。");
            }

            return new ApplyTreeSnapshotEntry
            {
                RelativePath = childRelative,
                Kind = "file",
                Sha256Hex = Convert.ToHexString(sha256).ToLowerInvariant(),
                VolumeSerialNumber = volumeSerialNumber,
                FileIndex = fileIndex,
                LogicalBytes = length,
                HashedBytes = hashedBytes,
                StreamNames = streamSet == null ? null : streamSet.StreamNames,
                NumberOfLinks = streamSet == null ? 0u : streamSet.NumberOfLinks,
                StreamSetCaptured = streamSet != null,
                IdentityV2 = streamSet == null ? null : streamSet.Identity
            };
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

    public sealed class ParsedPlanEntry
    {
        public string RelativePath { get; set; }

        public string Kind { get; set; }

        public string Sha256Hex { get; set; }

        public string VolumeSerialNumber { get; set; }

        public string FileIndex { get; set; }

        public string[] StreamNames { get; set; }

        public long HardLinkCount { get; set; }

        public FileIdentityV2 IdentityV2 { get; set; }
    }

    public sealed class ParsedPlanDocument
    {
        public string PlanSha256 { get; set; }

        public long PlanByteLength { get; set; }

        public string GenerationId { get; set; }

        public string CreatedAtUtc { get; set; }

        public string ExpiresAtUtc { get; set; }

        public string PolicyPath { get; set; }

        public string PolicySha256 { get; set; }

        public string PolicyEntryId { get; set; }

        public string TargetPath { get; set; }

        public string CapabilityRoot { get; set; }

        public int TreeManifestSchemaVersion { get; set; }

        public string RootVolumeSerialNumber { get; set; }

        public string RootFileIndex { get; set; }

        public string TreeManifestSha256 { get; set; }

        public ParsedPlanEntry[] Entries { get; set; }

        public Dictionary<string, ParsedPlanEntry> EntriesByPath { get; set; }

        public Dictionary<string, FileIdentityV2> FileIdentitiesByPath { get; set; }

        public FileIdentityV2 RootDirectoryIdentityV2 { get; set; }

        public int FileCount { get; set; }

        public int DirectoryCount { get; set; }

        public bool HasDirectoryJunctions { get; set; }
    }

    public static class PlanDocumentReader
    {
        private static readonly char[] InvalidFileNameChars = Path.GetInvalidFileNameChars();
        private static readonly UTF8Encoding StrictUtf8 = new UTF8Encoding(false, true);
        private static readonly Regex NamedStreamRegex = new Regex(
            "^:[^:]+:\\$DATA$", RegexOptions.Compiled);

        private static readonly string[] DefaultDataStreamArray = new string[] { "::$DATA" };

        public static bool TryParseApprovedPlan(
            byte[] planUtf8Bytes,
            string expectedPlanSha256,
            bool allowExpiredPlan,
            out ParsedPlanDocument parsed)
        {
            parsed = null;
            if (planUtf8Bytes == null || !IsLowerHex(expectedPlanSha256, 64))
            {
                return false;
            }

            string actualSha = Convert.ToHexString(SHA256.HashData(planUtf8Bytes)).ToLowerInvariant();
            if (!string.Equals(actualSha, expectedPlanSha256, StringComparison.Ordinal))
            {
                return false;
            }

            bool hasBom = planUtf8Bytes.Length >= 3 &&
                planUtf8Bytes[0] == 0xEF &&
                planUtf8Bytes[1] == 0xBB &&
                planUtf8Bytes[2] == 0xBF;
            ReadOnlyMemory<byte> utf8Slice = hasBom
                ? new ReadOnlyMemory<byte>(planUtf8Bytes, 3, planUtf8Bytes.Length - 3)
                : new ReadOnlyMemory<byte>(planUtf8Bytes);

            JsonDocumentOptions options = new JsonDocumentOptions
            {
                AllowTrailingCommas = false,
                CommentHandling = JsonCommentHandling.Disallow,
                MaxDepth = 128
            };

            JsonDocument document;
            try
            {
                document = JsonDocument.Parse(utf8Slice, options);
            }
            catch
            {
                return false;
            }

            try
            {
                JsonElement root = document.RootElement;
                if (root.ValueKind != JsonValueKind.Object)
                {
                    return false;
                }

                // Require all 14 standard properties with bitmask duplicate rejection (exact set, case-sensitive).
                JsonElement artifactTypeEl = default, schemaVersionEl = default, generationIdEl = default;
                JsonElement createdAtEl = default, expiresAtEl = default, policyPathEl = default;
                JsonElement policyShaEl = default, policyEntryIdEl = default, targetPathEl = default;
                JsonElement capRootEl = default, treeManifestEl = default, fileIdsEl = default;
                JsonElement streamSetEl = default, summaryEl = default;
                int rootMask = 0;
                foreach (JsonProperty p in root.EnumerateObject())
                {
                    int bit;
                    switch (p.Name)
                    {
                        case "artifactType": bit = 1 << 0; artifactTypeEl = p.Value; break;
                        case "schemaVersion": bit = 1 << 1; schemaVersionEl = p.Value; break;
                        case "generationId": bit = 1 << 2; generationIdEl = p.Value; break;
                        case "createdAtUtc": bit = 1 << 3; createdAtEl = p.Value; break;
                        case "expiresAtUtc": bit = 1 << 4; expiresAtEl = p.Value; break;
                        case "policyPath": bit = 1 << 5; policyPathEl = p.Value; break;
                        case "policySha256": bit = 1 << 6; policyShaEl = p.Value; break;
                        case "policyEntryId": bit = 1 << 7; policyEntryIdEl = p.Value; break;
                        case "targetPath": bit = 1 << 8; targetPathEl = p.Value; break;
                        case "capabilityRoot": bit = 1 << 9; capRootEl = p.Value; break;
                        case "treeManifest": bit = 1 << 10; treeManifestEl = p.Value; break;
                        case "fileIdentitiesV2": bit = 1 << 11; fileIdsEl = p.Value; break;
                        case "leafStreamSetV1": bit = 1 << 12; streamSetEl = p.Value; break;
                        case "summary": bit = 1 << 13; summaryEl = p.Value; break;
                        default: return false;
                    }
                    if ((rootMask & bit) != 0) { return false; }
                    rootMask |= bit;
                }
                if (rootMask != ((1 << 14) - 1))
                {
                    return false;
                }
                if (summaryEl.ValueKind != JsonValueKind.Object || !VerifyUniquePropertiesOnly(summaryEl))
                {
                    return false;
                }

                if (artifactTypeEl.ValueKind != JsonValueKind.String ||
                    !string.Equals(artifactTypeEl.GetString(), "env-governance.codex-safe-tree-delete-plan", StringComparison.Ordinal))
                {
                    return false;
                }
                long planSchema;
                if (schemaVersionEl.ValueKind != JsonValueKind.Number ||
                    !schemaVersionEl.TryGetInt64(out planSchema) || planSchema != 1L)
                {
                    return false;
                }
                string generationId = GetNonEmptyString(generationIdEl);
                Guid parsedGuid;
                if (generationId == null || !Guid.TryParseExact(generationId, "D", out parsedGuid))
                {
                    return false;
                }
                string createdAtUtc = GetNonEmptyString(createdAtEl);
                string expiresAtUtc = GetNonEmptyString(expiresAtEl);
                DateTimeOffset createdDt, expiresDt;
                if (createdAtUtc == null || expiresAtUtc == null ||
                    !DateTimeOffset.TryParseExact(createdAtUtc, "o", CultureInfo.InvariantCulture, DateTimeStyles.RoundtripKind, out createdDt) ||
                    !DateTimeOffset.TryParseExact(expiresAtUtc, "o", CultureInfo.InvariantCulture, DateTimeStyles.RoundtripKind, out expiresDt))
                {
                    return false;
                }
                if (!allowExpiredPlan && expiresDt <= DateTimeOffset.UtcNow)
                {
                    return false;
                }

                string policyPath = GetNonEmptyString(policyPathEl);
                string policySha256 = GetNonEmptyString(policyShaEl);
                string policyEntryId = GetNonEmptyString(policyEntryIdEl);
                string targetPath = GetNonEmptyString(targetPathEl);
                string capabilityRoot = GetNonEmptyString(capRootEl);
                if (policyPath == null || policySha256 == null || policyEntryId == null ||
                    targetPath == null || capabilityRoot == null || summaryEl.ValueKind != JsonValueKind.Object)
                {
                    return false;
                }

                // Parse & validate treeManifest (strict canonical property order for exact SHA parity).
                if (treeManifestEl.ValueKind != JsonValueKind.Object)
                {
                    return false;
                }
                JsonElement tmSchemaEl = default, tmRootIdEl = default, tmEntriesEl = default;
                int tmPropIdx = 0;
                foreach (JsonProperty p in treeManifestEl.EnumerateObject())
                {
                    if (tmPropIdx == 0 && p.Name == "schemaVersion") { tmSchemaEl = p.Value; }
                    else if (tmPropIdx == 1 && p.Name == "rootIdentity") { tmRootIdEl = p.Value; }
                    else if (tmPropIdx == 2 && p.Name == "entries") { tmEntriesEl = p.Value; }
                    else { return false; }
                    tmPropIdx++;
                }
                if (tmPropIdx != 3)
                {
                    return false;
                }
                long tmSchema;
                if (tmSchemaEl.ValueKind != JsonValueKind.Number ||
                    !tmSchemaEl.TryGetInt64(out tmSchema) || (tmSchema != 1L && tmSchema != 2L))
                {
                    return false;
                }
                string rootVol, rootIdx;
                if (!TryReadIdentityPair(tmRootIdEl, out rootVol, out rootIdx))
                {
                    return false;
                }
                if (tmEntriesEl.ValueKind != JsonValueKind.Array)
                {
                    return false;
                }

                int entryCount = tmEntriesEl.GetArrayLength();
                ParsedPlanEntry[] entries = new ParsedPlanEntry[entryCount];
                Dictionary<string, ParsedPlanEntry> entriesByPathCI =
                    new Dictionary<string, ParsedPlanEntry>(entryCount, StringComparer.OrdinalIgnoreCase);
                Dictionary<string, ParsedPlanEntry> entriesByPathOrdinal =
                    new Dictionary<string, ParsedPlanEntry>(entryCount, StringComparer.Ordinal);
                HashSet<string> plannedFiles = new HashSet<string>(StringComparer.Ordinal);
                int fileCount = 0;
                int dirCount = 0;
                bool hasJunctions = false;

                StringBuilder manifestSb = new StringBuilder(Math.Max(1024, entryCount * 160));
                manifestSb.Append("{\"schemaVersion\":");
                manifestSb.Append(tmSchema.ToString(CultureInfo.InvariantCulture));
                manifestSb.Append(",\"rootIdentity\":[");
                StatusCanonicalJson.WriteJsonString(manifestSb, rootVol);
                manifestSb.Append(',');
                StatusCanonicalJson.WriteJsonString(manifestSb, rootIdx);
                manifestSb.Append("],\"entries\":[");

                int ei = 0;
                foreach (JsonElement entryEl in tmEntriesEl.EnumerateArray())
                {
                    if (entryEl.ValueKind != JsonValueKind.Object)
                    {
                        return false;
                    }
                    JsonElement relEl = default, kindEl = default, shaEl = default, idEl = default;
                    int epIdx = 0;
                    foreach (JsonProperty p in entryEl.EnumerateObject())
                    {
                        if (epIdx == 0 && p.Name == "relativePath") { relEl = p.Value; }
                        else if (epIdx == 1 && p.Name == "kind") { kindEl = p.Value; }
                        else if (epIdx == 2 && p.Name == "sha256") { shaEl = p.Value; }
                        else if (epIdx == 3 && p.Name == "identity") { idEl = p.Value; }
                        else { return false; }
                        epIdx++;
                    }
                    if (epIdx != 4)
                    {
                        return false;
                    }
                    string relPath = GetNonEmptyString(relEl);
                    string kind = GetNonEmptyString(kindEl);
                    if (relPath == null || kind == null || !IsValidRelativePath(relPath))
                    {
                        return false;
                    }
                    string shaHex = null;
                    if (string.Equals(kind, "directory", StringComparison.Ordinal))
                    {
                        if (shaEl.ValueKind != JsonValueKind.Null) { return false; }
                        dirCount++;
                    }
                    else if (string.Equals(kind, "file", StringComparison.Ordinal))
                    {
                        shaHex = GetNonEmptyString(shaEl);
                        if (!IsLowerHex(shaHex, 64)) { return false; }
                        fileCount++;
                        plannedFiles.Add(relPath);
                    }
                    else if (tmSchema == 2L && string.Equals(kind, "directory-junction", StringComparison.Ordinal))
                    {
                        shaHex = GetNonEmptyString(shaEl);
                        if (!IsLowerHex(shaHex, 64)) { return false; }
                        hasJunctions = true;
                    }
                    else
                    {
                        return false;
                    }

                    string vol, fidx;
                    if (!TryReadIdentityPair(idEl, out vol, out fidx))
                    {
                        return false;
                    }

                    ParsedPlanEntry parsedEntry = new ParsedPlanEntry
                    {
                        RelativePath = relPath,
                        Kind = kind,
                        Sha256Hex = shaHex,
                        VolumeSerialNumber = vol,
                        FileIndex = fidx
                    };
                    if (!entriesByPathCI.TryAdd(relPath, parsedEntry))
                    {
                        return false;
                    }
                    entriesByPathOrdinal.Add(relPath, parsedEntry);
                    entries[ei] = parsedEntry;

                    if (ei > 0) { manifestSb.Append(','); }
                    manifestSb.Append("{\"relativePath\":");
                    StatusCanonicalJson.WriteJsonString(manifestSb, relPath);
                    manifestSb.Append(",\"kind\":");
                    StatusCanonicalJson.WriteJsonString(manifestSb, kind);
                    manifestSb.Append(",\"sha256\":");
                    if (shaHex == null) { manifestSb.Append("null"); }
                    else { StatusCanonicalJson.WriteJsonString(manifestSb, shaHex); }
                    manifestSb.Append(",\"identity\":[");
                    StatusCanonicalJson.WriteJsonString(manifestSb, vol);
                    manifestSb.Append(',');
                    StatusCanonicalJson.WriteJsonString(manifestSb, fidx);
                    manifestSb.Append("]}");
                    ei++;
                }
                manifestSb.Append("]}");

                // Validate root entry & parent directory closure.
                ParsedPlanEntry rootEntry;
                if (!entriesByPathCI.TryGetValue(".", out rootEntry) ||
                    !string.Equals(rootEntry.Kind, "directory", StringComparison.Ordinal) ||
                    !string.Equals(rootEntry.VolumeSerialNumber, rootVol, StringComparison.Ordinal) ||
                    !string.Equals(rootEntry.FileIndex, rootIdx, StringComparison.Ordinal))
                {
                    return false;
                }
                for (int i = 0; i < entries.Length; i++)
                {
                    string rp = entries[i].RelativePath;
                    if (string.Equals(rp, ".", StringComparison.Ordinal)) { continue; }
                    int lastSlash = rp.LastIndexOf('/');
                    string parent = lastSlash < 0 ? "." : rp.Substring(0, lastSlash);
                    ParsedPlanEntry parentEntry;
                    if (!entriesByPathCI.TryGetValue(parent, out parentEntry) ||
                        !string.Equals(parentEntry.Kind, "directory", StringComparison.Ordinal))
                    {
                        return false;
                    }
                }

                string treeManifestSha256 = StatusCanonicalJson.HashUtf8(manifestSb.ToString());

                // Parse & validate fileIdentitiesV2.
                if (fileIdsEl.ValueKind != JsonValueKind.Array)
                {
                    return false;
                }
                Dictionary<string, FileIdentityV2> fileIdentitiesByPath =
                    new Dictionary<string, FileIdentityV2>(fileCount, StringComparer.Ordinal);
                FileIdentityV2 rootDirIdentityV2 = null;
                foreach (JsonElement fidEl in fileIdsEl.EnumerateArray())
                {
                    if (fidEl.ValueKind != JsonValueKind.Object) { return false; }
                    JsonElement rRel = default, rVol = default, rId128 = default;
                    JsonElement rSize = default, rWrite = default, rCap = default;
                    int fpMask = 0;
                    foreach (JsonProperty p in fidEl.EnumerateObject())
                    {
                        int bit;
                        switch (p.Name)
                        {
                            case "relativePath": bit = 1 << 0; rRel = p.Value; break;
                            case "volumeSerialNumber": bit = 1 << 1; rVol = p.Value; break;
                            case "fileId128": bit = 1 << 2; rId128 = p.Value; break;
                            case "fileSize": bit = 1 << 3; rSize = p.Value; break;
                            case "lastWriteTimeUtc": bit = 1 << 4; rWrite = p.Value; break;
                            case "capturedAtUtc": bit = 1 << 5; rCap = p.Value; break;
                            default: return false;
                        }
                        if ((fpMask & bit) != 0) { return false; }
                        fpMask |= bit;
                    }
                    if (fpMask != ((1 << 6) - 1)) { return false; }
                    string relPath = GetNonEmptyString(rRel);
                    if (relPath == null || !IsValidRelativePath(relPath)) { return false; }
                    ulong volSerial;
                    if (rVol.ValueKind != JsonValueKind.Number || !rVol.TryGetUInt64(out volSerial)) { return false; }
                    string id128B64 = GetNonEmptyString(rId128);
                    if (id128B64 == null) { return false; }
                    byte[] id128;
                    try { id128 = Convert.FromBase64String(id128B64); }
                    catch { return false; }
                    if (id128 == null || id128.Length != 16) { return false; }
                    long fileSize;
                    if (rSize.ValueKind != JsonValueKind.Number || !rSize.TryGetInt64(out fileSize) || fileSize < 0L)
                    {
                        return false;
                    }
                    string lastWriteText = GetNonEmptyString(rWrite);
                    string capturedText = GetNonEmptyString(rCap);
                    DateTimeOffset lastWriteDto, capturedDto;
                    if (lastWriteText == null || capturedText == null ||
                        !DateTimeOffset.TryParseExact(lastWriteText, "o", CultureInfo.InvariantCulture, DateTimeStyles.RoundtripKind, out lastWriteDto) ||
                        !DateTimeOffset.TryParseExact(capturedText, "o", CultureInfo.InvariantCulture, DateTimeStyles.RoundtripKind, out capturedDto))
                    {
                        return false;
                    }
                    FileIdentityV2 identityV2 = new FileIdentityV2
                    {
                        VolumeSerialNumber = volSerial,
                        FileId128 = id128,
                        FileSize = fileSize,
                        LastWriteTimeUtc = lastWriteDto.UtcDateTime,
                        CapturedAtUtc = capturedDto.UtcDateTime
                    };
                    if (string.Equals(relPath, ".", StringComparison.Ordinal))
                    {
                        if (rootDirIdentityV2 != null) { return false; }
                        rootDirIdentityV2 = identityV2;
                    }
                    else
                    {
                        if (!plannedFiles.Contains(relPath) || !fileIdentitiesByPath.TryAdd(relPath, identityV2))
                        {
                            return false;
                        }
                        entriesByPathOrdinal[relPath].IdentityV2 = identityV2;
                    }
                }
                if (fileIdentitiesByPath.Count != plannedFiles.Count)
                {
                    return false;
                }

                // Parse & validate leafStreamSetV1.
                if (streamSetEl.ValueKind != JsonValueKind.Object) { return false; }
                JsonElement ssSchemaEl = default, ssBoundaryEl = default, ssLeavesEl = default;
                int ssMask = 0;
                foreach (JsonProperty p in streamSetEl.EnumerateObject())
                {
                    int bit;
                    switch (p.Name)
                    {
                        case "schemaVersion": bit = 1 << 0; ssSchemaEl = p.Value; break;
                        case "consumptionBoundary": bit = 1 << 1; ssBoundaryEl = p.Value; break;
                        case "leaves": bit = 1 << 2; ssLeavesEl = p.Value; break;
                        default: return false;
                    }
                    if ((ssMask & bit) != 0) { return false; }
                    ssMask |= bit;
                }
                long ssSchema;
                if (ssMask != ((1 << 3) - 1) || ssSchemaEl.ValueKind != JsonValueKind.Number ||
                    !ssSchemaEl.TryGetInt64(out ssSchema) || ssSchema != 1L ||
                    ssBoundaryEl.ValueKind != JsonValueKind.Object ||
                    ssLeavesEl.ValueKind != JsonValueKind.Array)
                {
                    return false;
                }
                int bMask = 0;
                foreach (JsonProperty p in ssBoundaryEl.EnumerateObject())
                {
                    string val = GetNonEmptyString(p.Value);
                    int bit;
                    if (p.Name == "apply" && val == "apply-locked-preflight") { bit = 1 << 0; }
                    else if (p.Name == "purge" && val == "purge-locked-preflight") { bit = 1 << 1; }
                    else if (p.Name == "streamDrift" && val == "fail-closed") { bit = 1 << 2; }
                    else if (p.Name == "leafDrift" && val == "fail-closed") { bit = 1 << 3; }
                    else if (p.Name == "requiresTreeManifestReverification" && val == "always") { bit = 1 << 4; }
                    else { return false; }
                    if ((bMask & bit) != 0) { return false; }
                    bMask |= bit;
                }
                if (bMask != ((1 << 5) - 1)) { return false; }

                int leafCount = ssLeavesEl.GetArrayLength();
                if (leafCount != entries.Length) { return false; }
                HashSet<string> seenLeaves = new HashSet<string>(leafCount, StringComparer.Ordinal);
                foreach (JsonElement leafEl in ssLeavesEl.EnumerateArray())
                {
                    if (leafEl.ValueKind != JsonValueKind.Object) { return false; }
                    JsonElement lRel = default, lKind = default, lStreams = default, lLinks = default;
                    int lpMask = 0;
                    foreach (JsonProperty p in leafEl.EnumerateObject())
                    {
                        int bit;
                        switch (p.Name)
                        {
                            case "relativePath": bit = 1 << 0; lRel = p.Value; break;
                            case "kind": bit = 1 << 1; lKind = p.Value; break;
                            case "streamNames": bit = 1 << 2; lStreams = p.Value; break;
                            case "hardLinkCount": bit = 1 << 3; lLinks = p.Value; break;
                            default: return false;
                        }
                        if ((lpMask & bit) != 0) { return false; }
                        lpMask |= bit;
                    }
                    if (lpMask != ((1 << 4) - 1)) { return false; }
                    string relPath = GetNonEmptyString(lRel);
                    string kind = GetNonEmptyString(lKind);
                    if (relPath == null || kind == null || !IsValidRelativePath(relPath) ||
                        !seenLeaves.Add(relPath))
                    {
                        return false;
                    }
                    ParsedPlanEntry matchedEntry;
                    if (!entriesByPathOrdinal.TryGetValue(relPath, out matchedEntry) ||
                        !string.Equals(matchedEntry.Kind, kind, StringComparison.Ordinal))
                    {
                        return false;
                    }
                    if (lStreams.ValueKind != JsonValueKind.Array) { return false; }
                    int sCount = lStreams.GetArrayLength();
                    string[] streamNames;
                    if (sCount == 0)
                    {
                        streamNames = Array.Empty<string>();
                    }
                    else if (sCount == 1)
                    {
                        string onlyStream = null;
                        foreach (JsonElement sEl in lStreams.EnumerateArray())
                        {
                            onlyStream = GetNonEmptyString(sEl);
                        }
                        if (onlyStream == null ||
                            (!string.Equals(onlyStream, "::$DATA", StringComparison.Ordinal) &&
                             !NamedStreamRegex.IsMatch(onlyStream)))
                        {
                            return false;
                        }
                        streamNames = string.Equals(onlyStream, "::$DATA", StringComparison.Ordinal)
                            ? DefaultDataStreamArray
                            : new string[] { onlyStream };
                    }
                    else
                    {
                        streamNames = new string[sCount];
                        HashSet<string> streamDedup = new HashSet<string>(StringComparer.Ordinal);
                        int si = 0;
                        foreach (JsonElement sEl in lStreams.EnumerateArray())
                        {
                            string sName = GetNonEmptyString(sEl);
                            if (sName == null ||
                                (!string.Equals(sName, "::$DATA", StringComparison.Ordinal) &&
                                 !NamedStreamRegex.IsMatch(sName)))
                            {
                                return false;
                            }
                            if (!streamDedup.Add(sName))
                            {
                                return false;
                            }
                            streamNames[si++] = sName;
                        }
                    }
                    if (string.Equals(kind, "file", StringComparison.Ordinal) &&
                        !(streamNames.Length == 1 && string.Equals(streamNames[0], "::$DATA", StringComparison.Ordinal)))
                    {
                        return false;
                    }
                    if (string.Equals(kind, "directory-junction", StringComparison.Ordinal) &&
                        streamNames.Length != 0)
                    {
                        return false;
                    }
                    long hardLinks;
                    if (lLinks.ValueKind != JsonValueKind.Number || !lLinks.TryGetInt64(out hardLinks) || hardLinks < 1L)
                    {
                        return false;
                    }
                    matchedEntry.StreamNames = streamNames;
                    matchedEntry.HardLinkCount = hardLinks;
                }
                if (seenLeaves.Count != entries.Length) { return false; }

                parsed = new ParsedPlanDocument
                {
                    PlanSha256 = actualSha,
                    PlanByteLength = planUtf8Bytes.Length,
                    GenerationId = generationId,
                    CreatedAtUtc = createdAtUtc,
                    ExpiresAtUtc = expiresAtUtc,
                    PolicyPath = policyPath,
                    PolicySha256 = policySha256,
                    PolicyEntryId = policyEntryId,
                    TargetPath = targetPath,
                    CapabilityRoot = capabilityRoot,
                    TreeManifestSchemaVersion = (int)tmSchema,
                    RootVolumeSerialNumber = rootVol,
                    RootFileIndex = rootIdx,
                    TreeManifestSha256 = treeManifestSha256,
                    Entries = entries,
                    EntriesByPath = entriesByPathOrdinal,
                    FileIdentitiesByPath = fileIdentitiesByPath,
                    RootDirectoryIdentityV2 = rootDirIdentityV2,
                    FileCount = fileCount,
                    DirectoryCount = dirCount,
                    HasDirectoryJunctions = hasJunctions
                };
                return true;
            }
            finally
            {
                document.Dispose();
            }
        }

        private static bool VerifyUniquePropertiesOnly(JsonElement root)
        {
            Stack<HashSet<string>> setPool = new Stack<HashSet<string>>(16);
            return WalkUnique(root, setPool);
        }

        private static bool WalkUnique(JsonElement element, Stack<HashSet<string>> setPool)
        {
            if (element.ValueKind == JsonValueKind.Object)
            {
                HashSet<string> seen = setPool.Count > 0
                    ? setPool.Pop()
                    : new HashSet<string>(StringComparer.Ordinal);
                try
                {
                    foreach (JsonProperty prop in element.EnumerateObject())
                    {
                        if (!seen.Add(prop.Name))
                        {
                            return false;
                        }
                        JsonValueKind vk = prop.Value.ValueKind;
                        if (vk == JsonValueKind.Object || vk == JsonValueKind.Array)
                        {
                            if (!WalkUnique(prop.Value, setPool))
                            {
                                return false;
                            }
                        }
                    }
                }
                finally
                {
                    seen.Clear();
                    setPool.Push(seen);
                }
            }
            else if (element.ValueKind == JsonValueKind.Array)
            {
                foreach (JsonElement item in element.EnumerateArray())
                {
                    JsonValueKind vk = item.ValueKind;
                    if (vk == JsonValueKind.Object || vk == JsonValueKind.Array)
                    {
                        if (!WalkUnique(item, setPool))
                        {
                            return false;
                        }
                    }
                }
            }
            return true;
        }

        private static string GetNonEmptyString(JsonElement el)
        {
            if (el.ValueKind != JsonValueKind.String) { return null; }
            string s = el.GetString();
            return string.IsNullOrWhiteSpace(s) ? null : s;
        }

        private static bool TryReadIdentityPair(JsonElement el, out string volume, out string fileIndex)
        {
            volume = null;
            fileIndex = null;
            if (el.ValueKind != JsonValueKind.Array || el.GetArrayLength() != 2) { return false; }
            int idx = 0;
            foreach (JsonElement item in el.EnumerateArray())
            {
                string val = GetNonEmptyString(item);
                if (idx == 0) { volume = val; }
                else { fileIndex = val; }
                idx++;
            }
            return IsLowerHex(volume, 8) && IsLowerHex(fileIndex, 16);
        }

        private static bool IsLowerHex(string value, int expectedLength)
        {
            if (value == null || value.Length != expectedLength) { return false; }
            for (int i = 0; i < value.Length; i++)
            {
                char c = value[i];
                if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f')))
                {
                    return false;
                }
            }
            return true;
        }

        private static bool IsValidRelativePath(string relativePath)
        {
            if (string.Equals(relativePath, ".", StringComparison.Ordinal)) { return true; }
            if (string.IsNullOrWhiteSpace(relativePath) ||
                relativePath.StartsWith("/", StringComparison.Ordinal) ||
                relativePath.EndsWith("/", StringComparison.Ordinal) ||
                relativePath.IndexOf('\\') >= 0 ||
                relativePath.IndexOf(':') >= 0)
            {
                return false;
            }
            string[] segments = relativePath.Split('/');
            for (int i = 0; i < segments.Length; i++)
            {
                string seg = segments[i];
                if (string.IsNullOrWhiteSpace(seg) ||
                    seg == "." || seg == ".." ||
                    seg.IndexOfAny(InvalidFileNameChars) >= 0 ||
                    seg.EndsWith(" ", StringComparison.Ordinal) ||
                    seg.EndsWith(".", StringComparison.Ordinal))
                {
                    return false;
                }
            }
            return true;
        }
    }

    public sealed class ApplySnapshotVerificationSummary
    {
        public long TotalEntries { get; set; }

        public long LogicalBytes { get; set; }

        public long HashedBytes { get; set; }

        public string TreeManifestSha256 { get; set; }
    }

    public static class ApplyTreeSnapshotVerifier
    {
        public static ApplySnapshotVerificationSummary VerifySnapshotAgainstPlan(
            ApplyTreeSnapshotResult snapshot,
            ParsedPlanDocument plan,
            string treePath,
            bool allowInternalDirectoryJunctions,
            bool allowMissingPlannedLeaves,
            bool verifyLiveStreamSet,
            string phase,
            string driftMessage)
        {
            if (snapshot == null || snapshot.Entries == null)
            {
                throw new ArgumentNullException(nameof(snapshot));
            }
            if (plan == null)
            {
                throw new ArgumentNullException(nameof(plan));
            }

            List<ApplyTreeSnapshotEntry> entries = snapshot.Entries;
            long logicalBytes = 0L;
            long hashedBytes = 0L;

            StringBuilder manifestSb = allowMissingPlannedLeaves
                ? null
                : new StringBuilder(Math.Max(1024, entries.Count * 160));
            if (manifestSb != null)
            {
                manifestSb.Append("{\"schemaVersion\":2,\"rootIdentity\":[");
                StatusCanonicalJson.WriteJsonString(manifestSb, snapshot.RootVolumeSerialNumber);
                manifestSb.Append(',');
                StatusCanonicalJson.WriteJsonString(manifestSb, snapshot.RootFileIndex);
                manifestSb.Append("],\"entries\":[");
            }

            for (int i = 0; i < entries.Count; i++)
            {
                ApplyTreeSnapshotEntry e = entries[i];
                logicalBytes += e.LogicalBytes;
                hashedBytes += e.HashedBytes;
                if (!allowInternalDirectoryJunctions &&
                    string.Equals(e.Kind, "directory-junction", StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "safe-delete tree manifest 包含未授权的 directory junction。");
                }

                if (manifestSb != null)
                {
                    if (i > 0) { manifestSb.Append(','); }
                    manifestSb.Append("{\"relativePath\":");
                    StatusCanonicalJson.WriteJsonString(manifestSb, e.RelativePath);
                    manifestSb.Append(",\"kind\":");
                    StatusCanonicalJson.WriteJsonString(manifestSb, e.Kind);
                    manifestSb.Append(",\"sha256\":");
                    if (string.Equals(e.Kind, "directory", StringComparison.Ordinal))
                    {
                        manifestSb.Append("null");
                    }
                    else
                    {
                        StatusCanonicalJson.WriteJsonString(manifestSb, e.Sha256Hex);
                    }
                    manifestSb.Append(",\"identity\":[");
                    StatusCanonicalJson.WriteJsonString(manifestSb, e.VolumeSerialNumber);
                    manifestSb.Append(',');
                    StatusCanonicalJson.WriteJsonString(manifestSb, e.FileIndex);
                    manifestSb.Append("]}");
                }
            }

            string liveManifestSha = null;
            if (manifestSb != null)
            {
                manifestSb.Append("]}");
                liveManifestSha = StatusCanonicalJson.HashUtf8(manifestSb.ToString());
                if (!string.Equals(liveManifestSha, plan.TreeManifestSha256, StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(driftMessage);
                }
            }
            else
            {
                // Partial purge resume: verify root identity and every surviving live entry against plan.
                if (!string.Equals(snapshot.RootVolumeSerialNumber, plan.RootVolumeSerialNumber, StringComparison.Ordinal) ||
                    !string.Equals(snapshot.RootFileIndex, plan.RootFileIndex, StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "CODEX_HOOK_DIRECTORY_TREE_IDENTITY_DRIFT: safe-delete purge resume root 身份漂移。");
                }
                for (int i = 0; i < entries.Count; i++)
                {
                    ApplyTreeSnapshotEntry e = entries[i];
                    ParsedPlanEntry planned;
                    if (!plan.EntriesByPath.TryGetValue(e.RelativePath, out planned) ||
                        !string.Equals(planned.Kind, e.Kind, StringComparison.Ordinal) ||
                        !string.Equals(planned.Sha256Hex, e.Sha256Hex, StringComparison.Ordinal))
                    {
                        throw new InvalidOperationException("safe-delete purge resume tree manifest 漂移。");
                    }
                    if (!string.Equals(planned.VolumeSerialNumber, e.VolumeSerialNumber, StringComparison.Ordinal) ||
                        !string.Equals(planned.FileIndex, e.FileIndex, StringComparison.Ordinal))
                    {
                        throw new InvalidOperationException(
                            "CODEX_HOOK_DIRECTORY_TREE_IDENTITY_DRIFT: safe-delete purge resume " +
                            e.RelativePath + " 身份漂移。");
                    }
                }
            }

            if (verifyLiveStreamSet)
            {
                string scope = "safe-delete " + phase + " locked preflight leafStreamSetV1";
                HashSet<string> livePaths = allowMissingPlannedLeaves
                    ? null
                    : new HashSet<string>(entries.Count, StringComparer.Ordinal);
                for (int i = 0; i < entries.Count; i++)
                {
                    ApplyTreeSnapshotEntry e = entries[i];
                    ParsedPlanEntry planned;
                    if (!plan.EntriesByPath.TryGetValue(e.RelativePath, out planned))
                    {
                        throw new InvalidOperationException(scope + " 计划外 leaf 漂移：" + e.RelativePath);
                    }
                    if (!string.Equals(planned.Kind, e.Kind, StringComparison.Ordinal))
                    {
                        throw new InvalidOperationException(scope + " leaf kind 漂移：" + e.RelativePath);
                    }
                    if (livePaths != null)
                    {
                        livePaths.Add(e.RelativePath);
                    }

                    string[] liveStreams;
                    long liveHardLinks;
                    string capturedKind;
                    FileIdentityV2 unamortizedIdentity = null;
                    bool usedAmortized = e.StreamSetCaptured;
                    if (usedAmortized)
                    {
                        liveStreams = e.StreamNames ?? Array.Empty<string>();
                        liveHardLinks = (long)e.NumberOfLinks;
                        capturedKind = e.Kind;
                    }
                    else
                    {
                        string absPath = string.Equals(e.RelativePath, ".", StringComparison.Ordinal)
                            ? treePath
                            : Path.Combine(treePath, e.RelativePath.Replace('/', '\\'));
                        LeafStreamSetV1 liveCapture = LeafStreamSetReader.CaptureLeafStreamSet(absPath);
                        liveStreams = liveCapture.StreamNames ?? Array.Empty<string>();
                        liveHardLinks = (long)liveCapture.NumberOfLinks;
                        capturedKind = liveCapture.IsReparsePoint
                            ? "directory-junction"
                            : (liveCapture.IsDirectory ? "directory" : "file");
                        unamortizedIdentity = liveCapture.Identity;
                    }

                    if (!string.Equals(capturedKind, planned.Kind, StringComparison.Ordinal))
                    {
                        throw new InvalidOperationException(scope + " leaf kind 漂移：" + e.RelativePath);
                    }
                    if (!StreamsEqual(liveStreams, planned.StreamNames))
                    {
                        throw new InvalidOperationException(scope + " stream 漂移：" + e.RelativePath);
                    }
                    if (string.Equals(planned.Kind, "file", StringComparison.Ordinal))
                    {
                        if (liveHardLinks != planned.HardLinkCount)
                        {
                            throw new InvalidOperationException(scope + " leaf hardlink 计数漂移：" + e.RelativePath);
                        }
                        if (!usedAmortized && !Equals(unamortizedIdentity, planned.IdentityV2))
                        {
                            throw new InvalidOperationException(scope + " leaf FileIdentityV2 identity 漂移：" + e.RelativePath);
                        }
                    }
                }
                if (!allowMissingPlannedLeaves && livePaths.Count != plan.Entries.Length)
                {
                    for (int i = 0; i < plan.Entries.Length; i++)
                    {
                        if (!livePaths.Contains(plan.Entries[i].RelativePath))
                        {
                            throw new InvalidOperationException(
                                scope + " leaf 缺失漂移：" + plan.Entries[i].RelativePath);
                        }
                    }
                }
            }

            return new ApplySnapshotVerificationSummary
            {
                TotalEntries = entries.Count,
                LogicalBytes = logicalBytes,
                HashedBytes = hashedBytes,
                TreeManifestSha256 = liveManifestSha
            };
        }

        public static Dictionary<string, HostSafetyParallelPurgeLeafSpec> BuildParallelPurgeLeafSpecs(
            ParsedPlanDocument plan,
            ApplyTreeSnapshotResult liveSnapshotIfResuming,
            string quarantinePath)
        {
            string trimmedRoot = quarantinePath.TrimEnd('\\');
            Dictionary<string, HostSafetyParallelPurgeLeafSpec> specs =
                new Dictionary<string, HostSafetyParallelPurgeLeafSpec>(StringComparer.OrdinalIgnoreCase);

            if (liveSnapshotIfResuming != null)
            {
                List<ApplyTreeSnapshotEntry> liveEntries = liveSnapshotIfResuming.Entries;
                for (int i = 0; i < liveEntries.Count; i++)
                {
                    ApplyTreeSnapshotEntry e = liveEntries[i];
                    if (!string.Equals(e.Kind, "file", StringComparison.Ordinal)) { continue; }
                    FileIdentityV2 expected;
                    if (!plan.FileIdentitiesByPath.TryGetValue(e.RelativePath, out expected) || expected == null)
                    {
                        throw new InvalidOperationException(
                            "safe-delete parallel purge fileIdentitiesV2 缺少：" + e.RelativePath);
                    }
                    string literalPath = trimmedRoot + "\\" + e.RelativePath.Replace('/', '\\');
                    specs.Add(literalPath, new HostSafetyParallelPurgeLeafSpec
                    {
                        LiteralPath = literalPath,
                        RelativePath = e.RelativePath,
                        Identity = expected,
                        VolumeSerialNumber = e.VolumeSerialNumber,
                        FileIndex = e.FileIndex,
                        Sha256Hex = e.Sha256Hex
                    });
                }
            }
            else
            {
                ParsedPlanEntry[] planEntries = plan.Entries;
                for (int i = 0; i < planEntries.Length; i++)
                {
                    ParsedPlanEntry e = planEntries[i];
                    if (!string.Equals(e.Kind, "file", StringComparison.Ordinal)) { continue; }
                    string literalPath = trimmedRoot + "\\" + e.RelativePath.Replace('/', '\\');
                    specs.Add(literalPath, new HostSafetyParallelPurgeLeafSpec
                    {
                        LiteralPath = literalPath,
                        RelativePath = e.RelativePath,
                        Identity = e.IdentityV2,
                        VolumeSerialNumber = e.VolumeSerialNumber,
                        FileIndex = e.FileIndex,
                        Sha256Hex = e.Sha256Hex
                    });
                }
            }
            return specs;
        }

        public static List<HostSafetyParallelPurgeDirectorySpec> BuildParallelPurgeDirectorySpecs(
            ParsedPlanDocument plan,
            ApplyTreeSnapshotResult liveSnapshotIfResuming,
            string quarantinePath)
        {
            string trimmedRoot = quarantinePath.TrimEnd('\\');
            List<HostSafetyParallelPurgeDirectorySpec> specs = new List<HostSafetyParallelPurgeDirectorySpec>();

            if (liveSnapshotIfResuming != null)
            {
                List<ApplyTreeSnapshotEntry> liveEntries = liveSnapshotIfResuming.Entries;
                for (int i = 0; i < liveEntries.Count; i++)
                {
                    ApplyTreeSnapshotEntry e = liveEntries[i];
                    if (!string.Equals(e.Kind, "directory", StringComparison.Ordinal) ||
                        string.Equals(e.RelativePath, ".", StringComparison.Ordinal))
                    {
                        continue;
                    }
                    specs.Add(new HostSafetyParallelPurgeDirectorySpec
                    {
                        LiteralPath = trimmedRoot + "\\" + e.RelativePath.Replace('/', '\\'),
                        RelativePath = e.RelativePath,
                        VolumeSerialNumber = e.VolumeSerialNumber,
                        FileIndex = e.FileIndex
                    });
                }
            }
            else
            {
                ParsedPlanEntry[] planEntries = plan.Entries;
                for (int i = 0; i < planEntries.Length; i++)
                {
                    ParsedPlanEntry e = planEntries[i];
                    if (!string.Equals(e.Kind, "directory", StringComparison.Ordinal) ||
                        string.Equals(e.RelativePath, ".", StringComparison.Ordinal))
                    {
                        continue;
                    }
                    specs.Add(new HostSafetyParallelPurgeDirectorySpec
                    {
                        LiteralPath = trimmedRoot + "\\" + e.RelativePath.Replace('/', '\\'),
                        RelativePath = e.RelativePath,
                        VolumeSerialNumber = e.VolumeSerialNumber,
                        FileIndex = e.FileIndex
                    });
                }
            }
            return specs;
        }

        public static void DeleteRemainingEmptyDirectories(
            string quarantinePath,
            string quarantineCapabilityRoot,
            List<HostSafetyParallelPurgeDirectorySpec> directorySpecs)
        {
            if (directorySpecs == null || directorySpecs.Count == 0)
            {
                return;
            }

            List<HostSafetyParallelPurgeDirectorySpec> remaining = null;
            for (int i = 0; i < directorySpecs.Count; i++)
            {
                if (Directory.Exists(directorySpecs[i].LiteralPath))
                {
                    if (remaining == null)
                    {
                        remaining = new List<HostSafetyParallelPurgeDirectorySpec>();
                    }
                    remaining.Add(directorySpecs[i]);
                }
            }
            if (remaining == null || remaining.Count == 0)
            {
                return;
            }

            remaining.Sort((left, right) => right.RelativePath.Length.CompareTo(left.RelativePath.Length));
            for (int i = 0; i < remaining.Count; i++)
            {
                HostSafetyParallelPurgeDirectorySpec spec = remaining[i];
                if (!Directory.Exists(spec.LiteralPath))
                {
                    continue;
                }
                VerifiedDirectoryChainGuard guard = VerifiedDirectoryChainGuard.AcquireForEmptyDelete(
                    quarantineCapabilityRoot,
                    spec.LiteralPath);
                bool deleted = false;
                try
                {
                    if (!string.Equals(guard.VolumeSerialNumber, spec.VolumeSerialNumber, StringComparison.OrdinalIgnoreCase) ||
                        !string.Equals(guard.FileIndex, spec.FileIndex, StringComparison.OrdinalIgnoreCase))
                    {
                        throw new InvalidOperationException(
                            "CODEX_HOOK_DIRECTORY_TREE_IDENTITY_DRIFT: safe-delete parallel purge empty directory identity 身份漂移。");
                    }
                    guard.DeleteEmptyDirectory();
                    deleted = true;
                }
                finally
                {
                    if (!deleted)
                    {
                        guard.Dispose();
                    }
                }
            }
        }

        private static bool StreamsEqual(string[] left, string[] right)
        {
            if (ReferenceEquals(left, right)) { return true; }
            int lLen = left == null ? 0 : left.Length;
            int rLen = right == null ? 0 : right.Length;
            if (lLen != rLen) { return false; }
            for (int i = 0; i < lLen; i++)
            {
                if (!string.Equals(left[i], right[i], StringComparison.Ordinal)) { return false; }
            }
            return true;
        }
    }

    public sealed class LeafDispositionWriteResult
    {
        public byte[] JsonBytes { get; set; }

        public string Sha256Hex { get; set; }
    }

    public static class LeafDispositionDocumentWriter
    {
        private static readonly UTF8Encoding Utf8NoBom = new UTF8Encoding(false);

        public static LeafDispositionWriteResult BuildFromParallelPurge(
            ParsedPlanDocument plan,
            string generationId,
            string planSha256,
            string transactionPath,
            string quarantinePath,
            string purgingTransactionUpdatedAtUtc,
            IReadOnlyList<string> deletedRelativePaths,
            ApplyTreeSnapshotResult preflightLiveSnapshot,
            string absentLeafEvidence)
        {
            if (plan == null) { throw new ArgumentNullException(nameof(plan)); }
            if (preflightLiveSnapshot == null) { throw new ArgumentNullException(nameof(preflightLiveSnapshot)); }

            HashSet<string> deletedSet = new HashSet<string>(
                deletedRelativePaths == null ? 0 : deletedRelativePaths.Count,
                StringComparer.Ordinal);
            if (deletedRelativePaths != null)
            {
                for (int i = 0; i < deletedRelativePaths.Count; i++)
                {
                    string rp = deletedRelativePaths[i];
                    if (!deletedSet.Add(rp))
                    {
                        throw new InvalidOperationException(
                            "safe-delete leaf disposition 删除回调重复：" + rp);
                    }
                    ParsedPlanEntry planned;
                    if (!plan.EntriesByPath.TryGetValue(rp, out planned))
                    {
                        throw new InvalidOperationException(
                            "safe-delete leaf disposition 删除回调越出计划 leaf：" + rp);
                    }
                    if (!string.Equals(planned.Kind, "file", StringComparison.Ordinal))
                    {
                        throw new InvalidOperationException(
                            "safe-delete leaf disposition 删除回调 kind 漂移：" + rp);
                    }
                }
            }

            HashSet<string> preflightLiveSet = new HashSet<string>(
                preflightLiveSnapshot.Entries.Count,
                StringComparer.Ordinal);
            for (int i = 0; i < preflightLiveSnapshot.Entries.Count; i++)
            {
                preflightLiveSet.Add(preflightLiveSnapshot.Entries[i].RelativePath);
            }

            string evidence = string.IsNullOrEmpty(absentLeafEvidence)
                ? "purging-subset-resume"
                : absentLeafEvidence;

            StringBuilder sb = new StringBuilder(Math.Max(2048, plan.FileCount * 140));
            sb.Append("{\"artifactType\":\"env-governance.codex-safe-tree-delete-leaf-dispositions\",\"schemaVersion\":1,\"generationId\":");
            StatusCanonicalJson.WriteJsonString(sb, generationId);
            sb.Append(",\"planSha256\":");
            StatusCanonicalJson.WriteJsonString(sb, planSha256);
            sb.Append(",\"transactionPath\":");
            StatusCanonicalJson.WriteJsonString(sb, transactionPath);
            sb.Append(",\"quarantinePath\":");
            StatusCanonicalJson.WriteJsonString(sb, quarantinePath);
            sb.Append(",\"purgingTransactionUpdatedAtUtc\":");
            StatusCanonicalJson.WriteJsonString(sb, purgingTransactionUpdatedAtUtc);
            sb.Append(",\"streamSetSource\":\"plan.leafStreamSetV1\",\"liveFreeze\":\"target-mutex-and-per-leaf-exclusive-lease\",\"leaves\":[");

            long plannedLeaves = 0L;
            long deletedCount = 0L;
            long absentCount = 0L;
            bool first = true;
            for (int i = 0; i < plan.Entries.Length; i++)
            {
                ParsedPlanEntry leaf = plan.Entries[i];
                if (!string.Equals(leaf.Kind, "file", StringComparison.Ordinal) &&
                    !string.Equals(leaf.Kind, "directory-junction", StringComparison.Ordinal))
                {
                    continue;
                }

                string disposition;
                string rowEvidence;
                if (deletedSet.Contains(leaf.RelativePath))
                {
                    disposition = "deleted";
                    rowEvidence = "exclusive-lease-reverification";
                    deletedCount++;
                }
                else if (!preflightLiveSet.Contains(leaf.RelativePath))
                {
                    disposition = "absent-at-purge-resume";
                    rowEvidence = evidence;
                    absentCount++;
                }
                else
                {
                    throw new InvalidOperationException(
                        "safe-delete leaf disposition 无法证明最终状态：" + leaf.RelativePath +
                        " 既未在本轮删除也不缺席。");
                }

                plannedLeaves++;
                if (!first) { sb.Append(','); }
                first = false;
                sb.Append("{\"relativePath\":");
                StatusCanonicalJson.WriteJsonString(sb, leaf.RelativePath);
                sb.Append(",\"kind\":");
                StatusCanonicalJson.WriteJsonString(sb, leaf.Kind);
                sb.Append(",\"disposition\":");
                StatusCanonicalJson.WriteJsonString(sb, disposition);
                sb.Append(",\"evidence\":");
                StatusCanonicalJson.WriteJsonString(sb, rowEvidence);
                sb.Append('}');
            }

            sb.Append("],\"summary\":{\"plannedLeaves\":");
            sb.Append(plannedLeaves.ToString(CultureInfo.InvariantCulture));
            sb.Append(",\"deleted\":");
            sb.Append(deletedCount.ToString(CultureInfo.InvariantCulture));
            sb.Append(",\"absentAtPurgeResume\":");
            sb.Append(absentCount.ToString(CultureInfo.InvariantCulture));
            sb.Append("}}");

            byte[] bytes = Utf8NoBom.GetBytes(sb.ToString());
            string sha256 = Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant();
            return new LeafDispositionWriteResult
            {
                JsonBytes = bytes,
                Sha256Hex = sha256
            };
        }
    }
}
