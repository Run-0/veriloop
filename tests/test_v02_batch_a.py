"""Regression tests for Veriloop v0.2.0 Batch A (A1-A9 bug fixes & Monorepo adapters)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from veriloop.adapters.go_list import GoListAdapter
from veriloop.adapters.java_kotlin import JavaKotlinAdapter
from veriloop.adapters.js_ts import JsTsAdapter
from veriloop.adapters.python_ast import PythonAstAdapter
from veriloop.config import load_policy
from veriloop.gates.gate1_arch import run_gate1
from veriloop.gates.gate2_integrity import run_gate2
from veriloop.gates.gate3_scope import _extract_new_deps_from_diff
from veriloop.git_utils import DiffFile, collect_changes
from veriloop.review.cross_model import invoke_reviewer_cmd, run_cross_model_review
from tests.conftest import git, init_git_repo, write_text

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_a1_gate1_forbid_imports_from_blacklist_and_precedence(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "a1-forbid")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
modules:
  - name: "adapters"
    paths: ["src/adapters/**"]
    forbid_imports_from: ["workflows"]
  - name: "workflows"
    paths: ["src/workflows/**"]
    allow_imports_from: ["adapters", "shared"]
  - name: "shared"
    paths: ["src/shared/**"]
    allow_imports_from: []
""",
    )
    write_text(repo, "src/shared/util.py", "VAL = 1\n")
    write_text(repo, "src/workflows/flow.py", "FLOW = 1\n")
    write_text(repo, "src/adapters/ok.py", "from src.shared.util import VAL\n")
    write_text(repo, "src/adapters/bad.py", "from src.workflows.flow import FLOW\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    policy = load_policy(repo, base_ref="main")
    res = run_gate1(repo, policy, [], mode="full")
    rule_ids = {(f.file, f.rule_id) for f in res.findings}
    # Pure blacklist: adapters -> shared must NOT fail; adapters -> workflows MUST fail
    assert ("src/adapters/bad.py", "arch:forbid-adapters-to-workflows") in rule_ids
    assert not any(f.file == "src/adapters/ok.py" for f in res.findings)


def test_a2_gate1_fast_counts_only_supported_source_files(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "a2-count")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
fast_full_graph_max_source_files: 10
modules:
  - name: "a"
    paths: ["src/a/**"]
    allow_imports_from: ["a", "b"]
  - name: "b"
    paths: ["src/b/**"]
    allow_imports_from: ["a", "b"]
""",
    )
    write_text(repo, "src/a/one.py", "from src.b.two import Y\nX = 1\n")
    write_text(repo, "src/b/two.py", "Y = 2\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/cycle")
    write_text(repo, "src/b/two.py", "from src.a.one import X\nY = X\n")
    changes = collect_changes(repo, "main")
    policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})

    # Pass 400 non-source asset files alongside the 2 Python files; fast mode must STILL detect the cycle
    all_files = ["src/a/one.py", "src/b/two.py"] + [f"assets/img_{i}.png" for i in range(400)]
    res = run_gate1(repo, policy, changes, mode="fast", all_files=all_files)
    assert any(f.rule_id == "arch:circular-module-dependency" for f in res.findings)


def test_a3_gate2_respects_block_deleted_tests_without_tag_false(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "a3-deltest")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
test_integrity:
  enabled: true
  test_globs: ["tests/**"]
  block_deleted_tests_without_tag: false
""",
    )
    write_text(repo, "tests/test_sample.py", "def test_ok():\n    assert 1 == 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/drop-test")
    (repo / "tests/test_sample.py").unlink()

    changes = collect_changes(repo, "main")
    policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})
    res = run_gate2(repo, policy, changes, base_ref="main")
    assert res.status == "warn"
    assert any(
        f.rule_id == "integrity:deleted-test-warning" and f.level == "WARNING" and f.escalate_to_signoff
        for f in res.findings
    )
    assert not any(f.level == "ERROR" for f in res.findings)


def test_a4_cargo_subtable_and_malformed_pom_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = init_git_repo(tmp_path / "a4-edge")
    write_text(repo, "Cargo.toml", '[package]\nname = "demo"\n\n[dependencies]\nserde = "1.0"\n')
    write_text(repo, "pom.xml", "<project><dependencies></dependencies></project>\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    write_text(
        repo,
        "Cargo.toml",
        '[package]\nname = "demo"\n\n[dependencies]\nserde = "1.0"\n\n[dependencies.anyhow]\nversion = "1.0"\n',
    )
    write_text(repo, "pom.xml", "<project><dependencies><dependency><artifactId>broken-xml")

    monkeypatch.setattr("veriloop.gates.gate3_scope.tomllib", None)
    changes = {c.path: c for c in collect_changes(repo, "main")}
    cargo_deps = _extract_new_deps_from_diff(repo, changes["Cargo.toml"], "main")
    assert any("anyhow@1.0" in d for d in cargo_deps)
    pom_deps = _extract_new_deps_from_diff(repo, changes["pom.xml"], "main")
    assert pom_deps == []  # Malformed unclosed tag doesn't crash


