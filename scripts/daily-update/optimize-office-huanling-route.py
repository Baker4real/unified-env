#!/usr/bin/env python3
"""Dual-dimension (latency + real upload/download bandwidth) fastest-route optimizer for Office Huanling.

Architecture (v2):
- Stage 1 (all ~63 nodes via live Clash API 127.0.0.1:10813): fast concurrent delay sweep
  against https://ai.huanling.icu/v1/models.
- Stage 2 (balanced regional shortlist via Clash API): 3x ai.huanling.icu + 1x api.huanling.icu
  sanity check, selecting up to 8 diverse finalists (JP:3, US:2, TW:1, HK:1 + current).
- Stage 3 (real 4K image-gen throughput measurement):
  * On intermediate 5-min ticks (<15 min since last full shootout), probes the active node's
    real 512 KB upload + 1 MB Range download through 127.0.0.1:10808 (~2 s, ~1.5 MB).
    If active node remains fast and healthy, keeps it without spawning any extra process.
  * Every 15 min (or immediately if active node degrades, spikes >1000 ms, is on auto,
    or --force-bw is passed), runs an out-of-band shootout across the 7-8 finalists using
    an isolated binary copy `sing-box-hlprobe.exe` (never named `sing-box.exe`) on ephemeral
    loopback ports with standalone UDP DNS, measuring real 512 KB incompressible upload to
    `ai.huanling.icu/v1/images/edits` (HTTP 401, $0) + 1 MB Range download from the largest
    static asset on `ai.huanling.icu`.
  * Ranks by physics-grounded estimated 4K transfer time (2 MB upload + 8 MB download + 2 RTT
    + jitter penalty), rejecting asymmetric-throttle traps (upload <250 KB/s or download <500 KB/s).
  * Gracefully falls back to latency-only ranking if out-of-band probe is unavailable, and to
    native `Huanling-auto` urltest if all Stage-1 probes fail.

Never touches the main `proxy` (`OpenAI`) group or `guiNDB.db`.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import ctypes
import datetime as dt
import json
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_API = "http://127.0.0.1:10813"
DEFAULT_PROXY = "http://127.0.0.1:10808"
DEFAULT_SELECTOR = "office-huanling-proxy-Huanling"
AI_TEST_URL = "https://ai.huanling.icu/v1/models"
AI_UPLOAD_URL = "https://ai.huanling.icu/v1/images/edits"
AI_ROOT_URL = "https://ai.huanling.icu/"
API_TEST_URL = "https://api.huanling.icu/"

V2RAYN_ROOT = Path(r"D:\v2rayN-windows-64")
V2RAYN_CONFIG_JSON = V2RAYN_ROOT / "binConfigs" / "config.json"
V2RAYN_SINGBOX_BIN = V2RAYN_ROOT / "bin" / "sing_box" / "sing-box.exe"
TOOLS_ROOT = Path(r"D:\Codex\.codex\tools\office-v2rayn")
PROBE_EXE_NAME = "sing-box-hlprobe.exe"
PROBE_EXE_PATH = TOOLS_ROOT / PROBE_EXE_NAME
PROBE_PID_FILE = TOOLS_ROOT / "huanling-hlprobe.pid"

LOG_ROOT = Path(r"D:\agents\run-evidence\office-v2rayn-maint")
LAST_JSON = LOG_ROOT / "huanling-fastroute-last.json"
HISTORY_JSONL = LOG_ROOT / "huanling-fastroute-history.jsonl"
STATE_JSON = LOG_ROOT / "huanling-fastroute-state.json"

FULL_BW_INTERVAL_SECONDS = 900  # 15 minutes
UPLOAD_SAMPLE_BYTES = 524288  # 512 KB incompressible payload
DOWNLOAD_RANGE_BYTES = 1048576  # 1 MB exact Range slice
MIN_HEALTHY_UP_KBS = 250.0
MIN_HEALTHY_DL_KBS = 500.0
ACTIVE_DEGRADE_UP_KBS = 450.0
ACTIVE_DEGRADE_DL_KBS = 900.0
SPIKE_THRESHOLD_MS = 1000
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def in_maint_window(now: dt.datetime) -> bool:
    hhmm = now.hour * 60 + now.minute
    return (1 * 60 + 50) <= hhmm <= (3 * 60 + 35)


def system_uptime_seconds() -> float | None:
    if os.name != "nt":
        return None
    try:
        return ctypes.windll.kernel32.GetTickCount64() / 1000.0
    except Exception:
        return None


def api_get_json(base: str, path: str, timeout: float = 4.0) -> dict:
    with NO_PROXY_OPENER.open(f"{base}{path}", timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def api_put_json(base: str, path: str, payload: dict, timeout: float = 4.0) -> int:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    with NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
        return resp.status


def probe_delay(base: str, node: str, test_url: str, timeout_ms: int = 2500) -> int | None:
    enc = urllib.parse.quote(node, safe="")
    qs = urllib.parse.urlencode({"url": test_url, "timeout": str(timeout_ms)})
    try:
        with NO_PROXY_OPENER.open(
            f"{base}/proxies/{enc}/delay?{qs}",
            timeout=(timeout_ms / 1000.0) + 1.5,
        ) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            d = data.get("delay")
            return int(d) if isinstance(d, (int, float)) and d > 0 else None
    except Exception:
        return None


def region_bucket(name: str) -> str:
    if re.search(r"(?:香港|\bhk\b|hong ?kong)", name, re.I):
        return "HK"
    if re.search(r"(?:日本|\bjp\b|japan)", name, re.I):
        return "JP"
    if re.search(r"(?:台湾|台灣|\btw\b|taiwan)", name, re.I):
        return "TW"
    if re.search(r"(?:新加坡|\bsg\b|singapore)", name, re.I):
        return "SG"
    if re.search(r"(?:美国|美國|\bus\b|california|united ?states)", name, re.I):
        return "US"
    return "OTHER"


def short_label(name: str, selector_tag: str) -> str:
    prefix = f"{selector_tag}-"
    if name.startswith(prefix):
        rest = name[len(prefix):]
        return re.sub(r"^\d+-", "", rest)
    return name


def compute_bw_metrics(
    *,
    ai_med_ms: float,
    ai_jitter_ms: float,
    up_body_kbs: float,
    dl_body_kbs: float,
) -> dict:
    """Compute physics-grounded estimated 4K transfer time (2 MB up + 8 MB down + 2 RTT + jitter)."""
    safe_up = max(1.0, float(up_body_kbs))
    safe_dl = max(1.0, float(dl_body_kbs))
    bw_healthy = (safe_up >= MIN_HEALTHY_UP_KBS) and (safe_dl >= MIN_HEALTHY_DL_KBS)
    est_4k_s = round(
        (2048.0 / safe_up)
        + (8192.0 / safe_dl)
        + 2.0 * (float(ai_med_ms) / 1000.0)
        + 0.5 * (float(ai_jitter_ms) / 1000.0),
        2,
    )
    return {
        "upBodyKBs": round(safe_up, 1),
        "dlBodyKBs": round(safe_dl, 1),
        "bwHealthy": bw_healthy,
        "est4kS": est_4k_s,
    }


def rank_bw_candidates(items: list[dict]) -> list[dict]:
    """Healthy dual-direction bandwidth candidates first, then lowest estimated 4K transfer time."""
    return sorted(
        items,
        key=lambda e: (not bool(e.get("bwHealthy")), float(e.get("est4kS", 9999.0)), float(e.get("latScore", 9999.0))),
    )


def select_bw_finalists(evaluated: list[dict], *, current_now: str, max_finalists: int = 8) -> list[dict]:
    """Select regionally diverse Stage-3 finalists so low-ping US nodes cannot crowd out fast JP/TW/HK."""
    healthy = [e for e in evaluated if e.get("strictOk") and e.get("latScore") is not None]
    if not healthy:
        healthy = [e for e in evaluated if e.get("relaxedOk") and e.get("latScore") is not None]
    healthy.sort(key=lambda e: float(e["latScore"]))

    quotas = (("JP", 3), ("US", 2), ("TW", 1), ("HK", 1))
    picked: list[dict] = []
    picked_nodes: set[str] = set()

    for region, quota in quotas:
        added = 0
        for item in healthy:
            if item.get("region") == region and item["node"] not in picked_nodes:
                picked.append(item)
                picked_nodes.add(item["node"])
                added += 1
                if added >= quota:
                    break

    # Backfill up to (max_finalists - 1) reserving 1 slot for current_now if needed
    reserve_for_curr = current_now and current_now not in picked_nodes and any(e["node"] == current_now for e in evaluated)
    fill_limit = max_finalists - (1 if reserve_for_curr else 0)
    for item in healthy:
        if len(picked) >= fill_limit:
            break
        if item["node"] not in picked_nodes:
            picked.append(item)
            picked_nodes.add(item["node"])

    if reserve_for_curr:
        curr_item = next((e for e in evaluated if e["node"] == current_now), None)
        if curr_item is not None and len(picked) < max_finalists:
            picked.append(curr_item)
            picked_nodes.add(curr_item["node"])

    return picked


def decide_bw_switch(
    current_now: str,
    auto_tag: str,
    best: dict,
    curr_eval: dict | None,
    *,
    force_switch: bool = False,
) -> tuple[bool, str]:
    """Hysteresis & instant-failover decision based on real 4K transfer time + latency."""
    if current_now == best["node"]:
        return False, "already-best"
    if force_switch:
        return True, "forced-switch"
    if current_now == auto_tag or curr_eval is None:
        return True, "lock-from-auto" if current_now == auto_tag else "current-not-in-pool"
    if not curr_eval.get("bwHealthy", False) or curr_eval.get("est4kS") is None:
        return True, "current-bw-unhealthy"
    if (curr_eval.get("aiMax") or 0) > SPIKE_THRESHOLD_MS:
        return True, f"current-spike-{int(curr_eval['aiMax'])}ms"
    if float(curr_eval.get("upBodyKBs") or 0.0) < ACTIVE_DEGRADE_UP_KBS:
        return True, f"current-slow-upload-{round(float(curr_eval['upBodyKBs']), 1)}kbs"
    if float(curr_eval.get("dlBodyKBs") or 0.0) < ACTIVE_DEGRADE_DL_KBS:
        return True, f"current-slow-download-{round(float(curr_eval['dlBodyKBs']), 1)}kbs"

    best_s = float(best["est4kS"])
    curr_s = float(curr_eval["est4kS"])
    if best_s < curr_s * 0.88 and (curr_s - best_s) >= 1.0:
        return True, f"faster-4k-by-{round(curr_s - best_s, 2)}s"
    return False, "within-hysteresis"


def decide_latency_switch(
    current_now: str,
    auto_tag: str,
    best: dict,
    curr_eval: dict | None,
    *,
    force_switch: bool = False,
) -> tuple[bool, str]:
    """Fallback latency-only decision when out-of-band bandwidth shootout is unavailable."""
    if current_now == best["node"]:
        return False, "already-best"
    if force_switch:
        return True, "forced-switch"
    if current_now == auto_tag or curr_eval is None:
        return True, "lock-from-auto" if current_now == auto_tag else "current-not-in-pool"
    if not curr_eval.get("strictOk") or curr_eval.get("latScore") is None:
        return True, "current-unhealthy"
    if (curr_eval.get("aiMax") or 0) > SPIKE_THRESHOLD_MS:
        return True, f"current-spike-{int(curr_eval['aiMax'])}ms"
    best_sc = float(best["latScore"])
    curr_sc = float(curr_eval["latScore"])
    if best_sc < curr_sc * 0.85 and (curr_sc - best_sc) >= 60.0:
        return True, f"faster-lat-by-{round(curr_sc - best_sc, 1)}"
    return False, "within-hysteresis"


def allocate_free_ports(count: int) -> list[int]:
    sockets: list[socket.socket] = []
    ports: list[int] = []
    try:
        for _ in range(count):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("127.0.0.1", 0))
            ports.append(s.getsockname()[1])
            sockets.append(s)
    finally:
        for s in sockets:
            try:
                s.close()
            except Exception:
                pass
    return ports


def build_probe_singbox_config(
    outbounds: list[dict],
    ports: list[int],
    *,
    clash_port: int,
) -> tuple[dict, dict[str, int]]:
    """Build standalone sing-box config for isolated out-of-band probing (zero geosite/rule-set deps)."""
    if len(outbounds) != len(ports):
        raise ValueError("outbounds and ports length mismatch")
    inbounds = []
    rules = []
    port_map: dict[str, int] = {}
    tags: list[str] = []
    for idx, (ob, port) in enumerate(zip(outbounds, ports)):
        in_tag = f"hlp-in-{idx}"
        inbounds.append({
            "type": "mixed",
            "tag": in_tag,
            "listen": "127.0.0.1",
            "listen_port": int(port),
        })
        rules.append({"inbound": [in_tag], "outbound": ob["tag"]})
        port_map[ob["tag"]] = int(port)
        tags.append(ob["tag"])

    cfg = {
        "log": {"level": "error"},
        "dns": {
            "servers": [{"type": "udp", "tag": "ali", "server": "223.5.5.5"}],
            "strategy": "ipv4_only",
        },
        "experimental": {
            "clash_api": {"external_controller": f"127.0.0.1:{int(clash_port)}"},
        },
        "inbounds": inbounds,
        "outbounds": list(outbounds) + [
            {"type": "selector", "tag": "hl-probe-sel", "outbounds": tags},
            {"type": "direct", "tag": "direct"},
        ],
        "route": {
            "rules": rules,
            "final": "direct",
            "default_domain_resolver": "ali",
        },
    }
    return cfg, port_map


def ensure_probe_binary() -> Path | None:
    """Keep a non-colliding copy of v2rayN's sing-box binary named sing-box-hlprobe.exe."""
    src = V2RAYN_SINGBOX_BIN
    if not src.is_file():
        return None
    TOOLS_ROOT.mkdir(parents=True, exist_ok=True)
    dst = PROBE_EXE_PATH
    try:
        if dst.is_file():
            s_st, d_st = src.stat(), dst.stat()
            if s_st.st_size == d_st.st_size and abs(s_st.st_mtime - d_st.st_mtime) < 2.0:
                return dst
        tmp = dst.with_suffix(".exe.tmp")
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
        return dst
    except Exception:
        return dst if dst.is_file() else None


