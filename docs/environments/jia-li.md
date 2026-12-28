---
type: reference
title: 家里设备环境说明
tags: [设备, 家里, Windows]
intent: 记录家里设备的受控环境事实与差异
---

# 家里设备环境说明

## 设备身份

- 设备标识：`jia-li`
- Windows 主机名：`Baker`
- 统一环境仓库：`D:\agents\projects\统一环境`
- Codex 受管根：`D:\Codex\.codex`
- 2026-08-26 核验：按 Tailscale 登记复核，本机登记名为 `jia-li`（家里）；本文此前误标为
  `zi-xi-shi`（自习室），真正的 `zi-xi-shi` 是另一台独立 Windows 设备，其环境不由本文档覆盖。
- 主机名碰撞注意：`zi-xi-shi`（自习室）的 Windows 主机名也是 `Baker`（2026-08-26 审计）；
  hostname 不能作为设备区分依据，跨机操作以 Tailscale 登记名与 ssh-mesh 方向双锚定。

网络地址、SSH 用户、密钥路径、登录态和凭据属于调用端本地事实，不写入仓库；连接前必须从当前设备的本地配置重新确认。

## UU 远程

- 安装根：`D:\Program Files\Netease\GameViewer`，服务、`uuremote` 协议和卸载项都应指向这里。2026-10-28 现场核验：`bin` 下 GameViewer、Server、Healthd、Service、Upgrade 均为 `4.44.1.3978`，`GameViewerService` 为 Running，客户端、Server、Healthd 进程都在。
- 2026-10-27 UniGetUI 开着 `WinGetForceLocationOnUpdate`，把 4.44.1.3978 另装进 `D:\Apps\NetEase.UURemote`：服务留在原目录，协议和卸载项指向新目录，客户端启动即退出。10-28 已装回原目录并回收副本，经过与证据见 `D:\agents\run-evidence\unigetui-relocated-updates-20261028\`；该开关须保持关闭，约束见 host-runbook `shell-and-runtime.md` 的 UniGetUI 段。
- UU 远程设备名：`家里`；设备 ID：`aeawutisfya4t4ev`。
- 正式命令与文件传输走 OpenSSH/SCP over Tailscale；UU 只用于 bootstrap、诊断和受限救援。
- 2026-08-31 本机 `bak\` 下没有 `Upgrade.exe` / `aria2c.exe`，2026-10-28 安装根下已没有 `bak\`。应用内更新从 `bin` 启动下载器。自习室的 `bak` 回退约束见 `docs/environments/zi-xi-shi.md`，不要套到本机。
- 远程开机（WOL）边界（2026-11-24 核验）：网线必须接主板板载 PCIe 2.5G 口（`Realtek Gaming 2.5GbE Family Controller`，`RTL8125`），不能接外接 USB 2.5G 网卡（`RTL8156BG REV_3104` 驱动 `RTL8156Xx64.ndi.NT` 显式移除 `*WakeOnMagicPacket`，UU 远程会假通过「关机网络唤醒」而卡在「魔术封包唤醒」，且 USB 网卡不支持台式机 S5 关机唤醒）。板载网卡已启用 `S5WakeOnLan`、`*WakeOnMagicPacket`、`MSPower_DeviceWakeEnable` 与 `MSNdis_DeviceWakeOnMagicPacketOnly`（`wake_armed` 已在列），且已抓包证实主路由内置 UU 合作接口（`:16363/router`）与红米无线中继 `relayd -B` 可将子网广播魔术包送达物理 `lan2` 口；证据见 `D:\agents\run-evidence\wol-enable-20261124\summary.json`。华硕主板 BIOS `APM Configuration` 的 `Power On By PCI-E = Enabled` / `ErP Ready = Disabled` 及真实 S5 断电唤醒仍待重启后实测。
- 2026-12-14 防绕路与推流调优：Windows 防火墙新增 8 条 `Codex-UU-*` 规则（放行 `GameViewer.exe` / `GameViewerServer.exe` 全配置入站 TCP/UDP，并双向阻止其访问 Tailscale 网段 `100.64.0.0/10` 与 `fd7a:115c:a1e0::/48` 防借道海外 DERP）；对自习室的 `config\server\aeawutfrjia4s5i6.ini` 关闭 4K `super_screen`（`open=0`，回退至原生 `2560×1600`）；Clash Verge 同步 7 条 UU 远程直连规则（`20261214T091025Z-script`）。验收与回滚：`D:\agents\run-evidence\uu-remote-network-fix-20261214\RESULT.md`。

## Tailscale 与家庭 mesh

- 2026-11-10 修复前，tailscaled 对 `hkg`、`sfo`、`lax` 的 DERP 持续出现 EOF；只重启 Tailscale 服务无效。
- 当前服务级代理持久配置在 `HKLM\SYSTEM\CurrentControlSet\Services\Tailscale` 的 `Environment`：`HTTP_PROXY=http://127.0.0.1:17897`、`HTTPS_PROXY=http://127.0.0.1:17897`，以及 `NO_PROXY=127.0.0.1,localhost,100.64.0.0/10`。原回滚状态是该 `Environment` 值不存在。
- 此配置依赖 Clash mixed 端口 `127.0.0.1:17897`；该端口停止会影响家庭 mesh，不能把 Tailscale 服务仍在运行当作链路健康。
- 写入后已重启 Tailscale 服务并验收：办公室与自习室均恢复真实直连 pong，办公室严格 SSH 成功。最终事务证据为 `D:\agents\run-evidence\home-tailscale-repair-20261110\proxy-20261110-172744\result.json`，不采用此前已 rolled-back 的候选状态。本次只验证了服务重启，未做整机重启，开机后的持久恢复仍未验证。

