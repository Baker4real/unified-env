---
type: reference
title: 微信开发者工具内置更新诊断
tags: [微信开发者工具, 更新, NSIS, 日志]
intent: 用有界只读入口定位内置更新阶段，并区分更新器与独立安装器证据
---

# 微信开发者工具内置更新诊断

适用于应用内提示更新、下载安装包后报错，或更新后版本没有变化的场景。目标是先定位失败阶段，不把下载完成、`shell.openPath` 成功或进程退出误写成安装成功。

## 只读入口

源码：`managed/host-diagnostics/Get-WeChatDevToolsUpdateDiagnostic.ps1`；部署后位于 `D:/Codex/.codex/scripts/`。传入已经核实的安装根和当前用户数据根，不读取登录存储，不启动或关闭应用，不运行安装器。

```powershell
$installRoot = '<已核实的微信开发者工具安装根>'
$dataRoot = Join-Path $env:LOCALAPPDATA '微信开发者工具'
& 'D:/Codex/.codex/scripts/Invoke-CheckedPowerShell.ps1' -ScriptPath 'D:/Codex/.codex/scripts/Get-WeChatDevToolsUpdateDiagnostic.ps1' -ScriptArgument @($installRoot, $dataRoot)
```

`-Since` 默认取当前时间前 24 小时；需要覆盖更早的更新时显式传入起始时间。入口依次核验：

1. `resources/app.asar.unpacked/package.json` 的实际安装版本，以及安装根在时间窗内的文件写入数量。
2. 用户数据根的 `LinkType` / `Target`，因此 junction 后的真实数据位置不会被误当成另一份配置。
3. 时间窗内每个用户分区最近三份**非空**日志，再合并取最近六份。新版重启日志和零字节日志不能遮住同一分区此前的更新记录。
4. `[updater]` 的下载完成、开始安装、安装器启动和应用退出调度四类固定事件，只返回事件类型、时间、日志路径与行号，不回显原始日志。
5. 从下载文件名识别版本，在同一分区的 `WeappCache/WeappApplication` 核对安装器是否存在，并回读大小、SHA-256 与 Authenticode 状态。文件名只接受 `wechat_devtools_<三段数字版本>_win32_x64.exe`；不匹配时 `path`、`fileName`、`version` 为 null，不回显原始片段。

输出最多 30,000 UTF-8 字节。`errors` 非空时顶层 `status=incomplete`；空结果、空日志和读取失败不得互相替代。

## 阶段判定

| `update.status` | 可以得出的结论 | 下一份证据 |
|---|---|---|
| `failed-before-launch` | 更新器在启动安装器之前已记录失败 | 按 `updater-error` 事件的行号做安全投影 |
| `download-completed-launch-not-observed` | 已下载，但没有不早于该下载时间的安装器启动事件 | 核对是否仍在等待用户操作，或是否另有更新器错误 |
| `install-started-launch-not-observed` | 已开始安装流程，但没有后续启动事件 | 按 `install-started` 行号安全读取前后文 |
| `app-quit-scheduled-launch-not-observed` | 只有退出调度等更新活动，没有可归属的启动事件 | 核对是否缺少更早日志，必要时扩大时间窗 |
| `launch-succeeded-install-not-confirmed` | 应用已成功把安装器交给 Windows shell；独立安装器结果未知 | 安装器弹窗原文、错误码或它自己的日志 |
| `launch-succeeded-version-matches` | 下载版本与当前包版本一致 | 仍需独立验证应用启动和所需功能 |
| `no-update-observed` | 当前数据根和时间窗内没有目标事件 | 核对数据根，再按需扩大 `-Since` |

只有严格匹配日志时间格式且不早于 `-Since` 的事件才推动阶段状态；畸形或未知时间可以保留为证据，但 `Time=null`、`InWindow=false`，不能驱动状态。最新的窗口内下载/开始安装事件是当前尝试锚点，与文件名能否解析无关；只有时间戳不早于该锚点的启动或错误事件才归入本次尝试。

`shell.openPath launched installer` 不是安装退出码。独立 NSIS 安装器此后的 UI、权限、文件占用和写入错误不在 Electron 主日志里；只有当前证据时，`externalInstallerError` 固定为 `not-captured`。不要据此猜测具体弹窗原因，也不要先扫 BAM、Prefetch 或整棵用户目录代替报错原文。

`install.recentWriteCount=0` 只表示时间窗内没有文件写入，不能单独证明用户取消、权限拒绝或进程占用。安装器签名有效只证明签名覆盖的字节与发布者身份，不证明安装执行成功。

## 安全读取命中行

`Read-BoundedProjection.ps1 -Contains` 使用 `OrdinalIgnoreCase` 固定子串，不解析正则。多关键词分别查询；已知事件行号时用 `-StartLine` 加小的 `-MaxRows` 读取，避免整份日志进入上下文。

真实更新日志先由本入口给出事件行号，再用有界脱敏入口读取该行，不直接输出原始 `Line`：

```powershell
& 'D:/Codex/.codex/scripts/Read-BoundedProjection.ps1' -LiteralPath $logPath -StartLine $lineNumber -MaxRows 1 -MaxValueChars 1000
```

`Select-String` 返回的是带 `Context`、`Matches` 等属性的 `MatchInfo`。对真实敏感日志只取 `LineNumber` 作导航，再交给上面的投影器；只有输入已确认可公开时，才可额外输出 `Line`。不要把整批 `MatchInfo` 直接送入 `ConvertTo-Json`。

## 验证

```powershell
& 'D:/Codex/.codex/scripts/Invoke-CheckedPowerShell.ps1' -ScriptPath 'D:/agents/projects/统一环境/tests/Test-WeChatDevToolsUpdateDiagnostic.ps1'
node 'D:/agents/projects/统一环境/scripts/Run-PowerShellTests.cjs' --module host-safety --profile diagnostics --only 'WeChatDevToolsUpdateDiagnostic' --list
```

测试覆盖启动与安装结果分离、更新器失败负控、同区重启日志与零字节日志、安装器哈希、原始敏感行不泄漏及输出预算。真实机器结论另存固定 `D:/agents/run-evidence/` 快照；测试通过不等于某次安装已经成功。
