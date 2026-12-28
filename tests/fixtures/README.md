# Veriloop Gate Regression Fixtures

[English](./README.md) | [简体中文](./README.zh-CN.md) | [← Back to Contributing](../../CONTRIBUTING.md)

This directory holds minimal positive and negative regression samples for deterministic guardrail rules (`Gate 2` test integrity and `Gate 3` dependency manifest parsing).

## Contributor Rule

Whenever fixing a false positive or false negative in Gate 2 or Gate 3:
1. Add a minimal failing sample pair to `gate2_samples.json` or `gate3_manifests.json` first.
2. Verify the new fixture reproduces the bug under `pytest tests/test_architecture_and_fixtures.py`.
3. Implement the fix and confirm the full fixture suite passes.
