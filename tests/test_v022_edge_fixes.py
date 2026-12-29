"""Regression tests for Veriloop v0.2.2 generic edge-case fixes (NEW-1 through NEW-5)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import git, init_git_repo, write_text
from veriloop.adapters.js_ts import JsTsAdapter
from veriloop.cli import main as cli_main
from veriloop.config import load_policy
from veriloop.gates.gate1_arch import run_gate1
from veriloop.git_utils import list_tracked_and_untracked_files
from veriloop.review.bundler import build_audit_bundle, slice_bundle_for_role
from veriloop.review.incremental import load_review_state, save_review_state
from veriloop.review.synthesizer import (
    prefilter_candidates,
    render_report,
    slice_bundle_for_judge,
)


def test_new1_js_ts_side_effect_import_asi_and_file_cycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """NEW-1: Side-effect ESM imports must never be swallowed by subsequent `from` imports (with or without `;`)."""
    monkeypatch.setattr("veriloop.adapters.js_ts._find_depcruise_binary", lambda repo_root=None: None)

    repo = init_git_repo(tmp_path / "new1-js")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
detect_file_cycles: true
file_cycle_level: WARNING
modules:
  - name: renderer
    paths: ["renderer/**"]
    allow_imports_from: ["renderer"]
""",
    )
    # 1. Semicolon-terminated side-effect import followed by namespace `from` import
    write_text(
        repo,
        "renderer/entry.mjs",
        "import './side_effect.mjs';\n"
        "import * as util from './util.mjs';\n"
        "export const run = () => util.ok;\n",
    )
    # 2. ASI (no semicolons) side-effect import + string containing `from` + multiline & ES2022 import + export-from
    write_text(
        repo,
        "renderer/side_effect.mjs",
        "import './entry.mjs'\n"
        "const decoy = \"hello from './fake.mjs'\"\n"
        "import {\n"
        "  alpha,\n"
        "  'a-b' as beta,\n"
        "} from './multi.mjs'\n"
        "export const tag = 1; export { helper } from './util.mjs';\n",
    )
    write_text(repo, "renderer/util.mjs", "export const ok = true;\nexport const helper = () => 1;\n")
    write_text(repo, "renderer/multi.mjs", "export const alpha = 1;\nexport { alpha as 'a-b' };\n")
    write_text(repo, "renderer/fake.mjs", "export const fake = true;\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    all_files = list_tracked_and_untracked_files(repo)
    res = JsTsAdapter().extract_imports(repo, all_files, all_files)
    edge_pairs = {(e.source_file, e.target_file) for e in res.edges}

    assert ("renderer/entry.mjs", "renderer/side_effect.mjs") in edge_pairs
    assert ("renderer/entry.mjs", "renderer/util.mjs") in edge_pairs
    assert ("renderer/side_effect.mjs", "renderer/entry.mjs") in edge_pairs
    assert ("renderer/side_effect.mjs", "renderer/multi.mjs") in edge_pairs
    assert ("renderer/side_effect.mjs", "renderer/util.mjs") in edge_pairs
    assert ("renderer/side_effect.mjs", "renderer/fake.mjs") not in edge_pairs

    # Gate 1 must detect the intra-module file cycle `entry.mjs <-> side_effect.mjs`
    policy = load_policy(repo, base_ref="main")
    g1 = run_gate1(repo, policy, [], mode="full")
    cycle_findings = [f for f in g1.findings if f.rule_id == "arch:circular-file-dependency"]
    assert len(cycle_findings) == 1
    assert "renderer/entry.mjs" in cycle_findings[0].message
    assert "renderer/side_effect.mjs" in cycle_findings[0].message


def test_new2_contract_sharding_rule_filter_payload_floor_and_judge_peer_scoping(tmp_path: Path) -> None:
    """NEW-2: Contract slices inline only contract rules, guarantee >=40KB net payload budget, and judge scopes peers to contract candidates."""
    # 1. 1 changed file (~6KB) + 10 peers (~25KB) + 36KB general rules + 5KB contract rule -> MUST stay 1 shard (not 6-8!)
    general_rules = [
        {"path": ".veriloop/rules/change-guardrails.md", "content": "G" * 12_000},
        {"path": ".veriloop/rules/dev-and-test.md", "content": "D" * 12_000},
        {"path": ".veriloop/rules/style-guide.md", "content": "S" * 12_000},
    ]
    contract_rule = {"path": ".veriloop/rules/cross-layer-contracts.md", "content": "C" * 5_000}

    bundle: dict[str, Any] = {
        "version": 1,
        "review_mode": "audit",
        "audit_files": [{"path": "java/VideoClient.java", "numbered_content": "1: " + ("x" * 6_000)}],
        "contract_pairs": [
            {
                "group": "video-contract",
                "changed_files": ["java/VideoClient.java"],
                "unchanged_peer_files": [f"py/peer_{i}.py" for i in range(10)],
            }
        ],
        "cross_layer_peer_files": [
            {"path": f"py/peer_{i}.py", "group": "video-contract", "numbered_content": "1: " + ("p" * 2_400)}
            for i in range(10)
        ],
        "scoped_context": {"rule_files": general_rules + [contract_rule]},
    }

    slices = slice_bundle_for_role(bundle, "aicr-contract-auditor", max_contract_chars=60_000)
    assert len(slices) == 1
    stem, view = slices[0]
    assert stem == "aicr-contract-auditor"
    assert [r["path"] for r in view["scoped_context"]["rule_files"]] == [
        ".veriloop/rules/cross-layer-contracts.md"
    ]
    assert sorted(view["scoped_rule_refs"]) == [
        ".veriloop/rules/change-guardrails.md",
        ".veriloop/rules/dev-and-test.md",
        ".veriloop/rules/style-guide.md",
    ]

    # 2. Even with 30KB of contract rules + 1 small file (6KB) + 12 peers (54KB total), floor >=40KB + symmetric peer split keeps <=2 shards!
    heavy_bundle = dict(bundle)
    heavy_bundle["contract_pairs"] = [
        {
            "group": "video-contract",
            "changed_files": ["java/VideoClient.java"],
            "unchanged_peer_files": [f"py/peer_{i}.py" for i in range(12)],
        }
    ]
    heavy_bundle["cross_layer_peer_files"] = [
        {"path": f"py/peer_{i}.py", "group": "video-contract", "numbered_content": "1: " + ("p" * 4_400)}
        for i in range(12)
    ]
    heavy_bundle["scoped_context"] = {
        "rule_files": [
            {"path": ".veriloop/rules/cross-layer-contracts.md", "content": "C" * 15_000},
            {"path": ".veriloop/rules/api-schema-rules.md", "content": "A" * 15_000},
        ]
    }
    heavy_slices = slice_bundle_for_role(heavy_bundle, "aicr-contract-auditor", max_contract_chars=60_000)
    assert len(heavy_slices) == 2
    covered_peers = {p["path"] for _, v in heavy_slices for p in v["cross_layer_peer_files"]}
    assert len(covered_peers) == 12
    assert all(len(v["audit_files"]) == 1 for _, v in heavy_slices)

    # 3. slice_bundle_for_judge: non-contract candidate does NOT drag 10 contract peers into aicr-judge.json
    non_contract_pref = {
        "candidates": [
            {
                "candidate_id": "C-001",
                "file": "java/VideoClient.java",
                "start_line": 1,
                "category": "concurrency",
                "corroborated_by": ["aicr-module-reviewer"],
                "title": "Lock timeout shorter than HTTP timeout",
            }
        ]
    }
    jb_non_contract = slice_bundle_for_judge(bundle, non_contract_pref)
    assert jb_non_contract["contract_pairs"] == []
    assert jb_non_contract["cross_layer_peer_files"] == []

    # 4. Contract candidate (by category OR corroborated_by) DOES retain contract pairs & peers in aicr-judge.json
    contract_pref = {
        "candidates": [
            {
                "candidate_id": "C-002",
                "file": "java/VideoClient.java",
                "start_line": 1,
                "category": "contract",
                "corroborated_by": ["aicr-contract-auditor"],
                "title": "Status code mismatch between Java client and Python API",
            }
        ]
    }
    jb_contract = slice_bundle_for_judge(bundle, contract_pref)
    assert len(jb_contract["contract_pairs"]) == 1
    assert len(jb_contract["cross_layer_peer_files"]) == 10


def test_new3_applies_to_and_tags_complementary_or_with_strict_scope(tmp_path: Path) -> None:
    """NEW-3: `applies_to` + `tags` work via OR with `_index.yaml` `pitfall_tags`, while `strict_scope: true` locks path-only."""
    repo = init_git_repo(tmp_path / "new3-cards")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/rules/_index.yaml",
        """version: 1
scopes:
  - paths: ["guard/**"]
    pitfall_tags: ["tenant-isolation", "concurrency"]
  - paths: ["frontend/**"]
    pitfall_tags: ["vue"]
""",
    )
    # Card A: applies_to video/** + tags tenant-isolation -> MUST match guard/** via tags AND video/** via path, NOT frontend/**
    write_text(
        repo,
        ".veriloop/pitfalls/PIT-0001-tenant.md",
        "---\napplies_to:\n  - video/**\ntags:\n  - tenant-isolation\n  - concurrency\n---\n# Tenant Isolation\nAlways filter by user_id.\n",
    )
    # Card B: applies_to video/** + tags tenant-isolation + strict_scope: true -> MUST NOT match guard/** (only video/**)
    write_text(
        repo,
        ".veriloop/pitfalls/PIT-0002-strict-fm.md",
        "---\napplies_to:\n  - video/**\ntags:\n  - tenant-isolation\nstrict_scope: true\n---\n# Strict Video Only\nVideo-only rule.\n",
    )
    # Card C: Markdown bullet `- **Strict Scope**: true` -> MUST NOT match guard/**
    write_text(
        repo,
        ".veriloop/pitfalls/PIT-0003-strict-bullet.md",
        "# Strict Bullet Card\n- **Applies To**: `video/**`\n- **Tags**: `tenant-isolation`\n- **Strict Scope**: `true`\n",
    )
    # Card D: applies_to frontend/** without tags (prose mentions tenant-isolation) -> MUST NOT match guard/** (no loose body match)
    write_text(
        repo,
        ".veriloop/pitfalls/PIT-0004-frontend-prose.md",
        "---\napplies_to:\n  - frontend/**\n---\n# Frontend Only\nMentions tenant-isolation in prose only.\n",
    )
    write_text(repo, "guard/budget.py", "def check():\n    return True\n")
    write_text(repo, "video/render.py", "def render():\n    return True\n")
    write_text(repo, "frontend/app.ts", "export const x = 1;\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    # 1. Auditing guard/ matches PIT-0001 via tags, excludes strict PIT-0002/PIT-0003 and prose-only PIT-0004
    b_guard, _, _ = build_audit_bundle(repo, ["guard"], base="main", split_roles=True)
    guard_pits = [p["path"] for p in b_guard["scoped_context"]["pitfalls"]]
    assert guard_pits == [".veriloop/pitfalls/PIT-0001-tenant.md"]

    # 2. Auditing video/ matches PIT-0001, PIT-0002, PIT-0003 via applies_to path
    b_video, _, _ = build_audit_bundle(repo, ["video"], base="main", split_roles=True)
    video_pits = sorted(p["path"] for p in b_video["scoped_context"]["pitfalls"])
    assert video_pits == [
        ".veriloop/pitfalls/PIT-0001-tenant.md",
        ".veriloop/pitfalls/PIT-0002-strict-fm.md",
        ".veriloop/pitfalls/PIT-0003-strict-bullet.md",
    ]

    # 3. Auditing frontend/ matches only PIT-0004 (PIT-0001 does NOT leak into frontend)
    b_fe, _, _ = build_audit_bundle(repo, ["frontend"], base="main", split_roles=True)
    fe_pits = [p["path"] for p in b_fe["scoped_context"]["pitfalls"]]
    assert fe_pits == [".veriloop/pitfalls/PIT-0004-frontend-prose.md"]


def test_new4_dedup_prevents_same_method_over_merge_and_preserves_merged_titles(tmp_path: Path) -> None:
    """NEW-4: Distinct bugs in the same method sharing trigger_path symbols stay separate; true merges keep merged_titles."""
    repo = init_git_repo(tmp_path / "new4-dedup")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    src = "\n".join(f"// line {i}" for i in range(1, 250)) + "\n"
    write_text(repo, "src/Listener.java", src)
    write_text(repo, "src/Client.java", src)
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    cands = write_text(
        tmp_path,
        "cands.json",
        json.dumps(
            {
                "subagent_id": "aicr-module-reviewer",
                "suspicions": [
                    # Distinct bug 1A vs 1B inside the same method (lines 54-81 vs 55-80), sharing method name in trigger_path
                    {
                        "file": "src/Listener.java",
                        "start_line": 54,
                        "end_line": 81,
                        "category": "security",
                        "title": "Daily AI budget check bypassed on index retry",
                        "trigger_path": "handleSourceIndex() resolves config and skips dailyBudgetGuard",
                    },
                    {
                        "file": "src/Listener.java",
                        "start_line": 55,
                        "end_line": 80,
                        "category": "concurrency",
                        "title": "Double config resolution TOCTOU race condition",
                        "trigger_path": "handleSourceIndex() resolves config twice while user rotates settings",
                    },
                    # Distinct bug 2A vs 2B inside the same method (lines 186-227 vs 188-225)
                    {
                        "file": "src/Client.java",
                        "start_line": 186,
                        "end_line": 227,
                        "category": "error-handling",
                        "title": "Internal 401 propagated to frontend forcing logout",
                        "trigger_path": "callRender() forwards upstream response status 401 verbatim",
                    },
                    {
                        "file": "src/Client.java",
                        "start_line": 188,
                        "end_line": 225,
                        "category": "contract",
                        "title": "Upstream error response details field silently dropped",
                        "trigger_path": "callRender() parses response JSON and discards details payload",
                    },
                    # True duplicate 3A vs 3B sharing explicit related_rule_id on overlapping lines -> MUST merge & keep merged_titles
                    {
                        "file": "src/Client.java",
                        "start_line": 10,
                        "end_line": 20,
                        "category": "security",
                        "title": "Missing user_id filter on tenant query",
                        "related_rule_id": "PIT-0002",
                    },
                    {
                        "file": "src/Client.java",
                        "start_line": 11,
                        "end_line": 21,
                        "category": "data-integrity",
                        "title": "Cross-tenant read allowed in job lookup",
                        "related_rule_id": "PIT-0002",
                    },
                ],
            }
        ),
    )

    pref, _ = prefilter_candidates(repo, [cands], base="main")
    assert pref["stats"]["deduped_merged_count"] == 1
    assert pref["stats"]["surviving_candidates"] == 5

    titles = [c["title"] for c in pref["candidates"]]
    assert "Daily AI budget check bypassed on index retry" in titles
    assert "Double config resolution TOCTOU race condition" in titles
    assert "Internal 401 propagated to frontend forcing logout" in titles
    assert "Upstream error response details field silently dropped" in titles

    merged_item = next(c for c in pref["candidates"] if c["title"] == "Missing user_id filter on tenant query")
    assert merged_item["merged_titles"] == ["Cross-tenant read allowed in job lookup"]
    assert set(merged_item["merged_categories"]) == {"security", "data-integrity"}
    assert merged_item["related_rule_ids"] == ["PIT-0002"]


def test_new5_file_path_aliases_and_100pct_invalid_schema_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """NEW-5: Accept `file_path`/`path` aliases and emit explicit schema warnings on 100% invalid-location drops."""
    repo = init_git_repo(tmp_path / "new5-schema")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, "src/app.py", "def a():\n    return 1\n\ndef b():\n    return 2\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    # Seed an existing open finding to verify 100% schema drift does NOT wipe review-state.json
    state = load_review_state(repo)
    state["open_findings"] = [{"id": "PRIOR-1", "file": "src/app.py", "title": "Keep me", "status": "open"}]
    save_review_state(repo, state)

    # 1. `file_path` and `path` aliases work seamlessly in prefilter & render
    alias_cands = write_text(
        tmp_path,
        "alias_cands.json",
        json.dumps(
            {
                "subagent_id": "aicr-module-reviewer",
                "suspicions": [
                    {"file_path": "src/app.py", "start_line": 1, "end_line": 2, "category": "correctness", "title": "Via file_path"},
                    {"path": "src/app.py", "start_line": 4, "end_line": 5, "category": "security", "title": "Via path"},
                ],
            }
        ),
    )
    pref_ok, _ = prefilter_candidates(repo, [alias_cands], base="main")
    assert pref_ok["stats"]["invalid_location_count"] == 0
    assert pref_ok["stats"]["surviving_candidates"] == 2
    assert pref_ok["stats"]["schema_warning_files"] == []
    assert all(c["file"] == "src/app.py" and "_source_file" not in c for c in pref_ok["candidates"])

    alias_judged = write_text(
        tmp_path,
        "alias_judged.json",
        json.dumps(
            {
                "findings": [
                    {"id": "C-001", "status": "confirmed", "file_path": "src/app.py", "start_line": 2, "severity": "P1", "confidence": 92, "title": "Via file_path"},
                    {"id": "C-002", "status": "confirmed", "path": "src/app.py", "start_line": 5, "severity": "P2", "confidence": 88, "title": "Via path"},
                ]
            }
        ),
    )
    rep_ok = render_report(repo, [alias_judged], base="main", update_state=False)
    assert rep_ok["coverage"]["invalid_location_count"] == 0
    assert rep_ok["coverage"]["schema_warning_files"] == []
    assert len(rep_ok["inline_comments"]) == 2

    # 2. 100% invalid_location input triggers explicit schema warning in prefilter, CLI, and render (risk>=MEDIUM, state preserved)
    bad_schema = write_text(
        tmp_path,
        "bad_schema.json",
        json.dumps(
            {
                "subagent_id": "aicr-rule-auditor",
                "suspicions": [
                    {"filename": "src/app.py", "start_line": 1, "title": "Wrong key 1"},
                    {"filename": "src/app.py", "start_line": 4, "title": "Wrong key 2"},
                ],
            }
        ),
    )
    pref_out = tmp_path / "pref_bad.json"
    rc = cli_main(
        ["synthesize", "--stage", "prefilter", "--path", str(repo), "--out", str(pref_out), "--inputs", str(bad_schema)]
    )
    assert rc == 0
    captured = capsys.readouterr().out
    assert "WARNING [SCHEMA]" in captured
    assert "bad_schema.json" in captured

    pref_bad = json.loads(pref_out.read_text(encoding="utf-8"))
    assert pref_bad["stats"]["invalid_location_count"] == 2
    assert len(pref_bad["stats"]["schema_warning_files"]) == 1
    assert "bad_schema.json" in pref_bad["stats"]["schema_warning_files"][0]
    assert all("_source_file" not in inv["raw"] for inv in pref_bad["invalid_locations"])

    # Stage 4 carries forward Stage 2 schema warnings, elevates risk >= MEDIUM, and protects review-state.json
    empty_judged = write_text(tmp_path, "judged_after_bad.json", json.dumps({"findings": []}))
    rep_bad = render_report(repo, [empty_judged], base="main", prefiltered_path=pref_out, update_state=True)
    assert len(rep_bad["coverage"]["schema_warning_files"]) == 1
    assert rep_bad["risk_level"] == "MEDIUM"
    assert "Schema Drift Warning" in rep_bad["markdown"]
    assert len(load_review_state(repo)["open_findings"]) == 1
