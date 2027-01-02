# daily-update 辅助脚本

每日更新用的受管辅助脚本。`<outDir>` 为当次证据目录
(如 `D:\agents\run-evidence\daily-codex-ecosystem-update\<ts>`),脚本不写死时间戳目录。

## 更新入口与收尾（默认路径）

更新按现役包 identity 选入口：Store 产品使用下方 `store-update-gate.py`；需要管理员权限的已有 PowerShell 事务通过 `Invoke-ElevatedUpdate.ps1` 绑定显式阶段。官方客户端、运行时或随附插件刷新后执行 `post-update-closeout.py`，健康状态只读；检测到缺口且已有修复授权时才用 repair。审计结果统一由 `report-summary.py collect` 保存完整证据、返回有界摘要。各入口不创建新的更新授权、不启动 GUI，不卸载现役组件。

### Microsoft Store 身份预检

`store-update-gate.py prepare --config <当次.json>` 核对微软官方 Store manifest 的产品 ID、包系列、x64、user 和 msstore。Codex 另读 Store 产品事件、AppX 暂存事件及 Windows 的实际暂存路径和 Store 来源。记录新版的 `stage_record` 后才能走精确注册分支。`occupied_record` 存在时记录此前的 `0x80073D02`。暂无可注册暂存时走原有 WinGet `msstore` 入口，发现已知新版仍待注册时保持人工核查。主应用缺失时，已获恢复授权后显式选择 `install`。

配置：
~~~json
{"run_directory":"D:/agents/run-evidence/daily-codex-ecosystem-update/<yyyyMMdd-HHmmss>","product_id":"9PLM9XGG6VKS","source":"msstore","package_family":"OpenAI.Codex_2p2nqsd0c76g0","operation":"upgrade","rollback_archive":"store-rollback/ChatGPT-x64-<旧版本>.msix"}
~~~

~~~powershell
python scripts/daily-update/store-update-gate.py prepare --config <当次.json>
python scripts/daily-update/store-update-gate.py apply --config <同一当次.json>
~~~

Codex 升级前将独立取得的旧版官方 x64 MSIX 保存在当次目录（复用历史归档时只查 `daily-codex-ecosystem-update\*\store-rollback*\*`，不全根递归扫描 `run-evidence`）。`prepare` 比对归档签名、包身份及已安装旧版的 manifest、块映射、包签名、主程序。`apply_ready: true` 才可应用。`apply` 重验当次计划和归档 SHA-256，使用 `Add-AppxPackage -MainPackage <精确包名> -Register` 注册已证实的暂存包。精确服务和已知扩展宿主会暂时退出。发现其他应用进程时保留人工核查。

`installation_ok` 记录部署和注册观察。Codex 还须通过装载签名、沙箱服务镜像、实际插件采用及受管菜单和闭包验收。`official-client-refresh-pending` 退出 `2`，保留本次 Apply 收据，等待用户启动官方客户端。用新的回执名续验，避免重放安装。

~~~powershell
python -B scripts/daily-update/store-update-gate.py verify --config <同一当次.json> --receipt store-update/verify-after-client.json
python -B scripts/daily-update/codex-store-plugins.py --expected-appx-version <已注册版本>
~~~

独立插件探针为只读；手工直接调用官方 CLI 列举本地插件时带 `--no-daemon --disable remote_plugin`（如 `D:\Dev\bin\codex.exe --no-daemon plugin list --disable remote_plugin --json`），避免隔离 shell 中因守护进程缺失或远端插件目录拉取阻塞 30 秒以上。`codex-plugins` 发布单位必须同时绑定 `codex-plugin-adoption.json`（`equals: {"ok": true, "status": "verified"}`）和 `post-refresh/result.json`（`equals: {"ok": true, "status": "healthy"}`）。新流程可绑定同时包含这两项的 Store Apply 或 Verify 回执。修复失败并获准回退时，用 `store-update-gate.py rollback --config <同一当次.json>` 恢复旧注册包。保留 Apply 和 Rollback 的各自收据。另行核对应用配置中的版本化路径，以及回退后的客户端和插件行为。

### HTTP 发布包元数据

检查发布包长度、时间或摘要型 ETag 时使用 `python -B scripts/daily-update/http-metadata.py <公开无参数URL>`。默认遵循本机代理，显式直连加 `--direct`。输出只含 HTTP 状态码和通过格式检查的长度、UTC 时间、32 或 64 位十六进制 ETag。发生重定向或 HTTP 错误时只记录状态码，其他网络失败只记录固定错误码。包身份由请求前确定的官方产品和版本绑定，归档仍须独立验签。

### 提权前阶段合同

在现有单步 spec 增加 `"phase":"Apply"`，`parameters.Mode` 必须显式同值。Prepare/Apply/Rollback 是执行阶段，不接受缺省模式；业务 JSON 也必须返回同一 phase。提权 Apply/Rollback 还必须在 equals 固定 `ok=true`、目标 `version` 与成功 `status`，例如：
~~~json
{"command_id":"runtime-apply","kind":"powershell","script":"D:/authorized/update.ps1","parameters":{"Mode":"Apply"},"phase":"Apply","equals":{"ok":true,"status":"activated","version":"<精确目标版本>"},"timeout_seconds":180}
~~~

~~~powershell
pwsh -NoProfile -File scripts/daily-update/Invoke-ElevatedUpdate.ps1 -Mode Validate -Spec <当次spec绝对路径> -Receipt <当次新收据绝对路径>
pwsh -NoProfile -File scripts/daily-update/Invoke-ElevatedUpdate.ps1 -Mode Launch -Spec <同一spec> -Receipt <同一新收据> -ConfirmApply
~~~

Validate 不运行更新、不弹 UAC：校验阶段、参数名/必填参数/静态参数集/ValidateSet/标量类型、业务谓词、物理当次收据路径及所有生命周期 sidecar 均未使用。动态参数无法静态验证时拒绝。Launch 仅在明确提权授权后调用，先预留 intent/结果文件，再启动单个隐藏 Worker；Worker 复核管理员身份及 spec/脚本 SHA-256，实际执行前再核验，拒绝等待 UAC 期间的修改。`launched-not-yet-verified` 仅证明已启动；结束须收据 ok、目标 phase/version/status 和对应 PID 退出都可证明。启动后记录异常仍返回 PID 和已启动状态，不能说 rejected。这里只编排已存在事务，不替代其备份、验证和回滚。

若更新对象是 PowerShell，先用保留版本的真实绝对路径调用 `-Mode Validate` 检查回滚规格，核对 `pwsh_sha256` 与该程序的 SHA-256。执行时也用同一入口，不依赖可能已改指向的兼容目录或 PATH。参数验证和受管执行跟随启动器的宿主；业务脚本内部另起的命令仍须独立核验。`pre-elevation-contract-rejected` 可带 `reason`，其中 `activation-status-and-target-version-required` 表示缺少有效的成功条件，`new_version` 不能代替 `equals.version`。预检通过不证明回滚已执行。

### 官方刷新后的受管修复

~~~powershell
python scripts/daily-update/post-update-closeout.py check --run-directory <当次目录>
python scripts/daily-update/post-update-closeout.py repair --run-directory <全新修复目录>
~~~

check 仅调用现有 system provenance status、菜单/closure/catalog 审计；每个 `<yyyyMMdd-HHmmss>[-suffix]` 运行目录内仅以 create-only 写入一次 `post-refresh/result.json`，健康状态不改 active（在全部技能/插件变动后运行一次，复检另建同级 `<yyyyMMdd-HHmmss>-closeout` 目录，拒绝当次目录下的嵌套子目录）。repair 使用已有授权，按已证实状态依次 preserve-official → system-only 菜单 dry-run/apply → 来源计划 → guarded dry-run/apply → skill-creator 兼容 overlay → 最终菜单、closure、catalog、来源状态。当 Store/PrimaryRuntime 刷新同时覆盖 `.system` 且随附插件引入未译新英文串时，先跑 `repair` 保存 `.system` 官方英文基线，再以 `apply-skill-menu-i18n-overlay.cjs --merge-pack <pack.json> --apply` 补译，随后在全新修复目录重跑 `repair`；若随附插件刷新后 `generate_skill_catalog.py` 报 `scan_complete: false` / `skipped_reparse`，先核对并重指 `D:\Codex\.codex\plugins\cache\*\*\latest` 下指向已删除旧版本的悬空 junction 再复跑 catalog；只读核查退役菜单面直接调 `node D:/Codex/.codex/scripts/retired-skill-menu-surface.cjs`（默认输出 JSON，不传 `--json`），若 `remote_plugin_catalog` 检出已退役条目，运行 `retired-skill-menu-surface.cjs --apply --include-remote-catalog` 清理后再做最终审计。所有 active/SOURCE/ledger 写入由原 wrapper 执行，不执行工具返回的可读 next 命令串。已有中文化但无官方原文、部分缺来源、未知状态或身份警告一律 manual-review，保留证据。最终同时要求退出码与业务状态通过，不能用先前 healthy 快照代替最后一次写后的验收。

