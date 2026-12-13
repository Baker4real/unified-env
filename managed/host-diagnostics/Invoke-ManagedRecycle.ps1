#Requires -Version 7.4
<#
.SYNOPSIS
Move one file or directory tree to its volume's Recycle Bin, or empty one volume's Recycle Bin when explicitly permitted, against an exact SHA-256-pinned manifest.
.DESCRIPTION
Check runs the preflight below read-only, needs no purpose or authorization and writes no evidence. On success
it returns the same manifestSha256 as Plan for an unchanged manifest. Plan scans the target and writes
<EvidenceRoot>/<run>/plan.json with the relative path and size of every entry, the bin facts, the purpose
and the user's authorization. Apply consumes that plan by SHA-256 within 30 minutes, reruns every preflight
check, rescans the target, recycles it with SHFileOperationW (FOF_ALLOWUNDO | FOF_WANTNUKEWARNING, no UI)
and compares the bin copy with the plan, recording the outcome once in result.json next to the plan. To find
the bin copy it reads every $I record in the user's bin; a record another process holds open is retried until
3 seconds into that walk, then skipped and listed in unreadableBinRecords, and the reason becomes
bin-record-unreadable instead of bin-record-missing when the target's record is not among the readable ones.

Emptying the Recycle Bin is permanent deletion and is forbidden by default. Only when the user explicitly
permits deleting Recycle Bin contents in the current task, EmptyCheck inspects the volume's user bin read-only,
EmptyPlan writes <EvidenceRoot>/<run>/empty-plan.json pinning the current bin $I manifest SHA-256 together with
Purpose and Authorization, and EmptyApply consumes that plan within 30 minutes with -ConfirmEmptyRecycleBin,
verifies that no bin record changed (bin-manifest-changed), calls SHEmptyRecycleBinW on that single drive root
and verifies the bin is empty afterwards. Output is one JSON object; exit 0 only for checked, planned, recycled,
empty-checked, empty-planned or emptied.

