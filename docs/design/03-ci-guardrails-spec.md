# 03 — 模块 3：5 维 CI/CD 架构与完整性门禁规范

> 本文档定义语言无关的 **5 维门禁引擎（`veriloop check` CLI）**、声明式架构契约文件 `architecture.yaml`、多语言可插拔依赖适配器、轻重分层执行策略以及 **Agent 可读自修复指引协议**。

---

## 1. 设计原则：用机械确定性兜住 Agent 的概率性

AI 评审（模块 2）擅长抓复杂语义和跨层逻辑，但有概率遗漏且消耗 Token；CI/CD 门禁（模块 3）则是**确定性、零情绪、秒级执行**的机械防线。

模块 3 遵循 4 条核心设计原则：
1. **语言无关内核 + 可插拔语言适配器**：核心 CLI 采用 **Python 3.10+ 与唯一轻量依赖 `PyYAML`** 实现，天然跨 Windows / macOS / Linux / GitHub Actions 运行；同时自动探测项目语言并调度对应适配器。
2. **轻重分离（不拖慢个人开发节奏）**：
   - `--fast` 模式（本地 `pre-push` 或开发随时手跑）：目标耗时 **`< 15 秒`**，只扫增量改动与快速规则。
   - `--full` 模式（GitHub Actions CI 或发版前手跑）：全仓库依赖图、全量 Semgrep、孤儿/死代码扫描。
3. **分级阻断（红线 Error vs 变动 Warning）**：
   - **红线违规 → `ERROR`（exit code 1）**：明确非法行为，直接阻断推送/合并，让编码 Agent 读修复指引自己改完再提。
   - **架构/契约/范围变动 → `WARNING`（exit code 0，但生成告警载荷）**：合法但高风险的结构变动，不粗暴阻断开发，而是自动升级交由**模块 4（个人终审简报）**请你确认。
4. **每条报错自带 Agent 修复指引（Remediation Hint）**：借鉴 Harness Engineering 最佳实践，机器报错不仅说“哪里错了”，还直接告诉 Agent **“违反哪条规则 + 正确改法 + 该读哪个文档”**，形成 `写代码 → 跑门禁 → 读指引自修` 的自动化微闭环。

---

## 2. 声明式架构契约（`.veriloop/arch/architecture.yaml`）

每个项目由 `veriloop init --tier standard` 自动探测生成初版，之后随架构演进维护。所有 5 维门禁均以该文件为**单一事实来源（Single Source of Truth）**：

