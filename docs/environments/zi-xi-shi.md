---
type: reference
title: 自习室设备环境说明
tags: [设备, 自习室, Windows]
intent: 记录自习室设备的受控环境事实与差异
---

# 自习室设备环境说明

## 设备身份

- 设备标识：`zi-xi-shi`（自习室）
- Windows 主机名：`Baker`——与 `jia-li`（家里）主机名**完全相同**（2026-08-26 审计）。
  hostname 不能作为两机区分依据；设备身份以 Tailscale 登记名为准，跨机操作前按
  `D:\Codex\.codex\docs\agent-guidance\ssh-mesh.md` 的连接方向与登记名双锚定。
- UU 远程设备名：`自习室`；设备 ID：`aeawutfrjia4s5i6`（2026-08-31 经正式 SSH 与 UU 客户端设备列表交叉核验）。
- 2026-08-26 身份核验：按 Tailscale 登记，`zi-xi-shi` 是独立 Windows 设备。本文件
  此前误装了 `jia-li` 的环境事实，已迁至 `docs/environments/jia-li.md`；本页只保留
  已现场核验的事实。
- 网络地址、SSH 用户、密钥路径不写入本仓库；连接前从调用端 `ssh-mesh.md` 与本地 identity 重新确认。

## 已核验环境事实（2026-08-26 只读 SSH 审计）

