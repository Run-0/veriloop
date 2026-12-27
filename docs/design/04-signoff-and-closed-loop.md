# 04 — 模块 4：个人版风险分级终审、闭环回流与演进路线图

> 本文档定义 `veriloop` 第 4 步的**风险分级终审简报与裁决回流机制**、自动修复熔断器（`LOOP-6`）、Antigravity `hooks.json` 跨平台轻集成，以及 `team` 档扩展插槽。完整分阶段开发与验收契约见 [EXECUTION-SPEC.md](../EXECUTION-SPEC.md)。

---

## 1. 为什么个人版也要保留第 4 步？

在企业开发里，第 4 步是「模块 Owner 评审（`CODEOWNERS`）」；在个人开发里，**你自己就是全仓库的 Owner + 架构师**。

如果去掉第 4 步：
- AI 改歪了架构或顺手引了 3 个怪包，你可能压根没注意到就合了；
- AI CR 报了误报，下次还会继续骚扰你；
- 这次修掉的大坑不会流回模块 1 和模块 3，下次开新功能/新项目继续踩一遍。

但如果在个人版里每次改 3 行文案都要走繁琐审批，你三天就会放弃这套工具。因此 `solo` Profile 采用 **「低风险静默放行，高风险一键裁决回流」** 的风险分级机制。

---

## 2. 风险分级放行矩阵（`solo` Profile）

完成模块 3（门禁）和模块 2（`aicr`）后，系统按如下条件自动分流：

| 风险级别 | 判定条件 | 系统动作 |
| :--- | :--- | :--- |
| **🟢 低风险（Auto-Pass）** | 门禁 0 Error 且 0 Warning，**且** `aicr` 0 条 P0/P1 行内 Comment | 直接输出 3 行绿灯摘要，**不打断、不弹终审单**，可直接提交/合并 |
| **🟡 中风险（Quick Review）** | 门禁 0 Error，但存在 Warning（如范围偏大、新增依赖、跨层契约提醒），或 `aicr` 仅有 P2 高置信评论 / 中置信折叠项 | 生成精简**「个人终审简报」**，请你快速浏览并一键勾选裁决 |
| **🔴 高风险（Mandatory Sign-off）** | 门禁存在架构边界/保护路径变更，或 `aicr` 存在经反向证伪确认的 **P0 / P1** 问题 | 生成完整**「个人终审简报」**，强制逐条确认处理意向后才算闭环完成 |

---

## 3. 个人终审简报与 4 种一键裁决动作（`solo-signoff` Skill）

触发中/高风险时，Agent 聚合 `.veriloop/reports/guardrail-latest.json` 与 `aicr` 报告，输出一份极度凝练的简报（一屏看完，不堆废话）：

```markdown
## Solo Sign-off Brief (风险等级：🔴 高风险)

### 变更画像
- 改动：7 文件 (+184 / -42)，涉及模块：`backend/badge`, `db/migrations`
- 门禁：0 Error / 2 Warning（跨层契约变更、新增依赖 `slugify@1.6.6`）
- aicr：1 条 P1（95% 置信度），1 条中置信度折叠项（62%），过滤掉 3 条已证伪怀疑

### 待裁决清单
1. **[aicr | P1 | 95%]** `BadgeService.java:86` 截断 64 字符 vs DB `VARCHAR(32)` 溢出
2. **[Gate-4 | WARN]** 跨层契约 `api-dto-db` 变更涉及 `BadgeService.java` 与 `V12__user_badge.sql`
3. **[Gate-3 | WARN]** `package.json` 新增依赖：`slugify@1.6.6`
```

你对每一条只需给出一个简洁裁决（支持批量回复，如 `1修并记坑，2确认，3批准`），每种裁决精准触发不同的闭环动作：

| 裁决动作 | 含义 | 触发的自动化后续动作 |
| :--- | :--- | :--- |
| **`Fix`（修复）** | 确认是真问题，需要修代码 | Agent 修复代码 → 重跑快检门禁 → 自动询问是否进入 `/evolve` 沉淀为 `PIT` 或更新 `cross-layer-contracts.md` |
| **`Dismiss`（驳回误报 / 有意为之）** | 判定 AI 误报或本次有意豁免 | 起草一条结构化豁免条目追加到 `.veriloop/dismissed.md`（附范围、理由、复审日期），下次 `aicr` 自动过滤不再打扰 |
| **`Accept Evolution`（确认架构/依赖演进）** | 架构边界、新模块、契约或新依赖是你的刻意设计 | 自动起草同步更新：更新 `architecture.yaml` / `cross-layer-contracts.md`，重大取舍起草 `ADR-xxxx.md` |
| **`Promote to CI`（升格为硬门禁）** | 该问题价值极高或已复发 `>= 2` 次，以后必须机器 100% 拦住 | 自动生成 `.veriloop/semgrep/<rule>.yaml` 或 `architecture.yaml` 约束草案，经你确认后落盘并把原 `PIT` 标为 `promoted_to_ci` |

