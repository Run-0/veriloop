# 01 — 模块 1：自进化规则目录与防腐治理规范

> 本文档定义「双轨 + 渐进式披露」的规则知识库结构、单文件与上下文预算红线、`/evolve` 提案确认进化流程、软规则向 CI 硬规则的升格机制，以及 `/doc-garden` 防腐体检规范。

---

## 1. 为什么传统规则目录会失败

社区在 `CLAUDE.md` / `AGENTS.md` 上反复踩过三个典型坑：
1. **单文件无限膨胀**：每踩一个坑就往根目录 `AGENTS.md` 追加一段，半年后变成几千行巨型文件，既触发截断（Antigravity 单文件上限 24 KB），又让模型注意力被无关细节稀释。
2. **缺乏上下文边界**：前端改 CSS 时被迫读完后端数据库锁规范，后端写 SQL 时被迫读完 UI 样式规范。
3. **只增不删导致规则冲突**：半年前的架构妥协还留在规则里，和新架构决定互相打架，Agent 无所适从。

因此，模块 1 的设计核心不是“尽量多写规则”，而是**“最小常驻上下文 + 精准按需路由 + 有进有出的生命周期治理”**。

---

## 2. 双轨规则拓扑

### 轨道 A：全局个人通用底线（位于 Plugin `rules/AGENTS.md`）

随 `veriloop` Plugin 启用，自动作用于你机器上的**所有项目**。

- **体量硬上限**：≤ 80 行 / ≤ 4 KB。
- **只放 4 类跨项目普适铁律**：
  1. **工作协议**：动手改代码前先读项目根 `AGENTS.md` 索引；涉及某模块/契约时必须按索引加载对应 `.veriloop/` 文档。
  2. **红线底线**：禁止静默删除/弱化已有测试断言；禁止为了通过检查擅自放宽 lint/门禁配置；禁止顺手大规模重构与当前任务无关的代码。
  3. **个人通用工程偏好**：如显式错误处理、边界输入校验、不硬编码密钥、改动后必须跑快检门禁等（可在后续个性化维护）。
  4. **闭环触发约定**：遇到架构权衡、踩坑排错或评审打回时，主动提示可运行 `/evolve` 沉淀规则。

### 轨道 B：项目级渐进式规则目录（由 `veriloop init` / `bootstrap` 按档位生成）

> **`lite` 档**仅生成 `AGENTS.md`、`.veriloop/profile.yaml`、`.veriloop/dismissed.md`；执行 `veriloop init --tier standard` 可原地无损升级为以下完整目录结构：

```text
<project-root>/
├── AGENTS.md                           # 极简导航索引（硬上限：<= 100 行 / <= 4 KB）
├── CLAUDE.md                           # 可选 3 行兼容指针（由 --with-claude 生成，指向 AGENTS.md）
└── .veriloop/
    ├── profile.yaml                    # 项目档位配置（tier: lite | standard | team、阈值、异构评审）
    ├── arch/
    │   ├── architecture.yaml           # 声明式模块边界、层依赖方向、受保护路径、跨层契约路径
    │   └── overview.md                 # 系统架构文字说明与核心数据流（<= 150 行）
    ├── rules/                          # 按作用域/主题拆分的细则（按需加载）
    │   ├── _index.yaml                 # 路径 glob → 规则文件路由表（受 SEC-1 保护，强制从 base 读取）
    │   ├── coding-standards.md         # 本项目代码约定
    │   ├── cross-layer-contracts.md    # 跨层字段/类型/长度/错误码契约清单（重点！）
    │   └── <domain>.md                 # 按业务域或子目录拆分的局部规则
    ├── adr/                            # 架构决策记录（Architecture Decision Records）
    │   └── ADR-0001-<slug>.md          # 为什么这样选、放弃了什么方案、触发重审的条件
    ├── pitfalls/                       # 过往踩坑库（可检索、带复发计数）
    │   └── PIT-0001-<slug>.md          # 症状、根因、正确写法、错误写法、关联规则/CI
    ├── semgrep/                        # 由高频踩坑升格而来的项目自定义 Semgrep 硬规则
    │   └── *.yaml
    └── dismissed.md                    # AI CR 误报抑制台账（受 SEC-1 保护，评审强制读 base 分支版本）
```

---

## 3. 核心文件格式规范

### 3.1 根目录 `AGENTS.md`（Thin Map 模板）

