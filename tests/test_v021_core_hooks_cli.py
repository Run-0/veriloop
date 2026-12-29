"""Regression tests for Veriloop v0.2.1 core, hooks, templates, config, and CLI fixes.

Covers VL-H1, VL-H5, VL-M5, VL-M6, VL-M9 (CLI display contract), VL-L3, and
architecture.yaml file-cycle config key validation.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from veriloop.cli import main as cli_main
from veriloop.config import load_policy, parse_dismissed_md, validate_architecture_dict
from veriloop.gates.base import CheckReport
from veriloop.gates.runner import run_check
from veriloop.git_utils import collect_changes, get_head_sha, resolve_base_ref
from veriloop.hooks_cmd import (
    _extract_arch_protected_patterns,
    _match_glob,
    handle_pre_tool_use,
)
from veriloop.init_cmd import _render_template, init_project
from tests.conftest import git, init_git_repo, write_text

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# VL-H1: resolve_base_ref() & pre-push.hook.tpl
# ---------------------------------------------------------------------------


def _init_repo_with_origin(tmp_path: Path, name: str) -> tuple[Path, Path]:
    bare = tmp_path / f"{name}-origin.git"
    bare.mkdir(parents=True, exist_ok=True)
    git(bare, "init", "--bare")

    repo = init_git_repo(tmp_path / name)
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: lite\nbase_branch: main\n")
    write_text(repo, "src/app.py", "VAL = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: initial commit")
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-u", "origin", "main")
    return repo, bare


def test_vl_h1_resolve_base_ref_on_main_synced_vs_unpushed_vs_feature_branch(
    tmp_path: Path,
) -> None:
    repo, _ = _init_repo_with_origin(tmp_path, "h1-main")

    # 1. Synced main (HEAD == main == origin/main): stays on "main" (does NOT jump to HEAD~1)
    assert resolve_base_ref(repo, configured_base="main") == "main"

    # Uncommitted working-tree edit on synced main shows ONLY that edit
    write_text(repo, "src/wip.py", "WIP = True\n")
    assert resolve_base_ref(repo, configured_base="main") == "main"
    assert [c.path for c in collect_changes(repo, "main")] == ["src/wip.py"]

    # 2. Direct commit on main (ahead of origin/main): skips local `main` == HEAD -> resolves `origin/main`
    git(repo, "add", "src/wip.py")
    git(repo, "commit", "-m", "feat: commit directly on main")
    assert resolve_base_ref(repo, configured_base="main") == "origin/main"

    report = run_check(repo, mode="fast", write_default_report=False)
    assert report.base_ref == "origin/main"
    assert report.changed_files == ["src/wip.py"]

    # 3. Feature branch ahead of local `main`: resolves `main`
    git(repo, "checkout", "-b", "feat/branch")
    write_text(repo, "src/feat.py", "FEAT = 1\n")
    git(repo, "add", "src/feat.py")
    git(repo, "commit", "-m", "feat: branch commit")
    assert resolve_base_ref(repo, configured_base="main") == "main"

    # 4. Explicit `--base HEAD` is honored verbatim
    assert resolve_base_ref(repo, explicit_base="HEAD", configured_base="main") == "HEAD"


def test_vl_h1_resolve_base_ref_custom_configured_base_and_local_only_repo(
    tmp_path: Path,
) -> None:
    repo, _ = _init_repo_with_origin(tmp_path, "h1-dev")
    git(repo, "checkout", "-b", "develop")
    write_text(repo, "src/dev_base.py", "DEV = 1\n")
    git(repo, "add", "src/dev_base.py")
    git(repo, "commit", "-m", "chore: develop base")
    git(repo, "push", "-u", "origin", "develop")

    # Synced develop (HEAD == develop == origin/develop) must NOT fall through to older origin/main
    assert resolve_base_ref(repo, configured_base="develop") == "develop"

    # Unpushed commit directly on develop resolves origin/develop
    write_text(repo, "src/dev_new.py", "DEV = 2\n")
    git(repo, "add", "src/dev_new.py")
    git(repo, "commit", "-m", "feat: direct commit on develop")
    assert resolve_base_ref(repo, configured_base="develop") == "origin/develop"

    # Slash-named base branch (GitFlow `release/v1`): synced stays on `release/v1`, unpushed resolves `origin/release/v1`
    git(repo, "checkout", "-b", "release/v1")
    write_text(repo, "src/rel.py", "REL = 1\n")
    git(repo, "add", "src/rel.py")
    git(repo, "commit", "-m", "chore: release/v1 base")
    git(repo, "push", "-u", "origin", "release/v1")
    assert resolve_base_ref(repo, configured_base="release/v1") == "release/v1"

    write_text(repo, "src/rel_hotfix.py", "REL = 2\n")
    git(repo, "add", "src/rel_hotfix.py")
    git(repo, "commit", "-m", "fix: direct commit on release/v1")
    assert resolve_base_ref(repo, configured_base="release/v1") == "origin/release/v1"

    # Local-only repo (no origin remote): `origin/develop` falls back to local `develop` (not `main`)
    local_only = init_git_repo(tmp_path / "h1-local-only")
    write_text(local_only, "a.py", "A = 1\n")
    git(local_only, "add", "-A")
    git(local_only, "commit", "-m", "c1")
    write_text(local_only, "b.py", "B = 2\n")
    git(local_only, "add", "-A")
    git(local_only, "commit", "-m", "c2")
    assert resolve_base_ref(local_only, configured_base="main") == "main"

    git(local_only, "checkout", "-b", "develop")
    write_text(local_only, "d.py", "D = 1\n")
    git(local_only, "add", "-A")
    git(local_only, "commit", "-m", "c3")
    assert resolve_base_ref(local_only, configured_base="origin/develop") == "develop"


def test_vl_h1_pre_push_hook_template_posix_sh_and_stdin_parsing(tmp_path: Path) -> None:
    tpl_path = REPO_ROOT / "src/veriloop/templates/pre-push.hook.tpl"
    raw_tpl = tpl_path.read_text(encoding="utf-8")
    rendered = _render_template("pre-push.hook.tpl", {})

    # Template rendering must preserve POSIX shell `$` expressions verbatim
    assert rendered == raw_tpl
    assert "[[" not in rendered
    assert "function " not in rendered
    assert "is_zero_sha" in rendered
    assert "git rev-parse --verify --quiet" in rendered
    assert 'veriloop check --fast --base "$remote_sha"' in rendered

    sh_bin = shutil.which("sh")
    if not sh_bin:
        return

    repo = init_git_repo(tmp_path / "h1-hook")
    write_text(repo, "a.py", "A = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "c1")
    sha1 = get_head_sha(repo)
    assert sha1 is not None

    write_text(repo, "b.py", "B = 2\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "c2")
    sha2 = get_head_sha(repo)
    assert sha2 is not None

    hook_file = repo / ".git/hooks/pre-push"
    hook_file.write_text(rendered, encoding="utf-8", newline="\n")
    os.chmod(hook_file, hook_file.stat().st_mode | stat.S_IXUSR)

    # 1. POSIX syntax check
    syn = subprocess.run([sh_bin, "-n", str(hook_file)], capture_output=True, text=True)
    assert syn.returncode == 0, f"POSIX sh -n failed: {syn.stderr}"

    # Verify `git` is accessible inside `sh` before running full hook behavioral checks
    git_in_sh = subprocess.run([sh_bin, "-c", "command -v git"], capture_output=True, text=True)
    if git_in_sh.returncode != 0:
        return

    # Build a fake `veriloop` shim in an isolated bin dir prepended to PATH
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    shim = fake_bin / "veriloop"
    shim.write_text(
        "#!/usr/bin/env sh\n"
        'printf \'%s\\n\' "$*" >> .hook_calls.log\n'
        'exit "${VERILOOP_FAKE_RC:-0}"\n',
        encoding="utf-8",
        newline="\n",
    )
    os.chmod(shim, 0o755)

    def _run_hook(stdin_text: str, *, fake_rc: int = 0) -> tuple[int, list[str]]:
        log_file = repo / ".hook_calls.log"
        if log_file.exists():
            log_file.unlink()
        env = dict(os.environ)
        env["PATH"] = f"{fake_bin}{os.pathsep}{env.get('PATH', '')}"
        env["VERILOOP_FAKE_RC"] = str(fake_rc)
        proc = subprocess.run(
            [sh_bin, str(hook_file), "origin", "https://example.invalid/repo.git"],
            cwd=repo,
            input=stdin_text.encode("utf-8"),
            capture_output=True,
            env=env,
        )
        calls = (
            log_file.read_text(encoding="utf-8").splitlines()
            if log_file.is_file()
            else []
        )
        return proc.returncode, calls

    zero40 = "0" * 40
    zero64 = "0" * 64

    # A. Delete push (SHA-1 & SHA-256 zero local_sha) -> skipped cleanly without calling veriloop
    rc_del, calls_del = _run_hook(f"refs/heads/old {zero40} refs/heads/old {sha1}\n")
    assert rc_del == 0 and calls_del == []
    rc_del64, calls_del64 = _run_hook(f"refs/heads/old {zero64} refs/heads/old {sha1}\n")
    assert rc_del64 == 0 and calls_del64 == []

    # B. Existing remote branch -> passes `--base <remote_sha>`
    rc_upd, calls_upd = _run_hook(f"refs/heads/main {sha2} refs/heads/main {sha1}\n")
    assert rc_upd == 0 and calls_upd == [f"check --fast --base {sha1}"]

    # C. CRLF & double-CR (`\r\r\n` from Windows text pipes) line endings -> strips all `\r` cleanly
    rc_crlf, calls_crlf = _run_hook(f"refs/heads/main {sha2} refs/heads/main {sha1}\r\n")
    assert rc_crlf == 0 and calls_crlf == [f"check --fast --base {sha1}"]
    rc_double_cr, calls_double_cr = _run_hook(f"refs/heads/main {sha2} refs/heads/main {sha1}\r\r\n")
    assert rc_double_cr == 0 and calls_double_cr == [f"check --fast --base {sha1}"]

    # D. Brand-new remote branch (`remote_sha` all zeros) -> falls back to `veriloop check --fast`
    rc_new, calls_new = _run_hook(f"refs/heads/feat/new {sha2} refs/heads/feat/new {zero40}\n")
    assert rc_new == 0 and calls_new == ["check --fast"]

    # E. Non-existent remote SHA (unfetched commit) -> falls back safely to `veriloop check --fast`
    missing_sha = "f" * 40
    rc_miss, calls_miss = _run_hook(f"refs/heads/main {sha2} refs/heads/main {missing_sha}\n")
    assert rc_miss == 0 and calls_miss == ["check --fast"]

    # F. Empty stdin -> falls back gracefully to `veriloop check --fast`
    rc_empty, calls_empty = _run_hook("")
    assert rc_empty == 0 and calls_empty == ["check --fast"]

    # G. Failing `veriloop check` propagates non-zero exit code
    rc_fail, _ = _run_hook(f"refs/heads/main {sha2} refs/heads/main {sha1}\n", fake_rc=1)
    assert rc_fail == 1


# ---------------------------------------------------------------------------
# VL-H5: parse_dismissed_md() strips HTML comments
# ---------------------------------------------------------------------------


def test_vl_h5_parse_dismissed_md_strips_html_comments_and_template(tmp_path: Path) -> None:
    tpl_text = (REPO_ROOT / "src/veriloop/templates/dismissed.md.tpl").read_text(encoding="utf-8")
    assert parse_dismissed_md(tpl_text, today=dt.date(2026, 6, 1)) == []

    mixed_md = """# Dismissed False Positives Ledger

