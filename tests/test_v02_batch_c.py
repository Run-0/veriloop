"""Regression tests for Veriloop v0.2.0 Batch C (role slicing, judge slicing, --audit mode)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from veriloop.cli import main as cli_main
from veriloop.review.bundler import (
    MAX_TOTAL_DIFF_CHARS,
    build_audit_bundle,
    build_bundle,
    slice_bundle_for_role,
)
from veriloop.review.cross_model import run_cross_model_review
from veriloop.review.synthesizer import prefilter_candidates, render_report
from tests.conftest import git, init_git_repo, write_text

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_c1_split_roles_sharding_total_diff_cap_and_judge_slicing(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "c1-slice")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
contract_groups:
  - name: "api-dto"
    watch_globs: ["api/**", "web/**"]
""",
    )
    write_text(repo, "web/types.ts", "export interface User { id: string }\n")
    write_text(repo, "api/dto.py", "class UserDto:\n    id: str\n")
    write_text(repo, "spec.md", "# Requirement\nReturn user id.\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/many-files")
    write_text(repo, "api/dto.py", "class UserDto:\n    id: int\n    name: str\n")
    for idx in range(10):
        write_text(repo, f"mod_{idx % 3}/file_{idx}.py", f"def fn_{idx}():\n    return {idx}\n")

    bundle, bundle_path = build_bundle(
        repo, base="main", spec_path=repo / "spec.md", split_roles=True
    )
    assert "role_bundles" in bundle
    bundles_dir = repo / ".veriloop/reports/bundles"

    # 11 changed files -> aicr-module-reviewer splits into 2 shards, neither carrying peers/spec
    mod_slices = sorted(bundles_dir.glob("aicr-module-reviewer-*.json"))
    assert len(mod_slices) >= 2
    first_mod = json.loads(mod_slices[0].read_text(encoding="utf-8"))
    assert "cross_layer_peer_files" not in first_mod
    assert "spec" not in first_mod

    # Contract auditor carries ONLY contract-matched files + peers
    contract_slice = json.loads((bundles_dir / "aicr-contract-auditor.json").read_text(encoding="utf-8"))
    assert [f["path"] for f in contract_slice["changed_files"]] == ["api/dto.py"]
    assert any(p["path"] == "web/types.ts" for p in contract_slice["cross_layer_peer_files"])

    # Rule auditor carries scoped_context without cross_layer_peer_files
    rule_slice = json.loads((bundles_dir / "aicr-rule-auditor.json").read_text(encoding="utf-8"))
    assert "scoped_context" in rule_slice
    assert "cross_layer_peer_files" not in rule_slice

    # Spec auditor carries spec
    spec_slice = json.loads((bundles_dir / "aicr-spec-auditor.json").read_text(encoding="utf-8"))
    assert "Return user id" in (spec_slice["spec"]["content"] or "")

    # Stage 2 prefilter --bundle emits lean aicr-judge.json containing ONLY candidate file
    cand_path = write_text(
        repo,
        ".veriloop/reports/candidates/mod.json",
        json.dumps(
            {
                "subagent_id": "aicr-module-reviewer",
                "suspicions": [
                    {
                        "file": "api/dto.py",
                        "start_line": 2,
                        "end_line": 3,
                        "category": "cross-layer-contract",
                        "title": "UserDto.id type changed to int vs TS string",
                        "trigger_path": "API returns int id; TS expects string",
                        "suggested_fix": "Align types across api/dto.py and web/types.ts",
                    }
                ],
            }
        ),
    )
    prefiltered, _ = prefilter_candidates(
        repo, [cand_path], base="main", bundle_path=bundle_path
    )
    assert prefiltered.get("judge_bundle_path") == ".veriloop/reports/bundles/aicr-judge.json"
    judge_bundle = json.loads((bundles_dir / "aicr-judge.json").read_text(encoding="utf-8"))
    assert [f["path"] for f in judge_bundle["changed_files"]] == ["api/dto.py"]
    assert any(p["path"] == "web/types.ts" for p in judge_bundle["cross_layer_peer_files"])
    assert "spec" not in judge_bundle  # Not a spec candidate

    # Total diff character budget test
    from veriloop.git_utils import DiffFile
    from veriloop.review.bundler import _serialize_diff_files

    huge_changes = [
        DiffFile(path=f"big_{i}.py", status="M", raw_diff="+" + ("x" * 11_000)) for i in range(25)
    ]
    serialized, truncated = _serialize_diff_files(huge_changes)
    assert truncated is True
    assert sum(len(item["diff"]) for item in serialized) <= MAX_TOTAL_DIFF_CHARS + 25_000


