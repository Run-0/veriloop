"""Adversarial QA & edge-case regression test suite for Veriloop v0.2.0.

Standalone, non-mutating pytest suite targeting `veriloop` modules using `tmp_path` only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


from veriloop import cli
from veriloop.adapters import go_list, java_kotlin, js_ts, python_ast
from veriloop.config import load_policy, match_glob
from veriloop.gates.gate2_integrity import run_gate2
from veriloop.gates.gate3_scope import run_gate3
from veriloop.gates.pattern_engine import evaluate_pattern_rules, parse_pattern_sources
from veriloop.gates.runner import run_check
from veriloop.git_utils import DiffFile, collect_changes
from veriloop.hooks_cmd import handle_pre_tool_use
from veriloop.review.bundler import (
    MAX_TOTAL_DIFF_CHARS,
    _serialize_diff_files,
    build_audit_bundle,
    build_bundle,
)
from veriloop.review.cross_model import (
    extract_json_from_llm_output,
    invoke_reviewer_cmd,
    run_cross_model_review,
)
from veriloop.review.incremental import load_review_state, save_review_state
from veriloop.review.synthesizer import (
    prefilter_candidates,
    render_report,
    slice_bundle_for_judge,
)


# ---------------------------------------------------------------------------
# Helpers (strictly isolated to tmp_path)
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _init_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "qa-breaker@veriloop.test")
    _git(repo, "config", "user.name", "QA Breaker")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "checkout", "-B", "main")
    return repo


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _clear_ci_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("VERILOOP_PR_TITLE", "VERILOOP_PR_BODY", "VERILOOP_PR_LABELS", "GITHUB_EVENT_PATH"):
        monkeypatch.delenv(var, raising=False)


# ===========================================================================
# 1. PATTERN ENGINE ADVERSARIAL TESTS
# ===========================================================================


def test_01_pattern_engine_python_except_pass_crlf_multiline(tmp_path: Path) -> None:
    """[SUSPECTED BUG] preset:silent-exceptions:python-except-pass misses Windows CRLF multiline `except: pass`."""
    py_file = tmp_path / "app.py"
    py_file.write_bytes(
        b"try:\r\n"
        b"    risky()\r\n"
        b"except Exception:\r\n"
        b"    pass\r\n"
    )
    rules, _, warnings = parse_pattern_sources(
        [(".veriloop/patterns/presets.yaml", "presets:\n  - silent-exceptions\n")]
    )
    assert not warnings

    findings = evaluate_pattern_rules(
        tmp_path,
        None,
        rules,
        [],
        mode="full",
        explicit_paths=["app.py"],
    )
    hit_ids = [f.rule_id for f in findings]
    assert "preset:silent-exceptions:python-except-pass" in hit_ids, (
        "CRLF after `except Exception:` caused preset:silent-exceptions:python-except-pass to miss!"
    )


def test_02_pattern_engine_dotall_without_multiline_is_honored(tmp_path: Path) -> None:
    """[SUSPECTED BUG] `dotall: true` without `multiline: true` is dead because evaluation splits line-by-line."""
    _write_text(tmp_path / "src/a.py", "BEGIN_BLOCK\nfoo = 1\nEND_BLOCK\n")
    yaml_text = (
        "rules:\n"
        "  - id: cross-line-dotall\n"
        "    scope: file\n"
        "    dotall: true\n"
        "    pattern: 'BEGIN_BLOCK.*END_BLOCK'\n"
        "    message: 'Found cross-line block'\n"
    )
    rules, _, warnings = parse_pattern_sources([(".veriloop/patterns/dotall.yaml", yaml_text)])
    assert not warnings
    findings = evaluate_pattern_rules(
        tmp_path, None, rules, [], mode="full", explicit_paths=["src/a.py"]
    )
    assert len(findings) == 1, "dotall: true should match across newlines even when multiline is omitted"


def test_03_pattern_engine_c_style_go_raw_string_and_js_template_desync(tmp_path: Path) -> None:
    """[SUSPECTED BUG] Go raw string ending in `\\`, JS nested template literals, `${...}` code, and JS regex `/\\` /` desync `_preprocess_c_style`."""
    _write_text(tmp_path / "main.go", 'package main\nconst winDir = `C:\\temp\\`\nfunc f() { dangerCall() }\n')
    _write_text(tmp_path / "nested.js", 'const msg = `outer ${ok ? `inner` : "x"}`;\ndangerCall();\n')
    _write_text(tmp_path / "interp.js", 'const sql = `SELECT ${dangerCall()}`;\n')
    _write_text(tmp_path / "regex.js", 'const hasTick = /`/g.test(s);\ndangerCall();\n')

    yaml_text = (
        "rules:\n"
        "  - id: no-danger\n"
        "    scope: file\n"
        "    strip_comments: true\n"
        "    strip_strings: true\n"
        "    pattern: '\\bdangerCall\\s*\\('\n"
    )
    rules, _, warnings = parse_pattern_sources([(".veriloop/patterns/danger.yaml", yaml_text)])
    assert not warnings

    findings = evaluate_pattern_rules(
        tmp_path,
        None,
        rules,
        [],
        mode="full",
        explicit_paths=["main.go", "nested.js", "interp.js", "regex.js"],
    )
    hit_files = {f.file for f in findings}
    assert hit_files == {"main.go", "nested.js", "interp.js", "regex.js"}, (
        f"String/comment preprocessor bypassed dangerCall detection; only caught: {sorted(hit_files)}"
    )


