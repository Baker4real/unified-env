#!/usr/bin/env python3
"""Synchronize Home Clash Verge routing rules to Office v2rayN (sing-box).

Reads Home's live Clash Verge rules extension (`rdetOOIsDyU6.yaml`) and script
(`seHJF9HVSxju.js`, for `OPENAI_DOMAINS`/`CLAUDE_DOMAINS`), translates them into
deterministic `[HomeSync]` rules compatible with Office v2rayN's `RoutingItem`
table (`guiNDB.db`) and local `sing-box` `.srs` rule sets, and applies changes
idempotently via Office `V2rayNOps.ps1` with automatic backup, health check,
and rollback on failure.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_PROFILES_DIR = Path(
    os.environ.get("APPDATA", r"C:\Users\WINDOWS\AppData\Roaming")
) / "io.github.clash-verge-rev.clash-verge-rev" / "profiles"
DEFAULT_RULES_YAML = DEFAULT_PROFILES_DIR / "rdetOOIsDyU6.yaml"
DEFAULT_SCRIPT_JS = DEFAULT_PROFILES_DIR / "seHJF9HVSxju.js"
MANAGED_PREFIX = "[HomeSync] "

# Office sing-box local rule_sets verified under D:\v2rayN-windows-64\bin\srss
KNOWN_OFFICE_GEOSITES = frozenset({
    "category-ads-all", "cn", "geolocation-cn", "gfw", "google", "greatfire", "private"
})
KNOWN_OFFICE_GEOIPS = frozenset({
    "cn", "facebook", "fastly", "google", "netflix", "private", "telegram", "twitter"
})


def deterministic_id(label: str) -> str:
    """Stable numeric string ID matching v2rayN's RoutingItem RuleSet Id format."""
    digest = hashlib.sha256(f"homesync-v1:{label}".encode("utf-8")).digest()
    val = int.from_bytes(digest[:8], "big") % (10**18) + 8 * (10**18)
    return str(val)


def extract_js_string_array(js_text: str, const_name: str) -> list[str]:
    m = re.search(rf"const\s+{re.escape(const_name)}\s*=\s*\[(.*?)\];", js_text, re.S)
    if not m:
        return []
    return re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))


def parse_clash_prepend_rules(yaml_text: str) -> list[str]:
    """Parse `prepend:` list items from Clash Verge rules extension YAML without PyYAML."""
    rules: list[str] = []
    in_prepend = False
    for raw_line in yaml_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if re.match(r"^prepend\s*:", line):
            in_prepend = True
            continue
        if in_prepend and re.match(r"^[A-Za-z0-9_-]+\s*:", raw_line):
            in_prepend = False
            continue
        if in_prepend and line.startswith("- "):
            item = line[2:].strip()
            if (item.startswith("'") and item.endswith("'")) or (item.startswith('"') and item.endswith('"')):
                item = item[1:-1]
            if item:
                rules.append(item)
    return rules


