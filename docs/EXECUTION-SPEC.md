# `veriloop` 开源通用版执行规范（定稿契约）

> **说明**：本文档是 `veriloop`（Verify + Loop，原规划名 `agent-dev-loop`）开源通用版的**唯一实现契约**，已整合 4 项通用化升级、6 项架构安全加固以及所有访谈锁定决策。仓库内不得硬编码任何个人本机路径（如 `E:\...`、`C:\Users\...`）或绑定单一商业 IDE 的私有 API。

---

## 1. 顶层架构与锁定决策台账

### 1.1 四大通用化升级

1. **核心引擎与宿主解耦（Tool-Agnostic Core + Thin Host Adapters）**
   - **核心层**：Python `>=3.10` CLI 包 `veriloop`（唯一轻量运行时依赖 `PyYAML`，支持 `pipx` / `uvx` / `pip install`）+ 开放 `SKILL.md` 技能 + 语言无关 Prompt 模板 + 零密钥 GitHub Action（`action.yml`）。
   - **薄适配层**：
     - **Antigravity**：根目录 `plugin.json`（仅官方白名单字段）+ `hooks.json`（调用 `veriloop hook ...`）+ `rules/AGENTS.md` + `skills/` + `agents/`
     - **Claude Code**：`.claude-plugin/plugin.json` + `CLAUDE.md` 指针，复用同一套 `skills/` 与通用 Frontmatter 的 `agents/`
     - **Codex CLI / Cursor / Windsurf / Copilot / Gemini CLI**：统一读取 `AGENTS.md` + 开放 `SKILL.md` + 独立 `veriloop` CLI
     - **纯 CI 用户**：直接接入 `veriloop check` + `action.yml`
2. **三档渐进复杂度（`lite` / `standard` / `team`）**
   - **`lite`（默认）**：`veriloop init` 仅生成极简 3 文件：`AGENTS.md` + `.veriloop/profile.yaml` + `.veriloop/dismissed.md`（并配置 `.gitignore` 忽略 `.veriloop/reports/`）。Gate 2/3 开箱即用；未配置的 Gate 1/4/5 显式输出 `skipped` 不报错。
   - **`standard`（完全体）**：支持随时通过 `veriloop init --tier standard` **原地无损升级**，补齐 `arch/architecture.yaml`、`arch/overview.md`、`rules/_index.yaml`、`rules/cross-layer-contracts.md`、`adr/`、`pitfalls/`、`semgrep/`，启用全套多 Agent `aicr`、`solo-signoff`、`/evolve` 与 Semgrep 升格。
   - **`team`（团队扩展位）**：v0.1 落地 `team` 配置 Schema、`CODEOWNERS` 解析与路由插槽及规则目录治理告警；组织级跨仓规则同步留待 v0.2。
3. **上下文隔离与异构模型评审**
   - **宿主原生模式（零额外 API Key）**：采用独立只读裁判子 Agent（`aicr-judge`，不继承编码会话历史）做 Stage 3 反向证伪，彻底消除同会话确认偏见。
   - **跨模型 CLI 模式（Phase 2）**：支持 `--reviewer-cmd` / `--falsifier-cmd`，遵循“stdin 喂角色 Prompt + Bundle → stdout 吐 JSON（自动容错重试 1 次）”协议，文档严格采用各 CLI 的只读沙箱调用模板（如 `codex exec --sandbox read-only -`、`claude -p --allowedTools Read,Grep,Glob`、`gemini -p`）。
4. **全平台与开源仓库规范**
   - 100% 兼容 Windows / macOS / Linux（统一 `pathlib`、显式 `encoding="utf-8"`、不依赖 Unix 独有 shell 语法）。
   - `hooks.json` 统一调用 `veriloop hook session-start` / `veriloop hook pre-tool-use`（子命令懒加载、纯标准库快路径 `<100ms`、未装 `veriloop` 时自然 fail-open）。
   - `examples/fullstack-demo/` 以纯源码素材 + `setup_demo.py` 动态生成独立演练 Git 仓（仓库内无嵌套 `.git`）。

### 1.2 六项架构安全加固契约

