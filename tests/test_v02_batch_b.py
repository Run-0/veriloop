"""Regression tests for Veriloop v0.2.0 Batch B (pattern engine, append_only_paths, file_size_ratchet)."""

from __future__ import annotations

from pathlib import Path

import pytest

from veriloop.cli import main as cli_main
from veriloop.config import load_policy, validate_architecture_dict
from veriloop.gates.gate2_integrity import run_gate2
from veriloop.gates.gate3_scope import run_gate3
from veriloop.gates.pattern_engine import preprocess_source_for_pattern
from veriloop.gates.runner import run_check
from veriloop.git_utils import collect_changes
from tests.conftest import git, init_git_repo, write_text


def test_b1_strip_comments_vs_strip_strings_decoupling() -> None:
    js_src = (
        '// fetch("https://ignored.example.com")\n'
        'const color = "#fff";\n'
        'class C { #priv = 1; run() { return fetch("https://live.example.com"); } }\n'
    )
    no_comments = preprocess_source_for_pattern(
        js_src, "web/app.ts", strip_comments=True, strip_strings=False
    )
    assert "ignored.example.com" not in no_comments
    assert '"https://live.example.com"' in no_comments
    assert '"#fff"' in no_comments
    assert "#priv" in no_comments
    assert no_comments.count("\n") == js_src.count("\n")

    no_strings = preprocess_source_for_pattern(
        js_src, "web/app.ts", strip_comments=True, strip_strings=True
    )
    assert "live.example.com" not in no_strings
    assert "#priv" in no_strings

    py_src = '# INSERT INTO blocked\nsql = "INSERT INTO live_table VALUES (1)"\n'
    py_nc = preprocess_source_for_pattern(py_src, "api/repo.py", strip_comments=True, strip_strings=False)
    assert "blocked" not in py_nc
    assert '"INSERT INTO live_table VALUES (1)"' in py_nc

    vue_src = '<!-- <div v-html="commented"></div> -->\n<div v-html="live"></div>\n<script>\n// innerHTML = 1\n</script>\n'
    vue_nc = preprocess_source_for_pattern(vue_src, "web/A.vue", strip_comments=True, strip_strings=False)
    assert 'v-html="commented"' not in vue_nc
    assert 'v-html="live"' in vue_nc
    assert "innerHTML" not in vue_nc