### 审计摘要默认出口

~~~powershell
python scripts/daily-update/report-summary.py collect --kind menu --run-directory <当次目录> --output menu.json
python scripts/daily-update/report-summary.py collect --kind closure --run-directory <当次目录> --output closure.json
python scripts/daily-update/report-summary.py collect --kind catalog --run-directory <当次目录> --output catalog.json
python scripts/daily-update/report-summary.py read --kind menu --input <完整menu.json> --max-bytes 1600
~~~

完整原始上游 JSON 留在 `--output` 新证据文件（供 `finalize-run.py` 校验字段：`menu` 为 `findingCount`/`identityFindingCount`/`warningCount` 且无 `ok`；`closure` 为 `summary.finding_count` 且无 `ok`；`catalog` 为 `checks.ledger.status` 与 `checks.resource_closure.status`），而 stdout 返回有界 snake_case 摘要（`finding_count`/`identity_finding_count`/`warning_count`）：状态/计数、最多八个唯一文件路径、omitted_count、来源字节数与 SHA-256，总预算最多 6000 UTF-8 字节。描述正文不回显；异常 schema 或未知状态拒绝，不把任意上游字符串当状态输出。发现问题仍非零退出。不可覆盖旧报告；缩小来源后再读需要人工判断的条目，不全文注入长报告。单独导出 Markdown 闭包摘要时调 `python -B D:/agents/skills-manager/skills/skill-install-guard/scripts/skill_resource_closure.py --root D:/agents/skills-manager/skills --strict --format markdown`。

### 包签名与桌面快捷方式

~~~powershell
pwsh -NoProfile -File scripts/Test-OfficialPackageSignature.ps1 -Channel StoreMain -AsJson
pwsh -NoProfile -File scripts/Test-OfficialPackageSignature.ps1 -Channel PrimaryRuntime -PackageFullName <Status=Ok的精确包全名> -AsJson
pwsh -NoProfile -File scripts/New-MsixDesktopShortcut.ps1 -PackageName OpenAI.Codex -PackageFamilyName OpenAI.Codex_2p2nqsd0c76g0 -ApplicationId App -ShortcutPath D:/Desktop/Codex.lnk -IconPath D:/Codex/.codex/host-assets/shortcuts/Codex.ico
~~~

StoreMain 保持主包 Store identity；PrimaryRuntime 要求对应 Developer 分发 identity、OpenAI signer、有效 CMS、绑定的 RFC3161 时间戳以及签名时两条可信链。Windows AppX 常在现役 `Status=Ok` 的 `OpenAI.CodexPrimaryRuntime.v*` 旁保留待回收的旧版 `Status=512`，核验现役运行时须按 `Status -eq 'Ok'` 逐包传 `-PackageFullName`，避免旧延迟卸载记录触发 `appx-status-not-ok`。只读/离线验签不检查撤销或重算包载荷 digest，输出明确标注范围；当前证书过期但可信签名时有效不误判。测试专用 supplied-evidence 的根证书与时钟覆盖不能从 live 参数集进入。

快捷方式默认 Plan，只读已注册健康 Store 包 manifest 与官方 targetsize PNG；Apply 显式写入 D 盘 .lnk/.ico 并保存精确备份，要求包含 256 像素素材，以原尺寸 DIB 帧生成，不放大 EXE 默认小图标。已存在链接必须是同一 AppsFolder identity，且只改 IconLocation；未知目标拒绝，失败按原始字节回滚。仅通知该项 Shell 刷新，不启动应用、不重启 Explorer、不清缓存。CLI 无 fixture/provider 绕过。回归验证真正的 Windows Shell 渲染。无需将这些规则复制到全局 AGENTS.md。

## 1. gen-ledger-tsv.cjs(只读账本)

```
node D:\agents\projects\统一环境\scripts\daily-update\gen-ledger-tsv.cjs <outDir> [ledgerPath]
```

默认账本 `D:/agents/skills-manager/skills/.downloaded-skills-source-state.json`（兼容入口 `D:/Codex/.codex/skills/.downloaded-skills-source-state.json` 经 junction 解析到同一文件）。
从 `sources` 导出现役来源，排除已标为 `deleted-by-user` 的来源和没有现役技能的显式空组。`deleted` 历史只用于统计。输出 `<outDir>\ledger-github-sources.tsv`，并打印行数与状态计数。每次执行网络扫描前在本次目录重新生成 TSV。

## 2. sweep-lsremote.sh(网络只读,约 90 秒)

```
$env:HTTPS_PROXY=$PROXY
& 'C:\Program Files\Git\bin\bash.exe' D:/agents/projects/统一环境/scripts/daily-update/sweep-lsremote.sh <outDir> [prevLsremoteResults.tsv]
```

前置:`<outDir>` 已有 `ledger-github-sources.tsv`。输出 `lsremote-results.tsv`、
`lsremote-errors.log`、`tags-check.tmp`（对仍登记为 `TAGPIN` 的来源在同一次 `ls-remote` 中额外记录 `default_head=<sha|unknown>` 与 `head_differs=<yes|no|unknown>`，便于识别上游默认分支已推进但尚未打新 tag 的情况，不改变 `lsremote-results.tsv` 五列格式；现役 Skill 来源更新时优先将账本 `ref` 切至默认分支 `main`/`master` 持续跟踪，并继续兼顾正式大版本发布）;传入上次结果时另输出 `sweep-diff-output.txt`。
`sweep-exclude.txt` 列出的 repo 键不请求网络，结果行为 `EXCLUDED`。只放非 GitHub
必败源，真实上游失败须查清原因，不得排除。扫描器在联网前拒绝列数错误或含退役状态的 TSV。收到 `regenerate ledger-github-sources.tsv` 时重新生成当次输入。代理由环境变量传入。

### impeccable 稳定通道

最高标签和版本标题只供定位。运行 `python -B -I scripts/daily-update/impeccable-channel.py`，检查官网技能和 beta 指针、npm 发布通道、GitHub 正式发布、精确标签及提交签名。`--version X.Y.Z` 额外要求候选等于稳定指针。上游转正时可能保留旧的 beta 标题，`title_mentions_beta` 仅提示复核。正式发布要求退出 0、`mode=live`、`ok=true`、`status=stable`、`signature=verified`，用返回的 `tag` 和 `commit` 做目录对比；同时另查 `main` 默认分支的 `.agents/skills/impeccable` 与 `skill/` 变更（若 `.agents/skills/impeccable` 未随 `main` 构建或依赖未发布引擎校验清单，则保持正式发布基线并记录原因）。来源冲突或缺证据则停该项。`--fixture` 仅用于测试。引擎和 OpenDesign 仍须分别核对。

## 3. sweep-diff.cjs(纯本地,sweep 传入 prev 时已自动调用)
```
node D:\agents\projects\统一环境\scripts\daily-update\sweep-diff.cjs <prev.tsv> <cur.tsv>
```

## 4. MCP 服务检查

```
node D:\agents\projects\统一环境\scripts\daily-update\mcp-smoke.cjs <outDir> [--query]
```

从项目根运行。默认只检查两个新进程的初始化和工具列表。日更用下节的 `mcp --query` 验证 Serena 文件查找与 CodeGraph 符号查询。`mcp-smoke-result.json` 沿用逐行 JSON，每个服务一行。需要单个 JSON 对象时读 `mcp-health.json`，不要直接解析整份原始记录。

## 5. runtime-health.py（更新前后验收）

事务前先按当前版本跑通验收器，激活后按目标版本重跑；每次落独立结果文件。

~~~powershell
python scripts/daily-update/runtime-health.py shells --runtime python --expected-version <精确版本> --output <outDir>/python-shells.json
python scripts/daily-update/runtime-health.py shells --runtime pwsh --expected-version <精确版本> --output <outDir>/pwsh-shells.json
python scripts/daily-update/runtime-health.py shells --runtime git --expected-version <含windows后缀的版本> --output <outDir>/git-shells.json
python scripts/daily-update/runtime-health.py shells --runtime node --aliases node --expected-version <Node版本> --output <outDir>/node-shells.json
python scripts/daily-update/runtime-health.py shells --runtime node --aliases npm npx --expected-version <npm版本> --output <outDir>/npm-shells.json
python -B scripts/daily-update/runtime-health.py mcp --query --out-dir <全新MCP证据子目录>
python -B -I scripts/daily-update/codegraph-lifecycle.py
~~~