| 编号 | 加固契约 |
| :--- | :--- |
| **SEC-1** | `.veriloop/profile.yaml`、`.veriloop/dismissed.md` 与 `.veriloop/rules/_index.yaml` 均纳入 `hard_deny_silent_edit`。Diff/PR 模式下 `veriloop check` / `bundle` / `synthesize` / `review` 与 Gate 5 强制通过 `git show` / `git ls-tree` 从 `<base>` 读取基线策略、`pitfalls/`、`adr/` 及 Semgrep 规则（首次初始化无基线 `profile.yaml` 时回退工作区并显式标注 `policy_source: working_tree (first-init)`；`veriloop review` 绝不执行工作区 `profile.yaml` 中的 `reviewer_cmd`，且采用 `shell=False` + 包内置角色 Prompt，拒绝执行仓库内 `node_modules/.bin/depcruise`）。**严禁提供 CLI 静默绕过参数**；本地未提交阶段修改受保护路径或删除测试始终报 `ERROR`，人类确认后通过 commit / PR 标题正文中的方括号标记（`[arch-change]` / `[guardrail-update]` / `[test-update]`）或精确 GitHub PR Label 在 `pre-push` 与 CI 中降为 `WARNING` 进入终审（`SEC-1` 仍坚持读 `<base>` 策略）。 |
| **ISO-2** | 通过 `veriloop bundle` 打包隔离只读上下文（含 Base 策略、过滤后 Diff、Gate 4 跨层对端文件与受影响上下文、Spec、门禁摘要）；Prompt 内置铁律 `Do Not Trust the Implementer's Report` 与 Prompt Injection 防护。将 `veriloop synthesize` 拆为 **`prefilter`**（确定性校验文件/行号真实存在、去重、对照 Base `dismissed.md` 过滤并统计 `policy_filtered_count`）与 **`render`**（阈值分流、Top 10 预算、Markdown + SARIF 2.1.0 + `review-state.json`）两段；中间由独立只读裁判 `aicr-judge`（或外部 `--falsifier-cmd`）做有界反向证伪。 |
| **SPEC-3** | `veriloop bundle` 与 `/aicr` 支持 `--spec <path>`（或 PR 描述）；新增 `aicr-spec-auditor` 横切子 Agent 专查需求遗漏、边界未覆盖与假实现。 |
| **RUN-4** | `guardrail-latest.json` 支持可选 `--test-cmd` 写入 `test_run_summary`。Gate 2 区分硬作弊（`ERROR`：整文件删测试且无 `[test-update]`、新增 `.skip`/`@pytest.mark.skip`/`@Disabled`/`t.Skip`/`#[ignore]`）与重构/弱化告警（`WARNING`：带参数化标记的断言净减少超过 30%、精确断言弱化为 `toBeTruthy`/`toBeDefined`/`is not None`/`assert True`、逃生舱注释超阈值）。 |
| **ADP-5** | 定义统一 `LanguageAdapter` 接口与注册表。**Phase 1** 深做 `python_ast`（原生 AST + 循环依赖检测）与 `js_ts`（优先 `dependency-cruiser --output-type json` 桥接，缺省使用支持相对路径与 `tsconfig.json` `paths` 的静态扫描并显式标注 `mode: fallback`）；**Phase 2** 补齐 `go_list`（`go list -json ./...`）与 `java_kotlin`（静态 `package`/`import` 扫描；ArchUnit 修正为 JVM 构建测试集成模板而非 Python 子进程桥接）。 |
| **LOOP-6** | 状态机硬编码 `max_auto_fix_retries: 3` 熔断器；维护 `.veriloop/reports/review-state.json` 记录 `last_reviewed_sha` 与未闭环 Finding ID，支持 `--incremental` 增量复审并核销已解决旧评论。 |

---

## 2. 目标目录结构

