import argparse
import ctypes
import ctypes.wintypes as wt
import datetime
import json
import os
import struct
import subprocess
import sys
import time
import winreg

ntdll = ctypes.WinDLL('ntdll')
k32 = ctypes.WinDLL('kernel32')
pdh = ctypes.WinDLL('pdh')
powrprof = ctypes.WinDLL('powrprof')

k32.GetFileAttributesW.argtypes = [wt.LPCWSTR]
k32.GetFileAttributesW.restype = wt.DWORD

pdh.PdhOpenQueryW.argtypes = [wt.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wt.HANDLE)]
pdh.PdhOpenQueryW.restype = wt.DWORD
pdh.PdhAddCounterW.argtypes = [wt.HANDLE, wt.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wt.HANDLE)]
pdh.PdhAddCounterW.restype = wt.DWORD
pdh.PdhAddEnglishCounterW.argtypes = [wt.HANDLE, wt.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wt.HANDLE)]
pdh.PdhAddEnglishCounterW.restype = wt.DWORD
pdh.PdhCollectQueryData.argtypes = [wt.HANDLE]
pdh.PdhCollectQueryData.restype = wt.DWORD
pdh.PdhGetFormattedCounterValue.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
pdh.PdhGetFormattedCounterValue.restype = wt.DWORD
pdh.PdhCloseQuery.argtypes = [wt.HANDLE]
pdh.PdhCloseQuery.restype = wt.DWORD
pdh.PdhExpandWildCardPathW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.LPWSTR, ctypes.POINTER(wt.DWORD), wt.DWORD]
pdh.PdhExpandWildCardPathW.restype = wt.DWORD

powrprof.SetSuspendState.argtypes = [wt.BOOLEAN, wt.BOOLEAN, wt.BOOLEAN]
powrprof.SetSuspendState.restype = wt.BOOLEAN

DEFAULT_MSIX_PATHS = [
    r'C:\Users\14224\AppData\Roaming\Codex',
    r'C:\Users\14224\AppData\Local\Codex',
    r'C:\Users\14224\AppData\Local\OpenAI\Codex',
]
DEFAULT_STATE_DIR = r'D:\SysTools\study-health-guard\state'


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ('ACLineStatus', ctypes.c_byte),
        ('BatteryFlag', ctypes.c_byte),
        ('BatteryLifePercent', ctypes.c_byte),
        ('SystemStatusFlag', ctypes.c_byte),
        ('BatteryLifeTime', wt.DWORD),
        ('BatteryFullLifeTime', wt.DWORD),
    ]


class PDH_FMT_COUNTERVALUE(ctypes.Structure):
    _fields_ = [('CStatus', wt.DWORD), ('pad', wt.DWORD), ('doubleValue', ctypes.c_double)]


def read_reg_dword(root, subkey, valname):
    try:
        with winreg.OpenKey(root, subkey) as k:
            v, _ = winreg.QueryValueEx(k, valname)
            return v
    except Exception:
        return None


def check_msix_paths(paths):
    FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
    violations = []
    details = []
    for p in paths:
        attr = k32.GetFileAttributesW(p)
        exists = attr != 0xFFFFFFFF
        is_rp = bool(attr & FILE_ATTRIBUTE_REPARSE_POINT) if exists else False
        details.append({'path': p, 'exists': exists, 'isReparse': is_rp})
        if is_rp:
            violations.append(p)
    return violations, details


def read_ntfc_pool():
    size = 1024 * 1024
    while True:
        buf = ctypes.create_string_buffer(size)
        ret = wt.ULONG(0)
        st = ntdll.NtQuerySystemInformation(22, buf, size, ctypes.byref(ret))
        if (st & 0xFFFFFFFF) == 0xC0000004:
            size = max(size * 2, ret.value + 65536)
            continue
        if st != 0:
            return None, None, f'0x{st & 0xFFFFFFFF:08x}'
        break
    cnt = struct.unpack_from('<I', buf.raw, 0)[0]
    off = 8
    for _ in range(cnt):
        tb, _pa, _pf, _pu, npa, npf, npu = struct.unpack_from('<4sII4xQIIQ', buf.raw, off)
        off += 40
        if tb == b'NtFC':
            return round(npu / 1048576.0, 3), (npa - npf) & 0xFFFFFFFF, None
    return 0.0, 0, None