---

## 4. `4 → 1` 与 `4 → 3` 完整回流状态机

```mermaid
stateDiagram-v2
    [*] --> Developing: 读取全局底线 + 项目 AGENTS.md 索引
    Developing --> FastGate: 运行 guardrail --fast
    FastGate --> Developing: ERROR (按 Remediation Hint 自动自修)
    FastGate --> AICR: 0 ERROR (携带 Warning 与契约线索)
    AICR --> AutoPass: 0 Warning & 0 P0/P1
    AICR --> SoloSignoff: 存在 Warning 或 P0/P1
    AutoPass --> [*]: 提交 / 合并完成

    SoloSignoff --> FixLoop: 裁决 = Fix (retries < max_auto_fix_retries=3)
    FixLoop --> FastGate: 修复后增量复检 (--incremental)
    SoloSignoff --> HumanTakeover: retries >= 3 触发熔断，交人工接管

    SoloSignoff --> EvolveProposal: 裁决 = Dismiss / Accept Evolution / Fix+沉淀
    EvolveProposal --> ConfirmWrite: 展示 Diff 草案等待确认
    ConfirmWrite --> UpdateRules: 写入 pitfalls / adr / dismissed / architecture.yaml
    ConfirmWrite --> PromoteCI: 复发>=2 或高确定性 -> 生成 Semgrep/边界规则
    UpdateRules --> [*]: 闭环完成（下次开发更聪明）
    PromoteCI --> [*]: 软规则升格硬门禁（释放上下文 Token）
```

### 跨项目复利回流（项目 → 全局 Plugin）
在运行 `/evolve` 时，Agent 会额外判断一条洞察的**适用范围**：
- 仅限本项目业务/架构 → 写入本项目 `.veriloop/`。
- 属于跨所有项目都通用的工程铁律（例如某个跨语言安全坑、或者对 `aicr` 提示词/打分标尺的调优）→ 提议同步回上游 `veriloop` 全局 Plugin 仓库，**下一次所有新老项目同时升级**！

---

## 5. Antigravity `hooks.json` 跨平台轻量化集成（可选增强）

结合 Antigravity 原生 `hooks.json` 能力，Plugin 根目录提供极轻量、默认不打扰的生命周期钩子（全部遵循 fail-open 安全原则与 camelCase protojson 协议）。为 100% 兼容 Windows（`cmd /c`）与 macOS/Linux（`sh -c`），`hooks.json` 统一调用内置子命令 `veriloop hook ...`（懒加载纯标准库快路径，未装 `veriloop` 时自动 fail-open）：

| Hook 事件 | 命令与开关 | 目的 | 性能约束 |
| :--- | :--- | :--- | :--- |
| **`SessionStart`** | `veriloop hook session-start`（默认开启） | 检测工作区 `.veriloop/profile.yaml`，注入 ≤ 5 行摘要（Tier、活跃红线数、快检命令、上次未闭环 Finding 数） | `< 100ms` 纯标准库读文件 |
| **`PreToolUse`** (`matcher: "edit_file\|write_file\|mcp_agy-fast_fast_apply_edits"`) | `veriloop hook pre-tool-use`（默认 `enabled: false`） | 当工具试图直接修改 `hard_deny_silent_edit` 路径时返回 `decision: "ask"` 并提示理由 | `< 50ms` 纯路径匹配 |

> 不在 `PreInvocation`（每轮模型调用都触发）上挂重脚本，确保零延迟拖累。

---

## 6. `team` 档扩展插槽

v0.1 实现完整 `lite` + `standard` 逻辑，同时把 `team` 差异收口到统一配置与 `CODEOWNERS` 路由接口：

1. **配置切换**：`.veriloop/profile.yaml` 将 `tier: standard` 切换为 `tier: team`，并启用 `team` 段：
   ```yaml
   tier: team
   team:
     codeowners_path: ".github/CODEOWNERS"
     require_pr_for_rule_changes: true
   ```
2. **插槽边界**：
   - v0.1 落地 `CODEOWNERS` 路径解析、命中文件的 `@Owner` 路由输出以及规则目录变更告警；
   - v0.2 扩展组织级基线规则同步（Org Baseline）与规则目录双人 PR 审批自动化。

---

## 7. 分阶段开发与验收路线图

完整 Phase 0 → Phase 3 执行路线图、6 项加固验收标准与 `examples/fullstack-demo/`（纯源码素材 + `setup_demo.py` 动态演练仓）详见 [EXECUTION-SPEC.md](../EXECUTION-SPEC.md)。
