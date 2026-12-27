# 00 — 总体架构与复用蓝图

> 本文档定义 `veriloop`（Verify + Loop）的顶层架构、跨项目复用拓扑、`lite` / `standard` / `team` 三档分层边界，以及前期设计决策台账。完整定稿实现契约详见 [EXECUTION-SPEC.md](../EXECUTION-SPEC.md)。

---

## 1. 设计目标与核心问题

AI 辅助开发在单次写代码时速度极快，但跨任务、跨项目长期演进时普遍存在 4 个系统性痛点：

1. **健忘与重复踩坑**：每个新会话、新项目都从零开始，同样的架构约定和线上坑反复交学费；如果粗暴把所有经验全塞进根目录 `AGENTS.md`，又会引发上下文膨胀和指令退化（Catastrophic Remembering）。
2. **AI Code Review 噪音大且有跨层盲区**：单 Agent 扫 Diff 容易“为了交差而过度怀疑”，产生满屏低置信度废话；若只按目录拆给子 Agent，又会漏掉“前端请求 ↔ 后端 DTO ↔ 数据库 DDL”这类跨层契约错配。
3. **Agent 静默架构漂移与“偷懒作弊”**：Agent 可能跨层直连数据库、顺手大重构无关文件、引入莫名其妙的新依赖，甚至偷偷删改测试断言或 lint 配置来让构建变绿。
4. **个人开发与企业治理耦合过重**：直接照搬企业级 `CODEOWNERS` + 多人审批流会拖慢个人项目节奏；但完全不做分层，以后切到团队/企业项目又要推倒重来。

`veriloop` 通过 **工具无关核心（`veriloop` CLI + 开放 Skill）+ 薄宿主适配层 + 三档 Profile 策略** 一次性解决上述 4 个问题。

---

## 2. 决策台账（已对齐的设计约束）

以下决策在方案访谈阶段全部锁定，作为后续所有模块与代码实现的硬约束：

| 维度 | 锁定决策 | 架构影响 |
| :--- | :--- | :--- |
| **目标场景** | 三档渐进：`lite`（默认开箱）→ `standard`（完整闭环）→ `team`（团队扩展位） | `lite` 仅 3 文件零手写配置；`standard` 原地无损升级启用全套闭环；`team` 预留 `CODEOWNERS` 与规则目录 PR 审批插槽 |
| **运行生态** | 工具无关内核（`veriloop` Python CLI + `AGENTS.md`/`SKILL.md`）+ 薄宿主适配（Antigravity / Claude Code / Codex / Cursor / GitHub Actions） | 核心能力不绑定单一 IDE；Antigravity 原生适配 `plugin.json`/`hooks.json`，Claude Code 复用 `.claude-plugin/plugin.json` + `skills/` + `agents/` |
| **复用形态** | 标准 Python 包（`pipx`/`uvx`/`pip`）+ 全局 Plugin + 内置 `bootstrap` / `veriloop init` | 通用方法论（`aicr`、`evolve`、`doc-garden`、5 维门禁 CLI）一处维护全局生效；任意新老项目一键初始化或无损升级 |
| **Git 工作流** | 本地为主 + GitHub PR 可选 | 本地不改源码，出带可点击 `file:line` 链接的评审报告（可选 SARIF）；推 GitHub PR 时可自动跑 Actions 门禁与 PR 行内 Comment |
| **技术栈覆盖** | 多语言全栈（TS/JS、Python、Java/Kotlin、Go、Rust/C++/C#） | 内核语言无关（声明式 `architecture.yaml` + Git Diff/AST 分析 + Semgrep），各语言依赖检查通过可插拔 Adapter 接入 |
| **规则目录** | 双轨 + 渐进式披露 + 提案确认制 + `/doc-garden` 体检 | 全局个人底线（Plugin）+ 项目极简 `AGENTS.md` 索引 + 按需加载子目录；变更经人确认落盘，定期清理防膨胀 |
| **`aicr` 机制** | `veriloop bundle` 上下文隔离 + Map-Reduce 双轴/Spec 派发 + 两段式 `synthesize` + 独立只读裁判 `aicr-judge`（及可选跨模型 `--reviewer-cmd`） | 先用确定性脚本校验真实行号、去重、对照 `<base>` 豁免过滤，再交由独立只读裁判反向证伪；硬阈值控制高信噪比输出 |
| **CI/CD 门禁** | 5 维检测 + Base 分支安全策略读取（`SEC-1`）+ 轻重分离 + Agent 可读修复指引 | 策略一律读 `<base>` 防同 Diff 自豁免；本地未提交改保护路径/删测试硬阻断且无 CLI 绕过；快检放 `pre-push`/手跑，全量放零密钥 CI Action |
| **终审与回流** | 风险分级终审 + 自动修复熔断（`max_auto_fix_retries: 3`）+ 一键裁决回流（`4 → 1` 与 `4 → 3`） | 低风险绿灯直通；高风险出终审简报，裁决自动生成规则增改、误报抑制或 Semgrep 硬规则升格提案 |

