# 5 维门禁、配置指南与 CLI 速查表

[English](../en/configuration-and-gates.md) | [简体中文](./configuration-and-gates.md) | [← 返回首页](../../README.zh-CN.md)

本页用大白话讲清 5 道确定性门禁分别拦截什么问题，并给出 `.veriloop/profile.yaml`、`.veriloop/arch/architecture.yaml`、`.veriloop/dismissed.md` 的配置示例与完整命令行速查表。

---

## 1. 五道确定性门禁分别查什么？

运行 `veriloop check` 时，5 道门禁按顺序执行。凡是你尚未配置的功能会自动优雅跳过（`SKIPPED`），不会凭空报错卡住构建。

### Gate 1 — 模块架构边界与循环依赖（`gate-1-architecture`）
- **拦截什么**：跨层非法引用（支持白名单 `allow_imports_from` 与/或黑名单 `forbid_imports_from`，按最具体模块路径规则匹配）、跨模块循环依赖（`arch:circular-module-dependency`），以及模块内文件级循环引用（`arch:circular-file-dependency`，默认通过 `detect_file_cycles: true` 开启，告警级别由 `file_cycle_level: "WARNING"` 或 `"ERROR"` 控制）。
- **支持语言（原生兼容 Monorepo）**：
  - **Python**：标准库 `ast` 原生解析（`python_ast`），自动发现任意子目录下的 Python 项目根（`pyproject.toml` / `setup.py` / `setup.cfg` 及其 `src/`）并按项目根隔离索引防同名包冲突
  - **TypeScript / JavaScript / Vue / Svelte**：优先调用系统 `PATH` 中的 `dependency-cruiser`（`depcruise`）+ 内置 `.vue`/`.svelte` `<script>` 行号保真静态扫描，自动发现全仓 `tsconfig.json`（支持 `extends` 继承）/ `tsconfig.app.json` / `jsconfig.json` / `vite.config.*` 按最近祖先目录就近绑定（零执行 JS，另支持可选 `path_aliases` 显式覆写）
  - **Go**：自动发现全仓所有 `go.mod` 目录并逐模块执行原生 `go list -json ./...`（`go_list`）
  - **Java / Kotlin**：去注释静态包与 import 扫描（`java_kotlin`），并附带 ArchUnit JVM 构建测试指引
- **配置位置**：`.veriloop/arch/architecture.yaml` 中的 `modules:`、`allow_imports_from:`、`forbid_imports_from:`、`detect_file_cycles:`、`file_cycle_level:`、可选 `path_aliases:` 与 `fast_full_graph_max_source_files:`。在 `lite` 档自动跳过。

### Gate 2 — 受保护路径、只增不改文件与防偷懒测试（`gate-2-integrity`）
- **拦截什么**：
  1. **静默修改关键文件（`ERROR`）**：`.github/workflows/**`、`.veriloop/profile.yaml`、`.veriloop/arch/architecture.yaml`、`.veriloop/dismissed.md`、`.veriloop/rules/_index.yaml`、`.veriloop/rules/patterns.yaml`、`.veriloop/patterns/**`、`.veriloop/semgrep/**`。
  2. **只增不改文件保护（`ERROR`）**：可选 `protected_paths.append_only_paths` 禁止修改、删除或重命名基线已存在的文件（如 SQL 迁移、冻结 OpenAPI/Proto 契约、审计账本），同时允许正常新增文件。
  3. **测试偷懒作弊（`ERROR`）**：在有效代码中新增跳过标记（`.skip(`、`xit(`、`xdescribe(`、`@pytest.mark.skip`、`@Disabled`、`@Ignore`、`t.Skip(`、`#[ignore]`；已自动过滤注释与字符串字面量，防止误报）或私自删除测试文件（设为 `block_deleted_tests_without_tag: false` 可降级为 `WARNING`）。
  4. **断言弱化与逃逸注解泛滥（`WARNING`）**：测试中断言显著减少，或大批量新增 `# noqa` / `@ts-ignore` 等逃逸注解。
