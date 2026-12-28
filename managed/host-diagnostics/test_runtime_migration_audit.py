#!/usr/bin/env python3
"""Sensitivity (red-then-green) unit tests for runtime_migration_audit.py."""

from __future__ import annotations

import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import runtime_migration_audit as auditor  # noqa: E402


def _make_distlib_exe(shebang_python: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("__main__.py", "print('ok')\n")
    return b"MZ" + (b"\x00" * 62) + f"#!{shebang_python}\n".encode("utf-8") + buf.getvalue()


class RuntimeMigrationAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="runtime-mig-audit-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_red_then_green_across_all_text_and_distlib_detectors(self) -> None:
        old_prefix = r"D:\Codex\tools"
        new_py = self.tmp / "new_python.exe"
        new_py.write_bytes(b"stub")

        # --- Negative control (RED): seed every migrated failure mode ---
        (self.tmp / "pyvenv.cfg").write_text("home = D:\\Codex\\tools\\python314-official\n", encoding="utf-8")
        (self.tmp / "uv-receipt.toml").write_text(
            'python = "D:/Codex/tools/python314-official/python.exe"\n', encoding="utf-8"
        )
        (self.tmp / "__editable__.crapper-0.1.0.pth").write_text("D:\\Codex\\tools\\crapper\\src\n", encoding="utf-8")
        dist_info = self.tmp / "crapper-0.1.0.dist-info"
        dist_info.mkdir()
        (dist_info / "direct_url.json").write_text(
            json.dumps({"url": "file:///D:/Codex/tools/crapper", "dir_info": {"editable": True}}),
            encoding="utf-8",
        )
        (self.tmp / "cmake.cmd").write_text(
            '@echo off\r\n"D:\\Dev\\tools\\cmake\\current\\bin\\cmake.exe" %*\r\n', encoding="utf-8"
        )
        (self.tmp / "yt-dlp.shim").write_text(f'path = "{old_prefix}\\venv\\Scripts\\yt-dlp.exe"\n', encoding="utf-8")
        (self.tmp / "yt-dlp.exe").write_bytes(_make_distlib_exe(r"D:\Codex\tools\agent-reach-venv\Scripts\python.exe"))

        red = auditor.audit_migration(
            roots=[self.tmp],
            old_prefixes=[old_prefix],
            check_missing_targets=True,
        )
        self.assertFalse(red["ok"])
        categories = {f["category"] for f in red["findings"]}
        self.assertEqual(
            categories,
            {
                "pyvenv_cfg",
                "uv_receipt",
                "editable_pth",
                "missing_wrapper_target",
                "wrapper_shim",
                "distlib_exe",
            },
        )
        self.assertEqual(red["findingCount"], 7)

        # CLI must exit 1 on RED
        cli_red = subprocess.run(
            [
                sys.executable,
                "-B",
                "-I",
                str(SCRIPT_DIR / "runtime_migration_audit.py"),
                "--old-prefix",
                old_prefix,
                "--roots",
                str(self.tmp),
                "--check-missing-targets",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cli_red.returncode, 1)
        self.assertFalse(json.loads(cli_red.stdout)["ok"])

        # --- Positive control (GREEN): repair every file to valid new paths ---
        (self.tmp / "pyvenv.cfg").write_text("home = D:\\Dev\\runtimes\\python\\3.14\n", encoding="utf-8")
        (self.tmp / "uv-receipt.toml").write_text(
            'python = "D:/Dev/runtimes/python/3.14/python.exe"\n', encoding="utf-8"
        )
        (self.tmp / "__editable__.crapper-0.1.0.pth").write_text("D:\\Dev\\tools\\crapper\\src\n", encoding="utf-8")
        (dist_info / "direct_url.json").write_text(
            json.dumps({"url": "file:///D:/Dev/tools/crapper", "dir_info": {"editable": True}}),
            encoding="utf-8",
        )
        (self.tmp / "cmake.cmd").write_text(f'@echo off\r\n"{new_py}" %*\r\n', encoding="utf-8")
        (self.tmp / "yt-dlp.shim").write_text(f'path = "{new_py}"\n', encoding="utf-8")
        (self.tmp / "yt-dlp.exe").write_bytes(_make_distlib_exe(str(new_py)))

        green = auditor.audit_migration(
            roots=[self.tmp],
            old_prefixes=[old_prefix],
            check_missing_targets=True,
        )
        self.assertTrue(green["ok"], msg=f"unexpected findings: {green['findings']}")
        self.assertEqual(green["findingCount"], 0)

        cli_green = subprocess.run(
            [
                sys.executable,
                "-B",
                "-I",
                str(SCRIPT_DIR / "runtime_migration_audit.py"),
                "--old-prefix",
                old_prefix,
                "--roots",
                str(self.tmp),
                "--check-missing-targets",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cli_green.returncode, 0)
        self.assertTrue(json.loads(cli_green.stdout)["ok"])

    def test_ignores_non_editable_wheel_direct_url_history(self) -> None:
        dist_info = self.tmp / "feedparser-6.0.14.dist-info"
        dist_info.mkdir()
        (dist_info / "direct_url.json").write_text(
            json.dumps(
                {
                    "url": "file:///D:/Codex/.codex/backups_state/toolchain/feedparser.whl",
                    "archive_info": {},
                }
            ),
            encoding="utf-8",
        )
        res = auditor.audit_migration(roots=[self.tmp], old_prefixes=[r"D:\Codex"])
        self.assertTrue(res["ok"])

    def test_junction_detector_red_and_green(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows directory junction test")
        old_dir = self.tmp / "old_root" / "7.7.1"
        new_dir = self.tmp / "new_root" / "7.7.1"
        old_dir.mkdir(parents=True)
        new_dir.mkdir(parents=True)
        junc = self.tmp / "pwsh_link"

        subprocess.run(["cmd", "/c", "mklink", "/J", str(junc), str(old_dir)], check=True, capture_output=True)
        try:
            red = auditor.audit_migration(
                roots=[],
                old_prefixes=[str(self.tmp / "old_root")],
                junctions=[junc],
            )
            self.assertFalse(red["ok"])
            self.assertEqual(red["findings"][0]["category"], "junction_target")
        finally:
            os.rmdir(junc)

        subprocess.run(["cmd", "/c", "mklink", "/J", str(junc), str(new_dir)], check=True, capture_output=True)
        try:
            green = auditor.audit_migration(
                roots=[],
                old_prefixes=[str(self.tmp / "old_root")],
                junctions=[junc],
            )
            self.assertTrue(green["ok"])
        finally:
            os.rmdir(junc)

    def test_uv_trampoline_rcdata_red_and_green(self) -> None:
        fake_exe = self.tmp / "serena.exe"
        fake_exe.write_bytes(b"MZ" + b"\x00" * 64)

        red_zip_buf = io.BytesIO()
        with zipfile.ZipFile(red_zip_buf, "w") as zf:
            zf.writestr("__main__.py", "#!D:\\Codex\\tools\\uv\\tools\\serena-agent\\Scripts\\python.exe\n")
        green_zip_buf = io.BytesIO()
        with zipfile.ZipFile(green_zip_buf, "w") as zf:
            zf.writestr("__main__.py", "#!D:\\Dev\\tools\\uv\\tools\\serena-agent\\Scripts\\python.exe\n")

        def red_reader(_path, name):
            if name == "UV_PYTHON_PATH":
                return b"D:\\Codex\\tools\\uv\\tools\\serena-agent\\Scripts\\python.exe"
            if name == "UV_SCRIPT_DATA":
                return red_zip_buf.getvalue()
            return None

        def red_script_only_reader(_path, name):
            if name == "UV_PYTHON_PATH":
                return b"D:\\Dev\\tools\\uv\\tools\\serena-agent\\Scripts\\python.exe"
            if name == "UV_SCRIPT_DATA":
                return red_zip_buf.getvalue()
            return None

        def green_reader(_path, name):
            if name == "UV_PYTHON_PATH":
                return b"D:\\Dev\\tools\\uv\\tools\\serena-agent\\Scripts\\python.exe"
            if name == "UV_SCRIPT_DATA":
                return green_zip_buf.getvalue()
            return None

        with mock.patch.object(auditor, "_read_win32_rcdata", side_effect=red_reader):
            red = auditor.audit_migration(roots=[self.tmp], old_prefixes=[r"D:\Codex\tools"])
            self.assertFalse(red["ok"])
            self.assertEqual(red["findings"][0]["category"], "uv_trampoline_exe")

        with mock.patch.object(auditor, "_read_win32_rcdata", side_effect=red_script_only_reader):
            red2 = auditor.audit_migration(roots=[self.tmp], old_prefixes=[r"D:\Codex\tools"])
            self.assertFalse(red2["ok"])
            self.assertEqual(red2["findings"][0]["category"], "uv_trampoline_exe")

        with mock.patch.object(auditor, "_read_win32_rcdata", side_effect=green_reader):
            green = auditor.audit_migration(roots=[self.tmp], old_prefixes=[r"D:\Codex\tools"])
            self.assertTrue(green["ok"])


if __name__ == "__main__":
    unittest.main()
