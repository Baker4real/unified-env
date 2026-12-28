# Antigravity Third-Party Addons Reconciler

Automated, version-agnostic, fail-closed reconciler that keeps Antigravity's third-party overlays intact across official Antigravity updates without disabling auto-updates or writing new files to `C:\`.

## Managed Overlay Layers

1. **WSL guard** (`dist/wsl.js`): skips `wsl.exe` calls when no WSL distribution is registered and sets `windowsHide: true` (works alongside the host-level IFEO stub guard in `D:\Codex\tools\wsl-guard\`); the offline behavioral gate allowlists 2.41+ `dist/wsl.js` dependencies (`electron`, `string_decoder`, `./authBootstrap`, `./loginShellEnv`, `./loginShellPolicy`) and fails closed on unaudited `require(...)` calls.
2. **desktop-zhcn** (`desktop-zhcn-v3.0.8`): extracts the embedded UI bundle from the installed `resources\bin\language_server.exe`, translates it into `state\language-<version>\agy_zhcn_ui_main.js` (offline defaults: `onlineTranslate: false`, `titleWriteBack: false`), patches `dist/customScheme.js` & `dist/loadingOverlay.js`, and redirects the `will-quit` hook to `state\post-quit-hook.json`.
3. **pulse** (`pulse-v1.3.2`, embed-only): injects the context capsule payload into `dist/preload.js`.
4. **context-viewer** (`context-viewer-v0.8.8`, meter-only): mounts `contextMeterAPI` and the 21 overlay files with resilient single-match hub-navigation anchor detection (`loadHubWindowUrl` / `win.loadURL`), full D-drive state redirection (`state\context` for `accounts_v1.json`, `modules.json`, `pricing_ledger_v1.json`, `account_ledgers\`, `custom_plan_v1.json`, and `token_usage_archive_v1/v2.json`), bounded corruption/repair backups (`.corrupt.bak.json` size+mtime deduplication in `dist/meter-storage.js` and single conditional `.bak-pre-elv89.json` in `dist/meter-collector.js` so corrupt or live ledgers never accumulate timestamped copies), Electron host `process.execPath` binary discovery for `dist/meter-enhance.js` and `dist/meter-context-unlock.js` (so non-default D-drive installs locate `resources\bin\language_server.exe` without bypassing test isolation), and the Antigravity 2.34+ authenticated-bootstrap CSRF compatibility patch (`dist/local-api.js` resolves `authBootstrap` -> HTML `__APP_CONFIG__` -> CDP -> live same-origin `daemon/hub_*.json`; `dist/meter-collector.js` reuses it with 401 rotation; `dist/meter-renderer.js` falls back to `localStorage['agy_session_csrf_token']`, trims the Config tab down to standalone Auto Chinese Title controls with `btn-enhance-restart-ls` and title-only apply payloads, and alongside `dist/meter-core.js` parses native `zh-CN` effort labels (`无/低/中/高/极高/最大`), `· <window>` suffixes, `Neon`/`Helium`/`Orchestrator` families, and fail-closed single-Gemini-pool fallback so `#badge-quota` does not degrade to `未知` under 2.41+ native i18n). When `language_server.exe` is patched outside its embedded UI bundle (e.g., fixed-length prompt/title updates), `reconcile --apply` verifies that the embedded UI bundle and localized `agy_zhcn_ui_main.js` hashes remain unchanged before refreshing `active-build.json`'s `languageServerSha256` (`language-server-synced`), failing closed (`refused-language-server-ui-changed`) if the embedded UI changed.
5. **updater** (`dist/updater.js` relaunch hand-off & taskbar AUMID alignment): binds Electron's process `AppUserModelID` (`com.google.antigravity`, matching the official NSIS installer's `WinShell::SetLnkAUMI`) and `BrowserWindow.setAppDetails` (`relaunchCommand` -> `LaunchAntigravity.exe`, `appIconPath` -> `Antigravity.exe,0`) before any window opens so pinned taskbar shortcuts and post-update relaunched windows always merge into a single taskbar icon; when `state\post-quit-hook.json` and `D:\Apps\Google.Antigravity.Local\LaunchAntigravity.exe` are present on Windows, suppresses NSIS `--force-run` (`autoRunAppAfterInstall = false`) for silent updates and spawns `post-quit-reconcile.mjs --relaunch` (via Node.js `windowsHide: true`) once the installer launches. On interactive (`isSilent = false`) menu updates, electron-builder's NSIS `oneClick` installer preserves `ShutdownBlockReasonCreate` and unconditionally invokes `Start Menu\Programs\Antigravity.lnk` (`LaunchAntigravity.exe`) via `ExecShellAsUser` right before exiting; `PostQuit` heals shortcuts upfront, holds `Local\AntigravityAddonsReconcileMutex` while reconciling all addon layers in place on the unlocked `app.asar`, and coordinates with the waiting `LaunchAntigravity.exe` (`-Mode Apply` 120 s mutex wait, `RunHiddenReconciler` 150 s timeout, and duplicate-relaunch suppression when `LaunchAntigravity.exe` is already queued) so Antigravity opens once with proxy + all addons active on the very first launch.

