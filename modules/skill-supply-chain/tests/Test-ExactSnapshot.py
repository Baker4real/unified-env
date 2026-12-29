"""Behaviour tests for exact_snapshot in throwaway repositories."""

from __future__ import annotations

import contextlib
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
IMPLEMENTATION = PROJECT_ROOT / "modules" / "skill-supply-chain" / "implementation"
TEMP_PARENT = Path(r"D:\Codex\tmp")


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, IMPLEMENTATION / f"{name}.py")
    if spec is None or spec.loader is None:  # pragma: no cover
        raise RuntimeError(f"无法加载 helper：{name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SNAPSHOT = load("exact_snapshot")
COMMIT = load("commit_exact_files")


def _create_template_repo(root: Path) -> tuple[Path, str]:
    repo = root / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for key, value in (
        ("user.name", "Test"),
        ("user.email", "test@example.invalid"),
        ("commit.gpgsign", "false"),
        ("core.autocrlf", "false"),
        ("core.hooksPath", "__HOOKS_PATH__"),
    ):
        subprocess.run(["git", "-C", str(repo), "config", key, value], capture_output=True, check=True)
    (repo / ".gitignore").write_bytes(b"ignored.txt\n")
    (repo / "ignored.txt").write_bytes(b"kept\n")
    (repo / "tool.sh").write_bytes(b"#!/bin/sh\n")
    (repo / "a.txt").write_bytes(b"a1\n")
    (repo / "b.txt").write_bytes(b"b1\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-f", "ignored.txt"], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(repo), "update-index", "--chmod=+x", "tool.sh"], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], capture_output=True, check=True)
    base_head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, check=True
    ).stdout.decode("utf-8").strip()
    return repo, base_head


class ExactSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        shared = os.environ.get("EXACT_SNAPSHOT_TEMPLATE_DIR", "").strip()
        if shared:
            cls._template_dir = None
            root = Path(shared)
            cls._template_repo = root / "repo"
            cls._template_base = (root / "base.txt").read_text(encoding="utf-8").strip()
        else:
            TEMP_PARENT.mkdir(parents=True, exist_ok=True)
            cls._template_dir = tempfile.TemporaryDirectory(prefix="exact-snapshot-tpl-", dir=TEMP_PARENT)
            cls._template_repo, cls._template_base = _create_template_repo(Path(cls._template_dir.name))

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._template_dir is not None:
            cls._template_dir.cleanup()

    def setUp(self) -> None:
        TEMP_PARENT.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(prefix="exact-snapshot-test-", dir=TEMP_PARENT)
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.repo = self.temp / "repo"
        self.dest = self.temp / "snapshot"
        self.hooks = self.temp / "hooks"
        self.hooks.mkdir()
        shutil.copytree(self._template_repo, self.repo)
        cfg = self.repo / ".git" / "config"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace("__HOOKS_PATH__", self.hooks.as_posix()), encoding="utf-8")
        self.base = self._template_base

    def git(self, repo: Path, *args: str) -> str:
        env = {k: v for k, v in os.environ.items() if k not in ("GIT_EDITOR", "GIT_SEQUENCE_EDITOR")}
        result = subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, check=True)
        return result.stdout.decode("utf-8")

    def head(self, repo: Path) -> str:
        return self.git(repo, "rev-parse", "HEAD").strip()

    def commit(self, repo: Path, changes: dict[str, bytes], message: str) -> str:
        for name, data in changes.items():
            (repo / name).write_bytes(data)
        self.git(repo, "add", "-A")
        self.git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message)
        return self.head(repo)

    def run_snapshot(self, *args: str) -> tuple[int, dict | None, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = SNAPSHOT.main(list(args))
        return code, json.loads(stdout.getvalue()) if code == 0 else None, stderr.getvalue()

    def create(self) -> dict:
        code, result, error = self.run_snapshot("create", "--repo", str(self.repo), "--dest", str(self.dest))
        self.assertEqual(code, 0, error)
        return result

    def onto(self) -> tuple[int, dict | None, str]:
        return self.run_snapshot("onto", "--dest", str(self.dest))

    def test_create_checks_out_every_tracked_file_with_the_source_settings(self) -> None:
        result = self.create()
        self.assertEqual((result["base"], result["head"], result["commits"]), (self.base, self.base, []))
        self.assertEqual(Path(result["source"]), self.repo.resolve())
        self.assertEqual((self.dest / "ignored.txt").read_bytes(), b"kept\n")
        self.assertTrue(self.git(self.dest, "ls-files", "-s", "tool.sh").startswith("100755 "))
        self.assertEqual(self.git(self.dest, "status", "--porcelain=v1"), "")
        self.assertEqual(self.git(self.dest, "rev-parse", "--abbrev-ref", "HEAD").strip(), "snapshot")
        settings = {
            key: self.git(self.dest, "config", "--local", "--get", key).strip()
            for key in ("core.autocrlf", "core.hooksPath", "core.longpaths", "user.name")
        }
        self.assertEqual(
            settings,
            {"core.autocrlf": "false", "core.hooksPath": self.hooks.as_posix(), "core.longpaths": "true", "user.name": "Test"},
        )

    def test_create_refuses_a_non_empty_destination(self) -> None:
        self.dest.mkdir()
        (self.dest / "keep.txt").write_bytes(b"x")
        code, _, error = self.run_snapshot("create", "--repo", str(self.repo), "--dest", str(self.dest))
        self.assertEqual(code, 1)
        self.assertIn("不是空目录", error)
        self.assertEqual([path.name for path in self.dest.iterdir()], ["keep.txt"])

    def test_onto_rebases_snapshot_commits_onto_new_source_commits(self) -> None:
        self.create()
        mine = self.commit(self.dest, {"a.txt": b"a-snapshot\n"}, "snapshot change")
        moved = self.commit(self.repo, {"b.txt": b"b2\n"}, "other session")
        code, result, error = self.onto()
        self.assertEqual(code, 0, error)
        self.assertEqual(result["base"], moved)
        self.assertEqual(len(result["commits"]), 1)
        self.assertNotEqual(result["commits"][0], mine)
        self.assertEqual(self.git(self.dest, "rev-parse", f"{result['commits'][0]}^").strip(), moved)
        self.assertEqual(
            ((self.dest / "a.txt").read_bytes(), (self.dest / "b.txt").read_bytes()), (b"a-snapshot\n", b"b2\n")
        )
        code, again, error = self.onto()
        self.assertEqual(code, 0, error)
        self.assertEqual(again, result)

    def test_onto_stops_on_a_conflict_and_resumes_after_continue(self) -> None:
        self.create()
        self.commit(self.dest, {"a.txt": b"a-snapshot\n"}, "snapshot change")
        moved = self.commit(self.repo, {"a.txt": b"a-other\n"}, "other session")
        code, _, error = self.onto()
        self.assertEqual(code, 3)
        self.assertIn("['a.txt']", error)
        self.assertIn("rebase --continue", error)
        code, _, error = self.onto()
        self.assertEqual(code, 1)
        self.assertIn("rebase 还没完成", error)
        (self.dest / "a.txt").write_bytes(b"a-merged\n")
        self.git(self.dest, "add", "a.txt")
        with mock.patch.dict(os.environ, {"GIT_EDITOR": "false", "GIT_SEQUENCE_EDITOR": "false"}):
            self.git(self.dest, "-c", "core.editor=true", "-c", "commit.gpgsign=false", "rebase", "--continue")
        code, result, error = self.onto()
        self.assertEqual(code, 0, error)
        self.assertEqual(result["base"], moved)
        self.assertEqual(len(result["commits"]), 1)
        self.assertEqual(self.git(self.dest, "show", f"{result['head']}:a.txt"), "a-merged\n")

    def test_onto_refuses_rewritten_source_history(self) -> None:
        self.create()
        self.git(self.repo, "-c", "commit.gpgsign=false", "commit", "-q", "--amend", "-m", "base rewritten")
        code, _, error = self.onto()
        self.assertEqual(code, 1)
        self.assertIn(f"快照基底 {self.base} 不是", error)

    def test_snapshot_commits_replay_into_the_moved_source_with_their_trees(self) -> None:
        self.create()
        self.commit(self.dest, {"a.txt": b"a2\n"}, "first")
        self.commit(self.dest, {"c.txt": b"c1\n"}, "second")
        self.commit(self.repo, {"b.txt": b"b2\n"}, "other session")
        code, result, error = self.onto()
        self.assertEqual(code, 0, error)
        for replayed in result["commits"]:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as stderr:
                code = COMMIT.main(
                    ["--repo", str(self.repo), "--expected-head", self.head(self.repo), "--from-commit", str(self.dest), replayed]
                )
            self.assertEqual(code, 0, stderr.getvalue())
            self.assertEqual(
                self.git(self.repo, "rev-parse", "HEAD^{tree}"), self.git(self.dest, "rev-parse", f"{replayed}^{{tree}}")
            )
        self.assertEqual(self.git(self.repo, "log", "--format=%s", "-3").split("\n")[:3], ["second", "first", "other session"])
        self.assertEqual(self.git(self.repo, "status", "--porcelain=v1"), "")


    def test_cli_subprocess_entrypoint_creates_and_refuses_non_empty(self) -> None:
        script = IMPLEMENTATION / "exact_snapshot.py"
        created = subprocess.run(
            [sys.executable, "-B", str(script), "create", "--repo", str(self.repo), "--dest", str(self.dest)],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(created.returncode, 0, created.stderr)
        self.assertEqual(created.stderr, "")
        payload = json.loads(created.stdout)
        self.assertEqual((payload["base"], payload["head"], payload["commits"]), (self.base, self.base, []))

        refused = subprocess.run(
            [sys.executable, "-B", str(script), "create", "--repo", str(self.repo), "--dest", str(self.dest)],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(refused.returncode, 1)
        self.assertIn("不是空目录", refused.stderr)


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
    heavy = (
        "test_snapshot_commits_replay_into_the_moved_source_with_their_trees",
        "test_onto_stops_on_a_conflict_and_resumes_after_continue",
        "test_onto_rebases_snapshot_commits_onto_new_source_commits",
    )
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
    with tempfile.TemporaryDirectory(prefix="exact-snapshot-tpl-", dir=TEMP_PARENT) as tpl_name:
        tpl_root = Path(tpl_name)
        _, base_head = _create_template_repo(tpl_root)
        (tpl_root / "base.txt").write_text(base_head, encoding="utf-8")
        shards = [test_ids[i::workers] for i in range(workers)]
        env = dict(os.environ)
        env["CODEX_TEST_PARALLEL_WORKER"] = "1"
        env["EXACT_SNAPSHOT_TEMPLATE_DIR"] = str(tpl_root)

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
