# 快速上手与日常使用流程

[English](../en/getting-started.md) | [简体中文](./getting-started.md) | [← 返回首页](../../README.zh-CN.md)

本指南带你 5 分钟在本地跑通 `veriloop`，说明 `lite` / `standard` / `team` 三档如何按需升级，并列出最常见的报错排查方法。

---

## 1. 安装 `veriloop`

环境要求：**Python 3.10+** 与 **Git**（支持 Windows、macOS、Linux）。

```bash
# 推荐：使用 pipx 独立全局安装命令行工具
pipx install git+https://github.com/Run-0/veriloop.git

# 或者：直接用 pip 安装到当前 Python 环境
pip install git+https://github.com/Run-0/veriloop.git
```

确认安装成功：

```bash
veriloop --version
```

> 如果你只想在 GitHub PR 里自动把关、不想在本地装任何工具，可以直接看 [GitHub Actions 接入指南](./github-actions.md)。

---

## 2. 初始化项目（`veriloop init`）

进入你的 Git 仓库根目录，运行：

```bash
cd your-project
veriloop init
```

默认使用最轻量的 **`lite`** 档，只生成 **3 个小文件**，不用手写任何配置：

- `AGENTS.md` — 简明规则入口，告诉 AI 编程工具在本仓库怎么配合门禁工作
- `.veriloop/profile.yaml` — 档位、基线分支和可选评审参数
- `.veriloop/dismissed.md` — 已人工确认的误报/豁免台账（避免重复告警）

### 按需无损升级到 `standard` / `team`

随时可以原地升级。**`veriloop init` 绝不会覆盖你已经改过的文件**（除非显式加 `--force`）。

| 档位 | 命令 | 新增内容 | 适用场景 |
| :--- | :--- | :--- | :--- |
| **`lite`** *(默认)* | `veriloop init` | `AGENTS.md`、`profile.yaml`、`dismissed.md` | 30 秒尝鲜；自动拦跳过测试、静默改 CI/规则、新增依赖与超大改动 |
| **`standard`** | `veriloop init --tier standard` | `.veriloop/arch/architecture.yaml`、`rules/`、`adr/`、`pitfalls/`、`semgrep/` | 开启完整 5 维门禁（模块边界、跨层契约提醒、自定义 Semgrep）与 AI 评审闭环 |
| **`team`** | `veriloop init --tier team` | 接入 `.github/CODEOWNERS` 归属路由与规则目录治理 | 多人协作仓库，自动在报告中标出 `@Owner` |

常用附加参数一次配齐：

```bash
veriloop init --tier standard --with-claude --with-hook --with-ci
```

- `--with-claude` — 生成精简的 `CLAUDE.md`，引导 Claude Code 读取 `AGENTS.md`
- `--with-hook` — 安装 `.git/hooks/pre-push`，每次推送前自动跑 `veriloop check --fast`
- `--with-ci` — 生成 `.github/workflows/veriloop.yml`

---

## 3. 每天怎么用？

### 第一步：照常让 AI（或自己）写代码

完全不改变你的开发习惯。支持 `AGENTS.md` 的 AI 工具（Cursor、Claude Code、Antigravity、Codex CLI 等）会自动读取项目规则。

### 第二步：提交前跑一次快速检查

```bash
veriloop check --fast
```

- 几秒内扫描你相对基线分支（默认 `main`）改动过的文件。
- 每道门禁会清晰标出 `PASS`、`WARN`、`FAIL` 或 `SKIPPED`（未配置的门禁会优雅跳过，不会误报卡住你）。
- 每条 `ERROR` 都带具体修复提示，直接把报错贴给 AI 或自己照着改即可。

想顺便跑测试套件并把结果记入报告？

```bash
veriloop check --fast --test-cmd "pytest -q"
```

想在提 PR 前做全仓扫描？

```bash
veriloop check --full --base main
```

### 第三步：修复报错，或显式放行合理的规则/测试改动

如果你**确实是人工有意**修改 CI 流程、`.veriloop/` 规则，或删除一个已废弃的测试文件，只要在 Commit 信息（或 PR 标题/标签）里加上对应意图标签即可合法放行：

- 修改 `.veriloop/` 策略或 `.github/workflows/**`：在 Commit 信息带上 `[arch-change]` 或 `[guardrail-update]`（或给 PR 打上 `arch-change` / `guardrail-update` 标签）。
- 主动删除废弃测试文件：在 Commit 信息带上 `[test-update]`（或给 PR 打上 `test-update` 标签）。

> 每道门禁的详细规则和阈值调优方法，见 [5 维门禁、配置与 CLI 速查](./configuration-and-gates.md)。

---

## 4. 先用 1 分钟沙盒 Demo 体验

不想先动自己的业务仓库？直接运行内置 Demo 生成器，一键拉起一个包含 6 个真实植入 Bug 的隔离仓库：

```bash
python examples/fullstack-demo/setup_demo.py --target /tmp/veriloop-demo
cd /tmp/veriloop-demo
veriloop check --fast --base main
```

它会现场示范如何拦住反向架构依赖、`@pytest.mark.skip`、偷偷篡改 `dismissed.md`、SQL 与后端字段长度不一致等问题。详细说明见 [1 分钟全栈演练 Demo](../../examples/fullstack-demo/README.zh-CN.md)。

---

## 5. 常见问题排查

### 报错 `Error: Base ref 'main' does not exist...`
说明你的默认分支不是 `main`（比如叫 `master`），或者当前是浅克隆仓库：
- 显式指定真实基线分支：`veriloop check --fast --base master`（或在 `.veriloop/profile.yaml` 中修改 `base_branch`）。
- CI 环境中请确保 `actions/checkout@v6` 配置了 `fetch-depth: 0`，或手动执行 `git fetch origin main`。

### 本地刚改了 `.veriloop/profile.yaml` 或 `.github/workflows/` 就被 Gate 2 拦住了
这是故意设计的保护机制（`SEC-1`）：未提交的工作区改动永远不允许绕过受保护路径检查，防止 AI 悄悄削弱规则。人工确认无误后，在 Commit 信息里加上 `[guardrail-update]` 或 `[arch-change]` 提交后再运行 `veriloop check` 即可通过。

### 输出里看到 `gate-1-architecture` 或 `gate-5-rules` 显示 `SKIPPED`
完全正常。在 `lite` 档或尚未配置 `.veriloop/arch/architecture.yaml`、`.veriloop/rules/patterns.yaml` / `.veriloop/patterns/*.yaml` 或 `.veriloop/semgrep/*.yaml` 时，对应门禁会自动跳过，不会拖累你的构建。

### `--test-cmd` 超时（退出码 `124`）
为防止测试进程卡死，`--test-cmd` 默认超时时间为 `600` 秒（超时会自动清理整个子进程树）。可通过 `--test-timeout 1200`、环境变量 `VERILOOP_TEST_TIMEOUT=1200` 或 `.veriloop/profile.yaml` 中的 `loop.test_cmd_timeout_sec` 调整。

---

## 下一步

- 给 GitHub PR 自动加门禁 -> [GitHub Actions 接入指南](./github-actions.md)
- 对接 Claude Code / Antigravity / Cursor / Codex -> [AI 编程工具接入指南](./ai-agents.md)
- 自定义模块边界、阈值与命令行参数 -> [5 维门禁、配置与 CLI 速查](./configuration-and-gates.md)
