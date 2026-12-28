#!/usr/bin/env python3
"""Read-only post-migration audit for moved Windows Python/uv/CLI toolchains.

Detects stale path references left behind after relocating runtime/tool trees:
- pyvenv.cfg, uv-receipt.toml, editable *.pth / direct_url.json
- .cmd / .bat / .shim wrappers (stale old prefixes and missing targets)
- distlib/pip console launcher .exe embedded #! shebangs before PK\\x03\\x04
- uv PE trampoline .exe Win32 RT_RCDATA UV_PYTHON_PATH / UV_SCRIPT_DATA resources
- directory junctions still pointing under a retired prefix
- user-level INI/JSON tool configs (e.g. ~/.npmrc, UniGetUI ManagerPaths.json)

Exit codes: 0 = clean (0 findings), 1 = stale findings detected, 2 = invalid args.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import pathlib
import re
import sys
import zipfile

if os.name == "nt":
    import ctypes
    import ctypes.wintypes as wt

    _K32 = ctypes.windll.kernel32
    _LOAD_LIBRARY_AS_DATAFILE = 0x00000002
    _RT_RCDATA = ctypes.c_void_p(10)
    _K32.LoadLibraryExW.argtypes = [wt.LPCWSTR, wt.HANDLE, wt.DWORD]
    _K32.LoadLibraryExW.restype = wt.HMODULE
    _K32.FreeLibrary.argtypes = [wt.HMODULE]
    _K32.FindResourceExW.argtypes = [wt.HMODULE, ctypes.c_void_p, wt.LPCWSTR, wt.WORD]
    _K32.FindResourceExW.restype = wt.HRSRC
    _K32.SizeofResource.argtypes = [wt.HMODULE, wt.HRSRC]
    _K32.SizeofResource.restype = wt.DWORD
    _K32.LoadResource.argtypes = [wt.HMODULE, wt.HRSRC]
    _K32.LoadResource.restype = wt.HGLOBAL
    _K32.LockResource.argtypes = [wt.HGLOBAL]
    _K32.LockResource.restype = ctypes.c_void_p


_SKIP_EXE_NAMES = frozenset({"uv.exe", "uvx.exe", "uvw.exe", "python.exe", "pythonw.exe"})
_SHIM_PATH_RE = re.compile(r'^\s*path\s*=\s*"([^"]+)"', re.IGNORECASE | re.MULTILINE)
_CMD_EXE_RE = re.compile(r'"([A-Za-z]:[/\\][^"]+\.(?:exe|cmd|bat|ps1))"', re.IGNORECASE)
_DISTLIB_SHEBANG_RE = re.compile(rb"#!([^\r\n]+)\r?\n(?=PK\x03\x04)")
_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[/\\]")


def default_user_config_files() -> list[pathlib.Path]:
    """Return standard Windows user config paths prone to post-migration drift."""
    home_raw = os.environ.get("USERPROFILE") or os.environ.get("HOME")
    home = pathlib.Path(home_raw) if home_raw else pathlib.Path.home()
    candidates = [home / ".npmrc"]
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        candidates.append(pathlib.Path(local_appdata) / "UniGetUI" / "Configuration" / "ManagerPaths.json")
    elif home_raw:
        candidates.append(home / "AppData" / "Local" / "UniGetUI" / "Configuration" / "ManagerPaths.json")
    return candidates


def _is_candidate_target_path(value: str) -> bool:
    clean = value.strip().strip('"').strip("'")
    if not clean or "${" in clean or "%" in clean:
        return False
    return bool(_DRIVE_PATH_RE.match(clean) or os.path.isabs(clean))


def _iter_json_string_entries(node: object, prefix: str = "") -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for k, v in node.items():
            key_path = f"{prefix}.{k}" if prefix else str(k)
            out.extend(_iter_json_string_entries(v, key_path))
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            out.extend(_iter_json_string_entries(item, f"{prefix}[{idx}]"))
    elif isinstance(node, str):
        out.append((prefix or "$", node))
    return out


def _scan_config_file(
    config_path: pathlib.Path,
    prefix_variants: list[str],
    check_missing_targets: bool,
    findings: list[dict[str, str]],
) -> bool:
    if not config_path.is_file():
        return False
    try:
        text = config_path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return False

    if config_path.suffix.lower() == ".json":
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            hit = _matches_old(text, prefix_variants)
            if hit:
                line_preview = next(
                    (ln.strip() for ln in text.splitlines() if _matches_old(ln, prefix_variants)),
                    hit,
                )
                findings.append(
                    {
                        "category": "user_config",
                        "path": str(config_path),
                        "detail": line_preview[:180],
                    }
                )
            return True

        for key_path, raw_val in _iter_json_string_entries(payload):
            val = raw_val.strip()
            if _matches_old(val, prefix_variants):
                findings.append(
                    {
                        "category": "user_config",
                        "path": str(config_path),
                        "detail": f"{key_path}={val}"[:180],
                    }
                )
            elif check_missing_targets and _is_candidate_target_path(val):
                target = val.strip('"').strip("'")
                if not pathlib.Path(target).exists():
                    findings.append(
                        {
                            "category": "missing_config_target",
                            "path": str(config_path),
                            "detail": f"{key_path} target missing: {target}"[:180],
                        }
                    )
        return True

    # INI / key=value config (e.g. ~/.npmrc)
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if _matches_old(stripped, prefix_variants):
            findings.append(
                {
                    "category": "user_config",
                    "path": str(config_path),
                    "detail": stripped[:180],
                }
            )
            continue
        if check_missing_targets and "=" in stripped:
            key, val = stripped.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and _is_candidate_target_path(val) and not pathlib.Path(val).exists():
                findings.append(
                    {
                        "category": "missing_config_target",
                        "path": str(config_path),
                        "detail": f"{key} target missing: {val}"[:180],
                    }
                )
    return True


def _norm_prefix_variants(prefixes: list[str]) -> list[str]:
    out: list[str] = []
    for raw in prefixes:
        clean = raw.strip().rstrip("\\/")
        if not clean:
            continue
        bs = clean.replace("/", "\\").lower()
        fs = clean.replace("\\", "/").lower()
        for item in (bs, fs):
            if item not in out:
                out.append(item)
    return out


def _matches_old(text: str, prefix_variants: list[str]) -> str | None:
    low = text.lower()
    for variant in prefix_variants:
        if variant in low:
            return variant
    return None


def _read_win32_rcdata(exe_path: pathlib.Path, name: str) -> bytes | None:
    if os.name != "nt":
        return None
    h = _K32.LoadLibraryExW(str(exe_path), None, _LOAD_LIBRARY_AS_DATAFILE)
    if not h:
        return None
    try:
        hr = _K32.FindResourceExW(h, _RT_RCDATA, name, 0)
        if not hr:
            return None
        sz = _K32.SizeofResource(h, hr)
        hg = _K32.LoadResource(h, hr)
        ptr = _K32.LockResource(hg)
        return ctypes.string_at(ptr, sz)
    finally:
        _K32.FreeLibrary(h)


def _scan_exe(
    exe_path: pathlib.Path,
    prefix_variants: list[str],
    findings: list[dict[str, str]],
) -> None:
    if exe_path.name.lower() in _SKIP_EXE_NAMES:
        return
    try:
        size = exe_path.stat().st_size
    except OSError:
        return
    if size > 4 * 1024 * 1024:
        return

    # 1. Check Win32 RT_RCDATA uv trampoline resources (Windows native)
    py_res = _read_win32_rcdata(exe_path, "UV_PYTHON_PATH")
    if py_res is not None:
        py_text = py_res.decode("utf-8", errors="replace")
        hit = _matches_old(py_text, prefix_variants)
        if hit:
            findings.append(
                {
                    "category": "uv_trampoline_exe",
                    "path": str(exe_path),
                    "detail": f"UV_PYTHON_PATH={py_text}",
                }
            )
            return
        sc_res = _read_win32_rcdata(exe_path, "UV_SCRIPT_DATA")
        if sc_res and sc_res.startswith(b"PK\x03\x04"):
            try:
                with zipfile.ZipFile(io.BytesIO(sc_res), "r") as zf:
                    for member in zf.namelist():
                        body = zf.read(member).decode("utf-8", errors="replace")
                        if _matches_old(body, prefix_variants):
                            findings.append(
                                {
                                    "category": "uv_trampoline_exe",
                                    "path": str(exe_path),
                                    "detail": f"UV_SCRIPT_DATA/{member} references stale prefix",
                                }
                            )
                            return
            except zipfile.BadZipFile:
                pass
        return

    # 2. Check distlib/pip embedded shebang before PK\x03\x04
    try:
        data = exe_path.read_bytes()
    except OSError:
        return
    m = _DISTLIB_SHEBANG_RE.search(data)
    if m:
        sb = m.group(1).decode("utf-8", errors="replace").strip()
        if _matches_old(sb, prefix_variants):
            findings.append(
                {
                    "category": "distlib_exe",
                    "path": str(exe_path),
                    "detail": f"shebang={sb}",
                }
            )


def _scan_text_file(
    file_path: pathlib.Path,
    category: str,
    prefix_variants: list[str],
    check_missing_targets: bool,
    findings: list[dict[str, str]],
) -> None:
    try:
        text = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return

    if category == "direct_url_editable":
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return
        url = str(payload.get("url", ""))
        dir_info = payload.get("dir_info")
        if isinstance(dir_info, dict) and dir_info.get("editable") and _matches_old(url, prefix_variants):
            findings.append(
                {
                    "category": "editable_pth",
                    "path": str(file_path),
                    "detail": f"editable url={url}",
                }
            )
        return

    hit = _matches_old(text, prefix_variants)
    if hit:
        line_preview = next(
            (ln.strip() for ln in text.splitlines() if _matches_old(ln, prefix_variants)),
            hit,
        )
        findings.append(
            {
                "category": category,
                "path": str(file_path),
                "detail": line_preview[:180],
            }
        )
        return

    if check_missing_targets and category == "wrapper_shim":
        ext = file_path.suffix.lower()
        targets: list[str] = []
        if ext == ".shim":
            targets.extend(_SHIM_PATH_RE.findall(text))
        elif ext in (".cmd", ".bat"):
            targets.extend(_CMD_EXE_RE.findall(text))
        for target in targets:
            if not pathlib.Path(target).exists():
                findings.append(
                    {
                        "category": "missing_wrapper_target",
                        "path": str(file_path),
                        "detail": f"target missing: {target}",
                    }
                )


def _check_junction(
    junction_path: pathlib.Path,
    prefix_variants: list[str],
    findings: list[dict[str, str]],
) -> None:
    if not junction_path.exists() and not junction_path.is_symlink():
        return
    try:
        target = os.readlink(str(junction_path))
    except OSError:
        return
    clean_target = target
    if clean_target.startswith("\\\\?\\"):
        clean_target = clean_target[4:]
    if _matches_old(clean_target, prefix_variants):
        findings.append(
            {
                "category": "junction_target",
                "path": str(junction_path),
                "detail": f"target={clean_target}",
            }
        )


def audit_migration(
    roots: list[pathlib.Path],
    old_prefixes: list[str],
    junctions: list[pathlib.Path] | None = None,
    check_missing_targets: bool = False,
    config_files: list[pathlib.Path] | None = None,
) -> dict[str, object]:
    prefix_variants = _norm_prefix_variants(old_prefixes)
    findings: list[dict[str, str]] = []
    scanned_files = 0

    for root in roots:
        if not root.exists():
            continue
        for dirpath, _dirnames, filenames in os.walk(str(root), followlinks=False):
            dp = pathlib.Path(dirpath)
            for fname in filenames:
                low = fname.lower()
                fp = dp / fname
                if low == "pyvenv.cfg":
                    scanned_files += 1
                    _scan_text_file(fp, "pyvenv_cfg", prefix_variants, False, findings)
                elif low == "uv-receipt.toml":
                    scanned_files += 1
                    _scan_text_file(fp, "uv_receipt", prefix_variants, False, findings)
                elif low.endswith(".pth"):
                    scanned_files += 1
                    _scan_text_file(fp, "editable_pth", prefix_variants, False, findings)
                elif low == "direct_url.json":
                    scanned_files += 1
                    _scan_text_file(fp, "direct_url_editable", prefix_variants, False, findings)
                elif low.endswith((".cmd", ".bat", ".shim")) or low in (
                    "activate",
                    "activate.ps1",
                    "activate.csh",
                    "activate.fish",
                    "activate.nu",
                ):
                    scanned_files += 1
                    _scan_text_file(fp, "wrapper_shim", prefix_variants, check_missing_targets, findings)
                elif low.endswith(".exe"):
                    scanned_files += 1
                    _scan_exe(fp, prefix_variants, findings)

    for jp in junctions or []:
        _check_junction(jp, prefix_variants, findings)

    seen_configs: set[str] = set()
    for cfg in config_files or []:
        norm_key = os.path.normcase(os.path.normpath(str(cfg)))
        if norm_key in seen_configs:
            continue
        seen_configs.add(norm_key)
        if _scan_config_file(cfg, prefix_variants, check_missing_targets, findings):
            scanned_files += 1

    return {
        "ok": len(findings) == 0,
        "scannedFiles": scanned_files,
        "findingCount": len(findings),
        "findings": findings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit moved Python/uv/CLI toolchains for stale paths.")
    parser.add_argument("--old-prefix", action="append", required=True, help="Retired prefix to detect (repeatable)")
    parser.add_argument("--roots", nargs="*", default=[], help="Directories to scan")
    parser.add_argument("--check-junctions", nargs="*", default=[], help="Junction paths to check")
    parser.add_argument(
        "--check-config-files",
        nargs="*",
        default=[],
        help="User/package-manager INI or JSON config files to audit (e.g. ~/.npmrc, ManagerPaths.json)",
    )
    parser.add_argument(
        "--include-default-user-configs",
        action="store_true",
        help="Also audit default user configs (~/.npmrc and %%LOCALAPPDATA%%\\UniGetUI\\Configuration\\ManagerPaths.json)",
    )
    parser.add_argument(
        "--check-missing-targets",
        action="store_true",
        help="Flag .cmd/.bat/.shim and audited config entries pointing to missing targets",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    config_files = [pathlib.Path(c) for c in args.check_config_files]
    if args.include_default_user_configs:
        config_files.extend(default_user_config_files())

    if not args.roots and not args.check_junctions and not config_files:
        parser.error("at least one of --roots, --check-junctions, --check-config-files, or --include-default-user-configs is required")

    report = audit_migration(
        roots=[pathlib.Path(r) for r in args.roots],
        old_prefixes=args.old_prefix,
        junctions=[pathlib.Path(j) for j in args.check_junctions],
        check_missing_targets=args.check_missing_targets,
        config_files=config_files,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(f"ok={report['ok']} scanned={report['scannedFiles']} findings={report['findingCount']}")
        for f in report["findings"]:
            print(f"  [{f['category']}] {f['path']} :: {f['detail']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