def test_a5_js_ts_sfc_monorepo_nearest_aliases_and_explicit_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "a5-mono"
    # Two independent frontend apps in arbitrary monorepo paths, both using `@/`
    write_text(
        repo,
        "apps/web/tsconfig.json",
        '{"files": [], "references": [{"path": "./tsconfig.app.json"}]}\n',
    )
    write_text(
        repo,
        "apps/web/tsconfig.app.json",
        '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}\n',
    )
    write_text(repo, "apps/web/src/api/client.ts", "export const webApi = 1;\n")
    write_text(
        repo,
        "apps/web/src/App.vue",
        """<template>
  <!-- <script>import fake from '@/api/client'</script> -->
  <div>Hello</div>
</template>
<script setup lang="ts">
import { webApi } from '@/api/client'
console.log(webApi)
</script>
""",
    )

    write_text(
        repo,
        "apps/admin/vite.config.ts",
        """import { fileURLToPath, URL } from 'node:url'
export default {
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
      '#shared': path.resolve(__dirname, '../../packages/shared/src'),
    }
  }
}
""",
    )
    write_text(repo, "apps/admin/src/store.ts", "export const adminStore = 1;\n")
    write_text(repo, "packages/shared/src/fmt.ts", "export const fmt = (x: string) => x;\n")
    write_text(
        repo,
        "apps/admin/src/Panel.svelte",
        """<script lang="ts">
import { adminStore } from '@/store'
import { fmt } from '#shared/fmt'
</script>
<p>{fmt(String(adminStore))}</p>
""",
    )

    all_files = [
        "apps/web/tsconfig.json",
        "apps/web/tsconfig.app.json",
        "apps/web/src/api/client.ts",
        "apps/web/src/App.vue",
        "apps/admin/vite.config.ts",
        "apps/admin/src/store.ts",
        "apps/admin/src/Panel.svelte",
        "packages/shared/src/fmt.ts",
    ]
    monkeypatch.setattr("veriloop.adapters.js_ts._find_depcruise_binary", lambda _root=None: None)
    adapter = JsTsAdapter()
    res = adapter.extract_imports(repo, ["apps/web/src/App.vue", "apps/admin/src/Panel.svelte"], all_files)

    edges = {(e.source_file, e.target_file, e.line) for e in res.edges}
    assert ("apps/web/src/App.vue", "apps/web/src/api/client.ts", 6) in edges
    assert ("apps/admin/src/Panel.svelte", "apps/admin/src/store.ts", 2) in edges
    assert ("apps/admin/src/Panel.svelte", "packages/shared/src/fmt.ts", 3) in edges
    # Ensure HTML-commented script on line 2 was NOT parsed
    assert not any(e.source_file == "apps/web/src/App.vue" and e.line == 2 for e in res.edges)

    # Array-style vite resolve.alias test
    write_text(
        repo,
        "apps/portal/vite.config.js",
        "export default { resolve: { alias: [{ find: '@p', replacement: path.resolve(__dirname, 'src') }] } }\n",
    )
    write_text(repo, "apps/portal/src/home.ts", "export const home = 1;\n")
    write_text(repo, "apps/portal/src/index.ts", "import { home } from '@p/home'\n")
    res_arr = adapter.extract_imports(
        repo,
        ["apps/portal/src/index.ts"],
        all_files + ["apps/portal/vite.config.js", "apps/portal/src/home.ts", "apps/portal/src/index.ts"],
    )
    assert any(e.target_file == "apps/portal/src/home.ts" for e in res_arr.edges)

    # Explicit path_aliases override via Gate 1
    write_text(repo, "custom/lib/mod.ts", "export const customMod = 1;\n")
    write_text(repo, "apps/web/src/use_custom.ts", "import { customMod } from '~custom/mod'\n")
    res2 = adapter.extract_imports(
        repo,
        ["apps/web/src/use_custom.ts"],
        all_files + ["custom/lib/mod.ts", "apps/web/src/use_custom.ts"],
        path_aliases={"~custom/": "custom/lib/"},
    )
    assert any(e.target_file == "custom/lib/mod.ts" for e in res2.edges)


