"""Phase 2 tests: Go/Java adapters, Gate 5 Semgrep, cross-model CLI, incremental review, PR commenter, manifests."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

from veriloop.adapters.go_list import GoListAdapter, _parse_go_list_stream, extract_edges_from_go_packages
from veriloop.adapters.java_kotlin import JavaKotlinAdapter
from veriloop.config import load_policy
from veriloop.gates.gate5_semgrep import parse_semgrep_json, run_gate5
from veriloop.review.bundler import build_bundle
from veriloop.review.cross_model import extract_json_from_llm_output, run_cross_model_review
from veriloop.review.pr_commenter import REVIEW_MARKER, build_pr_review_payload
from veriloop.review.synthesizer import render_report
from tests.conftest import git, init_git_repo, write_text

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_go_list_stream_parser_and_edge_extraction(tmp_path: Path) -> None:
    repo = tmp_path / "gorepo"
    (repo / "internal/domain").mkdir(parents=True)
    (repo / "internal/infra").mkdir(parents=True)
    raw_stream = (
        json.dumps(
            {
                "ImportPath": "example.com/app/internal/domain",
                "Dir": str(repo / "internal/domain"),
                "GoFiles": ["order.go"],
                "Imports": ["fmt", "example.com/app/internal/infra"],
            }
        )
        + "\n"
        + json.dumps(
            {
                "ImportPath": "example.com/app/internal/infra",
                "Dir": str(repo / "internal/infra"),
                "GoFiles": ["db.go"],
                "Imports": ["database/sql"],
            }
        )
    )
    pkgs = _parse_go_list_stream(raw_stream)
    assert len(pkgs) == 2
    edges = extract_edges_from_go_packages(repo, pkgs, {"internal/domain/order.go"})
    assert len(edges) == 1
    assert edges[0].source_file == "internal/domain/order.go"
    assert edges[0].target_file == "internal/infra/db.go"

    # Graceful skip when no go.mod exists
    skip_res = GoListAdapter().extract_imports(repo, ["internal/domain/order.go"], ["internal/domain/order.go"])
    assert skip_res.mode == "skipped"


def test_java_kotlin_adapter_fqn_wildcard_and_static_imports(tmp_path: Path) -> None:
    repo = tmp_path / "jvm"
    write_text(
        repo,
        "src/main/java/com/acme/infra/DbClient.java",
        "package com.acme.infra;\npublic class DbClient { public static void ping() {} }\n",
    )
    write_text(
        repo,
        "src/main/java/com/acme/domain/Order.java",
        "package com.acme.domain;\nimport com.acme.infra.DbClient;\nimport static com.acme.infra.DbClient.ping;\npublic class Order {}\n",
    )
    files = [
        "src/main/java/com/acme/infra/DbClient.java",
        "src/main/java/com/acme/domain/Order.java",
    ]
    res = JavaKotlinAdapter().extract_imports(repo, [files[1]], files)
    assert res.mode == "fallback"
    assert len(res.edges) == 2
    assert all(e.target_file == files[0] for e in res.edges)


def test_gate5_semgrep_parse_and_graceful_skip(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "sg")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    policy = load_policy(repo)

    # No rules -> graceful skip
    skip_res = run_gate5(repo, policy, [], mode="fast")
    assert skip_res.status == "skipped"

    # Parse Semgrep JSON output faithfully
    sample = {
        "results": [
            {
                "check_id": "no-raw-sql-concat",
                "path": "backend/repo.py",
                "start": {"line": 14},
                "extra": {
                    "severity": "ERROR",
                    "message": "Avoid string concatenation in SQL query.",
                    "fix": "Use parameterized queries.",
                },
            }
        ]
    }
    findings = parse_semgrep_json(sample, policy, fail_on_severity={"ERROR"})
    assert len(findings) == 1
    assert findings[0].level == "ERROR"
    assert findings[0].rule_id == "semgrep:no-raw-sql-concat"
    assert "parameterized" in findings[0].remediation_hint


def test_cross_model_review_with_mock_cli_and_retry_tolerance(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "cm")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, ".veriloop/dismissed.md", "# Ledger\n")
    write_text(repo, "app.py", "def divide(a, b):\n    return a / b\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")

    git(repo, "checkout", "-b", "feat/div")
    write_text(repo, "app.py", "def divide(a, b):\n    # unguarded\n    return a / b\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "feat: edit divide")

    _, bundle_path = build_bundle(repo, base="main")

    # Mock CLI script: fails JSON on first call (tests retry=1!), succeeds with fenced JSON thereafter
    counter_file = tmp_path / "calls.txt"
    mock_script = tmp_path / "mock_reviewer.py"
    mock_script.write_text(
        f"""
import json, sys
from pathlib import Path
prompt = sys.stdin.read()
cf = Path({str(counter_file)!r})
n = int(cf.read_text()) if cf.exists() else 0
cf.write_text(str(n + 1))

if n == 0:
    print("Oops, I forgot to emit JSON on attempt 1!")
    sys.exit(0)