def translate_home_rules_to_v2rayn(
    yaml_text: str,
    js_text: str,
    available_geosites: frozenset[str] = KNOWN_OFFICE_GEOSITES,
) -> tuple[list[dict], dict]:
    """Translate Home Clash Verge rules into ordered v2rayN RoutingItem rules.

    Preserves precedence:
      1. Tailscale CGNAT IP-CIDR -> direct
      2. Huanling domains (ai.huanling.icu, huanling.icu) -> dedicated Huanling PolicyGroup (HK/JP/TW/SG/US fastest)
      3. Tailscale control plane & AI / OpenAI / Claude / Leak-check / Ubisoft-auth exceptions -> proxy (OpenAI)
      4. Domestic / UU Remote / Tencent Video / Bilibili / Alipay / Steam CDN / SteamPY / Ubisoft direct -> direct
    """
    clash_rules = parse_clash_prepend_rules(yaml_text)
    openai_domains = extract_js_string_array(js_text, "OPENAI_DOMAINS")
    claude_domains = extract_js_string_array(js_text, "CLAUDE_DOMAINS")

    direct_ips: list[str] = ["100.64.0.0/10", "fd7a:115c:a1e0::/48"]
    huanling_domains: list[str] = []
    proxy_domains: list[str] = []
    direct_domains: list[str] = []
    skipped: list[dict] = []

    def add_unique(target: list[str], value: str) -> None:
        if value not in target:
            target.append(value)

    # First include explicit OpenAI & Claude domains from seHJF9HVSxju.js -> proxy
    for dom in openai_domains + claude_domains:
        add_unique(proxy_domains, f"domain:{dom}")
    # Include Antigravity / Google API domains from seHJF9HVSxju.js -> proxy
    for dom in ("antigravity.google", "googleapis.com", "googleusercontent.com", "accounts.google.com", "gstatic.com"):
        add_unique(proxy_domains, f"domain:{dom}")
    add_unique(proxy_domains, "full:antigravity-hub-auto-updater-974169037036.us-central1.run.app")

    for rule in clash_rules:
        # Handle composite Ubisoft DataDome AND rule cleanly by lifting its domain suffixes to proxy
        if rule.startswith("AND,"):
            if "UplayWebCore.exe" in rule:
                for dm in re.findall(r"\(DOMAIN-SUFFIX,([^)]+)\)", rule):
                    add_unique(proxy_domains, f"domain:{dm.strip()}")
            else:
                skipped.append({"rule": rule, "reason": "composite-process-or-udp-rule-not-needed-in-sysproxy"})
            continue

        parts = [p.strip() for p in rule.split(",")]
        if len(parts) < 3:
            skipped.append({"rule": rule, "reason": "malformed"})
            continue
        kind, payload, target = parts[0].upper(), parts[1], parts[2]
        is_direct = target.upper() == "DIRECT"
        is_reject = target.upper() in ("REJECT", "REJECT-DROP")
        if is_reject:
            skipped.append({"rule": rule, "reason": "reject-rule-skipped"})
            continue

        if kind == "IP-CIDR" or kind == "IP-CIDR6":
            if is_direct:
                add_unique(direct_ips, payload)
            else:
                skipped.append({"rule": rule, "reason": "non-direct-ip-cidr"})
        elif kind == "DOMAIN-SUFFIX":
            entry = f"domain:{payload}"
            if payload.lower() == "huanling.icu" or payload.lower().endswith(".huanling.icu"):
                add_unique(huanling_domains, entry)
            else:
                add_unique(direct_domains if is_direct else proxy_domains, entry)
        elif kind == "DOMAIN":
            entry = f"full:{payload}"
            if payload.lower() == "huanling.icu" or payload.lower().endswith(".huanling.icu"):
                add_unique(huanling_domains, entry)
            else:
                add_unique(direct_domains if is_direct else proxy_domains, entry)
        elif kind == "DOMAIN-REGEX":
            entry = f"regexp:{payload}"
            add_unique(direct_domains if is_direct else proxy_domains, entry)
        elif kind == "GEOSITE":
            if payload in available_geosites:
                entry = f"geosite:{payload}"
                add_unique(direct_domains if is_direct else proxy_domains, entry)
            else:
                skipped.append({"rule": rule, "reason": f"geosite-srs-absent-on-office:{payload}"})
        elif kind == "PROCESS-NAME":
            skipped.append({"rule": rule, "reason": "process-name-skipped-in-sysproxy-mode"})
        else:
            skipped.append({"rule": rule, "reason": f"unsupported-kind:{kind}"})

    # Ensure Huanling & proxy exceptions take precedence over broader direct suffixes
    # Remove any accidental overlap from proxy_domains/direct_domains
    huanling_set = set(huanling_domains)
    proxy_domains = [d for d in proxy_domains if d not in huanling_set]
    proxy_set = set(proxy_domains) | huanling_set
    direct_domains = [d for d in direct_domains if d not in proxy_set]

    v2_rules: list[dict] = [
        {
            "Id": deterministic_id("tailscale-direct-ip"),
            "OutboundTag": "direct",
            "Ip": direct_ips,
            "Enabled": True,
            "Remarks": f"{MANAGED_PREFIX}Tailscale直连IP",
        },
    ]
    if huanling_domains:
        v2_rules.append({
            "Id": deterministic_id("huanling-fastest"),
            "OutboundTag": "Huanling",
            "Domain": huanling_domains,
            "Enabled": True,
            "Remarks": f"{MANAGED_PREFIX}幻灵专属最快出口",
        })
    v2_rules.extend([
        {
            "Id": deterministic_id("proxy-domains"),
            "OutboundTag": "proxy",
            "Domain": proxy_domains,
            "Enabled": True,
            "Remarks": f"{MANAGED_PREFIX}AI与代理例外域名",
        },
        {
            "Id": deterministic_id("direct-domains"),
            "OutboundTag": "direct",
            "Domain": direct_domains,
            "Enabled": True,
            "Remarks": f"{MANAGED_PREFIX}国内与UU直连域名",
        },
    ])

    canonical_hash = hashlib.sha256(
        json.dumps(v2_rules, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    meta = {
        "canonicalSha256": canonical_hash,
        "sourceClashRuleCount": len(clash_rules),
        "directIpCount": len(direct_ips),
        "huanlingDomainCount": len(huanling_domains),
        "proxyDomainCount": len(proxy_domains),
        "directDomainCount": len(direct_domains),
        "skippedCount": len(skipped),
        "skipped": skipped,
    }
    return v2_rules, meta


def merge_rules_preserving_base(existing_rules: list[dict], managed_rules: list[dict]) -> list[dict]:
    """Place managed `[HomeSync]` rules right after top UDP-443 block rule and before base rules."""
    base_rules = [
        r for r in existing_rules
        if not str(r.get("Remarks", "")).startswith(MANAGED_PREFIX)
    ]
    # Keep UDP 443 QUIC block rule at the very top if present
    head: list[dict] = []
    tail: list[dict] = []
    for r in base_rules:
        if r.get("OutboundTag") == "block" and str(r.get("Port", "")) == "443" and str(r.get("Network", "")).lower() == "udp":
            head.append(r)
        else:
            tail.append(r)
    return head + managed_rules + tail


def run_office_python(py_code: str, timeout: int = 90) -> dict:
    tmp_script = Path(r"D:\agents\tmp") / f"office-v2rayn-sync-{os.getpid()}-{int(time.time()*1000)}.py"
    tmp_script.parent.mkdir(parents=True, exist_ok=True)
    tmp_script.write_text(py_code, encoding="utf-8")
    try:
        cmd = [
            "pwsh", "-NoProfile", "-File",
            r"D:\Codex\.codex\scripts\Invoke-RemotePython.ps1",
            "-Target", "office",
            "-PythonScriptPath", str(tmp_script),
            "-IncludeOutput",
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError(f"Invoke-RemotePython failed rc={r.returncode}: {r.stdout} {r.stderr}")
        summary = json.loads(r.stdout.strip().splitlines()[-1])
        if summary.get("status") != "ok" or summary.get("exitCode") != 0:
            raise RuntimeError(f"Remote Python returned non-ok: {summary}")
        return json.loads(summary["output"])
    finally:
        try:
            tmp_script.unlink()
        except OSError:
            pass


def run_office_ps1(ps_code: str, output_path: str, timeout: int = 150) -> dict:
    tmp_script = Path(r"D:\agents\tmp") / f"office-v2rayn-apply-{os.getpid()}-{int(time.time()*1000)}.ps1"
    tmp_script.parent.mkdir(parents=True, exist_ok=True)
    tmp_script.write_text(ps_code, encoding="utf-8")
    try:
        cmd = [
            "pwsh", "-NoProfile", "-File",
            r"D:\Codex\.codex\scripts\Invoke-RemoteStep.ps1",
            "-Target", "office",
            "-WriteOperation",
            "-ScriptPath", str(tmp_script),
            "-OutputPath", output_path,
            "-IncludeOutput",
            "-TimeoutSeconds", str(timeout),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout + 20)
        lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
        summary = json.loads(lines[-1]) if lines else {"status": "failed", "stdout": r.stdout, "stderr": r.stderr}
        if r.returncode != 0 or summary.get("status") != "ok":
            raise RuntimeError(f"Office apply step failed: {summary} stderr={r.stderr}")
        out_lines = [ln.strip() for ln in (summary.get("output") or "").splitlines() if ln.strip()]
        for ln in reversed(out_lines):
            if ln.startswith("HOMESYNC_RESULT_JSON:"):
                return json.loads(ln[len("HOMESYNC_RESULT_JSON:"):])
        for ln in reversed(out_lines):
            if ln.startswith("{") and ln.endswith("}"):
                return json.loads(ln)
        raise RuntimeError(f"Office apply output missing JSON summary: {out_lines[-5:]}")
    finally:
        try:
            tmp_script.unlink()
        except OSError:
            pass


def inspect_office_state() -> dict:
    probe_code = r"""
import hashlib, json, os, sqlite3
db = r"D:\v2rayN-windows-64\guiConfigs\guiNDB.db"
conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
cur = conn.cursor()
cur.execute("SELECT Id, Remarks, RuleSet, RuleNum FROM RoutingItem WHERE IsActive = 1 LIMIT 1")
row = cur.fetchone()
conn.close()
if not row:
    raise RuntimeError("No active RoutingItem in office guiNDB.db")
rid, remarks, ruleset_raw, rulenum = row
rules = json.loads(ruleset_raw) if ruleset_raw else []
managed = [r for r in rules if str(r.get("Remarks", "")).startswith("[HomeSync] ")]
managed_hash = hashlib.sha256(
    json.dumps(managed, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
).hexdigest() if managed else None
srss = sorted(os.listdir(r"D:\v2rayN-windows-64\bin\srss")) if os.path.isdir(r"D:\v2rayN-windows-64\bin\srss") else []
geosites = sorted(x[len("geosite-"):-4] for x in srss if x.startswith("geosite-") and x.endswith(".srs"))
print(json.dumps({
    "hostname": os.environ.get("COMPUTERNAME", ""),
    "routingId": rid,
    "routingRemarks": remarks,
    "totalRules": len(rules),
    "managedCount": len(managed),
    "managedSha256": managed_hash,
    "availableGeosites": geosites,
}, ensure_ascii=False))
""".strip()
    return run_office_python(probe_code)


def apply_to_office(managed_rules: list[dict], expected_sha: str, output_dir: Path) -> dict:
    import base64
    import zlib
    raw_bytes = json.dumps(managed_rules, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    rules_b64 = base64.b64encode(zlib.compress(raw_bytes, 9)).decode("ascii")
    output_dir.mkdir(parents=True, exist_ok=True)
    out_txt = str(output_dir / "office-v2rayn-rules-sync.out.txt")

    ps_code = f"""if ($env:CODEX_REMOTE_EXECUTION_TARGET -ne 'office') {{ throw 'Remote execution context required: office' }}
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
if ($env:COMPUTERNAME -ne 'PC-20250421IVIW') {{ throw "Unexpected office hostname: $($env:COMPUTERNAME)" }}
$backupDir = 'D:\\Codex\\.codex\\backups_state\\office-v2rayn-homesync'
$null = New-Item -ItemType Directory -Force -Path $backupDir
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
. 'D:\\Codex\\.codex\\tools\\office-v2rayn\\V2rayNOps.ps1'
Initialize-Ops -Kind 'homesync-routing'
Enter-OpsLock -WaitSeconds 30
$v2Backup = $null
$dbBak = Join-Path $backupDir "guiNDB-$stamp.db.before"
try {{
    Suspend-FailSafe
    $v2Backup = Backup-V2rayNState -Tag 'homesync-routing'
    Copy-Item -LiteralPath 'D:\\v2rayN-windows-64\\guiConfigs\\guiNDB.db' -Destination $dbBak -Force
    Stop-V2rayN
    $pyUpdate = @'
import base64,hashlib,json,sqlite3,sys,zlib
db=r"D:\\v2rayN-windows-64\\guiConfigs\\guiNDB.db"
managed=json.loads(zlib.decompress(base64.b64decode(sys.argv[1])).decode("utf-8"))
c=sqlite3.connect(db)
r=c.execute("SELECT Id,RuleSet FROM RoutingItem WHERE IsActive=1 LIMIT 1").fetchone()
if not r: raise RuntimeError("No active RoutingItem")
rid,raw=r;ex=json.loads(raw) if raw else []
base=[x for x in ex if not str(x.get("Remarks","")).startswith("[HomeSync] ")]
head=[x for x in base if x.get("OutboundTag")=="block" and str(x.get("Port",""))=="443" and str(x.get("Network","")).lower()=="udp"]
tail=[x for x in base if x not in head]
merged=head+managed+tail
c.execute("UPDATE RoutingItem SET RuleSet=?,RuleNum=? WHERE Id=?",(json.dumps(merged,ensure_ascii=False),len(merged),rid))
c.commit()
ic=c.execute("PRAGMA integrity_check").fetchone()[0]
c.close()
if ic!="ok": raise RuntimeError(ic)
print(json.dumps({{"routingId":rid,"ruleCount":len(merged)}}))
'@
    $pyOut = & 'D:\\Dev\\runtimes\\python\\3.15\\python.exe' -B -X utf8 -c $pyUpdate '{rules_b64}'
    if ($LASTEXITCODE -ne 0) {{ throw "SQLite routing update failed: $pyOut" }}
    $dbRes = $pyOut | ConvertFrom-Json
    Start-V2rayN
    $proxyOk = Test-ProxyHealth -TimeoutSeconds 60
    $socksUp = [bool](Get-NetTCPConnection -State Listen -LocalPort 10808 -ErrorAction SilentlyContinue)
    $clashApiUp = [bool](Get-NetTCPConnection -State Listen -LocalPort 10813 -ErrorAction SilentlyContinue)
    $sbRaw = [IO.File]::ReadAllText('D:\\v2rayN-windows-64\\binConfigs\\config.json', $utf8)
    $hasUuDirect = ($sbRaw -match 'uuyc\\.163\\.com')
    $hasOpenAi = ($sbRaw -match 'openai\\.com')
    $hasHuanlingGroup = ($sbRaw -match 'office-huanling-proxy-Huanling')
    $openaiCode = (& curl.exe -sS --max-time 8 --ssl-no-revoke --proxy 'http://127.0.0.1:10808' --noproxy '' -o NUL -w '%{{http_code}}' 'https://api.openai.com/v1/models' 2>&1) -join ''
    $uuycCode = (& curl.exe -sS --max-time 6 --ssl-no-revoke --proxy 'http://127.0.0.1:10808' --noproxy '' -o NUL -w '%{{http_code}}' 'https://uuyc.163.com/' 2>&1) -join ''
    if (-not $proxyOk -or -not $socksUp -or -not $hasUuDirect -or -not $hasOpenAi -or $openaiCode -eq '403') {{
        Stop-V2rayN; Restore-V2rayNState -Backup $v2Backup; Start-V2rayN
        throw "Post-sync check failed (proxyOk=$proxyOk socks=$socksUp uu=$hasUuDirect openai=$hasOpenAi openaiCode=$openaiCode); rolled back."
    }}
    $rbPath = Join-Path $backupDir "Rollback-$stamp.ps1"
    $rbCode = "if (`$env:CODEX_REMOTE_EXECUTION_TARGET -ne 'office') {{ throw 'Remote execution context required: office' }}`n. 'D:\\Codex\\.codex\\tools\\office-v2rayn\\V2rayNOps.ps1'`nInitialize-Ops -Kind 'homesync-rollback'; Enter-OpsLock -WaitSeconds 30`ntry {{ Suspend-FailSafe; Stop-V2rayN; Copy-Item -LiteralPath '$dbBak' -Destination 'D:\\v2rayN-windows-64\\guiConfigs\\guiNDB.db' -Force; Start-V2rayN }} finally {{ Resume-FailSafe; Exit-OpsLock }}`n[pscustomobject]@{{ status='rolled-back'; restoredFrom='$dbBak' }} | ConvertTo-Json -Compress"
    [IO.File]::WriteAllText($rbPath, $rbCode, $utf8)
    $rbPy = 'import hashlib,json,sqlite3;c=sqlite3.connect(r"file:D:\\v2rayN-windows-64\\guiConfigs\\guiNDB.db?mode=ro",uri=True);rules=json.loads(c.execute("SELECT RuleSet FROM RoutingItem WHERE IsActive=1 LIMIT 1").fetchone()[0]);c.close();m=[x for x in rules if str(x.get("Remarks","")).startswith("[HomeSync] ")];print(json.dumps({{"managedCount":len(m),"managedSha256":hashlib.sha256(json.dumps(m,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest(),"totalRules":len(rules)}}))'
    $verifyObj = (& 'D:\\Dev\\runtimes\\python\\3.15\\python.exe' -B -X utf8 -c $rbPy) | ConvertFrom-Json
    $resJson = [pscustomobject]@{{
        status='applied'; routingId=$dbRes.routingId; totalRules=$verifyObj.totalRules; managedCount=$verifyObj.managedCount;
        managedSha256=$verifyObj.managedSha256; hashMatchesExpected=($verifyObj.managedSha256 -eq '{expected_sha}');
        proxyHealthy=$proxyOk; socks10808Listening=$socksUp; clashApi10813Listening=$clashApiUp;
        singboxHasUuDirect=$hasUuDirect; singboxHasOpenAi=$hasOpenAi; singboxHasHuanlingGroup=$hasHuanlingGroup; openaiApiHttpCode=$openaiCode; uuycHttpCode=$uuycCode;
        backupDb=$dbBak; rollbackScript=$rbPath
    }} | ConvertTo-Json -Compress
    Write-Output ("HOMESYNC_RESULT_JSON:" + $resJson)
}} finally {{ Resume-FailSafe; Exit-OpsLock }}
$global:LASTEXITCODE = 0
"""
    return run_office_ps1(ps_code, out_txt)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync Home Clash Verge routing rules to Office v2rayN.")
    parser.add_argument("--mode", default="check", choices=("check", "apply"))
    parser.add_argument("--rules-yaml", default=str(DEFAULT_RULES_YAML))
    parser.add_argument("--script-js", default=str(DEFAULT_SCRIPT_JS))
    parser.add_argument("--output", help="Write JSON report to this path")
    args = parser.parse_args(argv)

    rules_path = Path(args.rules_yaml)
    script_path = Path(args.script_js)
    if not rules_path.is_file():
        print(f"error: home Clash rules file missing: {rules_path}", file=sys.stderr)
        return 2
    yaml_text = rules_path.read_text(encoding="utf-8")
    js_text = script_path.read_text(encoding="utf-8") if script_path.is_file() else ""

    office_before = inspect_office_state()
    avail_geosites = frozenset(office_before.get("availableGeosites") or KNOWN_OFFICE_GEOSITES)
    managed_rules, meta = translate_home_rules_to_v2rayn(yaml_text, js_text, avail_geosites)
    in_sync = (office_before.get("managedSha256") == meta["canonicalSha256"])

    report = {
        "schema_version": 1,
        "ok": True,
        "mode": args.mode,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "homeSource": {"rulesYaml": str(rules_path), "scriptJs": str(script_path)},
        "translation": meta,
        "officeBefore": office_before,
        "inSyncBefore": in_sync,
        "changed": False,
        "applyResult": None,
    }

    if args.mode == "apply" and not in_sync:
        ev_dir = Path(args.output).parent if args.output else Path(r"D:\agents\run-evidence\office-v2rayn-homesync")
        apply_res = apply_to_office(managed_rules, meta["canonicalSha256"], ev_dir)
        report["applyResult"] = apply_res
        report["changed"] = True
        report["ok"] = bool(
            apply_res.get("status") == "applied"
            and apply_res.get("hashMatchesExpected")
            and apply_res.get("proxyHealthy")
            and apply_res.get("singboxHasUuDirect")
            and apply_res.get("singboxHasOpenAi")
        )
    elif args.mode == "apply" and in_sync:
        report["applyResult"] = {"status": "already-in-sync", "managedSha256": meta["canonicalSha256"]}

    if args.output:
        out_p = Path(args.output)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