def read_cpu_clock_and_temp():
    PDH_FMT_DOUBLE = 0x00000200
    hq = wt.HANDLE()
    if pdh.PdhOpenQueryW(None, 0, ctypes.byref(hq)) != 0:
        return {'error': 'pdh_open_failed'}
    h_perf = wt.HANDLE()
    h_freq = wt.HANDLE()
    h_util = wt.HANDLE()
    has_perf = pdh.PdhAddEnglishCounterW(hq, r'\Processor Information(_Total)\% Processor Performance', 0, ctypes.byref(h_perf)) == 0
    has_freq = pdh.PdhAddEnglishCounterW(hq, r'\Processor Information(_Total)\Processor Frequency', 0, ctypes.byref(h_freq)) == 0
    has_util = pdh.PdhAddEnglishCounterW(hq, r'\Processor Information(_Total)\% Processor Utility', 0, ctypes.byref(h_util)) == 0

    temp_handles = []
    blen = wt.DWORD(0)
    pdh.PdhExpandWildCardPathW(None, r'\Thermal Zone Information(*)\High Precision Temperature', None, ctypes.byref(blen), 0)
    if blen.value > 0:
        tbuf = ctypes.create_unicode_buffer(blen.value + 4)
        if pdh.PdhExpandWildCardPathW(None, r'\Thermal Zone Information(*)\High Precision Temperature', tbuf, ctypes.byref(blen), 0) == 0:
            for tp in [x for x in ctypes.wstring_at(tbuf, blen.value).split('\x00') if x]:
                ht = wt.HANDLE()
                if pdh.PdhAddCounterW(hq, tp, 0, ctypes.byref(ht)) == 0:
                    temp_handles.append(ht)

    pdh.PdhCollectQueryData(hq)
    time.sleep(1.0)
    pdh.PdhCollectQueryData(hq)

    def read_val(hc):
        v = PDH_FMT_COUNTERVALUE()
        if pdh.PdhGetFormattedCounterValue(hc, PDH_FMT_DOUBLE, None, ctypes.byref(v)) == 0 and v.CStatus in (0, 1):
            return round(v.doubleValue, 2)
        return None

    perf_pct = read_val(h_perf) if has_perf else None
    base_mhz = read_val(h_freq) if has_freq else None
    util_pct = read_val(h_util) if has_util else None
    temps = []
    for ht in temp_handles:
        tv = read_val(ht)
        if tv is not None and tv > 2000:
            temps.append(round(tv / 10.0 - 273.15, 1))
    pdh.PdhCloseQuery(hq)

    est_mhz = round(base_mhz * perf_pct / 100.0, 1) if (base_mhz and perf_pct is not None) else None
    max_temp = max(temps) if temps else None
    return {'perfPct': perf_pct, 'baseMHz': base_mhz, 'estMHz': est_mhz, 'utilPct': util_pct, 'tempC': max_temp}