## 网易爆米花

- 安装根：`D:\Netease\BaoMiHua`，与 UU 远程的 `D:\Program Files\Netease` 是两个目录。2026-11-06 重装后为 `1.2.2`。
- 2026-11-04 22:43 它的自动更新（1.2.1 → 1.2.2）先跑旧版卸载器删掉程序文件，新版没装上；11-06 重装 1.2.1 后当场自更新到 1.2.2，这次成功。时间线、排除项和未验证项见 `D:\agents\run-evidence\baomihua-vanished-20261104\README.md`。
- 再被删时直接运行 1.2.2 完整安装包 `C:\Users\WINDOWS\AppData\Local\BaoMiHua\other\BH_1469788759\BaoMiHua_Install_1220.exe`（2026-11-06 还在，md5 见上述 README）。
- 重装后任务栏、开始菜单图标空白是资源管理器的内存缓存：用 `D:/Codex/.codex/scripts/Restart-ExplorerShell.ps1` 的 Plan → Apply 重启资源管理器。

## Windows Terminal、PowerShell 与 WSL

- 2026-07-20 实测 Windows Terminal `1.24.11911.0` 已设为系统默认终端；其
  `defaultProfile` 为 `{5fb123f1-af88-5b5c-8953-d14a8def1978}`，对应
  `PowerShell 7` / `Windows.Terminal.PowershellCore`。系统委派值为
  `DelegationTerminal={E12CFF52-A866-4C77-9A90-F570A7AA2C6B}`、
  `DelegationConsole={2EACA947-7F5F-4CFA-BA87-8F7FBEEFBE69}`。
- PowerShell Store 包版本为 `7.6.5.0`，User PATH 已把
  `D:\Codex\tools\PowerShell\7.6.5` 放在首位。2026-08-18 新进程复核：
  `Get-Command pwsh.exe` 解析到该目录的 `pwsh.exe`，版本为 `7.6.5`；当前 Codex
  任务仍由既有 7.6.4 进程承载，需重启 Codex 后才会采用新 runtime。
- 2026-12-26 现役收敛：本机受管 PowerShell 7 现役路径与版本以
  `D:\Codex\.codex\docs\agent-guidance\host-runbook\shell-and-runtime.md` 为唯一真源（实测 `7.7.1`，旧 `7.6.5` 已被清理）；Codex Hooks（`managed/codex-hooks/host-preflight-manifest.json`、live `D:\Codex\.codex\hooks.json`）、`cursor-host-hook.py` 及相关脚本/测试已全部迁移至 `7.7.1` 并经 `Invoke-CodexHostHookReconciliation.ps1 -Mode Check` `7/7` 通过。同日 `tailcat` 经用户授权对 `D:\agents\projects\tailcat` 添加窄路径 Windows Defender 排除（全局实时防护保持开启）后升至 `v0.8.0`，详见 `D:\agents\projects\tailcat\AGENTS.md`。
