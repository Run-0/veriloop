"""Unified execution context resolver (`RunContext`, single entry point for base/diff/policy)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from veriloop.config import PolicyBundle, load_policy
from veriloop.git_utils import DiffFile, collect_changes, find_repo_root, resolve_base_ref


@dataclass(frozen=True)
class RunContext:
    """Immutable resolved execution context shared across gates and review workflows."""

    repo_root: Path
    base_ref: str | None
    changes: list[DiffFile]
    changed_paths: frozenset[str]
    policy: PolicyBundle

    @classmethod
    def resolve(
        cls,
        repo_root: Path | None = None,
        *,
        explicit_base: str | None = None,
        incremental_from: str | None = None,
        include_untracked: bool = True,
        collect_diff: bool = True,
    ) -> "RunContext":
        root = find_repo_root(repo_root)
        if explicit_base:
            resolved_base = resolve_base_ref(root, explicit_base=explicit_base)
        else:
            prelim = load_policy(root, base_ref=None)
            resolved_base = resolve_base_ref(
                root,
                explicit_base=None,
                configured_base=prelim.profile_cfg.base_branch,
            )

        changes = (
            collect_changes(
                root,
                resolved_base,
                incremental_from=incremental_from,
                include_untracked=include_untracked,
            )
            if collect_diff
            else []
        )
        changed_paths = frozenset(
            p for c in changes for p in (c.path, c.old_path) if p
        )
        policy = load_policy(root, base_ref=resolved_base, changed_paths=set(changed_paths))
        return cls(
            repo_root=root,
            base_ref=resolved_base,
            changes=changes,
            changed_paths=changed_paths,
            policy=policy,
        )
