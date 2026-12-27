# veriloop

> **Verify + Loop**：面向 **AI Agent 驱动开发** 的开源工具无关工程质量闭环套件——将「自进化项目规则库 → 5 维确定性架构门禁 → 隔离多 Agent 交叉评审（`aicr`）→ 风险分级终审与经验回流」串成持续复利的工程飞轮。

[English](./README.md) | [简体中文](./README.zh-CN.md)

```mermaid
flowchart LR
    R["1. 自进化规则库<br/>(AGENTS.md + .veriloop/)"] --> DEV["AI 编码"]
    DEV --> G["2. 5 维确定性门禁<br/>(veriloop check --fast)"]
    G -->|"ERROR + 修复指引"| DEV
    G -->|"通过 / Warning"| B["3. 隔离多 Agent 评审<br/>(bundle -> Map -> prefilter -> aicr-judge)"]
    B --> S["4. 风险分级终审<br/>(低风险直通 / Fix / Dismiss / Evolve / Promote)"]
    S -->|"4 -> 1 踩坑与 ADR"| R
    S -->|"4 -> 3 Semgrep 与架构硬规则"| G
```

## 30 秒快速上手

```bash
pipx install veriloop           # 或：pip install veriloop
veriloop init                   # 默认 lite 档（仅 3 个文件，零手写配置）
veriloop check --fast           # 运行确定性快检门禁（<10s）
```

随时无损原地升级到完整闭环（绝不覆盖已有规则）：

```bash
veriloop init --tier standard --with-claude --with-hook
```

## 支持的宿主与 CI 工具矩阵

| 宿主 / 环境 | 接入方式 |
| :--- | :--- |
| **Antigravity** | 根目录 `plugin.json` + 跨平台 `hooks.json`（`veriloop hook`）+ `rules/AGENTS.md` + `skills/` + `agents/` |
| **Claude Code** | `.claude-plugin/plugin.json` + `CLAUDE.md` 指针（`veriloop init --with-claude`），复用同一套 `skills/` 与 `agents/` |
| **Codex CLI / Cursor / Windsurf / Copilot / Gemini CLI** | 统一读取 `AGENTS.md` + 开放 `SKILL.md` 规范技能 + 独立 `veriloop` CLI |
| **GitHub Actions（零密钥默认模式）** | `uses: veriloop-dev/veriloop@v0.1.0`（`action.yml`，默认零密钥确定性门禁，按需开启 AI 评审） |

## 三档渐进复杂度

| 档位 | 文件体量 | 开启能力 |
| :--- | :--- | :--- |
| **`lite`** *(默认)* | `AGENTS.md`、`.veriloop/profile.yaml`、`.veriloop/dismissed.md` | Gate 2（保护路径 + 智能防偷懒测试）、Gate 3（爆炸半径 + 7 类包管理新增依赖 + 纯格式噪音）、单步隔离快审；未配置门禁优雅 `skipped` |
| **`standard`** | 原地补充 `arch/`、`rules/`、`adr/`、`pitfalls/`、`semgrep/` | 完整 5 维门禁（Python AST / TS-JS / Go / Java-Kotlin / Semgrep）、跨层契约单端变动探测、Map-Reduce `/aicr` + `aicr-spec-auditor` + 独立只读裁判 `aicr-judge`、`/solo-signoff`、`/evolve`、`/doc-garden` |
| **`team`** | 补充 `.github/CODEOWNERS` 路由与规则目录治理 | 门禁与 PR 报告自动附带 `CODEOWNERS` `@Owner` 归属与规则目录变更告警 |

## 六项架构安全加固

1. **`SEC-1` 基线分支策略读取**：`.veriloop/dismissed.md`、`_index.yaml`、`architecture.yaml` 纳入 `hard_deny_silent_edit` 且**无 CLI 绕过参数**；Diff/PR 模式下强制经 `git show <base>:...` 读取基线策略，彻底封死同 Diff 偷偷自加豁免。
2. **`ISO-2` 隔离打包与独立反向证伪**：`veriloop bundle` 自动附带跨层对端源码上下文；`veriloop synthesize --stage prefilter` 先确定性校验真实文件/行号、去重、按 Base 豁免过滤，再交由不继承编码历史的独立只读裁判 `aicr-judge`（或异构 `--reviewer-cmd`）反向证伪。
3. **`SPEC-3` 需求一致性核对**：支持 `--spec <file>` 与 PR 描述，由 `aicr-spec-auditor` 专查需求遗漏、边界错误与假实现。
4. **`RUN-4` 智能防偷懒测试 + 运行时信号**：硬阻断新增 `.skip` / 删测试文件（`ERROR`），区分参数化测试重构与断言弱化（`WARNING`），并支持 `--test-cmd` 记录测试结果。
5. **`ADP-5` 高可靠语言适配器**：内置 Python 原生 `ast`、TS/JS（`dependency-cruiser` 桥接 + `tsconfig.json` 静态降级）、Go `go list -json ./...`、Java/Kotlin 静态扫描（配 ArchUnit JVM 构建测试模板）。
6. **`LOOP-6` 自动修复熔断与增量复审**：`max_auto_fix_retries: 3` 防止修复死循环，通过 `.veriloop/reports/review-state.json` 支持 `--incremental` 增量复审并自动核销已修复旧评论（PR 发布内置 Diff Hunk 校验，彻底防 HTTP 422）。

## 1 分钟全栈演练 Demo

一键拉起包含 6 类真实植入雷（跨层长度截断、反向架构 import、`@pytest.mark.skip`、`SEC-1` 篡改 `dismissed.md`、需求遗漏、误报诱饵）的独立 Git 演练仓：

```bash
python examples/fullstack-demo/setup_demo.py --target /tmp/veriloop-demo
cd /tmp/veriloop-demo
veriloop check --fast --base main
veriloop bundle --base main --spec spec.md
```

## 可选异构跨模型只读评审

用“模型 A 写代码 + 模型 B 审代码”彻底消除单模型偏见：

```bash
veriloop bundle --base main --spec spec.md --out .veriloop/reports/review-bundle.json
veriloop review \
  --bundle .veriloop/reports/review-bundle.json \
  --reviewer-cmd "codex exec --sandbox read-only -" \
  --md .veriloop/reports/aicr-latest.md \
  --sarif .veriloop/reports/aicr-latest.sarif
```

## 文档导航

- [定稿执行规范](./docs/EXECUTION-SPEC.md)
- [模块化设计文档 (`00..04`)](./docs/design/00-architecture-overview.md)
- [贡献指南](./CONTRIBUTING.md)
- [安全边界说明](./SECURITY.md)
- [变更日志](./CHANGELOG.md)

## 许可证

[MIT](./LICENSE)
