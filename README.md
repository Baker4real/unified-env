---
type: readme
title: 统一环境治理
tags: [环境治理, 项目说明]
intent: 说明统一环境项目的能力、入口和当前治理边界
---

# 统一环境治理

本项目用于治理本机开发环境：先只读盘点事实，再生成 dry-run 计划，最后只在明确授权下逐项迁移、更新或重建。

核心原则：该共享的共享，该隔离的隔离。共享缓存和可复用工具入口优先放到 D 盘；项目本地 `.venv`、`node_modules`、服务状态和凭据目录默认保持隔离。

仓库当前按五个模块维护：`dev-environment`、`codex-host`、`skill-supply-chain`、`host-safety` 和 `workstation-operations`。导航、依赖与迁移规则见 `modules/README.md`；机器可校验的 ownership/interface/test 真源是 `modules/manifest.json`。当前处于保留现役路径的 `expand` 阶段，尚未拆 Git 仓库。

主机诊断工具的源码、部署和验收见 [主机诊断与安全恢复](docs/env-governance/host-diagnostics.md)：提供浏览器语言/隐私复测、有界日志与 Markdown 章节投影、PowerShell 执行预检、NVIDIA 下载状态与任务栏快照，以及默认只读计划的 Explorer 恢复入口。

## 当前能力

