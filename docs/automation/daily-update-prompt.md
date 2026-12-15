执行「更新全部 Skills 及相关组件」。每轮由家里（本机）统一调度，分别清点家里和办公室的现役 Skill 及相关组件并逐项查新。两台设备均已获用户持续授权，按各自实际安装情况自动安装并验证符合下文条件的稳定更新，不能只列出可用版本。办公室另须遵守「办公室自动更新」的远端操作限制。

工作目录必须是 D:\agents\projects\统一环境。
读取该目录 AGENTS.md。创建当次证据目录后，用 `Read-SessionDocument.ps1` 按需读取 D:\Codex\.codex\docs\agent-guidance 下 `host-runbook.md` 和 `skill-operations.md` 的相关范围。从第一次读取起使用同一个 `<当次目录>/document-reads.json`，并登记到恢复索引。参数见 `scripts/daily-update/README.md` 的「恢复索引」节。

执行前硬门槛：
- 本机仅由 DeepSeek Harness 定时执行。先在项目根运行 `python -B scripts/daily-update/preflight-summary.py execution-gate`。仅在退出码为 0、`ok=true` 且 `status="unique-executor"` 时继续。检查失败、无法确认唯一性或发现同类更新仍在运行时立即停止，记录 blocked/duplicate-daily-update 和具体原因，不更新任何组件，不重新创建或启用旧任务。检查范围见 `scripts/daily-update/README.md`「有界导航、唯一执行面、工作树与代理摘要」。
- 家里已退役 Grok、ZCode、Kimi Code 和 Kimi 桌面版。跳过这些宿主及其专属组件的盘点、更新和分发，关闭其历史待办。发现残留仅报告，禁止调用 PATH 上的 `agent`，不重装、恢复或重新链接。此限制仅适用于家里，办公室仍按该机实装和原有授权范围执行。
- 不要弹出本机 GUI 窗口做自动化。必须 GUI / Microsoft Store 人工核对的项只报告，不改 WinHTTP、InstallService 或 Windows Update 配置。
- 不得输出凭据、令牌、.env、provider URL 或其他敏感配置值。
- 开工用第 15 条的 `proxy --verify` 解析常驻代理 `$PROXY`，保留每次观察。后文所有 `-x`/HTTPS_PROXY 使用这次实测值。配置不一致时记录差异，仅使用能明确选出且通过 HTTP 204 的现场监听，不能猜端口。

证据与报告：
- 本次清单、命令结果、回滚状态和验证证据写入 D:\agents\run-evidence\daily-codex-ecosystem-update\<yyyyMMdd-HHmmss>\
- 所有运行（定时首跑、授权修复、人工补跑）都必须写当次目录的 RESULT.md。
- 用 `scripts/daily-update/finalize-run.py` 核验最终检查点、逐项业务证据和恢复索引，再发布 Asia/Taipei 当日首次成功的 RESULT.md。范围与检查点使用受管 README「当日成功结果发布」的合同。发布命令返回 `published` 或 `already-published` 才能记录收尾成功；遇到冲突按返回原因保留失败证据。首次接管旧格式 LATEST.md 时，指定经核验的原发布运行目录。
- RESULT.md 顶部设「需要用户裁决」区。悬置/阻塞项只逐条列出与上次运行相比有变化的；未变项折叠为一行「未变 N 项（列名称）」。每个悬置项记录首次出现日期；满 3 天仍未变的，在「需要用户裁决」区写成一个单选问题。
- 环境指纹（全根 closure findings 集合、wrapper/脚本哈希、候选 upstream SHA）与上次相同的已阻塞项不重新 stage，只写一行"未变"。
- 开工用 `preflight-summary.py worktree` 检查 `D:\agents\skills-manager\skills`。传实际带时区开始时间，命令自动创建摘要和原始清单，禁止把 stdout 重定向到这两个文件。`dirty_age_gate_failed: true` 时，将对应单位和检查点标记失败，并在 RESULT.md 记录变更计数、最近提交时间与 24 小时比较。每轮用 `Get-MagpieSkillLibraryState.ps1` 记录 Magpie 进程与 Library 登记、链接核对结果（`library.status`、`missing_in_library`、`broken_library_links`），缺失或漂移时原样留证。Skills Manager 已退役，不再探测其进程或锁文件。