- Windows 11 家庭中文版 10.0.26200；PowerShell 7.6.3 位于
  `D:\Codex\tools\PowerShell\7.6.3\pwsh.exe`；**该机 PowerShell 5.x 被策略封锁**，
  一切自动化必须走该显式路径，禁止任何 `powershell.exe` 隐式调用。2026-09-08 再核：
  `D:\Codex\tools\PowerShell\` 下 `7.6.3`、`7.6.4`、`7.6.5` 均已存在（2026-09-01 记录的
  「7.6.5 不存在」已过期），且 HKCU Run 的 `Codex Provider Stability Guard` 正指向 7.6.5；
  自动化仍以 7.6.3 为既定显式路径，改用 7.6.5 前先现场复核。
- 统一环境仓库位于旧布局 `D:\Codex\projects\统一环境`（审计时工作区干净，HEAD
  落后 jia-li main）；`D:\agents` 树在该机不存在。仓库布局迁移属另立任务。
- `D:\Codex\.codex\docs\agent-guidance\` 已同步在机（14 条目）。
- 2026-10-22 再核：OpenSSH 没有设置 DefaultShell（`HKLM\SOFTWARE\OpenSSH` 下无该值），远端命令由 cmd 执行，单条命令最多 8191 字符；PATH 上的 `pwsh` 先解析到 7.6.5，另有 WindowsApps 别名。从家里执行脚本用 `D:\Codex\.codex\scripts\Invoke-OfficeRemote.ps1 -Target study`，它固定用 7.6.3；脚本超过约 2900 字符时先传到该机，再用 `pwsh -File` 执行（见 `ssh-mesh.md`）。
- run-evidence 迁移（旧根 101 个顶层条目）的执行契约见
  `docs/plans/2026-08-26-run-evidence-migration-plan-zi-xi-shi-ban-gong-shi.md` §4。

## Microsoft Teams 与工作账户（2026-09-01 现场 SSH，2026-09-08 彻底移除）

- 新版 Teams（MSTeams MSIX）已从当前用户卸载，并移除预配包；HKCU Run 的 Teams 项已删除，AppX 启动任务随后不存在。复查：无 Teams 进程、无 Appx 包、无开始菜单项。
- 2026-09-08 再处置：首次只读扫描已无 MSIX 与预配包，但发现真正的复发载体 **Teams Machine-Wide Installer**（MSI `{731F6BAA-A986-45A4-8936-7C3AAAAA760B}`，1.6.0.22378，安装目录 `C:\Program Files (x86)\Teams Installer`，135.71 MB，含 `Teams.exe`）。该 MSI 是经典 Teams 的机器级引导器，会在每个用户登录时为其安装 Teams。已 `msiexec /x /qn /norestart` 卸载（退出码 0），目录随 MSI 一并移除。
- 2026-09-08 复验全空：卸载条目、Appx 包（AllUsers）、预配包、进程、安装目录、磁盘 exe、计划任务、服务、HKCU Run `Teams`、开始菜单命中均为空。
- 仍保留 `HKLM:\SOFTWARE\WOW6432Node\Microsoft\Office\Teams`（`maglevInstallationSource=1`、`maglevInstallationResult=0`、`maglevSilentUninstall="-m -x"`），仅为 Office 安装结果记录，不含 Teams 二进制，未改动。
- 当时不是 Azure AD 设备加入、不是域加入。曾有一条 Entra 已注册（Workplace join），租户显示名 Cloud、账户域 `a.v365.lol`。用户确认不再使用后已断开：`WorkplaceJoined : NO`，对应组织访问证书已删除。个人 Microsoft / OneDrive 账户未改。
- `dsregcmd /leave` 退出码 0，但立即复查仍为 WorkplaceJoined YES；删除该账户的 JoinInfo、TenantInfo 与组织访问证书后才变为 NO。以后在这台机断开同类账户，以 `dsregcmd /status` 为准，不要只看 leave 退出码。
- 仍未封锁 Windows 收件箱 Chat（当前无 `Windows Chat` 策略键）。若 Teams 再次出现，优先复查是否有新的 Machine-Wide Installer 或收件箱 Chat 重新落盘，属另立任务。
- 2026-09-08 防复发评估（只读，未变更）：官方「移除后不被 Windows 更新装回」机制 `AppxAllUserStore\Deprovisioned\MSTeams_8wekyb3d8bbwe` 已存在；但该机是家庭版（`CoreCountrySpecific`），`CloudContent` 与 `Windows Chat` 策略均不在支持版本内，且本机 `PolicyDefinitions` 仅 33 个 ADMX、`Taskbar.admx`/`CloudContent.admx` 不存在，写入也不会有组件读取。结论是保持现状，不追加未文档化注册表键。中国区 Teams 消费版桌面/网页自 2026-08-17 起已不可用。评估报告：`D:\agents\run-evidence\replicator\study-teams-recurrence-20260908\ASSESSMENT.md`。
- 运行证据：`D:\agents\run-evidence\replicator\study-teams-20260901\`、`D:\agents\run-evidence\replicator\study-workplace-leave-20260901\`、`D:\agents\run-evidence\replicator\study-teams-20260908\`、`D:\agents\run-evidence\replicator\study-teams-recurrence-20260908\`。

## 飞书（2026-09-09）

- 安装根 `D:\Feishu`（另有 `%LOCALAPPDATA%\Feishu`、`%LOCALAPPDATA%\Lark` 残留目录）。唯一自启动注册点是 HKCU Run `Feishu = "D:\Feishu\Feishu.exe"`；无服务、计划任务、启动文件夹项或 Appx 启动任务。
- 2026-09-09 已关自启动：`Explorer\StartupApproved\Run` 写入同名 12 字节禁用标志（`03` + 11 字节 0），Run 值保留，任务管理器同款可逆。当场经 7.6.3 显式路径回读确认；跨重启复验未做（当时设备使用中，未重启）。
- 证据：`D:\agents\run-evidence\feishu-autostart-off-study-20260909T013741Z\`。

## 夸克浏览器与网盘桌面挂件（2026-11-19）

- 夸克浏览器 `quark` 和网盘桌面挂件 `CloudDriveDesktopWidgetIndependent` 的登录启动项均已禁用。交互用户的 `Run` 值保留，`Explorer\StartupApproved\Run` 的同名标志为禁用，可在任务管理器恢复。
- 15:15 回读时，夸克浏览器和网盘各有一项已启用的更新任务，两个登录触发器均启用。四项更新服务的启动类型均为自动。
- 本次验收做到注册表、计划任务与服务回读。实际登录的启动行为留待下一次登录观察。 [回读证据](<D:/agents/run-evidence/replicator/study-quark-retro-20261119/startup-readback.out.txt>)

## UU 远程

- 安装根：`D:\Program Files\Netease\GameViewer`。正式命令与文件传输走 OpenSSH/SCP over Tailscale；UU 只用于 bootstrap、诊断和受限救援。
- 应用内「检查更新」由未提权（Medium IL）GUI 启动：先把 `bin\Upgrade.exe` 拷到 `bak\Upgrade.exe`，拷失败（Win32 `ec=5`）就运行已有的 `bak\upgrade.exe`。升级器在**自身所在目录**启动 `aria2c.exe`；bak 缺该文件时界面报下载失败。
- 2026-08-31 只对齐过一次文件，未改 bak 文件 ACL。之后 GUI 仍拷不进去，bak 停在旧升级器，更新再次失败。2026-09-07 现场：`bin` 为 `4.39.1.1375`，`bak\Upgrade.exe` 仍为 `4.38.3.9325`，Users 对 bak 文件只有 `RX`。
- 2026-09-07 已做防复发：把 `bak\Upgrade.exe` 与 `bak\aria2c.exe` 对齐到当时的 `bin`（`4.39.1.1375`），并授予 Users/Authenticated Users `Modify`（含继承）。未提权 GUI 必须能打开 `bak\Upgrade.exe` 写入，否则会复发。同日稍后复核：`bin` 已到 `4.39.2.1561`，`bak` 停在 `4.39.1.1375`，aria2c 哈希仍对齐、计划任务 Ready——这是成功升级后 bak 落后一代的预期态，不是 Users `RX` / `4.38.3` 复发。
- 受管入口：`D:\Codex\.codex\scripts\uu-bak-align\Invoke-UuBakUpgradeAlign.ps1`（该机 pwsh `D:\Codex\tools\PowerShell\7.6.3\pwsh.exe`）。计划任务 `Codex UU Bak Upgrade Align`（SYSTEM、Highest、开机 + 每小时）在哈希不一致或 ACL 漂移时重对齐。状态：`D:\Codex\.codex\logs\uu-bak-align\last.json`。不要在 bak 不存在的机器上创建 bak。

### 2026-09-24 更新失败：持久代理环境变量 + 代理客户端不自启动

- 9-07 的 bak/ACL 防复发全程正常（当轮 bin 4.40.1.2090 与 bak 哈希一致、任务每小时跑通），本次失败是**新根因**：该机用户级环境变量 `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY=http://127.0.0.1:10808` 持久指向 v2rayN，而 v2rayN（7.24.8，`D:\下载\v2rayN-windows-64-SelfContained\v2rayN-windows-64-SelfContained\v2rayN.exe`）平时不自启动；UU 升级器拉起的 `aria2c` 读这些环境变量，代理端口没人监听时下载安装包失败（aria2 走代理超时，`UUREMOTE_SETUP_*` Prefetch 不出现）。2026-09-18 两次、09-24 14:49 一次失败均为此模式；09-24 用户手动打开 v2rayN 后立即更新成功（4.40.1.2090 → 4.42.0.2770，14:58 装入）。
- 实测排除的方案：aria2 1.23.0 的环境变量 `no_proxy` **只做精确主机名匹配**（写 `netease.com` 后缀不生效，写精确主机名才绕过代理；对照实验在本证据目录），UU 下载 CDN 节点主机名不固定，白名单不可行。删除用户代理环境变量会破坏用户终端代理习惯，未采用。
- 防复发（2026-09-24）：计划任务 `Codex v2rayN Autostart`——`baker\14224` 登录触发、延迟 90 秒（PT1M30S）、Interactive + Highest（wintun/TUN 需管理员）、无执行时限（PT0S，GUI 常驻不被 72h 限制杀）、`IgnoreNew` 防多实例。开机即拉起 v2rayN，10808 常活，aria2c 走代理稳定成功。不改任何用户环境变量与 v2rayN 配置。回滚：删除该计划任务。
- 边缘事实：v2rayN 运行中（vgate0 TUN 网卡存在）时，aria2c 直连分支的 c-ares DNS 会报 "Could not contact DNS servers"（系统 resolver 正常，nslookup 经局域网 DNS 服务器全通）——在该机上做 aria2 直连类实验须避开 TUN 干扰。
- 仍有效的自救路径：更新失败时手动打开 v2rayN 再点一次「检查更新」（两次实证）。bak 对齐当轮已收敛到 4.42.0.2770。
- 证据：`D:\agents\run-evidence\uu-remote-update\20260924T065633Z\`（诊断 JSON、aria2 对照实验、任务注册回读）。
- 2026-11-26 复发与处置：11-03 切换 Clash Verge 时离线改写 `verge.yaml` 并手工写了 `HKCU\...\Run\Clash Verge`（未创建 Clash Verge 原生的 `\Clash Verge` 计划任务），11-09 Clash Verge 静默升级至 `2.5.10` 时 NSIS 安装器清理了该 `Run` 值，导致 11-24 重启后 `127.0.0.1:10808` 无监听，`aria2c` 读用户持久代理环境变量再次下载失败，且传统模式 `Upgrade.exe` 先退出了 `GameViewer`/`GameViewerServer` 后停滞。当场已在交互会话拉起 Clash Verge（`2.5.10`，`D:\Program Files\Clash Verge\clash-verge.exe`）、补建同名计划任务 `\Clash Verge`（`BAKER\14224` 登录触发、`InteractiveToken`、`Limited`、`PT0S`、`IgnoreNew`，`Get-ConsoleLaunchAudit.ps1` 为 `clean`；回滚：`Unregister-ScheduledTask -TaskPath '\' -TaskName 'Clash Verge' -Confirm:$false`，真实重启触发待下次重启观察），经 `aria2c` 走 `10808` 实测下载完成 `4.46.0.4716 -> 4.48.4.6020` 升级、恢复四进程并跑通 `Invoke-UuBakUpgradeAlign.ps1`。证据：`D:\agents\run-evidence\uu-remote-update\20261126-study-diagnose\RECEIPT.md`。
- 2026-12-14 卡顿排查与网络加固：实测自习室共享 5 GHz Wi-Fi 单 AP（149 信道）挂 37 台终端且信道利用率在 13%–78% 剧烈波动，为间歇卡顿首要根因（第一跳网关延迟 2–58 ms、抖动 8.9 ms），另偶发 `kryptex_xmrig.exe` 空闲 CPU 挖矿；同期复核现役 `Rust Wintun Tunnel` 网卡 `vgate0`/`utun8` 归属正在运行的 **OPPO `O+Connect`**（`D:\Program Files\Oppo Connect\daemon\devicespace.exe` 加载 `wintun.dll`），非退役 v2rayN 残留，禁止误删。已新增 8 条 `Codex-UU-*` 防火墙规则（补齐 `GameViewerServer.exe` 全配置入站放行，并双向阻止 `GameViewer*.exe` 访问 `100.64.0.0/10` 与 `fd7a:115c:a1e0::/48` 防落入海外 DERP），并将直流供电无线网卡节能模式改为最高性能（`0x00000000`）。验收与回滚：`D:\agents\run-evidence\uu-remote-network-fix-20261214\RESULT.md`。
- 版本、进程、任务状态属易变事实；操作前复核 `bin`/`bak` 文件版本、SHA-256 与 Users 是否仍有 `Modify`。