def _windows_process_image_path(pid: int) -> str | None:
    if os.name != "nt":
        return None
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_uint32(len(buf))
        if ctypes.windll.kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return None
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def reap_stale_probe_process() -> None:
    """Terminate any orphaned previous sing-box-hlprobe.exe recorded in our PID file (exact path check)."""
    if not PROBE_PID_FILE.is_file():
        return
    try:
        raw = PROBE_PID_FILE.read_text(encoding="utf-8").strip()
        pid = int(raw)
        img = _windows_process_image_path(pid)
        if img and Path(img).resolve() == PROBE_EXE_PATH.resolve():
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                capture_output=True,
                timeout=5,
                creationflags=CREATE_NO_WINDOW,
            )
    except Exception:
        pass
    finally:
        try:
            PROBE_PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass


def discover_asset_url(proxy_url: str) -> str | None:
    """Discover the largest static /assets/*.js bundle on ai.huanling.icu for Range download testing."""
    try:
        p = subprocess.run(
            ["curl.exe", "-sS", "--ssl-no-revoke", "--connect-timeout", "5", "--max-time", "10", "-x", proxy_url, AI_ROOT_URL],
            capture_output=True,
            text=True,
            timeout=12,
            creationflags=CREATE_NO_WINDOW,
        )
        if p.returncode != 0:
            return None
        assets = list(dict.fromkeys(re.findall(r'(/assets/[^"\'>\s]+\.js)', p.stdout)))
        best_url = None
        best_size = -1
        for rel in assets[:8]:
            url = "https://ai.huanling.icu" + rel
            h = subprocess.run(
                ["curl.exe", "-sSI", "--ssl-no-revoke", "--connect-timeout", "4", "--max-time", "7", "-x", proxy_url, url],
                capture_output=True,
                text=True,
                timeout=9,
                creationflags=CREATE_NO_WINDOW,
            )
            if h.returncode != 0:
                continue
            m = re.search(r"(?i)content-length:\s*(\d+)", h.stdout)
            sz = int(m.group(1)) if m else 0
            if sz > best_size:
                best_size = sz
                best_url = url
        return best_url if best_size >= 200_000 else (best_url or AI_ROOT_URL)
    except Exception:
        return None