def check_battery_policy():
    hib_enabled = read_reg_dword(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Power', 'HibernateEnabled')
    scheme = read_reg_dword(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Power\User\PowerSchemes', 'ActivePowerScheme')
    issues = []
    details = {'hibernateEnabled': hib_enabled, 'activeScheme': scheme}
    if hib_enabled != 1:
        issues.append('HIBERNATE_DISABLED')
    if scheme:
        batt_sub = 'e73a048d-bf27-4f12-9731-8b2076e8891f'
        base = rf'SYSTEM\CurrentControlSet\Control\Power\User\PowerSchemes\{scheme}\{batt_sub}'
        low_lvl = read_reg_dword(winreg.HKEY_LOCAL_MACHINE, rf'{base}\8183ba9a-e910-48da-8769-14ae6dc1170a', 'DCSettingIndex')
        low_act = read_reg_dword(winreg.HKEY_LOCAL_MACHINE, rf'{base}\d8742dcb-3e6a-4b3c-b3fe-374623cdcf06', 'DCSettingIndex')
        crit_lvl = read_reg_dword(winreg.HKEY_LOCAL_MACHINE, rf'{base}\9a66d8d7-4ff7-4ef9-b5a2-5a326ca2a469', 'DCSettingIndex')
        crit_act = read_reg_dword(winreg.HKEY_LOCAL_MACHINE, rf'{base}\637ea02f-bbcb-4015-8e2c-a1c7b9c0b546', 'DCSettingIndex')
        details.update({'dcLowLevel': low_lvl, 'dcLowAction': low_act, 'dcCritLevel': crit_lvl, 'dcCritAction': crit_act})
        if low_lvl is None or low_lvl < 15:
            issues.append(f'DC_BATLEVELLOW_TOO_LOW:{low_lvl}')
        if low_act != 2:
            issues.append(f'DC_BATACTIONLOW_NOT_HIBERNATE:{low_act}')
        if crit_lvl is None or crit_lvl < 10:
            issues.append(f'DC_BATLEVELCRIT_TOO_LOW:{crit_lvl}')
        if crit_act != 2:
            issues.append(f'DC_BATACTIONCRIT_NOT_HIBERNATE:{crit_act}')
    return issues, details


def check_unattended_remote(auto_heal=False):
    issues = []
    svc_states = {}
    for svc in ('Tailscale', 'sshd', 'GameViewerService'):
        start_val = read_reg_dword(winreg.HKEY_LOCAL_MACHINE, rf'SYSTEM\CurrentControlSet\Services\{svc}', 'Start')
        r = subprocess.run(['sc', 'query', svc], capture_output=True, timeout=10, creationflags=0x08000000)
        txt = r.stdout.decode('mbcs', errors='replace')
        running = 'RUNNING' in txt
        healed = False
        if auto_heal and not running and start_val == 2:
            subprocess.run(['sc', 'start', svc], capture_output=True, timeout=15, creationflags=0x08000000)
            time.sleep(1.5)
            r2 = subprocess.run(['sc', 'query', svc], capture_output=True, timeout=10, creationflags=0x08000000)
            running = 'RUNNING' in r2.stdout.decode('mbcs', errors='replace')
            healed = running
        svc_states[svc] = {'start': start_val, 'running': running, 'healed': healed}
        if start_val != 2:
            issues.append(f'SERVICE_NOT_AUTO:{svc}={start_val}')
        if not running:
            issues.append(f'SERVICE_NOT_RUNNING:{svc}')

    ts_exe = r'C:\Program Files\Tailscale\tailscale.exe'
    force_daemon = None
    want_running = None
    ts_online = None
    ts_backend = None
    try:
        pr = subprocess.run([ts_exe, 'debug', 'prefs'], capture_output=True, timeout=10, creationflags=0x08000000)
        if pr.returncode == 0:
            pj = json.loads(pr.stdout.decode('utf-8', errors='replace'))
            force_daemon = bool(pj.get('ForceDaemon', False))
            want_running = bool(pj.get('WantRunning', False))
    except Exception:
        pass
    try:
        sr = subprocess.run([ts_exe, 'status', '--json'], capture_output=True, timeout=10, creationflags=0x08000000)
        if sr.returncode == 0:
            sj = json.loads(sr.stdout.decode('utf-8', errors='replace'))
            ts_backend = sj.get('BackendState')
            ts_online = bool((sj.get('Self') or {}).get('Online', False))
    except Exception:
        pass

    unattended_reg = read_reg_dword(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Tailscale IPN', 'UnattendedMode')
    if force_daemon is not True:
        issues.append(f'TAILSCALE_UNATTENDED_OFF:ForceDaemon={force_daemon}')
    if want_running is False:
        issues.append('TAILSCALE_WANT_RUNNING_FALSE')
    if ts_backend is not None and ts_backend != 'Running':
        issues.append(f'TAILSCALE_BACKEND_NOT_RUNNING:{ts_backend}')

    return issues, {
        'services': svc_states,
        'unattendedReg': unattended_reg,
        'forceDaemon': force_daemon,
        'wantRunning': want_running,
        'backendState': ts_backend,
        'online': ts_online,
    }


def get_hr_handles():
    size = 4 * 1024 * 1024
    while True:
        buf = ctypes.create_string_buffer(size)
        ret = wt.ULONG(0)
        st = ntdll.NtQuerySystemInformation(5, buf, size, ctypes.byref(ret))
        if (st & 0xFFFFFFFF) == 0xC0000004:
            size = max(size * 2, ret.value + 65536)
            continue
        if st != 0:
            return None
        break
    raw = buf.raw
    off = 0
    while True:
        next_off = struct.unpack_from('<I', raw, off)[0]
        img_len, _, img_ptr = struct.unpack_from('<HH4xQ', raw, off + 56)
        pid = struct.unpack_from('<Q', raw, off + 80)[0]
        handles = struct.unpack_from('<I', raw, off + 96)[0]
        if img_len > 0 and img_ptr:
            try:
                name = ctypes.wstring_at(img_ptr, img_len // 2)
                if name.lower() == 'hrappstoreappom.exe':
                    return {'pid': pid, 'handles': handles}
            except Exception:
                pass
        if next_off == 0:
            break
        off += next_off
    return None


def atomic_write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description='Study room host health & shift-left guard')
    ap.add_argument('--check', action='store_true', help='Run check and exit 2 if unhealthy')
    ap.add_argument('--task', action='store_true', help='Scheduled task mode: write state/alerts, enforce battery backstop, exit 0')
    ap.add_argument('--state-dir', default=DEFAULT_STATE_DIR)
    ap.add_argument('--check-path', action='append', dest='check_paths')
    ap.add_argument('--ntfc-threshold-mb', type=float, default=256.0)
    ap.add_argument('--prochot-perf-pct', type=float, default=25.0)
    ap.add_argument('--hibernate-battery-pct', type=int, default=15)
    ap.add_argument('--enforce-battery-hibernate', action='store_true')
    ap.add_argument('--dry-run-hibernate', action='store_true')
    ap.add_argument('--simulate-ac-online', type=int, default=None)
    ap.add_argument('--simulate-battery-pct', type=int, default=None)
    ap.add_argument('--simulate-perf-pct', type=float, default=None)
    args = ap.parse_args()

    now_iso = datetime.datetime.now().astimezone().isoformat()
    paths = args.check_paths if args.check_paths else DEFAULT_MSIX_PATHS

    violations, path_details = check_msix_paths(paths)
    ntfc_mb, ntfc_diff, ntfc_err = read_ntfc_pool()
    cpu_info = read_cpu_clock_and_temp()
    policy_issues, policy_details = check_battery_policy()
    unattended_issues, unattended_details = check_unattended_remote(auto_heal=args.task)

    sps = SYSTEM_POWER_STATUS()
    k32.GetSystemPowerStatus(ctypes.byref(sps))
    ac_online = args.simulate_ac_online if args.simulate_ac_online is not None else int(sps.ACLineStatus)
    batt_pct = args.simulate_battery_pct if args.simulate_battery_pct is not None else int(sps.BatteryLifePercent)
    perf_pct = args.simulate_perf_pct if args.simulate_perf_pct is not None else cpu_info.get('perfPct')

    alerts = []
    for vp in violations:
        alerts.append(f'MSIX_CODEX_REPARSE_POINT:{vp}')

    ntfc_alert = (ntfc_mb is not None and ntfc_mb >= args.ntfc_threshold_mb)
    if ntfc_alert:
        alerts.append(f'NTFC_NONPAGED_POOL_HIGH:{ntfc_mb}MB>={args.ntfc_threshold_mb}MB')

    prochot_alert = False
    temp_c = cpu_info.get('tempC')
    if ac_online == 1 and perf_pct is not None and perf_pct < args.prochot_perf_pct and (temp_c is None or temp_c < 80.0):
        prochot_alert = True
        est = round((cpu_info.get('baseMHz') or 3301.0) * perf_pct / 100.0, 1)
        alerts.append(f'CPU_PROCHOT_LOCK:{est}MHz({perf_pct}%<{args.prochot_perf_pct}%)')

    for pi in policy_issues:
        alerts.append(f'BATTERY_POLICY_DRIFT:{pi}')

    for ui in unattended_issues:
        alerts.append(f'UNATTENDED_REMOTE:{ui}')

    hib_action = 'none'
    if ac_online == 0 and 0 < batt_pct <= args.hibernate_battery_pct:
        alerts.append(f'LOW_BATTERY_ON_DC:{batt_pct}%<={args.hibernate_battery_pct}%')
        if args.enforce_battery_hibernate or args.task:
            if args.dry_run_hibernate:
                hib_action = 'dry-run-would-hibernate'
            elif policy_details.get('hibernateEnabled') == 1:
                hib_action = 'hibernate-invoked'

    hr_info = get_hr_handles()
    if hr_info and hr_info['handles'] >= 20000:
        alerts.append(f"HR_APPSTORE_HANDLE_HIGH:{hr_info['handles']}")

    healthy = len(alerts) == 0
    report = {
        'timestamp': now_iso,
        'healthy': healthy,
        'alerts': alerts,
        'msix': {'checkedPaths': paths, 'violations': violations, 'details': path_details},
        'ntfc': {'poolMb': ntfc_mb, 'diff': ntfc_diff, 'thresholdMb': args.ntfc_threshold_mb, 'alert': ntfc_alert, 'error': ntfc_err},
        'power': {'acOnline': ac_online, 'batteryPct': batt_pct, 'batterySaver': int(sps.SystemStatusFlag)},
        'cpu': {**cpu_info, 'effectivePerfPct': perf_pct, 'prochotThresholdPct': args.prochot_perf_pct, 'prochotAlert': prochot_alert},
        'batteryPolicy': {'ok': len(policy_issues) == 0, 'issues': policy_issues, 'details': policy_details},
        'unattendedRemote': {'ok': len(unattended_issues) == 0, 'issues': unattended_issues, 'details': unattended_details},
        'batteryBackstopAction': hib_action,
        'hrAppStore': hr_info,
    }

    if args.task:
        atomic_write_json(os.path.join(args.state_dir, 'latest.json'), report)
        alert_file = os.path.join(args.state_dir, 'ALERT-STUDY-HEALTH.json')
        if not healthy:
            atomic_write_json(alert_file, report)
        elif os.path.exists(alert_file):
            try:
                os.remove(alert_file)
            except OSError:
                pass
        if hib_action == 'hibernate-invoked':
            # Invoke real Windows Hibernate (bHibernate=True, bForce=False, bWakeupEventsDisabled=False)
            powrprof.SetSuspendState(True, False, False)

    print(json.dumps(report, ensure_ascii=False))
    if args.check:
        sys.exit(0 if healthy else 2)


if __name__ == '__main__':
    main()