---

## 3. 跨项目复用拓扑（双层解耦架构）

为了让“每开一个新项目都能零成本继承整套闭环，且升级一次 `aicr` 或门禁引擎就能惠及所有已有项目”，系统严格切分为 **全局层（Global Plugin）** 与 **项目层（Project Workspace）**：

```mermaid
flowchart TB
    subgraph GLOBAL["全局层：veriloop CLI + 多宿主 Plugin (Antigravity / Claude Code)"]
        direction TB
        G_RULE["rules/AGENTS.md<br/>跨项目通用底线 (&lt;4KB)"]
        G_SKILLS["skills/<br/>bootstrap | aicr | evolve | doc-garden | solo-signoff"]
        G_AGENTS["agents/<br/>module | contract | rule | spec | judge | doc-gardener"]
        G_CLI["src/veriloop/<br/>Python 3.10+ CLI (init/check/bundle/synthesize/review/hook)"]
        G_TPL["templates/ + action.yml<br/>三档脚手架 + 语言适配器 + 零密钥 GH Action"]
        G_HOOK["hooks.json<br/>跨平台 veriloop hook 轻集成"]
    end

    subgraph PROJ_A["项目 A (lite 档 - 30 秒开箱)"]
        A_IDX["AGENTS.md (&lt;100行导航索引)"]
        A_LOOP[".veriloop/<br/>profile.yaml | dismissed.md"]
    end

    subgraph PROJ_B["项目 B (standard/team 档 - 完整闭环)"]
        B_IDX["AGENTS.md (&lt;100行导航索引)"]
        B_LOOP[".veriloop/<br/>profile.yaml | arch/ | rules/ | adr/ | pitfalls/ | dismissed.md | semgrep/"]
        B_CI[".github/workflows/veriloop.yml + .git/hooks/pre-push"]
    end

    GLOBAL ==>|"运行 veriloop init / bootstrap<br/>生成或原地无损升级"| PROJ_A
    GLOBAL ==>|"运行 veriloop init --tier standard<br/>生成或原地无损升级"| PROJ_B
```

### 职责边界铁律

| 归属层 | 存放什么 | 绝不存放什么 |
| :--- | :--- | :--- |
| **全局 Plugin 层** | 通用工作流（`aicr`/`evolve`/`doc-garden`）、个人跨项目通用代码洁癖与安全底线、5 维门禁核心引擎、多语言模板 | 任何单个项目的业务规则、表结构、特定模块路径或项目私有 ADR |
| **项目仓库层** | 本项目的架构边界（`architecture.yaml`）、ADR 决策、本项目踩坑与误报抑制、本项目专属 Semgrep 规则、CI Workflow、薄 `AGENTS.md` | 大段重复的通用评审 Prompt 或整套 `aicr` 流程文案（避免多项目同步地狱） |

> **跨工具可移植性保障**：
> - 项目仓库内的 `AGENTS.md` 和 `.veriloop/` 全是标准 Markdown / YAML / Semgrep 规则，不依赖单一 IDE 私有 API。
> - 当你在 Claude Code、Cursor 或 Codex 中打开同一个项目时，保持根目录 `AGENTS.md`（可选由 `veriloop init --with-claude` 生成极简指针 `CLAUDE.md`），项目规则与 5 维 CLI 门禁 100% 原生可用；`skills/*/SKILL.md` 与 `agents/*.md` 也遵循开放规范。

---

## 4. Antigravity 原生插件契约对齐

依据 Antigravity Customization System 规范，本仓库作为原生 Plugin 必须严守以下技术约束：

