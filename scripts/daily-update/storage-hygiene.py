#!/usr/bin/env python3
"""Managed dual-host storage hygiene (strict green allowlist + all fixed-disk Recycle Bin auto-empty).

Subcommands:
  storage-hygiene.py home   --run-directory <dir> [--mode audit|apply] [--output <file>]
  storage-hygiene.py office --run-directory <dir> [--mode audit|apply] [--output <file>]

Design invariants:
- Covers ALL fixed NTFS internal drives on each host (home: C/D/E/F/G; office: C/D/E;
  automatically excludes removable USB drives).
- Home (jia-li): Runs strict green allowlist on C:/D: plus guarded cache cleanup on
  E:/F:/G: (e.g. QQLive F:\\5c70d45702e0588a1bab2540a58ba378 if QQLive is not running,
  recording a drift warning; stale Steam temp/downloading caches). Hard-protects
  E:\\_bad_cluster_quarantine_20261209, all installed games on E:/G:, QQLive app,
  yellow user data, and D:\\agents\\run-evidence.
- Office (PC-20250421IVIW): Executes over governed Invoke-RemoteStep.ps1 -Target office.
  Audit mode runs read-only Invoke-OfficeStorageAudit.ps1; apply mode runs
  Invoke-OfficeStorageCleanup.ps1 with -WriteOperation and remote target assertion.
- Recycle Bin auto-empty runs via Invoke-ManagedRecycle.ps1 (EmptyCheck -> EmptyPlan ->
  EmptyApply) on ALL fixed NTFS drives; already-empty bins stop at read-only EmptyCheck
  so empty failing drives receive zero unnecessary writes.
"""
import argparse
import datetime
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
DEFAULT_RECYCLE_SCRIPT = r"D:\Codex\.codex\scripts\Invoke-ManagedRecycle.ps1"
DEFAULT_REMOTE_STEP_SCRIPT = r"D:\Codex\.codex\scripts\Invoke-RemoteStep.ps1"
OFFICE_AUDIT_SCRIPT = SCRIPT_DIR / "Invoke-OfficeStorageAudit.ps1"
OFFICE_CLEANUP_SCRIPT = SCRIPT_DIR / "Invoke-OfficeStorageCleanup.ps1"

HOME_PROTECTED_DIRS = (
    r"e:\_bad_cluster_quarantine_20261209",
    r"e:\steamlibrary\steamapps\common",
    r"e:\anno 1800",
    r"e:\xboxgames",
    r"g:\steamlibrary\steamapps\common",
    r"d:\agents\run-evidence",
    r"d:\agents\projects",
    r"d:\agents\work",
    r"d:\agents\knowledge-base",
    r"d:\codex\.dotnet-cli",
    r"d:\dev\dotnet-cli-home",
    r"d:\cdrive-moved",
    r"d:\hermes-data",
    r"d:\apps",
    r"d:\baidunetdiskdownload",
    r"d:\下载",
    r"d:\downloads",
    r"d:\program files (x86)\tencent\qqlive",
    r"c:\users\windows\appdata\local\claude-data",
)
HOME_PROTECTED_PREFIX_FAMILIES = (
    r"g:\assassin's creed",
    r"g:\far cry",
    r"g:\watch dogs",
    r"g:\watch_dogs",
    r"d:\xwechat_files",
    r"c:\users\windows\appdata\local\baomihua",
)
HOME_EXPECTED_HOST = "BAKER"
HOME_QQLIVE_F_DRIFT_PATH = r"F:\5c70d45702e0588a1bab2540a58ba378"
HOME_AUTH_TEXT = (
    "2026-12-24 standing automation authorization: strict green allowlist "
    "storage hygiene and automatic all-fixed-drive Recycle Bin empty"
)
OFFICE_AUTH_TEXT = HOME_AUTH_TEXT

GB = 1024 ** 3
MB = 1024 ** 2

VERSION_DIR_RE = re.compile(r"^\d+(?:\.\d+)+$")
CLAUDE_OLD_RE = re.compile(r"^claude-code-(\d+(?:\.\d+)+)-win32-x64\.exe$", re.I)
PWSH_HOOK_PIN_RE = re.compile(r"PowerShell(?:\\\\|\\|/)(\d+(?:\.\d+)+)(?:\\\\|\\|/)pwsh\.exe", re.I)


def utc_now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def version_tuple(text):
    return tuple(int(part) for part in re.findall(r"\d+", text))


def is_reparse_or_symlink(path):
    try:
        st = os.lstat(path)
    except OSError:
        return True
    if path.is_symlink():
        return True
    return bool(getattr(st, "st_reparse_tag", 0))