办公室自动更新（每轮由家里发起）：
- 本机唯一执行检查通过后，在当次 `scope-manifest.json` 的 `required_units` 中登记 `office-inventory`。按 `docs/environments/ban-gong-shi.md` 和 `D:\Codex\.codex\docs\agent-guidance\ssh-mesh.md`，先经 `D:\Codex\.codex\scripts\Invoke-RemoteStep.ps1 -Target office -ScriptPath <只读探针> -IncludeOutput` 核实主机名、目标和无同类更新在途。无法确认时停止办公室写入。不开第二个调度，不自动转用 UU。
- 按下列必查类别和显式维护项盘点办公室实装情况。从办公室设备页「远端操作边界」定位自定义根、外部官方 `.system`、账本和 catalog，逐一核实；需要目标配置的操作必须先通过该机配置预检。另查 Magpie、DSH 及其他实装宿主、插件随附 Skill 和配套组件。可复用同源同渠道的上游查询，版本、路径、代理、受管入口、补丁与分发范围以办公室现场为准，不照搬家里的安装布局或清单。
- 对符合下文稳定版和授权条件的更新，在办公室记录旧版本、备份及可执行的回滚步骤，再用该机官方或受管入口自动安装。Skill 按第 4 条执行，保留该机的本地改动和宿主选择；官方 `.system` 随所属宿主维护。需要额外审批、GUI、缺少安全回滚路径或会中断 SSH、Tailscale、v2rayN 等远程连接的操作只报告并列明原因。
- 安装、修复和回滚等远端写入统一经 `Invoke-RemoteStep.ps1 -Target office -ScriptPath <当次脚本> -WriteOperation -IncludeOutput`，脚本第一条有效语句必须是 `if ($env:CODEX_REMOTE_EXECUTION_TARGET -ne 'office') { throw 'Remote execution context required: office' }`，写前再次比对登记的主机名。逐步核对目标、退出码和完整业务结果。安装后从办公室新进程回读版本并按第 7 条验证调用方；失败按第 6 条逐项回滚并复验。断线或超时后先核实在途状态、实际版本与事务收据，结果不明时禁止重复安装或记成功。
- 办公室单位 ID 使用 `office-` 前缀。家里当次目录保存脱敏的设备身份、清单、安装、验证及回滚证据，按 `scripts/daily-update/README.md`「当日成功结果发布」生成并绑定 `office-inventory.json`。按第 8 条分设备汇报旧版→实装版和未完成项。离线、身份不符或清单不完整时将 `office-inventory` 记为 `failed`；单项未查清或验收失败则标记对应单位失败。数量未知写「未知」而非零，下轮复查。继续家里及其他独立项，整体未完成时不发布成功结果。

每轮必查范围（按当次安装事实生成，不固定数量）：
- 共享和本地 Skill：核对 `D:\agents\skills-manager\skills` 实体目录、`SKILL.md`、`SOURCE.md`、统一账本的 `sources` 和 `unresolved`、本机 catalog 以及 Magpie 技能登记。按 README 的 `magpie-library-state` 示例验证 `library.status`，将 `active_skill_count` 与 `system_skill_count` 分列，核对隐藏的 `.system` 和各类登记差异。当前会话菜单不是全量清单。按来源和路径去重，保留每个使用宿主及其版本、链接或副本映射。源不明、未登记、缺文件及本地保留项都要有结论。
- 各宿主独有、内置及插件随附 Skill：按 `host-runbook/skills.md` 和现场安装、预设、插件清单核对各设备现役宿主。家里核对 DeepSeek Harness、Codex、Claude Code / Desktop 和 Antigravity。包含直读目录、非 Magpie 来源及当前未加载的已安装项。只按原归属更新，不改变原启停、勾选或调用策略。排除退役项、备份、暂存、历史版本和只有市场条目而未安装的项。
- 相关组件：从每个 Skill 的说明、入口脚本、依赖清单和实际安装记录追到配套工具、引擎、CLI、插件、MCP 服务及运行时。保留原有显式维护项；例如核对 Magpie、Agent Reach、Serena、CodeGraph、impeccable 引擎、ub-mode 的 crapper、dryer、mutator、uml-viewer，以及实际使用的 Python、uv、Node.js、npm/npx 等。即使 Skill 版本未变，也要独立查新。共享组件按实际安装实例更新一次，逐个验证受影响的调用方。保留版本约束、本地补丁和回滚点；不批量升级无关软件、项目私有依赖或临时下载工具。新增安装限第 4 条已有来源新增的正式稳定 Skill。
- 在当次目录登记完整范围与逐项结果，按 README「当日成功结果发布」绑定 `scope-manifest.json`、检查点及证据。逐类记录名称、来源、所属宿主、当前及目标版本或提交、结论、验证或阻塞原因。结束前重新盘点，对照起始清单、本轮新增和实际结果，检查漏项及重复。发现宿主无法枚举、必查项无结论或缺少证据，标记未完成并列出缺口，不缩减范围发布成功。