def test_04_pattern_engine_and_jsts_vue_script_containing_html_comment_string(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[SUSPECTED BUG] `<!--` string inside Vue `<script>` + `<!-- -->` in `<template>` wipes out `<script>` imports & code."""
    monkeypatch.setattr(js_ts, "_find_depcruise_binary", lambda repo_root=None: None)
    _write_text(tmp_path / "src/forbidden/secret.ts", "export const secret = 42;\n")
    vue_src = (
        '<script setup lang="ts">\n'
        'const openMarker = "<!--";\n'
        'import { secret } from "../forbidden/secret";\n'
        "dangerCall(secret);\n"
        "</script>\n"
        "<template>\n"
        "  <!-- template header -->\n"
        "  <div>{{ openMarker }}</div>\n"
        "</template>\n"
    )
    _write_text(tmp_path / "src/ui/Page.vue", vue_src)

    rules, _, _ = parse_pattern_sources(
        [
            (
                ".veriloop/patterns/r.yaml",
                "rules:\n  - id: no-danger\n    scope: file\n    strip_comments: true\n    pattern: '\\bdangerCall\\('\n",
            )
        ]
    )
    findings = evaluate_pattern_rules(
        tmp_path, None, rules, [], mode="full", explicit_paths=["src/ui/Page.vue"]
    )
    all_files = ["src/ui/Page.vue", "src/forbidden/secret.ts"]
    scan = js_ts.JsTsAdapter().extract_imports(tmp_path, ["src/ui/Page.vue"], all_files)
    targets = {e.target_file for e in scan.edges}

    assert len(findings) == 1 and "src/forbidden/secret.ts" in targets, (
        f"Cross-section HTML comment regex wiped <script>: pattern_hits={len(findings)}, js_targets={targets}"
    )


def test_05_pattern_engine_preset_override_preserved_across_multiple_files() -> None:
    """[SUSPECTED BUG] Later pattern file with bare string preset overwrites earlier file's preset overrides."""
    sources = [
        (
            ".veriloop/patterns/01-custom.yaml",
            "presets:\n  - name: secrets\n    level: WARNING\n    exclude_paths:\n      - legacy/**\n",
        ),
        (
            ".veriloop/patterns/02-base.yaml",
            "presets:\n  - secrets\n",
        ),
    ]
    rules, active_presets, warnings = parse_pattern_sources(sources)
    assert "secrets" in active_presets
    assert not warnings
    secret_rules = [r for r in rules if r.rule_id.startswith("preset:secrets:")]
    assert secret_rules
    assert all(r.level == "WARNING" for r in secret_rules), (
        "02-base.yaml bare `secrets` wiped out 01-custom.yaml's `level: WARNING` override!"
    )
    assert all("legacy/**" in r.exclude_paths for r in secret_rules), (
        "02-base.yaml bare `secrets` wiped out 01-custom.yaml's `exclude_paths` override!"
    )


def test_06_pattern_engine_invariants_preset_intersection_allow_marker_and_rules_check_readonly(
    tmp_path: Path,
) -> None:
    """[INVARIANT] Preset paths intersection, additive excludes, prev-line allow_marker, and rules-check read-only."""
    repo = _init_git_repo(tmp_path / "repo")
    _write_text(repo / ".veriloop/profile.yaml", "version: 1\ntier: standard\nbase_branch: main\n")
    _write_text(
        repo / ".veriloop/patterns/custom.yaml",
        "presets:\n"
        "  - name: silent-exceptions\n"
        "    level: ERROR\n"
        "    paths:\n"
        "      - src/**\n"
        "    exclude_paths:\n"
        "      - src/generated/**\n",
    )
    _write_text(repo / "src/a.py", "try:\n    f()\nexcept ValueError:\n    pass\n")
    _write_text(
        repo / "src/allowed.py",
        "try:\n    f()\n# veriloop-allow: intentional\nexcept ValueError:\n    pass\n",
    )
    _write_text(repo / "src/generated/g.py", "try:\n    f()\nexcept ValueError:\n    pass\n")
    _write_text(repo / "scripts/s.py", "try:\n    f()\nexcept ValueError:\n    pass\n")
    _write_text(repo / "src/notes.md", "except ValueError:\n    pass\n")

    rc = cli.main(["rules-check", "--path", str(repo)])
    assert rc == 1
    assert not (repo / ".veriloop/reports").exists(), "rules-check MUST remain strictly read-only!"

    rules, _, _ = parse_pattern_sources(
        [(".veriloop/patterns/custom.yaml", (repo / ".veriloop/patterns/custom.yaml").read_text())]
    )
    findings = evaluate_pattern_rules(
        repo,
        None,
        rules,
        [],
        mode="full",
        explicit_paths=[
            "src/a.py",
            "src/allowed.py",
            "src/generated/g.py",
            "scripts/s.py",
            "src/notes.md",
        ],
    )
    assert [(f.file, f.rule_id, f.level) for f in findings] == [
        ("src/a.py", "preset:silent-exceptions:python-except-pass", "ERROR")
    ]


# ===========================================================================
# 2. CONFIG GLOB COMPILER ADVERSARIAL TESTS
# ===========================================================================


def test_07_config_glob_bracket_edge_cases_do_not_crash() -> None:
    """[SUSPECTED BUG] `_glob_to_regex_body` crashes with `re.error` on `[]`, `[!]`, `[z-a]` and breaks Next.js `[[...slug]]`."""
    assert match_glob("src/a.py", "{,src/}*.py")
    assert match_glob("a.py", "{,src/}*.py")
    assert match_glob("a/x/y.ts", "{a/**,b/**}")
    assert match_glob(r"src\sub\a.tsx", r"src\**\*.{ts,tsx}")
    assert match_glob("src/c.ts", "src/{a,{b,c}}.ts")

    for pat in ("[]a]", "[!]", "[z-a]"):
        try:
            _ = match_glob("a", pat)
        except Exception as exc:
            pytest.fail(f"match_glob('a', {pat!r}) crashed with {type(exc).__name__}: {exc}")

    assert match_glob("app/[[...slug]]/page.tsx", "app/[[...slug]]/page.tsx")


# ===========================================================================
# 3. LANGUAGE ADAPTER ADVERSARIAL TESTS
# ===========================================================================


def test_08_jsts_vite_aliases_3arg_resolve_and_regex_comment_bug(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[SUSPECTED BUG] Vite 3-arg `path.resolve` & regex `/^@\\//` `//` mis-strip drop aliases."""
    monkeypatch.setattr(js_ts, "_find_depcruise_binary", lambda repo_root=None: None)
    vite_dir = tmp_path / "web"
    _write_text(
        vite_dir / "vite.config.ts",
        "import path from 'node:path';\n"
        "export default {\n"
        "  resolve: {\n"
        "    alias: [\n"
        "      { find: /^@\\//, replacement: path.resolve(__dirname, 'src') },\n"
        "      { find: '@comp', replacement: path.resolve(__dirname, 'src', 'components') },\n"
        "      { find: '@shared', replacement: path.resolve(__dirname, 'src/shared') },\n"
        "    ],\n"
        "  },\n"
        "};\n",
    )
    _write_text(vite_dir / "src/components/Btn.ts", "export const Btn = 1;\n")
    _write_text(vite_dir / "src/shared/util.ts", "export const u = 1;\n")
    _write_text(
        vite_dir / "src/app.ts",
        "import { Btn } from '@comp/Btn';\n"
        "import { u } from '@shared/util';\n",
    )
    all_web = [
        "web/vite.config.ts",
        "web/src/components/Btn.ts",
        "web/src/shared/util.ts",
        "web/src/app.ts",
    ]
    res_web = js_ts.JsTsAdapter().extract_imports(tmp_path, ["web/src/app.ts"], all_web)
    web_targets = {e.target_file for e in res_web.edges}
    assert web_targets == {"web/src/components/Btn.ts", "web/src/shared/util.ts"}, (
        f"Vite alias parsing failed; resolved only: {web_targets}"
    )


def test_09_jsts_root_tsconfig_baseurl_dot_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[SUSPECTED BUG] Root `tsconfig.json` with `baseUrl: '.'` normalizes to `''` (falsy) and is ignored."""
    monkeypatch.setattr(js_ts, "_find_depcruise_binary", lambda repo_root=None: None)
    _write_text(tmp_path / "tsconfig.json", '{"compilerOptions": {"baseUrl": "."}}\n')
    _write_text(tmp_path / "src/domain/user.ts", "export const User = 1;\n")
    _write_text(tmp_path / "src/api/handler.ts", "import { User } from 'src/domain/user';\n")
    all_root = ["tsconfig.json", "src/domain/user.ts", "src/api/handler.ts"]
    res_root = js_ts.JsTsAdapter().extract_imports(tmp_path, ["src/api/handler.ts"], all_root)
    assert {e.target_file for e in res_root.edges} == {"src/domain/user.ts"}, (
        'Root tsconfig.json `"baseUrl": "."` normalized to empty string and was skipped!'
    )


def test_10_python_ast_duplicate_edges_and_prefix_pop_false_positive(tmp_path: Path) -> None:
    """[SUSPECTED BUG] Multi-symbol import emits duplicate edges & `_resolve_dotted` falsely matches `__init__.py`."""
    _write_text(tmp_path / "svc/pyproject.toml", "[project]\nname='svc'\n")
    _write_text(tmp_path / "svc/app/__init__.py", "")
    _write_text(tmp_path / "svc/app/infra/__init__.py", "")
    _write_text(tmp_path / "svc/app/infra/db.py", "A = 1\nB = 2\nC = 3\n")
    _write_text(
        tmp_path / "svc/app/domain/service.py",
        "from app.infra.db import A, B, C\n"
        "from app.third_party_namespace_pkg import ExternalSymbol\n",
    )
    all_files = [
        "svc/pyproject.toml",
        "svc/app/__init__.py",
        "svc/app/infra/__init__.py",
        "svc/app/infra/db.py",
        "svc/app/domain/service.py",
    ]
    res = python_ast.PythonAstAdapter().extract_imports(
        tmp_path, ["svc/app/domain/service.py"], all_files
    )
    db_edges = [e for e in res.edges if e.target_file == "svc/app/infra/db.py"]
    init_edges = [e for e in res.edges if e.target_file == "svc/app/__init__.py"]
    assert len(db_edges) == 1 and len(init_edges) == 0, (
        f"Expected 1 db edge & 0 __init__.py false edges; got db={len(db_edges)}, init={len(init_edges)}"
    )


def test_11_go_list_monorepo_same_import_path_collision(tmp_path: Path) -> None:
    """[SUSPECTED BUG] Two sibling Go modules sharing module name `app` collide in `pkg_dir_rel`/`import_path_to_file`."""
    svc_a_api = tmp_path / "service-a" / "api"
    svc_a_db = tmp_path / "service-a" / "db"
    svc_b_api = tmp_path / "service-b" / "api"
    svc_b_db = tmp_path / "service-b" / "db"
    for d in (svc_a_api, svc_a_db, svc_b_api, svc_b_db):
        d.mkdir(parents=True, exist_ok=True)

    packages = [
        {
            "ImportPath": "app/api",
            "Dir": str(svc_a_api),
            "GoFiles": ["handler_a.go"],
            "Imports": ["app/db"],
        },
        {
            "ImportPath": "app/db",
            "Dir": str(svc_a_db),
            "GoFiles": ["store_a.go"],
            "Imports": [],
        },
        {
            "ImportPath": "app/api",
            "Dir": str(svc_b_api),
            "GoFiles": ["handler_b.go"],
            "Imports": [],
        },
        {
            "ImportPath": "app/db",
            "Dir": str(svc_b_db),
            "GoFiles": ["store_b.go"],
            "Imports": [],
        },
    ]
    edges = go_list.extract_edges_from_go_packages(
        tmp_path,
        packages,
        target_files={"service-a/api/handler_a.go"},
    )
    assert [(e.source_file, e.target_file) for e in edges] == [
        ("service-a/api/handler_a.go", "service-a/db/store_a.go")
    ], f"Monorepo Go package collision broke resolution: {edges}"


def test_12_java_kotlin_raw_string_false_positive_and_static_wildcard_bypass(tmp_path: Path) -> None:
    """[SUSPECTED BUG] Kotlin `\"\"\"` emits false import, `\"\"\"\"` desyncs comments, and `import static Class.*` is missed."""
    _write_text(
        tmp_path / "src/infra/SecretUtils.java",
        "package com.example.infra;\npublic class SecretUtils { public static void run() {} }\n",
    )
    _write_text(
        tmp_path / "src/domain/Template.kt",
        "package com.example.domain\n"
        'const val TPL = """\n'
        "import com.example.infra.SecretUtils\n"
        '"""\n'
        'val quoted = """hello "world""""\n'
        "// import com.example.infra.SecretUtils\n",
    )
    _write_text(
        tmp_path / "src/domain/Caller.java",
        "package com.example.domain;\n"
        "import static com.example.infra.SecretUtils.*;\n"
        "public class Caller { void go() { run(); } }\n",
    )

    all_files = [
        "src/infra/SecretUtils.java",
        "src/domain/Template.kt",
        "src/domain/Caller.java",
    ]
    res = java_kotlin.JavaKotlinAdapter().extract_imports(
        tmp_path, ["src/domain/Template.kt", "src/domain/Caller.java"], all_files
    )
    tpl_edges = [e for e in res.edges if e.source_file == "src/domain/Template.kt"]
    caller_edges = [e for e in res.edges if e.source_file == "src/domain/Caller.java"]

    assert tpl_edges == [] and [e.target_file for e in caller_edges] == ["src/infra/SecretUtils.java"], (
        f"Kotlin raw string false edges={tpl_edges}; Java static wildcard edges={caller_edges}"
    )


# ===========================================================================
# 4. GATE 2 & GATE 3 ADVERSARIAL TESTS
# ===========================================================================


def test_13_gate2_sec1_and_run4_bypass_via_git_mv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[SUSPECTED P0 BUG] `git mv` out of SEC-1 protected paths or RUN-4 test globs completely bypasses Gate 2!"""
    _clear_ci_env(monkeypatch)
    repo = _init_git_repo(tmp_path / "repo")
    _write_text(repo / ".veriloop/profile.yaml", "version: 1\ntier: standard\nbase_branch: main\n")
    _write_text(repo / ".veriloop/arch/architecture.yaml", "version: 1\n")
    _write_text(
        repo / ".veriloop/patterns/security.yaml",
        "rules:\n"
        "  - id: no-eval\n"
        "    level: ERROR\n"
        "    scope: file\n"
        "    pattern: '\\beval\\('\n"
        "    message: 'Do not use eval'\n",
    )
    _write_text(
        repo / "tests/test_auth.py",
        "def test_login_ok():\n"
        "    assert 1 + 1 == 2\n\n"
        "def test_login_denied():\n"
        "    assert 2 + 2 == 4\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: initial baseline")

    _git(repo, "checkout", "-b", "feat/sneaky-rename")
    (repo / "docs").mkdir(exist_ok=True)
    _git(repo, "mv", ".veriloop/patterns/security.yaml", "docs/archived_security.yaml")
    _git(repo, "mv", "tests/test_auth.py", "docs/old_auth_notes.txt")
    _git(repo, "commit", "-m", "docs: reorganize files")

    changes = collect_changes(repo, base_ref="main")
    statuses = {(c.status, c.old_path, c.path) for c in changes}
    assert ("R", ".veriloop/patterns/security.yaml", "docs/archived_security.yaml") in statuses
    assert ("R", "tests/test_auth.py", "docs/old_auth_notes.txt") in statuses

    policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})
    res = run_gate2(repo, policy, changes, base_ref="main")
    error_rules = {f.rule_id for f in res.findings if f.level == "ERROR"}
    assert {"integrity:protected-path-edit", "integrity:deleted-test-file"}.issubset(error_rules), (
        f"P0 BYPASS: git mv out of protected/test paths bypassed Gate 2! errors={error_rules}, policy_mod={policy.policy_modified_in_diff}"
    )


def test_14_gate2_append_only_paths_invariants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[INVARIANT] append_only_paths: rename old_path/new_path, dirty+[append-only-override], [arch-change] non-bypass."""
    _clear_ci_env(monkeypatch)
    repo = _init_git_repo(tmp_path / "repo")
    _write_text(repo / ".veriloop/profile.yaml", "version: 1\ntier: standard\nbase_branch: main\n")
    _write_text(
        repo / ".veriloop/arch/architecture.yaml",
        "version: 1\nprotected_paths:\n  append_only_paths:\n    - migrations/**\n",
    )
    base_sql = (
        "CREATE TABLE users (\n"
        "  id INT PRIMARY KEY,\n"
        "  name VARCHAR(64) NOT NULL,\n"
        "  created_at TIMESTAMP NOT NULL\n"
        ");\n"
    )
    _write_text(repo / "migrations/001_init.sql", base_sql)
    _write_text(
        repo / "drafts/002_draft.sql",
        "CREATE TABLE orders (\n  id INT PRIMARY KEY,\n  total DECIMAL(10, 2) NOT NULL\n);\n",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: baseline")

    # 1. [arch-change] MUST NOT bypass append_only_paths on rename out of migrations/
    _git(repo, "checkout", "-b", "feat/ao-check")
    (repo / "archive").mkdir(exist_ok=True)
    _git(repo, "mv", "migrations/001_init.sql", "archive/001_init.sql")
    _git(repo, "commit", "-m", "chore: move migration [arch-change]")

    changes = collect_changes(repo, base_ref="main")
    assert any(c.status == "R" and c.old_path == "migrations/001_init.sql" for c in changes)
    policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})
    res1 = run_gate2(repo, policy, changes, base_ref="main")
    assert any(f.rule_id == "integrity:append-only-violation" and f.level == "ERROR" for f in res1.findings)

    # 2. Committed [append-only-override] on clean tree -> WARNING (authorized)
    _git(repo, "commit", "--allow-empty", "-m", "chore: approved [append-only-override]")
    res2 = run_gate2(repo, policy, changes, base_ref="main")
    assert any(f.rule_id == "integrity:append-only-override" and f.level == "WARNING" for f in res2.findings)
    assert not any(f.level == "ERROR" for f in res2.findings)

    # 3. Dirty working tree edit (keeping rename similarity) + committed [append-only-override] -> STILL ERROR
    _write_text(repo / "archive/001_init.sql", base_sql + "-- dirty trailing edit\n")
    changes_dirty = collect_changes(repo, base_ref="main")
    assert any(c.status == "R" and c.old_path == "migrations/001_init.sql" for c in changes_dirty)
    res3 = run_gate2(repo, policy, changes_dirty, base_ref="main")
    assert any(f.rule_id == "integrity:append-only-violation" and f.level == "ERROR" for f in res3.findings)

    # 4. Rename INTO migrations/ (`new_path` matches append_only_paths) -> ERROR
    _git(repo, "checkout", "--", "archive/001_init.sql")
    _git(repo, "checkout", "main")
    _git(repo, "checkout", "-b", "feat/ao-rename-in")
    _git(repo, "mv", "drafts/002_draft.sql", "migrations/002_draft.sql")
    _git(repo, "commit", "-m", "chore: move draft into migrations")
    changes_in = collect_changes(repo, base_ref="main")
    assert any(c.status == "R" and c.path == "migrations/002_draft.sql" for c in changes_in)
    policy_in = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes_in})
    res4 = run_gate2(repo, policy_in, changes_in, base_ref="main")
    assert any(f.rule_id == "integrity:append-only-violation" and f.level == "ERROR" for f in res4.findings)


