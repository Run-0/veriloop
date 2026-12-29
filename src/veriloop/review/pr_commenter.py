"""Idempotent GitHub PR inline comment publisher with diff-hunk anti-422 fallback."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from veriloop.context import RunContext
from veriloop.git_utils import DiffFile, collect_changes, to_posix

REVIEW_MARKER = "<!-- veriloop-review-id -->"


def _format_inline_body(item: dict[str, Any]) -> str:
    sev = item.get("severity", "P2")
    conf = item.get("confidence", 0)
    title = item.get("title", "Finding")
    parts = [f"**[{sev} | {conf}%] {title}**"]
    if item.get("category"):
        parts.append(f"- **Category**: `{item['category']}`")
    if item.get("trigger_path"):
        parts.append(f"- **Trigger**: {item['trigger_path']}")
    if item.get("falsification_notes"):
        parts.append(f"- **Verification**: {item['falsification_notes']}")
    if item.get("suggested_fix"):
        parts.append(f"- **Suggested Fix**: {item['suggested_fix']}")
    if item.get("related_rule_id"):
        parts.append(f"- **Related Rule**: `{item['related_rule_id']}`")
    return "\n".join(parts)


def build_pr_review_payload(
    repo_root: Path,
    report: dict[str, Any],
    *,
    base_ref: str | None = None,
    mode: str = "comment",
    repo_slug: str | None = None,
    changes: list[DiffFile] | None = None,
) -> dict[str, Any]:
    """Build GitHub Pull Request Review payload with strict diff-hunk validation (anti-422)."""
    diff_files = changes if changes is not None else collect_changes(repo_root, base_ref, include_untracked=False)
    diff_by_path = {c.path: c for c in diff_files}

    in_diff_comments: list[dict[str, Any]] = []
    out_of_diff_findings: list[dict[str, Any]] = []

    for item in report.get("inline_comments", []) or []:
        rel = to_posix(str(item.get("file", "")))
        start_ln = int(item.get("start_line", 1))
        end_ln = int(item.get("end_line", start_ln))
        diff_file = diff_by_path.get(rel)

        target_line: int | None = None
        if diff_file and not diff_file.is_deleted:
            if diff_file.contains_new_line(end_ln):
                target_line = end_ln
            elif diff_file.contains_new_line(start_ln):
                target_line = start_ln

        if target_line is not None:
            comment: dict[str, Any] = {
                "path": rel,
                "line": target_line,
                "side": "RIGHT",
                "body": _format_inline_body(item),
            }
            if start_ln < target_line and diff_file and diff_file.contains_new_line(start_ln):
                comment["start_line"] = start_ln
                comment["start_side"] = "RIGHT"
            in_diff_comments.append(comment)
        else:
            out_of_diff_findings.append(item)

    cov = report.get("coverage") or {}
    head_sha = str(report.get("head_sha") or "HEAD")
    body_lines: list[str] = [
        REVIEW_MARKER,
        f"## Veriloop `aicr` Review Summary (Risk: **{report.get('risk_level', 'LOW')}**)",
        "",
        f"- **Policy Source**: `{cov.get('policy_source', 'unknown')}`",
        f"- **Inline Comments**: {len(in_diff_comments)} | **Out-of-Diff High-Priority**: {len(out_of_diff_findings)} | "
        f"**Manual Confirm**: {cov.get('collapsible_count', 0)}",
        f"- **Filtered**: {cov.get('falsified_count', 0)} falsified, {cov.get('policy_filtered_count', 0)} policy-dismissed, "
        f"{cov.get('invalid_location_count', 0)} invalid-location",
    ]
    if cov.get("policy_modified_in_diff"):
        policy_src = str(cov.get("policy_source") or "")
        if "first-init" in policy_src or "no-base" in policy_src:
            body_lines.append(
                f"- **SEC-1 Notice**: Policy file added/modified in current diff "
                f"(`{', '.join(cov['policy_modified_in_diff'])}`); base ref has no `.veriloop/` policy yet, "
                f"so working-tree policy was loaded (`{policy_src}`). Strict base-branch enforcement activates after merge."
            )
        elif "working_tree" in policy_src:
            body_lines.append(
                f"- **SEC-1 Notice**: Policy file modified in current diff "
                f"(`{', '.join(cov['policy_modified_in_diff'])}`); policy loaded from working tree (`{policy_src}`)."
            )
        else:
            body_lines.append(
                f"- **SEC-1 Alert**: Policy file modified in current diff (`{', '.join(cov['policy_modified_in_diff'])}`); "
                f"review executed against base branch policy (`{policy_src}`)."
            )

    # Collect unique CODEOWNERS mentions across inline & out-of-diff items
    owners: set[str] = set()
    for item in (report.get("inline_comments") or []) + (report.get("overflow_comments") or []):
        for o in item.get("owners") or []:
            owners.add(str(o))
    if owners:
        body_lines.append(f"- **CODEOWNERS**: {' '.join(sorted(owners))}")
    body_lines.append("")

    if out_of_diff_findings:
        body_lines.append("### Out-of-Diff High-Priority Findings")
        body_lines.append(
            "_These high-signal findings point to files/lines outside the PR diff hunk (such as unchanged peer "
            "contracts or callers) and are promoted here to avoid GitHub API 422 errors._"
        )
        body_lines.append("")
        server_url = (os.environ.get("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
        for item in out_of_diff_findings:
            rel = item["file"]
            ln = item["start_line"]
            loc_link = (
                f"[`{rel}:{ln}`]({server_url}/{repo_slug}/blob/{head_sha}/{rel}#L{ln})"
                if repo_slug
                else f"`{rel}:{ln}`"
            )
            body_lines.append(f"- **[{item['severity']} | {item['confidence']}%]** {loc_link} — {item['title']}")
            if item.get("trigger_path"):
                body_lines.append(f"  - Trigger: {item['trigger_path']}")
            if item.get("suggested_fix"):
                body_lines.append(f"  - Fix: {item['suggested_fix']}")
        body_lines.append("")

    overflow = report.get("overflow_comments") or []
    if overflow:
        body_lines.append("### Additional High-Signal Findings (Beyond Inline Budget)")
        for item in overflow:
            body_lines.append(
                f"- **[{item['severity']} | {item['confidence']}%]** `{item['file']}:{item['start_line']}` — {item['title']}"
            )
        body_lines.append("")

    resolved = report.get("newly_resolved_findings") or []
    if resolved:
        body_lines.append("### Resolved Since Last Review")
        for item in resolved:
            body_lines.append(f"- ~~`{item['file']}:{item['start_line']}` — {item['title']}~~ (resolved)")
        body_lines.append("")

    collapsible = report.get("collapsible_findings") or []
    if collapsible:
        body_lines.append("<details>")
        body_lines.append(f"<summary>Manual Confirmation Needed ({len(collapsible)} medium-confidence items)</summary>")
        body_lines.append("")
        for item in collapsible:
            body_lines.append(
                f"- **[{item['severity']} | {item['confidence']}%]** `{item['file']}:{item['start_line']}` — {item['title']}"
            )
        body_lines.append("")
        body_lines.append("</details>")

    has_p0 = any(
        item.get("severity") == "P0"
        for item in (report.get("inline_comments") or []) + (report.get("overflow_comments") or [])
    )
    event = "REQUEST_CHANGES" if (mode == "request-changes" and has_p0) else "COMMENT"

    return {
        "event": event,
        "body": "\n".join(body_lines),
        "comments": in_diff_comments,
        "meta": {
            "in_diff_count": len(in_diff_comments),
            "out_of_diff_count": len(out_of_diff_findings),
            "resolved_count": len(resolved),
        },
    }


def _github_api_request(
    method: str,
    url: str,
    token: str,
    payload: dict[str, Any] | None = None,
) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "veriloop",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def _publish_via_gh_cli(repo_root: Path, pr_number: int, payload: dict[str, Any]) -> dict[str, Any]:
    gh_bin = shutil.which("gh")
    if not gh_bin:
        raise RuntimeError("Neither `gh` CLI nor GITHUB_TOKEN+GITHUB_REPOSITORY is available.")

    # Resolve owner/repo via `gh repo view`
    repo_res = subprocess.run(
        [gh_bin, "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    slug = repo_res.stdout.strip()

    # Idempotently mark previous veriloop reviews as superseded before posting (fail-open)
    try:
        list_res = subprocess.run(
            [gh_bin, "api", f"repos/{slug}/pulls/{pr_number}/reviews?per_page=100"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if list_res.returncode == 0 and list_res.stdout.strip():
            existing = json.loads(list_res.stdout)
            if isinstance(existing, list):
                for rev in existing:
                    if not isinstance(rev, dict):
                        continue
                    body = str(rev.get("body", ""))
                    rev_id = rev.get("id")
                    if (
                        rev_id
                        and REVIEW_MARKER in body
                        and "Superseded by newer veriloop review" not in body
                    ):
                        subprocess.run(
                            [
                                gh_bin,
                                "api",
                                f"repos/{slug}/pulls/{pr_number}/reviews/{rev_id}",
                                "--method",
                                "PUT",
                                "--input",
                                "-",
                            ],
                            input=json.dumps(
                                {"body": f"{body}\n\n---\n_Superseded by newer veriloop review._"}
                            ),
                            cwd=repo_root,
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            check=False,
                        )
    except (OSError, ValueError, subprocess.SubprocessError):
        pass

    api_payload = {
        "event": payload["event"],
        "body": payload["body"],
        "comments": payload["comments"],
    }
    res = subprocess.run(
        [gh_bin, "api", f"repos/{slug}/pulls/{pr_number}/reviews", "--method", "POST", "--input", "-"],
        input=json.dumps(api_payload),
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(res.stdout) if res.stdout.strip() else {"status": "published"}


def publish_pr_review(
    repo_root: Path | None,
    pr_number: int,
    report_path: Path,
    *,
    base: str | None = None,
    mode: str = "comment",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Publish an idempotent PR review with anti-422 diff-hunk validation."""
    ctx = RunContext.resolve(repo_root, explicit_base=base, include_untracked=False)
    root = ctx.repo_root
    resolved_base = ctx.base_ref
    resolved_report = report_path if report_path.is_absolute() else (root / report_path)
    report = json.loads(resolved_report.read_text(encoding="utf-8", errors="replace"))
    repo_slug = os.environ.get("GITHUB_REPOSITORY")

    payload = build_pr_review_payload(
        root,
        report,
        base_ref=resolved_base,
        mode=mode,
        repo_slug=repo_slug,
        changes=ctx.changes,
    )
    if dry_run:
        return payload

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token and repo_slug:
        api_url = (os.environ.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")
        api_base = f"{api_url}/repos/{repo_slug}/pulls/{pr_number}/reviews"
        # Annotate previous veriloop reviews as superseded on incremental re-runs
        try:
            existing = _github_api_request("GET", f"{api_base}?per_page=100", token)
            if isinstance(existing, list):
                for rev in existing:
                    if isinstance(rev, dict) and REVIEW_MARKER in str(rev.get("body", "")):
                        rev_id = rev.get("id")
                        if rev_id and "Superseded by newer veriloop review" not in str(rev.get("body", "")):
                            _github_api_request(
                                "PUT",
                                f"{api_base}/{rev_id}",
                                token,
                                {"body": f"{rev['body']}\n\n---\n_Superseded by newer veriloop review._"},
                            )
        except urllib.error.URLError:
            pass

        api_payload = {
            "event": payload["event"],
            "body": payload["body"],
            "comments": payload["comments"],
        }
        return _github_api_request("POST", api_base, token, api_payload)

    return _publish_via_gh_cli(root, pr_number, payload)