```yaml
version: 1
project:
  name: "my-fullstack-app"
  tier: "standard"                 # lite | standard | team
  stacks: ["typescript", "python"] # veriloop init 自动探测，支持多栈并存

# 维度 1：模块与分层边界（语言无关声明）
modules:
  - name: "domain"
    paths: ["src/domain/**", "backend/domain/**"]
    allow_imports_from: ["domain", "shared"]
  - name: "application"
    paths: ["src/app/**", "backend/app/**"]
    allow_imports_from: ["domain", "application", "shared"]
  - name: "infrastructure"
    paths: ["src/infra/**", "backend/infra/**"]
    allow_imports_from: ["domain", "application", "infrastructure", "shared"]
  - name: "shared"
    paths: ["src/shared/**"]
    allow_imports_from: ["shared"]

registered_top_dirs: ["src", "backend", "frontend", "db", "tests", "docs", ".veriloop", ".github"]

# 维度 2：受保护路径与防偷懒作弊守卫（SEC-1：含 profile.yaml、dismissed.md 与 rules/_index.yaml）
protected_paths:
  hard_deny_silent_edit:           # 本地未提交始终 ERROR（无 CLI 绕过）；仅经人类确认的方括号 commit/PR 标签或精确 PR Label 降为 WARNING
    - ".github/workflows/**"
    - ".veriloop/semgrep/**"
    - ".veriloop/profile.yaml"
    - ".veriloop/arch/architecture.yaml"
    - ".veriloop/dismissed.md"
    - ".veriloop/rules/_index.yaml"
  warn_on_edit:                    # 修改后标 Warning 转模块 4 终审
    - ".veriloop/rules/**"
    - ".veriloop/adr/**"
    - "package-lock.json"
    - "pnpm-lock.yaml"
    - "poetry.lock"
    - "go.sum"
    - "Cargo.lock"
    - "pom.xml"
    - "build.gradle*"

test_integrity:
  enabled: true
  test_globs: ["**/*test*", "**/*spec*", "tests/**"]
  block_deleted_tests_without_tag: true       # 拦截测试文件/用例净减少或新增 skip/ignore
  forbid_skip_markers: [".skip(", "xit(", "xdescribe(", "@pytest.mark.skip", "@Disabled", "@Ignore", "t.Skip("]

# 维度 3：莫名其妙的维护与范围漂移阈值
scope_guard:
  max_files_changed_warn: 20       # 单次变更超过 20 个文件标 Warning
  max_lines_changed_warn: 800      # 超过 800 行标 Warning
  max_unrelated_modules_warn: 3    # 单次改动横跨 >3 个无直接依赖关系的业务模块标 Warning
  flag_new_dependencies: true      # 检测 manifest 新增第三方依赖并高亮清单
  dead_code_check_in_full_ci: true # 全量 CI 中调用栈适配工具查新增孤儿文件/未用导出

# 维度 4：跨层契约分组（任一组内一端改动，高亮提醒核对对端）
contract_groups:
  - name: "api-dto-db"
    watch_globs:
      - "frontend/src/types/**"
      - "backend/**/dto/**"
      - "backend/**/schema/**"
      - "openapi*.yaml"
      - "**/*.proto"
      - "db/migrations/**"
      - "**/*.sql"

# 维度 5：Semgrep 自定义硬规则配置
semgrep:
  enabled: true
  rule_dirs: [".veriloop/semgrep"]
  fail_on_severity: ["ERROR"]
```

---

## 3. 五维检测引擎详细设计

### Gate 1：架构依赖与模块边界漂移（Architecture Drift）
- **检查内容**：
  1. 跨层/跨模块非法依赖（如 `domain` 反向 import `infrastructure`）。
  2. 模块间循环依赖（Circular Dependencies）。
  3. 根目录或核心源码目录下突然冒出未在 `registered_top_dirs` / `modules` 登记的新顶层目录（防止 Agent 随手乱建 `utils2/`、`helpers/`）。
- **多语言可插拔适配器矩阵（`ADP-5` 分阶段做深）**：

| 技术栈 | 阶段 | 主力方案与降级行为 |
| :--- | :--- | :--- |
| **Python** | Phase 1 | Python 原生 `ast` 模块 100% 精准解析绝对/相对 `import` + DFS 循环依赖检测 |
| **TS / JS** | Phase 1 | 优先桥接系统 `PATH` 上的 `dependency-cruiser --output-type json`（绝不执行仓库内 `node_modules/.bin`）；未安装时使用支持相对路径与 `tsconfig.json` `paths` 的静态扫描并显式标注 `mode: fallback` |
| **Go** | Phase 2 | 原生 `go list -json ./...`（零第三方依赖，100% 精确依赖图；未装 `go` 时优雅 `skipped`） |
| **Java / Kotlin** | Phase 2 | 静态 `package` / `import` 边界扫描；**ArchUnit 作为 JVM 构建测试模板文档提供，不通过 Python 子进程桥接** |
| **Rust / 其他** | 社区插件位 | 通过统一 `LanguageAdapter` 抽象接口扩展 |

- **级别**：非法依赖/循环依赖 → **`ERROR`**；新增未登记模块目录 → **`WARNING`**（转模块 4 确认是否正式登记进 `architecture.yaml`）。

---

