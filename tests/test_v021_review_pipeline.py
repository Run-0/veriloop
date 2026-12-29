"""Comprehensive v0.2.1 regression tests for the review pipeline (VL-H3/H4/H6/H7, VL-M1/M2/M6/M7/M8, VL-L2/L3)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from veriloop.review import bundler as bundler_mod
from veriloop.review.bundler import (
    DEFAULT_AUDIT_MAX_SHARD_CHARS,
    MAX_AUDIT_FILE_CHARS,
    MAX_GLOBAL_FALLBACK_CARDS,
    MAX_SQL_PEER_CHARS,
    _extract_peer_content,
    _partition_audit_shards,
    build_audit_bundle,
    build_bundle,
    slice_bundle_for_role,
)
from veriloop.review.cross_model import run_cross_model_review
from veriloop.review.incremental import (
    load_review_state,
    record_fix_attempt,
    save_review_state,
)
from veriloop.review.pr_commenter import build_pr_review_payload
from veriloop.review.synthesizer import (
    _title_tokens,
    prefilter_candidates,
    render_report,
)
from tests.conftest import git, init_git_repo, write_text


def test_vl_h3_bundle_and_judge_slice_dir_derived_from_out_and_bundle_paths(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "vl-h3")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, "src/a.py", "def a():\n    return 1\n")
    write_text(repo, "src/b.py", "def b():\n    return 2\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/custom-out")
    write_text(repo, "src/a.py", "def a():\n    return 10\n")

    # 1. Diff bundle with custom --out inside repo
    run_a_out = repo / ".veriloop/reports/run-a/review-bundle.json"
    bundle_a, path_a = build_bundle(repo, base="main", split_roles=True, out_path=run_a_out)
    assert path_a == run_a_out
    assert (run_a_out.parent / "bundles").is_dir()
    assert not (repo / ".veriloop/reports/bundles").exists()
    assert bundle_a["bundles_dir"] == ".veriloop/reports/run-a/bundles"
    assert all(
        p.startswith(".veriloop/reports/run-a/bundles/")
        for paths in bundle_a["role_bundles"].values()
        for p in paths
    )

    # 2. Audit bundle with custom --out outside repo (in tmp_path) must NOT wipe run-a/bundles
    run_b_out = tmp_path / "external-audit/audit-bundle.json"
    bundle_b, path_b, shards_b = build_audit_bundle(
        repo, ["src"], base="main", split_roles=True, out_path=run_b_out
    )
    assert path_b == run_b_out
    assert (run_b_out.parent / "bundles" / "audit-shard-1.json").is_file()
    assert len(shards_b) >= 1
    assert (run_a_out.parent / "bundles" / "aicr-module-reviewer.json").is_file()
    assert not (repo / ".veriloop/reports/bundles").exists()
    assert "\\" not in bundle_b["bundles_dir"]

    # 3. Prefilter with custom --bundle writes aicr-judge.json under `<bundle_dir>/bundles/`
    cand_file = write_text(
        tmp_path,
        "cands/mod.json",
        json.dumps(
            {
                "subagent_id": "aicr-module-reviewer",
                "suspicions": [
                    {
                        "file": "src/a.py",
                        "start_line": 1,
                        "end_line": 2,
                        "category": "correctness",
                        "title": "Return value changed unexpectedly",
                    }
                ],
            }
        ),
    )
    pref_a, _ = prefilter_candidates(repo, [cand_file], base="main", bundle_path=run_a_out)
    assert pref_a.get("judge_bundle_path") == ".veriloop/reports/run-a/bundles/aicr-judge.json"
    assert (run_a_out.parent / "bundles" / "aicr-judge.json").is_file()
    assert not (repo / ".veriloop/reports/bundles/aicr-judge.json").exists()

    # External --bundle path also writes `<external>/bundles/aicr-judge.json` without ValueError
    pref_b, _ = prefilter_candidates(repo, [cand_file], base="main", bundle_path=run_b_out)
    ext_judge = run_b_out.parent / "bundles" / "aicr-judge.json"
    assert ext_judge.is_file()
    assert pref_b.get("judge_bundle_path") == ext_judge.as_posix()
    jb = json.loads(ext_judge.read_text(encoding="utf-8"))
    assert jb["audit_files"] and "numbered_content" in jb["audit_files"][0]


def test_vl_h4_malformed_json_inputs_resilient_in_prefilter_and_render(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "vl-h4")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, "src/app.py", "def run(x):\n    return 1 / x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    # Seed an existing open finding to verify malformed input prevents wiping state
    state = load_review_state(repo)
    state["open_findings"] = [{"id": "OLD-1", "file": "src/app.py", "title": "Prior P0", "status": "open"}]
    save_review_state(repo, state)

    cand_dir = tmp_path / "cands"
    cand_dir.mkdir()
    write_text(
        cand_dir,
        "good.json",
        json.dumps(
            {
                "subagent_id": "aicr-module-reviewer",
                "suspicions": [
                    {
                        "file": "src/app.py",
                        "start_line": 2,
                        "end_line": 2,
                        "category": "correctness",
                        "title": "Division by zero when x is zero",
                    }
                ],
            }
        ),
    )
    write_text(cand_dir, "truncated.json", '{"subagent_id": "aicr-rule-auditor", "suspicions": [')
    (cand_dir / "bad_utf8.json").write_bytes(b"\xff\xfe\xfd\x80")
    write_text(cand_dir, "scalar.json", '"not-an-object"')

    pref, _ = prefilter_candidates(repo, [cand_dir], base="main")
    assert pref["stats"]["surviving_candidates"] == 1
    assert pref["stats"]["malformed_input_count"] == 3
    assert len(pref["stats"]["malformed_input_files"]) == 3
    assert any("truncated.json" in p for p in pref["stats"]["malformed_input_files"])
    assert any("bad_utf8.json" in p for p in pref["stats"]["malformed_input_files"])
    assert any("scalar.json" in p for p in pref["stats"]["malformed_input_files"])

    # Stage 4 render with one healthy judged file and one corrupted judged file
    judged_dir = tmp_path / "judged"
    judged_dir.mkdir()
    write_text(
        judged_dir,
        "ok.json",
        json.dumps(
            {
                "subagent_id": "aicr-judge",
                "findings": [
                    {
                        "id": "C-001",
                        "status": "falsified",
                        "file": "src/app.py",
                        "start_line": 2,
                        "end_line": 2,
                        "title": "Falsified item",
                    }
                ],
            }
        ),
    )
    write_text(judged_dir, "broken_judge.json", "{broken json")

    rep = render_report(repo, [judged_dir], base="main", update_state=True)
    cov = rep["coverage"]
    assert cov["falsified_count"] == 1
    assert len(cov["malformed_input_files"]) == 1
    assert "broken_judge.json" in cov["malformed_input_files"][0]
    assert "broken_judge" in cov["failed_roles"]
    assert rep["risk_level"] == "MEDIUM"  # Elevated from LOW due to malformed input
    assert "Malformed Input Files" in rep["markdown"]
    # Prior open finding must NOT be wiped on partial/malformed inputs
    assert len(load_review_state(repo)["open_findings"]) == 1


def test_vl_h6a_audit_base_ref_git_cache_avoids_redundant_subprocesses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_git_repo(tmp_path / "vl-h6a")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/rules/_index.yaml",
        """version: 1