def dir_size_and_newest(path, max_files=250000):
    """Return (bytes, newest_mtime, file_count) without crossing symlinks/junctions."""
    total = 0
    newest = 0.0
    count = 0
    if not path.exists() or is_reparse_or_symlink(path):
        return 0, 0.0, 0
    if path.is_file():
        try:
            st = path.stat()
            return st.st_size, st.st_mtime, 1
        except OSError:
            return 0, 0.0, 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if bool(getattr(st, "st_reparse_tag", 0)):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(pathlib.Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += st.st_size
                            if st.st_mtime > newest:
                                newest = st.st_mtime
                            count += 1
                            if count >= max_files:
                                return total, newest, count
                    except OSError:
                        continue
        except OSError:
            continue
    return total, newest, count


def drive_of(path_str):
    if len(path_str) >= 2 and path_str[1] == ":":
        return path_str[0].upper()
    return ""


def assert_home_target_safe(path_str, allowed_drives=None):
    norm = os.path.normpath(path_str).lower()
    drv = drive_of(path_str)
    if not drv:
        raise ValueError(f"missing-drive:{path_str}")
    if allowed_drives is not None and drv not in {d.upper() for d in allowed_drives}:
        raise ValueError(f"non-fixed-or-unlisted-drive:{drv}:{path_str}")
    for pref in HOME_PROTECTED_DIRS:
        if norm == pref or norm.startswith(pref + "\\"):
            raise ValueError(f"protected-home-path:{path_str}")
    for fam in HOME_PROTECTED_PREFIX_FAMILIES:
        if norm == fam or norm.startswith(fam):
            raise ValueError(f"protected-home-path:{path_str}")


def resolve_pwsh(pwsh="pwsh"):
    """Resolve pwsh to an executable file path so CWD name collisions cannot cause WinError 5."""
    cand = pathlib.Path(pwsh)
    if cand.is_absolute() and cand.is_file():
        return str(cand)
    names = [pwsh] if pwsh.lower().endswith(".exe") else [pwsh + ".exe", pwsh]
    for name in names:
        found = shutil.which(name)
        if found and pathlib.Path(found).is_file():
            return found
    for raw_dir in os.environ.get("PATH", "").split(os.pathsep):
        if not raw_dir:
            continue
        base = pathlib.Path(raw_dir.strip('"'))
        for name in names:
            probe = base / name
            if probe.is_file():
                return str(probe)
    for fallback in (
        r"D:\Dev\runtimes\PowerShell\current\pwsh.exe",
        r"D:\Codex\tools\PowerShell\current\pwsh.exe",
        r"C:\Program Files\PowerShell\7\pwsh.exe",
    ):
        if pathlib.Path(fallback).is_file():
            return fallback
    return pwsh


def running_process_names(pwsh="pwsh"):
    if os.name != "nt":
        return set()
    pwsh_exe = resolve_pwsh(pwsh)
    cmd = [
        pwsh_exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
        "@(Get-Process -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name -Unique) | ConvertTo-Json -Compress",
    ]
    completed = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    if completed.returncode != 0 or not completed.stdout.strip():
        return set()
    try:
        raw = json.loads(completed.stdout.strip())
    except ValueError:
        return set()
    if isinstance(raw, str):
        return {raw.lower()}
    if isinstance(raw, list):
        return {str(x).lower() for x in raw if x}
    return set()


def read_home_volumes(pwsh="pwsh"):
    if os.name != "nt":
        return []
    pwsh_exe = resolve_pwsh(pwsh)
    cmd = [
        pwsh_exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
        "@(Get-Volume | Where-Object { $_.DriveLetter -and $_.DriveType -eq 'Fixed' -and $_.FileSystem -eq 'NTFS' } | Sort-Object DriveLetter | "
        "Select-Object DriveLetter,FileSystem,OperationalStatus,Size,SizeRemaining) | ConvertTo-Json -Compress",
    ]
    completed = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    if completed.returncode != 0 or not completed.stdout.strip():
        return []
    raw = json.loads(completed.stdout.strip())
    if isinstance(raw, dict):
        raw = [raw]
    out = []
    for row in raw:
        dl = str(row.get("DriveLetter") or "").upper()
        if not dl:
            continue
        out.append({
            "drive": dl,
            "filesystem": str(row.get("FileSystem") or "NTFS"),
            "status": str(row.get("OperationalStatus") or ""),
            "total_bytes": int(row.get("Size") or 0),
            "free_bytes": int(row.get("SizeRemaining") or 0),
        })
    return out


def check_reboot_pending():
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending",
        ):
            return True
    except OSError:
        return False


def resolve_powershell_active_version(ps_root):
    """Resolve current junction target under a PowerShell root (e.g. D:\\Dev\\runtimes\\PowerShell)."""
    cur_link = ps_root / "current"
    if not cur_link.exists():
        return None
    try:
        real = pathlib.Path(os.path.realpath(cur_link))
        if real.parent.resolve() == ps_root.resolve() and VERSION_DIR_RE.match(real.name):
            return real.name
    except OSError:
        return None
    return None


def discover_pinned_powershell_versions(d_root=pathlib.Path("D:\\"), pin_files=None):
    """Return PowerShell version directories pinned by Codex hooks or host-preflight manifest."""
    if pin_files is None:
        targets = [d_root / "Codex" / ".codex" / "hooks.json"]
        try:
            if d_root.resolve() == pathlib.Path("D:\\").resolve():
                targets.append(REPO_ROOT / "managed" / "codex-hooks" / "host-preflight-manifest.json")
        except OSError:
            pass
    else:
        targets = [pathlib.Path(p) for p in pin_files]
    pinned = set()
    for path_obj in targets:
        if not path_obj.is_file():
            continue
        try:
            text = path_obj.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError:
            continue
        for match in PWSH_HOOK_PIN_RE.finditer(text):
            pinned.add(match.group(1))
    return pinned


def read_quark_active_version(quark_root):
    ver_file = quark_root / "VERSION"
    if not ver_file.is_file():
        return None
    parts = {}
    try:
        for line in ver_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                parts[k.strip().upper()] = v.strip()
    except OSError:
        return None
    keys = ("MAJOR", "MINOR", "BUILD", "PATCH")
    if all(k in parts and parts[k].isdigit() for k in keys):
        return ".".join(parts[k] for k in keys)
    return None