def test_a6_java_kotlin_comments_long_license_and_wildcard_dirs(tmp_path: Path) -> None:
    repo = tmp_path / "a6-jvm"
    long_license = "/*\n" + (" * Copyright line\n" * 300) + " */\n"
    write_text(
        repo,
        "mod-a/src/main/java/com/acme/shared/Foo.java",
        long_license + "package com.acme.shared;\npublic class Foo {}\n",
    )
    write_text(
        repo,
        "mod-b/src/main/java/com/acme/shared/Bar.java",
        "package com.acme.shared;\npublic class Bar {}\n",
    )
    write_text(
        repo,
        "app/src/main/java/com/acme/app/Main.java",
        """// import com.acme.shared.FakeInLineComment;
/*
 * import com.acme.shared.FakeInBlockComment;
 */
package com.acme.app;
import com.acme.shared.*;
public class Main {
    String s = "import com.acme.shared.FakeInString;";
}
""",
    )
    all_files = [
        "mod-a/src/main/java/com/acme/shared/Foo.java",
        "mod-b/src/main/java/com/acme/shared/Bar.java",
        "app/src/main/java/com/acme/app/Main.java",
    ]
    res = JavaKotlinAdapter().extract_imports(repo, ["app/src/main/java/com/acme/app/Main.java"], all_files)
    targets = {e.target_file for e in res.edges}
    assert targets == {
        "mod-a/src/main/java/com/acme/shared/Foo.java",
        "mod-b/src/main/java/com/acme/shared/Bar.java",
    }
    assert all(e.line == 6 for e in res.edges)


