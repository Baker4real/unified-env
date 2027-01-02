"""Backup moves, activation, retirement, rollback and post-activation checks of skill directories.

Part of the guarded skill installer; ``install_skill_guarded.py`` is the entry point.
"""

from __future__ import annotations

import contextlib
import errno
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from system_skill_provenance_repair import (
    _identity as system_path_identity,
)
import install_skill_guarded_base as _base
import install_skill_guarded_tree as _tree
from install_skill_guarded_base import InstallError, RecoveryRequiredError


# Magpie deploys skills to agents from its Library since Skills Manager was uninstalled on
# 2026-11-08: an activated skill reaches the agents Magpie serves only once the Library lists
# it.  Tests point these paths at fixtures.
MAGPIE_LIBRARY = Path(r"D:\UserData\.config\magpie\library.json")
MAGPIE_SCOPED_WRITER = Path(r"D:\Dev\tools\magpie-scoped-library\magpie-scoped-library.exe")
# Windows agents that Magpie deploys as static copies rather than symlinks (junctionBlind /
# sandboxed Desktop plugin copies); updating the active root does not refresh them until Magpie
# reconciles that skill.
MAGPIE_COPY_AGENTS = frozenset(("antigravity", "claude-desktop"))
MAGPIE_SCOPED_VERSION_RE = re.compile(rb"^magpie v\d+\.\d+\.\d+\+libraryscope\.1$")
MAGPIE_AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
OFFICE_SKILL_ROOT = Path("D:/Codex/.codex/skills")
OFFICE_MAGPIE_LIBRARY = Path("D:/Apps/Magpie/data/library.json")


def read_only_relative_paths(root: Path) -> list[str]:
    """Capture the write-bit state that make_tree_writable intentionally changes."""
    _base.ensure_tree_no_reparse(root, label="只读属性盘点目录")
    result: list[str] = []
    if not (root.stat().st_mode & stat.S_IWRITE):
        result.append(".")
    for current, directories, files in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        for name in [*directories, *files]:
            child = current_path / name
            if not (child.stat().st_mode & stat.S_IWRITE):
                result.append(child.relative_to(root).as_posix())
    return sorted(result)


def restore_read_only_paths(root: Path, relative_paths: list[str]) -> None:
    """Restore only the read-only bits cleared for a guarded tree move."""
    for relative in sorted(relative_paths, key=lambda value: value.count("/"), reverse=True):
        target = root if relative == "." else root / Path(relative)
        if not _base.path_exists_strict(target, label="只读属性恢复目标"):
            raise InstallError(f"只读属性恢复目标不存在：{target}")
        target.chmod(target.stat().st_mode & ~stat.S_IWRITE)


def merge_tree_contents(source: Path, destination: Path) -> None:
    """Merge a backup fragment into a source fragment without deleting either side."""
    _base.ensure_tree_no_reparse(source, label="恢复来源目录")
    if _base.path_exists_strict(destination, label="恢复目标目录"):
        if _base.is_reparse(destination) or not destination.is_dir():
            raise InstallError(f"恢复目标必须是普通目录：{destination}")
        _tree.make_tree_writable(destination)
    else:
        destination.mkdir(parents=True)
    for current, directories, files in os.walk(source, topdown=True, followlinks=False):
        directories.sort(key=str.casefold)
        files.sort(key=str.casefold)
        current_path = Path(current)
        relative = current_path.relative_to(source)
        target_directory = destination / relative
        target_directory.mkdir(exist_ok=True)
        for directory in directories:
            (target_directory / directory).mkdir(exist_ok=True)
        for filename in files:
            shutil.copyfile(current_path / filename, target_directory / filename)


def restore_move_union(
    *,
    source: Path,
    destination: Path,
    seal: dict[str, Any],
    label: str,
) -> None:
    """Reconstruct a tree after shutil.move partially copied or removed it."""
    if _base.path_exists_strict(source, label=f"{label}来源"):
        merge_tree_contents(source, destination)
    _tree.verify_tree_seal(destination, seal=seal, label=label)


