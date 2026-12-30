---
type: reference
title: Skill 安装事务 Wrapper 设计
tags: [设计, skill-install, transaction]
intent: 说明 Skill 安装事务 Wrapper 的目标和一致性保证
---

# Skill 安装事务 Wrapper 设计

状态：已实施并通过本机验证。

## 目标

把 skill 安装/更新的“完成”定义为一个可验证的后置状态：active skill、`SOURCE.md`、统一来源台账、资源闭包和本机 Skill Catalog 必须同时一致。

## 单一职责

| 层 | 唯一职责 | 入口 |
| --- | --- | --- |
| 候选治理 | 来源、采用度、重叠、`writing-for-agents` 和 install/update 决策 | `D:\agents\skills-manager\skills\skill-install-guard\SKILL.md` |
| 事务执行 | 暂存、备份、激活、台账写入、回滚和后置校验 | `D:\Codex\.codex\scripts\install-skill-guarded.ps1` |
| 派生目录 | 从 active root、`SOURCE.md` 和 ledger 重新扫描生成 catalog | `modules\skill-supply-chain\implementation\generate_skill_catalog.py`（根 adapter：`scripts\generate_skill_catalog.py`） |
| 上游下载 | 只提供候选下载/复制能力 | `.system\skill-installer` |

不把回写逻辑放进被安装的 skill，也不修改 bundled `.system` 安装器。skill 是提示词规则，不是可靠的安装后回调；原始安装器只复制目录，无法保证台账和 catalog 同步。

## 事务流程

