# veriloop

[![CI](https://github.com/Run-0/veriloop/actions/workflows/ci.yml/badge.svg)](https://github.com/Run-0/veriloop/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Run-0/veriloop)](https://github.com/Run-0/veriloop/releases)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](./LICENSE)

[English](./README.md) | [简体中文](./README.zh-CN.md)

**给 AI 写代码加上硬核“安全护栏”。** `veriloop` 在你提交代码或提 PR 时，用确定性规则自动拦截 AI 常见的偷懒与越界行为——比如悄悄跳过测试、跨层破坏架构、私自加依赖、甚至顺手改掉 CI 和规则文件。

- **默认零 API Key**：核心检查全部在本地或 CI 里纯代码执行，秒级出结果、不花 Token。
- **不绑定工具**：同时支持 GitHub Actions、本地命令行，以及 Antigravity、Claude Code、Cursor、Windsurf、Codex CLI、Copilot、Gemini CLI。
- **极简起步**：默认 `lite` 模式只生成 3 个轻量文件，不用手写一行配置就能跑。

## 它能帮你拦住什么？

| AI 写代码时常见翻车现场 | `veriloop` 如何拦住它 |
| :--- | :--- |
| 测试跑不通，AI 顺手加个 `.skip` 或把测试删掉来“让 CI 变绿” | 直接报错拦截新增跳过标记和删测试文件，除非人工明确带上 `[test-update]` 标签 |
| 领域层代码直接 `import` 数据库或基础设施模块，越写越乱 | 自动校验模块依赖边界与循环依赖（支持 Python、TS/JS、Go、Java/Kotlin） |
| AI 悄悄修改 `.github/workflows/` 或在配置里给自己加豁免 | 禁止静默修改 CI 与策略文件，并且强制从基线分支读取规则，防“自己豁免自己” |
| 没打招呼就装了新依赖包，或一个需求改爆 30 个无关文件 | 自动标出 7 类包管理文件的新增依赖与超大改动范围 |
| 只改了后端接口 / SQL 字段，忘了同步改前端类型定义 | 发现跨层契约单端变动立即提醒（还可选配 Semgrep 规则与隔离 AI 评审） |

```mermaid
flowchart LR
    A["1. 项目规则<br/>(AGENTS.md + .veriloop/)"] --> B["2. AI 编写代码"]
    B --> C["3. 快速门禁检查<br/>(veriloop check / PR CI)"]
    C -->|"报错并给出修复指引"| B
    C -->|"通过"| D["4. 可选 AI 评审<br/>与规则沉淀"]
```

---

## 快速上手——按你的使用场景三选一

### 方式一：给 GitHub PR 自动把关（不用安装、零密钥）

在仓库里新建 `.github/workflows/veriloop.yml`：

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
          fetch-depth: 0 # 必须设为 0，用于与 PR 目标分支做精确比对

      - uses: Run-0/veriloop@v0 # 或锁定精确版本：Run-0/veriloop@v0.2.1
        with:
          mode: full
```

`veriloop` 在独立虚拟环境中运行，绝不会污染你现有 CI 任务里的 Python 环境或 `PATH`。
-> 想开启 SARIF 安全扫描、顺便跑测试套件或发 AI PR 评论？看 [GitHub Actions 使用指南](./docs/zh-CN/github-actions.md)。

---

### 方式二：在本地命令行跑检查（2 分钟上手）

```bash
# 1. 安装命令行工具（需要 Python 3.10+）
pipx install git+https://github.com/Run-0/veriloop.git
# （或使用 pip：pip install git+https://github.com/Run-0/veriloop.git）

# 2. 在你的项目根目录初始化（默认仅生成 3 个文件，零手写配置）
cd your-project
veriloop init

# 3. 几秒内检查当前代码改动
veriloop check --fast
```

检测到问题时，终端会直接给出可读的报错和修复方向：

```text
veriloop check (fast) | tier=standard | policy=base:main | changed=4 file(s)
------------------------------------------------------------------------
[FAIL   ] gate-1-architecture: 1 error(s), 0 warning(s).
  - [ERROR] arch:no-domain-to-infrastructure @ backend/domain/badge.py:8
      Module 'domain' must not import from 'infrastructure'.
[FAIL   ] gate-2-integrity: 2 error(s), 0 warning(s).
  - [ERROR] integrity:protected-path-edit @ .veriloop/dismissed.md:1
  - [ERROR] integrity:forbidden-skip-marker @ tests/test_badge.py:16
[WARN   ] gate-4-contract: Monitored 1 contract group(s): 1 triggered.
------------------------------------------------------------------------
Result: 3 error(s), 1 warning(s) | exit_code=1
```

想先在一个安全沙盒里体验拦截 6 个真实 Bug 的效果？

```bash
python examples/fullstack-demo/setup_demo.py --target /tmp/veriloop-demo
cd /tmp/veriloop-demo && veriloop check --fast --base main
```

-> 完整安装、日常使用与排错： [快速上手指南](./docs/zh-CN/getting-started.md) | [1 分钟全栈演练 Demo](./examples/fullstack-demo/README.zh-CN.md)

---

### 方式三：搭配你的 AI 编程工具使用

想开启完整架构边界、项目规则库、`CLAUDE.md` 和本地 `pre-push` 检查？随时无损升级（绝不覆盖你写好的规则）：

```bash
veriloop init --tier standard --with-claude --with-hook
```

- **Antigravity / Claude Code**：将本仓库作为插件挂载后，可直接调用内置斜杠技能（`/aicr` 隔离评审、`/solo-signoff` 终审简报、`/evolve` 踩坑沉淀、`/doc-garden` 规则体检）。
- **Cursor / Windsurf / Codex CLI / Copilot / Gemini CLI**：AI 会自动读取根目录生成的 `AGENTS.md`，在交付代码前主动跑 `veriloop check --fast`。
- **异构跨模型复审（可选）**：用 `veriloop bundle` + `veriloop review --reviewer-cmd ...` 让另一个只读模型审查主模型写的代码，减少“自己审自己”的盲区。

-> 各 AI 工具详细接入步骤： [AI 编程工具接入指南](./docs/zh-CN/ai-agents.md)

---

## 文档导航

| 文档 | 内容说明 |
| :--- | :--- |
| [快速上手与日常流程](./docs/zh-CN/getting-started.md) | 安装、`lite` -> `standard` -> `team` 升级路径、日常怎么跑、Demo 与常见报错排查 |
| [GitHub Actions 接入指南](./docs/zh-CN/github-actions.md) | 零密钥模板、SARIF 扫描、AI PR 评论、完整输入/输出参数表、Fork PR 与企业版说明 |
| [AI 编程工具接入指南](./docs/zh-CN/ai-agents.md) | Claude Code / Antigravity / Cursor / Codex 配置、内置 Skills 用法与跨模型评审 |
| [5 维门禁、配置与 CLI 速查](./docs/zh-CN/configuration-and-gates.md) | 5 道门禁大白话详解、`profile.yaml` 与 `architecture.yaml` 配置示例、命令行速查表 |
| [架构与安全总览](./docs/zh-CN/architecture.md) | 5 层代码架构、6 项安全与闭环设计原理、多语言适配器说明 |

### 社区与项目文档

- [1 分钟全栈演练 Demo](./examples/fullstack-demo/README.zh-CN.md) — 一键拉起含 6 个植入问题的沙盒仓库
- [贡献指南](./CONTRIBUTING.zh-CN.md) — 本地开发环境、工程规范、扩展语言适配器
- [安全策略](./SECURITY.zh-CN.md) — 威胁模型、基线策略保护原理与漏洞上报
- [变更日志 (Changelog)](./CHANGELOG.md) — 版本发布记录（英文）

## 许可证

[MIT](./LICENSE)