三 shell 为全新 PowerShell、CMD、Git Bash，PATH 从当前注册表读取。Node 与 npm/npx 版本独立，不能混用目标（`--aliases node` 接受 `24.x.y` 或 `v24.x.y` 并统一归一为无 `v` 版本号）。空输出、旧版本、超时均失败。Python 另起 PowerShell 时使用按受管 PATH 解析的可执行文件绝对路径，避免工作目录里的同名对象干扰启动。

MCP 通过第 4 节的同一次连接查询，检查退出码、新建结果、两项服务身份、初始化和非空工具列表。收据使用 `equals` 中的 `ok=true`、`exit_code=0`、`protocol.ok=true`、`query_ok=true`、`codegraph.ok=true`。Serena 须在本项目找到 `scripts/daily-update/runtime-health.py`，CodeGraph 须在此文件中命中 `check_magpie`。缺索引、无命中和超时都不能记成功。已打开的客户端是否采用新版本另验。

CodeGraph 激活前以当前版本、激活后以本轮选定版本调用 `mcp --query --expected-codegraph-version X.Y.Z`（仍传全新 `--out-dir`）。不传目标时以受管启动器的固定版本为准。安装包、CLI 和握手版本须一致；另核对 Magpie 本机顶层命令、参数与环境，`shared` 只是跨机默认值。错误先读进程状态和 `protocol.reason`，不因缺少产物改报其他原因。

索引探针独立运行，不复用仓库索引，也不能用 MCP 握手替代。每次由 `daily-update-step.py` 的 `native` 步骤记录新收据，超时 360 秒；`required_fields` 为 `version,file_count,node_count,backend`，`equals` 为 `{"ok":true,"pending_before_sync":1,"new_found":true,"old_removed":true,"invalid_option_exit":1}`。探针在中文空格路径实跑初始化、严格状态、改源码、同步前查询、同步与新旧符号复核；退出非零即失败。

### Magpie 通道验收

运行 `python -B scripts/daily-update/runtime-health.py magpie --evidence <当次观测.json的D盘绝对路径>`。输入是普通文件，UTF-8、最多 64 KiB、键不重复。只读取同一轮的事实，不查网、不修改安装，也不把旧收据的 `ok` 当结论。不要用事后的最新版本或另一通道补齐旧观测。

输入为一个 JSON 对象：`checked_at`（带时区的 ISO 时间）、`channel`（实配 daily 或 every）、`official`（当次官方响应，含 channel、version 和 assets 下 magpie-windows-amd64.exe 的 size、sha256）、`old_version` 与 `version`（更新前后完整的 `magpie X.Y.Z`）、`running_version`（进程版本 `X.Y.Z`）、`size` 和 `sha256`（本机程序）、`update_exit` 与 `check_exit`（整数退出码）、`check`（去掉首尾空白的单行复查结果）。

复查行形如 `✓ magpie X.Y.Z is up to date on the daily channel (daily is X.Y.Z)`，every 同理。仅 `up-to-date` 和 `updated` 成功。`pending-restart` 须等待实际进程切换；缺字段或复查期间目标变化记为 `unknown` 并保留原始证据。不能由命令退出 0 或版本前缀匹配推定已更新。

## 6. python-update-gate.py（官方选择门）

仅在已获授权的 Python 更新事务中调用。prepare/verify 不安装运行时；备份、兼容性与回滚条件仍是前置。

~~~powershell
$manager = Join-Path (Get-AppxPackage PythonSoftwareFoundation.PythonManager).InstallLocation 'py.exe'
python scripts/daily-update/python-update-gate.py prepare --version <精确稳定版> --manager $manager --proxy $PROXY --out-dir <全新计划目录>
python scripts/daily-update/python-update-gate.py verify --plan <计划目录>/python-update-plan.json
~~~

先确认现役官方包 identity、InstallLocation、包签名状态和实体文件哈希。WindowsApps app execution alias 不能作为可哈希实体，不猜版本目录。包内 exe 的单文件 Authenticode 可能为 NotSigned，不能声称已验证其文件签名，应按已安装 AppX 包身份与完整性验收。既有官方索引快照用 `--index <文件> --index-sha256 <已核实摘要>`；摘要本身不证明来源，调用方须另有官方获取证据。

门禁接受精确 stable 版本、唯一 PythonCore x64 记录、固定官方 archive URL 和 SHA-256。索引只留一个候选且不分页；官方 manager dry-run 必须明确选择目标，exit0 fallback、旧版和未知结构均失败。manager/index 在 dry-run 前后核对哈希。verify 通过后仅在原授权事务中执行精确 `install_argv`，随后仍做三 shell 与依赖验收。

## 6.1 evidence_io.py（当次 run 写入边界）

`RunEvidence(<当次 run 目录>)` 要求目录名是 `<yyyyMMdd-HHmmss>`（允许受管后缀），拒绝 reparse、越界和既有文件。`output_path` 只做路径核验；`write_text_new` / `write_json_new` 以 `x` 模式创建新证据。`daily-update-step.py` 从 spec 路径的 run 祖先推断 receipt 根；spec 不在 run 内时显式传 `--run-directory`。receipt 指向其他 run 时命令不会执行。

## 6.2 python-runtime-transaction.py（授权 apply/rollback）

~~~powershell
python scripts/daily-update/python-runtime-transaction.py plan --config <事务配置.json>
python scripts/daily-update/python-runtime-transaction.py apply --config <事务配置.json>
python scripts/daily-update/python-runtime-transaction.py rollback --config <事务配置.json>
~~~

配置绑定 `run_directory`、唯一 `attempt_id`、旧/新版本、默认/Manager/staged 三棵树、官方 ZIP、backup、gate plan、safe Python，以及可选 `stop_command` / `restore_command` / `manager_config`。`health_imports` 是候选导入集合，plan 只记录现场实际存在的模块，不假定 pandas 等包已安装。

plan 在两棵运行时树备份及逐文件哈希一致后才生成；apply 先执行占用停止命令，再调 gate verify，只运行其精确 `install_argv`。官方 ZIP 的每个运行时 payload 与 staged 文件逐条 SHA-256 对齐，允许新增文件、排除 Scripts 和 site-packages。三 shell 统一调用 `runtime-health.py`，随后检查 stdlib、基线导入和 pip。任何激活后失败都回滚两树并删除仅由新官方包引入的文件；占用恢复命令在 finally 执行。plan 同时绑定除 attempt 外的完整配置 SHA-256，apply/rollback 发现配置漂移会在停止占用前失败。成功、失败和回滚收据均绑定 attempt，不能重放覆盖；后台恢复发生在成功收据之前，恢复失败只留错误收据。回归：`tests/Test-PythonRuntimeTransaction.py`。

## 7. Read-DailyUpdateEvidence.ps1（有界差分）

~~~powershell
& 'D:/agents/projects/统一环境/scripts/daily-update/Read-DailyUpdateEvidence.ps1' -RunDirectory <当次目录> -PreviousRunDirectory <上次目录> -MaxTotalBytes 6000
~~~

只接受 `D:/agents/run-evidence` 下的 scope manifest/checkpoint，核验绑定与哈希后投影变化项和 RESULT 的「需要用户裁决」（若 `RESULT.md` 存在但缺少 `# 需要用户裁决` 标题，返回固定 `reason="decision-section-projection-failed"` 并经 `daily-update-resume.py` 透传）。开始、恢复、交接时先用此入口，再按变化项读取具体证据；不是重跑组件或重复 stage 的授权。旧收据或证据无法验证时退出非零，按具体文件/章节窄读补齐，不把失败当空清单。预算不足会明示省略。

## 8. 回归与复盘

`node scripts/Run-ManifestTests.cjs --module workstation-operations` 执行模块 fixture，测试已接入现有 manifest CI。retro 维护源在 `modules/skill-supply-chain/overlays/retro/`，现役 skill 经 guarded update 部署；回归为 `python -B tests/Test-RetroTranscriptAudit.py`。复盘区分外层失败、嵌套 reported 非零与 pending/unknown；仅在命令语义已证实时用 `audit --expected-exit <结果行>:<退出码>` 标记预期非零。

## 9. daily-update-step.py（一步一份新收据）

常见 JSON 只读探测与验收经此入口执行。每个 spec 只启动一个进程；PowerShell 分支拼成单次脚本调用，再经过现役 Invoke-CheckedPowerShell 的 Parser/终止错误检查。原生分支禁止 shell 和 agent 执行器，不拼接 shell 字符串。脚本内部的业务完整性仍由其本身及显式谓词负责，不把退出 0 当全面验收。

