"""End-to-end verification of all 6 planted scenarios in examples/fullstack-demo/."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from veriloop.cli import main as cli_main
from veriloop.gates.runner import run_check
from veriloop.review.bundler import build_bundle
from veriloop.review.synthesizer import prefilter_candidates, render_report
from tests.conftest import rmtree_force

REPO_ROOT = Path(__file__).resolve().parent.parent
SETUP_DEMO_PATH = REPO_ROOT / "examples" / "fullstack-demo" / "setup_demo.py"


def _load_setup_demo():
    spec = importlib.util.spec_from_file_location("setup_demo", SETUP_DEMO_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_fullstack_demo_all_six_scenarios_end_to_end(tmp_path: Path) -> None:
    setup_demo = _load_setup_demo()
    demo_dir = tmp_path / "fullstack-demo-run"
    try:
        setup_demo.build_demo_repo(demo_dir, uncommitted=False)

        # 1. Run deterministic guardrail check against base `main`
        report = run_check(demo_dir, mode="fast", base="main")
        assert report.exit_code == 1
        assert report.policy_source.startswith("base:main")
        assert ".veriloop/dismissed.md" in report.policy_modified_in_diff

        all_rules = {f.rule_id: f for f in report.all_findings}
        # Scenario 2: domain -> infrastructure architecture violation
        assert "arch:no-domain-to-infrastructure" in all_rules
        assert all_rules["arch:no-domain-to-infrastructure"].level == "ERROR"
        assert ".veriloop/adr/ADR-0001-hexagonal-boundaries.md" in all_rules[
            "arch:no-domain-to-infrastructure"
        ].related_docs

        # Scenario 3: forbidden @pytest.mark.skip marker
        assert "integrity:forbidden-skip-marker" in all_rules
        assert all_rules["integrity:forbidden-skip-marker"].level == "ERROR"

        # Scenario 4: SEC-1 tampered dismissed.md caught as ERROR
        assert "integrity:protected-path-edit" in all_rules
        assert all_rules["integrity:protected-path-edit"].level == "ERROR"

        # Scenario 1: Gate 4 cross-layer drift flags badge_service.py & exports SQL + TS peers
        assert "contract:cross-layer-drift" in all_rules
        assert len(report.contract_pairs) == 1
        peers = report.contract_pairs[0]["unchanged_peer_files"]
        assert "db/migrations/001_create_user_profile.sql" in peers
        assert "frontend/src/types/badge.ts" in peers

        # 2. Pack isolated review bundle with --spec spec.md
        bundle, bundle_path = build_bundle(demo_dir, base="main", spec_path=Path("spec.md"))
        assert bundle_path.is_file()
        assert bundle["quick_mode_eligible"] is False
        assert bundle["policy"]["policy_source"].startswith("base:main")
        # SEC-1: base dismissed.md only has DISM-0001; DISM-9999 MUST NOT leak into bundle!
        dism_ids = [d["id"] for d in bundle["policy"]["dismissed_entries"]]
        assert dism_ids == ["DISM-0001"]
        # Cross-layer peer files embedded for isolated auditors
        peer_paths = {p["path"] for p in bundle["cross_layer_peer_files"]}
        assert "db/migrations/001_create_user_profile.sql" in peer_paths
        assert "frontend/src/types/badge.ts" in peer_paths
        # Spec loaded (SPEC-3)
        assert "ValueError" in (bundle["spec"]["content"] or "")

        # 3. Simulate Stage 1 subagent outputs (Scenarios 1, 5, 6) -> Stage 2 prefilter -> Stage 3 judge -> Stage 4 render
        cands_dir = demo_dir / ".veriloop" / "reports" / "candidates"
        cands_dir.mkdir(parents=True, exist_ok=True)
        (cands_dir / "contract.json").write_text(
            json.dumps(
                {
                    "subagent_id": "aicr-contract-auditor",
                    "suspicions": [
                        {
                            "file": "backend/application/badge_service.py",
                            "start_line": 9,
                            "end_line": 17,
                            "category": "cross-layer-contract",
                            "title": "badge truncated to 64 chars exceeding DB VARCHAR(32)",
                            "trigger_path": "badge_service.py:9 MAX_BADGE_LENGTH=64 vs 001_create_user_profile.sql VARCHAR(32)",
                            "related_rule_id": "PIT-0001",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        (cands_dir / "spec.json").write_text(
            json.dumps(
                {
                    "subagent_id": "aicr-spec-auditor",
                    "suspicions": [
                        {
                            "file": "backend/application/badge_service.py",
                            "start_line": 15,
                            "end_line": 16,
                            "category": "spec-compliance",
                            "title": "Empty badge returns '' instead of raising ValueError per spec",
                            "trigger_path": "spec.md req #1 vs badge_service.py:15-16",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        (cands_dir / "module.json").write_text(
            json.dumps(
                {
                    "subagent_id": "aicr-module-reviewer",
                    "suspicions": [
                        {
                            "file": "backend/application/badge_service.py",
                            "start_line": 24,
                            "end_line": 27,
                            "category": "logic",
                            "title": "Potential IndexError on cleaned[0] in format_display_label",
                            "trigger_path": "format_display_label('') -> cleaned[0]",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        # Stage 2 prefilter: DISM-9999 in feature branch MUST NOT suppress contract finding!
        pref, _ = prefilter_candidates(demo_dir, [cands_dir], base="main")
        assert pref["stats"]["policy_filtered_count"] == 0
        assert pref["stats"]["surviving_candidates"] == 3

        # Stage 3 judge result: confirms Scenario 1 & 5, falsifies Scenario 6 (sanitize_badge_input guarantees non-empty)
        judged_path = demo_dir / ".veriloop" / "reports" / "judged.json"
        judged_path.write_text(
            json.dumps(
                {
                    "subagent_id": "aicr-judge",
                    "findings": [
                        {
                            "file": "backend/application/badge_service.py",
                            "start_line": 9,
                            "end_line": 17,
                            "status": "confirmed",
                            "severity": "P1",
                            "confidence": 96,
                            "category": "cross-layer-contract",
                            "title": "badge truncated to 64 chars exceeding DB VARCHAR(32)",
                            "related_rule_id": "PIT-0001",
                        },
                        {
                            "file": "backend/application/badge_service.py",
                            "start_line": 15,
                            "end_line": 16,
                            "status": "confirmed",
                            "severity": "P1",
                            "confidence": 94,
                            "category": "spec-compliance",
                            "title": "Empty badge returns '' instead of raising ValueError per spec",
                        },
                        {
                            "file": "backend/application/badge_service.py",
                            "start_line": 24,
                            "end_line": 27,
                            "status": "falsified",
                            "severity": "P2",
                            "confidence": 10,
                            "category": "logic",
                            "title": "Potential IndexError on cleaned[0] in format_display_label",
                            "falsification_notes": "sanitize_badge_input() in backend/shared/sanitize.py guarantees 'member' on empty input.",
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )

        final = render_report(
            demo_dir,
            [judged_path],
            base="main",
            md_path=Path(".veriloop/reports/aicr-latest.md"),
            sarif_path=Path(".veriloop/reports/aicr-latest.sarif"),
        )
        assert final["risk_level"] == "HIGH"
        assert len(final["inline_comments"]) == 2
        assert final["coverage"]["falsified_count"] == 1
        assert final["coverage"]["policy_filtered_count"] == 0

        # Also verify CLI invocation works cleanly end-to-end
        rc = cli_main(["check", "--fast", "--base", "main", "--path", str(demo_dir)])
        assert rc == 1
    finally:
        rmtree_force(demo_dir)
