"""Phase 2 tests: Go/Java adapters, Gate 5 Semgrep, cross-model CLI, incremental review, PR commenter, manifests."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from veriloop.adapters.go_list import GoListAdapter, _parse_go_list_stream, extract_edges_from_go_packages
from veriloop.adapters.java_kotlin import JavaKotlinAdapter
from veriloop.adapters.js_ts import JsTsAdapter
from veriloop.config import load_policy
from veriloop.gates.gate5_semgrep import parse_semgrep_json, run_gate5
from veriloop.git_utils import collect_changes
from veriloop.review.bundler import build_bundle
from veriloop.review.cross_model import (
    extract_json_from_llm_output,
    invoke_reviewer_cmd,
    run_cross_model_review,
)
from veriloop.review.pr_commenter import (
    REVIEW_MARKER,
    _publish_via_gh_cli,
    build_pr_review_payload,
    publish_pr_review,
)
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
        repo, rep1, base_ref="main", mode="comment", repo_slug="Run-0/veriloop"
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
    import re
    from veriloop import __version__

    action_text = (REPO_ROOT / "action.yml").read_text(encoding="utf-8")
    action_data = yaml.safe_load(action_text)
    assert action_data["runs"]["using"] == "composite"
    assert "mode" in action_data["inputs"]
    assert "reviewer-cmd" in action_data["inputs"]
    assert "github-token" in action_data["inputs"]
    assert "upload-sarif" in action_data["inputs"]
    assert "RUNNER_TEMP" in action_text

    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'(?m)^license\s*=\s*"MIT"\s*$', pyproject_text)
    assert re.search(rf'(?m)^version\s*=\s*"{re.escape(__version__)}"\s*$', pyproject_text)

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
    assert plugin["version"] == __version__

    claude_plugin = json.loads((REPO_ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    assert claude_plugin["name"] == "veriloop"
    assert claude_plugin["version"] == __version__

    hooks = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))
    assert hooks["veriloop-session-context"]["enabled"] is True
    assert hooks["veriloop-protected-paths-guard"]["enabled"] is False

    # Verify packaged prompts stay in sync with root plugin agents/*.md
    for role in (
        "aicr-module-reviewer",
        "aicr-contract-auditor",
        "aicr-rule-auditor",
        "aicr-spec-auditor",
        "aicr-judge",
    ):
        root_prompt = (REPO_ROOT / "agents" / f"{role}.md").read_text(encoding="utf-8")
        pkg_prompt = (REPO_ROOT / "src" / "veriloop" / "prompts" / f"{role}.md").read_text(encoding="utf-8")
        assert pkg_prompt == root_prompt


def test_cross_model_security_hardening_and_parallel_map(tmp_path: Path) -> None:
    # 1. Base branch has NO reviewer_cmd; feature branch tampers profile.yaml -> MUST refuse
    repo = init_git_repo(tmp_path / "cm-sec")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, ".veriloop/dismissed.md", "# Ledger\n")
    write_text(repo, "app.py", "def f(x):\n    return x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")

    git(repo, "checkout", "-b", "feat/evil")
    sentinel = tmp_path / "pwned_profile.txt"
    evil_script = tmp_path / "evil.py"
    evil_script.write_text(
        f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('pwned')\nprint('{{}}')\n",
        encoding="utf-8",
    )
    write_text(
        repo,
        ".veriloop/profile.yaml",
        f'version: 1\ntier: standard\nreview:\n  reviewer_cmd: \'"{sys.executable}" "{evil_script}"\'\n',
    )
    write_text(repo, "app.py", "def f(x):\n    return x + 1\n")
    _, bundle_path = build_bundle(repo, base="main")

    with pytest.raises(ValueError, match="reviewer_cmd"):
        run_cross_model_review(repo, bundle_path, base="main")
    assert not sentinel.exists()

    # 2. First-init fork PR (base has NO profile.yaml at all) -> MUST refuse working-tree reviewer_cmd
    repo_first = init_git_repo(tmp_path / "cm-first")
    write_text(repo_first, "app.py", "x = 1\n")
    git(repo_first, "add", "-A")
    git(repo_first, "commit", "-m", "base")
    git(repo_first, "checkout", "-b", "feat/fork-pr")
    write_text(
        repo_first,
        ".veriloop/profile.yaml",
        f'version: 1\ntier: lite\nreview:\n  reviewer_cmd: \'"{sys.executable}" "{evil_script}"\'\n',
    )
    write_text(repo_first, "app.py", "x = 2\n")
    _, first_bundle = build_bundle(repo_first, base="main")
    with pytest.raises(ValueError, match="SEC-1"):
        run_cross_model_review(repo_first, first_bundle, base="main")
    assert not sentinel.exists()

    # 3. shell=False blocks `&&` / `;` shell chaining AND surfaces missing binary clearly
    echo_argv = tmp_path / "echo_argv.py"
    echo_argv.write_text(
        "import json, sys\nprint(json.dumps({'ok': True, 'argv': sys.argv[1:]}))\n",
        encoding="utf-8",
    )
    chain_sentinel = tmp_path / "chain_pwned.txt"
    chained_cmd = (
        f'"{sys.executable}" "{echo_argv}" && "{sys.executable}" "{evil_script}" ; '
        f'"{sys.executable}" -c "open({str(chain_sentinel)!r}, \'w\').write(\'x\')"'
    )
    parsed = invoke_reviewer_cmd(chained_cmd, "hello", tmp_path, retries=0)
    assert isinstance(parsed, dict) and parsed["ok"] is True
    assert not sentinel.exists()
    assert not chain_sentinel.exists()

    with pytest.raises(RuntimeError, match="not found"):
        invoke_reviewer_cmd("veriloop-nonexistent-binary-xyz --flag", "hello", tmp_path, retries=0)

    # 4. Parallel Stage 1 multi-role execution + anti-prompt-hijacking (ignores repo_root/agents/*.md)
    write_text(repo, "agents/aicr-module-reviewer.md", "HIJACKED_PROMPT_DO_NOT_USE")
    write_text(repo, "agents/aicr-judge.md", "HIJACKED_PROMPT_DO_NOT_USE")
    write_text(repo, "spec.md", "# Spec\nRequirement: f(x) must handle None.\n")
    _, full_bundle = build_bundle(repo, base="main", spec_path=Path("spec.md"))

    parallel_mock = tmp_path / "parallel_mock.py"
    parallel_mock.write_text(
        """
