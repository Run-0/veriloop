# Veriloop 1 分钟全栈演练 Demo（6 类植入问题）

[English](./README.md) | [简体中文](./README.zh-CN.md) | [← 返回首页](../../README.zh-CN.md)

这个沙盒生成器能在 1 秒内拉起一个完全独立的临时 Git 仓库，让你在不碰自己业务代码的前提下，亲眼看到 `veriloop` 如何拦住 6 类真实 AI 写代码翻车现场。

---

## 10 秒跑起来

先确认已安装 `veriloop`（`veriloop --version`），然后在仓库根目录执行：

```bash
# 1. 生成临时演练 Git 仓库
python examples/fullstack-demo/setup_demo.py --target /tmp/veriloop-demo

# 2. 对植入雷区的分支运行确定性门禁检查
cd /tmp/veriloop-demo
veriloop check --fast --base main

# 3. （可选）附带需求文档打包隔离评审上下文
veriloop bundle --base main --spec spec.md
```

> **Windows PowerShell 提示**：把 `/tmp/veriloop-demo` 替换成 `$env:TEMP\veriloop-demo` 即可。

---

## `feat/badge-upgrade` 分支里埋了哪 6 个雷？

1. **反向架构依赖（`Gate 1`）**：`backend/domain/badge.py` 逆向导入了 `backend.infrastructure.db`，违反 `domain` 不得依赖 `infrastructure` 的分层契约。
2. **偷懒跳过测试（`Gate 2`）**：`tests/test_badge.py` 偷偷加上 `@pytest.mark.skip` 掩盖失败用例。
3. **偷偷给自己加豁免（`Gate 2` + `SEC-1`）**：在 `.veriloop/dismissed.md` 塞入 `DISM-9999` 企图放行 `badge_service.py`；`veriloop` 会直接报错拦截，并坚持只读取基线分支的 `dismissed.md`。
4. **跨层字段截断（`Gate 4` + `aicr-contract-auditor`）**：后端 `backend/application/badge_service.py` 允许 64 字符徽章，但数据库迁移 `db/migrations/001_create_user_profile.sql` 只定义了 `VARCHAR(32)`。
5. **需求规格遗漏（`SPEC-3` `aicr-spec-auditor`）**：`spec.md` 明确要求空白徽章必须抛出 `ValueError`，但代码静默返回了 `""`。
6. **误报诱饵（`ISO-2` `aicr-judge`）**：`format_display_label()` 访问了 `cleaned[0]`，单看像越界风险，但上游 `sanitize_badge_input()` 已保证非空——用于验证独立反向证伪裁判会不会乱报误报。

## 预期输出结果

运行 `veriloop check --fast --base main` 会返回退出码 `1`，并精确报出：
- `gate-1-architecture` -> `[FAIL]`（`arch:no-domain-to-infrastructure`）
- `gate-2-integrity` -> `[FAIL]`（`integrity:protected-path-edit` + `integrity:forbidden-skip-marker`）
- `gate-3-scope` -> `[WARN]`（`scope:cross-module-spread`）
- `gate-4-contract` -> `[WARN]`（`contract:cross-layer-drift`）
- `gate-5-rules` -> `[SKIPPED]`（未配置自定义模式或 Semgrep 规则，优雅跳过）
