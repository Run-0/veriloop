# 架构与安全设计总览

[English](../en/architecture.md) | [简体中文](./architecture.md) | [← 返回首页](../../README.zh-CN.md)

本文面向想了解 `veriloop` 内部架构、安全防线以及准备参与二次开发的读者，简要梳理 5 层模块结构、6 项核心加固机制与关键设计取舍。

---

## 1. 严格单向的 5 层代码架构

`veriloop` 自身每次提交都会用 Gate 1 狗粮自检（规则见 `.veriloop/arch/architecture.yaml`），依赖严格单向流动、禁止逆向引用：

```mermaid
flowchart LR
    CORE["core<br/>constants, config, context,<br/>git_utils, sarif, hooks_cmd"] --> ADP["adapters<br/>python_ast, js_ts,<br/>go_list, java_kotlin"]
    CORE --> GATES["gates<br/>gate1..gate5, runner"]
    ADP --> GATES
    CORE --> REV["review<br/>bundler, synthesizer,<br/>cross_model, pr_commenter"]
    GATES --> REV
    CORE --> CLI["cli / init_cmd"]
    ADP --> CLI
    GATES --> CLI
    REV --> CLI
```

- **`core`**：共享核心原语（`constants.py`、`config.py`、`context.py`、`git_utils.py`、`sarif.py`、`hooks_cmd.py`）。其中 `constants.py` 与 `hooks_cmd.py` 严格保持**纯 Python 标准库实现**（零 `PyYAML` 导入），确保 Antigravity 钩子异常时优雅放行，在 POSIX / 热缓存环境下 `<100ms` 响应（Windows 冷启动因 CPython 与启动器开销约为 `150–650ms`），同时 `pre-tool-use` 会以纯标准库解析项目 `.veriloop/arch/architecture.yaml` 中的 `hard_deny_silent_edit` 与 `append_only_paths`。
- **`adapters`**：可插拔 `LanguageAdapter` 协议（`src/veriloop/adapters/base.py`），支持 Monorepo 自动发现并按语言提取跨模块与模块内文件 import 依赖图。
- **`gates`**：5 维确定性门禁引擎（`gate1_arch` 模块边界及跨模块/模块内文件循环依赖检测、`gate2_integrity` 受保护路径 + `append_only_paths` + 测试完整性、`gate3_scope` 爆炸半径 + 新增依赖 + 可选 `file_size_ratchet`、`gate4_contract` 跨层契约漂移，以及整合内置模式规则引擎 `pattern_engine.py` 与可选 Semgrep 扩展 `gate5_semgrep.py` 的 `gate-5-rules`），外加 `runner.py` 调度器（含测试命令进程树超时保护与 JSON/SARIF 输出）。
- **`review`**：隔离打包器（`bundler.py`）、两段式确定性预过滤与渲染器（`synthesizer.py`）、跨模型只读 CLI 调度器（`cross_model.py`）和幂等 PR 评论发布器（`pr_commenter.py`）。
- **`cli` / `init_cmd`**：薄命令行分发、跨平台 UTF-8 标准输出适配与无损脚手架初始化。

**运行期依赖克制**：整个工具运行期仅依赖 `PyYAML >= 6.0` 一个第三方库，原生支持 Python `>= 3.10` 与 Linux / macOS / Windows。

---

## 2. 六项核心工程安全加固

