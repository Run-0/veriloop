"""Project initialization and non-destructive tier upgrade (`veriloop init`)."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from string import Template

import yaml

from veriloop.config import CONFIG_DIR, PROFILE_REL_PATH, REPORTS_DIR_REL
from veriloop.git_utils import list_top_level_dirs, list_tracked_and_untracked_files, resolve_base_ref

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
VALID_TIERS = ("lite", "standard", "team")
MANAGED_PRE_PUSH_MARKER = "# Installed by veriloop init --with-hook"


@dataclass
class InitResult:
    repo_root: Path
    tier: str
    detected_stacks: list[str]
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def detect_stacks(repo_root: Path, files: list[str] | None = None) -> list[str]:
    """Detect language stacks present in a repository from manifests and file extensions."""
    rel_files = files if files is not None else list_tracked_and_untracked_files(repo_root)
    names = {Path(f).name for f in rel_files}
    exts = {Path(f).suffix.lower() for f in rel_files}

    stacks: list[str] = []
    if (
        "pyproject.toml" in names
        or "setup.py" in names
        or any(n.startswith("requirements") and n.endswith(".txt") for n in names)
        or ".py" in exts
    ):
        stacks.append("python")
    if "tsconfig.json" in names or ".ts" in exts or ".tsx" in exts:
        stacks.append("typescript")
    elif "package.json" in names or ".js" in exts or ".jsx" in exts:
        stacks.append("javascript")
    if "go.mod" in names or ".go" in exts:
        stacks.append("go")
    if "pom.xml" in names or any(n.startswith("build.gradle") for n in names) or ".java" in exts:
        stacks.append("java")
    if ".kt" in exts or ".kts" in exts:
        stacks.append("kotlin")
    if "Cargo.toml" in names or ".rs" in exts:
        stacks.append("rust")
    return stacks


def _suggest_test_cmd(stacks: list[str]) -> str:
    if "python" in stacks:
        return "pytest -v"
    if "typescript" in stacks or "javascript" in stacks:
        return "npm test"
    if "go" in stacks:
        return "go test ./..."
    if "rust" in stacks:
        return "cargo test"
    if "java" in stacks or "kotlin" in stacks:
        return "./gradlew test"
    return "<your-test-command>"


def _render_template(name: str, mapping: dict[str, str]) -> str:
    raw = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
    return Template(raw).safe_substitute(mapping)


def _write_if_missing(
    repo_root: Path,
    rel_path: str,
    content: str,
    result: InitResult,
    *,
    force: bool = False,
) -> None:
    target = repo_root / rel_path
    if target.exists() and not force:
        result.skipped.append(rel_path)
        return
    existed = target.exists()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")
    if existed:
        result.updated.append(rel_path)
    else:
        result.created.append(rel_path)


def _ensure_gitignore_entry(repo_root: Path, result: InitResult) -> None:
    entry = f"{REPORTS_DIR_REL}/"
    gitignore = repo_root / ".gitignore"
    if gitignore.is_file():
        text = gitignore.read_text(encoding="utf-8", errors="replace")
        existing_lines = {line.strip() for line in text.splitlines()}
        if entry in existing_lines or REPORTS_DIR_REL in existing_lines:
            return
        sep = "" if (not text or text.endswith("\n")) else "\n"
        gitignore.write_text(f"{text}{sep}\n# veriloop runtime reports\n{entry}\n", encoding="utf-8", newline="\n")
        result.updated.append(".gitignore")
    else:
        gitignore.write_text(f"# veriloop runtime reports\n{entry}\n", encoding="utf-8", newline="\n")
        result.created.append(".gitignore")


def _upgrade_profile_tier(
    repo_root: Path,
    tier: str,
    base_branch: str,
    result: InitResult,
    *,
    force: bool = False,
) -> None:
    profile_path = repo_root / PROFILE_REL_PATH
    if not profile_path.exists() or force:
        content = _render_template(
            "profile.yaml.tpl",
            {"tier": tier, "base_branch": base_branch},
        )
        _write_if_missing(repo_root, PROFILE_REL_PATH, content, result, force=force)
        return

    # Non-destructive in-place tier upgrade: preserve user review/loop/team customizations.
    text = profile_path.read_text(encoding="utf-8", errors="replace")
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        result.skipped.append(PROFILE_REL_PATH)
        return
    if str(data.get("tier", "lite")).lower() != tier:
        data["tier"] = tier
        if tier == "team" and "team" not in data:
            data["team"] = {
                "codeowners_path": ".github/CODEOWNERS",
                "require_pr_for_rule_changes": True,
            }
        profile_path.write_text(
            yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
            newline="\n",
        )
        result.updated.append(PROFILE_REL_PATH)
    else:
        result.skipped.append(PROFILE_REL_PATH)


def _read_existing_tier(repo_root: Path) -> str | None:
    profile_path = repo_root / PROFILE_REL_PATH
    if not profile_path.is_file():
        return None
    try:
        data = yaml.safe_load(profile_path.read_text(encoding="utf-8", errors="replace"))
    except yaml.YAMLError:
        return None
    if isinstance(data, dict):
        existing = str(data.get("tier") or "").lower().strip()
        if existing in VALID_TIERS:
            return existing
    return None


def _sync_pre_push_hook(
    repo_root: Path,
    result: InitResult,
    *,
    force: bool = False,
) -> None:
    hook_rel = ".git/hooks/pre-push"
    hook_path = repo_root / hook_rel
    rendered = _render_template("pre-push.hook.tpl", {})

    if not hook_path.exists() or force:
        _write_if_missing(repo_root, hook_rel, rendered, result, force=force)
    else:
        existing = hook_path.read_text(encoding="utf-8", errors="replace")
        header_lines = [line.strip() for line in existing.splitlines()[:5]]
        if MANAGED_PRE_PUSH_MARKER in header_lines:
            if existing.replace("\r\n", "\n") != rendered.replace("\r\n", "\n"):
                hook_path.write_text(rendered, encoding="utf-8", newline="\n")
                result.updated.append(hook_rel)
            else:
                result.skipped.append(hook_rel)
        else:
            result.skipped.append(hook_rel)

    if hook_path.is_file():
        try:
            mode = hook_path.stat().st_mode
            os.chmod(hook_path, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        except OSError:
            pass


def init_project(
    repo_root: Path,
    *,
    tier: str | None = None,
    with_claude: bool = False,
    with_hook: bool = False,
    with_ci: bool = False,
    force: bool = False,
) -> InitResult:
    """Initialize or non-destructively upgrade a project's veriloop configuration."""
    repo_root = repo_root.resolve()
    if tier is None:
        tier_norm = _read_existing_tier(repo_root) or "lite"
    else:
        tier_norm = tier.lower().strip()
        if tier_norm not in VALID_TIERS:
            raise ValueError(f"Unsupported tier '{tier}'. Expected one of: {', '.join(VALID_TIERS)}")

    files = list_tracked_and_untracked_files(repo_root)
    stacks = detect_stacks(repo_root, files)
    base_branch = resolve_base_ref(repo_root) or "main"
    # Normalize remote tracking default for config readability
    if base_branch.startswith("origin/"):
        base_branch = base_branch[len("origin/"):]

    result = InitResult(repo_root=repo_root, tier=tier_norm, detected_stacks=stacks)
    project_name = repo_root.name

    standard_index = (
        "- Architecture & Boundaries -> `.veriloop/arch/overview.md` & `.veriloop/arch/architecture.yaml`\n"
        "- Cross-Layer Contracts -> `.veriloop/rules/cross-layer-contracts.md`\n"
        "- Scoped Rules Index -> `.veriloop/rules/_index.yaml`\n"
        "- ADRs & Pitfalls -> `.veriloop/adr/` & `.veriloop/pitfalls/`"
        if tier_norm in ("standard", "team")
        else "- Upgrade anytime with `veriloop init --tier standard` to enable architecture & contract rules."
    )

    # 1. Common core (lite + standard + team): AGENTS.md, profile.yaml, dismissed.md, .gitignore
    agents_content = _render_template(
        "AGENTS.md.tpl",
        {
            "project_name": project_name,
            "test_cmd": _suggest_test_cmd(stacks),
            "standard_index_lines": standard_index,
        },
    )
    _write_if_missing(repo_root, "AGENTS.md", agents_content, result, force=force)
    _upgrade_profile_tier(repo_root, tier_norm, base_branch, result, force=force)
    _write_if_missing(
        repo_root,
        f"{CONFIG_DIR}/dismissed.md",
        _render_template("dismissed.md.tpl", {}),
        result,
        force=force,
    )
    _ensure_gitignore_entry(repo_root, result)

    # 2. Standard & Team tier additions (non-destructive upgrade from lite)
    if tier_norm in ("standard", "team"):
        top_dirs = sorted(list_top_level_dirs(repo_root, files) | {CONFIG_DIR, ".github"})
        stacks_bullets = "\n".join(f"- `{s}`" for s in stacks) if stacks else "- (add your stacks)"

        arch_content = _render_template(
            "architecture.yaml.tpl",
            {
                "project_name": project_name,
                "tier": tier_norm,
                "stacks_yaml": json.dumps(stacks),
                "top_dirs_yaml": json.dumps(top_dirs),
            },
        )
        _write_if_missing(repo_root, f"{CONFIG_DIR}/arch/architecture.yaml", arch_content, result, force=force)
        _write_if_missing(
            repo_root,
            f"{CONFIG_DIR}/arch/overview.md",
            _render_template("overview.md.tpl", {"project_name": project_name, "stacks_bullets": stacks_bullets}),
            result,
            force=force,
        )
        _write_if_missing(
            repo_root,
            f"{CONFIG_DIR}/rules/_index.yaml",
            _render_template("_index.yaml.tpl", {}),
            result,
            force=force,
        )
        _write_if_missing(
            repo_root,
            f"{CONFIG_DIR}/rules/cross-layer-contracts.md",
            _render_template("cross-layer-contracts.md.tpl", {}),
            result,
            force=force,
        )
        _write_if_missing(
            repo_root,
            f"{CONFIG_DIR}/adr/README.md",
            "# Architecture Decision Records (ADR)\n\nStore accepted architectural decisions as `ADR-0001-<slug>.md`.\n",
            result,
            force=force,
        )
        _write_if_missing(
            repo_root,
            f"{CONFIG_DIR}/pitfalls/README.md",
            "# Project Pitfalls\n\nRecord recurring bugs via `/evolve` as `PIT-0001-<slug>.md`.\n",
            result,
            force=force,
        )
        _write_if_missing(
            repo_root,
            f"{CONFIG_DIR}/semgrep/README.md",
            "# Promoted Semgrep Rules\n\nPlace project-specific deterministic Semgrep `.yaml` rules here.\n",
            result,
            force=force,
        )

    # 3. Team tier additions (CODEOWNERS slot)
    if tier_norm == "team":
        codeowners_content = (
            "# Veriloop Team CODEOWNERS\n"
            "# Assign owners to protect rule directories and core modules.\n"
            ".veriloop/ @your-org/architecture-owners\n"
            ".github/workflows/ @your-org/architecture-owners\n"
        )
        _write_if_missing(repo_root, ".github/CODEOWNERS", codeowners_content, result, force=force)

    # 4. Optional integrations
    if with_claude:
        _write_if_missing(
            repo_root,
            "CLAUDE.md",
            _render_template("CLAUDE.md.tpl", {}),
            result,
            force=force,
        )

    if with_ci:
        _write_if_missing(
            repo_root,
            ".github/workflows/veriloop.yml",
            _render_template("github-workflow.yml.tpl", {}),
            result,
            force=force,
        )

    if with_hook and (repo_root / ".git").is_dir():
        _sync_pre_push_hook(repo_root, result, force=force)

    return result