```text
veriloop/
├── LICENSE                             # MIT License
├── README.md                           # 英文主文档（30 秒 Quickstart + 工具矩阵 + Demo）
├── README.zh-CN.md                     # 中文完整文档
├── CONTRIBUTING.md                     # 贡献指南（新增 LanguageAdapter / Semgrep 规则）
├── SECURITY.md                         # 安全边界说明（Prompt Injection 与 Base 策略读取）
├── CHANGELOG.md                        # v0.1.0 变更日志
├── pyproject.toml                      # Python >=3.10 + PyYAML，暴露 `veriloop` CLI
├── action.yml                          # 零密钥确定性 GitHub Action（可选 AI 评审输入）
├── plugin.json                         # Antigravity 原生 Plugin 清单（官方白名单字段）
├── hooks.json                          # Antigravity 生命周期钩子（调用 veriloop hook）
├── .claude-plugin/
│   └── plugin.json                     # Claude Code 插件清单（复用 skills/ 与 agents/）
├── rules/
│   └── AGENTS.md                       # 全局跨项目通用底线（<= 80 行 / <= 4 KB）
├── agents/                             # 通用子 Agent 角色定义（宿主无关 Markdown）
│   ├── aicr-spec-auditor.md            # 需求/Spec 一致性核对
│   ├── aicr-module-reviewer.md         # 模块分片逻辑深挖
│   ├── aicr-contract-auditor.md        # 跨层契约核对
│   ├── aicr-rule-auditor.md            # 规则/踩坑/安全核对
│   ├── aicr-judge.md                   # 独立只读反向证伪裁判（ISO-2）
│   └── doc-gardener.md                 # 规则防腐体检
├── skills/                             # 开放 SKILL.md 技能（Antigravity/Claude/Codex 通用）
│   ├── bootstrap/SKILL.md
│   ├── aicr/SKILL.md
│   ├── solo-signoff/SKILL.md
│   ├── evolve/SKILL.md
│   └── doc-garden/SKILL.md
├── src/
│   └── veriloop/
│       ├── __init__.py
│       ├── cli.py                      # init / check / bundle / synthesize / review / pr-comment / hook / state
│       ├── config.py                   # profile.yaml & architecture.yaml 解析 + Base 分支安全读取
│       ├── git_utils.py                # 跨平台 git diff (<base>..WORKTREE) / git show / hunk 解析
│       ├── hooks_cmd.py                # 零重依赖纯标准库极速 Hook 处理器（<100ms）
│       ├── gates/
│       │   ├── base.py                 # Finding / GateResult / CheckReport 数据模型
│       │   ├── runner.py               # 门禁总调度 + --test-cmd 摘要 + SARIF/JSON 输出
│       │   ├── gate1_arch.py           # Gate 1：架构边界 + 循环依赖 + 顶层目录登记
│       │   ├── gate2_integrity.py      # Gate 2：保护路径 + 智能防偷懒测试与防弱化
│       │   ├── gate3_scope.py          # Gate 3：爆炸半径 + 7 类包管理新增依赖 + 纯格式噪音
│       │   ├── gate4_contract.py       # Gate 4：跨层契约单端变动探测 + 跨层文件对输出
│       │   └── gate5_semgrep.py        # Gate 5（Phase 2）：Semgrep 自定义硬规则与优雅降级
│       ├── adapters/
│       │   ├── base.py                 # LanguageAdapter 协议与注册表
│       │   ├── python_ast.py           # Phase 1：Python 原生 AST 精准解析
│       │   ├── js_ts.py                # Phase 1：dependency-cruiser 桥接 + tsconfig 静态降级
│       │   ├── go_list.py              # Phase 2：go list -json ./...
│       │   └── java_kotlin.py          # Phase 2：package/import 静态扫描
│       ├── review/
│       │   ├── bundler.py              # veriloop bundle（含跨层对端上下文补强）
│       │   ├── synthesizer.py          # veriloop synthesize（prefilter + render 两段式）
│       │   ├── incremental.py          # review-state.json 管理与 --incremental 增量范围计算
│       │   ├── cross_model.py          # Phase 2：外部只读 CLI 子进程评审调用器
│       │   └── pr_commenter.py         # Phase 2：GitHub PR 幂等评论（含 Diff Hunk 校验防 422）
│       └── templates/                  # 项目脚手架模板（lite / standard / team / CI / ArchUnit 指引）
├── examples/
│   └── fullstack-demo/                 # 纯源码素材（base/ + feature/）+ setup_demo.py 一键建仓
├── tests/                              # pytest 单元与端到端集成测试
└── docs/
    ├── EXECUTION-SPEC.md               # 本文档（唯一定稿实现契约）
    └── design/                         # 同步更新后的 00..04 架构设计文档
```

---

## 3. CLI 接口与数据契约

### 3.1 统一 CLI 命令（`veriloop`）

