"""Behaviour tests for commit_exact_files in throwaway repositories."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock


PROJECT_ROOT = Path(__file__).resolve().parents[3]
IMPLEMENTATION_ROOT = PROJECT_ROOT / "modules" / "skill-supply-chain" / "implementation"
HELPER_PATH = IMPLEMENTATION_ROOT / "commit_exact_files.py"
SPEC = importlib.util.spec_from_file_location("commit_exact_files", HELPER_PATH)
if SPEC is None or SPEC.loader is None:  # pragma: no cover
    raise RuntimeError(f"无法加载 helper：{HELPER_PATH}")
HELPER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELPER)
if str(IMPLEMENTATION_ROOT) not in sys.path:
    sys.path.insert(0, str(IMPLEMENTATION_ROOT))
from install_skill_guarded_tree import tree_content_seal  # noqa: E402  (the wrapper's own seal)
TEMP_PARENT = Path(r"D:\Codex\tmp")
LEDGER = ".downloaded-skills-source-state.json"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ledger_bytes(data: dict) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _default_committed_ledger(group_skills: tuple[str, ...] = ("skill-x", "skill-y")) -> dict:
    return {
        "updated_at": "2026-11-05",
        "notes": [],
        "sources": [
            {
                "id": "group-a",
                "status": "tracked",
                "skills": list(group_skills),
                "local_changes": [{"skill": "skill-x", "date": "2026-11-01", "summary": "first"}],
                "last_guarded_install": "2026-11-01T00:00:00Z",
            },
            {"id": "group-b", "skills": ["skill-z"], "local_changes": [], "last_guarded_install": "2026-11-01T00:00:00Z"},
        ],
        "unresolved": [],
        "deleted": [],
    }


def _create_template_repos(root: Path) -> tuple[Path, str, Path, str]:
    base_repo = root / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(base_repo)], check=True)
    for key, value in (
        ("user.name", "Test"),
        ("user.email", "test@example.invalid"),
        ("commit.gpgsign", "false"),
        ("core.autocrlf", "false"),
        ("core.hooksPath", "__HOOKS_PATH__"),
    ):
        subprocess.run(["git", "-C", str(base_repo), "config", key, value], capture_output=True, check=True)
    for name in ("a.txt", "b.txt", "c.txt"):
        (base_repo / name).write_bytes(f"{name[0]}1\n".encode())
    subprocess.run(["git", "-C", str(base_repo), "add", "-A"], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(base_repo), "commit", "-q", "-m", "base"], capture_output=True, check=True)
    base_head = subprocess.run(
        ["git", "-C", str(base_repo), "rev-parse", "HEAD"], capture_output=True, check=True
    ).stdout.decode("utf-8").strip()

    skill_repo = root / "skill-repo"
    shutil.copytree(base_repo, skill_repo)
    skill = skill_repo / "skill-x"
    skill.mkdir()
    (skill / "SKILL.md").write_bytes(b"---\nname: skill-x\n---\nv1\n")
    (skill / "SOURCE.md").write_bytes(b"# Source\n")
    (skill_repo / LEDGER).write_bytes(ledger_bytes(_default_committed_ledger()))
    subprocess.run(["git", "-C", str(skill_repo), "add", "-A"], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(skill_repo), "commit", "-q", "-m", "base skill-x"], capture_output=True, check=True)
    skill_head = subprocess.run(
        ["git", "-C", str(skill_repo), "rev-parse", "HEAD"], capture_output=True, check=True
    ).stdout.decode("utf-8").strip()
    return base_repo, base_head, skill_repo, skill_head


class CommitExactFilesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        shared = os.environ.get("COMMIT_EXACT_FILES_TEMPLATE_DIR", "").strip()
        if shared:
            cls._template_dir = None
            root = Path(shared)
            meta = json.loads((root / "meta.json").read_text(encoding="utf-8"))
            cls._template_repo = root / "repo"
            cls._template_base = meta["base_head"]
            cls._template_skill_repo = root / "skill-repo"
            cls._template_skill_base = meta["skill_head"]
        else:
            TEMP_PARENT.mkdir(parents=True, exist_ok=True)
            cls._template_dir = tempfile.TemporaryDirectory(prefix="commit-exact-files-tpl-", dir=TEMP_PARENT)
            (
                cls._template_repo,
                cls._template_base,
                cls._template_skill_repo,
                cls._template_skill_base,
            ) = _create_template_repos(Path(cls._template_dir.name))

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._template_dir is not None:
            cls._template_dir.cleanup()

    def _clone_template(self, template: Path, head: str, *, name: str = "repo") -> None:
        self.repo = self.temp / name
        shutil.copytree(template, self.repo)
        cfg = self.repo / ".git" / "config"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace("__HOOKS_PATH__", self.hooks.as_posix()), encoding="utf-8")
        self.base = head

    def setUp(self) -> None:
        TEMP_PARENT.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(prefix="commit-exact-files-test-", dir=TEMP_PARENT)
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.repo = self.temp / "repo"
        self.hooks = self.temp / "hooks"
        self.hooks.mkdir()
        self._clone_template(self._template_repo, self._template_base)
        self.message = self.temp / "message.txt"
        self.message.write_bytes(b"exact commit\n")

    def git(self, *args: str) -> str:
        result = subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, check=True)
        return result.stdout.decode("utf-8")

    def head(self) -> str:
        return self.git("rev-parse", "HEAD").strip()

    def show(self, spec: str) -> bytes:
        return subprocess.run(["git", "-C", str(self.repo), "show", spec], capture_output=True, check=True).stdout

    def status(self) -> list[str]:
        return sorted(line for line in self.git("status", "--porcelain=v1").split("\n") if line)

    def write(self, name: str, data: bytes) -> None:
        (self.repo / name).write_bytes(data)

    def run_helper(self, *args: str, message: bool = True) -> tuple[int, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = HELPER.main(
                [
                    "--repo",
                    str(self.repo),
                    "--expected-head",
                    self.base,
                    *(["--message-file", str(self.message)] if message else []),
                    *args,
                ]
            )
        self.stdout = stdout.getvalue()
        return code, stderr.getvalue()

    def test_commits_only_named_path_and_keeps_other_sessions_work(self) -> None:
        self.write("a.txt", b"a2\n")
        self.write("b.txt", b"b2\n")
        self.write("c.txt", b"c2\n")
        self.git("add", "c.txt")
        code, error = self.run_helper("--file", "a.txt", sha256(b"a2\n"))
        self.assertEqual(code, 0, error)
        self.assertEqual(self.git("rev-parse", "HEAD^").strip(), self.base)
        self.assertEqual(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").split(), ["a.txt"])
        self.assertEqual(self.show("HEAD:a.txt"), b"a2\n")
        self.assertEqual(self.status(), [" M b.txt", "M  c.txt"])

    def test_commits_more_paths_than_one_windows_command_line_holds(self) -> None:
        # Windows caps a whole command line at 32,767 characters, and one skill update can name thousands of paths
        # (design-taste-frontend v2.5.1 named 1,633, about 91K characters). 220 paths of 180 characters overrun a
        # single command line by a fifth, so this commit only goes through when git gets its path lists in batches.
        folder = "d" * 50
        (self.repo / folder).mkdir()
        args: list[str] = []
        for index in range(220):
            name = f"{folder}/{index:04d}-{'f' * 120}.txt"
            data = f"{index}\n".encode()
            self.write(name, data)
            args += ["--file", name, sha256(data)]
        code, error = self.run_helper(*args)
        self.assertEqual(code, 0, error)
        self.assertEqual(len(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").split()), 220)
        self.assertEqual(self.status(), [])
        self.assertIn("committed paths status: clean", self.stdout)

    def test_rejects_bytes_that_differ_from_review(self) -> None:
        self.write("a.txt", b"a2\n")
        code, error = self.run_helper("--file", "a.txt", sha256(b"reviewed\n"))
        self.assertEqual(code, 1)
        self.assertIn("不是评审过的", error)
        self.assertEqual(self.head(), self.base)
        self.assertEqual(self.status(), [" M a.txt"])

    def test_private_tree_diff_check_catches_new_file_eof_blank_line_before_commit(self) -> None:
        self.write("new-recipe.md", b"body\n\n")
        code, error = self.run_helper("--file", "new-recipe.md", sha256(b"body\n\n"))
        self.assertEqual(code, 1)
        self.assertIn("git diff --check", error)
        self.assertIn("new blank line at EOF", error)
        self.assertEqual(self.head(), self.base)
        self.assertEqual(self.status(), ["?? new-recipe.md"])

        self.write("new-recipe.md", b"body\n")
        code, error = self.run_helper("--file", "new-recipe.md", sha256(b"body\n"))
        self.assertEqual(code, 0, error)
        self.assertEqual(self.show("HEAD:new-recipe.md"), b"body\n")
        self.assertEqual(self.status(), [])

    def test_rejects_when_head_moved(self) -> None:
        self.write("b.txt", b"b2\n")
        self.git("commit", "-q", "-am", "other session")
        moved = self.head()
        self.write("a.txt", b"a2\n")
        code, error = self.run_helper("--file", "a.txt", sha256(b"a2\n"))
        self.assertEqual(code, 1)
        self.assertIn("HEAD 已不是", error)
        self.assertEqual(self.head(), moved)

    def test_refuses_path_staged_by_another_session(self) -> None:
        self.write("a.txt", b"a2\n")
        self.git("add", "a.txt")
        self.write("a.txt", b"a3\n")
        code, error = self.run_helper("--file", "a.txt", sha256(b"a3\n"))
        self.assertEqual(code, 1)
        self.assertIn("已有暂存改动：a.txt（暂存版本写于 ", error)
        self.assertIn("--from-index PATH BLOB", error)
        self.assertEqual(self.head(), self.base)
        self.assertEqual(self.status(), ["MM a.txt"])

    def test_from_index_commits_the_reviewed_staged_entry_only(self) -> None:
        self.write("a.txt", b"a2\n")
        self.write("b.txt", b"b2\n")
        self.git("add", "a.txt", "b.txt")
        self.write("a.txt", b"a3\n")
        staged = self.git("rev-parse", ":a.txt").strip()
        code, error = self.run_helper("--from-index", "a.txt", "0" * 40)
        self.assertEqual(code, 1)
        self.assertIn(f"暂存的 blob 是 {staged}，不是评审过的", error)
        code, error = self.run_helper("--from-index", "a.txt", staged)
        self.assertEqual(code, 0, error)
        self.assertEqual(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").split(), ["a.txt"])
        self.assertEqual(self.show("HEAD:a.txt"), b"a2\n")
        self.assertEqual(self.status(), [" M a.txt", "M  b.txt"])

    def test_refuses_path_without_changes(self) -> None:
        code, error = self.run_helper("--file", "a.txt", sha256(b"a1\n"))
        self.assertEqual(code, 1)
        self.assertIn("内容与 HEAD 相同", error)
        self.assertEqual(self.head(), self.base)

    def test_file_from_commits_snapshot_while_live_file_keeps_later_edit(self) -> None:
        snapshot = self.temp / "source-state-after.json"
        snapshot.write_bytes(b"a-transaction\n")
        self.write("a.txt", b"a-transaction\nlater edit\n")
        code, error = self.run_helper("--file-from", "a.txt", str(snapshot), sha256(b"a-transaction\n"))
        self.assertEqual(code, 0, error)
        self.assertEqual(self.show("HEAD:a.txt"), b"a-transaction\n")
        self.assertEqual(self.status(), [" M a.txt"])
        self.assertIn("工作树里的 a.txt 已含本次提交的改动", self.stdout)

    def test_file_from_brings_untouched_work_tree_copies_to_the_commit(self) -> None:
        prepared = self.temp / "prepared"
        prepared.mkdir()
        (prepared / "a.txt").write_bytes(b"a2\n")
        (prepared / "new.txt").write_bytes(b"n1\n")
        code, error = self.run_helper(
            "--file-from", "a.txt", str(prepared / "a.txt"), sha256(b"a2\n"),
            "--file-from", "new.txt", str(prepared / "new.txt"), sha256(b"n1\n"),
        )
        self.assertEqual(code, 0, error)
        self.assertEqual((self.repo / "a.txt").read_bytes(), b"a2\n")
        self.assertEqual((self.repo / "new.txt").read_bytes(), b"n1\n")
        self.assertEqual(self.status(), [])
        self.assertIn("工作树已换成新提交的版本：a.txt", self.stdout)

    def clone_snapshot(self) -> Path:
        self.snapshot = self.temp / "snapshot"
        config = {
            "core.autocrlf": "false",
            "core.hooksPath": self.hooks.as_posix(),
            "user.name": "Test",
            "user.email": "test@example.invalid",
            "commit.gpgsign": "false",
        }
        options = [arg for key, value in config.items() for arg in ("-c", f"{key}={value}")]
        subprocess.run(["git", "clone", "-q", "--shared", *options, str(self.repo), str(self.snapshot)], check=True)
        return self.snapshot

    def snapshot_git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.snapshot), *args], capture_output=True, check=True).stdout.decode("utf-8")

    def snapshot_commit(
        self,
        changes: dict[str, bytes | None],
        *,
        message: tuple[str, ...] = ("snapshot change",),
        executable: tuple[str, ...] = (),
    ) -> str:
        for name, data in changes.items():
            target = self.snapshot / name
            if data is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        self.snapshot_git("add", "-A")
        for name in executable:
            self.snapshot_git("update-index", "--chmod=+x", "--", name)
        self.snapshot_git("commit", "-q", *[arg for paragraph in message for arg in ("-m", paragraph)])
        return self.snapshot_git("rev-parse", "HEAD").strip()

    def test_from_commit_replays_snapshot_commit_and_its_message(self) -> None:
        snapshot = self.clone_snapshot()
        replayed = self.snapshot_commit(
            {"a.txt": b"a2\n", "b.txt": None, "dir/new.txt": b"n1\n", "tool.sh": b"#!/bin/sh\n"},
            message=("snapshot change", "body line"),
            executable=("tool.sh",),
        )
        self.write("a.txt", b"a1\nother session\n")
        self.write("c.txt", b"c2\n")
        code, error = self.run_helper("--from-commit", str(snapshot), replayed, message=False)
        self.assertEqual(code, 0, error)
        self.assertEqual(self.git("rev-parse", "HEAD^").strip(), self.base)
        self.assertEqual(self.git("rev-parse", "HEAD^{tree}"), self.snapshot_git("rev-parse", f"{replayed}^{{tree}}"))
        self.assertEqual(self.git("log", "-1", "--format=%B").strip(), "snapshot change\n\nbody line")
        self.assertEqual(self.git("ls-tree", "HEAD", "tool.sh").split()[0], "100755")
        self.assertFalse((self.repo / "b.txt").exists())
        self.assertEqual((self.repo / "dir" / "new.txt").read_bytes(), b"n1\n")
        self.assertEqual(self.status(), [" M a.txt", " M c.txt"])
        self.assertIn("工作树里的 a.txt 带着别的改动", self.stdout)

    def test_from_commit_tells_copies_holding_the_change_from_copies_lacking_it(self) -> None:
        self.commit_base("a.txt", b"x\ny\nz\n")
        snapshot = self.clone_snapshot()
        replayed = self.snapshot_commit({"a.txt": b"x\nz\n", "b.txt": b"b2\n", "new.txt": b"n1\n"})
        self.write("a.txt", b"x\ny\nz\nmore\n")
        self.write("b.txt", b"b2\nmore\n")
        self.write("new.txt", b"n1\nn2\n")
        code, error = self.run_helper("--from-commit", str(snapshot), replayed)
        self.assertEqual(code, 0, error)
        self.assertIn("工作树里的 b.txt 已含本次提交的改动", self.stdout)
        self.assertIn("工作树里的 new.txt 已含本次提交的改动", self.stdout)
        self.assertIn("工作树里的 a.txt 带着别的改动，没有动它，也可能缺本次提交的改动", self.stdout)
        self.assertEqual((self.repo / "a.txt").read_bytes(), b"x\ny\nz\nmore\n")
        self.assertEqual(self.status(), [" M a.txt", " M b.txt", " M new.txt"])

    def test_from_commit_refuses_a_path_committed_since_the_snapshot(self) -> None:
        snapshot = self.clone_snapshot()
        replayed = self.snapshot_commit({"a.txt": b"a-snapshot\n", "b.txt": b"b-snapshot\n"})
        self.commit_base("a.txt", b"a-other\n")
        code, error = self.run_helper("--from-commit", str(snapshot), replayed)
        self.assertEqual(code, 1)
        self.assertIn("重放会覆盖之后的提交：['a.txt']", error)
        self.assertEqual(self.head(), self.base)
        self.assertEqual(self.status(), [])

    def test_from_commit_replays_disjoint_paths_onto_a_moved_head(self) -> None:
        snapshot = self.clone_snapshot()
        replayed = self.snapshot_commit({"a.txt": b"a2\n"})
        self.commit_base("b.txt", b"b2\n")
        code, error = self.run_helper("--from-commit", str(snapshot), replayed)
        self.assertEqual(code, 0, error)
        self.assertEqual(self.git("rev-parse", "HEAD^").strip(), self.base)
        self.assertEqual((self.show("HEAD:a.txt"), self.show("HEAD:b.txt")), (b"a2\n", b"b2\n"))
        self.assertEqual(self.git("log", "-1", "--format=%B").strip(), "exact commit")
        self.assertEqual(self.status(), [])

    # A path turning from file to directory or back is refused.  update-index --index-info (it implies --replace)
    # would commit the swap quietly, and checkout-index would then wipe a work-tree file standing in its way.

    def test_file_refuses_a_path_head_holds_as_a_directory(self) -> None:
        self.commit_new("d/inner.txt", b"inner\n")
        (self.repo / "d" / "inner.txt").unlink()
        (self.repo / "d").rmdir()
        self.write("d", b"now a file\n")
        code, error = self.run_helper("--file", "d", sha256(b"now a file\n"), "--delete", "d/inner.txt")
        self.assertEqual(code, 1)
        self.assertIn("是 tree，不是文件", error)
        self.assertEqual(self.head(), self.base)

    def test_file_from_refuses_a_path_inside_a_file_head_holds(self) -> None:
        self.commit_new("x", b"was a file\n")
        (self.repo / "x").unlink()
        source = self.temp / "inner.txt"
        source.write_bytes(b"inner\n")
        code, error = self.run_helper("--file-from", "x/inner.txt", str(source), sha256(b"inner\n"), "--delete", "x")
        self.assertEqual(code, 1)
        self.assertIn("update-index", error)
        self.assertEqual(self.head(), self.base)

    def test_from_commit_refuses_a_file_turned_directory_and_keeps_the_edited_copy(self) -> None:
        self.commit_new("x", b"was a file\n")
        snapshot = self.clone_snapshot()
        replayed = self.snapshot_commit({"x": None, "x/inner.txt": b"inner\n"})
        edited = b"was a file\nanother session's edit\n"
        self.write("x", edited)
        code, error = self.run_helper("--from-commit", str(snapshot), replayed)
        self.assertEqual(code, 1)
        self.assertIn("update-index", error)
        self.assertEqual(self.head(), self.base)
        self.assertEqual((self.repo / "x").read_bytes(), edited)

    def test_from_commit_leaves_a_copy_edited_after_the_batched_hash(self) -> None:
        # The work-tree copies are hashed in one batch, then handled in path order.  c.txt still matched HEAD's
        # parent at that hash; an edit another session makes to it while a.txt is examined must survive.
        snapshot = self.clone_snapshot()
        replayed = self.snapshot_commit({"a.txt": b"a2\n", "c.txt": b"c2\n"})
        self.write("a.txt", b"a1\nother session\n")
        late = b"c1\nlate edit by another session\n"
        examine = HELPER.holds_change

        def edit_c_while_examining(*args: object) -> bool:
            self.write("c.txt", late)
            return examine(*args)

        with mock.patch.object(HELPER, "holds_change", edit_c_while_examining):
            code, error = self.run_helper("--from-commit", str(snapshot), replayed)
        self.assertEqual(code, 0, error)
        self.assertEqual(self.show("HEAD:c.txt"), b"c2\n")
        self.assertEqual((self.repo / "c.txt").read_bytes(), late)
        self.assertIn("工作树里的 c.txt 带着别的改动", self.stdout)

    def test_commits_a_path_past_max_path_without_core_longpaths(self) -> None:
        # hash-object --stdin-paths has git open the file itself, which past 260 characters takes core.longpaths.
        self.git("config", "core.longpaths", "false")
        name = "/".join(["segment-" + "s" * 52] * 4) + "/long-file.txt"
        self.assertGreater(len(str(self.repo / name)), 260)
        try:
            (self.repo / name).parent.mkdir(parents=True)
            self.write(name, b"deep\n")
        except OSError as exc:
            self.skipTest(f"本机建不了超过 260 字符的路径：{exc}")
        code, error = self.run_helper("--file", name, sha256(b"deep\n"))
        self.assertEqual(code, 0, error)
        # cat-file, not show: show stats its argument as a file name first, which fails past 260 characters.
        self.assertEqual(self.git("cat-file", "blob", f"HEAD:{name}"), "deep\n")

    def test_executable_commits_only_named_new_file_as_100755(self) -> None:
        self.write("hook", b"#!/bin/sh\n")
        self.write("notes.txt", b"n1\n")
        self.write("a.txt", b"a2\n")
        code, error = self.run_helper(
            "--file", "hook", sha256(b"#!/bin/sh\n"),
            "--file", "notes.txt", sha256(b"n1\n"),
            "--file", "a.txt", sha256(b"a2\n"),
            "--executable", "hook",
        )
        self.assertEqual(code, 0, error)
        modes = {line.split()[3]: line.split()[0] for line in self.git("ls-tree", "HEAD").splitlines()}
        self.assertEqual((modes["hook"], modes["notes.txt"], modes["a.txt"]), ("100755", "100644", "100644"))

    def test_executable_must_name_a_committed_file(self) -> None:
        self.write("a.txt", b"a2\n")
        code, error = self.run_helper("--file", "a.txt", sha256(b"a2\n"), "--executable", "b.txt")
        self.assertEqual(code, 1)
        self.assertIn("--executable 只能指", error)
        self.assertEqual(self.head(), self.base)

    def test_delete_commits_only_removal_of_absent_file(self) -> None:
        code, error = self.run_helper("--delete", "b.txt")
        self.assertEqual(code, 1)
        self.assertIn("仍在工作树里", error)
        (self.repo / "b.txt").unlink()
        code, error = self.run_helper("--delete", "b.txt")
        self.assertEqual(code, 0, error)
        self.assertEqual(self.git("ls-tree", "--name-only", "HEAD").split(), ["a.txt", "c.txt"])
        self.assertEqual(self.status(), [])

    def test_failing_pre_commit_hook_blocks_and_leaves_shared_index(self) -> None:
        hook = self.hooks / "pre-commit"
        hook.write_bytes(b"#!/bin/sh\necho blocked-by-hook >&2\nexit 1\n")
        os.chmod(hook, 0o755)
        self.write("a.txt", b"a2\n")
        code, error = self.run_helper("--file", "a.txt", sha256(b"a2\n"))
        self.assertEqual(code, 1)
        self.assertIn("blocked-by-hook", error)
        self.assertEqual(self.head(), self.base)
        self.assertEqual(self.status(), [" M a.txt"])
        self.assertEqual(list((self.repo / ".git").glob("index.commit-exact-files.*")), [])

    def test_held_index_lock_reports_the_created_commit_and_how_to_refresh(self) -> None:
        self.write("a.txt", b"a2\n")
        lock = self.repo / ".git" / "index.lock"
        lock.write_bytes(b"")
        with mock.patch.object(HELPER, "INDEX_LOCK_WAIT_SECONDS", 0.15), mock.patch.object(HELPER, "INDEX_LOCK_POLL_SECONDS", 0.05):
            code, error = self.run_helper("--file", "a.txt", sha256(b"a2\n"))
        created = self.head()
        self.assertEqual(code, 3, error)
        self.assertEqual(self.git("rev-parse", "HEAD^").strip(), self.base)
        self.assertEqual(self.show("HEAD:a.txt"), b"a2\n")
        self.assertIn(created, error)
        self.assertIn("reset -q -- a.txt", error)
        lock.unlink()
        self.assertEqual(self.status(), ["MM a.txt"])
        self.git("reset", "-q", "--", "a.txt")
        self.assertEqual(self.status(), [])

    def test_waits_out_an_index_lock_taken_right_after_the_commit(self) -> None:
        hook = self.hooks / "post-commit"
        hook.write_bytes(b"#!/bin/sh\n: > .git/index.lock\n")
        os.chmod(hook, 0o755)
        lock = self.repo / ".git" / "index.lock"
        released = threading.Event()

        def release_once_taken() -> None:
            deadline = time.monotonic() + 30
            while not lock.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.15)
            lock.unlink(missing_ok=True)
            released.set()

        threading.Thread(target=release_once_taken, daemon=True).start()
        self.write("a.txt", b"a2\n")
        with mock.patch.object(HELPER, "INDEX_LOCK_POLL_SECONDS", 0.05):
            code, error = self.run_helper("--file", "a.txt", sha256(b"a2\n"))
        self.assertTrue(released.wait(5), "post-commit hook never took the index lock")
        self.assertEqual(code, 0, error)
        self.assertEqual(self.show("HEAD:a.txt"), b"a2\n")
        self.assertEqual(self.status(), [])

    def test_applies_clean_filters_like_git_add(self) -> None:
        self.git("config", "core.autocrlf", "true")
        self.write("a.txt", b"a2\r\n")
        code, error = self.run_helper("--file", "a.txt", sha256(b"a2\r\n"))
        self.assertEqual(code, 0, error)
        self.assertEqual(self.show("HEAD:a.txt"), b"a2\n")
        self.assertEqual(self.status(), [])

    def list_hunks(self, path: str) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = HELPER.main(["--repo", str(self.repo), "--list-hunks", path])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_repo_defaults_to_the_work_tree_holding_the_current_directory(self) -> None:
        edited = b"a2\n"
        self.write("a.txt", edited)
        (self.repo / "sub").mkdir()
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.chdir(self.repo / "sub"), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = HELPER.main(["--list-hunks", "a.txt"])
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertIn(f"a.txt sha256={sha256(edited)} hunks=1", stdout.getvalue())

    def test_without_repo_outside_a_work_tree_reports_the_git_error(self) -> None:
        stderr = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(TEMP_PARENT)}),
            contextlib.chdir(self.temp),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(stderr),
        ):
            code = HELPER.main(["--list-hunks", "a.txt"])
        self.assertEqual(code, 1)
        self.assertIn("rev-parse --show-toplevel", stderr.getvalue())

    def commit_base(self, name: str, data: bytes) -> None:
        self.write(name, data)
        self.git("commit", "-q", "-am", f"base {name}")
        self.base = self.head()

    def commit_new(self, name: str, data: bytes) -> None:
        (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
        self.write(name, data)
        self.git("add", "--", name)
        self.git("commit", "-q", "-m", f"base {name}")
        self.base = self.head()

    def test_hunks_commit_selected_hunks_at_their_head_lines(self) -> None:
        lines = [f"line{number}\n".encode() for number in range(1, 21)]
        self.commit_base("a.txt", b"".join(lines))
        mine = lines[:10] + [b"mine after line10\n"] + lines[10:14] + [b"line15 mine\n"] + lines[15:]
        edited = b"".join(mine[:2] + [b"other session\n"] * 5 + mine[2:])
        self.write("a.txt", edited)
        code, listing, error = self.list_hunks("a.txt")
        self.assertEqual(code, 0, error)
        self.assertIn(f"sha256={sha256(edited)} hunks=3", listing)
        code, error = self.run_helper("--hunks", "a.txt", sha256(edited), "1", "2")
        self.assertEqual(code, 0, error)
        self.assertEqual(self.show("HEAD:a.txt"), b"".join(mine))
        self.assertEqual(self.status(), [" M a.txt"])
        left = [
            line
            for line in self.git("diff", "-U0", "HEAD", "--", "a.txt").split("\n")
            if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
        ]
        self.assertEqual(left, ["+other session"] * 5)

    def test_list_hunks_warns_when_the_shared_index_stages_the_path(self) -> None:
        self.write("a.txt", b"a1\nmine\n")
        code, listing, error = self.list_hunks("a.txt")
        self.assertEqual(code, 0, error)
        self.assertNotIn("已有暂存改动", listing)
        self.git("add", "a.txt")
        self.write("a.txt", b"a1\nmine\nmore\n")
        code, listing, error = self.list_hunks("a.txt")
        self.assertEqual(code, 0, error)
        self.assertIn("hunks=1", listing)
        self.assertIn("现在提交这个路径会被拒绝。共享 index 里这些路径已有暂存改动：a.txt（暂存版本写于 ", listing)
        code, error = self.run_helper("--hunks", "a.txt", sha256(b"a1\nmine\nmore\n"), "0")
        self.assertEqual(code, 1)
        self.assertIn("已有暂存改动", error)
        self.assertEqual(self.head(), self.base)

    def test_hunks_refuse_changed_work_tree_and_unknown_hunk(self) -> None:
        self.write("a.txt", b"a1\nmine\n")
        code, error = self.run_helper("--hunks", "a.txt", sha256(b"a1\nreviewed\n"), "0")
        self.assertEqual(code, 1)
        self.assertIn("重新 --list-hunks", error)
        code, error = self.run_helper("--hunks", "a.txt", sha256(b"a1\nmine\n"), "1")
        self.assertEqual(code, 1)
        self.assertIn("没有第 1 个改动块", error)
        self.assertEqual(self.head(), self.base)
        self.assertEqual(self.status(), [" M a.txt"])

    def test_hunks_keep_a_missing_final_newline(self) -> None:
        self.commit_base("b.txt", b"x\ny")
        edited = b"w\nx\ny\nz"
        self.write("b.txt", edited)
        code, error = self.run_helper("--hunks", "b.txt", sha256(edited), "1")
        self.assertEqual(code, 0, error)
        self.assertEqual(self.show("HEAD:b.txt"), b"x\ny\nz")
        self.assertEqual(self.status(), [" M b.txt"])

    def guarded_transaction(
        self,
        *,
        other_status: str | None = None,
        our_status: str | None = None,
        group_skills: tuple[str, ...] = ("skill-x", "skill-y"),
        other_moved: str | None = None,
        our_skills: list[str] | None = None,
        resource_paths: tuple[list[str], list[str], list[str]] | None = None,
    ) -> Path:
        """A succeeded guarded update of skill-x, run after another session's still uncommitted transaction.

        The wrapper moves an updated skill to the end of its group; ``other_moved`` names the skill the other
        session's transaction moved there, and ``our_skills`` replaces what this transaction leaves in the
        group.  ``resource_paths`` gives group-a that list as committed, before and after this transaction.
        """
        committed = _default_committed_ledger(group_skills)
        if resource_paths:
            committed["sources"][0]["resource_paths"] = resource_paths[0]
        if group_skills == ("skill-x", "skill-y") and resource_paths is None:
            self._clone_template(self._template_skill_repo, self._template_skill_base, name="repo-skill")
            skill = self.repo / "skill-x"
        else:
            skill = self.repo / "skill-x"
            skill.mkdir()
            (skill / "SKILL.md").write_bytes(b"---\nname: skill-x\n---\nv1\n")
            (skill / "SOURCE.md").write_bytes(b"# Source\n")
            self.write(LEDGER, ledger_bytes(committed))
            self.git("add", "-A")
            self.git("commit", "-q", "-m", "base skill-x")
            self.base = self.head()

        before = copy.deepcopy(committed)
        group_a, group_b = before["sources"]
        group_a["local_changes"].append({"skill": "skill-y", "date": "2026-11-06", "summary": "other session"})
        group_a["last_guarded_install"] = "2026-11-06T00:00:00Z"
        group_b["last_guarded_install"] = "2026-11-06T00:00:00Z"
        before["updated_at"] = "2026-11-06"
        if other_status:
            group_a["status"] = other_status
        if other_moved:
            group_a["skills"] = [name for name in group_a["skills"] if name != other_moved] + [other_moved]
        if resource_paths:
            group_a["resource_paths"] = resource_paths[1]
        after = copy.deepcopy(before)
        group_a = after["sources"][0]
        group_a["local_changes"].append({"skill": "skill-x", "date": "2026-11-07", "summary": "this transaction"})
        group_a["last_guarded_install"] = "2026-11-07T00:00:00Z"
        group_a["skills"] = our_skills or [name for name in group_a["skills"] if name != "skill-x"] + ["skill-x"]
        if resource_paths:
            group_a["resource_paths"] = resource_paths[2]
        after["updated_at"] = "2026-11-07"
        if our_status:
            group_a["status"] = our_status

        evidence = self.temp / "install-20261107T000000-tx"
        backups = evidence / "backups"
        backup = backups / "active-skills" / "skill-x"
        shutil.copytree(skill, backup)
        (skill / "SKILL.md").write_bytes(b"---\nname: skill-x\n---\nv2\n")
        (skill / "SOURCE.md").write_bytes(b"# Source\n\n---\n\n# Source Provenance\n\nSkill: `skill-x`\n")
        (backups / "source-state-before.json").write_bytes(ledger_bytes(before))
        (backups / "source-state-after.json").write_bytes(ledger_bytes(after))
        self.write(LEDGER, ledger_bytes(after))
        manifest = {
            "status": "succeeded",
            "target_scope": "active",
            "active_root": str(self.repo),
            "ledger": str(self.repo / LEDGER),
            "merge_retirement": None,
            "directory_records": [
                {
                    "name": "skill-x",
                    "active": str(skill),
                    "backup": str(backup),
                    "had_existing": True,
                    "activated": True,
                    "backup_seal": tree_content_seal(backup),
                    "activated_payload_seal": tree_content_seal(skill),
                }
            ],
            "source_state_after": {
                "path": str(backups / "source-state-after.json"),
                "sha256": sha256(ledger_bytes(after)),
            },
        }
        (evidence / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        return evidence

    def test_transaction_commits_its_own_ledger_delta_beside_another_sessions_uncommitted_one(self) -> None:
        evidence = self.guarded_transaction()

        code, error = self.run_helper("--transaction", str(evidence))

        self.assertEqual(code, 0, error)
        changed = self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").split()
        self.assertEqual(changed, [LEDGER, "skill-x/SKILL.md", "skill-x/SOURCE.md"])
        self.assertEqual(self.show("HEAD:skill-x/SKILL.md"), b"---\nname: skill-x\n---\nv2\n")
        expected = {
            "updated_at": "2026-11-07",
            "notes": [],
            "sources": [
                {
                    "id": "group-a",
                    "status": "tracked",
                    "skills": ["skill-y", "skill-x"],
                    "local_changes": [
                        {"skill": "skill-x", "date": "2026-11-01", "summary": "first"},
                        {"skill": "skill-x", "date": "2026-11-07", "summary": "this transaction"},
                    ],
                    "last_guarded_install": "2026-11-07T00:00:00Z",
                },
                {"id": "group-b", "skills": ["skill-z"], "local_changes": [], "last_guarded_install": "2026-11-01T00:00:00Z"},
            ],
            "unresolved": [],
            "deleted": [],
        }
        self.assertEqual(self.show(f"HEAD:{LEDGER}"), ledger_bytes(expected))
        self.assertEqual(self.status(), [f" M {LEDGER}"])

    def test_transaction_replays_its_move_to_the_end_onto_a_group_another_session_reordered(self) -> None:
        # Another session's uncommitted update had already moved skill-y to the end of the group, so HEAD's
        # order (x, y, w) is not the order this transaction started from (x, w, y).
        evidence = self.guarded_transaction(group_skills=("skill-x", "skill-y", "skill-w"), other_moved="skill-y")

        code, error = self.run_helper("--transaction", str(evidence))

        self.assertEqual(code, 0, error)
        committed = json.loads(self.show(f"HEAD:{LEDGER}"))
        self.assertEqual(committed["sources"][0]["skills"], ["skill-y", "skill-w", "skill-x"])
        self.assertEqual(self.status(), [f" M {LEDGER}"])

    def follow_up_transaction(self, previous: Path, version: str, *, bytecode: bool = False) -> Path:
        """Another succeeded guarded update of skill-x, run on top of the still uncommitted ``previous`` one.

        With ``bytecode``, running the skill's scripts left a ``__pycache__`` behind before this update (so the
        backup holds it) and again after it; the activated payload itself never carries bytecode.
        """
        skill = self.repo / "skill-x"
        cache = skill / "__pycache__"
        if bytecode:
            cache.mkdir()
            (cache / "tool.cpython-314.pyc").write_bytes(b"\0before the update")
        before = json.loads((previous / "backups" / "source-state-after.json").read_bytes())
        after = copy.deepcopy(before)
        group_a = after["sources"][0]
        group_a["local_changes"].append({"skill": "skill-x", "date": "2026-11-08", "summary": f"update to {version}"})
        group_a["last_guarded_install"] = f"2026-11-08T00:00:0{version[-1]}Z"
        after["updated_at"] = "2026-11-08"

        evidence = self.temp / f"install-20261108T000000-{version}"
        backups = evidence / "backups"
        backup = backups / "active-skills" / "skill-x"
        shutil.copytree(skill, backup)
        if bytecode:
            shutil.rmtree(cache)
        (skill / "SKILL.md").write_bytes(f"---\nname: skill-x\n---\n{version}\n".encode())
        (backups / "source-state-before.json").write_bytes(ledger_bytes(before))
        (backups / "source-state-after.json").write_bytes(ledger_bytes(after))
        self.write(LEDGER, ledger_bytes(after))
        manifest = json.loads((previous / "manifest.json").read_text(encoding="utf-8"))
        manifest["directory_records"][0].update(
            backup=str(backup), backup_seal=tree_content_seal(backup), activated_payload_seal=tree_content_seal(skill)
        )
        manifest["source_state_after"] = {
            "path": str(backups / "source-state-after.json"),
            "sha256": sha256(ledger_bytes(after)),
        }
        (evidence / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        if bytecode:
            cache.mkdir()
            (cache / "tool.cpython-314.pyc").write_bytes(b"\0after the update")
        return evidence

    def test_transactions_stacked_on_one_skill_commit_together_oldest_first(self) -> None:
        first = self.guarded_transaction()
        second = self.follow_up_transaction(first, "v3")

        code, error = self.run_helper("--transaction", str(first), "--transaction", str(second))

        self.assertEqual(code, 0, error)
        self.assertEqual(self.show("HEAD:skill-x/SKILL.md"), b"---\nname: skill-x\n---\nv3\n")
        group_a = json.loads(self.show(f"HEAD:{LEDGER}"))["sources"][0]
        self.assertEqual(
            [change["summary"] for change in group_a["local_changes"]], ["first", "this transaction", "update to v3"]
        )
        self.assertEqual(group_a["last_guarded_install"], "2026-11-08T00:00:03Z")
        self.assertEqual(self.status(), [f" M {LEDGER}"])

    def test_stacked_transactions_refuse_a_missing_link(self) -> None:
        first = self.guarded_transaction()
        second = self.follow_up_transaction(first, "v3")
        third = self.follow_up_transaction(second, "v4")

        code, error = self.run_helper("--transaction", str(first), "--transaction", str(third))

        self.assertEqual(code, 1)
        self.assertIn(first.name, error)
        self.assertIn(third.name, error)
        self.assertEqual(self.head(), self.base)

    def test_stacked_transactions_refuse_the_same_one_twice(self) -> None:
        first = self.guarded_transaction()

        code, error = self.run_helper("--transaction", str(first), "--transaction", str(first))

        self.assertEqual(code, 1)
        self.assertIn("给了两次", error)
        self.assertEqual(self.head(), self.base)

    def test_stacked_transactions_ignore_bytecode_left_between_them(self) -> None:
        first = self.guarded_transaction()
        second = self.follow_up_transaction(first, "v3", bytecode=True)

        code, error = self.run_helper("--transaction", str(first), "--transaction", str(second))

        self.assertEqual(code, 0, error)
        self.assertEqual(self.show("HEAD:skill-x/SKILL.md"), b"---\nname: skill-x\n---\nv3\n")
        self.assertNotIn("__pycache__", self.git("ls-tree", "-r", "--name-only", "HEAD"))

    def test_stacked_transactions_refuse_a_later_one_that_backed_up_nothing(self) -> None:
        first = self.guarded_transaction()
        second = self.follow_up_transaction(first, "v3")
        manifest = json.loads((second / "manifest.json").read_text(encoding="utf-8"))
        manifest["directory_records"][0]["had_existing"] = False
        (second / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

        code, error = self.run_helper("--transaction", str(first), "--transaction", str(second))

        self.assertEqual(code, 1)
        self.assertIn(second.name, error)
        self.assertEqual(self.head(), self.base)

    def test_transaction_refuses_when_head_is_not_the_version_it_backed_up(self) -> None:
        first = self.guarded_transaction()
        second = self.follow_up_transaction(first, "v3")

        code, error = self.run_helper("--transaction", str(second))

        self.assertEqual(code, 1)
        self.assertIn(f"事务 {second.name} 之前的版本", error)
        self.assertEqual(self.head(), self.base)

    def test_transaction_refuses_a_skill_edited_since_it_ran(self) -> None:
        evidence = self.guarded_transaction()
        (self.repo / "skill-x" / "SKILL.md").write_bytes(b"---\nname: skill-x\n---\nedited later\n")

        code, error = self.run_helper("--transaction", str(evidence))

        self.assertEqual(code, 1)
        self.assertIn("又被改过", error)
        self.assertEqual(self.head(), self.base)

    def test_transaction_refuses_a_backup_that_no_longer_matches_its_seal(self) -> None:
        evidence = self.guarded_transaction()
        (evidence / "backups" / "active-skills" / "skill-x" / "SKILL.md").write_bytes(b"tampered\n")

        code, error = self.run_helper("--transaction", str(evidence))

        self.assertEqual(code, 1)
        self.assertIn("backup_seal", error)
        self.assertEqual(self.head(), self.base)

    def test_transaction_refuses_to_put_back_a_skill_head_took_out_of_the_group(self) -> None:
        # After the transaction ran, a ledger-only commit moved skill-x from group-a to group-b.  Replaying the
        # transaction's move onto group-a would list skill-x in both groups.
        evidence = self.guarded_transaction(group_skills=("skill-x", "skill-y", "skill-w"), other_moved="skill-y")
        live = (self.repo / LEDGER).read_bytes()
        moved = json.loads(self.show(f"HEAD:{LEDGER}"))
        moved["sources"][0]["skills"] = ["skill-y", "skill-w"]
        moved["sources"][1]["skills"] = ["skill-z", "skill-x"]
        self.write(LEDGER, ledger_bytes(moved))
        self.git("commit", "-q", "-m", "move skill-x to group-b", "--", LEDGER)
        self.write(LEDGER, live)
        self.base = self.head()

        code, error = self.run_helper("--transaction", str(evidence))

        self.assertEqual(code, 1)
        self.assertIn("$.sources[id=group-a].skills", error)
        self.assertEqual(self.head(), self.base)

    def test_transaction_refuses_a_reordered_list_that_is_not_a_groups_skills(self) -> None:
        # Only ``skills`` is reordered by the wrapper itself; any other list a transaction rewrites is a value.
        evidence = self.guarded_transaction(resource_paths=(["a", "b", "c"], ["a", "b"], ["b", "a"]))

        code, error = self.run_helper("--transaction", str(evidence))

        self.assertEqual(code, 1)
        self.assertIn("$.sources[id=group-a].resource_paths", error)
        self.assertEqual(self.head(), self.base)

    def test_transaction_refuses_a_skills_change_that_drops_a_member(self) -> None:
        evidence = self.guarded_transaction(
            group_skills=("skill-x", "skill-y", "skill-w"), other_moved="skill-y", our_skills=["skill-w", "skill-x"]
        )

        code, error = self.run_helper("--transaction", str(evidence))

        self.assertEqual(code, 1)
        self.assertIn("$.sources[id=group-a].skills", error)
        self.assertEqual(self.head(), self.base)

    def test_transaction_refuses_a_field_both_transactions_changed(self) -> None:
        evidence = self.guarded_transaction(other_status="retained-local", our_status="updated")

        code, error = self.run_helper("--transaction", str(evidence))

        self.assertEqual(code, 1)
        self.assertIn("$.sources[id=group-a].status", error)
        self.assertEqual(self.head(), self.base)

    def bulk_transaction(self, skill: str, changed: int) -> Path:
        """A succeeded guarded update of ``skill`` that modifies, deletes and adds ``changed`` files in all."""
        modified, deleted = changed // 2, changed // 4
        added = changed - modified - deleted
        ledger = {"updated_at": "2026-11-05", "sources": [{"id": skill, "skills": [skill], "local_changes": []}]}
        folder = self.repo / skill
        (folder / "refs").mkdir(parents=True)
        for index in range(modified + deleted):
            (folder / "refs" / f"{index:03d}.md").write_bytes(f"old {index}\n".encode())
        self.write(LEDGER, ledger_bytes(ledger))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", f"base {skill}")
        self.base = self.head()

        evidence = self.temp / f"install-{skill}"
        backups = evidence / "backups"
        backup = backups / "active-skills" / skill
        shutil.copytree(folder, backup)
        for index in range(modified):
            (folder / "refs" / f"{index:03d}.md").write_bytes(f"new {index}\n".encode())
        for index in range(modified, modified + deleted):
            (folder / "refs" / f"{index:03d}.md").unlink()
        for index in range(added):
            (folder / f"added-{index:03d}.md").write_bytes(f"added {index}\n".encode())
        after = {**ledger, "updated_at": "2026-11-07"}
        (backups / "source-state-before.json").write_bytes(ledger_bytes(ledger))
        (backups / "source-state-after.json").write_bytes(ledger_bytes(after))
        self.write(LEDGER, ledger_bytes(after))
        manifest = {
            "status": "succeeded",
            "active_root": str(self.repo),
            "ledger": str(self.repo / LEDGER),
            "directory_records": [
                {
                    "name": skill,
                    "active": str(folder),
                    "backup": str(backup),
                    "had_existing": True,
                    "activated": True,
                    "backup_seal": tree_content_seal(backup),
                    "activated_payload_seal": tree_content_seal(folder),
                }
            ],
            "source_state_after": {"path": str(backups / "source-state-after.json"), "sha256": sha256(ledger_bytes(after))},
        }
        (evidence / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return evidence

    def test_transaction_runs_as_many_git_processes_for_forty_files_as_for_four(self) -> None:
        # A git process costs about 0.1 s on Windows.  Started per file, they kept a 1,633-file update
        # committing for 771 s, so the count must not grow with the files a transaction changes.
        processes = []
        for skill, changed in (("skill-small", 4), ("skill-large", 40)):
            evidence = self.bulk_transaction(skill, changed)
            trace = self.temp / f"{skill}.trace"
            with mock.patch.dict(os.environ, {"GIT_TRACE": str(trace)}):
                code, error = self.run_helper("--transaction", str(evidence))
            self.assertEqual(code, 0, error)
            self.assertEqual(len(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").split()), changed + 1)
            self.assertEqual(self.status(), [])
            processes.append(trace.read_text(encoding="utf-8", errors="replace").count("trace: built-in: git "))
        self.assertEqual(processes[0], processes[1], f"git 进程数随文件数增长：{processes}")


    def test_cli_subprocess_commits_exact_file(self) -> None:
        self.write("a.txt", b"a2\n")
        completed = subprocess.run(
            [
                sys.executable,
                "-B",
                str(HELPER_PATH),
                "--repo",
                str(self.repo),
                "--expected-head",
                self.base,
                "--message-file",
                str(self.message),
                "--file",
                "a.txt",
                sha256(b"a2\n"),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("committed paths status: clean", completed.stdout)
        self.assertEqual(self.show("HEAD:a.txt"), b"a2\n")

    def test_cli_subprocess_list_hunks_and_refusal(self) -> None:
        self.write("a.txt", b"a2\n")
        listed = subprocess.run(
            [sys.executable, "-B", str(HELPER_PATH), "--repo", str(self.repo), "--list-hunks", "a.txt"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn(f"a.txt sha256={sha256(b'a2\n')} hunks=1", listed.stdout)

        refused = subprocess.run(
            [
                sys.executable,
                "-B",
                str(HELPER_PATH),
                "--repo",
                str(self.repo),
                "--expected-head",
                self.base,
                "--message-file",
                str(self.message),
                "--file",
                "a.txt",
                sha256(b"different\n"),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(refused.returncode, 1)
        self.assertIn("不是评审过的", refused.stderr)
        self.assertEqual(self.head(), self.base)


_HEAVY_TEST_ORDER = (
    "test_transaction_runs_as_many_git_processes_for_forty_files_as_for_four",
    "test_from_commit_replays_snapshot_commit_and_its_message",
    "test_commits_more_paths_than_one_windows_command_line_holds",
    "test_from_commit_tells_copies_holding_the_change_from_copies_lacking_it",
    "test_from_commit_replays_disjoint_paths_onto_a_moved_head",
    "test_from_commit_leaves_a_copy_edited_after_the_batched_hash",
    "test_from_commit_refuses_a_file_turned_directory_and_keeps_the_edited_copy",
    "test_from_commit_refuses_a_path_committed_since_the_snapshot",
    "test_transactions_stacked_on_one_skill_commit_together_oldest_first",
    "test_stacked_transactions_ignore_bytecode_left_between_them",
    "test_waits_out_an_index_lock_taken_right_after_the_commit",
)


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
    rank = {name: index for index, name in enumerate(_HEAVY_TEST_ORDER)}
    test_ids.sort(key=lambda item: (rank.get(item.rsplit(".", 1)[-1], len(rank)), item))
    requested = os.environ.get("CODEX_UNITTEST_WORKERS", "").strip()
    max_workers = int(requested) if requested.isdigit() and int(requested) > 0 else min(6, os.cpu_count() or 1)
    workers = max(1, min(max_workers, len(test_ids)))
    if workers <= 1 or len(test_ids) <= 1:
        unittest.main()
        return

    started = time.monotonic()
    TEMP_PARENT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="commit-exact-files-tpl-", dir=TEMP_PARENT) as tpl_name:
        tpl_root = Path(tpl_name)
        _, base_head, _, skill_head = _create_template_repos(tpl_root)
        (tpl_root / "meta.json").write_text(
            json.dumps({"base_head": base_head, "skill_head": skill_head}), encoding="utf-8"
        )
        shards = [test_ids[i::workers] for i in range(workers)]
        env = dict(os.environ)
        env["CODEX_TEST_PARALLEL_WORKER"] = "1"
        env["COMMIT_EXACT_FILES_TEMPLATE_DIR"] = str(tpl_root)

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