DSH 插件独立更新（每轮必查，家里和办公室分别执行）：
- 开始时在 `required_units` 登记 `home-dsh-plugins`、`office-dsh-plugins`，按 `scripts/daily-update/README.md` 的「DSH 插件清单」绑定本轮两份检查证据。清单不完整或还有待验收项时保留失败结果，不发布成功报告。
- 先读第 3 条指定的 DSH 安装指引。按设备核对实际宿主版本、desktop profile 的依赖、启用清单、锁文件与补丁。家里用 `plugin_manager.list_bundles`（`summary: true`，读到 `nextOffset` 为空）交叉核对，办公室按上述远端规则使用该机受管入口。按设备、profile 和包名去重，覆盖所有已安装插件，包括禁用、未运行、无随附 Skill 和本轮 Skill 无变化的包。排除未安装的市场条目；内置项随宿主维护，不借此升级 DSH 本体。
- npm 包按安装指引查询同源最新稳定版，核对宿主及 peer 兼容性。符合第 2、3、6 条的更高版本逐包串行自动升级，固定精确版本，保留配置和启停状态。写前记录原版号、启停、配置备份及可恢复的旧包；先确认有安全回滚路径再替换。家里通过 `plugin_manager` 操作，办公室仅在该机满足官方 CLI 的离线安装条件时写入。不得为升级启动、关闭或重启宿主、临时启用禁用项、授予版本豁免或代批构建脚本。条件不满足时保留原状并报告。
- 本地链接包核对原来源、链接、版本和兼容性，自建项只验完整性与依赖，不用同名 npm 包替换。原版优先：本地增强仅在不限制原版能力时保留。不要重放已撤下的 GenUI 提示词、默认全文裁剪或校验改写、Better Sidebar 错误边界补丁、图像工作台自动导入；保留可选的分段读取和 Magpie 独立网关。其他补丁按安装指引预检，无法证明不干扰原版或无法安全迁移时停止该项并报告，不擅自覆盖或丢弃本地修改。
- 更新后复核实装版本和启停状态，运行宿主自带 pnpm 的 `peers check`。已启用项核对 Config、适用的 Host 激活与 Client 加载及最小功能；禁用项核对版本且仍禁用，不为验收而开启。安装失败按第 6 条回滚；需重启或缺少运行态证据时标为待验收，不算成功。分设备登记插件清单和逐包检查点，在 `RESULT.md` 的「DSH 插件」单列应查、已查、已更新、未查清数量及旧版、目标版、实装版、验证、阻塞与回滚结果。与 Skill 配套组件重复的只计一次，未完成项下轮复查。

生图工作台（上节的专用更新路径，优先于通用 npm 和本地链接处理）：
1. 对实装 `dsh-gpt-image-playground` 的每台设备，分别跟踪 npm 适配器与 `CookSleep/gpt_image_playground` 的 Web 稳定版，不要求两者同时更新。排除独立的 `-magpie` 网关。核对当前安装目录 `ACTIVE` 和清单的 `version`、`dsh.upstream.version`；另按安装指引查 npm，执行 `gh api repos/CookSleep/gpt_image_playground/releases/latest` 核对非 draft、非 prerelease 的 `vX.Y.Z`，解析同仓库 tag 至精确 commit，确认签名和来源。以下 `WB` 是 `D:/agents/projects/dsh-plugins/scripts/workbench-release.mjs`。执行 `node WB plan ACTIVE Web稳定版 npm稳定版`（均去掉 v），分别核对 `action` 和 `adapterAction`，即使插件是 link 也不得跳过。未审核的适配器指纹须人工复核，不能改白名单绕过；独立检查 Web 仍须继续。分别报告适配器和 Web 的已装、最新及验收结果。
2. 任一有更新，按上节保留回滚点。选用已核验的原始 npm 包（本机 `D:/Codex/tools/dsh-workbench/adapters/<适配器版本>/package`，新包先核验精确来源与完整性，隔离解包，禁安装脚本）。在全新 D 盘暂存目录 `SRC` 从 `https://github.com/CookSleep/gpt_image_playground.git` 检出对应正式标签，不使用 main 或桌面安装包；先核对提交、锁文件、构建脚本及干净环境，无 VITE/TAURI 预设覆盖。按上游执行 `npm ci --ignore-scripts --no-audit --no-fund`、`npm run build --ignore-scripts` 和 `npm test --ignore-scripts`。通过后执行 `node WB stage ACTIVE 原始适配器目录 SRC 核验的提交SHA 新版本目录`。目标为 `D:/Codex/tools/dsh-workbench/releases/<适配器版本>-web-<Web版本>` 下的独立发布目录，禁止覆盖旧目录。适配器有不兼容变更时单列阻塞，Web 仍有新版则用当前已验证的原始适配器构建；不降级任何一层，不恢复界面裁剪或自动导入。
3. 切换前执行 `node WB verify 新版本目录`、DSH 兼容检查和部署预检，确认旧版恢复目标、当前启停和配置不变且无在途生图，无法安全切换则待办。通过上节管理入口切换到新版本目录（家里用 `plugin_manager` 移除原包再安装绝对路径，恢复原启停；办公室仅按办公室规则，在本机完成构建后经受管传输校验哈希并按该机实际路径安装）。保留原应用地址、代理、Magpie 和用户数据。启用项用 `node WB verify 新版本目录 http://127.0.0.1:现场端口` 检验实际服务版本、路由和全部资源哈希，再核对 Host 和 Client；禁用项只验磁盘和禁用状态。失败经同一入口恢复原精确 npm 包或先前版本目录并复验。缺少工具、原包、证明或远端安全条件时保持原状并报告，不切回普通 npm 更新流程覆盖独立版。

