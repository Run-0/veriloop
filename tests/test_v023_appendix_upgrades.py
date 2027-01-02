"""Tests for the 6 field-tested Veriloop upgrades:
1. `veriloop doctor` deterministic self-check (dead globs/paths, stale verify_exists anchors, budgets)
2. Gate 6 deterministic doc dead-path & AGENTS.md budget guard
3. Gate 4 `contract_groups` `exclude_globs`, UI/formatter helper noise reduction, `require_contract_signals`
4. Gate 2 Python AST & multi-language net-delta `assertion-weakening` detection
5. `_index.yaml` `sync_docs` change-to-doc linkage + `--strict`
6. Optional language hygiene tool adapters (`ruff`, `vulture`, `knip`, `mvn-dep-analyze`) & CSS ratchet template
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import git, init_git_repo, write_text
from veriloop.adapters.hygiene import (
    KnipHygieneAdapter,
    MavenDepAnalyzeAdapter,
    RuffHygieneAdapter,
    VultureHygieneAdapter,
    get_hygiene_adapter,
)
from veriloop.cli import main as cli_main
from veriloop.config import load_policy, validate_architecture_dict, validate_rules_index_dict
from veriloop.gates.doctor import run_doctor
from veriloop.gates.gate2_integrity import run_gate2
from veriloop.gates.gate4_contract import _CONTRACT_SIGNAL_RE, run_gate4
from veriloop.gates.runner import run_check
from veriloop.git_utils import collect_changes
from veriloop.init_cmd import _render_template


# ---------------------------------------------------------------------------
# 1. veriloop doctor: dead paths, stale verify_exists anchors, budgets
# ---------------------------------------------------------------------------


def test_doctor_detects_dead_paths_stale_anchors_and_passes_when_fixed(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "doctor-repo")
    write_text(
        repo,
        ".veriloop/profile.yaml",
        """version: 1
tier: standard
team:
  codeowners_path: ".github/CODEOWNERS"
