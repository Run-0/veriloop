# Veriloop 门禁回归样本库

[English](./README.md) | [简体中文](./README.zh-CN.md) | [← 返回贡献指南](../../CONTRIBUTING.zh-CN.md)

本目录存放确定性门禁规则（`Gate 2` 防偷懒测试与 `Gate 3` 依赖清单解析）的最小正/反例回归测试样本。

## 贡献者约定

每当修复 Gate 2 或 Gate 3 的误报（false positive）或漏报（false negative）时：
1. 先向 `gate2_samples.json` 或 `gate3_manifests.json` 添加一组最小复现样本对。
2. 运行 `pytest tests/test_architecture_and_fixtures.py`，确认新样本能够稳定复现该问题。
3. 实现修复，并确认完整回归样本集全部通过。