~~~powershell
python scripts/daily-update/daily-update-step.py run --spec <outDir>/magpie-library-step.json --receipt <outDir>/magpie-library-step-receipt.json
~~~

spec 示例（参数为字典，bool/int/string 保留类型，不放秘密）：

~~~json
{"command_id":"magpie-library-state","kind":"powershell","script":"D:/agents/projects/统一环境/scripts/daily-update/Get-MagpieSkillLibraryState.ps1","parameters":{},"required_fields":["ok","process_query_ok","running","processes","library.status","library.active_skill_count","library.system_skill_count"],"equals":{"ok":true,"process_query_ok":true,"library.status":"ok"},"timeout_seconds":60}
~~~

注意：`finalize-run.py` 校验 `daily-update-step.py` 步进收据时强制要求 spec 的 `equals` 包含 `"ok": true`（否则以 `step-business-ok-predicate-required` 拒绝发布）；`Get-MagpieSkillLibraryState.ps1` 顶层输出 `ok = ($library.status -eq 'ok')` 以满足该契约。

原生 JSON 命令改为 `kind=native` 和 `argv` 字符串数组，例如 runtime-health.py；不与 powershell 的 script/parameters 混用。required_fields 只检查非 null 存在性，false/0 合法；equals 逐字段严格比较类型和值，`ok=false` 不会匹配 true。输出非空且单份 JSON、退出码 0、字段与谓词全部通过才记 ok。字段可用点分路径。receipt 只留 command_id、spec/输出哈希、字节数、退出码、超时和合同结果，不保存命令、原始 stdout/stderr 或配置内容；原始错误需要另走脱敏证据入口。新建收据拒绝覆盖，重试另取文件名，汇总不得把失败收据改成成功。receipt 必须与 spec 推导出的当次 run 一致，跨 run 在执行命令前拒绝；spec 位于其他位置时用 `--run-directory` 显式绑定。此入口只用于同步验收，不负责后台服务生命周期。

`Get-MagpieSkillLibraryState.ps1` 只投影技能名和已应用宿主名。`library.active_skill_count` 是顶层共享数，`system_skill_count` 是同根 `.system` 下有入口的技能数，未能读取时为 null。系统技能不要求在 Magpie 登记。缺项、断链、重复登记和多余登记分别见 `missing_in_library`、`broken_library_links`、`duplicate_registrations`、`stale_registrations`（每类最多 20 项），任一非空即 `drift`。先核对多余项的来源，不据此自动删除。`ok` 不证明跨宿主覆盖：另查账本 `sources`、`unresolved`、独立安装与插件清单；按来源去重，本地保留项不重复相加。读取失败或漂移须保留失败证据。宿主 wrapper 在未安装入口的 CI 上显式 skip，独立探针测试照常运行。

## Windows 独立 pip 包的权限与恢复检查

两台设备上执行原地 pip 包升级前，先确认安装归属、授权、调用方和可恢复的旧件。下列只读检查适用于物理 D 盘独立受管 venv 中由 pip 独占、路径布局稳定的包。全局解释器、官方安装根、共享命名空间、项目环境、跨根启动器等不能借此获得写入许可。设备没有对应工具或安全恢复入口时，保留现状。

在目标机用同一个解释器和安装身份执行。每步要求退出 0 且 `ok=true`，将完整 stdout 以 UTF-8 存到独立新文件，按文件原始字节计算小写 SHA-256。办公室仍须经受管远端入口逐步验明目标，在该机读写计划和快照，只向调度端回传脱敏结论与哈希。

~~~powershell
& $python -B -I $gate snapshot --package <规范包名> --version <实装版本>
& $python -B -I $gate preflight --before <快照绝对路径> --sha256 <快照哈希> --candidate <候选试装目录> --rollback <旧版恢复演练目录> --version <新版本>
& $python -B -I $gate verify --before <预检计划绝对路径> --sha256 <计划哈希>
~~~

`$gate` 指向本目录的 `package-metadata-gate.py`。`snapshot` 逐项核对 RECORD、模块和 dist-info，记录内容及所有者、组、DACL 和继承状态摘要。另由原事务保留可还原的文件和安全描述符原件，先证明有权且能够恢复。摘要只能检验，不能用于还原。

按快照的 `candidate` 与 `rollback` 在目标 venv 的 `Lib` 下分别新建同名试装目录，使用同一上下文、已验来源的新旧 wheel 及 `--no-compile`，只放该包。在快照后一小时内完成预检和复验。`preflight` 须返回 `metadata-ready`，并通过原安装事务的授权、依赖、回滚与版本检查后才可写入。保留试装树到 `verify` 返回 `metadata-verified` 并通过实际调用方验收。任一权限差异、链接、覆盖不全或恢复演练不符均停止该项。写后失败时仅用已验证可安全执行的回滚方案，无法还原则保留失败和实装证据，停止同类写入。不要按邻包推断旧权限。

## 10. 恢复索引（定位后复用现有 reader）

先完成 scope manifest/checkpoint，显式登记当前与上次目录，不按目录名猜最新。每次 scope/引用证据/RESULT/文档读取状态变化后重建索引；首次创建不传 replace，刷新显式传 `--replace`。索引不是授权或健康证明。

~~~powershell
python scripts/daily-update/daily-update-resume.py index --run-directory <当次目录> --previous-run-directory <上次目录> --document-state <当次目录>/document-reads.json --index-path <当次目录>/resume-index.json
& 'D:/agents/projects/统一环境/scripts/daily-update/Resume-DailyUpdate.ps1' -IndexPath <当次目录>/resume-index.json -MaxTotalBytes 6000
~~~

没有已记录文档状态时省略 `--document-state`。索引绑定 scope、checkpoint、RESULT、证据引用和文档状态哈希。核对证据漂移后显式刷新索引。按 `run_status` 判断整体结果，按 `checkpoint_conflict` 定位范围与检查点的冲突。`unfinished_units` 只列仍在执行或待执行的单位，可能在有失败项时为空。预算只限制输出，先保留裁决和计数。`omitted-budget` 表示裁决未展开，`budget-too-small` 时用 6000 字节重读。`invalid-index-or-receipt` 仍须查输入与绑定，不能靠扩大预算消除。

从第一次查询总手册或技能指引开始，给 `Read-SessionDocument.ps1` 传同一个 `<当次目录>/document-reads.json` 和任务需要的范围（脚本默认 `-MaxRows 20 -MaxValueChars 200`，宽表格行被截断会返回 `status="incomplete"`、`state.recorded=false` 且不建档；读 `host-runbook.md` 传 `-StartLine 1 -MaxRows 80 -MaxValueChars 2000 -MaxTotalBytes 20000`，读 `skill-operations.md` 章节传 `-MaxRows 100 -MaxValueChars 2000 -MaxTotalBytes 30000`，建索引前确认 `status="read"` 且 `StatePath` 已生成）。

~~~powershell
& 'D:/Codex/.codex/scripts/Read-SessionDocument.ps1' -LiteralPath 'D:/Codex/.codex/docs/agent-guidance/host-runbook.md' -StatePath '<当次目录>/document-reads.json' -StartLine 1 -MaxRows 80 -MaxValueChars 2000 -MaxTotalBytes 20000
& 'D:/Codex/.codex/scripts/Read-SessionDocument.ps1' -LiteralPath 'D:/Codex/.codex/docs/agent-guidance/skill-operations.md' -StatePath '<当次目录>/document-reads.json' -MarkdownSection '新装共享 skill' -MaxRows 100 -MaxValueChars 2000 -MaxTotalBytes 30000
~~~

恢复时沿用索引返回的 StatePath 和章节选择。确实缺少正文时传 `-Refresh` 读取所需范围。

## 有界导航、唯一执行面、工作树与代理摘要

开始日更时只投影目标模块，不全文读取 manifest。`execution-gate` 只读核验以下条件，只有 `ok=true` 且 `status="unique-executor"` 才继续：

- Antigravity 的 `codex-ecosystem-update` 定义有效（`"builtin": "schedule"`、单行 `args` 引导引用受管提示词），`~/.gemini/config/config.json` 中该项 `enabled` 明确为 `true` 且 `resolvedPermissions` 覆盖定义中的全部工作区与权限项，无其他已启用或状态不明的同类 sidecar。
- DSH `schedule.json` 中 `PAUSED_DSH_SCHEDULE` 及所有同类任务均非 `active`（处于 `paused` / `ended` 或已移除，`active_same_scope_count == 0`、`unverified_count == 0`），`RETIRED_DSH_SCHEDULE` 已删除。两项 ID 定义在 `preflight-summary.py`，重建调度时须核实新 ID 并同步检查和测试。
- Codex 数据库与 TOML 为 `PAUSED` 或已移除，Windows 计划任务 `Cursor Daily Codex Ecosystem Update` 为 `Disabled` 或已移除。

