"""Pure-stdlib shared constants for veriloop (single source of truth).

IMPORTANT: Keep this module 100% standard-library only (NO PyYAML or third-party imports)
so `veriloop hook` maintains its <100ms fast path while sharing protected-path constants
with `config.py`.
"""

from __future__ import annotations

CONFIG_DIR = ".veriloop"
PROFILE_REL_PATH = f"{CONFIG_DIR}/profile.yaml"
ARCH_REL_PATH = f"{CONFIG_DIR}/arch/architecture.yaml"
RULES_INDEX_REL_PATH = f"{CONFIG_DIR}/rules/_index.yaml"
PATTERNS_SINGLE_REL_PATH = f"{CONFIG_DIR}/rules/patterns.yaml"
PATTERNS_DIR_REL = f"{CONFIG_DIR}/patterns"
DISMISSED_REL_PATH = f"{CONFIG_DIR}/dismissed.md"
REPORTS_DIR_REL = f"{CONFIG_DIR}/reports"

DEFAULT_HARD_DENY_PATHS: tuple[str, ...] = (
    ".github/workflows/**",
    ".veriloop/semgrep/**",
    ".veriloop/patterns/**",
    ".veriloop/rules/patterns.yaml",
    ".veriloop/profile.yaml",
    ".veriloop/arch/architecture.yaml",
    ".veriloop/dismissed.md",
    ".veriloop/rules/_index.yaml",
)

DEFAULT_WARN_ON_EDIT_PATHS: tuple[str, ...] = (
    ".veriloop/rules/**",
    ".veriloop/adr/**",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "poetry.lock",
    "uv.lock",
    "go.sum",
    "Cargo.lock",
    "pom.xml",
    "build.gradle*",
)

DEFAULT_FORBID_SKIP_MARKERS: tuple[str, ...] = (
    ".skip(",
    "xit(",
    "xdescribe(",
    "@pytest.mark.skip",
    "@Disabled",
    "@Ignore",
    "t.Skip(",
    "#[ignore]",
)

DEFAULT_TEST_GLOBS: tuple[str, ...] = (
    "tests/**",
    "test/**",
    "**/__tests__/**",
    "**/*test*.py",
    "**/*_test.go",
    "**/*.test.ts",
    "**/*.test.tsx",
    "**/*.test.js",
    "**/*.test.jsx",
    "**/*.spec.ts",
    "**/*.spec.tsx",
    "**/*.spec.js",
    "**/*.spec.jsx",
    "**/*Test.java",
    "**/*Test.kt",
)
