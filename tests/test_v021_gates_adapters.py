"""Regression tests for Veriloop v0.2.1 Gates & Adapters fixes (VL-H2, VL-L4, VL-M3, VL-M4, VL-M9, VL-L1)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from veriloop.adapters import js_ts
from veriloop.adapters.js_ts import JsTsAdapter, _parse_tsconfig_file
from veriloop.config import load_policy
from veriloop.gates.gate1_arch import _resolve_module, run_gate1
from veriloop.gates.gate4_contract import _CONTRACT_SIGNAL_RE, run_gate4
from veriloop.gates.pattern_engine import (
    MAX_PATTERN_FILE_BYTES,
    PatternRule,
    evaluate_pattern_rules,
    parse_pattern_sources,
    preprocess_source_for_pattern,
    run_pattern_engine,
)
from veriloop.git_utils import DiffFile, collect_changes
from tests.conftest import git, init_git_repo, write_text


# ===========================================================================
# VL-H2: Intra-module file-level circular dependency detection
# ===========================================================================


def test_vl_h2_intra_module_python_file_cycles_fast_full_level_and_toggle(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "vl-h2-py")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
modules:
  - name: "app"
    paths: ["app/**"]
    allow_imports_from: ["app"]
""",
    )
    write_text(repo, "app/__init__.py", "")
    write_text(repo, "app/legacy1.py", "from app.legacy2 import L2\nL1 = L2\n")
    write_text(repo, "app/legacy2.py", "from app.legacy1 import L1\nL2 = L1\n")
    write_text(repo, "app/a.py", "A = 1\n")
    write_text(repo, "app/b.py", "from app.a import A\nB = A\n")
    write_text(repo, "app/clean.py", "C = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    # 1. Full mode detects legacy cycle as default WARNING
    policy_base = load_policy(repo, base_ref="main")
    res_full_base = run_gate1(repo, policy_base, [], mode="full")
    cyc_base = [f for f in res_full_base.findings if f.rule_id == "arch:circular-file-dependency"]
    assert len(cyc_base) == 1
    assert cyc_base[0].level == "WARNING"
    assert res_full_base.status == "warn"
    assert "app/legacy1.py" in cyc_base[0].message and "app/legacy2.py" in cyc_base[0].message

    # 2. Fast mode with only unrelated file modified does NOT flag untouched legacy cycle
    git(repo, "checkout", "-b", "feat/clean")
    write_text(repo, "app/clean.py", "C = 2\n")
    changes_clean = collect_changes(repo, "main")
    policy_clean = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes_clean})
    res_fast_clean = run_gate1(repo, policy_clean, changes_clean, mode="fast")
    assert not any(f.rule_id == "arch:circular-file-dependency" for f in res_fast_clean.findings)
    assert res_fast_clean.status == "pass"

    # 3. Fast mode catches newly introduced a.py <-> b.py cycle without flagging untouched legacy cycle
    write_text(repo, "app/a.py", "from app.b import B\nA = B\n")
    changes_cyc = collect_changes(repo, "main")
    policy_cyc = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes_cyc})
    res_fast_cyc = run_gate1(repo, policy_cyc, changes_cyc, mode="fast")
    fast_hits = [f for f in res_fast_cyc.findings if f.rule_id == "arch:circular-file-dependency"]
    assert len(fast_hits) == 1
    assert fast_hits[0].level == "WARNING"
    assert fast_hits[0].file == "app/a.py"
    assert "app/a.py" in fast_hits[0].message and "app/b.py" in fast_hits[0].message

    # 4. Full mode detects BOTH cycles
    res_full_both = run_gate1(repo, policy_cyc, changes_cyc, mode="full")
    full_hits = [f for f in res_full_both.findings if f.rule_id == "arch:circular-file-dependency"]
    assert len(full_hits) == 2

    # 5. file_cycle_level: ERROR promotes finding to ERROR and fails gate
    policy_err = load_policy(repo, base_ref=None)
    assert policy_err.architecture is not None
    policy_err.architecture["file_cycle_level"] = "ERROR"
    res_err = run_gate1(repo, policy_err, changes_cyc, mode="fast")
    err_hits = [f for f in res_err.findings if f.rule_id == "arch:circular-file-dependency"]
    assert len(err_hits) == 1
    assert err_hits[0].level == "ERROR"
    assert res_err.status == "fail"

    # 6. detect_file_cycles: false skips intra-module file cycle checks entirely
    policy_off = load_policy(repo, base_ref=None)
    assert policy_off.architecture is not None
    policy_off.architecture["detect_file_cycles"] = False
    res_off = run_gate1(repo, policy_off, changes_cyc, mode="full")
    assert not any(f.rule_id == "arch:circular-file-dependency" for f in res_off.findings)
    assert res_off.status == "pass"


def test_vl_h2_js_java_intra_module_cycles_and_no_cross_module_duplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(js_ts, "_find_depcruise_binary", lambda _root=None: None)
    repo = init_git_repo(tmp_path / "vl-h2-multi")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
