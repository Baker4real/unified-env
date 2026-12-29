---
type: reference
title: 宿主安全模块上下文
tags: [宿主安全, 模块, safe-delete]
intent: 定义通用 I/O、路径安全、原子发布和树删除的内部平台边界
---

# 宿主安全模块

## 范围

本模块是仓库内部平台，拥有 handle-bound I/O、D 盘路径与 reparse 校验、原子报告发布、可信报告输入、安全诊断与恢复工具，以及 safe-tree-delete 能力。它不是独立产品，也不在当前阶段拆成 Git 仓库。

## 接口

safe delete 的宿主唯一现役入口是 gate shim `D:\Codex\.codex\scripts\invoke-safe-tree-delete.ps1`（canonical，仓库源是 `scripts/invoke-codex-safe-tree-delete-gate-shim.ps1`，跨进程与 POSIX shell 均经托管 pwsh `-File` 直调，不再引导走批处理包装层）。仓库内部模块只通过 manifest 登记的 `scripts/lib/` 稳定 seam 使用 handle-bound I/O、用户环境事务、路径安全、可信输入和原子报告发布；`modules/host-safety/lib/` 是实现目录，不是跨模块入口。调用者不应跨过这些 seam 调用内部删除函数。

gate shim 把每次调用转发给主工作树的 `scripts/Invoke-CodexSafeTreeDelete.ps1`（路径写死在 shim 里），运行时不核对 source closure，所以主工作树就是 live 源：这里 `scripts/` 下 `.ps1` 与 C# 源的改动不经部署工具，在下一次受管删除调用时就生效（C# 变化当场编出并加载新 generation）。其他 checkout 里的改动不影响 live 调用。

## 权威合同

- 浏览器语言/隐私复测、日志与 Markdown 章节安全投影、PowerShell 预检与 Explorer 恢复：`docs/env-governance/host-diagnostics.md`。源码在 `managed/host-diagnostics/`，部署入口 `scripts/Deploy-HostDiagnostics.ps1` 默认只读核对；设备修复状态留在设备文档或运行证据。
- 微信开发者工具内置更新的日志定位、安装器启动分界与有界证据输出：`docs/env-governance/wechat-devtools-update-diagnostics.md`。
- 窗口观察令牌、Windows 原生输入失效停止与 ASAR 有界检索：`docs/env-governance/gui-session.md`；该入口从本仓库导入，源码和测试由本模块拥有。
- 远端 Magpie 便携安装、重复执行与进程验收：`managed/host-diagnostics/RemoteMagpiePortable.md`。
- 删除语义与生产 policy：`docs/specs/2026-07-24-safe-tree-delete-capability.md`
- 批量清理状态、崩溃恢复、策略快照与目录身份验收：`docs/specs/2026-10-10-safe-cleanup-job.md`。新任务先经 `scripts/New-SafeCleanupJob.ps1` 按 gate Check 分组并保存基线，再用 `scripts/Invoke-SafeCleanupJob.ps1` 执行/恢复；状态不扫描全部历史交易。
- `retired-evidence-root` 独立合同：`docs/specs/2026-09-15-safe-tree-delete-retired-evidence-root.md`。本用途条目只作一次性许可；生产 policy 不得残留（测试钉死）。live tracker 以 GitHub Issues 为准，不在本文缓存。
- 性能优化（Plan C# 单遍 walker 已落地、AC1 达标；生产并行 Purge 已接线；端到端 6x 正式验收待环境安静窗口重跑，见 #56）：`docs/specs/2026-08-13-safe-tree-delete-performance-optimization.md`

Plan 阶段自 2026-08-27（#56 Wave A）默认走 C# 单遍 walker（`scripts/lib/CodexSafeTreeDeletePlanSnapshot.cs`）；plan.json 合同不变，等价性与双模式回归见 `reports/safe-tree-delete-issue56-20260827/`。生产排障回退：env `CODEX_SAFE_TREE_DELETE_PLAN_CSHARP_WALKER=0` 强制回 PowerShell 三遍路径（仅字符串 '0' 生效）。