执行要求：
1. 按上述范围核对各宿主配置、插件清单、MCP 配置、来源记录、已装版本与本地补丁，只投影非敏感字段。Codex 另查 `D:\Codex\.codex\config.toml`、CLI 入口 `D:\Codex\tools\bin\codex.exe` 与 `D:\Codex\tools\npm-global\codex.cmd`；GitHub CLI 查 `D:\Codex\tools\gh\bin\gh.exe` 与 `D:\Codex\tools\bin\gh.exe` 硬链接，升级后用 `D:\Codex\.codex\hooks\codex-github-cli-guard.ps1 -Json -CheckAuth -Strict` 验收；Serena 与 Agent Reach 查 `uv tool list` 和 `D:\Codex\tools\uv\tools\`。上游 sweep、ledger TSV、MCP smoke 使用 `scripts/daily-update/` 下的受管脚本，不在证据目录重写。sweep 传入上次 `lsremote-results.tsv` 做差分；差分仅供定位变化，`sweep-exclude.txt` 只排除不适用的探测方式，非 GitHub 来源须经各自渠道核实。命令：
   - `node D:\agents\projects\统一环境\scripts\daily-update\gen-ledger-tsv.cjs <outDir>`
   - `$env:HTTPS_PROXY=$PROXY; & 'C:\Program Files\Git\bin\bash.exe' D:/agents/projects/统一环境/scripts/daily-update/sweep-lsremote.sh <outDir> <prevLsremoteResults.tsv>`
   - `python -B scripts/daily-update/runtime-health.py mcp --query --out-dir <全新MCP证据子目录>`
2. 对每个组件查询其官方或已记录 upstream 的最新稳定版；排除 alpha、beta、rc、preview、canary、nightly 和来源不明版本。只有能够证明“当前版本 < 官方最新稳定版”时才更新；版本相同则保持不变。（唯一显式例外见第 10 条 Claude Code。）
3. 只用对应组件的官方入口或本机受管 wrapper。系统、宿主内置和插件随附 Skill 随所属宿主或插件维护，按各自官方渠道更新、核验实际加载版本，不手改安装包、插件缓存或复制到共享根。Codex 插件走 Codex 官方机制，Codex Desktop 只走 Microsoft Store。DSH 插件先读 `D:\Codex\.codex\docs\agent-guidance\dsh-desktop-plugin-install.md`，遵守兼容性、构建和审批限制。遇到须另行授权、重启当前执行宿主、GUI 交互或无法安全非交互更新的情形，只记录待办和原因。已获准停止的占用进程（含 MCP、dashboard、tool/shim）在有稳定更新时按受管流程停止，更新后以新进程验收，不中止本任务。
4. 对每个现役 Skill 对照已安装载荷、来源记录与最新稳定内容，不能用远端相对上轮未变化推断本机已同步。复查首次出现、上轮失败或未完成、固定 tag、非 GitHub 和扫描失败的项目。明确本地自建的只验证完整性和依赖，不用同名上游替换；来源不明的按 `skill-install-guard` 核实，仍不明则保留并报告。共享根候选逐个走 `skill-install-guard` 和 `writing-for-agents`，更新完整目录，保留本地 overlay、中文菜单和调用策略。
   - 同源仓库可合并查询，分别核对各 `upstream_path`、共用文件和依赖。Git 比较以本机实际安装基线为起点；上游差异列表不完整时不能认定零变更。附注 tag 解析 `<tag>^{commit}`；需要拉取时在当次新目录执行 `git init` + `git config core.autocrlf false` + `git fetch --depth 1 <repoUrl> <oldRefOrCommit> <newRefOrCommit>`。按 README「逐项暂存技能候选」用 `stage-skill-candidates.py` 保留每个技能的暂存收据，续跑先复用校验通过的候选，变更 overlay 使用独立审阅副本。
   - 每个技能先确定实际安装提交。用 `shared-skill-delivery.py status` 核对旧事务和下一阶段，命令见 README「共享技能分发」。提交缺证时查原件与完整子树，不能套用组检查点、解析说明里的散列或重复安装。单项决策保存结构化来源。推进组检查点前须核实全部同源技能。
   - Matt Pocock skills 核对正式发布与统一 ledger。impeccable 运行 `python -B -I scripts/daily-update/impeccable-channel.py`，仅使用 `mode=live`、`status=stable`、签名已验证的精确提交。缺证时停止该项。另查 OpenDesign 和引擎。
   - 每轮对照已采用来源的官方稳定发布清单或官方滚动稳定目录、本机 active root 和统一 ledger。把上游正式新增或转稳且本机尚未安装的 skills 纳入候选，并回看上轮差分与 RESULT.md 中已发现的待安装项。即使本轮 sweep 没有移动或现役 skill 子树没有变化，也要做这项检查。逐项核实正式稳定版本或对应提交、来源、重叠及调用模式。
   - `in progress` 的 skill 标记为 skipped/in-progress，保持 active、candidate 和本地 overlay 原状。按 ledger 中的退役与明确排除记录过滤候选。
   - 通过 provenance、overlay、资源闭包及 SOURCE/ledger/catalog/hash 等现有硬门槛的候选，必须通过 `D:\Codex\.codex\scripts\install-skill-guarded.ps1` 实际激活并验收。新增正式稳定 skill 执行 `install`，已安装 skill 执行 `update`。来源无法确认或 overlay 无法安全合并时保持原状并记录 blocked/source-unresolved，其他硬门槛失败也按受管流程闭锁并保留证据。将新安装项的版本或提交与验收证据写入 RESULT.md。
   - 新装共享 skill 以 DeepSeek Harness 为首要宿主。用受管 `shared-skill-delivery.py register` 首轮将 guarded 安装载荷登记给 Magpie 的 `dsh`，完成正文加载和调用策略验收。用 `deliver` 分发给其余已启用且兼容的宿主，并逐个回读。按 README「共享技能分发」传入实际预设、工作区、调用策略和原 guarded 事务。保留每个阶段的收据。每轮先回查待验收和待分发的条目，从未完成阶段继续，再更新同名技能。
   - 已分发的共享 Skill 同名更新后，按原勾选范围核对链接、实体副本和 `magpie_copy_sync`，用 `shared-skill-delivery.py verify` 核验对应事务，保留 `status=verified` 与 `guarded_operation=update` 收据。直读目录和独立来源另按宿主实测；库登记成功不代表各宿主已加载。无法核实的宿主单列，不能记作已验证。
   - closure 门禁：skill 受管事务的 closure 门禁采用"基线差分 + target 作用域"（细则以 D:\Codex\.codex\docs\agent-guidance\skill-operations.md「刷新和闭包」节为准）：只有新增 finding 或落在本事务 target 上的 finding 才阻塞；既有非 target finding 不阻塞但必须在 RESULT.md 列出。全根 strict closure 每轮运行，有 finding 即在报告中标红。
5. MCP/工具更新保留 D 盘 wrapper、参数、环境变量和配置的一致性。更新后检查依赖，按第 15 条以新进程验收 Serena、CodeGraph，其他 MCP、CLI 和配套工具按各自入口独立验证。客户端仍附着旧进程则报告需要重连或重启。不得为验证发起外部写操作。
   - 两台设备上单独原地升级 pip 包前，按 README「Windows 独立 pip 包的权限与恢复检查」执行 `package-metadata-gate.py`。先核实安装归属和可恢复的文件、目录及权限原件，再按同一身份验证候选与回滚演练。官方安装根、无法逐项核实或不能原样回退时停止该项。功能与元数据都通过才计成功。
6. 每个组件更新前记录版本和回滚点；更新失败时优先修复环境，仍失败则回滚该组件，不把失败扩散到其他互相独立的组件，并继续完成其余检查。不得禁用检查、绕过治理、恢复已退役 GSD 内容、删除自定义组件或静默降级。凡改动 `C:\Program Files\PowerShell\7` junction、User PATH 或计划任务 action 的机器级操作，执行前必须先在证据目录写好可执行的回滚脚本并记录旧值；任一验收失败立即执行回滚脚本并复验，回滚成功才可记 failed/rolled-back。
7. 更新完成后重新读取实际安装版本并运行最窄但真实的健康检查。Skills 至少运行严格 resource-closure/ledger/catalog/hash 校验；主机 hooks 运行统一环境的 `Invoke-CodexHostHookReconciliation.ps1 -Mode Check -Json`（不传仅限 `Restore` 的 `-EvidencePath`）；MCP 做真实可用性验证。验证未通过不得声称更新完成。
   - 菜单中文化闭包（无论本次是否有组件更新都要跑）：先运行 `& "C:\Program Files\nodejs\node.exe" "D:\Codex\.codex\scripts\audit-skill-menu-i18n.cjs" --json`。findingCount 或 identityFindingCount 非零时，运行 `& "C:\Program Files\nodejs\node.exe" "D:\Codex\.codex\scripts\apply-skill-menu-i18n-overlay.cjs" --apply` 重放已有译文后复审计；仍有 findings 即为未翻译的新英文串，逐条给出中文主体译文，按 D:\Codex\.codex\docs\agent-guidance\skill-menu-i18n-overlays.md 的 `--merge-pack` 受控入口合并、重放并复审计。findingCount 与 identityFindingCount 归零才算通过；long-latin-run 警告按同一补译流程清除。本步是第 3 条“插件 cache 只读”的唯一例外：只准通过该 overlay 脚本写入，不直接手改缓存文件。审计与处置结果写入 RESULT.md。
8. 用简体中文分别报告 Skill 和相关组件的应查数、已查数、实际更新数与未查清数，宿主分发结果另计。逐项区分已更新并验证、已最新、本地保留、跳过、阻塞、失败与回滚情况；列出版本或提交变化、证据、重启及人工动作。汇报已更新项的官方发布要点和兼容性、安全或迁移提示。未查清不能报已最新，没有实际更新也须说明原因。报告另设「运行时版本核对」段：Git for Windows、Node.js（当前 v24 LTS 线）、Python 都写入当前版本与官方最新稳定版；Git for Windows 仅报告，不自动升级；Node.js 与 Python 按第 15 条和 2026-11-10 用户规则，发现更高稳定版即经受管事务升级，不得沿用旧的「仅报告」规则跳过。

9. Sub2API、Docker Desktop 与 WSL 已于 2026-11-07 按用户要求退役卸载（记录见 D:\agents\run-evidence\wsl-docker-retire\20261107\RESULT.md），不再盘点、更新或重新安装；顺带发现残留（容器、计划任务、provider 配置等）时只在报告里列出，不修复。上次报告里与它们有关的悬置项按「已退役」关闭，不再进入「需要用户裁决」。

10. 本机 Claude Code 是显式日更候选。失败或阻塞只记录该项，继续检查其他组件。
   - Claude Code（受管安装：实体 D:\claude\claude.exe，入口 D:\Codex\tools\bin\claude.cmd 与同名无扩展名 sh wrapper）。当前版 `claude --version`；最新指针 `curl -fsS -x $PROXY https://downloads.claude.ai/claude-code-releases/latest`（该域名当前直连亦可达，代理不通时以 `curl --noproxy "*"` 真直连兜底）。Claude Code 跟踪 latest 公开发布线（非预发布；`stable` 指针更旧，不使用），这是第 2 条"最新稳定版"规则的显式例外。禁止用 `claude update`（历史实测其自带 HTTP 客户端过本机代理易挂，且它只写自己的默认 home 不落受管路径）。指针版本高于已装时按 host-runbook 的 Claude Code 段 manifest 流程执行：取 https://downloads.claude.ai/claude-code-releases/<新版本>/manifest.json；经 `$PROXY` 下载 https://downloads.claude.ai/claude-code-releases/<新版本>/win32-x64/claude.exe 到 D:\Codex\.codex\tmp\claude-upgrade-<新版本>\（约 220MB 且易断，用 curl -C - 断点续传循环）；文件大小与 SHA-256 必须等于 manifest 的 win32-x64 值；Get-AuthenticodeSignature 必须 Valid 且签名方 Anthropic, PBC；暂存件 --version/--help 通过后才激活：现役 D:\claude\claude.exe 归档改名为 D:\claude\claude-code-<旧版本>-win32-x64.exe（回滚候选），暂存件移入 D:\claude\claude.exe；从全新 PowerShell 7 与全新 CMD 各验证 claude --version/--help；证据 summary 写入 D:\agents\run-evidence\claude-code\upgrade-<新版本>-<yyyyMMdd>\summary.md，在同一 PowerShell 7 会话内直调 `& 'D:/Codex/.codex/scripts/Invoke-ManagedRecycle.ps1'`（`-Mode Plan -TargetPath <暂存目录> -Purpose ... -Authorization ...` → `-Mode Apply -PlanPath $plan.planPath -ApprovedPlanSha256 $plan.planSha256 -EvidenceRoot $plan.evidenceRoot -ConfirmRecycle`，合同见 `host-runbook/managed-recycle.md`，禁用 `Remove-Item`）回收空暂存目录。任一校验失败则中止激活、保留现役版本并记录。运行中的 claude 会话不阻塞 rename 激活（旧会话留在旧 inode）。
   - 按第 8 条在最终汇报和 RESULT.md/LATEST.md 中记录 Claude Code 的旧版本→新版本、已最新或跳过原因、验证与证据路径。

