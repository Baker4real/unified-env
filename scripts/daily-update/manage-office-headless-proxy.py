#!/usr/bin/env python3
"""Session-0 unattended headless sing-box proxy manager & GUI handoff guard for Office (ban-gong-shi).

Runs under NT AUTHORITY\\SYSTEM via scheduled task `\\Codex Office Headless Proxy Guard`
(BootTrigger PT10S + LogonTrigger PT0S + TimeTrigger PT2M, MultipleInstancesPolicy=Queue).

Behavior:
- Pre-logon / Lock Screen (0 interactive user sessions, v2rayN.exe absent, maint.lock free):
  Syncs an isolated binary copy (`sing-box-headless.exe`, never `sing-box.exe`) and isolated
  config (`config-headless.json` with separate `cache-headless.db`) from v2rayN's last known-good
  `binConfigs/config.json`, validates via `check -c`, starts it detached in Session 0 listening on
  127.0.0.1:10808 + 127.0.0.1:10813, ensures Machine proxy env, and triggers Huanling v2 optimizer.
- Interactive session present (Active OR Disconnected locked desktop) OR v2rayN.exe running OR
  maint.lock held:
  Immediately yields by stopping ONLY exact-path `sing-box-headless.exe` and waiting until
  10808/10813 are released so v2rayN GUI, FailSafe, and maintenance restarts never collide.

Never modifies `V2rayNOps.ps1`, `Health.ps1`, `guiNDB.db`, or `v2rayN`'s own `cache.db`.
"""
from __future__ import annotations

import argparse
import copy
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import hashlib
import json
import msvcrt
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(r"D:\SysTools\office-headless-proxy")
EVID_DIR = Path(r"D:\agents\run-evidence\office-headless-proxy")
V2_ROOT = Path(r"D:\v2rayN-windows-64")
V2_GUI_EXE = V2_ROOT / "v2rayN.exe"
V2_EXE = V2_ROOT / "bin" / "sing_box" / "sing-box.exe"
V2_CFG = V2_ROOT / "binConfigs" / "config.json"
MAINT_LOCK = Path(r"D:\Codex\.codex\cache\office-v2rayn-update\maint.lock")

HEADLESS_EXE_NAME = "sing-box-headless.exe"
HEADLESS_EXE = ROOT / HEADLESS_EXE_NAME
HEADLESS_CFG = ROOT / "config-headless.json"
HEADLESS_CACHE_DB = ROOT / "cache-headless.db"
HEADLESS_LOG = EVID_DIR / "sing-box-headless.log"
STATUS_JSON = EVID_DIR / "latest.json"
PID_FILE = ROOT / "headless.pid"
LOCK_FILE = ROOT / "headless.lock"

HUANLING_OPT = Path(r"D:\Codex\.codex\tools\office-v2rayn\optimize_huanling_route.py")
PYTHON_EXE = Path(r"D:\Dev\runtimes\python\3.15\python.exe")

SOCKS_PORT = 10808
CLASH_API_PORT = 10813
PROXY_URL = f"http://127.0.0.1:{SOCKS_PORT}"
NO_PROXY_VAL = "localhost,127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10,.local,.ts.net"
MAX_LOG_BYTES = 2 * 1024 * 1024

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DETACHED_PROCESS = 0x00000008 if os.name == "nt" else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if os.name == "nt" else 0

NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# WTS Session states
_WTS_ACTIVE = 0
_WTS_CONNECTED = 1
_WTS_DISCONNECTED = 4
_WTS_USER_NAME = 5
_WTS_STATE_NAMES = {
    0: "Active",
    1: "Connected",
    2: "ConnectQuery",
    3: "Shadow",
    4: "Disconnected",
    5: "Idle",
    6: "Listen",
    7: "Reset",
    8: "Down",
    9: "Init",
}


class _WTS_SESSION_INFOW(ctypes.Structure):
    _fields_ = [
        ("SessionId", wt.DWORD),
        ("pWinStationName", wt.LPWSTR),
        ("State", ctypes.c_int),
    ]


