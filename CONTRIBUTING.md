# Contributing to `veriloop`

Thank you for helping improve `veriloop`!

## Local Development Setup

```bash
git clone https://github.com/veriloop-dev/veriloop.git
cd veriloop
python -m venv .venv
# Activate .venv, then:
pip install -e ".[dev]"
pytest -v
veriloop check --full --base HEAD
```

## Engineering Standards
- **Python compatibility**: Support Python `>=3.10` across Windows, macOS, and Linux (`pathlib`, explicit `encoding="utf-8"`, no Unix-only shell commands).
- **Minimal runtime dependencies**: Keep `PyYAML` as the sole runtime dependency. Keep `src/veriloop/hooks_cmd.py` strictly stdlib-only (`<100ms` startup).
- **No hardcoded local paths**: Never commit personal paths (`E:\...`, `/Users/...`, etc.).
- **Conventional Commits**: Use `feat:`, `fix:`, `docs:`, `test:`, `chore:` prefixes.
- **Zero weakened tests**: Never skip or weaken existing assertions to make CI green.

## Adding a New `LanguageAdapter`

1. Create `src/veriloop/adapters/<lang>.py` implementing the `LanguageAdapter` protocol in `src/veriloop/adapters/base.py`:
   - `name: str`
   - `extensions: tuple[str, ...]`
   - `supports(self, files: list[str]) -> bool`
   - `extract_imports(self, repo_root: Path, target_files: list[str], all_repo_files: list[str]) -> AdapterScanResult`
2. Prefer native/AST or official toolchain output (`mode="ast"` or `mode="tool"`). If shipping a static fallback, set `mode="fallback"` and clearly document its limitations in `AdapterScanResult.notes`.
3. Register the adapter in `get_registered_adapters()` in `src/veriloop/adapters/base.py` (or call `register_adapter()` for external plugins).
4. Add unit tests covering positive imports, negative cases, and missing-toolchain graceful skipping.

## Adding Promoted Semgrep Rules

Place project-specific deterministic rules under `.veriloop/semgrep/*.yaml`. Each rule should include:
- Clear `id`, `severity` (`ERROR` or `WARNING`), and actionable `message` explaining how an AI agent should fix the code.
- Optional `fix:` snippet when safe and mechanical.