<!-- Example entry:
### DISM-0001 | Ignore local dev seed credential in `scripts/dev_seed.py`
- **Scope**: `scripts/dev_seed.py`
- **Category**: `security/hardcoded-secret`
- **Reason**: Template example that MUST NOT be parsed.
- **Expires**: `2027-12-31`
-->

### DISM-0002 | Intentional legacy regex <!-- inline note -->
- **Scope**: `src/parser.py`
- **Category**: `maintainability`
- **Reason**: Verified safe <!-- ticket #42 -->
- **Expires**: `2028-01-01`

<!--
### DISM-0003 | Another commented example
- **Scope**: `*`
- **Category**: `*`
- **Reason**: Commented out.
-->
"""
    entries = parse_dismissed_md(mixed_md, today=dt.date(2026, 6, 1))
    assert len(entries) == 1
    assert entries[0].entry_id == "DISM-0002"
    assert entries[0].scope == "src/parser.py"
    assert entries[0].title == "Intentional legacy regex"
    assert entries[0].reason == "Verified safe"
    assert not entries[0].expired

    # Newly initialized project has ZERO active dismissals from the template
    repo = init_git_repo(tmp_path / "h5-init")
    write_text(repo, "app.py", "x = 1\n")
    init_project(repo, tier="lite")
    policy = load_policy(repo, base_ref=None)
    assert policy.dismissed_entries == []


# ---------------------------------------------------------------------------
# VL-M5: hooks_cmd.py pure-stdlib + project hard_deny_silent_edit & append_only_paths
# ---------------------------------------------------------------------------


def test_vl_m5_hooks_cmd_strictly_pure_stdlib_no_yaml() -> None:
    hooks_src = (REPO_ROOT / "src/veriloop/hooks_cmd.py").read_text(encoding="utf-8")
    tree = ast.parse(hooks_src)
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module)

    assert "yaml" not in imported_roots
    assert "veriloop.config" not in imported_roots
    assert all(
        not m.startswith("veriloop.") or m == "veriloop.constants" for m in imported_roots
    )

    # Fresh interpreter check: importing veriloop.hooks_cmd must NEVER pull in yaml or config
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, veriloop.hooks_cmd; "
                "assert 'yaml' not in sys.modules, 'PyYAML loaded by hooks_cmd!'; "
                "assert 'veriloop.config' not in sys.modules, 'config.py loaded by hooks_cmd!'"
            ),
        ],
        capture_output=True,
        text=True,
    )
    assert probe.returncode == 0, f"Pure-stdlib hook check failed: {probe.stderr}"


def test_vl_m5_pre_tool_use_project_hard_deny_and_append_only_paths(tmp_path: Path) -> None:
    ws = tmp_path / "m5-ws"
    write_text(
        ws,
        ".veriloop/arch/architecture.yaml",
        """version: 1