scopes:
  - id: svc
    paths: ["svc/**"]
    rule_files: [".veriloop/rules/svc.md"]
    pitfall_tags: ["svc"]
""",
    )
    write_text(repo, ".veriloop/rules/svc.md", "# Service Rules\nCheck invariants.\n")
    for idx in range(4):
        write_text(
            repo,
            f".veriloop/pitfalls/PIT-000{idx + 1}-p.md",
            f"---\napplies_to:\n  - svc/**\ntags: [svc]\n---\n# PIT {idx + 1}\n",
        )
    for idx in range(3):
        write_text(
            repo,
            f".veriloop/adr/ADR-000{idx + 1}-a.md",
            f"---\naffects:\n  - svc/**\n---\n# ADR {idx + 1}\n",
        )
    for idx in range(10):
        write_text(repo, f"svc/mod_{idx}.py", f"def fn_{idx}():\n    return {idx}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    read_calls: list[str] = []
    list_calls: list[str] = []
    real_read = bundler_mod.read_file_at_ref
    real_list = bundler_mod.list_files_at_ref

    def spy_read(root: Path, ref: str, rel_path: str) -> str | None:
        read_calls.append(rel_path)
        return real_read(root, ref, rel_path)

    def spy_list(root: Path, ref: str, subdir: str) -> list[str]:
        list_calls.append(subdir)
        return real_list(root, ref, subdir)

    monkeypatch.setattr(bundler_mod, "read_file_at_ref", spy_read)
    monkeypatch.setattr(bundler_mod, "list_files_at_ref", spy_list)

    bundle, _, shards = build_audit_bundle(
        repo, ["svc"], base="main", max_shard_files=2, split_roles=True
    )
    assert len(shards) == 5  # 10 files / 2 per shard -> 5 shards
    # With caching across 1 root + 5 shards: only 2 ls-tree calls total (pitfalls + adr)
    assert len(list_calls) == 2
    # And each unique rule/pitfall/ADR file is fetched from git at most ONCE (1 + 4 + 3 = 8)
    assert len(read_calls) == len(set(read_calls))
    assert len(read_calls) <= 8
    assert len(bundle["audit_shards"]) == 5


def test_vl_h6b_module_boundary_packing_and_best_fit_decreasing(tmp_path: Path) -> None:
    assert DEFAULT_AUDIT_MAX_SHARD_CHARS >= 55_000

    # 1. Best-Fit Decreasing eliminates micro-shards vs Next-Fit
    skewed_files = [
        {"path": "svc/a.py", "char_count": 25_000},
        {"path": "svc/b.py", "char_count": 40_000},
        {"path": "svc/c.py", "char_count": 20_000},
        {"path": "svc/d.py", "char_count": 15_000},
    ]
    packed = _partition_audit_shards(
        skewed_files, [], max_shard_files=6, max_shard_chars=60_000
    )
    assert len(packed) == 2
    shard_sizes = sorted(sum(f["char_count"] for f in files) for _, files in packed)
    assert shard_sizes == [40_000, 60_000]

    # 2. Module boundary flushing never mixes unrelated stacks (Java + Python + JS)
    repo = init_git_repo(tmp_path / "vl-h6b")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, "backend-java/App.java", "class App {}\n")
    write_text(repo, "agent-python/main.py", "def main():\n    return 1\n")
    write_text(repo, "frontend/App.ts", "export const app = 1;\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: multi-stack")

    bundle, _, shards = build_audit_bundle(
        repo,
        ["backend-java", "agent-python", "frontend"],
        base="main",
        max_shard_files=6,
        max_shard_chars=60_000,
        split_roles=True,
    )
    # 3 distinct top-level modules -> 3 separate shards even though all 3 files are tiny!
    assert len(shards) == 3
    for sh in bundle["audit_shards"]:
        top_dirs = {p.split("/", 1)[0] for p in sh["file_paths"]}
        assert len(top_dirs) == 1
        assert sh["module"] == next(iter(top_dirs))


def test_vl_h6c_dedup_root_bundle_conditional_rule_auditor_and_contract_sharding(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "vl-h6c")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
contract_groups:
  - name: "api-web"
    watch_globs: ["backend/**", "frontend/**"]
""",
    )
    write_text(
        repo,
        ".veriloop/pitfalls/PIT-0001-backend.md",
        "---\napplies_to:\n  - backend/**\n---\n# Backend-only pitfall\nCheck SQL bounds.\n",
    )
    write_text(repo, "backend/svc.py", "def query():\n    return 1\n")
    write_text(repo, "frontend/view.ts", "export const v = 1;\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    # 1. With backend-only pitfall: ONLY backend shard gets aicr-rule-auditor-<idx>.json
    bundle, bundle_path, _ = build_audit_bundle(
        repo, ["backend", "frontend"], base="main", split_roles=True
    )
    bundles_dir = repo / ".veriloop/reports/bundles"

    # Root audit bundle with split_roles=True keeps lightweight file index (no numbered_content bloat)
    assert all("numbered_content" not in item for item in bundle["audit_files"])
    assert all("shard_id" in item and "module" in item for item in bundle["audit_files"])
    assert all("files" not in sh for sh in bundle["audit_shards"])

    # Only 1 dedicated aicr-rule-auditor slice (for backend shard), NOT 2!
    rule_files_on_disk = sorted(bundles_dir.glob("aicr-rule-auditor-*.json"))
    assert len(rule_files_on_disk) == 1
    assert bundle["rule_auditor_mode"] == "dedicated_slices"
    rule_payload = json.loads(rule_files_on_disk[0].read_text(encoding="utf-8"))
    assert rule_payload["module"] == "backend"
    assert len(rule_payload["scoped_context"]["pitfalls"]) == 1

    # audit-shard-N.json omits duplicated pitfall prose bodies (keeps lightweight scoped_rule_refs)
    shard1 = json.loads((bundles_dir / "audit-shard-1.json").read_text(encoding="utf-8"))
    assert "scoped_context" not in shard1
    assert "scoped_rule_refs" in shard1

    # 2. When NO rules/pitfalls/ADRs match ANY shard: ZERO aicr-rule-auditor-*.json files written on disk
    bundle_no_rules, _, _ = build_audit_bundle(
        repo, ["frontend"], base="main", split_roles=True
    )
    assert list(bundles_dir.glob("aicr-rule-auditor*.json")) == []
    assert bundle_no_rules["rule_auditor_mode"] == "shared_audit_shards"
    assert bundle_no_rules["role_bundles"]["aicr-rule-auditor"] == bundle_no_rules["role_bundles"]["aicr-module-reviewer"]

    # 3. Oversized aicr-contract-auditor payload shards cleanly into aicr-contract-auditor-1..N
    big_bundle: dict[str, Any] = {
        "version": 1,
        "review_mode": "diff",
        "changed_files": [
            {"path": f"api/f{i}.py", "diff": "+" + ("a" * 20_000)} for i in range(4)
        ],
        "contract_pairs": [
            {
                "group": f"grp-{i}",
                "changed_files": [f"api/f{i}.py"],
                "unchanged_peer_files": [f"web/p{i}.ts"],
            }
            for i in range(4)
        ],
        "cross_layer_peer_files": [
            {"path": f"web/p{i}.ts", "group": f"grp-{i}", "numbered_content": "1: " + ("b" * 10_000)}
            for i in range(4)
        ],
        "scoped_context": {"rule_files": []},
    }
    contract_slices = slice_bundle_for_role(
        big_bundle, "aicr-contract-auditor", max_contract_chars=60_000
    )
    assert len(contract_slices) >= 2
    assert [stem for stem, _ in contract_slices] == [
        f"aicr-contract-auditor-{i}" for i in range(1, len(contract_slices) + 1)
    ]
    assert all(payload["shard_count"] == len(contract_slices) for _, payload in contract_slices)


def test_vl_h6d_explicit_audit_file_truncation_reporting_and_marker(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "vl-h6d")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    big_lines = [f"value_{i:04d} = '{'x' * 70}'" for i in range(1, 500)]
    write_text(repo, "pkg/large.py", "\n".join(big_lines) + "\n")
    write_text(repo, "pkg/small.py", "X = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    bundle, _, shards = build_audit_bundle(repo, ["pkg"], base="main", split_roles=True)
    assert len(bundle["truncated_files"]) == 1
    rec = bundle["truncated_files"][0]
    assert rec["path"] == "pkg/large.py"
    assert rec["total_lines"] == 499
    assert 1 <= rec["included_lines"] < rec["total_lines"]
    assert rec["included_chars"] <= MAX_AUDIT_FILE_CHARS
    assert rec["total_chars"] > rec["included_chars"]

    # Shard JSON also records truncated_files and includes explicit truncation marker
    shard_with_large = None
    for sf in shards:
        sdata = json.loads(sf.read_text(encoding="utf-8"))
        if any(f["path"] == "pkg/large.py" for f in sdata["audit_files"]):
            shard_with_large = sdata
            break
    assert shard_with_large is not None
    assert len(shard_with_large["truncated_files"]) == 1
    large_entry = next(f for f in shard_with_large["audit_files"] if f["path"] == "pkg/large.py")
    expected_marker = f"# [TRUNCATED: showing lines 1..{rec['included_lines']} of 499]"
    assert expected_marker in large_entry["numbered_content"]


def test_vl_h7_strict_verdict_allowlist_and_accounting(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "vl-h7")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, "src/app.py", "def f(x):\n    return x / 0\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    judged = write_text(
        tmp_path,
        "judged.json",
        json.dumps(
            {
                "subagent_id": "aicr-judge",
                "findings": [
                    {"id": "C-001", "status": "confirmed", "file": "src/app.py", "start_line": 2, "severity": "P1", "confidence": 92, "title": "Real bug"},
                    {"id": "C-002", "status": "falsified", "file": "src/app.py", "start_line": 2, "severity": "P1", "confidence": 10, "title": "Falsified"},
                    {"id": "C-003", "status": "rejected", "file": "src/app.py", "start_line": 2, "severity": "P1", "confidence": 10, "title": "Rejected"},
                    {"id": "C-004", "status": "dismissed", "file": "src/app.py", "start_line": 2, "severity": "P1", "confidence": 10, "title": "Dismissed"},
                    {"id": "C-005", "status": "duplicate", "merged_into": "C-001", "file": "src/app.py", "start_line": 2, "severity": "P1", "confidence": 90, "title": "Dup 1"},
                    {"id": "C-006", "status": "merged", "merged_into": "C-001", "file": "src/app.py", "start_line": 2, "severity": "P1", "confidence": 90, "title": "Dup 2"},
                    {"id": "C-007", "verdict": "duplicate", "merged_into": "C-001", "file": "src/app.py", "start_line": 2, "severity": "P1", "confidence": 90, "title": "Dup via verdict key"},
                    {"id": "C-008", "status": "inconclusive", "file": "src/app.py", "start_line": 2, "severity": "P1", "confidence": 90, "title": "Inconclusive"},
                    {"id": "C-009", "status": "uncertain", "file": "src/app.py", "start_line": 2, "severity": "P1", "confidence": 90, "title": "Uncertain"},
                    {"id": "C-010", "status": "needs_review", "file": "src/app.py", "start_line": 2, "severity": "P0", "confidence": 99, "title": "Unknown verdict must NOT be confirmed"},
                    {"id": "C-011", "file": "src/app.py", "start_line": 2, "severity": "P0", "confidence": 99, "title": "Missing status must NOT be confirmed"},
                ],
            }
        ),
    )

    sarif_path = tmp_path / "out.sarif"
    rep = render_report(repo, [judged], base="main", sarif_path=sarif_path, update_state=True)
    cov = rep["coverage"]
    assert len(rep["inline_comments"]) == 1
    assert rep["inline_comments"][0]["id"] == "C-001"
    assert cov["falsified_count"] == 3
    assert cov["duplicate_count"] == 3
    assert cov["inconclusive_count"] == 4
    assert "3 falsified, 3 duplicate, 4 inconclusive" in rep["markdown"]

    sarif_doc = json.loads(sarif_path.read_text(encoding="utf-8"))
    assert len(sarif_doc["runs"][0]["results"]) == 1
    assert len(load_review_state(repo)["open_findings"]) == 1


def test_vl_m1_m2_cjk_tokens_cross_category_dedup_rule_ids_and_snippet_reslice(tmp_path: Path) -> None:
    # VL-M2: CJK 2-grams, single-char fallback, and English tokens
    toks_a = _title_tokens("空指针异常导致服务崩溃")
    toks_b = _title_tokens("空指针异常未处理导致服务崩溃")
    assert toks_a and toks_b
    assert len(toks_a & toks_b) / min(len(toks_a), len(toks_b)) >= 0.7
    assert _title_tokens("空") == {"空"}
    assert "division" in _title_tokens("Division by zero")

    repo = init_git_repo(tmp_path / "vl-m1-m2")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    src_lines = [f"line_{i} = {i}" for i in range(1, 220)]
    write_text(repo, "src/badge_service.py", "\n".join(src_lines) + "\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    cand_dir = tmp_path / "cands"
    cand_dir.mkdir()
    # 1. Cross-category same-bug overlapping spans (197..204 vs 198..204, IoU=7/8) sharing symbol `save_badge_payload`
    # 2. Adjacent CJK findings (22..22 vs 24..24) with different categories merging via CJK 2-gram Jaccard
    # 3. Distinct bugs with nested spans (9..17 vs 15..16, IoU=2/9) and unrelated titles MUST NOT merge!
    write_text(
        cand_dir,
        "mod.json",
        json.dumps(
            {
                "subagent_id": "aicr-module-reviewer",
                "suspicions": [
                    {
                        "file": "src/badge_service.py",
                        "start_line": 197,
                        "end_line": 203,
                        "category": "error-handling",
                        "title": "Unhandled overflow in save_badge_payload",
                        "trigger_path": "save_badge_payload(raw) fails on long input",
                        "evidence_snippets": ["197: line_197 = 197"],
                        "related_rule_id": None,
                    },
                    {
                        "file": "src/badge_service.py",
                        "start_line": 22,
                        "end_line": 22,
                        "category": "correctness",
                        "title": "空指针异常导致服务崩溃",
                    },
                    {
                        "file": "src/badge_service.py",
                        "start_line": 9,
                        "end_line": 17,
                        "category": "contract",
                        "title": "badge truncated to 64 chars exceeding DB VARCHAR(32)",
                        "trigger_path": "badge_service.py:9 MAX_BADGE_LENGTH=64 vs 001_create_user_profile.sql VARCHAR(32)",
                    },
                ],
            }
        ),
    )
    write_text(
        cand_dir,
        "rule.json",
        json.dumps(
            {
                "subagent_id": "aicr-rule-auditor",
                "suspicions": [
                    {
                        "file": "src/badge_service.py",
                        "start_line": 198,
                        "end_line": 205,
                        "category": "contract",
                        "title": "save_badge_payload exceeds DB VARCHAR limit",
                        "trigger_path": "save_badge_payload writes 64 chars into VARCHAR(32)",
                        "evidence_snippets": ["205: line_205 = 205"],
                        "related_rule_id": "PIT-0001",
                    },
                    {
                        "file": "src/badge_service.py",
                        "start_line": 24,
                        "end_line": 24,
                        "category": "error-handling",
                        "title": "空指针异常未处理导致服务崩溃",
                    },
                    {
                        "file": "src/badge_service.py",
                        "start_line": 15,
                        "end_line": 16,
                        "category": "correctness",
                        "title": "Empty badge returns '' instead of raising ValueError per spec",
                        "trigger_path": "spec.md req #1 vs badge_service.py:15-16",
                    },
                ],
            }
        ),
    )

    pref, _ = prefilter_candidates(repo, [cand_dir], base="main")
    assert pref["stats"]["deduped_merged_count"] == 2
    assert pref["stats"]["surviving_candidates"] == 4

    first = pref["candidates"][0]
    assert first["start_line"] == 197
    assert first["end_line"] == 205
    assert first["corroborated_by"] == ["aicr-module-reviewer", "aicr-rule-auditor"]
    assert first["related_rule_id"] == "PIT-0001"
    assert first["related_rule_ids"] == ["PIT-0001"]
    assert first["evidence_snippets"] == ["197: line_197 = 197", "205: line_205 = 205"]
    # Re-sliced verified_source_snippet must cover expanded range (lines 195..207)
    assert "205: line_205 = 205" in first["verified_source_snippet"]
    assert "207: line_207 = 207" in first["verified_source_snippet"]

    second = pref["candidates"][1]
    assert second["start_line"] == 22
    assert second["end_line"] == 24
    assert second["corroborated_by"] == ["aicr-module-reviewer", "aicr-rule-auditor"]

    # Nested spans (9..17 vs 15..16) with distinct titles/categories stay separate!
    nested_spans = {(c["start_line"], c["end_line"]) for c in pref["candidates"][2:]}
    assert nested_spans == {(9, 17), (15, 16)}


def test_vl_m6_first_init_sec1_markdown_message_is_accurate(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "vl-m6")
    write_text(repo, "app.py", "x = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: initial repo without veriloop")

    git(repo, "checkout", "-b", "feat/init-veriloop")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, "app.py", "x = 2\n")

    judged = write_text(tmp_path, "judged.json", json.dumps({"findings": []}))
    rep = render_report(repo, [judged], base="main", update_state=False)
    assert "first-init" in rep["coverage"]["policy_source"]
    assert "review executed against base policy" not in rep["markdown"]
    assert "working-tree policy was loaded" in rep["markdown"]


def test_vl_m7_stage2_to_stage4_candidate_completeness_verification(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "vl-m7")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, "src/app.py", "\n".join(f"x_{i} = {i}" for i in range(1, 25)) + "\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    # Seed existing open finding to verify silent omissions do not clear state
    state = load_review_state(repo)
    state["open_findings"] = [{"id": "PRIOR-1", "file": "src/app.py", "title": "Keep me", "status": "open"}]
    save_review_state(repo, state)

    _, bundle_path = build_bundle(repo, base="main")
    cand_file = write_text(
        tmp_path,
        "cands.json",
        json.dumps(
            {
                "subagent_id": "aicr-module-reviewer",
                "suspicions": [
                    {"file": "src/app.py", "start_line": 2, "end_line": 2, "category": "correctness", "title": "Bug one"},
                    {"file": "src/app.py", "start_line": 10, "end_line": 10, "category": "security", "title": "Bug two"},
                    {"file": "src/app.py", "start_line": 20, "end_line": 20, "category": "performance", "title": "Bug three"},
                ],
            }
        ),
    )
    pref_out = repo / ".veriloop/reports/prefiltered.json"
    pref, _ = prefilter_candidates(repo, [cand_file], base="main", out_path=pref_out, bundle_path=bundle_path)
    assert [c["candidate_id"] for c in pref["candidates"]] == ["C-001", "C-002", "C-003"]

    # Case A: Judge silently drops C-002
    incomplete_judged = write_text(
        tmp_path,
        "judged_incomplete.json",
        json.dumps(
            {
                "findings": [
                    {"id": "C-001", "status": "falsified", "file": "src/app.py", "start_line": 2, "title": "Bug one"},
                    {"id": "C-003", "status": "inconclusive", "file": "src/app.py", "start_line": 20, "title": "Bug three"},
                ]
            }
        ),
    )
    rep_inc = render_report(repo, [incomplete_judged], base="main", bundle_path=bundle_path, update_state=True)
    assert rep_inc["coverage"]["prefiltered_count"] == 3
    assert rep_inc["coverage"]["missing_candidate_ids"] == ["C-002"]
    assert rep_inc["risk_level"] == "MEDIUM"
    assert "Incomplete Judge Coverage Warning" in rep_inc["markdown"]
    assert "C-002" in rep_inc["markdown"]
    assert len(load_review_state(repo)["open_findings"]) == 1

    # Case B: Judge accounts for ALL 3 (confirmed/duplicate/falsified)
    complete_judged = write_text(
        tmp_path,
        "judged_complete.json",
        json.dumps(
            {
                "findings": [
                    {"id": "C-001", "status": "falsified", "file": "src/app.py", "start_line": 2, "title": "Bug one"},
                    {"id": "C-002", "status": "duplicate", "merged_into": "C-001", "file": "src/app.py", "start_line": 10, "title": "Bug two"},
                    {"id": "C-003", "status": "inconclusive", "file": "src/app.py", "start_line": 20, "title": "Bug three"},
                ]
            }
        ),
    )
    rep_ok = render_report(repo, [complete_judged], base="main", bundle_path=bundle_path, update_state=False)
    assert rep_ok["coverage"]["prefiltered_count"] == 3
    assert rep_ok["coverage"]["missing_candidate_ids"] == []
    assert rep_ok["risk_level"] == "LOW"


def test_vl_m8_peer_keyword_windows_sql_priority_and_module_reviewer_contract(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "vl-m8")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
contract_groups:
  - name: "api-dto-db"
    watch_globs: ["api/**", "db/**", "web/**"]
""",
    )
    write_text(repo, "api/dto.py", "class BadgeDto:\n    id: int\n")
    # Build a 380-line peer file with `badge_label` defined at line 340 (well past line 200!)
    peer_lines = [f"// filler line {i}" for i in range(1, 381)]
    peer_lines[339] = "export interface UserProfile { badge_label: string; }"
    write_text(repo, "web/profile_types.ts", "\n".join(peer_lines) + "\n")
    write_text(repo, "web/other_types.ts", "\n".join(f"// unrelated {i}" for i in range(1, 260)) + "\n")
    # Add 10 SQL seed files and 3 migration files to verify code peers are never crowded out
    for i in range(1, 11):
        write_text(
            repo,
            f"db/seed_{i:02d}.sql",
            "\n".join(f"INSERT INTO items VALUES ({j}, '{'z' * 80}');" for j in range(1, 120)) + "\n",
        )
    for i in range(1, 4):
        write_text(
            repo,
            f"db/V{i:02d}__schema.sql",
            f"CREATE TABLE t_{i} (id INT PRIMARY KEY, badge_label VARCHAR(32));\n",
        )
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    # Seed guardrail-latest.json to verify compact summary in aicr-module-reviewer slice
    write_text(
        repo,
        ".veriloop/reports/guardrail-latest.json",
        json.dumps(
            {
                "mode": "fast",
                "summary": {"errors": 0, "warnings": 1, "exit_code": 0},
                "gates": [
                    {
                        "gate": "gate-4-contract",
                        "status": "warn",
                        "error_count": 0,
                        "warning_count": 1,
                        "findings": [
                            {
                                "gate": "gate-4-contract",
                                "rule_id": "contract:cross-layer-drift",
                                "level": "WARNING",
                                "file": "api/dto.py",
                                "line": 2,
                                "message": "Single-sided contract edit",
                                "remediation_hint": "Check peer files",
                            }
                        ],
                    }
                ],
            }
        ),
    )

    # 1. Working-tree dirty edit on HEAD == base -> diff_source == "working_tree"
    write_text(repo, "api/dto.py", "class BadgeDto:\n    id: int\n    badgeLabel: str\n    MAX_BADGE_LEN = 64\n")
    bundle_wt, _ = build_bundle(repo, base="main", split_roles=True)
    assert bundle_wt["diff_source"] == "working_tree"
    assert bundle_wt["working_tree_dirty"] is True

    mod_slice = json.loads(
        (repo / ".veriloop/reports/bundles/aicr-module-reviewer.json").read_text(encoding="utf-8")
    )
    assert mod_slice["diff_source"] == "working_tree"
    assert mod_slice["guardrail_summary"] is not None
    assert mod_slice["guardrail_summary"]["warnings"] == 1
    assert mod_slice["guardrail_summary"]["gates"][0]["gate"] == "gate-4-contract"
    assert len(mod_slice["guardrail_summary"]["key_findings"]) == 1

    # Verify peer extraction: code peers prioritized first & keyword window captured line 340!
    peers_by_path = {p["path"]: p for p in bundle_wt["cross_layer_peer_files"]}
    peer_paths = [p["path"] for p in bundle_wt["cross_layer_peer_files"]]
    assert "web/profile_types.ts" in peers_by_path
    assert "web/other_types.ts" in peers_by_path
    assert peer_paths.index("web/profile_types.ts") < min(
        idx for idx, p in enumerate(peer_paths) if p.endswith(".sql")
    )
    prof_peer = peers_by_path["web/profile_types.ts"]
    assert prof_peer["extraction_mode"] == "keyword_windows"
    assert "340: export interface UserProfile { badge_label: string; }" in prof_peer["numbered_content"]
    assert any(tok.lower() == "badge_label" for tok in prof_peer["matched_identifiers"])

    other_peer = peers_by_path["web/other_types.ts"]
    assert other_peer["extraction_mode"] == "head"

    for p in bundle_wt["cross_layer_peer_files"]:
        if p["path"].endswith(".sql"):
            assert len(p["numbered_content"]) <= MAX_SQL_PEER_CHARS + 128

    # 2. Committed branch change with clean tree -> diff_source == "commit"
    git(repo, "checkout", "-b", "feat/committed")
    git(repo, "add", "api/dto.py")
    git(repo, "commit", "-m", "feat: commit dto")
    bundle_commit, _ = build_bundle(repo, base="main")
    assert bundle_commit["diff_source"] == "commit"
    assert bundle_commit["working_tree_dirty"] is False

    # 3. Committed branch + further uncommitted edit -> diff_source == "mixed"
    write_text(repo, "api/dto.py", "class BadgeDto:\n    id: int\n    badgeLabel: str\n    MAX_BADGE_LEN = 128\n")
    bundle_mixed, _ = build_bundle(repo, base="main")
    assert bundle_mixed["diff_source"] == "mixed"
    assert bundle_mixed["working_tree_dirty"] is True


def test_vl_l2_scoped_pitfall_adr_filtering_and_doc_exclusion_in_audit(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "vl-l2")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/pitfalls/PIT-0001-backend.md",
        "---\napplies_to:\n  - backend/**\n---\n# Backend-only pitfall\n",
    )
    write_text(
        repo,
        ".veriloop/pitfalls/PIT-0002-tag-only.md",
        "---\ntags:\n  - sql\n---\n# SQL-tag pitfall\n",
    )
    write_text(
        repo,
        ".veriloop/adr/ADR-0001-backend.md",
        "---\naffects:\n  - backend/**\n---\n# Backend ADR\n",
    )
    # 8 global unscoped pitfalls to verify bounded fallback cap
    for i in range(3, 11):
        write_text(repo, f".veriloop/pitfalls/PIT-00{i:02d}-global.md", f"# Global {i}\nAlways validate.\n")

    write_text(repo, "backend/svc.py", "def run():\n    return 1\n")
    write_text(repo, "frontend/app.ts", "export const x = 1;\n")
    write_text(repo, "frontend/README.md", "# Frontend Docs\n")
    write_text(repo, "frontend/notes.txt", "plain notes\n")
    write_text(repo, "frontend/guide.rst", "rst guide\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    # Audit frontend directory: excludes README.md/notes.txt/guide.rst and excludes backend/tag-only cards!
    fe_bundle, _, _ = build_audit_bundle(repo, ["frontend"], base="main")
    fe_paths = {f["path"] for f in fe_bundle["audit_files"]}
    assert fe_paths == {"frontend/app.ts"}

    fe_pitfalls = {p["path"] for p in fe_bundle["scoped_context"]["pitfalls"]}
    fe_adrs = {a["path"] for a in fe_bundle["scoped_context"]["adrs"]}
    assert ".veriloop/pitfalls/PIT-0001-backend.md" not in fe_pitfalls
    assert ".veriloop/pitfalls/PIT-0002-tag-only.md" not in fe_pitfalls
    assert ".veriloop/adr/ADR-0001-backend.md" not in fe_adrs
    assert len(fe_pitfalls) <= MAX_GLOBAL_FALLBACK_CARDS

    # Audit backend directory: DOES include PIT-0001 and ADR-0001
    be_bundle, _, _ = build_audit_bundle(repo, ["backend"], base="main")
    be_pitfalls = {p["path"] for p in be_bundle["scoped_context"]["pitfalls"]}
    be_adrs = {a["path"] for a in be_bundle["scoped_context"]["adrs"]}
    assert ".veriloop/pitfalls/PIT-0001-backend.md" in be_pitfalls
    assert ".veriloop/adr/ADR-0001-backend.md" in be_adrs

    # Explicitly targeting a single markdown file DOES include it
    doc_bundle, _, _ = build_audit_bundle(repo, ["frontend/README.md"], base="main")
    assert [f["path"] for f in doc_bundle["audit_files"]] == ["frontend/README.md"]


def test_vl_l3_cross_model_list_subagent_no_judge_overwrite_dirty_sha_and_max_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_git_repo(tmp_path / "vl-l3")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, "src/app.py", "def f(x):\n    return x / 0\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/vl-l3")
    write_text(repo, "src/app.py", "def f(x):\n    return x / 0  # edited\n")
    git(repo, "add", "src/app.py")
    git(repo, "commit", "-m", "feat: commit edit")

    _, bundle_path = build_bundle(repo, base="main", split_roles=True)
    # Plant a sentinel bundles/aicr-judge.json to prove cross_model does NOT overwrite it
    sentinel_judge = repo / ".veriloop/reports/bundles/aicr-judge.json"
    sentinel_judge.parent.mkdir(parents=True, exist_ok=True)
    sentinel_judge.write_text('{"sentinel": "keep"}\n', encoding="utf-8")

    def fake_invoke(cmd: str, prompt: str, cwd: Path, **kwargs: object) -> Any:
        if "PREFILTERED CANDIDATES" in prompt:
            return {
                "subagent_id": "aicr-judge",
                "findings": [
                    {
                        "id": "C-001",
                        "status": "confirmed",
                        "file": "src/app.py",
                        "start_line": 2,
                        "end_line": 2,
                        "severity": "P1",
                        "confidence": 94,
                        "category": "correctness",
                        "title": "Division by zero",
                        "corroborated_by": ["aicr-module-reviewer"],
                    }
                ],
            }
        # Return a bare JSON list without subagent_id
        return [
            {
                "file": "src/app.py",
                "start_line": 2,
                "end_line": 2,
                "category": "correctness",
                "title": "Division by zero",
            }
        ]

    monkeypatch.setattr("veriloop.review.cross_model.invoke_reviewer_cmd", fake_invoke)
    rep_clean = run_cross_model_review(repo, bundle_path, reviewer_cmd="dummy", base="main")

    # 1. Sentinel bundles/aicr-judge.json was NOT overwritten
    assert json.loads(sentinel_judge.read_text(encoding="utf-8")) == {"sentinel": "keep"}

    # 2. Bare JSON list preserved subagent_id cleanly
    saved_cand = json.loads(
        (repo / ".veriloop/reports/cross_model/candidates/aicr-module-reviewer.json").read_text(encoding="utf-8")
    )
    assert saved_cand["subagent_id"] == "aicr-module-reviewer"
    assert saved_cand["suspicions"][0]["subagent_id"] == "aicr-module-reviewer"

    # 3. Clean commit render advanced last_reviewed_sha to HEAD and marked working_tree_dirty=False
    state_clean = load_review_state(repo)
    clean_sha = state_clean["last_reviewed_sha"]
    assert clean_sha == rep_clean["head_sha"]
    assert state_clean["working_tree_dirty"] is False

    # 4. Dirty working-tree render must NOT advance last_reviewed_sha to a new HEAD
    write_text(repo, "src/app.py", "def f(x):\n    return x / 0  # commit 2\n")
    git(repo, "add", "src/app.py")
    git(repo, "commit", "-m", "feat: commit 2")
    # Now add uncommitted working-tree edit!
    write_text(repo, "src/app.py", "def f(x):\n    return x / 0  # dirty uncommitted\n")
    judged_dirty = write_text(tmp_path, "judged_dirty.json", json.dumps({"findings": []}))
    rep_dirty = render_report(repo, [judged_dirty], base="main", update_state=True)
    assert rep_dirty["coverage"]["working_tree_dirty"] is True
    state_dirty = load_review_state(repo)
    assert state_dirty["working_tree_dirty"] is True
    assert state_dirty["last_reviewed_sha"] == clean_sha  # NOT advanced to commit 2 HEAD!
    assert state_dirty["last_reviewed_sha"] != rep_dirty["head_sha"]

    # 5. record_fix_attempt honors updated max_retries instead of stale saved 3
    state_dirty["max_auto_fix_retries"] = 3
    state_dirty["auto_fix_retries"] = 2
    save_review_state(repo, state_dirty)

    assert record_fix_attempt(repo, max_retries=5) == (3, False)
    assert load_review_state(repo)["max_auto_fix_retries"] == 5
    assert record_fix_attempt(repo, max_retries=5) == (4, False)
    assert record_fix_attempt(repo, max_retries=5) == (5, True)

    # Lowering max_retries below stale value also takes effect immediately
    assert record_fix_attempt(repo, max_retries=2) == (6, True)
    assert load_review_state(repo)["max_auto_fix_retries"] == 2


def test_verification_round_edge_cases_empty_json_pr_commenter_shared_audit_prefilter_iso_and_peer_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_git_repo(tmp_path / "verify-edges")
    write_text(repo, "src/app.py", "def run():\n    return 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base without veriloop")

    # 1. Empty 0-byte JSON & non-list `findings` schema are recorded as malformed & protect review-state.json
    state = load_review_state(repo)
    state["open_findings"] = [{"id": "KEEP-1", "file": "src/app.py", "title": "Keep open", "status": "open"}]
    save_review_state(repo, state)

    bad_dir = tmp_path / "bad_inputs"
    bad_dir.mkdir()
    write_text(bad_dir, "empty.json", "")
    write_text(bad_dir, "whitespace.json", "   \n\t  ")
    write_text(bad_dir, "bad_schema.json", json.dumps({"subagent_id": "aicr-judge", "findings": "none"}))

    pref_bad, _ = prefilter_candidates(repo, [bad_dir], base="main")
    assert pref_bad["stats"]["malformed_input_count"] == 3
    assert any("empty.json" in p for p in pref_bad["stats"]["malformed_input_files"])
    assert any("bad_schema.json" in p for p in pref_bad["stats"]["malformed_input_files"])

    empty_judged = write_text(tmp_path, "standalone/empty_judged.json", "")
    rep_empty = render_report(repo, [empty_judged], base="main", update_state=True)
    assert len(rep_empty["coverage"]["malformed_input_files"]) == 1
    assert rep_empty["risk_level"] == "MEDIUM"
    assert len(load_review_state(repo)["open_findings"]) == 1

    # 2. Stale `.veriloop/reports/prefiltered.json` MUST NOT pollute unrelated custom-dir `render_report`
    write_text(
        repo,
        ".veriloop/reports/prefiltered.json",
        json.dumps(
            {
                "version": 1,
                "stage": "prefilter",
                "candidates": [{"candidate_id": "C-999", "file": "src/app.py", "start_line": 1}],
            }
        ),
    )
    unrelated_judged = write_text(tmp_path, "unrelated_run/judged.json", json.dumps({"findings": []}))
    rep_iso = render_report(repo, [unrelated_judged], base="main", update_state=False)
    assert rep_iso["coverage"]["prefiltered_count"] is None
    assert rep_iso["coverage"]["missing_candidate_ids"] == []
    assert rep_iso["risk_level"] == "LOW"

    # Meanwhile, inputs inside a subdir of `.veriloop/reports/` DO discover `.veriloop/reports/prefiltered.json`
    sub_judged = write_text(repo, ".veriloop/reports/judged/j.json", json.dumps({"findings": []}))
    rep_sub = render_report(repo, [sub_judged], base="main", update_state=False)
    assert rep_sub["coverage"]["prefiltered_count"] == 1
    assert rep_sub["coverage"]["missing_candidate_ids"] == ["C-999"]

    # 3. pr_commenter SEC-1 wording for `first-init` and `working_tree`
    pr_first = build_pr_review_payload(
        repo,
        {
            "head_sha": "abc12345",
            "risk_level": "HIGH",
            "coverage": {
                "policy_source": "working_tree (first-init)",
                "policy_modified_in_diff": [".veriloop/profile.yaml"],
                "collapsible_count": 0,
            },
            "inline_comments": [],
        },
        base_ref="main",
        repo_slug="acme/demo",
    )
    assert "review executed against base branch policy" not in pr_first["body"]
    assert "working-tree policy was loaded" in pr_first["body"]

    pr_wt = build_pr_review_payload(
        repo,
        {
            "head_sha": "abc12345",
            "risk_level": "HIGH",
            "coverage": {
                "policy_source": "working_tree",
                "policy_modified_in_diff": [".veriloop/profile.yaml"],
                "collapsible_count": 0,
            },
            "inline_comments": [],
        },
        base_ref="main",
        repo_slug="acme/demo",
    )
    assert "review executed against base branch policy" not in pr_wt["body"]
    assert "policy loaded from working tree" in pr_wt["body"]

    # 4. Single oversized line in `_extract_peer_content` obeys `max_chars` strictly
    huge_sql_line = "INSERT INTO seed VALUES " + ("(1, 'abcdef')," * 1500)
    snippet_small, trunc_small, mode_small, _ = _extract_peer_content(
        [huge_sql_line], [], max_lines=200, max_chars=MAX_SQL_PEER_CHARS
    )
    assert trunc_small is True
    assert mode_small == "head"
    assert len(snippet_small) <= MAX_SQL_PEER_CHARS

    huge_many = [huge_sql_line] + [f"-- line {i}" for i in range(2, 260)]
    snippet_head, trunc_head, mode_head, _ = _extract_peer_content(
        huge_many, [], max_lines=200, max_chars=MAX_SQL_PEER_CHARS
    )
    assert trunc_head is True
    assert mode_head == "head"
    assert len(snippet_head) <= MAX_SQL_PEER_CHARS

    snippet_kw, trunc_kw, mode_kw, _ = _extract_peer_content(
        huge_many, ["INSERT"], max_lines=200, max_chars=MAX_SQL_PEER_CHARS
    )
    assert trunc_kw is True
    assert mode_kw == "keyword_windows"
    assert len(snippet_kw) <= MAX_SQL_PEER_CHARS

    # 5. `_compute_diff_source` uses merge-base so clean branch behind moved `main` + dirty edit -> `working_tree`
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    git(repo, "add", ".veriloop/profile.yaml")
    git(repo, "commit", "-m", "chore: add profile")
    git(repo, "checkout", "-b", "feat/behind-main")
    git(repo, "checkout", "main")
    write_text(repo, "src/other.py", "OTHER = 1\n")
    git(repo, "add", "src/other.py")
    git(repo, "commit", "-m", "chore: advance main")
    git(repo, "checkout", "feat/behind-main")
    write_text(repo, "src/app.py", "def run():\n    return 2  # dirty\n")
    bundle_behind, _ = build_bundle(repo, base="main")
    assert bundle_behind["diff_source"] == "working_tree"
    assert bundle_behind["working_tree_dirty"] is True

    # 6. `cross_model` audit mode runs `aicr-rule-auditor` via shared_audit_shards fallback when 0 custom rules match
    _, audit_bundle_path, _ = build_audit_bundle(repo, ["src"], base="main", split_roles=True)
    invoked_roles: list[str] = []

    def fake_audit_invoke(cmd: str, prompt: str, cwd: Path, **kwargs: object) -> Any:
        if "ISOLATED JUDGE BUNDLE" in prompt:
            return {"subagent_id": "aicr-judge", "findings": []}
        if '"role": "aicr-rule-auditor"' in prompt:
            invoked_roles.append("aicr-rule-auditor")
        elif '"role": "aicr-module-reviewer"' in prompt:
            invoked_roles.append("aicr-module-reviewer")
        return {"suspicions": []}

    monkeypatch.setattr("veriloop.review.cross_model.invoke_reviewer_cmd", fake_audit_invoke)
    run_cross_model_review(repo, audit_bundle_path, reviewer_cmd="dummy", base="main")
    assert "aicr-module-reviewer" in invoked_roles
    assert "aicr-rule-auditor" in invoked_roles
    cands_dir = repo / ".veriloop/reports/cross_model/candidates"
    assert (cands_dir / "audit-shard-1.json").is_file()
    assert (cands_dir / "aicr-rule-auditor-1.json").is_file()
