from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = PROJECT_ROOT / "modules" / "skill-supply-chain" / "implementation" / "externalize_system_skill_ledger.py"


class ExternalSystemLedgerTests(unittest.TestCase):
    def make_fixture(self, root: Path) -> dict[str, object]:
        active = root / "active"
        cache = root / "cache"
        external = root / "external-system"
        active.mkdir()
        cache.mkdir()
        external.mkdir()
        (external / ".codex-system-skills.marker").write_text("official", encoding="utf-8")
        (external / "imagegen").mkdir()
        ledger = active / ".downloaded-skills-source-state.json"
        document = {
            "sources": [
                {
                    "id": "codex-bundled-system-skills",
                    "status": "retained-local",
                    "skills": [".system/imagegen", ".system/plugin-creator"],
                }
            ]
        }
        ledger.write_text(json.dumps(document), encoding="utf-8")
        catalog = root / "catalog.json"
        catalog.write_text('{"old":true}\n', encoding="utf-8")
        closure = root / "closure.py"
        closure.write_text(
            "import argparse,json\n"
            "from pathlib import Path\n"
            "p=argparse.ArgumentParser();p.add_argument('--root',type=Path);p.add_argument('--strict',action='store_true');p.add_argument('--format');a=p.parse_args()\n"
            "print(json.dumps({'summary':{'root':str(a.root),'active_skill_count':0,'finding_count':0,'missing_resource_count':0,'missing_source_count':0,'missing_ledger_count':0,'duplicate_ledger_count':0,'stale_ledger_count':0,'retained_rename_alias_count':0},'findings':[]}))\n",
            encoding="utf-8",
        )
        return {
            "active": active,
            "cache": cache,
            "external": external,
            "ledger": ledger,
            "catalog": catalog,
            "backup": root / "backup",
            "closure": closure,
            "before": ledger.read_bytes(),
            "catalog_before": catalog.read_bytes(),
        }

    def run_tool(self, fixture: dict[str, object], mode: str, *extra: str) -> subprocess.CompletedProcess[str]:
        command = [
            sys.executable, "-B", "-I", "-X", "utf8", str(SCRIPT), mode,
            "--ledger", str(fixture["ledger"]),
            "--catalog", str(fixture["catalog"]),
            "--source-id", "codex-bundled-system-skills",
            "--external-root", str(fixture["external"]),
            "--missing-skill", ".system/plugin-creator",
        ]
        if mode == "--apply":
            command.extend([
                "--plugin-cache-root", str(fixture["cache"]),
                "--closure-script", str(fixture["closure"]),
                "--backup-root", str(fixture["backup"]),
            ])
        return subprocess.run(
            [*command, *extra], cwd=Path(fixture["active"]).parent, capture_output=True, text=True, encoding="utf-8"
        )

    def test_plan_output_cannot_overwrite_inputs_or_external_payload(self) -> None:
        for key in ("ledger", "catalog", "external"):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as temp:
                fixture = self.make_fixture(Path(temp))
                marker = Path(fixture["external"]) / ".codex-system-skills.marker"
                output = marker if key == "external" else Path(fixture[key])
                result = self.run_tool(fixture, "--plan", "--output", str(output))
                self.assertEqual(Path(fixture["ledger"]).read_bytes(), fixture["before"])
                self.assertEqual(Path(fixture["catalog"]).read_bytes(), fixture["catalog_before"])
                self.assertEqual(marker.read_bytes(), b"official")
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_apply_rejects_targets_in_external_root_before_backup(self) -> None:
        for key in ("ledger", "catalog", "backup"):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as temp:
                fixture = self.make_fixture(Path(temp))
                external = Path(fixture["external"])
                if key != "backup":
                    target = external / f"{key}.json"
                    target.write_bytes(Path(fixture[key]).read_bytes())
                    fixture[key] = target
                else:
                    fixture["backup"] = external / "backup"
                result = self.run_tool(fixture, "--apply")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("外部系统根", json.loads(result.stderr)["error"])
                self.assertFalse(Path(fixture["backup"]).exists())
                self.assertEqual(Path(fixture["ledger"]).read_bytes(), fixture["before"])
                self.assertEqual(Path(fixture["catalog"]).read_bytes(), fixture["catalog_before"])

    def test_rejects_malformed_or_ambiguous_system_coverage(self) -> None:
        for entry in (".system/../active", ".system/", ".system/imagegen", ".system/ImageGen"):
            with self.subTest(entry=entry), tempfile.TemporaryDirectory() as temp:
                fixture = self.make_fixture(Path(temp))
                ledger = Path(fixture["ledger"])
                document = json.loads(ledger.read_bytes())
                document["sources"][0]["skills"].append(entry)
                ledger.write_text(json.dumps(document), encoding="utf-8")
                result = self.run_tool(fixture, "--plan")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("skills", json.loads(result.stderr)["error"])

    def test_invalid_path_is_not_an_explicitly_missing_skill(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.make_fixture(Path(temp))
            (Path(fixture["external"]) / "plugin-creator").write_bytes(b"not a skill directory")
            result = self.run_tool(fixture, "--plan")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("plugin-creator", json.loads(result.stderr)["error"])

    def test_rejects_junctions_before_resolving_their_targets(self) -> None:
        import _winapi

        for key in ("external", "active"):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as temp:
                fixture = self.make_fixture(Path(temp))
                alias = Path(temp) / "alias"
                _winapi.CreateJunction(str(fixture[key]), str(alias))
                if key == "external":
                    fixture["external"] = alias
                    result = self.run_tool(fixture, "--plan")
                else:
                    result = self.run_tool(fixture, "--plan", "--output", str(alias / "plan.json"))
                    self.assertFalse((Path(fixture["active"]) / "plan.json").exists())
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("reparse", json.loads(result.stderr)["error"])

    def test_rejects_relative_paths_and_shared_ledger_catalog(self) -> None:
        for key in ("ledger", "catalog", "external", "shared"):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as temp:
                fixture = self.make_fixture(Path(temp))
                if key == "shared":
                    fixture["catalog"] = fixture["ledger"]
                else:
                    fixture[key] = Path(fixture[key]).relative_to(temp)
                result = self.run_tool(fixture, "--plan")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("同一" if key == "shared" else "绝对路径", json.loads(result.stderr)["error"])

    def test_plan_and_apply_externalize_without_writing_external_payload(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.make_fixture(Path(temp))
            plan_path = Path(temp) / "plan.json"
            planned = self.run_tool(fixture, "--plan", "--output", str(plan_path))
            self.assertEqual(planned.returncode, 0, planned.stderr)
            plan = json.loads(planned.stdout)
            self.assertEqual(json.loads(plan_path.read_bytes()), plan)
            self.assertEqual(Path(fixture["ledger"]).read_bytes(), fixture["before"])
            self.assertEqual(Path(fixture["catalog"]).read_bytes(), fixture["catalog_before"])
            self.assertEqual(plan["external_skills"], [".system/imagegen"])
            self.assertEqual(plan["external_missing_skills"], [".system/plugin-creator"])

            applied = self.run_tool(fixture, "--apply")
            self.assertEqual(applied.returncode, 0, applied.stderr)
            result = json.loads(applied.stdout)
            self.assertEqual(result["status"], "succeeded")
            ledger = json.loads(Path(fixture["ledger"]).read_text(encoding="utf-8"))
            group = ledger["sources"][0]
            self.assertEqual(group["skills"], [])
            self.assertEqual(group["external_skills"], [".system/imagegen"])
            self.assertEqual(group["external_missing_skills"], [".system/plugin-creator"])
            self.assertEqual(group["status"], "external-official")
            self.assertNotEqual(Path(fixture["catalog"]).read_bytes(), fixture["catalog_before"])
            self.assertTrue((Path(temp) / "backup" / "manifest.json").is_file())
            self.assertEqual((Path(fixture["external"]) / ".codex-system-skills.marker").read_text(encoding="utf-8"), "official")

    def test_catalog_failure_restores_ledger_and_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.make_fixture(Path(temp))
            Path(fixture["closure"]).write_text(
                "import argparse,json\n"
                "from pathlib import Path\n"
                "p=argparse.ArgumentParser();p.add_argument('--root',type=Path);p.add_argument('--strict',action='store_true');p.add_argument('--format');a=p.parse_args()\n"
                "print(json.dumps({'summary':{'root':str(a.root),'active_skill_count':0,'finding_count':1,'missing_resource_count':0,'missing_source_count':1,'missing_ledger_count':0,'duplicate_ledger_count':0,'stale_ledger_count':0,'retained_rename_alias_count':0},'findings':[{'kind':'missing-source','skill':'ghost','source':'SKILL.md','line':1,'reference':'SOURCE.md','resolved':'missing'}]}))\n",
                encoding="utf-8",
            )
            result = self.run_tool(fixture, "--apply")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("catalog 重建失败", json.loads(result.stderr)["error"])
            self.assertTrue((Path(fixture["backup"]) / "manifest.json").is_file())
            self.assertEqual(Path(fixture["ledger"]).read_bytes(), fixture["before"])
            self.assertEqual(Path(fixture["catalog"]).read_bytes(), fixture["catalog_before"])


if __name__ == "__main__":
    unittest.main()