切换或改名时分开核对定义、开关、调度运行态与到期投递。`execution-gate` 校验本地配置与权限同步，不证明调度器已实际启动（见宿主 `~/.gemini/antigravity/sidecar_data/<id>/logs/sidecar.log`）、旧宿主定时器已退出或定时更新已跑完。同类任务状态无法判定时检查 `antigravity.unknown_same_scope` 与 `dsh.unverified_count`；未知不能按停用处理。变更调度遵循各宿主工具/UI 边界：不在运行中的 DSH 进程存活时直接改写其 `schedule.json`，不绕过 Antigravity Automations 面板直接篡改 `enabled`。

`proxy` 从本机监听、进程、Git 和用户配置取证。日更用 `proxy --verify`，它只向明确选出的回环代理发起受管 `Test-LoopbackProxy.ps1` 检查，首次失败后重新取证一次。`attempts` 保留每次结果。只在进程成功且 `ok=true`、`status=available`、`httpCode=204` 时使用返回的 `proxy`。不改配置，不用历史端口兜底。宿主 hooks 对账使用 `pwsh -NoProfile -File scripts/Invoke-CodexHostHookReconciliation.ps1 -Mode Check -Json`。

~~~powershell
python scripts/daily-update/preflight-summary.py module --id workstation-operations
python scripts/daily-update/preflight-summary.py execution-gate
python scripts/daily-update/preflight-summary.py proxy --verify
python scripts/daily-update/preflight-summary.py worktree --repo D:/agents/skills-manager/skills --run-directory <当次目录> --started-at <带时区的实际开始时间>
python scripts/daily-update/preflight-summary.py runtime-command --component npm --expected-version <npm版本>
~~~

返回最多 6000 UTF-8 字节，裁剪明示 `omitted_count`。proxy 只显示 loopback 监听、PID/进程名和脱敏配置一致性，不枚举连接；`ok` 表示端口可唯一确定，`three_faces_consistent` 单独表示 Git、User HTTPS_PROXY 与监听是否一致。runtime-command 返回 argv 数组；npm/npx 固定映射到 `--runtime node --aliases npm npx`，与 Node 分开传 expected version。执行仍使用上文 runtime-health 的三 shell 验收，不用该 recipe 声称已完成验收。

`worktree` 自行独占创建 `skills-worktree.json` 与 `skills-worktree.porcelain.z`。直接执行，勿重定向到这两个文件。前者与 stdout 相同，包含变更计数、代表路径、`dirty_age_gate_failed` 和后者的 SHA-256。遇 `worktree-output-exists` 先核对两份原件及哈希。恢复时复用已验证的摘要，缺件时另建运行目录，保留失败现场。

## 当日成功结果发布

家里和办公室共用一个发布结果。`required_units` 必须包含 `office-inventory`。从办公室当次逐项证据汇总到运行目录的 `office-inventory.json`，同时列入该单位的 `evidence` 和 `checks`（`equals` 至少核对 `ok: true`、`status: "verified"`）。核对后再创建或刷新恢复索引。发布器要求：

- `run_id` 等于当次目录名，`target` 为 `office`，`identity_verified` 和 `inventory_complete` 均为布尔值 `true`，`unresolved` 为整数 0。
- `eligible_updates` 是该机应自动安装的更新数，`verified_updates` 是其中已在该机回读版本并通过调用方验证的数量。两者须为相等的非负整数。只有完整核对后确认无更新才能都填 0。未查清、安装后失联或回滚不能计作验证成功。

该摘要不替代逐项证据。缺少必查单位返回 `office-inventory-required`；只附文件而未检查或摘要与本轮不符时返回 `office-inventory-unverified`。保留当次报告，补齐真实检查后再发布，不回填历史数据。

### 家庭网络巡检

`required_units` 同时列入 `home-network-patrol`，把通过验收的巡检收据（未修复为 `home-network-patrol.json`，自主修复后为 `home-network-patrol-after.json` 并保留基线文件）列入 `evidence` 和 `checks`（`equals` 至少核对 `ok: true`、`mode: "read-only"`）。缺单位返回 `home-network-patrol-required`，校验不通过返回 `home-network-patrol-unverified`。顶层须满足 `schema_version: 1`、`mode: "read-only"`、`ok: true`、`status` 为 `"healthy"` 或 `"warn"`，且 `summary` 中 `devices_checked == 3`、`devices_ok == 3`、`critical_count == 0`。

### 双机硬盘垃圾清理

`required_units` 同时列入 `home-storage-cleanup` 和 `office-storage-cleanup`，分别由 `python -B scripts/daily-update/storage-hygiene.py home --run-directory <当次目录> --mode apply` 与 `python -B scripts/daily-update/storage-hygiene.py office --run-directory <当次目录> --mode apply` 生成 `home-storage-cleanup.json` 与 `office-storage-cleanup.json`，并列入对应单位的 `evidence` 和 `checks`（`equals` 至少核对 `ok: true`、`mode: "apply"`）。办公室侧写操作经 `Invoke-RemoteStep.ps1 -Target office -WriteOperation` 执行 `Invoke-OfficeStorageCleanup.ps1`（只读干跑走 `Invoke-OfficeStorageAudit.ps1`）。缺单位返回 `storage-cleanup-required`，校验不通过返回 `storage-cleanup-unverified`。顶层须满足 `schema_version: 1`、`run_id` 匹配当次目录、`target` 匹配 `home`/`office`、`mode: "apply"`、`ok: true`、`status` 为 `"clean"`/`"cleaned"`/`"warn"`、`identity_verified: true`、`protected_paths_untouched: true`、`freed_bytes` 为非负整数；`volumes` 覆盖本机全部本地固定 NTFS 盘（家里 `C/D/E/F/G`、办公室 `C/D/E`，自动排除外接 U 盘）且至少含 `C`/`D`；`allowed_empty_drives` 必须与 `volumes` 的盘符集合完全一致，已空的盘在只读 `EmptyCheck` 后直接跳过避免无谓写入，且每个盘的 `recycle_bins.<盘>.status` 为 `"emptied"` 或 `"already-empty"` 且 `after_bytes == 0`。

### DSH 插件清单

`required_units` 同时列入 `home-dsh-plugins` 和 `office-dsh-plugins`，每个单位把同名 `.json` 一并列入 `evidence` 和 `checks`，`equals` 核对 `ok: true`、`status: "verified"`。按当次设备和 desktop profile 生成，不能复用上轮收据。缺单位返回 `dsh-inventory-required`，核对不通过返回 `dsh-inventory-unverified`。

- 顶层：`ok: true`、`status: "verified"`、`run_id`（运行目录名）、`target`（`home` 或 `office`）、`inventory_complete: true`。`installed` 为从安装清单独立取得的包名数组（含禁用项和链接包，不含内置或市场未安装项）；`plugins` 为逐包验收行，与其一一对应。只有确证未安装时才能给空清单，离线不能填空。
- 每行：`name`、实装 `version`、布尔 `enabled_before` 和 `enabled` 必须保持一致，按安装指引完成依赖、配置及适用的运行态验收后才记 `verified: true`。发行包的 `latest` 为同源稳定版本号，须与实装一致。仅限无发行源的自建包可改用 `local_only: true`、`link_verified: true`、`integrity_verified: true`。
- 生图工作台即使是链接安装也须给出适配器 `version` 和 `latest`，并额外记录 `web`、`web_latest`（非预发布，去掉 v）、`assets_verified: true` 和布尔 `live`。按受管提示词的专用更新路径逐文件验收；已启用须在实际端口通过，禁用则仅核对磁盘，`live: false`。确认两层均已最新时也执行验收。保留逐包原始检查结果，缺少证据、回滚或待重启不计成功。

完成最后一项验收及 `RESULT.md` 后，登记 `scope-manifest.json`、`scope-checkpoint.json` 和最新的恢复索引。每个 `processed` 单位在 `evidence` 中列出本次相对路径，在 `checks` 中列出该单位适用的业务谓词。两种检查可按单位组合。

~~~json
{"status":"processed","evidence":["git-before.json","health-step.json","health-spec.json"],"checks":[{"path":"git-before.json","equals":{"ok":true,"dirty_age_gate_failed":false}},{"path":"health-step.json","spec":"health-spec.json"}]}
~~~