Each layer runs independent syntax (`node --check` + `vm.Script`) and offline behavioral gates. If an upstream update changes an anchor for one layer, that single layer degrades cleanly (`skipped`) while other verified layers still apply and official Antigravity stays bootable.

## Automatic Triggers

- **Pre-launch fast-path (`D:\Apps\Google.Antigravity.Local\LaunchAntigravity.exe`)**:
  - Normal launches: checks the installed archive and recorded language server hashes. An applied language layer also requires the current `state\language-<host version>` directory and the recorded UI hash. The launcher derives the file path locally, not from the receipt.
  - Pre-staged update: checks the target and candidate hashes and the same language requirements before swapping `state\pending-app.asar` into `resources\app.asar`. An invalid language path or bundle goes to cold reconciliation, not promotion.
  - Cold update (no pre-staged build, no desktop window running): runs `Sync-AntigravityAddons.ps1 -Mode Apply -Quiet` before launch.
  - Strictly fail-open: any error is ignored so Antigravity always starts.
- **Post-quit hook (`state\post-quit-hook.json` -> `post-quit-reconcile.mjs`)**:
  - Triggered by Antigravity Electron `will-quit`.
  - Exits immediately on normal quits when no updater is running and `app.asar` is already up to date.
  - After an in-app update, waits up to 90 s for NSIS (`Antigravity-x64.exe`) to finish, builds & verifies the new combined `app.asar` (swapping immediately if unlocked or pre-staging `state\pending-app.asar` if NSIS already relaunched Antigravity), and heals Start Menu / TaskBar / Desktop shortcuts back to `LaunchAntigravity.exe` with `System.AppUserModel.ID = com.google.antigravity`.

## Manual Commands

```powershell
# Check or deploy repository sources + compiled LaunchAntigravity.exe to live D: targets
& 'D:\agents\projects\统一环境\managed\host-diagnostics\antigravity-addons\Deploy-AntigravityAddons.ps1' -Mode Check
& 'D:\agents\projects\统一环境\managed\host-diagnostics\antigravity-addons\Deploy-AntigravityAddons.ps1' -Mode Apply

# Check current state, official backup, and shortcut targets
& 'D:\agents\hosts\antigravity\addons\Sync-AntigravityAddons.ps1' -Mode Status

# Reconcile immediately (or pre-stage if Antigravity is running)
& 'D:\agents\hosts\antigravity\addons\Sync-AntigravityAddons.ps1' -Mode Apply

# Rebuild cleanly from immutable official backup (e.g., after upgrading a local addon)
& 'D:\agents\hosts\antigravity\addons\Sync-AntigravityAddons.ps1' -Mode Rebuild -StageOnly

# Roll back to the immutable official app.asar.<version>.original (close Antigravity first)
& 'D:\agents\hosts\antigravity\addons\Sync-AntigravityAddons.ps1' -Mode Rollback

# 在仓库根目录运行 CI 回归，包括合成跨版本更新与登记诊断
node managed/host-diagnostics/antigravity-addons/antigravity-addons.test.mjs

# 在仓库根目录运行官方 2.34.0 载荷离线演练
node managed/host-diagnostics/antigravity-addons/test-reconcile-addons.mjs --e2e

# 在仓库根目录检查现役归档，不解包、不启动客户端
python -B -I ./managed/host-diagnostics/asar_extract.py grep 'D:\Apps\Google.Antigravity\resources\app.asar' 'auto-learned-translations|agy_zhcn_ui_main' --paths '^dist/customScheme\.js$'
```

