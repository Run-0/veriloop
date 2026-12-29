"""Unit tests for glob matching, dismissed ledger, CODEOWNERS, and veriloop init tiers."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import yaml

from veriloop.config import (
    match_codeowners,
    match_glob,
    parse_codeowners,
    parse_dismissed_md,
)
from veriloop.init_cmd import detect_stacks, init_project
from tests.conftest import init_git_repo, write_text


def test_match_glob_handles_double_star_and_windows_slashes() -> None:
    assert match_glob("backend/dto/user.py", "backend/**/dto/**")
    assert match_glob("backend/v1/dto/user.py", "backend/**/dto/**")
    assert match_glob("001.sql", "**/*.sql")
    assert match_glob("db/migrations/001.sql", "**/*.sql")
    assert match_glob("backend\\domain\\badge.py", "backend/domain/**")
    assert not match_glob("backend/infra/db.py", "backend/domain/**")


def test_parse_dismissed_md_active_and_expired() -> None:
    md = """
# Dismissed
### DISM-0001 | Seed password
- **Scope**: `scripts/dev_seed.py`
- **Category**: `security/hardcoded-secret`
- **Reason**: Local docker only
- **Expires**: `2027-06-30`

### DISM-0002 | Old waiver
- **Scope**: `src/legacy/**`
- **Category**: `logic`
- **Reason**: Old bug
- **Expires**: `2020-01-01`
"""
    entries = parse_dismissed_md(md, today=dt.date(2026, 6, 1))
    assert len(entries) == 2
    assert not entries[0].expired
    assert entries[0].matches("scripts/dev_seed.py", category="security/hardcoded-secret")
    assert not entries[0].matches("src/app.py", category="security/hardcoded-secret")
    assert entries[1].expired
    assert not entries[1].matches("src/legacy/foo.py", category="logic")


def test_codeowners_last_rule_wins() -> None:
    rules = parse_codeowners(
        """
# comment
* @org/default
/backend/domain/ @org/domain-owners
*.sql @org/dba-team
"""
    )
    assert match_codeowners("README.md", rules) == ["@org/default"]
    assert match_codeowners("backend/domain/order.py", rules) == ["@org/domain-owners"]
    assert match_codeowners("db/migrations/001.sql", rules) == ["@org/dba-team"]


def test_init_lite_then_nondestructive_upgrade_to_standard_and_team(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "proj")
    write_text(repo, "pyproject.toml", '[project]\nname = "demo"\n')
    write_text(repo, "frontend/tsconfig.json", '{"compilerOptions": {}}\n')

    # 1. lite tier: minimal 3 config files + .gitignore
    lite_res = init_project(repo, tier="lite")
    assert lite_res.tier == "lite"
    assert set(lite_res.detected_stacks) >= {"python", "typescript"}
    assert (repo / "AGENTS.md").is_file()
    assert (repo / ".veriloop/profile.yaml").is_file()
    assert (repo / ".veriloop/dismissed.md").is_file()
    assert not (repo / ".veriloop/arch/architecture.yaml").exists()

    # User customizes AGENTS.md and dismissed.md
    write_text(repo, "AGENTS.md", "# My Custom Agent Map\n")
    write_text(repo, ".veriloop/dismissed.md", "# Custom ledger\n")

    # 2. In-place non-destructive upgrade to standard
    std_res = init_project(repo, tier="standard", with_claude=True, with_hook=True)
    assert std_res.tier == "standard"
    assert (repo / "AGENTS.md").read_text(encoding="utf-8") == "# My Custom Agent Map\n"
    assert (repo / ".veriloop/dismissed.md").read_text(encoding="utf-8") == "# Custom ledger\n"
    profile_data = yaml.safe_load((repo / ".veriloop/profile.yaml").read_text(encoding="utf-8"))
    assert profile_data["tier"] == "standard"
    assert (repo / ".veriloop/arch/architecture.yaml").is_file()
    assert (repo / ".veriloop/rules/_index.yaml").is_file()
    assert (repo / "CLAUDE.md").is_file()
    assert (repo / ".git/hooks/pre-push").is_file()

    # 3. Upgrade to team creates CODEOWNERS slot
    team_res = init_project(repo, tier="team")
    assert team_res.tier == "team"
    assert (repo / ".github/CODEOWNERS").is_file()
    assert detect_stacks(repo) == lite_res.detected_stacks


def test_init_with_hook_refreshes_managed_hook_and_preserves_existing_tier(tmp_path: Path) -> None:
    from veriloop.cli import main as cli_main

    repo = init_git_repo(tmp_path / "upgrade_hook")
    write_text(repo, "pyproject.toml", '[project]\nname = "demo"\n')

    # Initialize at standard tier and simulate an older v0.2.0 veriloop pre-push hook + comments in profile.yaml
    init_project(repo, tier="standard", with_hook=True)
    profile_path = repo / ".veriloop/profile.yaml"
    custom_profile = "# Keep my custom profile comment\n" + profile_path.read_text(encoding="utf-8")
    profile_path.write_text(custom_profile, encoding="utf-8", newline="\n")

    hook_path = repo / ".git/hooks/pre-push"
    old_hook = (
        "#!/usr/bin/env sh\n"
        "# Installed by veriloop init --with-hook\n"
        "veriloop check --fast\n"
    )
    hook_path.write_text(old_hook, encoding="utf-8", newline="\n")

    # Running `veriloop init --with-hook` without --tier must preserve standard tier + comments AND upgrade hook
    rc = cli_main(["init", "--with-hook", "--path", str(repo)])
    assert rc == 0
    assert profile_path.read_text(encoding="utf-8") == custom_profile
    upgraded_hook = hook_path.read_text(encoding="utf-8")
    assert "remote_sha" in upgraded_hook
    assert 'veriloop check --fast --base "$remote_sha"' in upgraded_hook

    # Running a second time is idempotent (hook reported in skipped, not updated)
    second_res = init_project(repo, with_hook=True)
    assert second_res.tier == "standard"
    assert ".git/hooks/pre-push" not in second_res.updated
    assert ".git/hooks/pre-push" in second_res.skipped

    # User-authored custom hooks without the veriloop marker are never overwritten unless --force
    custom_hook = "#!/usr/bin/env sh\n# Custom team hook\necho custom\n"
    hook_path.write_text(custom_hook, encoding="utf-8", newline="\n")
    custom_res = init_project(repo, with_hook=True)
    assert ".git/hooks/pre-push" in custom_res.skipped
    assert hook_path.read_text(encoding="utf-8") == custom_hook

    # --force explicitly overwrites custom hook when requested
    force_res = init_project(repo, with_hook=True, force=True)
    assert ".git/hooks/pre-push" in force_res.updated
    assert "remote_sha" in hook_path.read_text(encoding="utf-8")