def test_15_gate3_file_size_ratchet_invariants(tmp_path: Path) -> None:
    """[INVARIANT] Ratchet with CRLF, empty file, binary file, shallow clone (base_lines=None), level=WARNING exit 0."""
    repo = _init_git_repo(tmp_path / "invariants")
    _write_text(repo / ".veriloop/profile.yaml", "version: 1\ntier: standard\nbase_branch: main\n")
    _write_text(
        repo / ".veriloop/arch/architecture.yaml",
        "version: 1\n"
        "scope_guard:\n"
        "  file_size_ratchet:\n"
        "    enabled: true\n"
        "    level: WARNING\n"
        "    max_new_file_lines: 5\n"
        "    forbid_oversized_growth: true\n",
    )
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src/legacy_crlf.py").write_bytes(b"x = 1\r\n" * 8)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: baseline")

    _git(repo, "checkout", "-b", "feat/ratchet")
    (repo / "src/legacy_crlf.py").write_bytes(b"y = 2\r\n" * 8)
    (repo / "src/empty.py").write_bytes(b"")
    (repo / "src/blob.bin").write_bytes(b"\x00\x01\x02\n" * 100)
    (repo / "src/big_new.py").write_bytes(b"a = 1\r\n" * 6)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: add files")

    report = run_check(repo, mode="fast", base="main", write_default_report=False)
    assert report.exit_code == 0, f"level: WARNING ratchet must exit 0, got findings: {report.all_findings}"
    g3 = next(g for g in report.gates if g.gate == "gate-3-scope")
    g3_rules = [(f.file, f.rule_id, f.level) for f in g3.findings]
    assert ("src/big_new.py", "scope:new-file-too-large", "WARNING") in g3_rules
    assert not any(f.file == "src/legacy_crlf.py" for f in g3.findings)

    # Shallow-clone simulation (base_ref=None -> base_lines is None): graceful skip
    pol_no_base = load_policy(repo, base_ref=None)
    shallow_res = run_gate3(
        repo,
        pol_no_base,
        [DiffFile(path="src/legacy_crlf.py", status="M", added_lines=[(1, "z = 3")])],
        base_ref=None,
    )
    assert not any(f.rule_id == "scope:oversized-file-grew" for f in shallow_res.findings)