### Gate 2：受保护路径与“偷懒作弊”拦截（`SEC-1` + `RUN-4`）
专门防备 AI Coding Agent 最常见的“为了跑通检查而作弊”行为：
1. **保护文件静默篡改检测（无 CLI 绕过口子）**：
   - 检查 `<base>..WORKTREE` 改动；若修改 `hard_deny_silent_edit` 路径（CI 配置、Semgrep 规则、`profile.yaml`、架构契约、`dismissed.md`、`rules/_index.yaml`），**未提交阶段一律报 `ERROR` 逼停 Agent**（不提供 CLI 静默绕过参数）。
   - 人类明确批准并在 commit message / PR 标题正文中附带带方括号的 `[arch-change]` / `[guardrail-update]`（或精确 PR Label `arch-change` / `guardrail-update`）后，在 `pre-push` 与 CI 中降为 **`WARNING`** 强制进入模块 4 终审（且 `SEC-1` 仍坚持从 `<base>` 读取基线策略、`pitfalls/`、`adr/` 与 Semgrep 规则）。
   - 修改 `warn_on_edit` 路径（规则文档、依赖锁文件）→ **`WARNING`**。
2. **智能测试完整性与防弱化检测（`RUN-4`）**：
   - **`ERROR`（硬阻断）**：
     - 整文件删除测试文件且 Commit/PR 中无 `[test-update]` 标签；
     - 新增跳过标记（`.skip(`、`xit(`、`xdescribe(`、`@pytest.mark.skip`、`@Disabled`、`@Ignore`、`t.Skip(`、`#[ignore]`）。
   - **`WARNING`（转终审简报，不误杀正常重构）**：
     - 测试文件内断言数净减少超过 30%，但同时新增参数化标记（`@pytest.mark.parametrize`、`@ParameterizedTest`、`test.each`、`describe.each`）→ 提示“疑似参数化测试重构，请确认断言等价”；
     - 检测到疑似断言弱化（如将 `toBe`/`assertEqual`/`==` 替换为 `toBeTruthy`/`toBeDefined`/`is not None`/`assert True`）；
     - 新增逃生舱注释（`eslint-disable`、`# noqa`、`# type: ignore`、`@SuppressWarnings`）超过阈值（默认 2 处）。
   - **运行时测试信号**：支持 `--test-cmd "<cmd>"` 将退出码与通过/失败统计写入 `guardrail-latest.json` 的 `test_run_summary`。

---

### Gate 3：“莫名其妙的维护”与范围漂移检测（Weird Maintenance Guard）
专门抓 Agent 常见的“我只是让你改个按钮，你顺手把半个项目重构了一遍”：
1. **爆炸半径（Blast Radius）审计**：统计本次 Diff 修改的文件数、净增删行数、横跨的不相关业务模块数；超过 `scope_guard` 阈值 → **`WARNING`**（列出按模块分布的改动热力图）。
2. **未批准新增依赖检测**：解析 `package.json`、`pyproject.toml`/`requirements*.txt`、`go.mod`、`pom.xml`/`build.gradle`、`Cargo.toml` 的 Diff，精准提取**本次新引入的外部包名与版本** → **`WARNING`**（强制在模块 4 简报里高亮，防供应链投毒或胡乱引库）。
3. **格式化/无意义改动噪音检测**：识别“仅空白/换行/注释被整文件大改”的无关文件（可能破坏 `git blame`）→ **`WARNING`**。
4. **孤儿文件与死代码检测（`--full` CI 模式）**：TS/JS 可选调用 `knip` / `dependency-cruiser --orphans`，Python 可选调用 `vulture`，Go 用 `deadcode`/`staticcheck`，Rust 用 `cargo clippy` → 发现本次新引入的未引用文件/导出标 **`WARNING`**。

---