def discover_home_candidates(
    *,
    c_root=pathlib.Path("C:\\"),
    d_root=pathlib.Path("D:\\"),
    e_root=pathlib.Path("E:\\"),
    f_root=pathlib.Path("F:\\"),
    g_root=pathlib.Path("G:\\"),
    user_profile=pathlib.Path(r"C:\Users\WINDOWS"),
    c_free_bytes=None,
    running_procs=None,
    now_ts=None,
    allowed_drives=None,
    enforce_drive_guard=True,
    hook_pin_files=None,
):
    """Build deterministic, strict-allowlist green cleanup candidates across all home fixed drives.

    Returns a list of dicts: {target, category, drive, estimated_bytes, reason}.
    Hard-protects E:\\_bad_cluster_quarantine_20261209, installed games on E:/G:, QQLive app,
    yellow user data, run-evidence, and protected junctions.
    """
    now_ts = float(now_ts if now_ts is not None else time.time())
    procs = {p.lower() for p in (running_procs or set())}
    day_sec = 86400.0
    candidates = []

    def maybe_add(path_obj, category, min_bytes, min_age_days, reason, skip_if_procs=()):
        if any(p.lower() in procs for p in skip_if_procs):
            return
        if not path_obj.exists() or is_reparse_or_symlink(path_obj):
            return
        target_str = str(path_obj)
        if enforce_drive_guard:
            assert_home_target_safe(target_str, allowed_drives=allowed_drives)
        sz, newest, _ = dir_size_and_newest(path_obj)
        if sz < min_bytes:
            return
        if min_age_days > 0 and newest > 0 and (now_ts - newest) < (min_age_days * day_sec):
            return
        candidates.append({
            "target": target_str,
            "category": category,
            "drive": drive_of(target_str) or "C",
            "estimated_bytes": sz,
            "reason": reason,
        })

    # --- C: strict non-elevated green allowlist ---
    local_app = user_profile / "AppData" / "Local"
    roam_app = user_profile / "AppData" / "Roaming"

    maybe_add(
        c_root / "ProgramData" / "NVIDIA Corporation" / "NVIDIA App" / "UpdateFramework" / "ota-artifacts",
        "c-nvidia-ota", 100 * MB, 7, "NVIDIA App stale OTA installer artifacts",
    )
    maybe_add(local_app / "YLH", "c-app-cache", 50 * MB, 3, "Tencent YLH WebView cache")
    maybe_add(local_app / "CrashDumps", "c-crashdumps", 50 * MB, 7, "Stale user crash dumps")
    maybe_add(local_app / "WV2RTFixed", "c-app-cache", 50 * MB, 7, "Stale WebView2 fixed runtime cache")
    maybe_add(
        local_app / "bilibili-updater", "c-updater-cache", 50 * MB, 7,
        "Stale bilibili updater installer", skip_if_procs=("bilibili",),
    )
    maybe_add(
        local_app / "DeepL_SE" / "cache", "c-app-cache", 100 * MB, 7,
        "Stale DeepL cache", skip_if_procs=("deepl",),
    )
    maybe_add(
        roam_app / "EA" / "AC" / "Cache", "c-app-cache", 100 * MB, 7,
        "Stale EA AntiCheat installer cache",
    )
    maybe_add(local_app / "NuGet", "c-dev-cache", 100 * MB, 7, "Stale NuGet local cache")
    maybe_add(user_profile / ".grok" / "downloads", "c-retired-cache", 20 * MB, 3, "Retired Grok downloads")

    # Shader caches: only clean when C: is tight (< 35 GiB) OR shader cache itself >= 2 GiB
    c_tight = c_free_bytes is not None and c_free_bytes < (35 * GB)
    d3d_dir = local_app / "D3DSCache"
    if d3d_dir.exists() and not is_reparse_or_symlink(d3d_dir):
        sz, newest, _ = dir_size_and_newest(d3d_dir)
        if (c_tight and sz >= 500 * MB) or sz >= 2 * GB:
            if newest == 0 or (now_ts - newest) >= 7 * day_sec:
                if enforce_drive_guard:
                    assert_home_target_safe(str(d3d_dir), allowed_drives=allowed_drives)
                candidates.append({
                    "target": str(d3d_dir),
                    "category": "c-shader-cache",
                    "drive": drive_of(str(d3d_dir)) or "C",
                    "estimated_bytes": sz,
                    "reason": "DirectX shader cache above threshold",
                })

    dx_dir = local_app / "NVIDIA" / "DXCache"
    if dx_dir.exists() and not is_reparse_or_symlink(dx_dir):
        dx_total, _, _ = dir_size_and_newest(dx_dir)
        if (c_tight and dx_total >= 500 * MB) or dx_total >= 2 * GB:
            try:
                for f in sorted(dx_dir.iterdir()):
                    if not f.is_file() or is_reparse_or_symlink(f):
                        continue
                    try:
                        st = f.stat()
                    except OSError:
                        continue
                    if st.st_size >= 50 * MB and (now_ts - st.st_mtime) >= 14 * day_sec:
                        if enforce_drive_guard:
                            assert_home_target_safe(str(f), allowed_drives=allowed_drives)
                        candidates.append({
                            "target": str(f),
                            "category": "c-shader-cache",
                            "drive": drive_of(str(f)) or "C",
                            "estimated_bytes": st.st_size,
                            "reason": "Inactive NVIDIA DXCache shader blob >=50MB and >=14d old",
                        })
            except OSError:
                pass

    # --- D: strict green allowlist ---
    # 1. D:\Codex\temp clean clock-countdown-* dirs (strictly excludes csharp-tests, local-package-*, .net, kb7-*)
    codex_temp = d_root / "Codex" / "temp"
    if codex_temp.is_dir() and not is_reparse_or_symlink(codex_temp):
        for entry in sorted(codex_temp.iterdir()):
            name_low = entry.name.lower()
            if entry.is_dir() and (
                name_low.startswith("clock-countdown-real-install-check-")
                or name_low.startswith("clock-countdown-installer-test-")
                or name_low.startswith("clock-countdown-install-package-")
            ):
                maybe_add(entry, "d-codex-temp", 1 * MB, 3, "Expired clock-countdown temp verification dir")

    # 2. D:\Codex\tmp proc-macro-srv* and Roslyn (keeps active skill-install-guarded)
    codex_tmp = d_root / "Codex" / "tmp"
    if codex_tmp.is_dir() and not is_reparse_or_symlink(codex_tmp):
        for entry in sorted(codex_tmp.iterdir()):
            name_low = entry.name.lower()
            if entry.is_dir() and name_low.startswith("proc-macro-srv"):
                maybe_add(
                    entry, "d-codex-tmp", 1 * MB, 3, "Stale rust-analyzer proc-macro-srv temp dir",
                    skip_if_procs=("rust-analyzer",),
                )
            elif entry.is_dir() and name_low == "roslyn":
                maybe_add(entry, "d-codex-tmp", 10 * MB, 7, "Stale Roslyn temp dir")

    # 3. D:\Temp entries older than 7 days and >= 5 MB (keeps root D:\Temp, symlinks, recent logs)
    d_temp = d_root / "Temp"
    if d_temp.is_dir() and not is_reparse_or_symlink(d_temp):
        for entry in sorted(d_temp.iterdir()):
            if is_reparse_or_symlink(entry):
                continue
            try:
                st = entry.lstat()
            except OSError:
                continue
            if (now_ts - st.st_mtime) < (7 * day_sec):
                continue
            maybe_add(entry, "d-temp-old", 5 * MB, 7, "D:\\Temp entry >=5MB and >=7d old")

    # 4. Steam NBA 2K25 replay.bin temp dir
    maybe_add(
        d_root / "Program Files (x86)" / "Steam" / "userdata" / "914665679" / "2878980" / "local" / "tmp",
        "d-steam-tmp", 100 * MB, 3, "NBA 2K25 replay.bin temp cache", skip_if_procs=("nba2k25",),
    )

    # 5. D:\claude\claude-code-*.exe: strictly keep active claude.exe + newest 1 rollback exe
    claude_dir = d_root / "claude"
    if claude_dir.is_dir() and not is_reparse_or_symlink(claude_dir):
        archived = []
        for entry in claude_dir.iterdir():
            if not entry.is_file() or is_reparse_or_symlink(entry):
                continue
            m = CLAUDE_OLD_RE.match(entry.name)
            if m:
                archived.append((version_tuple(m.group(1)), entry))
        archived.sort(key=lambda pair: pair[0], reverse=True)
        # Keep index 0 (newest rollback candidate), recycle index 1+
        for _, old_exe in archived[1:]:
            maybe_add(old_exe, "d-claude-old", 10 * MB, 3, "Superseded Claude Code binary (newest rollback retained)")

    # 6. D:\Dev\runtimes\PowerShell\7.* (and legacy D:\Codex\tools\PowerShell\7.*): keep active current target, hook-pinned versions, + newest 1 rollback version
    for ps_root in (d_root / "Dev" / "runtimes" / "PowerShell", d_root / "Codex" / "tools" / "PowerShell"):
        if ps_root.is_dir() and not is_reparse_or_symlink(ps_root):
            active_ver = resolve_powershell_active_version(ps_root)
            pinned_vers = discover_pinned_powershell_versions(d_root=d_root, pin_files=hook_pin_files)
            ver_dirs = []
            for entry in ps_root.iterdir():
                if entry.is_dir() and not is_reparse_or_symlink(entry) and VERSION_DIR_RE.match(entry.name):
                    ver_dirs.append((version_tuple(entry.name), entry))
            ver_dirs.sort(key=lambda pair: pair[0], reverse=True)
            keep_names = set()
            if active_ver:
                keep_names.add(active_ver)
            for _, vd in ver_dirs:
                if len(keep_names) < 2:
                    keep_names.add(vd.name)
            keep_names.update(pinned_vers)
            for _, vd in ver_dirs:
                if vd.name not in keep_names:
                    maybe_add(vd, "d-pwsh-old", 10 * MB, 7, "Superseded PowerShell 7 version (active + 1 rollback retained)")

    # 7. D:\Quark\<ver>: keep VERSION active dir + any dir modified in last 7 days
    quark_root = d_root / "Quark"
    if quark_root.is_dir() and not is_reparse_or_symlink(quark_root):
        active_q = read_quark_active_version(quark_root)
        if active_q:
            for entry in sorted(quark_root.iterdir()):
                if (
                    entry.is_dir()
                    and not is_reparse_or_symlink(entry)
                    and VERSION_DIR_RE.match(entry.name)
                    and entry.name != active_q
                ):
                    maybe_add(
                        entry, "d-quark-old", 50 * MB, 7,
                        f"Superseded Quark version (active={active_q})",
                        skip_if_procs=("quark", "new_quark"),
                    )

    # 8. BaiduNetdisk AutoUpdate Download + huggingface-cache
    maybe_add(
        d_root / "Users" / "WINDOWS" / "AppData" / "Roaming" / "baidu" / "BaiduNetdisk" / "AutoUpdate" / "Download",
        "d-updater-cache", 50 * MB, 7, "BaiduNetdisk AutoUpdate installer cache",
        skip_if_procs=("baidunetdisk",),
    )
    maybe_add(d_root / "huggingface-cache", "d-dev-cache", 100 * MB, 14, "Stale HuggingFace cache")

    # --- E:, F:, G: strict cache-only allowlist (NEVER touches games or E:\_bad_cluster_quarantine_20261209) ---
    maybe_add(
        f_root / "5c70d45702e0588a1bab2540a58ba378",
        "f-qqlive-cache-drift", 50 * MB, 0,
        "QQLive HLS cache drifted back onto F: (cleaned per all-drives authorization)",
        skip_if_procs=("qqlive", "qqliveservice", "qqlivelcservice"),
    )
    for drv_tag, root_obj in (("e", e_root), ("g", g_root)):
        maybe_add(
            root_obj / "SteamLibrary" / "steamapps" / "temp",
            f"{drv_tag}-steam-temp", 50 * MB, 7,
            f"Stale Steam temp directory on {drv_tag.upper()}:",
            skip_if_procs=("steam",),
        )

    return candidates