- **人工合理改动如何放行**：
  - 修改策略/CI 文件：在 Commit 信息或 PR 标题/正文中加入 **`[arch-change]`** 或 **`[guardrail-update]`**，或给 GitHub PR 打上 **`arch-change`** / **`guardrail-update`** 标签。
  - 修改只增不改文件：在 Commit 信息或 PR 标题/正文中加入 **`[append-only-override]`**，或给 GitHub PR 打上 **`append-only-override`** 标签（`[arch-change]` 不会绕过只增不改保护）。
  - 删除确实已废弃的测试文件：在 Commit 信息或 PR 标题/正文中加入 **`[test-update]`**，或给 GitHub PR 打上 **`test-update`** 标签。
  - 注意：设计上**刻意不提供 CLI 绕过开关**，未提交的受保护路径或只增不改文件本地改动永远不允许静默放行。

### Gate 3 — 改动范围、文件行数棘轮与新增依赖检测（`gate-3-scope`）
- **拦截什么**：
  1. **新增第三方依赖（`WARNING`）**：覆盖 7 类依赖清单——`package.json`、`pyproject.toml`、`requirements*.txt`、`go.mod`、`Cargo.toml`、`pom.xml`、`build.gradle` / `build.gradle.kts`。
  2. **改动爆炸半径过大（`WARNING`）**：改动文件数超阈值（默认 `>20`）、增删行数过多（默认 `>800`）或横跨过多无关模块（默认 `>3`）。
  3. **纯格式噪音（`WARNING`）**：大面积空白或格式变动淹没真正业务逻辑。
  4. **可选增量文件行数棘轮（`ERROR` 或 `WARNING`，默认关闭）**：开启 `scope_guard.file_size_ratchet.enabled: true` 后，拦住超限新文件（`> max_new_file_lines`）并禁止存量超大文件相对 `git merge-base` 继续变长，且绝不误伤未改动历史大文件。
- **配置位置**：`.veriloop/arch/architecture.yaml` 中的 `scope_guard:`。

### Gate 4 — 跨层契约单端漂移告警（`gate-4-contract`）
- **拦截什么**：共享契约只改了一端却忘了改另一端——例如改了数据库迁移（`db/migrations/**`）或 OpenAPI 契约（`openapi*.yaml`），却没同步更新后端 DTO 或前端类型定义。
- **配置位置**：`.veriloop/arch/architecture.yaml` 中的 `contract_groups:`。

### Gate 5 — 内置模式规则引擎、预设包与可选 Semgrep（`gate-5-rules`）
- **拦截什么**：
  - 跨平台零依赖自定义正则规则：`strip_comments`（对 `.py` 文件同时基于 AST 剔除模块/类/函数 docstring 且不误伤代码字符串字面量）与 `strip_strings` 解耦、支持 `multiline` 新增行区间重叠判定与 `veriloop-allow` 行内豁免。
  - **纯路径存在性规则（`match_path_only: true`）**：仅按目标路径在第 `1` 行直接命中而无需读取文件内容——适合拦截误提交的 `.env`、`temp/**` 或二进制/超大文件（`>512KB` 与二进制文件同样会被检出；使用 `pattern: "\\A"` 的规则也会自动按纯路径语义处理）。
  - **内置预设包 `presets`**（`secrets`、`silent-exceptions`，同时支持字符串简写与对象覆写）：
    - `preset:secrets` 默认设置 `allow_marker: ""`，**禁止**通过行内 `veriloop-allow` 注释静默绕过密钥检测（除非项目在对象覆写中显式配置 `allow_marker`）。
    - `preset:silent-exceptions` 默认排除常见测试目录（`tests/**`、`**/tests/**`、`**/__tests__/**`、`src/test/**`、`**/src/test/**`），并支持对象覆写追加 `exclude_paths`。
  - 装有 `semgrep` 时叠加执行 `.veriloop/semgrep/*.yaml`。