def test_a7_cross_model_no_retry_on_nonzero_and_partial_role_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Non-zero exit must NOT retry
    calls = {"count": 0}

    def fake_run_fail(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls["count"] += 1
        return subprocess.CompletedProcess(args=["fake"], returncode=2, stdout="", stderr="auth failed")

    monkeypatch.setattr("veriloop.review.cross_model.subprocess.run", fake_run_fail)
    with pytest.raises(RuntimeError, match="exited with 2"):
        invoke_reviewer_cmd("fake-cli", "prompt", tmp_path, retries=1)
    assert calls["count"] == 1

    # 2. Exit 0 with invalid JSON DOES retry once and succeeds on second attempt
    calls2 = {"count": 0}

    def fake_run_json_retry(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls2["count"] += 1
        out = "not json" if calls2["count"] == 1 else '{"ok": true}'
        return subprocess.CompletedProcess(args=["fake"], returncode=0, stdout=out, stderr="")

    monkeypatch.setattr("veriloop.review.cross_model.subprocess.run", fake_run_json_retry)
    assert invoke_reviewer_cmd("fake-cli", "prompt", tmp_path, retries=1) == {"ok": True}
    assert calls2["count"] == 2
    monkeypatch.undo()

    # 3. Single role crash in run_cross_model_review degrades to partial coverage instead of aborting
    repo = init_git_repo(tmp_path / "a7-partial")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, "app.py", "def f():\n    return 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    bundle_path = write_text(
        repo,
        ".veriloop/reports/review-bundle.json",
        json.dumps({"quick_mode_eligible": False, "changed_files": [{"path": "app.py"}]}),
    )

    def fake_invoke(cmd: str, prompt: str, cwd: Path, **kwargs: object) -> dict[str, object]:
        if "rule-auditor" in prompt.lower() or "rule/pitfall" in prompt.lower():
            raise RuntimeError("transient timeout")
        return {"suspicions": []}

    monkeypatch.setattr("veriloop.review.cross_model.invoke_reviewer_cmd", fake_invoke)
    report = run_cross_model_review(repo, bundle_path, reviewer_cmd="dummy", base="main")
    assert "aicr-rule-auditor" in report["coverage"]["failed_roles"]
    assert "Failed Reviewer Roles" in report["markdown"]


def test_a8_agents_and_packaged_prompts_are_byte_identical() -> None:
    agents_dir = REPO_ROOT / "agents"
    prompts_dir = REPO_ROOT / "src" / "veriloop" / "prompts"
    agent_files = sorted(p.name for p in agents_dir.glob("aicr-*.md"))
    prompt_files = sorted(p.name for p in prompts_dir.glob("aicr-*.md"))
    assert agent_files and agent_files == prompt_files
    for name in agent_files:
        assert (agents_dir / name).read_bytes() == (prompts_dir / name).read_bytes(), f"Drift in {name}"


def test_a9_python_monorepo_isolated_roots_and_go_multi_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Python Monorepo: two services both owning `app/models.py` + `src/` layout + shared root fallback
    py_repo = tmp_path / "a9-py"
    write_text(py_repo, "services/billing/pyproject.toml", '[project]\nname = "billing"\n')
    write_text(py_repo, "services/billing/app/__init__.py", "")
    write_text(py_repo, "services/billing/app/models.py", "class Invoice: pass\n")
    write_text(
        py_repo,
        "services/billing/app/main.py",
        "from app.models import Invoice\nfrom shared.common import TAG\n",
    )

    write_text(py_repo, "services/orders/pyproject.toml", '[project]\nname = "orders"\n')
    write_text(py_repo, "services/orders/app/__init__.py", "")
    write_text(py_repo, "services/orders/app/models.py", "class Order: pass\n")
    write_text(py_repo, "services/orders/app/main.py", "from app.models import Order\nfrom . import models\n")

    write_text(py_repo, "services/api/pyproject.toml", '[project]\nname = "api"\n')
    write_text(py_repo, "services/api/src/myapi/__init__.py", "")
    write_text(py_repo, "services/api/src/myapi/db.py", "DB = 1\n")
    write_text(py_repo, "services/api/src/myapi/routes.py", "from myapi.db import DB\n")

    write_text(py_repo, "shared/common.py", 'TAG = "v1"\n')

    all_py = [
        "services/billing/pyproject.toml",
        "services/billing/app/__init__.py",
        "services/billing/app/models.py",
        "services/billing/app/main.py",
        "services/orders/pyproject.toml",
        "services/orders/app/__init__.py",
        "services/orders/app/models.py",
        "services/orders/app/main.py",
        "services/api/pyproject.toml",
        "services/api/src/myapi/__init__.py",
        "services/api/src/myapi/db.py",
        "services/api/src/myapi/routes.py",
        "shared/common.py",
    ]
    py_res = PythonAstAdapter().extract_imports(
        py_repo,
        ["services/billing/app/main.py", "services/orders/app/main.py", "services/api/src/myapi/routes.py"],
        all_py,
    )
    py_edges = {(e.source_file, e.target_file) for e in py_res.edges}
    assert ("services/billing/app/main.py", "services/billing/app/models.py") in py_edges
    assert ("services/billing/app/main.py", "shared/common.py") in py_edges
    assert ("services/orders/app/main.py", "services/orders/app/models.py") in py_edges
    assert ("services/api/src/myapi/routes.py", "services/api/src/myapi/db.py") in py_edges
    # Crucial: ZERO cross-service collision between billing and orders!
    assert ("services/orders/app/main.py", "services/billing/app/models.py") not in py_edges
    assert ("services/billing/app/main.py", "services/orders/app/models.py") not in py_edges

    # 2. Go multi-module discovery (no root go.mod; nested services + vendor skipped)
    go_repo = tmp_path / "a9-go"
    write_text(go_repo, "services/auth/go.mod", "module example.com/auth\n")
    write_text(go_repo, "services/auth/cmd/main.go", "package main\n")
    write_text(go_repo, "services/auth/internal/tok.go", "package internal\n")
    write_text(go_repo, "services/pay/go.mod", "module example.com/pay\n")
    write_text(go_repo, "services/pay/main.go", "package main\n")
    write_text(go_repo, "vendor/thirdparty/go.mod", "module thirdparty\n")

    invoked_cwds: list[Path] = []

    def fake_go_run(cmd: list[str], cwd: Path, **kwargs: object) -> subprocess.CompletedProcess[str]:
        invoked_cwds.append(Path(cwd))
        if cwd.name == "auth":
            pkgs = [
                {
                    "ImportPath": "example.com/auth/cmd",
                    "Dir": str(go_repo / "services/auth/cmd"),
                    "GoFiles": ["main.go"],
                    "Imports": ["example.com/auth/internal"],
                },
                {
                    "ImportPath": "example.com/auth/internal",
                    "Dir": str(go_repo / "services/auth/internal"),
                    "GoFiles": ["tok.go"],
                    "Imports": [],
                },
            ]
            return subprocess.CompletedProcess(
                args=cmd, returncode=0, stdout="\n".join(json.dumps(p) for p in pkgs), stderr=""
            )
        # Simulate partial failure on `pay` module; `auth` edges must still succeed
        return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="broken")

    monkeypatch.setattr("veriloop.adapters.go_list.shutil.which", lambda _name: "go")
    monkeypatch.setattr("veriloop.adapters.go_list.subprocess.run", fake_go_run)

    go_all = [
        "services/auth/go.mod",
        "services/auth/cmd/main.go",
        "services/auth/internal/tok.go",
        "services/pay/go.mod",
        "services/pay/main.go",
        "vendor/thirdparty/go.mod",
    ]
    go_res = GoListAdapter().extract_imports(go_repo, ["services/auth/cmd/main.go"], go_all)
    assert go_res.mode == "tool"
    assert {(e.source_file, e.target_file) for e in go_res.edges} == {
        ("services/auth/cmd/main.go", "services/auth/internal/tok.go")
    }
    assert len(invoked_cwds) == 2
    assert all("vendor" not in str(p) for p in invoked_cwds)
