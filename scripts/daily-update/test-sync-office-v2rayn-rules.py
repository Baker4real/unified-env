#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parent / "sync-office-v2rayn-rules.py"
spec = importlib.util.spec_from_file_location("sync_office_v2rayn_rules", MODULE_PATH)
mod = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(mod)


SAMPLE_YAML = """
prepend:
  - IP-CIDR,100.64.0.0/10,DIRECT,no-resolve
  - DOMAIN-SUFFIX,tailscale.com,♻️ 自动选择
  - DOMAIN,public-ubiservices.ubi.com,TW
  - DOMAIN,dd.ubisoft.com,TW
  - DOMAIN-SUFFIX,ubi.com,DIRECT
  - DOMAIN-SUFFIX,ubisoft.com,DIRECT
  - 'AND,((PROCESS-NAME,UplayWebCore.exe),(OR,((DOMAIN-SUFFIX,datadome.co),(DOMAIN-SUFFIX,captcha-delivery.com)))),TW'
  - DOMAIN-SUFFIX,uu.163.com,DIRECT
  - DOMAIN-SUFFIX,uuyc.163.com,DIRECT
  - PROCESS-NAME,GameViewer.exe,DIRECT
  - DOMAIN-REGEX,^content[0-9]*\\.steamserver\\.net$,DIRECT
  - DOMAIN,ai.huanling.icu,🇨🇳 Taiwan | 02
  - DOMAIN-SUFFIX,huanling.icu,Proxies
  - GEOSITE,category-ai-!cn,🤖 其他 AI
append: []
"""

SAMPLE_JS = """
const OPENAI_DOMAINS = ['openai.com', 'chatgpt.com'];
const CLAUDE_DOMAINS = ['anthropic.com', 'claude.ai'];
"""