| 代号 | 机制名称 | 解决的核心隐患 |
| :--- | :--- | :--- |
| **`SEC-1`** | **基线分支策略读取** | 防止 AI Agent 或外部恶意 PR 通过编辑 `.veriloop/profile.yaml`、`dismissed.md`、`architecture.yaml`、`rules/patterns.yaml`、`patterns/`、`semgrep/` 或 `.github/workflows/` 来“自己给自己开豁免”（配合 Gate 2 `append_only_paths` 只增不改保护，以及 `gate-5-rules` 中 `preset:secrets` 默认禁用行内 `veriloop-allow` 豁免）。策略、踩坑、ADR、内置模式规则与可选 Semgrep 规则强制经由 Git（`git show` / `git ls-tree`）从受信任 `<base>` 分支读取，且不提供 CLI 绕过开关。 |
| **`ISO-2`** | **隔离上下文与独立反向证伪** | 消除“同模型自己审自己”的确认偏见与 Prompt 注入风险。`veriloop bundle` 打包干净的隔离上下文（自动附带未改动的跨层对端源码）；`synthesizer.py` 确定性核验真实文件/行号、封堵路径穿越（`.resolve()` + `is_relative_to()`）、去重并按基线 `dismissed.md` 过滤；再由独立只读裁判 `aicr-judge` 专门尝试反驳误报。跨模型 CLI 强制 `shell=False` 且只加载包内受信任 Prompt。 |
| **`SPEC-3`** | **需求规格一致性核对** | 传入 `--spec <file>`（或 PR 描述）后，`aicr-spec-auditor` 会重点核查需求遗漏、异常分支错误与假实现/桩代码，而不只看代码风格。 |
| **`RUN-4`** | **智能防偷懒测试 + 运行时信号** | 硬阻断有效代码中的新增 `.skip` 标记（自动过滤注释与字符串）和未经授权的删测试文件（`ERROR`），标出断言弱化（`WARNING`），并用带进程树清理的超时机制执行 `--test-cmd`。 |
| **`ADP-5`** | **高可靠 Monorepo 多语言适配器** | 自动发现多服务 Python 项目根（按项目根隔离防同名包冲突）、多模块 `go.mod` 目录与最近祖先 `tsconfig.json`（支持 `extends` 继承）/ `tsconfig.app.json` / `jsconfig.json` / `vite.config.*` 别名（含 `.vue`/`.svelte` `<script>` 行号保真提取），零执行 JS，绝不运行仓库 `node_modules/.bin/` 二进制文件，为跨模块边界校验与模块内文件循环依赖检测提供精准依赖图。 |
| **`LOOP-6`** | **自动修复熔断与增量复审** | 在 `.veriloop/reports/review-state.json` 中限制自动修复重试上限（`max_auto_fix_retries: 3`），支持基于 `last_reviewed_sha` 的 `--incremental` 增量复审，发布 PR 行内评论前强制校验 Diff Hunk 彻底防止 GitHub HTTP 422。 |

---

## 3. 关键设计取舍

- **先确定性、后 AI**：凡是程序能 100% 确定判断的（模块边界、跨模块与模块内文件循环依赖、跳过测试、受保护路径与 `append_only_paths`、`file_size_ratchet`、新增依赖、`gate-5-rules` 内置模式规则与可选 Semgrep），都在本地/CI 零 Token 秒级解决；AI 评审默认关闭、按需开启，只聚焦静态规则难以判断的逻辑缺陷与跨层语义漂移。
- **三点 `merge-base` Diff 语义**：通过 `git merge-base <base> HEAD` 计算差异，避免队友合入主干的新提交在你的 PR 里被误报成“反向删除”，同时 `SEC-1` 策略读取仍始终取最新 `<base>` 分支。
- **零污染 GitHub Action**：`action.yml` 通过 `actions/setup-python@v6`（`update-environment: false`）在 `${RUNNER_TEMP}/veriloop-venv` 中独立安装，避开 PEP 668 冲突，不触碰调用方 Python 环境。

---

## 4. 历史深度设计归档（维护者参考）

项目早期立项阶段沉淀的完整 RFC 级设计规范与分阶段契约保留如下，供深度维护者查阅：
- [开源通用版执行规范（历史定稿契约）](../EXECUTION-SPEC.md)
- [模块化深度设计文档 `00..04`](../design/00-architecture-overview.md)

如需参与代码贡献、了解回归样本库规范或新增语言适配器，请阅读 [贡献指南](../../CONTRIBUTING.zh-CN.md) 与 [安全策略](../../SECURITY.zh-CN.md)。