## Kryptex 与 v2rayN 专属分流（2026-10-28）

- 现役 v2rayN 7.24.8 使用 sing-box 1.13.21。`ProfileItem.IndexId=study-kryptex-auto`（`Kryptex 自动低延迟`）是 `ConfigType=101`、`CoreType=24` 的原生策略组，动态引用 `import_sub` 订阅并过滤套餐信息、故障和等待恢复条目。其 Selector 保持自动模式，由 `urltest` 选择低延迟可用节点；节点数和当前选择以运行态为准。
- 活动路由的 `study-kryptex-process` 将 `Kryptex.exe`、`KryptexService.exe` 指向该组，`study-kryptex-domain` 将 `domain:kryptex.com` 指向该组。后者覆盖 API、WebSocket 和下载镜像，前者覆盖 GitHub 发布资产等 Kryptex 服务下载链。普通流量仍走原手选节点；手选条目本身未换，只把它的 CoreType 固定为 sing-box（24），使独立策略组与主出口共存。
- 2026-10-28 验收：109 个候选逐一主动探测均取得终态，61 个可用、48 个不可用、0 漏测；当时自动选中 `China Taiwan D01`（143 ms，为该轮最低）。真实 `api.kryptex.com`、`wss.kryptex.com`、`release-assets.githubusercontent.com` 连接均经过 KryptexService 与专属组。矿工下载已恢复增长，但完整安装和矿池运行未验证。
- 失败节点的历史延迟可能为空，不能用空历史直接判定“未测”或“可用”；全量验收使用每个成员的 Clash API delay 探测记录终态。证据与完成 checkpoint 位于 `D:\agents\run-evidence\study-kryptex-proxy\20261028\`（入口 `result.json`、`checkpoint.json`，全量账本 `s12-probe-all.out.txt`）；其中脚本是一次性事务记录，不是日常维护入口。
- 改前数据库与配置只备份在该机受控目录 `D:\Codex\.codex\cache\study-kryptex-proxy\20261028-115300\`；服务进程补充前的备份在同目录 `service-20261028-120427\`。备份含节点凭据，未复制到家里 evidence 或项目文档。两次事务的 sing-box 校验与 Kryptex 镜像探测均通过，10809 的独立 Xray 未改动；成功路径未触发恢复，回滚分支未做真实恢复演练。

## UniGetUI（2026-09-07）

- 安装树：`D:\UniGetUI\UniGetUI.exe`（2026.2.7.0，从家里同路径拷入）。桌面快捷方式：`D:\桌面\UniGetUI.lnk`，目标即上述 exe。该机当时没有 tailcat 二进制，传输走 tar+scp 回退。

## 开机/唤醒黑框（2026-10-22）

- 现象：早上开盖弹出三四个黑框。该机夜里多为新型待机，早上是唤醒而不是开机；冷启动时登录项更多。根因是 Codex 自有的守护任务以 Interactive 方式直接起 `pwsh.exe`：默认终端为「让 Windows 决定」，实际由 Windows Terminal 承接，`-WindowStyle Hidden` 藏不住 WT 窗口；`StartWhenAvailable` 又让夜里错过的每日触发在唤醒时集中补跑。10-22 09:25–09:26 唤醒时 `CodexStoreUpdateHealthGuard`、`CodexPwshRouterDriftCheck`、`RemoteInputLockOsdGuard` 三个任务的结果都是 `0xC000013A`：窗口被手动关掉，脚本被中途终止。
- 处置（可回滚）：
  - `CodexStoreUpdateHealthGuard`、`CodexPwshRouterDriftCheck`、`CodexSwitchDedicatedProxy` 三个任务和启动文件夹的 `Codex pwsh router drift check.lnk`，改为 `D:\Codex\tools\python314-official\pythonw.exe -I -S -B -X utf8 "D:\Codex\.codex\hooks\lib\hidden-console-launcher.py" "<原 pwsh>" <原参数>`，与家里同一套隐藏启动方式，退出码照常回传。启动器是本次新部署的，与本仓 `managed/codex-hooks/hooks/lib/hidden-console-launcher.py`（c4a5007）字节一致。
  - `RemoteInputLockOsdGuard` 改为 `C:\Windows\System32\conhost.exe --headless "<受保护 engine 的 pwsh>" <原参数>`。python 目录对 Authenticated Users 可写，换成 pythonw 会破坏它描述里的受保护执行链；代价是 conhost 不回传退出码，任务结果恒为 `0x0`，失败要看脚本自己的 `state\latest.json` 和通知（见下文「远程输入锁定键提示守卫」）。
  - HKCU Run 的 `Codex Provider Stability Guard` 指向的 `D:\Codex\.codex\hooks\codex-provider-stability-guard.ps1` 已不存在（provider-stability wrapper 已退役），每次登录只会白弹一个窗。已按任务管理器方式写 StartupApproved `03` 禁用，Run 值保留。
  - 4 个任务改后的 XML 除 Command/Arguments 外与改前逐字相同。
- 验收（09:57–09:59，在用户会话里跑隐藏的窗口监视器）：对照组（普通 pwsh 任务）弹出 WT 窗口并被捕获；改后的 4 个任务和快捷方式依次触发，没有出现新窗口，也没有新的 WindowsTerminal/OpenConsole 进程，4 个任务结果为 `0x0`，Defender 无检出。快捷方式拉起的漂移检查等满 300 秒，10:02:49 写入 `ok=True`。Run 项禁用和快捷方式在真实登录时的表现，还没有跨重启复验。
- 16:13–16:14 用受管的 `Get-ConsoleLaunchAudit.ps1` 和 `Watch-ConsoleWindows.ps1` 复核（脚本源在本仓 `managed/host-diagnostics/`，该机只放了副本 `D:\Codex\.codex\tmp\console-launch-audit-20261022\`，没有部署到 scripts）：审计为 clean，上面 4 个任务和快捷方式都判为 hidden；复验为 quiet，对照窗口被看到，4 个任务依次启动、快捷方式经 shell 打开，都没有出现新窗口。
- 回滚：该机 `D:\Codex\.codex\tmp\console-popups-20261022\rollback.ps1 -Stage D:\Codex\.codex\tmp\console-popups-20261022`，不带 `-Apply` 只演练；改前 XML、快捷方式与回执在同目录 `backup\`。
- 同日按用户要求禁用（未删除）计划任务 `Hermes双向同步`。它每小时一次，用裸 `pwsh.exe` 启动，不带隐藏参数；之前每次都以 `0x80070002` 起不来，一旦能解析到 pwsh 就会每小时弹一次窗。禁用后导出的 XML 只多了 `Settings/Enabled=false`。家里的 Hermes 已于 2026-09-02 退役删除，该机 `D:\hermes-data` 仍在，未处理。恢复用 `Enable-ScheduledTask -TaskPath '\' -TaskName 'Hermes双向同步'`，改前 XML 在该机 `D:\Codex\.codex\tmp\hermes-task-disable-20261022\before.xml`。
- 未处置，待用户决定：
  - IFEO 路由器会拦截第三方的 `powershell.exe` 调用（UniGetUI、O+Connect、GameViewerServer、RadeonSoftware 等），`powershell-ifeo-router.log` 已有 153 MB。这些调用会不会闪窗，没有验证。
  - `D:\Codex\tools` 整棵树和 `D:\Codex\.codex\scripts` 对 Authenticated Users 可写，这是原有问题，本次未改。以最高权限运行的 `CodexStoreUpdateHealthGuard` 原本就从这两处加载 pwsh 7.6.5 和它的脚本；改后会先经过同一棵树下的 pythonw，可被改写的位置仍不超出这两处。