modules:
  - name: "worker"
    paths: ["worker/**"]
    allow_imports_from: ["worker"]
  - name: "jvm"
    paths: ["backend/src/**"]
    allow_imports_from: ["jvm"]
  - name: "alpha"
    paths: ["pkg/alpha/**"]
    allow_imports_from: ["alpha", "beta"]
  - name: "beta"
    paths: ["pkg/beta/**"]
    allow_imports_from: ["alpha", "beta"]
""",
    )
    # JS/MJS intra-module file cycle
    write_text(repo, "worker/a.mjs", 'import { b } from "./b.mjs";\nexport const a = b;\n')
    write_text(repo, "worker/b.mjs", 'import { a } from "./a.mjs";\nexport const b = a;\n')
    # Java intra-module file cycle
    write_text(
        repo,
        "backend/src/main/java/com/acme/A.java",
        "package com.acme;\nimport com.acme.B;\npublic class A {}\n",
    )
    write_text(
        repo,
        "backend/src/main/java/com/acme/B.java",
        "package com.acme;\nimport com.acme.A;\npublic class B {}\n",
    )
    # Cross-module cycle (must ONLY fire circular-module-dependency, NOT circular-file-dependency)
    write_text(repo, "pkg/__init__.py", "")
    write_text(repo, "pkg/alpha/__init__.py", "")
    write_text(repo, "pkg/alpha/x.py", "from pkg.beta.y import Y\nX = Y\n")
    write_text(repo, "pkg/beta/__init__.py", "")
    write_text(repo, "pkg/beta/y.py", "from pkg.alpha.x import X\nY = X\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    policy = load_policy(repo, base_ref="main")
    res = run_gate1(repo, policy, [], mode="full")

    file_cycles = [f for f in res.findings if f.rule_id == "arch:circular-file-dependency"]
    mod_cycles = [f for f in res.findings if f.rule_id == "arch:circular-module-dependency"]

    assert len(mod_cycles) == 1
    assert "alpha -> beta -> alpha" in mod_cycles[0].message

    assert len(file_cycles) == 2
    msgs = "\n".join(f.message for f in file_cycles)
    assert "worker/a.mjs -> worker/b.mjs -> worker/a.mjs" in msgs
    assert "backend/src/main/java/com/acme/A.java -> backend/src/main/java/com/acme/B.java" in msgs
    # Cross-module alpha <-> beta files must NOT duplicate as circular-file-dependency
    assert "pkg/alpha/x.py" not in msgs


# ===========================================================================
# VL-L4: Gate 1 module specificity + JsTsAdapter extends & depcruise --ts-config
# ===========================================================================


def test_vl_l4_resolve_module_prefers_most_specific_pattern_with_list_tiebreaker(tmp_path: Path) -> None:
    modules = [
        {"name": "catch-all", "paths": ["**"]},
        {"name": "all-py", "paths": ["**/*.py"]},
        {"name": "api-broad", "paths": ["services/api/**"]},
        {"name": "api-core", "paths": ["services/api/core/**"]},
        {"name": "api-entry", "paths": ["services/api/entry.py"]},
        {"name": "tie-first", "paths": ["shared/**"]},
        {"name": "tie-second", "paths": ["shared/**"]},
    ]

    assert _resolve_module("services/api/core/auth.py", modules)["name"] == "api-core"  # type: ignore[index]
    assert _resolve_module("services/api/entry.py", modules)["name"] == "api-entry"  # type: ignore[index]
    assert _resolve_module("services/api/routes.py", modules)["name"] == "api-broad"  # type: ignore[index]
    assert _resolve_module("other/script.py", modules)["name"] == "all-py"  # type: ignore[index]
    assert _resolve_module("other/readme.txt", modules)["name"] == "catch-all"  # type: ignore[index]
    assert _resolve_module("shared/util.py", modules)["name"] == "tie-first"  # type: ignore[index]

    # Brace alternation and character-class globs must NOT outscore strictly narrower globs
    brace_mods = [
        {"name": "broad-brace", "paths": ["apps/web/**/*.{ts,tsx,js,jsx}"]},
        {"name": "narrow-ts-deep", "paths": ["apps/web/**/*.ts"]},
        {"name": "narrow-ts-flat", "paths": ["apps/web/*.ts"]},
        {"name": "char-class", "paths": ["src/[abcdef]*.py"]},
        {"name": "literal-prefix", "paths": ["src/a*.py"]},
    ]
    assert _resolve_module("apps/web/main.ts", brace_mods)["name"] == "narrow-ts-flat"  # type: ignore[index]
    assert _resolve_module("apps/web/sub/page.ts", brace_mods)["name"] == "narrow-ts-deep"  # type: ignore[index]
    assert _resolve_module("apps/web/sub/page.tsx", brace_mods)["name"] == "broad-brace"  # type: ignore[index]
    assert _resolve_module("src/alpha.py", brace_mods)["name"] == "literal-prefix"  # type: ignore[index]
    assert _resolve_module("src/beta.py", brace_mods)["name"] == "char-class"  # type: ignore[index]

    # End-to-end Gate 1 enforcement when broader module precedes narrower module in YAML
    repo = init_git_repo(tmp_path / "vl-l4-gate1")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
modules:
  - name: "api-broad"
    paths: ["services/api/**"]
    allow_imports_from: ["api-broad", "api-core", "infra"]
  - name: "api-core"
    paths: ["services/api/core/**"]
    allow_imports_from: ["api-core"]
  - name: "infra"
    paths: ["services/infra/**"]
    allow_imports_from: ["infra"]
""",
    )
    write_text(repo, "services/__init__.py", "")
    write_text(repo, "services/infra/__init__.py", "")
    write_text(repo, "services/infra/db.py", "DB = 1\n")
    write_text(repo, "services/api/__init__.py", "")
    write_text(repo, "services/api/core/__init__.py", "")
    write_text(repo, "services/api/core/domain.py", "from services.infra.db import DB\n")
    write_text(repo, "services/api/handler.py", "from services.infra.db import DB\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    policy = load_policy(repo, base_ref="main")
    res = run_gate1(repo, policy, [], mode="full")
    hits = {(f.file, f.rule_id) for f in res.findings}
    assert ("services/api/core/domain.py", "arch:no-api-core-to-infra") in hits
    assert not any(f.file == "services/api/handler.py" for f in res.findings)


def test_vl_l4_jsts_tsconfig_extends_chain_override_array_and_cycle_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(js_ts, "_find_depcruise_binary", lambda _root=None: None)
    repo = tmp_path / "vl-l4-extends"

    # Root base tsconfig
    write_text(
        repo,
        "tsconfig.base.json",
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": ".",
                    "paths": {
                        "@shared/*": ["packages/shared/src/*"],
                        "@/*": ["legacy/src/*"],
                    },
                }
            }
        ),
    )
    # Intermediate config extending root (without .json extension!)
    write_text(
        repo,
        "apps/web/tsconfig.common.json",
        json.dumps(
            {
                "extends": "../../tsconfig.base",
                "compilerOptions": {
                    "paths": {
                        "@common/*": ["./common/*"],
                    }
                },
            }
        ),
    )
    # Child tsconfig.app.json overriding `@/*`
    write_text(
        repo,
        "apps/web/tsconfig.app.json",
        json.dumps(
            {
                "extends": "./tsconfig.common.json",
                "compilerOptions": {
                    "paths": {
                        "@/*": ["./src/*"],
                    }
                },
            }
        ),
    )
    write_text(repo, "packages/shared/src/fmt.ts", "export const fmt = 1;\n")
    write_text(repo, "apps/web/common/cfg.ts", "export const cfg = 1;\n")
    write_text(repo, "apps/web/src/store.ts", "export const store = 1;\n")
    write_text(repo, "legacy/src/store.ts", "export const legacyStore = 1;\n")
    write_text(
        repo,
        "apps/web/src/main.ts",
        'import { fmt } from "@shared/fmt";\n'
        'import { cfg } from "@common/cfg";\n'
        'import { store } from "@/store";\n'
        "export const out = [fmt, cfg, store];\n",
    )

    all_files = [
        "tsconfig.base.json",
        "apps/web/tsconfig.common.json",
        "apps/web/tsconfig.app.json",
        "packages/shared/src/fmt.ts",
        "apps/web/common/cfg.ts",
        "apps/web/src/store.ts",
        "legacy/src/store.ts",
        "apps/web/src/main.ts",
    ]
    res = JsTsAdapter().extract_imports(repo, ["apps/web/src/main.ts"], all_files)
    targets = {e.target_file for e in res.edges}
    assert targets == {
        "packages/shared/src/fmt.ts",
        "apps/web/common/cfg.ts",
        "apps/web/src/store.ts",
    }
    assert "legacy/src/store.ts" not in targets

    # TS 5.0 array extends: later entry overrides earlier entry
    write_text(
        repo,
        "arr/base1.json",
        json.dumps({"compilerOptions": {"baseUrl": "./a", "paths": {"@x/*": ["./*"]}}}),
    )
    write_text(
        repo,
        "arr/base2.json",
        json.dumps({"compilerOptions": {"baseUrl": "./b", "paths": {"@x/*": ["./*"]}}}),
    )
    write_text(repo, "arr/tsconfig.json", json.dumps({"extends": ["./base1.json", "./base2.json"]}))
    base_url, aliases = _parse_tsconfig_file(repo / "arr/tsconfig.json", "arr", repo_root=repo)
    assert base_url == "arr/b"
    assert dict(aliases)["@x/*"] == ["arr/b/*"]

    # Cyclic extends must terminate cleanly without RecursionError
    write_text(repo, "cyc/a.json", json.dumps({"extends": "./b.json", "compilerOptions": {"paths": {"@a/*": ["./a/*"]}}}))
    write_text(repo, "cyc/b.json", json.dumps({"extends": "./a.json", "compilerOptions": {"paths": {"@b/*": ["./b/*"]}}}))
    _, cyc_aliases = _parse_tsconfig_file(repo / "cyc/a.json", "cyc", repo_root=repo)
    assert "@a/*" in dict(cyc_aliases) and "@b/*" in dict(cyc_aliases)

    # Path traversal outside repo_root must be ignored
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@evil/*": ["./*"]}}}), encoding="utf-8")
    write_text(repo, "sec/tsconfig.json", json.dumps({"extends": "../../outside.json"}))
    sec_base, sec_aliases = _parse_tsconfig_file(repo / "sec/tsconfig.json", "sec", repo_root=repo)
    assert sec_base is None and sec_aliases == []

    # Child `baseUrl` override re-anchors inherited `paths` from parent tsconfig in another dir
    write_text(
        repo,
        "configs/tsconfig.base.json",
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": ".",
                    "paths": {
                        "@/*": ["src/*"],
                        "@shared/*": ["../packages/shared/src/*"],
                    },
                }
            }
        ),
    )
    write_text(
        repo,
        "apps/portal/tsconfig.json",
        json.dumps({"extends": "../../configs/tsconfig.base.json", "compilerOptions": {"baseUrl": "."}}),
    )
    write_text(repo, "apps/portal/src/infra/db.ts", "export const db = 1;\n")
    write_text(
        repo,
        "apps/portal/src/main.ts",
        'import { db } from "@/infra/db";\nimport { fmt } from "@shared/fmt";\nexport const p = [db, fmt];\n',
    )
    portal_files = [
        "configs/tsconfig.base.json",
        "apps/portal/tsconfig.json",
        "apps/portal/src/infra/db.ts",
        "apps/portal/src/main.ts",
        "packages/shared/src/fmt.ts",
    ]
    portal_res = JsTsAdapter().extract_imports(repo, ["apps/portal/src/main.ts"], portal_files)
    assert {e.target_file for e in portal_res.edges} == {
        "apps/portal/src/infra/db.ts",
        "packages/shared/src/fmt.ts",
    }


def test_vl_l4_depcruise_passes_nearest_tsconfig_and_retries_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "vl-l4-dc"
    write_text(repo, "apps/web/tsconfig.app.json", '{"compilerOptions": {}}\n')
    write_text(repo, "apps/web/src/a.ts", "import './b';\n")
    write_text(repo, "apps/web/src/b.ts", "export const b = 1;\n")
    write_text(repo, "apps/admin/tsconfig.json", '{"compilerOptions": {}}\n')
    write_text(repo, "apps/admin/src/c.ts", "import './d';\n")
    write_text(repo, "apps/admin/src/d.ts", "export const d = 1;\n")
    write_text(repo, "scripts/run.js", "import './lib.js';\n")
    write_text(repo, "scripts/lib.js", "export const lib = 1;\n")

    all_files = [
        "apps/web/tsconfig.app.json",
        "apps/web/src/a.ts",
        "apps/web/src/b.ts",
        "apps/admin/tsconfig.json",
        "apps/admin/src/c.ts",
        "apps/admin/src/d.ts",
        "scripts/run.js",
        "scripts/lib.js",
    ]

    recorded_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        recorded_cmds.append(list(cmd))
        # Simulate apps/admin failing when --ts-config is passed (e.g. missing npm extends),
        # and succeeding on fallback retry without --ts-config
        if "--ts-config" in cmd and "apps/admin/tsconfig.json" in cmd:
            return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="extends not found")
        modules_out = []
        if "apps/web/src/a.ts" in cmd:
            modules_out.append(
                {
                    "source": "apps/web/src/a.ts",
                    "dependencies": [{"module": "./b", "resolved": "apps/web/src/b.ts"}],
                }
            )
        if "apps/admin/src/c.ts" in cmd:
            modules_out.append(
                {
                    "source": "apps/admin/src/c.ts",
                    "dependencies": [{"module": "./d", "resolved": "apps/admin/src/d.ts"}],
                }
            )
        if "scripts/run.js" in cmd:
            modules_out.append(
                {
                    "source": "scripts/run.js",
                    "dependencies": [{"module": "./lib.js", "resolved": "scripts/lib.js"}],
                }
            )
        return subprocess.CompletedProcess(cmd, returncode=0, stdout=json.dumps({"modules": modules_out}), stderr="")

    monkeypatch.setattr(js_ts, "_find_depcruise_binary", lambda _root=None: "depcruise")
    monkeypatch.setattr(js_ts.subprocess, "run", fake_run)

    res = JsTsAdapter().extract_imports(
        repo,
        ["apps/web/src/a.ts", "apps/admin/src/c.ts", "scripts/run.js"],
        all_files,
    )
    assert res.mode == "tool"
    assert {(e.source_file, e.target_file) for e in res.edges} == {
        ("apps/web/src/a.ts", "apps/web/src/b.ts"),
        ("apps/admin/src/c.ts", "apps/admin/src/d.ts"),
        ("scripts/run.js", "scripts/lib.js"),
    }

    # Verify per-dir --ts-config invocation + retry without --ts-config for admin + omission for scripts
    assert any("--ts-config" in c and "apps/web/tsconfig.app.json" in c for c in recorded_cmds)
    assert any("--ts-config" in c and "apps/admin/tsconfig.json" in c for c in recorded_cmds)
    assert any("--ts-config" not in c and "apps/admin/src/c.ts" in c for c in recorded_cmds)
    assert any("--ts-config" not in c and "scripts/run.js" in c for c in recorded_cmds)


# ===========================================================================
# VL-M3: match_path_only & pattern: "\\A" on binary, large (>512KB), and empty files
# ===========================================================================


def test_vl_m3_path_only_rules_catch_binary_large_and_empty_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "vl-m3"
    (repo / "temp").mkdir(parents=True)
    (repo / "temp/video.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42\x00binary")
    (repo / "temp/image.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    (repo / "temp/huge.log").write_bytes(b"A" * (MAX_PATTERN_FILE_BYTES + 1024))
    (repo / "temp/empty.tmp").write_bytes(b"")
    write_text(repo, ".env", "")
    write_text(repo, "secrets/allowed.txt", "# veriloop-allow\nplaceholder=1\n")
    write_text(repo, "secrets/raw.zip", "")
    (repo / "secrets/raw.zip").write_bytes(b"PK\x03\x04\x00\x00binaryzip")

    yaml_text = r"""version: 1
rules:
  - id: "no-temp-files"
    level: "ERROR"
    scope: "added_lines"
    match_path_only: true
    paths: ["temp/**"]
    message: "Do not commit files under temp/."
  - id: "no-dotenv-or-secrets"
    level: "ERROR"
    scope: "file"
    paths: [".env", "secrets/**"]
    pattern: '\A'
    message: "Do not commit secret artifacts."
"""
    rules, _, warnings = parse_pattern_sources([(".veriloop/patterns/paths.yaml", yaml_text)])
    assert not warnings
    assert len(rules) == 2

    # 1. Verify match_path_only rule NEVER invokes _read_text_file_safe
    from veriloop.gates import pattern_engine

    read_calls: list[str] = []
    orig_read = pattern_engine._read_text_file_safe

    def spy_read(full_path: Path) -> str | None:
        read_calls.append(full_path.name)
        return orig_read(full_path)

    monkeypatch.setattr(pattern_engine, "_read_text_file_safe", spy_read)

    # Evaluate ONLY match_path_only rule in added_lines mode with binary/empty diffs (added_lines=[])
    temp_changes = [
        DiffFile(path="temp/video.mp4", status="A", added_lines=[]),
        DiffFile(path="temp/image.png", status="?", added_lines=[]),
        DiffFile(path="temp/huge.log", status="A", added_lines=[]),
        DiffFile(path="temp/empty.tmp", status="A", added_lines=[]),
        DiffFile(path="temp/deleted.mp4", status="D", added_lines=[]),
    ]
    mpo_rule = next(r for r in rules if r.rule_id == "pattern:no-temp-files")
    findings_mpo = evaluate_pattern_rules(repo, None, [mpo_rule], temp_changes, mode="fast")
    assert {f.file for f in findings_mpo} == {
        "temp/video.mp4",
        "temp/image.png",
        "temp/huge.log",
        "temp/empty.tmp",
    }
    assert all(f.line == 1 for f in findings_mpo)
    assert read_calls == [], f"match_path_only must not read file contents; read: {read_calls}"

    # 2. Verify implicit pattern: "\\A" catches empty .env & binary secrets/raw.zip while honoring allow_marker on readable text
    dot_rule = next(r for r in rules if r.rule_id == "pattern:no-dotenv-or-secrets")
    findings_dot = evaluate_pattern_rules(
        repo,
        None,
        [dot_rule],
        [],
        mode="full",
        explicit_paths=[".env", "secrets/allowed.txt", "secrets/raw.zip"],
    )
    assert {(f.file, f.line) for f in findings_dot} == {
        (".env", 1),
        ("secrets/raw.zip", 1),
    }

    # 3. Direct PatternRule with match_path_only=True and compiled=None works cleanly
    direct_rule = PatternRule(
        rule_id="pattern:direct-mpo",
        pattern="",
        match_path_only=True,
        paths=["temp/**"],
    )
    direct_hits = evaluate_pattern_rules(
        repo, None, [direct_rule], [], mode="full", explicit_paths=["temp/video.mp4"]
    )
    assert len(direct_hits) == 1 and direct_hits[0].file == "temp/video.mp4"


# ===========================================================================
# VL-M4: Python docstring stripping with AST under strip_comments=True
# ===========================================================================


def test_vl_m4_python_docstring_stripping_preserves_lines_unicode_and_real_strings(
    tmp_path: Path,
) -> None:
    py_src = (
        '"""Module docstring example:\n'
        "eval('doc_module_example')\n"
        '"""\n'
        "\n"
        "class Runner:\n"
        '    """中文类文档: eval("doc_class_example")"""\n'
        "\n"
        "    def run(self):\n"
        '        """Method doc: eval("doc_method")"""\n'
        '        sql = "SELECT eval(1) FROM jobs"\n'
        '        return sql\n'
        "\n"
        "async def arun():\n"
        '    """Async doc: eval("doc_async")"""\n'
        '    return f"""{eval("live_fstring")}"""\n'
        "\n"
        'def inline_fn(): """中文内联 eval("doc_inline")"""; eval("live_same_line")\n'
    )

    processed = preprocess_source_for_pattern(
        py_src, "svc/runner.py", strip_comments=True, strip_strings=False
    )
    # Exact line count preserved
    assert processed.count("\n") == py_src.count("\n")
    # All genuine docstrings stripped
    assert "doc_module_example" not in processed
    assert "doc_class_example" not in processed
    assert "doc_method" not in processed
    assert "doc_async" not in processed
    assert "doc_inline" not in processed
    # Real string assignments, f-strings, and trailing same-line code MUST survive
    assert '"SELECT eval(1) FROM jobs"' in processed
    assert 'eval("live_fstring")' in processed
    assert 'eval("live_same_line")' in processed

    # Verify exact line numbers through full pattern evaluation
    write_text(tmp_path, "svc/runner.py", py_src)
    rules, _, warnings = parse_pattern_sources(
        [
            (
                ".veriloop/patterns/eval.yaml",
                'rules:\n  - id: "no-eval"\n    scope: "file"\n    strip_comments: true\n    pattern: \'\\beval\\s*\\(\'\n',
            )
        ]
    )
    assert not warnings
    findings = evaluate_pattern_rules(
        tmp_path, None, rules, [], mode="full", explicit_paths=["svc/runner.py"]
    )
    # Matches must occur on exact lines: line 10 (sql string), line 15 (f-string), line 17 (same-line call)
    assert sorted(f.line for f in findings) == [10, 15, 17]

    # Invalid Python syntax gracefully falls back to `#` comment stripping without crashing
    broken_py = "def broken(:\n    # eval('in_comment')\n    eval('in_code')\n"
    broken_proc = preprocess_source_for_pattern(
        broken_py, "svc/broken.py", strip_comments=True, strip_strings=False
    )
    assert "in_comment" not in broken_proc
    assert "eval('in_code')" in broken_proc

    # UTF-8 BOM-prefixed Python file strips module docstring cleanly
    bom_py = '\ufeff"""BOM docstring eval("ignored")"""\nval = eval("live")\n'
    bom_proc = preprocess_source_for_pattern(
        bom_py, "svc/bom.py", strip_comments=True, strip_strings=False
    )
    assert "ignored" not in bom_proc
    assert 'eval("live")' in bom_proc

    # Non-newline Unicode/form-feed line separators (`\f`, `\u2028`) must not desync AST line indices
    ff_py = (
        'sep = "\\f\\u2028"\n'
        "def helper():\n"
        '    """Docstring eval("ignored_after_ff")"""\n'
        '    return eval("live_after_ff")\n'
    )
    # Also test literal form-feed / U+2028 characters inside a string on line 1
    ff_literal_py = (
        'sep = "\f\u2028"\n'
        "def helper():\n"
        '    """Docstring eval("ignored_after_ff")"""\n'
        '    return eval("live_after_ff")\n'
    )
    for sample_src in (ff_py, ff_literal_py):
        ff_proc = preprocess_source_for_pattern(
            sample_src, "svc/ff.py", strip_comments=True, strip_strings=False
        )
        assert "ignored_after_ff" not in ff_proc
        assert 'eval("live_after_ff")' in ff_proc


# ===========================================================================
# VL-M9: preset:secrets allow_marker & bounds, silent-exceptions defaults, preview scope notice
# ===========================================================================


def test_vl_m9_secrets_disallow_inline_allow_marker_by_default_and_expanded_tokens(
    tmp_path: Path,
) -> None:
    # Build synthetic secret fixtures dynamically so VCS secret scanners never flag test source.
    tok_sk = "sk-" + "1234567890abcdef1234567890abcdef"
    tok_stripe = "sk_" + "live_" + "51AbCdEfGhIjKlMnOpQrStUv"
    tok_ghp = "ghp" + "_1234567890abcdefghij123456"
    tok_ghpat = "github_" + "pat_" + "11AAAAAA0123456789_abcdefghijklmnop"
    tok_aws = "ASIA" + "IOSFODNN7EXAMPLE"
    write_text(
        tmp_path,
        "src/leaks.py",
        "# veriloop-allow\n"
        f'K_32 = "{tok_sk}"  # veriloop-allow\n'
        f'K_STRIPE = "{tok_stripe}"\n'
        f'K_GHP = "{tok_ghp}"\n'
        f'K_GHPAT = "{tok_ghpat}"\n'
        f'K_AWS_STS = "{tok_aws}"\n',
    )
    write_text(
        tmp_path,
        "src/safe.py",
        'JOB = "task-proj-1234567890abcdefghijklmnop"\n'
        'CSS = "sk-very-long-hyphenated-css-class-name"\n'
        'SHORT = "sk-12345"\n',
    )

    # 1. Default preset:secrets ignores inline `veriloop-allow` comments!
    rules_def, _, warnings_def = parse_pattern_sources(
        [(".veriloop/patterns/p.yaml", "presets:\n  - secrets\n")]
    )
    assert not warnings_def
    hits_def = evaluate_pattern_rules(
        tmp_path,
        None,
        rules_def,
        [],
        mode="full",
        explicit_paths=["src/leaks.py", "src/safe.py"],
    )
    assert not any(f.file == "src/safe.py" for f in hits_def)
    hit_lines = sorted(f.line for f in hits_def)
    assert hit_lines == [2, 3, 4, 5, 6]

    # 2. Explicit preset object override can re-enable allow_marker if desired
    rules_ovr, _, warnings_ovr = parse_pattern_sources(
        [
            (
                ".veriloop/patterns/p.yaml",
                'presets:\n  - name: secrets\n    allow_marker: "veriloop-allow"\n',
            )
        ]
    )
    assert not warnings_ovr
    hits_ovr = evaluate_pattern_rules(
        tmp_path,
        None,
        rules_ovr,
        [],
        mode="full",
        explicit_paths=["src/leaks.py"],
    )
    # Line 2 has `# veriloop-allow` (on line 1 and line 2) -> exempted ONLY under explicit override;
    # line 2's trailing inline comment must NOT bleed over to exempt line 3!
    assert sorted(f.line for f in hits_ovr) == [3, 4, 5, 6]

    # Standalone comment on previous line DOES exempt the immediately following line
    write_text(
        tmp_path,
        "src/prev_comment.py",
        "# veriloop-allow: justified\n"
        'eval("allowed_by_prev_comment")\n'
        'eval("allowed_inline")  # veriloop-allow\n'
        'eval("must_not_be_exempted_by_prev_inline_comment")\n',
    )
    eval_rules, _, _ = parse_pattern_sources(
        [
            (
                ".veriloop/patterns/e.yaml",
                'rules:\n  - id: "no-eval"\n    scope: "file"\n    pattern: \'\\beval\\s*\\(\'\n',
            )
        ]
    )
    eval_hits = evaluate_pattern_rules(
        tmp_path, None, eval_rules, [], mode="full", explicit_paths=["src/prev_comment.py"]
    )
    assert [f.line for f in eval_hits] == [4]

    # Tightened standalone comment detection rejects mixed code+comment lines on line N-1
    from veriloop.gates.pattern_engine import _is_standalone_comment_line

    assert _is_standalone_comment_line("# veriloop-allow")
    assert _is_standalone_comment_line("  // veriloop-allow")
    assert _is_standalone_comment_line("/* veriloop-allow */")
    assert _is_standalone_comment_line(" * veriloop-allow: see https://example.com")
    assert _is_standalone_comment_line("<!-- veriloop-allow -->")
    assert not _is_standalone_comment_line("/* veriloop-allow */ code() /* tail */")
    assert not _is_standalone_comment_line("*/ code() // veriloop-allow")
    assert not _is_standalone_comment_line("* expr)  # veriloop-allow")
    assert not _is_standalone_comment_line("<!-- veriloop-allow --> <div/> <!-- tail -->")


