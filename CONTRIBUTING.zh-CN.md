# 贡献指南（Contributing）

[English](./CONTRIBUTING.md) | [简体中文](./CONTRIBUTING.zh-CN.md) | [← 返回首页](./README.zh-CN.md)

感谢你参与共建 `veriloop`！本文介绍本地开发环境搭建、工程规范、门禁回归样本规则，以及如何扩展新的语言适配器。

---

## 1. 本地开发环境搭建

```bash
git clone https://github.com/Run-0/veriloop.git
cd veriloop
python -m venv .venv

# macOS / Linux：
source .venv/bin/activate
# Windows PowerShell：
# .venv\Scripts\Activate.ps1

pip install -e ".[dev]"
pytest -v
veriloop check --full --base HEAD
```

---

## 2. 工程规范

- **跨平台与 Python 版本兼容**：全面支持 Python `>=3.10` 及 Windows / macOS / Linux（统一使用 `pathlib`、显式指定 `encoding="utf-8"`、避免依赖 Unix 专属 Shell 命令）。
- **极简运行期依赖**：保持 `PyYAML >= 6.0` 为唯一运行期第三方依赖；保持 `src/veriloop/constants.py` 与 `src/veriloop/hooks_cmd.py` 100% 纯标准库（`<100ms` 启动、异常优雅放行）。
- **禁止硬编码本机路径**：严禁提交任何个人绝对路径（如 `E:\...`、`/Users/...` 等）。
- **规范化提交信息**：采用 Conventional Commits 前缀（`feat:`、`fix:`、`docs:`、`refactor:`、`test:`、`chore:`）。
- **受保护路径授权标签**：修改 `.veriloop/profile.yaml`、`.veriloop/arch/architecture.yaml`、`.github/workflows/**` 等受保护文件时，Commit 信息需包含 `[arch-change]` 或 `[guardrail-update]`（或为 PR 添加对应标签）。
- **绝不弱化测试**：禁止通过跳过或削弱已有断言来让 CI 通过。
- **Gate 2 / Gate 3 样本先行规范**：修复 Gate 2（防偷懒测试）或 Gate 3（依赖清单解析）的误报/漏报前，务必先往 [`tests/fixtures/`](./tests/fixtures/README.zh-CN.md) 补充最小失败回归样本对。

---

## 3. 扩展新的 `LanguageAdapter`（语言适配器）

1. 在 `src/veriloop/adapters/<lang>.py` 中实现 `src/veriloop/adapters/base.py` 定义的 `LanguageAdapter` 协议：
   - `name: str`
   - `extensions: tuple[str, ...]`
   - `supports(self, files: list[str]) -> bool`
   - `extract_imports(self, repo_root: Path, target_files: list[str], all_repo_files: list[str]) -> AdapterScanResult`
2. 优先使用语言原生 AST 或官方工具链输出（`mode="ast"` 或 `mode="tool"`）；如提供静态正则降级方案，需标注 `mode="fallback"` 并在 `AdapterScanResult.notes` 中写清边界限制。严禁执行未受信任目标仓库目录中的二进制文件（如 `node_modules/.bin/`）。
3. 在 `src/veriloop/adapters/__init__.py` 的 `get_registered_adapters()` 中注册适配器（外部插件可调用 `register_adapter()`）。
4. 补充单元测试，覆盖正常 import、反向违规以及缺失外部工具链时的优雅降级/跳过。

---

## 4. 添加自定义 Semgrep 硬规则

在 `.veriloop/semgrep/*.yaml` 中放置项目专属确定性规则，建议每条规则包含：
- 清晰的 `id`、`severity`（`ERROR` 或 `WARNING`）以及可直接指导开发者/AI 修复代码的 `message`。
- 安全且可机械替换时，可附带 `fix:` 自动修复模板。

想先了解代码库的 5 层架构划分，请阅读 [架构与安全总览](./docs/zh-CN/architecture.md)。
