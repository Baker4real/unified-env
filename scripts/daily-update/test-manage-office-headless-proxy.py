#!/usr/bin/env python3
"""Unit tests for Office Session-0 headless sing-box proxy manager and GUI handoff."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parent / "manage-office-headless-proxy.py"
TEST_TMP_DIR = r"D:\agents\tmp" if Path(r"D:\agents\tmp").is_dir() else None


def load_module():
    spec = importlib.util.spec_from_file_location("manage_office_headless_proxy", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


SAMPLE_V2_CONFIG = {
    "log": {"level": "warning"},
    "inbounds": [{"type": "mixed", "tag": "socks", "listen": "127.0.0.1", "listen_port": 10808}],
    "outbounds": [
        {"type": "selector", "tag": "office-huanling-proxy-Huanling", "outbounds": ["office-huanling-proxy-Huanling-auto"]},
        {"type": "urltest", "tag": "office-huanling-proxy-Huanling-auto", "outbounds": ["n1"]},
        {"type": "direct", "tag": "direct"},
    ],
    "experimental": {
        "cache_file": {"enabled": True, "path": r"D:\v2rayN-windows-64\bin\cache.db", "store_fakeip": False},
        "clash_api": {"external_controller": "127.0.0.1:10813"},
    },
}


class ManageOfficeHeadlessProxyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = load_module()

    def test_binary_name_never_collides_with_v2rayn_or_tailscale(self) -> None:
        name = self.mod.HEADLESS_EXE_NAME.lower()
        self.assertNotEqual(name, "sing-box.exe")
        self.assertNotEqual(name, "sing-box-ts.exe")
        self.assertNotEqual(name, "sing-box-hlprobe.exe")

    def test_build_headless_config_isolates_cache_db_and_preserves_ports(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_TMP_DIR) as td:
            cache_db = Path(td) / "cache-headless.db"
            cfg = self.mod.build_headless_config(SAMPLE_V2_CONFIG, cache_db)
            self.assertEqual(cfg["experimental"]["cache_file"]["path"], str(cache_db))
            self.assertNotEqual(cfg["experimental"]["cache_file"]["path"], r"D:\v2rayN-windows-64\bin\cache.db")
            self.assertEqual(cfg["inbounds"][0]["listen_port"], 10808)
            self.assertEqual(cfg["experimental"]["clash_api"]["external_controller"], "127.0.0.1:10813")
            # Original input dict must not be mutated
            self.assertEqual(SAMPLE_V2_CONFIG["experimental"]["cache_file"]["path"], r"D:\v2rayN-windows-64\bin\cache.db")

    def test_yields_immediately_when_interactive_session_or_v2rayn_or_maint_lock_present(self) -> None:
        for label, sessions, v2_running, maint_locked in [
            ("active-user-session", [{"sessionId": 1, "user": "Administrator", "state": "Active"}], False, False),
            ("locked-disconnected-user-session", [{"sessionId": 1, "user": "Administrator", "state": "Disconnected"}], False, False),
            ("v2rayn-running", [], True, False),
            ("maint-lock-held", [], False, True),
        ]:
            with self.subTest(case=label):
                with (
                    mock.patch.object(self.mod, "list_interactive_user_sessions", return_value=sessions),
                    mock.patch.object(self.mod, "is_v2rayn_running", return_value=v2_running),
                    mock.patch.object(self.mod, "is_maint_lock_held", return_value=maint_locked),
                    mock.patch.object(self.mod, "stop_headless_process", return_value={"stopped": True, "pids": [4321]}) as mock_stop,
                    mock.patch.object(self.mod, "start_headless_process") as mock_start,
                    mock.patch.object(self.mod, "save_status"),
                ):
                    rc, summary = self.mod.reconcile(mode="sync")
                self.assertEqual(rc, 0)
                self.assertEqual(summary["action"], "yielded")
                self.assertEqual(mock_stop.call_count, 1)
                self.assertEqual(mock_start.call_count, 0)

    def test_unattended_boot_validates_config_starts_headless_sets_proxy_env_and_triggers_huanling(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_TMP_DIR) as td:
            root = Path(td)
            v2_cfg = root / "v2-config.json"
            v2_cfg.write_text(json.dumps(SAMPLE_V2_CONFIG), encoding="utf-8")
            v2_bin = root / "sing-box.exe"
            v2_bin.write_bytes(b"fake-sing-box-bin")
            hd_root = root / "headless"
            hd_root.mkdir()

            with (
                mock.patch.object(self.mod, "V2_CFG", v2_cfg),
                mock.patch.object(self.mod, "V2_EXE", v2_bin),
                mock.patch.object(self.mod, "ROOT", hd_root),
                mock.patch.object(self.mod, "HEADLESS_EXE", hd_root / self.mod.HEADLESS_EXE_NAME),
                mock.patch.object(self.mod, "HEADLESS_CFG", hd_root / "config-headless.json"),
                mock.patch.object(self.mod, "HEADLESS_CACHE_DB", hd_root / "cache-headless.db"),
                mock.patch.object(self.mod, "PID_FILE", hd_root / "headless.pid"),
                mock.patch.object(self.mod, "list_interactive_user_sessions", return_value=[]),
                mock.patch.object(self.mod, "is_v2rayn_running", return_value=False),
                mock.patch.object(self.mod, "is_maint_lock_held", return_value=False),
                mock.patch.object(self.mod, "get_running_headless_pids", return_value=[]),
                mock.patch.object(self.mod, "is_port_listening", return_value=False),
                mock.patch.object(self.mod, "validate_singbox_config", return_value=(True, "")) as mock_check,
                mock.patch.object(self.mod, "start_headless_process", return_value=(True, 9999, "")) as mock_start,
                mock.patch.object(self.mod, "ensure_machine_proxy_env", return_value=True) as mock_env,
                mock.patch.object(self.mod, "trigger_huanling_optimizer", return_value="triggered") as mock_hl,
                mock.patch.object(self.mod, "save_status"),
            ):
                rc, summary = self.mod.reconcile(mode="sync")

            self.assertEqual(rc, 0)
            self.assertEqual(summary["action"], "started")
            self.assertEqual(summary["pid"], 9999)
            self.assertEqual(mock_check.call_count, 1)
            self.assertEqual(mock_start.call_count, 1)
            self.assertEqual(mock_env.call_count, 1)
            self.assertEqual(mock_hl.call_count, 1)
            written = json.loads((hd_root / "config-headless.json").read_text(encoding="utf-8"))
            self.assertEqual(written["experimental"]["cache_file"]["path"], str(hd_root / "cache-headless.db"))

    def test_already_running_with_same_hash_is_noop_and_invalid_new_config_preserves_running_daemon(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_TMP_DIR) as td:
            root = Path(td)
            v2_cfg = root / "v2-config.json"
            v2_cfg.write_text(json.dumps(SAMPLE_V2_CONFIG), encoding="utf-8")
            v2_bin = root / "sing-box.exe"
            v2_bin.write_bytes(b"fake-bin")
            hd_root = root / "headless"
            hd_root.mkdir()
            hd_cfg = hd_root / "config-headless.json"
            expected_cfg = self.mod.build_headless_config(SAMPLE_V2_CONFIG, hd_root / "cache-headless.db")
            hd_cfg.write_text(json.dumps(expected_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            hd_bin = hd_root / self.mod.HEADLESS_EXE_NAME
            hd_bin.write_bytes(b"fake-bin")

            # Case 1: Already running with identical binary & config -> pure no-op
            with (
                mock.patch.object(self.mod, "V2_CFG", v2_cfg),
                mock.patch.object(self.mod, "V2_EXE", v2_bin),
                mock.patch.object(self.mod, "ROOT", hd_root),
                mock.patch.object(self.mod, "HEADLESS_EXE", hd_bin),
                mock.patch.object(self.mod, "HEADLESS_CFG", hd_cfg),
                mock.patch.object(self.mod, "HEADLESS_CACHE_DB", hd_root / "cache-headless.db"),
                mock.patch.object(self.mod, "list_interactive_user_sessions", return_value=[]),
                mock.patch.object(self.mod, "is_v2rayn_running", return_value=False),
                mock.patch.object(self.mod, "is_maint_lock_held", return_value=False),
                mock.patch.object(self.mod, "get_running_headless_pids", return_value=[7777]),
                mock.patch.object(self.mod, "is_port_listening", return_value=True),
                mock.patch.object(self.mod, "ensure_machine_proxy_env", return_value=False),
                mock.patch.object(self.mod, "stop_headless_process") as mock_stop,
                mock.patch.object(self.mod, "start_headless_process") as mock_start,
                mock.patch.object(self.mod, "save_status"),
            ):
                rc, summary = self.mod.reconcile(mode="sync")
            self.assertEqual(rc, 0)
            self.assertEqual(summary["action"], "already-running")
            self.assertEqual(mock_stop.call_count, 0)
            self.assertEqual(mock_start.call_count, 0)

            # Case 2: Source config changes to broken JSON/invalid check -> MUST NOT stop healthy running daemon!
            v2_cfg.write_text(json.dumps({**SAMPLE_V2_CONFIG, "log": {"level": "bad-level"}}), encoding="utf-8")
            with (
                mock.patch.object(self.mod, "V2_CFG", v2_cfg),
                mock.patch.object(self.mod, "V2_EXE", v2_bin),
                mock.patch.object(self.mod, "ROOT", hd_root),
                mock.patch.object(self.mod, "HEADLESS_EXE", hd_bin),
                mock.patch.object(self.mod, "HEADLESS_CFG", hd_cfg),
                mock.patch.object(self.mod, "HEADLESS_CACHE_DB", hd_root / "cache-headless.db"),
                mock.patch.object(self.mod, "list_interactive_user_sessions", return_value=[]),
                mock.patch.object(self.mod, "is_v2rayn_running", return_value=False),
                mock.patch.object(self.mod, "is_maint_lock_held", return_value=False),
                mock.patch.object(self.mod, "get_running_headless_pids", return_value=[7777]),
                mock.patch.object(self.mod, "is_port_listening", return_value=True),
                mock.patch.object(self.mod, "validate_singbox_config", return_value=(False, "bad config")),
                mock.patch.object(self.mod, "stop_headless_process") as mock_stop,
                mock.patch.object(self.mod, "save_status"),
            ):
                rc2, summary2 = self.mod.reconcile(mode="sync")
            self.assertEqual(rc2, 0)
            self.assertEqual(summary2["action"], "kept-invalid-candidate")
            self.assertEqual(mock_stop.call_count, 0)

    def test_refuses_start_when_unknown_process_holds_ports(self) -> None:
        with (
            mock.patch.object(self.mod, "list_interactive_user_sessions", return_value=[]),
            mock.patch.object(self.mod, "is_v2rayn_running", return_value=False),
            mock.patch.object(self.mod, "is_maint_lock_held", return_value=False),
            mock.patch.object(self.mod, "get_running_headless_pids", return_value=[]),
            mock.patch.object(self.mod, "is_port_listening", side_effect=lambda port: port == 10808),
            mock.patch.object(self.mod, "start_headless_process") as mock_start,
            mock.patch.object(self.mod, "save_status"),
        ):
            rc, summary = self.mod.reconcile(mode="sync")
        self.assertEqual(rc, 0)
        self.assertEqual(summary["action"], "port-occupied-external")
        self.assertEqual(mock_start.call_count, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