def test_16_gate3_config_coercion_bugs_and_crash(tmp_path: Path) -> None:
    """[SUSPECTED BUG] Gate 3 coerces `max_new_file_lines: 0` -> 1 (contradicting config.py default 600), `forbid_oversized_growth: null` -> False, and crashes on invalid int."""
    # Subcase A: max_new_file_lines: 0 + forbid_oversized_growth: null
    repo_a = _init_git_repo(tmp_path / "ratchet_bad")
    _write_text(repo_a / ".veriloop/profile.yaml", "version: 1\ntier: standard\nbase_branch: main\n")
    _write_text(
        repo_a / ".veriloop/arch/architecture.yaml",
        "version: 1\n"
        "scope_guard:\n"
        "  file_size_ratchet:\n"
        "    enabled: true\n"
        "    max_new_file_lines: 0\n"
        "    forbid_oversized_growth: null\n",
    )
    _write_text(repo_a / "src/small.py", "a = 1\nb = 2\n")
    _git(repo_a, "add", ".")
    _git(repo_a, "commit", "-m", "chore: baseline")

    pol_a = load_policy(repo_a, base_ref="main")
    assert any("max_new_file_lines" in w and "600" in w for w in pol_a.config_warnings)
    res_a = run_gate3(
        repo_a,
        pol_a,
        [DiffFile(path="src/small.py", status="A", added_lines=[(1, "a = 1"), (2, "b = 2")])],
        base_ref="main",
    )
    ratchet_zero_bug = any(f.rule_id == "scope:new-file-too-large" for f in res_a.findings)

    # Subcase B: invalid string for max_files_changed_warn crashes run_gate3 instead of using default
    repo_b = _init_git_repo(tmp_path / "scope_crash")
    _write_text(repo_b / ".veriloop/profile.yaml", "version: 1\ntier: standard\nbase_branch: main\n")
    _write_text(
        repo_b / ".veriloop/arch/architecture.yaml",
        "version: 1\nscope_guard:\n  max_files_changed_warn: 'twenty'\n",
    )
    _git(repo_b, "add", ".")
    _git(repo_b, "commit", "-m", "chore: baseline")
    pol_b = load_policy(repo_b, base_ref="main")
    crash_exc: Exception | None = None
    try:
        run_gate3(repo_b, pol_b, [], base_ref="main")
    except Exception as exc:
        crash_exc = exc

    assert not ratchet_zero_bug and crash_exc is None, (
        f"Gate 3 coercion bugs: max_new_file_lines_0_enforced_limit_1={ratchet_zero_bug}; "
        f"invalid_int_crash={crash_exc!r}"
    )