def run_home_cli_caches(mode, d_root=pathlib.Path("D:\\"), user_profile=pathlib.Path(r"C:\Users\WINDOWS")):
    """Inspect or clean official CLI caches when above threshold."""
    specs = [
        ("npm", d_root / "Codex" / ".cache" / "npm", 500 * MB, ["npm.cmd", "cache", "clean", "--force"]),
        ("uv", d_root / "uv" / "cache", 500 * MB, ["uv", "cache", "clean"]),
        ("pip", d_root / "pip-cache", 100 * MB, ["py", "-3", "-m", "pip", "cache", "purge"]),
        ("go", user_profile / "AppData" / "Local" / "go-build", 100 * MB, ["go", "clean", "-cache"]),
    ]
    rows = []
    freed_total = 0
    for name, path_obj, thresh, cmd in specs:
        before_bytes, _, _ = dir_size_and_newest(path_obj)
        row = {
            "name": name,
            "path": str(path_obj),
            "threshold_bytes": thresh,
            "before_bytes": before_bytes,
            "after_bytes": before_bytes,
            "freed_bytes": 0,
            "action": "skip-below-threshold" if before_bytes < thresh else ("would-clean" if mode == "audit" else "pending"),
            "exit_code": None,
        }
        if before_bytes >= thresh and mode == "apply":
            exe = shutil.which(cmd[0])
            if not exe:
                row["action"] = "tool-missing"
            else:
                res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
                after_bytes, _, _ = dir_size_and_newest(path_obj)
                freed = max(0, before_bytes - after_bytes)
                row["after_bytes"] = after_bytes
                row["freed_bytes"] = freed
                row["exit_code"] = res.returncode
                row["action"] = "cleaned" if res.returncode == 0 else ("partial" if freed > 0 else "failed")
                freed_total += freed
        rows.append(row)
    return rows, freed_total