1. **`plugin.json` 字段白名单**：仅使用官方允许的顶层字段（`name`, `displayName`, `description`, `version`, `author`, `homepage`, `repository`, `logo`, `suggestedPrompts`, `disabled`），不添加会被静默丢弃的自定义顶层字段。
2. **规则文件体量上限**：Antigravity 对单个规则文件硬性截断上限为 **24,000 字节（24 KB）**，所有 `always_on` 全局规则共享 **20,000 tokens** 预算（超出会被降级为文件路径指针）。因此：
   - Plugin 内 `rules/AGENTS.md` 严格控制在 **≤ 4 KB（~80 行）**。
   - 每个项目根目录 `AGENTS.md` 严格控制在 **≤ 4 KB（~100 行）**，只做索引地图与红线摘要，详细 ADR/踩坑/架构边界全靠渐进式按需读取。
3. **`hooks.json` 位置与协议**：必须直接位于 Plugin 根目录（`<plugin-root>/hooks.json`），使用 camelCase protojson 协议，统一调用跨平台内置命令 `veriloop hook session-start` / `veriloop hook pre-tool-use`（纯标准库快路径 `<100ms`，未装 `veriloop` 时自然 fail-open）。
4. **开发与安装联动**：通过标准 `pip install -e .` 安装 `veriloop` CLI，并将本仓库挂载或复制到宿主插件目录（Antigravity `~/.gemini/config/plugins/veriloop` 或 Claude Code 插件目录），即可在任意项目生效。

---

## 5. Core + Tier 分层模型（`lite` / `standard` / `team`）

项目内 `.veriloop/profile.yaml` 通过 `tier` 字段声明当前模式，引擎按档位启用能力而不改底层逻辑：

| 能力维度 | `lite`（默认开箱） | `standard`（个人/完整闭环） | `team`（团队协作扩展） |
| :--- | :--- | :--- | :--- |
| **第 1 步 规则目录** | 仅 `AGENTS.md` + `profile.yaml` + `dismissed.md` | 完整 `arch/` + `rules/` + `adr/` + `pitfalls/` + `semgrep/`，提案确认落盘 | 规则目录变更强制 PR 治理与 `CODEOWNERS` 路由（v0.2 补组织级同步） |
| **第 2 步 `aicr` 评审** | 轻量单步隔离快审 | 完整 Map-Reduce + Spec 审计 + `aicr-judge` 反向证伪 + 可选跨模型 CLI | CI PR 自动评审 + 按 `CODEOWNERS` 模块路由 `@Owner` |
| **第 3 步 门禁引擎** | Gate 2/3 开箱即跑，Gate 1/4/5 无配置时优雅 `skipped` | 完整 5 维门禁 + Base 分支策略读取（`SEC-1`）+ Commit 意图标签 | Branch Protection Required Checks + 团队豁免审计 |
| **第 4 步 终审与回流** | 简明汇总与误报抑制 | 风险分级「个人终审简报」+ `4→1`/`4→3` 闭环 + 熔断器 | 模块 Owner PR 审批 + 合并后规则沉淀 PR |

---

## 6. 行业标杆与 GitHub 参考映射

本方案吸收并整合了以下经过社区实战验证的开源模式，并在跨层契约与反向证伪上做了增强：

| 模块 | 借鉴来源 | 借鉴点 | 本方案的增强点 |
| :--- | :--- | :--- | :--- |
| **模块 1 规则自进化** | `EveryInc/compound-engineering-plugin` + OpenAI Harness Engineering | `Compound` 经验沉淀到 `docs/solutions/`；薄 `AGENTS.md` + `doc-gardening` 防腐 | 增加双轨继承（全局个人底线 + 项目库）、提案确认制与高频坑自动升级 CI 硬规则 |
| **模块 2 `aicr` 评审** | `anthropics/claude-plugins-official` (`code-review`) + `reviewdog` | 多子 Agent 并行 + 0–100 置信度阈值（80/50 分段）压低噪音 | 强化**模块分片 + 必含跨层契约横切**双轴派发，强制**主 Agent 源码反向证伪**，原生支持本地无侵入报告 + SARIF + PR 行内评论 |
| **模块 3 架构门禁** | `dependency-cruiser` / `import-linter` / `ArchUnit` / `semgrep` | Architecture Fitness Functions 与 AST 规则拦截 | 统一为语言无关 5 维门禁引擎，补充**防偷懒删改测试**与**莫名维护/范围漂移**检测，并强制每条报错输出**给 Agent 的修复指引** |
| **模块 4 终审回流** | `CODEOWNERS` + `dismissed-log` 误报记忆 | 守住核心域边界与抑制 AI 重复误报 | 抽象 `solo`/`enterprise` Profile，个人版实现零官僚的**风险分级终审简报 + 裁决自动回流** |