单步 spec 的 `equals` 包含 `ok: true` 和该事务所需的版本、状态等谓词。新装共享技能保留各阶段收据，并核验 `deliver` 的 `ok: true` 和 `status: "distributed"`。已分发技能的同名 guarded 更新核验 `verify` 的 `ok: true`、`status: "verified"` 和 `guarded_operation: "update"`。待核查的 Magpie 写入仍阻塞发布。检查点使用 `finalize_schema_version: 1`，记录时区明确的实际 `completed_at`、`scope_manifest_sha256`、`scope_total`、`status` 和全部五项计数（`processed`、`failed`、`pending`、`skipped`、`running`）。只有稳定位于已核验 scope 内的可跳过项记录 `skipped`。出现失败的硬门槛时，在对应单位和检查点保持 `failed`。

~~~powershell
python -B scripts/daily-update/finalize-run.py --run-directory <当次目录> --index-path <当次目录>/resume-index.json
~~~

发布命令复核索引绑定、各单位证据和检查点状态。Asia/Taipei 当天第一份通过验收的 `RESULT.md` 原子发布为 `LATEST.md`。同日后续成功返回 `already-published`。旧格式的 `LATEST.md` 首次接管时用 `--legacy-latest-run-directory <原发布运行目录>` 指定内容匹配的成功收据。收到 `same-day-publication-pending` 时，用已登记的当次目录恢复发布。保留待发布的 RESULT 原件，恢复索引可在核对证据后刷新。

## 逐项暂存技能候选

**分发主本与离线副本**：每轮日更开始和结束、以及每次整组更新前后，都从项目根运行 `python -B -I scripts/daily-update/check-skill-mirrors.py --root D:/agents/skills-manager/skills`。两组分发主本分别为 `to-spec/scripts/glossary_hits.py`、`to-spec/scripts/pending_hits.py`（原 `animate/CHOREOGRAPH*.md` 镜像组已随 `emilkowalski/skills@3ee2f065` 拆分独立 `choreograph` 与退役旧 `animate` 退出）。其余副本供离线使用。检查退出非零时停止对应组，核清差异后按受管流程将副本与主本对齐，再执行同一检查；通过后才继续该组或记为完成。

使用已有本地仓库和精确 Git 提交对象 SHA（附注 tag 须解析 `<tag>^{commit}`，传 tag 对象 OID 会触发 `commit-object-id-required`）。多技能大仓可先查 `gh api repos/<owner>/<repo>/compare/<old>...<new>`。仅当差异完整、覆盖改名前后路径且已证明实装基线、`upstream_path`、全部映射目录及共用依赖均无变化时，才跳过拉取。否则优先在空目录 `git init` + `git config core.autocrlf false` + `git fetch --depth 1 <repoUrl> <oldRefOrCommit> <newRefOrCommit>` 只取两个目标提交。

**同源按需参考**：核对下列 owner 时，先读该 owner 根的 `reference-map.json`，与来源账本及实装文件对账。同一来源组的 `resource_paths` 保留各 owner 映射资源和内联来源的并集，单项更新不能覆盖其他项。稳定目录补缺只将同源且名称和路径精确匹配的映射项视作 owner 已覆盖，不作为独立技能补装；未映射的新增项仍单独评估。预期映射缺失或覆盖不全时先阻塞该组，不把缺口当成新装。即使只有兄弟目录变化，也以 owner 的原路径及实装基线执行 `update`。

映射示例见 `{"schema_version":1,"owner":"gsap-core","entries":[{"name":"gsap-react","upstream_path":"skills/gsap-react","target":"references/react.md"}]}`。

- （注：`gsap-core`、`transitions-dev`、`vibe-idea` 及 `bro` 均已于 2026-12-29 按用户第一档退役清退；原 `improve-animations` 的 `skills/find-animation-opportunities` 映射及 `animate` 亦已随 `emilkowalski/skills@3ee2f065` 退出。下方映射条款保留为同源按需参考机制的历史范例，不触发对已退役来源的补装。）
- `transitions-dev` 只映射 `skills/transitions-polish` 到 `references/polish/guide.md`。同目录的 `_root.css`、`_refine-rules.md` 和 `LICENSE.txt` 保留现役原件；原版规则首行的来源标注不是命令。
- `animate` 将 `skills/animation-vocabulary` 映射到 `references/vocabulary.md`。
- `vibe-idea` 的上游路径固定为 `plugins/qima/skills/vibe-idea`。原 `SKILL.md` 保留六阶段路由和第一阶段正文（调用策略与上游保持一致），第一阶段资源仍在根下的 `references/`。同级 `vibe-<slug>` 的 interaction、architecture、design、prototype、implement 五阶段必须全部映射到 `stages/<slug>/guide.md`；各自的 `references/` 子树原样保留在 `stages/<slug>/references/`，允许已审阅的本地链接改写。

暂存器对两个提交核对兄弟 `SKILL.md` 的名称，去掉开头的 frontmatter 和空行，正文连同标题按目标路径三方合并，保留本地相对链接。兄弟资源不自动覆盖；缺文件、改名、资源变更（`reference-resources-changed` 附变化路径）、合并冲突或 Markdown 出现旧路由（`reference-route-review-required`）时停止，复核原始差异和调用关系。`verify` 和复用都会重新核对映射，旧收据不匹配时换新运行目录，不覆盖原收据。

**内联与转发**。`skills/productivity/grill-me` 并入 `grilling`。每轮按来源组 `resource_paths` 和退役记录核对原目录，在审阅副本中合并有用差异，保留单一入口。

**Matt 工程方法的跨源更新**。每轮另读共享根的 `ask-matt/pstack-overlays.json`。从 `reviewed_commit` 比较 `backnotprop/pstack` 稳定目录，按 `upstream_directories` 精确定位受影响的本地技能。即使 Matt 版本未动也要检查。核对 pstack 组 `resource_paths`、两层退役记录和实际存续目录。过去的存续方已退役时，历史哈希仅说明当次事务。按这个映射审阅当前去向，避免恢复旧命令，未列入的新目录照常评估。

设置、验收和进度回顾都按跨源映射追踪。核对 `setup-matt-pocock-skills` 的角色键和预算兼容性、`retro` 的创建与维护两份指南及示例和许可、`wayfinder` 的只读回顾。验收维护的上游目录与创建目录分别查新。三个入口保持手动调用。

`skills/unslop` 的精简规则由 `writing-for-agents` 维护。更新时保留规则编号，检查 `technical-writing` 能直接读取同一份指南。先分发指南，再将调用方指向共享根内的现役文件，保证逐个暂存时也能解析引用。

方法有变化时，必须在存续技能的完整审阅副本里把 `pstack` 上游更新内容融合进去，保留授权边界、与上游一致的调用策略和各自上游身份，逐项受管更新并核验。反向更新 Matt 时重放并同步这些融合规则。只有全部差异已核实、存续方已验收后，才可通过 `ask-matt` 的受管更新推进映射中的独立基线。缺映射、证据不全或冲突时保留原基线，报告缺口。两套来源各自保留提交记录。

**跨源按需参考**：每轮单独读取 `impeccable/reference/opendesign/source.json`，用其中记录的 `nexu-io/open-design` 精确 commit 作为实装基线，核对默认分支 `main` 与最新正式 tag 对应的提交和 `skills/frontend-design` 全目录差异。退役的是独立命令；即使原来源组只有这一项、未进入 sweep 或 `impeccable` 本身未更新，也要查新，不独立补装。无变化沿用；有变化在 `impeccable` 独立审阅副本内合并参考和许可，经受管更新验收。两条上游基线分别维护，不将 OpenDesign 的提交写成 `impeccable` 的来源检查点。缺少证据、差异不完整或合并冲突时阻塞并报告，不推进基线。

**单文件来源与参考页尾**。`bro` 只在 `mode=update`、`upstream_path=SKILL.md` 且原始来源、账本和单文件布局相符时投影该文件，原中文描述和换行保留。其他文件或本地正文有冲突时仍须停止。`animate` 和 `improve-animations` 仅在各自已映射的上游参考末尾识别精确的官方示例页尾。正文中的旧调用、其他域名和被改写的链接仍须复核。两类特殊来源都在全新本地 Git 目录中一次抓取两个精确提交，保留该次 `FETCH_HEAD`。来源、旧提交与当前载荷不符不得重用收据。

为一个技能在当次证据目录保存配置。`invalid-run-directory` 表示证据目录名不符合时间戳约定。复验用新的 `<yyyyMMdd-HHmmss>-v2` 目录，不用单独的 `v2`，也不覆盖旧收据。

~~~json
{"run_directory":"D:/agents/run-evidence/daily-codex-ecosystem-update/<yyyyMMdd-HHmmss>","repository":"D:/path/to/upstream-clone","active_root":"D:/agents/skills-manager/skills","name":"<skill>","mode":"update","upstream_path":"skills/<skill>","old_commit":"<精确旧提交>","new_commit":"<精确新提交>"}
~~~