- **规则位置**：`.veriloop/rules/patterns.yaml`、`.veriloop/patterns/*.yaml` 与 `.veriloop/semgrep/*.yaml`（在 Diff/PR 模式下严格按 `SEC-1` 从 `<base>` 分支读取）。
- **本地只读试跑**：运行 `veriloop rules-check [--paths ...]` 校验工作区规则语法并预览命中效果（绝不写入 `guardrail-latest.json` 或 SARIF；当 `scope: added_lines` 规则被放宽为全文件预览时会明确提示）。
- **默认行为**：两类规则均未配置时自动优雅跳过（若本地工作区存在未合入 `<base>` 的规则文件，摘要会提示 `(+N pending rule file(s) in working tree)`）。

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
  audit_max_findings: 50         # --audit 老代码扫雷模式展示上限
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

detect_file_cycles: true         # 模块内文件循环依赖检测（默认 true）
file_cycle_level: "WARNING"      # "WARNING"（默认）| "ERROR"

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
| `veriloop rules-check` | `veriloop rules-check [--paths src/app.py ...]` | 只读校验工作区 `.veriloop/rules/patterns.yaml` 与 `.veriloop/patterns/*.yaml` 并预览命中效果（绝不写报告）。 |
| `veriloop bundle` | `veriloop bundle [--base main] [--split-roles] [--audit <paths...>] [--spec docs/spec.md] [--incremental] [--out path]` | 打包隔离 Diff 或全量模块 `--audit` 评审包（可选落盘按角色/分片瘦身视图到 `<out-dir>/bundles/`，默认 `.veriloop/reports/bundles/`）。 |
| `veriloop review` | `veriloop review --bundle <json> --reviewer-cmd "<cmd>" [--falsifier-cmd "<cmd>"] [--md path] [--sarif path]` | 从 Diff 或 `--audit` 评审包调用外部只读 CLI 执行按角色切片评审与独立反向证伪。 |
| `veriloop synthesize` | `veriloop synthesize --stage prefilter\|render --inputs <files...> [--bundle path] [--mode diff\|audit] [--md path] [--sarif path]` | 两段式确定性合成器：核验真实文件/行号、去重、豁免过滤并产出瘦身 `aicr-judge.json`，再渲染报告。 |
| `veriloop pr-comment` | `veriloop pr-comment --pr <num> --report <json> [--base origin/main] [--mode comment\|request-changes] [--dry-run]` | 幂等发布 GitHub PR 行内评论，内置 Diff Hunk 校验防 HTTP 422。 |
| `veriloop state` | `veriloop state [--show\|--reset\|--record-fix-attempt]` | 查看或重置 `.veriloop/reports/review-state.json` 及自动修复重试计数。 |
| `veriloop hook` | `veriloop hook session-start\|pre-tool-use` | 纯标准库生命周期钩子处理器（读取项目 `hard_deny_silent_edit` 与 `append_only_paths`；POSIX/热缓存 `<100ms`）。 |

### Antigravity 生命周期钩子说明（`veriloop hook`）
- **项目级 `pre-tool-use` 保护**：在严格保持 100% 纯 Python 标准库（零 `PyYAML` 导入）的前提下，`veriloop hook pre-tool-use` 同时校验内置 `SEC-1` 受保护路径以及项目 `.veriloop/arch/architecture.yaml` 中配置的 `protected_paths.hard_deny_silent_edit` 与 `protected_paths.append_only_paths`。命中 `hard_deny_silent_edit` 的任何写入/编辑都会请求人工确认（`decision: "ask"`）；命中 `append_only_paths` 时**仅当目标文件在磁盘上已存在**才触发确认，确保正常新建只增不改文件（如新的数据库迁移）不被打断。
- **启动耗时与 Windows 冷启动说明**：`veriloop hook session-start` 在 POSIX / 热缓存环境下耗时 `<100ms`；在 **Windows 冷启动** 场景下，受 Windows CPython 与控制台启动器开销影响，实测通常为 **`~150–650ms`**（仍远低于 Antigravity 钩子超时阈值，且异常时优雅放行）。

### 退出码说明
- `0`：所有门禁通过（可能包含非阻塞 `WARNING`）。
- `1`：存在至少一条门禁 `ERROR`。
- `2`：参数错误或 `--base` 指定的 Git 基线不存在（常见于浅克隆或分支名拼写错误）。
- `124`：`--test-cmd` 超时后记入 `guardrail-latest.json` 的退出码。