def test_c2_audit_bundle_sharding_filtering_and_render_mode_isolation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = init_git_repo(tmp_path / "c2-audit")
    write_text(
        repo,
        ".veriloop/profile.yaml",
        "version: 1\ntier: standard\nreview:\n  max_inline_comments: 2\n  audit_max_findings: 5\n",
    )
    write_text(repo, ".veriloop/arch/architecture.yaml", "version: 1\n")
    for idx in range(5):
        write_text(
            repo,
            f"pkg/sub_{idx % 2}/m{idx}.py",
            "\n".join(f"line_{j} = {j}" for j in range(1, 25)) + "\n",
        )
    write_text(repo, "pkg/test_skip_me.py", "def test_x():\n    assert True\n")
    write_text(repo, "pkg/package-lock.json", '{"lockfileVersion": 3}\n')
    (repo / "pkg/bin.dat").write_bytes(b"\x00\x01\x02binary")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    # Pre-populate review-state.json to verify audit render NEVER mutates it
    state_file = write_text(
        repo,
        ".veriloop/reports/review-state.json",
        json.dumps({"last_reviewed_sha": "deadbeef", "open_findings": [{"id": "OLD-1"}]}),
    )

    rc_b = cli_main(
        [
            "bundle",
            "--path",
            str(repo),
            "--base",
            "main",
            "--audit",
            "pkg",
            "--max-shard-files",
            "2",
            "--split-roles",
        ]
    )
    assert rc_b == 0
    _ = capsys.readouterr()

    bundle_path = repo / ".veriloop/reports/review-bundle.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    assert bundle["review_mode"] == "audit"
    audited_paths = {f["path"] for f in bundle["audit_files"]}
    assert len(audited_paths) == 5
    assert "pkg/test_skip_me.py" not in audited_paths
    assert "pkg/package-lock.json" not in audited_paths
    assert "pkg/bin.dat" not in audited_paths

    shards = sorted((repo / ".veriloop/reports/bundles").glob("audit-shard-*.json"))
    assert len(shards) == 3  # 5 files with max 2 files/shard -> 3 shards

    # Explicitly including tests captures test_skip_me.py
    bundle_inc, _, _ = build_audit_bundle(repo, ["pkg"], base="main", include_tests=True)
    assert "pkg/test_skip_me.py" in {f["path"] for f in bundle_inc["audit_files"]}

    # Create 7 confirmed findings in judged.json (also try spoofing review_mode inside untrusted judged.json)
    findings = [
        {
            "id": f"C-{i:03d}",
            "status": "confirmed",
            "file": "pkg/sub_0/m0.py",
            "start_line": i,
            "end_line": i,
            "severity": "P1",
            "confidence": 95 - i,
            "category": "logic",
            "title": f"Concrete bug #{i}",
            "trigger_path": f"Call path #{i}",
            "suggested_fix": f"Fix #{i}",
        }
        for i in range(1, 8)
    ]
    judged_path = write_text(
        repo,
        ".veriloop/reports/judged.json",
        json.dumps({"subagent_id": "aicr-judge", "review_mode": "audit", "findings": findings}),
    )

    # 1. Explicit --mode audit (or trusted --bundle) honors audit_max_findings=5, preserves overflow <details>, skips state update
    audit_report = render_report(
        repo,
        [judged_path],
        base="main",
        bundle_path=bundle_path,
        review_mode="audit",
    )
    assert audit_report["review_mode"] == "audit"
    assert len(audit_report["inline_comments"]) == 5
    assert len(audit_report["overflow_comments"]) == 2
    assert "<details>" in audit_report["markdown"]
    assert "Call path #6" in audit_report["markdown"]
    assert "Fix #6" in audit_report["markdown"]
    # Verify review-state.json was NOT overwritten!
    saved_state = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved_state["last_reviewed_sha"] == "deadbeef"
    assert saved_state["open_findings"] == [{"id": "OLD-1"}]

    # 2. Without --mode or --bundle, spoofed review_mode in judged.json MUST NOT trigger audit mode
    diff_report = render_report(repo, [judged_path], base="main", update_state=False)
    assert diff_report["review_mode"] == "diff"
    assert len(diff_report["inline_comments"]) == 2  # max_inline_comments=2