~~~powershell
python -B scripts/daily-update/stage-skill-candidates.py stage --config <当次单技能配置>
python -B scripts/daily-update/stage-skill-candidates.py verify --config <同一配置>
~~~

**更新候选早检**：在安装预演之前，运行 `python -B -I scripts/daily-update/check-skill-preflight.py --candidate <单项候选目录> --active-root D:/agents/skills-manager/skills`。它复用本机可信检查器，只读检查历史来源、行尾和入口中的资源引用。项目交付物标为 `<project-root>/...`。受管预演一次只暂存一个技能：跨技能资料先验证并分发提供方，再预演引用方，不能依赖暂存树里的兄弟目录。检查失败先看返回的定位和修复建议；通过也不能跳过受管预演、安装与交付验收。

**核对退役来源**：先用 `python -B -I scripts/daily-update/check-retired-skill.py --name <技能名> --library <Magpie登记文件> --before` 留存该项真实宿主，不能套用其他技能的宿主数。退役后原命令去掉 `--before`，为每个实际安装各传一次 `--desktop <skills-plugin下的账号和安装目录>`（本机实体路径在 `D:\agents\hosts\claude\AppData\Local\Claude-3p\local-agent-mode-sessions\skills-plugin\<org>\<account>`）。遇 `desktop-path-reparse`，核实链接指向后传绝对实体目录；若检出 Magpie 遗留的 `.<技能名>.magpie-old` 会返回 `desktop-retired-magpie-old` 拒绝通过。只有清单来源、内置 ID、实体目录均一致且没有受管标记时，才把同名内置项与旧共享版本区分开。缺证据或仍有登记时停止核实，不按名称清除。此检查不发现其他账号，也不代替各宿主、台账、菜单、备份和闭包验收。

**盘点退役备份**：在旧入口还存在时运行 `python -B -I scripts/daily-update/inventory-skill-backups.py --name <技能名>`，从来源记录定位安装事务。缺少记录的历史事务用 `--transaction <绝对事务目录>`，通用名候选或快照用 `--snapshot <直接包含 SKILL.md 的绝对目录>` 补充。目标必须在证据根下，其他已核实的根单独用 `--evidence-root` 指定。`--limit` 只限制展示，`complete=false` 表示仍有未核实项。结果只覆盖声明的范围，不替代对临时区、压缩包和其他备份根的核对，也不授权删除。

只有来源绑定的单项首次安装已成功、事务明确记录没有旧版本和备份、对应目录确实不存在时，盘点才将它列入 `no_backup`。更新丢失备份、目录残缺或缺少证明均须查明原因。盘点始终只读。

**核对 DSH 斜杠菜单**。从统一环境仓库运行只读检查。`--cwd` 填实际使用技能的项目绝对目录，默认自动发现所有启用技能提供者的预设，逐套加载；没有可用预设即失败。限查指定预设时 `check-menu` 的 `--preset` 可重复。`--active` 填本批应当能用的接管技能，用英文逗号分隔。历史接管者可能再次退役，请以当前分发范围为准。

```powershell
python -B scripts/daily-update/shared-skill-delivery.py check-menu --cwd $PWD.Path --active 'writing-for-agents,wayfinder'
```

默认检查共享台账的 `deleted` 和各来源的 `deleted_skills`。同名现役项须有晚于删除的受管安装时间，单列在 `restored`。用 `--ledger <路径>` 指定另一份台账，或用 `--retired 'unslop,ketchup'` 只查一批旧名。每个预设均在独立进程中加载，旧名在任何发现来源出现都会列入 `unexpected`。接管技能须来自用户 DSH 目录且允许用户调用，缺项列入 `missing`。`user_invocable` 包含 `user_only` 计入的手动技能。只接受退出码 0 且 JSON 的 `ok` 为 true。空输出、发现不完整、台账变动时停止验收。

`fresh-discovery` 只证明重新加载的菜单数据源。核对已打开的页面时，先用 `dsh_page inspect` 绑定目标会话 ID。会话不匹配或页面不可用时，将旧缓存标为未验证，保留用户草稿。不要在真实会话输入框试写。需要验证渲染时，在获准的隔离会话中核对选项全名。模糊搜索命中其他现役名称时，按实际显示名判断。

新安装用 `mode: "install"` 和 `old_commit: null`。从仓库根提取时用 `upstream_path: "."`。每项写 `skills/staging/<skill>/receipt.json`，实际候选落在 `skills/staging/<skill>/attempt-NN/candidate`（始终从命令输出 JSON 的 `candidate_path` 字段读取，不手拼固定无 attempt 层级的路径），记录上游提交、当前 active 载荷和候选哈希。`stage` 可复用校验通过的候选，`verify` 只读。无完成收据时从新 attempt 暂存该项。遇到 `text-merge-conflict`（未写 `receipt.json`）且本地 overlay 可安全三方消解时，在独立审阅副本 `<当次目录>/skills/review/<skill>` 完成合并，经 `install_skill_guarded.py --candidate <审阅副本> --candidate-integrity-only` 生成指纹后直接走 `--dry-run` 与正式激活；无法安全合并或哈希漂移时记录对应阻塞。

调整 overlay 时在当次证据目录内、且位于 `skills/staging` 子树之外创建独立审阅副本（如 `<当次目录>/skills/review/<skill>`；落入 `skills/staging` 会被拒绝为 `invalid-reviewed-candidate-path`）。生成 guarded decision 后、激活前，使用 `verify --config <原配置> --reviewed-candidate <审阅副本绝对路径>`。比对返回的 `candidate_tree_sha256` 和 `skill_md_sha256` 与 decision 的 `candidate_integrity`。二者对应同一副本后，让 guarded wrapper 以该份 decision 复验并激活，显式指定 `--name <skill>`。`candidate-line-ending-crlf` 指向相对于已绑定上游新增 CRLF 的文本。修复审阅副本后重新生成指纹，保留上游原有 CRLF。原暂存和收据均作为审阅基线。

## 共享技能分发

对 guarded wrapper 新安装成功的单个技能使用 `shared-skill-delivery.py`。每次动作都指定同一事务、目标预设和调用策略，写一份新的当次收据。

恢复交付前先查原事务，沿用其实际勾选、调用标志与收据名称。`status` 只读，不传 `--receipt`。

默认省略 `--preset`，从 `register`、`deliver`、`verify` 的成功收据中核对 `presets`、`dsh_results`。`preset`、`dsh` 只保留首套以兼容旧消费者。`status` 核对原收据，只返回阶段摘要。需要具体预设的外部检查器可传首套，不能替代全量验收。重查旧单套收据时显式传原 `--preset <名称>`；没有上游提交的本地来源单独核对受管来源证明，不得用组提交填补 `individual_commit=null`。

~~~powershell
python -B scripts/daily-update/shared-skill-delivery.py status --run-directory <原目录> --transaction-manifest <原事务manifest绝对路径> --name <skill> --cwd <原工作区> --model-invocable no --user-invocable yes --like <同源参照>
~~~

默认收据为 `delivery/<skill>-register.json`、`-deliver.json`、`-verify.json`。下例使用自定义名，查询已有阶段时传 `--register-receipt delivery/<skill>-dsh.json` 和 `--deliver-receipt delivery/<skill>-hosts.json`，自定义复验文件用 `--verify-receipt`。只在返回值正常且 `ok=true` 时按 `next_phase` 继续。登记成功为 `dsh-verified`，下一步 `deliver`。`distributed` 或受管更新的 `activated` 进入 `verify`。`verified` 表示已完成。旧事务已覆盖、回执缺失、疑似已写或校验失败都要先查清现场，不能直接重装。

使用 `individual_commit` 核对单项实装基线，`commit_source=unknown` 表示证明不足。组检查点与个体可不同。用单项实际提交另查完整差异，比较缓存缺键时补查或明确阻塞。新决策在 `source.commit` 保存完整提交号，仅写在审阅说明里的编号不能作为结构化证明。

已有技能更新只用 `verify`。合并退役时指定本次更新的存续技能和原始成功事务；校验器核对激活记录、旧目录退役证明和存续技能哈希，不依赖旧备份仍在。验收存续技能不证明各宿主的旧入口已消失，另按「核对退役来源」检查。