- 可信环境治理报告链分别记录 Process、User、Machine PATH，并用 `generationId` 和源 JSON SHA-256 配对校验当前 JSON/Markdown 产物。
- 环境迁移、项目本地环境重建、备份保留和依赖更新均先生成 dry-run；真实迁移、更新或删除仍需对具体项显式授权。
- 备份保留 apply 受 schema、覆盖完整性、候选一致性和 manifest 安全门约束，不从过期报告推断可执行动作。
- Codex 主机钩子治理由 `scripts/Invoke-CodexHostHookReconciliation.ps1` 作为唯一当前生产入口统一维护；当前受管 lifecycle hooks 为 `codex-state-preflight`、`github-cli`、Serena activation、cleanup 与 reminder。`github-cli` 的 SessionStart wrapper 仍是现有 pwsh `.cmd`，不走 hidden-console launcher。其他宿主的用户级钩子由各自的注册机制管理，源码与注册边界见 [Codex 宿主模块](modules/codex-host/CONTEXT.md#范围)。该协调器提供只读 `Check`、显式 `Repair` 与受 evidence 约束的 `Restore`；后者只能使用同一 Codex home 固定 evidence root 的直接子目录。生产 wrapper 通过受管 hidden-console launcher 启动最终 PowerShell/Python 进程，显式禁止外部控制台窗口，同时保留协议流与退出码。旧 ProductionFull 与 registration-repair façade 已稳定拒绝，历史 fixture/core 仅保留测试价值；协调器不写入 `approval_policy`、`sandbox_mode`、`features.hooks` 或 `unified_exec`，省略 `features.hooks` 时遵循官方默认启用，合法的 inline `[hooks]` 保留，退役 hook 不会由 Restore 重建。manifest 的 `trustedProjects` 仅补齐精确项目根，`retiredProjectTrusts` 是精确根 denylist：evidence 与 Restore 均不得保留或回流退役 trust，其余用户 trust 保留。
- Codex CLI、Node、Python、PowerShell、CMake、Rust、CodeGraph 与 Serena 的设备级入口、版本和运行边界已于 2026-12-30 拆出至私有仓 `D:\agents\projects\workstation-ops\docs\environments\jia-li.md` 及主机 runbook；操作前从当前机器复核，不把概览中的历史测试结果当成当前健康证明。
- `.NET` 默认入口的收敛状态与待授权修复边界、WSL 和 Windows Terminal 的设备事实同样见上述设备文档；skill ledger 的 coverage 与 duplicate 数量从当前校验读取。
- 已固化上游稳定 skill 约束并同步 Matt stable catalog：稳定目录与上游对齐，严格资源闭包和 ledger 一致性检查通过；活动数量、哈希和上游版本属于易变状态，操作前必须实时复核。`skills/in-progress/**` 不安装；用户明确退役的 skill 不保留本机备份。
- Skill Catalog 的仓库源实现已落地：默认只读扫描 active、system 和 plugin-cache，来源以本机 ledger / `SOURCE.md` 为准；它不安装或更新 skill、不访问网络、不读取凭据、不注册 hook。实现位于 `modules/skill-supply-chain/implementation/generate_skill_catalog.py`，根入口 `scripts/generate_skill_catalog.py` 负责稳定路径适配；部署后的本机派生输出位于 `D:\Codex\.codex\skill-catalog\`；一次性运行证据按 run id 写入 `D:\agents\run-evidence\`。
- 功能钩子分层恢复的 path inventory/state policy、local-only preflight、Serena 行为 hooks、provider 显式维护和 production/legacy manifest 分离均已有专项实现，并通过定向 fixture 回归。`github-cli` 现为 SessionStart 生命周期钩，不再只是显式维护入口。fixture 全量 reconciler 回归不依赖 live 配置所有者；获授权的 live Repair 与验收只通过当前 reconciler 和当前主机状态执行，不得从历史 evidence 推断或手工写入 Serena 配置或权限策略值。
- 宿主递归目录删除与 terminal evidence 归档只通过受管入口执行，现役 mode 与确认合同以 `docs/specs/2026-07-24-safe-tree-delete-capability.md` 为准；精确退役 evidence 目录用途见 `docs/specs/2026-09-15-safe-tree-delete-retired-evidence-root.md`。仓库生产 policy 当前仍是 schema v4，v5 的隔离宽限期、producer fence 和完整 Restore 合同尚未激活。
- Git 的唯一现役发布政策要求全部普通 closeout/push skill（包括 GitHub `github:yeet` 与 `neat-freak`）只发布到用户拥有远端的 `main`。GitHub plugin overlay 已与该政策对齐并通过 live policy test；connector、PR 与 `gh` fallback 能力保留，commit/push/PR 仍只在当前任务明确授权后触发。临时分支只在事前确认后使用，历史 patch-stack 只报告、不自动创建或删除。

## 关键入口

- 项目上下文：`CONTEXT.md`
- 模块导航与归属真源：`modules/README.md`、`modules/manifest.json`
- 设备差异与跨设备运维（已拆出为独立私有仓）：`D:\agents\projects\workstation-ops\docs\environments\{jia-li,ban-gong-shi,zi-xi-shi}.md`
- Antigravity 桌面扩展与启动器（已拆出为独立仓）：`D:\agents\projects\antigravity-addons\`
- Windows GUI 适配与 ASAR 工具（已拆出为独立仓）：`D:\agents\projects\windows-agent-tools\`
- 退役一次性主机诊断脚本（已归档）：`D:\agents\projects\misc\outputs\retired-host-diagnostics\`
- 迁移政策：`docs/env-governance/d-drive-layout-and-migration-policy.md`
- Codex 远端插件 catalog guard：`docs/env-governance/remote-plugin-catalog-guard.md`
- Skill Catalog 仓库源：`modules/skill-supply-chain/implementation/generate_skill_catalog.py`、`scripts/generate_skill_catalog.py`、`docs/plans/2026-07-13-local-skill-catalog-implementation.md`
- Skill 安装事务的仓库源由 module implementation 中的共享 `SOURCE.md` 解析器、catalog generator、system provenance repair、Store identity provider、installer 入口及其模块与根 command adapter 组成部署闭包（完整清单见 `scripts/Deploy-SkillInstallGuarded.ps1` 的 `$sourceFiles`）；现役 `D:\Codex\.codex\scripts\` 是受管部署产物，installer 从同目录解析其依赖，不依赖项目源仓库路径。后续源文件变更、移动或拆分仓库前必须通过 `scripts/Deploy-SkillInstallGuarded.ps1` 重新部署并核验 hash；现役规范入口是 `D:\Codex\.codex\scripts\install-skill-guarded.ps1`；设计见 `docs/specs/2026-07-14-skill-install-guarded-wrapper.md`。
- Codex 主机钩子治理：`docs/specs/2026-07-11-host-hook-reconciliation-design.md`
- Codex Hook 治理设计：`docs/specs/2026-07-11-codex-hook-governance-design.md`
- 功能钩子分层恢复设计/计划：`docs/specs/2026-07-13-functional-hook-preflight-design.md`、`docs/plans/2026-07-13-functional-hook-preflight.md`
- 受管安全树删除：`docs/specs/2026-07-24-safe-tree-delete-capability.md`；精确退役 evidence 目录用途：`docs/specs/2026-09-15-safe-tree-delete-retired-evidence-root.md`。2026-08-13 起 Plan 会写 `fileIdentitiesV2`，Apply/Purge 仍走 `treeManifest` 认证；未完成项见 `docs/specs/2026-08-13-safe-tree-delete-performance-optimization.md` 与 GitHub Issues live tracker。
- Git `main`-only 现役政策与历史 default-branch overlay：`docs/specs/2026-07-13-github-default-branch-skill-policy-design.md`、`docs/plans/2026-07-13-github-default-branch-skill-policy-implementation.md`
- 现役 tracker/spec/tickets：GitHub Issues，约定见 `docs/agents/issue-tracker.md`；`.scratch/unified-env/` 保留为历史记录，不作为新事项模板。
- 可信盘点设计：`docs/specs/2026-07-10-environment-inventory-trust-design.md`
- 可信盘点实施计划：`docs/plans/2026-07-10-environment-inventory-trust-implementation.md`
- 环境更新执行报告：`reports/env-update-execution-20260706/REPORT.md`

## 主要报告

以下报告都是带时间戳的事实快照。JSON/Markdown 配对校验只证明同一次生成的来源一致；真实迁移、更新或删除前必须重新生成相关报告并现场核验。

- 只读盘点：`reports/env-inventory/REPORT.md`
- 迁移 dry-run：`reports/env-migration-plan/PLAN.md`
- pip cache 迁移证据：`reports/env-migration-execution/pip-cache/`
- 更新准备：`reports/env-update-readiness/REPORT.md`
- 失效 PATH 入口清理 dry-run：`reports/stale-path-entry-cleanup-dry-run/PLAN.md`
- 项目本地环境审查：`reports/project-local-env-review/REPORT.md`
- 项目本地环境重建 dry-run：`reports/project-local-env-rebuild-plan/PLAN.md`
- 当前备份膨胀治理 dry-run：`reports/backup-retention-dry-run-current/BACKUP-RETENTION-DRY-RUN.md`
- 备份清理 apply manifest：仅在最新 schema 3 production dry-run 现场验证通过、覆盖完整且存在 directory candidates 时生成；当前状态以上述报告为准。
- `codex-account-switch` 依赖更新 dry-run：`reports/codex-account-switch-dependency-update-dry-run/PLAN.md`

## 验证命令

从仓库根目录使用 Node 编排 PowerShell 7.6+ 测试。PowerShell 只逐项启动测试文件；文件枚举、排序和参数化用例编排均由 Node 完成。默认使用 PATH 中的 `pwsh`；非标准路径可通过 `PWSH_PATH` 指定完整 `pwsh.exe` 路径，脚本会确认它是 PowerShell 并拒绝低于 7.6 的版本：

```powershell
node .\scripts\Run-PowerShellTests.cjs
```

仅查看将执行的测试清单：

```powershell
node .\scripts\Run-PowerShellTests.cjs --list
```

查看某个模块的默认 `fixture` 测试清单：

```powershell
node .\scripts\Run-PowerShellTests.cjs --module dev-environment --list
```

`host-live` 会读取真实宿主状态或写入受管 evidence，只能显式选择，例如 `--module codex-host --profile host-live --list`。无 `--module` 的旧入口保持原有全量 PowerShell 行为。

模块 ownership/interface/test 边界校验：

```powershell
node .\scripts\Validate-ModuleBoundaries.cjs --json
node .\tests\Test-ModuleBoundaries.cjs
```

manifest 登记的 Python 与 Node 测试（默认取各 owner 的 `fixture` profile，`--kind python|node` 只跑其中一种）同样由 Node 编排：Python 文件以 `python -B` 运行，Node 文件用当前 Node 运行，结尾汇总，任一失败即非零退出。Node 不经 shell 启动解释器，只在 PATH 中查找 `python.exe`，会跳过 `.cmd` shim；需要固定解释器时用 `PYTHON_PATH` 指定完整路径：

```powershell
node .\scripts\Run-ManifestTests.cjs
node .\scripts\Run-ManifestTests.cjs --module skill-supply-chain --list
node .\scripts\Run-ManifestTests.cjs --module codex-host --profile host-live
```

断言真实宿主状态的测试（如 `D:\Documents\Codex` 目录、`D:\Codex\.codex` 已部署的 skills）登记在 `host-live` profile，只在显式选择时运行。CI 的 Python and Node fixtures job 加 `--exclude-host-bound --jobs 4`：整套依赖仓库外宿主脚本的 fixture 测试登记在 `scripts/Run-ManifestTests.cjs` 的 `HOST_BOUND_TESTS` 中并附原因，CI 只报告、不运行；`--jobs <n>` 按有界并发池运行互不干扰的 Python/Node 用例（先串行跑 `Test-ModuleBoundaries.cjs` 避免工作树枚举竞争），本机默认 `--jobs 1` 全量顺序执行。日更单步收据是混合套件，其中三个独立宿主用例在缺少安装入口时逐项显式 skip，其余用例继续执行；具体边界见 `scripts/daily-update/README.md`。

其余专项入口：

```powershell
python -B .\scripts\generate_skill_catalog.py --dry-run
node .\tests\Test-GitDefaultBranchSkillPolicy.cjs
node .\tests\Test-GitHubDefaultBranchSkillOverlay.cjs
```

## 安全边界

- 不自动迁移 `C:\Users`、`Program Files`、WindowsApps、凭据、浏览器 profile、数据库或服务状态。
- 不自动删除 C 盘旧源目录；删除需要单独显式授权。
- 不跨项目复用项目本地依赖目录。
- 不在 dirty repo 中更新依赖、锁文件或环境目录。
- 输出和证据必须留在 D 盘允许路径。
- 本仓库在 GitHub 上公开：`.githooks/pre-commit` 在提交前扫描暂存改动里的 Tailscale/RFC 1918 地址和个人邮箱，命中即拒绝提交（规则与 `managed/claude-hooks/claude-public-push-guard.mjs` 同源）；新克隆先运行 `git config core.hooksPath .githooks`。
- 本机有共享知识库时，提交前还会检查暂存删除或改名的旧路径。若知识页的 `sources` 仍在引用，先将来源更新为新路径或经核验的历史快照。
- 推送更新 main 时，`.githooks/pre-push` 用 gh 查 main 上最近一次跑完的 CI，没通过就在推送输出里提醒并给出 run 链接（gh 不可用、未登录或 10 秒内没返回时说明没查到，只提醒不拦）；随后在本仓存在 `modules/manifest.json` 与 `.github/workflows/ci.yml` 时静默快检 `Validate-ModuleBoundaries.cjs --rev HEAD`，并在触及 CI 分片或模块清单文件时自动运行 `tests/Test-CiFixtureShards.py`，未通过则拒绝推送。

## Git 分支策略

- 本项目是独立治理仓库，不是第三方上游的本地补丁栈仓库。
- 不维护 `patch-stack/*` 远端分支；回滚和审计以 `main` 的普通 Git 历史、报告和证据目录为准。
- 仓库名称不授予 `patch-stack/*` 发布权限；历史 refs 仅作审计，例外操作须按现行 Git 发布政策取得针对具体仓库和 ref 的明确授权。