根目录 `AGENTS.md` **永远只做“地图 + 最高红线 + 命令入口”**，绝不堆砌长篇细节：

```markdown
# Project Agent Map (<project-name>)

## Quick Commands
- Fast Guardrail Check: `veriloop check --fast`
- Full Test Suite: `<project-test-cmd>`
- Build / Typecheck: `<project-build-cmd>`

## Non-Negotiable Red Lines (Top 5)
1. <项目级最高红线 1，例如：所有跨层字段长度/枚举变更必须同步核对 cross-layer-contracts.md>
2. <项目级最高红线 2>
...

## Progressive Context Index (Read on Demand)
- 系统架构与模块边界 -> `.veriloop/arch/overview.md` & `.veriloop/arch/architecture.yaml`
- 跨层契约清单（前端 ↔ API ↔ DB） -> `.veriloop/rules/cross-layer-contracts.md`
- 路径级详细规则路由 -> `.veriloop/rules/_index.yaml`
- 历史架构决策 -> `.veriloop/adr/`
- 历史踩坑记录 -> `.veriloop/pitfalls/`
- AI 评审已知误报豁免 -> `.veriloop/dismissed.md`
```

### 3.2 路径路由表 `.veriloop/rules/_index.yaml`

让编码 Agent 和 `aicr` 子 Agent 都能**根据本次改动的文件路径精确装载相关规则**，避免全量读爆上下文：

```yaml
version: 1
scopes:
  - id: cross-layer-contracts
    paths: ["src/api/**", "src/dto/**", "db/migrations/**", "frontend/src/types/**"]
    rule_files:
      - ".veriloop/rules/cross-layer-contracts.md"
    pitfall_tags: ["contract", "schema", "truncation", "serialization"]

  - id: payment-domain
    paths: ["src/modules/payment/**"]
    rule_files:
      - ".veriloop/rules/payment.md"
    pitfall_tags: ["idempotency", "concurrency", "decimal"]
```

### 3.3 踩坑卡片 Schema（`.veriloop/pitfalls/PIT-xxxx-<slug>.md`）

每条踩坑采用结构化 Frontmatter + 极简正文，方便机器统计复发次数与自动升格：

```markdown
---
id: PIT-0001
title: Java badge 字段截断 64 字符导致写入 DB VARCHAR(32) 溢出报错
status: active                  # active | promoted_to_ci | archived
severity: P1                    # P0 | P1 | P2
tags: [contract, db, truncation, java, sql]
applies_to: ["backend/src/**/Badge*.java", "db/migrations/*.sql"]
recurrence_count: 1             # 每次复发 +1；>= 2 自动触发升格 CI 硬规则提案
promoted_rule_id: null          # 升格后填入对应的 Semgrep / Contract Test 规则 ID
created_at: 2026-12-27
last_triggered_at: 2026-12-27
---

## 根因
应用层 DTO/Service 将 `badge` 按 64 字符截断，但数据库表 `user_profile.badge` 定义为 `VARCHAR(32)`，导致边界值写入失败。

## 正确做法（Pass）
- 长度上限统一以数据库 DDL 契约为准，并在 `.veriloop/rules/cross-layer-contracts.md` 登记。
- 应用层校验常数与 DDL 保持单一事实来源或受契约测试校验。

## 禁止写法（Fail）
- 在 Service/DTO 中硬编码未经核对的字段长度上限。

## 检索验证线索（给 aicr 用）
- 凡修改 `@Size` / `substring` / `VARCHAR(...)` / Zod `.max(...)` 时，必查跨层一致长度。
```

### 3.4 架构决策记录 Schema（`.veriloop/adr/ADR-xxxx-<slug>.md`）

记录“为什么这么设计”，防止后续 Agent 看不懂代码意图而发起“莫名其妙的顺手重构”：

```markdown
---
id: ADR-0001
title: 订单域与库存域仅通过异步事件表解耦，禁止直接相互 import
status: accepted                # proposed | accepted | superseded | deprecated
supersedes: null
affects: ["src/modules/order/**", "src/modules/inventory/**"]
enforced_by: ["arch:no-order-to-inventory-direct-import"]
date: 2026-12-27
---

## 背景与决策
...

## 被否决的替代方案（不要让 Agent 重新发明它）
...

## 重新审视触发条件
...
```

### 3.5 误报抑制台账（`.veriloop/dismissed.md`）

