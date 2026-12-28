# 5 维门禁、配置指南与 CLI 速查表

[English](../en/configuration-and-gates.md) | [简体中文](./configuration-and-gates.md) | [← 返回首页](../../README.zh-CN.md)

本页用大白话讲清 5 道确定性门禁分别拦截什么问题，并给出 `.veriloop/profile.yaml`、`.veriloop/arch/architecture.yaml`、`.veriloop/dismissed.md` 的配置示例与完整命令行速查表。

---

## 1. 五道确定性门禁分别查什么？

运行 `veriloop check` 时，5 道门禁按顺序执行。凡是你尚未配置的功能会自动优雅跳过（`SKIPPED`），不会凭空报错卡住构建。

### Gate 1 — 模块架构边界与循环依赖（`gate-1-architecture`）
- **拦截什么**：跨层非法引用（例如 `domain` 层直接 `import` `infrastructure` 层）以及模块间的循环依赖。
- **支持语言**：
  - **Python**：标准库 `ast` 原生解析（`python_ast`）
  - **TypeScript / JavaScript**：优先调用系统 `PATH` 中的 `dependency-cruiser`（`depcruise`），未安装时自动降级为内置 `tsconfig.json` 静态解析（`js_ts`）
  - **Go**：原生 `go list -json ./...`（`go_list`）
  - **Java / Kotlin**：静态包与 import 扫描（`java_kotlin`），并附带 ArchUnit JVM 构建测试指引
- **配置位置**：`.veriloop/arch/architecture.yaml` 中的 `modules:` 与 `allow_imports_from:`。在 `lite` 档自动跳过。

### Gate 2 — 受保护路径与防偷懒测试（`gate-2-integrity`）
- **拦截什么**：
  1. **静默修改关键文件（`ERROR`）**：`.github/workflows/**`、`.veriloop/profile.yaml`、`.veriloop/arch/architecture.yaml`、`.veriloop/dismissed.md`、`.veriloop/rules/_index.yaml`、`.veriloop/semgrep/**`。
  2. **测试偷懒作弊（`ERROR`）**：在有效代码中新增跳过标记（`.skip(`、`xit(`、`xdescribe(`、`@pytest.mark.skip`、`@Disabled`、`@Ignore`、`t.Skip(`、`#[ignore]`；已自动过滤注释与字符串字面量，防止误报）或私自删除测试文件。
  3. **断言弱化与逃逸注解泛滥（`WARNING`）**：测试中断言显著减少，或大批量新增 `# noqa` / `@ts-ignore` 等逃逸注解。
- **人工合理改动如何放行**：
  - 修改策略/CI 文件：在 Commit 信息或 PR 标题/正文中加入 **`[arch-change]`** 或 **`[guardrail-update]`**，或给 GitHub PR 打上 **`arch-change`** / **`guardrail-update`** 标签。
  - 删除确实已废弃的测试文件：在 Commit 信息或 PR 标题/正文中加入 **`[test-update]`**，或给 GitHub PR 打上 **`test-update`** 标签。
  - 注意：设计上**刻意不提供 CLI 绕过开关**，未提交的受保护路径本地改动永远不允许静默放行。

### Gate 3 — 改动范围与新增依赖检测（`gate-3-scope`）
- **拦截什么**：
  1. **新增第三方依赖（`WARNING`）**：覆盖 7 类依赖清单——`package.json`、`pyproject.toml`、`requirements*.txt`、`go.mod`、`Cargo.toml`、`pom.xml`、`build.gradle` / `build.gradle.kts`。
  2. **改动爆炸半径过大（`WARNING`）**：改动文件数超阈值（默认 `>20`）、增删行数过多（默认 `>800`）或横跨过多无关模块（默认 `>3`）。
  3. **纯格式噪音（`WARNING`）**：大面积空白或格式变动淹没真正业务逻辑。
- **配置位置**：`.veriloop/arch/architecture.yaml` 中的 `scope_guard:`。

### Gate 4 — 跨层契约单端漂移告警（`gate-4-contract`）
- **拦截什么**：共享契约只改了一端却忘了改另一端——例如改了数据库迁移（`db/migrations/**`）或 OpenAPI 契约（`openapi*.yaml`），却没同步更新后端 DTO 或前端类型定义。
- **配置位置**：`.veriloop/arch/architecture.yaml` 中的 `contract_groups:`。

### Gate 5 — 自定义 Semgrep 硬规则（`gate-5-semgrep`）
- **拦截什么**：团队把历史踩坑沉淀成的项目专属确定性规则（例如禁止 `eval()`、禁用不安全裸 SQL 或旧版接口）。
- **规则位置**：`.veriloop/semgrep/*.yaml`（在 Diff/PR 模式下强制从 `<base>` 分支读取）。
- **默认行为**：未安装 `semgrep` 或目录下没有规则文件时自动优雅跳过。

---

## 2. 核心配置文件示例

### `.veriloop/profile.yaml`

