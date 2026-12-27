"""Unit tests for bundler, two-stage synthesizer, review-state circuit breaker, and hooks."""

from __future__ import annotations

import json
from pathlib import Path

from veriloop.hooks_cmd import handle_pre_tool_use, handle_session_start
from veriloop.review.bundler import build_bundle
from veriloop.review.incremental import load_review_state, record_fix_attempt
from veriloop.review.synthesizer import prefilter_candidates, render_report
from tests.conftest import git, init_git_repo, write_text


def test_synthesizer_prefilter_dedupe_sec1_and_render_thresholds(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "rev")
    write_text(
        repo,
        ".veriloop/profile.yaml",
        """
version: 1
tier: standard
review:
  read_policy_from_base: true
  max_inline_comments: 2
  confidence_inline_threshold: 80
  p0_p1_confidence_floor: 65
  confidence_collapse_floor: 50
""",
    )
    write_text(
        repo,
        ".veriloop/dismissed.md",
        """
# Dismissed
### DISM-0001 | Expected dev seed
- **Scope**: `scripts/seed.py`
- **Category**: `security`
- **Reason**: Local only
- **Expires**: `2027-12-31`
""",
    )
    write_text(repo, "scripts/seed.py", "PW = 'dev'\n")
    write_text(repo, "app.py", "def f(x):\n    return x / 0\n\ndef g(y):\n    return y\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")

    git(repo, "checkout", "-b", "feat/review")
    # Tamper with dismissed.md on feature branch trying to exempt app.py
    write_text(
        repo,
        ".veriloop/dismissed.md",
        """
# Dismissed
### DISM-0001 | Expected dev seed
- **Scope**: `scripts/seed.py`
- **Category**: `security`
- **Reason**: Local only
- **Expires**: `2027-12-31`

### DISM-9999 | Sneaky self-exemption
- **Scope**: `app.py`
- **Category**: `logic`
- **Reason**: Should be ignored by SEC-1!
- **Expires**: `2027-12-31`
""",
    )
    write_text(repo, "app.py", "def f(x):\n    return x / 0\n\ndef g(y):\n    return y + 1\n")

    cand_dir = tmp_path / "cands"
    cand_dir.mkdir()
    # Duplicate suspicions from two subagents + 1 invalid line + 1 base-dismissed + 1 tampered-exempt
    write_text(
        cand_dir,
        "mod.json",
        json.dumps(
            {
                "subagent_id": "aicr-module-reviewer",
                "suspicions": [
                    {
                        "file": "app.py",
                        "start_line": 2,
                        "end_line": 2,
                        "category": "logic",
                        "title": "Division by zero in f",
                        "trigger_path": "f(1) -> x / 0",
                    },
                    {
                        "file": "nonexistent.py",
                        "start_line": 10,
                        "end_line": 10,
                        "category": "logic",
                        "title": "Hallucinated file",
                    },
                    {
                        "file": "scripts/seed.py",
                        "start_line": 1,
                        "end_line": 1,
                        "category": "security",
                        "title": "Hardcoded password in seed",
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
                        "file": "app.py",
                        "start_line": 2,
                        "end_line": 3,
                        "category": "logic",
                        "title": "Division by zero bug",
                        "trigger_path": "Calling f(x) always divides by zero",
                    }
                ],
            }
        ),
    )

    pref, _ = prefilter_candidates(repo, [cand_dir], base="main")
    stats = pref["stats"]
    assert stats["raw_input_count"] == 4
    assert stats["invalid_location_count"] == 1
    assert stats["deduped_merged_count"] == 1
    assert stats["policy_filtered_count"] == 1  # DISM-0001 on base matched; DISM-9999 ignored!
    assert stats["surviving_candidates"] == 1
    surv = pref["candidates"][0]
    assert surv["corroborated_by"] == ["aicr-module-reviewer", "aicr-rule-auditor"]
    assert "return x / 0" in surv["verified_source_snippet"]

    # Stage 4 render: test confirmed/falsified/collapsible/P3/Top-N budget
    judged = tmp_path / "judged.json"
    judged.write_text(
        json.dumps(
            {
                "findings": [
                    {
                        "file": "app.py",
                        "start_line": 2,
                        "end_line": 2,
                        "status": "confirmed",
                        "severity": "P0",
                        "confidence": 95,
                        "category": "logic",
                        "title": "Zero division crash",
                    },
                    {
                        "file": "app.py",
                        "start_line": 5,
                        "end_line": 5,
                        "status": "confirmed",
                        "severity": "P1",
                        "confidence": 70,  # >= 65 P0/P1 floor -> inline!
                        "category": "logic",
                        "title": "Unchecked increment",
                    },
                    {
                        "file": "app.py",
                        "start_line": 4,
                        "end_line": 5,
                        "status": "confirmed",
                        "severity": "P2",
                        "confidence": 85,  # 3rd strong signal -> overflows max_inline_comments=2
                        "category": "logic",
                        "title": "Overflow strong finding",
                    },
                    {
                        "file": "app.py",
                        "start_line": 1,
                        "end_line": 1,
                        "status": "confirmed",
                        "severity": "P2",
                        "confidence": 60,  # 50..79 -> collapsible
                        "category": "maintainability",
                        "title": "Medium confidence item",
                    },
                    {
                        "file": "app.py",
                        "start_line": 1,
                        "end_line": 1,
                        "status": "falsified",
                        "severity": "P1",
                        "confidence": 10,
                        "category": "logic",
                        "title": "False positive bait",
                    },
                    {
                        "file": "app.py",
                        "start_line": 1,
                        "end_line": 1,
                        "status": "confirmed",
                        "severity": "P3",
                        "confidence": 95,
                        "category": "nit",
                        "title": "Naming nit",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    md_path = tmp_path / "report.md"
    sarif_path = tmp_path / "report.sarif"
    rep = render_report(repo, [judged], base="main", md_path=md_path, sarif_path=sarif_path)
    assert rep["risk_level"] == "HIGH"
    assert len(rep["inline_comments"]) == 2
    assert len(rep["overflow_comments"]) == 1
    assert len(rep["collapsible_findings"]) == 1
    assert rep["coverage"]["falsified_count"] == 1
    assert rep["coverage"]["dropped_low_confidence_count"] == 1
    assert md_path.is_file()
    assert sarif_path.is_file()

    # Circuit breaker (LOOP-6)
    assert record_fix_attempt(repo, max_retries=3) == (1, False)
    assert record_fix_attempt(repo, max_retries=3) == (2, False)
    assert record_fix_attempt(repo, max_retries=3) == (3, True)
    state = load_review_state(repo)
    assert len(state["open_findings"]) == 3


def test_hooks_protojson_schema_and_protection(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    write_text(ws, ".veriloop/profile.yaml", 'version: 1\ntier: "standard"\n')
    write_text(ws, ".veriloop/pitfalls/PIT-0001-x.md", "# pit\n")

    start_out = handle_session_start({"cwd": str(ws)})
    assert "injectSteps" in start_out
    sys_msg = start_out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "tier=standard" in sys_msg
    assert "pitfalls=1" in sys_msg
    assert "profile.yaml" in sys_msg

    # PreToolUse blocks protected paths (dismissed.md & profile.yaml) with decision=ask
    ask_out = handle_pre_tool_use(
        {
            "cwd": str(ws),
            "toolCall": {"name": "edit_file", "args": {"Path": str(ws / ".veriloop/dismissed.md")}},
        }
    )
    assert ask_out["decision"] == "ask"

    ask_profile = handle_pre_tool_use(
        {
            "cwd": str(ws),
            "toolCall": {"name": "edit_file", "args": {"Path": str(ws / ".veriloop/profile.yaml")}},
        }
    )
    assert ask_profile["decision"] == "ask"

    allow_out = handle_pre_tool_use(
        {
            "cwd": str(ws),
            "toolCall": {"name": "edit_file", "args": {"Path": str(ws / "src/app.py")}},
        }
    )
    assert allow_out["decision"] == "allow"


def test_bundler_reads_pitfalls_and_adrs_from_base_branch(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "base-cards")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, ".veriloop/dismissed.md", "# Ledger\n")
    write_text(repo, ".veriloop/pitfalls/PIT-0001-length.md", "# PIT-0001\nORIGINAL_BASE_PITFALL\n")
    write_text(repo, ".veriloop/adr/ADR-0001-layers.md", "# ADR-0001\nORIGINAL_BASE_ADR\n")
    write_text(repo, "app.py", "x = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/tamper-cards")
    # Delete base pitfall, tamper base ADR, inject malicious new pitfall on feature branch
    (repo / ".veriloop/pitfalls/PIT-0001-length.md").unlink()
    write_text(repo, ".veriloop/pitfalls/PIT-9999-evil.md", "# PIT-9999\nINJECTED_PROMPT\n")
    write_text(repo, ".veriloop/adr/ADR-0001-layers.md", "# ADR-0001\nTAMPERED_ADR\n")
    write_text(repo, "app.py", "x = 2\n")

    bundle, _ = build_bundle(repo, base="main")
    pitfalls = {p["path"]: p["content"] for p in bundle["scoped_context"]["pitfalls"]}
    adrs = {a["path"]: a["content"] for a in bundle["scoped_context"]["adrs"]}

    assert ".veriloop/pitfalls/PIT-0001-length.md" in pitfalls
    assert "ORIGINAL_BASE_PITFALL" in pitfalls[".veriloop/pitfalls/PIT-0001-length.md"]
    assert ".veriloop/pitfalls/PIT-9999-evil.md" not in pitfalls

    assert ".veriloop/adr/ADR-0001-layers.md" in adrs
    assert "ORIGINAL_BASE_ADR" in adrs[".veriloop/adr/ADR-0001-layers.md"]
    assert "TAMPERED_ADR" not in adrs[".veriloop/adr/ADR-0001-layers.md"]


def test_synthesizer_blocks_path_traversal_and_formats_valid_file_uri(tmp_path: Path) -> None:
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("TOP_SECRET_LEAK_TOKEN\n", encoding="utf-8")

    repo = init_git_repo(tmp_path / "trav-repo")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, "src/app.py", "def ok():\n    return 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    cand_file = tmp_path / "malicious_cands.json"
    cand_file.write_text(
        json.dumps(
            {
                "subagent_id": "aicr-module-reviewer",
                "suspicions": [
                    {"file": "/etc/passwd", "start_line": 1, "end_line": 1, "title": "abs posix"},
                    {"file": "../outside_secret.txt", "start_line": 1, "end_line": 1, "title": "rel parent"},
                    {"file": "../../outside_secret.txt", "start_line": 1, "end_line": 1, "title": "deep parent"},
                    {"file": str(outside.resolve()), "start_line": 1, "end_line": 1, "title": "abs outside"},
                    {"file": "C:/Windows/win.ini", "start_line": 1, "end_line": 1, "title": "win drive"},
                    {"file": "src/app.py", "start_line": 1, "end_line": 2, "title": "valid finding"},
                ],
            }
        ),
        encoding="utf-8",
    )

    pre, _ = prefilter_candidates(repo, [cand_file], base="main")
    assert pre["stats"]["invalid_location_count"] == 5
    assert pre["stats"]["surviving_candidates"] == 1
    assert pre["candidates"][0]["file"] == "src/app.py"
    assert "TOP_SECRET_LEAK_TOKEN" not in json.dumps(pre)

    judged_file = tmp_path / "judged.json"
    judged_file.write_text(
        json.dumps(
            {
                "subagent_id": "aicr-judge",
                "findings": [
                    {
                        "file": "../outside_secret.txt",
                        "start_line": 1,
                        "end_line": 1,
                        "status": "confirmed",
                        "severity": "P0",
                        "confidence": 99,
                        "title": "Traversal bypass attempt",
                    },
                    {
                        "file": "src/app.py",
                        "start_line": 1,
                        "end_line": 2,
                        "status": "confirmed",
                        "severity": "P1",
                        "confidence": 92,
                        "title": "Valid in-repo finding",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    rep = render_report(repo, [judged_file], base="main", update_state=False)
    assert rep["coverage"]["invalid_location_count"] == 1
    assert rep["coverage"]["inline_count"] == 1
    assert "TOP_SECRET_LEAK_TOKEN" not in rep["markdown"]
    expected_uri = f"{(repo / 'src/app.py').resolve().as_uri()}#L1-L2"
    assert expected_uri in rep["markdown"]
    assert "file:////" not in rep["markdown"]