HOME_RECYCLE_SESSION_PWSH = r"""
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

$cfg = [Console]::In.ReadToEnd() | ConvertFrom-Json
$entry = [string]$cfg.recycleScript
$purpose = [string]$cfg.purpose
$auth = [string]$cfg.authorization
$emptyDrives = @($cfg.emptyDrives)
$targets = @($cfg.targets)

function Invoke-JsonStep([hashtable]$StepParams) {
    $raw = @(& $entry @StepParams 2>&1 | ForEach-Object { [string]$_ })
    $line = ($raw | Where-Object { $_.Trim().StartsWith('{') } | Select-Object -Last 1)
    if (-not $line) { return $null }
    return ($line | ConvertFrom-Json)
}

function Invoke-EmptyDrive([string]$dl) {
    $ec = Invoke-JsonStep @{ Mode='EmptyCheck'; DriveLetter=$dl }
    if ($null -eq $ec -or $ec.status -ne 'empty-checked') {
        return [pscustomobject]@{ drive=$dl; status='check-failed'; reason=$ec.PSObject.Properties['reason']?.Value; before_bytes=0; after_bytes=$null; after_items=$null }
    }
    $bItems = [int]($ec.bin.PSObject.Properties['items']?.Value ?? 0)
    $bBytes = [int64]($ec.bin.PSObject.Properties['bytes']?.Value ?? 0)
    if ($bItems -eq 0 -and $bBytes -eq 0) {
        return [pscustomobject]@{ drive=$dl; status='already-empty'; reason=$null; before_bytes=[int64]0; after_bytes=[int64]0; after_items=0 }
    }
    $ep = Invoke-JsonStep @{ Mode='EmptyPlan'; DriveLetter=$dl; Purpose=$purpose; Authorization=$auth }
    if ($null -eq $ep -or $ep.status -ne 'empty-planned') {
        return [pscustomobject]@{ drive=$dl; status='plan-failed'; reason=$ep.PSObject.Properties['reason']?.Value; before_bytes=$bBytes; after_bytes=$bBytes; after_items=$bItems }
    }
    $ea = Invoke-JsonStep @{ Mode='EmptyApply'; PlanPath=$ep.planPath; ApprovedPlanSha256=$ep.planSha256; EvidenceRoot=$ep.evidenceRoot; ConfirmEmptyRecycleBin=$true }
    if ($null -eq $ea -or $ea.status -ne 'emptied') {
        return [pscustomobject]@{ drive=$dl; status='empty-failed'; reason=$ea.PSObject.Properties['reason']?.Value; before_bytes=$bBytes; after_bytes=$bBytes; after_items=$bItems }
    }
    $ab = $ea.PSObject.Properties['binAfter']?.Value
    return [pscustomobject]@{
        drive=$dl; status='emptied'; reason=$null; before_bytes=$bBytes;
        after_bytes=[int64]($ab.PSObject.Properties['bytes']?.Value ?? 0);
        after_items=[int]($ab.PSObject.Properties['items']?.Value ?? 0)
    }
}

$items = @()
$succeeded = 0
$failed = 0
$movedTotal = [int64]0
$midEmpties = @()

foreach ($t in $targets) {
    $dl = ([string]$t).Substring(0,1).ToUpperInvariant()
    $chk = Invoke-JsonStep @{ Mode='Check'; TargetPath=[string]$t }
    if ($null -ne $chk -and $chk.status -eq 'refused' -and $chk.reason -eq 'bin-not-ready' -and ($emptyDrives -contains $dl)) {
        $mid = Invoke-EmptyDrive $dl
        $midEmpties += $mid
        if ($mid.status -eq 'emptied') {
            $chk = Invoke-JsonStep @{ Mode='Check'; TargetPath=[string]$t }
        }
    }
    if ($null -eq $chk -or $chk.status -ne 'checked') {
        $failed++
        $items += [pscustomobject]@{ target=[string]$t; status='refused'; reason=($chk.PSObject.Properties['reason']?.Value ?? 'no-json'); bytes=[int64]0 }
        continue
    }
    $pln = Invoke-JsonStep @{ Mode='Plan'; TargetPath=[string]$t; Purpose=$purpose; Authorization=$auth }
    if ($null -eq $pln -or $pln.status -ne 'planned') {
        $failed++
        $items += [pscustomobject]@{ target=[string]$t; status='plan-failed'; reason=($pln.PSObject.Properties['reason']?.Value ?? 'no-json'); bytes=[int64]0 }
        continue
    }
    $app = Invoke-JsonStep @{ Mode='Apply'; PlanPath=$pln.planPath; ApprovedPlanSha256=$pln.planSha256; ConfirmRecycle=$true }
    if ($null -ne $app -and $app.status -eq 'recycled') {
        $tb = [int64]($chk.PSObject.Properties['totalBytes']?.Value ?? 0)
        $movedTotal += $tb
        $succeeded++
        $items += [pscustomobject]@{ target=[string]$t; status='recycled'; reason=$null; bytes=$tb }
    } else {
        $failed++
        $items += [pscustomobject]@{ target=[string]$t; status='apply-failed'; reason=($app.PSObject.Properties['reason']?.Value ?? 'no-json'); bytes=[int64]0 }
    }
}

$finalBins = @{}
foreach ($dl in $emptyDrives) {
    $finalBins[$dl] = Invoke-EmptyDrive $dl
}

$global:LASTEXITCODE = 0
[pscustomobject]@{
    attempted = $targets.Count
    succeeded = $succeeded
    failed = $failed
    moved_bytes = $movedTotal
    items = $items
    mid_empties = $midEmpties
    recycle_bins = $finalBins
} | ConvertTo-Json -Depth 6 -Compress
"""