def probe_proxy_bandwidth(
    proxy_url: str,
    payload_file: Path,
    *,
    asset_url: str | None = None,
    timeout_s: int = 8,
) -> dict:
    """Measure real 512 KB upload + 1 MB Range download body throughput through a single proxy URL."""
    res: dict = {"ok": False, "assetUrl": asset_url}
    try:
        p_up = subprocess.run(
            [
                "curl.exe", "-sS", "--ssl-no-revoke", "-o", "NUL",
                "--connect-timeout", "5", "--max-time", str(timeout_s),
                "-x", proxy_url,
                "-X", "POST",
                "-H", "Content-Type: application/octet-stream",
                "--data-binary", f"@{payload_file}",
                "-w", "%{http_code} %{time_appconnect} %{time_total}",
                AI_UPLOAD_URL,
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s + 3,
            creationflags=CREATE_NO_WINDOW,
        )
        parts = p_up.stdout.strip().split()
        if p_up.returncode != 0 or len(parts) != 3 or parts[0] != "401":
            res["error"] = f"upload-failed:rc={p_up.returncode}:{p_up.stdout.strip()}"
            return res
        tls_s, tot_s = float(parts[1]), float(parts[2])
        up_kbs = (UPLOAD_SAMPLE_BYTES / 1024.0) / max(0.03, tot_s - tls_s)
        res["upTlsMs"] = round(tls_s * 1000.0, 1)
        res["upTotalS"] = round(tot_s, 2)
        res["upBodyKBs"] = round(up_kbs, 1)
    except Exception as exc:
        res["error"] = f"upload-exc:{type(exc).__name__}"
        return res

    dl_url = asset_url or discover_asset_url(proxy_url)
    if not dl_url:
        res["error"] = "no-asset-url"
        return res
    res["assetUrl"] = dl_url

    def _run_dl(url: str) -> tuple[int, list[str]]:
        p_dl = subprocess.run(
            [
                "curl.exe", "-sS", "--ssl-no-revoke", "-o", "NUL",
                "--connect-timeout", "5", "--max-time", str(timeout_s),
                "-x", proxy_url,
                "-H", f"Range: bytes=0-{DOWNLOAD_RANGE_BYTES - 1}",
                "-w", "%{http_code} %{time_starttransfer} %{time_total} %{size_download}",
                url,
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s + 3,
            creationflags=CREATE_NO_WINDOW,
        )
        return p_dl.returncode, p_dl.stdout.strip().split()

    try:
        rc, parts = _run_dl(dl_url)
        # If cached asset URL became 404 after Huanling frontend deploy, refresh once
        if rc == 0 and len(parts) == 4 and parts[0] == "404":
            refreshed = discover_asset_url(proxy_url)
            if refreshed and refreshed != dl_url:
                dl_url = refreshed
                res["assetUrl"] = dl_url
                rc, parts = _run_dl(dl_url)
        if rc != 0 or len(parts) != 4 or parts[0] not in ("200", "206"):
            res["error"] = f"download-failed:rc={rc}:{' '.join(parts)}"
            return res
        ttfb_s, tot_s, sz = float(parts[1]), float(parts[2]), int(parts[3])
        if sz < 50_000 and dl_url != AI_ROOT_URL:
            res["error"] = f"download-too-small:{sz}"
            return res
        dl_kbs = (sz / 1024.0) / max(0.02, tot_s - ttfb_s)
        res["dlTtfbMs"] = round(ttfb_s * 1000.0, 1)
        res["dlTotalS"] = round(tot_s, 2)
        res["dlBytes"] = sz
        res["dlBodyKBs"] = round(dl_kbs, 1)
        res["ok"] = True
        return res
    except Exception as exc:
        res["error"] = f"download-exc:{type(exc).__name__}"
        return res


def run_out_of_band_bw_shootout(
    finalist_tags: list[str],
    *,
    cached_asset_url: str | None = None,
) -> tuple[dict[str, dict], str | None, str | None]:
    """Spin up isolated sing-box-hlprobe.exe for finalist_tags and measure real up/down speed sequentially."""
    if not finalist_tags:
        return {}, cached_asset_url, "empty-finalists"
    if not V2RAYN_CONFIG_JSON.is_file():
        return {}, cached_asset_url, "missing-v2rayn-config"
    probe_exe = ensure_probe_binary()
    if probe_exe is None:
        return {}, cached_asset_url, "missing-sing-box-bin"

    try:
        cfg = json.loads(V2RAYN_CONFIG_JSON.read_text(encoding="utf-8"))
        ob_by_tag = {
            o["tag"]: o
            for o in (cfg.get("outbounds") or [])
            if isinstance(o, dict) and o.get("tag") and o.get("type") not in ("selector", "urltest")
        }
        selected_obs = [ob_by_tag[t] for t in finalist_tags if t in ob_by_tag]
        if not selected_obs:
            return {}, cached_asset_url, "no-matching-outbounds"
    except Exception as exc:
        return {}, cached_asset_url, f"read-config-failed:{type(exc).__name__}"

    reap_stale_probe_process()
    ports = allocate_free_ports(len(selected_obs) + 1)
    clash_port, node_ports = ports[0], ports[1:]
    probe_cfg, port_map = build_probe_singbox_config(selected_obs, node_ports, clash_port=clash_port)

    temp_root = Path(r"D:\Temp") if Path(r"D:\Temp").exists() else None
    tmp_dir = Path(tempfile.mkdtemp(prefix="hlprobe-", dir=str(temp_root) if temp_root else None))
    proc = None
    asset_url = cached_asset_url
    results: dict[str, dict] = {}
    try:
        cfg_file = tmp_dir / "probe.json"
        cfg_file.write_text(json.dumps(probe_cfg, ensure_ascii=False), encoding="utf-8")
        payload_file = tmp_dir / "up512k.bin"
        payload_file.write_bytes(os.urandom(UPLOAD_SAMPLE_BYTES))

        proc = subprocess.Popen(
            [str(probe_exe), "run", "-c", str(cfg_file)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
        )
        try:
            PROBE_PID_FILE.write_text(str(proc.pid), encoding="utf-8")
        except Exception:
            pass

        ready = False
        for _ in range(30):
            if proc.poll() is not None:
                err = (proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else "")[:200]
                return {}, asset_url, f"probe-exited:{proc.returncode}:{err}"
            try:
                with NO_PROXY_OPENER.open(f"http://127.0.0.1:{clash_port}/version", timeout=0.4) as r:
                    if r.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.2)
        if not ready:
            return {}, asset_url, "probe-not-ready"

        for ob in selected_obs:
            tag = ob["tag"]
            proxy_url = f"http://127.0.0.1:{port_map[tag]}"
            bw = probe_proxy_bandwidth(proxy_url, payload_file, asset_url=asset_url, timeout_s=8)
            if bw.get("assetUrl"):
                asset_url = bw["assetUrl"]
            results[tag] = bw
        return results, asset_url, None
    except Exception as exc:
        return results, asset_url, f"shootout-exc:{type(exc).__name__}"
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except Exception:
                proc.kill()
        try:
            PROBE_PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        shutil.rmtree(tmp_dir, ignore_errors=True)


def load_state() -> dict:
    try:
        if STATE_JSON.is_file():
            return json.loads(STATE_JSON.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def save_state(state: dict) -> None:
    try:
        LOG_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = STATE_JSON.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, STATE_JSON)
    except Exception:
        pass


def save_telemetry(summary: dict) -> None:
    try:
        LOG_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = LAST_JSON.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, LAST_JSON)

        best = summary.get("best") or {}
        compact = {
            "at": summary.get("at"),
            "v": 2,
            "mode": summary.get("evalMode"),
            "status": summary.get("status"),
            "action": summary.get("action"),
            "reason": summary.get("reason"),
            "before": summary.get("beforeShort"),
            "after": summary.get("afterShort"),
            "bestEst4kS": best.get("est4kS"),
            "bestUpKBs": best.get("upBodyKBs"),
            "bestDlKBs": best.get("dlBodyKBs"),
            "bestAiMed": best.get("aiMed"),
            "healthyCount": summary.get("strictHealthyCount"),
            "elapsedMs": summary.get("elapsedMs"),
        }
        with HISTORY_JSONL.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(compact, ensure_ascii=False, separators=(",", ":")) + "\n")

        lines = HISTORY_JSONL.read_text(encoding="utf-8", errors="replace").splitlines()
        if len(lines) > 2000:
            tmp_h = HISTORY_JSONL.with_suffix(".jsonl.tmp")
            tmp_h.write_text("\n".join(lines[-1500:]) + "\n", encoding="utf-8")
            os.replace(tmp_h, HISTORY_JSONL)
    except Exception:
        pass


