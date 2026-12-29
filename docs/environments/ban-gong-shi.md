---
type: reference
title: 办公室设备环境说明
tags: [设备, 办公室, Windows]
intent: 记录办公室设备的受控环境事实与差异
---

# 办公室设备环境说明

## 设备身份

- 设备标识：`ban-gong-shi`
- Windows 主机名：`PC-20250421IVIW`
- 统一环境仓库：登记为 `D:\agents\projects\统一环境`。该机没有 git（SSH 会话中不在 PATH，
  2026-10-27 复核），这个目录不是 checkout，只放删除工具需要的子树快照（见「远端操作边界」）；
  同步完整仓库属另立任务。2026-08-26 审计确认 `D:\Codex\.codex\docs\agent-guidance\` 已同步在机。
- Codex 受管根：`D:\Codex\.codex`

网络地址、SSH 用户、密钥路径、登录态和凭据属于调用端本地事实，不写入仓库；连接前必须从当前设备的本地配置重新确认。

## 主板与 USB 外设端口

2026-12-04 与 12-07 经受管 SSH 只读探针实测（证据 `D:\agents\run-evidence\office-keyboard-24g-diag-20261204\`、`D:\agents\run-evidence\office-keyboard-stutter-diag-20261207\`）：

- 主板型号：`ASUSTeK PRIME H610M-F D4 R2.0`（Intel USB 3.20 xHCI `PCI\VEN_8086&DEV_7AE0`），系统电源方案「USB 选择性暂停」为禁用（`0x00000000`），交互会话筛选键为关闭（`FilterKeysFlags=126`）。
- `USB\ROOT_HUB30` 物理端口归属：机箱前置面板含 `Port_#0001`/`#0002`（前置 USB 3.2 头伴生通道）与 `Port_#0009`/`#0010`（前置 9-pin `USB_910` 头）；主板后置面板含 `Port_#0003`/`#0004`（后置蓝色 USB 3.2 叠口）与 `Port_#0005`–`#0008`（后置两组黑色 USB 2.0 叠口）。
- 现役无线键鼠：X80 三模机械键盘（蕊源 `ROYUAN`，2.4G 接收器 `USB\VID_3151&PID_4011` 固件 `0x0502`，有线模式 `USB\VID_3151&PID_4015`；板载 `Fn + 左 Win` 切换硬件锁 Win 常亮提示）与 2.4G 无线鼠标（`YICHIP` `USB\VID_3151&PID_3020`）。两枚同厂 `VID_3151` 2.4G 接收器禁紧贴叠插，且键盘接收器插后置口（如 `Port_#0008`）易受金属机箱遮挡致弱信号重传卡顿，宜插前置口或桌面延长座。

## 显示环境

2026-10-10 经受管 office helper 的只读 SSH 探针实测（证据 `D:\agents\run-evidence\office-display-probe\20261010-130705\result.json`，探针发起于家里）：