~~~powershell
python -B scripts/daily-update/shared-skill-delivery.py register --run-directory <当次目录> --receipt delivery/<skill>-dsh.json --transaction-manifest <成功事务manifest绝对路径> --name <skill> --cwd <使用工作区> --model-invocable no --user-invocable yes --like <已采用的同源技能>
python -B scripts/daily-update/shared-skill-delivery.py deliver --run-directory <当次目录> --receipt delivery/<skill>-hosts.json --transaction-manifest <同一manifest> --name <skill> --cwd <使用工作区> --model-invocable no --user-invocable yes --like <同一技能>
~~~

示例采用手动调用。按该候选的已审阅策略填写两项调用标志。用户指定宿主时，用 `--agents 'dsh,<宿主列表>'` 代替 `--like`（PowerShell 逗号列表须加单引号）。本机受管入口支持 `dsh`、`claude`、`claude-desktop`、`codex` 和 `antigravity`。`--like` 引用的勾选范围含退役项时停止分发，先核实当前登记。`register` 首轮登记 `dsh`，`deliver` 在分发前再实测正文加载和调用策略，`verify` 只读核验已经分发的同一载荷。在失败收据中查看阶段和原因，只有排除需人工核查的写入后再重试。

验收探针用已安装的 Harness SDK，在隔离作用域核验 Desktop 预设的技能发现与正文加载；非 Harness 宿主调用时自动回退默认 `DSH_HOME` 下的 `desktop` 配置档并从本机安装登记解析运行时，显式环境变量优先。Magpie 分发同时核对勾选、应用记录、宿主链接或副本，以及实际写入收据 `magpie_write_audits`。

### Magpie 限定宿主的写入入口

历史 Magpie 写入补丁（已退回归档至 `D:/agents/projects/misc/outputs/retired-host-diagnostics/magpie-patch/magpie-v0.1.4652-library-scope.patch`）基于官方 [v0.1.4652](https://github.com/yetone/magpie/tree/b704e4f9d835e410af35737b137cb6891c4f8391)。在独立 D 盘源码树中执行 `git -c core.autocrlf=false apply --check --whitespace=error <补丁绝对路径>`，再去掉 `--check` 应用补丁。验证和构建都在该树运行，Go 缓存和测试临时路径放在 D 盘。

~~~powershell
go test -mod=readonly -tags nogui -count=1 -run 'TestLibraryScoped|TestEveryRouteIsNamedForTheCLI|TestEveryRouteHasACommandOrIsNamed' ./internal/gui ./internal/cli
go build -mod=readonly -tags nogui -trimpath -ldflags '-s -w -X main.version=v0.1.4652+libraryscope.1' -o <D盘候选产物路径> .
~~~

`register`、`deliver` 和 `scoped-mcp` 使用独立的 [Magpie 限定写入器](D:/Dev/tools/magpie-scoped-library/magpie-scoped-library.exe)。在候选验收和批准后部署。分发前核对 `--version` 的 `+libraryscope.1` 能力标识、`GET /api/library/scoped` 的 `scopeVersion` 和后端实际 `statePath`。任一不匹配则停止分发。`verify` 只读。

受管写入按同一 Library 状态文件加跨进程锁，撞到正在进行的写入时返回 `magpie-scoped-write-busy`。在锁持有期间暂缓普通 Magpie 的 Library 页面、CLI 写入及云同步。普通 Magpie 使用自己的进程内锁，Library 读取、应用启动和全库 `sync` 也可能触发独立调和。

API 调用方启动 `magpie-scoped-library.exe web --library-scoped --addr 127.0.0.1:<port>`，为该进程单独生成 `MAGPIE_WEB_KEY`，请求用 `magpie_web_<port>` cookie。通过能力核对后，将授权的 Magpie 宿主 ID 逐项传入 `agents`。本地技能支持 `POST /api/library/scoped/skills/{probe,install,agents}`。MCP 批量操作用 `POST /api/library/scoped/servers/agents-some`，传入 `names`、`agents`、`on`，同一批全部服务器用 `agents-all` 并省略 `names`。启动与应答都只走专用后端，不请求普通 Library 页。MCP 路由或技能共享目录、技能路由启用时，对应操作需要另行确认范围。若已配置的 `agy` 和 `antigravity` 共用目的地，只授权其中一个会在写入前被拒绝。

MCP 操作指定已登记服务器名称与宿主 ID，并选择 `--enable` 或 `--disable`。以下命令使用已有的当次证据目录，回执名称须为新文件。

~~~powershell
python -B scripts/daily-update/shared-skill-delivery.py scoped-mcp --run-directory <当次目录> --receipt delivery/mcp-antigravity.json --agents 'antigravity' --servers '<服务器名称>' --enable
~~~

`--servers` 限定要修改勾选的服务器。Magpie 应用所选宿主的 MCP 配置时也会调和该宿主已有的待同步条目。

### 核对 Magpie 实际写入

`register`、`deliver` 和 `scoped-mcp` 比较动作回执和前后文件指纹。`magpie_write_audit_status=not-observed` 只说明这次没有观测到写入，旧收据继续适用。若 `review-required` 且不是写入前预检拒绝，保留原收据，核对 `unexpected_changed_hosts`、`changed_artifacts`、`unavailable_artifacts`，确认恢复或继续的范围。finalizer 按原收据保留人工核查闸门。

手工调用限定范围的批量分发也用同一审计，例如 MCP 动作的目标 ID 为 `antigravity`。

1. 操作前执行 `python -B scripts/daily-update/shared-skill-delivery.py audit-before --kind mcp --agents 'antigravity'`，确认 `preflight-ready`，将 JSON 保存在当次 D 盘证据目录。审计单个技能时仍须显式传 `--agents`，如 `--kind skill --name <技能名> --agents 'dsh,claude,claude-desktop,codex,antigravity'`。逐项保存完整基线供 `audit-after` 使用。仅展示时投影 `ok`/`status` 与目标 `*.skill` 指纹，不能把展示摘要当作 `before`。
2. 仅执行已经授权的分发。将上一步 JSON 放入 `before`，把本次动作回执投影到 `result`：`changed` 只保留已登记宿主 ID（未映射用 `null`），`problems` 每项只保留 `{ "agent": "<ID>" }`（未知用空字符串），可另附 `backup_reported` 布尔。不保存原始配置、问题消息、备份路径或认证头。没有动作回执时填 `result: null`。
3. 将 `{ "before": …, "result": … }` 从 stdin 传入 `python -B scripts/daily-update/shared-skill-delivery.py audit-after`。`observed-within-scope` 表示回执与已覆盖文件的指纹相符；`review-required` 或非零退出表示不能确认。两个审计入口只读本机文件，不执行 Magpie 同步。

单项技能更新前先采 `audit-before`，激活后把真实 `magpie_copy_sync` 结果按上例投影并做常规审计。仅有 Codex 被动变化待解释时，用相同输入运行 `audit-after --transaction-manifest <成功更新事务的 manifest.json 绝对路径>`。仅在成功事务、原备份、来源与当前树、联接目标与身份、勾选范围及副本回执均匹配时，才将 Codex 的被动变化记在 `passive_link_hosts`，原始变化仍列在 `changed_artifacts`。无事务或证据冲突时不得自行补报宿主或放行范围外变化。

审计覆盖上述受管 Windows 宿主的已登记 MCP 配置、Claude Desktop 已发现的 Cowork manifest、Library 状态及指定技能的部署位置。`antigravity` 的 MCP 和技能路径也供 `agy` CLI 使用，仅勾选桌面版不构成配置隔离。比较基于文件身份和内容哈希，不归因到具体 JSON 字段，也不覆盖其他项目、未登记宿主、其他技能、备份、异步后续同步、并发或改后恢复的写入。

## 退役与批量清理路由

显式退役任务使用 `scripts/verify-component-retirement.py --spec <明确范围.json> --output <D盘新结果.json>`，字段和只读覆盖边界见 `docs/specs/2026-11-11-component-retirement-verification.md`。任一产品、任务、进程、路径、active、链接、Magpie、ledger、临时 policy 或内容扫描条件失败均不返回 retired；查询错误记 unknown。回收站人工项单列 manual_pending。

批量目录删除先用 `scripts/New-SafeCleanupJob.ps1 -TargetPaths <以::连接的明确绝对目标> -JobDirectory <新建空D盘目录>` 按 gate Check 分组并保存 scope/ledger/审核 Plan；授权执行时逐个 job 使用 `Invoke-SafeCleanupJob.ps1 -Mode Run -JobPath <job.json> -ConfirmRun`。首次执行由 Worker 针对不可变基线生成新 Plan 与 intent，避免审核 Plan 在排队时过期；已开始的事务继续绑定原 intent 恢复。失联后先 Status，再 Reconcile/Verify，不用原路径不存在作为完成证据。只准备，不扩大 policy，不自动执行提权。详见 `docs/specs/2026-10-10-safe-cleanup-job.md`。