""",
    )
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
modules:
  - name: "app"
    paths: ["src/**", "ghost_dir/**"]
    adr: ".veriloop/adr/ADR-9999-missing.md"
contract_groups:
  - name: "api-db"
    watch_globs: ["db/migrations/**", "nonexistent/dto/**"]
scope_guard:
  file_size_ratchet:
    enabled: true
    include_globs: ["src/**", "dead_css/**/*.css"]
""",
    )
    write_text(
        repo,
        ".veriloop/rules/_index.yaml",
        """version: 1
scopes:
  - id: backend
    paths: ["src/**", "deleted_mod/**"]
    rule_files: [".veriloop/rules/missing-rule.md"]
    sync_docs: ["docs/missing-sync.md"]
""",
    )
    write_text(
        repo,
        ".veriloop/patterns/python.yaml",
        """version: 1
rules:
  - id: no-python-creds-table
    paths: ["src/**"]
    pattern: "\\\\buser_ai_credentials\\\\b"
    verify_exists:
      paths: ["db/migrations/**/*.sql"]
  - id: forbid-temp-files
    match_path_only: true
    paths: ["temp/**"]
    message: "Do not commit temp files."
  - id: dead-scope-rule
    paths: ["obsolete_pkg/**"]
    pattern: "TODO"
""",
    )
    write_text(
        repo,
        ".veriloop/dismissed.md",
        """# Dismissed
### DISM-0001 | Expired and dead waiver
- **Scope**: `gone/file.py`
- **Category**: `logic`
- **Reason**: Old waiver
- **Expires**: `2020-01-01`
""",
    )
    write_text(repo, "src/app.py", "X = 1\n")
    write_text(repo, "db/migrations/V001__init.sql", "CREATE TABLE user_providers (id INT);\n")
    write_text(repo, "AGENTS.md", "# Map\nSee [Missing](docs/nope.md) and `src/deleted.py`.\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    rep = run_doctor(repo)
    assert rep.exit_code == 1
    rule_ids = {f.rule_id for f in rep.findings}

    assert "doctor:dead-codeowners-path" in rule_ids
    assert "doctor:dead-module-glob" in rule_ids
    assert "doctor:dead-adr-ref" in rule_ids
    assert "doctor:dead-contract-glob" in rule_ids
    assert "doctor:dead-ratchet-glob" in rule_ids
    assert "doctor:dead-index-glob" in rule_ids
    assert "doctor:dead-rule-file" in rule_ids
    assert "doctor:dead-sync-doc" in rule_ids
    assert "doctor:dead-pattern-glob" in rule_ids
    assert "doctor:stale-rule-anchor" in rule_ids
    assert "doctor:expired-dismissal" in rule_ids
    assert "doctor:dead-dismissal-scope" in rule_ids
    assert "docs:dead-path" in rule_ids

    # `match_path_only: true` ban rule on `temp/**` MUST NOT be flagged as dead glob!
    dead_pat_msgs = [f.message for f in rep.findings if f.rule_id == "doctor:dead-pattern-glob"]
    assert all("forbid-temp-files" not in m for m in dead_pat_msgs)

    # Fix all issues -> doctor returns exit 0
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
modules:
  - name: "app"
    paths: ["src/**"]
contract_groups:
  - name: "api-db"
    watch_globs: ["db/migrations/**", "src/**"]
""",
    )
    write_text(
        repo,
        ".veriloop/rules/_index.yaml",
        """version: 1
scopes:
  - id: backend
    paths: ["src/**"]
    rule_files: [".veriloop/rules/guide.md"]
    sync_docs: ["docs/guide.md"]
""",
    )
    write_text(repo, ".veriloop/rules/guide.md", "# Guide\nFollow `src/app.py`.\n")
    write_text(repo, "docs/guide.md", "# Guide\nSee [AGENTS](../AGENTS.md).\n")
    write_text(
        repo,
        ".veriloop/patterns/python.yaml",
        """version: 1
rules:
  - id: no-python-creds-table
    paths: ["src/**"]
    pattern: "\\\\buser_providers\\\\b"
    verify_exists: ["db/migrations/**/*.sql"]
  - id: forbid-temp-files
    match_path_only: true
    paths: ["temp/**"]
""",
    )
    write_text(repo, ".veriloop/dismissed.md", "# Dismissed\n")
    write_text(repo, "AGENTS.md", "# Map\nSee [Guide](docs/guide.md) and `src/app.py`.\n")

    rep_clean = run_doctor(repo, strict=True)
    assert rep_clean.exit_code == 0, rep_clean.format_terminal()
    assert rep_clean.findings == []


def test_doctor_cli_json_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = init_git_repo(tmp_path / "doctor-cli")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: lite\n")
    write_text(repo, "AGENTS.md", "# Project\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    rc = cli_main(["doctor", "--json", "--path", str(repo)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["tool"] == "veriloop-doctor"
    assert payload["summary"]["errors"] == 0


# ---------------------------------------------------------------------------
# 2 & 5. Gate 6: doc dead-paths, AGENTS.md budget, and _index.yaml sync_docs
# ---------------------------------------------------------------------------


def test_gate6_docs_dead_links_agents_budget_and_sync_docs(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "gate6-repo")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
registered_top_dirs: ["src", "docs", ".veriloop"]
doc_guard:
  enabled: true
  level: "WARNING"
  agents_md_max_lines: 10
  agents_md_max_bytes: 512
  check_backtick_paths: "all"
""",
    )
    write_text(
        repo,
        ".veriloop/rules/_index.yaml",
        """version: 1
scopes:
  - id: core-api
    paths: ["src/api/**"]
    sync_docs: ["docs/api.md"]
""",
    )
    write_text(repo, "src/api/routes.py", "ROUTES = ['/health']\n")
    write_text(repo, "docs/api.md", "# API\nSee `src/api/routes.py`.\n")
    write_text(repo, "AGENTS.md", "# Map\nSee [API](docs/api.md).\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/doc-drift")
    # 1. Modify src/api/routes.py WITHOUT touching docs/api.md -> triggers sync_docs
    write_text(repo, "src/api/routes.py", "ROUTES = ['/health', '/v2']\n")
    # 2. Break AGENTS.md budget + add a dead link & dead backtick (and valid fenced example ignored)
    write_text(
        repo,
        "AGENTS.md",
        "\n".join(
            [
                "# Map",
                "See [Broken](docs/does-not-exist.md) and `src/api/missing.py`.",
                "MIME `application/json` and URL [web](https://example.com) are ignored.",
                "```bash",
                "# Fenced example `src/api/fake_in_fence.py` is ignored",
                "```",
                *[f"- line {i}" for i in range(12)],
            ]
        )
        + "\n",
    )

    rep_warn = run_check(repo, mode="fast", base="main", write_default_report=False)
    g6 = next(g for g in rep_warn.gates if g.gate == "gate-6-docs")
    assert rep_warn.exit_code == 0
    rule_ids = {f.rule_id for f in g6.findings}
    assert "docs:sync-docs-required" in rule_ids
    assert "docs:agents-budget" in rule_ids
    assert "docs:dead-path" in rule_ids
    dead_refs = {f.metadata.get("raw_ref") for f in g6.findings if f.rule_id == "docs:dead-path"}
    assert "docs/does-not-exist.md" in dead_refs
    assert "src/api/missing.py" in dead_refs
    assert "src/api/fake_in_fence.py" not in dead_refs

    # --strict upgrades Gate 6 findings to blocking ERRORs
    rep_strict = run_check(repo, mode="fast", base="main", strict=True, write_default_report=False)
    g6_strict = next(g for g in rep_strict.gates if g.gate == "gate-6-docs")
    assert rep_strict.exit_code == 1
    assert all(f.level == "ERROR" for f in g6_strict.findings)

    # Syncing docs/api.md and fixing AGENTS.md clears Gate 6 completely
    write_text(repo, "docs/api.md", "# API\nUpdated for `/v2` (`src/api/routes.py`).\n")
    write_text(repo, "AGENTS.md", "# Map\nSee [API](docs/api.md).\n")
    rep_ok = run_check(repo, mode="fast", base="main", strict=True, write_default_report=False)
    g6_ok = next(g for g in rep_ok.gates if g.gate == "gate-6-docs")
    assert g6_ok.status == "pass"
    assert g6_ok.findings == []


