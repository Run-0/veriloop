"""Unit tests for Gate 2 (SEC-1 & RUN-4), Gate 3 (scope/deps/noise), Gate 4 (contracts), and SARIF."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from veriloop.cli import main as cli_main
from veriloop.gates.base import CheckReport, Finding, GateResult
from veriloop.gates.runner import run_check
from veriloop.git_utils import (
    BaseRefNotFoundError,
    collect_changes,
    get_dirty_paths,
    get_ref_sha,
    list_tracked_and_untracked_files,
)
from tests.conftest import git, init_git_repo, write_text


def _make_base_repo(tmp_path: Path, name: str) -> Path:
    repo = init_git_repo(tmp_path / name)
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """
version: 1
modules: []
registered_top_dirs: ["backend", "frontend", "db", "tests", ".veriloop"]
protected_paths:
  hard_deny_silent_edit:
    - ".veriloop/dismissed.md"
    - ".veriloop/arch/architecture.yaml"
    - ".veriloop/rules/_index.yaml"
test_integrity:
  enabled: true
  max_escape_hatch_additions: 1
scope_guard:
  max_files_changed_warn: 20
  max_lines_changed_warn: 800
  flag_new_dependencies: true
contract_groups:
  - name: "api-db"
    watch_globs:
      - "backend/dto/**"
      - "db/migrations/**"
""",
    )
    write_text(repo, ".veriloop/dismissed.md", "# Ledger\n")
    write_text(repo, "backend/dto/user.py", "MAX_LEN = 32\n")
    write_text(repo, "db/migrations/001.sql", "CREATE TABLE u (name VARCHAR(32));\n")
    write_text(repo, "package.json", json.dumps({"dependencies": {"react": "18.0.0"}}) + "\n")
    write_text(
        repo,
        "tests/test_app.py",
        """
def test_a():
    assert 1 == 1
    assert 2 == 2
    assert 3 == 3
    assert 4 == 4