Preflight fails closed on: paths that are not drive paths on a fixed NTFS volume, volume roots, protected
roots and their ancestors, system subtrees, reparse points on the path, targets that a knowledge-base page
lists as a source (the target itself or anything inside it; recycling one breaks the knowledge base's lint and
blocks every session's commit there until the pages are repointed), reparse points inside the tree, hard links
(with -AllowInternalHardLinks only those with a name outside the target; with -AllowExternalHardLinks only those whose
names cannot all be read, while external peer paths are counted and sampled; Plan records the switches and Apply
rechecks with them), entries this process cannot open for DELETE (installers often leave Users with read and
execute only and the shell would then fail the move with 0x78; the refusal names them and says whether the
process was elevated), git work the recycle would lose (in each work tree it holds, sits in or holds through a
core.worktree, uncommitted and untracked files under the target, files in a submodule folder that is not checked
out, files marked assume-unchanged or skip-worktree, and a linked worktree's commits that only its HEAD holds; in each
repository that goes with it, a .git, a bare one, one under .git\modules or the git directory the target lies in,
commits that no remote-tracking branch of a remote outside the target reaches from any branch, tag or HEAD, and
stashes; anything git cannot read counts too; git runs nothing the repository's config names and fetches nothing)
unless -GitLossAuthorization quotes the user agreeing to lose it (Plan
records it with the work it covers; Apply rechecks with it and refuses git-unsaved-work-changed when the work
differs), paths the shell cannot move (260 characters or more, in place or in the bin), the NoRecycleFiles policy,
NukeOnDelete, missing per-volume bin settings, and bin headroom (bin + target above 90% of MaxCapacity
would make Windows evict older bin items). Recycle modes never delete permanently or empty the bin; EmptyPlan and
EmptyApply require separate explicit user permission to delete Recycle Bin contents, quoted in -Authorization.
.EXAMPLE
& 'D:/Codex/.codex/scripts/Invoke-ManagedRecycle.ps1' -Mode Check -TargetPath 'C:/Users/me/AppData/Local/pip/cache'
& 'D:/Codex/.codex/scripts/Invoke-ManagedRecycle.ps1' -Mode Plan -TargetPath 'C:/Users/me/AppData/Local/pip/cache' -Purpose 'pip cache' -Authorization '<user words>'
# After reviewing the authorized plan, pass its applyArguments as individual CLI arguments.
& 'D:/Codex/.codex/scripts/Invoke-ManagedRecycle.ps1' -Mode Apply -PlanPath '<planPath>' -ApprovedPlanSha256 '<planSha256>' -EvidenceRoot '<evidenceRoot>' -KnowledgeBaseRoot '<knowledgeBaseRoot>' -ConfirmRecycle
& 'D:/Codex/.codex/scripts/Invoke-ManagedRecycle.ps1' -Mode EmptyCheck -DriveLetter D
& 'D:/Codex/.codex/scripts/Invoke-ManagedRecycle.ps1' -Mode EmptyPlan -DriveLetter D -Purpose 'empty full recycle bin' -Authorization '<user explicit permission to empty recycle bin>'
& 'D:/Codex/.codex/scripts/Invoke-ManagedRecycle.ps1' -Mode EmptyApply -PlanPath '<emptyPlanPath>' -ApprovedPlanSha256 '<planSha256>' -EvidenceRoot '<evidenceRoot>' -ConfirmEmptyRecycleBin
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Check', 'Plan', 'Apply', 'EmptyCheck', 'EmptyPlan', 'EmptyApply')][string]$Mode,
    [string]$TargetPath,
    [string]$DriveLetter,
    [string]$Purpose,
    [string]$Authorization,
    [string]$PlanPath,
    [string]$ApprovedPlanSha256,
    [switch]$ConfirmRecycle,
    [switch]$ConfirmEmptyRecycleBin,
    [switch]$AllowInternalHardLinks,
    [switch]$AllowExternalHardLinks,
    [string]$EvidenceRoot = 'D:/agents/run-evidence/managed-recycle',
    [string]$KnowledgeBaseRoot = 'D:/agents/knowledge-base',
    [string]$GitLossAuthorization
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$planTtlMinutes = 30
$maxEntries = 200000
$headroomRatio = 0.9
$maxShellPath = 259
$binReadSeconds = 3
$result = [ordered]@{ mode = $Mode; status = 'refused' }

function Save-Result([string]$Path) {
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        $bytes = $utf8.GetBytes(($result | ConvertTo-Json -Depth 8))
        $stream.Write($bytes, 0, $bytes.Length)
    }
    finally { $stream.Dispose() }
}

# Single exit: once Apply has accepted a plan, every outcome is recorded once next to it, so a retry needs a new plan.
function Complete {
    if ($result.Contains('resultPath') -and -not [IO.File]::Exists($result.resultPath)) { Save-Result $result.resultPath }
    $result | ConvertTo-Json -Depth 8 -Compress
    exit $(if ($result.status -in @('checked', 'planned', 'recycled', 'empty-checked', 'empty-planned', 'emptied')) { 0 } else { 1 })
}

function Stop-Refused([string]$Reason) {
    $result.status = 'refused'
    $result.reason = $Reason
    Complete
}

function Test-Within([string]$Path, [string]$Parent) {
    $Parent = $Parent.TrimEnd('\')
    $Path.Equals($Parent, [StringComparison]::OrdinalIgnoreCase) -or
        $Path.StartsWith($Parent + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Get-ReparseOnPath([string]$Path) {
    $current = $Path
    while ($current) {
        if ([IO.File]::GetAttributes($current) -band [IO.FileAttributes]::ReparsePoint) { return $current }
        $current = [IO.Path]::GetDirectoryName($current)
    }
    $null
}

function Get-ManifestSha256($Scan) {
    [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($utf8.GetBytes([string]::Join("`n", $Scan.Lines))))
}

function Get-TopLevel($Scan) {
    $Scan.Top.GetEnumerator() | Sort-Object { $_.Value[0] } -Descending | Select-Object -First 15 |
        ForEach-Object { [ordered]@{ name = $_.Key; bytes = $_.Value[0]; files = $_.Value[1] } }
}

# Losing these is never a cache cleanup: volume roots, profile and program containers, the agent roots, and
# system subtrees. A target equal to or above a protected root is refused. Everything else still needs the
# user's explicit authorization.
function Get-Protection([string]$Full, [string]$Root, [string]$EvidenceFull) {
    if ($Full.Length -le $Root.Length) { return 'volume-root' }
    $userProfile = [Environment]::GetFolderPath('UserProfile')
    $roots = @(
        (Split-Path -Parent $userProfile), $userProfile, (Join-Path $userProfile 'AppData'),
        (Join-Path $userProfile 'AppData\LocalLow'), (Join-Path $userProfile 'Downloads'),
        [Environment]::GetFolderPath('ApplicationData'), [Environment]::GetFolderPath('LocalApplicationData'),
        [Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('MyDocuments'),
        [Environment]::GetFolderPath('MyPictures'), [Environment]::GetFolderPath('MyMusic'),
        [Environment]::GetFolderPath('MyVideos'), [Environment]::GetFolderPath('CommonApplicationData'),
        [Environment]::GetFolderPath('ProgramFiles'), [Environment]::GetFolderPath('ProgramFilesX86'),
        'D:\agents', 'D:\agents\projects', 'D:\agents\run-evidence', 'D:\agents\knowledge-base',
        'D:\Codex', 'D:\Codex\.codex', 'D:\WSL', $EvidenceFull
    )
    foreach ($item in $roots) {
        if ($item -and (Test-Within $item $Full)) { return 'protected-root' }
    }
    $subtrees = @(
        [Environment]::GetFolderPath('Windows'), (Join-Path $Root '$Recycle.Bin'),
        (Join-Path $Root 'System Volume Information'), $EvidenceFull
    )
    foreach ($item in $subtrees) {
        if ($item -and (Test-Within $Full $item)) { return 'protected-subtree' }
    }
    $null
}

# Knowledge-base pages whose frontmatter sources resolve to the target or into it, the way the knowledge base's
# lint resolves them (scripts/lint_verify.py resolve_source): rooted as written, otherwise relative to the page.
# Its lint fails on a source that is no longer a file, and its pre-commit runs that lint, so recycling a cited
# path blocks every knowledge-base commit until the pages are repointed. Web sources are skipped; a missing
# knowledge base (a CI runner) cites nothing.
function Get-KnowledgeBaseCitations([string]$Full) {
    $wiki = Join-Path $KnowledgeBaseRoot 'wiki'
    if (-not [IO.Directory]::Exists($wiki)) { return @() }
    $kbFull = [IO.Path]::GetFullPath($KnowledgeBaseRoot).TrimEnd('\')
    foreach ($page in [IO.Directory]::EnumerateFiles($wiki, '*.md', [IO.SearchOption]::AllDirectories)) {
        $sources = [Collections.Generic.List[string]]::new()
        $reader = [IO.StreamReader]::new($page, $utf8)
        try {
            if ($reader.ReadLine() -ne '---') { continue }
            $inBlock = $false
            while ($null -ne ($line = $reader.ReadLine()) -and $line -ne '---') {
                if ($inBlock -and $line -match '^\s+-\s+(.+?)\s*$') { $sources.Add($Matches[1].Trim('"', "'")); continue }
                $inBlock = $false
                if ($line -match '^sources:\s*$') { $inBlock = $true }
                elseif ($line -match '^sources:\s*\[(.*)\]\s*$') {
                    $items = try { @("[$($Matches[1])]" | ConvertFrom-Json) } catch { @($Matches[1] -split ',') }
                    foreach ($item in $items) { if ("$item".Trim()) { $sources.Add("$item".Trim().Trim('"', "'")) } }
                }
            }
        }
        finally { $reader.Dispose() }
        foreach ($source in $sources) {
            if ($source -match '^[a-z][a-z0-9+.-]*://') { continue }
            $resolved = try {
                if ([IO.Path]::IsPathRooted($source)) { [IO.Path]::GetFullPath($source) }
                else { [IO.Path]::GetFullPath([IO.Path]::Combine([IO.Path]::GetDirectoryName($page), $source)) }
            } catch { continue }
            if (Test-Within $resolved.TrimEnd('\') $Full) {
                [ordered]@{ page = [IO.Path]::GetRelativePath($kbFull, $page).Replace('\', '/'); source = $source }
            }
        }
    }
}

# One git command, read-only, in a repository named explicitly, so git never searches upward into an outer one, and
# without running anything the repository's own config names or reaching a remote: no optional locks (status would
# refresh the index), no lazy fetch of objects a partial clone lacks, no fsmonitor hook, and the filter drivers passed
# in blanked. Paths go with forward slashes: given backslashes, git resolves a relative gitfile (a submodule's
# "gitdir: ../.git/modules/lib") against the working directory instead of the gitfile's own folder. Returns stdout with
# its lines joined by a newline, which keeps -z output whole; an exit code outside $Allow throws with git's own message.
function Invoke-Git([string]$GitDir, [string]$WorkTree, [string[]]$Arguments, [string[]]$Filters = @(), [int[]]$Allow = @(0)) {
    $PSNativeCommandUseErrorActionPreference = $false
    $options = [Collections.Generic.List[string]]@('--no-optional-locks', '--no-lazy-fetch', '-c', 'core.quotepath=false', '-c', 'core.fsmonitor=false')
    foreach ($name in $Filters) {
        foreach ($key in 'clean', 'smudge', 'process') { $options.AddRange([string[]]@('-c', "filter.$name.$key=")) }
        $options.AddRange([string[]]@('-c', "filter.$name.required=false"))
    }
    if ($WorkTree) {
        $tree = $WorkTree.Replace('\', '/')
        $options.AddRange([string[]]@('-C', $tree, "--work-tree=$tree"))
    }
    $options.Add('--git-dir=' + $GitDir.Replace('\', '/'))
    $prefix = $options.ToArray()
    $all = @(& git @prefix @Arguments 2>&1)
    $errors = @($all | Where-Object { $_ -is [Management.Automation.ErrorRecord] } | ForEach-Object { "$_" })
    if ($LASTEXITCODE -notin $Allow) { throw "git $($Arguments[0]) exited $LASTEXITCODE`: $($errors -join ' ')" }
    [string]::Join("`n", [string[]]@($all | Where-Object { $_ -isnot [Management.Automation.ErrorRecord] } | ForEach-Object { "$_" }))
}

# Names of the filter drivers git's config defines for a repository, for Invoke-Git to blank, so that status compares
# file content as it is instead of running a configured command on it.
function Get-GitFilterNames([string]$GitDir) {
    $raw = Invoke-Git $GitDir $null @('config', '-z', '--get-regexp', '^filter\..+\.(clean|smudge|process)$') -Allow 0, 1
    $names = @($raw.Split([char]0, [StringSplitOptions]::RemoveEmptyEntries) | ForEach-Object {
        if ($_.Split("`n", 2)[0] -match '^filter\.(?<name>.+)\.(?:clean|smudge|process)$') { $Matches['name'] }
    } | Sort-Object -Unique)
    if (@($names | Where-Object { $_.Contains('=') }).Count) { throw 'a filter driver name holds "=", so -c cannot switch it off' }
    $names
}

# Index entries under the pathspec as ls-files -v -s prints them, "<tag> <mode> <object> <stage><TAB><path>": mode
# 160000 is a submodule, and a lower-case tag (assume-unchanged) or S (skip-worktree) marks a file whose edits git
# status does not report.
function Read-GitIndex([string]$GitDir, [string]$WorkTree, [string[]]$Pathspec) {
    (Invoke-Git $GitDir $WorkTree (@('ls-files', '-v', '-s', '-z') + $Pathspec)).Split([char]0, [StringSplitOptions]::RemoveEmptyEntries)
}

# The target's files under $Directory (all of them when the target lies in it), as paths relative to the work tree.
function Get-TargetFilesUnder([string]$Directory, [string]$WorkTree, [string]$Full, $Files) {
    $prefix = if (Test-Within $Full $Directory) { '' } else { [IO.Path]::GetRelativePath($Full, $Directory) + '\' }
    foreach ($file in $Files) {
        if ($file.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            [IO.Path]::GetRelativePath($WorkTree, [IO.Path]::Combine($Full, $file)).Replace('\', '/')
        }
    }
}

# Names of the remotes whose remote-tracking branches vouch for a copy that outlives the recycle: every fetch and push
# URL (insteadOf applied) is a network URL or a local path outside the target. A remote inside the target goes with it,
# and a URL that cannot be read counts as inside. Relative paths resolve against $Base, where git runs for the repository.
function Get-GitTrustedRemotes([string]$Repository, [string]$Base, [string]$Full) {
    $names = [Collections.Generic.SortedSet[string]]::new([StringComparer]::Ordinal)
    $inside = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    foreach ($line in (Invoke-Git $Repository $null @('remote', '-v')).Split("`n", [StringSplitOptions]::RemoveEmptyEntries)) {
        $name, $rest = $line.Split("`t", 2)
        [void]$names.Add($name)
        $url = "$rest" -replace ' \((?:fetch|push)\)$'
        try {
            $local = if ($url -match '^file:') { [Uri]::new($url).LocalPath }
                elseif ($url -match '^[A-Za-z]:[\\/]') { $url }
                elseif ($url -notmatch '^(?:[A-Za-z][A-Za-z0-9+.-]*://|[^\\/]*:|[\\/]{2})') { [IO.Path]::Combine($Base, $url) }
            if ($local -and (Test-Within ([IO.Path]::GetFullPath($local).TrimEnd('\')) $Full)) { [void]$inside.Add($name) }
        }
        catch { [void]$inside.Add($name) }
    }
    @($names | Where-Object { -not $inside.Contains($_) })
}

# A git directory the way git itself recognizes one: HEAD, objects and refs side by side.
function Test-GitDirectory([string]$Path) {
    [IO.File]::Exists([IO.Path]::Combine($Path, 'HEAD')) -and [IO.Directory]::Exists([IO.Path]::Combine($Path, 'objects')) -and
        [IO.Directory]::Exists([IO.Path]::Combine($Path, 'refs'))
}

# Git work that recycling the target would lose, as entries that each have something to lose:
# - A work tree the target holds (a .git entry in the scan), sits in (the nearest .git above it, unless the target lies
#   inside a git directory) or holds through a git directory in it whose core.worktree names it loses its uncommitted
#   and untracked files under the target (gitignored ones excluded, nested work trees counted on their own), the files
#   under a submodule folder that is not checked out, which git status does not look into, and the files marked
#   assume-unchanged or skip-worktree that are still on disk, whose edits git status does not report. A linked
#   worktree's HEAD lives in its repository, outside the target, until git worktree prune drops it, so the commits only
#   that HEAD holds count too.
# - A repository that goes with the target (every git directory in the tree, which covers a work tree's .git, a bare
#   repository and a submodule's repository under .git\modules, and the git directory the target lies in) loses the
#   commits that no remote-tracking branch of a remote outside the target reaches, from any branch, tag or HEAD of any
#   of its work trees, and its stashes. A bare repository others push to has no remote-tracking branches, so all its
#   commits count, as it may hold the only copy.
# An entry git cannot read reports the error instead, because its work cannot be ruled out.
function Get-GitUnsavedWork([string]$Full, $Scan) {
    # Environment that would point git at another index or object store, or change how pathspecs parse. Removed, not
    # set to $null: PowerShell passes $null to SetEnvironmentVariable as an empty string, and git takes an empty
    # GIT_OBJECT_DIRECTORY as set.
    foreach ($name in 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_COMMON_DIR',
        'GIT_LITERAL_PATHSPECS', 'GIT_GLOB_PATHSPECS', 'GIT_NOGLOB_PATHSPECS', 'GIT_ICASE_PATHSPECS') {
        Remove-Item -LiteralPath "Env:$name" -ErrorAction Ignore
    }
    $directories = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    $files = [Collections.Generic.List[string]]::new()
    $heads = [Collections.Generic.List[string]]::new()
    $dotGits = [Collections.Generic.List[string]]::new()
    foreach ($line in $Scan.Lines) {
        $fields = $line.Split("`t")
        $relative = $fields[1]
        $cut = $relative.LastIndexOf('\')
        $name = $relative.Substring($cut + 1)
        $parent = if ($cut -ge 0) { $relative.Substring(0, $cut) } else { '' }
        if ($fields[0] -eq 'D') { [void]$directories.Add($relative) } else { $files.Add($relative) }
        if ($name -eq '.git') { $dotGits.Add($parent) }
        elseif ($fields[0] -eq 'F' -and $name -eq 'HEAD') { $heads.Add($parent) }
    }
    $repositories = [Collections.Generic.SortedSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($parent in $heads) {
        $prefix = if ($parent) { $parent + '\' } else { '' }
        if ($directories.Contains($prefix + 'objects') -and $directories.Contains($prefix + 'refs')) {
            [void]$repositories.Add($(if ($parent) { [IO.Path]::Combine($Full, $parent) } else { $Full }))
        }
    }
    # Each work tree, with the git directory git reads it through.
    $workTrees = [Collections.Generic.SortedDictionary[string, string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($parent in $dotGits) {
        $workTree = if ($parent) { [IO.Path]::Combine($Full, $parent) } else { $Full }
        # A .git name inside a git directory is git's own bookkeeping, not a work tree.
        if (-not @($repositories | Where-Object { Test-Within $workTree $_ }).Count) { $workTrees[$workTree] = [IO.Path]::Combine($workTree, '.git') }
    }
    # The target's own .git is in the scan already; the walk looks for the git directory or work tree it lies in.
    $above = $Full
    while ($above) {
        if (Test-GitDirectory $above) { [void]$repositories.Add($above); break }
        $dotGit = [IO.Path]::Combine($above, '.git')
        if ($above -ne $Full -and ([IO.Directory]::Exists($dotGit) -or [IO.File]::Exists($dotGit))) { $workTrees[$above] = $dotGit; break }
        $above = [IO.Path]::GetDirectoryName($above)
    }
    # Repositories first: core.worktree can name a work tree in the target that has no .git of its own.
    $repositoryEntries = @(foreach ($repository in $repositories) {
        $entry = [ordered]@{ gitDir = $repository; unpushedCommits = 0; stashes = 0 }
        try {
            $configured = (Invoke-Git $repository $null @('config', '--get', 'core.worktree') -Allow 0, 1).Trim()
            $base = if ($configured) { [IO.Path]::GetFullPath([IO.Path]::Combine($repository, $configured)).TrimEnd('\') }
                elseif ([IO.Path]::GetFileName($repository) -eq '.git') { [IO.Path]::GetDirectoryName($repository) }
                else { $repository }
            if ($configured -and (Test-Within $base $Full) -and -not $workTrees.ContainsKey($base)) { $workTrees[$base] = $repository }
            $trusted = @(Get-GitTrustedRemotes $repository $base $Full | ForEach-Object { "--remotes=$_" })
            $entry.unpushedCommits = [int](Invoke-Git $repository $null (@('rev-list', '--count', '--exclude=refs/stash', '--all', '--not') + $trusted)).Trim()
            if ((Invoke-Git $repository $null @('for-each-ref', '--format=%(refname)', 'refs/stash')).Trim()) {
                $entry.stashes = [math]::Max(1, [int](Invoke-Git $repository $null @('rev-list', '--walk-reflogs', '--count', 'refs/stash')).Trim())
            }
        }
        catch { $entry.error = $_.Exception.Message }
        if ($entry.Contains('error') -or $entry.unpushedCommits -gt 0 -or $entry.stashes -gt 0) { $entry }
    })
    foreach ($workTree in @($workTrees.Keys)) {
        $gitDir = $workTrees[$workTree]
        $entry = [ordered]@{
            workTree = $workTree; uncommitted = 0; uncommittedPaths = @(); hiddenFromStatus = 0; hiddenFromStatusPaths = @(); headOnlyCommits = 0
        }
        try {
            $filters = @(Get-GitFilterNames $gitDir)
            $scope = if (Test-Within $workTree $Full) { $null } else { [IO.Path]::GetRelativePath($workTree, $Full).Replace('\', '/') }
            # icase: an index written on a case-sensitive system can spell a folder otherwise than the disk does.
            $pathspec = if ($scope) { @('--', ":(literal,icase)$scope") } else { @() }
            $paths = [Collections.Generic.List[string]]::new()
            # --no-renames keeps one path per record and spares the blob reads a partial clone would have to fetch.
            $status = Invoke-Git $gitDir $workTree (@('status', '--porcelain=v1', '-z', '--no-renames', '--untracked-files=all', '--ignore-submodules=dirty') + $pathspec) $filters
            foreach ($record in $status.Split([char]0, [StringSplitOptions]::RemoveEmptyEntries)) {
                $path = $record.Substring(3)
                if ($record.StartsWith('??') -and $path.EndsWith('/') -and
                    $workTrees.ContainsKey([IO.Path]::GetFullPath([IO.Path]::Combine($workTree, $path)).TrimEnd('\'))) { continue }
                $paths.Add($path)
            }
            $hidden = [Collections.Generic.List[string]]::new()
            $submodules = [Collections.Generic.List[string]]::new()
            $index = @(Read-GitIndex $gitDir $workTree $pathspec)
            foreach ($record in $index) {
                $isSubmodule = $record.Substring(2, 6) -eq '160000'
                if (-not ($isSubmodule -or $record[0] -ceq 'S' -or [char]::IsLower($record[0]))) { continue }
                $path = $record.Substring($record.IndexOf("`t") + 1)
                $onDisk = [IO.Path]::GetFullPath([IO.Path]::Combine($workTree, $path))
                if ($isSubmodule) { $submodules.Add($onDisk) }
                elseif ([IO.File]::Exists($onDisk) -or [IO.Directory]::Exists($onDisk)) { $hidden.Add($path) }
            }
            # Nothing tracked under the target: it may lie in a submodule folder, which has no index entries of its own.
            $above = [IO.Path]::GetDirectoryName($Full)
            while ($scope -and -not $index.Count -and $above.Length -gt $workTree.Length) {
                $relative = [IO.Path]::GetRelativePath($workTree, $above).Replace('\', '/')
                $listed = @(Read-GitIndex $gitDir $workTree @('--', ":(literal,icase)$relative"))
                if ($listed.Count -eq 1 -and $listed[0].Substring(2, 6) -eq '160000' -and $listed[0].Substring($listed[0].IndexOf("`t") + 1) -eq $relative) {
                    $submodules.Add($above)
                }
                if ($listed.Count) { break }
                $above = [IO.Path]::GetDirectoryName($above)
            }
            foreach ($submodule in $submodules) {
                $dotGit = [IO.Path]::Combine($submodule, '.git')
                if (-not ([IO.Directory]::Exists($dotGit) -or [IO.File]::Exists($dotGit))) {
                    foreach ($path in Get-TargetFilesUnder $submodule $workTree $Full $files) { $paths.Add($path) }
                }
            }
            $entry.uncommitted = $paths.Count
            $entry.uncommittedPaths = @($paths | Select-Object -First 10)
            $entry.hiddenFromStatus = $hidden.Count
            $entry.hiddenFromStatusPaths = @($hidden | Select-Object -First 10)
            # A gitfile belongs to a submodule or to a linked worktree; only a linked worktree has a git directory of its
            # own apart from the repository's common one.
            if ([IO.File]::Exists($gitDir)) {
                $own, $common = (Invoke-Git $gitDir $null @('rev-parse', '--path-format=absolute', '--git-dir', '--git-common-dir')).Split("`n") |
                    ForEach-Object { [IO.Path]::GetFullPath($_).TrimEnd('\') }
                if ($own -ne $common -and -not (Test-Within $own $Full)) {
                    $entry.headOnlyCommits = [int](Invoke-Git $gitDir $null @('rev-list', '--count', 'HEAD', '--not', '--branches', '--tags', '--remotes', '--')).Trim()
                }
            }
        }
        catch { $entry.error = $_.Exception.Message }
        if ($entry.Contains('error') -or $entry.uncommitted -gt 0 -or $entry.hiddenFromStatus -gt 0 -or $entry.headOnlyCommits -gt 0) { $entry }
    }
    $repositoryEntries
}

function Get-BinFacts([string]$Root, [long]$TargetBytes) {
    $facts = [ordered]@{
        volumeGuid = [ManagedRecycle.Native]::VolumeGuid($Root)
        maxCapacityBytes = $null; nukeOnDelete = $null; binBytes = $null; binItems = $null
        headroomLimitBytes = $null; bytesAfterRecycle = $null
        volumeFreeBytes = [IO.DriveInfo]::new($Root).AvailableFreeSpace
    }
    $problems = [Collections.Generic.List[string]]::new()
    foreach ($hive in @('HKCU:', 'HKLM:')) {
        $policy = Get-ItemProperty -LiteralPath "$hive\Software\Microsoft\Windows\CurrentVersion\Policies\Explorer" -Name 'NoRecycleFiles' -ErrorAction SilentlyContinue
        if ($null -ne $policy -and [int]$policy.NoRecycleFiles -ne 0) { $problems.Add("no-recycle-files-policy: $hive") }
    }
    # Query before reading settings: a fresh profile (a CI runner) has no BitBucket settings for a volume until its bin
    # is first used, and the shell writes them on this query. Settings still missing afterwards stay a refusal.
    $query = [ManagedRecycle.Native]::QueryBin($Root)
    if ($query[0] -ne 0) { $problems.Add(('bin-query-failed: 0x{0:x}' -f $query[0])) }
    else { $facts.binBytes = $query[1]; $facts.binItems = $query[2] }
    if (-not $facts.volumeGuid) { $problems.Add('volume-guid-unavailable') }
    else {
        $settings = Get-ItemProperty -LiteralPath "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\$($facts.volumeGuid)" -ErrorAction SilentlyContinue
        if ($null -eq $settings -or $null -eq $settings.PSObject.Properties['MaxCapacity'] -or $null -eq $settings.PSObject.Properties['NukeOnDelete']) {
            $problems.Add('bin-settings-missing')
        }
        else {
            $facts.maxCapacityBytes = [long]$settings.MaxCapacity * 1MB
            $facts.nukeOnDelete = [int]$settings.NukeOnDelete
            if ($facts.nukeOnDelete -ne 0) { $problems.Add('nuke-on-delete') }
        }
    }
    if ($null -ne $facts.maxCapacityBytes -and $null -ne $facts.binBytes) {
        $facts.headroomLimitBytes = [long][math]::Floor($facts.maxCapacityBytes * $headroomRatio)
        $facts.bytesAfterRecycle = $facts.binBytes + $TargetBytes
        if ($facts.bytesAfterRecycle -gt $facts.headroomLimitBytes) { $problems.Add('bin-headroom-insufficient') }
    }
    [pscustomobject]@{ facts = $facts; problems = @($problems) }
}

function Get-UserBinDirectory([string]$Root) {
    Join-Path $Root ('$Recycle.Bin\' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
}

# Every check Plan and Apply share. Fills $result and returns the scan, or refuses.
function Invoke-Preflight([string]$Path, [string]$EvidenceFull, [bool]$AllowInternalLinks, [bool]$AllowExternalLinks, [string]$GitLoss) {
    if ([string]::IsNullOrWhiteSpace($Path)) { Stop-Refused 'target-required' }
    if (-not [IO.Path]::IsPathFullyQualified($Path) -or $Path.IndexOfAny([char[]]'*?') -ge 0) { Stop-Refused 'target-not-fully-qualified' }
    $full = [IO.Path]::GetFullPath($Path)
    $root = [IO.Path]::GetPathRoot($full)
    if ($root.Length -ne 3 -or $root[1] -ne ':') { Stop-Refused 'target-not-drive-path' }
    if ($full.Length -gt $root.Length) { $full = $full.TrimEnd('\') }
    $result.target = $full
    $protection = Get-Protection $full $root $EvidenceFull
    if ($protection) { $result.protection = $protection; Stop-Refused 'protected-location' }
    if (-not ([IO.File]::Exists($full) -or [IO.Directory]::Exists($full))) { Stop-Refused 'target-missing' }
    $drive = [IO.DriveInfo]::new($root)
    $format = try { $drive.DriveFormat } catch { $null }
    if ($drive.DriveType -ne [IO.DriveType]::Fixed -or $format -ne 'NTFS') { Stop-Refused 'volume-not-fixed-ntfs' }
    $reparse = Get-ReparseOnPath $full
    if ($reparse) { $result.reparsePoint = $reparse; Stop-Refused 'reparse-point-on-path' }
    $citations = @(Get-KnowledgeBaseCitations $full)
    if ($citations.Count -gt 0) {
        $result.knowledgeBaseRoot = $KnowledgeBaseRoot
        $result.kbCitationCount = $citations.Count
        $result.kbCitations = @($citations | Select-Object -First 20)
        Stop-Refused 'kb-cited'
    }
    $scan = try { [ManagedRecycle.Native]::Scan($full, $true, $AllowInternalLinks, $AllowExternalLinks, $maxEntries) }
    catch {
        $inner = $_.Exception.InnerException
        $result.scanError = if ($inner) { $inner.Message } else { $_.Exception.Message }
        Stop-Refused 'scan-failed'
    }
    if ($scan.Truncated) { $result.maxEntries = $maxEntries; Stop-Refused 'target-too-large' }
    $result.kind = $scan.Kind
    $result.fileCount = $scan.Files
    $result.directoryCount = $scan.Directories
    $result.totalBytes = $scan.Bytes
    if ($AllowInternalLinks -or $AllowExternalLinks) { $result.internalHardLinkFiles = $scan.InternalLinkFiles }
    if ($AllowExternalLinks) {
        $result.externalHardLinkFiles = $scan.ExternalLinkFiles
        $result.externalHardLinkPeers = @($scan.ExternalLinkPeers)
    }
    $binName = (Get-UserBinDirectory $root).Length + 9 + [IO.Path]::GetExtension($full).Length
    $tail = if ($scan.MaxRelativeLength -gt 0) { 1 + $scan.MaxRelativeLength } else { 0 }
    $result.longestPath = [math]::Max($full.Length, $binName) + $tail
    if ($result.longestPath -gt $maxShellPath) {
        # Name the entries over the limit: a shorter parent fixes the in-place side; only a shorter target name
        # or a narrower target fixes the bin side.
        $result.inPlaceLongestPath = $full.Length + $tail
        $result.inBinLongestPath = $binName + $tail
        $limit = $maxShellPath - [math]::Max($full.Length, $binName) - 1
        $tooLong = @($scan.Lines | ForEach-Object { $_.Split("`t")[1] } | Where-Object { $_ -and $_.Length -gt $limit } |
            Sort-Object Length -Descending)
        $result.tooLongCount = $tooLong.Count
        $result.tooLong = @($tooLong | Select-Object -First 20)
        Stop-Refused 'path-too-long'
    }
    if ($scan.ProblemCount -gt 0) {
        $result.problemCount = $scan.ProblemCount
        $result.problems = @($scan.Problems)
        Stop-Refused 'tree-not-recyclable'
    }
    if ($scan.DeleteDeniedCount -gt 0) {
        $result.deleteDeniedCount = $scan.DeleteDeniedCount
        $result.deleteDenied = @($scan.DeleteDenied)
        $result.elevated = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
            [Security.Principal.WindowsBuiltInRole]::Administrator)
        Stop-Refused 'delete-access-denied'
    }
    $unsaved = @(Get-GitUnsavedWork $full $scan)
    if ($unsaved.Count -gt 0) {
        $result.gitUnsavedWork = $unsaved
        if ([string]::IsNullOrWhiteSpace($GitLoss)) { Stop-Refused 'git-unsaved-work' }
        $result.gitLossAuthorization = $GitLoss
    }
    $bin = Get-BinFacts $root $scan.Bytes
    $result.bin = $bin.facts
    if ($bin.problems.Count -gt 0) { $result.problems = $bin.problems; Stop-Refused 'bin-not-ready' }
    [pscustomobject]@{ target = $full; root = $root; scan = $scan }
}

# The newest $I record in this user's bin on the volume whose original path is the target, with its $R twin.
# Explorer and scanners briefly hold new records open: a locked record is retried until $binReadSeconds into the
# walk, then skipped and listed in $result.unreadableBinRecords. A record that vanished was restored or emptied.
function Find-BinRecord([string]$Root, [string]$Original, [datetime]$NotBeforeUtc) {
    $bin = Get-UserBinDirectory $Root
    if (-not [IO.Directory]::Exists($bin)) { return $null }
    $best = $null
    $unreadable = [Collections.Generic.List[string]]::new()
    $deadline = [DateTime]::UtcNow.AddSeconds($binReadSeconds)
    foreach ($index in [IO.Directory]::EnumerateFiles($bin, '$I*')) {
        $bytes = $null
        while ($null -eq $bytes) {
            try { $bytes = [IO.File]::ReadAllBytes($index) }
            catch [IO.IOException] {
                if (-not [IO.File]::Exists($index)) { break }
                if ([DateTime]::UtcNow -ge $deadline) { $unreadable.Add($index); break }
                Start-Sleep -Milliseconds 200
            }
        }
        if ($null -eq $bytes -or $bytes.Length -lt 28) { continue }
        $version = [BitConverter]::ToInt64($bytes, 0)
        # Not $original: PowerShell names are case-insensitive, so that would overwrite the $Original parameter.
        $recorded = $null
        if ($version -eq 2) {
            $chars = [BitConverter]::ToInt32($bytes, 24)
            if ($chars -ge 1 -and 28 + $chars * 2 -le $bytes.Length) { $recorded = [Text.Encoding]::Unicode.GetString($bytes, 28, ($chars - 1) * 2) }
        }
        elseif ($version -eq 1 -and $bytes.Length -ge 544) {
            $recorded = [Text.Encoding]::Unicode.GetString($bytes, 24, 520).Split([char]0)[0]
        }
        if (-not $recorded -or -not $recorded.Equals($Original, [StringComparison]::OrdinalIgnoreCase)) { continue }
        $deleted = [DateTime]::FromFileTimeUtc([BitConverter]::ToInt64($bytes, 16))
        if ($deleted -lt $NotBeforeUtc -or ($null -ne $best -and $deleted -le $best.deletedUtc)) { continue }
        $name = [IO.Path]::GetFileName($index)
        $best = [ordered]@{
            indexPath = $index
            contentPath = Join-Path $bin ('$R' + $name.Substring(2))
            deletedUtc = $deleted
            indexBytes = [BitConverter]::ToInt64($bytes, 8)
        }
    }
    if ($unreadable.Count) { $result.unreadableBinRecords = @($unreadable) }
    $best
}

function Resolve-DriveRoot([string]$Drive) {
    if ([string]::IsNullOrWhiteSpace($Drive)) { Stop-Refused 'drive-letter-required' }
    $trimmed = $Drive.Trim()
    if ($trimmed -notmatch '^(?<letter>[A-Za-z])(?::\\?|$)$') { Stop-Refused 'drive-letter-invalid' }
    $root = $Matches['letter'].ToUpperInvariant() + ':\'
    $result.driveRoot = $root
    $driveInfo = [IO.DriveInfo]::new($root)
    $format = try { $driveInfo.DriveFormat } catch { $null }
    if (-not $driveInfo.IsReady -or $driveInfo.DriveType -ne [IO.DriveType]::Fixed -or $format -ne 'NTFS') {
        Stop-Refused 'volume-not-fixed-ntfs'
    }
    $root
}

# Read-only audit of one volume's current-user Recycle Bin for EmptyCheck, EmptyPlan and EmptyApply. Any locked
# $I record fails closed after the 3-second retry window so permanent deletion never runs blind.
function Invoke-EmptyPreflight([string]$Drive) {
    $root = Resolve-DriveRoot $Drive
    $query = [ManagedRecycle.Native]::QueryBin($root)
    if ($query[0] -ne 0) { Stop-Refused ('bin-query-failed: 0x{0:x}' -f $query[0]) }
    $bin = Get-UserBinDirectory $root
    $records = [Collections.Generic.List[object]]::new()
    $lines = [Collections.Generic.List[string]]::new()
    $unreadable = [Collections.Generic.List[string]]::new()
    $orphanCount = 0
    $malformedCount = 0
    $liveRecordCount = 0
    $stubRecordCount = 0
    $deadline = [DateTime]::UtcNow.AddSeconds($binReadSeconds)
    if ([IO.Directory]::Exists($bin)) {
        $entries = @([IO.DirectoryInfo]::new($bin).EnumerateFileSystemInfos())
        $rSet = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
        $iFiles = [Collections.Generic.List[string]]::new()
        $otherNames = [Collections.Generic.List[string]]::new()
        foreach ($entry in $entries) {
            $entryName = $entry.Name
            if ($entryName.Equals('desktop.ini', [StringComparison]::OrdinalIgnoreCase)) { continue }
            if (-not ($entry.Attributes -band [IO.FileAttributes]::Directory) -and
                $entryName.StartsWith('$I', [StringComparison]::OrdinalIgnoreCase) -and $entryName.Length -gt 2) {
                $iFiles.Add($entry.FullName)
            }
            elseif ($entryName.StartsWith('$R', [StringComparison]::OrdinalIgnoreCase) -and $entryName.Length -gt 2) {
                [void]$rSet.Add($entryName)
            }
            else {
                $otherNames.Add($entryName)
            }
        }
        $matchedR = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
        foreach ($index in $iFiles) {
            $bytes = $null
            while ($null -eq $bytes) {
                try { $bytes = [IO.File]::ReadAllBytes($index) }
                catch [IO.IOException] {
                    if (-not [IO.File]::Exists($index)) { break }
                    if ([DateTime]::UtcNow -ge $deadline) { $unreadable.Add($index); break }
                    Start-Sleep -Milliseconds 200
                }
            }
            if ($null -eq $bytes) { continue }
            $name = [IO.Path]::GetFileName($index)
            $rName = '$R' + $name.Substring(2)
            $hasContent = $rSet.Contains($rName)
            if ($hasContent) { [void]$matchedR.Add($rName) }
            $recorded = $null
            if ($bytes.Length -ge 28) {
                $version = [BitConverter]::ToInt64($bytes, 0)
                if ($version -eq 2) {
                    $chars = [BitConverter]::ToInt32($bytes, 24)
                    if ($chars -ge 1 -and 28 + $chars * 2 -le $bytes.Length) {
                        $recorded = [Text.Encoding]::Unicode.GetString($bytes, 28, ($chars - 1) * 2)
                    }
                }
                elseif ($version -eq 1 -and $bytes.Length -ge 544) {
                    $recorded = [Text.Encoding]::Unicode.GetString($bytes, 24, 520).Split([char]0)[0]
                }
            }
            if (-not $recorded) {
                $malformedCount++
                $rawSha = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes))
                $lines.Add("M`t$name`t$($bytes.Length)`t$(if ($hasContent) { '1' } else { '0' })`t$rawSha")
                continue
            }
            $deletedTicks = [BitConverter]::ToInt64($bytes, 16)
            $deletedUtc = [DateTime]::FromFileTimeUtc($deletedTicks)
            $indexBytes = [BitConverter]::ToInt64($bytes, 8)
            if ($hasContent) { $liveRecordCount++ } else { $stubRecordCount++ }
            $lines.Add("I`t$name`t$deletedTicks`t$indexBytes`t$(if ($hasContent) { '1' } else { '0' })`t$recorded")
            $records.Add([ordered]@{
                indexName = $name
                originalPath = $recorded
                deletedUtc = $deletedUtc.ToString('o')
                indexBytes = $indexBytes
                hasContent = $hasContent
            })
        }
        foreach ($rName in $rSet) {
            if (-not $matchedR.Contains($rName)) {
                $orphanCount++
                $lines.Add("O`t$rName")
            }
        }
        foreach ($otherName in $otherNames) {
            $orphanCount++
            $lines.Add("O`t$otherName")
        }
    }
    if ($unreadable.Count -gt 0) {
        $result.unreadableBinRecords = @($unreadable)
        Stop-Refused 'bin-record-unreadable'
    }
    $lines.Sort([StringComparer]::Ordinal)
    $manifestLines = $lines.ToArray()
    $binManifestSha256 = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($utf8.GetBytes([string]::Join("`n", $manifestLines))))
    # Windows Shell (SHQueryRecycleBinW and SHEmptyRecycleBinW) operates only on $I+$R pairs; contentless $I stubs
    # whose $R payload was already evicted stay untouched when the shell empties the bin.
    $alreadyEmpty = ($query[1] -eq 0 -and $query[2] -eq 0 -and $liveRecordCount -eq 0)
    $result.bin = [ordered]@{
        bytes = $query[1]
        items = $query[2]
        recordCount = $records.Count
        liveRecordCount = $liveRecordCount
        stubRecordCount = $stubRecordCount
        orphanCount = $orphanCount
        malformedCount = $malformedCount
        volumeFreeBytes = [IO.DriveInfo]::new($root).AvailableFreeSpace
    }
    $result.binManifestSha256 = $binManifestSha256
    $result.alreadyEmpty = $alreadyEmpty
    $result.sampleRecords = @($records | Sort-Object { $_.deletedUtc } -Descending | Select-Object -First 30)
    [pscustomobject]@{
        root = $root
        binManifestSha256 = $binManifestSha256
        alreadyEmpty = $alreadyEmpty
        lines = $manifestLines
    }
}

try {
    if (-not ('ManagedRecycle.Native' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using Microsoft.Win32.SafeHandles;

namespace ManagedRecycle
{
    public sealed class TreeScan
    {
        public string Kind;
        public List<string> Lines = new List<string>();
        public List<string> Problems = new List<string>();
        public int ProblemCount;
        public List<string> DeleteDenied = new List<string>();
        public int DeleteDeniedCount;
        public long Files;
        public long Directories;
        public long Bytes;
        public int MaxRelativeLength;
        public bool Truncated;
        public long InternalLinkFiles;
        public long ExternalLinkFiles;
        public List<string> ExternalLinkPeers = new List<string>();
        public HashSet<string> ExternalLinkPeerSet = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        public Dictionary<string, long[]> Top = new Dictionary<string, long[]>(StringComparer.OrdinalIgnoreCase);
    }

    public static class Native
    {
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        private struct SHFILEOPSTRUCTW
        {
            public IntPtr hwnd;
            public uint wFunc;
            public string pFrom;
            public string pTo;
            public ushort fFlags;
            [MarshalAs(UnmanagedType.Bool)] public bool fAnyOperationsAborted;
            public IntPtr hNameMappings;
            public string lpszProgressTitle;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct SHQUERYRBINFO
        {
            public uint cbSize;
            public long i64Size;
            public long i64NumItems;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct BY_HANDLE_FILE_INFORMATION
        {
            public uint Attributes, CreationLow, CreationHigh, AccessLow, AccessHigh, WriteLow, WriteHigh;
            public uint VolumeSerial, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
        }

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        private static extern int SHFileOperationW(ref SHFILEOPSTRUCTW op);

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        private static extern int SHQueryRecycleBinW(string root, ref SHQUERYRBINFO info);

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        private static extern int SHEmptyRecycleBinW(IntPtr hwnd, string root, uint flags);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern SafeFileHandle CreateFileW(string name, uint access, uint share, IntPtr security, uint disposition, uint flags, IntPtr template);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool GetFileInformationByHandle(SafeFileHandle handle, out BY_HANDLE_FILE_INFORMATION info);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool GetVolumeNameForVolumeMountPointW(string mountPoint, StringBuilder name, int size);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr FindFirstFileNameW(string fileName, uint flags, ref uint length, StringBuilder linkName);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool FindNextFileNameW(IntPtr find, ref uint length, StringBuilder linkName);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool FindClose(IntPtr find);

        // FO_DELETE with FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI | FOF_NO_CONNECTED_ELEMENTS
        // | FOF_WANTNUKEWARNING on a dedicated STA thread: recycle without UI, but ask instead of silently deleting
        // anything the bin cannot take. Returns { return code, aborted (0 or 1) }.
        public static int[] Recycle(string path)
        {
            int code = -1;
            bool aborted = false;
            Exception failure = null;
            var thread = new Thread(() =>
            {
                try
                {
                    var op = new SHFILEOPSTRUCTW();
                    op.wFunc = 3;
                    op.pFrom = path + "\0";
                    op.fFlags = (ushort)(0x0004 | 0x0010 | 0x0040 | 0x0400 | 0x2000 | 0x4000);
                    code = SHFileOperationW(ref op);
                    aborted = op.fAnyOperationsAborted;
                }
                catch (Exception e) { failure = e; }
            });
            thread.SetApartmentState(ApartmentState.STA);
            thread.Start();
            thread.Join();
            if (failure != null) throw failure;
            return new[] { code, aborted ? 1 : 0 };
        }

        public static long[] QueryBin(string root)
        {
            var info = new SHQUERYRBINFO();
            info.cbSize = (uint)Marshal.SizeOf(typeof(SHQUERYRBINFO));
            int code = SHQueryRecycleBinW(root, ref info);
            return new long[] { code, info.i64Size, info.i64NumItems };
        }

        // SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND on a dedicated STA thread, restricted to an
        // explicit "X:\" root so a blank string can never empty all volumes.
        public static int EmptyBin(string root)
        {
            if (string.IsNullOrEmpty(root) || root.Length != 3 || root[1] != ':' || root[2] != '\\')
            {
                throw new ArgumentException("EmptyBin requires an explicit drive root (X:\\).");
            }
            int code = -1;
            Exception failure = null;
            var thread = new Thread(() =>
            {
                try { code = SHEmptyRecycleBinW(IntPtr.Zero, root, 0x00000001u | 0x00000002u | 0x00000004u); }
                catch (Exception e) { failure = e; }
            });
            thread.SetApartmentState(ApartmentState.STA);
            thread.Start();
            thread.Join();
            if (failure != null) throw failure;
            return code;
        }

        public static string VolumeGuid(string root)
        {
            var name = new StringBuilder(64);
            if (!GetVolumeNameForVolumeMountPointW(root, name, name.Capacity)) return null;
            string text = name.ToString();
            int open = text.IndexOf('{');
            int close = text.IndexOf('}');
            return open >= 0 && close > open ? text.Substring(open, close - open + 1) : null;
        }

        // Hard link count of the path itself; reparse points are opened, not followed. -1 when unreadable.
        public static long Links(string path)
        {
            using (var handle = CreateFileW(path, 0x80, 7, IntPtr.Zero, 3, 0x02000000 | 0x00200000, IntPtr.Zero))
            {
                if (handle.IsInvalid) return -1;
                BY_HANDLE_FILE_INFORMATION info;
                if (!GetFileInformationByHandle(handle, out info)) return -1;
                return info.Links;
            }
        }

        // Every name of a file as a full path, or null when they cannot all be read. A name is at most 32767
        // characters, so the buffer never has to grow.
        public static List<string> LinkNames(string path)
        {
            const int capacity = 32768;
            var name = new StringBuilder(capacity);
            uint length = capacity;
            IntPtr find = FindFirstFileNameW(path, 0, ref length, name);
            if (find == new IntPtr(-1)) return null;
            string volume = Path.GetPathRoot(path).TrimEnd('\\');
            var names = new List<string>();
            try
            {
                do
                {
                    names.Add(volume + name.ToString());
                    length = capacity;
                }
                while (FindNextFileNameW(find, ref length, name));
                return Marshal.GetLastWin32Error() == 38 ? names : null;
            }
            finally { FindClose(find); }
        }

        // Exact manifest of a file or a directory tree: "D<tab>relative" and "F<tab>relative<tab>bytes" lines in
        // ordinal order. Reparse points are reported, never followed. With checkLinks every file needs one link;
        // with allowInternalLinks a file may have more when every one of its names is inside root; with
        // allowExternalLinks a file may also share names outside root when every name can be read.
        public static TreeScan Scan(string root, bool checkLinks, bool allowInternalLinks, bool allowExternalLinks, int maxEntries)
        {
            var scan = new TreeScan();
            ProbeDelete(scan, root, ".");
            if ((File.GetAttributes(root) & FileAttributes.Directory) == 0)
            {
                scan.Kind = "file";
                long size = new FileInfo(root).Length;
                scan.Files = 1;
                scan.Bytes = size;
                scan.Lines.Add("F\t\t" + size);
                if (checkLinks) CheckLinks(scan, root, "", root, allowInternalLinks, allowExternalLinks);
                return scan;
            }
            scan.Kind = "directory";
            var options = new EnumerationOptions
            {
                RecurseSubdirectories = false,
                AttributesToSkip = 0,
                IgnoreInaccessible = false,
                ReturnSpecialDirectories = false
            };
            var pending = new Stack<string>();
            pending.Push(root);
            long entries = 0;
            while (pending.Count > 0)
            {
                foreach (var item in new DirectoryInfo(pending.Pop()).EnumerateFileSystemInfos("*", options))
                {
                    if (++entries > maxEntries) { scan.Truncated = true; return scan; }
                    string relative = Path.GetRelativePath(root, item.FullName);
                    string top = relative.Split(Path.DirectorySeparatorChar)[0];
                    if (relative.Length > scan.MaxRelativeLength) scan.MaxRelativeLength = relative.Length;
                    if ((item.Attributes & FileAttributes.ReparsePoint) != 0)
                    {
                        AddProblem(scan, "reparse-point: " + relative);
                        continue;
                    }
                    ProbeDelete(scan, item.FullName, relative);
                    if ((item.Attributes & FileAttributes.Directory) != 0)
                    {
                        scan.Directories++;
                        scan.Lines.Add("D\t" + relative);
                        Tally(scan, top, 0, 0);
                        pending.Push(item.FullName);
                        continue;
                    }
                    long length = ((FileInfo)item).Length;
                    scan.Files++;
                    scan.Bytes += length;
                    scan.Lines.Add("F\t" + relative + "\t" + length);
                    Tally(scan, top, length, 1);
                    if (checkLinks) CheckLinks(scan, item.FullName, relative, root, allowInternalLinks, allowExternalLinks);
                }
            }
            scan.Lines.Sort(StringComparer.Ordinal);
            return scan;
        }

        // Records an entry this process cannot open for DELETE, directly or through FILE_DELETE_CHILD on its parent;
        // the shell would fail the recycle with 0x78. Other open failures (in use, gone) are left to the recycle.
        private static void ProbeDelete(TreeScan scan, string path, string relative)
        {
            using (var handle = CreateFileW(path, 0x00010000, 7, IntPtr.Zero, 3, 0x02000000 | 0x00200000, IntPtr.Zero))
            {
                if (!handle.IsInvalid || Marshal.GetLastWin32Error() != 5) return;
            }
            scan.DeleteDeniedCount++;
            if (scan.DeleteDenied.Count < 20) scan.DeleteDenied.Add(relative);
        }

        private static void CheckLinks(TreeScan scan, string path, string relative, string root, bool allowInternalLinks, bool allowExternalLinks)
        {
            long links = Links(path);
            if (links < 0) { AddProblem(scan, "link-count-unreadable: " + relative); return; }
            if (links == 1) return;
            string count = " (" + links + " links)";
            if (!allowInternalLinks && !allowExternalLinks) { AddProblem(scan, "hard-link: " + relative + count); return; }
            List<string> names = LinkNames(path);
            if (names == null || names.Count != links) { AddProblem(scan, "hard-link-names-unreadable: " + relative + count); return; }
            bool hasOutside = false;
            foreach (string name in names)
            {
                if (!Within(name, root))
                {
                    if (!allowExternalLinks) { AddProblem(scan, "hard-link-outside-target: " + relative + count); return; }
                    hasOutside = true;
                    if (scan.ExternalLinkPeers.Count < 20 && scan.ExternalLinkPeerSet.Add(name))
                    {
                        scan.ExternalLinkPeers.Add(name);
                    }
                }
            }
            if (hasOutside) scan.ExternalLinkFiles++;
            else scan.InternalLinkFiles++;
        }

        private static bool Within(string path, string parent)
        {
            return path.Equals(parent, StringComparison.OrdinalIgnoreCase) ||
                path.StartsWith(parent + "\\", StringComparison.OrdinalIgnoreCase);
        }

        private static void AddProblem(TreeScan scan, string problem)
        {
            scan.ProblemCount++;
            if (scan.Problems.Count < 20) scan.Problems.Add(problem);
        }

        private static void Tally(TreeScan scan, string top, long bytes, long files)
        {
            long[] totals;
            if (!scan.Top.TryGetValue(top, out totals))
            {
                totals = new long[2];
                scan.Top[top] = totals;
            }
            totals[0] += bytes;
            totals[1] += files;
        }
    }
}
'@
    }

    if (-not [IO.Path]::IsPathFullyQualified($EvidenceRoot)) { Stop-Refused 'evidence-root-not-fully-qualified' }
    $evidenceFull = [IO.Path]::GetFullPath($EvidenceRoot).TrimEnd('\')
    if (-not $evidenceFull.StartsWith('D:\', [StringComparison]::OrdinalIgnoreCase) -or $evidenceFull.Length -le 3) {
        Stop-Refused 'evidence-root-not-on-d'
    }

    if ($Mode -eq 'EmptyCheck') {
        $null = Invoke-EmptyPreflight $DriveLetter
        $result.status = 'empty-checked'
        Complete
    }

    if ($Mode -eq 'EmptyPlan') {
        if ([string]::IsNullOrWhiteSpace($Purpose) -or [string]::IsNullOrWhiteSpace($Authorization)) {
            Stop-Refused 'purpose-and-authorization-required'
        }
        $checked = Invoke-EmptyPreflight $DriveLetter
        if ($checked.alreadyEmpty) { Stop-Refused 'bin-already-empty' }
        $runDir = Join-Path $evidenceFull ([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') + '-empty-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
        [void][IO.Directory]::CreateDirectory($runDir)
        if (Get-ReparseOnPath $runDir) { Stop-Refused 'evidence-path-has-reparse-point' }
        $plan = [ordered]@{
            artifactType = 'managed-recycle-empty-plan'
            schemaVersion = 1
            createdUtc = [DateTime]::UtcNow.ToString('o')
            createdUnixMs = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
            driveRoot = $checked.root
            purpose = $Purpose
            authorization = $Authorization
            bin = $result.bin
            binManifestSha256 = $checked.binManifestSha256
            sampleRecords = $result.sampleRecords
            manifest = @($checked.lines)
        }
        $planPath = Join-Path $runDir 'empty-plan.json'
        $bytes = $utf8.GetBytes(($plan | ConvertTo-Json -Depth 6))
        [IO.File]::WriteAllBytes($planPath, $bytes)
        $result.status = 'empty-planned'
        $result.planPath = $planPath
        $result.planSha256 = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes))
        $result.evidenceRoot = $evidenceFull
        $result.applyArguments = @(
            '-Mode', 'EmptyApply', '-PlanPath', $planPath, '-ApprovedPlanSha256', $result.planSha256,
            '-EvidenceRoot', $evidenceFull, '-ConfirmEmptyRecycleBin'
        )
        $result.expiresUtc = [DateTime]::UtcNow.AddMinutes($planTtlMinutes).ToString('o')
        Complete
    }

    if ($Mode -eq 'EmptyApply') {
        if (-not $ConfirmEmptyRecycleBin) { Stop-Refused 'confirm-empty-recycle-bin-required' }
        if ([string]::IsNullOrWhiteSpace($PlanPath) -or [string]::IsNullOrWhiteSpace($ApprovedPlanSha256)) {
            Stop-Refused 'plan-path-and-sha256-required'
        }
        $planFull = [IO.Path]::GetFullPath($PlanPath)
        $result.planPath = $planFull
        if ([IO.Path]::GetFileName($planFull) -ne 'empty-plan.json' -or
            -not ([string](Split-Path -Parent (Split-Path -Parent $planFull))).Equals($evidenceFull, [StringComparison]::OrdinalIgnoreCase)) {
            Stop-Refused 'plan-outside-evidence-root'
        }
        if (-not [IO.File]::Exists($planFull)) { Stop-Refused 'plan-missing' }
        $planBytes = [IO.File]::ReadAllBytes($planFull)
        if ([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($planBytes)) -ne $ApprovedPlanSha256.Trim().ToUpperInvariant()) {
            Stop-Refused 'plan-sha256-mismatch'
        }
        $plan = $utf8.GetString($planBytes) | ConvertFrom-Json -AsHashtable
        if ($plan['artifactType'] -ne 'managed-recycle-empty-plan' -or $plan['schemaVersion'] -ne 1) {
            Stop-Refused 'plan-schema-unsupported'
        }
        $ageMinutes = ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() - [long]$plan['createdUnixMs']) / 60000
        if ($ageMinutes -lt 0 -or $ageMinutes -gt $planTtlMinutes) { Stop-Refused 'plan-expired' }
        $resultPath = Join-Path (Split-Path -Parent $planFull) 'result.json'
        if ([IO.File]::Exists($resultPath)) { Stop-Refused 'plan-already-applied' }

        $result.resultPath = $resultPath
        $result.purpose = $plan['purpose']
        $result.authorization = $plan['authorization']
        $checked = Invoke-EmptyPreflight ([string]$plan['driveRoot'])
        if ($checked.binManifestSha256 -ne $plan['binManifestSha256']) {
            $result.plannedBinManifestSha256 = $plan['binManifestSha256']
            Stop-Refused 'bin-manifest-changed'
        }

        $startedUtc = [DateTime]::UtcNow
        $result.startedUtc = $startedUtc.ToString('o')
        $result.status = 'failed'
        $code = [ManagedRecycle.Native]::EmptyBin($checked.root)
        $result.returnCode = '0x{0:x}' -f $code
        $after = [ManagedRecycle.Native]::QueryBin($checked.root)
        $postBin = Get-UserBinDirectory $checked.root
        $remainingLiveRecords = 0
        $remainingStubRecords = 0
        if ([IO.Directory]::Exists($postBin)) {
            foreach ($idxPath in [IO.Directory]::EnumerateFiles($postBin, '$I*')) {
                $idxName = [IO.Path]::GetFileName($idxPath)
                if ($idxName.Length -le 2) { continue }
                $twinPath = Join-Path $postBin ('$R' + $idxName.Substring(2))
                if ([IO.File]::Exists($twinPath) -or [IO.Directory]::Exists($twinPath)) { $remainingLiveRecords++ }
                else { $remainingStubRecords++ }
            }
        }
        $result.binAfter = [ordered]@{
            queryCode = ('0x{0:x}' -f $after[0])
            bytes = $after[1]
            items = $after[2]
            remainingLiveRecords = $remainingLiveRecords
            remainingStubRecords = $remainingStubRecords
            volumeFreeBytes = [IO.DriveInfo]::new($checked.root).AvailableFreeSpace
        }
        if ($code -ne 0) { $result.reason = 'empty-bin-call-failed' }
        elseif ($after[0] -ne 0 -or $after[1] -ne 0 -or $after[2] -ne 0 -or $remainingLiveRecords -ne 0) {
            $result.reason = 'bin-not-empty-after-call'
        }
        else { $result.status = 'emptied' }
        Complete
    }

    if ($Mode -eq 'Check') {
        $checked = Invoke-Preflight $TargetPath $evidenceFull $AllowInternalHardLinks.IsPresent $AllowExternalHardLinks.IsPresent $GitLossAuthorization
        $result.status = 'checked'
        $result.manifestSha256 = Get-ManifestSha256 $checked.scan
        $result.topLevel = @(Get-TopLevel $checked.scan)
        Complete
    }

    if ($Mode -eq 'Plan') {
        if ([string]::IsNullOrWhiteSpace($Purpose) -or [string]::IsNullOrWhiteSpace($Authorization)) {
            Stop-Refused 'purpose-and-authorization-required'
        }
        $checked = Invoke-Preflight $TargetPath $evidenceFull $AllowInternalHardLinks.IsPresent $AllowExternalHardLinks.IsPresent $GitLossAuthorization
        $runDir = Join-Path $evidenceFull ([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
        [void][IO.Directory]::CreateDirectory($runDir)
        if (Get-ReparseOnPath $runDir) { Stop-Refused 'evidence-path-has-reparse-point' }
        $topLevel = @(Get-TopLevel $checked.scan)
        $manifestSha256 = Get-ManifestSha256 $checked.scan
        $plan = [ordered]@{
            artifactType = 'managed-recycle-plan'
            schemaVersion = 1
            createdUtc = [DateTime]::UtcNow.ToString('o')
            createdUnixMs = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
            target = $checked.target
            kind = $checked.scan.Kind
            purpose = $Purpose
            authorization = $Authorization
            fileCount = $checked.scan.Files
            directoryCount = $checked.scan.Directories
            totalBytes = $checked.scan.Bytes
            allowInternalHardLinks = $AllowInternalHardLinks.IsPresent
            internalHardLinkFiles = $checked.scan.InternalLinkFiles
            allowExternalHardLinks = $AllowExternalHardLinks.IsPresent
            externalHardLinkFiles = $checked.scan.ExternalLinkFiles
            externalHardLinkPeers = @($checked.scan.ExternalLinkPeers)
            gitLossAuthorization = $result['gitLossAuthorization']
            gitUnsavedWork = @($result['gitUnsavedWork'] | Where-Object { $_ })
            manifestSha256 = $manifestSha256
            topLevel = $topLevel
            bin = $result.bin
            manifest = @($checked.scan.Lines)
        }
        $planPath = Join-Path $runDir 'plan.json'
        $bytes = $utf8.GetBytes(($plan | ConvertTo-Json -Depth 6))
        [IO.File]::WriteAllBytes($planPath, $bytes)
        $result.status = 'planned'
        $result.manifestSha256 = $manifestSha256
        $result.topLevel = $topLevel
        $result.planPath = $planPath
        $result.planSha256 = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes))
        $result.evidenceRoot = $evidenceFull
        $result.applyArguments = @(
            '-Mode', 'Apply', '-PlanPath', $planPath, '-ApprovedPlanSha256', $result.planSha256,
            '-EvidenceRoot', $evidenceFull, '-KnowledgeBaseRoot', [IO.Path]::GetFullPath($KnowledgeBaseRoot), '-ConfirmRecycle'
        )
        $result.expiresUtc = [DateTime]::UtcNow.AddMinutes($planTtlMinutes).ToString('o')
        Complete
    }

    if (-not $ConfirmRecycle) { Stop-Refused 'confirm-recycle-required' }
    if ([string]::IsNullOrWhiteSpace($PlanPath) -or [string]::IsNullOrWhiteSpace($ApprovedPlanSha256)) {
        Stop-Refused 'plan-path-and-sha256-required'
    }
    $planFull = [IO.Path]::GetFullPath($PlanPath)
    $result.planPath = $planFull
    if ([IO.Path]::GetFileName($planFull) -ne 'plan.json' -or
        -not ([string](Split-Path -Parent (Split-Path -Parent $planFull))).Equals($evidenceFull, [StringComparison]::OrdinalIgnoreCase)) {
        Stop-Refused 'plan-outside-evidence-root'
    }
    if (-not [IO.File]::Exists($planFull)) { Stop-Refused 'plan-missing' }
    $planBytes = [IO.File]::ReadAllBytes($planFull)
    if ([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($planBytes)) -ne $ApprovedPlanSha256.Trim().ToUpperInvariant()) {
        Stop-Refused 'plan-sha256-mismatch'
    }
    $plan = $utf8.GetString($planBytes) | ConvertFrom-Json -AsHashtable
    if ($plan.artifactType -ne 'managed-recycle-plan' -or $plan.schemaVersion -ne 1) { Stop-Refused 'plan-schema-unsupported' }
    $ageMinutes = ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() - [long]$plan.createdUnixMs) / 60000
    if ($ageMinutes -lt 0 -or $ageMinutes -gt $planTtlMinutes) { Stop-Refused 'plan-expired' }
    $resultPath = Join-Path (Split-Path -Parent $planFull) 'result.json'
    if ([IO.File]::Exists($resultPath)) { Stop-Refused 'plan-already-applied' }

    $result.resultPath = $resultPath
    $result.purpose = $plan.purpose
    $result.authorization = $plan.authorization
    # The plan's setting, not this call's switch: the user authorized what the plan recorded.
    $checked = Invoke-Preflight $plan.target $evidenceFull ($plan['allowInternalHardLinks'] -eq $true) ($plan['allowExternalHardLinks'] -eq $true) ([string]$plan['gitLossAuthorization'])
    # The user agreed to lose the git work the plan recorded and no more; any other git work found now needs a new plan.
    $plannedWork = ConvertTo-Json -InputObject @($plan['gitUnsavedWork'] | Where-Object { $_ }) -Depth 5 -Compress
    $foundWork = ConvertTo-Json -InputObject @($result['gitUnsavedWork'] | Where-Object { $_ }) -Depth 5 -Compress
    if ($plannedWork -cne $foundWork) {
        $result.plannedGitUnsavedWork = $plan['gitUnsavedWork']
        Stop-Refused 'git-unsaved-work-changed'
    }
    $result.manifestSha256 = Get-ManifestSha256 $checked.scan
    if ($result.manifestSha256 -ne $plan.manifestSha256) {
        $result.plannedManifestSha256 = $plan.manifestSha256
        Stop-Refused 'manifest-changed'
    }

    $startedUtc = [DateTime]::UtcNow
    $result.startedUtc = $startedUtc.ToString('o')
    $result.status = 'failed'
    $call = [ManagedRecycle.Native]::Recycle($checked.target)
    $result.returnCode = '0x{0:x}' -f $call[0]
    $result.aborted = $call[1] -eq 1
    $result.targetStillExists = [IO.File]::Exists($checked.target) -or [IO.Directory]::Exists($checked.target)
    $record = Find-BinRecord $checked.root $checked.target $startedUtc.AddMinutes(-1)
    if ($record) {
        $result.binRecord = [ordered]@{
            indexPath = $record.indexPath; contentPath = $record.contentPath
            deletedUtc = $record.deletedUtc.ToString('o'); indexBytes = $record.indexBytes
        }
    }
    if ($call[0] -ne 0 -or $result.aborted -or $result.targetStillExists) { $result.reason = 'recycle-call-failed' }
    elseif (-not $record) { $result.reason = if ($result.Contains('unreadableBinRecords')) { 'bin-record-unreadable' } else { 'bin-record-missing' } }
    else {
        $binScan = try { [ManagedRecycle.Native]::Scan($record.contentPath, $false, $false, $false, $maxEntries) } catch { $null }
        $result.binManifestSha256 = if ($binScan -and -not $binScan.Truncated) { Get-ManifestSha256 $binScan } else { $null }
        if ($result.binManifestSha256 -ne $plan.manifestSha256) { $result.reason = 'bin-copy-differs' }
        else { $result.status = 'recycled' }
    }
    $after = [ManagedRecycle.Native]::QueryBin($checked.root)
    $result.binAfter = [ordered]@{ bytes = $after[1]; items = $after[2]; volumeFreeBytes = [IO.DriveInfo]::new($checked.root).AvailableFreeSpace }
    Complete
}
catch {
    $result.status = 'failed'
    $result.reason = 'unexpected-error'
    $result.error = $_.Exception.Message
    Complete
}