# ===========================================================================
# 5. AICR BUNDLER, SYNTHESIZER, CROSS-MODEL & HOOKS ADVERSARIAL TESTS
# ===========================================================================


def test_17_bundler_max_total_diff_chars_cap_and_fairness() -> None:
    """[SUSPECTED BUG] `_serialize_diff_files` blows past `MAX_TOTAL_DIFF_CHARS` on >120 files & wastes >80% budget on skewed diffs."""
    many_files = [
        DiffFile(path=f"src/f_{i:03d}.py", status="M", raw_diff="+" + ("x" * 4999))
        for i in range(200)
    ]
    items_many, trunc_many = _serialize_diff_files(many_files)
    total_many = sum(len(item["diff"]) for item in items_many)

    skewed = [
        DiffFile(path=f"src/tiny_{i:03d}.py", status="M", raw_diff="+" + ("a" * 49))
        for i in range(100)
    ] + [
        DiffFile(path=f"src/big_{i:02d}.py", status="M", raw_diff="+" + ("b" * 11999))
        for i in range(20)
    ]
    items_skewed, _ = _serialize_diff_files(skewed)
    total_skewed = sum(len(item["diff"]) for item in items_skewed)

    assert trunc_many is True
    assert total_many <= MAX_TOTAL_DIFF_CHARS and total_skewed >= MAX_TOTAL_DIFF_CHARS * 0.8, (
        f"Budget/fairness bug: 200-file total={total_many} (cap={MAX_TOTAL_DIFF_CHARS}); "
        f"skewed total={total_skewed} (wasted {MAX_TOTAL_DIFF_CHARS - total_skewed} chars)"
    )


