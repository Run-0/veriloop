"""Two-stage deterministic review synthesizer (`prefilter` + `render`, ISO-2 + SEC-1)."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path, PureWindowsPath
from typing import Any

from veriloop import __version__
from veriloop.config import REPORTS_DIR_REL, PolicyBundle, load_policy
from veriloop.git_utils import (
    collect_changes,
    find_repo_root,
    get_head_sha,
    resolve_base_ref,
    to_posix,
)
from veriloop.review.incremental import reconcile_open_findings

_SEVERITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def _normalize_severity(raw: Any) -> str:
    val = str(raw or "P2").upper().strip()
    if val in _SEVERITY_ORDER:
        return val
    mapping = {"BLOCKER": "P0", "CRITICAL": "P0", "HIGH": "P1", "MEDIUM": "P2", "LOW": "P3", "NIT": "P3"}
    return mapping.get(val, "P2")


def _extract_items_from_input(path: Path) -> list[dict[str, Any]]:
    raw_text = path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw_text:
        return []
    data = json.loads(raw_text)
    items: list[dict[str, Any]] = []
    if isinstance(data, list):
        for entry in data:
            if isinstance(entry, dict):
                items.append(dict(entry))
    elif isinstance(data, dict):
        subagent = str(data.get("subagent_id") or data.get("reviewer") or path.stem)
        candidates = data.get("suspicions") or data.get("findings") or data.get("candidates") or []
        if isinstance(candidates, list):
            for entry in candidates:
                if isinstance(entry, dict):
                    copy = dict(entry)
                    copy.setdefault("subagent_id", subagent)
                    items.append(copy)
    return items


def _load_all_inputs(input_paths: list[Path]) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    for p in input_paths:
        if p.is_dir():
            for child in sorted(p.glob("*.json")):
                collected.extend(_extract_items_from_input(child))
        elif p.is_file():
            collected.extend(_extract_items_from_input(p))
    return collected


def _read_file_lines_safe(repo_root: Path, rel_path: str) -> list[str] | None:
    raw = str(rel_path or "").strip()
    posix = to_posix(raw)
    if (
        not posix
        or posix.startswith("/")
        or Path(posix).is_absolute()
        or PureWindowsPath(raw).is_absolute()
        or bool(re.match(r"^[A-Za-z]:", posix))
    ):
        return None
    root_resolved = repo_root.resolve()
    try:
        full = (root_resolved / posix).resolve()
    except OSError:
        return None
    if not full.is_relative_to(root_resolved) or not full.is_file():
        return None
    try:
        return full.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None


def _title_tokens(title: str) -> set[str]:
    return {tok for tok in re.findall(r"[a-z0-9_]+", title.lower()) if len(tok) >= 3}


def _are_duplicates(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if to_posix(str(a.get("file", ""))) != to_posix(str(b.get("file", ""))):
        return False
    a_start, a_end = int(a.get("start_line", 1)), int(a.get("end_line", 1))
    b_start, b_end = int(b.get("start_line", 1)), int(b.get("end_line", 1))
    # Overlapping or within 3 lines
    if a_start > b_end + 3 or b_start > a_end + 3:
        return False
    cat_a = str(a.get("category", "")).lower().strip()
    cat_b = str(b.get("category", "")).lower().strip()
    if cat_a and cat_b and cat_a == cat_b:
        return True
    toks_a = _title_tokens(str(a.get("title", "")))
    toks_b = _title_tokens(str(b.get("title", "")))
    if not toks_a or not toks_b:
        return False
    overlap = len(toks_a & toks_b) / max(1, min(len(toks_a), len(toks_b)))
    return overlap >= 0.5


def _match_dismissed(policy: PolicyBundle, item: dict[str, Any]) -> str | None:
    rel_file = to_posix(str(item.get("file", "")))
    category = str(item.get("category", ""))
    title = str(item.get("title", ""))
    for entry in policy.dismissed_entries:
        if entry.matches(rel_file, category=category, title=title):
            return entry.entry_id
    return None


def prefilter_candidates(
    repo_root: Path | None,
    input_paths: list[Path],
    *,
    base: str | None = None,
    out_path: Path | None = None,
) -> tuple[dict[str, Any], Path | None]:
    """Stage 2 deterministic prefilter: location check, ground-truth slice, dedupe, SEC-1 dismissed filter."""
    root = find_repo_root(repo_root)
    prelim = load_policy(root, base_ref=None)
    resolved_base = resolve_base_ref(
        root, explicit_base=base, configured_base=str(prelim.profile.get("base_branch", "main"))
    )
    changes = collect_changes(root, resolved_base)
    policy = load_policy(root, base_ref=resolved_base, changed_paths={c.path for c in changes})

    raw_items = _load_all_inputs(input_paths)
    valid_items: list[dict[str, Any]] = []
    invalid_locations: list[dict[str, Any]] = []

    for raw in raw_items:
        rel_file = to_posix(str(raw.get("file", "")).strip())
        if not rel_file:
            invalid_locations.append({"reason": "missing file path", "raw": raw})
            continue
        lines = _read_file_lines_safe(root, rel_file)
        if lines is None:
            invalid_locations.append({"reason": f"file does not exist: {rel_file}", "raw": raw})
            continue
        try:
            start_line = int(raw.get("start_line") or raw.get("line") or 0)
            end_line = int(raw.get("end_line") or start_line)
        except (TypeError, ValueError):
            invalid_locations.append({"reason": "non-integer line number", "raw": raw})
            continue
        if start_line < 1 or start_line > len(lines):
            invalid_locations.append(
                {
                    "reason": f"start_line {start_line} out of range 1..{len(lines)} for {rel_file}",
                    "raw": raw,
                }
            )
            continue
        end_line = max(start_line, min(end_line, len(lines)))

        ctx_start = max(1, start_line - 2)
        ctx_end = min(len(lines), end_line + 2)
        verified_snippet = "\n".join(
            f"{ln}: {lines[ln - 1]}" for ln in range(ctx_start, ctx_end + 1)
        )

        item = dict(raw)
        item["file"] = rel_file
        item["start_line"] = start_line
        item["end_line"] = end_line
        item["verified_source_snippet"] = verified_snippet
        subagent = str(item.get("subagent_id") or "unknown")
        item["corroborated_by"] = sorted(set([subagent] + list(item.get("corroborated_by") or [])))
        valid_items.append(item)

    # Deduplicate overlapping suspicions
    deduped: list[dict[str, Any]] = []
    deduped_merged_count = 0
    for item in valid_items:
        merged = False
        for existing in deduped:
            if _are_duplicates(existing, item):
                existing["start_line"] = min(int(existing["start_line"]), int(item["start_line"]))
                existing["end_line"] = max(int(existing["end_line"]), int(item["end_line"]))
                existing["corroborated_by"] = sorted(
                    set(existing.get("corroborated_by", [])) | set(item.get("corroborated_by", []))
                )
                if len(str(item.get("trigger_path", ""))) > len(str(existing.get("trigger_path", ""))):
                    existing["trigger_path"] = item["trigger_path"]
                deduped_merged_count += 1
                merged = True
                break
        if not merged:
            deduped.append(item)

    # SEC-1: filter against base-branch dismissed.md ONLY
    surviving: list[dict[str, Any]] = []
    filtered_by_policy: list[dict[str, Any]] = []
    for idx, item in enumerate(deduped, start=1):
        dism_id = _match_dismissed(policy, item)
        if dism_id:
            filtered_by_policy.append(
                {
                    "dismissed_id": dism_id,
                    "file": item["file"],
                    "start_line": item["start_line"],
                    "title": item.get("title", ""),
                }
            )
            continue
        item["candidate_id"] = f"C-{idx:03d}"
        surviving.append(item)

    payload: dict[str, Any] = {
        "version": 1,
        "stage": "prefilter",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "policy_source": policy.policy_source,
        "policy_modified_in_diff": policy.policy_modified_in_diff,
        "stats": {
            "raw_input_count": len(raw_items),
            "invalid_location_count": len(invalid_locations),
            "deduped_merged_count": deduped_merged_count,
            "policy_filtered_count": len(filtered_by_policy),
            "surviving_candidates": len(surviving),
        },
        "filtered_by_policy": filtered_by_policy,
        "invalid_locations": invalid_locations,
        "candidates": surviving,
    }

    written: Path | None = None
    if out_path:
        written = out_path if out_path.is_absolute() else (root / out_path)
        written.parent.mkdir(parents=True, exist_ok=True)
        written.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return payload, written


def _build_review_sarif(findings: list[dict[str, Any]]) -> dict[str, Any]:
    rules: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    for item in findings:
        rule_id = str(item.get("related_rule_id") or f"aicr/{item.get('category', 'general')}")
        if rule_id not in rules:
            rules[rule_id] = {"id": rule_id, "shortDescription": {"text": rule_id}}
        sev = _normalize_severity(item.get("severity"))
        level = "error" if sev in ("P0", "P1") else "warning"
        raw_uri = to_posix(str(item.get("file", "")))
        artifact_uri = raw_uri if raw_uri and raw_uri != "." else ".veriloop/profile.yaml"
        results.append(
            {
                "ruleId": rule_id,
                "level": level,
                "message": {
                    "text": (
                        f"[{sev} | {item.get('confidence', 0)}%] {item.get('title', '')}\n"
                        f"Trigger: {item.get('trigger_path', '')}\n"
                        f"Suggested fix: {item.get('suggested_fix', '')}"
                    )
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": artifact_uri},
                            "region": {
                                "startLine": max(1, int(item.get("start_line", 1))),
                                "endLine": max(1, int(item.get("end_line", item.get("start_line", 1)))),
                            },
                        }
                    }
                ],
                "properties": {
                    "severity": sev,
                    "confidence": int(item.get("confidence", 0)),
                    "category": item.get("category", ""),
                },
            }
        )
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "veriloop-aicr",
                        "version": __version__,
                        "rules": list(rules.values()),
                    }
                },
                "results": results,
            }
        ],
    }


def _render_markdown(report: dict[str, Any], repo_root: Path) -> str:
    cov = report["coverage"]
    lines: list[str] = [
        f"# Veriloop `aicr` Review Report (Risk: {report['risk_level']})",
        "",
        "## Coverage & Policy Provenance",
        f"- **Policy Source**: `{cov['policy_source']}`",
        f"- **Changed Files**: {cov['changed_files_count']}",
        f"- **Inline Strong Signals**: {cov['inline_count']} (budget cap: {cov['max_inline_comments']})",
        f"- **Manual Confirmation (Collapsible)**: {cov['collapsible_count']}",
        f"- **Filtered (Falsified / Policy Dismissed / Low Confidence / Invalid Line)**: "
        f"{cov['falsified_count']} falsified, {cov['policy_filtered_count']} policy-dismissed, "
        f"{cov['dropped_low_confidence_count']} low-confidence/P3, {cov['invalid_location_count']} invalid-location",
    ]
    if cov.get("policy_modified_in_diff"):
        lines.append(
            f"- **SEC-1 Alert**: Policy file modified in current diff "
            f"(`{', '.join(cov['policy_modified_in_diff'])}`); review executed against base policy."
        )
    if report.get("newly_resolved_findings"):
        lines.append(
            f"- **Incremental Resolved**: {len(report['newly_resolved_findings'])} previously open finding(s) resolved."
        )
    lines.append("")

    inline_items = report["inline_comments"]
    lines.append("## High-Signal Inline Findings")
    if not inline_items:
        lines.append("No high-signal findings above threshold.")
    else:
        for item in inline_items:
            file_rel = item["file"]
            file_uri = (repo_root / file_rel).resolve().as_uri()
            s_ln = item["start_line"]
            e_ln = item["end_line"]
            lines.append(f"### [{item['severity']} | {item['confidence']}%] {item['title']}")
            lines.append(f"- **Location**: [{file_rel}:{s_ln}-{e_ln}]({file_uri}#L{s_ln}-L{e_ln})")
            lines.append(f"- **Category**: `{item.get('category', 'general')}`")
            if item.get("corroborated_by"):
                lines.append(f"- **Perspectives**: {', '.join(item['corroborated_by'])}")
            if item.get("owners"):
                lines.append(f"- **CODEOWNERS**: {', '.join(item['owners'])}")
            if item.get("trigger_path"):
                lines.append(f"- **Trigger Path**: {item['trigger_path']}")
            if item.get("falsification_notes"):
                lines.append(f"- **Judge Verification**: {item['falsification_notes']}")
            if item.get("suggested_fix"):
                lines.append(f"- **Suggested Fix**: {item['suggested_fix']}")
            if item.get("related_rule_id"):
                lines.append(f"- **Related Rule**: `{item['related_rule_id']}`")
            lines.append("")

    if report["overflow_comments"]:
        lines.append("## Additional High-Signal Findings (Beyond Inline Budget)")
        for item in report["overflow_comments"]:
            lines.append(
                f"- **[{item['severity']} | {item['confidence']}%]** `{item['file']}:{item['start_line']}` — {item['title']}"
            )
        lines.append("")

    collapsible = report["collapsible_findings"]
    if collapsible:
        lines.append("<details>")
        lines.append(f"<summary>Manual Confirmation Needed ({len(collapsible)} medium-confidence items)</summary>")
        lines.append("")
        for item in collapsible:
            lines.append(
                f"- **[{item['severity']} | {item['confidence']}%]** `{item['file']}:{item['start_line']}` "
                f"— {item['title']}"
            )
            if item.get("trigger_path"):
                lines.append(f"  - Trigger: {item['trigger_path']}")
        lines.append("")
        lines.append("</details>")
        lines.append("")

    return "\n".join(lines)


def render_report(
    repo_root: Path | None,
    input_paths: list[Path],
    *,
    base: str | None = None,
    md_path: Path | None = None,
    sarif_path: Path | None = None,
    out_json_path: Path | None = None,
    update_state: bool = True,
) -> dict[str, Any]:
    """Stage 4 deterministic synthesizer: threshold triage, Top-10 budget, Markdown/SARIF, state update."""
    root = find_repo_root(repo_root)
    prelim = load_policy(root, base_ref=None)
    resolved_base = resolve_base_ref(
        root, explicit_base=base, configured_base=str(prelim.profile.get("base_branch", "main"))
    )
    changes = collect_changes(root, resolved_base)
    policy = load_policy(root, base_ref=resolved_base, changed_paths={c.path for c in changes})

    review_cfg = policy.profile.get("review", {}) or {}
    inline_thresh = int(review_cfg.get("confidence_inline_threshold", 80))
    p0_p1_floor = int(review_cfg.get("p0_p1_confidence_floor", 65))
    collapse_floor = int(review_cfg.get("confidence_collapse_floor", 50))
    max_inline = int(review_cfg.get("max_inline_comments", 10))
    max_retries = int(policy.profile.get("loop", {}).get("max_auto_fix_retries", 3))

    raw_items = _load_all_inputs(input_paths)
    inline_candidates: list[dict[str, Any]] = []
    collapsible: list[dict[str, Any]] = []

    falsified_count = 0
    policy_filtered_count = 0
    invalid_location_count = 0
    dropped_low_conf_count = 0

    for raw in raw_items:
        verdict = str(raw.get("status", "confirmed")).lower().strip()
        if verdict in ("falsified", "rejected", "dismissed"):
            falsified_count += 1
            continue

        rel_file = to_posix(str(raw.get("file", "")).strip())
        lines = _read_file_lines_safe(root, rel_file) if rel_file else None
        if not rel_file or lines is None:
            invalid_location_count += 1
            continue
        try:
            start_line = int(raw.get("start_line") or raw.get("line") or 0)
            end_line = int(raw.get("end_line") or start_line)
        except (TypeError, ValueError):
            invalid_location_count += 1
            continue
        if start_line < 1 or start_line > len(lines):
            invalid_location_count += 1
            continue
        end_line = max(start_line, min(end_line, len(lines)))

        # Final SEC-1 defense: always filter against base dismissed.md even if prefilter was bypassed
        if _match_dismissed(policy, raw):
            policy_filtered_count += 1
            continue

        sev = _normalize_severity(raw.get("severity"))
        try:
            conf = int(raw.get("confidence", 0))
        except (TypeError, ValueError):
            conf = 0
        conf = max(0, min(100, conf))

        normalized = {
            "id": str(raw.get("id") or raw.get("candidate_id") or ""),
            "file": rel_file,
            "start_line": start_line,
            "end_line": end_line,
            "severity": sev,
            "confidence": conf,
            "category": str(raw.get("category", "general")),
            "title": str(raw.get("title", "Untitled finding")),
            "trigger_path": str(raw.get("trigger_path", "")),
            "suggested_fix": str(raw.get("suggested_fix", "")),
            "falsification_notes": str(raw.get("falsification_notes", "")),
            "related_rule_id": raw.get("related_rule_id"),
            "corroborated_by": list(raw.get("corroborated_by") or []),
            "owners": policy.resolve_owners(rel_file),
        }

        if sev == "P3" or conf < collapse_floor:
            dropped_low_conf_count += 1
            continue

        is_strong = conf >= inline_thresh or (sev in ("P0", "P1") and conf >= p0_p1_floor)
        if is_strong:
            inline_candidates.append(normalized)
        else:
            collapsible.append(normalized)

    inline_candidates.sort(key=lambda x: (_SEVERITY_ORDER.get(x["severity"], 9), -x["confidence"]))
    collapsible.sort(key=lambda x: (_SEVERITY_ORDER.get(x["severity"], 9), -x["confidence"]))

    inline_comments = inline_candidates[:max_inline]
    overflow_comments = inline_candidates[max_inline:]

    for idx, item in enumerate(inline_comments + overflow_comments, start=1):
        if not item["id"]:
            item["id"] = f"F-{idx:03d}"

    has_p0_p1 = any(item["severity"] in ("P0", "P1") for item in inline_candidates)
    if has_p0_p1 or policy.policy_modified_in_diff:
        risk_level = "HIGH"
    elif inline_candidates or collapsible:
        risk_level = "MEDIUM"
    else:
        risk_level = "LOW"

    newly_resolved: list[dict[str, Any]] = []
    if update_state:
        _, newly_resolved = reconcile_open_findings(
            root,
            inline_candidates,
            head_sha=get_head_sha(root),
            max_retries=max_retries,
        )

    report: dict[str, Any] = {
        "version": 1,
        "tool": "veriloop",
        "tool_version": __version__,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "head_sha": get_head_sha(root),
        "base_ref": resolved_base,
        "risk_level": risk_level,
        "coverage": {
            "policy_source": policy.policy_source,
            "policy_modified_in_diff": policy.policy_modified_in_diff,
            "changed_files_count": len(changes),
            "inline_count": len(inline_comments),
            "overflow_count": len(overflow_comments),
            "collapsible_count": len(collapsible),
            "max_inline_comments": max_inline,
            "falsified_count": falsified_count,
            "policy_filtered_count": policy_filtered_count,
            "invalid_location_count": invalid_location_count,
            "dropped_low_confidence_count": dropped_low_conf_count,
        },
        "inline_comments": inline_comments,
        "overflow_comments": overflow_comments,
        "collapsible_findings": collapsible,
        "newly_resolved_findings": newly_resolved,
    }

    md_text = _render_markdown(report, root)
    report["markdown"] = md_text

    if md_path:
        target_md = md_path if md_path.is_absolute() else (root / md_path)
        target_md.parent.mkdir(parents=True, exist_ok=True)
        target_md.write_text(md_text + "\n", encoding="utf-8", newline="\n")

    if sarif_path:
        target_sarif = sarif_path if sarif_path.is_absolute() else (root / sarif_path)
        target_sarif.parent.mkdir(parents=True, exist_ok=True)
        target_sarif.write_text(
            json.dumps(_build_review_sarif(inline_candidates), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )

    final_json_path = (
        (out_json_path if out_json_path.is_absolute() else (root / out_json_path))
        if out_json_path
        else (root / REPORTS_DIR_REL / "aicr-latest.json")
    )
    final_json_path.parent.mkdir(parents=True, exist_ok=True)
    serializable = {k: v for k, v in report.items() if k != "markdown"}
    final_json_path.write_text(
        json.dumps(serializable, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return report