safe-tree-delete lib 编译的全部 C# 组件（Status fast scan、Plan walker 与其余 native 组件）只经 `scripts/lib/CodexHostSafetyNativeLoader.ps1` 加载（#86）：source 变化只发布新的内容寻址 generation（`<variant>\<compositeSha256>\`），不改写已发布文件，所以已加载旧 generation 的进程不受新编译影响，其他 checkout 编出的 generation 也不会覆盖 live 在用的那份；这不等于主工作树与生产隔离（见「接口」段）。#87：整个 generation 在唯一 staging 目录内完成编译与最终布局后一次 no-replace 目录改名发布（不再用固定临时文件名分两次 Move），并发输家只复验赢家、不动赢家文件；校验失败/不完整的 generation 经严格形状核验后原子改名隔离并尽力删除（自愈），混入非 loader 产物则失败闭锁并报可操作错误。env=0 的 base variant 不含 PlanSnapshot，但仍含 Status fast scan。新增 C# 组件只加入 loader 的 source 集，不另建缓存。旧的固定路径 `CodexSafeTreeDeleteStatusScan.dll` 及其 `.sha256` 不再被读写或加载。回归见 `tests/Test-CodexSafeTreeDeleteNativeLoading.ps1` 与 `tests/Test-CodexSafeTreeDeleteNativePublishRace.ps1`。测试验收的两条位置前提：fixture policy 由 checkout 位置派生的套件（Status 系列等；loader 要求 `rebuildable-build-output` root 落在 `D:\(Codex|agents)\projects\` 或 prd-210 worktree 白名单）在 `D:\agents\worktrees\unified-env\` 下必然环境性失败，完整测试门用合规路径的 checkout 或临时 worktree；父进程重定向读取子进程输出做文本断言的套件，子进程脚本固定 `[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)` 与父进程解码对齐——该错配在纯 ASCII 路径下不可见（#87 评审实证：ASCII worktree 全绿、canonical 路径必失败），此类套件关票前必须在含非 ASCII 的 canonical checkout 跑过。

性能史诗 #26 子票 #32/#40/#41/#42 已于 2026-08-19 关闭，现役状态与实测数字以性能 spec「操作者指南」为准；`reports/safe-tree-delete-issue26-20260817/CLOSEABLE.md` 是 2026-08-17 时点快照。

控制面收尾（Archive、退出码传递、`complete` 聚合）以 `docs/specs/2026-07-24-safe-tree-delete-capability.md` 为准：归档合格 terminal 不蕴含 `complete=true`；受管中间层必须转发 `$LASTEXITCODE`。2026-08-13 现场快照见 `reports/safe-tree-delete-control-plane-closeout-20260814/REPORT.md`，不是现役计数。控制面收尾票（#18 系列）状态以 GitHub live tracker 为准，不在本文缓存。

Status 的 C# fast scan 只裁决 producer 规范形态输入，其余回退 `Resolve-CodexSafeTreeDeleteStatusOperation`；`CODEX_SAFE_TREE_DELETE_STATUS_FAST_SCAN=0` 强制参考路径。改认证链时须保留 fast/slow 等价验证。#49 的 2026-08-23 验收是历史样本，不覆盖 #58 的巨型 plan 回归。#90 起 fast scan 在裁决前还要过 `ConvertFrom-Json` 兼容门（空属性名、只差大小写的重名、PSObject 保留名、超出 Int64/UInt64 的整数一律回退参考路径），且严格 JSON 词法失败的错误文本两侧统一为内层 JsonException 消息（不经 PS 方法调用包装）；逐 case fast/slow 差分回归见 `tests/Test-CodexSafeTreeDeleteStatusJsonEquivalence.ps1`。

处理 Status 性能、approved-plan receipt 或部署验收时，读性能 spec 的「Status 冷启动与大 plan 回退（#49 / #58）」节：该处维护 receipt 复用、live plan/policy 重读边界、#58 的 `DONE_WITH_CONCERNS` 验收状态和剩余限制。Apply/Purge 的 `SessionHashCache` 不属于此优化；源码发布、宿主委托路径和正式部署验收分别核验。

BatchPurge 历史查找（spec #73「实现决策 › BatchPurge 单次历史扫描」）默认整批只扫一次历史（fast 模式），跨多条 `os-handle-required` policy 条目的受控批清理显式传 `-AllowMultipleCapabilityRoots`（与 `-CapabilityRoot` 互斥）使单次调用只付一次门锁与一次历史扫描。扫描与逐目标重新认证、`CODEX_SAFE_TREE_DELETE_BATCH_HISTORY_SCAN` 退回开关、失败语义、C# 并行批量预筛（#78，`ClassifyBatchHistoryTransactions` + `EnumerateBatchHistoryTransactionFiles`）与 `historyScan` 结果字段的合同见 capability spec 的 `BatchPurge` 段；这里只记它依赖的前提与维护要求。