def list_interactive_user_sessions() -> list[dict]:
    """Return interactive Windows user sessions (Active/Connected/Disconnected with non-empty username)."""
    if os.name != "nt":
        return []
    wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
    wtsapi32.WTSEnumerateSessionsW.argtypes = [
        wt.HANDLE, wt.DWORD, wt.DWORD,
        ctypes.POINTER(ctypes.POINTER(_WTS_SESSION_INFOW)),
        ctypes.POINTER(wt.DWORD),
    ]
    wtsapi32.WTSEnumerateSessionsW.restype = wt.BOOL
    wtsapi32.WTSQuerySessionInformationW.argtypes = [
        wt.HANDLE, wt.DWORD, ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wt.DWORD),
    ]
    wtsapi32.WTSQuerySessionInformationW.restype = wt.BOOL
    wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    wtsapi32.WTSFreeMemory.restype = None

    p_info = ctypes.POINTER(_WTS_SESSION_INFOW)()
    count = wt.DWORD(0)
    if not wtsapi32.WTSEnumerateSessionsW(None, 0, 1, ctypes.byref(p_info), ctypes.byref(count)):
        return []

    sessions: list[dict] = []
    try:
        for i in range(count.value):
            entry = p_info[i]
            sid = int(entry.SessionId)
            state = int(entry.State)
            if sid == 0 or state not in (_WTS_ACTIVE, _WTS_CONNECTED, _WTS_DISCONNECTED):
                continue
            buf = ctypes.c_void_p()
            nbytes = wt.DWORD(0)
            user = ""
            if wtsapi32.WTSQuerySessionInformationW(None, sid, _WTS_USER_NAME, ctypes.byref(buf), ctypes.byref(nbytes)):
                try:
                    if buf.value:
                        user = ctypes.wstring_at(buf.value).strip()
                finally:
                    wtsapi32.WTSFreeMemory(buf)
            if user:
                sessions.append({
                    "sessionId": sid,
                    "user": user,
                    "state": _WTS_STATE_NAMES.get(state, str(state)),
                })
    finally:
        wtsapi32.WTSFreeMemory(p_info)
    return sessions


def _enumerate_process_paths() -> list[tuple[int, str]]:
    """Return list of (pid, full_image_path) for accessible processes via Win32 EnumProcesses."""
    if os.name != "nt":
        return []
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    size = 2048
    while True:
        arr = (wt.DWORD * size)()
        needed = wt.DWORD(0)
        if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr), ctypes.byref(needed)):
            return []
        count = needed.value // ctypes.sizeof(wt.DWORD)
        if count < size:
            break
        size *= 2

    out: list[tuple[int, str]] = []
    buf = ctypes.create_unicode_buffer(1024)
    for i in range(count):
        pid = int(arr[i])
        if pid <= 4:
            continue
        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            continue
        try:
            length = wt.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(length)):
                out.append((pid, buf.value))
        finally:
            kernel32.CloseHandle(h)
    return out


def _pids_matching_path(target: Path) -> list[int]:
    try:
        want = str(target.resolve()).casefold()
    except Exception:
        want = str(target).casefold()
    matched: list[int] = []
    for pid, img in _enumerate_process_paths():
        try:
            if str(Path(img).resolve()).casefold() == want:
                matched.append(pid)
        except Exception:
            if img.casefold() == want:
                matched.append(pid)
    return matched


def is_v2rayn_running() -> bool:
    return bool(_pids_matching_path(V2_GUI_EXE))


def get_running_headless_pids() -> list[int]:
    return _pids_matching_path(HEADLESS_EXE)


def is_maint_lock_held() -> bool:
    """Return True if V2rayNOps.ps1 currently holds an exclusive lock on maint.lock."""
    if os.name != "nt" or not MAINT_LOCK.is_file():
        return False
    GENERIC_READ = 0x80000000
    OPEN_EXISTING = 3
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    ERROR_SHARING_VIOLATION = 32
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wt.HANDLE
    h = kernel32.CreateFileW(str(MAINT_LOCK), GENERIC_READ, 0, None, OPEN_EXISTING, 0, None)
    if h == INVALID_HANDLE_VALUE or not h:
        return ctypes.get_last_error() == ERROR_SHARING_VIOLATION
    kernel32.CloseHandle(h)
    return False


def is_port_listening(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=0.4):
            return True
    except OSError:
        return False


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_headless_config(v2_config: dict, cache_db_path: Path) -> dict:
    """Clone v2rayN's compiled sing-box config with an isolated cache.db path."""
    cfg = copy.deepcopy(v2_config)
    exp = cfg.setdefault("experimental", {})
    cache = exp.setdefault("cache_file", {})
    cache["enabled"] = True
    cache["path"] = str(cache_db_path)
    return cfg


