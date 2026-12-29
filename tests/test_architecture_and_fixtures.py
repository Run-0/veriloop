"""Architecture consolidation guards, config validation, and Gate 2/3 fixture regression suite."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from veriloop import __version__
from veriloop.config import load_policy, validate_architecture_dict, validate_profile_dict
from veriloop.constants import DEFAULT_HARD_DENY_PATHS, PROFILE_REL_PATH
from veriloop.context import RunContext
from veriloop.gates.gate2_integrity import run_gate2
from veriloop.gates.gate3_scope import _extract_new_deps_from_diff, run_gate3
from veriloop.gates.runner import run_check
from veriloop.git_utils import BaseRefNotFoundError, collect_changes
from veriloop.hooks_cmd import handle_pre_tool_use
from veriloop.sarif import SarifItem, build_sarif_document
from tests.conftest import git, init_git_repo, write_text

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def test_hooks_cmd_fast_path_imports_zero_pyyaml_and_matches_all_hard_deny_paths(
    tmp_path: Path,
) -> None:
    # Guard in a fresh Python interpreter so pytest's own imports cannot mask PyYAML loading.
    probe_import = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, veriloop.hooks_cmd; assert 'yaml' not in sys.modules, list(sys.modules)",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe_import.returncode == 0, probe_import.stderr

    hook_payload = json.dumps(
        {
            "cwd": str(tmp_path),
            "toolCall": {"name": "edit_file", "args": {"Path": str(tmp_path / ".veriloop/profile.yaml")}},
        }
    )
    probe_cli = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from veriloop.cli import main; rc = main(['hook', 'pre-tool-use']); "
            "assert rc == 0; assert 'yaml' not in sys.modules",
        ],
        input=hook_payload,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe_cli.returncode == 0, probe_cli.stderr
    assert '"decision": "ask"' in probe_cli.stdout

    # Verify single source of truth: every pattern in DEFAULT_HARD_DENY_PATHS is guarded by hooks_cmd
    for pat in DEFAULT_HARD_DENY_PATHS:
        sample = pat[:-2] + "ci.yml" if pat.endswith("/**") else pat
        out = handle_pre_tool_use(
            {
                "cwd": str(tmp_path),
                "toolCall": {"name": "edit_file", "args": {"Path": str(tmp_path / sample)}},
            }
        )
        assert out["decision"] == "ask", f"Expected hooks_cmd to guard {sample} (from {pat})"


def test_run_context_resolve_unified_entry_point(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "ctx-repo")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\nbase_branch: main\n")
    write_text(repo, "src/app.py", "X = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/ctx")
    write_text(repo, "src/app.py", "X = 2\n")

    ctx = RunContext.resolve(repo)
    assert ctx.repo_root == repo.resolve()
    assert ctx.base_ref == "main"
    assert ctx.changed_paths == frozenset({"src/app.py"})
    assert ctx.policy.profile_cfg.tier == "standard"

    ctx_no_diff = RunContext.resolve(repo, explicit_base="main", collect_diff=False)
    assert ctx_no_diff.changes == []
    assert ctx_no_diff.changed_paths == frozenset()
    assert ctx_no_diff.policy.profile_source == "base"

    with pytest.raises(BaseRefNotFoundError):
        RunContext.resolve(repo, explicit_base="origin/nonexistent")


def test_sarif_serializer_unifies_guardrails_and_review_without_dot_uri() -> None:
    doc = build_sarif_document(
        [
            SarifItem(
                rule_id="scope:cross-module-spread",
                level="warning",
                message="Wide spread",
                file=".",
                start_line=1,
                help_text="Keep PR focused",
                properties={"gate": "gate-3-scope"},
            ),
            SarifItem(
                rule_id="scope:cross-module-spread",
                level="warning",
                message="Duplicate rule entry",
                file="src/a.py",
                start_line=4,
                end_line=7,
            ),
        ],
        tool_name="veriloop",
        fallback_files=["src/changed.py"],
    )
    assert doc["version"] == "2.1.0"
    run = doc["runs"][0]
    assert len(run["tool"]["driver"]["rules"]) == 1
    assert run["tool"]["driver"]["rules"][0]["help"]["text"] == "Keep PR focused"
    assert run["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "src/changed.py"
    assert run["results"][1]["locations"][0]["physicalLocation"]["region"] == {"startLine": 4, "endLine": 7}

    empty_fallback_doc = build_sarif_document(
        [SarifItem(rule_id="r1", level="error", message="m", file="")],
        tool_name="veriloop-aicr",
        information_uri=None,
    )
    assert (
        empty_fallback_doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"][
            "uri"
        ]
        == PROFILE_REL_PATH
    )
    assert "informationUri" not in empty_fallback_doc["runs"][0]["tool"]["driver"]


def test_config_validation_captures_unknown_keys_and_invalid_types(tmp_path: Path) -> None:
    cfg, p_warns = validate_profile_dict(
        {
            "version": 1,
            "tier": "enterprise",
            "unknown_root": True,
            "review": {
                "read_from_base": False,  # typo for read_policy_from_base
                "max_inline_comments": "not-an-int",
            },
            "loop": {
                "test_cmd_timeout_sec": True,  # bool must not be accepted as int
            },
        }
    )
    assert cfg.tier == "lite"
    assert cfg.review.max_inline_comments == 10
    assert cfg.loop.test_cmd_timeout_sec == 600
    assert any("unknown_root" in w for w in p_warns)
    assert any("read_from_base" in w for w in p_warns)
    assert any("max_inline_comments" in w for w in p_warns)
    assert any("test_cmd_timeout_sec" in w for w in p_warns)
    assert any("invalid tier" in w for w in p_warns)

    a_warns = validate_architecture_dict(
        {
            "version": 1,
            "scope_gurd": {"max_files_changed_warn": 10},  # typo
            "scope_guard": {"max_files_changed_warn": "bad"},
        }
    )
    assert any("scope_gurd" in w for w in a_warns)
    assert any("max_files_changed_warn" in w for w in a_warns)

    # End-to-end check surfaces non-blocking WARNING [CONFIG] without breaking exit_code
    repo = init_git_repo(tmp_path / "cfg-warn")
    write_text(
        repo,
        ".veriloop/profile.yaml",
        "version: 1\ntier: lite\nreview:\n  read_from_base: false\n",
    )
    write_text(repo, "app.py", "x = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    rep = run_check(repo, mode="fast", base="main", write_default_report=False)
    assert rep.exit_code == 0
    assert any("read_from_base" in w for w in rep.config_warnings)
    assert "WARNING [CONFIG]:" in rep.format_terminal()
    assert rep.to_dict()["config_warnings"] == rep.config_warnings


def test_gate2_fixture_regression_suite(tmp_path: Path) -> None:
    fixtures = json.loads((FIXTURES_DIR / "gate2_samples.json").read_text(encoding="utf-8"))

    for case in fixtures["skip_cases"]:
        repo = init_git_repo(tmp_path / f"g2-skip-{case['name']}")
        write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
        write_text(
            repo,
            ".veriloop/arch/architecture.yaml",
            'version: 1\ntest_integrity:\n  enabled: true\n  test_globs: ["tests/**"]\n',
        )
        write_text(repo, case["file"], case["base"])
        git(repo, "add", "-A")
        git(repo, "commit", "-m", "chore: base")

        git(repo, "checkout", "-b", "feat/case")
        write_text(repo, case["file"], case["head"])

        changes = collect_changes(repo, "main")
        policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})
        res = run_gate2(repo, policy, changes, base_ref="main")
        has_skip = any(f.rule_id == "integrity:forbidden-skip-marker" for f in res.findings)
        assert has_skip is case["expect_skip_error"], f"Failed Gate 2 skip fixture: {case['name']} ({res.findings})"

    for case in fixtures["assertion_cases"]:
        repo = init_git_repo(tmp_path / f"g2-assert-{case['name']}")
        write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
        write_text(
            repo,
            ".veriloop/arch/architecture.yaml",
            'version: 1\ntest_integrity:\n  enabled: true\n  test_globs: ["tests/**"]\n',
        )
        write_text(repo, case["file"], case["base"])
        git(repo, "add", "-A")
        git(repo, "commit", "-m", "chore: base")

        git(repo, "checkout", "-b", "feat/case")
        write_text(repo, case["file"], case["head"])

        changes = collect_changes(repo, "main")
        policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})
        res = run_gate2(repo, policy, changes, base_ref="main")
        rules = {f.rule_id for f in res.findings}
        for exp in case["expect_rules"]:
            assert exp in rules, f"Expected {exp} in fixture {case['name']}, got {rules}"
        for forb in case["forbid_rules"]:
            assert forb not in rules, f"Unexpected {forb} in fixture {case['name']}, got {rules}"


def test_gate3_manifest_fixture_regression_suite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixtures = json.loads((FIXTURES_DIR / "gate3_manifests.json").read_text(encoding="utf-8"))

    for case in fixtures["cases"]:
        repo = init_git_repo(tmp_path / f"g3-{case['name']}")
        write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: lite\n")
        write_text(repo, case["file"], case["base"])
        git(repo, "add", "-A")
        git(repo, "commit", "-m", "chore: base")

        git(repo, "checkout", "-b", "feat/deps")
        write_text(repo, case["file"], case["head"])

        changes = collect_changes(repo, "main")
        policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})
        res = run_gate3(repo, policy, changes, base_ref="main")
        detected = [entry["package"] for entry in res.metadata.get("new_dependencies", [])]

        if case["expect_empty"]:
            assert detected == [], f"Expected no new deps for {case['name']}, got {detected}"
        else:
            joined = "\n".join(detected)
            for sub in case["expect_new_substrings"]:
                assert sub in joined, f"Expected {sub!r} in {detected!r} for {case['name']}"

    # Verify Python 3.10 fallback path (`tomllib=None`) passes EVERY pyproject.toml & Cargo.toml fixture
    monkeypatch.setattr("veriloop.gates.gate3_scope.tomllib", None)
    for case in fixtures["cases"]:
        if case["file"] not in ("pyproject.toml", "Cargo.toml"):
            continue
        repo_fb = init_git_repo(tmp_path / f"g3-py310-{case['name']}")
        write_text(repo_fb, case["file"], case["base"])
        git(repo_fb, "add", "-A")
        git(repo_fb, "commit", "-m", "base")
        write_text(repo_fb, case["file"], case["head"])
        diff_file = collect_changes(repo_fb, "main")[0]
        fb_deps = _extract_new_deps_from_diff(repo_fb, diff_file, "main")
        if case["expect_empty"]:
            assert fb_deps == [], f"Py3.10 fallback false positive for {case['name']}: {fb_deps}"
        else:
            joined = "\n".join(fb_deps)
            for sub in case["expect_new_substrings"]:
                assert sub in joined, f"Py3.10 fallback missing {sub!r} in {fb_deps!r}"


def test_version_consistency_and_core_module_registration() -> None:
    pyproj_ver = re.search(
        r'^version\s*=\s*"([^"]+)"', (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M
    )
    assert pyproj_ver and pyproj_ver.group(1) == __version__
    assert json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))["version"] == __version__
    assert (
        json.loads((REPO_ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))["version"]
        == __version__
    )
    changelog_match = re.search(
        r"^## \[([^\]]+)\]", (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M
    )
    assert changelog_match and changelog_match.group(1) == __version__

    major_tag = f"v{__version__.split('.')[0]}"
    exact_tag = f"v{__version__}"
    for rel in ("src/veriloop/templates/github-workflow.yml.tpl", "README.md", "README.zh-CN.md"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert f"Run-0/veriloop@{major_tag}" in text, f"Missing @{major_tag} in {rel}"
        assert f"@{exact_tag}" in text, f"Missing @{exact_tag} in {rel}"

    arch = yaml.safe_load((REPO_ROOT / ".veriloop/arch/architecture.yaml").read_text(encoding="utf-8"))
    core_mod = next(m for m in arch["modules"] if m["name"] == "core")
    expected_core = {
        "src/veriloop/__init__.py",
        "src/veriloop/constants.py",
        "src/veriloop/config.py",
        "src/veriloop/context.py",
        "src/veriloop/git_utils.py",
        "src/veriloop/sarif.py",
        "src/veriloop/hooks_cmd.py",
    }
    assert expected_core.issubset(set(core_mod["paths"]))
    assert core_mod["allow_imports_from"] == ["core"]
    assert validate_architecture_dict(arch) == []