- **等价前提**：fast 与 reference 等价，依赖 gate 的独占串行，即批处理期间只有本调用写 evidence；本批写入的记录只指向本批已去重的目标，不会成为其他目标的候选。gate 若改成共享锁或允许并发写 evidence，必须先重新论证这个前提，再保留 fast 模式。
- **维护**：改预筛或参考链时须保留 `Test-CodexSafeTreeDeleteBatchHistoryScan.ps1` 的预筛快慢等价切片。真实历史档位的 `batch-scan-direct` 测量项直接调用批扫描组件，不经删除路径。
- **测试钩子**：扫描后篡改候选的钩子只在 fixture 入口暴露（`-FixtureAfterBatchHistoryScan`），只在 fast 模式扫描成功后调用；生产入口没有可达路径。回归套件是 `tests/Test-CodexSafeTreeDeleteBatchHistoryScan.ps1`。

Status 范围查询（#80，spec #73「实现决策 › Status 范围查询」）：`-TargetPaths`（同样接受 `::` 连接）只回答这些目标，合同见 capability spec 的 `Status` 段。枚举阶段先由 C# `StatusScanCoordinator.SelectScopeCandidates` 读 `terminal-archive.json` 或 `plan.json` 开头的 `targetPath` 声明，排除声明在范围外的记录，fast scan 开或关都执行；范围按完整认证后的 `targetPath` 判定，无法确定的记录一律计入范围。等价前提与 BatchPurge 单次历史扫描相同（gate 独占串行）；已知代价是声明可读、完整认证却会失败的范围外记录不出现在范围结果里。回归套件是 `tests/Test-CodexSafeTreeDeleteStatusScope.ps1`。真实历史档位的 `status-scope-1-target` / `status-scope-10-targets` 取 `status-full-cold-start` 最后一个样本里最新的 targetPath（不足时补不存在的探针目标），所以必须排在它之后。

Lint mode（#79，spec #73「实现决策 › Lint 模式」）是只读体检：不需要确认、不使用目标参数、不写 evidence、不创建 evidence 根、不改 policy；结果没有 `refusalReason`，JSON 模式退出 0，只报告、不拦截。结构问题记 `error`（加载器裁决 `policy-load-refused`、逐条的重复 id / 重复 root / 深度 0 未声明用途、三条加载器结构规则），宿主漂移（root 或推导 owner 缺失、deny 指向文件或不存在）与 evidence 布局（非规范 transaction 位置、非 run 顶层目录数）记 `warning`；deny 类 finding 只给条目 id 与 deny 序号，不回显路径。三条结构规则只在纯函数 `Get-CodexSafeTreeDeletePolicyStructureViolations` 实现一次（返回 `violations` 与 `nestedRoots`）：加载器（#84）任一违例即整个 policy fail-closed，拒绝原文见 capability spec「固定入口」段的结构规则；Lint 逐条列出全部。规则 3 的包含关系只由 `Test-CodexHookPathWithin` 判定，祖先前缀查表只找候选；改查表时须保留 `tests/Test-CodexSafeTreeDeletePolicyStructure.ps1` 里与两两比较 oracle 的等价用例。过宽 root、重复 root（加载器与 Lint）和规则 3 所用的 root 比较键只在 `Get-CodexSafeTreeDeletePolicyRootKey` 实现，与 `Test-CodexHookPathWithin` 同一规范化。条目 id、最小后代深度与深度 0 用途集合的取值规则同样只实现一次，加载器与 Lint 共用。Lint 的结构部分 `Get-CodexSafeTreeDeletePolicyStructureLint` 只读 policy 文件、不探测宿主；CI 以仓库 policy 为输入运行它（`tests/Test-CodexSafeTreeDeletePolicyStructure.ps1` 按套件文件位置定位仓库 policy，必须零 finding）。合同见 capability spec 的 `Lint` 段与「固定入口」段的结构规则，回归套件是 `tests/Test-CodexSafeTreeDeleteLint.ps1`。

policy 维护工具（#82，spec #73）`scripts/Update-CodexSafeTreeDeletePolicy.ps1` 是同 schema 条目与 deny 变更的入口：独立脚本，不经 shim、不是生产入口的 Mode、不进 source closure。它与 shim、部署工具共用 deployment mutex、maintenance marker 和 gate holder lib（`mode=policy-maintenance`）。DryRun 与 Apply 持锁执行同一条检查链：加载器校验现役 policy、按声明式变更集生成候选、候选被加载器接受（加载器执行三条结构规则，现役与候选都必须零违例）、在途检查。Apply 只接受 DryRun 给出的候选 SHA，原子替换落盘，落盘即对宿主生效，git 提交另行完成。在途检查进程内复用 Status 的 candidate-policy preflight（库内已放宽到与现役同 schema 的候选，v5 流程不变）；terminal 记录与 SafeCleanupJob 描述符是 preflight 看不到的，工具只列出、不阻止。合同见 capability spec 的「policy 维护工具」段，回归套件是 `tests/Test-CodexSafeTreeDeletePolicyMaintenance.ps1`。