def wait_for_clash_api(api_base: str, selector_hint: str, wait_seconds: int) -> tuple[dict | None, str | None]:
    deadline = time.monotonic() + max(0, int(wait_seconds))
    last_err = None
    while True:
        try:
            resp = api_get_json(api_base, "/proxies", timeout=4.0)
            proxies = resp.get("proxies") or {}
            if selector_hint in proxies or any(
                v.get("type") == "Selector" and k.endswith("-proxy-Huanling") for k, v in proxies.items()
            ):
                return resp, None
            last_err = "huanling-selector-not-yet-loaded"
        except Exception as exc:
            last_err = f"{type(exc).__name__}"
        if time.monotonic() >= deadline:
            return None, last_err
        time.sleep(2.0)


def optimize(
    api_base: str,
    selector_hint: str,
    *,
    proxy_url: str = DEFAULT_PROXY,
    force: bool = False,
    force_switch: bool = False,
    force_bw: bool = False,
    wait_api: int = 0,
    dry_run: bool = False,
) -> tuple[int, dict]:
    t0 = time.monotonic()
    now = dt.datetime.now().astimezone()
    summary: dict = {
        "schemaVersion": 2,
        "at": now.isoformat(timespec="seconds"),
        "host": os.environ.get("COMPUTERNAME", ""),
        "status": "unknown",
        "evalMode": "none",
        "action": "none",
        "reason": "",
    }

    if not force and in_maint_window(now):
        summary.update({"status": "skipped", "reason": "maintenance-window", "elapsedMs": int((time.monotonic() - t0) * 1000)})
        save_telemetry(summary)
        return 0, summary

    effective_wait = int(wait_api)
    if effective_wait <= 0:
        up = system_uptime_seconds()
        if up is not None and up < 240.0:
            effective_wait = 60

    proxies_resp, wait_err = wait_for_clash_api(api_base, selector_hint, effective_wait)
    if proxies_resp is None:
        summary.update({
            "status": "skipped",
            "reason": f"clash-api-unavailable:{wait_err}",
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        save_telemetry(summary)
        return 0, summary

    proxies = proxies_resp.get("proxies") or {}
    selector_tag = selector_hint if selector_hint in proxies else None
    if selector_tag is None:
        for k, v in proxies.items():
            if v.get("type") == "Selector" and k.endswith("-proxy-Huanling"):
                selector_tag = k
                break
    if selector_tag is None:
        summary.update({"status": "error", "reason": "huanling-selector-not-found", "elapsedMs": int((time.monotonic() - t0) * 1000)})
        save_telemetry(summary)
        return 1, summary

    sel_obj = proxies[selector_tag]
    auto_tag = f"{selector_tag}-auto"
    if auto_tag not in proxies:
        auto_tag = next((m for m in (sel_obj.get("all") or []) if m.endswith("-auto") and m in proxies), "")

    candidates = list((proxies.get(auto_tag) or {}).get("all") or [])
    if not candidates:
        candidates = [m for m in (sel_obj.get("all") or []) if m != auto_tag]

    current_now = str(sel_obj.get("now") or "")
    summary["selector"] = selector_tag
    summary["autoGroup"] = auto_tag
    summary["candidateCount"] = len(candidates)
    summary["before"] = current_now
    summary["beforeShort"] = short_label(current_now, selector_tag)

    # Stage 1: Full concurrent latency sweep against ai.huanling.icu
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
        stage1_map = dict(zip(candidates, ex.map(lambda n: probe_delay(api_base, n, AI_TEST_URL, 2500), candidates)))

    stage1_ok = sorted([(n, d) for n, d in stage1_map.items() if d is not None], key=lambda kv: kv[1])
    summary["stage1OkCount"] = len(stage1_ok)

    if not stage1_ok:
        switched = False
        if not dry_run and auto_tag and current_now != auto_tag:
            try:
                api_put_json(api_base, f"/proxies/{urllib.parse.quote(selector_tag, safe='')}", {"name": auto_tag})
                switched = True
            except Exception:
                pass
        summary.update({
            "status": "degraded",
            "action": "fallback-auto" if switched else "kept",
            "reason": "no-stage1-survivors",
            "after": auto_tag if switched else current_now,
            "afterShort": short_label(auto_tag if switched else current_now, selector_tag),
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        save_telemetry(summary)
        return 0, summary

    # Stage 2: Region-balanced multi-round latency shortlist
    shortlist: list[str] = []
    region_limits = {"JP": 4, "US": 3, "TW": 3, "HK": 2, "SG": 2, "OTHER": 2}
    region_counts: dict[str, int] = {}
    for n, _ in stage1_ok:
        rb = region_bucket(short_label(n, selector_tag))
        if region_counts.get(rb, 0) < region_limits.get(rb, 2):
            shortlist.append(n)
            region_counts[rb] = region_counts.get(rb, 0) + 1
    for n, _ in stage1_ok[:4]:
        if n not in shortlist:
            shortlist.append(n)
    if current_now in stage1_map and current_now not in shortlist:
        shortlist.append(current_now)

    def probe_shortlist_node(node: str) -> dict:
        ai_vals: list[int] = []
        if stage1_map.get(node) is not None:
            ai_vals.append(stage1_map[node])
        for _ in range(2):
            v = probe_delay(api_base, node, AI_TEST_URL, 2500)
            if v is not None:
                ai_vals.append(v)
        api_v = probe_delay(api_base, node, API_TEST_URL, 2500)
        api_vals = [api_v] if api_v is not None else []

        strict_ok = (len(ai_vals) == 3 and len(api_vals) == 1)
        relaxed_ok = (len(ai_vals) >= 2)
        lat_score = None
        ai_med = ai_min = ai_max = ai_jitter = api_med = None
        if ai_vals:
            ai_med = round(statistics.median(ai_vals), 1)
            ai_min = min(ai_vals)
            ai_max = max(ai_vals)
            ai_jitter = ai_max - ai_min
            api_med = float(api_vals[0]) if api_vals else ai_med
            lat_score = round(ai_med + 0.6 * ai_jitter + 0.15 * api_med, 1)
        return {
            "node": node,
            "short": short_label(node, selector_tag),
            "region": region_bucket(short_label(node, selector_tag)),
            "strictOk": strict_ok,
            "relaxedOk": relaxed_ok,
            "aiSamples": ai_vals,
            "apiSamples": api_vals,
            "aiMed": ai_med,
            "aiMax": ai_max,
            "aiJitter": ai_jitter,
            "apiMed": api_med,
            "latScore": lat_score,
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        evaluated = list(ex.map(probe_shortlist_node, shortlist))

    strict_pool = sorted([e for e in evaluated if e["strictOk"] and e["latScore"] is not None], key=lambda x: x["latScore"])
    relaxed_pool = sorted([e for e in evaluated if e["relaxedOk"] and e["latScore"] is not None], key=lambda x: x["latScore"])
    lat_pool = strict_pool if strict_pool else relaxed_pool
    summary["strictHealthyCount"] = len(strict_pool)
    summary["relaxedHealthyCount"] = len(relaxed_pool)

    if not lat_pool:
        switched = False
        if not dry_run and auto_tag and current_now != auto_tag:
            try:
                api_put_json(api_base, f"/proxies/{urllib.parse.quote(selector_tag, safe='')}", {"name": auto_tag})
                switched = True
            except Exception:
                pass
        summary.update({
            "status": "degraded",
            "action": "fallback-auto" if switched else "kept",
            "reason": "no-healthy-shortlist",
            "after": auto_tag if switched else current_now,
            "afterShort": short_label(auto_tag if switched else current_now, selector_tag),
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        })
        save_telemetry(summary)
        return 0, summary

    state = load_state()
    now_epoch = time.time()
    last_full_bw = float(state.get("lastFullBwEpoch") or 0.0)
    cached_asset = state.get("cachedAssetUrl")
    curr_lat = next((e for e in evaluated if e["node"] == current_now), None)

    need_full_bw = bool(
        force_bw
        or force_switch
        or (now_epoch - last_full_bw) >= FULL_BW_INTERVAL_SECONDS
        or current_now == auto_tag
        or curr_lat is None
        or not curr_lat.get("strictOk")
        or (curr_lat.get("aiMax") or 0) > SPIKE_THRESHOLD_MS
    )

    # Intermediate 5-min tick: quick active-node real bandwidth check via 127.0.0.1:10808
    if not need_full_bw:
        temp_root = Path(r"D:\Temp") if Path(r"D:\Temp").exists() else None
        with tempfile.TemporaryDirectory(prefix="hlact-", dir=str(temp_root) if temp_root else None) as td:
            payload_file = Path(td) / "up512k.bin"
            payload_file.write_bytes(os.urandom(UPLOAD_SAMPLE_BYTES))
            active_bw = probe_proxy_bandwidth(proxy_url, payload_file, asset_url=cached_asset, timeout_s=8)

        if active_bw.get("assetUrl") and active_bw["assetUrl"] != cached_asset:
            state["cachedAssetUrl"] = active_bw["assetUrl"]
            cached_asset = active_bw["assetUrl"]
            save_state(state)

        summary["activeBwProbe"] = active_bw
        if active_bw.get("ok"):
            m = compute_bw_metrics(
                ai_med_ms=float(curr_lat["aiMed"]),
                ai_jitter_ms=float(curr_lat["aiJitter"] or 0.0),
                up_body_kbs=float(active_bw["upBodyKBs"]),
                dl_body_kbs=float(active_bw["dlBodyKBs"]),
            )
            best_known = float(state.get("bestKnownEst4kS") or 0.0)
            degraded = (
                not m["bwHealthy"]
                or m["upBodyKBs"] < ACTIVE_DEGRADE_UP_KBS
                or m["dlBodyKBs"] < ACTIVE_DEGRADE_DL_KBS
                or (best_known > 0.0 and m["est4kS"] > best_known * 1.35 and (m["est4kS"] - best_known) >= 2.0)
            )
            if not degraded:
                summary["evalMode"] = "active-bw-check"
                summary["best"] = {
                    "node": current_now,
                    "short": curr_lat["short"],
                    "region": curr_lat["region"],
                    "aiMed": curr_lat["aiMed"],
                    "aiMax": curr_lat["aiMax"],
                    **m,
                }
                summary.update({
                    "status": "ok",
                    "action": "kept",
                    "reason": "active-bw-healthy",
                    "after": current_now,
                    "afterShort": curr_lat["short"],
                    "elapsedMs": int((time.monotonic() - t0) * 1000),
                })
                save_telemetry(summary)
                return 0, summary
            summary["escalatedReason"] = f"active-degraded:up={m['upBodyKBs']},dl={m['dlBodyKBs']},est4k={m['est4kS']}"
            need_full_bw = True
        else:
            summary["escalatedReason"] = f"active-probe-failed:{active_bw.get('error')}"
            need_full_bw = True

    # Full Stage-3 Out-of-Band Dual-Direction Bandwidth Shootout
    finalists = select_bw_finalists(evaluated, current_now=current_now, max_finalists=8)
    bw_map, new_asset, bw_err = run_out_of_band_bw_shootout(
        [f["node"] for f in finalists],
        cached_asset_url=cached_asset,
    )
    if new_asset:
        state["cachedAssetUrl"] = new_asset

    bw_ranked: list[dict] = []
    for item in finalists:
        bw = bw_map.get(item["node"]) or {}
        if bw.get("ok"):
            metrics = compute_bw_metrics(
                ai_med_ms=float(item["aiMed"]),
                ai_jitter_ms=float(item["aiJitter"] or 0.0),
                up_body_kbs=float(bw["upBodyKBs"]),
                dl_body_kbs=float(bw["dlBodyKBs"]),
            )
            bw_ranked.append({**item, **metrics, "upTotalS": bw.get("upTotalS"), "dlTotalS": bw.get("dlTotalS")})

    if bw_ranked:
        summary["evalMode"] = "bandwidth-shootout"
        bw_ranked = rank_bw_candidates(bw_ranked)
        best = bw_ranked[0]
        curr_bw = next((e for e in bw_ranked if e["node"] == current_now), None)
        summary["top5"] = [
            {
                "short": e["short"],
                "region": e["region"],
                "est4kS": e["est4kS"],
                "bwHealthy": e["bwHealthy"],
                "upBodyKBs": e["upBodyKBs"],
                "dlBodyKBs": e["dlBodyKBs"],
                "aiMed": e["aiMed"],
                "aiSamples": e["aiSamples"],
            }
            for e in bw_ranked[:5]
        ]
        summary["best"] = {
            "node": best["node"],
            "short": best["short"],
            "region": best["region"],
            "est4kS": best["est4kS"],
            "bwHealthy": best["bwHealthy"],
            "upBodyKBs": best["upBodyKBs"],
            "dlBodyKBs": best["dlBodyKBs"],
            "aiMed": best["aiMed"],
            "aiMax": best["aiMax"],
        }
        if curr_bw:
            summary["currentEval"] = {
                "short": curr_bw["short"],
                "bwHealthy": curr_bw["bwHealthy"],
                "est4kS": curr_bw["est4kS"],
                "upBodyKBs": curr_bw["upBodyKBs"],
                "dlBodyKBs": curr_bw["dlBodyKBs"],
                "aiSamples": curr_bw["aiSamples"],
            }
        should_switch, reason = decide_bw_switch(current_now, auto_tag, best, curr_bw, force_switch=force_switch)
        state["lastFullBwEpoch"] = now_epoch
        state["bestKnownEst4kS"] = best["est4kS"]
        save_state(state)
    else:
        # Graceful fallback to Stage-2 latency-only ranking
        summary["evalMode"] = "latency-fallback"
        summary["bwFallbackReason"] = bw_err or "no-bw-survivors"
        best = lat_pool[0]
        summary["top5"] = [
            {"short": e["short"], "region": e["region"], "latScore": e["latScore"], "aiSamples": e["aiSamples"]}
            for e in lat_pool[:5]
        ]
        summary["best"] = {
            "node": best["node"],
            "short": best["short"],
            "region": best["region"],
            "latScore": best["latScore"],
            "aiMed": best["aiMed"],
            "aiMax": best["aiMax"],
        }
        if curr_lat:
            summary["currentEval"] = {
                "short": curr_lat["short"],
                "strictOk": curr_lat["strictOk"],
                "latScore": curr_lat["latScore"],
                "aiSamples": curr_lat["aiSamples"],
            }
        should_switch, reason = decide_latency_switch(current_now, auto_tag, best, curr_lat, force_switch=force_switch)
        save_state(state)

    target_node = best["node"] if should_switch else current_now
    verified_now = current_now
    if should_switch and not dry_run:
        enc_sel = urllib.parse.quote(selector_tag, safe="")
        try:
            api_put_json(api_base, f"/proxies/{enc_sel}", {"name": target_node})
            rb = api_get_json(api_base, f"/proxies/{enc_sel}", timeout=3.0)
            verified_now = str(rb.get("now") or "")
            if verified_now != target_node:
                summary["status"] = "warn"
                reason = f"put-mismatch:{verified_now}"
        except Exception as exc:
            if auto_tag:
                try:
                    api_put_json(api_base, f"/proxies/{enc_sel}", {"name": auto_tag})
                except Exception:
                    pass
            summary.update({
                "status": "error",
                "action": "put-failed",
                "reason": f"{type(exc).__name__}:{exc}",
                "after": current_now,
                "afterShort": short_label(current_now, selector_tag),
                "elapsedMs": int((time.monotonic() - t0) * 1000),
            })
            save_telemetry(summary)
            return 1, summary

    summary.update({
        "status": "ok" if summary.get("status") != "warn" else "warn",
        "action": ("dry-run-would-switch" if dry_run else "switched") if should_switch else "kept",
        "reason": reason,
        "after": verified_now if not dry_run else target_node,
        "afterShort": short_label(verified_now if not dry_run else target_node, selector_tag),
        "elapsedMs": int((time.monotonic() - t0) * 1000),
    })
    save_telemetry(summary)
    return 0, summary


def offline_verify() -> tuple[int, dict]:
    """Run the full v2 Stage 1 -> Stage 2 -> Stage 3 shootout using V2RAYN_CONFIG_JSON without live v2rayN."""
    t0 = time.monotonic()
    cfg = json.loads(V2RAYN_CONFIG_JSON.read_text(encoding="utf-8"))
    hl_obs = [
        o for o in (cfg.get("outbounds") or [])
        if str(o.get("tag", "")).startswith(f"{DEFAULT_SELECTOR}-")
        and o.get("type") not in ("selector", "urltest")
    ]
    probe_exe = ensure_probe_binary()
    if probe_exe is None or not hl_obs:
        return 1, {"status": "error", "reason": "missing-probe-or-outbounds"}

    reap_stale_probe_process()
    ports = allocate_free_ports(len(hl_obs) + 1)
    clash_port, node_ports = ports[0], ports[1:]
    probe_cfg, port_map = build_probe_singbox_config(hl_obs, node_ports, clash_port=clash_port)

    temp_root = Path(r"D:\Temp") if Path(r"D:\Temp").exists() else None
    tmp_dir = Path(tempfile.mkdtemp(prefix="hloffline-", dir=str(temp_root) if temp_root else None))
    proc = None
    try:
        cfg_file = tmp_dir / "offline.json"
        cfg_file.write_text(json.dumps(probe_cfg, ensure_ascii=False), encoding="utf-8")
        payload_file = tmp_dir / "up512k.bin"
        payload_file.write_bytes(os.urandom(UPLOAD_SAMPLE_BYTES))

        proc = subprocess.Popen(
            [str(probe_exe), "run", "-c", str(cfg_file)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
        )
        api_base = f"http://127.0.0.1:{clash_port}"
        for _ in range(30):
            if proc.poll() is not None:
                return 1, {"status": "error", "reason": f"probe-exited:{proc.returncode}"}
            try:
                with NO_PROXY_OPENER.open(f"{api_base}/version", timeout=0.4) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.2)

        tags = [o["tag"] for o in hl_obs]
        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
            s1 = dict(zip(tags, ex.map(lambda n: probe_delay(api_base, n, AI_TEST_URL, 2500), tags)))
        s1_ok = sorted([(n, d) for n, d in s1.items() if d is not None], key=lambda x: x[1])

        shortlist: list[str] = []
        region_limits = {"JP": 4, "US": 3, "TW": 3, "HK": 2, "SG": 2, "OTHER": 2}
        rcount: dict[str, int] = {}
        for n, _ in s1_ok:
            rb = region_bucket(short_label(n, DEFAULT_SELECTOR))
            if rcount.get(rb, 0) < region_limits.get(rb, 2):
                shortlist.append(n)
                rcount[rb] = rcount.get(rb, 0) + 1

        def eval_lat(node: str) -> dict:
            ai_vals = [s1[node]] if s1.get(node) is not None else []
            for _ in range(2):
                v = probe_delay(api_base, node, AI_TEST_URL, 2500)
                if v is not None:
                    ai_vals.append(v)
            api_v = probe_delay(api_base, node, API_TEST_URL, 2500)
            ai_med = round(statistics.median(ai_vals), 1) if ai_vals else None
            ai_jitter = (max(ai_vals) - min(ai_vals)) if ai_vals else None
            api_med = float(api_v) if api_v is not None else ai_med
            lat_score = round(ai_med + 0.6 * ai_jitter + 0.15 * api_med, 1) if ai_med is not None else None
            return {
                "node": node,
                "short": short_label(node, DEFAULT_SELECTOR),
                "region": region_bucket(short_label(node, DEFAULT_SELECTOR)),
                "strictOk": len(ai_vals) == 3 and api_v is not None,
                "relaxedOk": len(ai_vals) >= 2,
                "aiSamples": ai_vals,
                "aiMed": ai_med,
                "aiMax": max(ai_vals) if ai_vals else None,
                "aiJitter": ai_jitter,
                "latScore": lat_score,
            }

        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
            evaluated = list(ex.map(eval_lat, shortlist))

        finalists = select_bw_finalists(evaluated, current_now="", max_finalists=8)
        asset_url = None
        ranked = []
        for item in finalists:
            bw = probe_proxy_bandwidth(f"http://127.0.0.1:{port_map[item['node']]}", payload_file, asset_url=asset_url, timeout_s=8)
            if bw.get("assetUrl"):
                asset_url = bw["assetUrl"]
            if bw.get("ok"):
                m = compute_bw_metrics(
                    ai_med_ms=float(item["aiMed"]),
                    ai_jitter_ms=float(item["aiJitter"] or 0.0),
                    up_body_kbs=float(bw["upBodyKBs"]),
                    dl_body_kbs=float(bw["dlBodyKBs"]),
                )
                ranked.append({
                    "short": item["short"],
                    "region": item["region"],
                    "aiMed": item["aiMed"],
                    "latScore": item["latScore"],
                    **m,
                    "upTotalS": bw.get("upTotalS"),
                    "dlTotalS": bw.get("dlTotalS"),
                })
        ranked = rank_bw_candidates(ranked)
        return 0, {
            "status": "ok",
            "mode": "offline-verify",
            "candidateCount": len(tags),
            "stage1OkCount": len(s1_ok),
            "finalistCount": len(finalists),
            "assetUrl": asset_url,
            "winner": ranked[0] if ranked else None,
            "ranking": ranked,
            "elapsedMs": int((time.monotonic() - t0) * 1000),
        }
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except Exception:
                proc.kill()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Optimize Office v2rayN Huanling selector for maximum real 4K speed.")
    parser.add_argument("--api", default=DEFAULT_API)
    parser.add_argument("--proxy", default=DEFAULT_PROXY)
    parser.add_argument("--selector", default=DEFAULT_SELECTOR)
    parser.add_argument("--force", action="store_true", help="Run even during 01:50-03:35 maintenance window")
    parser.add_argument("--force-switch", action="store_true", help="Ignore hysteresis and switch to #1 immediately")
    parser.add_argument("--force-bw", action="store_true", help="Run full out-of-band bandwidth shootout immediately")
    parser.add_argument("--wait-api", type=int, default=0, help="Wait up to N seconds for Clash API on startup")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--offline-verify", action="store_true", help="Run full v2 pipeline offline against v2rayN config.json")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.offline_verify:
        rc, summary = offline_verify()
    else:
        rc, summary = optimize(
            api_base=args.api,
            selector_hint=args.selector,
            proxy_url=args.proxy,
            force=args.force,
            force_switch=args.force_switch,
            force_bw=args.force_bw,
            wait_api=args.wait_api,
            dry_run=args.dry_run,
        )
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(summary, ensure_ascii=False, separators=(",", ":")))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
