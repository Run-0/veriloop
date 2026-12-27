"""Unit tests for PythonAstAdapter, JsTsAdapter, and Gate 1 architecture checks."""

from __future__ import annotations

from pathlib import Path

from veriloop.adapters.js_ts import JsTsAdapter
from veriloop.adapters.python_ast import PythonAstAdapter
from veriloop.gates.runner import run_check
from tests.conftest import git, init_git_repo, write_text


def test_python_ast_adapter_absolute_and_relative_imports(tmp_path: Path) -> None:
    repo = tmp_path / "pyrepo"
    write_text(repo, "backend/__init__.py", "")
    write_text(repo, "backend/infra/__init__.py", "")
    write_text(repo, "backend/infra/db.py", "def conn(): return 1\n")
    write_text(repo, "backend/domain/__init__.py", "")
    write_text(
        repo,
        "backend/domain/service.py",
        "from backend.infra.db import conn\nfrom ..infra import db\n",
    )

    all_files = [
        "backend/__init__.py",
        "backend/infra/__init__.py",
        "backend/infra/db.py",
        "backend/domain/__init__.py",
        "backend/domain/service.py",
    ]
    res = PythonAstAdapter().extract_imports(repo, ["backend/domain/service.py"], all_files)
    assert res.mode == "ast"
    targets = {(e.source_file, e.target_file) for e in res.edges}
    assert ("backend/domain/service.py", "backend/infra/db.py") in targets


def test_js_ts_adapter_fallback_with_tsconfig_paths_and_comments(tmp_path: Path) -> None:
    repo = tmp_path / "tsrepo"
    write_text(
        repo,
        "tsconfig.json",
        """
{
  // JSONC comment allowed
  "compilerOptions": {
    "baseUrl": ".",
    "paths": {
      "@infra/*": ["src/infra/*"],
    },
  },
}
""",
    )
    write_text(repo, "src/infra/db.ts", "export const db = {};\n")
    write_text(repo, "src/shared/util.ts", "export const ok = true;\n")
    write_text(
        repo,
        "src/domain/order.ts",
        """
// import { fake } from "@infra/db";
/* import { alsoFake } from "../infra/db"; */
import { db } from "@infra/db";
import { ok } from "../shared/util";
export const x = [db, ok];
""",
    )
    all_files = ["src/infra/db.ts", "src/shared/util.ts", "src/domain/order.ts"]
    res = JsTsAdapter().extract_imports(repo, ["src/domain/order.ts"], all_files)
    assert res.mode == "fallback"
    edges_by_target = {e.target_file: e.line for e in res.edges}
    assert edges_by_target["src/infra/db.ts"] == 4
    assert edges_by_target["src/shared/util.ts"] == 5


def test_gate1_skips_in_lite_and_catches_violation_cycle_and_unregistered_dir(tmp_path: Path) -> None:
    # 1. Lite repo gracefully skips Gate 1
    lite_repo = init_git_repo(tmp_path / "lite")
    write_text(lite_repo, ".veriloop/profile.yaml", "version: 1\ntier: lite\n")
    write_text(lite_repo, "app.py", "print('hi')\n")
    git(lite_repo, "add", "-A")
    git(lite_repo, "commit", "-m", "init")
    lite_report = run_check(lite_repo, mode="fast", base="main", write_default_report=False)
    g1_lite = next(g for g in lite_report.gates if g.gate == "gate-1-architecture")
    assert g1_lite.status == "skipped"

    # 2. Standard repo catches boundary violation + cycle + unregistered top dir
    repo = init_git_repo(tmp_path / "std")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """
version: 1
modules:
  - name: domain
    paths: ["backend/domain/**"]
    allow_imports_from: ["domain"]
    adr: ".veriloop/adr/ADR-0001.md"
  - name: infra
    paths: ["backend/infra/**"]
    allow_imports_from: ["domain", "infra"]
registered_top_dirs: ["backend", ".veriloop"]
""",
    )
    write_text(repo, "backend/__init__.py", "")
    write_text(repo, "backend/domain/__init__.py", "")
    write_text(repo, "backend/domain/model.py", "class Order: pass\n")
    write_text(repo, "backend/infra/__init__.py", "")
    write_text(repo, "backend/infra/repo.py", "from backend.domain.model import Order\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")

    # Introduce domain -> infra (creates both boundary ERROR and domain <-> infra cycle!) + rogue dir
    write_text(
        repo,
        "backend/domain/model.py",
        "from backend.infra.repo import Order as RepoOrder\nclass Order: pass\n",
    )
    write_text(repo, "rogue_utils/helper.py", "X = 1\n")

    report = run_check(repo, mode="fast", base="main", write_default_report=False)
    g1 = next(g for g in report.gates if g.gate == "gate-1-architecture")
    rule_ids = {f.rule_id for f in g1.findings}
    assert g1.status == "fail"
    assert "arch:no-domain-to-infra" in rule_ids
    assert "arch:circular-module-dependency" in rule_ids
    assert "arch:unregistered-top-dir" in rule_ids
    boundary_f = next(f for f in g1.findings if f.rule_id == "arch:no-domain-to-infra")
    assert ".veriloop/adr/ADR-0001.md" in boundary_f.related_docs


def test_gate1_fast_mode_catches_cycle_on_second_file_in_module(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "cyc2")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """
version: 1
modules:
  - name: alpha
    paths: ["pkg/alpha/**"]
    allow_imports_from: ["alpha", "beta"]
  - name: beta
    paths: ["pkg/beta/**"]
    allow_imports_from: ["alpha", "beta"]
registered_top_dirs: ["pkg", ".veriloop"]
""",
    )
    write_text(repo, "pkg/__init__.py", "")
    write_text(repo, "pkg/alpha/__init__.py", "")
    write_text(repo, "pkg/alpha/a1.py", "from pkg.beta.b import B\nA1 = B\n")
    write_text(repo, "pkg/alpha/a2.py", "A2 = 1\n")
    write_text(repo, "pkg/beta/__init__.py", "")
    write_text(repo, "pkg/beta/b.py", "from pkg.alpha.a1 import A1\nB = A1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")

    # Modify ONLY a2.py (sorts AFTER unchanged a1.py) to also participate in alpha -> beta cycle
    git(repo, "checkout", "-b", "feat/a2")
    write_text(repo, "pkg/alpha/a2.py", "from pkg.beta.b import B\nA2 = B\n")

    report = run_check(repo, mode="fast", base="main", write_default_report=False)
    g1 = next(g for g in report.gates if g.gate == "gate-1-architecture")
    cyc = [f for f in g1.findings if f.rule_id == "arch:circular-module-dependency"]
    assert len(cyc) == 1
    assert cyc[0].file == "pkg/alpha/a2.py"