11. Windows 终端（Microsoft.WindowsTerminal，本机 terminal）是显式日更候选。
   - 当前版：pwsh `Get-AppxPackage Microsoft.WindowsTerminal | Select-Object -ExpandProperty Version`（等价 `winget list --id Microsoft.WindowsTerminal`）。
   - 检查：`winget upgrade --id Microsoft.WindowsTerminal --accept-source-agreements`；输出"找不到可用的升级/配置的源中没有可用的较新的包版本"即已最新。怀疑 winget 目录滞后时，用 `curl -fsS -x $PROXY https://api.github.com/repos/microsoft/terminal/releases/latest` 核对 GitHub 最新 non-prerelease（tag 形如 v1.24.xxxxx.0，必须 prerelease=false）；仅当 winget 也提供该版本时才动，不绕过 winget 直接装 msix。
   - 有稳定新版时执行 `winget upgrade --id Microsoft.WindowsTerminal --source winget --silent --accept-package-agreements --accept-source-agreements`（官方 winget 通道，msix 与现有包同 identity、同签名方 Microsoft）。完成后重新读 Get-AppxPackage 的 Version 确认已切换，且 `Get-AppxPackage Microsoft.WindowsTerminal | Select-Object -ExpandProperty Status` 为 Ok；禁止启动 wt 弹出 GUI 窗口做验证。升级失败时记录原始错误并按 blocked/manual-review 处理，不改 Store/Windows Update 配置，不用 GitHub msix 强装覆盖。
   - 结果同样纳入第 8 条汇报与 RESULT.md/LATEST.md。

