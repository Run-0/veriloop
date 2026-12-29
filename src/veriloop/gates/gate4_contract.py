"""Gate 4: Cross-layer contract single-side drift detector and peer-file exporter."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from veriloop.config import PolicyBundle, match_glob
from veriloop.gates.base import Finding, GateResult
from veriloop.git_utils import DiffFile, list_tracked_and_untracked_files

_CONTRACT_SIGNAL_RE = re.compile(
    r'(?:VARCHAR\s*\(\d+\)|DECIMAL\s*\(|CHAR\s*\(\d+\)|NUMERIC\s*\(|'
    r'NOT\s+NULL|ALTER\s+TABLE|CREATE\s+TABLE|ADD\s+COLUMN|DROP\s+COLUMN|'
    r'\bMAX_[A-Z0-9_]+\b|\bMIN_[A-Z0-9_]+\b|\bmaxLength\b|\bmax_length\b|\bmin_length\b|'
    r'@Size\b|@NotNull\b|@NotBlank\b|@NotEmpty\b|@JsonProperty\b|@SerializedName\b|@Column\b|'
    r'\bColumn\s*\(|\bField\s*\(|\bPydantic\b|\bBaseModel\b|\bTypedDict\b|@dataclass\b|'
    r'\.max\s*\(|\benum\b|\binterface\s+\w+|\btype\s+\w+\s*=|\bmessage\s+\w+|'
    r'\brecord\s+[A-Z]\w*\s*\(|\bclass\s+\w*(?:Request|Response|Dto|DTO|Payload|Event|Contract|Schema)\b|'
    r'json:"[^"]+"|'
    r'\berror_code\b|\berrorCode\b|\bstatus_code\b|\bstatusCode\b|\bhttp_status\b|\bHttpStatus\b|'
    r'\bstatus["\']?\s*[:=]|\bis[A-Z]\w*Error\b|\bHTTP_[1-5]\d{2}\b|\.status\s*\(\s*[1-5]\d{2}\s*\)|'
    r'\bexport\s+(?:async\s+)?(?:const|function|enum|interface|type|class)\s+[A-Za-z_]\w*|'
    r'\bconst\s+[A-Z][A-Z0-9_]{2,}\s*=)'
)


def run_gate4(
    repo_root: Path,
    policy: PolicyBundle,
    changes: list[DiffFile],
    *,
    all_files: list[str] | None = None,
) -> tuple[GateResult, list[dict[str, Any]]]:
    """Execute Gate 4 and return `(GateResult, contract_pairs)` for bundle/aicr."""
    gate_name = "gate-4-contract"
    groups = (policy.architecture or {}).get("contract_groups", []) or []
    if not groups:
        return (
            GateResult(
                gate=gate_name,
                status="skipped",
                summary=f"Skipped (no contract_groups configured; tier={policy.tier}).",
            ),
            [],
        )

    repo_files = all_files if all_files is not None else list_tracked_and_untracked_files(repo_root)
    changed_by_path = {c.path: c for c in changes}
    findings: list[Finding] = []
    contract_pairs: list[dict[str, Any]] = []

    for group in groups:
        if not isinstance(group, dict):
            continue
        group_name = str(group.get("name", "unnamed-contract"))
        watch_globs = [str(g) for g in group.get("watch_globs", []) if str(g).strip()]
        if not watch_globs:
            continue

        # Bucket repo files by each watch_glob pattern (representing distinct layers)
        layer_files: dict[str, list[str]] = {}
        changed_layers: dict[str, list[str]] = {}
        for pat in watch_globs:
            matched_repo = [f for f in repo_files if match_glob(f, pat)]
            if matched_repo:
                layer_files[pat] = matched_repo
            matched_changed = [p for p in changed_by_path if match_glob(p, pat)]
            if matched_changed:
                changed_layers[pat] = matched_changed

        if not changed_layers:
            continue

        touched_files = sorted({p for paths in changed_layers.values() for p in paths})
        touched_set = set(touched_files)
        unchanged_by_layer: dict[str, list[str]] = {}
        for pat in watch_globs:
            if pat in changed_layers or pat not in layer_files:
                continue
            candidates = sorted(f for f in layer_files[pat] if f not in touched_set)
            if candidates:
                unchanged_by_layer[pat] = candidates

        # Sample unchanged peers round-robin across distinct watch_glob layers so large
        # layers (e.g., many SQL migrations) cannot crowd out peer code layers.
        unchanged_peers: list[str] = []
        seen_peers: set[str] = set()
        layer_lists = list(unchanged_by_layer.values())
        max_layer_len = max((len(lst) for lst in layer_lists), default=0)
        for idx in range(max_layer_len):
            for lst in layer_lists:
                if idx < len(lst):
                    peer = lst[idx]
                    if peer not in seen_peers:
                        seen_peers.add(peer)
                        unchanged_peers.append(peer)

        # Check high-risk schema/length/contract keywords in touched diffs
        signals: list[str] = []
        for path in touched_files:
            df = changed_by_path[path]
            for _, txt in df.added_lines + df.deleted_lines:
                for m in _CONTRACT_SIGNAL_RE.finditer(txt):
                    tok = m.group(0)
                    if tok not in signals:
                        signals.append(tok)

        pair_record = {
            "group": group_name,
            "changed_files": touched_files,
            "unchanged_peer_files": unchanged_peers[:20],
            "unchanged_by_layer": {pat: files[:20] for pat, files in unchanged_by_layer.items()},
            "signals": signals[:10],
        }
        contract_pairs.append(pair_record)

        one_sided = len(unchanged_peers) > 0
        if one_sided or signals:
            first_file = touched_files[0]
            first_line = (
                changed_by_path[first_file].added_lines[0][0]
                if changed_by_path[first_file].added_lines
                else 1
            )
            peer_preview = ", ".join(unchanged_peers[:5]) or "none"
            signal_preview = f" Signals: {', '.join(signals[:5])}." if signals else ""
            findings.append(
                Finding(
                    gate=gate_name,
                    rule_id="contract:cross-layer-drift",
                    level="WARNING",
                    file=first_file,
                    line=first_line,
                    message=(
                        f"Cross-layer contract group '{group_name}' had single-sided/schema-sensitive edits "
                        f"in {', '.join(touched_files)} without corresponding edits in peer layer(s) "
                        f"[{peer_preview}].{signal_preview}"
                    ),
                    remediation_hint=(
                        "Verify matching field names, max lengths, nullability, and enums across the peer "
                        f"implementation files ({peer_preview}) against `.veriloop/rules/cross-layer-contracts.md` "
                        "(do not modify `.veriloop/rules/` unless explicitly approved), then run `/aicr`."
                    ),
                    related_docs=[".veriloop/rules/cross-layer-contracts.md", *unchanged_peers[:5]],
                    escalate_to_signoff=True,
                    owners=policy.resolve_owners(first_file),
                    metadata=pair_record,
                )
            )

    status = "warn" if findings else "pass"
    return (
        GateResult(
            gate=gate_name,
            status=status,
            findings=findings,
            summary=f"Monitored {len(groups)} contract group(s): {len(contract_pairs)} triggered.",
            metadata={"contract_pairs_count": len(contract_pairs)},
        ),
        contract_pairs,
    )