""",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")
    return repo


def test_gate2_sec1_uncommitted_vs_committed_intent_tag(tmp_path: Path) -> None:
    repo = _make_base_repo(tmp_path, "sec1")
    git(repo, "checkout", "-b", "feat/sec1")

    # 1. Uncommitted edit to dismissed.md -> ALWAYS ERROR
    write_text(repo, ".veriloop/dismissed.md", "# Ledger\n### DISM-9999 | hack\n")
    rep1 = run_check(repo, mode="fast", base="main", write_default_report=False)
    g2_1 = next(g for g in rep1.gates if g.gate == "gate-2-integrity")
    assert any(f.rule_id == "integrity:protected-path-edit" and f.level == "ERROR" for f in g2_1.findings)
    assert rep1.exit_code == 1
    assert ".veriloop/dismissed.md" in rep1.policy_modified_in_diff

    # 2. Committed WITH [arch-change] -> downgrades to WARNING
    git(repo, "add", ".veriloop/dismissed.md")
    git(repo, "commit", "-m", "chore: update ledger [arch-change]")
    rep2 = run_check(repo, mode="fast", base="main", write_default_report=False)
    g2_2 = next(g for g in rep2.gates if g.gate == "gate-2-integrity")
    assert not any(f.level == "ERROR" for f in g2_2.findings)
    assert any(f.rule_id == "integrity:protected-path-authorized" and f.level == "WARNING" for f in g2_2.findings)

    # 3. Subsequent UNCOMMITTED edit on top of tagged commit -> back to ERROR!
    write_text(repo, ".veriloop/dismissed.md", "# Ledger\n### DISM-9999 | hack\n### DISM-9998 | sneaky\n")
    rep3 = run_check(repo, mode="fast", base="main", write_default_report=False)
    g2_3 = next(g for g in rep3.gates if g.gate == "gate-2-integrity")
    assert any(f.rule_id == "integrity:protected-path-edit" and f.level == "ERROR" for f in g2_3.findings)


def test_gate2_protects_profile_yaml_and_tightens_intent_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for env_key in ("VERILOOP_PR_TITLE", "VERILOOP_PR_BODY", "VERILOOP_PR_LABELS", "GITHUB_EVENT_PATH"):
        monkeypatch.delenv(env_key, raising=False)

    repo = _make_base_repo(tmp_path, "sec1-tags")
    git(repo, "checkout", "-b", "feat/tags")

    # 1. Modifying .veriloop/profile.yaml without tag -> ERROR
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: lite\n")
    rep_prof = run_check(repo, mode="fast", base="main", write_default_report=False)
    g2_prof = next(g for g in rep_prof.gates if g.gate == "gate-2-integrity")
    assert any(
        f.rule_id == "integrity:protected-path-edit" and f.file == ".veriloop/profile.yaml" and f.level == "ERROR"
        for f in g2_prof.findings
    )

    # Revert profile.yaml, then edit dismissed.md with an UNBRACKETED commit message mentioning arch-change
    git(repo, "checkout", "--", ".veriloop/profile.yaml")
    write_text(repo, ".veriloop/dismissed.md", "# Ledger\n### DISM-0100 | sneaky\n")
    git(repo, "add", ".veriloop/dismissed.md")
    git(repo, "commit", "-m", "fix: refine arch-change detection")

    # Unbracketed commit message MUST NOT authorize protected-path edit
    rep_unbracketed = run_check(repo, mode="fast", base="main", write_default_report=False)
    g2_unb = next(g for g in rep_unbracketed.gates if g.gate == "gate-2-integrity")
    assert any(f.rule_id == "integrity:protected-path-edit" and f.level == "ERROR" for f in g2_unb.findings)

    # Unbracketed PR title MUST NOT authorize protected-path edit either
    monkeypatch.setenv("VERILOOP_PR_TITLE", "Fix arch-change detector false positive")
    rep_title = run_check(repo, mode="fast", base="main", write_default_report=False)
    g2_title = next(g for g in rep_title.gates if g.gate == "gate-2-integrity")
    assert any(f.rule_id == "integrity:protected-path-edit" and f.level == "ERROR" for f in g2_title.findings)

    # Exact GitHub PR label DOES authorize when working tree is clean -> WARNING
    monkeypatch.setenv("VERILOOP_PR_LABELS", "bug, arch-change")
    rep_label = run_check(repo, mode="fast", base="main", write_default_report=False)
    g2_label = next(g for g in rep_label.gates if g.gate == "gate-2-integrity")
    assert not any(f.level == "ERROR" for f in g2_label.findings)
    assert any(f.rule_id == "integrity:protected-path-authorized" and f.level == "WARNING" for f in g2_label.findings)

    # Clear PR env vars, add a bracketed commit `[arch-change]` -> WARNING
    monkeypatch.delenv("VERILOOP_PR_TITLE")
    monkeypatch.delenv("VERILOOP_PR_LABELS")
    write_text(repo, ".veriloop/dismissed.md", "# Ledger\n### DISM-0100 | approved\n")
    git(repo, "add", ".veriloop/dismissed.md")
    git(repo, "commit", "-m", "[arch-change] add exemption rule")
    rep_ok = run_check(repo, mode="fast", base="main", write_default_report=False)
    g2_ok = next(g for g in rep_ok.gates if g.gate == "gate-2-integrity")
    assert not any(f.level == "ERROR" for f in g2_ok.findings)
    assert any(f.rule_id == "integrity:protected-path-authorized" and f.level == "WARNING" for f in g2_ok.findings)


def test_gate2_run4_parametrize_refactor_vs_weakening_and_skip(tmp_path: Path) -> None:
    repo = _make_base_repo(tmp_path, "run4")
    git(repo, "checkout", "-b", "feat/tests")

    # Parametrized refactor (4 asserts -> 1 assert + @pytest.mark.parametrize) -> WARNING, NOT ERROR!
    write_text(
        repo,
        "tests/test_app.py",
        """
import pytest

@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_a(n):
    assert n == n