- 物理显示：NVIDIA GeForce GT 1030（GP108 架构无 NVENC 硬件编码器），搭配 `Intel Core i5-12400F`（无核显），整机无硬件视频编码能力；2026-12-14 核验 `GameViewer\config\streamer\` 仅含 `decoder_codec_capability_cache.json`，作 UU 远程被控端时纯 CPU 软编（作控端支持 4K 硬解）。当前模式 1920×1080 @ 60 Hz；另有 ToDesk、GameViewer 两个虚拟显示适配器，均无活动模式。
- 缩放：交互用户 `AppliedDPI` 为 96（100%），`Win8DpiScaling` 为 0，无按显示器的缩放覆盖。
- 推算可用工作区高度约 1032–1040 DIP（扣除任务栏）。界面尺寸类决策以此为办公室基准；显示器或缩放变更后须重新探测。

## Windows 11 与更新状态

- 2026-07-28 现场升级并复核为 Windows 11 Pro 25H2，版本 `10.0.26200.8875`。
- 2026-07-28 14:58+08:00 的 Windows Update 终扫为 `TotalCount=0`、`SelectedCount=0`；这是时间点快照，后续维护前仍须重新扫描。
- Windows 当前未激活：许可证为 `VOLUME_KMSCLIENT` / `Volume:GVLK`，`LicenseStatus=5`，宽限期为 0。不得把系统表述为已激活；只有现场复核到 `LicenseStatus=1` 才能关闭此待办。
- 升级前系统映像已按用户明确授权永久删除。`wbadmin` 当前找不到任何备份，VHDX 数量为 0；因此这台设备没有可用的升级前系统映像回滚点，后续高风险系统维护前必须重新建立独立恢复保障。

## 磁盘与卷标

- `C:`、`D:`、`E:` 的卷标已分别统一为 `C`、`D`、`E`；三卷均为 NTFS、4096 字节分配单元、GPT Basic 分区且状态为 Healthy。
- `C:` 与 `D:` 位于系统磁盘 0；`E:` 位于磁盘 1，型号 `WDC WD10EZEX-00BBHA0`，序列号 `WD-WCC6Y8HCHV9S`，容量约 1 TB，非启动盘、非系统盘。
- `E:\WindowsImageBackup` 仍有 16,200 字节的 Windows Backup catalog/log 元数据，但没有备份版本或可恢复镜像。不能因为目录存在就把它报告为备份，也不得绕过受管删除入口递归清理。
- 2026-07-09 的 C 盘迁移把 Administrator 的桌面挪到 `D:\Users\Administrator\Desktop`（User Shell Folders 的 `Desktop` 指向它）；C 盘旧桌面里迁走的文件已删除，清空的子目录（如 `扫描文件`）也一并删了，目录本身还在。程序配置里写死旧桌面路径的会静默失效，FTP Utility 的接收目录就是一例（见「复印机扫描到电脑」）。迁移证据在家里 `D:\agents\run-evidence\office-c-migration\office-c-migration-20260709T020901\`。

## Codex 记忆与静默自启动

2026-07-28 16:00+08:00 的当前登录会话复核结果：

- Codex 配置中的 `features.memories`、`memories.generate_memories` 与 `memories.use_memories` 均已启用；现役配置只有一个 `[features]` 和一个 `[memories]` section。2026-12-22 按用户要求在 `[memories]` 补充 `consolidation_model = "ai/gpt-6.3-astra"`（保留 `extract_model` 未设，阶段一抽取继续走免费 ChatGPT `gpt-6-luna`），经 `codex.exe app-server` `config/read` 与 `magpie.exe codex memories` 回读核验，备份留在办公室 `D:\Codex\.codex\tmp\office-codex-403-20261222\before-memories\config.toml`（家里证据 `D:\agents\run-evidence\office-dsh-403-20261222\RESULT.md`）。
- CC Switch 的 `launchOnStartup=true`、`silentStartup=true`，HKCU Run 项存在；进程运行在交互会话中且没有主窗口。
- v2rayN 的 `AutoHideStartup=true`，`Codex Office v2rayN Autostart` 计划任务存在、启用且运行；`127.0.0.1:10808` 正在监听，进程没有主窗口。
- UU 远程的 HKCU Run 项存在，`GameViewerService` 为 `Auto` 且 `Running`；交互进程没有主窗口。
- `sshd` 与 `Tailscale` 服务均为 `Auto` 且 `Running`，TCP 22 正在监听。

CC Switch、v2rayN 和 UU 的托盘进程依赖管理员交互登录；服务在运行不等于登录后托盘进程已就绪。重启验收必须同时检查配置、注册入口、进程、窗口状态与必要监听端口。

## 办公网、v2rayN 与 Tailscale

复查代理自恢复、任务回执或高峰采样，先看[提权看门狗](#提权看门狗)。连接方向、身份和主机校验以 `D:\Codex\.codex\docs\agent-guidance\ssh-mesh.md` 为准。历史部署包里的验收脚本可能写入网卡设置，不能用作只读巡检。

### 办公网

- 当前上游出口是移动政企网（`/23` 办公子网，NAT 非对称型 `MappingVariesByDestIP=false`）；主机物理接入为板载千兆有线网卡（`Realtek PCIe GBE Family Controller`，1 Gbps 802.3），无板载或 USB Wi-Fi / 蓝牙适配器（`netsh wlan` 无接口，`PNPClass=Bluetooth` 零实例）。
- 上游路由器会经 RA 下发不通公网的黑洞 IPv6 前缀及 100% 超时的路由器 IPv6 DNS `fe80::1`；2026-12-08 已在物理网卡「`以太网`」单口解绑 `ms_tcpip6`（保留 `Tailscale` 与回环 `::1` 的 IPv6），消除双栈超时回退与无效 Tailscale IPv6 候选端点。
- 物理网卡已关闭 `EEE`、`AdvancedEEE`、`EnableGreenEthernet`、`GigaLite` 与 `*WakeOnPattern`，保留 `*WakeOnMagicPacket=1`、`S5WakeOnLan=1` 与 `wake_armed` 唤醒能力以兼容 UU 远程开机。IPv4/IPv6 TCP 动态端口已由异常的 `1024–15000` 恢复为 Windows 11 标准 `49152–65535`。
- 对部分境外目标按 IP 在 TLS 阶段重置：TCP 能握手，随后连接被杀。2026-08-22 01:23 直连 `controlplane.tailscale.com` 仍是此模式。
- 同一出口对机场订阅 IP 的封锁会变。2026-08-21 晚 `blogzone.me` 直连 TLS 被杀，2026-08-22 01:23 直连 HTTP 200。把直连偶然通畅写成已经解封，或因此改回直连节点，都会误判。
- 网卡 IPv4 DNS 已固定为 `223.5.5.5`（阿里）与 `1.12.12.12`（腾讯 DNSPod），并已注册启用 Windows 11 原生 DoH（`AutoUpgrade=True, AllowFallbackToUdp=True`）；`C:\Windows\System32\drivers\etc\hosts` 已补齐 `NETWORK SERVICE` 与 `LOCAL SERVICE` 显式只读权限。
- Windows 防火墙 `Domain`、`Private`、`Public` 三层均已启用（默认入站 `Block`），入站放行受管规则：`Codex-OpenSSH-Tailscale-In-TCP`（仅 `100.64.0.0/10` -> TCP 22）、`Codex-Tailscale-ICMPv4-In`（仅 `100.64.0.0/10` ICMPv4）、`Tailscale-Process`（`tailscaled.exe` UDP 直连打洞）、`Codex-KMFtp-Copier-In-TCP`（仅本机打印队列读取的 `<复印机端口 IP>` -> `KMFtp.exe` TCP），以及 2026-12-14 新增的 8 条 `Codex-UU-*` 规则（放行 `GameViewer.exe`/`GameViewerServer.exe` 全配置入站 TCP/UDP，并双向阻止其访问 Tailscale `100.64.0.0/10` 与 `fd7a:115c:a1e0::/48` 防借道 `Tailscale-In` 走海外 DERP；证据 `D:\agents\run-evidence\uu-remote-network-fix-20261214\RESULT.md`）；`C:\ProgramData\ssh\sshd_config` 已设置 `PasswordAuthentication no`。`NcdAutoSetup\Private\AutoSetup` 已设为 `0` 以抑制办公网 WSD 打印机自动泛滥安装。
- 2026-12-14 09:30–10:30 高峰采样已完成（`status=complete`, 12/12 窗）：`09:54` 网关峰值 `241 ms`、`09:59` 网关与公共 DNS 同步丢包 `16.7%`（10/12）、`10:24` 出口丢包 `16.7%`、全窗 TCP 重传 `39/2416`（`1.61%`），`10:39` 与 `11:24` 触发两次看门狗自动恢复 v2rayN。非高峰跨网直连家里/自习室实测 `13–18 ms`（湖北移动↔湖北电信省内互联，未绕省外）。
- 在这台机器上用 Windows curl 测境外站须加 `--ssl-no-revoke`，否则 `CRYPT_E_REVOCATION_OFFLINE` 会看起来像连不上。

### v2rayN

- 安装根是 `D:\v2rayN-windows-64\`：`v2rayN.exe` 在该根下，配置在 `guiConfigs\`，核心在 `bin\xray\` 与 `bin\sing_box\`。不要按嵌套路径 `v2rayN-windows-64\v2rayN-windows-64` 查找。
- 2026-10-19 23:17：v2rayN `7.25.6`（同晚由 `7.24.9` 升级），Xray `26.10.10`，sing-box `1.14.3`。`7.25.6` 生成的 sing-box DNS 规则要求 sing-box ≥ 1.14；反过来 `7.24.9` 配 1.14 不保证可用。
- 2026-10-19 时激活条目是策略组 `OpenAI`（IndexId `office-openai`，sing-box urltest，`MultipleLoad=0` 最低延迟），`127.0.0.1:10808` 与 Clash API `127.0.0.1:10813` 由 sing-box 监听，v2rayN 与 sing-box 在交互会话 1。2026-11-13 激活的已是 xray 的 `办公室 - 自动最低延迟`，见本节末条。
- OpenAI 组按备注正则从新界订阅选成员，正则在 `D:\Codex\.codex\tools\office-v2rayn\openai-filter.txt`：排除香港（保留“香港中转”到其他地区的线路）、澳门、中国大陆、俄罗斯、白俄、伊朗、朝鲜、叙利亚、古巴、委内瑞拉，以及 IPv6、剩余/到期/订阅更新、故障、“将在…恢复”条目。2026-10-19 结果：120 条中 72 条入组（AnyTLS 19、Trojan 11、VLESS 42），选中 `China Taiwan B02`，`chatgpt.com/cdn-cgi/trace` 为 `loc=TW`。
- 探测间隔由 v2rayN 写死：sing-box urltest 用默认 3 分钟、50 ms 容差、`www.gstatic.com/generate_204`（Xray leastPing 同为 3 分钟）。改成 5 分钟只能改 v2rayN 本身。
- 2026-10-19 23:17 的一轮探测：72 个成员中 64 个有成功延迟，最快约 148 ms，8 个没有成功记录。其中包括非 `*.nwncd.com` 的直连节点，所以“激活节点必须是香港/台湾中转”已不是当前事实。出口封锁会变，改由分组自动择优，不再手工固定节点。
- 这台电脑使用有线网，物理接口没有可用公网 IPv6；OpenAI 组排除 IPv6-only 节点。
- 订阅 `新界`（SubItem Id `5419959239927671091`，原名 `import_sub`）指向 `6691fe61.neworld.digital`，完整链接只存 v2rayN 数据库。原 `blogzone.me` 链接约自 10-10 起返回 404，此后节点列表一直没刷新。`AutoUpdateInterval=1440`，另由 03:00 任务强制刷新；订阅更新不会删除 `IsSub=0` 的策略组。
- 策略组 `办公室 - 自动最低延迟`（`office-auto-lowest-latency`，Xray，2026-10-12 建）：2026-10-19 改造时未激活、未改；2026-11-13 回读时它是激活条目，见本节末条。
- 计划任务 `Codex Office v2rayN Autostart`：Highest + Interactive，启动 `D:\v2rayN-windows-64\v2rayN.exe`。进程不退出时 `LastTaskResult=267009`（`SCHED_S_TASK_RUNNING`）表示任务仍在跑，不是失败。维护脚本都经它重启 v2rayN。
- 2026-10-19 23:17 经 socks `10808`：google HTTP 204；`api.openai.com/v1/models` 未带 key 时返回 401，说明可达，且没有出现地区拒绝。
- v2rayN 日志里成组出现的 `open connection to <本机以太网 IP>:443 using outbound/direct ... actively refused` 是无害噪声。2026-10-20 抓到的来源是腾讯视频的 `hardwarecheck.exe`：它经 10808 的 SOCKS 去连本机自己的以太网 IP（DHCP 分配，会变）的 443 端口，本机没有监听，所以被拒。它自己走 SOCKS，不受系统代理的局域网例外约束。不用为此改路由；嫌吵就关掉腾讯视频的后台服务。证据在家里 `D:\agents\run-evidence\office-v2rayn-openai\20261020-local-ip-443-refused\`。
- 2026-11-13 只读回读，激活条目曾变为 `office-auto-lowest-latency`（xray 核心，无 10813 Clash API，证据 `D:\agents\run-evidence\office-dsh-image-eof-20261113\`）。2026-12-08 检测发现该组自动选中香港落地（`loc=HK`）致 `api.openai.com` 返回 403 且漏掉 60 个 AnyTLS 节点，已于同日切回 `OpenAI`（`office-openai`，sing-box `1.14.4` urltest，155 条订阅中 86 条入组，`127.0.0.1:10808` 与 Clash API `127.0.0.1:10813` 监听，选中 `China Taiwan A01`，`loc=TW`，`api.openai.com/v1/models` 恢复 401），并将 `RoutingBasicItem.DomainStrategy` 设为 `IPIfNonMatch`、`Inbound.RouteOnly` 设为 `true`、`SystemProxyExceptions` 补齐 `100.*;*.ts.net;[::1]`。

### v2rayN 定时维护（2026-10-19 起）

- 脚本在 `D:\Codex\.codex\tools\office-v2rayn\`：`V2rayNOps.ps1`（公共函数）、`v2rayn_db.py`（SQLite 与配置读写，不输出订阅链接）、`Update-V2rayN.ps1`、`Update-V2rayNSubscription.ps1`、`Enable-OpenAIGroup.ps1`（一次性启用 OpenAI 组，可重跑）和 `openai-filter.txt`。三个任务都是 Administrator、Interactive、Highest：只在管理员已登录时运行，与 v2rayN 同会话。
- `Codex Office v2rayN Daily Update` 每天 02:00 运行。它查询 GitHub 最新稳定版，按发布摘要校验 `v2rayN-windows-64.zip` 的 SHA-256。和 AmazTool 一样，已存在的 `bin` 文件保持不动；例外是安装包自带的 xray 或 sing-box 比现有版本新时，整个对应核心目录会被替换。安装后检查 10808 代理，失败则回滚程序文件和配置。首次运行在 2026-10-19 23:09–23:10，从 7.24.9 升到 7.25.6，停机约 11 秒。2026-10-20 02:00 第一次无人值守运行：已是最新版，没有安装，约 2 秒结束，`LastTaskResult=0`。
- `Codex Office v2rayN Subscription Refresh` 每天 03:00 运行。它把新界订阅的 `UpdateTime` 置 0，由 v2rayN 自己的每分钟调度执行更新；成功后 v2rayN 会重载核心。代理检查不通过时，恢复更新前的数据库与配置。2026-10-19 23:15 试跑成功：仍为 120 条、72 个成员，`LastTaskResult=0`。2026-10-20 03:00 第一次无人值守运行成功：仍为 120 条，核心配置重写并重载，前后代理检查都通过。OpenAI 组随订阅变为 71 个成员，少掉的 `Japan D01` 被订阅标成“将在 10-25 恢复”，按正则排除。
- 维护期间会暂停 `Codex Office Proxy FailSafe`，避免它在 10808 短暂断开时清掉系统代理；结束后再恢复。三个脚本共用 `D:\Codex\.codex\cache\office-v2rayn-update\maint.lock` 互斥。加锁靠持有文件句柄，文件会一直留着，文件存在不代表锁被占用。
- 日志与每类任务的最新摘要（`*-last.json`）在 `D:\agents\run-evidence\office-v2rayn-maint\`，超过 90 天的日志会被删除。下载包和回滚备份在 `D:\Codex\.codex\cache\office-v2rayn-update\`，程序备份保留 2 份，订阅更新前的数据库备份保留 7 份。

### 2026-10-19 断线根因

- 14:38:50 v2rayN 日志记录“运行 Core 失败”：核心进程启动后 100 ms 内就退出了。v2rayN 不会自动重试，核心一直停到 22:24 用户手动切换节点。期间 15:28 本机连 10808 被拒，Tailscale 约从 14:41 起离线。
- 推断（未证实）：当时选中的条目走 sing-box，而 sing-box 1.14.0 不接受 v2rayN 7.24.9 生成的配置。失败配置已被覆盖，无法回看。升级到 7.25.6 + sing-box 1.14.3 后不再是这种组合。

### Tailscale 对本机代理的依赖

- 2026-12-29 起，Tailscale 服务 `HKLM\SYSTEM\CurrentControlSet\Services\Tailscale` 的 `Environment` 已由 `v2rayN`（`10808`）解耦切换为独立 Session 0 代理 `HTTPS_PROXY=socks5://127.0.0.1:10818` 与 `HTTP_PROXY=socks5://127.0.0.1:10818`。该代理为 `D:\SysTools\office-tailscale-proxy\sing-box-ts.exe`（改名隔离副本，与会话 1 `v2rayN` 的 `10808`/`10813` 及日更/幻灵选路脚本零冲突），由 `NT AUTHORITY\SYSTEM` 计划任务 `Codex Office Tailscale Unattended Guard`（`AtStartup +5s`、`AtLogon`、每 5 分钟）运行 `D:\SysTools\office-tailscale-proxy\sync_tailscale_proxy.py` 维护，并自动从 `D:\v2rayN-windows-64\binConfigs\config.json` 同步经 `sing-box-ts check` 校验的精简配置；运行回执见 `D:\agents\run-evidence\office-tailscale-proxy\latest.json`，回滚基线位于 `D:\Codex\.codex\backups_state\office-tailscale-proxy-20261229\`。
- 即使意外断电重启停在 Windows 锁屏界面（无交互登录、`v2rayN` 未启动），开机约 17 秒后 `10818` 仍会自动拉起并令 Tailscale 控制面与 `sshd` 恢复在线；若 Tailscale 控制面掉线，优先核对 `127.0.0.1:10818`、`latest.json` 与 `Codex Office Tailscale Unattended Guard` 任务，而非仅查 `v2rayN` `10808`。