控制档位、基线分支、AI 评审阈值与测试超时。如果手写时拼错字段名或填错类型，`veriloop` 会打印非阻塞的 `WARNING [CONFIG]` 提示并安全回退到默认值。

```yaml
version: 1
tier: "standard"                 # lite | standard | team
base_branch: "main"

review:
  quick_mode_max_files: 3
  read_policy_from_base: true    # 强制从基线分支读取规则与 dismissed.md
  max_inline_comments: 10
  confidence_inline_threshold: 80
  p0_p1_confidence_floor: 65
  confidence_collapse_floor: 50
  reviewer_cmd: null             # 可选只读跨模型评审 CLI
  falsifier_cmd: null            # 可选独立反向证伪裁判 CLI

loop:
  max_auto_fix_retries: 3        # 自动修复熔断次数上限
  test_cmd_timeout_sec: 600      # --test-cmd 超时时间（秒）

team:                            # tier: team 时生效
  codeowners_path: ".github/CODEOWNERS"
  require_pr_for_rule_changes: true
```

### `.veriloop/arch/architecture.yaml`

在 `standard` / `team` 档自动生成。按你仓库的实际目录调整 `modules` 与 `contract_groups` 即可：

```yaml
version: 1
project:
  name: "my-app"
  tier: "standard"
  stacks: ["python", "typescript"]

modules:
  - name: "domain"
    paths: ["src/domain/**"]
    allow_imports_from: ["domain", "shared"]
  - name: "application"
    paths: ["src/application/**"]
    allow_imports_from: ["domain", "application", "shared"]
  - name: "infrastructure"
    paths: ["src/infrastructure/**"]
    allow_imports_from: ["domain", "application", "infrastructure", "shared"]
  - name: "shared"
    paths: ["src/shared/**"]
    allow_imports_from: ["shared"]

scope_guard:
  max_files_changed_warn: 20
  max_lines_changed_warn: 800
  max_unrelated_modules_warn: 3
  flag_new_dependencies: true

contract_groups:
  - name: "api-dto-db"
    watch_globs:
      - "frontend/src/types/**"
      - "backend/schemas/**"
      - "db/migrations/**"
```

### `.veriloop/dismissed.md`

记录经人工确认的误报或有意豁免（通常由 `/solo-signoff` 或 `/evolve` 自动写入）。在 Diff/PR 模式下，本文件强制从基线分支读取。

```markdown
### DISM-0001 | Ignore local dev seed credential in `scripts/dev_seed.py`
- **Scope**: `scripts/dev_seed.py`
- **Category**: `security/hardcoded-secret`
- **Reason**: 仅用于本地 Docker 测试种子数据，不参与生产构建。
- **Expires**: `2027-12-31`
```

---

## 3. CLI 命令行速查表

| 命令 | 常用参数 | 功能说明 |
| :--- | :--- | :--- |
| `veriloop init` | `veriloop init [--tier lite\|standard\|team] [--with-claude] [--with-hook] [--with-ci]` | 初始化或无损升级 `.veriloop/` 配置（加 `--force` 强制覆盖）。 |
| `veriloop check` | `veriloop check [--fast\|--full] [--base main] [--test-cmd "pytest -q"] [--test-timeout 600] [--sarif path] [--json path]` | 执行 5 维确定性门禁，输出 `.veriloop/reports/guardrail-latest.json`。 |
| `veriloop bundle` | `veriloop bundle [--base main] [--spec docs/spec.md] [--incremental] [--out path]` | 打包隔离评审上下文（diff、基线规则、跨层对端文件与可选需求文档）。 |
| `veriloop review` | `veriloop review --bundle <json> --reviewer-cmd "<cmd>" [--falsifier-cmd "<cmd>"] [--md path] [--sarif path]` | 从评审包调用外部只读 CLI 执行异构评审与独立反向证伪。 |
| `veriloop synthesize` | `veriloop synthesize --stage prefilter\|render --inputs <files...> [--md path] [--sarif path]` | 两段式确定性合成器：先做真实文件/行号核验、去重与豁免过滤，再渲染报告。 |
| `veriloop pr-comment` | `veriloop pr-comment --pr <num> --report <json> [--base origin/main] [--mode comment\|request-changes] [--dry-run]` | 幂等发布 GitHub PR 行内评论，内置 Diff Hunk 校验防 HTTP 422。 |
| `veriloop state` | `veriloop state [--show\|--reset\|--record-fix-attempt]` | 查看或重置 `.veriloop/reports/review-state.json` 及自动修复重试计数。 |
| `veriloop hook` | `veriloop hook session-start\|pre-tool-use` | 供 Antigravity 调用的超快纯标准库（`<100ms`）生命周期钩子处理器。 |

### 退出码说明
- `0`：所有门禁通过（可能包含非阻塞 `WARNING`）。
- `1`：存在至少一条门禁 `ERROR`。
- `2`：参数错误或 `--base` 指定的 Git 基线不存在（常见于浅克隆或分支名拼写错误）。
- `124`：`--test-cmd` 超时后记入 `guardrail-latest.json` 的退出码。