class SyncOfficeV2rayNRulesTests(unittest.TestCase):
    def test_translates_and_preserves_precedence_and_skips_missing_srs(self) -> None:
        rules, meta = mod.translate_home_rules_to_v2rayn(SAMPLE_YAML, SAMPLE_JS)
        self.assertEqual(4, len(rules))
        ip_rule, huanling_rule, proxy_rule, direct_rule = rules
        self.assertEqual("direct", ip_rule["OutboundTag"])
        self.assertIn("100.64.0.0/10", ip_rule["Ip"])
        self.assertIn("fd7a:115c:a1e0::/48", ip_rule["Ip"])

        self.assertEqual("Huanling", huanling_rule["OutboundTag"])
        self.assertEqual(["full:ai.huanling.icu", "domain:huanling.icu"], huanling_rule["Domain"])
        self.assertEqual(2, meta["huanlingDomainCount"])

        self.assertEqual("proxy", proxy_rule["OutboundTag"])
        for dom in (
            "domain:openai.com", "domain:chatgpt.com", "domain:anthropic.com",
            "domain:tailscale.com", "full:public-ubiservices.ubi.com",
            "full:dd.ubisoft.com", "domain:datadome.co",
        ):
            self.assertIn(dom, proxy_rule["Domain"])
        self.assertNotIn("full:ai.huanling.icu", proxy_rule["Domain"])
        self.assertNotIn("domain:huanling.icu", proxy_rule["Domain"])
        self.assertNotIn("geosite:category-ai-!cn", proxy_rule["Domain"])

        self.assertEqual("direct", direct_rule["OutboundTag"])
        for dom in ("domain:uu.163.com", "domain:uuyc.163.com", "domain:ubi.com", "regexp:^content[0-9]*\\.steamserver\\.net$"):
            self.assertIn(dom, direct_rule["Domain"])
        self.assertGreaterEqual(meta["skippedCount"], 2)

    def test_merge_keeps_udp443_block_at_top_and_replaces_old_homesync(self) -> None:
        existing = [
            {"Id": "1", "Port": "443", "Network": "udp", "OutboundTag": "block", "Remarks": "阻断udp443"},
            {"Id": "old", "OutboundTag": "direct", "Remarks": "[HomeSync] old"},
            {"Id": "2", "OutboundTag": "direct", "Domain": ["geosite:cn"], "Remarks": "绕过中国域名"},
        ]
        managed, _ = mod.translate_home_rules_to_v2rayn(SAMPLE_YAML, SAMPLE_JS)
        merged = mod.merge_rules_preserving_base(existing, managed)
        self.assertEqual("阻断udp443", merged[0]["Remarks"])
        self.assertTrue(merged[1]["Remarks"].startswith("[HomeSync] "))
        self.assertEqual("绕过中国域名", merged[-1]["Remarks"])
        self.assertFalse(any(r.get("Id") == "old" for r in merged))

    def test_deterministic_hash_is_stable(self) -> None:
        _, m1 = mod.translate_home_rules_to_v2rayn(SAMPLE_YAML, SAMPLE_JS)
        _, m2 = mod.translate_home_rules_to_v2rayn(SAMPLE_YAML, SAMPLE_JS)
        self.assertEqual(m1["canonicalSha256"], m2["canonicalSha256"])

    def test_huanling_always_stays_in_office_huanling_group_even_if_home_uses_direct(self) -> None:
        direct_home_yaml = SAMPLE_YAML.replace("DOMAIN,ai.huanling.icu,🇨🇳 Taiwan | 02", "DOMAIN,ai.huanling.icu,DIRECT")
        rules, _ = mod.translate_home_rules_to_v2rayn(direct_home_yaml, SAMPLE_JS)
        huanling_rule = next(r for r in rules if r["OutboundTag"] == "Huanling")
        direct_rule = next(r for r in rules if r["OutboundTag"] == "direct" and "Domain" in r)
        self.assertIn("full:ai.huanling.icu", huanling_rule["Domain"])
        self.assertIn("domain:huanling.icu", huanling_rule["Domain"])
        self.assertNotIn("full:ai.huanling.icu", direct_rule["Domain"])

    def test_apply_script_stays_under_office_encoded_limit_and_passes_syntax_check(self) -> None:
        import base64
        import subprocess
        import tempfile
        yaml_text = mod.DEFAULT_RULES_YAML.read_text(encoding="utf-8") if mod.DEFAULT_RULES_YAML.is_file() else SAMPLE_YAML
        js_text = mod.DEFAULT_SCRIPT_JS.read_text(encoding="utf-8") if mod.DEFAULT_SCRIPT_JS.is_file() else SAMPLE_JS
        managed, meta = mod.translate_home_rules_to_v2rayn(yaml_text, js_text)
        captured: dict[str, str] = {}

        def fake_run_ps1(ps_code: str, out_txt: str, timeout: int = 150) -> dict:
            captured["ps_code"] = ps_code
            return {"status": "applied", "hashMatchesExpected": True}

        orig = mod.run_office_ps1
        mod.run_office_ps1 = fake_run_ps1
        try:
            with tempfile.TemporaryDirectory(dir=r"D:\agents\tmp" if Path(r"D:\agents\tmp").is_dir() else None) as td:
                res = mod.apply_to_office(managed, meta["canonicalSha256"], Path(td))
            self.assertEqual("applied", res["status"])
        finally:
            mod.run_office_ps1 = orig

        ps_code = captured["ps_code"]
        self.assertIn(r"D:\Dev\runtimes\python\3.15\python.exe", ps_code)
        self.assertNotIn("python314-official", ps_code)
        enc_len = len(base64.b64encode(ps_code.encode("utf-16le")).decode("ascii"))
        self.assertLess(enc_len, 24000, f"Office encoded PS payload too close to 30000 limit: {enc_len}")

        with tempfile.TemporaryDirectory(dir=r"D:\agents\tmp" if Path(r"D:\agents\tmp").is_dir() else None) as td:
            ps_file = Path(td) / "generated-apply.ps1"
            ps_file.write_text(ps_code, encoding="utf-8")
            checked_ps1 = Path(__file__).resolve().parents[2] / "managed" / "host-diagnostics" / "Invoke-CheckedPowerShell.ps1"
            chk = subprocess.run(
                ["pwsh", "-NoProfile", "-File", str(checked_ps1),
                 "-ScriptPath", str(ps_file), "-CheckOnly"],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(0, chk.returncode, chk.stdout + chk.stderr)

    def test_extract_sentinel_json_ignores_trailing_finally_logs(self) -> None:
        out = "\n".join([
            "2026-12-27 01:22:04 proxy health ok",
            'HOMESYNC_RESULT_JSON:{"status":"applied","managedCount":3}',
            "2026-12-27 01:22:06 failsafe task re-enabled",
        ])
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        parsed = None
        for ln in reversed(lines):
            if ln.startswith("HOMESYNC_RESULT_JSON:"):
                parsed = __import__("json").loads(ln[len("HOMESYNC_RESULT_JSON:"):])
                break
        self.assertEqual({"status": "applied", "managedCount": 3}, parsed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