| 命令 | 核心参数 | 功能与退出码 |
| :--- | :--- | :--- |
| `veriloop init` | `--tier lite\|standard\|team`, `--with-claude`, `--with-hook`, `--force` | 探测语言栈并无损生成或原地升级 `AGENTS.md` 与 `.veriloop/` 骨架，不覆盖已有用户内容 |
| `veriloop check` | `--fast\|--full`, `--base <ref>`, `--test-cmd "<cmd>"`, `--sarif <path>`, `--json <path>` | 检查 `<base>..WORKTREE` 门禁，写入 `.veriloop/reports/guardrail-latest.json`；有 `ERROR` 退出码 `1`，否则 `0` |
| `veriloop bundle` | `--base <ref>`, `--spec <file>`, `--incremental`, `--out <path>` | 打包隔离评审上下文（Base 规则、过滤后 Diff、跨层对端文件、Spec、门禁摘要） |
| `veriloop synthesize` | `--stage prefilter\|render`, `--inputs <json...>`, `--base <ref>`, `--sarif <path>`, `--md <path>`, `--out <json>` | `prefilter`：行号真实性校验 + 去重 + Base `dismissed.md` 过滤；`render`：硬阈值分流 + Top 10 预算 + Markdown/SARIF + 更新 `review-state.json` |
| `veriloop hook` | `session-start\|pre-tool-use` | 纯标准库极速入口（`<100ms`），读取 Antigravity camelCase stdin JSON 并输出合规 protojson |
| `veriloop state` | `--show\|--reset\|--record-fix-attempt` | 查看或维护 `.veriloop/reports/review-state.json`（含 `max_auto_fix_retries` 计数） |
| `veriloop review` *(Phase 2)* | `--bundle <path>`, `--reviewer-cmd "<cmd>"`, `--falsifier-cmd "<cmd>"`, `--out <path>` | 外部只读模型 CLI 评审编排器，自动串联 `prefilter` → 反向证伪 → `render` |
| `veriloop pr-comment` *(Phase 2)* | `--pr <num>`, `--report <json>`, `--base <ref>`, `--mode comment\|request-changes` | 幂等发布 PR 评论（`<!-- veriloop-review-id -->`），Diff 内发 inline comment，Diff 外优雅升入顶层正文区防 HTTP 422，并核销已解决旧评论 |

### 3.2 `profile.yaml` 配置 Schema

```yaml
version: 1
tier: "lite"                        # lite | standard | team
base_branch: "main"                 # 自动探测 origin/main / main / master

review:
  quick_mode_max_files: 3           # <=3 文件且未触及契约/保护路径时走单步隔离快审
  read_policy_from_base: true       # SEC-1 安全硬约束
  max_inline_comments: 10
  confidence_inline_threshold: 80
  p0_p1_confidence_floor: 65
  confidence_collapse_floor: 50
  reviewer_cmd: null                # 可选异构模型命令（如 "codex exec --sandbox read-only -"）
  falsifier_cmd: null               # 可选独立裁判命令（缺省复用 reviewer_cmd）

loop:
  max_auto_fix_retries: 3           # 自动修复熔断上限

team:                               # 仅 tier: team 时生效
  codeowners_path: ".github/CODEOWNERS"
  require_pr_for_rule_changes: true
```

---

## 4. 分阶段推进与验收契约

- **Phase 0（定稿、仓库初始化与开源骨架）**：落盘 `docs/EXECUTION-SPEC.md`、同步更新 `docs/design/00..04` 消除硬编码本机路径、`git init -b main`、初始化 `LICENSE`/`pyproject.toml`/`plugin.json`/`.claude-plugin/plugin.json`/`hooks.json`/`rules/AGENTS.md`/`examples/fullstack-demo/`（纯源码素材 + `setup_demo.py`）。验收：`pip install -e .`、`veriloop --version`、全仓零本机绝对路径残留。
- **Phase 1（核心闭环 MVP 做深）**：完成 `config.py`（Base 策略安全读取）、`git_utils.py`（`<base>..WORKTREE` + hunk 解析）、`init`（三档无损初始化与升级）、Gate 1–4（含深做 `python_ast` 与 `js_ts` + 统一 `LanguageAdapter` 协议、智能测试完整性、7 类包管理依赖探测、跨层契约探测 + `--test-cmd`）、`bundle`（含跨层对端补强）、`synthesize`（`prefilter` + `render` + SARIF 2.1.0 + `review-state.json`）、`hook`（纯标准库 `<100ms`）、5 个 Skill + 6 个 Subagent Prompt（含 `aicr-spec-auditor` & `aicr-judge`）、完整单元测试 + `fullstack-demo` 6 大场景端到端验收。
- **Phase 2（异构评审、增量复审、扩展适配器、Gate 5 与 GitHub CI）**：补齐 `go_list` 与 `java_kotlin`（+ ArchUnit JVM 构建模板）、`cross_model.py` (`veriloop review`)、`incremental.py`、`gate5_semgrep.py`、`pr_commenter.py`（Diff Hunk 校验防 422）、`action.yml` 与本仓 `.github/workflows/ci.yml` Dogfooding。
- **Phase 3（开源发布打磨）**：完善中英双语 `README.md` / `README.zh-CN.md`、`CONTRIBUTING.md`、`SECURITY.md`、`CHANGELOG.md`，并在本仓与全新空目录全量验收。