def test_b1_pattern_engine_multiline_presets_allow_marker_and_json_regex(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "b1-engine")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, ".veriloop/arch/architecture.yaml", "version: 1\n")
    write_text(
        repo,
        ".veriloop/rules/patterns.yaml",
        """version: 1
presets:
  - name: "secrets"
    level: "ERROR"
    exclude_paths: ["docs/**"]
  - name: "silent-exceptions"
    level: "ERROR"
    paths: ["services/**"]
rules:
  - id: "no-prod-deps-json"
    level: "ERROR"
    scope: "file"
    paths: ["worker/package.json"]
    multiline: true
    pattern: '"dependencies"\\s*:\\s*\\{\\s*"'
    message: "Worker package.json must keep dependencies empty."
""",
    )
    # Pre-existing silent exception that should NOT trigger in added_lines mode
    write_text(
        repo,
        "services/api/old.py",
        "def legacy():\n    try:\n        return 1\n    except Exception:\n        pass\n",
    )
    write_text(repo, "worker/package.json", '{\n  "name": "worker",\n  "dependencies": {}\n}\n')
    write_text(repo, "tests/test_keys.py", 'FAKE = "sk-proj-1234567890abcdefghijklmnop"\n')
    write_text(repo, "docs/sample.md", 'Example token: sk-proj-1234567890abcdefghijklmnop\n')
    write_text(repo, "src/safe_names.py", 'JOB = "task-proj-1234567890abcdefghijklmnop"\n')
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/check-patterns")
    # 1. Untouched old.py gets a harmless edit far from legacy except -> must NOT flag legacy except
    write_text(
        repo,
        "services/api/old.py",
        "def legacy():\n    try:\n        return 1\n    except Exception:\n        pass\n\ndef ok():\n    return 2\n",
    )
    # 2. Newly added multiline except: pass + allow-marked empty catch
    write_text(
        repo,
        "services/api/new.py",
        "def bad():\n    try:\n        work()\n    except ValueError:\n        pass\n",
    )
    write_text(
        repo,
        "services/api/ok.ts",
        "try { run(); } catch (e) {} // veriloop-allow\n",
    )
    # 3. Real secret outside tests/docs
    write_text(repo, "src/leak.py", 'KEY = "sk-proj-1234567890abcdefghijklmnop"\n')
    # 4. Multiline JSON non-empty dependencies
    write_text(
        repo,
        "worker/package.json",
        '{\n  "name": "worker",\n  "dependencies": {\n    "axios": "^1.7.0"\n  }\n}\n',
    )

    rep = run_check(repo, mode="full", base="main", write_default_report=False)
    g5 = next(g for g in rep.gates if g.gate == "gate-5-rules")
    hits = {(f.file, f.rule_id, f.level) for f in g5.findings}

    assert ("services/api/new.py", "preset:silent-exceptions:python-except-pass", "ERROR") in hits
    assert ("src/leak.py", "preset:secrets:sk-key", "ERROR") in hits
    assert ("worker/package.json", "pattern:no-prod-deps-json", "ERROR") in hits

    # Verify zero false positives:
    # - preset override exclude_paths merged with default tests/** (did not break tests/** exclusion!)
    # - docs/** extra exclusion honored
    # - task-proj-... did NOT match \bsk-...
    # - allow_marker exempted ok.ts
    # - legacy except in old.py untouched so NOT flagged
    assert not any(f.file == "tests/test_keys.py" for f in g5.findings)
    assert not any(f.file == "docs/sample.md" for f in g5.findings)
    assert not any(f.file == "src/safe_names.py" for f in g5.findings)
    assert not any(f.file == "services/api/ok.ts" for f in g5.findings)
    assert not any(f.file == "services/api/old.py" for f in g5.findings)


