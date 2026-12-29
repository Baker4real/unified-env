#!/usr/bin/env python3
"""Unit tests for Office Huanling dual-dimension (latency + real bandwidth) route optimizer."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parent / "optimize-office-huanling-route.py"
TEST_TMP_DIR = r"D:\agents\tmp" if Path(r"D:\agents\tmp").is_dir() else None


def load_module():
    spec = importlib.util.spec_from_file_location("optimize_office_huanling_route", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class OptimizeOfficeHuanlingRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = load_module()

    def test_bandwidth_scoring_prefers_high_throughput_japan_over_lower_ping_us_and_flags_asymmetric_traps(self) -> None:
        # Real 2026-12-29 22:25 Office measurements:
        # - Japan F02: higher ping (480ms) but fastest real upload+download
        # - California G09: lowest ping (419ms) but slower download
        # - HK 32: good upload, collapsed download (300 KB/s) -> bwHealthy=False
        # - Japan A01: good download, collapsed upload (109.5 KB/s) -> bwHealthy=False
        jp_f02 = self.mod.compute_bw_metrics(ai_med_ms=495.0, ai_jitter_ms=17.0, up_body_kbs=1179.9, dl_body_kbs=4031.5)
        us_g09 = self.mod.compute_bw_metrics(ai_med_ms=449.0, ai_jitter_ms=39.0, up_body_kbs=942.8, dl_body_kbs=1687.8)
        hk_32 = self.mod.compute_bw_metrics(ai_med_ms=600.0, ai_jitter_ms=86.0, up_body_kbs=906.4, dl_body_kbs=300.3)
        jp_a01 = self.mod.compute_bw_metrics(ai_med_ms=548.0, ai_jitter_ms=20.0, up_body_kbs=109.5, dl_body_kbs=1558.6)

        self.assertTrue(jp_f02["bwHealthy"])
        self.assertTrue(us_g09["bwHealthy"])
        self.assertFalse(hk_32["bwHealthy"], "Collapsed download (<500 KB/s) must be flagged unhealthy")
        self.assertFalse(jp_a01["bwHealthy"], "Collapsed upload (<250 KB/s) must be flagged unhealthy")
        self.assertLess(jp_f02["est4kS"], us_g09["est4kS"] - 2.5)

        ranked = self.mod.rank_bw_candidates([
            {"node": "us", "short": "California (美国) G09", **us_g09},
            {"node": "hk", "short": "A Series - HK 32", **hk_32},
            {"node": "a01", "short": "Japan A01", **jp_a01},
            {"node": "f02", "short": "Japan F02", **jp_f02},
        ])
        self.assertEqual(ranked[0]["node"], "f02")
        self.assertEqual(ranked[1]["node"], "us")
        self.assertIn(ranked[2]["node"], ("hk", "a01"))
        self.assertIn(ranked[3]["node"], ("hk", "a01"))

    def test_hysteresis_and_instant_degradation_switch_decisions(self) -> None:
        best = {"node": "jp_f02", "bwHealthy": True, "est4kS": 4.8, "aiMax": 510, "upBodyKBs": 1150.0, "dlBodyKBs": 3900.0}
        close_curr = {"node": "jp_a02", "bwHealthy": True, "est4kS": 5.3, "aiMax": 560, "upBodyKBs": 1000.0, "dlBodyKBs": 3400.0}
        sw, reason = self.mod.decide_bw_switch("jp_a02", "auto", best, close_curr, force_switch=False)
        self.assertFalse(sw)
        self.assertEqual(reason, "within-hysteresis")

        slower_curr = {"node": "us_g09", "bwHealthy": True, "est4kS": 7.9, "aiMax": 470, "upBodyKBs": 940.0, "dlBodyKBs": 1680.0}
        sw, reason = self.mod.decide_bw_switch("us_g09", "auto", best, slower_curr, force_switch=False)
        self.assertTrue(sw)
        self.assertTrue(reason.startswith("faster-4k-by-"))

        low_up = {"node": "jp_a01", "bwHealthy": True, "est4kS": 5.2, "aiMax": 550, "upBodyKBs": 320.0, "dlBodyKBs": 3000.0}
        sw, reason = self.mod.decide_bw_switch("jp_a01", "auto", best, low_up, force_switch=False)
        self.assertTrue(sw)
        self.assertTrue(reason.startswith("current-slow-upload-"))

        low_dl = {"node": "hk_32", "bwHealthy": True, "est4kS": 5.2, "aiMax": 550, "upBodyKBs": 900.0, "dlBodyKBs": 620.0}
        sw, reason = self.mod.decide_bw_switch("hk_32", "auto", best, low_dl, force_switch=False)
        self.assertTrue(sw)
        self.assertTrue(reason.startswith("current-slow-download-"))

        spiked = {"node": "jp_j01", "bwHealthy": True, "est4kS": 5.2, "aiMax": 1350, "upBodyKBs": 1100.0, "dlBodyKBs": 3800.0}
        sw, reason = self.mod.decide_bw_switch("jp_j01", "auto", best, spiked, force_switch=False)
        self.assertTrue(sw)
        self.assertEqual(reason, "current-spike-1350ms")

    def test_finalist_selection_preserves_regional_diversity_against_us_ping_dominance(self) -> None:
        evaluated = []
        for i in range(1, 10):
            evaluated.append({"node": f"us-{i}", "short": f"California (美国) G0{i}", "region": "US", "strictOk": True, "latScore": 410.0 + i})
        for i in range(1, 5):
            evaluated.append({"node": f"jp-{i}", "short": f"Japan F0{i}", "region": "JP", "strictOk": True, "latScore": 500.0 + i})
        evaluated.append({"node": "tw-1", "short": "China Taiwan E07", "region": "TW", "strictOk": True, "latScore": 610.0})
        evaluated.append({"node": "hk-1", "short": "AC Series - HK 03", "region": "HK", "strictOk": True, "latScore": 570.0})
        evaluated.append({"node": "curr-x", "short": "Japan M01", "region": "JP", "strictOk": True, "latScore": 700.0})

        finalists = self.mod.select_bw_finalists(evaluated, current_now="curr-x")
        regions = [f["region"] for f in finalists]
        self.assertLessEqual(len(finalists), 8)
        self.assertGreaterEqual(regions.count("JP"), 3)
        self.assertGreaterEqual(regions.count("US"), 2)
        self.assertGreaterEqual(regions.count("TW"), 1)
        self.assertGreaterEqual(regions.count("HK"), 1)
        self.assertIn("curr-x", [f["node"] for f in finalists])

    def test_probe_config_builder_uses_standalone_dns_and_never_uses_sing_box_exe_name(self) -> None:
        self.assertNotEqual(self.mod.PROBE_EXE_NAME.lower(), "sing-box.exe")
        sample_outbounds = [
            {"tag": "office-huanling-proxy-Huanling-1-Japan F02", "type": "anytls", "server": "1.2.3.4", "server_port": 443},
            {"tag": "office-huanling-proxy-Huanling-2-California (美国) G09", "type": "anytls", "server": "5.6.7.8", "server_port": 443},
        ]
        cfg, port_map = self.mod.build_probe_singbox_config(sample_outbounds, [19001, 19002], clash_port=19000)
        self.assertNotIn("rules", cfg["dns"])
        self.assertEqual(cfg["dns"]["strategy"], "ipv4_only")
        self.assertEqual(cfg["route"]["default_domain_resolver"], "ali")
        self.assertEqual(len(cfg["inbounds"]), 2)
        self.assertEqual(port_map["office-huanling-proxy-Huanling-1-Japan F02"], 19001)
        self.assertEqual(cfg["experimental"]["clash_api"]["external_controller"], "127.0.0.1:19000")

    def test_curl_invocations_always_pass_ssl_no_revoke(self) -> None:
        # Office Windows Schannel fails with curl rc=35 (CRYPT_E_REVOCATION_OFFLINE) without --ssl-no-revoke.
        seen_cmds: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            seen_cmds.append(list(cmd))
            if "-X" in cmd and "POST" in cmd:
                return mock.Mock(returncode=0, stdout="401 0.30 0.80")
            if "-sSI" in cmd:
                return mock.Mock(returncode=0, stdout="HTTP/1.1 200 OK\r\nContent-Length: 2950437\r\n")
            if "Range: bytes=0-" in " ".join(cmd):
                return mock.Mock(returncode=0, stdout="206 0.40 0.90 1048576")
            return mock.Mock(returncode=0, stdout='<script src="/assets/vendor-misc-test.js"></script>')

        with tempfile.TemporaryDirectory(dir=TEST_TMP_DIR) as td:
            payload = Path(td) / "up.bin"
            payload.write_bytes(b"x" * 1024)
            with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
                bw = self.mod.probe_proxy_bandwidth("http://127.0.0.1:18000", payload, asset_url=None)
        self.assertTrue(bw["ok"])
        self.assertEqual(len(seen_cmds), 4)
        for cmd in seen_cmds:
            self.assertEqual(cmd[0], "curl.exe")
            self.assertIn("--ssl-no-revoke", cmd, f"Missing --ssl-no-revoke in {cmd}")
        post_cmds = [cmd for cmd in seen_cmds if "--data-binary" in cmd]
        self.assertEqual(len(post_cmds), 1)
        self.assertIn("Expect:", post_cmds[0], f"POST --data-binary must pass -H Expect: to prevent 1s 100-continue stall: {post_cmds[0]}")

    def test_intermediate_tick_keeps_fast_active_node_and_escalates_on_degradation(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_TMP_DIR) as td:
            td_path = Path(td)
            sel_tag = "office-huanling-proxy-Huanling"
            auto_tag = f"{sel_tag}-auto"
            jp_tag = f"{sel_tag}-1-Japan F02"
            us_tag = f"{sel_tag}-2-California (美国) G09"
            proxies_payload = {
                "proxies": {
                    sel_tag: {"type": "Selector", "now": jp_tag, "all": [auto_tag, jp_tag, us_tag]},
                    auto_tag: {"type": "URLTest", "now": us_tag, "all": [jp_tag, us_tag]},
                }
            }

            state_file = td_path / "state.json"
            state_file.write_text(json.dumps({
                "lastFullBwEpoch": 10_000.0,
                "bestKnownEst4kS": 5.0,
                "cachedAssetUrl": "https://ai.huanling.icu/assets/vendor-misc-test.js",
            }), encoding="utf-8")

            put_calls = []

            def fake_delay(base, node, url, timeout_ms=2500):
                if "api.huanling.icu" in url:
                    return 280
                return 480 if node == jp_tag else 420

            with (
                mock.patch.object(self.mod, "LAST_JSON", td_path / "last.json"),
                mock.patch.object(self.mod, "HISTORY_JSONL", td_path / "history.jsonl"),
                mock.patch.object(self.mod, "STATE_JSON", state_file),
                mock.patch.object(self.mod, "LOG_ROOT", td_path),
                mock.patch.object(self.mod, "api_get_json", side_effect=lambda b, p, timeout=4.0: proxies_payload if p == "/proxies" else {"now": put_calls[-1] if put_calls else jp_tag}),
                mock.patch.object(self.mod, "api_put_json", side_effect=lambda b, p, body, timeout=4.0: put_calls.append(body["name"]) or 204),
                mock.patch.object(self.mod, "probe_delay", side_effect=fake_delay),
                mock.patch.object(self.mod, "time") as fake_time,
                mock.patch.object(self.mod, "run_out_of_band_bw_shootout") as mock_shootout,
            ):
                fake_time.time.return_value = 10_300.0
                fake_time.monotonic.side_effect = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]

                with mock.patch.object(self.mod, "probe_proxy_bandwidth", return_value={"ok": True, "upBodyKBs": 1150.0, "dlBodyKBs": 3800.0, "upTotalS": 0.9, "dlTotalS": 1.0, "assetUrl": "https://ai.huanling.icu/assets/vendor-misc-test.js"}):
                    rc, summary = self.mod.optimize("http://127.0.0.1:10813", sel_tag, force=True)
                self.assertEqual(rc, 0)
                self.assertEqual(summary["action"], "kept")
                self.assertEqual(summary["reason"], "active-bw-healthy")
                self.assertEqual(mock_shootout.call_count, 0)
                self.assertEqual(put_calls, [])

                mock_shootout.return_value = (
                    {
                        jp_tag: {"ok": True, "upBodyKBs": 200.0, "dlBodyKBs": 3500.0},
                        us_tag: {"ok": True, "upBodyKBs": 950.0, "dlBodyKBs": 2200.0},
                    },
                    "https://ai.huanling.icu/assets/vendor-misc-test.js",
                    None,
                )
                with mock.patch.object(self.mod, "probe_proxy_bandwidth", return_value={"ok": True, "upBodyKBs": 200.0, "dlBodyKBs": 3500.0, "upTotalS": 3.0, "dlTotalS": 1.0, "assetUrl": "https://ai.huanling.icu/assets/vendor-misc-test.js"}):
                    rc2, summary2 = self.mod.optimize("http://127.0.0.1:10813", sel_tag, force=True)
                self.assertEqual(rc2, 0)
                self.assertEqual(mock_shootout.call_count, 1)
                self.assertEqual(summary2["action"], "switched")
                self.assertEqual(put_calls, [us_tag])

    def test_graceful_fallback_to_auto_when_stage1_empty(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_TMP_DIR) as td:
            td_path = Path(td)
            sel_tag = "office-huanling-proxy-Huanling"
            auto_tag = f"{sel_tag}-auto"
            jp_tag = f"{sel_tag}-1-Japan F02"
            proxies_payload = {
                "proxies": {
                    sel_tag: {"type": "Selector", "now": jp_tag, "all": [auto_tag, jp_tag]},
                    auto_tag: {"type": "URLTest", "now": jp_tag, "all": [jp_tag]},
                }
            }
            put_calls = []
            with (
                mock.patch.object(self.mod, "LAST_JSON", td_path / "last.json"),
                mock.patch.object(self.mod, "HISTORY_JSONL", td_path / "history.jsonl"),
                mock.patch.object(self.mod, "STATE_JSON", td_path / "state.json"),
                mock.patch.object(self.mod, "LOG_ROOT", td_path),
                mock.patch.object(self.mod, "api_get_json", return_value=proxies_payload),
                mock.patch.object(self.mod, "api_put_json", side_effect=lambda b, p, body, timeout=4.0: put_calls.append(body["name"]) or 204),
                mock.patch.object(self.mod, "probe_delay", return_value=None),
            ):
                rc, summary = self.mod.optimize("http://127.0.0.1:10813", sel_tag, force=True)
            self.assertEqual(rc, 0)
            self.assertEqual(summary["status"], "degraded")
            self.assertEqual(summary["action"], "fallback-auto")
            self.assertEqual(put_calls, [auto_tag])

    def test_api_huanling_cloudflare_error_never_disqualifies_healthy_ai_node(self) -> None:
        # Regression from 2026-12-29 23:05 live Office run: Cloudflare on api.huanling.icu returned
        # HTTPError on 10/11 Japan nodes while ai.huanling.icu was fast (464ms). api_vals failure must
        # never disqualify ai.huanling.icu-healthy nodes from strictOk / Stage-3 finalists.
        with tempfile.TemporaryDirectory(dir=TEST_TMP_DIR) as td:
            td_path = Path(td)
            sel_tag = "office-huanling-proxy-Huanling"
            auto_tag = f"{sel_tag}-auto"
            jp_tag = f"{sel_tag}-58-Japan F02"
            hk_tag = f"{sel_tag}-12-AC Series - HK 02"
            proxies_payload = {
                "proxies": {
                    sel_tag: {"type": "Selector", "now": hk_tag, "all": [auto_tag, jp_tag, hk_tag]},
                    auto_tag: {"type": "URLTest", "now": hk_tag, "all": [jp_tag, hk_tag]},
                }
            }
            put_calls = []
            seen_finalists: list[list[str]] = []

            def fake_delay(base, node, url, timeout_ms=2500):
                if "api.huanling.icu" in url:
                    return None if node == jp_tag else 250
                return 464 if node == jp_tag else 550

            def fake_shootout(finalist_tags, cached_asset_url=None):
                seen_finalists.append(list(finalist_tags))
                return (
                    {
                        jp_tag: {"ok": True, "upBodyKBs": 900.0, "dlBodyKBs": 2500.0},
                        hk_tag: {"ok": True, "upBodyKBs": 450.0, "dlBodyKBs": 1300.0},
                    },
                    "https://ai.huanling.icu/assets/vendor-misc-test.js",
                    None,
                )

            with (
                mock.patch.object(self.mod, "LAST_JSON", td_path / "last.json"),
                mock.patch.object(self.mod, "HISTORY_JSONL", td_path / "history.jsonl"),
                mock.patch.object(self.mod, "STATE_JSON", td_path / "state.json"),
                mock.patch.object(self.mod, "LOG_ROOT", td_path),
                mock.patch.object(self.mod, "api_get_json", side_effect=lambda b, p, timeout=4.0: proxies_payload if p == "/proxies" else {"now": put_calls[-1] if put_calls else hk_tag}),
                mock.patch.object(self.mod, "api_put_json", side_effect=lambda b, p, body, timeout=4.0: put_calls.append(body["name"]) or 204),
                mock.patch.object(self.mod, "probe_delay", side_effect=fake_delay),
                mock.patch.object(self.mod, "run_out_of_band_bw_shootout", side_effect=fake_shootout),
            ):
                rc, summary = self.mod.optimize("http://127.0.0.1:10813", sel_tag, force=True, force_bw=True)
            self.assertEqual(rc, 0)
            self.assertEqual(len(seen_finalists), 1)
            self.assertIn(jp_tag, seen_finalists[0], "Japan node healthy on ai.huanling.icu must not be excluded by api.huanling.icu error")
            self.assertEqual(summary["action"], "switched")
            self.assertEqual(put_calls, [jp_tag])


if __name__ == "__main__":
    unittest.main(verbosity=2)