12. 本机 PowerShell 7（受管版本目录布局，事实见 D:\Codex\.codex\docs\agent-guidance\host-runbook\shell-and-runtime.md）是显式日更候选。
   - 按受管版本目录与引用面核对版本。现役入口为 D:\Codex\tools\PowerShell\<版本>\pwsh.exe，旧版本目录保留为回滚候选。保留指向该树的兼容 junction `C:\Program Files\PowerShell\7`。User PATH 含版本目录，部分计划任务的 action 直写版本路径（以复扫结果为准）。2026-09-04 清障后，ARP（含 WOW6432Node 视图）、winget 已装清单、AppX/Store 均无任何 PowerShell 7 登记。若盘点时再次出现 ARP/winget/AppX 的 PowerShell 7 条目，即为环境漂移。只记录并报告具体键或包路径，不据此升级，不自动清理注册表，等用户处置。
   - 当前版：在全新进程中 Get-Command pwsh.exe 解析实际路径并读 $PSVersionTable.PSVersion；同时核对 junction 目标与 User PATH 版本目录条目仍指向同一版本树。
   - 最新版：gh api repos/PowerShell/PowerShell/releases/latest（tag 形如 v7.6.x，必须 prerelease=false，排除 preview）；gh/直连失败时经 `$PROXY` 代理重试一次。仅当“受管当前版本 < GitHub 最新稳定版”才升级。
   - 升级走受管 zip 流程（持续授权；禁止 winget upgrade --id Microsoft.PowerShell 或 MSI 就地升级——MSI 默认路径会穿透并破坏 junction 与受管布局）：下载官方资产 PowerShell-<新版本>-win-x64.zip 与同 release 的 hashes.sha256，按其 SHA-256 校验 zip；解压到 D:\Codex\tools\PowerShell\<新版本>\；新目录 pwsh.exe 的 Get-AuthenticodeSignature 必须 Valid 且签名方 Microsoft，-NoProfile -Command '$PSVersionTable.PSVersion.ToString()' 必须输出新版本。
   - 通过后重指全部引用面（先按第 6 条写好回滚脚本并记录旧值）：User PATH 的版本目录条目、删除并重建 C:\Program Files\PowerShell\7 junction 指向新版本树；复扫全部计划任务，重指所有 action 中写死旧 pwsh 版本路径的任务，并再次复扫确认无残留。旧版本目录保留为回滚候选。占用 pwsh 的现役进程按总授权可停止后完成升级；先识别自身宿主 shell；若宿主是 pwsh，则替换后由全新 CMD/pwsh 子进程做验收。
   - 验收：从全新 pwsh、CMD、Git Bash 各解析 pwsh 并确认为新版本；复核 D:\Codex\tools\bin 内 python/node wrapper 解析不受影响；任一失败立即执行回滚脚本并复验。升级成功后把 shell-and-runtime.md 中的版本路径事实同步为新版本。结果同样纳入第 8 条汇报与 RESULT.md/LATEST.md：旧→新版本、junction/PATH/计划任务重指证据、回滚候选路径。

