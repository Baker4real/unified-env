#!/usr/bin/env python3
"""Offline unit tests for scripts/daily-update/storage-hygiene.py and office remote guard."""
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "scripts" / "daily-update" / "storage-hygiene.py"
OFFICE_CLEANUP_PS1 = ROOT / "scripts" / "daily-update" / "Invoke-OfficeStorageCleanup.ps1"
OFFICE_AUDIT_PS1 = ROOT / "scripts" / "daily-update" / "Invoke-OfficeStorageAudit.ps1"

spec = importlib.util.spec_from_file_location("storage_hygiene", MOD_PATH)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def make_file(path, size_bytes, age_days=10, now_ts=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        if size_bytes > 0:
            f.seek(size_bytes - 1)
            f.write(b"\0")
    ts = (now_ts or time.time()) - age_days * 86400
    os.utime(path, (ts, ts))
    return path


class StorageHygieneTests(unittest.TestCase):
    def test_protected_home_paths_and_non_fixed_drives_are_rejected(self):
        fixed = ["C", "D", "E", "F", "G"]
        for bad in (
            r"E:\_bad_cluster_quarantine_20261209",
            r"E:\_bad_cluster_quarantine_20261209\chunk.bin",
            r"E:\SteamLibrary\steamapps\common\NBA 2K25",
            r"E:\Anno 1800\data",
            r"G:\Far Cry 6",
            r"D:\agents\run-evidence\daily",
            r"D:\Codex\.dotnet-cli",
            r"D:\Program Files (x86)\Tencent\QQLive\QQLive.exe",
            r"H:\removable-usb\foo",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    mod.assert_home_target_safe(bad, allowed_drives=fixed)
        for ok in (
            r"C:\Users\WINDOWS\AppData\Local\YLH",
            r"D:\Codex\temp\clock-countdown-real-install-check-abc",
            r"F:\5c70d45702e0588a1bab2540a58ba378",
            r"E:\SteamLibrary\steamapps\temp",
            r"G:\SteamLibrary\steamapps\temp",
            r"D:\Apps-Cache\tmp",
            r"D:\agents\work-tmp\scratch",
        ):
            mod.assert_home_target_safe(ok, allowed_drives=fixed)

    def test_resolve_pwsh_ignores_cwd_directory_collision(self):
        if os.name != "nt":
            self.skipTest("Windows-only CWD pwsh collision regression")
        old_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as td:
            collision_bare = pathlib.Path(td) / "pwsh"
            collision_exe = pathlib.Path(td) / "pwsh.exe"
            collision_bare.mkdir()
            collision_exe.mkdir()
            try:
                os.chdir(td)
                resolved = pathlib.Path(mod.resolve_pwsh("pwsh"))
            finally:
                os.chdir(old_cwd)
            self.assertTrue(resolved.is_file(), f"expected executable file, got {resolved}")
            self.assertNotIn(resolved.resolve(), {collision_bare.resolve(), collision_exe.resolve()})

    def test_discover_home_candidates_production_guard_default_enabled(self):
        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            c_root = base / "C"
            d_root = base / "D"
            e_root = base / "E"
            f_root = base / "F"
            g_root = base / "G"
            user_prof = c_root / "Users" / "WINDOWS"
            make_file(user_prof / "AppData" / "Local" / "CrashDumps" / "c.dmp", 60 * mod.MB, 10, now)
            make_file(d_root / "Temp" / "old.tmp", 10 * mod.MB, 10, now)
            drv = mod.drive_of(str(base))
            cands = mod.discover_home_candidates(
                c_root=c_root,
                d_root=d_root,
                e_root=e_root,
                f_root=f_root,
                g_root=g_root,
                user_profile=user_prof,
                c_free_bytes=40 * mod.GB,
                running_procs=set(),
                now_ts=now,
                allowed_drives=[drv] if drv else None,
            )
            paths = {c["target"] for c in cands}
            self.assertIn(str(user_prof / "AppData" / "Local" / "CrashDumps"), paths)
            self.assertIn(str(d_root / "Temp" / "old.tmp"), paths)

    def test_office_scripts_avoid_script_scope_and_work_under_encoded_command(self):
        if os.name != "nt":
            self.skipTest("Windows PowerShell AST and EncodedCommand verification")
        pwsh_exe = mod.resolve_pwsh("pwsh")
        ast_probe = (
            "param([string[]]$Paths) "
            "$bad = @(); "
            "foreach ($p in $Paths) { "
            "  $tokens = $null; $errs = $null; "
            "  $ast = [System.Management.Automation.Language.Parser]::ParseFile($p, [ref]$tokens, [ref]$errs); "
            "  if ($errs.Count -gt 0) { $bad += \"parse:$p\" }; "
            "  $hits = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.VariableExpressionAst] -and $n.VariablePath.IsScript }, $true); "
            "  foreach ($h in $hits) { $bad += \"$p`:$($h.Extent.StartLineNumber):$($h.VariablePath.UserPath)\" } "
            "}; "
            "if ($bad.Count -gt 0) { Write-Error ($bad -join '; '); exit 1 }"
        )
        res = subprocess.run(
            [pwsh_exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ast_probe, str(OFFICE_AUDIT_PS1), str(OFFICE_CLEANUP_PS1)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)

        import base64
        for ps_path in (OFFICE_AUDIT_PS1, OFFICE_CLEANUP_PS1):
            b64 = base64.b64encode(ps_path.read_text(encoding="utf-8").encode("utf-16le")).decode("ascii")
            self.assertLess(
                len(b64), 28000,
                f"{ps_path.name} EncodedCommand payload ({len(b64)} chars) exceeds 28000-char office SSH budget",
            )
        encoded = base64.b64encode(OFFICE_CLEANUP_PS1.read_text(encoding="utf-8").encode("utf-16le")).decode("ascii")
        env = {k: v for k, v in os.environ.items() if k.upper() != "CODEX_REMOTE_EXECUTION_TARGET"}
        enc_res = subprocess.run(
            [pwsh_exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=30,
        )
        self.assertNotEqual(enc_res.returncode, 0)
        self.assertIn("Remote execution context required: office", enc_res.stderr + enc_res.stdout)

    def test_home_discovery_strict_allowlist_and_rollback_retention(self):
        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            c_root = base / "C"
            d_root = base / "D"
            e_root = base / "E"
            f_root = base / "F"
            g_root = base / "G"
            user_prof = c_root / "Users" / "WINDOWS"

            # Eligible C: items
            make_file(c_root / "ProgramData" / "NVIDIA Corporation" / "NVIDIA App" / "UpdateFramework" / "ota-artifacts" / "drv.exe", 120 * mod.MB, 10, now)
            make_file(user_prof / "AppData" / "Local" / "CrashDumps" / "a.dmp", 60 * mod.MB, 10, now)
            # Too new (<7d) NVIDIA OTA should be skipped
            make_file(user_prof / "AppData" / "Local" / "NuGet" / "fresh.nupkg", 150 * mod.MB, 1, now)
            # Protected / non-allowlisted items must NEVER appear
            make_file(user_prof / "AppData" / "Local" / "BaoMiHua" / "BaoMiHua_Install_1220.exe", 200 * mod.MB, 30, now)
            make_file(user_prof / "AppData" / "Local" / "Claude-Data" / "data.bin", 200 * mod.MB, 30, now)
            make_file(user_prof / "AppData" / "Roaming" / "Tencent" / "QQLive" / "Log" / "a.log", 200 * mod.MB, 30, now)

            # Eligible D: items + rollback retention
            make_file(d_root / "Codex" / "temp" / "clock-countdown-real-install-check-1" / "x.bin", 20 * mod.MB, 5, now)
            # Non-allowlisted csharp-tests & .net must NEVER appear
            make_file(d_root / "Codex" / "temp" / "clock-countdown-csharp-tests" / "x.bin", 200 * mod.MB, 30, now)
            make_file(d_root / "Codex" / "temp" / ".net" / "x.bin", 200 * mod.MB, 30, now)
            # Yellow D:\agents\run-evidence & D:\Codex\.dotnet-cli must NEVER appear
            make_file(d_root / "agents" / "run-evidence" / "old" / "big.pack", 200 * mod.MB, 60, now)
            make_file(d_root / "Codex" / ".dotnet-cli" / "x.bin", 200 * mod.MB, 60, now)
            make_file(d_root / "CDrive-Moved" / "x.bin", 200 * mod.MB, 60, now)

            # D:\claude: active claude.exe + 3 old versions -> keep newest rollback (2.1.354), recycle 2 older
            make_file(d_root / "claude" / "claude.exe", 50 * mod.MB, 1, now)
            make_file(d_root / "claude" / "claude-code-2.1.354-win32-x64.exe", 50 * mod.MB, 5, now)
            make_file(d_root / "claude" / "claude-code-2.1.352-win32-x64.exe", 50 * mod.MB, 7, now)
            make_file(d_root / "claude" / "claude-code-2.1.340-win32-x64.exe", 50 * mod.MB, 15, now)

            # D:\Codex\tools\PowerShell: 3 versions -> keep top 2 (7.7.1, 7.7.0), recycle 7.6.9
            for v in ("7.7.1", "7.7.0", "7.6.9"):
                make_file(d_root / "Codex" / "tools" / "PowerShell" / v / "pwsh.dll", 30 * mod.MB, 20, now)

            # D:\Quark: active 7.7.0.1113 in VERSION -> recycle 7.6.0.1089
            (d_root / "Quark").mkdir(parents=True, exist_ok=True)
            (d_root / "Quark" / "VERSION").write_text("MAJOR=7\nMINOR=7\nBUILD=0\nPATCH=1113\n", encoding="utf-8")
            make_file(d_root / "Quark" / "7.7.0.1113" / "q.bin", 80 * mod.MB, 20, now)
            make_file(d_root / "Quark" / "7.6.0.1089" / "q.bin", 80 * mod.MB, 20, now)

            # D:\Temp: old >=5MB included, today's excluded
            make_file(d_root / "Temp" / "old-big.tmp", 10 * mod.MB, 10, now)
            make_file(d_root / "Temp" / "today.log", 20 * mod.MB, 0, now)

            # E:, F:, G: cache-only allowlist vs protected quarantine/games
            make_file(e_root / "_bad_cluster_quarantine_20261209" / "bad.bin", 200 * mod.MB, 60, now)
            make_file(e_root / "SteamLibrary" / "steamapps" / "common" / "NBA 2K25" / "game.pak", 200 * mod.MB, 60, now)
            make_file(g_root / "Far Cry 6" / "data.dat", 200 * mod.MB, 60, now)
            make_file(f_root / "5c70d45702e0588a1bab2540a58ba378" / "seg.ts", 80 * mod.MB, 1, now)
            make_file(e_root / "SteamLibrary" / "steamapps" / "temp" / "old.tmp", 80 * mod.MB, 10, now)
            make_file(g_root / "SteamLibrary" / "steamapps" / "temp" / "fresh.tmp", 80 * mod.MB, 1, now)

            cands = mod.discover_home_candidates(
                c_root=c_root,
                d_root=d_root,
                e_root=e_root,
                f_root=f_root,
                g_root=g_root,
                user_profile=user_prof,
                c_free_bytes=40 * mod.GB,
                running_procs=set(),
                now_ts=now,
                enforce_drive_guard=False,
            )
            paths = {c["target"] for c in cands}

            self.assertIn(str(c_root / "ProgramData" / "NVIDIA Corporation" / "NVIDIA App" / "UpdateFramework" / "ota-artifacts"), paths)
            self.assertIn(str(user_prof / "AppData" / "Local" / "CrashDumps"), paths)
            self.assertNotIn(str(user_prof / "AppData" / "Local" / "NuGet"), paths)
            self.assertNotIn(str(user_prof / "AppData" / "Local" / "BaoMiHua"), paths)
            self.assertNotIn(str(user_prof / "AppData" / "Local" / "Claude-Data"), paths)
            self.assertNotIn(str(user_prof / "AppData" / "Roaming" / "Tencent" / "QQLive" / "Log"), paths)

            self.assertIn(str(d_root / "Codex" / "temp" / "clock-countdown-real-install-check-1"), paths)
            self.assertNotIn(str(d_root / "Codex" / "temp" / "clock-countdown-csharp-tests"), paths)
            self.assertNotIn(str(d_root / "Codex" / "temp" / ".net"), paths)
            self.assertNotIn(str(d_root / "agents" / "run-evidence" / "old"), paths)
            self.assertNotIn(str(d_root / "Codex" / ".dotnet-cli"), paths)
            self.assertNotIn(str(d_root / "CDrive-Moved"), paths)

            # Claude rollback retention
            self.assertNotIn(str(d_root / "claude" / "claude.exe"), paths)
            self.assertNotIn(str(d_root / "claude" / "claude-code-2.1.354-win32-x64.exe"), paths)
            self.assertIn(str(d_root / "claude" / "claude-code-2.1.352-win32-x64.exe"), paths)
            self.assertIn(str(d_root / "claude" / "claude-code-2.1.340-win32-x64.exe"), paths)

            # PowerShell rollback retention
            self.assertNotIn(str(d_root / "Codex" / "tools" / "PowerShell" / "7.7.1"), paths)
            self.assertNotIn(str(d_root / "Codex" / "tools" / "PowerShell" / "7.7.0"), paths)
            self.assertIn(str(d_root / "Codex" / "tools" / "PowerShell" / "7.6.9"), paths)

            # Quark active version retained
            self.assertNotIn(str(d_root / "Quark" / "7.7.0.1113"), paths)
            self.assertIn(str(d_root / "Quark" / "7.6.0.1089"), paths)

            # D:\Temp old vs today
            self.assertIn(str(d_root / "Temp" / "old-big.tmp"), paths)
            self.assertNotIn(str(d_root / "Temp" / "today.log"), paths)

            # E:, F:, G: strict cache-only selection and protected exclusion
            self.assertIn(str(f_root / "5c70d45702e0588a1bab2540a58ba378"), paths)
            self.assertIn(str(e_root / "SteamLibrary" / "steamapps" / "temp"), paths)
            self.assertNotIn(str(g_root / "SteamLibrary" / "steamapps" / "temp"), paths)
            self.assertNotIn(str(e_root / "_bad_cluster_quarantine_20261209"), paths)
            self.assertNotIn(str(e_root / "SteamLibrary" / "steamapps" / "common" / "NBA 2K25"), paths)
            self.assertNotIn(str(g_root / "Far Cry 6"), paths)

            # Running QQLive/Steam must skip their active caches
            busy_cands = mod.discover_home_candidates(
                c_root=c_root,
                d_root=d_root,
                e_root=e_root,
                f_root=f_root,
                g_root=g_root,
                user_profile=user_prof,
                c_free_bytes=40 * mod.GB,
                running_procs={"qqlive", "steam"},
                now_ts=now,
                enforce_drive_guard=False,
            )
            busy_paths = {c["target"] for c in busy_cands}
            self.assertNotIn(str(f_root / "5c70d45702e0588a1bab2540a58ba378"), busy_paths)
            self.assertNotIn(str(e_root / "SteamLibrary" / "steamapps" / "temp"), busy_paths)

    def test_office_cleanup_script_fails_closed_without_remote_target_env(self):
        first_line = OFFICE_CLEANUP_PS1.read_text(encoding="utf-8").splitlines()[0].strip()
        self.assertEqual(
            first_line,
            "if ($env:CODEX_REMOTE_EXECUTION_TARGET -ne 'office') { throw 'Remote execution context required: office' }",
        )
        if os.name == "nt":
            env = {k: v for k, v in os.environ.items() if k.upper() != "CODEX_REMOTE_EXECUTION_TARGET"}
            res = subprocess.run(
                [mod.resolve_pwsh("pwsh"), "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(OFFICE_CLEANUP_PS1)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=30,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("Remote execution context required: office", res.stderr + res.stdout)

    def test_office_scripts_exist_and_are_ascii_safe(self):
        for p in (OFFICE_AUDIT_PS1, OFFICE_CLEANUP_PS1):
            self.assertTrue(p.is_file())
            txt = p.read_text(encoding="utf-8")
            for bad in ("\u2018", "\u2019", "\u201c", "\u201d", "\u2014"):
                self.assertNotIn(bad, txt)
            self.assertNotIn("function GCI", txt)
            self.assertNotIn("@('-Mode'", txt)
        self.assertNotIn("@('-Mode'", mod.HOME_RECYCLE_SESSION_PWSH)

    def test_office_scripts_target_migrated_real_paths_avoiding_junction_refusal(self):
        for p in (OFFICE_AUDIT_PS1, OFFICE_CLEANUP_PS1):
            txt = p.read_text(encoding="utf-8")
            self.assertIn(r"E:\xwechat_files", txt, f"{p.name} must scan migrated E:\\xwechat_files")
            self.assertIn(r"D:\AppData-Moved\Local\JianyingPro", txt, f"{p.name} must resolve JianyingPro real D: target to avoid Invoke-ManagedRecycle reparse-point-on-path refusal")
            self.assertIn(r"D:\UserData\.cache\nuget", txt, f"{p.name} must include migrated D:\\UserData\\.cache\\nuget")

    def test_powershell_prune_protects_hook_pinned_versions(self):
        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            c_root = base / "C"
            d_root = base / "D"
            e_root = base / "E"
            f_root = base / "F"
            g_root = base / "G"
            user_prof = c_root / "Users" / "WINDOWS"
            ps_root = d_root / "Codex" / "tools" / "PowerShell"
            for ver in ("7.7.1", "7.7.0", "7.6.5", "7.6.4"):
                make_file(ps_root / ver / "pwsh.exe", 20 * mod.MB, 15, now)

            hooks_json = d_root / "Codex" / ".codex" / "hooks.json"
            hooks_json.parent.mkdir(parents=True, exist_ok=True)
            hooks_json.write_text(
                json.dumps({"command": r"D:\Codex\tools\PowerShell\7.6.5\pwsh.exe -NoProfile"}),
                encoding="utf-8",
            )
            manifest_json = base / "host-preflight-manifest.json"
            manifest_json.write_text(
                json.dumps({"runtimes": {"pwsh": r"D:\Codex\tools\PowerShell\7.6.5\pwsh.exe"}}),
                encoding="utf-8",
            )

            pinned = mod.discover_pinned_powershell_versions(
                d_root=d_root,
                pin_files=[hooks_json, manifest_json],
            )
            self.assertEqual(pinned, {"7.6.5"})

            # Production default path: scans d_root\Codex\.codex\hooks.json without hook_pin_files override.
            cands = mod.discover_home_candidates(
                c_root=c_root,
                d_root=d_root,
                e_root=e_root,
                f_root=f_root,
                g_root=g_root,
                user_profile=user_prof,
                c_free_bytes=40 * mod.GB,
                running_procs=set(),
                now_ts=now,
                enforce_drive_guard=False,
            )
            paths = {c["target"] for c in cands}
            self.assertNotIn(str(ps_root / "7.7.1"), paths)
            self.assertNotIn(str(ps_root / "7.7.0"), paths)
            self.assertNotIn(str(ps_root / "7.6.5"), paths)
            self.assertIn(str(ps_root / "7.6.4"), paths)

            # Live production default call on repo manifest must stay parseable and non-crashing.
            default_pinned = mod.discover_pinned_powershell_versions()
            self.assertIsInstance(default_pinned, set)
            for ver in default_pinned:
                self.assertRegex(ver, r"^\d+(?:\.\d+)+$")

    def test_office_runner_fails_closed_when_remote_step_errors(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = pathlib.Path(td) / "20261224-224500-test"
            run_dir.mkdir()
            fake_remote = pathlib.Path(td) / "fake-remote.ps1"
            fake_remote.write_text("Write-Output '{\"status\":\"refused\",\"reason\":\"ssh-unreachable\"}'; exit 1\n", encoding="utf-8")
            res = mod.run_office(str(run_dir), mode="audit", remote_step_script=str(fake_remote))
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "failed")
            self.assertIn("office-remote-step-failed", res["alerts"])
            self.assertTrue((run_dir / "office-storage-cleanup.json").is_file())


if __name__ == "__main__":
    unittest.main()