def move_active_to_backup(active: Path, backup: Path) -> tuple[dict[str, Any], list[str]]:
    """Move active state while guaranteeing restoration after a partial fallback."""
    seal = _tree.tree_content_seal(active)
    read_only_paths = read_only_relative_paths(active)
    try:
        _tree.make_tree_writable(active)
        shutil.move(str(active), str(backup))
        _tree.verify_tree_seal(backup, seal=seal, label="active skill 事务备份")
        restore_read_only_paths(backup, read_only_paths)
    except Exception as move_error:
        try:
            restore_move_union(
                source=backup,
                destination=active,
                seal=seal,
                label="备份移动失败后的 active skill",
            )
            restore_read_only_paths(active, read_only_paths)
        except Exception as restore_error:
            raise RecoveryRequiredError(
                f"active skill 备份移动失败且无法证明恢复：{move_error}；恢复错误：{restore_error}"
            ) from restore_error
        raise InstallError(
            f"active skill 备份移动失败；原 active 已按内容 seal 恢复：{move_error}"
        ) from move_error
    return seal, read_only_paths


def verify_activation_readability(
    *,
    active_root: Path,
    names: list[str],
    interpreter: Path,
    evidence_dir: Path,
) -> dict[str, Any]:
    roots = [str(active_root / name) for name in names]
    probe_environment = dict(os.environ)
    probe_environment["CODEX_SKILL_READ_ROOTS"] = json.dumps(roots, ensure_ascii=False)
    probe_code = """
import json, os
from pathlib import Path

roots = [Path(item) for item in json.loads(os.environ["CODEX_SKILL_READ_ROOTS"])]
directory_count = 0
file_count = 0

def is_reparse(path):
    attributes = getattr(path.lstat(), "st_file_attributes", 0)
    return path.is_symlink() or bool(attributes & 0x400)

for root in roots:
    root.lstat()
    if is_reparse(root) or not root.is_dir():
        raise RuntimeError(f"reparse/non-directory root: {root}")
    for current, directories, files in os.walk(root, topdown=True, followlinks=False):
        directory_count += 1
        current_path = Path(current)
        if is_reparse(current_path) or not current_path.is_dir():
            raise RuntimeError(f"reparse/non-directory path: {current_path}")
        for directory in directories:
            child = current_path / directory
            if is_reparse(child) or not child.is_dir():
                raise RuntimeError(f"reparse/non-directory child: {child}")
        for filename in files:
            child = current_path / filename
            if is_reparse(child) or not child.is_file():
                raise RuntimeError(f"non-regular file: {child}")
            with child.open("rb") as stream:
                while stream.read(1024 * 1024):
                    pass
            file_count += 1
print(json.dumps({"directory_count": directory_count, "file_count": file_count}))
"""
    runtime_result = _base.run_process(
        [str(interpreter), "-c", probe_code],
        evidence_dir=evidence_dir,
        label="activation-readability-process",
        env=probe_environment,
    )
    try:
        runtime_payload = json.loads(runtime_result.stdout)
    except json.JSONDecodeError as exc:
        raise InstallError(f"activation readability 子进程未返回合法 JSON：{exc}") from exc

    powershell = shutil.which("pwsh.exe") or shutil.which("powershell.exe")
    if not powershell:
        raise InstallError("无法找到 PowerShell，不能验证 Windows ACL 继承")
    acl_script = r"""
$ErrorActionPreference = 'Stop'
$roots = ConvertFrom-Json ([Environment]::GetEnvironmentVariable('CODEX_SKILL_READ_ROOTS', 'Process'))
$normalRuntimeSids = @('S-1-5-11', 'S-1-5-32-545')
$itemCount = 0
foreach ($root in $roots) {
    $items = @((Get-Item -LiteralPath $root -Force -ErrorAction Stop)) + @(
        Get-ChildItem -LiteralPath $root -Force -Recurse -ErrorAction Stop
    )
    foreach ($item in $items) {
        $acl = Get-Acl -LiteralPath $item.FullName -ErrorAction Stop
        if ($acl.AreAccessRulesProtected) {
            throw "受保护 ACL 未从 active root 继承：$($item.FullName)"
        }
        $inheritedAllowSids = @(
            $acl.Access |
                Where-Object { $_.IsInherited -and $_.AccessControlType -eq 'Allow' } |
                ForEach-Object {
                    try {
                        $_.IdentityReference.Translate(
                            [System.Security.Principal.SecurityIdentifier]
                        ).Value
                    } catch {}
                }
        )
        if (@($inheritedAllowSids | Where-Object { $normalRuntimeSids -contains $_ }).Count -eq 0) {
            throw "active skill 缺少普通运行身份的继承读取权限：$($item.FullName)"
        }
        $itemCount++
    }
}
[ordered]@{ item_count = $itemCount } | ConvertTo-Json -Compress
"""
    acl_result = _base.run_process(
        [
            powershell,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            acl_script,
        ],
        evidence_dir=evidence_dir,
        label="activation-acl-inheritance",
        env=probe_environment,
    )
    try:
        acl_payload = json.loads(acl_result.stdout.lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        raise InstallError(f"ACL 继承检查未返回合法 JSON：{exc}") from exc
    return {
        "status": "passed",
        "process": "new-child-process",
        "directory_count": int(runtime_payload["directory_count"]),
        "file_count": int(runtime_payload["file_count"]),
        "acl_item_count": int(acl_payload["item_count"]),
    }


def magpie_library_visibility(*, names: list[str], skill_root: Path) -> dict[str, Any]:
    """Report whether Magpie's Library lists every activated skill; read-only and fail-open.

    Only ``skills[].name`` is read.  Nothing else from library.json, whose ``mcp`` section holds
    credentials, reaches the result, stderr or an exception message.  An absent, unreadable or
    malformed library reports ``unknown``, and no outcome here fails the transaction.
    """
    try:
        return _magpie_library_visibility(names=names, skill_root=skill_root)
    except Exception:  # the transaction has already succeeded; a report must not roll it back
        return {"status": "unknown", "reason": "check-failed"}


def _magpie_library_path(skill_root: Path) -> Path:
    if skill_root == OFFICE_SKILL_ROOT and socket.gethostname().upper() == "PC-20250421IVIW":
        _base.ensure_no_reparse_ancestors(OFFICE_MAGPIE_LIBRARY, label="Magpie portable library")
        return OFFICE_MAGPIE_LIBRARY
    return MAGPIE_LIBRARY


def _magpie_library_visibility(*, names: list[str], skill_root: Path) -> dict[str, Any]:
    try:
        data = _magpie_library_path(skill_root).read_bytes()
    except FileNotFoundError:
        return {"status": "unknown", "reason": "library-not-found"}
    except OSError:
        return {"status": "unknown", "reason": "library-unreadable"}
    try:
        library = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError):  # UnicodeDecodeError and JSONDecodeError are ValueErrors
        return {"status": "unknown", "reason": "library-invalid-json"}
    entries = library.get("skills") if isinstance(library, dict) else None
    if not isinstance(entries, list):
        return {"status": "unknown", "reason": "library-has-no-skills-list"}
    listed = {
        entry["name"]
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }
    missing = [name for name in names if name not in listed]
    if not missing:
        return {"status": "present"}
    folders = "、".join(str(skill_root / name) for name in missing)
    hint = f"在 Magpie 的 Library 页添加 folder source {folders}，再运行 magpie library sync"
    print(
        f"[magpie-library] 安装已完成，但 Magpie Library 未列出 {'、'.join(missing)}，"
        f"经 Magpie 部署的 agent 看不到：{hint}",
        file=sys.stderr,
    )
    return {"status": "missing", "missing": missing, "hint": hint}