def test_vl_m9_silent_exceptions_default_test_excludes_and_scope_relaxed_meta(
    tmp_path: Path,
) -> None:
    repo = init_git_repo(tmp_path / "vl-m9-se")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/patterns/rules.yaml",
        """version: 1
presets:
  - name: silent-exceptions
    exclude_paths: ["legacy/**"]
rules:
  - id: "no-print-added"
    scope: "added_lines"
    pattern: '\\bprint\\s*\\('
  - id: "no-eval-file"
    scope: "file"
    pattern: '\\beval\\s*\\('
""",
    )
    py_bad = "try:\n    work()\nexcept ValueError:\n    pass\n"
    ts_bad = "try { work(); } catch (e) {}\n"
    java_bad = "class T { void f() { try { work(); } catch (Exception e) {} } }\n"

    write_text(repo, "src/app.py", py_bad)
    write_text(repo, "web/app.ts", ts_bad)
    write_text(repo, "tests/test_app.py", py_bad)
    write_text(repo, "services/api/tests/test_api.py", py_bad)
    write_text(repo, "web/__tests__/app.test.ts", ts_bad)
    write_text(repo, "src/test/java/T.java", java_bad)
    write_text(repo, "svc/src/test/java/T.java", java_bad)
    write_text(repo, "legacy/old.py", py_bad)

    all_paths = [
        "src/app.py",
        "web/app.ts",
        "tests/test_app.py",
        "services/api/tests/test_api.py",
        "web/__tests__/app.test.ts",
        "src/test/java/T.java",
        "svc/src/test/java/T.java",
        "legacy/old.py",
    ]
    policy = load_policy(repo, base_ref=None)

    # Preview mode (`use_working_tree=True`, `explicit_paths` set, empty `changes`)
    findings, meta, warnings = run_pattern_engine(
        repo,
        policy,
        [],
        mode="full",
        all_files=all_paths,
        use_working_tree=True,
        explicit_paths=all_paths,
    )
    assert not warnings
    se_files = {f.file for f in findings if f.rule_id.startswith("preset:silent-exceptions:")}
    assert se_files == {"src/app.py", "web/app.ts"}

    # Preview mode MUST report all scope=="added_lines" rule IDs in meta["scope_relaxed_rule_ids"]
    assert meta["scope_relaxed_rule_ids"] == [
        "pattern:no-print-added",
        "preset:silent-exceptions:empty-catch",
        "preset:silent-exceptions:python-except-pass",
    ]

    # Non-preview mode (`explicit_paths=None`) must NOT report relaxed rule IDs
    _, meta_norm, _ = run_pattern_engine(
        repo,
        policy,
        [],
        mode="fast",
        all_files=all_paths,
        use_working_tree=False,
        explicit_paths=None,
    )
    assert meta_norm["scope_relaxed_rule_ids"] == []