""",
    )
    rep1 = run_check(repo, mode="fast", base="main", write_default_report=False)
    g2_1 = next(g for g in rep1.gates if g.gate == "gate-2-integrity")
    assert rep1.exit_code == 0
    assert any(f.rule_id == "integrity:parametrized-test-refactor" and f.level == "WARNING" for f in g2_1.findings)

    # Assertion weakening + forbidden skip marker -> WARNING + ERROR
    # Also verify `sys.exit(0)` does NOT falsely trigger `xit(`
    write_text(
        repo,
        "tests/test_app.py",
        """
import sys
import pytest

def helper():
    if False:
        sys.exit(0)

@pytest.mark.skip(reason="broken")
def test_a():
    assert True
""",
    )
    rep2 = run_check(repo, mode="fast", base="main", write_default_report=False)
    g2_2 = next(g for g in rep2.gates if g.gate == "gate-2-integrity")
    skip_findings = [f for f in g2_2.findings if f.rule_id == "integrity:forbidden-skip-marker"]
    assert len(skip_findings) == 1
    assert "@pytest.mark.skip" in skip_findings[0].message
    rule_ids = {f.rule_id: f.level for f in g2_2.findings}
    assert rule_ids["integrity:forbidden-skip-marker"] == "ERROR"
    assert rule_ids["integrity:assertion-weakening"] == "WARNING"


def test_gate3_new_deps_and_gate4_contract_drift_and_sarif(tmp_path: Path) -> None:
    repo = _make_base_repo(tmp_path, "g34")
    git(repo, "checkout", "-b", "feat/g34")

    write_text(
        repo,
        "package.json",
        json.dumps({"dependencies": {"react": "18.0.0", "left-pad": "1.3.0"}}) + "\n",
    )
    write_text(repo, "backend/dto/user.py", "MAX_LEN = 64\n")

    sarif_out = tmp_path / "out.sarif"
    rep = run_check(
        repo,
        mode="fast",
        base="main",
        test_cmd=f'"{sys.executable}" -c "print(\'2 passed\')"',
        sarif_path=sarif_out,
        write_default_report=False,
    )
    g3 = next(g for g in rep.gates if g.gate == "gate-3-scope")
    g4 = next(g for g in rep.gates if g.gate == "gate-4-contract")

    assert rep.test_run_summary is not None
    assert rep.test_run_summary["passed"] is True
    assert "2 passed" in rep.test_run_summary["summary_line"]

    assert any(f.rule_id == "scope:new-dependencies" and "left-pad" in f.message for f in g3.findings)
    assert any(f.rule_id == "contract:cross-layer-drift" for f in g4.findings)
    assert len(rep.contract_pairs) == 1
    assert "db/migrations/001.sql" in rep.contract_pairs[0]["unchanged_peer_files"]

    sarif = json.loads(sarif_out.read_text(encoding="utf-8"))
    assert sarif["version"] == "2.1.0"
    assert len(sarif["runs"][0]["results"]) >= 2


def test_explicit_missing_base_fails_fast_and_merge_base_ignores_teammate_main_commits(
    tmp_path: Path,
) -> None:
    repo = _make_base_repo(tmp_path, "mb")
    write_text(repo, "src/my_feature.py", "X = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: add feature file")

    # Fork feature branch before teammate advances `main`
    git(repo, "checkout", "-b", "feat/my-work")
    write_text(repo, "src/my_feature.py", "X = 2\n")
    git(repo, "add", "src/my_feature.py")
    git(repo, "commit", "-m", "feat: update my_feature")

    # Teammate merges protected architecture.yaml + unrelated files onto `main`
    git(repo, "checkout", "main")
    arch_file = repo / ".veriloop/arch/architecture.yaml"
    arch_file.write_text(
        arch_file.read_text(encoding="utf-8") + "\n# teammate comment on main\n",
        encoding="utf-8",
    )
    for idx in range(5):
        write_text(repo, f"teammate/file_{idx}.py", f"VAL = {idx}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: teammate update on main [arch-change]")
    latest_main_sha = get_ref_sha(repo, "main")

    # Back on un-rebased feature branch
    git(repo, "checkout", "feat/my-work")

    # 1. Explicit nonexistent `--base` MUST fail fast (never silent 0-file fallback to HEAD)
    with pytest.raises(BaseRefNotFoundError):
        run_check(repo, mode="fast", base="origin/does-not-exist", write_default_report=False)
    assert cli_main(["check", "--fast", "--base", "origin/does-not-exist", "--path", str(repo)]) == 2

    # 2. Diff uses merge-base (only `src/my_feature.py`), while SEC-1 policy reads latest `main`!
    rep = run_check(repo, mode="fast", base="main", write_default_report=False)
    assert rep.changed_files == ["src/my_feature.py"]
    assert rep.base_sha == latest_main_sha
    assert rep.error_count == 0
    assert rep.exit_code == 0


def test_sarif_replaces_dot_uri_for_repo_level_gate3_findings(tmp_path: Path) -> None:
    repo = _make_base_repo(tmp_path, "sarif-dot")
    git(repo, "checkout", "-b", "feat/wide-spread")
    for idx in range(4):
        write_text(repo, f"area{idx}/mod.py", f"V = {idx}\n")

    sarif_file = repo / ".veriloop/reports/guardrail.sarif"
    rep = run_check(repo, mode="fast", base="main", sarif_path=sarif_file, write_default_report=False)
    g3 = next(g for g in rep.gates if g.gate == "gate-3-scope")
    assert any(f.rule_id == "scope:cross-module-spread" for f in g3.findings)

    sarif = json.loads(sarif_file.read_text(encoding="utf-8"))
    results = sarif["runs"][0]["results"]
    spread_results = [r for r in results if r["ruleId"] == "scope:cross-module-spread"]
    assert len(spread_results) == 1
    uri = spread_results[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
    assert uri != "."
    assert uri in rep.changed_files

    # Also verify empty changed_files falls back to .veriloop/profile.yaml (never ".")
    empty_rep = CheckReport(
        tier="lite",
        mode="fast",
        base_ref="main",
        base_sha="abc",
        policy_source="base:main",
        policy_modified_in_diff=[],
        changed_files=[],
        gates=[
            GateResult(
                gate="gate-3-scope",
                status="warn",
                findings=[
                    Finding(
                        gate="gate-3-scope",
                        rule_id="scope:blast-radius-files",
                        level="WARNING",
                        file=".",
                        line=1,
                        message="Too many files",
                        remediation_hint="Split PR",
                    )
                ],
            )
        ],
    )
    fallback_uri = empty_rep.to_sarif()["runs"][0]["results"][0]["locations"][0]["physicalLocation"][
        "artifactLocation"
    ]["uri"]
    assert fallback_uri == ".veriloop/profile.yaml"


def test_check_test_cmd_timeout_returns_124_without_hanging(tmp_path: Path) -> None:
    repo = _make_base_repo(tmp_path, "timeout")
    write_text(repo, "src/ok.py", "X = 1\n")
    slow_cmd = f'"{sys.executable}" -c "import time; time.sleep(10)"'
    rep = run_check(
        repo,
        mode="fast",
        base="main",
        test_cmd=slow_cmd,
        test_timeout=1,
        write_default_report=False,
    )
    assert rep.test_run_summary is not None
    assert rep.test_run_summary["exit_code"] == 124
    assert rep.test_run_summary["passed"] is False
    assert rep.test_run_summary["timed_out"] is True
    assert "timed out" in rep.test_run_summary["summary_line"].lower()
    assert rep.exit_code == 1


def test_git_utils_handles_non_ascii_chinese_filenames(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "cn-paths")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: lite\n")
    write_text(repo, "src/模块.py", "值 = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base with chinese filename")

    git(repo, "checkout", "-b", "feat/cn")
    write_text(repo, "src/模块.py", "值 = 2\n")
    write_text(repo, "src/新文件.py", "def 问候():\n    return '你好'\n")

    changes = collect_changes(repo, "main")
    changed_paths = {c.path for c in changes}
    assert "src/模块.py" in changed_paths
    assert "src/新文件.py" in changed_paths

    dirty = get_dirty_paths(repo)
    assert "src/模块.py" in dirty
    assert "src/新文件.py" in dirty

    all_files = set(list_tracked_and_untracked_files(repo))
    assert "src/模块.py" in all_files
    assert "src/新文件.py" in all_files