### Gate 4：跨层契约变动告警（Cross-Layer Contract Drift）
与模块 2 的 `aicr-contract-auditor` 形成“机械探测 + AI 深度核对”黄金组合：
1. 监控 `contract_groups` 中的所有契约路径（前端类型、DTO/Schema、OpenAPI/Proto、SQL/Migration）。
2. 当某一端发生改动时：
   - 识别是否包含高危结构关键字（字段重命名、删除字段、`VARCHAR`/`DECIMAL`/长度变更、非空约束变更、`enum` 增删、API 路径或 HTTP Method 变动）。
   - 检查同组其他端是否有配套变更；若仅改了单端（例如只改了 Java DTO 没动 SQL Migration 或前端类型），立即输出 **`WARNING`（高优先级）**，并**自动把受影响的跨层文件对写入 `guardrail-report.json`**，供 `aicr-contract-auditor` 直接精准定点核查！

---

### Gate 5：Semgrep 自定义硬规则（Promoted Hard Rules）
- 加载 `.veriloop/semgrep/*.yaml`（以及全局 Plugin 内置的通用高危安全基线规则）。
- 凡是第 1 步 `pitfalls/` 中反复触发（`recurrence_count >= 2`）并经你确认升格的坑，都会变成这里的确定性 Semgrep 规则。
- `--fast` 模式仅扫描本次 Diff 涉及的文件（通常 `1–3 秒`）；`--full` 模式扫描全仓。
- `severity: ERROR` 直接 **`ERROR`** 阻断；`WARNING` 转模块 4。

---

## 4. Agent 可读自修复指引协议（Remediation Hint）

所有 5 个 Gate 统一输出两份结果：
- 终端人类可读摘要（简洁彩色分组表格）
- 机器可读报告 `.veriloop/reports/guardrail-latest.json`（供编码 Agent 自修、`aicr` 消费以及模块 4 生成终审简报）

每条违例记录必须包含 `remediation_hint` 字段：

```json
{
  "gate": "gate-1-architecture",
  "rule_id": "arch:no-domain-to-infra",
  "level": "ERROR",
  "file": "backend/domain/order/OrderService.py",
  "line": 12,
  "message": "模块 'domain' 禁止直接导入 'infrastructure' (from backend.infra.db import Session)",
  "remediation_hint": "请改为依赖 backend/domain/order/ports.py 中定义的 Repository 抽象接口，并在应用层注入实现。详见 .veriloop/adr/ADR-0002-hexagonal-ports.md 与 .veriloop/arch/architecture.yaml。",
  "related_docs": [
    ".veriloop/arch/architecture.yaml",
    ".veriloop/adr/ADR-0002-hexagonal-ports.md"
  ],
  "escalate_to_signoff": false
}
```

> **效果**：编码 Agent 看到 `ERROR` 后，不需要人类介入，直接按 `remediation_hint` 读对应的 ADR 并在下一轮自动重构修复，直到门禁全绿。

---

## 5. 本地触发与 GitHub Actions 集成

| 执行环境 | 触发方式 | 运行命令 | 目标耗时 | 行为 |
| :--- | :--- | :--- | :--- | :--- |
| **本地开发随时跑** | 手动命令或 Agent 编码后自检 | `veriloop check --fast` | 3–10s | Error 供 Agent 自修；Warning 汇总 |
| **本地 Git Hook** | `.git/hooks/pre-push`（由 `veriloop init --with-hook` 可选安装） | `veriloop check --fast --base origin/main` | 5–15s | 仅拦截 `ERROR` 红线（紧急可用 `--no-verify` 逃生）；不拦 `WARNING` |
| **GitHub Actions** | PR `opened / synchronize`（零密钥 `action.yml`） | `veriloop check --full --base $BASE_SHA --sarif` | 30–90s | 跑全量 5 维门禁 + PR Summary + SARIF；可选开启 AI 评审 |

> **为什么选 `pre-push` 而不是 `pre-commit`？**
> 个人开发时频繁本地 `WIP` 小提交非常正常，在 `pre-commit` 上卡住会让人极度烦躁；放在 `pre-push` + 随时手跑，既保留了提交自由度，又确保推上远程或进入评审前红线 100% 干净。