def test_c2_cross_model_passes_audit_review_mode_and_uses_slices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_git_repo(tmp_path / "c2-cm-audit")
    write_text(
        repo,
        ".veriloop/profile.yaml",
        "version: 1\ntier: standard\nreview:\n  max_inline_comments: 1\n  audit_max_findings: 50\n",
    )
    write_text(repo, "svc/a.py", "def a():\n    return 1\n\ndef b():\n    return 2\n")
    write_text(repo, "svc/b.py", "def c():\n    return 3\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    state_file = write_text(
        repo,
        ".veriloop/reports/review-state.json",
        json.dumps({"last_reviewed_sha": "keepme", "open_findings": []}),
    )
    _, bundle_path, _ = build_audit_bundle(repo, ["svc"], base="main", max_shard_files=1)

    seen_prompts: list[str] = []

    def fake_invoke(cmd: str, prompt: str, cwd: Path, **kwargs: object) -> dict[str, object]:
        seen_prompts.append(prompt)
        if "ISOLATED JUDGE BUNDLE" in prompt:
            return {
                "subagent_id": "aicr-judge",
                "findings": [
                    {
                        "id": "C-001",
                        "status": "confirmed",
                        "file": "svc/a.py",
                        "start_line": 1,
                        "end_line": 2,
                        "severity": "P1",
                        "confidence": 92,
                        "category": "logic",
                        "title": "Finding 1",
                        "trigger_path": "t1",
                        "suggested_fix": "f1",
                    },
                    {
                        "id": "C-002",
                        "status": "confirmed",
                        "file": "svc/a.py",
                        "start_line": 4,
                        "end_line": 5,
                        "severity": "P1",
                        "confidence": 90,
                        "category": "logic",
                        "title": "Finding 2",
                        "trigger_path": "t2",
                        "suggested_fix": "f2",
                    },
                ],
            }
        return {
            "suspicions": [
                {
                    "file": "svc/a.py",
                    "start_line": 1,
                    "end_line": 2,
                    "category": "logic",
                    "title": "Finding 1",
                    "trigger_path": "t1",
                    "suggested_fix": "f1",
                },
                {
                    "file": "svc/a.py",
                    "start_line": 4,
                    "end_line": 5,
                    "category": "logic",
                    "title": "Finding 2",
                    "trigger_path": "t2",
                    "suggested_fix": "f2",
                },
            ]
        }

    monkeypatch.setattr("veriloop.review.cross_model.invoke_reviewer_cmd", fake_invoke)
    report = run_cross_model_review(repo, bundle_path, reviewer_cmd="dummy", base="main")

    assert report["review_mode"] == "audit"
    # Diff cap was 1, audit_max_findings is 50 -> BOTH findings appear inline!
    assert len(report["inline_comments"]) == 2
    assert json.loads(state_file.read_text(encoding="utf-8"))["last_reviewed_sha"] == "keepme"
    # Judge received candidate-scoped bundle (svc/a.py only, NOT svc/b.py)
    judge_prompts = [p for p in seen_prompts if "ISOLATED JUDGE BUNDLE" in p]
    assert len(judge_prompts) == 1
    assert "svc/a.py" in judge_prompts[0]
    assert "svc/b.py" not in judge_prompts[0]


def test_c2_judge_prompt_audit_rule_and_parity() -> None:
    agent_txt = (REPO_ROOT / "agents/aicr-judge.md").read_text(encoding="utf-8")
    prompt_txt = (REPO_ROOT / "src/veriloop/prompts/aicr-judge.md").read_text(encoding="utf-8")
    assert agent_txt == prompt_txt
    assert 'review_mode == "audit"' in agent_txt
    assert "Diff / Audit Attribution" in agent_txt