1. `skill-install-guard` 产生 decision manifest，必须包含 `install` 或 `update`、`source-pass/source-review` 和 `writing-for-agents` 通过证据。
2. wrapper 将远端候选下载到 D 盘 staging；本地 `--candidate` 必须先用 decision manifest 绑定 `SKILL.md` 和安装载荷 SHA-256，再复制已审查内容。安装载荷排除任何层级的 `.git`、`__pycache__` 和 `.pyc`，这些来源仓库/解释器元数据不进入 active skill。所有 D 盘输入和写入路径都检查目标及全部既有祖先，任何父级 symlink、junction 或其他 reparse point 都在读取、暂存、备份或激活前失败闭锁；canonical identity 读取还必须先完成 candidate 与 predecessor 整树 reparse 审计。顶层和 manifest 声明的 bundled skill 若包含 `agents/openai.yaml`，wrapper 必须结构化解析并要求 `interface.display_name` 是只含可打印 ASCII 的非空英文身份；只有 `short_description` 和 `default_prompt` 等解释字段可中文化。YAML 非法、字段类型错误或非 ASCII 身份都必须在 active/state 备份之前失败闭锁。
3. wrapper 在事务身份建立后把已验证的 decision manifest 原子快照到持久 transaction evidence，并写入/保留 `SOURCE.md` 和 staging ledger。受管追加记录用 transaction evidence 与快照替代本地 candidate 和原始 decision manifest 输入路径；repo/ref/upstream、active path 等持久来源字段继续保留。候选已有记录仍包含当前输入路径或本机临时根时在激活前失败闭锁。父 skill 内会被运行时发现的 bundled skill 必须由 `bundled_skills` 逐项绑定安全相对路径和 frontmatter 名称，并各自保留可验证的 `SOURCE.md`；wrapper 把其 active-root 相对目录写入同一事务 ledger。随后运行严格资源闭包检查。
4. wrapper 在 active root 下重新创建候选内容，不移动 staging 目录，也不复制 staging 的 owner、DACL 或 SACL；目标目录和文件必须继承本机 active root 的权限。
5. wrapper 备份旧 active skill，再原子换入候选；Windows 备份移动前清除旧树只读位，该属性规范化本身也必须位于同一恢复边界内。若属性规范化或复制式移动在清理阶段失败，则合并源树与事务备份、恢复原只读属性，并按旧树内容 seal 证明恢复。回滚已有 active skill 时，删除当前 active 前必须先证明事务备份存在且匹配旧树 seal；删除已换入目录前还必须证明当前路径同时匹配本事务换入前捕获的目录 identity（volume/file index）与 payload seal。缺失、不匹配或路径消失时保留现状并标记 `rollback-failed`。无法证明恢复时状态必须为 `rollback-failed`。canonical rename 在 preflight、旧名退场后和真正换入前持续断言 successor 不存在，并使用 Windows 原子 no-replace rename；竞争产生的意外 successor 原样保留，既不备份成普通 update，也不覆盖或删除。换入后立即在独立子进程中枚举并读取全部文件，同时验证目标树不存在受保护 ACL。任一项失败都回滚，事务不得标记成功。
6. wrapper 更新 `D:\agents\skills-manager\skills\.downloaded-skills-source-state.json`；只有 decision manifest 明确提供且通过白名单校验的来源元数据才可覆盖既有字段。
7. wrapper 调用 `generate_skill_catalog.py --write`，再运行闭包、catalog 条目、ledger coverage 和 `SKILL.md` SHA-256 复核。
8. 事务身份建立后的任一步失败都恢复 active 目录和状态文件，并把失败/回滚结果写入 `D:\agents\run-evidence\skill-install-guarded\`。事务 manifest 记录 decision 快照的持久路径和 SHA-256，成功、dry-run 与事务内失败结果使用同一证据身份。decision 输入在事务身份建立前消失、不可读或变化时返回受管错误，但不声称已生成事务 evidence。

`--dry-run` 在第 3 步之后、任何 active/state 备份之前返回。返回 `dry-run-pass` 前，wrapper 用同一个生成器只读跑一次 `generate_skill_catalog.py --dry-run`，让第 7 步会拒绝的 ledger 冲突在 dry-run 就失败：不论冲突在本事务没碰的 skill 里（2026-11-06 官方 `.system` 刷新后 review-agent 的调用策略冲突即如此），还是由候选引入。输入按 apply 后的状态投影：`--overlay-root <staging>` 加每个闭包 target 的 `--overlay-target`，把 target 子树换成 staging 里的同一相对路径（staging 里没有的 target 按删除投影，对应 rename 旧名和 merge 退役名），其余照读 active root；`--ledger` 是第 6 步 `update_ledger` 会写出的 ledger，存为 evidence 的 `dry-run-ledger.json`，live ledger 不动。所以候选修掉 target 自身既有冲突、或重装 ledger 标为 deleted 的 skill 时照常通过。闭包仍对 live root 计算，因此只带本事务的 `--closure-baseline`、不带 `--closure-target`：live 里旧 target 的 finding 不阻塞，staging payload 的闭包已由第 3 步检查。生成器的冲突报错列出冲突 artifact，输出在 evidence 的 `dry-run-catalog-check.stdout.txt` 与 `.stderr.txt`；`--overlay-root` 不能与 `--write` 同用，catalog 只从真实 active root 写入。

`activation_readability` 只证明安装后的文件系统权限、枚举和读取健康；Skill Catalog 的 `runtime_verification=unverified` 仍表示尚未验证 skill 行为本身，两者不能互相替代。

`magpie_library` 只说明 Magpie Library 是否按名称列出了本事务换入的 active skill（2026-11-08 起）：Skills Manager 当天卸载后，各 agent 的 skill 链接由 Magpie 按 Library 部署，Library 没列出的新 skill 到不了经 Magpie 部署的 agent；Codex 经 `D:\Codex\.codex\skills` junction 直读统一根，不受影响。全部后置校验通过后，wrapper 只读 `D:\Codex\.config\magpie\library.json` 的 `skills[].name`；其余内容（`mcp` 段含凭据）不进入结果、stderr、evidence 或错误信息。结果为 `present`（全部 target 已列出）、`missing`（列出缺少的 target 并给提示：在 Magpie 的 Library 页以该 skill 目录为 folder source 添加，再运行 `magpie library sync`；同时向 stderr 打一行 `[magpie-library]` 警告）或 `unknown`（读不到、非法 JSON 或没有 `skills` 数组，带固定原因码 `reason`）。检查 fail-open，任何结果都不改变事务结局；dry-run 和失败事务不做此检查，`.system` scope 记为 `null`。

## Decision manifest 最小格式

```json
{
  "decision": "install",
  "source_status": "source-review",
  "writing_for_agents": { "status": "no-change" },
  "skills": ["example-skill"],
  "bundled_skills": [
    {
      "path": "node_modules/example-runtime/lib/tools/trace",
      "name": "example-trace"
    }
  ],
  "candidate_integrity": {
    "algorithm": "sha256(utf8(concat(sorted_unicode_codepoint(D + tab + relative_posix_directory + lf, or F + tab + relative_posix_file + tab + file_sha256 + lf)))); excludes any path segment named .git or __pycache__, and files ending in .pyc",
    "excluded": ["**/.git", "**/.git/**", "**/__pycache__", "**/__pycache__/**", "**/*.pyc"],
    "directory_count": 2,
    "file_count": 3,
    "tree_sha256": "<64-hex-sha256>",
    "skill_md_sha256": "<64-hex-sha256>"
  },
  "source": {
    "id": "owner-repo",
    "repo": "owner/repo",
    "ref": "main",
    "upstream_path": "plugins/example/skills/example-skill",
    "ledger_updates": {
      "installed_version": "1.2.3",
      "status": "updated-with-local-overlay"
    }
  }
}
```

`writing_for_agents` 是现役 decision manifest 的唯一机器字段名；`writing_great_skills` 已退役，只允许作为历史 evidence 原样保留。新 manifest 使用旧字段或同时提供新旧字段时必须失败闭锁。

`candidate_integrity` 对本地 `--candidate` 是硬门槛。wrapper 的 `--candidate-integrity-only` 只读入口生成该对象；决策生产方必须把其原样写入 manifest，普通事务缺少 decision manifest 时在创建锁、temp 或 evidence 目录前失败闭锁。指纹同时绑定目录拓扑与文件哈希。Git candidate 在复制前另按受跟踪的文本载荷（含点文件和无扩展名文件）比较 HEAD blob 与工作树行尾：HEAD 为 LF 而工作树含 CRLF 时以 `candidate-line-ending-crlf` 失败，不复制候选、不激活、不创建备份，空暂存目录随事务清理；非 Git 本地候选和 HEAD 本身含 CRLF 的官方原文不按这条规则改写。wrapper 在复制前按上述固定排除规则重算输入指纹，复制后再次验证同一指纹；候选新增、删除或修改任何会进入 active 的文件或目录都会在备份和激活前失败。事务 manifest 同时记录输入绑定、decision manifest 快照路径及其 SHA-256、被排除文件的数量/总字节和写入 `SOURCE.md` 后的 staging seal；activation 在复制前、复制后、原子换入前和换入后都必须对照同一 seal，并在每次 seal 计算中拒绝 symlink、junction 或其他 reparse point。`.git` 或 `__pycache__` 无论是目录还是普通文件都不进入安装载荷；`.pyc` 只在它是文件时排除，同名普通目录属于受绑定载荷。被排除元数据若原先存在于 active skill，只保留在该次 update 的事务回滚备份中，不复制进新 active payload。候选已有 `SOURCE.md` 时，最后一个独立 `---` 分段必须无歧义地包含与目标目录一致的 `Skill`；仅未知字段、空值或冲突均在写入前拒绝。本次事务的记录只由 wrapper 追加，候选只保留 active 已有的记录：update 候选 `SOURCE.md` 的分段比 active 副本多即拒绝，原地修复已有分段仍放行；manifest 的 `local_overlay.summary` 非空时，候选末条记录没有 `Guarded transaction evidence`、`Local overlay` 却与本次相同，而 active 末条记录不带这一 overlay，视为本次记录的手写副本，同样拒绝（wrapper 之前的旧记录没有证据行，overlay 不变时 manifest 可重复其摘要）；两者都在暂存阶段失败闭锁，active 与 ledger 不变。canonical rename 按下文合同由候选携带后继身份记录，不受这两条限制。候选 `SOURCE.md` 全文（含历史分段）与 wrapper 生成的追加记录都不得含有 TAB、LF、CR 以外的 C0 控制字符，错误按行号报告，用于拦截非 raw 字面量把 `\a` 写成 BEL 一类的损坏。当前记录若含 `Local path` 或 `Active root`，必须与本次目标的 `<active-root>/<skill>` 和 active root 指向同一位置：先做词法规范化比较，只有本地盘符绝对路径才再经 realpath 比较，因此旧根 junction（如 `D:\Codex\.codex\skills`）视为同一位置，UNC 或设备路径不解析；历史分段的路径不比对。候选没有 `SOURCE.md` 时，wrapper 才生成新的受管记录。候选 `SOURCE.md` 在追加受管记录后仍命中本机临时根、当前 candidate 或原始 decision manifest 路径时拒绝事务；只有 wrapper 生成且值精确匹配的 `Local path`、`Active root`、`Guarded transaction evidence` 和 `Decision manifest` 字段可在自定义测试根下豁免临时根检查，不能用共同祖先遮蔽其他路径。

菜单身份预检是 `candidate_integrity` 之后、`SOURCE.md` 受管追加和 active/state 备份之前的独立硬门槛。它不把展示名强制改写成目录 slug，也不翻译任何字段；只接受由可打印 ASCII 组成的 `interface.display_name`，从而保留上游英文名称和品牌写法。缺少 `agents/openai.yaml` 或 `interface.display_name` 不由该门槛补造字段，仍由候选治理和其他 schema 校验决定是否可接受。

`bundled_skills` 只允许用于单个本地 `--candidate`。每一项只能包含 `path` 和 `name`：`path` 必须是 candidate 内不含绝对路径、反斜杠、空段、`.`、`..`、`.git` 或 `__pycache__` 的 POSIX 相对目录，`name` 必须与该目录 `SKILL.md` 的 frontmatter 完全一致，且不能与顶层目标或其他 bundled skill 仅大小写不同。目录必须包含安全普通文件 `SKILL.md` 与 `SOURCE.md`；当前 provenance 记录必须有一致的 `Skill`，以及不含用户信息、query 或 fragment 且带 hostname/path 的 HTTPS `Source repository`、`Upstream path`、`Ref` 和 `Commit or revision`。bundled `SOURCE.md` 同样拒绝 TAB、LF、CR 以外的 C0 控制字符；wrapper 不向 bundled 记录追加受管分段，所以其当前记录若含 `Local path` 或 `Active root`，必须分别指向 `<active-root>/<top-level-name>/<bundled-path>` 和 active root。暂存态与 live 态都按 `<top-level-name>/<bundled-path>` 校验唯一 ledger coverage、catalog 相对路径和两个 provenance 文件的 SHA-256。`manifest.skills` 仍只声明顶层安装目标，不能把 bundled 路径伪装成额外顶层安装目录。

`source.upstream_path` 只用于已审查的 `--candidate`：它把本地暂存候选映射回真实仓库子路径，确保新写入的 `SOURCE.md` 可精确追溯。仓库根使用精确值 `.`；其他值必须是仓库内的 POSIX 相对路径，不接受绝对路径、反斜杠、反引号、不可打印字符、空段、`.` 或 `..` 路径段。省略时为兼容旧调用仍回退到候选目录名。它与 `source.ledger_updates.path` 不同，后者是统一来源台账已有的本地路径字段。

`source.commit`、`source.catalog_ref`、`source.revision` 按此顺序取第一个非空值，写进目标来源组的 `last_checked_commit` 和 `catalog_ref`。这个检查点表示整组已按该上游版本核对过，所以组内还有本事务没覆盖的 skill、且该值与组内已记录的检查点不同时，wrapper 失败闭锁：创建 evidence 目录前核对一次，暂存完成、重新读入台账后、备份之前再核对一次。覆盖范围是 `manifest.skills`、canonical rename 的旧名、merge retirement 的被退役名，以及它们之下的 bundled 路径。两个值都是 7 到 40 位十六进制、且一方是另一方前缀时视为同一 commit；其他 revision 去首尾空白、忽略大小写后按精确值比较。只改本机 overlay 时省略这三个字段；已按该值核对过整组时，写布尔值 `source.advance_group_checkpoint: true` 放行，它必须与这三个字段之一同时出现。canonical rename 必须带 commit，组内还有其他 skill 时只能先核对整组再声明。

`decision=update` 才允许替换已有 active skill。直接调用 `.system\skill-installer`、手工复制到 active root 或跳过 decision manifest，都不算完成的安装流程。

本机允许重放的官方 `.system` local overlay 使用同一事务入口，并在 manifest 中显式绑定 `target_scope: "system"`。该分支只接受经过 `candidate_integrity` 绑定的本地 candidate；frontmatter 与 `manifest.skills` 仍使用 canonical basename，目录换入、`SOURCE.md` identity、ledger key 和 catalog postcheck 使用 `.system/<name>`。catalog 生成与 strict resource closure 始终以顶层 active root 为输入，禁止把 `.system` 子目录伪装成新的 active root。该分支当前不承载 canonical rename、merge retirement 或 bundled skill。

`skill-creator` 的 quick_validate 兼容更新须分别绑定 ledger 中的 official baseline 与当前 effective baseline：decision manifest 的 `official_integrity` 等于既有 official 记录，active payload 及其 `SOURCE.md` 必须匹配 ledger 当前有效态。已有 `display-only`（底层为 `none`）时，兼容层的 `base_overlay` 完整保留该展示投影及 `baseline_file_sha256`，`baseline_integrity` 保留此次更新前的有效指纹；不把中文化内容重新认定为官方原文。`SOURCE.md` 保留旧记录字节并追加新的 current record，当前记录继续使用原官方指纹并注明展示层及更新前有效基线。候选差异仍严格限定为 `SKILL.md`、`scripts/quick_validate.py`、`scripts/test_quick_validate.py` 三个文件；其他未知底层 overlay、active/SOURCE 漂移或 postcheck 不一致均失败闭锁或回滚。

`source.ledger_updates` 可选且只允许更新 `action`、`installed_version`、`path`、`repo_stars`、`repo_stars_checked_at`、`resource_paths`、`status`、`tag`。`action`、`installed_version`、`path`、`status`、`tag` 和 `resource_paths` 各项必须是非空、可打印且无首尾空白的规范字符串。`repo_stars` 必须是非负整数，`repo_stars_checked_at` 必须是规范 ISO 日期，且两者必须成对提供，使采用度数值始终带观测日期。未知字段、错误类型、非规范字符串或缺少配对字段会在 activation 前拒绝事务，避免 decision manifest 静默改写任意台账内容。

本地 overlay 变更在目标 source 的 `local_changes` 中按 skill 独立记账，每条记录必须包含 `skill`、`date` 和 `summary`，并以 `(skill, summary)` 去重。兼容旧账本时，同摘要且缺少 `skill` 的 legacy 记录只允许依次归属给本次事务中的一个 skill；其余 skill 必须追加完整记录，不能因共享摘要而丢失归因。

### Bundled system provenance atomic repair

`--system-provenance-repair-plan <json>` 通过独立事务修复 bundled skills，与普通 candidate install/update 共用 closure 门禁。受支持的清单包括 Store 的旧五项（`imagegen`、`openai-docs`、`review-agent`、`skill-creator`、`skill-installer`）和 [Codex daemon `rust-v0.171.0` 的六项](https://github.com/openai/codex/releases/tag/rust-v0.171.0)（另含 `create-statusline`）。现场目录、计划和对账目标必须精确覆盖同一清单。六项 bootstrap 可以把旧五项 `codex-bundled-system-skills` 来源组迁移到六项，同一事务更新组成员与逐项来源。`atomic-six-skill-*` 保留为历史 schema 标识。

计划绑定 Store 宿主的包名、安装路径和签名状态，受管 identity provider、AppxManifest、AppxSignature、系统 marker、ledger 和 catalog 的 SHA-256，以及每项排除 `SOURCE.md` 后的 official/effective 整树与 `SKILL.md` SHA-256。六项计划另外绑定 `payload_release`。受管修复器按实现里保存的发行凭证校验计划，复验当前 marker 与六棵原厂树。旧五项沿用 Store 包绑定合同。发布来源继承到 ledger、各项 SOURCE、展示对账和 skill-creator overlay。按漂移来源选择 mode：

- `atomic-six-skill-bootstrap` 在官方刷新后重建来源。`review-agent` 和六项清单里的 `create-statusline` 各自绑定 `agents/openai.yaml` 的 SHA-256 与 `allow_implicit_invocation: false`，本机补丁只在对应 `SKILL.md` 插入 `disable-model-invocation: true`。菜单中文化后使用 `overlay: {kind: "display-only", baseline_files, base_overlay}`。`baseline_files` 包含所有现有展示文件的完整官方原文，覆盖回当前树后须命中 official integrity，且只允许下文规定的展示字段变化。`base_overlay` 记录调用策略补丁或 `{kind: "none"}`。仅当 bootstrap 带 display overlay 时填写 `official_baseline_source`，使用不超过 500 字符的非空可打印单行文本记录原文出处。effective integrity 覆盖写入后的整树。ledger 保留原文的哈希，SOURCE 和 `local_changes` 记录出处。
- `atomic-six-skill-display-reconcile`：已有来源记录且只发生展示中文化后对账。每项 `overlay` 包含 `kind: "display-only"`、`baseline_files`（旧有效态 `SKILL.md` 和存在时的 `agents/openai.yaml` 完整 UTF-8 文本）及 `base_overlay`。将这些旧文本覆盖到当前树后，整树必须精确命中旧 ledger 的 effective integrity；official integrity、SOURCE 前哈希、critical file 键集合和底层 overlay 必须继承旧记录。旧记录已是 display-only 时继承其 `base_overlay`，不嵌套 display overlay。

Display 对账只接受 `SKILL.md` frontmatter `description` 和 `agents/openai.yaml` 的 `interface.short_description/default_prompt` 字符串值变化。YAML 解析拒绝重复键、非字符串键和字段存在性/类型变化；屏蔽展示 scalar 后还比较原文，正文、调用策略、注释及其他资源必须保持。ledger 保存 baseline 文件哈希投影而非原文，分别记录保留的 official baseline、本次 effective tree 和底层 overlay。缺少可验证的旧有效态时保留 pending，不把翻译后的树重新归因为官方原始树；唯一例外是上面的 display bootstrap：plan 用 `official_baseline_source` 写明出处的官方展示原文代替旧有效态，翻译后的树只记为 effective。

事务在写前核验计划与 provider 的身份和字节、Store 包与 marker 的身份和哈希、各目录身份与整树、critical payload、SOURCE、ledger 和 catalog。六项 bootstrap 备份六份 SOURCE、两份调用策略 Markdown、ledger 和 catalog。展示对账只写各项 SOURCE、ledger 和 catalog。每个目标在临时文件落盘后复验原目标身份和字节。缺失的 SOURCE 使用禁止覆盖的创建方式。写入后重跑 catalog 和 strict closure，校验 ledger、SOURCE、整树和调用策略，并执行至少两次稳定性观测。现役根的观测间隔至少 10 秒。菜单再次改写后按新现场对账。

Closure 门禁（2026-10-07 起，installer、catalog 生成器与本 repair 共用 `generate_skill_catalog.py` 中的实现）采用"基线差分 + target 作用域"：写入前对 active root 跑 strict closure 作 baseline；写入后的 closure、带 `--closure-baseline`/`--closure-target` 的 catalog 生成和 catalog 验收，只在出现 baseline 没有的新 finding（key = `kind`+`skill`+`source`+`reference`）或任何 finding 落在本事务 target（含 `.system/<name>`、rename 旧名、merge 退役名）上时失败。既有非 target finding 不阻塞，catalog 记为 `preexisting-findings` 并在 payload 的 `preexisting_findings` 中列出；closure 非法 JSON、结构不一致或退出码不是 0/1 一律硬失败；不带 baseline 调用 catalog 生成器时仍要求全根零 finding。全根 strict closure 仍是日检口径，有 finding 即报红。

Catalog 生成器另接受 `--closure-script <真实路径>`，installer 将已校验的 `closure_script` 传给 catalog-generation；默认值保持不变。该参数用于非统一根设备选择真实闭包脚本，不改变或绕过上述门禁。

部署入口可选 `-TargetProfilePath <json>`，要求版本为整数 `1`、`system_skills` 为非空数组、配置中的路径为绝对路径，且外部系统根和 active 根互不包含。在创建目标或 evidence 前核验 active/cache/ledger/closure、外部系统 marker、系统 skill 目录和 catalog dry-run；预检要求 strict closure 为零。办公室 profile 固定在 `modules/skill-supply-chain/targets/office.json`。

当官方系统根与 active root 分离且不属于该 active ledger 时，用 `externalize_system_skill_ledger.py` 的 `--plan`/`--apply` 迁移来源组：active `skills` 清空，现存项写入 `external_skills`，显式缺失项写入 `external_missing_skills`，状态改为 `external-official`。ledger 和 catalog 必须是不同文件；路径须用本机盘符绝对路径且不经过重解析点。Plan 输出不得覆盖两者；计划输出、账本、目录文件及回滚点均须位于 D 盘且在外部官方根之外。Apply 使用 ACL 保护回滚点，外部官方载荷保持只读。

计划、签名、指纹、写入复验、闭包或稳定性检查失败时，事务比较各目标的原始字节、已写入字节及当前身份和字节，再执行联合回滚。检测到外部修改时保留现场，标记 `rollback-failed` 并写入证据。SOURCE 记录宿主包、发布来源、marker、哈希和本地补丁。对账时追加当前记录并保留历史。修复计划的 dry-run 验证来源和写入投影，菜单重放应先完成。完整目录和闭包检查在 apply 中执行。

普通 `target_scope: "system"` 的 candidate update 不得用 `local_changes` 代替
system provenance。当前唯一受管的 candidate payload overlay 是
`system_provenance_overlay.kind = "skill-creator-quick-validate-compatibility"`，
并且必须绑定 `.system/skill-creator`、Store identity provider SHA-256、
SOURCE-excluding official/effective tree integrity、恰好三份 critical files
(`SKILL.md`、`scripts/quick_validate.py`、`scripts/test_quick_validate.py`) 及固定
契约（`argument-hint` 为 string、`disable-model-invocation` 为 boolean、非字符串
key 和未知 frontmatter 字段拒绝）。wrapper 在换入前后用目录 identity、payload
inventory、marker/provider CAS 和 catalog/ledger postcondition 复核；任一检查失败
按目录与 state CAS 回滚，外部并发字节不被覆盖。ledger 只保存 overlay 的 hash
projection，不保存候选临时路径或 payload 字节。每次成功换入都在 source group 的
`local_changes` 追加一条 UTC 当日记录。这条摘要由 wrapper 固定生成，所以不按上文
`(skill, summary)` 去重：官方刷新后的重放单独记录，不与此前同摘要的条目合并。

受管发布顺序是：源码定向/模块测试通过；`Deploy-SkillInstallGuarded.ps1 -WhatIf` 证明完整部署闭包；独立 review 通过后才实际部署该闭包并核验 deployment manifest/hash；再从当时 live facts 生成新的 repair plan（源路径工具 `modules/skill-supply-chain/implementation/prepare_system_provenance_repair.py`：`status` 只读判断阶段并列出下一步；`preserve-official` 在菜单中文化前保存官方展示原文，已中文化时用 `--from-git <刷新后、中文化前的 skills 根提交>`；`plan` 写出 bootstrap plan，带 display-only overlay 时附 `official_baseline_source`），先 dry-run 后 apply；最后复核稳定性、strict closure、catalog、ledger、各项 SOURCE 与手动调用策略一致性。源码存在、WhatIf 或 fixture green 都不等于已部署或已修复。官方刷新会同时冲掉上面的 skill-creator 兼容 overlay：来源修复通过后再按上段重放它（同一工具的 `skill-creator-overlay` 从现役树生成候选与 decision manifest），`subagent-orchestration` 等带 `argument-hint` / `disable-model-invocation` 的 skill 才能重新通过现役 `quick_validate.py`；这些 skill 本身一直在役，不随来源修复重新激活。

## Canonical rename

canonical rename 是单候选 `decision=update` 的原子 identity 迁移，不是“安装新名后手工删除旧名”。manifest 必须额外包含：

```json
{
  "decision": "update",
  "skills": ["new-skill"],
  "canonical_rename": {
    "old_name": "old-skill",
    "new_name": "new-skill",
    "source_id": "owner-repo-source",
    "predecessor_source": {
      "upstream_path": "skills/old-skill",
      "ref": "main",
      "commit": "<predecessor-commit>"
    },
    "successor_source": {
      "upstream_path": "skills/new-skill",
      "ref": "main",
      "commit": "<reviewed-commit>"
    }
  },
  "source": {
    "id": "owner-repo-source",
    "repo": "owner/repo",
    "ref": "main",
    "commit": "<reviewed-commit>",
    "upstream_path": "skills/new-skill"
  }
}
```

`canonical_rename.new_name` 必须等于唯一 candidate 目标和 manifest `skills` 中显式声明的唯一名称，`old_name` 必须是当前唯一 active predecessor，`source_id` 必须与 `source.id` 及覆盖旧名的唯一 ledger source entry 完全一致，并且该 id 在 live `sources` 中只能出现一次。`predecessor_source` 和 `successor_source` 都必须精确包含 `upstream_path`、`ref`、`commit`；successor 必须与顶层 `source` 的对应字段一致。direct-entry coverage 的 `name`/`skill` 若同时存在必须指向同一名称，否则在任何 ledger mutation 前失败闭锁。candidate `SOURCE.md` 只把最后一个独立 `---` 分段作为当前追加记录：历史段不参与当前 identity 校验，当前段同一字段出现不同值或空值即为冲突并失败闭锁。当前记录必须无歧义地记录 `Skill`、`Canonical predecessor`、`Source identity`、`Source repository`、`Upstream path`、`Ref` 和 `Commit or revision`；candidate 对照 successor identity，旧 active 的最新 `SOURCE.md` 记录对照 predecessor identity。ledger 继续校验唯一 coverage、source id、repo 和 predecessor ref；组级 ledger commit 可以比单个 predecessor 更新，不能替代两端 `SOURCE.md` 的精确身份绑定。历史追加记录可以保留旧 ref/commit/path，但当前记录字段缺失或冲突、同 repo 错误 identity、错误 predecessor 或版本漂移都在 staging/activation 前失败闭锁。

事务先把旧 active 目录移动到同一 evidence backup，再以 no-replace 语义激活 successor。成功后 ledger 只给新名保留一个 live source coverage，并把旧名记录为 `deleted/status=moved/reason=canonical rename/new_name=<successor>`；catalog 和严格 closure 必须同时通过。activation、ledger、catalog、closure 或后置 hash 任一步失败时，按逆序移除本事务创建的新目录、恢复旧目录及其只读属性，并原样恢复 ledger/catalog；由竞争者创建的 successor 不属于本事务，必须保留。

## Cross-source merge retirement

当一个 active skill 的职责已经分别并入不同来源的 survivor 时，使用单候选 `decision=update` 的 `merge_retirement`，不能伪装成同源 canonical rename，也不能先安装后手工删除：

```json
{
  "decision": "update",
  "skills": ["leader"],
  "merge_retirement": {
    "retired": {
      "name": "decision-to-brief",
      "source_id": "local-candidate-decision-to-brief",
      "skill_md_sha256": "<64-hex-sha256>",
      "tree_seal": {
        "directory_count": 1,
        "file_count": 3,
        "tree_sha256": "<64-hex-sha256>"
      }
    },
    "survivors": [
      {
        "name": "goal-first",
        "skill_md_sha256": "<64-hex-sha256>"
      },
      {
        "name": "leader",
        "skill_md_sha256": "<64-hex-sha256>"
      }
    ],
    "reason": "merged into goal-first and leader"
  }
}
```

`merge_retirement` 只允许单个本地 candidate update，且不能与 `canonical_rename` 同时出现。退役对象必须与 update 目标属于不同 source id，名称按 Windows 大小写折叠后也不能相同；所有 direct-entry 和 `skills` ledger coverage 同样按大小写折叠比较，大小写别名属于同一 live identity，不能绕过唯一覆盖门禁。`retired` 精确绑定 active frontmatter name、唯一 live ledger source coverage、`SKILL.md` SHA-256 和整树 seal。update 目标必须由 manifest 中 survivor source id 的唯一 live `sources` 条目覆盖，同仓库的其他 source id 不能替代。survivors 至少包含本次 update 目标，名称不得重复或等于退役对象；目标 survivor 绑定 candidate `SKILL.md`，其他 survivor 绑定当前 active `SKILL.md`。

事务在 active/state 备份前和真正写入前各复验一次所有绑定。写入阶段先把退役 active 移到同一事务 backup，再激活 update candidate；随后 ledger 移除退役 live coverage，在原 source entry 和顶层 `deleted` 各记录 `deleted-by-user`、reason、survivors、source id、旧 `SKILL.md` 哈希和旧整树 seal。catalog 重建和 strict closure 通过后，还必须证明：

- 退役 active 路径不存在；
- 重新读取的磁盘 ledger 与本事务写入结果精确一致；
- `sources` 与 `unresolved` 不再覆盖退役名称，且顶层 `deleted` 与 retired source 的 `deleted_skills` 记录都唯一完整；direct-entry source 在移除退役名称后规范化为显式空 `skills` 数组；
- catalog 不再包含退役 active artifact；
- 每个 survivor 的 active `SKILL.md`、catalog hash 和 ledger coverage 与 manifest 一致。

任一 activation、ledger、catalog、closure 或 postcondition 失败都恢复退役 skill、update 目标、ledger 和 catalog。成功事务保留一次可恢复 backup，并在结果中标记 `backup_cleanup=required-after-transaction-success`；调用方完成独立 active/hash/ledger/catalog/closure 验收后，必须只用 `D:\Codex\.codex\scripts\invoke-safe-tree-delete.ps1` 的 Plan/Apply/Purge 删除该精确 backup。最终退役证据只保留旧内容 seal、哈希、ledger 动作与安全删除 transaction，不保留 payload 副本。

## 可维护性

部署入口必须以隔离模式验证目标受管 Python 可以导入 PyYAML，并确认 `yaml.safe_load` 可调用；真实 `install-skill-guarded.ps1` 也必须用 `python -X utf8 -I` 启动 wrapper，使部署探针与运行态保持相同的导入隔离，并避免非 UTF-8 Windows runner 在输出中文帮助时触发编码失败。缺失、同名模块劫持或 API 不兼容时不得报告部署成功。

项目源部署闭包的 Python 实现位于 `modules\skill-supply-chain\implementation\`，由 `skill_source_record.py`、`generate_skill_catalog.py`、`system_skill_provenance_repair.py`、`system_package_identity.py`、installer 入口 `install_skill_guarded.py` 及其 `install_skill_guarded_*.py` 模块组成（完整清单以部署脚本的 `$sourceFiles` 为准，`reconcile_skill_source_records.py` 的 `RUNTIME_FILES` 与之一致，由 `Test-SkillInstallGuardedStructure.py` 校验），规范 command adapter 位于根 `scripts\install-skill-guarded.ps1`；根目录 `scripts\` 同时保留稳定 Python adapters，部署脚本从 module implementation 复制 Python runtime 并绑定 command adapter。部署后 installer、catalog 与 system repair 从同目录加载各自受管依赖，不依赖项目源仓库路径。通过 `scripts\Deploy-SkillInstallGuarded.ps1` 部署到本机 D 盘入口。`D:\Codex\.codex\scripts\` 中的同名文件是部署产物，不可单独热修；紧急修复必须先回迁 module implementation、通过相关测试，再由部署脚本替换并留下 deployment manifest。catalog 仍是派生快照，ledger 与各 skill 的 `SOURCE.md` 仍是来源事实。

部署脚本只上线已提交的字节。部署源位于 git 工作树里时（默认的 module implementation 与 command adapter 都是），每个源文件经 git clean filter 得到的 blob 或原样字节的 blob 必须有一个等于该工作树 HEAD 里同一路径的 blob，口径与 `git status` 相同（`core.autocrlf` 下 status 保留已提交的 CRLF，只看 clean filter 会把它归一成 LF 而误判），HEAD 里没有的文件也算未提交；否则在创建目标目录和 deployment evidence 之前列出这些文件并失败闭锁，`-WhatIf` 同样拒绝。共享工作树里的未提交改动可能来自别的会话，标准做法是从所提交的 `git archive` 快照运行快照自带的部署脚本：快照不在任何工作树里，不做这项比对。`-AllowUncommittedSource` 跳过比对，只用于 fixture 测试和已确认要上线的本地改动。deployment manifest 与返回结果的 `sourceCommitCheck` 记录 `matches-head`、`outside-work-tree` 或 `skipped`。

目标文件已与源文件字节相同时，部署脚本不备份、不重写它，记为 `status: unchanged`，`-WhatIf` 也不为它打印。deployment manifest 与返回结果的 `changed` 列出这次真正写入的文件（`-WhatIf` 下是将要写入的），全部相同时为空。