protected_paths:
  hard_deny_silent_edit:
    - "scripts/guard.mjs" # inline comment
    - "config/*.{yaml,yml}"
  warn_on_edit:
    - "docs/locked.md"
  append_only_paths:
    - "db/migrations/**"
    - name: "frozen-proto"
      paths:
        - "proto/v1/**"
    - glob: "schemas/v1/*.json"
test_integrity:
  enabled: true
""",
    )
    write_text(ws, "db/migrations/V1__init.sql", "CREATE TABLE t (id INT);\n")
    write_text(ws, "proto/v1/api.proto", 'syntax = "proto3";\n')
    write_text(ws, "schemas/v1/user.json", "{}\n")
    write_text(ws, "docs/locked.md", "# Locked\n")
    write_text(ws, "src/app.py", "x = 1\n")

    def _ask(path: str, *, key: str = "Path") -> dict[str, Any]:
        return handle_pre_tool_use(
            {"cwd": str(ws), "toolCall": {"name": "edit_file", "args": {key: path}}}
        )

    # 1. Project-configured hard_deny_silent_edit prompts ask for BOTH existing and brand-new files
    assert _ask("scripts/guard.mjs")["decision"] == "ask"
    assert _ask(str(ws / "config/prod.yaml"))["decision"] == "ask"
    assert _ask("config/new.yml")["decision"] == "ask"
    assert _ask("config/readme.txt")["decision"] == "allow"

    # 2. Default SEC-1 paths stay enforced even though omitted from project hard_deny_silent_edit
    assert _ask(".veriloop/profile.yaml")["decision"] == "ask"
    assert _ask(".veriloop/sub/../profile.yaml")["decision"] == "ask"

    # 3. append_only_paths: EXISTING files -> ask with clear append_only_paths reason
    res_mig = _ask("db/migrations/V1__init.sql")
    assert res_mig["decision"] == "ask"
    assert "append_only_paths" in res_mig["reason"]

    res_proto = _ask(str(ws / "proto/v1/api.proto"))
    assert res_proto["decision"] == "ask"
    assert "append_only_paths" in res_proto["reason"]

    res_schema = _ask("schemas/v1/user.json")
    assert res_schema["decision"] == "ask"
    assert "append_only_paths" in res_schema["reason"]

    # 4. append_only_paths: BRAND-NEW files (not on disk yet) -> allow!
    assert _ask("db/migrations/V2__users.sql")["decision"] == "allow"
    assert _ask("proto/v1/orders.proto")["decision"] == "allow"
    assert _ask("schemas/v1/order.json")["decision"] == "allow"

    # 5. Normal code and warn_on_edit files -> allow
    assert _ask("src/app.py")["decision"] == "allow"
    assert _ask("docs/locked.md")["decision"] == "allow"

    # 6. Multi-edit args inspect every path
    multi_res = handle_pre_tool_use(
        {
            "cwd": str(ws),
            "toolCall": {
                "name": "multi_edit",
                "args": {
                    "edits": [
                        {"path": "src/app.py"},
                        {"path": "db/migrations/V1__init.sql"},
                    ]
                },
            },
        }
    )
    assert multi_res["decision"] == "ask"
    assert "append_only_paths" in multi_res["reason"]

    # 7. Flow-style inline YAML lists (strings, brace globs, and flow object mappings)
    hard, ao = _extract_arch_protected_patterns(
        'protected_paths:\n'
        '  hard_deny_silent_edit: ["infra/*.{tf,hcl}", \'ci/deploy.sh\']\n'
        '  append_only_paths: [{name: "mig", owners: ["@dba"], paths: ["sql/V*__*.sql", "db/*.{sql,ddl}"]}, {glob: "proto/v1/*.proto"}, "frozen/v1/**"]\n'
    )
    assert hard == ["infra/*.{tf,hcl}", "ci/deploy.sh"]
    assert ao == ["sql/V*__*.sql", "db/*.{sql,ddl}", "proto/v1/*.proto", "frozen/v1/**"]

    # Block object item with non-path nested lists (`owners:`, `exclude:`) must NOT leak into patterns
    _, ao_block = _extract_arch_protected_patterns(
        "protected_paths:\n"
        "  append_only_paths:\n"
        "    - name: migrations\n"
        "      owners:\n"
        "        - '@db-team'\n"
        "      paths:\n"
        "        - 'db/migrations/**'\n"
        "      exclude:\n"
        "        - 'db/migrations/README.md'\n"
        "    - {paths: ['proto/v2/**']}\n"
    )
    assert ao_block == ["db/migrations/**", "proto/v2/**"]

    # End-to-end pre-tool-use with single-line flow object list
    ws_flow = tmp_path / "m5-flow-ws"
    write_text(
        ws_flow,
        ".veriloop/arch/architecture.yaml",
        'version: 1\nprotected_paths:\n  append_only_paths: [{paths: ["db/migrations/V*__*.sql"]}]\n',
    )
    write_text(ws_flow, "db/migrations/V1__init.sql", "CREATE TABLE t (id INT);\n")
    flow_ask = handle_pre_tool_use(
        {
            "cwd": str(ws_flow),
            "toolCall": {"name": "edit_file", "args": {"Path": "db/migrations/V1__init.sql"}},
        }
    )
    assert flow_ask["decision"] == "ask"
    assert "append_only_paths" in flow_ask["reason"]
    flow_allow = handle_pre_tool_use(
        {
            "cwd": str(ws_flow),
            "toolCall": {"name": "write_file", "args": {"Path": "db/migrations/V2__next.sql"}},
        }
    )
    assert flow_allow["decision"] == "allow"

    # 8. Case-folding helper & Windows case-insensitive append-only match
    assert _match_glob("DB/MIGRATIONS/V1__INIT.SQL", "db/migrations/**", ignore_case=True)
    assert not _match_glob("DB/MIGRATIONS/V1__INIT.SQL", "db/migrations/**", ignore_case=False)
    if os.name == "nt":
        assert _ask(str(ws / "DB" / "MIGRATIONS" / "V1__INIT.SQL"))["decision"] == "ask"


# ---------------------------------------------------------------------------
# VL-M6: first-init SEC-1 messaging in gates/base.py and cli.py
# ---------------------------------------------------------------------------


def test_vl_m6_first_init_messaging_in_check_report_and_cli_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Direct CheckReport.format_terminal() assertions
    first_init_rep = CheckReport(
        tier="standard",
        mode="fast",
        base_ref="main",
        base_sha="deadbeef",
        policy_source="working_tree (first-init)",
        policy_modified_in_diff=[".veriloop/profile.yaml", ".veriloop/arch/architecture.yaml"],
        changed_files=[".veriloop/profile.yaml"],
        gates=[],
    )
    first_out = first_init_rep.format_terminal()
    assert "review executed against base policy" not in first_out
    assert "first-init" in first_out
    assert "working-tree policy" in first_out
    assert "once merged" in first_out

    base_rep = CheckReport(
        tier="standard",
        mode="fast",
        base_ref="main",
        base_sha="deadbeef",
        policy_source="base:main (deadbeef)",
        policy_modified_in_diff=[".veriloop/profile.yaml"],
        changed_files=[".veriloop/profile.yaml"],
        gates=[],
    )
    base_out = base_rep.format_terminal()
    assert "WARNING [SEC-1]:" in base_out
    assert "review executed against base policy" in base_out

    # 2. End-to-end first-init branch (base has NO .veriloop/ yet)
    repo = init_git_repo(tmp_path / "m6-first")
    write_text(repo, "src/app.py", "X = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: initial app before veriloop")

    git(repo, "checkout", "-b", "feat/init-veriloop")
    init_project(repo, tier="standard")

    _ = cli_main(["check", "--fast", "--base", "main", "--path", str(repo)])
    check_stdout = capsys.readouterr().out
    assert "policy=working_tree (first-init)" in check_stdout
    assert "review executed against base policy" not in check_stdout
    assert "working-tree policy was loaded in first-init mode" in check_stdout

    rc_b = cli_main(["bundle", "--base", "main", "--path", str(repo)])
    bundle_stdout = capsys.readouterr().out
    assert rc_b == 0
    assert "bundle loaded base policy" not in bundle_stdout
    assert "bundle loaded working-tree policy in first-init mode" in bundle_stdout


# ---------------------------------------------------------------------------
# VL-M9: cli.py rules-check displays scope_relaxed_rule_ids preview notice
# ---------------------------------------------------------------------------


def test_vl_m9_rules_check_displays_scope_relaxed_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = init_git_repo(tmp_path / "m9-rc")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, "src/app.py", "def ok():\n    return 1\n")

    def _fake_engine_with_relaxed(*args: object, **kwargs: object) -> tuple[list[Any], dict[str, Any], list[str]]:
        return (
            [],
            {
                "pattern_rule_files": [".veriloop/patterns/custom.yaml"],
                "pattern_rule_count": 2,
                "scope_relaxed_rule_ids": [
                    "pattern:no-todo",
                    "preset:silent-exceptions:python-except-pass",
                ],
            },
            [],
        )

    monkeypatch.setattr("veriloop.gates.pattern_engine.run_pattern_engine", _fake_engine_with_relaxed)
    rc = cli_main(["rules-check", "--path", str(repo), "--paths", "src/app.py"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "NOTE [PREVIEW]:" in out
    assert "scope: added_lines" in out
    assert "pattern:no-todo" in out
    assert "veriloop check --fast/--full" in out

    # No relaxed rules -> no preview note noise
    def _fake_engine_none(*args: object, **kwargs: object) -> tuple[list[Any], dict[str, Any], list[str]]:
        return (
            [],
            {
                "pattern_rule_files": [".veriloop/patterns/custom.yaml"],
                "pattern_rule_count": 1,
                "scope_relaxed_rule_ids": [],
            },
            [],
        )

    monkeypatch.setattr("veriloop.gates.pattern_engine.run_pattern_engine", _fake_engine_none)
    rc2 = cli_main(["rules-check", "--path", str(repo), "--paths", "src/app.py"])
    out2 = capsys.readouterr().out
    assert rc2 == 0
    assert "NOTE [PREVIEW]:" not in out2


# ---------------------------------------------------------------------------
# VL-L3: cli.py `veriloop state` honors profile.yaml loop.max_auto_fix_retries
# ---------------------------------------------------------------------------


def test_vl_l3_cli_state_honors_profile_max_auto_fix_retries(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = init_git_repo(tmp_path / "l3-state")
    write_text(
        repo,
        ".veriloop/profile.yaml",
        "version: 1\ntier: standard\nloop:\n  max_auto_fix_retries: 5\n",
    )

    # 1. --show reflects configured max_auto_fix_retries=5 (not hardcoded 3)
    rc_show = cli_main(["state", "--show", "--path", str(repo)])
    assert rc_show == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["max_auto_fix_retries"] == 5

    # 2. Attempts 1..4 do NOT trip the circuit breaker; attempt 5 trips with exit code 2
    for expected in range(1, 5):
        rc_att = cli_main(["state", "--record-fix-attempt", "--path", str(repo)])
        out_att = capsys.readouterr().out
        assert rc_att == 0
        assert f"auto_fix_retries={expected} circuit_breaker_tripped=False" in out_att

    rc_trip = cli_main(["state", "--record-fix-attempt", "--path", str(repo)])
    out_trip = capsys.readouterr().out
    assert rc_trip == 2
    assert "auto_fix_retries=5 circuit_breaker_tripped=True" in out_trip

    # 3. --reset resets attempts to 0 while keeping configured max_auto_fix_retries=5
    rc_reset = cli_main(["state", "--reset", "--path", str(repo)])
    assert rc_reset == 0
    reset_state = json.loads(capsys.readouterr().out)
    assert reset_state["auto_fix_retries"] == 0
    assert reset_state["max_auto_fix_retries"] == 5

    # 4. Lower configured value (max_auto_fix_retries=1) trips on 1st attempt
    repo_one = init_git_repo(tmp_path / "l3-state-one")
    write_text(
        repo_one,
        ".veriloop/profile.yaml",
        "version: 1\ntier: lite\nloop:\n  max_auto_fix_retries: 1\n",
    )
    rc_one = cli_main(["state", "--record-fix-attempt", "--path", str(repo_one)])
    out_one = capsys.readouterr().out
    assert rc_one == 2
    assert "auto_fix_retries=1 circuit_breaker_tripped=True" in out_one


# ---------------------------------------------------------------------------
# Config schema validation for VL-H2 architecture.yaml file-cycle options
# ---------------------------------------------------------------------------


def test_config_validates_detect_file_cycles_and_file_cycle_level() -> None:
    assert (
        validate_architecture_dict(
            {"version": 1, "detect_file_cycles": True, "file_cycle_level": "WARNING"}
        )
        == []
    )
    assert (
        validate_architecture_dict(
            {"version": 1, "detect_file_cycles": False, "file_cycle_level": "ERROR"}
        )
        == []
    )
    warns = validate_architecture_dict(
        {"version": 1, "detect_file_cycles": "yes", "file_cycle_level": "CRITICAL"}
    )
    assert any("detect_file_cycles" in w for w in warns)
    assert any("file_cycle_level" in w for w in warns)


def test_cli_bundle_defaults_and_synthesize_prefiltered_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from veriloop.cli import build_parser

    parser = build_parser()
    bundle_args = parser.parse_args(["bundle", "--audit", "src"])
    assert bundle_args.max_shard_chars == 60000

    # Verify --prefiltered is wired cleanly to render_report()
    captured: dict[str, Any] = {}

    def _fake_render(*args: object, **kwargs: object) -> dict[str, Any]:
        captured.update(kwargs)
        return {
            "review_mode": "diff",
            "risk_level": "LOW",
            "coverage": {
                "policy_source": "base:main",
                "inline_count": 0,
                "collapsible_count": 0,
                "falsified_count": 0,
                "policy_filtered_count": 0,
            },
        }

    monkeypatch.setattr("veriloop.review.synthesizer.render_report", _fake_render)
    pref_path = tmp_path / "prefiltered.json"
    judged_path = tmp_path / "judged.json"
    rc = cli_main(
        [
            "synthesize",
            "--stage",
            "render",
            "--inputs",
            str(judged_path),
            "--prefiltered",
            str(pref_path),
        ]
    )
    assert rc == 0
    assert captured["prefiltered_path"] == pref_path
