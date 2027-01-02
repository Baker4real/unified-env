"""CLI boundary: never send config values, unknown names or parser text to the host."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

READER = Path(__file__).resolve().parents[1] / "modules/codex-host/Read-HostConfig.py"
CANARY = "fixture-not-for-output"


class ProjectionTests(unittest.TestCase):
    def project(self, filename, text, *args, success=True):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            result = subprocess.run([sys.executable, "-I", "-B", str(READER), "--path", str(path), *args],
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode == 0, success)
        self.assertEqual(result.stderr, "")
        self.assertNotIn(CANARY, result.stdout)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertLess(len(result.stdout), 2048)
        return json.loads(result.stdout)

    def test_codex_selects_only_known_names_and_typed_fields(self):
        doc = self.project(".codex/config.toml", f'''[mcp_servers.codegraph]
command = "{CANARY}"
args = ["{CANARY}"]
enabled = false
[mcp_servers.codegraph.env]
DEMO = "{CANARY}"
[mcp_servers.serena]
url = "{CANARY}"
[mcp_servers."{CANARY}"]
command = "anything"''')
        self.assertEqual(doc, {"ok": True, "other_count": 1, "servers": [
            {"name": "codegraph", "transport": "stdio", "enabled": False},
            {"name": "serena", "transport": "http", "enabled": True}]})

    def test_json_is_bounded_and_never_copies_values(self):
        rows = {f"{CANARY}{n}": {} for n in range(500)}
        rows["codegraph"] = {"command": CANARY, "env": {"demo": CANARY}, "disabled": True}
        for filename in (".claude/settings.json", ".claude.json", ".gemini/config/mcp_config.json"):
            doc = self.project(filename, json.dumps({"mcpServers": rows, "env": {"demo": CANARY}}))
            self.assertEqual(doc["other_count"], 500)
            self.assertEqual(doc["servers"], [{"name": "codegraph", "transport": "stdio", "enabled": False}])

    def test_library_only_projects_public_metadata(self):
        data = {"mcp": [{"name": "codegraph", "transport": "stdio", "args": [CANARY]},
                        {"name": "serena", "transport": CANARY}]}
        doc = self.project("magpie/library.json", json.dumps(data))
        self.assertEqual([s["transport"] for s in doc["servers"]], ["stdio", "unknown"])

    def test_errors_have_static_output(self):
        for name, text, options in [(".codex/config.toml", CANARY, []), (".claude.json", "[]", []),
                                    (".claude.json", "{}", ["--" + CANARY]), ("bad.txt", CANARY, []),
                                    (".gemini/config/mcp_config.json", '{"mcpServers": 1}', [])]:
            self.assertEqual(self.project(name, text, *options, success=False),
                             {"ok": False, "reason": "invalid-config-or-request"})


if __name__ == "__main__":
    unittest.main()