# ---------------------------------------------------------------------------
# 3. Gate 4: exclude_globs & UI/formatter helper noise reduction
# ---------------------------------------------------------------------------


def test_gate4_exclude_globs_and_ui_helper_noise_reduction(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "gate4-noise")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
contract_groups:
  - name: "core-db"
    watch_globs:
      - "db/migrations/V*.sql"
      - "frontend/composables/useWorkbench.js"
    exclude_globs:
      - "db/migrations/V*video*.sql"
  - name: "strict-signal-group"
    watch_globs:
      - "backend/service/**"
      - "frontend/pages/**"
    require_contract_signals: true
""",
    )
    write_text(repo, "db/migrations/V001__core.sql", "CREATE TABLE users (id INT);\n")
    write_text(repo, "db/migrations/V002__video.sql", "CREATE TABLE videos (id INT);\n")
    write_text(
        repo,
        "frontend/composables/useWorkbench.js",
        "export function formatBytes(n) { return `${n} B`; }\n",
    )
    write_text(repo, "backend/service/orders.py", "def helper(x):\n    return x + 1\n")
    write_text(repo, "frontend/pages/Orders.vue", "<script>export default {}</script>\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/noise-test")
    # 1. Edit excluded video SQL + pure UI formatter in useWorkbench.js + non-signal helper in strict-signal-group
    write_text(repo, "db/migrations/V002__video.sql", "ALTER TABLE videos ADD COLUMN fps INT;\n")
    write_text(
        repo,
        "frontend/composables/useWorkbench.js",
        "export function formatBytes(n) { return `${n} bytes`; }\n"
        "export const formatDuration = (s) => `${s}s`;\n",
    )
    write_text(repo, "backend/service/orders.py", "def helper(x):\n    return x + 2\n")

    changes = collect_changes(repo, "main")
    policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})
    res, pairs = run_gate4(repo, policy, changes)
    assert res.status == "pass"
    assert res.findings == []
    assert pairs == []

    # 2. Now add a genuine API route / fetch call in useWorkbench.js -> MUST trigger core-db!
    write_text(
        repo,
        "frontend/composables/useWorkbench.js",
        "export async function fetchWorkspace() { return fetch('/api/workspace'); }\n",
    )
    changes2 = collect_changes(repo, "main")
    res2, pairs2 = run_gate4(repo, policy, changes2)
    assert res2.status == "warn"
    assert len(pairs2) == 1
    assert pairs2[0]["group"] == "core-db"
    # Excluded video SQL MUST NOT appear in unchanged peers of core-db
    assert "db/migrations/V002__video.sql" not in pairs2[0]["unchanged_peer_files"]
    assert "db/migrations/V001__core.sql" in pairs2[0]["unchanged_peer_files"]

    # Direct regex verification: pure UI formatter is NOT a contract signal, routes ARE
    assert not _CONTRACT_SIGNAL_RE.search("export function formatDate(ts) { return ts; }")
    assert _CONTRACT_SIGNAL_RE.search('@GetMapping("/api/v1/users")')
    assert _CONTRACT_SIGNAL_RE.search("@router.post('/internal/video/render')")


# ---------------------------------------------------------------------------
# 4. Gate 2: Python AST & multi-language net-delta assertion-weakening
# ---------------------------------------------------------------------------


def test_gate2_ast_assertion_weakening_eliminates_rename_and_guard_false_positives(
    tmp_path: Path,
) -> None:
    repo = init_git_repo(tmp_path / "gate2-ast")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        'version: 1\ntest_integrity:\n  enabled: true\n  test_globs: ["tests/**"]\n',
    )
    write_text(
        repo,
        "tests/test_dossier.py",
        """def test_load_dossier():
    wb_doc = {"id": 1, "status": "ok"}
    assert wb_doc["id"] == 1
    assert wb_doc["status"] == "ok"