## 迁移后黑屏只剩顶栏

先在本轮启动日志中找 `ENOENT` 和 `agy_zhcn_ui_main.js`，再运行上面的 `Status` 和归档检索。顶栏独立加载，`langUiExists=true` 只代表新目录里有文件。检查 `agy-zhcn://bundle/main.js` 处理器从哪个目录读取脚本：Windows 默认目录、构建记录 `layers.language.stateDir` 和当前 `state\language-<宿主版本>` 应一致。若设置了 `AGY_ZHCN_STATE_DIR`，先核对实际进程的覆盖值；磁盘检查只验证打包时的默认路径。

已应用的受管语言层若路径不符、脚本缺失或指纹不符，`Status` 报 `language-degraded`；语言服务器也变化时读 `language-server-changed` 中的 `languageIssue`。冷启动 `Apply` 只从哈希匹配的同版官方原件重建，并要求原有插件层、内嵌界面和汉化脚本指纹保持一致。遇到重定向目录或校验失败，查看 `refused-language-repair` 的 `reason`，不要改写记录或把旧目录接回去。

迁移还要核对 `state\post-quit-hook.json` 的 `nodePath` 和 `daemonScript`、归档中的退出接力与 `state\context` 账本位置。手动恢复前先备份现役归档与状态，按下节流程分开验证待生效包和现役包。重开后确认主区域能显示内容，且新日志不再报同一文件缺失。

## 更新后中文界面变回英文

先判断磁盘上的汉化包，再核对当前窗口。两项检查都不会启动或重启客户端。在仓库根目录运行：

```powershell
& 'D:\agents\hosts\antigravity\addons\Sync-AntigravityAddons.ps1' -Mode Status
pwsh -NoProfile -File ./managed/host-diagnostics/antigravity/Get-AntigravityCustomizationStatus.ps1 -LanguageOnly -WaitSeconds 5
```

- `reconciler.status=language-degraded` 时先读 `languageIssue`（提取失败会附带内嵌 ZIP/标记/`i18n/zh-CN.json` 的具体根因；若同时触发 `language-server-changed`，`status` 与 `reconcile --dry-run` 仍保留 `languageIssue` 与 `skippedLayers`），同时可查 `reconciler.skippedLayers` 确认其他层（如 `wsl`）是否降级。核对语言层是否跳过、中文包能否读出且与构建记录的 SHA-256 一致，以及主窗口地址是否命中加载规则。旧的 `adopt` 记录没有中文包指纹，不能据此证明内容完整。
- `up-to-date` 表示磁盘检查通过，`pending-ready` 表示有包待生效。两者都不能证明窗口已显示中文。只有窗口检查返回 `status=verified`、`language=zh-CN` 才通过。`en` 或 `mixed` 表示读到英文或混合控件；`unknown` 时查看 `reason`，先确认已打开唯一主窗口并展开侧栏。不要为验证自动关闭用户窗口。
- Antigravity 2.39 的 `WINDOW_ORIGIN` 是 HTTPS，2.40 改为 HTTP；2.41.1 将前端文案迁至内嵌 `i18n/<locale>.json`（由 `enable-i18n` 门控，`main.js` 不再含 `"Automations"` 静态字面量），且 `index.html` 改为 `<script src="/main.js?v=<hash>">`。对账器在 vendor `runtime-bundle.mjs` 未命中时回退到受管 ZIP 校验提取（核验 `main.js` 唯一性、CRC32、`chrome.i18n.getMessage(` 标记与同包 `i18n/zh-CN.json`），同步启用原生 `zh-CN` i18n（兼容 2.41.1、2.42.0 含 `storageService` 以及 2.43.0 `enabled` 变量 + `autoSwitchMode` 尾参形态，并拦截运行期 `setEnabled(false)` 防止实验开关回退英文；记录于 `layers.language.hasZhCnCatalog` / `layers.language.nativeI18n`；若官方包存在 `i18n/zh-CN.json` 但原生 i18n 入口失配，`status` 会立即报 `language-degraded` 而非静默报告 `up-to-date`）并保留 `desktop-zhcn` 覆盖层与标题翻译，同时在 `dist/customScheme.js` 仅对 `127.0.0.1` 的 HTTP/HTTPS `/main.js*` 注册重定向并在回调内精确校验 `pathname === '/main.js'`。若将来入口或地址改变，先核对官方 `dist/constants.js`、`dist/customScheme.js` 与内嵌 `index.html` 的实际注册，再扩展测试。不要扩大到任意主机或全部脚本。