- 2026-08-31 pwsh 7.6.5 收敛：计划任务 `Reconcile CC Switch Skill Links`、
  Windows Terminal 默认 profile、`.codex\scripts` 三处本机引用
  （`purge-explicit-retired-artifacts.cjs`、`retired-skill-menu-surface.cjs`、
  `Invoke-UuHeartbeatWatchdog.ps1`）、`sub2api-local-deploy` 三处启动/诊断脚本与
  Claude `settings.local.json` 已全部重指向 7.6.5；`PowerShell\7.6.3` 已经受管安全树删除
  清除。`PowerShell\7.6.4` 仅剩承载会话的宿主终端进程持锁，Apply 改名被锁闭锁，待该窗口
  关闭后按同一受管流程清除；证据见
  `D:\agents\run-evidence\env-governance\20260831-pwsh-765-consolidation\`。
  `Invoke-UuHeartbeatWatchdog.ps1` 的 `$remotePwsh` 指向远端主机上的 7.6.3 路径，
  属对端设备事实，不随本机收敛改动。
- 2026-08-31 同日：`D:\Codex\tools\python314-official-3.14.6`（零引用旧版副本）已经
  受管安全树删除清除；当时的 `python314-official` 实测为 3.14.7。现役 Python 入口与兼容例外见 `D:\Codex\.codex\docs\agent-guidance\host-runbook\shell-and-runtime.md`。悬空用户级 `GSD_HOME`
  （指向已不存在的 `D:\Codex\.gsd`）已删除。
- `D:\Codex\.codex\config.toml` 已设
  `integratedTerminalShell = "powershell"`。这表示 Codex 的集成终端使用 PowerShell；
  Codex 内部 PTY 和后台命令仍在应用内或隐藏运行，不应为每条命令新开外部 Windows
  Terminal 窗口。
- 2026-07-23 已在本机复现并修复 lifecycle hook/test 的 PowerShell 闪窗；当前
  `codex-state-preflight` 与三项 Serena live wrapper 已采用受管 hidden-console
  launcher。2026-08-27 起 `github-cli` 再次注册为 Codex `SessionStart` 生命周期钩，
  仍走现有 pwsh `.cmd`，不走 hidden-console launcher。实现、标准流与最终子进程无窗口验收
  合同见 `docs/specs/2026-07-11-host-hook-reconciliation-design.md`，本文不复制项目机制。
  实际 Codex Desktop 重启后的独立 180 秒观察窗内，新增可见 cmd、PowerShell、pwsh、
  conhost 或 Windows Terminal 窗口为 `0`。
- 2026-08-16 本机 Cursor 用户级 hooks 现役文件为
  `%USERPROFILE%\.cursor\hooks.json`，源在
  `D:\agents\projects\统一环境\managed\cursor-hooks\`。事件映射以
  `D:\Codex\.codex\docs\agent-guidance\host-runbook.md` 的 Cursor Host Hooks
  为准；不要把 Cursor 注册写进 Codex `hooks.json` 或 Cursor `settings.json`。
- 本机退役 Grok、ZCode、Kimi Code 和独立的 Kimi 桌面版。部署、验收和更新时不再安装这四项或重建其配置与钩子。
- 2026-08-26 本机 live 已从 Grok `SessionStart` 和 Cursor `workspaceOpen`
  拿掉 `serena-dashboard`；Grok live 也没有 `codex-state-preflight`。
  当时的 Grok 注册与受管源一致，命令路径为 `D:\agents\projects\统一环境`。
- 2026-11-07 按用户要求卸载了 WSL（连同 `Ubuntu`、`docker-desktop` 两个发行版）和
  Docker Desktop，`D:\WSL` 已删除，D-Radar 随之退役。`Microsoft-Windows-Subsystem-Linux`
  与 `VirtualMachinePlatform` 两个功能已关闭，重启后生效。记录与重启后的验收项见
  `D:\agents\run-evidence\wsl-docker-retire\20261107\RESULT.md`。

## .NET 默认入口

- 2026-12-28 现役复核：D 盘 .NET 10 SDK 已迁至 `D:\Dev\runtimes\dotnet\10.0\dotnet.exe`（SDK `10.0.404`），`D:\Dev\bin\dotnet.exe` 返回同一 `10.0.404`；UniGetUI 自定义路径 `C:\Users\WINDOWS\AppData\Local\UniGetUI\Configuration\ManagerPaths.json` 中的 `.NET Tool` 已指向 `D:/Dev/runtimes/dotnet/10.0/dotnet.exe`（原指向已迁走的 `D:/Codex/tools/dotnet/10.0/dotnet.exe`，失效时静默回退到 `C:\Program Files\dotnet\dotnet.exe` 的 `6.0.428`）。语言目录 `D:\Dev\dotnet-home`、`D:\Dev\dotnet-cli-home` 均在 `D:\Dev\` 域下（证据：`D:\agents\run-evidence\env-governance\20261228-npmrc-unigetui-fix\RESULT.md`）。
- 历史记录（2026-07-23 / 2026-08-31）：彼时裸 `dotnet` 解析到 `C:\Program Files\dotnet\dotnet.exe`（`6.0.428`），原 `D:\Codex\tools\dotnet` 缺少 SDK 且 `D:\Codex\.dotnet-cli` 作为独立 `DOTNET_CLI_HOME` 保留；上述旧根已于 2026-12-28 去合集化迁出至 `D:\Dev\`。

## 显示输出与窗口恢复

- 现役主路径（2026-12-15 改接并实测验收）：`Samsung Odyssey Neo G7`（32" 4K）改为经 **HDMI 2.1** 连接 `NVIDIA GeForce RTX 5070 Ti`（`DISPLAY\SAM72C1\5&30A33DEB&1&UID4352`，EDID `2D4C:72C1`），单路径激活模式 `3840 × 2160 @ 165 Hz`、`RGB` `10-bit`、`HDR=true`；原 DisplayPort 实例 `DISPLAY\SAM72B0\5&30A33DEB&1&UID4353` 已断开离线（`Present=false`）。改接动因：此前 DP 路径在 5 分钟熄屏超时（`VIDEOIDLE=300 s`）与 UU 远程虚拟屏 `GameViewer Virtual Display Adapter`（`ROOT\DISPLAY\0001` 下 `DISPLAY\DELD0E6\1&15ECD195&0&UID256`）长时挂载叠加时触发 `Kernel-PnP 1010` 意外移除，唤醒后仅虚拟屏显示；机制与证据见知识库《Windows DisplayPort 休眠掉线与 UU 远程虚拟屏占位排查》及 `D:\agents\run-evidence\display-dp-vdd-hdmi21-20261215\README.md`。
- 改接 HDMI 后须核对默认音频输出：2026-12-15 验收时默认播放端点切至 `Odyssey G7 (NVIDIA High Definition Audio)`（同机活动端点另含 `PlayStation Link Adapter` 与 `Realtek(R) Audio`），只读排查优先直跑受管脚本 `D:\Codex\.codex\scripts\Get-DisplayTopologySnapshot.ps1`。
- `DISPLAY1`、`DISPLAY2` 等编号会随拓扑重排，不能作为端口的持久身份。诊断时应使用 Windows CCD 的 target device path 与 `outputTechnology` 区分 DP/HDMI。微信或 CC Switch 点击后无主界面时，先检查顶层窗口的 monitor、`WINDOWPLACEMENT`、DWM cloaked 状态和恢复矩形，把窗口恢复到当前活动工作区后再调整显示拓扑。
- 更改拓扑前必须保存完整 CCD path/mode 基线和精确回滚数据；先临时应用并确认画面稳定，再持久化。若屏幕枚举只出现 `WinDisc` / GameViewer 虚拟显示，或 `GetDisplayConfigBufferSizes` 返回零路径，说明虚拟显示层正在干扰物理拓扑查询，此时不得写入持久显示配置。
- 历史记录：2026-07-18 曾验收 DP 主路径 `3840 × 2160 @ 165 Hz`（当时 HDMI target 保留但不活动），2026-12-15 已由上述 HDMI 2.1 主路径替代；后续操作仍须现场查询 live CCD，不以历史验收代替当前状态。
- 2026-12-23 长开机 DWM 泄漏二次复发治理与前置预警：连续运行 `18.04` 天后 `Odyssey G7` HDMI 2.1 在 `VIDEOIDLE=300 s` 下近 24 h 仍触发 14 次 `Kernel-PnP 1010` 意外移除并伴随 50 次 `LiveKernelEvent 1a8/1b8`，`dwm.exe` 再度膨胀至 `54.5 GB` WDDM 显存计数；单次提权重建 `dwm.exe` 后静置 6 s 增量为 `0.00 MB`。已将平衡方案交流超时调长为 `VIDEOIDLE=1800 s`（30 min）、`STANDBYIDLE=3600 s`（60 min），将 `QQLiveService` 设为 `Manual` 并通过 `StartupApproved\Run` 禁用 `EADM`、`MicrosoftEdgeAutoLaunch_*`、`BaiduYunGuanjia` 与计划任务 `\Ubisoft\Ubisoft Connect Background Update`（保留 `aura-lights-off.lnk` 及其他必需项），并部署无窗口只读预警脚本 `D:\Codex\tools\host-health-watchdog\check_host_health.py`（计划任务 `\Codex Host Health Watchdog`，已过 `Get-ConsoleLaunchAudit.ps1` 零发现验收）。证据见 `D:\agents\run-evidence\frostpunk-fix-20261223\evidence.md`。

## Aura 风扇灯自动关闭

- 登录后通过 `C:\Users\WINDOWS\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\aura-lights-off.lnk` 运行；该快捷方式只承载 Startup 兼容配置，目标直接指向 D 盘无控制台解释器 `D:\SysTools\asus-aura-hid\.venv\Scripts\pythonw.exe`，参数为 `"D:\SysTools\asus-aura-hid\turn_off_aura_hid_startup.py"`（工作目录 `D:\SysTools\asus-aura-hid`，2026-12-28 从 `D:\Codex\tools\asus-aura-hid` 迁出），不再经 `wscript.exe` 或 `Start-AuraLightsOffHidden.vbs` 中转。该 venv 含有必需的 `hidapi`。
- 此自动化只关闭 ASUS Aura / 风扇 RGB，不改变风扇转速或散热策略；不要在常规 Startup 清理中删除或改写快捷方式与 D 盘载荷。
- 2026-09-02：关灯运行时已从退役的 Hermes 树迁出。2026-12-24：改为快捷方式直调 `pythonw.exe` 并回收 `Start-AuraLightsOffHidden.vbs`，现场 HID 运行退出码为 `0`；灯光是否熄灭仍须用户目视确认。若修复或迁移，仍须同时核对启动器退出码与实际灯光状态。

## Codex provider 代理（后台）

- 此代理是 Codex 主机服务，不属于 Hermes 项目。脚本固定为 `D:\Codex\.codex\scripts\codex-provider-proxy.py`，日志固定为 `D:\Codex\.codex\logs\codex-provider-proxy.log`；现役官方 Python 运行时及验收入口以 `D:\Codex\.codex\docs\agent-guidance\host-runbook\shell-and-runtime.md` 为准。
- 入口源码位于 `D:\Codex\launcher\`，现役入口为 `D:\Dev\bin\codex.exe`（2026-12-28 迁出原 `D:\Codex\tools\`）。修改脚本或 launcher 后必须重新发布并核验现役入口，不能改动官方 Store/AppX Codex 二进制。
- launcher 只在 stdin、stdout、stderr 都连接真实终端，且 `TERM` 缺失或为 `dumb` 时，为官方 Codex 子进程设置 `TERM=xterm-256color`；重定向、GUI 和后台入口必须保留原值。修改该契约后运行 `tests\Test-CodexLauncherTerminalEnvironment.ps1`，并在不显式覆盖 `TERM` 的真实 PTY 中复验 `codex doctor --json`。
- 服务子进程必须以 `pythonw.exe` 和 `CREATE_NO_WINDOW` 后台启动；验收时检查 `/health`、`/v1/models`、窗口句柄为零且没有 `conhost.exe` 后代，不能通过关闭用户终端来掩盖问题。
- 不得把 proxy 或其日志放进已退役的 Hermes 树。`D:\hermes-data` 已于 2026-09-02 退役删除。

## 共享工具判定根

- 2026-12-28 本机（`jia-li`）完成 `D:\Codex` 去合集化六域重构（总证据与回滚：`D:\agents\run-evidence\env-governance\20261228-codex-debloat-final\SUMMARY.md`）：
  - `D:\Codex\` 仅留 Codex 强相关资产（`.codex`、`apps\codex_switch`、`codex-runtimes`、`launcher`、`projects`）及 3 个受 `safe-tree-delete\policy.json` 登记的临时根（`.tmp`、`temp`、`tmp`）。
  - 通用工具与运行时：`D:\Dev\`（`bin`、`runtimes`、`tools`、`.cargo`、`.rustup`、`dotnet-home`、`dotnet-cli-home`）；`C:\Program Files\PowerShell\7` junction 指向 `D:\Dev\runtimes\PowerShell\7.7.1`。
  - 全局 XDG 根：`D:\UserData\`（`.config`、`.local`、`.cache`）；非 Codex AI 宿主：`D:\agents\hosts\`；跨宿主工具：`D:\agents\tooling\`；硬件/系统守卫：`D:\SysTools\`（`asus-aura-hid`、`wsl-guard`、`host-health-watchdog`、`winrt-projection`）；User `TEMP`/`TMP`：`D:\Temp\`。
  - 迁移或升级 Python/uv/Node/CLI 运行时后的隐性硬编码审计入口：`managed/host-diagnostics/runtime_migration_audit.py`（检查 `pyvenv.cfg`、`uv-receipt.toml`、editable `.pth`/`direct_url.json`、`activate*`/`.cmd`/`.shim`、`distlib` `.exe`、`uv` Win32 资源型 trampoline、junction 目标，以及经 `--include-default-user-configs` / `--check-config-files` 覆盖 `~/.npmrc` 与 `UniGetUI\Configuration\ManagerPaths.json` 等用户配置文件）。
- `D:\hermes-data\.local` 与 `D:\hermes-data\.npm-global` 已随 Hermes 于 2026-09-02 退役删除；不得把它们恢复为共享工具根。

## CodeGraph 与 Serena

- CodeGraph 现役位于 `D:\agents\tooling\codegraph\`（2026-12-28 从 `D:\Codex\tools\codegraph` 迁出），受管 `current\bin\codegraph.cmd` 指向当前版本。
- Serena 现役 CLI 位于 `D:\Dev\tools\uv\bin\serena.exe`、`SERENA_HOME=D:\agents\tooling\serena`（2026-12-28 迁移后已重签 `uv` trampoline 资源并通过 `Invoke-CodexHostHookReconciliation.ps1 -Mode Check` 7/7 验收）。

## Codex 设备连接

- 已于 2026-07-16 在本机 Codex Desktop 的“连接”页确认：当前只显示“控制此电脑”和“SSH”。“控制此电脑”中的“添加”仅配对可远程控制本机的设备，不赋予本机控制其他电脑的能力。
- 若需要在另一台开发机上运行 Codex 任务，使用 SSH 连接。当前界面未提供“控制其他设备”的出站配对入口；该界面属于客户端和账号功能发布状态，升级、重新登录或改用其他设备前必须重新确认，不能当作跨设备能力保证。

## Skill 安装入口

- 活动 skill 根：`D:\Codex\.codex\skills`
- 受守卫安装入口：`D:\Codex\.codex\scripts\install-skill-guarded.ps1`
- 项目部署入口：`scripts\Deploy-SkillInstallGuarded.ps1`
- 本机 catalog：`D:\Codex\.codex\skill-catalog\catalog.json`
- 运行证据：`D:\agents\run-evidence\skill-install-guarded\`（2026-08-26 起从旧根 `D:\Codex\.codex\run-evidence\` 迁移至此）

不得把安装后的回写职责放入被安装的 skill，也不得直接修改 bundled `.system` 安装器。新安装或更新必须经过 decision manifest、`writing-for-agents` 证据、SOURCE/ledger、严格资源闭包和 catalog 后置校验；任一门槛失败都应回滚。

## Codex 主机 Hook 当前边界（2026-07-24）

- 2026-07-23 早些时候的 live Repair、SessionStart wrapper 与重启后监视器曾全部通过；同日稍后的只读 Check 曾返回 `ok=false`、`driftCount=1`，漂移类别为 `config`。这些都是历史验证快照，不代表当前配置持续保持一致。
- 2026-07-24 22:07 的当前验收先发现 `config` 单项 drift，随后通过 reconciler Repair 恢复；首轮 Repair 为 `ok=true`、`changed=true`、`driftCount=0`，证据位于 `D:\agents\run-evidence\host-hook-remediation\20260724T140626.793Z-c015fdca`。第二轮 Repair 为 `changed=false`，最终只读 Check 为 `ok=true`、`changed=false`、`driftCount=0`，8 项检查全部通过。后续操作前仍须重新运行 Check，不能把本条快照当作永久状态。
- 只有 reconciler 可以修复受管 Serena section 与 hook registration；不得依据历史 evidence 或本文手工重建它们，也不得手工写入 `approval_policy` 或 `sandbox_mode`。若 Repair 结果的 `registrationProjection` 出现 `restartRequired=true`，完整退出并重启 Codex 应用后再做运行时验收。

## Codex 生态组件更新（2026-12-17）

- 2026-12-17 按用户要求迁回 Google Antigravity「隔天更新」（sidecar `codex-ecosystem-update`）独立调度，沿用每周二、四、六 02:00（Asia/Shanghai），完整迁移原 DSH 任务的双机（家里和办公室）与 DSH 插件独立更新描述；DeepSeek Harness「更新全部 Skills 及相关组件」（`schedule-63f5fa9a-784b-4d62-8254-8f6ee9e4c770`）改为暂停，保留定义供回滚。备份和核验记录见 `D:\agents\run-evidence\env-governance\20261217-antigravity-takeover\`（2026-12-12 切至 DSH 的历史记录留在 `D:\agents\run-evidence\env-governance\20261212-dsh-takeover\`）。
- 2026-12-24 接入「双机硬盘垃圾清理与存储健康巡检」（`scripts/daily-update/storage-hygiene.py` + `finalize-run.py` `home-storage-cleanup` / `office-storage-cleanup` 必查门禁）：覆盖两台设备全部本地固定 NTFS 盘（家里 `C/D/E/F/G`、办公室 `C/D/E`，自动排除外接 U 盘），仅清理严格绿灯缓存与已取代旧版并经 `Invoke-ManagedRecycle.ps1` 自动清空非空回收站（已空盘只读 `EmptyCheck` 跳过零写入），硬保护 `E:\_bad_cluster_quarantine_20261209`、游戏目录、腾讯视频本体与黄灯用户/证据目录。
- 2026-12-27 明确 Antigravity 原生插件 `qiaomu-ui-learn`（2026-12-28 D 盘源码已由 `D:\Codex\.config\antigravity\plugins\qiaomu-ui-learn` 迁至 `D:\agents\hosts\antigravity\config\plugins\qiaomu-ui-learn` + `C:\Users\WINDOWS\.gemini\config\plugins\qiaomu-ui-learn`）纳入「隔天更新」持续跟新最新 `joeseesun/qiaomu-ui-learn-agy`（`main` / 正式 tag/release）范围：更新前备份回滚点，若上游尚未合入本地 `appOrigin: "agy-mcp-app"` 补丁则自动重放并重建校验，仅同步 C 盘静态元数据（保留指向 D 盘的 `mcp_config.json` 与 `plugin-data`），随后经 `RefreshMcpServers` 热重载 `qiaomu-ui-learn_app` 验收。
- 新会话按提示词真源 `D:\agents\projects\统一环境\docs\automation\daily-update-prompt.md` 在 `D:\agents\projects\统一环境` 执行更新并加载该项目规则。Codex Desktop 自动化 `codex` 保持 `PAUSED`，ZCode 的 `每日更新` 已从实时数据库删除，Windows 任务 `Cursor Daily Codex Ecosystem Update` 继续保持 Disabled。
- 2026-11-09 执行面裁决前的阻塞证据：`D:\agents\run-evidence\daily-codex-ecosystem-update\20261109-211825\RESULT.md`；旧 Codex 接管迁移证据：`D:\agents\run-evidence\daily-update-scheduler-migration\20261011-codex-takeover\verification.json`。
- 调度、证据入口和授权边界以 `D:\Codex\.codex\docs\agent-guidance\host-runbook.md` 的「Daily Codex Ecosystem Update」为准。
- 结果固定入口：`D:\agents\run-evidence\daily-codex-ecosystem-update\LATEST.md`。
- 不调用 PATH 上的 `agent` 作为更新执行器。

## GitHub CLI

- 官方二进制：`D:\Dev\tools\gh\bin\gh.exe`
- Codex 原生入口：`D:\Dev\bin\gh.exe`
- 配置目录：`D:\UserData\.config\gh`
- 检查与修复入口：`D:\Codex\.codex\hooks\codex-github-cli-guard.ps1`

守卫默认只读；只有显式 `-Repair` 才允许修改入口、环境或 health 状态。完整验收使用 `-Json -CheckAuth -Strict`，预期 `ok:true`、`authProbe.success:true`、`restartRequired:false`。GitHub 登录和认证验收必须在设备的交互终端执行；SSH 网络登录会话可能无法读取 Windows Credential Manager 中的 DPAPI 凭据，不能复制 token 或配置文件绕过该边界。

## Android 调试工具（2026-12-28 实测）

- 本机现役 `adb` 入口经 Scoop 安装在 D 盘：`D:\Scoop\shims\adb.exe` -> `D:\Scoop\apps\adb\current\platform-tools\adb.exe`（2026-12-28 实测 `Android Debug Bridge version 1.0.41` / `Version 37.0.3-16887417`）；历史上已不存在的旧 `adb.cmd` 路径仍不可用。本机默认不常驻 Android SDK / Build-Tools，临时构建时按需装入 `D:\agents\tmp\` 并显式把 `ANDROID_HOME`、`ANDROID_USER_HOME` 与 `GRADLE_USER_HOME` 指到 D 盘。
- 手机调试默认优先走无线 ADB；在 Antigravity `run_command` 隐藏桌面（`exebox`）下每次命令结束会回收 `adb` daemon，因此无线会话须在单条命令前显式重连目标地址再执行后续 `adb -s` 命令。
- 手机型号、序列号、私网地址、当前授权状态、已安装应用版本和密钥位置属于本地易变或敏感事实，不写入仓库，也不能从本页推断当前可访问范围。

## ASUS AI Suite 登录任务（2026-09-27）

- 登录弹窗「无法启动服务」和「远程过程调用失败」来自计划任务 `\ASUS\ASUS AISuiteIII`、`\ASUS\ASUS DIPAwayMode`，不是 Run 键。
- 2026-09-27 21:42 回读：这两项是 Disabled。`asComSvc` 仍是 Disabled。`LightingService` 仍是 Running / Auto。不要为了消弹窗把 `asComSvc` 改回自动启动。
- 禁用之后尚未重启，下次登录是否不再弹窗还没复核。回读：`D:\agents\run-evidence\aisuite-logon-popup-20260927\state.md`。

## 存储盘健康、自动维护与缓存路径（2026-11-24）

- `F:` 盘（`WD Blue SN580`）仍按故障硬件处理，`D:\agents\projects\misc\docs\handoffs\20261007T030716+0800-sn580-firmware-closeout.md` 的“已修复”结论作废；该盘与本机其他 PCIe 报错现状见 `D:\agents\run-evidence\sn580\` 下最新一次 `*-pcie-error-sweep` 的 `result.json`。
- `E:` 盘（`WD_BLACK SN770 1TB`）于 2026-11-22 实测 `SMART FAILED!`（`Critical Warning: 0x04`，12 个 `Unrecovered Read Error` 与 `disk 7` / `ClassPnP 502/505`），按故障硬件处理，禁止向 `E:` 盘写入重要数据；完整证据见 `D:\agents\run-evidence\sn770-e-smart\20261122T002500+0800-smart-audit\summary.json`。
- 每周六凌晨 02:00 自动重启计划任务 `\WeeklySaturdayReboot`（`SYSTEM/Highest` + `shutdown.exe /g` ARSO 自动登录锁屏恢复关灯与常驻项）：管理脚本在 `D:\agents\projects\misc\outputs\weekly-saturday-reboot-20261122\Manage-WeeklySaturdayReboot.ps1`，注册证据见 `D:\agents\run-evidence\weekly-saturday-reboot\20261122-register\evidence.json`。
- Antigravity `context-viewer` 账本与用量归档由 `reconcile-addons.mjs` 重定向至 `D:\agents\hosts\antigravity\addons\state\context\`（不再写 `C:\Users\WINDOWS\.gemini\antigravity`）；2026-11-24 仅改 `HKCU\Software\Tencent\QQLive\Download\path` 至 `D:\QLDownload\下载剧集快捷方式\`（`D:\agents\run-evidence\antigravity-addons\20261124-ledger-and-qqlive-closeout\summary.json`）。2026-12-24 复核发现腾讯视频 HLS 实际缓存目录由 `C:\Users\WINDOWS\AppData\Roaming\Tencent\QQLive\user.ini` `[Cache] Directory2` 经 16 轮 QQTEA（`Business.dll` 密钥）加密控制，此前仍在向故障 `F:` 盘回写 `F:\5c70d45702e0588a1bab2540a58ba378`（`8.47 GiB`）；已按用户约束保留腾讯视频本体且保持 Disk 2（`F:`）联机（Online），经 QQTEA 重写 `user.ini` 为 `D:\QLDownload\QQVideo.Cache\`、清理 `F:`/`E:` 残留下载键值并完成五盘绿灯清理与受管清空回收站（净释放 `+91.27 GiB`），证据与备份见 `D:\agents\run-evidence\home-storage-audit-20261224\SUMMARY.md`。

## 本机便携模拟器与 Switch 静态重编译目录（2026-11-26）

- `D:\Apps\Cemu`：便携模式运行，配置真源为 `D:\Apps\Cemu\portable\settings.xml`（根目录无 `settings.xml`）。
- `D:\Apps\TotK-Recomp` 与 `D:\Apps\BotW-Recomp`（`Savage Wind Recomp v0.6.0-alpha.6`）：均通过各自目录的无窗口原生启动器 `Start-TotK.exe` / `Start-BotW.exe`（桌面快捷方式指向启动器）将工作目录、数据根、`__GL_SHADER_DISK_CACHE_PATH`（`cache\nv-driver-cache`）与 `TEMP`/`TMP`（`cache\temp`）固定在 `D:\`，保持 `C:` 盘零缓存写入；便携模组管理器 `SWMM v0.2.0` 位于 `D:\Apps\SWMM\swmm.exe`。
- 本机可用 Win32 C 编译工具链：`D:\Apps\TotK-Recomp\build-kit\llvm\bin\x86_64-w64-mingw32-clang.exe`（含完整 MinGW-w64 系统导入库）；`D:\Apps\BotW-Recomp\zig\zig.exe` 为上游裁剪版重编译器运行时（不含 `user32`/`kernel32` 导入库，不可直接编译通用 Win32 程序）。
- 显示器（`Samsung Odyssey Neo G7` `SAM72B0` `3840×2160`，Windows HDR 校准 ICC `MHC2` 峰值 `2000 nits`）搭配 RTX 5070 Ti 的 `BotW-Recomp` 4K DLSS 4 + HDR10 配置与本机 `vk_precompiled.bin` 预编译验收快照见 `D:\agents\run-evidence\botw-recomp-retro-20261127\evidence.json`。

## 2026-12-24 旧技术替换与自动更新管理员终端

- PowerShell 7 版本联接与管理员终端：在 D 盘建立 `D:\Codex\tools\PowerShell\current`（指向当前活跃版本如 `7.7.1`，随 PowerShell 升级自动切换），Windows Terminal `PowerShell 7` 指向 `D:\Codex\tools\PowerShell\current\pwsh.exe -NoLogo` 且启用 `elevate: true`，桌面 `Windows Terminal（管理员）.lnk` 与任务栏入口自动以管理员打开最新版 `pwsh`；`D:\Desktop\Infinite Canvas.lnk` 同步切至 `current\pwsh.exe`。
- `D:\Codex\tools\bin` 清理与原生 PE shim：受管回收历史 `gh.cmd`、`gh.ps1`、`agent-browser.cmd`、`yt-dlp.cmd` 及 `node.exe.retired-24.19.0`；将 `claude`、`dotnet`、`bash`、`sh` 升级为原生 PE `.exe + .shim`，`cursor-agent.cmd` 改指 `PowerShell\current\pwsh.exe`；`Invoke-RemotePython.ps1` 与 `Invoke-CursorDailyCodexEcosystemUpdate.ps1` 升级至 `python315-official`。
- Serena 与三处 VBS 清零：`start-serena-mcp.cmd` 迁至 `start-serena-mcp.ps1`（经 `[Environment]::GetCommandLineArgs()` 原样透传 `--context=D:\...` 避免 `pwsh -File` 冒号拆分）并通过 `runtime-health.py mcp --query` 验收；三处 VBS 分别替换为 Node.js `post-quit-reconcile.mjs`、Aura `aura-lights-off.lnk` 直调 `pythonw.exe`（`asus-aura-guardian` Skill 已同步）与原生 WinExe `D:\Codex\tools\wsl-guard\wsl-disabled.exe`（HKLM IFEO 双视图实测 `wsl.exe --status` 返回码 `1`）。备份与回滚脚本见 `D:\agents\run-evidence\legacy-tech-modernization\20261224-155500\`。

## 跨设备同步与验收

1. 先同步本仓库的已提交默认分支，不复制调用端的 dirty worktree。
2. 从仓库源部署 wrapper，并确认部署文件与项目源文件哈希一致。
3. 运行严格资源闭包和 catalog dry-run；只有两者都通过，才把设备视为已同步。
4. 设备上的日志、临时 staging 和验证快照留在该设备的 D 盘 evidence 路径，不提交到仓库。

除另有注明外，本页审计日期为 2026-07-18；数量、哈希和工具版本属于易变状态，后续操作必须实时复核，不能把本页当作当前运行结果。