""",
    )
    write_text(
        repo,
        "tests/dossier.test.ts",
        """test('loads', () => {
  const wbDoc = { id: 1 };
  expect(wbDoc.id).toBe(1);
});
""",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/refactor-tests")

    # Case A: Rename wb_doc -> dossier_doc + add defensive `is not None` guard + add a brand new test with guard
    write_text(
        repo,
        "tests/test_dossier.py",
        """def test_load_dossier():
    dossier_doc = {"id": 1, "status": "ok"}
    assert dossier_doc is not None
    assert dossier_doc["id"] == 1
    assert dossier_doc["status"] == "ok"

def test_new_case():
    res = {"code": 200}
    assert res is not None
    assert res["code"] == 200
""",
    )
    # Case B (JS/TS): Rename + toBeDefined() guard while preserving toBe(1)
    write_text(
        repo,
        "tests/dossier.test.ts",
        """test('loads', () => {
  const dossierDoc = { id: 1 };
  expect(dossierDoc).toBeDefined();
  expect(dossierDoc.id).toBe(1);
});
""",
    )
    changes = collect_changes(repo, "main")
    policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})
    g2_clean = run_gate2(repo, policy, changes, base_ref="main")
    assert not any(f.rule_id == "integrity:assertion-weakening" for f in g2_clean.findings)

    # Case C: Genuine weakening in Python (exact `==` replaced by `is not None`) -> MUST catch!
    write_text(
        repo,
        "tests/test_dossier.py",
        """def test_load_dossier():
    dossier_doc = {"id": 1, "status": "ok"}
    assert dossier_doc is not None
    assert dossier_doc["status"] == "ok"
""",
    )
    # Case D: Genuine weakening in JS/TS (`toBe(1)` replaced by `toBeTruthy()`) -> MUST catch!
    write_text(
        repo,
        "tests/dossier.test.ts",
        """test('loads', () => {
  const dossierDoc = { id: 1 };
  expect(dossierDoc.id).toBeTruthy();
});
""",
    )
    changes2 = collect_changes(repo, "main")
    g2_weak = run_gate2(repo, policy, changes2, base_ref="main")
    weak_files = {f.file for f in g2_weak.findings if f.rule_id == "integrity:assertion-weakening"}
    assert "tests/test_dossier.py" in weak_files
    assert "tests/dossier.test.ts" in weak_files


# ---------------------------------------------------------------------------
# 6. Hygiene adapters & CSS/SCSS file_size_ratchet template
# ---------------------------------------------------------------------------


def test_hygiene_adapter_parsers_and_gate5_integration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_git_repo(tmp_path / "hygiene-repo")

    # 1. Verify default architecture template includes .css / .scss in file_size_ratchet
    rendered_arch = _render_template(
        "architecture.yaml.tpl",
        {"project_name": "demo", "tier": "standard", "stacks_yaml": '["python"]', "top_dirs_yaml": '["src"]'},
    )
    assert "**/*.css" in rendered_arch and "**/*.scss" in rendered_arch

    # 2. Direct parser checks for all 4 built-in hygiene adapters
    ruff_issues = RuffHygieneAdapter().parse_output(
        repo,
        repo,
        json.dumps([{"code": "F401", "message": "`os` imported but unused", "filename": str(repo / "src/a.py"), "location": {"row": 3}}]),
        "",
        1,
        "WARNING",
    )
    assert len(ruff_issues) == 1 and ruff_issues[0].code == "F401" and ruff_issues[0].file == "src/a.py"

    vulture_issues = VultureHygieneAdapter().parse_output(
        repo, repo, "src/legacy.py:14: unused function 'old_fn' (90% confidence)\n", "", 3, "WARNING"
    )
    assert len(vulture_issues) == 1 and vulture_issues[0].line == 14

    knip_issues = KnipHygieneAdapter().parse_output(
        repo,
        repo,
        json.dumps(
            {
                "files": ["src/dead.ts"],
                "issues": [{"file": "package.json", "dependencies": ["left-pad"], "exports": [{"name": "unusedFn", "line": 7}]}],
            }
        ),
        "",
        1,
        "WARNING",
    )
    assert {i.code for i in knip_issues} == {"unused-file", "unused-dependency", "unused-export"}

    mvn_out = """[INFO] --- dependency:analyze ---