def test_b1_sec1_pending_rule_notice_invalid_regex_and_readonly_rules_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = init_git_repo(tmp_path / "b1-sec1")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(repo, ".veriloop/arch/architecture.yaml", "version: 1\n")
    write_text(repo, "src/app.py", "eval('1+1')\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/add-pattern")
    write_text(
        repo,
        ".veriloop/patterns/security.yaml",
        r"""version: 1
rules:
  - id: "no-eval"
    level: "ERROR"
    scope: "file"
    pattern: '\beval\s*\('
    message: "Avoid eval()."
  - id: "broken-re"
    pattern: "[unclosed"
""",
    )

    # 1. veriloop check strictly reads base (SEC-1), surfaces pending notice, and Gate 2 blocks silent edit
    rep = run_check(repo, mode="fast", base="main", write_default_report=False)
    g5 = next(g for g in rep.gates if g.gate == "gate-5-rules")
    assert "(+1 pending rule file(s) in working tree)" in g5.summary
    assert g5.status == "skipped"
    g2 = next(g for g in rep.gates if g.gate == "gate-2-integrity")
    assert any(
        f.rule_id == "integrity:protected-path-edit" and f.file == ".veriloop/patterns/security.yaml"
        for f in g2.findings
    )

    # 2. veriloop rules-check reads working tree, flags both no-eval AND broken-re, and NEVER writes reports!
    rc = cli_main(["rules-check", "--path", str(repo), "--paths", "src/app.py"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "pattern:no-eval" in out
    assert "WARNING [CONFIG]:" in out
    assert not (repo / ".veriloop/reports/guardrail-latest.json").exists()


def test_b2_append_only_paths_enforcement_and_generic_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_git_repo(tmp_path / "b2-ao")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
protected_paths:
  append_only_paths:
    - "db/migrations/**"
    - "proto/v1/**"
""",
    )
    write_text(repo, "db/migrations/V1__init.sql", "CREATE TABLE t (id INT);\n")
    write_text(repo, "proto/v1/api.proto", 'syntax = "proto3";\n')
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/migrations")
    # 1. Brand-new file matching append_only_paths -> ALLOWED!
    write_text(repo, "db/migrations/V2__users.sql", "CREATE TABLE u (id INT);\n")
    changes = collect_changes(repo, "main")
    policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})
    res_new = run_gate2(repo, policy, changes, base_ref="main")
    assert not any("append-only" in f.rule_id for f in res_new.findings)

    # 2. Editing existing V1 + committing with [arch-change] (or legacy [migration-override]) -> MUST STILL ERROR!
    write_text(repo, "db/migrations/V1__init.sql", "CREATE TABLE t (id BIGINT);\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: alter [arch-change] [migration-override]")
    changes2 = collect_changes(repo, "main")
    policy2 = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes2})
    res_denied = run_gate2(repo, policy2, changes2, base_ref="main")
    assert any(
        f.rule_id == "integrity:append-only-violation" and f.level == "ERROR" for f in res_denied.findings
    )

    # 3. Renaming an append-only file out of the directory also triggers violation
    (repo / "proto/v2").mkdir(parents=True, exist_ok=True)
    git(repo, "mv", "proto/v1/api.proto", "proto/v2/api.proto")
    git(repo, "commit", "-m", "chore: move proto")
    changes3 = collect_changes(repo, "main")
    policy3 = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes3})
    res_ren = run_gate2(repo, policy3, changes3, base_ref="main")
    assert any(
        f.rule_id == "integrity:append-only-violation" and "proto/v1/api.proto" in f.message
        for f in res_ren.findings
    )

    # 4. Clean committed PR with [append-only-override] downgrades to WARNING
    monkeypatch.setenv("VERILOOP_PR_LABELS", "append-only-override")
    res_ok = run_gate2(repo, policy3, changes3, base_ref="main")
    assert all(f.rule_id == "integrity:append-only-override" and f.level == "WARNING" for f in res_ok.findings)

    # 5. Dirty uncommitted edit cannot be excused even with override label
    write_text(repo, "db/migrations/V1__init.sql", "CREATE TABLE t (id TEXT);\n")
    changes_dirty = collect_changes(repo, "main")
    res_dirty = run_gate2(repo, policy3, changes_dirty, base_ref="main")
    assert any(
        f.rule_id == "integrity:append-only-violation" and f.file == "db/migrations/V1__init.sql"
        for f in res_dirty.findings
    )


def test_b3_file_size_ratchet_opt_in_levels_merge_base_and_rename(tmp_path: Path) -> None:
    # 1. Opt-in default: enabled omitted -> NEVER fires
    repo_off = init_git_repo(tmp_path / "b3-off")
    write_text(repo_off, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo_off,
        ".veriloop/arch/architecture.yaml",
        "version: 1\nscope_guard:\n  file_size_ratchet:\n    max_new_file_lines: 5\n",
    )
    git(repo_off, "add", "-A")
    git(repo_off, "commit", "-m", "chore: base")
    write_text(repo_off, "src/big.py", "\n".join(f"x_{i} = {i}" for i in range(20)) + "\n")
    changes_off = collect_changes(repo_off, "main")
    policy_off = load_policy(repo_off, base_ref="main", changed_paths={c.path for c in changes_off})
    res_off = run_gate3(repo_off, policy_off, changes_off, base_ref="main")
    assert not any(f.rule_id.startswith("scope:new-file") or f.rule_id.startswith("scope:oversized") for f in res_off.findings)

    # 2. Enabled with level=ERROR: new oversized, shrunk oversized, grown oversized, renamed grown, and untouched
    repo = init_git_repo(tmp_path / "b3-on")
    write_text(repo, ".veriloop/profile.yaml", "version: 1\ntier: standard\n")
    write_text(
        repo,
        ".veriloop/arch/architecture.yaml",
        """version: 1
scope_guard:
  file_size_ratchet:
    enabled: true
    level: "ERROR"
    max_new_file_lines: 10
    forbid_oversized_growth: true
    include_globs: ["src/**"]
    exclude_globs: ["src/generated/**"]
""",
    )
    write_text(repo, "src/untouched_huge.py", "\n".join(f"u_{i} = {i}" for i in range(25)) + "\n")
    write_text(repo, "src/shrink_me.py", "\n".join(f"s_{i} = {i}" for i in range(15)) + "\n")
    write_text(repo, "src/grow_me.py", "\n".join(f"g_{i} = {i}" for i in range(15)) + "\n")
    write_text(repo, "src/rename_old.py", "\n".join(f"r_{i} = {i}" for i in range(15)) + "\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: base")

    git(repo, "checkout", "-b", "feat/ratchet")
    write_text(repo, "src/new_huge.py", "\n".join(f"n_{i} = {i}" for i in range(12)) + "\n")
    write_text(repo, "src/generated/ok_huge.py", "\n".join(f"gen_{i} = {i}" for i in range(30)) + "\n")
    write_text(repo, "src/shrink_me.py", "\n".join(f"s_{i} = {i}" for i in range(14)) + "\n")
    write_text(repo, "src/grow_me.py", "\n".join(f"g_{i} = {i}" for i in range(16)) + "\n")
    git(repo, "mv", "src/rename_old.py", "src/rename_new.py")
    write_text(repo, "src/rename_new.py", "\n".join(f"r_{i} = {i}" for i in range(17)) + "\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "feat: ratchet changes")

    # Advance main independently to ensure merge-base comparison does not false-blame branch
    git(repo, "checkout", "main")
    write_text(repo, "src/shrink_me.py", "\n".join(f"s_{i} = {i}" for i in range(12)) + "\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: main shrank shrink_me")
    git(repo, "checkout", "feat/ratchet")

    changes = collect_changes(repo, "main")
    policy = load_policy(repo, base_ref="main", changed_paths={c.path for c in changes})
    res = run_gate3(repo, policy, changes, base_ref="main")
    assert res.status == "fail"
    hits = {(f.file, f.rule_id, f.level) for f in res.findings}
    assert ("src/new_huge.py", "scope:new-file-too-large", "ERROR") in hits
    assert ("src/grow_me.py", "scope:oversized-file-grew", "ERROR") in hits
    assert ("src/rename_new.py", "scope:oversized-file-grew", "ERROR") in hits
    # Untouched, excluded, and shrunk relative to merge-base (15 -> 14) must NOT trigger!
    assert not any(f.file == "src/untouched_huge.py" for f in res.findings)
    assert not any(f.file == "src/generated/ok_huge.py" for f in res.findings)
    assert not any(f.file == "src/shrink_me.py" for f in res.findings)

    # 3. level: WARNING config validation & non-blocking behavior
    warns = validate_architecture_dict(
        {
            "version": 1,
            "scope_guard": {
                "file_size_ratchet": {"enabled": True, "level": "WARNING", "max_new_file_lines": 500}
            },
        }
    )
    assert warns == []
    bad_warns = validate_architecture_dict(
        {"version": 1, "scope_guard": {"file_size_ratchet": {"enabled": True, "level": "CRITICAL"}}}
    )
    assert any("file_size_ratchet.level" in w for w in bad_warns)


def test_b4_match_glob_brace_alternation() -> None:
    from veriloop.config import match_glob

    assert match_glob("frontend/src/App.vue", "frontend/src/**/*.{vue,js,ts}")
    assert match_glob("frontend/src/composables/useVideo.js", "frontend/src/**/*.{vue,js,ts}")
    assert not match_glob("frontend/src/styles/app.css", "frontend/src/**/*.{vue,js,ts}")

    assert match_glob("render-worker-node/server.mjs", "render-worker-node/*.{mjs,js,ts}")
    assert not match_glob("render-worker-node/core/runner.mjs", "render-worker-node/*.{mjs,js,ts}")

    # Nested brace groups
    assert match_glob("apps/web/src/a.tsx", "{apps/{web,admin}/src/**,lib/*.{ts,tsx}}")
    assert match_glob("lib/util.ts", "{apps/{web,admin}/src/**,lib/*.{ts,tsx}}")
    assert not match_glob("apps/mobile/src/a.tsx", "{apps/{web,admin}/src/**,lib/*.{ts,tsx}}")

    # Literal route params without comma & unclosed braces stay literal
    assert match_glob("routes/{id}.ts", "routes/{id}.ts")
    assert not match_glob("routes/123.ts", "routes/{id}.ts")
    assert match_glob("weird/{a,b.ts", "weird/{a,b.ts")