13. impeccable 引擎是 active skill `impeccable` 的随附运行时，与上文组件相互独立，无论本次 skill 是否更新都要核对：运行 `pwsh -NoProfile -File D:/Codex/.codex/scripts/Invoke-ImpeccableEnginePrefetch.ps1 -Json`。status=ok 表示 D 盘已有与该 skill `scripts/VERSION` 一致的引擎；缓存缺失时脚本经 skill 启动器从官方 release 下载并按 .sha256 sidecar 校验，属于末段「现有组件升级到官方最新稳定版」的持续授权。status 非 ok 时记录 blocked 并保留输出原文；不要用 `IMPECCABLE_BIN` 指向旧版本绕过。变量语义与事实见 host-runbook\tooling.md「impeccable 引擎」。结果纳入第 8 条汇报与 RESULT.md/LATEST.md。

14. C 盘工具缓存探针（只读，无论本次是否有更新都要跑）：运行 `pwsh -NoProfile -File D:/Codex/.codex/scripts/Test-CDriveToolCacheDrift.ps1 -Json`，把 watched 汇总与 new/changed/removed 写进 RESULT.md 的「C 盘工具缓存」一节。new 或 changed 非空说明有工具在 C 盘新增或改写了内容，违反 D 盘存储策略：只报告路径与可能来源，不删除、不移动。

本自动任务已获得用户对“现有组件升级到官方最新稳定版”及按第 4 条安装既有来源新增正式稳定 skills 的持续授权。永久授权还涵盖在存在官方稳定更新时停止占用进程、经受管 wrapper 重放可安全合并的本地 overlay，以及按第 7 条运行菜单中文化闭包（审计、重放 overlay、合并新译文）。该授权不包括安装无关新组件、预发布版、破坏性迁移、丢弃无法安全合并的 overlay、修改账号权限/凭据或使用 GUI 自动化；第 8 条明确「仅报告」的 Git for Windows 不授权更新。

