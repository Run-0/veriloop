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
