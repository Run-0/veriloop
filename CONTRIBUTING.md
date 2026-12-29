# Contributing to `veriloop`

[English](./CONTRIBUTING.md) | [简体中文](./CONTRIBUTING.zh-CN.md) | [← Back to README](./README.md)

Thank you for helping improve `veriloop`! This guide covers local setup, engineering standards, regression fixtures, and adding new language adapters.

---

## 1. Local Development Setup

```bash
git clone https://github.com/Run-0/veriloop.git
cd veriloop
python -m venv .venv

# macOS / Linux:
source .venv/bin/activate
# Windows PowerShell:
# .venv\Scripts\Activate.ps1

pip install -e ".[dev]"
pytest -v
veriloop check --full --base HEAD
```

---

## 2. Engineering Standards

- **Python compatibility**: Support Python `>=3.10` across Windows, macOS, and Linux (`pathlib`, explicit `encoding="utf-8"`, no Unix-only shell commands).
- **Minimal runtime dependencies**: Keep `PyYAML >= 6.0` as the sole runtime dependency. Keep `src/veriloop/constants.py` and `src/veriloop/hooks_cmd.py` strictly stdlib-only (`<100ms` startup, fail-open).
- **No hardcoded local paths**: Never commit personal paths (`E:\...`, `/Users/...`, etc.).
- **Conventional Commits**: Use `feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:` prefixes.
- **Protected policy/CI changes**: Commits touching `.veriloop/profile.yaml`, `.veriloop/arch/architecture.yaml`, `.github/workflows/**`, etc. must include `[arch-change]` or `[guardrail-update]` in the commit message (or the matching PR label).
- **Zero weakened tests**: Never skip or weaken existing assertions to make CI green.
- **Fixture-first rule for Gate 2 & Gate 3**: Before fixing a false positive or false negative in Gate 2 (test integrity) or Gate 3 (dependency manifest parsing), add a minimal failing sample pair to [`tests/fixtures/`](./tests/fixtures/README.md) first.

---

## 3. Adding a New `LanguageAdapter`

1. Create `src/veriloop/adapters/<lang>.py` implementing the `LanguageAdapter` protocol in `src/veriloop/adapters/base.py`:
   - `name: str`
   - `extensions: tuple[str, ...]`
   - `supports(self, files: list[str]) -> bool`
   - `extract_imports(self, repo_root: Path, target_files: list[str], all_repo_files: list[str]) -> AdapterScanResult`
2. Prefer native AST or official toolchain output (`mode="ast"` or `mode="tool"`). If shipping a static fallback, set `mode="fallback"` and document its limitations in `AdapterScanResult.notes`. Never execute binaries from untrusted target repository directories (such as `node_modules/.bin/`).
3. Register the adapter in `get_registered_adapters()` in `src/veriloop/adapters/__init__.py` (or call `register_adapter()` for external plugins).
4. Add unit tests covering positive imports, negative cases, and graceful skipping when optional toolchains are absent.

---

## 4. Adding Promoted Semgrep Rules

Place project-specific deterministic rules under `.veriloop/semgrep/*.yaml`. Each rule should include:
- Clear `id`, `severity` (`ERROR` or `WARNING`), and actionable `message` explaining how a developer or AI agent should fix the code.
- Optional `fix:` snippet when safe and mechanical.

For an overview of the 5-layer codebase structure, see [Architecture & Security Overview](./docs/en/architecture.md).
