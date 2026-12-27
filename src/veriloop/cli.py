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
        test_cmd=args.test_cmd,
        test_timeout=args.test_timeout,
        sarif_path=Path(args.sarif) if args.sarif else None,
        json_path=Path(args.json) if args.json else None,
    )
    print(report.format_terminal())
    return report.exit_code


def _cmd_bundle(args: argparse.Namespace) -> int:
    from veriloop.review.bundler import build_bundle

    bundle, written = build_bundle(
        Path(args.path) if args.path else None,
        base=args.base,
        spec_path=Path(args.spec) if args.spec else None,
        incremental=args.incremental,
        out_path=Path(args.out) if args.out else None,
    )
    print(f"Bundle written to: {written}")
    print(
        f"Mode: {bundle['review_mode']} | Policy: {bundle['policy']['policy_source']} | "
        f"Changed: {len(bundle['changed_files'])} | Quick-eligible: {bundle['quick_mode_eligible']} | "
        f"Cross-layer peers: {len(bundle['cross_layer_peer_files'])}"
    )
    if bundle["policy"]["policy_modified_in_diff"]:
        print(
            "WARNING [SEC-1]: Policy file modified in current diff; bundle loaded base policy."
        )
    return 0


def _cmd_synthesize(args: argparse.Namespace) -> int:
    from veriloop.review.synthesizer import prefilter_candidates, render_report

    input_paths = [Path(p) for p in args.inputs]
    repo = Path(args.path) if args.path else None

    if args.stage == "prefilter":
        out_path = Path(args.out) if args.out else None
        payload, written = prefilter_candidates(repo, input_paths, base=args.base, out_path=out_path)
        stats = payload["stats"]
        print(
            f"Prefilter complete | policy={payload['policy_source']} | "
            f"raw={stats['raw_input_count']} -> surviving={stats['surviving_candidates']} "
            f"(invalid_loc={stats['invalid_location_count']}, deduped={stats['deduped_merged_count']}, "
            f"policy_filtered={stats['policy_filtered_count']})"
        )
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
    )
    cov = report["coverage"]
    print(
        f"Synthesis rendered | risk={report['risk_level']} | policy={cov['policy_source']} | "
        f"inline={cov['inline_count']} | collapsible={cov['collapsible_count']} | "
        f"falsified={cov['falsified_count']} | policy_filtered={cov['policy_filtered_count']}"
    )
    return 0


def _cmd_state(args: argparse.Namespace) -> int:
    from veriloop.git_utils import find_repo_root
    from veriloop.review.incremental import load_review_state, record_fix_attempt, reset_review_state

    root = find_repo_root(Path(args.path) if args.path else None)
    if args.reset:
        state = reset_review_state(root)
        print(json.dumps(state, indent=2, ensure_ascii=False))
        return 0
    if args.record_fix_attempt:
        attempts, tripped = record_fix_attempt(root)
        print(f"auto_fix_retries={attempts} circuit_breaker_tripped={tripped}")
        return 2 if tripped else 0
    state = load_review_state(root)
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
    p_init.add_argument("--tier", choices=("lite", "standard", "team"), default="lite")
    p_init.add_argument("--with-claude", action="store_true", help="Generate CLAUDE.md pointer.")
    p_init.add_argument("--with-hook", action="store_true", help="Install .git/hooks/pre-push.")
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
    p_bundle.add_argument("--out", default=None, help="Output JSON bundle path.")
    p_bundle.add_argument("--path", default=None, help="Repository path.")
    p_bundle.set_defaults(func=_cmd_bundle)

    # synthesize
    p_syn = sub.add_parser("synthesize", help="Two-stage deterministic review synthesizer.")
    p_syn.add_argument("--stage", choices=("prefilter", "render"), required=True)
    p_syn.add_argument("--inputs", nargs="+", required=True, help="JSON files or directories of findings.")
    p_syn.add_argument("--base", default=None, help="Base Git ref for SEC-1 dismissed filtering.")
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
