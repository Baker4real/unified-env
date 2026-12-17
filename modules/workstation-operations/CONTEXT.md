---
type: reference
title: 工作站运维模块上下文
tags: [工作站, 模块, 设备]
intent: 定义设备事实、跨设备验收和宿主集成政策的文档边界
---

# 工作站运维模块

## 范围

本模块只拥有设备身份、易变事实、跨设备验收差异和 Sub2API 等工作站集成政策。它是文档/集成域，不是新的代码项目。

## 不属于本模块

- 环境盘点、PATH 和迁移实现属于 `dev-environment`。
- CodeGraph/Serena、hooks 与 catalog guard 机制属于 `codex-host`；设备文档只记录当前采用状态和指针。
- Skill 合同属于 `skill-supply-chain`，不在设备页复制。

## 权威合同

- `docs/environments/jia-li.md`
- `docs/environments/zi-xi-shi.md`
- `docs/environments/ban-gong-shi.md`
- `docs/env-governance/sub2api-update-policy.md`

设备页是时间点快照；变更其他设备的记录必须有该设备的直接证据。证据指针写 `D:\agents\run-evidence\` 下的路径；`tests/Test-DeviceDocRetiredPaths.cjs` 拒绝指向已退役存储根（`D:\Codex\.codex\run-evidence\`、`D:\Codex\.gsd\`）下具体路径的写法。

## 每日更新自动化

- `docs/automation/daily-update-prompt.md` 是日更提示词真源。Google Antigravity（sidecar `codex-ecosystem-update`）每次计划触发新会话，在 `D:\agents\projects\统一环境` 下直接读取该文件执行。当前调度与接管证据见 `docs/environments/jia-li.md`「Codex 生态组件更新」；唯一执行检查见 `scripts/daily-update/README.md`。
- `scripts/daily-update/` 是该自动化的受管集成入口。ledger/上游差分、MCP/三 shell 验收、单步收据、恢复索引与 SM 文本锁的路由统一见同目录 `README.md`。初始导航、代理摘要和 npm/npx 命令配方先走 `preflight-summary.py`，不全文读取 manifest 或枚举所有连接。恢复先用已登记索引进入有界 reader，自动化不得在证据目录重写这些脚本。底层运行时/PATH 事务仍由 `dev-environment` 负责，本模块仅编排验收。
- 更新阶段、Store 身份门、官方刷新后来源/菜单收尾与审计摘要默认出口见 `scripts/daily-update/README.md` 的「更新入口与收尾」。本模块只编排已有事务与 skill-supply-chain 的 guarded 修复；不直接写 active skills、不提供先卸载再安装路径。包签名和高清 MSIX 快捷方式的底层能力由 dev-environment 入口负责。
- 新入口的 Python 回归登记在 `modules/manifest.json`，由现有 `python-node-fixtures` CI 执行；本机验收使用同一 manifest runner。