当你在第 4 步判定某条 `aicr` 评论是误报或已知有意为之时，写入结构化豁免条目，供 `veriloop synthesize --stage prefilter` 与 `aicr-judge` 过滤。**安全硬约束（`SEC-1`）**：`.veriloop/dismissed.md` 已纳入 `hard_deny_silent_edit`，且 Diff/PR 评审强制通过 `git show <base>:.veriloop/dismissed.md` 读取基线版本，防止 Agent 在同次 Diff 中偷偷给自己加豁免。

```markdown
### DISM-0001 | 忽略 `scripts/dev_seed.py` 中的硬编码测试密码告警
- **Scope**: `scripts/dev_seed.py`
- **Pattern / Category**: `security/hardcoded-secret`
- **Reason**: 仅用于本地 Docker 测试种子数据，不进入生产镜像。
- **Expires / Review On**: `2027-06-30` (或文件删除时清理)
```

---

## 4. 自进化机制（`/evolve` 提案确认制）

规则目录不允许 Agent 静默乱写，一切演进走 **「捕获信号 → 生成变更草案 → 人类一键确认 → 落盘更新索引」** 四步闭环：

### 4.1 触发来源
1. **第 4 步终审裁决回流**（主要路径）：你确认了某条 P0/P1 真实 Bug、确认了架构演进、或驳回了某条误报。
2. **排错收尾主动触发**：修完一个折腾了半小时的隐蔽 Bug 后，手动执行 `/evolve`（或 Agent 检测到多轮排错后主动询问是否沉淀）。
3. **架构设计完成后**：新定下技术选型或模块边界，生成 ADR 与 `architecture.yaml` 增量。

### 4.2 提案操作类型（不仅能增，还能改、合并、删、升格）

`/evolve` 产出的提案必须明确列出 diff 计划，支持 5 种原子动作：
- **`ADD`**：新增一条 `PIT` / `ADR` / 局部规则 / `dismissed.md` 豁免。
- **`MERGE`**：发现新踩坑与已有 `PIT-xxxx` 高度相似时，**优先合并并 `recurrence_count += 1`**，禁止重复建卡片。
- **`PROMOTE_TO_CI`（关键升格机制）**：当满足以下任一条件时，自动提议把软规则固化进模块 3 的机械化门禁：
  - 某条 `PIT` 的 `recurrence_count >= 2`；
  - 某条规则可用 AST（Semgrep）或依赖图（`architecture.yaml`）100% 确定性表达。
  - 升格成功后，原 `PIT` 状态标为 `promoted_to_ci`，正文精简为指针，**释放上下文 Token**！
- **`SUPERSEDE / PRUNE`**：新决策覆盖旧决策时，自动将旧 ADR 标为 `superseded`，并在 `AGENTS.md` 移除过时红线。
- **`REINDEX`**：同步更新 `_index.yaml`（并在需要时精简 `AGENTS.md`）。

---

## 5. 防腐体检机制（`/doc-garden` 文档园丁）

借鉴 OpenAI Harness Engineering 的 `doc-gardening` 思路，通过专用子 Agent（`doc-gardener`）定期或按需对规则目录做体检（建议每完成 10–15 次功能迭代或每月执行一次）：

| 体检项 | 检查逻辑 | 输出动作 |
| :--- | :--- | :--- |
| **体量预算红线** | 检查 `AGENTS.md`（≤ 100 行 / ≤ 4 KB）、单规则文件（≤ 150 行 / ≤ 8 KB）、总活跃规则 Token 估算 | 超标时生成压缩/拆分草案 |
| **死路径检测** | 扫描 `_index.yaml`、`applies_to`、`architecture.yaml`、`dismissed.md` 中引用的文件路径是否已被重命名或删除 | 标出失效条目，提议修正路径或归档 |
| **规则冲突检测** | 交叉比对 `adr/`、`rules/`、`pitfalls/` 是否存在相互矛盾的约定 | 高亮冲突双方，请你裁决保留哪条 |
| **软转硬候选挖掘** | 扫描所有 `status: active` 且 `recurrence_count >= 2` 或模式高度机械化的规则 | 列出可升格为 Semgrep / 架构依赖校验的候选清单 |
| **长期未触发豁免复核** | 检查 `dismissed.md` 中已过期的豁免记录 | 提议续期或移除，防止豁免永久泄露风险 |

> 所有 `/doc-garden` 输出同样遵循**提案确认制**，经你确认后统一落盘提交。
