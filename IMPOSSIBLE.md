---
type: reference
title: IMPOSSIBLE 清单（CI 极限与物理边界）
tags: [CI, 性能边界, 不可达记录]
intent: 记录经独立盲测证实的不可达目标边界与后续重跑条件，供新模型或平台变化后复验
---

# IMPOSSIBLE.md

记录本项目在硬约束不变下经独立盲测判定的物理/平台边界与未攻克极限。新模型发布或托管平台约束变化时，按「下次怎么重跑」重新验证。

## 2026-12-28｜将 GitHub Actions CI 端到端压到 100x（~1.8–2.0s，不删测试、不降安全门禁、不增付费机器）
- 用的模型：探索（Antigravity 主模型 + 4 路只读探索） / 独立盲测验证（3 路只读盲测，41/41 条主张过 `lion.py check`）
- 提示语：在零删减测试、零放宽安全/BOM/reparse/ACL/边界断言、不把阻断门禁移至 nightly、不新增付费/自托管 runner 的前提下，挑战 `.github/workflows/ci.yml` 端到端 100 倍加速（基线 `804b05f8` run `52297551650` created→done 197s / job wall 183s；最新全绿基线 `494ecc5` run `52318586167` created→done 161s）。
- 给的材料：`D:\agents\projects\统一环境\.github\workflows\ci.yml`、9 份原始作业日志（`52297551650` / `52314198934` / `52318586167`）、`scripts/Run-PowerShellTests.cjs`、`scripts/Run-ManifestTests.cjs`、4 域测试源码与本机微基准。
- 卡在哪：三路独立盲测一致判定 ~2s 目标撞上免费托管 GitHub Actions Windows runner 的不可约物理与契约下限：
  1. **零测试平台固定税 ~10–18s**：免费公开仓库 `windows-latest` VM 排队分配（中位数 ~7s，范围 3–7s+）+ `Set up job`（1–2s）+ 最小直连浅克隆 `git fetch --depth 1 --filter=blob:none --sparse`（~2–3s；原 `actions/checkout@v6` 仅 auth/removeAuth 固定税就占 ~5.9s）+ `safe-delete-fixtures` 保留 `docs_only` 跳过所需的上游 `changes` 门（Ubuntu 队列+平台税 ~8–9s）。
  2. **并发作业硬上限（20 槽）**：免费公开仓库并发上限 20 jobs，无法靠无限横向分片把测试时间摊薄至趋零。
  3. **不可削减的强 Windows 契约与真实等待**：`Invoke-CheckedPowerShell` 继承管道 `WaitAll`（5.0s）、`ExplorerShellRecovery` `ReadinessTimeoutSeconds` 下限（5.0s）、`Watch-WslLaunch` 静默窗下限（5.0s）、`Invoke-GhWithRetry` 生产退避（2.0s）、`Test-CodexSafeTreeDelete.ps1` 2 GiB 稀疏文件 3 次 SHA-256（总读 6 GiB）、FailFast/Exit(197) 崩溃与 BitBucket 独立子进程门禁、真实 NTFS/ACL/reparse/git 校验。
  4. **单轮工程收益实证上限**：通过 P0 安全修补 + Wave 1 工作流直连稀疏拉取/调度重排 + Wave 2 关键路径子进程与硬睡瘦身，预期可达 ~30–65s 级（约 3x–6x），而非 100x（~2s）。
- 猜测原因：托管平台固定税、免费并发配额与不可削减的 Windows 真机/OS 契约共同构成物理下限（非提示词或代码细节问题）。
- 下次怎么重跑：
  1. 若未来迁移至常驻自托管 Windows runner（零 VM 冷排队、本地 git 对象池与预热原生编译缓存、并发 >20 槽），重新测量零测试平台税与满槽分片下限；
  2. 若 GitHub Actions 推出亚秒级预热 Windows 容器/微 VM 且开放 >50 免费并发槽，直接以本仓库最新全绿主干运行日志重跑 `actions-speedup` + 3 路盲测；
  3. 若产品层明确允许将 `Test-CodexSafeTreeDelete.ps1` 的 2 GiB 稀疏文件三次哈希及 5s 真实等待契约从 PR 阻断门禁中变更（当前硬约束明确禁止），须先经专项安全评审再评估。
