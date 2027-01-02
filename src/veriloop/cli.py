"""Unified command-line interface for veriloop."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from veriloop import __version__


def _cmd_init(args: argparse.Namespace) -> int:
    from veriloop.init_cmd import init_project

    res = init_project(
        Path(args.path),
        tier=args.tier,
        with_claude=args.with_claude,
        with_hook=args.with_hook,
        with_ci=args.with_ci,
        force=args.force,
    )
    print(f"veriloop init (tier={res.tier}) at {res.repo_root}")
    print(f"Detected stacks: {', '.join(res.detected_stacks) if res.detected_stacks else 'none'}")
    if res.created:
        print("Created:")
        for p in res.created:
            print(f"  + {p}")
    if res.updated:
        print("Updated:")
        for p in res.updated:
            print(f"  ~ {p}")
        if ".veriloop/profile.yaml" in res.updated:
            print(
                "Note [SEC-1]: .veriloop/profile.yaml is a protected policy file; "
                "commit tier/policy changes with `[guardrail-update]`."
            )
    if res.skipped:
        print(f"Preserved existing ({len(res.skipped)}): {', '.join(res.skipped)}")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    from veriloop.gates.runner import run_check

    mode = "full" if args.full else "fast"
    report = run_check(
        Path(args.path) if args.path else None,
        mode=mode,
        base=args.base,
        strict=args.strict,
        test_cmd=args.test_cmd,
        test_timeout=args.test_timeout,
        sarif_path=Path(args.sarif) if args.sarif else None,
        json_path=Path(args.json) if args.json else None,
    )
    print(report.format_terminal())
    return report.exit_code


def _cmd_doctor(args: argparse.Namespace) -> int:
    from veriloop.gates.doctor import run_doctor

    report = run_doctor(
        Path(args.path) if args.path else None,
        strict=args.strict,
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(report.format_terminal())
    return report.exit_code


def _cmd_bundle(args: argparse.Namespace) -> int:
    from veriloop.review.bundler import build_audit_bundle, build_bundle

    if args.audit:
        bundle, written, shards = build_audit_bundle(
            Path(args.path) if args.path else None,
            list(args.audit),
            base=args.base,
            spec_path=Path(args.spec) if args.spec else None,
            max_shard_files=args.max_shard_files,
            max_shard_chars=args.max_shard_chars,
            include_tests=args.include_tests,
            split_roles=args.split_roles,
            out_path=Path(args.out) if args.out else None,
        )
        print(f"Audit bundle written to: {written}")
        print(
            f"Mode: audit | Policy: {bundle['policy']['policy_source']} | "
            f"Files: {len(bundle['audit_files'])} | Shards: {len(shards)} | "
            f"Cross-layer peers: {len(bundle['cross_layer_peer_files'])}"
        )
        return 0

    bundle, written = build_bundle(
        Path(args.path) if args.path else None,
        base=args.base,
        spec_path=Path(args.spec) if args.spec else None,
        incremental=args.incremental,
        split_roles=args.split_roles,
        out_path=Path(args.out) if args.out else None,
    )
    print(f"Bundle written to: {written}")
    print(
        f"Mode: {bundle['review_mode']} | Policy: {bundle['policy']['policy_source']} | "
        f"Changed: {len(bundle['changed_files'])} | Quick-eligible: {bundle['quick_mode_eligible']} | "
        f"Cross-layer peers: {len(bundle['cross_layer_peer_files'])}"
    )
    if bundle.get("role_bundles"):
        total_slices = sum(len(v) for v in bundle["role_bundles"].values())
        bundles_display = (
            (Path(written).parent / "bundles").as_posix()
            if args.out
            else ".veriloop/reports/bundles"
        )
        print(f"Role slices written: {total_slices} file(s) under {bundles_display}/")
    if bundle["policy"]["policy_modified_in_diff"]:
        pol_src = str(bundle["policy"].get("policy_source") or "")
        if "first-init" in pol_src:
            print(
                "NOTE [SEC-1]: Policy file added/modified in current diff; base ref has no .veriloop/ "
                "policy yet, so bundle loaded working-tree policy in first-init mode. "
                "SEC-1 enforcement against base will activate once merged."
            )
        elif pol_src.startswith("working_tree"):
            print(
                f"WARNING [SEC-1]: Policy file modified in current diff; bundle loaded working-tree policy ({pol_src})."
            )
        else:
            print(
                "WARNING [SEC-1]: Policy file modified in current diff; bundle loaded base policy."
            )
    return 0


def _cmd_synthesize(args: argparse.Namespace) -> int:
    from veriloop.review.synthesizer import prefilter_candidates, render_report

    input_paths = [Path(p) for p in args.inputs]
    repo = Path(args.path) if args.path else None
    bundle_p = Path(args.bundle) if args.bundle else None

    if args.stage == "prefilter":
        out_path = Path(args.out) if args.out else None
        payload, written = prefilter_candidates(
            repo, input_paths, base=args.base, out_path=out_path, bundle_path=bundle_p
        )
        stats = payload["stats"]
        print(
            f"Prefilter complete | policy={payload['policy_source']} | "
            f"raw={stats['raw_input_count']} -> surviving={stats['surviving_candidates']} "
            f"(invalid_loc={stats['invalid_location_count']}, deduped={stats['deduped_merged_count']}, "
            f"policy_filtered={stats['policy_filtered_count']})"
        )
        if stats.get("schema_warning_files"):
            print(
                f"WARNING [SCHEMA]: 100% invalid_location drop in "
                f"{', '.join(stats['schema_warning_files'])} — verify candidate JSON uses `file` and 1-based `start_line`."
            )
        if payload.get("judge_bundle_path"):
            print(f"Judge bundle: {payload['judge_bundle_path']}")
        if written:
            print(f"Written: {written}")
        return 0

    report = render_report(
        repo,
        input_paths,
        base=args.base,
        md_path=Path(args.md) if args.md else None,
        sarif_path=Path(args.sarif) if args.sarif else None,
        out_json_path=Path(args.out) if args.out else None,
        update_state=not args.no_state_update,
        review_mode=args.mode,
        bundle_path=bundle_p,
        prefiltered_path=Path(args.prefiltered) if args.prefiltered else None,
    )
    cov = report["coverage"]
    print(
        f"Synthesis rendered | mode={report['review_mode']} | risk={report['risk_level']} | "
        f"policy={cov['policy_source']} | inline={cov['inline_count']} | "
        f"collapsible={cov['collapsible_count']} | falsified={cov['falsified_count']} | "
        f"policy_filtered={cov['policy_filtered_count']}"
    )
    if cov.get("schema_warning_files"):
        print(
            f"WARNING [SCHEMA]: 100% invalid_location drop in "
            f"{', '.join(cov['schema_warning_files'])} — verify candidate JSON uses `file` and 1-based `start_line`."
        )
    return 0


def _cmd_state(args: argparse.Namespace) -> int:
    from veriloop.config import load_policy
    from veriloop.git_utils import find_repo_root
    from veriloop.review.incremental import load_review_state, record_fix_attempt, reset_review_state

    root = find_repo_root(Path(args.path) if args.path else None)
    policy = load_policy(root, base_ref=None)
    max_retries = policy.profile_cfg.loop.max_auto_fix_retries
    if args.reset:
        state = reset_review_state(root, max_retries=max_retries)
        print(json.dumps(state, indent=2, ensure_ascii=False))
        return 0
    if args.record_fix_attempt:
        attempts, tripped = record_fix_attempt(root, max_retries=max_retries)
        print(f"auto_fix_retries={attempts} circuit_breaker_tripped={tripped}")
        return 2 if tripped else 0
    state = load_review_state(root, max_retries=max_retries)
    print(json.dumps(state, indent=2, ensure_ascii=False))
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    from veriloop.review.cross_model import run_cross_model_review

    report = run_cross_model_review(
        Path(args.path) if args.path else None,
        Path(args.bundle),
        reviewer_cmd=args.reviewer_cmd,
        falsifier_cmd=args.falsifier_cmd,
        base=args.base,
        md_path=Path(args.md) if args.md else None,
        sarif_path=Path(args.sarif) if args.sarif else None,
        out_json_path=Path(args.out) if args.out else None,
    )
    cov = report["coverage"]
    print(
        f"Cross-model review complete | risk={report['risk_level']} | policy={cov['policy_source']} | "
        f"inline={cov['inline_count']} | collapsible={cov['collapsible_count']} | "
        f"falsified={cov['falsified_count']} | policy_filtered={cov['policy_filtered_count']}"
    )
    return 0


def _cmd_pr_comment(args: argparse.Namespace) -> int:
    from veriloop.review.pr_commenter import publish_pr_review

    result = publish_pr_review(
        Path(args.path) if args.path else None,
        args.pr,
        Path(args.report),
        base=args.base,
        mode=args.mode,
        dry_run=args.dry_run,
    )
    if args.dry_run:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(f"Published PR #{args.pr} review ({result.get('html_url') or result.get('status', 'ok')})")
    return 0


def _cmd_rules_check(args: argparse.Namespace) -> int:
    from veriloop.config import load_policy
    from veriloop.gates.pattern_engine import run_pattern_engine
    from veriloop.git_utils import find_repo_root, list_tracked_and_untracked_files, to_posix

    root = find_repo_root(Path(args.path) if args.path else None)
    policy = load_policy(root, base_ref=None)
    all_files = list_tracked_and_untracked_files(root)

    target_files: list[str]
    if args.paths:
        selected: set[str] = set()
        for raw_p in args.paths:
            candidate = Path(raw_p)
            full = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
            try:
                rel = to_posix(full.relative_to(root.resolve()))
            except ValueError:
                rel = to_posix(raw_p)
            if full.is_file():
                selected.add(rel)
            elif full.is_dir():
                prefix = f"{rel}/" if rel and rel != "." else ""
                for f in all_files:
                    if not prefix or f.startswith(prefix):
                        selected.add(f)
            else:
                selected.add(rel)
        target_files = sorted(selected)
    else:
        target_files = all_files

    findings, meta, warnings = run_pattern_engine(
        root,
        policy,
        [],
        mode="full",
        all_files=all_files,
        use_working_tree=True,
        explicit_paths=target_files,
    )
    print(
        f"veriloop rules-check (read-only preview) | files={len(target_files)} | "
        f"rule_files={len(meta['pattern_rule_files'])} | rules={meta['pattern_rule_count']}"
    )
    relaxed = [str(rid) for rid in (meta.get("scope_relaxed_rule_ids") or []) if str(rid)]
    if relaxed:
        preview_ids = ", ".join(relaxed[:10])
        suffix = f" (+{len(relaxed) - 10} more)" if len(relaxed) > 10 else ""
        print(
            f"NOTE [PREVIEW]: {len(relaxed)} rule(s) with `scope: added_lines` were previewed across "
            f"full files ({preview_ids}{suffix}); `veriloop check --fast/--full` only checks newly "
            "added diff lines for these rules."
        )
    for w in warnings:
        print(f"WARNING [CONFIG]: {w}")
    for f in findings:
        print(f"  - [{f.level}] {f.rule_id} @ {f.file}:{f.line}")
        print(f"      {f.message}")
    errors = sum(1 for f in findings if f.level == "ERROR")
    warns = sum(1 for f in findings if f.level == "WARNING")
    print(
        f"Preview result: {errors} error(s), {warns} warning(s), {len(warnings)} config warning(s) "
        "(read-only; no guardrail report written)."
    )
    return 1 if (errors > 0 or warnings) else 0


def _cmd_hook(args: argparse.Namespace) -> int:
    from veriloop.hooks_cmd import run_hook

    return run_hook(args.event)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="veriloop",
        description="Engineering quality closed-loop for AI-agent driven development.",
    )
    parser.add_argument("--version", action="version", version=f"veriloop {__version__}")
    sub = parser.add_subparsers(dest="command")

    # init
    p_init = sub.add_parser("init", help="Initialize or upgrade .veriloop configuration.")
    p_init.add_argument(
        "--tier",
        choices=("lite", "standard", "team"),
        default=None,
        help="Target tier (defaults to existing profile tier, or 'lite' on fresh init).",
    )
    p_init.add_argument("--with-claude", action="store_true", help="Generate CLAUDE.md pointer.")
    p_init.add_argument(
        "--with-hook",
        action="store_true",
        help="Install or refresh veriloop-managed .git/hooks/pre-push.",
    )
    p_init.add_argument("--with-ci", action="store_true", help="Generate GitHub Actions workflow.")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing scaffold files.")
    p_init.add_argument("--path", default=".", help="Target project root directory.")
    p_init.set_defaults(func=_cmd_init)

    # check
    p_check = sub.add_parser("check", help="Run deterministic guardrail gates.")
    mode_grp = p_check.add_mutually_exclusive_group()
    mode_grp.add_argument("--fast", action="store_true", help="Fast incremental mode (default).")
    mode_grp.add_argument("--full", action="store_true", help="Full repository scan mode.")
    p_check.add_argument("--base", default=None, help="Base Git ref (e.g. main, origin/main).")
    p_check.add_argument(
        "--strict",
        action="store_true",
        help="Upgrade Gate 6 doc-hygiene & sync_docs warnings to blocking ERRORs.",
    )
    p_check.add_argument("--test-cmd", default=None, help="Optional test suite command to record.")
    p_check.add_argument(
        "--test-timeout",
        type=int,
        default=None,
        help="Timeout in seconds for --test-cmd (defaults to VERILOOP_TEST_TIMEOUT or 600s).",
    )
    p_check.add_argument("--sarif", default=None, help="Output SARIF 2.1.0 path.")
    p_check.add_argument("--json", default=None, help="Additional JSON report path.")
    p_check.add_argument("--path", default=None, help="Repository path (defaults to cwd).")
    p_check.set_defaults(func=_cmd_check)

    # bundle
    p_bundle = sub.add_parser("bundle", help="Pack isolated review context bundle.")
    p_bundle.add_argument("--base", default=None, help="Base Git ref.")
    p_bundle.add_argument("--spec", default=None, help="Optional requirement/spec markdown file.")
    p_bundle.add_argument("--incremental", action="store_true", help="Review only changes since last_reviewed_sha.")
    p_bundle.add_argument(
        "--split-roles",
        action="store_true",
        help="Write lean per-role JSON slices under <out-dir>/bundles/ (default: .veriloop/reports/bundles/).",
    )
    p_bundle.add_argument(
        "--audit",
        nargs="+",
        default=None,
        help="Full-module audit mode targeting one or more repo paths (generates balanced shards).",
    )
    p_bundle.add_argument(
        "--max-shard-files",
        type=int,
        default=6,
        help="Maximum source files per audit shard (default: 6).",
    )
    p_bundle.add_argument(
        "--max-shard-chars",
        type=int,
        default=60000,
        help="Maximum character budget per audit shard (default: 60000).",
    )
    p_bundle.add_argument(
        "--include-tests",
        action="store_true",
        help="Include test files when scanning directories in --audit mode.",
    )
    p_bundle.add_argument("--out", default=None, help="Output JSON bundle path.")
    p_bundle.add_argument("--path", default=None, help="Repository path.")
    p_bundle.set_defaults(func=_cmd_bundle)

    # synthesize
    p_syn = sub.add_parser("synthesize", help="Two-stage deterministic review synthesizer.")
    p_syn.add_argument("--stage", choices=("prefilter", "render"), required=True)
    p_syn.add_argument("--inputs", nargs="+", required=True, help="JSON files or directories of findings.")
    p_syn.add_argument("--base", default=None, help="Base Git ref for SEC-1 dismissed filtering.")
    p_syn.add_argument(
        "--bundle",
        default=None,
        help="Optional review-bundle.json path (emits lean aicr-judge.json in prefilter; supplies trusted review_mode in render).",
    )
    p_syn.add_argument(
        "--prefiltered",
        default=None,
        help="Optional Stage 2 prefiltered-candidates.json path for Stage 4 completeness verification.",
    )
    p_syn.add_argument(
        "--mode",
        choices=("diff", "audit"),
        default=None,
        help="Explicit review mode for render stage (overrides bundle review_mode; audit skips state update & uses audit_max_findings).",
    )
    p_syn.add_argument("--md", default=None, help="Output Markdown report path (render stage).")
    p_syn.add_argument("--sarif", default=None, help="Output SARIF 2.1.0 path (render stage).")
    p_syn.add_argument("--out", default=None, help="Output JSON path.")
    p_syn.add_argument("--no-state-update", action="store_true", help="Skip updating review-state.json.")
    p_syn.add_argument("--path", default=None, help="Repository path.")
    p_syn.set_defaults(func=_cmd_synthesize)

    # state
    p_state = sub.add_parser("state", help="Inspect or manage review-state.json (LOOP-6).")
    p_state.add_argument("--show", action="store_true", help="Print review-state.json (default).")
    p_state.add_argument("--reset", action="store_true", help="Reset review-state.json.")
    p_state.add_argument("--record-fix-attempt", action="store_true", help="Increment auto-fix retry counter.")
    p_state.add_argument("--path", default=None, help="Repository path.")
    p_state.set_defaults(func=_cmd_state)

    # review (cross-model CLI mode)
    p_rev = sub.add_parser("review", help="Run isolated cross-model CLI review from a bundle.")
    p_rev.add_argument("--bundle", required=True, help="Path to review-bundle.json.")
    p_rev.add_argument("--reviewer-cmd", default=None, help="External read-only CLI command (stdin->stdout JSON).")
    p_rev.add_argument("--falsifier-cmd", default=None, help="Optional dedicated falsifier CLI command.")
    p_rev.add_argument("--base", default=None, help="Base Git ref.")
    p_rev.add_argument("--md", default=None, help="Output Markdown report path.")
    p_rev.add_argument("--sarif", default=None, help="Output SARIF 2.1.0 path.")
    p_rev.add_argument("--out", default=None, help="Output JSON report path.")
    p_rev.add_argument("--path", default=None, help="Repository path.")
    p_rev.set_defaults(func=_cmd_review)

    # pr-comment
    p_pr = sub.add_parser("pr-comment", help="Publish idempotent GitHub PR inline comments (anti-422).")
    p_pr.add_argument("--pr", type=int, required=True, help="Pull Request number.")
    p_pr.add_argument("--report", required=True, help="Path to synthesized aicr-latest.json.")
    p_pr.add_argument("--base", default=None, help="Base Git ref for diff-hunk validation.")
    p_pr.add_argument("--mode", choices=("comment", "request-changes"), default="comment")
    p_pr.add_argument("--dry-run", action="store_true", help="Print GitHub API payload without publishing.")
    p_pr.add_argument("--path", default=None, help="Repository path.")
    p_pr.set_defaults(func=_cmd_pr_comment)

    # rules-check (read-only local preview for working-tree pattern rules)
    p_rc = sub.add_parser(
        "rules-check",
        help="Validate working-tree pattern rules and preview matches (read-only; never writes reports).",
    )
    p_rc.add_argument(
        "--paths",
        nargs="+",
        default=None,
        help="Optional repo-relative files or directories to scan (defaults to all repository files).",
    )
    p_rc.add_argument("--path", default=None, help="Repository path (defaults to cwd).")
    p_rc.set_defaults(func=_cmd_rules_check)

    # doctor
    p_doc = sub.add_parser(
        "doctor",
        help="Deterministic self-check for dead config/rule/doc paths, stale rule anchors, and AGENTS.md budget.",
    )
    p_doc.add_argument(
        "--strict",
        action="store_true",
        help="Fail with exit code 1 on warnings in addition to errors.",
    )
    p_doc.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    p_doc.add_argument("--path", default=None, help="Repository path (defaults to cwd).")
    p_doc.set_defaults(func=_cmd_doctor)

    # hook
    p_hook = sub.add_parser("hook", help="Antigravity lifecycle hook handler (fast stdlib path).")
    p_hook.add_argument("event", choices=("session-start", "pre-tool-use"))
    p_hook.set_defaults(func=_cmd_hook)

    return parser


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main(argv: Sequence[str] | None = None) -> int:
    # Fast-path bypass before constructing full parser for ultra-fast hook execution (<100ms)
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if len(raw_args) == 2 and raw_args[0] == "hook" and raw_args[1] in ("session-start", "pre-tool-use"):
        from veriloop.hooks_cmd import run_hook

        return run_hook(raw_args[1])

    _ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(raw_args)
    if hasattr(args, "func"):
        try:
            return int(args.func(args))
        except ValueError as exc:
            from veriloop.git_utils import BaseRefNotFoundError

            if isinstance(exc, BaseRefNotFoundError):
                print(f"Error: {exc}", file=sys.stderr)
                return 2
            raise
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