def _path_is_reparse(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(callable(is_junction) and path.exists() and is_junction())
    except OSError:
        return True


def _normalized_existing_dir(raw: object) -> Path | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return Path(raw).resolve(strict=True)
    except OSError:
        return None


def _copy_sync_targets(
    library: dict[str, Any],
    *,
    names: list[str],
    skill_root: Path,
) -> tuple[list[dict[str, Any]], str | None]:
    if library.get("sharedSkills", False) or library.get("skillRouter", False):
        return [], "direct-delivery-required"
    entries = library.get("skills")
    if not isinstance(entries, list):
        return [], "library-has-no-skills-list"
    by_name: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            by_name.setdefault(entry["name"], entry)

    copy_all = bool(library.get("copySkills", False))
    skill_how = library.get("skillHow") if isinstance(library.get("skillHow"), dict) else {}

    targets: list[dict[str, Any]] = []
    for name in names:
        entry = by_name.get(name)
        if entry is None or entry.get("offHere"):
            continue
        source = entry.get("source")
        if not isinstance(source, dict) or source.get("kind") != "folder":
            continue
        expected_dir = _normalized_existing_dir(str(skill_root / name))
        registered_dir = _normalized_existing_dir(source.get("dir"))
        if expected_dir is None or registered_dir is None or registered_dir != expected_dir:
            continue
        raw_agents = entry.get("agents")
        if not isinstance(raw_agents, list):
            continue
        agents = sorted(
            {
                agent
                for agent in raw_agents
                if isinstance(agent, str) and MAGPIE_AGENT_ID_RE.fullmatch(agent)
            }
        )
        copy_agents = sorted(
            agent
            for agent in agents
            if agent in MAGPIE_COPY_AGENTS or copy_all or skill_how.get(agent) == "copy"
        )
        if copy_agents:
            targets.append({"name": name, "agents": agents, "copy_agents": copy_agents})
    return targets, None


@contextlib.contextmanager
def _magpie_scoped_write_lock(library_path: Path, *, timeout_seconds: float = 3.0):
    if os.name != "nt":
        raise RuntimeError("windows-required")
    import msvcrt

    if any(_path_is_reparse(path) for path in (library_path, *library_path.parents)):
        raise RuntimeError("config-root-mismatch")
    lock_path = library_path.resolve(strict=True).with_name("library.scoped.lock")
    if lock_path.exists() and (_path_is_reparse(lock_path) or not lock_path.is_file()):
        raise RuntimeError("invalid-magpie-scoped-lock")
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    with lock_path.open("a+b") as handle:
        while True:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError("magpie-scoped-write-busy") from error
                time.sleep(0.1)
        try:
            yield
        finally:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass


@contextlib.contextmanager
def _magpie_scoped_endpoint(*, writer_path: Path, library_path: Path):
    if not writer_path.is_file() or _path_is_reparse(writer_path):
        raise FileNotFoundError("writer-unavailable")
    resolved_writer = writer_path.resolve(strict=True)
    if (resolved_writer.parent / ".portable").exists() or (resolved_writer.parent / "data").is_dir():
        raise RuntimeError("config-root-mismatch")
    resolved_library = library_path.resolve(strict=True)
    if resolved_library.parent.name.casefold() != "magpie":
        raise RuntimeError("config-root-mismatch")

    env = {k: v for k, v in os.environ.items() if not k.startswith("MAGPIE_WEB_")}
    env["XDG_CONFIG_HOME"] = str(resolved_library.parent.parent)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    version = subprocess.run(
        [str(resolved_writer), "--version"],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        timeout=6,
        check=False,
    )
    if version.returncode != 0 or not MAGPIE_SCOPED_VERSION_RE.fullmatch(version.stdout.strip()):
        raise RuntimeError("writer-unavailable")

    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    key = secrets.token_hex(32)
    env["MAGPIE_WEB_KEY"] = key
    process = subprocess.Popen(
        [str(resolved_writer), "web", "--library-scoped", "--addr", f"127.0.0.1:{port}"],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    try:
        deadline = time.monotonic() + 12.0
        while True:
            if process.poll() is not None:
                raise RuntimeError("magpie-endpoint-exited")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                    break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("magpie-endpoint-timeout")
                time.sleep(0.10)

        def request(method: str, suffix: str = "", payload: dict[str, Any] | None = None) -> dict[str, Any]:
            if process.poll() is not None:
                raise RuntimeError("magpie-endpoint-exited")
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            try:
                body = json.dumps(payload) if payload is not None else None
                connection.request(
                    method,
                    f"/api/library/scoped{suffix}",
                    body,
                    {"Content-Type": "application/json", "Cookie": f"magpie_web_{port}={key}"},
                )
                reply = connection.getresponse()
                raw = reply.read(2_000_001)
                if reply.status != 200 or len(raw) > 2_000_000:
                    raise RuntimeError("magpie-scoped-library-request-failed")
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise RuntimeError("magpie-scoped-library-request-failed")
                return parsed
            finally:
                connection.close()

        capability = request("GET")
        state_path = capability.get("statePath")
        if (
            capability.get("scopeVersion") != 1
            or not isinstance(state_path, str)
            or _normalized_existing_dir(str(Path(state_path).parent)) != resolved_library.parent
            or Path(state_path).name.casefold() != resolved_library.name.casefold()
        ):
            raise RuntimeError("config-root-mismatch")
        yield lambda route, payload: request("POST", f"/{route}", payload)
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=6)


def _magpie_sync_copy_hosts(
    *,
    names: list[str],
    skill_root: Path,
    magpie_library: dict[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(magpie_library, dict) or magpie_library.get("status") != "present":
        return {"status": "skipped", "reason": "library-not-present"}
    try:
        library_path = _magpie_library_path(skill_root)
        data = library_path.read_bytes()
    except FileNotFoundError:
        return {"status": "skipped", "reason": "library-not-found"}
    except OSError:
        return {"status": "skipped", "reason": "library-unreadable"}
    try:
        library = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        return {"status": "skipped", "reason": "library-invalid-json"}
    if not isinstance(library, dict):
        return {"status": "skipped", "reason": "library-has-no-skills-list"}

    targets, skip_reason = _copy_sync_targets(library, names=names, skill_root=skill_root)
    if skip_reason is not None:
        return {"status": "skipped", "reason": skip_reason}
    if not targets:
        return {"status": "not-needed"}
    # The scoped writer is bound to the normal XDG state, not the portable installation.
    if library_path == OFFICE_MAGPIE_LIBRARY:
        return {"status": "failed", "reason": "portable-library-read-only"}
    if os.name != "nt":
        return {"status": "skipped", "reason": "windows-required"}
    if not MAGPIE_SCOPED_WRITER.is_file():
        return {"status": "skipped", "reason": "writer-unavailable"}

    skill_results: list[dict[str, Any]] = []
    any_problem = False
    try:
        with _magpie_scoped_write_lock(MAGPIE_LIBRARY):
            with _magpie_scoped_endpoint(writer_path=MAGPIE_SCOPED_WRITER, library_path=MAGPIE_LIBRARY) as post:
                for target in targets:
                    reply = post(
                        "skills/agents",
                        {"name": target["name"], "agents": target["agents"]},
                    )
                    res = reply.get("result") if isinstance(reply.get("result"), dict) else {}
                    changed = sorted(
                        agent
                        for agent in (res.get("changed") or [])
                        if isinstance(agent, str) and MAGPIE_AGENT_ID_RE.fullmatch(agent)
                    )
                    raw_problems = res.get("problems") if isinstance(res.get("problems"), list) else []
                    problems = [
                        {
                            "agent": p.get("agent", "")
                            if isinstance(p.get("agent"), str) and MAGPIE_AGENT_ID_RE.fullmatch(p.get("agent", ""))
                            else "",
                            "what": p.get("what", "") if isinstance(p.get("what"), str) else "",
                        }
                        for p in raw_problems
                        if isinstance(p, dict)
                    ]
                    if problems:
                        any_problem = True
                    skill_results.append(
                        {
                            "name": target["name"],
                            "copy_agents": target["copy_agents"],
                            "changed": changed,
                            "problems": problems,
                        }
                    )
    except TimeoutError:
        print(
            "[magpie-copy-sync] Magpie 限定写入锁正忙，跳过本次副本刷新；可稍后手动执行 magpie library sync。",
            file=sys.stderr,
        )
        return {"status": "skipped", "reason": "magpie-scoped-write-busy"}
    except FileNotFoundError:
        return {"status": "skipped", "reason": "writer-unavailable"}
    except RuntimeError as error:
        reason = str(error) if str(error) in {
            "windows-required",
            "config-root-mismatch",
            "invalid-magpie-scoped-lock",
            "writer-unavailable",
            "magpie-endpoint-exited",
            "magpie-endpoint-timeout",
            "magpie-scoped-library-request-failed",
        } else "sync-failed"
        print(
            f"[magpie-copy-sync] 副本宿主自动刷新未完成（{reason}）；统一根已提交，可稍后手动执行 magpie library sync。",
            file=sys.stderr,
        )
        return {"status": "failed", "reason": reason}

    status = "partial" if any_problem else "synced"
    if any_problem:
        print(
            "[magpie-copy-sync] 部分副本宿主刷新返回问题（可能是副本已被手工修改）；统一根已提交，请在 Magpie Library 核对。",
            file=sys.stderr,
        )
    return {"status": status, "skills": skill_results}


def magpie_sync_copy_hosts(
    *,
    names: list[str],
    skill_root: Path,
    magpie_library: dict[str, Any] | None,
) -> dict[str, Any]:
    """Refresh Magpie copy-delivered hosts (e.g. Antigravity, Claude Desktop) for updated skills.

    Scoped strictly to the activated skill(s) through the managed magpie-scoped-library writer,
    leaving unrelated skills and MCP configs untouched.  Fail-open: any error is reported and
    never rolls back an already-succeeded active skill transaction.
    """
    try:
        return _magpie_sync_copy_hosts(
            names=names,
            skill_root=skill_root,
            magpie_library=magpie_library,
        )
    except Exception:
        print(
            "[magpie-copy-sync] 副本宿主自动刷新失败（sync-failed）；统一根已提交，可稍后手动执行 magpie library sync。",
            file=sys.stderr,
        )
        return {"status": "failed", "reason": "sync-failed"}


def backup_file(path: Path, backup_root: Path, label: str) -> Path | None:
    if not path.exists():
        return None
    backup = backup_root / label
    _base.ensure_dir(backup.parent, label="backup 目录")
    shutil.copy2(path, backup)
    if _base.sha256_file(path) != _base.sha256_file(backup):
        raise InstallError(f"backup 指纹不一致：{path}")
    return backup


def retire_directories(
    *,
    active_root: Path,
    names: list[str],
    backup_root: Path,
    records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    _base.ensure_dir(backup_root, label="retired skill backup 目录")
    _base.ensure_no_reparse_ancestors(active_root, label="active root")
    _base.ensure_no_reparse_ancestors(backup_root, label="retired skill backup 目录")
    for name in names:
        active = _base.d_path(active_root / name, label=f"待退场 active skill {name}")
        if not _base.path_exists_strict(active, label=f"待退场 active skill {name}"):
            raise InstallError(f"待退场 active skill 不存在：{active}")
        if _base.is_reparse(active) or not active.is_dir():
            raise InstallError(f"待退场 active skill 不是安全目录：{active}")
        record = {
            "name": name,
            "active": str(active),
            "backup": str(backup_root / name),
            "activation_temp": str(
                active_root / f"_disabled-guarded-retired-{name}-{uuid.uuid4().hex}"
            ),
            "had_existing": True,
            "backup_moved": False,
            "backup_seal": None,
            "backup_read_only_paths": [],
            "pre_activation_recovery_error": None,
            "activated": False,
            "retired": True,
        }
        records.append(record)
        try:
            backup_seal, backup_read_only_paths = move_active_to_backup(
                active,
                backup_root / name,
            )
            record["backup_seal"] = backup_seal
            record["backup_read_only_paths"] = backup_read_only_paths
            record["backup_moved"] = True
        except RecoveryRequiredError as exc:
            record["pre_activation_recovery_error"] = str(exc)
            raise
    return records


def activate_directories(
    *,
    stage_root: Path,
    active_root: Path,
    names: list[str],
    backup_root: Path,
    records: list[dict[str, Any]],
    payload_seals: dict[str, dict[str, Any]],
    must_not_exist: set[str] | None = None,
) -> list[dict[str, Any]]:
    _base.ensure_dir(backup_root, label="skill backup 目录")
    _base.ensure_no_reparse_ancestors(active_root, label="active root")
    _base.ensure_no_reparse_ancestors(backup_root, label="skill backup 目录")
    protected_new_names = set(must_not_exist or ())
    unexpected_protected_names = protected_new_names - set(names)
    if unexpected_protected_names:
        raise InstallError(
            "must_not_exist 包含非目标 skill："
            + ", ".join(sorted(unexpected_protected_names))
        )
    for name in names:
        staged = stage_root / name
        seal = payload_seals.get(name)
        if not isinstance(seal, dict):
            raise InstallError(f"staging 缺少 skill 内容 seal：{name}")
        _tree.verify_tree_seal(staged, seal=seal, label=f"staging skill {name}")
        active = _base.d_path(active_root / name, label=f"active skill {name}")
        active_exists = _base.path_exists_strict(active, label=f"active skill {name}")
        if name in protected_new_names and active_exists:
            raise InstallError(f"canonical rename successor 已在换入前出现：{active}")
        if active_exists and _base.is_reparse(active):
            raise InstallError(f"active skill 目标是 reparse point：{active}")
        if active_exists and not active.is_dir():
            raise InstallError(f"active skill 目标不是目录：{active}")
        activation_temp = _base.d_path(
            active_root / f"_disabled-guarded-{name}-{uuid.uuid4().hex}",
            label=f"激活临时目录 {name}",
        )
        record = {
            "name": name,
            "active": str(active),
            "backup": str(backup_root / name),
            "activation_temp": str(activation_temp),
            "had_existing": active_exists,
            "backup_moved": False,
            "backup_seal": None,
            "backup_read_only_paths": [],
            "pre_activation_recovery_error": None,
            "activated": False,
            "activated_payload_seal": seal,
            "activated_payload_identity": None,
        }
        records.append(record)
        _tree.copy_tree_without_security_metadata(staged, activation_temp)
        _tree.verify_tree_seal(
            activation_temp,
            seal=seal,
            label=f"激活临时目录 {name}",
        )
        record["activated_payload_identity"] = _tree.directory_identity(
            activation_temp,
            label=f"激活临时目录 {name}",
        )
        if active_exists:
            try:
                backup_seal, backup_read_only_paths = move_active_to_backup(
                    active,
                    backup_root / name,
                )
                record["backup_seal"] = backup_seal
                record["backup_read_only_paths"] = backup_read_only_paths
                record["backup_moved"] = True
            except RecoveryRequiredError as exc:
                record["pre_activation_recovery_error"] = str(exc)
                raise
        try:
            _tree.verify_tree_seal(
                activation_temp,
                seal=seal,
                label=f"原子换入前临时目录 {name}",
            )
            _base.ensure_no_reparse_ancestors(active_root, label="active root")
            if name in protected_new_names:
                if _base.path_exists_strict(active, label=f"canonical rename successor {name}"):
                    raise InstallError(
                        f"canonical rename successor 已在原子换入前出现：{active}"
                    )
                try:
                    os.rename(activation_temp, active)
                except OSError as rename_error:
                    if _base.path_exists_strict(
                        active, label=f"canonical rename successor {name}"
                    ):
                        raise InstallError(
                            f"canonical rename successor 在原子换入竞争中出现：{active}"
                        ) from rename_error
                    raise
            else:
                os.replace(activation_temp, active)
        except Exception as exc:
            raise InstallError(f"激活 skill 失败：{name}：{exc}") from exc
        record["activated"] = True
        activated_identity = record.get("activated_payload_identity")
        if not isinstance(activated_identity, dict):
            raise InstallError(f"已激活 skill 缺少目录 identity：{name}")
        _tree.verify_directory_identity(
            active,
            expected=activated_identity,
            label=f"已激活 skill {name}",
        )
        _tree.verify_tree_seal(active, seal=seal, label=f"已激活 skill {name}")
    return records


def rollback_directories(records: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    for record in reversed(records):
        active = Path(record["active"])
        backup = Path(record["backup"])
        activation_temp = Path(record["activation_temp"])
        try:
            if _base.path_exists_strict(activation_temp, label="rollback 激活临时目录"):
                _tree.safe_remove(activation_temp)
            seal = record.get("backup_seal")
            if record["backup_moved"]:
                if not isinstance(seal, dict):
                    raise InstallError(f"rollback 缺少 active skill 内容 seal：{record['name']}")
                if not _base.path_exists_strict(backup, label="rollback skill backup"):
                    raise InstallError(f"rollback active skill 事务备份不存在：{record['name']}")
                _tree.verify_tree_seal(
                    backup,
                    seal=seal,
                    label=f"rollback 删除 active 前事务备份 {record['name']}",
                )
            elif record["activated"] and record["had_existing"]:
                raise InstallError(f"rollback 已有 active skill 缺少事务备份：{record['name']}")
            if record["activated"]:
                if not _base.path_exists_strict(active, label="rollback active skill"):
                    raise InstallError(
                        f"rollback 已激活 skill 路径已消失，无法证明事务 payload 已移除：{record['name']}"
                    )
                activated_seal = record.get("activated_payload_seal")
                if not isinstance(activated_seal, dict):
                    raise InstallError(
                        f"rollback 缺少已激活 skill 内容 seal：{record['name']}"
                    )
                activated_identity = record.get("activated_payload_identity")
                if not isinstance(activated_identity, dict):
                    raise InstallError(
                        f"rollback 缺少已激活 skill 目录 identity：{record['name']}"
                    )
                _tree.verify_directory_identity(
                    active,
                    expected=activated_identity,
                    label=f"rollback 删除前事务 payload {record['name']}",
                )
                _tree.verify_tree_seal(
                    active,
                    seal=activated_seal,
                    label=f"rollback 删除前事务 payload {record['name']}",
                )
                _tree.safe_remove(active)
            if record["backup_moved"]:
                if record.get("retired") and _base.path_exists_strict(
                    active, label="rollback retired active skill"
                ):
                    raise InstallError(
                        f"rollback 待恢复旧名路径已被占用：{record['name']}"
                    )
                try:
                    _tree.make_tree_writable(backup)
                    shutil.move(str(backup), str(active))
                    _tree.verify_tree_seal(active, seal=seal, label=f"rollback active skill {record['name']}")
                except Exception:
                    restore_move_union(
                        source=backup,
                        destination=active,
                        seal=seal,
                        label=f"rollback active skill {record['name']}",
                    )
                read_only_paths = record.get("backup_read_only_paths")
                if not isinstance(read_only_paths, list) or any(
                    not isinstance(relative, str) for relative in read_only_paths
                ):
                    raise InstallError(f"rollback 只读属性记录不合法：{record['name']}")
                restore_read_only_paths(active, read_only_paths)
        except Exception as exc:  # pragma: no cover - exercised by injected host failures
            errors.append(f"{record['name']}: {exc}")
        if record.get("pre_activation_recovery_error"):
            errors.append(f"{record['name']}: {record['pre_activation_recovery_error']}")
    return errors


def restore_file(path: Path, backup: Path | None) -> None:
    if backup is None:
        if path.exists():
            _tree.safe_remove(path)
        return
    _base.ensure_dir(path.parent, label="恢复文件目录")
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.restore")
    shutil.copy2(backup, temporary)
    os.replace(temporary, path)


def restore_file_cas(
    path: Path,
    *,
    before: bytes | None,
    before_identity: dict[str, int] | None,
    written: bytes | None,
    written_identity: dict[str, int] | None,
    backup: Path | None,
) -> None:
    if path.exists() and not path.is_file():
        raise InstallError(f"rollback CAS target is not a regular file: {path}")
    current = path.read_bytes() if path.exists() else None
    current_identity = system_path_identity(path) if current is not None else None
    if current == before and current_identity == before_identity:
        return
    if current != written or current_identity != written_identity:
        raise InstallError(f"rollback CAS refused to overwrite concurrent state: {path}")
    restore_file(path, backup)
    restored = path.read_bytes() if path.exists() and path.is_file() else None
    if restored != before:
        raise InstallError(f"rollback CAS could not verify original bytes: {path}")