def sync_headless_binary() -> tuple[bool, bool]:
    """Ensure HEADLESS_EXE matches V2_EXE. Returns (exists, changed)."""
    if not V2_EXE.is_file():
        return HEADLESS_EXE.is_file(), False
    ROOT.mkdir(parents=True, exist_ok=True)
    if HEADLESS_EXE.is_file():
        if file_sha256(V2_EXE) == file_sha256(HEADLESS_EXE):
            return True, False
    tmp = HEADLESS_EXE.with_suffix(".exe.tmp")
    shutil.copy2(V2_EXE, tmp)
    os.replace(tmp, HEADLESS_EXE)
    return True, True


def validate_singbox_config(binary: Path, cfg_path: Path) -> tuple[bool, str]:
    try:
        p = subprocess.run(
            [str(binary), "check", "-c", str(cfg_path)],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
        if p.returncode == 0:
            return True, ""
        return False, ((p.stderr or p.stdout or "")[:300]).strip()
    except Exception as exc:
        return False, f"{type(exc).__name__}:{exc}"


def stop_headless_process(*, wait_seconds: float = 6.0) -> dict:
    """Stop ONLY exact-path sing-box-headless.exe processes and wait for port release."""
    pids = get_running_headless_pids()
    if not pids:
        try:
            PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        return {"stopped": False, "pids": []}

    if os.name == "nt":
        PROCESS_TERMINATE = 0x0001
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        for pid in pids:
            h = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
            if h:
                try:
                    kernel32.TerminateProcess(h, 0)
                finally:
                    kernel32.CloseHandle(h)

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if not get_running_headless_pids() and not is_port_listening(SOCKS_PORT) and not is_port_listening(CLASH_API_PORT):
            break
        time.sleep(0.15)

    try:
        PID_FILE.unlink(missing_ok=True)
    except Exception:
        pass
    return {"stopped": True, "pids": pids, "remaining": get_running_headless_pids()}


def _rotate_log_if_needed(path: Path) -> None:
    try:
        if path.is_file() and path.stat().st_size > MAX_LOG_BYTES:
            bak = path.with_suffix(".log.1")
            os.replace(path, bak)
    except Exception:
        pass


def start_headless_process(binary: Path, cfg_path: Path, *, wait_seconds: float = 12.0) -> tuple[bool, int | None, str]:
    EVID_DIR.mkdir(parents=True, exist_ok=True)
    _rotate_log_if_needed(HEADLESS_LOG)
    log_fh = HEADLESS_LOG.open("ab")
    try:
        proc = subprocess.Popen(
            [str(binary), "run", "-c", str(cfg_path)],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
            close_fds=True,
        )
    finally:
        log_fh.close()

    try:
        PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    except Exception:
        pass

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False, None, f"exited-early:rc={proc.returncode}"
        if is_port_listening(SOCKS_PORT) and is_port_listening(CLASH_API_PORT):
            try:
                with NO_PROXY_OPENER.open(f"http://127.0.0.1:{CLASH_API_PORT}/version", timeout=0.8) as r:
                    if r.status == 200:
                        return True, proc.pid, ""
            except Exception:
                pass
        time.sleep(0.25)

    stop_headless_process(wait_seconds=3.0)
    return False, None, "readiness-timeout"


def ensure_machine_proxy_env() -> bool:
    """Ensure Machine-scope HTTP_PROXY/HTTPS_PROXY/NO_PROXY point to 127.0.0.1:10808."""
    if os.name != "nt":
        return False
    import winreg

    desired = {
        "HTTP_PROXY": PROXY_URL,
        "HTTPS_PROXY": PROXY_URL,
        "NO_PROXY": NO_PROXY_VAL,
    }
    changed = False
    key_path = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
            for name, val in desired.items():
                try:
                    cur, _ = winreg.QueryValueEx(k, name)
                except FileNotFoundError:
                    cur = None
                if cur != val:
                    winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
                    changed = True
        if changed:
            HWND_BROADCAST = 0xFFFF
            WM_SETTINGCHANGE = 0x001A
            SMTO_ABORTIFHUNG = 0x0002
            ctypes.windll.user32.SendMessageTimeoutW(
                HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment", SMTO_ABORTIFHUNG, 2000, None
            )
    except Exception:
        pass
    return changed


def trigger_huanling_optimizer() -> str:
    """Trigger Huanling v2 optimizer in background (non-fatal) after headless daemon startup."""
    if not HUANLING_OPT.is_file() or not PYTHON_EXE.is_file():
        return "missing-optimizer"
    try:
        subprocess.Popen(
            [str(PYTHON_EXE), "-B", "-I", "-X", "utf8", str(HUANLING_OPT), "--force", "--force-bw", "--wait-api", "15"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
            close_fds=True,
        )
        return "triggered"
    except Exception as exc:
        return f"trigger-failed:{type(exc).__name__}"


def save_status(summary: dict) -> None:
    try:
        EVID_DIR.mkdir(parents=True, exist_ok=True)
        tmp = STATUS_JSON.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, STATUS_JSON)
    except Exception:
        pass


class _ExclusiveFileLock:
    def __init__(self, path: Path, wait_seconds: float = 15.0) -> None:
        self.path = path
        self.wait_seconds = wait_seconds
        self.fh = None

    def __enter__(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = self.path.open("a+b")
        deadline = time.monotonic() + self.wait_seconds
        while True:
            try:
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                if time.monotonic() >= deadline:
                    self.fh.close()
                    self.fh = None
                    return False
                time.sleep(0.15)

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.fh is not None:
            try:
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            try:
                self.fh.close()
            except Exception:
                pass
            self.fh = None


def collect_status() -> dict:
    return {
        "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "host": os.environ.get("COMPUTERNAME", ""),
        "interactiveSessions": list_interactive_user_sessions(),
        "v2rayNRunning": is_v2rayn_running(),
        "maintLockHeld": is_maint_lock_held(),
        "headlessPids": get_running_headless_pids(),
        "port10808": is_port_listening(SOCKS_PORT),
        "port10813": is_port_listening(CLASH_API_PORT),
        "v2ConfigExists": V2_CFG.is_file(),
        "headlessBinExists": HEADLESS_EXE.is_file(),
    }


def reconcile(*, mode: str = "sync", dry_run: bool = False) -> tuple[int, dict]:
    t0 = time.monotonic()
    summary: dict = {
        "schemaVersion": 1,
        "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "host": os.environ.get("COMPUTERNAME", ""),
        "mode": mode,
        "dryRun": dry_run,
        "status": "ok",
        "action": "none",
        "reason": "",
    }

    if mode == "status":
        summary.update(collect_status())
        summary["action"] = "status"
        summary["elapsedMs"] = int((time.monotonic() - t0) * 1000)
        return 0, summary

    if mode == "yield":
        res = {"stopped": False, "pids": get_running_headless_pids()} if dry_run else stop_headless_process()
        summary.update({
            "action": "yielded",
            "reason": "explicit-yield",
            "stopResult": res,
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        if not dry_run:
            save_status(summary)
        return 0, summary

    sessions = list_interactive_user_sessions()
    v2_running = is_v2rayn_running()
    maint_locked = is_maint_lock_held()
    summary["interactiveSessions"] = sessions
    summary["v2rayNRunning"] = v2_running
    summary["maintLockHeld"] = maint_locked

    if sessions or v2_running or maint_locked:
        reasons = []
        if sessions:
            reasons.append(f"interactive-session:{sessions[0]['user']}:{sessions[0]['state']}")
        if v2_running:
            reasons.append("v2rayn-running")
        if maint_locked:
            reasons.append("maint-lock-held")
        stop_res = {"stopped": False, "pids": get_running_headless_pids()} if dry_run else stop_headless_process()
        summary.update({
            "action": "yielded",
            "reason": ",".join(reasons),
            "stopResult": stop_res,
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        if not dry_run:
            save_status(summary)
        return 0, summary

    # Unattended lock-screen state: headless proxy should own 10808 & 10813
    running_pids = get_running_headless_pids()
    p10808 = is_port_listening(SOCKS_PORT)
    p10813 = is_port_listening(CLASH_API_PORT)
    summary["headlessPidsBefore"] = running_pids

    if not running_pids and (p10808 or p10813):
        summary.update({
            "action": "port-occupied-external",
            "reason": f"10808={p10808},10813={p10813}",
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        if not dry_run:
            save_status(summary)
        return 0, summary

    if not V2_CFG.is_file():
        summary.update({
            "status": "error",
            "action": "missing-source-config",
            "reason": str(V2_CFG),
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        if not dry_run:
            save_status(summary)
        return 1, summary

    try:
        v2_obj = json.loads(V2_CFG.read_text(encoding="utf-8"))
        desired_cfg = build_headless_config(v2_obj, HEADLESS_CACHE_DB)
        desired_text = json.dumps(desired_cfg, ensure_ascii=False, indent=2)
    except Exception as exc:
        summary.update({
            "status": "warn" if running_pids else "error",
            "action": "kept-invalid-candidate" if running_pids else "invalid-source-config",
            "reason": f"{type(exc).__name__}:{exc}",
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        if not dry_run:
            save_status(summary)
        return 0 if running_pids else 1, summary

    cfg_changed = True
    if HEADLESS_CFG.is_file():
        try:
            cfg_changed = (HEADLESS_CFG.read_text(encoding="utf-8") != desired_text)
        except Exception:
            cfg_changed = True

    bin_changed = False
    if V2_EXE.is_file():
        if not HEADLESS_EXE.is_file():
            bin_changed = True
        else:
            try:
                bin_changed = (file_sha256(V2_EXE) != file_sha256(HEADLESS_EXE))
            except Exception:
                bin_changed = True

    if running_pids and p10808 and p10813 and not cfg_changed and not bin_changed:
        env_updated = False if dry_run else ensure_machine_proxy_env()
        summary.update({
            "action": "already-running",
            "pid": running_pids[0],
            "envUpdated": env_updated,
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        if not dry_run:
            save_status(summary)
        return 0, summary

    if dry_run:
        summary.update({
            "action": "dry-run-would-start" if not running_pids else "dry-run-would-reload",
            "cfgChanged": cfg_changed,
            "binChanged": bin_changed,
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        return 0, summary

    ROOT.mkdir(parents=True, exist_ok=True)
    # Validate candidate config BEFORE touching any currently running headless daemon
    check_bin = V2_EXE if V2_EXE.is_file() else HEADLESS_EXE
    if not check_bin.is_file():
        summary.update({
            "status": "error",
            "action": "missing-sing-box-binary",
            "reason": str(V2_EXE),
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        save_status(summary)
        return 1, summary

    tmp_cfg = ROOT / "config-headless.json.check"
    try:
        tmp_cfg.write_text(desired_text, encoding="utf-8")
        ok_chk, err_chk = validate_singbox_config(check_bin, tmp_cfg)
        if not ok_chk:
            summary.update({
                "status": "warn" if running_pids else "error",
                "action": "kept-invalid-candidate" if running_pids else "invalid-config",
                "reason": err_chk,
                "elapsedMs": int((time.monotonic() - t0) * 1000),
            })
            save_status(summary)
            return 0 if running_pids else 1, summary
    finally:
        tmp_cfg.unlink(missing_ok=True)

    # Stop existing headless instance (if reloading) before updating binary & config
    if running_pids:
        stop_headless_process()

    bin_ok, _ = sync_headless_binary()
    if not bin_ok:
        summary.update({
            "status": "error",
            "action": "binary-sync-failed",
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        save_status(summary)
        return 1, summary

    tmp_write = HEADLESS_CFG.with_suffix(".json.tmp")
    tmp_write.write_text(desired_text, encoding="utf-8")
    os.replace(tmp_write, HEADLESS_CFG)

    # Re-check right before starting in case user logged in during config check
    if list_interactive_user_sessions() or is_v2rayn_running() or is_maint_lock_held():
        summary.update({
            "action": "yielded",
            "reason": "yielded-before-launch",
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        save_status(summary)
        return 0, summary

    started, pid, start_err = start_headless_process(HEADLESS_EXE, HEADLESS_CFG)
    if not started:
        summary.update({
            "status": "error",
            "action": "start-failed",
            "reason": start_err,
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        save_status(summary)
        return 1, summary

    env_updated = ensure_machine_proxy_env()
    hl_trigger = trigger_huanling_optimizer()
    summary.update({
        "action": "reloaded" if running_pids else "started",
        "pid": pid,
        "envUpdated": env_updated,
        "huanlingTrigger": hl_trigger,
        "elapsedMs": int((time.monotonic() - t0) * 1000),
    })
    save_status(summary)
    return 0, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Office Session-0 headless sing-box proxy manager.")
    parser.add_argument("--mode", choices=("sync", "yield", "status"), default="sync")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.mode == "status":
        rc, summary = reconcile(mode="status", dry_run=True)
    else:
        with _ExclusiveFileLock(LOCK_FILE, wait_seconds=15.0) as locked:
            if not locked:
                rc, summary = 0, {
                    "schemaVersion": 1,
                    "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "status": "skipped",
                    "action": "lock-busy",
                }
            else:
                rc, summary = reconcile(mode=args.mode, dry_run=args.dry_run)

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(summary, ensure_ascii=False, separators=(",", ":")))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