if "PREFILTERED CANDIDATES" in prompt:
    out = {{
        "subagent_id": "aicr-judge",
        "findings": [{{
            "file": "app.py",
            "start_line": 3,
            "end_line": 3,
            "status": "confirmed",
            "severity": "P1",
            "confidence": 91,
            "category": "logic",
            "title": "ZeroDivisionError when b == 0",
            "trigger_path": "divide(1, 0) -> ZeroDivisionError",
            "falsification_notes": "No caller guard found.",
            "suggested_fix": "Check b == 0 before dividing."
        }}]
    }}
else:
    out = {{
        "subagent_id": "mock-reviewer",
        "suspicions": [{{
            "file": "app.py",
            "start_line": 3,
            "end_line": 3,
            "category": "logic",
            "suspicion_level": "high",
            "title": "ZeroDivisionError when b == 0",
            "trigger_path": "divide(1, 0) -> ZeroDivisionError",
            "suggested_fix": "Check b == 0 before dividing."
        }}]
    }}
print("Sure, here is the JSON:\\n```json\\n" + json.dumps(out) + "\\n```")
""",
        encoding="utf-8",
    )

    assert extract_json_from_llm_output('prose\n```json\n{"ok": true}\n```\n') == {"ok": True}

    cmd = f'"{sys.executable}" "{mock_script}"'
    report = run_cross_model_review(
        repo,
        bundle_path,
        reviewer_cmd=cmd,
        base="main",
        md_path=Path(".veriloop/reports/cross.md"),
    )
    assert report["risk_level"] == "HIGH"
    assert len(report["inline_comments"]) == 1
    assert report["inline_comments"][0]["severity"] == "P1"
    assert (repo / ".veriloop/reports/cross.md").is_file()


def test_incremental_two_round_review_and_pr_comment_anti_422(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "inc")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, ".veriloop/dismissed.md", "# Ledger\n")
    write_text(repo, "service.py", "MAX_LEN = 32\n")
    write_text(repo, "schema.sql", "CREATE TABLE t (c VARCHAR(32));\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")

    # Round 1 commit: edits service.py ONLY (schema.sql untouched!)
    git(repo, "checkout", "-b", "feat/inc")
    write_text(repo, "service.py", "MAX_LEN = 64\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "feat: round 1")

    judged1 = tmp_path / "j1.json"
    judged1.write_text(
        json.dumps(
            {
                "findings": [
                    {
                        "file": "service.py",
                        "start_line": 1,
                        "end_line": 1,
                        "status": "confirmed",
                        "severity": "P1",
                        "confidence": 95,
                        "category": "cross-layer-contract",
                        "title": "service.py exceeds 32 chars",
                    },
                    {
                        "file": "schema.sql",
                        "start_line": 1,
                        "end_line": 1,
                        "status": "confirmed",
                        "severity": "P1",
                        "confidence": 90,
                        "category": "cross-layer-contract",
                        "title": "Unchanged DB column still VARCHAR(32)",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    rep1 = render_report(repo, [judged1], base="main")

    # Anti-422 check: service.py:1 is in diff -> inline comment; schema.sql:1 is NOT in diff -> promoted to body!
    pr_payload = build_pr_review_payload(
        repo, rep1, base_ref="main", mode="comment", repo_slug="veriloop-dev/veriloop"
    )
    assert REVIEW_MARKER in pr_payload["body"]
    assert pr_payload["meta"]["in_diff_count"] == 1
    assert pr_payload["meta"]["out_of_diff_count"] == 1
    assert pr_payload["comments"][0]["path"] == "service.py"
    assert "Out-of-Diff High-Priority Findings" in pr_payload["body"]
    assert "schema.sql:1" in pr_payload["body"]

    # Round 2 commit: fixes service.py, leaves other files untouched
    write_text(repo, "service.py", "MAX_LEN = 32  # fixed\n")
    write_text(repo, "extra.py", "OK = True\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "fix: round 2")

    inc_bundle, _ = build_bundle(repo, base="main", incremental=True)
    assert inc_bundle["review_mode"] == "incremental"
    assert inc_bundle["incremental_from_sha"] is not None
    inc_files = {f["path"] for f in inc_bundle["changed_files"]}
    assert inc_files == {"service.py", "extra.py"}

    judged2 = tmp_path / "j2.json"
    judged2.write_text(json.dumps({"findings": []}), encoding="utf-8")
    rep2 = render_report(repo, [judged2], base="main")
    assert len(rep2["newly_resolved_findings"]) == 2
    assert rep2["risk_level"] == "LOW"


def test_repo_manifests_and_action_yml_are_valid() -> None:
    action_data = yaml.safe_load((REPO_ROOT / "action.yml").read_text(encoding="utf-8"))
    assert action_data["runs"]["using"] == "composite"
    assert "mode" in action_data["inputs"]
    assert "reviewer-cmd" in action_data["inputs"]

    ci_data = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    assert "test" in ci_data["jobs"]

    plugin = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
    allowed_keys = {
        "name",
        "displayName",
        "description",
        "version",
        "author",
        "homepage",
        "repository",
        "logo",
        "suggestedPrompts",
        "disabled",
    }
    assert set(plugin.keys()).issubset(allowed_keys)

    claude_plugin = json.loads((REPO_ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    assert claude_plugin["name"] == "veriloop"

    hooks = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))
    assert hooks["veriloop-session-context"]["enabled"] is True
    assert hooks["veriloop-protected-paths-guard"]["enabled"] is False