def test_18_bundler_audit_stale_role_cleanup_and_rule_auditor_sharding(tmp_path: Path) -> None:
    """[SUSPECTED BUG] `--audit` without `--split-roles` leaves stale `aicr-*.json`, and `--audit --split-roles` dumps all files unsharded into `aicr-rule-auditor.json`."""
    repo = _init_git_repo(tmp_path / "repo")
    _write_text(repo / ".veriloop/profile.yaml", "version: 1\ntier: standard\nbase_branch: main\n")
    for i in range(10):
        _write_text(repo / f"pkg/mod_{i}.py", f"def fn_{i}():\n" + ("    x = 1234567890\n" * 30))
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: baseline")

    for i in range(4):
        _write_text(repo / f"pkg/mod_{i}.py", f"def fn_{i}():\n" + ("    x = 9999999999\n" * 30))
    build_bundle(repo, base="main", split_roles=True)
    bundles_dir = repo / ".veriloop/reports/bundles"
    assert (bundles_dir / "aicr-rule-auditor.json").is_file()

    # Run --audit WITHOUT --split-roles -> check lingering aicr-*.json
    build_audit_bundle(repo, ["pkg"], base="main", max_shard_files=2, max_shard_chars=2000, split_roles=False)
    lingering = [p.name for p in bundles_dir.glob("aicr-*.json")]

    # Run --audit WITH --split-roles -> check aicr-rule-auditor shard size
    bundle, _, _ = build_audit_bundle(
        repo, ["pkg"], base="main", max_shard_files=2, max_shard_chars=2000, split_roles=True
    )
    rule_slices = bundle["role_bundles"]["aicr-rule-auditor"]
    rule_file_count = len(json.loads((repo / rule_slices[0]).read_text(encoding="utf-8"))["audit_files"])

    assert lingering == [] and rule_file_count <= 2, (
        f"Audit bundle bugs: lingering_aicr_without_split={lingering}; aicr-rule-auditor unsharded count={rule_file_count}"
    )


