#!/usr/bin/env python3
"""Move a split-host bundled system skill group out of active-ledger coverage."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

sys.dont_write_bytecode = True
_SCRIPT_DIRECTORY = Path(__file__).resolve().parent
if str(_SCRIPT_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIRECTORY))

import install_skill_guarded_base as _base
from install_skill_guarded_base import InstallError, SAFE_SKILL_NAME
from reconcile_skill_source_records import MigrationError, _protect_acl, _verify_acl


def utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat().replace("+00:00", "Z")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def resolve_path(value: str | Path, *, external: bool = False) -> Path:
    path = Path(value)
    if not path.is_absolute() or not path.drive.endswith(":"):
        raise MigrationError(f"必须指定本机盘符绝对路径：{path}")
    if not external and path.drive.upper() != "D:":
        raise MigrationError(f"路径必须位于 D 盘：{path}")
    _base.ensure_no_reparse_ancestors(path, label="迁移路径")
    return path.resolve(strict=False)


def read_file(path: Path, label: str) -> bytes:
    if not path.is_file() or _base.is_reparse(path):
        raise MigrationError(f"{label} 不是安全普通文件：{path}")
    before = path.stat()
    data = path.read_bytes()
    after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
        raise MigrationError(f"{label} 读取期间发生变化：{path}")
    return data


def write_json(path: Path, value: dict[str, Any]) -> None:
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    temp = path.with_name(f".{path.name}.{os.getpid()}.{os.urandom(8).hex()}.tmp")
    try:
        with temp.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def load_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(read_file(path, label).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MigrationError(f"{label} 不是合法 UTF-8 JSON：{path}") from exc
    if not isinstance(value, dict):
        raise MigrationError(f"{label} 顶层必须是对象")
    return value


def build_plan(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    ledger_path = resolve_path(args.ledger)
    catalog_path = resolve_path(args.catalog)
    if ledger_path == catalog_path or ledger_path.samefile(catalog_path):
        raise MigrationError("ledger 和 catalog 不能指向同一文件")
    ledger_bytes = read_file(ledger_path, "source ledger")
    catalog_bytes = read_file(catalog_path, "catalog")
    ledger = json.loads(ledger_bytes.decode("utf-8-sig"))
    groups = [entry for entry in ledger.get("sources", []) if isinstance(entry, dict) and entry.get("id") == args.source_id]
    if len(groups) != 1:
        raise MigrationError(f"来源组必须唯一：{args.source_id}；实际 {len(groups)}")
    group = groups[0]
    skills = group.get("skills")
    if not isinstance(skills, list) or not skills or any(
        not isinstance(name, str)
        or not name.startswith(".system/")
        or not SAFE_SKILL_NAME.fullmatch(name.removeprefix(".system/"))
        for name in skills
    ):
        raise MigrationError("来源组 skills 必须是非空 .system 名称列表")
    if len({name.casefold() for name in skills}) != len(skills):
        raise MigrationError("来源组 skills 包含重复名称")
    active_system = ledger_path.parent / ".system"
    if _base.path_exists_strict(active_system, label="active .system"):
        raise MigrationError(f"active root 已包含 .system，不能执行外部化：{active_system}")
    external_root = resolve_path(args.external_root, external=True)
    if not external_root.is_dir():
        raise MigrationError(f"外部系统根不是安全目录：{external_root}")
    if ledger_path.is_relative_to(external_root) or catalog_path.is_relative_to(external_root):
        raise MigrationError("ledger、catalog 不能位于只读外部系统根内")
    marker = external_root / ".codex-system-skills.marker"
    marker_bytes = read_file(marker, "system marker")
    requested_missing = set(args.missing_skill)
    if any(name not in skills for name in requested_missing):
        raise MigrationError("missing-skill 必须属于来源组当前 skills")
    external_skills: list[str] = []
    external_missing: list[str] = []
    for name in skills:
        path = external_root / name.removeprefix(".system/")
        if not _base.path_exists_strict(path, label="外部系统技能"):
            external_missing.append(name)
        elif not path.is_dir() or _base.is_reparse(path):
            raise MigrationError(f"外部系统技能不是安全目录：{path}")
        else:
            external_skills.append(name)
    if set(external_missing) != requested_missing:
        raise MigrationError(f"外部根实际缺失项与显式 missing-skill 不一致：{external_missing!r}")
    plan = {
        "schema_version": 1,
        "kind": "external-system-ledger-migration",
        "status": "planned",
        "source_id": args.source_id,
        "ledger": str(ledger_path),
        "catalog": str(catalog_path),
        "ledger_before_sha256": sha256(ledger_bytes),
        "catalog_before_sha256": sha256(catalog_bytes),
        "external_root": str(external_root),
        "marker_sha256": sha256(marker_bytes),
        "external_skills": external_skills,
        "external_missing_skills": external_missing,
    }
    return plan, ledger, group


def create_backup(plan: dict[str, Any], backup_root: Path, tool_path: Path) -> Path:
    backup_root = resolve_path(backup_root)
    if backup_root.is_relative_to(plan["external_root"]):
        raise MigrationError("回滚点不能位于只读外部系统根内")
    if backup_root.exists():
        raise MigrationError(f"回滚点已存在：{backup_root}")
    backup_root.mkdir(parents=True)
    entries = []
    for label, key in (("ledger", "ledger"), ("catalog", "catalog")):
        path = Path(plan[key])
        data = read_file(path, label)
        backup = backup_root / f"{label}.json"
        backup.write_bytes(data)
        entries.append({
            "label": label,
            "target": str(path),
            "backup": str(backup),
            "sha256": sha256(data),
            "size": len(data),
        })
    tool_copy = backup_root / "tools" / tool_path.name
    tool_copy.parent.mkdir(parents=True)
    shutil.copyfile(tool_path, tool_copy)
    tool_bytes = read_file(tool_copy, "recovery tool")
    manifest = {
        "schema_version": 1,
        "kind": "external-system-ledger-rollback",
        "created_at": utc_now(),
        "backup_root": str(backup_root),
        "plan": plan,
        "entries": entries,
        "recovery_tool": {"path": str(tool_copy), "sha256": sha256(tool_bytes), "size": len(tool_bytes)},
    }
    manifest_path = backup_root / "manifest.json"
    write_json(manifest_path, manifest)
    manifest["acl"] = _protect_acl(backup_root)
    write_json(manifest_path, manifest)
    _protect_acl(backup_root)
    if _verify_acl(backup_root)["status"] != "pass":
        raise MigrationError("回滚点 ACL 验证失败")
    return manifest_path


def restore_backup(manifest_path: Path) -> None:
    manifest = load_json(manifest_path, "rollback manifest")
    for entry in manifest["entries"]:
        backup = Path(entry["backup"])
        data = read_file(backup, f"rollback {entry['label']}")
        if sha256(data) != entry["sha256"]:
            raise MigrationError(f"回滚载荷哈希不匹配：{backup}")
        target = Path(entry["target"])
        temp = target.with_name(f".{target.name}.{os.getpid()}.{os.urandom(8).hex()}.tmp")
        try:
            temp.write_bytes(data)
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)


def apply_plan(args: argparse.Namespace) -> dict[str, Any]:
    plan, ledger, group = build_plan(args)
    cache_root = resolve_path(args.plugin_cache_root)
    closure_script = resolve_path(args.closure_script)
    manifest_path = create_backup(plan, Path(args.backup_root), Path(__file__).resolve())
    try:
        group["skills"] = []
        group["external_root"] = plan["external_root"]
        group["external_skills"] = plan["external_skills"]
        group["external_missing_skills"] = plan["external_missing_skills"]
        group["status"] = "external-official"
        group["externalized_at"] = utc_now()
        if isinstance(ledger.get("history"), list):
            ledger["history"].append(
                f"{utc_now()}: externalized {args.source_id} to {plan['external_root']}; active coverage cleared without writing the external payload."
            )
        write_json(Path(plan["ledger"]), ledger)
        generator = Path(__file__).resolve().with_name("generate_skill_catalog.py")
        command = [
            sys.executable,
            "-X", "utf8",
            "-I",
            str(generator),
            "--write",
            "--active-root", str(Path(plan["ledger"]).parent),
            "--plugin-cache-root", str(cache_root),
            "--ledger", plan["ledger"],
            "--output", plan["catalog"],
            "--closure-script", str(closure_script),
        ]
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        if completed.returncode != 0:
            raise MigrationError(f"catalog 重建失败，exit={completed.returncode}：{(completed.stderr or completed.stdout).strip()}")
        final_ledger = load_json(Path(plan["ledger"]), "updated ledger")
        final_group = next(entry for entry in final_ledger["sources"] if entry.get("id") == args.source_id)
        if final_group.get("skills") != [] or final_group.get("status") != "external-official":
            raise MigrationError("更新后的来源组未保持 external-official 状态")
        result = {
            "schema_version": 1,
            "status": "succeeded",
            "source_id": args.source_id,
            "external_root": plan["external_root"],
            "external_skills": plan["external_skills"],
            "external_missing_skills": plan["external_missing_skills"],
            "ledger_sha256": sha256(Path(plan["ledger"]).read_bytes()),
            "catalog_sha256": sha256(Path(plan["catalog"]).read_bytes()),
            "backup_manifest": str(manifest_path),
        }
        write_json(Path(manifest_path).parent / "receipt.json", result)
        _protect_acl(Path(manifest_path).parent)
        _verify_acl(Path(manifest_path).parent)
        return result
    except Exception:
        restore_backup(manifest_path)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--external-root", required=True)
    parser.add_argument("--missing-skill", action="append", default=[])
    parser.add_argument("--output")
    parser.add_argument("--backup-root")
    parser.add_argument("--plugin-cache-root")
    parser.add_argument("--closure-script")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.plan:
            plan, _, _ = build_plan(args)
            if args.output:
                output = resolve_path(args.output)
                if output in (Path(plan["ledger"]), Path(plan["catalog"])) or output.is_relative_to(plan["external_root"]):
                    raise MigrationError("计划输出不能覆盖 ledger、catalog 或外部系统根")
                write_json(output, plan)
            print(json.dumps(plan, ensure_ascii=False, indent=2))
            return 0
        for field in ("backup_root", "plugin_cache_root", "closure_script"):
            if not getattr(args, field):
                parser.error(f"--apply requires --{field.replace('_', '-')}")
        result = apply_plan(args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (MigrationError, InstallError, OSError, ValueError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