# ===========================================================================
# VL-L1: Gate 4 round-robin unchanged peers, SEC-1 hint fix, expanded signals
# ===========================================================================


def test_vl_l1_gate4_round_robin_peers_remediation_hint_and_expanded_signals(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "vl-l1-g4")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
contract_groups:
  - name: "order-contract"
    watch_globs:
      - "db/migrations/**"
      - "backend/dto/**"
      - "worker/types/**"
      - "frontend/api/**"
""",
    )
    # 25 SQL migration files in layer 1 (previously crowded out all other layers!)
    for idx in range(1, 26):
        write_text(repo, f"db/migrations/V{idx:03d}__step.sql", "SELECT 1;\n")
    write_text(repo, "backend/dto/order.py", "class OrderRequest:\n    pass\n")
    write_text(repo, "backend/dto/status.py", "ERROR_CODE = 1\n")
    write_text(repo, "worker/types/order.mjs", "export const ORDER_STATUS = 'OK';\n")
    write_text(repo, "frontend/api/orders.ts", "export function fetchOrders() { return []; }\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/contract")
    write_text(
        repo,
        "frontend/api/orders.ts",
        "export const ORDER_ERROR_CODES = ['TIMEOUT'];\n"
        "export function isInfraError(err: { status: number; error_code: string }) {\n"
        "  return err.status === 503;\n"
        "}\n",
    )

    changes = collect_changes(repo, "main")
    policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})
    res, pairs = run_gate4(repo, policy, changes)

    assert res.status == "warn"
    assert len(pairs) == 1
    pair = pairs[0]

    # Round-robin: top-5 preview and top-20 list MUST include files from ALL 3 unchanged layers!
    top5 = pair["unchanged_peer_files"][:5]
    assert any(p.startswith("db/migrations/") for p in top5)
    assert any(p.startswith("backend/dto/") for p in top5)
    assert any(p.startswith("worker/types/") for p in top5)
    assert len(pair["unchanged_peer_files"]) <= 20
    assert set(pair["unchanged_by_layer"].keys()) == {
        "db/migrations/**",
        "backend/dto/**",
        "worker/types/**",
    }

    # Remediation hint MUST NOT tell agent to update `.veriloop/rules/cross-layer-contracts.md`
    assert len(res.findings) == 1
    hint = res.findings[0].remediation_hint
    assert "update `.veriloop/rules/cross-layer-contracts.md`" not in hint
    assert "against `.veriloop/rules/cross-layer-contracts.md`" in hint
    assert "/aicr" in hint

    # Expanded signals detected real contract changes in orders.ts
    assert pair["signals"], "Expected expanded contract signals to match real TS contract diff"
    sig_joined = " ".join(pair["signals"])
    assert "isInfraError" in sig_joined or "error_code" in sig_joined

    # Direct verification of expanded contract signals vs trivial code
    positive_samples = [
        'status: "FAILED"',
        'error_code = "E_TIMEOUT"',
        "export function isInfraError(e) {}",
        "HTTP_422",
        "res.status(503).json({})",
        "@JsonProperty(\"user_id\")",
        "name: str = Field(max_length=64)",
        "email = Column(String(128))",
        "public record OrderDto(String id) {}",
        "class CreateOrderRequest(BaseModel):",
        "export const API_VERSION = 'v2';",
        'UserID string `json:"user_id"`',
        "const MAX_PAYLOAD_BYTES = 4096;",
    ]
    for sample in positive_samples:
        assert _CONTRACT_SIGNAL_RE.search(sample), f"Expected contract signal match for: {sample!r}"

    trivial_samples = [
        "const i = 0;",
        "let label = 'hello';",
        "return x + 1;",
        "for item in items:",
        "chunk = text[:i]",
        "head = entries[:5]",
    ]
    for sample in trivial_samples:
        assert not _CONTRACT_SIGNAL_RE.search(sample), f"Unexpected signal match on trivial line: {sample!r}"


def test_vl_h2_veriloop_own_adapters_package_has_zero_intra_module_cycles() -> None:
    """Verify moving adapter registry into adapters/__init__.py eliminates all intra-module cycles."""
    from veriloop.adapters import get_registered_adapters
    from veriloop.adapters.python_ast import PythonAstAdapter
    from veriloop.gates.gate1_arch import _find_cycles

    repo_root = Path(__file__).resolve().parent.parent
    adapter_files = sorted(
        f"src/veriloop/adapters/{p.name}"
        for p in (repo_root / "src" / "veriloop" / "adapters").glob("*.py")
    )
    res = PythonAstAdapter().extract_imports(repo_root, adapter_files, adapter_files)
    graph: dict[str, set[str]] = {}
    for edge in res.edges:
        if edge.source_file in adapter_files and edge.target_file in adapter_files:
            graph.setdefault(edge.source_file, set()).add(edge.target_file)
    assert _find_cycles(graph) == []
    assert [a.name for a in get_registered_adapters()][:4] == [
        "python_ast",
        "js_ts",
        "go_list",
        "java_kotlin",
    ]