恢复前确认 `updateTarget.ready`、同版本官方备份及哈希，保留现有组合包与状态。除上节的资源路径或脚本修复外，普通 `Apply` 不会在已跟踪的降级包上重复叠加。经授权部署修复后，运行上方 `Rebuild -StageOnly`，检查 `appliedLayers` 和 `skippedLayers`，确认其他层不丢失。用户保存工作并正常退出后从原快捷方式启动，再复查磁盘和窗口。只有在接受撤下全部叠加层时才使用 `Rollback`。

## 菜单是中文，会话标题仍是英文

在仓库根目录检查本机受管安装。检查只用虚构标题，不启动窗口、不访问会话、不调用翻译服务。

```powershell
node ./managed/host-diagnostics/antigravity-addons/test-reconcile-addons.mjs --check-titles
```

`offlineTitles=passed` 表示已按构建记录校验中文包，并在离线环境执行了标题选择器、监听绑定与刷新去重；当构建记录含 `nativeI18n=true` 时同步校验包内存在唯一的同步原生 `zh-CN` 初始化入口与 `setEnabled(false)` 防回退守卫。`pending-ready` 检查待生效包，`up-to-date` 检查磁盘上的现役包。窗口是否已切换需在用户正常退出并通过受管启动器重开后确认。用 `Fixing UI bugs` 检查能否显示「修复界面问题」。已有中文、协调器默认名和词典规则未覆盖的标题保留原文。

若这项检查失败，先核实对应版本的 `settings.json`。离线验收要求 `onlineTranslate`、`titleWriteBack` 均为 `false`。后者控制持久化改名，显示译文无需开启它。再查 `layers.language.titleHooks`，`selector` 对应标题提取，`watcher` 对应新会话更新。旧记录缺字段时以实际包的检查为准。升级改变代码结构后，在 `patchConversationTitles` 和 `verifyLanguageLoader` 中同步适配，不直接改生成包。

仅重建标题时，中文包在归档外。若有待生效包，检查还会比对两份归档，仅允许 `dist/meter-manifest.json` 的 `updatedAt` 和随之重算的完整性信息变化。出现其他差异时按构建记录核对改动范围。包含其他插件更新的构建请另行验收。

## 更新目标与离线验收

`Status` 的 `updateTarget` 按 `Registry32`、`Registry64` 分别读取 HKCU 的 NSIS 产品 `InstallLocation` 和卸载登记。已验证的 2.34.0 每用户安装器在更新器未传入 `/D` 时采用产品键。`product-location-mismatch` 指向需要核对的产品键和实际目录，`uninstall-path-mismatch` 指向卸载目录或卸载程序路径。`machineRegistrationPresent` 提示存在同产品的机器级登记。`deployment` 给出受管磁盘路径和文件缺失、不可读或重解析点原因。

`running` 观察当前 Windows 会话的可见桌面。`desktop-not-running` 可与 `ready: true` 同时出现。`other-installation-running` 附带实际映像路径，`running-path-unverified` 表示读取不完整。`ready` 检查当前部署、两个登记视图和可见桌面的一致性。实际更新行为以对应版本安装器为准。

离线演练使用经签名核验记录绑定的 2.34.0 ASAR 和语言服务器副本，以及本机三个已安装的补丁包。测试在临时目录模拟安装器覆盖文件，用 Windows 文件句柄和夹具桌面进程模拟重开。启动器在发现可见夹具桌面时跳过晋升，关闭该进程后仍受文件锁约束。释放句柄后沿同一启动前入口晋升补丁，核对四层补丁和同版本原件备份。CI 用合成跨版本载荷验证相同状态转换。

## Paths & State

- Immutable official backups: `D:\Apps\Google.Antigravity.Local\app.asar.<version>.original`
- Active / pending metadata & per-version UI bundles: `D:\agents\hosts\antigravity\addons\state\`
- Audit receipts (`result.json` per sync run): `D:\agents\run-evidence\antigravity-addons\sync-*`