## 测试

```powershell
node .\scripts\Run-PowerShellTests.cjs --module host-safety --list
```

约定（2026-08-24 CI 首次全绿后固化）：

- CI 的 `fixture` 档按动态矩阵分片（常规推送/PR 由 `changes` 导出 `CODEX_SKIP_SCALE_BASELINE=1` 并收敛为 5 个 `safe-delete-fixtures` 均衡分片，触及 `CodexSafeTreeDelete*`/`CodexHostSafety*` 及对应规模测试或冻结报告时展开为 7 分片；另加 `fixtures` 中的 `host-safety fixtures (rest)`，划分见 `.github/workflows/ci.yml`；只改 `docs/**/*.md` 的推送跳过 `safe-delete-fixtures`，因此其内套件不得读 `docs/`，且 `checkout_mode: sparse` 分片不得读仓库跟踪 `reports/`，`tests/Test-CiFixtureShards.py` 同时校验两套矩阵），片内经 `Run-PowerShellTests.cjs --jobs 4` 按 `HEAVY_POWERSHELL_PRIORITY` 优先并发派发并按实际批次长度收敛 `CODEX_TEST_RUNNER_PARALLEL_JOBS`（`Test-CodexSafeTreeDeleteControlPlane.ps1` 与 `Test-CodexSafeTreeDelete.ps1` 按 `-Slice` 参数化并行）；常规推送在复用仓库内冻结基线的同时完整保留 1k/10k 生产默认路径及小夹具 `-Disable*ForTest` 断言，新增套件的宿主耦合（绝对本机路径、生产 evidence 依赖）要在本地非宿主视角自检。
- 5 个万文件规模套件用 `Write-Stage` 在各段开头打 `STAGE <名称> utc=…` 行，`rg -n "Write-Stage -Name" tests/<套件>` 就是该套件的分段目录；某次 run 的分段耗时用 `scripts/Get-CiTestTiming.ps1 -RunId <id>` 读，跨 run 比较前按 `modules/README.md` 的说明先校准 runner 速度。
- 绝对性能阈值在 fixture profile 一律 record-only（`metTarget*=False` 不影响 `ok`，先例 Phase3Integration/PurgeBatch/JournalPerformance）；硬断言只留给确定性/一致性判据，且按环境（如 `GITHUB_ACTIONS`）分支。
- `Test-CodexSafeTreeDeleteFileSystem.ps1` 实卷段提权感知：非提权且无原生 FAT32/exFAT 卷自动记名 skip（`liveFsLeg=skipped-non-elevated`），提权/有原生卷走真实实卷断言。
- 2026-09-01（#57）：safe-tree-delete issue/scale 套件的 ephemeral fixture、journal、work、livefail 与默认 benchmark live JSON 写到 gitignored `.scratch/safe-tree-delete-tests-*`。`reports/safe-tree-delete-issue*` 与冻结 benchmark 目录只作只读输入。
- Phase3 leftover 根是 `D:\agents\run-evidence\safe-tree-delete`：目录存在则 `leftoverGuardMode=production-host` 并执行三断言；不存在则记名 skip `absent-environment`。
- #75 真实历史档位 `Measure-CodexSafeTreeDeleteHistory.ps1 -RealHistory` 默认只读生产 evidence，并经生产 gate shim 跑 Status，只在与用户确认的安静窗口手动运行。`GITHUB_ACTIONS`/`CI` 为 `true` 时记名 skip `ci-environment`，evidence 根不存在时记名 skip `evidence-root-absent`；产物只写 `.scratch/safe-tree-delete-tests-real-history-*`。fixture 套件显式传入 fixture evidence 和替身 shim；新增测量项追加到脚本的 `$items` 列表。`library-load-cold-start`（#86）在新进程里用 `-ColdStartProbe -LibraryRoot` 加载 shim 委托的仓库 lib（按 shim 的 `$codexSafeTreeDeleteRepositoryEntry` 推出，所以替身 shim 也要给出这个变量），不持 gate、不读 evidence；它分三段计时（native generation、`CodexHostSafety.ps1`、`CodexSafeTreeDelete.ps1`），并把每个 C# 组件程序集归到加载它的那一段。#86 之前 Status fast scan 是 `CodexSafeTreeDelete.ps1` 段里单独加载的程序集，没有自己的加载耗时，前后只能按段比较。
- 2026-10-13（2026-12-29 切片均衡更新）：host diagnostics（`tests/Test-HostDiagnostics.ps1`）不在 `fixture`，由 `diagnostics` profile 拆成两个 Wave 1 CI 分片并行执行——`host-safety diagnostics` 跑 `-Slice Core`（`CheckedPowerShell` + 10 个中等/轻量诊断套件 + 部署夹具检查），`host-safety diagnostics (remote)` 跑 `-Slice Extended`（其余 8 个隔离套件，外层并行时限流 2 路）+ 全部远端/合同 PowerShell 与 Python 诊断套件（两片合计 19 个受管套件，由 AST 自检确保零漂移，单跑不带 `-Slice` 默认全量 `All`）；本地回归 host-safety 时另跑 `--profile diagnostics`。
- 2026-10-20（#93）：部署工具测试 seam 增加 `-GateWaitSecondsForTest` 与 `-InstalledShimGateWaitSecondsForTest`（等锁上限覆盖；生产默认 5/2 分钟与超时输出不变，缺其余测试 seam 时带它们直接拒绝），且测试 seam 生效时 legacy drain 只计命令行含本次 state root 的进程（生产仍全机枚举）。`Test-CodexSafeTreeDeleteDeployment.ps1` 的 S10 用秒级超时覆盖同一超时/holder 合同（不再真等 5 分钟与 2 分钟），S11 覆盖 drain 范围（外部带入口标记的进程不阻塞 fixture 部署、带 state root 标记的仍阻塞）。合同见 capability spec「部署门与维护窗口」。
- 2026-10-21：「安静窗口」的四个可检查条件定义在 capability spec「部署门与维护窗口」的「安静窗口」小节。需要安静窗口时（如 host-live 档位、真实历史档位），从主工作树运行只读检查 `scripts/Get-CodexSafeTreeDeleteQuietWindow.ps1`，退出码 0 才算安静。
- 2026-10-27：profile 实测时长（本机，供设置运行超时参考）：`fixture` 全档约 100 分钟（含 Phase3/PurgeBatch 万文件规模段），`host-live` 约 3–6 分钟。runner 支持 `--only <labelRegex>` 与 `--skip <labelRegex>` 按套件标签过滤（`--list` 同样生效，空选择与非法正则报错），超时中断后先用 `--list --skip <已完成套件>` 对齐剩余集再补跑，不要从头整档重跑。等待安静窗口的升级约定见 capability spec 同节。