- 在该机操作的注意点：SSH 会话里 `USERDOMAIN` 是 `WORKGROUP`，注册计划任务的 UserId 要用令牌名 `BAKER\14224`。pwsh 里的 `Get-MpThreatDetection` 要经 WinCompat 拉起 Windows PowerShell 5.1，会被路由器拦下，改用 CIM 命名空间 `root/Microsoft/Windows/Defender`。TaskScheduler/Operational 日志未启用，只能看 `LastTaskResult`。
- 证据：家里 `D:\agents\run-evidence\study-console-popups-20261022\`；16:13 的复核在 `D:\agents\run-evidence\console-launch-audit-20261022\`。

## 远程输入锁定键提示守卫（RemoteInputLockOsdGuard）

- 用途：远控（UU 手机键盘）输入会触发本机 Lenovo 热键驱动和 Logi Options+ 的大小写锁定提示，根因见宿主 `host-runbook\remote-control.md` 的 Remote Control Input OSD 节。该任务属 Codex 自有（脚本时间戳和每日触发的起点都是 2026-07-10），在登录、解锁、远程连接时和每天 04:35 运行，检查并修回：
  - Lenovo 服务 `LenovoFnAndFunctionKeys`：大写提示关、数字锁定提示保留（`VantageToast` 下 `ShowCapslkOSD=0`、`ShowNumlkOSD=1`，经服务控制码 141、147 下发）；当前锁定驱动版本 `2.2.2611.7`（2026-12-29 由原 `2.1.2602.8` 实测升级核验），版本不符算健康检查失败。
  - 用户的 `HKCU\Software\Lenovo\LenovoUtility\SendCaplkFlag=0`，`LenovoUtilityID` 启动任务保持禁用（State=1）。
  - Logi Options+ 的 `settings.db`：`lock_notifications_enabled=false`，`notifications_enabled` 保持 true；先备份，再在一次 SQLite 事务里改写。
- 文件都在 `D:\Codex\.codex\protected\remote-input-lock-osd\`：
  - `Repair-RemoteInputLockOsd.ps1`：任务带 `-Repair -Json -NotifyOnFailure` 运行；不带 `-Repair` 时只检查。
  - `Rollback-RemoteInputLockOsd.ps1`：开头先禁用该任务，正在运行时停止它；其余步骤运行前先读脚本确认。
  - `engine\`：受保护的 PowerShell 7.6.3 副本。
  - `state\latest.json`：每次运行原子写入的结果。
  - `temp\`：脚本把 TEMP、TMP 指到这里。
- ACL（2026-10-22 读回）：根目录关闭继承，SYSTEM、Administrators 和 `Baker\14224` 完全控制，Users 只读与执行；`engine\` 继承根目录；`state\` 关闭继承，只有 SYSTEM、Administrators 和 `Baker\14224`。Authenticated Users 对这棵树没有写权限，所以隐藏启动选了 `conhost --headless`，没有改走 Authenticated Users 可写的 python 目录。
- 怎么看结果：任务结果恒为 `0x0`，以 `state\latest.json` 为准。`ok` 是总结论，`actions` 列出本次做了什么，`before`、`after` 下各有布尔检查项 `checks` 和实际值 `values`（含 `driverVersion`），失败时 `error` 非空。脚本失败时退出 1，并用 `msg.exe` 给当前用户发一条显示 90 秒的消息，内容含状态文件路径；没有交互会话、收不到消息时，状态文件仍是唯一依据。
- 2026-10-22 16:14 那次运行：`ok=true`，before 和 after 的检查项全部通过，驱动版本 `2.1.2602.8`。
- 2026-12-29 16:42 适配升级：实测新驱动 `2.2.2611.7`（`lenovofnandfunctionkeys.inf_amd64_9489e722ecb9b4a5`）仍包含 `ControlShowOSD`/`VantageToast`/`ShowCapslkOSD`/`ShowNumlkOSD` 键值且服务控制码 141/147 正常生效；备份原脚本至 `D:\Codex\.codex\backups_state\study-env-migration-20261229\osd-before\Repair-RemoteInputLockOsd.ps1` 后原地更新 `$expectedDriverVersion = '2.2.2611.7'`（保留原受保护 ACL），经受保护 `engine\pwsh.exe` 实跑 `-Repair -Json` 退出码 0，`state\latest.json` 返回 `ok=true` 且 13/13 检查项全过。

本页身份审计日期为 2026-08-26；PowerShell 受管版本目录于 2026-09-08 再核（7.6.3/7.6.4/7.6.5 均在，此前「7.6.5 不存在」的结论已作废）；Teams 与工作账户处置日期为 2026-09-01，Teams 彻底移除（含 Machine-Wide Installer）于 2026-09-08；UU 更新约束与防复发于 2026-09-07 再核，2026-09-24 增补代理环境变量根因与 v2rayN 自启防复发；开机/唤醒黑框处置、远程输入锁定键提示守卫说明与 SSH 执行事实于 2026-10-22；Kryptex 专属分流与验收于 2026-10-28；Clash Verge `\Clash Verge` 自启任务补齐与 UU 远程 4.48.4.6020 恢复于 2026-11-26；六域环境剥离与跨机入口切换于 2026-12-29；0.39 GHz 锁频治理、电池防抽干休眠、Codex MSIX 目录回迁、左移守卫与锁屏免解锁 Tailscale 无人值守于 2026-12-30。数量、进程和任务状态属易变事实，操作前必须实时复核。

## 2026-12-30 0.39 GHz EC 锁频治理、电池休眠保护、MSIX 回迁与锁屏免解锁可控

- **0.39 GHz 锁频根因与恢复**：2026-12-29 23:02 断电后因本机原关闭休眠、`STANDBYIDLE DC=0`、`BATACTIONLOW DC=0`、`BATLEVELCRIT=2%` 且 `GameViewer`/`KryptexService`/`ChatGPT`/音频持续持锁，Modern Standby 整晚 8.32 小时零深度休眠（`DripsResidency=0`，约 `7.9 W`）将电池从 `95.1%` 抽干至 `2.6%`；次日 09:02 极限低电插电唤醒触发 ThinkBook 16 G4+ ARA（AMD Ryzen 5 6600H）EC 硬件 `BD PROCHOT` 锁存，全核死锁在 `~391 MHz`（`11.85%`），拔插电源与重启 `LITSSVC` 均未解除，经一次完整软重启后恢复至 `3,384–3,709 MHz`（`102.5%–112.4%`），同期 `C:\pagefile.sys` 收敛为 `2,048 MB`（`TempPageFile=null`）。
- **电池防抽干与休眠策略**：备份原平衡方案至 `D:\Codex\.codex\backups_state\study-lag-fix-20261230\scheme-balanced-before.pow` 与 `power-before.json`；启用休眠（`powercfg /h on`，`C:\hiberfil.sys 5.48 GB`）并关闭快速启动（`HiberbootEnabled=0`）；仅调整直流（电池）项且保持交流（插电）全项不变：`STANDBYIDLE DC=600s`、`HIBERNATEIDLE DC=1800s`、`LIDACTION DC=2`（休眠）、`BATLEVELLOW DC=20%` / `BATACTIONLOW DC=2`（休眠）、`BATLEVELRESERVE DC=15%`、`BATLEVELCRIT DC=12%` / `BATACTIONCRIT DC=2`（休眠），并添加 `powercfg /requestsoverride PROCESS KryptexService.exe SYSTEM`。
- **MSIX `OpenAI.Codex` 目录回迁**：停止 `ChatGPT.exe` 后移除 `C:\Users\14224\AppData\Local\OpenAI\Codex` 跨卷 Junction（未删源），将 `D:\Codex\AppData\Local\OpenAI\Codex` 完整拷回为 C 盘实体目录并校验 `2,464` 文件 / `344` 目录 / `1,590,160,540` 字节 100% 一致（保留 D 盘原副本作回滚，保留 `C:\Users\14224\.codex` Junction）；重启后 `ChatGPT.exe` 运行下 `NtFC` 稳定在 `0.002–0.006 MB`（`+0.000 MB`）。
- **锁屏免解锁远程控制**：实测自习室 Wi-Fi（`行知自习室3_5G`，All-Users 自动连接）可直连 `controlplane.tailscale.com`（`200 OK / 796 ms`）与 DERP，无需额外代理；此前锁屏断连仅因 Windows Tailscale 未启用无人值守模式（`ForceDaemon=false`）。已执行 `tailscale set --unattended`（`ForceDaemon=true`）并为 `sshd` 补齐 `sc failure` 崩溃自动重启（`5s / 15s / 30s`，`failureflag=1`；备份见 `unattended-before.json`）。09:49 真实重启后在未解锁锁屏态下约 71 秒内自动经 `Tailscale` 直连（`directEstablished=true`）+ 严格 SSH 与 `GameViewerService`（UU 远程）双通验收。
- **左移健康守卫（`CodexStudyHealthGuard`）与诊断部署**：部署 `D:\SysTools\study-health-guard\study_health_guard.py`（源码归口 `managed/host-diagnostics/study-health-guard/`，SHA-256 `8d0764d1...c9205`；`SYSTEM` 无窗 `pythonw.exe` 计划任务，开机 +45s 与每 5 分钟运行，状态落 `D:\SysTools\study-health-guard\state\latest.json` / `ALERT-STUDY-HEALTH.json`），统一监控 3 处 MSIX Codex 路径、`NtFC >= 256 MB`、交流态 `0.39 GHz` PROCHOT 锁频（`<25%` 且 `<80 °C`）、休眠与电池策略漂移、`Tailscale --unattended`（漂移自动自愈）与核心服务存活（异常自拉）、`hibernateReady`（实机 `SYSTEM` 任务验证默认 `shutdownPrivilegeWasEnabled=false` → 经 `AdjustTokenPrivileges(SeShutdownPrivilege)` 实时提权 `ok=true / err=0` 且 `IsPwrHibernateAllowed()=true`），并在直流电量 `<=15%` 时经提权 `SetSuspendState` + `shutdown.exe /h` 双重兜底强制休眠；同步部署新版 `D:\Codex\.codex\scripts\Get-LocalPerfSnapshot.ps1`（SHA-256 `b3fb5d03...839f`）并实机验收 `cpuClock` 正常输出，旧 D 盘副本 `D:\Codex\AppData\Local\OpenAI\Codex`（`1.52 GB` / `2,464` 文件）已受管回收至 D 盘回收站。证据：`D:\agents\run-evidence\study-lag-fix-20261230\`。

## 2026-12-29 自习室六域环境剥离、仓库证据归位与 C 盘全量减负

- **六域剥离与工具链修复**：对齐家里 `jia-li` 2026-12-28 六域架构，新建 `D:\Dev`、`D:\UserData`、`D:\agents`、`D:\SysTools`、`D:\Temp`，将原 `D:\Codex\tools\*`（`PowerShell\7.6.3`/`7.6.5` + `current` junction、`python\3.14`/`3.13`、`dotnet`/`dotnet-home`、`nodejs`、`git`、`uv`、`cmake\4.3.3` + `current` junction、`gh`、`android-platform-tools`、`sqlite`、`bin`）、`.cargo`/`.rustup`/`npm-global`、`codegraph`/`serena`/`agent-reach\venv` 与 `.config`/`.cache` 完整迁至对应域并完成 49 枚 `uv` PE trampoline、10 枚 `distlib` exe、34 份文本配置及 `a-stock-data` venv 修复。
- **仓库、证据与交接同卷归位**：`D:\Codex\projects\` 下全部 25 个仓库（含 `统一环境`）同卷 rename 至 `D:\agents\projects\*`（移除空旧壳 `D:\Codex\projects`）；原旧根 `D:\Codex\.codex\run-evidence\` 下全部 101 项证据（`7.50 GB`）同卷 rename 至 `D:\agents\run-evidence\*`（按方案 §3 保留空旧壳）；`D:\Codex\handoffs\` 下 20 项迁至 `D:\agents\handoffs\*`；`D:\Codex\tmp\mobile-remote-permission-parity`（`4.68 GB`）同卷移至 `D:\agents\tmp\` 保留；同步更新 `install_skill_guarded.py`、`invoke-safe-tree-delete.ps1`、`Repair-CodexStoreUpdateHealth.ps1`、`start-serena-mcp.cmd` 与 `hooks\lib\CodexHookRuntime.ps1`。
- **IFEO、计划任务与跨机入口切换**：更新 `D:\Codex\.codex\` 脚本与源仓 `D:\Codex\local-overrides\codex-local-patches\`（6 份路由脚本 + `verify.ps1`），将 `HKLM\...\IFEO\powershell.exe\Debugger`、`Codex UU Bak Upgrade Align`、`CodexPwshRouterDriftCheck`、`CodexStoreUpdateHealthGuard` 与启动快捷方式 `Codex pwsh router drift check.lnk` 全部切换至 `D:\Dev\runtimes\`，实测 `check-router-drift.ps1 -NoNotify` `ok=true`；受保护的 `RemoteInputLockOsdGuard`（`protected\remote-input-lock-osd\engine`）保持未动。User/Machine `TEMP`/`TMP` → `D:\Temp`，XDG/开发缓存与 `~/.npmrc` 指向 `D:\UserData` 与 `D:\Dev`。因 `D:` 盘（Disk 1 梵想 NVMe）启用了 BitLocker 2.0（`XTS-AES 128` 100% 加密 + 自动解锁），`smss.exe` 早期建页面文件早于副盘自动解锁会导致回退并弹窗（2026-12-29 16:26 重启实测 Event 24641），故虚拟内存保留在由 TPM 预启动解锁的 `C:` 盘并收敛为 `C:\pagefile.sys 2048 16384`（取代原 `17 GB` 自动管理，并清理 D 盘未挂载孤立 `8 GB` `pagefile.sys`）。家里 `Invoke-OfficeRemote.ps1 -Target study` 已切至 `D:\Dev\runtimes\PowerShell\7.6.3\pwsh.exe`，`Invoke-RemotePython.ps1 -Target study` 默认解释器已切至 `D:/Dev/runtimes/python/3.14/python.exe`。
- **C 盘减负、受管回收与跨重启实测**：经 `Invoke-MeshFastTransfer.ps1` 部署 `D:\Codex\.codex\scripts\Invoke-ManagedRecycle.ps1`（SHA-256 校验一致）；将 24 项 C 盘可迁 `AppData`/用户目录（`QQLive`、`baidu`/`baidunetdisk`/`BaiduYunGuanjia`、`xwechat\{radium,xplugin}`、`WeChat`、`LarkShell`、`Doubao`、`DingTalk`、`Quark*`、`.cc-switch`、`.cargo` 等共 `21.71 GB`）校验零缺失迁至 `D:\AppData-Moved\`/`D:\UserData\.cache\` 并建原路径 Junction（`24/24` 核验通过），归档 `Documents.backup-parent-junction-20260609-1710`（`3.79 GB`）与旧 `C:\Users\14224\Downloads` 至 `D:\Users\14224\迁移归档\`，重定向 `Pictures`/`Videos`/`Music` 至 `D:\Users\14224\*`（全部 6 项已知文件夹均落 D 盘）。随后经 `Invoke-ManagedRecycle.ps1` 分桶受管回收并清空 C 盘旧副本、8 项绿灯更新缓存，以及 D 盘 8 个退役目录、约 `35 GB` 历史 `proc-macro-srv*`/`tmp*`/`cargo-*` 编译缓存与 `8 GB` 孤立 `D:\pagefile.sys`：实测 `C:` 可用空间由 `328.48 GB` 升至 **`358.68 GB`**（下次正常重启生效 `2–16 GB` 范围后预计 `~372 GB`），`D:` 可用空间由 `678.11 GB` 升至 **`696.31 GB`**（`+18.20 GB`），双盘回收站 `0 B`；16:26 真实重启后 `Codex UU Bak Upgrade Align`、`CodexStoreUpdateHealthGuard`、`Clash Verge` 均按新路径自动跑通（`lastResult=0`/Running），`runtime_migration_audit.py` 复扫 799 文件 `findingCount=0`，8 项 CLI 冒烟及 `sshd`/`Tailscale`/`Clash Verge`/`GameViewer`/`Kryptex`/`O+Connect`/`ChatGPT`+`codex`/`UniGetUI` 全部在线。自习室回滚基线位于 `D:\Codex\.codex\backups_state\study-env-migration-20261229\`，家里证据与总结见 `D:\agents\run-evidence\env-governance\20261229-study-env-migration\SUMMARY.md`。