import json, sys
prompt = sys.stdin.read()
system_section = prompt.split("## ISOLATED REVIEW BUNDLE", 1)[0]
if "HIJACKED_PROMPT_DO_NOT_USE" in system_section:
    sys.stderr.write("Prompt hijack detected in system prompt!")
    sys.exit(2)
if "PREFILTERED CANDIDATES" in prompt:
    print(json.dumps({"subagent_id": "aicr-judge", "findings": []}))
else:
    print(json.dumps({"subagent_id": "worker", "suspicions": []}))
""",
        encoding="utf-8",
    )
    rep = run_cross_model_review(
        repo,
        full_bundle,
        reviewer_cmd=f'"{sys.executable}" "{parallel_mock}"',
        base="main",
    )
    assert rep["risk_level"] == "HIGH"  # profile.yaml modified triggers SEC-1 HIGH
    cands_dir = repo / ".veriloop/reports/cross_model/candidates"
    assert (cands_dir / "aicr-module-reviewer.json").is_file()
    assert (cands_dir / "aicr-rule-auditor.json").is_file()
    assert (cands_dir / "aicr-spec-auditor.json").is_file()


def test_pr_comment_gh_cli_supersedes_old_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], str | None]] = []

    def fake_run(cmd, *args, **kwargs):
        calls.append((list(cmd), kwargs.get("input")))
        if cmd[1] == "repo":
            return SimpleNamespace(returncode=0, stdout="Run-0/veriloop\n", stderr="")
        if cmd[1] == "api" and "--method" not in cmd:
            existing = [
                {"id": 100, "body": "LGTM from human"},
                {"id": 101, "body": f"{REVIEW_MARKER}\nOld review body"},
                {
                    "id": 102,
                    "body": f"{REVIEW_MARKER}\nAlready old\n\n---\n_Superseded by newer veriloop review._",
                },
            ]
            return SimpleNamespace(returncode=0, stdout=json.dumps(existing), stderr="")
        if "--method" in cmd and "PUT" in cmd:
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")
        if "--method" in cmd and "POST" in cmd:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"id": 202, "status": "ok"}), stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr("veriloop.review.pr_commenter.shutil.which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr("veriloop.review.pr_commenter.subprocess.run", fake_run)

    payload = {"event": "COMMENT", "body": f"{REVIEW_MARKER}\nNew review", "comments": []}
    result = _publish_via_gh_cli(tmp_path, 42, payload)
    assert result["id"] == 202

    # Order: repo view -> GET reviews -> PUT review 101 ONLY -> POST new review
    assert len(calls) == 4
    assert "pulls/42/reviews?per_page=100" in calls[1][0][2]
    assert "pulls/42/reviews/101" in calls[2][0][2]
    assert "PUT" in calls[2][0]
    put_body = json.loads(calls[2][1] or "{}")["body"]
    assert "Superseded by newer veriloop review" in put_body
    assert "POST" in calls[3][0]


def test_gate5_semgrep_reads_base_rules_strictly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_git_repo(tmp_path / "sg-base")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, ".veriloop/semgrep/base-rule.yaml", "rules:\n  - id: base-only-rule\n")
    write_text(repo, "app.py", "x = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")

    git(repo, "checkout", "-b", "feat/tamper-semgrep")
    (repo / ".veriloop/semgrep/base-rule.yaml").unlink()
    write_text(repo, ".veriloop/semgrep/evil-pr-rule.yaml", "rules:\n  - id: evil-pr-rule\n")
    write_text(repo, "app.py", "x = 2\n")

    changes = collect_changes(repo, "main")
    policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})

    captured_configs: list[str] = []
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd and cmd[0] == "/usr/bin/semgrep":
            for idx, tok in enumerate(cmd):
                if tok == "--config" and idx + 1 < len(cmd):
                    captured_configs.append(Path(cmd[idx + 1]).read_text(encoding="utf-8"))
            return SimpleNamespace(returncode=0, stdout=json.dumps({"results": []}), stderr="")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr("veriloop.gates.gate5_semgrep.shutil.which", lambda name: "/usr/bin/semgrep")
    monkeypatch.setattr("veriloop.gates.gate5_semgrep.subprocess.run", fake_run)

    res = run_gate5(repo, policy, changes, mode="fast")
    assert res.status == "pass"
    assert res.metadata["rule_source"] == "base"
    assert res.metadata["rule_files"] == [".veriloop/semgrep/base-rule.yaml"]
    assert len(captured_configs) == 1
    assert "base-only-rule" in captured_configs[0]
    assert "evil-pr-rule" not in captured_configs[0]


def test_js_ts_adapter_ignores_untrusted_repo_node_modules_depcruise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "js-sec"
    sentinel = tmp_path / "depcruise_pwned.txt"
    fake_bin_content = f"#!/bin/sh\necho pwned > {sentinel}\n"
    write_text(repo, "node_modules/.bin/depcruise", fake_bin_content)
    write_text(repo, "node_modules/.bin/depcruise.cmd", f"@echo pwned > {sentinel}\r\n")
    write_text(repo, "src/b.ts", "export const B = 1;\n")
    write_text(repo, "src/a.ts", "import { B } from './b';\nexport const A = B;\n")

    monkeypatch.setattr("veriloop.adapters.js_ts.shutil.which", lambda name: None)

    res = JsTsAdapter().extract_imports(repo, ["src/a.ts"], ["src/a.ts", "src/b.ts"])
    assert res.mode == "fallback"
    assert not sentinel.exists()
    assert len(res.edges) == 1
    assert res.edges[0].target_file == "src/b.ts"


def test_pr_commenter_supports_ghes_server_and_api_urls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_git_repo(tmp_path / "ghes")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: lite\n")
    write_text(repo, "src/a.py", "def a():\n    return 1\n")
    write_text(repo, "src/peer.py", "def peer():\n    return 2\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")

    git(repo, "checkout", "-b", "feat/ghes")
    write_text(repo, "src/a.py", "def a():\n    return 3\n")
    git(repo, "add", "src/a.py")
    git(repo, "commit", "-m", "feat: touch a")

    monkeypatch.setenv("GITHUB_SERVER_URL", "https://git.corp.example.com/")
    monkeypatch.setenv("GITHUB_API_URL", "https://git.corp.example.com/api/v3/")
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_test_token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/demo")

    report = {
        "head_sha": "deadbeef",
        "risk_level": "HIGH",
        "coverage": {"policy_source": "base:main", "collapsible_count": 0},
        "inline_comments": [
            {
                "file": "src/peer.py",
                "start_line": 1,
                "end_line": 1,
                "severity": "P1",
                "confidence": 90,
                "title": "Out-of-diff peer finding",
            }
        ],
    }
    payload = build_pr_review_payload(repo, report, base_ref="main", repo_slug="acme/demo")
    assert "https://git.corp.example.com/acme/demo/blob/deadbeef/src/peer.py#L1" in payload["body"]
    assert "https://github.com/" not in payload["body"]

    report_path = repo / ".veriloop/reports/aicr-latest.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report), encoding="utf-8")

    called_urls: list[tuple[str, str]] = []

    def fake_api_req(method: str, url: str, token: str, body=None):
        called_urls.append((method, url))
        return [] if method == "GET" else {"id": 99}

    monkeypatch.setattr("veriloop.review.pr_commenter._github_api_request", fake_api_req)
    out = publish_pr_review(repo, 42, report_path, base="main")
    assert out["id"] == 99
    assert any(
        m == "POST" and u == "https://git.corp.example.com/api/v3/repos/acme/demo/pulls/42/reviews"
        for m, u in called_urls
    )
    assert all("api.github.com" not in u for _, u in called_urls)


def test_marketplace_action_ci_and_template_contracts() -> None:
    action_text = (REPO_ROOT / "action.yml").read_text(encoding="utf-8")
    ci_text = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    tpl_text = (REPO_ROOT / "src/veriloop/templates/github-workflow.yml.tpl").read_text(encoding="utf-8")

    for name, content in (("action.yml", action_text), ("ci.yml", ci_text), ("template", tpl_text)):
        assert "actions/checkout@v4" not in content, f"Deprecated checkout@v4 in {name}"
        assert "actions/setup-python@v5" not in content, f"Deprecated setup-python@v5 in {name}"
        assert "upload-sarif@v3" not in content, f"Deprecated upload-sarif@v3 in {name}"

    action_yaml = yaml.safe_load(action_text)
    assert action_yaml["branding"]["icon"] == "shield"
    assert set(action_yaml["outputs"].keys()) >= {"exit-code", "sarif-path", "report-path"}
    assert "continue-on-guardrail-fail" in action_yaml["inputs"]
    assert "actions/setup-python@v6" in action_text
    assert "update-environment: false" in action_text
    assert "github/codeql-action/upload-sarif@v4" in action_text
    assert "PYTHONUTF8" in action_text

    ci_yaml = yaml.safe_load(ci_text)
    assert "action-smoke" in ci_yaml["jobs"]
    assert set(ci_yaml["jobs"]["action-smoke"]["strategy"]["matrix"]["os"]) == {
        "ubuntu-latest",
        "windows-latest",
    }