15. 环境验收与证据读取使用受管入口（调用细节以 scripts/daily-update/README.md 为准）：
   - 先用 preflight-summary.py module --id workstation-operations 获取目标模块导航，不全文输出 manifest。唯一执行面用同入口的 execution-gate 模式。代理用 `python -B scripts/daily-update/preflight-summary.py proxy --verify`，同时检查现场监听与 Git、用户配置，调用受管 HTTP 探针，失败最多重新取证一次。摘要总预算最多 6000 UTF-8 字节，omitted_count 明示省略。npm/npx 的命令配方用 runtime-command --component npm，固定映射到 node aliases。详见 README「有界导航、唯一执行面、工作树与代理摘要」。
   - 开始时用 Read-DailyUpdateEvidence.ps1 验证当次与上次 scope 收据并创建 resume-index.json；恢复或交接时先用 Resume-DailyUpdate.ps1 -IndexPath 直达已登记目录，只展开变化项、未完成单位和裁决区，总预算不超过6000字节。禁止直接全文读取旧 scope-manifest.json 或 resume-index.json；只有有界投影缺少决策必需字段时，才按具体文件和行段补读。scope、证据或文档状态变化后核对并显式刷新索引；复用 Read-SessionDocument 的 StatePath，不全文重复输出未变文档。调用方式以受管 README 的「Read-DailyUpdateEvidence.ps1（有界差分）」与「恢复索引（定位后复用现有 reader）」小节为准。只读 JSON 字段投影可直接用 ConvertFrom-Json/Select-Object；源码语义查询仍遵守 Serena/CodeGraph 路由。不为规避查询门禁把源码伪装成 JSON。旧收据或索引无法验证时明确报告，不以空输出当通过；按具体文件/章节窄读补齐。空输出或空 diff 也必须显式创建对应空证据文件，不得让空管道造成证据缺失。
   - 常见 JSON 探测与验收通过 daily-update-step.py 一步一份新收据，显式声明 required_fields 与业务 equals 谓词；不得用后续成功覆盖先前非零、空输出或业务失败。PowerShell 单次脚本调用复用 Invoke-CheckedPowerShell。Magpie 技能库状态用 Get-MagpieSkillLibraryState.ps1 只读核对进程、library.json 技能登记与 library/skills 链接可读性，缺文件/漂移必须明记；receipt 的 ok 不代表 Magpie 正在运行。接口见 README 的「daily-update-step.py（一步一份新收据）」小节。
   - PowerShell、Python、Git、Node 事务前先用 runtime-health.py shells 在当前版本验证三 shell 验收器；激活后按目标版本重跑。Node 按 2026-11-10 用户规则，当前 v24 LTS 线发现更高官方稳定版即更新；官方 zip+SHA-256 和签名验证通过后才激活，保留旧版本目录、原入口与可执行回滚点，保留全局 npm prefix，不重指无关 PATH，仅切换受管 node hardlink（旧 `D:\Codex\tools\bin\node.exe` 先 `Move-Item` 移入当次备份目录再 `New-Item -ItemType HardLink`，禁用 `Remove-Item`）和 npm/npx wrapper，并验证 crypto/子进程行为。Node 与 npm/npx 版本独立，分开传 --expected-version，不省略已有 npm/npx 入口。使用当前注册表 PATH 的全新隐藏子进程，不能把旧宿主 PATH 或命令退出 0 当最终版本证据。
   - Python 按 2026-11-10 用户规则，发现更高官方稳定版即更新：先核实官方索引与 Python Install Manager 实体，运行 python-update-gate.py prepare，激活前 verify；必须唯一选中精确稳定版并通过官方 manager dry-run（含非交互 --yes，且仍须证明 --dry-run 未执行安装）。WindowsApps 别名不可哈希时，从现役 PythonSoftwareFoundation.PythonManager 包定位实体 py.exe 并显式传 --manager。索引、manager 或选择漂移、fallback、未知 schema 均停止该项；不可仅凭 exit0 更新。plan/apply/rollback 统一使用 scripts/daily-update/python-runtime-transaction.py 与当次配置，不从旧 evidence 复制临时事务；每次 apply 使用新 attempt_id，配置漂移、证据重放或占用恢复失败均闭锁。只在已有备份/回滚和授权事务中执行已验证 install_argv，保留第三方包与独立 Python 3.14.8，不改变其他组件授权范围。
   - MCP 按第 1 条的 `mcp --query` 命令检查实际身份、握手、非空工具列表和只读查询。验收读取单份 `mcp-health.json`，要求新文件、进程退出 0、`ok=true`、`protocol.ok=true`、`query_ok=true`。底层原始记录是逐行 JSON。无结果、旧文件、pending、timeout 或 unknown 均不能记成功。
   - CC Switch Desktop、huashu-design、huashu-nuwa、darwin-skill 已于 2026-11-11 由用户明确退役删除；不得盘点、更新、重装、恢复或重新链接。相关残留仅作历史证据，不进入更新候选。
   - 复盘会话使用现役 retro/scripts/transcripts.py audit（`show` 单次批读保持 `行数 × --max-chars <= 6000`）；嵌套结果非零与外层失败分别记录，预期非零仅在命令语义已证实时用 --expected-exit 结果行:退出码 标注。pending/unknown 必须追踪最终结果，不可按成功计数。