## 大文件符号定位

下列核心文件超过千行，修改或核对实现前先跑单次 `rg -n` 取函数/类型行号，再按行号分段读取（避免无界多轮重读）：

| 文件 | 符号索引命令 |
| --- | --- |
| `scripts/lib/CodexSafeTreeDelete.ps1` | `rg -n '^function ' scripts/lib/CodexSafeTreeDelete.ps1 -M 300 --max-columns-preview` |
| `scripts/lib/CodexSafeTreeDeleteStatusScan.cs` | `rg -n '^\s*(public|internal|private)\s+(static\s+|sealed\s+|readonly\s+)?(class|struct|enum|\S+\s+\w+\s*\()' scripts/lib/CodexSafeTreeDeleteStatusScan.cs` |
| `scripts/lib/CodexSafeTreeDeletePlanSnapshot.cs` | `rg -n '^\s*(public|internal|private)\s+(static\s+|sealed\s+|readonly\s+)?(class|struct|enum|\S+\s+\w+\s*\()' scripts/lib/CodexSafeTreeDeletePlanSnapshot.cs` |
| `scripts/lib/CodexHookHandleBoundIO.cs` | `rg -n '^\s*(public|internal|private)\s+(static\s+|sealed\s+)?(class|struct|\S+\s+\w+\s*\()' scripts/lib/CodexHookHandleBoundIO.cs` |
| `managed/host-diagnostics/antigravity-addons/reconcile-addons.mjs` | `rg -n '^(async )?function ' managed/host-diagnostics/antigravity-addons/reconcile-addons.mjs -M 300 --max-columns-preview` |
| `managed/host-diagnostics/antigravity-addons/test-reconcile-addons.mjs` | `rg -n '^(async )?function ' managed/host-diagnostics/antigravity-addons/test-reconcile-addons.mjs -M 300 --max-columns-preview` |

## 依赖方向

`scripts/lib/CodexHostSafety.ps1` 是通用 capability I/O、路径校验、原子发布和严格 JSON 属性合同的唯一实现。`CodexHookPolicy.ps1`、state path inventory、repair transaction 与 safe-delete 入口分别直接加载它；本模块不依赖 hook policy。
