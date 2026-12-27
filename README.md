# veriloop

A tool-agnostic engineering quality closed-loop for **AI-agent driven development** — combining **self-evolving project rules**, **isolated multi-agent code review (`aicr`)**, **5-gate deterministic guardrails**, and **risk-tiered sign-off**.

> **Status**: Active Phase 0–1 development. See [docs/EXECUTION-SPEC.md](./docs/EXECUTION-SPEC.md) for the authoritative contract and [docs/design/](./docs/design/00-architecture-overview.md) for module specifications.

## Quickstart

```bash
pip install -e .
veriloop --version
```

## Architecture & Design Docs

- [docs/EXECUTION-SPEC.md](./docs/EXECUTION-SPEC.md) — Authoritative open-source execution specification
- [docs/design/00-architecture-overview.md](./docs/design/00-architecture-overview.md) — Top-level architecture & tier model (`lite` / `standard` / `team`)
- [docs/design/01-rules-and-evolution.md](./docs/design/01-rules-and-evolution.md) — Self-evolving rule library & `/doc-garden`
- [docs/design/02-aicr-skill-spec.md](./docs/design/02-aicr-skill-spec.md) — Isolated multi-agent `aicr` review & `aicr-judge` adversarial falsification
- [docs/design/03-ci-guardrails-spec.md](./docs/design/03-ci-guardrails-spec.md) — 5-gate deterministic guardrail CLI & language adapters
- [docs/design/04-signoff-and-closed-loop.md](./docs/design/04-signoff-and-closed-loop.md) — Risk-tiered sign-off, circuit breaker & cross-platform hooks