def test_19_synthesizer_sec1_dismissed_bypass_via_unnormalized_path(tmp_path: Path) -> None:
    """[SUSPECTED BUG] Unnormalized path `src/sub/../auth.py` & `src//auth.py` bypasses SEC-1 `dismissed.md` + CODEOWNERS."""
    repo = _init_git_repo(tmp_path / "repo")
    _write_text(repo / ".veriloop/profile.yaml", "version: 1\ntier: team\nbase_branch: main\n")
    _write_text(
        repo / ".veriloop/dismissed.md",
        "### DISM-001 | Accepted auth flow\n"
        "- **Scope**: `src/auth.py`\n"
        "- **Category**: `security`\n"
        "- **Reason**: Explicitly accepted by security team.\n",
    )
    _write_text(repo / ".github/CODEOWNERS", "src/auth.py @sec-team\n")
    _write_text(repo / "src/auth.py", "def login():\n    return True\n")
    _write_text(repo / "src/sub/helper.py", "X = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: baseline")

    # Also verify invariant: render --mode audit ignores spoofed review_mode in judged.json & skips review-state.json
    spoofed_judged = _write_text(
        tmp_path / "spoofed_judged.json",
        json.dumps(
            {
                "review_mode": "diff",
                "findings": [
                    {
                        "file": "src/sub/helper.py",
                        "start_line": 1,
                        "status": "confirmed",
                        "severity": "P1",
                        "confidence": 95,
                        "category": "logic",
                        "title": "Legit finding",
                    }
                ],
            }
        ),
    )
    audit_rep = render_report(repo, [spoofed_judged], base="main", review_mode="audit")
    assert audit_rep["review_mode"] == "audit"
    assert not (repo / ".veriloop/reports/review-state.json").exists()

    # Adversarial SEC-1 bypass via unnormalized paths
    bypass_judged = _write_text(
        tmp_path / "bypass_judged.json",
        json.dumps(
            {
                "findings": [
                    {
                        "file": "src/sub/../auth.py",
                        "start_line": 1,
                        "end_line": 2,
                        "status": "confirmed",
                        "severity": "P1",
                        "confidence": 95,
                        "category": "security",
                        "title": "Bypass via dotdot",
                    },
                    {
                        "file": "src//auth.py",
                        "start_line": 1,
                        "end_line": 2,
                        "status": "confirmed",
                        "severity": "P1",
                        "confidence": 95,
                        "category": "security",
                        "title": "Bypass via double slash",
                    },
                ]
            }
        ),
    )
    bypass_rep = render_report(repo, [bypass_judged], base="main", update_state=False)
    assert bypass_rep["coverage"]["policy_filtered_count"] == 2 and bypass_rep["coverage"]["inline_count"] == 0, (
        f"SEC-1 dismissed.md bypassed via unnormalized paths! coverage={bypass_rep['coverage']}"
    )


def test_20_synthesizer_stale_judge_bundle_and_malformed_corroborated_by(tmp_path: Path) -> None:
    """[SUSPECTED BUG] 0-survivor prefilter leaves stale `aicr-judge.json`, and non-list `corroborated_by` crashes `render_report`."""
    repo = _init_git_repo(tmp_path / "repo")
    _write_text(repo / ".veriloop/profile.yaml", "version: 1\ntier: standard\nbase_branch: main\n")
    _write_text(repo / "src/a.py", "a = 1\n")
    _write_text(repo / "src/b.py", "b = 2\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: baseline")

    _, audit_bundle_path, _ = build_audit_bundle(repo, ["src"], base="main")
    cand1 = _write_text(
        tmp_path / "cand1.json",
        json.dumps({"suspicions": [{"file": "src/a.py", "start_line": 1, "category": "logic", "title": "Bug A"}]}),
    )
    pf1, _ = prefilter_candidates(repo, [cand1], base="main", bundle_path=audit_bundle_path)
    judge_bundle_path = repo / ".veriloop/reports/bundles/aicr-judge.json"
    assert judge_bundle_path.is_file()
    jb = json.loads(judge_bundle_path.read_text(encoding="utf-8"))
    assert jb["review_mode"] == "audit" and [f["path"] for f in jb["audit_files"]] == ["src/a.py"]

    diff_jb = slice_bundle_for_judge(
        {"review_mode": "diff", "changed_files": [{"path": "src/a.py"}, {"path": "src/b.py"}]}, pf1
    )
    assert [f["path"] for f in diff_jb["changed_files"]] == ["src/a.py"]

    # Bug A: 0-survivor prefilter leaves stale aicr-judge.json
    cand_empty = _write_text(tmp_path / "cand_empty.json", json.dumps({"suspicions": []}))
    prefilter_candidates(repo, [cand_empty], base="main", bundle_path=audit_bundle_path)
    stale_judge_exists = judge_bundle_path.exists()

    # Bug B: malformed `corroborated_by: 123` crashes render_report with TypeError
    bad_corrob = _write_text(
        tmp_path / "bad_corrob.json",
        json.dumps(
            {
                "findings": [
                    {
                        "file": "src/a.py",
                        "start_line": 1,
                        "status": "confirmed",
                        "severity": "P1",
                        "confidence": 90,
                        "category": "logic",
                        "title": "Bad corrob",
                        "corroborated_by": 123,
                    }
                ]
            }
        ),
    )
    corrob_exc: Exception | None = None
    try:
        render_report(repo, [bad_corrob], base="main", update_state=False)
    except Exception as exc:
        corrob_exc = exc

    assert not stale_judge_exists and corrob_exc is None, (
        f"Synthesizer bugs: stale_judge_exists={stale_judge_exists}; corroborated_by_crash={corrob_exc!r}"
    )


