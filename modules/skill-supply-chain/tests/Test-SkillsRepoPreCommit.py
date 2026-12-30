"""Behaviour tests for the skills repository pre-commit guard, run through real git commits."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


PROJECT_ROOT = Path(__file__).resolve().parents[3]
IMPLEMENTATION_ROOT = PROJECT_ROOT / "modules" / "skill-supply-chain" / "implementation"
TEMP_PARENT = Path(r"D:\Codex\tmp")


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, IMPLEMENTATION_ROOT / f"{name}.py")
    if spec is None or spec.loader is None:  # pragma: no cover
        raise RuntimeError(f"无法加载 {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GUARD = load("skills_repo_pre_commit")
HELPER = load("commit_exact_files")


def canonical(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _create_template_repo(tpl_root: Path) -> tuple[Path, str]:
    gitconfig = tpl_root / "gitconfig"
    gitconfig.write_bytes(b"")
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")}
    env["GIT_CONFIG_GLOBAL"] = str(gitconfig)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    repo = tpl_root / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], env=env, check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", GUARD.AUTHOR_NAME], env=env, capture_output=True, check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", GUARD.AUTHOR_EMAIL], env=env, capture_output=True, check=True)
    (repo / "legacy.txt").write_bytes(b"form\x0cfeed predates the guard\n")
    (repo / GUARD.LEDGER).write_bytes(canonical({"sources": []}))
    subprocess.run(["git", "-C", str(repo), "add", "-A"], env=env, capture_output=True, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], env=env, capture_output=True, check=True)
    base_head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], env=env, capture_output=True, check=True
    ).stdout.decode("utf-8").strip()
    stderr = io.StringIO()
    with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
        code = GUARD.main(["install", "--repo", str(repo)])
    if code != 0:  # pragma: no cover
        raise RuntimeError(f"模板仓库安装 pre-commit guard 失败：{stderr.getvalue()}")
    return repo, base_head


class SkillsRepoPreCommitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        shared = os.environ.get("SKILLS_PRE_COMMIT_TEMPLATE_DIR", "").strip()
        if shared:
            cls._template_dir = None
            root = Path(shared)
            cls._template_repo = root / "repo"
            cls._template_base = (root / "base.txt").read_text(encoding="utf-8").strip()
        else:
            TEMP_PARENT.mkdir(parents=True, exist_ok=True)
            cls._template_dir = tempfile.TemporaryDirectory(prefix="skills-pre-commit-tpl-", dir=TEMP_PARENT)
            cls._template_repo, cls._template_base = _create_template_repo(Path(cls._template_dir.name))

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._template_dir is not None:
            cls._template_dir.cleanup()

    def setUp(self) -> None:
        TEMP_PARENT.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(prefix="skills-pre-commit-test-", dir=TEMP_PARENT)
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        (self.temp / "gitconfig").write_bytes(b"")
        environment = mock.patch.dict(
            os.environ,
            {"GIT_CONFIG_GLOBAL": str(self.temp / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"},
        )
        environment.start()
        self.addCleanup(environment.stop)
        # The commit identity comes from the repository config alone, as in the skills root.
        for key in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
            os.environ.pop(key, None)
        self.repo = self.temp / "repo"
        shutil.copytree(self._template_repo, self.repo)
        self.base = self._template_base

    def git(self, *args: str) -> str:
        result = subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, check=True)
        return result.stdout.decode("utf-8")

    def set_identity(self, name: str, email: str) -> None:
        self.git("config", "user.name", name)
        self.git("config", "user.email", email)

    def head(self) -> str:
        return self.git("rev-parse", "HEAD").strip()

    def write(self, name: str, data: bytes) -> None:
        target = self.repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def commit(self, *names: str) -> subprocess.CompletedProcess[bytes]:
        self.git("add", "--", *names)
        return subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "-m", "change"], capture_output=True)

    def run_guard(self, *args: str) -> tuple[int, str]:
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            code = GUARD.main(list(args))
        return code, stderr.getvalue()

    def test_blocks_staged_text_with_control_character_and_names_its_line(self) -> None:
        self.write("SOURCE.md", b"# Source\nPath: D:\x07gents\n")
        result = self.commit("SOURCE.md")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SOURCE.md:2: 控制字符 0x07", result.stderr.decode("utf-8"))
        self.assertEqual(self.head(), self.base)

    def test_allows_text_binary_and_untouched_legacy_files(self) -> None:
        self.write("notes.md", b"tab\tand CRLF\r\n")
        self.write("image.bin", b"\x89PNG\0\x07\x1b binary")
        result = self.commit("notes.md", "image.bin")
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8"))

    def test_blocks_non_canonical_ledger_and_allows_canonical(self) -> None:
        value = {"sources": [{"id": "例子"}]}
        self.write(GUARD.LEDGER, json.dumps(value, indent=2).encode("utf-8") + b"\n")
        result = self.commit(GUARD.LEDGER)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("规范 JSON", result.stderr.decode("utf-8"))
        self.write(GUARD.LEDGER, canonical(value))
        result = self.commit(GUARD.LEDGER)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8"))

    def test_blocks_commit_by_another_author_and_names_the_fix(self) -> None:
        self.set_identity("Other", "other@example.invalid")
        self.write("notes.md", b"clean\n")
        result = self.commit("notes.md")
        self.assertNotEqual(result.returncode, 0)
        error = result.stderr.decode("utf-8")
        self.assertIn("提交作者是 Other <other@example.invalid>", error)
        self.assertIn(f"git config user.email {GUARD.AUTHOR_EMAIL}", error)
        self.assertEqual(self.head(), self.base)
        self.set_identity(GUARD.AUTHOR_NAME, GUARD.AUTHOR_EMAIL)
        result = self.commit("notes.md")
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8"))

    def test_checks_the_author_given_with_dash_dash_author(self) -> None:
        self.write("notes.md", b"clean\n")
        self.git("add", "notes.md")
        result = subprocess.run(
            ["git", "-C", str(self.repo), "commit", "-q", "-m", "change", "--author", "Other <other@example.invalid>"],
            capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("提交作者是 Other <other@example.invalid>", result.stderr.decode("utf-8"))
        self.assertEqual(self.head(), self.base)

    def test_checks_the_exact_commit_helpers_private_index(self) -> None:
        self.write("other-session.md", b"bell \x07 staged elsewhere\n")
        self.git("add", "other-session.md")
        message = self.temp / "message.txt"
        message.write_bytes(b"exact commit\n")

        def run_helper(*args: str) -> int:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return HELPER.main(
                    ["--repo", str(self.repo), "--expected-head", self.head(), "--message-file", str(message), *args]
                )

        self.write("bad.md", b"bell \x07\n")
        self.assertEqual(run_helper("--file", "bad.md", hashlib.sha256(b"bell \x07\n").hexdigest()), 1)
        self.assertEqual(self.head(), self.base)
        self.write("good.md", b"clean\n")
        self.assertEqual(run_helper("--file", "good.md", hashlib.sha256(b"clean\n").hexdigest()), 0)
        self.assertEqual(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").split(), ["good.md"])

    def test_install_reinstalls_own_shim_and_refuses_foreign_hook(self) -> None:
        code, error = self.run_guard("install", "--repo", str(self.repo))
        self.assertEqual(code, 0, error)
        (self.repo / ".git" / "hooks" / "pre-commit").write_bytes(b"#!/bin/sh\nexit 0\n")
        code, error = self.run_guard("install", "--repo", str(self.repo))
        self.assertEqual(code, 1)
        self.assertIn("别的 pre-commit hook", error)

    def test_install_refuses_when_hooks_path_is_set(self) -> None:
        self.git("config", "core.hooksPath", "elsewhere")
        code, error = self.run_guard("install", "--repo", str(self.repo))
        self.assertEqual(code, 1)
        self.assertIn("core.hooksPath", error)

    def test_blocks_retired_codex_domain_paths_in_active_skill_files(self) -> None:
        self.write("asus-aura-guardian/SKILL.md", b"# Guard\nRun D:\\Codex\\tools\\asus-aura-hid\\.venv\\Scripts\\python.exe\n")
        result = self.commit("asus-aura-guardian/SKILL.md")
        self.assertNotEqual(result.returncode, 0)
        error = result.stderr.decode("utf-8")
        self.assertIn("asus-aura-guardian/SKILL.md:2:", error)
        self.assertIn("D:\\Codex\\tools\\", error)
        self.assertEqual(self.head(), self.base)

        self.write("asus-aura-guardian/references/source-map.md", b"Config: D:/Codex/.config/foo.json\n")
        result = self.commit("asus-aura-guardian/references/source-map.md")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("D:/Codex/.config/", result.stderr.decode("utf-8"))
        self.assertEqual(self.head(), self.base)

        self.write("asus-aura-guardian/SKILL.md", b"# Guard\nRun D:\\SysTools\\asus-aura-hid\\.venv\\Scripts\\python.exe\nHelper: D:\\Codex\\.codex\\scripts\\check.ps1\n")
        self.write("asus-aura-guardian/references/source-map.md", b"Target: D:\\SysTools\\asus-aura-hid\\\n")
        self.write("asus-aura-guardian/SOURCE.md", b"Historical: migrated from D:\\Codex\\tools\\asus-aura-hid\\\n")
        self.write("writing-for-agents/okf/UPSTREAM-PROVENANCE.md", b"Historical: D:/Codex/tools/python315-official/python.exe\n")
        result = self.commit(
            "asus-aura-guardian/SKILL.md",
            "asus-aura-guardian/references/source-map.md",
            "asus-aura-guardian/SOURCE.md",
            "writing-for-agents/okf/UPSTREAM-PROVENANCE.md",
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8"))


def _collect_test_ids(suite: unittest.TestSuite) -> list[str]:
    ids: list[str] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            ids.extend(_collect_test_ids(item))
        else:
            test_id = item.id()
            if test_id.startswith("__main__."):
                test_id = test_id[len("__main__."):]
            ids.append(test_id)
    return ids


def _run_parallel_unittest() -> None:
    import concurrent.futures
    import re
    import time

    test_ids = _collect_test_ids(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]))
    heavy = ("test_checks_the_exact_commit_helpers_private_index",)
    rank = {name: i for i, name in enumerate(heavy)}
    test_ids.sort(key=lambda item: (rank.get(item.rsplit(".", 1)[-1], len(rank)), item))
    requested = os.environ.get("CODEX_UNITTEST_WORKERS", "").strip()
    max_workers = int(requested) if requested.isdigit() and int(requested) > 0 else min(4, os.cpu_count() or 1)
    workers = max(1, min(max_workers, len(test_ids)))
    if workers <= 1 or len(test_ids) <= 1:
        unittest.main()
        return

    started = time.monotonic()
    TEMP_PARENT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="skills-pre-commit-tpl-", dir=TEMP_PARENT) as tpl_name:
        tpl_root = Path(tpl_name)
        _, base_head = _create_template_repo(tpl_root)
        (tpl_root / "base.txt").write_text(base_head, encoding="utf-8")
        shards = [test_ids[i::workers] for i in range(workers)]
        env = dict(os.environ)
        env["CODEX_TEST_PARALLEL_WORKER"] = "1"
        env["SKILLS_PRE_COMMIT_TEMPLATE_DIR"] = str(tpl_root)

        def run_shard(shard: list[str]) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, "-B", str(Path(__file__).resolve()), *shard],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(run_shard, shards))

    ran_total = 0
    failed = False
    for shard, completed in zip(shards, results):
        combined = (completed.stdout or "") + (completed.stderr or "")
        match = re.search(r"^Ran (\d+) tests? in ", combined, re.MULTILINE)
        ran_shard = int(match.group(1)) if match else 0
        ran_total += ran_shard
        if completed.returncode != 0 or ran_shard != len(shard):
            failed = True
            sys.stderr.write(f"--- worker failed (exit={completed.returncode}, ran={ran_shard}/{len(shard)}) ---\n")
            sys.stderr.write(combined)
            if not combined.endswith("\n"):
                sys.stderr.write("\n")

    elapsed = time.monotonic() - started
    if failed or ran_total != len(test_ids):
        sys.stderr.write(f"FAILED (ran {ran_total}/{len(test_ids)} tests in {elapsed:.3f}s)\n")
        raise SystemExit(1)
    sys.stderr.write("." * ran_total + "\n")
    sys.stderr.write("-" * 70 + "\n")
    sys.stderr.write(f"Ran {ran_total} tests in {elapsed:.3f}s\n\nOK\n")


if __name__ == "__main__":
    if len(sys.argv) == 1 and os.environ.get("CODEX_TEST_PARALLEL_WORKER") != "1":
        _run_parallel_unittest()
    else:
        unittest.main()