### 提权看门狗

从本仓库根经受管入口只读核对，指定本次独立的本地证据文件。外层 `status=ok` 仅证明读取成功，还要检查内层 `status`、`lastProbe` 与 `peak.status`。

```powershell
$out = "D:/agents/run-evidence/office-network-check/$([guid]::NewGuid())/health.out.txt"
$run = & D:/Codex/.codex/scripts/Invoke-RemoteStep.ps1 -Target office -ScriptPath ./scripts/Get-OfficeNetworkHealth.ps1 -OutputPath $out -IncludeOutput | ConvertFrom-Json
if ($run.status -ne "ok" -or $run.outputTruncated) { throw "Office read failed" }
$run.output | ConvertFrom-Json
```

- `Codex Office Proxy FailSafe` 在管理员已登录时每 5 分钟运行一次。`Ensure-ProxyFailSafe.ps1` 先检查联网，再按本机代理是否监听维护 Machine 代理变量和 WinInet 例外，未监听时清掉指向本机代理的失效设置。`healthy` 只表示最近一轮代理探测成功；退出码为零、旧回执或仅端口在听均不足以证明当前联网。
- 自 2026-12-12 起，两个代理站点都无 HTTP 响应且国内直连正常，须连续三轮才考虑恢复。持有维护锁后再次核验网络、会话与进程身份，通过原自启任务恢复并复查。每 24 小时最多两次，间隔至少 30 分钟。01:50 至 03:35 跳过主动检查，旧回执可能显示 `stale`。手动停用前先在办公室 `D:\agents\run-evidence\office-guard-1212\` 放置 `pause` 标记，保留原有变量清理。
- 2026-12-14 09:30 至 10:30（东八区）为一次性高峰采样，须保持已登录、不休眠。`pending` / `collecting` 表示未开始 / 进行中；结束后按 12 个不同的五分钟时段判定 `complete`、`partial` 或 `missing`。`complete` 只说明覆盖完整。分开看 `missed`（Ping 未响应数）和 `webFailures`（任一网页结果异常的时段数）；TCP 重传参考值用 `tcpResent / tcpSent`，发送数为零时不计算。
- 部署及回滚证据：家里 `D:\agents\run-evidence\office-health-20261212-1828\RESULT.md`。原任务手动及自然触发均通过，故障恢复仅做过隔离模拟。办公室 `office-v2rayn\health-1212\Rollback.ps1` 无参数仅校验回退条件，实际回退须另获授权。

### 回滚材料（办公室本机）

- 2026-08-22 01:23 仍在：`D:\v2rayN-windows-64\guiConfigs\guiNConfig.json.bak-uu`、`guiNDB.db.bak-uu`。
- 2026-10-19 23:17 列目录确认：`D:\Codex\.codex\tools\office-v2rayn\Ensure-ProxyFailSafe.ps1.bak-uu`。
- 2026-10-19 改造前的配置与数据库：`D:\v2rayN-windows-64\guiConfigs\backup-openai-20261019-225135\`（`integrity_check=ok`，含旧订阅链接，只留本机）。启用 OpenAI 组前的状态：`D:\Codex\.codex\cache\office-v2rayn-update\openai-20261019-231214-guiNDB.db` 与同名 `guiNConfig.json`。7.24.9 程序文件：同目录 `app-backup-7.24.9-20261019-230949.zip`。`openai-*` 文件不会被脚本自动清理；程序备份 zip 再经过两次程序更新后会被轮换掉。
- 回滚 OpenAI 组：先停 v2rayN 及其核心，确认 10808 已释放，有 `guiNDB.db-journal` 先移开；再把 `openai-20261019-231214-guiNDB.db`、`openai-20261019-231214-guiNConfig.json` 分别拷回为 `guiConfigs\guiNDB.db`、`guiConfigs\guiNConfig.json`，最后启动 Autostart 任务。

### 办公室 mesh 不通时

| 触发 | 先做 | 仍失败 |
|---|---|---|
| 10808 未监听，或客户端、核心不在 | 检查登录状态、维护窗口、暂停标记及最近恢复结果 | 正式连接不可用时按 ssh-mesh 的救援边界处理 |
| Tailscale 在线但 SSH 失败 | 复核 sshd 与 TCP 22 | 同上 |
| 10808 在听但代理不通 | sing-box 核心时看 Clash API `127.0.0.1:10813` 中 `proxy-auto` 的当前选择与成员延迟（2026-11-13 在跑的 xray 没开这个端口，见「v2rayN」末条）；再看 `office-v2rayn-maint\*-last.json` | 中转入口会轮换；全面超时先等几分钟再改配置 |
| 02:00/03:00 任务后不通 | 读 `app-update-last.json` / `sub-update-last.json` 的 `result` 与日志；脚本失败时会自动回滚 | 用上一节的回滚材料手工恢复 |

## 计划任务隐藏启动（2026-10-22）

- 起因：控制台入口审计（本仓 `managed/host-diagnostics/Get-ConsoleLaunchAudit.ps1`）报出 4 个 Codex 任务以 Interactive 方式直接启动 `C:\Program Files\PowerShell\7\pwsh.exe`，只靠 `-WindowStyle Hidden` 隐藏：`Codex Office Proxy FailSafe`（每 5 分钟）、`Codex Office v2rayN Daily Update`（02:00）、`Codex Office v2rayN Subscription Refresh`（03:00）、`Codex Office Win11 Upgrade Stage`（没有触发器）。管理员 10-14 起一直登录在控制台会话。
- 处置：4 个任务的 Command/Arguments 改为 `D:\Codex\tools\python314-official\pythonw.exe -I -S -B -X utf8 "D:\Codex\.codex\hooks\lib\hidden-console-launcher.py" "C:\Program Files\PowerShell\7\pwsh.exe" <原参数>`，与家里、自习室同一套隐藏启动方式，退出码照常回传。工作目录、触发器、主体和其余 XML 与改前逐字相同。启动器是本次新部署的，与本仓 `managed/codex-hooks/hooks/lib/hidden-console-launcher.py`（c4a5007）字节一致。维护脚本暂停 FailSafe 用的是 `Disable-ScheduledTask`/`Enable-ScheduledTask`，不会改回启动方式。
- 权限：`D:\Codex` 整棵树（含 `tools\python314-official`、`.codex\tools\office-v2rayn` 和新建的 `.codex\hooks\lib`）继承 Authenticated Users 的修改权限，本机除 Administrator 外还有两个启用的 Codex 沙箱普通账户。这是原有状况：以最高权限运行的 02:00/03:00 任务本来就从这棵树加载脚本，加上 pythonw 后，可被改写的位置没有超出这棵树。本次未改 ACL。
- 验收（17:25–17:36，窗口监视器经 `conhost --headless` 在控制台会话 1 里隐藏运行）：
  - 17:34:24 FailSafe 按新启动方式到点运行，结果 `0x0`。
  - 临时探针任务与 02:00/03:00 任务同形（Highest、带工作目录），经启动器启动 pwsh：任务结果 `0x7`，即脚本的 `exit 7` 原样回传；子进程已提权、在会话 1、工作目录正确，`GetConsoleWindow()` 为 0，根本没有控制台窗口。
  - 审计复跑为 clean，4 个任务都判为 hidden。临时任务已删除。
  - 监视器全程没有记到新的控制台窗口，也没有新的 WindowsTerminal/OpenConsole 进程，改前 17:29:24 那次 FailSafe 运行也一样，所以没有观察到改前的窗口。该机当时没有运行 WindowsTerminal，推断控制台由 conhost 承接，`-WindowStyle Hidden` 至多留下短于一次轮询（120 ms）的闪烁。带对照的 `Watch-ConsoleWindows.ps1` 复验没有跑，它的对照任务会在桌面上闪约 2.5 秒。
  - `Win11 Upgrade Stage` 没有触发器，本次未运行。
- 首次定时运行（2026-10-23）：两个维护任务都按新启动方式到点运行。`Codex Office v2rayN Daily Update` 02:00:01 运行，`LastTaskResult=0`；`app-update-last.json` 02:00:03 写入，结果 `up-to-date`（已是 7.25.6，没有安装）。`Codex Office v2rayN Subscription Refresh` 03:00:01 运行，`LastTaskResult=0`；`sub-update-last.json` 03:00:45 写入，结果 `updated`，前后代理检查都通过。这次只核对了任务结果和摘要，是否闪窗未观察。
- 回滚：该机 `D:\Codex\.codex\tmp\console-hidden-20261022\rollback.ps1 -Stage D:\Codex\.codex\tmp\console-hidden-20261022`，不带 `-Apply` 只演练（已演练，退出码 0）；改前 XML 与回执在同目录 `backup\`。回滚后启动器文件保留。
- 非 Codex 的 `Minmin Countdown` 同样直接启动 pwsh，只报告，未改。
- 证据：家里 `D:\agents\run-evidence\office-console-hidden-20261022\`。

## 复印机扫描到电脑（FTP Utility）

2026-10-26 至 27 从家里经正式 SSH 排查并修复，证据在家里 `D:\agents\run-evidence\office-printer-diag\20261026\` 与 `20261027\`。

- 复印机是柯尼卡美能达 bizhub C226，本机打印队列 `KONICA MINOLTA C266SeriesPCL` 走 LPR（队列名 `print`），复印机地址从该队列的打印机端口现场读。打印一直正常，坏的是扫描到电脑。
- 扫描到电脑靠 FTP Utility（`C:\Program Files (x86)\KONICA MINOLTA\FTP Utility\`）：`KMFtp.exe` 是匿名 FTP 接收端，监听 21 端口，被动端口 1098；`KMFTPUI.exe` 是设置窗口。它不支持 DELE，测试上传的文件只能在本机挪走。
- 接收目录是 `HKEY_USERS\<Administrator SID>\Software\KONICA MINOLTA\KMFTP` 的 `RootFolder`，现为 `D:\Users\Administrator\Desktop\扫描文件`。7-09 迁移删掉了 C 盘的 `扫描文件` 目录，它却一直指着那里，直到 10-26 才改正。改值的写法见 `ssh-mesh.md`「远端脚本的写法」；改前的值和回滚方法见家里 `D:\agents\run-evidence\office-printer-diag\20261026\fix-kmftp.out.txt` 的 `rollback` 字段。
- `KMFtp.exe` 必须跑在 Administrator 的交互会话里。公共启动文件夹的 `FTP Utility.lnk` 负责登录自启（StartupApproved 为启用），桌面另有同名快捷方式供现场手动启动。本机没配自动登录，重启后要有人登录才会接收：10-26 23:04 重启、10-27 00:14 登录后，它 00:15:43 自启并监听 21。从家里远程启动用 `ssh-mesh.md` 的临时计划任务做法。
- 核对扫描是否到达：除了列接收目录，还要看 `D:\$Recycle.Bin\<SID>\` 的 `$I` 记录（原路径与删除时间）和 Administrator「最近使用」里的 `SKM_*.pdf.lnk`。10-27 的测试件 08:36:58 收到，现场 08:37:08 打开，08:37:24 连同两个三月的旧 PDF 一起删进了回收站；只看目录会误报“没收到”。
- 2026-12-12 确认电脑仍用 DHCP。当前租约不能证明服务器已保留地址；由网管确认绑定，续租后核对地址并试扫。申请材料仅保留在本地，不在电脑上强设静态地址。

## Magpie 与 DeepSeek Harness

2026-11-13 从家里经正式 SSH 安装并验收，证据在家里 `D:\agents\run-evidence\office-dsh-magpie-image-20261113\`。

- Magpie 是便携版，在 `D:\Apps\Magpie`，网关 `http://127.0.0.1:3425`。该目录仅有 `magpie.exe`、无 `magpie.com`（Python/Node 子进程捕获 stdout 须直接调 `D:\Apps\Magpie\magpie.exe`）。远端安装与更新走受管入口，说明见 [RemoteMagpiePortable.md](../../managed/host-diagnostics/RemoteMagpiePortable.md)，历次运行证据在家里 `D:\agents\run-evidence\remote-magpie-portable\`。
- DeepSeek Harness 静默装在 `D:\Apps\DeepSeek Harness`（`/S /D=`），卸载项、桌面与开始菜单快捷方式都指向这里；2026-12-17 已由 `0.2.2-rc.2`（`nightly`）原地升级至 `0.3.0-rc.4`（`stable` 通道），自动在 desktop profile 补入 `@deepseek-ai/dsh-desktop-host`。desktop profile 的 pnpm `storeDir` 是 `D:/Codex/.codex/cache/pnpm-store`。初装默认模型经 `magpie dsh` 设为 `magpie/ai/gpt-6-astra`（现役默认模型见下节）。
- DSH 扩展插件（as of 2026-12-17）均为本地 `link:` bundle：生图工作台 `dsh-gpt-image-playground` 指向独立发布目录 `D:\Codex\tools\dsh-workbench\releases\0.2.13-web-0.10.3`（适配器 `0.2.13` + Web `v0.10.3`，取代初装 npm `0.2.8`）；独立网关 `dsh-gpt-image-playground-magpie` 位于 `D:\agents\projects\dsh-plugins\` 下，已更新为 `0.2.4`（`ca6f9e3`）zip 快照，来源记在同目录 `OFFICE-SNAPSHOT.json`；跨机更新见该项目 `AGENTS.md`。
- DSH 的 GUI 要跑在 Administrator 的交互会话里，从家里拉起见 `ssh-mesh.md`「远端脚本的写法」里的受管入口。
- Magpie 登录自启：2026-11-13 16:26 用 `magpie autostart on` 开启，写在 Administrator 的 HKCU Run：`magpie = "D:\Apps\Magpie\magpie.exe" tray`，登录时只开托盘。此前没配任何自启（Run 键、启动文件夹和计划任务里都没有）：当天 11:49–11:57 Windows 更新关机又重启后 Magpie 没起来，16:00 生图工作台的任务一提交就失败，路由回 502 `connect ECONNREFUSED 127.0.0.1:3425`。16:25 从家里拉起后，网关和生图路由的 `/v1/models` 都回 200（没有真实出图）。下次登录能否自启尚未实测。排查方法见知识库「DeepSeek Harness 生图工作台接入 Magpie」的「现象：任务卡 00:00 就显示失败」。
- Magpie 自更新原地替换 `D:\Apps\Magpie\magpie.exe`，旧版留作 `magpie.exe.old`。11-13 10:46 换成 0.1.3967 后，旧进程 0.1.3610 没有重启进新版，一直跑到 11:49 关机（原因没查）。所以 `magpie --version` 报的是磁盘上 exe 的版本，正在跑的版本看 `D:\Apps\Magpie\data\logs\app.log` 最后一条 `started` 行。
- 机器级 `HTTP(S)_PROXY` 指向 10808（FailSafe 任务写入，见上文），Magpie 访问幻灵应当按它走 v2rayN（推断：家里 Magpie 的同类报错里直接出现本地代理端口；办公室没抓到在用的连接）。2026-11-13 18:06 生图工作台一次改图请求等了 57 秒后连接断开，卡片显示 `Post "https://ai.huanling.icu/images/edits": unexpected EOF`，18:08 重试成功。断在代理还是幻灵一侧没定下来，排查方法见知识库「DeepSeek Harness 生图工作台接入 Magpie」的「现象：等了几十秒后报 unexpected EOF」。

### 模型勾选与验收

2026-12-12，办公室 desktop 的默认模型是 `magpie-responses` 下的 `ai/gpt-6.3-astra`，推理档位 `high`。[两次回读之一](<D:/agents/run-evidence/replicator/office-astra63-20261212T1641/retro-first.out.txt>)与[第二次回读](<D:/agents/run-evidence/replicator/office-astra63-20261212T1641/retro-second.out.txt>)覆盖配置和本机网关，未新建会话或发起推理。

**只读核对**：从仓库根经已部署的 `Invoke-RemoteStep.ps1 -Target office` 调用[探针](../../managed/host-diagnostics/Get-OfficeDshModel.ps1)，每次指定不同的 D 盘证据路径。探针读取 desktop 配置和 `127.0.0.1:3425/v1/models` 的 `ai/` 组。下例的设备、模型和档位按本次任务核实后传入，`$dir` 为当次新建的证据目录。

```powershell
$samples = foreach ($i in 1, 2) {
    $run = & 'D:/Codex/.codex/scripts/Invoke-RemoteStep.ps1' -Target office -IncludeOutput `
        -ScriptPath './managed/host-diagnostics/Get-OfficeDshModel.ps1' -OutputPath "$dir/read-$i.out.txt" | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or $run.status -ne 'ok' -or $run.outputTruncated) { throw '回读不完整' }
    $run.output | ConvertFrom-Json
}
& ./managed/host-diagnostics/Confirm-OfficeDshModel.ps1 -Snapshots $samples `
    -ExpectedComputer $computer -ExpectedModel $model -ExpectedEffort $effort
```

**获准变更时**：`magpie provider models ai` 会向供应商重新取列表，不能当作只读基线。只需增选时用 `magpie provider models ai +<模型短名>`，裸 ID 列表会替换选择。用 `magpie provider models --help | Select-String 'provider models <id>' -Context 0,2` 核对本机语法。刷新后重新读网关与 desktop，比较增减项。出现空组、旧项消失或哈希漂移时停下核对，不按旧快照覆盖；恢复旧默认前也要先确认它仍可用。

**目录与默认值分别核对**：若网关已有目标而 DSH 未同步，在 **设置 → 模型 → Magpie · Responses → 自定义设置 → 模型目录 → 获取可用模型** 勾选、更新并保存。随后单独核对默认模型和推理档位。[目录已同步但默认仍旧的示例](<D:/agents/run-evidence/replicator/office-astra63-20261212T1641/post-add.out.txt>)。修改后用两份新回执交给[核验器](../../managed/host-diagnostics/Confirm-OfficeDshModel.ps1)。`profile-and-gateway` 只证明配置和网关。验收新会话须在同一实例确认分配了新 DSH 会话 ID，再读模型和档位；复用空白会话要注明。真实推理另需请求成功的证据。

**报 403 `set not to be served` 时**：先查 Magpie `app.log` 确认调用方（区分 DSH 与 `codex's call`），再查报错里的模型绑在哪个会话。对 DSH，默认模型只作用于新会话，每个会话按自己日志里最后一条 `model/selection` 请求模型，没有这条就沿用建会话时的默认值；供应商已不再列出的模型，不按报错提示回 Magpie 重新勾选。处置时让用户在该会话的模型选择器改选；用户授权代改时，先停 DSH 并备份，再在会话日志末尾追加一条 `model/selection`（`seq` 接续），把 `storages/session_projcache/sessions/<会话 ID>.json` 移入证据目录，最后按 `ssh-mesh.md` 的交互式计划任务拉起 DSH。改了默认值的 DSH 要重启，运行中是否热加载未验证。[2026-12-14 处置记录](<D:/agents/run-evidence/replicator/office-dsh-default-model-20261214/RESULT.md>)。对 Codex Desktop，旧线程绑定已下线模型且不在 `model/list` 时，`webview.asar` 会将选择器回退显示为「自定义」；用户授权代改时，停 Codex Desktop 并备份 `state_5.sqlite*`、`thread_history_1.sqlite*`、`.codex-global-state.sqlite`、`config.toml` 与目标 rollout，经离线 `codex.exe app-server` 的 `thread/resume` + `thread/settings/update` 切换模型并清理 `composer-recent-model-configurations-v1` 失效项，再经 `Start-RemoteInteractiveApp.ps1 -AppUserModelId OpenAI.Codex_2p2nqsd0c76g0!App` 在交互会话 1 拉起，并用 `codex_diagnostics.py desktop-check --expected-semantic-sha256` 验收（[2026-12-22 处置记录](<D:/agents/run-evidence/office-dsh-403-20261222/RESULT.md>)，办公室回滚点 `D:\Codex\.codex\tmp\office-codex-403-20261222\before\`）。

需要查 DSH 文档时，先读办公室安装包里 `@deepseek-ai/dsh/package.json` 的版本，再用 ASAR 只读检索列出该包的 `docs/user/guide`，从实际条目读取供应商章节。参见 [ASAR 只读检索](../env-governance/gui-session.md#asar-只读检索)。

历史对照：2026-11-19 [Magpie 回读](<D:/agents/run-evidence/replicator/office-magpie-models-20261119T112211+0800/retro-provider-readback.out.txt>)列出两个 6.2 模型；[DSH 窗口回读](<D:/agents/run-evidence/replicator/office-dsh-live-20261119/uia-verify-final.out.txt>)复用了空白会话。2026-12-12 [刷新后的供应商结果](<D:/agents/run-evidence/replicator/office-astra63-20261212T1641/add.out.txt>)未再列出这两项。

## 远端操作边界

- 正式远端操作使用严格 OpenSSH/SCP over Tailscale；UU 只用于 bootstrap、诊断和受限救援。办公室 Tailscale 控制面自 2026-12-29 起改由 Session 0 独立代理 `127.0.0.1:10818`（`sing-box-ts.exe`）承载，锁屏免登录即在线，见上一节。该机没装 tailcat（2026-10-27 查 PATH 与常见目录均无），文件传输按 `ssh-mesh.md` 走 SCP 回退。
- 不从本文推断当前 IP、密钥、host-key 或账号；这些均从调用端受控配置现场读取。
- 设备级运行证据位于 `D:\agents\run-evidence\office-win11-upgrade-20260728\`。关键终态包括 `updates\scan-final-01.json`、`cleanup\final-current-audit.json`、`cleanup\startup-memory-final-current.json`、`cleanup\backup-removal-verification.json` 与 `cleanup\volume-labels-unified.json`。
- 受管删除与主机诊断工具与家里同版，2026-10-27 首次部署，2026-12-07 刷新同步：
  - 快照：`D:\agents\projects\统一环境` 里是提交 `52f7e05` 的 `scripts`、`tests`、`managed/safe-tree-delete`、`managed/host-diagnostics` 与 `modules/manifest.json`（401 个文件），来源记在根目录 `OFFICE-SNAPSHOT.json`。
  - 受管回收 `D:\Codex\.codex\scripts\Invoke-ManagedRecycle.ps1`（含用户明确允许下的 `EmptyCheck`/`EmptyPlan`/`EmptyApply` 单盘受管清空）连同同组主机诊断脚本（含 `Get-LocalPerfSnapshot.ps1`、`Get-PowerAndCrashSnapshot.ps1`、`Get-ConsoleLaunchAudit.ps1` 等），由 `Deploy-HostDiagnostics.ps1`（支持 `-Only`/`-Summary` 并显式 `exit 0`）部署并核验 `in-sync`。
  - `D:\Codex\.codex\scripts\invoke-safe-tree-delete.ps1` 为 gate shim，转发到快照里的入口，有 Check；`.cmd` 启动器经它走。当前现役部署 run 在 `D:\Codex\.codex\state\safe-tree-delete-deployment\deployments\office-20261207\`（`outcome=complete`）。旧布局 `D:\Codex\projects\统一环境` 不再被入口引用，留在原处没删。
  - 更新时在家里按新提交重新打包，整体替换快照，再跑 `Deploy-HostDiagnostics.ps1` 与 `Deploy-CodexSafeTreeDelete.ps1`（先 `BootstrapGate` 再 `Deploy`，用新的 DeploymentId）。
- 旧证据根 `D:\Codex\.codex\run-evidence\` 下还有 37 个目录没迁走。10-26 扫描修复留在那里的两份小文件已于 10-27 受管回收进办公室 D 盘回收站，原件在家里 `D:\agents\run-evidence\office-printer-diag\20261026\office-side\`（两端 SHA-256 一致）。

## 事实审计

- Windows 版本、更新扫描、许可证、磁盘、Codex 记忆、CC Switch、v2rayN `AutoHideStartup`、UU 的 HKCU Run：2026-07-28 现场，本次未复核。
- sshd / Tailscale / GameViewerService、v2rayN / xray / 10808、DNS、Tailscale 服务代理环境变量、计划任务、当前中转节点与 socks 验收：2026-08-22 01:23 从家里经正式 SSH 只读复核。
- v2rayN 版本与核心、新界订阅、OpenAI 组成员与探测、02:00/03:00 任务、系统代理（`ProxyEnable=1`，`127.0.0.1:10808`）、Machine 级 `HTTP(S)_PROXY`、Tailscale `Running online=True`：2026-10-19 23:17 从家里经正式 SSH 回读。证据在家里 `D:\agents\run-evidence\office-v2rayn-openai\20261019\`。
- 02:00/03:00 两个任务的第一次无人值守运行、管理员控制台会话（10-14 起在线）、程序版本与 10808：2026-10-20 09:38 从家里经正式 SSH 回读。证据在家里 `D:\agents\run-evidence\office-v2rayn-openai\20261019\followup-20261020\`。
- 4 个 Codex 计划任务的启动方式、FailSafe 的 RunLevel、UAC 配置、本地账户与 `D:\Codex` 的 ACL：2026-10-22 17:17–17:38 从家里经正式 SSH 回读并处置。证据在家里 `D:\agents\run-evidence\office-console-hidden-20261022\`。
- 02:00/03:00 两个维护任务在新启动方式下的首次定时运行（任务动作、LastRunTime、LastTaskResult 与两个 `*-last.json`）：2026-10-23 09:41 从家里经正式 SSH 只读回读。证据在家里 `D:\agents\run-evidence\office-console-hidden-20261022\first-run-check-20261023.md`。
- 复印机扫描接收（FTP Utility 安装与接收目录、启动项、监听、FTP 读写、回收站与「最近使用」记录）、桌面迁移位置：2026-10-26 17:59 处置，10-27 00:19、09:32 与 11:42 从家里经正式 SSH 只读回读。证据在家里 `D:\agents\run-evidence\office-printer-diag\20261026\`、`20261027\` 与 `D:\agents\run-evidence\retro-office-printer-20261027\probe-closeout.out.txt`。
- 受管删除工具部署（快照、受管回收与主机诊断脚本、safe-tree-delete gate shim 与 Check）、两份小文件的受管回收与旧证据根目录数：2026-10-27 12:42–12:53 从家里经正式 SSH 部署并回读。证据在家里 `D:\agents\run-evidence\office-delete-tooling-20261027\`；办公室侧回执是上面的部署 run 里的 `final-receipt.json`、`D:\agents\run-evidence\host-diagnostics-deployment\deploy-20261027T044843Z-e98cbf6f84cc4609a7f5d32ec251aca3\` 与 `D:\agents\run-evidence\managed-recycle\20261027T045128Z-ea2854f3\result.json`。
- Magpie 位置与网关、DeepSeek Harness 的安装目录与版本、profile storeDir、默认模型和两个插件：2026-11-13 08:35–09:01 从家里经正式 SSH 安装并回读。证据在家里 `D:\agents\run-evidence\office-dsh-magpie-image-20261113\`（`step2-install`、`step4-magpie-connect`、`step5b-plugins`、`probe-3-final` 等的 `.out.txt`）。
- 生图工作台与 DSH 跨代升级适配（生图工作台由 npm `0.2.8`/Web `0.9.0` 迁至本地发布目录 `0.2.13-web-0.10.3`，99/99 托管资源在线哈希验收通过；DSH 由 `0.2.2-rc.2` 原地升至 `0.3.0-rc.4` `stable` 通道并自动补入 `@deepseek-ai/dsh-desktop-host`；`dsh-gpt-image-playground-magpie` 由 `0.2.1` 升至 `0.2.4` 快照 `ca6f9e3` 并移除旧 `client.js`；29/29 离线测试、`pnpm peers check`、交互会话 1 拉起、`dsh-app-boot` 5/5 `compatible` 与零崩溃日志均通过）：2026-12-17 20:15–20:37 从家里经正式 SSH 与受管 SCP 处置并回读；回滚材料留在办公室 `D:\Codex\.codex\tmp\dsh-workbench-20261217\before-profile\` 与 `D:\Codex\.codex\tmp\dsh-upgrade-030rc4-20261217\`，家里证据见 `D:\agents\run-evidence\dsh-workbench\upgrade-20261217-2015\RESULT.md` 与 `D:\agents\run-evidence\office-dsh-upgrade-030rc4-20261217\RESULT.md`。
- Magpie 没自启的排查与处置（`magpie.exe` 进程与 3425 监听、`magpie usage`、`app.log`、11:49–11:57 的关机与重启事件、`magpie autostart` 与 HKCU Run、16:25 拉起后网关与路由的 `/v1/models`）：2026-11-13 16:08–16:27 从家里经正式 SSH 回读并处置。证据在家里 `D:\agents\run-evidence\office-dsh-image-fail-20261113\`。
- 生图 `unexpected EOF` 那次的 Magpie 日志与用量、机器级 `HTTP(S)_PROXY`、v2rayN 激活条目与在跑的核心、均衡器与内核日志开关：2026-11-13 18:14–18:24 与 20:35 从家里经正式 SSH 只读回读。证据在家里 `D:\agents\run-evidence\office-dsh-image-eof-20261113\`（`probe-1` 到 `probe-4`、`usage-stats` 的 `.out.txt`）。
- 键盘输入卡顿根因修复（卸载 `360huabao` 与回收残留、禁 USB 选择性挂起、关闭豆包 `text_picker` 全局钩子并保留 `E:\HRSoftstore\Install\doubao`、部署每日 `03:05` `\Codex Office Nightly Input Hygiene` 与禁用态 `\WeeklySaturdayReboot`）、三盘存储扫描与全量绿级瘦身及回收站受管清空（C 盘释放至 ~60.0 GiB 空闲、D 盘释放至 ~102.5 GiB 空闲，禁用 `QQNT`/Edge 后台预启动与 `HPPrintScanDoctorService`），以及 `52f7e05` 快照与 `office-20261207` 部署同步：2026-12-03 至 12-07 从家里经正式 SSH 处置并回读（2.8 天开机提交内存 12.31/22.82 GB、非分页池 0.66 GB、`Get-ConsoleLaunchAudit` `clean`）。证据在家里 `D:\agents\run-evidence\office-keyboard-lag-20261203\`、`D:\agents\run-evidence\office-slimdown-audit-20261203\`、`D:\agents\run-evidence\recycle-bin-auth-policy-20261204\` 与 `D:\agents\run-evidence\retro-office-slimdown-20261207\`。
- 主板型号与前后面板 USB 端口映射、板载千兆有线网卡（无 Wi-Fi/蓝牙硬件）、`VID_3151` 无线键鼠拓扑（`4011`/`4015`/`3020`）及实时 USB EP0 往返与 `D0` 电源态核验：2026-12-04 与 12-07 从家里经正式 SSH 只读回读。证据在家里 `D:\agents\run-evidence\office-keyboard-24g-diag-20261204\` 与 `D:\agents\run-evidence\office-keyboard-stutter-diag-20261207\`。
- 全栈网络检测与优化落地（`以太网` 解绑黑洞 IPv6、`223.5.5.5`/`1.12.12.12` 原生 DoH、`hosts` 服务读权限、IPv4/v6 TCP 动态端口恢复 `49152–65535`、v2rayN 切回 sing-box `office-openai` 86 节点组恢复 OpenAI 401 与 10813 Clash API、`Codex Office Proxy FailSafe` 升为 `Highest` 并补齐 `NO_PROXY` 与 `100.*` 例外、`sshd_config` 禁密码登录、开启三层防火墙并精确放行 Tailscale 与复印机端口 IP、关闭网卡 EEE/GreenEthernet/GigaLite/WakeOnPattern 并保留 WOL、清理 14 个冗余 WSD 打印机队列并设 `NcdAutoSetup\Private\AutoSetup=0`；办公室回滚包位于 `D:\Codex\.codex\backups_state\network-optimize-20261208\`）：2026-12-08 15:32–17:23 从家里经正式 SSH 检测、实施并全量回读验收（家里 ↔ 办公室 UDP 直连与 ICMP Ping 均为 `18 ms`）。证据在家里 `D:\agents\run-evidence\office-network-audit-20261208\` 与 `D:\agents\run-evidence\office-network-optimize-20261208\`。
- 设备页是快照。服务、进程、监听和激活节点操作前仍须实时复核。

### 2026-12-21 办公室运行时与 Skill 治理补充审计

- D 盘运行时补齐、受管 Skill 闭环部署、Magpie 升级与退役技能治理（新增 D 盘便携 `PowerShell 7.7.1` 并前置 Machine PATH 及切换 `OpenSSH DefaultShell`、保留 `C:\Program Files\PowerShell\7\` 回退；新增 `MinGit 2.56.1.windows.2`、`Node.js v24.24.0`/`npm 11.21.3` 与 `Python 3.15.3`+`PyYAML 6.0.5` 并落地 `D:\Codex\tools\bin\*.cmd` shim；原地升级 `Python 3.14.6 → 3.14.11` 并统一 `site-packages` 所有权；部署 `HEAD` `install-skill-guarded` 闭环、`targets/office.json` 与 `Test-CDriveToolCacheDrift.ps1`；升级 `Magpie` `0.1.5568 → 0.1.6996`（`every`）并初始化 `D:\Apps\Magpie\data\library.json` 覆盖 85 项活跃技能及 `mcp: []`，经 `Invoke-RemoteMagpiePortable.ps1 -Mode Verify -RequireRunning` 验收通过；退役清理 `darwin-skill`（含 `.git` 完整归档）与 `huashu-nuwa`（受管回收），对齐 7 项外部 `.system` 技能并经受管交易升级 `a-stock-data` `v3.5.1 → v3.11.2`；办公室回滚点分别位于 `D:\Codex\.codex\backups_state\magpie\0.1.5568-20261221\`、`office-env-20261221\`、`office-skills-remediate-20261221\`、`office-magpie-lib-20261221\`）：2026-12-21 09:45–10:41 从家里经正式 SSH 与受管 SCP 实施并全量回读验收（85 项活跃技能 closure/catalog 零告警、DSH `0.3.0-rc.4` `dsh-app-boot` 5/5 `compatible`、7 个 `Codex Office *` 计划任务与 10808 代理 204 正常）。证据在家里 `D:\agents\run-evidence\daily-codex-ecosystem-update\20261221-094500-remediate\RESULT.md` 与 `D:\agents\run-evidence\daily-codex-ecosystem-update\20261221-102500-office-remediate\RESULT.md`。

### 2026-12-24 办公室旧技术替换补充审计

- 8 个 `D:\Codex\tools\bin\*.cmd`（`git`、`node`、`python`、`python3`、`python3.15`、`python315`、`python3.14`、`python314`）升级为原生 PE `.exe + .shim`（默认 `python`/`python3` 指向 `Python 3.15.3`，仅保留必需的 `npm.cmd`/`npx.cmd`）；5 个活跃 `Codex Office *` 计划任务升级为 `python315-official\pythonw.exe` + `hidden-console-launcher.py` + `PowerShell\7.7.1\pwsh.exe`；注销 3 个一次性历史任务（`CodexOfficeSystemWhoami20260709T134120`、`CodexOfficeWuauservEnable20260709T134120`、`Codex Office Win11 Upgrade Stage`）。
- 退役并回收 `D:\Codex\.codex\scripts\invoke-safe-tree-delete.cmd` 与 `install-skill-guarded.cmd`（统一保留 `.ps1` 现役入口），办公室 `Invoke-RemotePython.ps1` 升级至 `python315-official`；退役 3 个历史兼容包装技能（`clean-git-worktree`、`initialize-project-code-intel`、`repeat-workflow-packager`），canonical `catalog.json` `94/94` 通过、严格闭包 `0` 发现、Magpie `library.json` `79/79` 零残留。办公室回滚包位于 `D:\Codex\.codex\backups_state\modernize-20261224\`，家里验收证据见 `D:\agents\run-evidence\legacy-tech-modernization\20261224-155500\`。

### 2026-12-24 办公室三盘清理与自动化纳管补充审计

- 经受管 SSH 与本机 `Invoke-ManagedRecycle.ps1` 完成 `C:`/`D:`/`E:` 三块固定 NTFS 盘的绿灯缓存、旧版剪映/WPS 及历史维护留档清理并受管清空三盘回收站，实测净释放 **`+40.16 GiB`**（`C:` `+13.86 GiB`、`D:` `+22.36 GiB`、`E:` `+3.94 GiB`），外接 U 盘 `F:` 未触碰，运行中 WPS/QQLive 锁定的 4 项缓存（`589.22 MiB`）跳过留证；同步纳入家里 `codex-ecosystem-update` 每轮全固定盘自动清理（`scripts/daily-update/Invoke-OfficeStorageAudit.ps1` / `Invoke-OfficeStorageCleanup.ps1`），证据见家里 `D:\agents\run-evidence\office-storage-audit-20261224\SUMMARY.md`。

### 2026-12-29 办公室六域剥离、微信迁 E 盘与 C 盘防写加固补充审计

- **六域剥离与零断联切换**：对齐家里 `jia-li` 2026-12-28 六域架构，将原 `D:\Codex\tools\*` 全部迁至 `D:\Dev\`（`PowerShell\7.7.1` + `current` junction、`python\3.14`、`python\3.15`、`nodejs\24.24.0`、`dotnet\10.0`、`git\2.56.1.windows.2`、`Win32-OpenSSH\10.0.0.0p2-Preview`、`bin` 9 枚原生 PE shim + `npm.cmd`/`npx.cmd`）与 `D:\agents\`（`hosts\dsh\workbench`、`tooling\magpie-integration`）；`OpenSSH DefaultShell` 切换为 `D:\Dev\runtimes\PowerShell\current\pwsh.exe`，`sshd`/`ssh-agent` 经 90 秒 SYSTEM 看门狗零断联切换至 `D:\Dev\tools\Win32-OpenSSH\10.0.0.0p2-Preview\OpenSSH-Win64\sshd.exe`；5 个活跃 `Codex Office *` 任务、`V2rayNOps.ps1`、`a-stock-data` venv、`Magpie\data\library.json`、`magpie-hooks.json` 与 DSH `pnpm-store`（`D:\UserData\.cache\pnpm-store`）全量切换，原 `D:\Codex\tools` 与旧 `pnpm-store` 已受管回收，`runtime_migration_audit.py` 复扫 259 文件 `findingCount=0`。
- **微信零删数据迁 E 盘与 C 盘防写加固**：微信 4.x `E:\xwechat_files`（`56,190` 文件 / `64.85 GB`）与旧版 3.x `E:\Users\Administrator\Documents\WeChat Files`（`15,476` 文件 / `17.25 GB`）经全量核验后迁至 E 盘，`51a1fffea11325a1e4104c6b3de47af7.ini` 改为 `E:\`，`radium`/`xplugin` 经 Junction 迁至 `D:\AppData-Moved\Roaming\Tencent\xwechat\`；`JianyingPro`、`baidu`（移除 `YunUtilityService.exe` 拒绝 ACE）、`Doubao\User Data`、`.codex`（`/COPY:DATS` 保留沙箱 ACL 并重建 88 处嵌套链接）、`.dsh`（重建 2 处插件 Junction）、`baidunetdisk`、`BaiduYunGuanjia`、`qq_guild`、`QQ`、`@deepseek-ai`、`.cache\codex-runtimes` 均迁至 D 盘并建原路径 Junction（MSIX 应用 `OpenAI.Codex` 的 `AppData\Roaming\Codex`、`AppData\Local\Codex`、`AppData\Local\OpenAI\Codex` 严禁建跨卷 Junction，保留为 C 盘实体目录，见下条）；Windows 已知文件夹迁至 `D:\Users\Administrator\*`，User/Machine `TEMP`/`TMP` → `D:\Temp`，XDG/pip/npm/NuGet/pnpm/uv/dotnet 与 `~/.npmrc` 全部指向 D 盘；核验 `D:` 无 BitLocker 后将虚拟内存 `PagingFiles` 切换为 `D:\pagefile.sys 4096 16384` 并跨重启实测生效（`TempPageFile=false`，`C:\pagefile.sys` 已释放）。
- **空间、遗留收口与跨重启验收**：已校验 C 盘旧重复副本经分桶受管回收并清空回收站；17:33 冷重启后解锁并受管回收清空最后 3 个 `locked_skip` 残留（`4,645,936 bytes` / `4.43 MiB`，`C:\_mig_recycle_*` 归零），17:46 经一次性交互 `Administrator` `shutdown /g` ARSO 软重启完成 Windows 11 `10.0.26300.10248` 更新挂起（`pending.xml`/`WU`/`CBS` 全清）并执行 `DISM /Online /Cleanup-Image /StartComponentCleanup` 成功（`exit 0`）。最终实测 C 盘可用空间由 `50.82 GB` 提升至 **`143.77 GB`**（净增 **`+92.95 GB`**），`D:` `89.97 GB`、`E:` `807.41 GB`，`C:`/`D:`/`E:` 回收站均为 `0 B`，`C:\Users\Administrator\xwechat_files` 未重建；WPS `kingsoft`（`9.22 GB`）与 3 处 `OpenAI.Codex` MSIX AppData 目录保留 C 盘原位。办公室回滚基线位于 `D:\Codex\.codex\backups_state\office-env-migration-20261229\`，家里证据与总结见 `D:\agents\run-evidence\env-governance\20261229-office-env-migration\SUMMARY.md`。
- **周期性卡死（`NtFC` 非分页池泄漏）根因修复、锁屏免登录 Tailscale 独立代理（`10818`）与左移看门狗（21:22–21:47）**：
  - 排查 17:11/18:20/18:53 连续 3 次启动约 30 分钟无蓝屏整机卡死，锁定根因为 MSIX `OpenAI.Codex`（`ChatGPT.exe`）的 3 处 AppData 目录设为跨卷 NTFS Junction 后触发 `bfs.sys` × `ntfs.sys` 重解析死循环（`NetworkService` `148,276 ops/s`），以 `+430–574 MB/min` 泄漏 `NtFC` 内核非分页池（`2,779.3 MB` / `16,558,592` 对象）致 16 GB 内存耗尽。将 3 目录完整迁回 C 盘实体目录（`1.50 GB`，D 盘 `1.47 GiB` 副本及同期回收站 4 项共 `1,588,707,197 bytes` / `1.48 GiB` 已按用户确认经 `EmptyApply` 受管清空，`D:` 空闲升至 `89.97 GB`）并保留 `.codex` Junction 后，实测 `ChatGPT.exe` 9 进程运行 8 分钟 `NetworkService` 降至 `221 ops/s`、`NtFC` 净增长 `+0.00 MB`；21:41:01 冷重启后 `NtFC` 归零 `0.000 MB`（10 秒 `+0.000 MB`）、`PoolNonpagedBytes` 降至 `685.8 MB`、可用内存 `13,104 MB`。
  - 部署 Session 0 独立代理 `D:\SysTools\office-tailscale-proxy\sing-box-ts.exe`（`127.0.0.1:10818`）与 `sync_tailscale_proxy.py`（`SYSTEM` 任务 `Codex Office Tailscale Unattended Guard` 开机+5s/登录/每 5 分钟运行），将 `Tailscale` 服务 `Environment` 切换至 `10818`（回滚基线 `D:\Codex\.codex\backups_state\office-tailscale-proxy-20261229\`）；21:41:01 冷重启停在无交互登录的锁屏态（`quser: No User exists for *`）下，开机 17 秒自动拉起 `sing-box-ts.exe`（Session 0，`10818`），`tailscaled` 建立 4 条 `Established` 连接并经 Tailscale 直连 `16 ms` + `sshd` 在线验收。
  - `sync_tailscale_proxy.py` 同步内置每 5 分钟 `kernelGuard`（及 `--check-msix-guard` 独立入口），监控 3 处 MSIX Codex 路径 Reparse Point 回归与 `NtFC >= 256 MB` 告警（写入 `latest.json` / `ALERT-KERNEL-GUARD.json`），经隔离临时 Junction 与阈值负控实测红绿闭环（`exit 2 → exit 0`）。

### 2026-12-29 办公室全链路默认 4K 生图对齐补充审计

- **Magpie 便携版默认 4K 核验**：`D:\Apps\Magpie\data\settings.json`（现役 `0.1.7926`）确认 `imageGen = "ai/gpt-image-2.6-sunburst"`、`imageResolution = "4K"`，本地网关 `http://127.0.0.1:3425/v1/models` 返回 HTTP 200；DSH（`magpie-mcp-magpie`）与 Codex 的 `magpie-image` MCP 工具默认继承该设置。
- **DSH 生图工作台插件默认 4K 对齐**：`dsh-gpt-image-playground`（`0.2.14` / Web `0.10.9`，链接 `D:\agents\hosts\dsh\workbench\releases\0.2.14-web-0.10.9`）对 OpenAI Images `pixels` 模式（`ai/gpt-image-2.6-sunburst`）将 4K 1:1 映射为 `"2880x2880"`（`8,294,400` 像素）。停机释放 `LOCK` 并全量备份办公室 `Local Storage\leveldb` 后，离线追加 CRC32C 校验 WAL 记录将 `localStorage["gpt-image-playground"].state.params.size` 由 `"auto"` 改为 `"2880x2880"`（`seq=1313`，UTF-16LE `0x00` 前缀，`META:dsh-app://app` `size_bytes` `44704 → 44714`），随后经 `Start-RemoteInteractiveApp.ps1` 在交互会话 1 拉起 `DeepSeek Harness.exe`（`leveldb\LOG` 零报错且 Chromium 自行续写 `batchSeq=1315`）。
- **Magpie 工作台插件快照同步与 Codex 技能默认对齐**：
  - 将 `D:\agents\projects\dsh-plugins\dsh-gpt-image-playground-magpie` 同步至提交 `980773e`（新增脱敏 `params` 投影与 `--expect-size` 门禁，更新 `OFFICE-SNAPSHOT.json`），办公室实测单测 `30/30` 通过、`verify-workbench-profile.mjs --leveldb ... --expect-size 2880x2880` 退出码 `0`（`7/7` 全绿）。
  - 备份原 14 文件后，将办公室 `D:\Codex\.codex\skills\nodesek-image-generation` 默认 `--size` 由 `"auto"` 对齐为 `"2880x2880"`（保留显式 `--size auto` 覆盖），新增 `test_default_size_is_4k_2880x2880`，全量单测 `70/70` 通过（`skipped=1`）。
- **实机 4K 端到端与 UI 渲染验收**：在办公室现场实测两条链路均直接生成真实 `2880x2880` PNG（`magpie.exe tool generate_image` 缺省调用返回 `2880x2880`；`POST http://127.0.0.1:3425/v1/images/generations` `size="2880x2880"` 落盘 IHDR 实测 `2880x2880`、`3.00 MiB`）；会话 1 打开 DSH 生图工作台后，经 UIA（`458` 节点）与 `PrintWindow`（`PW_RENDERFULLCONTENT`）截图双核实界面参数栏显示 `ai/gpt-image-2.6-sunburst` / `尺寸 2880x2880` / `质量 max`，原有任务卡与草稿均完好。办公室回滚基线保留在 `D:\Codex\.codex\tmp\office-image-4k-20261229\{before-leveldb,before-nodesek-skill,before-magpie-plugin}`，家里验收证据见 `D:\agents\run-evidence\office-image-4k-20261229\RESULT.md`。

### 2026-12-29 办公室幻灵专属最快出口双层加速补充审计

- **独立 `Huanling` 策略组与日更对齐**：为解决 `OpenAI` 策略组排除香港节点且原生 `urltest` 仅测 `www.gstatic.com/generate_204` 导致幻灵（`ai.huanling.icu` 犹他源站）锁死在慢速台湾节点（16:40 出现 500 KB 上传卡顿 85 秒、1 MB 上传 4.04 s）的问题，在办公室 `guiNDB.db` 新增 `sing-box` 策略组 `Huanling`（`IndexId=office-huanling`，`D:\Codex\.codex\tools\office-v2rayn\huanling-filter.txt` 动态纳管 64 个港/日/台/新/美西清洁节点），主入口保持 `office-openai` 不变；同步更新家里 `scripts/daily-update/sync-office-v2rayn-rules.py`（兼修旧 `python314-official` 路径为 `D:\Dev\runtimes\python\3.15\python.exe`）与单测（6/6 通过），新增 `[HomeSync] 幻灵专属最快出口` 将 `ai.huanling.icu` / `*.huanling.icu` 指向 `Huanling` 组，复跑验证 `already-in-sync` 幂等。
- **每 5 分钟真目标优选守卫与实机验收**：部署 `D:\Codex\.codex\tools\office-v2rayn\optimize_huanling_route.py`（及包装脚本 `Optimize-HuanlingRoute.ps1`）与隐藏计划任务 `\Codex Office Huanling FastRoute`（`pythonw.exe` 每 5 分钟 + 登录延迟 45 s，避让 01:50–03:35 维护窗），经 Clash API `127.0.0.1:10813` 按分地区复测 `ai.huanling.icu`（3 轮抖动）与 `api.huanling.icu`（2 轮首跳）自动优选并在异常时自动回落 `office-huanling-proxy-Huanling-auto`。实机现网 `10808` 验收确认 `ai.huanling.icu` 与 `api.huanling.icu` 实时连接链均命中 `office-huanling-proxy-Huanling → Japan F02`，`ai.huanling.icu` TTFB 由 `1.02–2.39 s` 降至 `0.489–0.514 s`，1 MB 上传由 `4.04 s`（260 KB/s，直连 `4.21–4.56 s`）提升至 `1.18 s`（`888–891 KB/s` / `7.1 Mbps`，3.4×–3.8×）；反例 `api.openai.com`（401 走 `proxy-auto`）、`uuyc.163.com`（200 走 `direct`）、Magpie `3425`（200）、`FailSafe`（`Ready`）、`17:50:01` 自然定时运行（`LastResult=0`）与 `Get-ConsoleLaunchAudit`（exit 0）全部通过。办公室回滚包位于 `D:\Codex\.codex\backups_state\office-huanling-fastroute-20261229\Rollback-HuanlingFastRoute.ps1`，家里证据见 `D:\agents\run-evidence\office-huanling-fastroute-20261229\RESULT.md`。
- **v2 实测上传/下载双维带宽优选升级（22:20–22:45 晚高峰闭环）**：晚高峰全量摸底（63 节点初筛 + 28 日/美/新节点逐一实测 512 KB–1 MB 上传与 `ai.huanling.icu` 2.95 MB 真实静态资源 / `HTTP 206 Range` 1 MB 下载）证实纯延迟测速会选错慢带宽节点——美西 `California G09`/`G11` 虽延迟最低（416–419 ms），但晚高峰下载仅 `0.79–1.69 MB/s`；香港 `A Series - HK 32`/`AC Series - HK 03` 延迟 556–561 ms 却下载暴跌至 `300–336 KB/s`；`Japan A01` 下载 `1.56 MB/s` 但上传限速 `109.5 KB/s`；办公室直连下载超时 `183 KB/s`；而 `Japan F02`（`anytls`）实测 1 MB 上传 `1.20 s`（`1,180 KB/s`）+ 2.95 MB 下载 `1.32 s`（`4,032 KB/s` / `32.3 Mbps`）大幅领跑。据此将源码纳入本仓 [optimize-office-huanling-route.py](../../scripts/daily-update/optimize-office-huanling-route.py) 与单测 [test-optimize-office-huanling-route.py](../../scripts/daily-update/test-optimize-office-huanling-route.py)（8/8 通过，含全部 `curl.exe` 强制 `--ssl-no-revoke` 与 `api.huanling.icu` Cloudflare 误报不淘汰 `ai.huanling.icu` 健康节点守卫，并随 `test-sync-office-v2rayn-rules.py` 登记入 `modules/manifest.json` 在 CI 自动执行）：每 5 分钟执行全量延迟初筛 + 当前节点真实 512 KB 上传/1 MB `Range` 下载校验，每 15 分钟或当前节点劣化（上传 `< 450 KB/s`、下载 `< 900 KB/s`、抖动尖峰 `> 1000 ms`）时立即经隔离副本 `sing-box-hlprobe.exe`（非 `sing-box.exe`，独立 UDP DNS，OS 动态回环端口，零中断现网连接）对分地区 8 个决选节点实测双维带宽，按 4K 改图物理传输模型（2 MB 上传 + 8 MB 下载 + 2 RTT）择优并拒绝不对称限速节点；同步接入 `Update-V2rayN.ps1`（02:00）与 `Update-V2rayNSubscription.ps1`（03:00）刷新后自动 `--force --force-bw --wait-api 30` 重锁。重启解锁后在线实机验收（[post-logon-jpfix-verify.out.txt](D:/agents/run-evidence/office-huanling-fastroute-20261229/post-logon-jpfix-verify.out.txt)）将 `Huanling` 切回 `Japan F02`（`est4kS 8.32 s`），现网 `10808` 实测 `ai.huanling.icu` TTFB `0.476 s`、1 MB 上传 `1.16 s`（`902 KB/s`）、1 MB 下载 `1.16 s`（`902 KB/s`），反例与 0 残留全通；v1 备份保留于 `D:\Codex\.codex\backups_state\office-huanling-fastroute-v2-20261229\`。
- **Session 0 无头代理开机自启与 GUI 零冲突交接（23:20 落地）**：为解决重启未登录桌面期间 `v2rayN` 不启动导致代理与幻灵优选停摆的问题（同时不开启自动登录、不降级办公室锁屏安全），新增 [manage-office-headless-proxy.py](../../scripts/daily-update/manage-office-headless-proxy.py) 与单测 [test-manage-office-headless-proxy.py](../../scripts/daily-update/test-manage-office-headless-proxy.py)（6/6 通过并接入 CI），部署至 `D:\SysTools\office-headless-proxy\manage_headless_proxy.py` 并注册 `SYSTEM` 任务 `\Codex Office Headless Proxy Guard`（`Boot PT10S` + `Logon PT0S` + `Time PT2M`，`Queue`）：仅当纯 Win32 `WTSEnumerateSessionsW` 确认零交互用户会话、`v2rayN.exe` 未运行且 `maint.lock` 未持有时，才从 `binConfigs\config.json` 同步并经 `check -c` 校验后拉起独立副本 `sing-box-headless.exe`（独立 `cache-headless.db`）接管 `10808`/`10813`、设置 Machine 级代理环境变量并触发幻灵 v2 优选；一旦检测到交互用户登录（含锁屏挂起 `Disconnected`）或 `v2rayN.exe` 出现即精准停止 `sing-box-headless.exe` 让位。配套将 `\Codex Office v2rayN Autostart` 登录延迟设为 `PT5S`（确保让位先行），并将 `\Codex Office Huanling FastRoute` 升级为 `SYSTEM`（`Boot PT25S` + `Logon PT25S` + `PT5M`，`Queue`）以在锁屏无头态与交互 GUI 态无缝运行。现场实测（[headless-deploy-verify.out.txt](D:/agents/run-evidence/office-huanling-fastroute-20261229/headless-deploy-verify.out.txt)）确认 `sing-box-headless.exe check` 通过、登录态触发守卫 71 ms 安全让位且现役 `v2rayN`/`sing-box` PID 零扰动、`SYSTEM` 跨会话触发 `Huanling FastRoute` 退出 0、`V2rayNOps.ps1`/`Health.ps1` 锁定哈希未变、`Get-ConsoleLaunchAudit` exit 0；一键回滚脚本位于 `D:\Codex\.codex\backups_state\office-headless-proxy-20261229\Rollback-HeadlessProxy.ps1`。
