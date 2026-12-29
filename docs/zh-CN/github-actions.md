# GitHub Actions 与 Marketplace 接入指南

[English](../en/github-actions.md) | [简体中文](./github-actions.md) | [← 返回首页](../../README.zh-CN.md)

在 GitHub Actions 里直接引用 `Run-0/veriloop@v0`，即可在每次 PR 自动执行 5 维确定性门禁——**零 API 密钥、零环境污染**，并可按需开启 SARIF 安全扫描或跨模型 AI PR 评论。

> **环境隔离说明**：本 Composite Action 使用 `actions/setup-python@v6`（`update-environment: false`）在 `${RUNNER_TEMP}/veriloop-venv` 里独立安装 `veriloop`，绝不改动你现有任务里的 Python 版本、`PATH` 或项目依赖。

---

## 1. 最小零密钥模板（推荐起步）

无需配置任何 API Key 或写权限，每次 PR 自动检查并在 GitHub Actions Summary 输出清晰报告。

新建 `.github/workflows/veriloop.yml`：

```yaml
name: Veriloop Guardrails

on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read

jobs:
  guardrails:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
        with:
          fetch-depth: 0 # 必须设为 0，用于精确 merge-base 对比并从基线分支读取规则

      - uses: Run-0/veriloop@v0 # 或锁定精确版本：Run-0/veriloop@v0.2.2
        with:
          mode: full
```

> **提示**：就算仓库里还没运行过 `veriloop init`，直接挂上这个工作流也能立刻生效（自动使用 `lite` 默认规则，拦截跳测试、删测试、静默改 CI 并标出新增依赖）。

---

## 2. 完整进阶模板：SARIF 扫描 + 跑测试 + 可选 AI PR 评论

按需开启 GitHub Code Scanning 告警（`upload-sarif: "true"`）和/或跨模型 AI PR 行内评论（`reviewer-cmd` + `post-pr-comments: "true"`）：

```yaml
name: Veriloop Guardrails & Review

on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read
  security-events: write # 仅开启 upload-sarif: "true" 时需要
  pull-requests: write   # 仅开启 post-pr-comments: "true" 时需要

jobs:
  guardrails:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
        with:
          fetch-depth: 0

      - id: veriloop
        uses: Run-0/veriloop@v0
        with:
          mode: full
          test-cmd: "pytest -q"
          sarif: ".veriloop/reports/guardrail.sarif"
          upload-sarif: "true"
          # 以下 AI 评审为可选项；reviewer-cmd 留空即为纯确定性零密钥模式
          reviewer-cmd: "codex exec --sandbox read-only -"
          spec: "docs/spec.md"
          post-pr-comments: "true"
          pr-comment-mode: "comment"
          continue-on-guardrail-fail: "false"
```

> 使用 `reviewer-cmd` 时，请确保前置步骤已安装并登录对应 CLI（如 `codex` 或 `claude`），且**务必带上只读沙盒参数**。

---

## 3. 输入参数（`inputs`）完整清单

| 参数名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `mode` | `"full"` | 检查模式：`'fast'`（增量改动文件）或 `'full'`（全仓扫描）。 |
| `base` | `""` | 基线 Git ref。PR 中默认自动使用 `origin/<pr base_ref>`，否则回退到 `.veriloop/profile.yaml` 的 `base_branch`。 |
| `test-cmd` | `""` | 可选测试套件命令，执行结果写入 `guardrail-latest.json`（默认超时 `600s`，可通过 `VERILOOP_TEST_TIMEOUT` 覆盖）。 |
| `sarif` | `".veriloop/reports/guardrail.sarif"` | SARIF 2.1.0 输出路径；传 `""` 可禁用。 |
| `python-version` | `"3.12"` | `veriloop` 独立虚拟环境使用的 Python 版本（`update-environment: false`）。 |
| `reviewer-cmd` | `""` | 可选异构只读 AI 评审 CLI 命令；留空即为零密钥确定性模式。 |
| `falsifier-cmd` | `""` | 可选独立反向证伪裁判 CLI 命令（默认复用 `reviewer-cmd`）。 |
| `spec` | `""` | 可选需求规格文档路径，用于检查需求遗漏和假实现。 |
| `post-pr-comments` | `"false"` | 开启 `reviewer-cmd` 时是否幂等发布 PR 行内评论（`'true'` 或 `'false'`）。 |
| `pr-comment-mode` | `"comment"` | 发布 PR Review 时的事件类型：`'comment'` 或 `'request-changes'`。 |
| `github-token` | `${{ github.token }}` | `post-pr-comments: "true"` 时使用的 GitHub Token。 |
| `upload-sarif` | `"false"` | 是否通过 `github/codeql-action/upload-sarif@v4` 上传 SARIF 到 Code Scanning（需 `security-events: write`）。 |
| `continue-on-guardrail-fail` | `"false"` | 确定性门禁失败后是否继续跑 AI 评审（`'true'` 或 `'false'`）；默认失败即跳过以快速反馈并省 Token。 |

---

## 4. 输出值（`outputs`）清单

后续步骤可通过 `steps.<id>.outputs.<输出名>` 读取：

| 输出名 | 说明 |
| :--- | :--- |
| `exit-code` | `veriloop check` 返回的退出码（通过为 `'0'`，失败为非零）。 |
| `sarif-path` | 生成的 SARIF 2.1.0 文件路径（未生成或禁用时为空）。 |
| `report-path` | 生成的门禁 JSON 报告路径（`.veriloop/reports/guardrail-latest.json`）。 |

---

## 5. 安全提示（Fork PR 与 GitHub Enterprise Server）

### Fork PR 安全边界
- **默认零密钥模式**（仅 `permissions: contents: read`，不设 `reviewer-cmd`，`upload-sarif: "false"`，`post-pr-comments: "false"`）可直接安全用于 `pull_request` 事件，包括不可信的外部 Fork PR。
- 如果开启 `reviewer-cmd`、`post-pr-comments: "true"` 或 `upload-sarif: "true"`，**切勿**在不可信 Fork PR 中通过 `pull_request_target` 暴露写权限 Token 或 LLM 密钥。
- 所有规则文件（`.veriloop/profile.yaml`、`architecture.yaml`、`dismissed.md`、`rules/patterns.yaml`、`patterns/`、`semgrep/`）均强制从**受信任的基线分支**读取，恶意 PR 无法通过改配置关闭门禁或注入命令。

### GitHub Enterprise Server（GHES）
`veriloop pr-comment` 会自动读取 `GITHUB_SERVER_URL` 与 `GITHUB_API_URL`，无需额外配置即可支持企业版 GitHub。

### 浅克隆兜底
建议在 `actions/checkout@v6` 中始终加上 `fetch-depth: 0`。即便不小心漏配，`action.yml` 也会自动尝试拉取 `origin/<base_ref>`（必要时自动执行 `--unshallow`），确保三点 `merge-base` 对比准确无误。
