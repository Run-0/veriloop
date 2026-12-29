# AI 编程工具接入与跨模型评审指南

[English](../en/ai-agents.md) | [简体中文](./ai-agents.md) | [← 返回首页](../../README.zh-CN.md)

`veriloop` 不绑定任何一家 AI 编程工具——你平时用哪款助手就能直接配合哪款，而且还支持让**第二个只读模型**来复审主模型写出的代码。

---

## 1. 各大 AI 工具接入方法

建议先在你的项目根目录升级到 `standard` 档（无损升级，不会覆盖已有配置）：

```bash
veriloop init --tier standard --with-claude --with-hook
```

再按你使用的工具选择对应配置：

### Claude Code
1. `--with-claude` 会自动生成根目录 `CLAUDE.md`，引导 Claude Code 读取 `AGENTS.md` 与 `.veriloop/` 规则。
2. 将本仓库作为 Claude Code 插件安装（包含 `.claude-plugin/plugin.json`、`skills/` 和 `agents/`），即可直接触发 `/aicr`、`/solo-signoff`、`/evolve`、`/doc-garden`、`/bootstrap` 五个内置斜杠技能。

### Antigravity
本仓库原生内置完整的 Antigravity 插件资产（`plugin.json`、`hooks.json`、`rules/AGENTS.md`、`skills/`、`agents/`）：
- `SessionStart` 钩子（`veriloop hook session-start`）在会话启动时自动注入精简项目上下文。
- 可选 `PreToolUse` 钩子（`veriloop hook pre-tool-use`）可在修改文件前拦截对受保护策略文件的静默编辑（在 `hooks.json` 中默认关闭，按需开启）。
- 所有 Hook 均为纯 Python 标准库实现（启动 `<100ms`，异常时默认放行不阻塞开发）。

### Cursor / Windsurf / Codex CLI / GitHub Copilot / Gemini CLI
- 凡是支持读取 `AGENTS.md` 的工具，会自动遵循你的项目门禁并在交付前调用 `veriloop check --fast`。
- 支持开放 `SKILL.md` 规范的工具可直接加载 `skills/` 目录下的技能文件。
- 即使完全不装插件，也可以在任意终端或 Agent Shell 里直接运行 `veriloop` 命令。

---

## 2. 5 个内置斜杠技能大白话说明

挂载插件（Antigravity / Claude Code）或加载 `skills/*/SKILL.md` 后，你可以按需调用以下 5 个工作流：

| 技能 | 什么时候用 | 实际帮你做什么 |
| :--- | :--- | :--- |
| **`/bootstrap`** | 新项目接入或从 `lite` 升级 | 引导执行 `veriloop init`、自动识别语言栈，帮你配好 `architecture.yaml`、Hook 和 CI |
| **`/aicr`** | 提 PR 前或做完复杂功能后 | 运行**隔离多 Agent 评审**：先打包纯净 Diff 上下文（`veriloop bundle`），并行派发多个只读审查员（模块边界、跨层契约、历史踩坑、需求核对），经程序确定性去重后，再由独立只读裁判（`aicr-judge`）专门**反向证伪**过滤误报，最终只输出 Top-10 高置信度真问题 |
| **`/solo-signoff`** | 门禁与 `/aicr` 跑完后 | 汇总生成一份风险分级终审简报，给出 4 个一键决策：**修复（Fix）**、**标记误报（Dismiss）**、**沉淀规则（Evolve）** 或 **升格为 CI 硬门禁（Promote）** |
| **`/evolve`** | 刚修完棘手 Bug 或完成复盘后 | 提议将经验写入 `.veriloop/pitfalls/`、`.veriloop/adr/` 或规则目录——写盘前必须经过你确认 |
| **`/doc-garden`** | 定期维护（如每月一次） | 给 `.veriloop/` 规则库和 `AGENTS.md` 做健康体检，找出失效文件路径、过期豁免、冲突规则以及适合升格为 CI 硬规则的候选项 |

---

## 3. 可选：异构跨模型只读 AI 评审

用同一个模型“自己写代码、自己审代码”很容易盲目自信。`veriloop` 支持把打包好的隔离上下文直接喂给**另一个只读 CLI 模型**（例如 Claude 写完代码后，用 Codex CLI 只读审查，反之亦然）。

### 本地两条命令即可跑通

```bash
# 1. 打包隔离评审上下文，并生成按角色裁剪的瘦身视图
veriloop bundle --base main --split-roles --spec docs/spec.md --out .veriloop/reports/review-bundle.json

# 2. 调用外部只读 CLI 执行审查 + 独立反向证伪裁判
veriloop review \
  --bundle .veriloop/reports/review-bundle.json \
  --reviewer-cmd "codex exec --sandbox read-only -" \
  --md .veriloop/reports/aicr-latest.md \
  --sarif .veriloop/reports/aicr-latest.sarif \
  --out .veriloop/reports/aicr-latest.json
```

### 存量老代码全量扫雷（`--audit` 模式）

想对现有目录或核心模块做无 Diff 全量深审排雷，可使用 `--audit`（自动均衡分片、默认跳过测试与锁文件除非加 `--include-tests`、展示上限放宽至 `review.audit_max_findings` 且不污染 `review-state.json`）：

```bash
veriloop bundle --audit src/billing --base main --split-roles --out .veriloop/reports/review-bundle.json
veriloop synthesize --stage render --inputs .veriloop/reports/judged.json --mode audit --base main --md .veriloop/reports/aicr-latest.md
```

常见只读评审 CLI 示例：
- Codex CLI：`--reviewer-cmd "codex exec --sandbox read-only -"`
- Claude Code：`--reviewer-cmd "claude -p --allowedTools Read,Grep,Glob"`
- 单独指定反向证伪裁判模型（可选）：追加 `--falsifier-cmd "<另一个只读 CLI>"`

### 增量复审（后续修完提交更省 Token）

第一轮评审修完问题后，加上 `--incremental` 只打包自上次已审提交（`.veriloop/reports/review-state.json` 中的 `last_reviewed_sha`）以来的新增改动：

```bash
veriloop bundle --base main --incremental --out .veriloop/reports/review-bundle.json
```

### 一键幂等发布到 GitHub PR

```bash
# 先预览即将发送的评论内容（不实际发布）
veriloop pr-comment --pr 42 --report .veriloop/reports/aicr-latest.json --base origin/main --dry-run

# 正式发布行内评论（自动核销旧评论，且内置 Diff Hunk 校验彻底防 HTTP 422）
veriloop pr-comment --pr 42 --report .veriloop/reports/aicr-latest.json --base origin/main --mode comment
```

### `veriloop review` 内置安全防线
- 外部命令严格采用 **`shell=False`** 执行，彻底阻断 `;`、`&&`、`|` 等 Shell 命令注入。
- `reviewer_cmd` / `falsifier_cmd` **绝不**从未受信任工作区的 `profile.yaml` 读取，只接受命令行显式传参或受信任 `<base>` 分支的 `profile.yaml`。
- 角色 Prompt 仅从已安装的 `veriloop` 包内部加载，忽略目标仓库中可能被篡改的 `agents/*.md`。

---

## 下一步

- 查看 5 道门禁的具体规则与配置文件写法 -> [5 维门禁、配置与 CLI 速查](./configuration-and-gates.md)
- 在 GitHub Actions 中自动运行跨模型评审 -> [GitHub Actions 接入指南](./github-actions.md)