[WARNING] Unused declared dependencies found:
[WARNING]    org.springframework.boot:spring-boot-starter-validation:jar:3.2.0:compile
[WARNING] Used undeclared dependencies found:
[WARNING]    com.fasterxml.jackson.core:jackson-annotations:jar:2.16.0:compile
[INFO] BUILD SUCCESS
"""
    mvn_issues = MavenDepAnalyzeAdapter().parse_output(repo, repo, mvn_out, "", 0, "WARNING")
    assert {i.code for i in mvn_issues} == {"unused-declared-dependency", "used-undeclared-dependency"}
    assert all(i.file == "pom.xml" for i in mvn_issues)

    # 3. End-to-end Gate 5 execution with mocked ruff binary & missing knip binary
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
hygiene_tools:
  enabled: true
  tools:
    - name: "ruff"
      level: "ERROR"
      run_in_fast: true
    - name: "knip"
      level: "WARNING"
      run_in_fast: false
""",
    )
    write_text(repo, "src/app.py", "import os\nX = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/hygiene")
    write_text(repo, "src/app.py", "import os\nX = 2\n")

    ruff_adapter = get_hygiene_adapter("ruff")
    knip_adapter = get_hygiene_adapter("knip")
    assert ruff_adapter is not None and knip_adapter is not None

    monkeypatch.setattr(ruff_adapter, "find_binary", lambda: "/usr/bin/ruff")
    monkeypatch.setattr(knip_adapter, "find_binary", lambda: None)

    real_run = subprocess.run

    def _fake_run(cmd: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if isinstance(cmd, list) and cmd and cmd[0] == "/usr/bin/ruff":
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=1,
                stdout=json.dumps(
                    [
                        {
                            "code": "F401",
                            "message": "`os` imported but unused",
                            "filename": str(repo / "src/app.py"),
                            "location": {"row": 1},
                        }
                    ]
                ),
                stderr="",
            )
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _fake_run)

    rep = run_check(repo, mode="fast", base="main", write_default_report=False)
    g5 = next(g for g in rep.gates if g.gate == "gate-5-rules")
    assert rep.exit_code == 1
    assert any(f.rule_id == "hygiene:ruff:F401" and f.level == "ERROR" for f in g5.findings)
    assert "knip deferred to --full" in g5.summary


def test_config_validation_covers_rules_index_and_new_arch_keys() -> None:
    arch_warns = validate_architecture_dict(
        {
            "version": 1,
            "doc_guard": {"enabled": True, "level": "BAD", "check_backtick_paths": "invalid"},
            "hygiene_tools": {"enabled": True, "tools": [{"name": "ruff", "bogus": 1}]},
            "contract_groups": [{"name": "g", "watch_globs": ["a"], "exclude_globs": "not-list"}],
        }
    )
    assert any("doc_guard.level" in w for w in arch_warns)
    assert any("check_backtick_paths" in w for w in arch_warns)
    assert any("bogus" in w for w in arch_warns)
    assert any("exclude_globs" in w for w in arch_warns)

    idx_warns = validate_rules_index_dict(
        {
            "version": 1,
            "scopes": [
                {
                    "id": "s1",
                    "paths": ["src/**"],
                    "sync_docs": "not-a-list",
                    "sync_docs_level": "CRITICAL",
                    "unknown_field": True,
                }
            ],
        }
    )
    assert any("sync_docs" in w for w in idx_warns)
    assert any("sync_docs_level" in w for w in idx_warns)
    assert any("unknown_field" in w for w in idx_warns)