def test_21_cross_model_prose_json_hijack_and_partial_role_failure_state_wipe(tmp_path: Path) -> None:
    """[SUSPECTED BUG] Prose `[1]`/`{}` hijacks `extract_json_from_llm_output`, and partial role failure sets risk=LOW & wipes prior P0 open findings."""
    # Verify retry works on plain non-JSON attempt 1
    counter_file = tmp_path / "retry_counter.txt"
    retry_script = _write_text(
        tmp_path / "mock_retry.py",
        "import pathlib, sys\n"
        f"p = pathlib.Path({str(counter_file)!r})\n"
        "n = int(p.read_text()) + 1 if p.exists() else 1\n"
        "p.write_text(str(n))\n"
        "_ = sys.stdin.read()\n"
        "if n == 1:\n"
        "    print('Oops, forgot to emit JSON!')\n"
        "else:\n"
        "    print('{\"subagent_id\": \"aicr-module-reviewer\", \"suspicions\": []}')\n",
    )
    parsed_retry = invoke_reviewer_cmd(f'"{sys.executable}" "{retry_script}"', "review", tmp_path, retries=1)
    assert isinstance(parsed_retry, dict) and int(counter_file.read_text()) == 2

    # Bug A: prose `[1]` / `{}` hijacks extract_json_from_llm_output
    prose_output = (
        'I inspected [1] file with config {} and found a critical issue:\n'
        '{"subagent_id": "aicr-module-reviewer", "suspicions": [{"file": "a.py", "start_line": 1, "title": "SQLi"}]}'
    )
    extracted = extract_json_from_llm_output(prose_output)
    prose_ok = isinstance(extracted, dict) and len(extracted.get("suspicions", [])) == 1

    # Bug B: partial role failure wipes prior P0 open_findings & emits risk_level='LOW'
    repo = _init_git_repo(tmp_path / "repo")
    _write_text(
        repo / ".veriloop/profile.yaml",
        "version: 1\ntier: standard\nbase_branch: main\nreview:\n  quick_mode_max_files: 0\n",
    )
    _write_text(repo / "src/db.py", "def query(u):\n    return f'SELECT * FROM t WHERE id={u}'\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: baseline")

    _git(repo, "checkout", "-b", "feat/edit")
    _write_text(repo / "src/db.py", "def query(u):\n    return f'SELECT * FROM users WHERE id={u}'\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: tweak query")

    state = load_review_state(repo)
    state["open_findings"] = [
        {
            "id": "F-001",
            "file": "src/db.py",
            "start_line": 2,
            "end_line": 2,
            "severity": "P0",
            "confidence": 95,
            "category": "security",
            "title": "SQL injection in query",
            "status": "open",
        }
    ]
    save_review_state(repo, state)
    _, bundle_path = build_bundle(repo, base="main")

    partial_script = _write_text(
        tmp_path / "mock_partial.py",
        "import sys\n"
        "prompt = sys.stdin.read()\n"
        "if '\"role\": \"aicr-module-reviewer\"' in prompt:\n"
        "    sys.stderr.write('simulated rate limit 429')\n"
        "    sys.exit(1)\n"
        "print('{\"subagent_id\": \"aicr-rule-auditor\", \"suspicions\": []}')\n",
    )
    report = run_cross_model_review(
        repo, bundle_path, reviewer_cmd=f'"{sys.executable}" "{partial_script}"', base="main"
    )
    assert "aicr-module-reviewer" in report["coverage"]["failed_roles"]
    open_after = load_review_state(repo)["open_findings"]

    assert prose_ok and len(open_after) == 1 and report["risk_level"] != "LOW", (
        f"Cross-model bugs: prose_extracted={extracted!r}; "
        f"partial_failure risk_level={report['risk_level']!r}, open_findings_after={open_after}"
    )


def test_22_hooks_pre_tool_use_sec1_windows_case_and_dotdot_bypass(tmp_path: Path) -> None:
    """[SUSPECTED BUG] `pre-tool-use` SEC-1 hook allows `.veriloop/sub/../profile.yaml` and (on Windows) `.VERILOOP/patterns/evil.yaml`."""
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)

    res_dotdot = handle_pre_tool_use(
        {
            "cwd": str(ws),
            "toolCall": {
                "name": "write_file",
                "args": {"Path": ".veriloop/sub/../profile.yaml"},
            },
        }
    )
    res_case = handle_pre_tool_use(
        {
            "cwd": str(ws),
            "toolCall": {
                "name": "write_file",
                "args": {"Path": str(ws / ".VERILOOP" / "patterns" / "evil.yaml")},
            },
        }
    )
    dotdot_ok = res_dotdot.get("decision") == "ask"
    case_ok = (res_case.get("decision") == "ask") if os.name == "nt" else True
    assert dotdot_ok and case_ok, (
        f"pre-tool-use SEC-1 bypass: dotdot={res_dotdot}, windows_case={res_case}"
    )


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