def execute_home_recycle_session(targets, empty_drives, recycle_script=DEFAULT_RECYCLE_SCRIPT, pwsh="pwsh"):
    norm_drives = [dl.upper() for dl in empty_drives]
    for t in targets:
        assert_home_target_safe(t, allowed_drives=norm_drives)
    payload = json.dumps({
        "recycleScript": recycle_script,
        "purpose": "Daily scheduled home storage hygiene (strict green allowlist, all fixed drives)",
        "authorization": HOME_AUTH_TEXT,
        "emptyDrives": norm_drives,
        "targets": targets,
    }, ensure_ascii=False)
    completed = subprocess.run(
        [resolve_pwsh(pwsh), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", HOME_RECYCLE_SESSION_PWSH],
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"home-recycle-session-failed rc={completed.returncode}: {completed.stderr.strip()[:400]}")
    lines = [ln for ln in completed.stdout.splitlines() if ln.strip().startswith("{")]
    if not lines:
        raise RuntimeError(f"home-recycle-session-no-json: {completed.stderr.strip()[:400]}")
    return json.loads(lines[-1])


def check_home_recycle_bins_readonly(drives=("C", "D"), recycle_script=DEFAULT_RECYCLE_SCRIPT, pwsh="pwsh"):
    drive_list = [dl.upper() for dl in drives]
    ps = (
        "$PSNativeCommandUseErrorActionPreference = $false; "
        "$cfg = [Console]::In.ReadToEnd() | ConvertFrom-Json; "
        "$entry = [string]$cfg.entry; "
        "$out = @{}; "
        "foreach ($dl in @($cfg.drives)) { "
        "  $raw = @(& $entry -Mode EmptyCheck -DriveLetter $dl 2>&1 | ForEach-Object { [string]$_ }); "
        "  $line = ($raw | Where-Object { $_.Trim().StartsWith('{') } | Select-Object -Last 1); "
        "  if ($line) { $o = $line | ConvertFrom-Json; $out[$dl] = @{status=$o.status; before_bytes=[int64]($o.bin.bytes ?? 0); after_bytes=[int64]($o.bin.bytes ?? 0); after_items=[int]($o.bin.items ?? 0)} } "
        "}; "
        "$global:LASTEXITCODE = 0; $out | ConvertTo-Json -Depth 4 -Compress"
    )
    completed = subprocess.run(
        [resolve_pwsh(pwsh), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ps],
        input=json.dumps({"entry": recycle_script, "drives": drive_list}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    if completed.returncode != 0:
        return {}
    lines = [ln for ln in completed.stdout.splitlines() if ln.strip().startswith("{")]
    return json.loads(lines[-1]) if lines else {}


def run_home(run_directory, mode="apply", output_path=None, pwsh="pwsh", recycle_script=DEFAULT_RECYCLE_SCRIPT):
    started = utc_now_iso()
    run_dir = pathlib.Path(run_directory).resolve()
    run_id = run_dir.name
    computer_name = os.environ.get("COMPUTERNAME", "")
    identity_ok = computer_name.upper() == HOME_EXPECTED_HOST

    vols_before = read_home_volumes(pwsh=pwsh)
    vol_map_before = {v["drive"]: v for v in vols_before}
    fixed_drives = sorted(vol_map_before.keys())
    c_free_before = vol_map_before.get("C", {}).get("free_bytes")

    procs = running_process_names(pwsh=pwsh)
    f_drift_before = pathlib.Path(HOME_QQLIVE_F_DRIFT_PATH).exists()
    candidates = discover_home_candidates(
        c_free_bytes=c_free_before,
        running_procs=procs,
        allowed_drives=fixed_drives,
    )
    cli_rows, cli_freed = run_home_cli_caches(mode)

    warnings = []
    alerts = []

    if mode == "apply":
        rec_res = execute_home_recycle_session(
            [c["target"] for c in candidates],
            fixed_drives,
            recycle_script=recycle_script,
            pwsh=pwsh,
        )
        recycle_bins = rec_res.get("recycle_bins") or {}
        recycled_block = {
            "attempted": int(rec_res.get("attempted") or 0),
            "succeeded": int(rec_res.get("succeeded") or 0),
            "failed": int(rec_res.get("failed") or 0),
            "bytes": int(rec_res.get("moved_bytes") or 0),
            "items": rec_res.get("items") or [],
        }
        if recycled_block["failed"] > 0:
            warnings.append(f"home-recycle-skipped-or-failed:{recycled_block['failed']}")
    else:
        recycle_bins = check_home_recycle_bins_readonly(fixed_drives, recycle_script=recycle_script, pwsh=pwsh)
        recycled_block = {
            "attempted": len(candidates),
            "succeeded": 0,
            "failed": 0,
            "bytes": sum(c["estimated_bytes"] for c in candidates),
            "items": [
                {"target": c["target"], "status": "would-recycle", "reason": c["reason"], "bytes": c["estimated_bytes"]}
                for c in candidates
            ],
        }

    vols_after = read_home_volumes(pwsh=pwsh)
    vol_map_after = {v["drive"]: v for v in vols_after}

    volumes_out = []
    net_gain_all = 0
    for dl in sorted(set(vol_map_before) | set(vol_map_after)):
        vb = vol_map_before.get(dl, {})
        va = vol_map_after.get(dl, vb)
        fb = int(vb.get("free_bytes") or 0)
        fa = int(va.get("free_bytes") or 0)
        gain = fa - fb
        if dl in fixed_drives:
            net_gain_all += max(0, gain)
        volumes_out.append({
            "drive": dl,
            "status": va.get("status") or vb.get("status") or "",
            "total_bytes": int(va.get("total_bytes") or vb.get("total_bytes") or 0),
            "free_before_bytes": fb,
            "free_after_bytes": fa,
            "net_gain_bytes": gain,
        })

    # Health & drift checks + quarantine integrity verification
    if f_drift_before:
        if pathlib.Path(HOME_QQLIVE_F_DRIFT_PATH).exists():
            alerts.append("qqlive-f-drive-cache-drift-detected")
        else:
            warnings.append("qqlive-f-drive-cache-drift-cleaned")
    c_free_after = vol_map_after.get("C", {}).get("free_bytes")
    if c_free_after is not None and c_free_after < 25 * GB:
        warnings.append(f"c-drive-low-free-gb:{round(c_free_after / GB, 2)}")
    if check_reboot_pending():
        warnings.append("reboot-pending-dism-deferred")

    active_ps = (
        resolve_powershell_active_version(pathlib.Path(r"D:\Dev\runtimes\PowerShell"))
        or resolve_powershell_active_version(pathlib.Path(r"D:\Codex\tools\PowerShell"))
    )
    if active_ps:
        for pinned_ver in sorted(discover_pinned_powershell_versions()):
            if pinned_ver != active_ps:
                warnings.append(f"powershell-hook-pin-drift:{pinned_ver}->current:{active_ps}")

    quarantine_ok = (not pathlib.Path("E:\\").exists()) or pathlib.Path(r"E:\_bad_cluster_quarantine_20261209").exists()
    if not quarantine_ok:
        alerts.append("e-bad-cluster-quarantine-missing")

    # Verify bin empty outcomes across ALL fixed NTFS drives in apply mode
    bins_ok = True
    if mode == "apply":
        for dl in fixed_drives:
            binfo = recycle_bins.get(dl)
            if not isinstance(binfo, dict) or binfo.get("status") not in ("emptied", "already-empty") or binfo.get("after_bytes") != 0:
                bins_ok = False
                warnings.append(f"recycle-bin-not-empty:{dl}")

    emptied_bin_bytes = sum(
        int((recycle_bins.get(dl) or {}).get("before_bytes") or 0)
        for dl in fixed_drives
        if (recycle_bins.get(dl) or {}).get("status") == "emptied"
    )
    reported_freed = max(0, net_gain_all) if mode == "apply" else 0
    if mode == "apply" and reported_freed == 0 and (cli_freed + emptied_bin_bytes) > 0:
        reported_freed = cli_freed + emptied_bin_bytes

    ok = bool(identity_ok and bins_ok and quarantine_ok)
    if not ok:
        status = "failed"
    elif alerts or warnings:
        status = "warn"
    elif reported_freed > 0 or recycled_block["succeeded"] > 0:
        status = "cleaned"
    else:
        status = "clean"

    result = {
        "schema_version": 1,
        "run_id": run_id,
        "target": "home",
        "mode": mode,
        "ok": ok,
        "status": status,
        "identity_verified": identity_ok,
        "computer_name": computer_name,
        "protected_paths_untouched": quarantine_ok,
        "allowed_empty_drives": fixed_drives,
        "freed_bytes": int(reported_freed),
        "cli_clean": cli_rows,
        "recycled": recycled_block,
        "recycle_bins": recycle_bins,
        "volumes": volumes_out,
        "alerts": alerts,
        "warnings": warnings,
        "started_at": started,
        "finished_at": utc_now_iso(),
    }

    out_file = pathlib.Path(output_path) if output_path else (run_dir / "home-storage-cleanup.json")
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def run_office(
    run_directory,
    mode="apply",
    output_path=None,
    pwsh="pwsh",
    remote_step_script=DEFAULT_REMOTE_STEP_SCRIPT,
):
    started = utc_now_iso()
    run_dir = pathlib.Path(run_directory).resolve()
    run_id = run_dir.name
    payload_script = OFFICE_CLEANUP_SCRIPT if mode == "apply" else OFFICE_AUDIT_SCRIPT
    raw_out_path = run_dir / f"office-storage-{mode}.raw.txt"

    cmd = [
        resolve_pwsh(pwsh), "-NoLogo", "-NoProfile", "-NonInteractive", "-File", remote_step_script,
        "-Target", "office",
        "-ScriptPath", str(payload_script),
        "-OutputPath", str(raw_out_path),
        "-TimeoutSeconds", "300",
        "-IncludeOutput",
    ]
    if mode == "apply":
        cmd.append("-WriteOperation")

    completed = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=340)
    summary_lines = [ln for ln in completed.stdout.splitlines() if ln.strip().startswith("{")]
    outer = None
    if summary_lines:
        try:
            outer = json.loads(summary_lines[-1])
        except ValueError:
            outer = None

    inner = None
    if isinstance(outer, dict) and outer.get("status") == "ok" and outer.get("output"):
        out_text = str(outer["output"])
        # If truncated in summary JSON, read full raw_out_path
        if outer.get("outputTruncated") and raw_out_path.is_file():
            out_text = raw_out_path.read_text(encoding="utf-8-sig", errors="replace")
        inner_lines = [ln for ln in out_text.splitlines() if ln.strip().startswith("{")]
        if inner_lines:
            try:
                inner = json.loads(inner_lines[-1])
            except ValueError:
                inner = None

    if completed.returncode != 0 or not isinstance(inner, dict):
        result = {
            "schema_version": 1,
            "run_id": run_id,
            "target": "office",
            "mode": mode,
            "ok": False,
            "status": "failed",
            "identity_verified": False,
            "computer_name": "",
            "protected_paths_untouched": True,
            "allowed_empty_drives": [],
            "freed_bytes": 0,
            "cli_clean": [],
            "recycled": {"attempted": 0, "succeeded": 0, "failed": 0, "bytes": 0, "items": []},
            "recycle_bins": {},
            "volumes": [],
            "alerts": ["office-remote-step-failed"],
            "warnings": [f"remote-exit:{completed.returncode}"],
            "remote_summary": outer,
            "started_at": started,
            "finished_at": utc_now_iso(),
        }
    else:
        inner["schema_version"] = 1
        inner["run_id"] = run_id
        inner["target"] = "office"
        inner["mode"] = mode
        inner["started_at"] = inner.get("started_at") or started
        inner["finished_at"] = utc_now_iso()
        result = inner

    out_file = pathlib.Path(output_path) if output_path else (run_dir / "office-storage-cleanup.json")
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Managed dual-host storage hygiene runner.")
    sub = parser.add_subparsers(dest="host", required=True)
    for host in ("home", "office"):
        p = sub.add_parser(host)
        p.add_argument("--run-directory", required=True)
        p.add_argument("--mode", choices=("audit", "apply"), default="apply")
        p.add_argument("--output")
        p.add_argument("--pwsh", default="pwsh")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if args.host == "home":
        res = run_home(args.run_directory, mode=args.mode, output_path=args.output, pwsh=args.pwsh)
    else:
        res = run_office(args.run_directory, mode=args.mode, output_path=args.output, pwsh=args.pwsh)
    compact = {
        "ok": res["ok"],
        "status": res["status"],
        "target": res["target"],
        "mode": res["mode"],
        "freed_bytes": res.get("freed_bytes", 0),
        "recycled_succeeded": (res.get("recycled") or {}).get("succeeded", 0),
        "recycled_failed": (res.get("recycled") or {}).get("failed", 0),
        "alerts": res.get("alerts", []),
        "warnings": res.get("warnings", []),
    }
    print(json.dumps(compact, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
