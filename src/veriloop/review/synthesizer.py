"""Two-stage deterministic review synthesizer (`prefilter` + `render`, ISO-2 + SEC-1)."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path, PureWindowsPath
from typing import Any

from veriloop import __version__
from veriloop.config import PolicyBundle
from veriloop.constants import REPORTS_DIR_REL
from veriloop.context import RunContext
from veriloop.git_utils import get_dirty_paths, get_head_sha, to_posix
from veriloop.review.incremental import reconcile_open_findings
from veriloop.sarif import SarifItem, build_sarif_document

_SEVERITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
_ASCII_TOK_RE = re.compile(r"[a-z0-9_]+")
_CJK_RUN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]+")
_UNICODE_WORD_RE = re.compile(r"[^\W_]+")


def _format_rel_or_posix(path: Path, repo_root: Path | None) -> str:
    if repo_root is not None:
        try:
            return to_posix(path.resolve().relative_to(repo_root.resolve()))
        except (OSError, ValueError):
            pass
    return to_posix(path)


def _normalize_severity(raw: Any) -> str:
    val = str(raw or "P2").upper().strip()
    if val in _SEVERITY_ORDER:
        return val
    mapping = {"BLOCKER": "P0", "CRITICAL": "P0", "HIGH": "P1", "MEDIUM": "P2", "LOW": "P3", "NIT": "P3"}
    return mapping.get(val, "P2")


def _extract_items_from_input_safe(path: Path) -> tuple[list[dict[str, Any]], str | None]:
    """Read and parse one reviewer/judge JSON file without crashing the pipeline (VL-H4)."""
    try:
        raw_text = path.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeDecodeError) as exc:
        return [], f"{type(exc).__name__}: {str(exc)[:200]}"
    if not raw_text:
        return [], "Empty JSON file"
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return [], f"JSONDecodeError: {str(exc)[:200]}"

    items: list[dict[str, Any]] = []
    if isinstance(data, list):
        for entry in data:
            if isinstance(entry, dict):
                copy = dict(entry)
                copy.setdefault("subagent_id", path.stem)
                items.append(copy)
        return items, None
    if isinstance(data, dict):
        subagent = str(data.get("subagent_id") or data.get("reviewer") or path.stem)
        for list_key in ("suspicions", "findings", "candidates"):
            if list_key in data and not isinstance(data[list_key], list):
                return (
                    [],
                    f"Malformed JSON field `{list_key}`: expected array, got {type(data[list_key]).__name__}",
                )
        candidates = data.get("suspicions") or data.get("findings") or data.get("candidates") or []
        for entry in candidates:
            if isinstance(entry, dict):
                copy = dict(entry)
                copy.setdefault("subagent_id", subagent)
                items.append(copy)
        return items, None
    return [], f"Malformed JSON root: expected object or array, got {type(data).__name__}"


def _extract_items_from_input(path: Path) -> list[dict[str, Any]]:
    items, _ = _extract_items_from_input_safe(path)
    return items


def _load_all_inputs_with_errors(
    input_paths: list[Path],
    repo_root: Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    collected: list[dict[str, Any]] = []
    malformed: list[dict[str, str]] = []
    for raw_p in input_paths:
        p = raw_p
        if not p.exists() and repo_root is not None and not p.is_absolute():
            alt = repo_root / p
            if alt.exists():
                p = alt
        if p.is_dir():
            files = sorted(p.glob("*.json"))
        elif p.is_file():
            files = [p]
        else:
            continue
        for child in files:
            items, err = _extract_items_from_input_safe(child)
            rel_child = _format_rel_or_posix(child, repo_root)
            if err is not None:
                malformed.append(
                    {
                        "path": rel_child,
                        "role": child.stem,
                        "error": err,
                    }
                )
            else:
                for entry in items:
                    entry["_source_file"] = rel_child
                collected.extend(items)
    return collected, malformed


def _extract_raw_file_path(raw: dict[str, Any]) -> str:
    """Extract repo-relative file path from candidate JSON, tolerating common schema aliases."""
    for key in ("file", "file_path", "path"):
        val = raw.get(key)
        if val is not None and str(val).strip():
            return to_posix(str(val).strip())
    return ""


def _strip_internal_meta(raw: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def _load_all_inputs(input_paths: list[Path]) -> list[dict[str, Any]]:
    collected, _ = _load_all_inputs_with_errors(input_paths)
    return collected


def _coerce_str_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        s = val.strip()
        return [s] if s else []
    if isinstance(val, (list, tuple, set)):
        return [str(x) for x in val if x is not None and str(x).strip()]
    return []


def _resolve_and_read_file_lines_safe(repo_root: Path, rel_path: str) -> tuple[str, list[str]] | None:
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
    canonical = to_posix(full.relative_to(root_resolved))
    try:
        return canonical, full.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None


def _read_file_lines_safe(repo_root: Path, rel_path: str) -> list[str] | None:
    res = _resolve_and_read_file_lines_safe(repo_root, rel_path)
    return res[1] if res is not None else None


def _title_tokens(title: str) -> set[str]:
    """Tokenize ASCII identifiers, non-ASCII words, and CJK character 2-grams (VL-M2)."""
    lower = title.lower()
    tokens: set[str] = {tok for tok in _ASCII_TOK_RE.findall(lower) if len(tok) >= 3}
    for run in _CJK_RUN_RE.findall(lower):
        if len(run) == 1:
            tokens.add(run)
        else:
            for idx in range(len(run) - 1):
                tokens.add(run[idx : idx + 2])
    stripped_cjk = _CJK_RUN_RE.sub(" ", lower)
    for tok in _UNICODE_WORD_RE.findall(stripped_cjk):
        if not tok.isascii() and len(tok) >= 2:
            tokens.add(tok)
    return tokens


def _collect_rule_ids(item: dict[str, Any]) -> list[str]:
    ids: set[str] = set()
    single = item.get("related_rule_id")
    if single is not None and str(single).strip():
        ids.add(str(single).strip())
    for rid in _coerce_str_list(item.get("related_rule_ids")):
        if rid.strip():
            ids.add(rid.strip())
    return sorted(ids)


_CODE_SYMBOL_RE = re.compile(
    r"\b(?:[A-Za-z_][A-Za-z0-9_]*_[A-Za-z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*|[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[A-Z]{2,}[0-9]*_[A-Z0-9_]+)\b"
)
_CALL_SYMBOL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{3,})\s*\(")
_DEDUP_STOPWORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "when",
        "into",
        "without",
        "instead",
        "missing",
        "invalid",
        "error",
        "errors",
        "value",
        "values",
        "field",
        "fields",
        "line",
        "lines",
        "file",
        "files",
        "spec",
        "code",
        "data",
        "type",
        "types",
        "check",
        "checks",
        "return",
        "returns",
        "function",
        "method",
        "class",
        "input",
        "output",
        "null",
        "none",
        "true",
        "false",
        "empty",
        "per",
        "not",
        "may",
        "can",
    }
)


def _file_noise_tokens(rel_file: str) -> set[str]:
    """Return filename/path tokens for a candidate file so shared file mentions don't trigger false merges."""
    posix = to_posix(rel_file).lower()
    noise: set[str] = set()
    if not posix:
        return noise
    for seg in posix.split("/"):
        stem = seg.rsplit(".", 1)[0]
        for cand in (seg, stem):
            if cand:
                noise.add(cand)
                for part in re.findall(r"[a-z0-9]+", cand):
                    if len(part) >= 3:
                        noise.add(part)
    return noise


def _extract_title_code_symbols(item: dict[str, Any], file_noise: set[str]) -> set[str]:
    text = str(item.get("title", ""))
    syms: set[str] = set()
    for tok in _CODE_SYMBOL_RE.findall(text):
        low = tok.lower()
        if len(low) >= 4 and low not in _DEDUP_STOPWORDS and low not in file_noise:
            syms.add(low)
    for tok in _CALL_SYMBOL_RE.findall(text):
        low = tok.lower()
        if len(low) >= 4 and low not in _DEDUP_STOPWORDS and low not in file_noise:
            syms.add(low)
    return syms


def _are_duplicates(a: dict[str, Any], b: dict[str, Any]) -> bool:
    file_a = to_posix(str(a.get("file", "")))
    file_b = to_posix(str(b.get("file", "")))
    if file_a != file_b:
        return False
    a_start = int(a.get("start_line", 1))
    a_end = max(a_start, int(a.get("end_line", a_start)))
    b_start = int(b.get("start_line", 1))
    b_end = max(b_start, int(b.get("end_line", b_start)))

    # Distance between line intervals (0 when overlapping or touching)
    if a_start > b_end:
        line_distance = a_start - b_end
    elif b_start > a_end:
        line_distance = b_start - a_end
    else:
        line_distance = 0

    if line_distance > 5:
        return False

    cat_a = str(a.get("category", "")).lower().strip()
    cat_b = str(b.get("category", "")).lower().strip()
    if cat_a and cat_b and cat_a == cat_b and line_distance <= 3:
        return True

    toks_a = _title_tokens(str(a.get("title", "")))
    toks_b = _title_tokens(str(b.get("title", "")))
    title_union = toks_a | toks_b
    title_jaccard = (len(toks_a & toks_b) / len(title_union)) if title_union else 0.0

    # (c) Strong title similarity with nearby lines (<= 5 lines apart, incl. CJK 2-grams)
    if title_jaccard >= 0.45:
        return True

    overlap_lines = max(0, min(a_end, b_end) - max(a_start, b_start) + 1)
    union_lines = max(1, max(a_end, b_end) - min(a_start, b_start) + 1)
    iou = overlap_lines / union_lines

    if iou < 0.55:
        return False

    # Cross-category overlapping spans require explicit title/rule agreement (avoid over-merging
    # distinct defects inside the same method that only share an enclosing symbol in trigger_path).
    shared_rule_ids = bool(set(_collect_rule_ids(a)) & set(_collect_rule_ids(b)))
    if shared_rule_ids:
        return True

    if title_jaccard >= 0.25:
        return True

    file_noise = _file_noise_tokens(file_a)
    shared_title_syms = _extract_title_code_symbols(a, file_noise) & _extract_title_code_symbols(b, file_noise)
    if len(shared_title_syms) >= 1 and title_jaccard >= 0.12:
        return True

    if iou >= 0.75 and title_jaccard >= 0.18:
        return True

    return False


def _match_dismissed(policy: PolicyBundle, item: dict[str, Any]) -> str | None:
    rel_file = to_posix(str(item.get("file", "")))
    category = str(item.get("category", ""))
    title = str(item.get("title", ""))
    for entry in policy.dismissed_entries:
        if entry.matches(rel_file, category=category, title=title):
            return entry.entry_id
    return None


def _hydrate_scoped_audit_files(
    scoped_files: list[dict[str, Any]],
    bundles_dir: Path | None,
) -> list[dict[str, Any]]:
    """Fill missing `numbered_content` on lightweight audit index entries from shard JSONs."""
    if not bundles_dir or not bundles_dir.is_dir():
        return scoped_files
    missing_paths = {
        to_posix(str(entry.get("path", "")))
        for entry in scoped_files
        if isinstance(entry, dict) and entry.get("path") and "numbered_content" not in entry
    }
    if not missing_paths:
        return scoped_files

    shard_cache: dict[str, dict[str, dict[str, Any]]] = {}

    def _load_shard(shard_file: Path) -> dict[str, dict[str, Any]]:
        key = str(shard_file)
        if key not in shard_cache:
            mapping: dict[str, dict[str, Any]] = {}
            if shard_file.is_file():
                try:
                    sdata = json.loads(shard_file.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(sdata, dict):
                        for af in sdata.get("audit_files") or []:
                            if isinstance(af, dict) and af.get("path"):
                                mapping[to_posix(str(af["path"]))] = af
                except (OSError, ValueError):
                    pass
            shard_cache[key] = mapping
        return shard_cache[key]

    hydrated: list[dict[str, Any]] = []
    for entry in scoped_files:
        if not isinstance(entry, dict) or "numbered_content" in entry:
            hydrated.append(entry)
            continue
        p = to_posix(str(entry.get("path", "")))
        found: dict[str, Any] | None = None
        shard_id = entry.get("shard_id")
        if isinstance(shard_id, str) and shard_id.strip():
            found = _load_shard(bundles_dir / f"{shard_id.strip()}.json").get(p)
        if found is None:
            for sf in sorted(bundles_dir.glob("audit-shard-*.json")):
                found = _load_shard(sf).get(p)
                if found is not None:
                    break
        if found is not None:
            merged = dict(entry)
            merged.update(found)
            hydrated.append(merged)
        else:
            hydrated.append(entry)
    return hydrated


def slice_bundle_for_judge(
    bundle: dict[str, Any],
    prefiltered: dict[str, Any],
    *,
    bundles_dir: Path | None = None,
) -> dict[str, Any]:
    """Build a lean judge bundle keeping only files/peers referenced by surviving candidates."""
    candidates = prefiltered.get("candidates") or []
    cand_files = {
        to_posix(str(c.get("file", ""))) for c in candidates if isinstance(c, dict) and c.get("file")
    }
    needs_spec = any(
        "spec" in str(c.get("category", "")).lower()
        or "aicr-spec-auditor" in _coerce_str_list(c.get("corroborated_by"))
        for c in candidates
        if isinstance(c, dict)
    )

    is_audit = bundle.get("review_mode") == "audit"
    files_key = "audit_files" if is_audit else "changed_files"
    scoped_files = [
        entry
        for entry in (bundle.get(files_key) or [])
        if isinstance(entry, dict) and to_posix(str(entry.get("path", ""))) in cand_files
    ]
    if is_audit:
        scoped_files = _hydrate_scoped_audit_files(scoped_files, bundles_dir)

    contract_cand_files = {
        to_posix(str(c.get("file", "")))
        for c in candidates
        if isinstance(c, dict)
        and c.get("file")
        and (
            "contract" in str(c.get("category", "")).lower()
            or "aicr-contract-auditor" in _coerce_str_list(c.get("corroborated_by"))
        )
    }

    rel_pairs: list[dict[str, Any]] = []
    rel_peer_paths: set[str] = set()
    for pair in bundle.get("contract_pairs") or []:
        if not isinstance(pair, dict):
            continue
        pair_changed = {to_posix(str(p)) for p in (pair.get("changed_files") or [])}
        pair_peers = {to_posix(str(p)) for p in (pair.get("unchanged_peer_files") or [])}
        if (pair_changed & contract_cand_files) or (pair_peers & contract_cand_files):
            rel_pairs.append(pair)
            rel_peer_paths.update(pair_peers)

    rel_peers = [
        peer
        for peer in (bundle.get("cross_layer_peer_files") or [])
        if isinstance(peer, dict)
        and (
            to_posix(str(peer.get("path", ""))) in rel_peer_paths
            or to_posix(str(peer.get("path", ""))) in cand_files
        )
    ]

    out: dict[str, Any] = {
        "version": bundle.get("version", 1),
        "tool": bundle.get("tool", "veriloop"),
        "tool_version": bundle.get("tool_version", __version__),
        "prompt_injection_guard": bundle.get("prompt_injection_guard", ""),
        "review_mode": bundle.get("review_mode", "diff"),
        "head_sha": bundle.get("head_sha"),
        "base_ref": bundle.get("base_ref"),
        "policy": bundle.get("policy", {}),
        files_key: scoped_files,
        "contract_pairs": rel_pairs,
        "cross_layer_peer_files": rel_peers,
        "scoped_context": bundle.get("scoped_context", {}),
        "prefiltered": prefiltered,
    }
    if needs_spec and bundle.get("spec"):
        out["spec"] = bundle["spec"]
    return out


def prefilter_candidates(
    repo_root: Path | None,
    input_paths: list[Path],
    *,
    base: str | None = None,
    out_path: Path | None = None,
    bundle_path: Path | None = None,
    write_judge_bundle: bool = True,
) -> tuple[dict[str, Any], Path | None]:
    """Stage 2 deterministic prefilter: location check, ground-truth slice, dedupe, SEC-1 dismissed filter."""
    ctx = RunContext.resolve(repo_root, explicit_base=base)
    root = ctx.repo_root
    policy = ctx.policy

    raw_items, malformed_files = _load_all_inputs_with_errors(input_paths, repo_root=root)
    valid_items: list[dict[str, Any]] = []
    invalid_locations: list[dict[str, Any]] = []
    file_lines_cache: dict[str, list[str]] = {}
    source_total: dict[str, int] = {}
    source_invalid: dict[str, int] = {}

    for raw in raw_items:
        src_file = str(raw.get("_source_file") or "")
        if src_file:
            source_total[src_file] = source_total.get(src_file, 0) + 1
        clean_raw = _strip_internal_meta(raw)
        raw_rel = _extract_raw_file_path(raw)
        if not raw_rel:
            if src_file:
                source_invalid[src_file] = source_invalid.get(src_file, 0) + 1
            invalid_locations.append({"reason": "missing file path", "raw": clean_raw})
            continue
        resolved_pair = _resolve_and_read_file_lines_safe(root, raw_rel)
        if resolved_pair is None:
            if src_file:
                source_invalid[src_file] = source_invalid.get(src_file, 0) + 1
            invalid_locations.append({"reason": f"file does not exist: {raw_rel}", "raw": clean_raw})
            continue
        rel_file, lines = resolved_pair
        file_lines_cache[rel_file] = lines
        try:
            start_line = int(raw.get("start_line") or raw.get("line") or 0)
            end_line = int(raw.get("end_line") or start_line)
        except (TypeError, ValueError):
            if src_file:
                source_invalid[src_file] = source_invalid.get(src_file, 0) + 1
            invalid_locations.append({"reason": "non-integer line number", "raw": clean_raw})
            continue
        if start_line < 1 or start_line > len(lines):
            if src_file:
                source_invalid[src_file] = source_invalid.get(src_file, 0) + 1
            invalid_locations.append(
                {
                    "reason": f"start_line {start_line} out of range 1..{len(lines)} for {rel_file}",
                    "raw": clean_raw,
                }
            )
            continue
        end_line = max(start_line, min(end_line, len(lines)))

        ctx_start = max(1, start_line - 2)
        ctx_end = min(len(lines), end_line + 2)
        verified_snippet = "\n".join(
            f"{ln}: {lines[ln - 1]}" for ln in range(ctx_start, ctx_end + 1)
        )

        item = dict(clean_raw)
        item["file"] = rel_file
        item["start_line"] = start_line
        item["end_line"] = end_line
        item["verified_source_snippet"] = verified_snippet
        subagent = str(item.get("subagent_id") or "unknown")
        item["corroborated_by"] = sorted(set([subagent] + _coerce_str_list(item.get("corroborated_by"))))
        rule_ids = _collect_rule_ids(item)
        item["related_rule_ids"] = rule_ids
        if not item.get("related_rule_id") and rule_ids:
            item["related_rule_id"] = rule_ids[0]
        snippets = list(dict.fromkeys(_coerce_str_list(item.get("evidence_snippets"))))
        if snippets or "evidence_snippets" in item:
            item["evidence_snippets"] = snippets
        valid_items.append(item)

    # Deduplicate overlapping suspicions (preserving rule IDs, evidence snippets, and re-slicing source)
    deduped: list[dict[str, Any]] = []
    deduped_merged_count = 0
    for item in valid_items:
        merged = False
        for existing in deduped:
            if _are_duplicates(existing, item):
                prev_start = int(existing["start_line"])
                prev_end = int(existing["end_line"])
                new_start = min(prev_start, int(item["start_line"]))
                new_end = max(prev_end, int(item["end_line"]))
                existing["start_line"] = new_start
                existing["end_line"] = new_end
                existing["corroborated_by"] = sorted(
                    set(existing.get("corroborated_by", [])) | set(item.get("corroborated_by", []))
                )
                merged_rules = sorted(set(_collect_rule_ids(existing)) | set(_collect_rule_ids(item)))
                existing["related_rule_ids"] = merged_rules
                if not existing.get("related_rule_id") and merged_rules:
                    existing["related_rule_id"] = merged_rules[0]
                merged_snippets = list(
                    dict.fromkeys(
                        _coerce_str_list(existing.get("evidence_snippets"))
                        + _coerce_str_list(item.get("evidence_snippets"))
                    )
                )
                if merged_snippets:
                    existing["evidence_snippets"] = merged_snippets
                if len(str(item.get("trigger_path", ""))) > len(str(existing.get("trigger_path", ""))):
                    existing["trigger_path"] = item["trigger_path"]
                if not str(existing.get("suggested_fix", "")).strip() and str(item.get("suggested_fix", "")).strip():
                    existing["suggested_fix"] = item["suggested_fix"]
                # Preserve alternate merged title/category so the judge never loses a merged claim
                primary_title = str(existing.get("title", "")).strip()
                alt_title = str(item.get("title", "")).strip()
                if alt_title and alt_title != primary_title:
                    merged_titles = _coerce_str_list(existing.get("merged_titles"))
                    if alt_title not in merged_titles:
                        merged_titles.append(alt_title)
                    existing["merged_titles"] = merged_titles
                primary_cat = str(existing.get("category", "")).strip().lower()
                alt_cat = str(item.get("category", "")).strip().lower()
                if alt_cat and alt_cat != primary_cat:
                    merged_cats = _coerce_str_list(existing.get("merged_categories"))
                    if primary_cat and primary_cat not in merged_cats:
                        merged_cats.append(primary_cat)
                    if alt_cat not in merged_cats:
                        merged_cats.append(alt_cat)
                    existing["merged_categories"] = merged_cats
                if new_start != prev_start or new_end != prev_end:
                    lines = file_lines_cache.get(existing["file"])
                    if lines:
                        ctx_start = max(1, new_start - 2)
                        ctx_end = min(len(lines), new_end + 2)
                        existing["verified_source_snippet"] = "\n".join(
                            f"{ln}: {lines[ln - 1]}" for ln in range(ctx_start, ctx_end + 1)
                        )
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

    schema_warnings: list[dict[str, Any]] = []
    for src_file, total_cnt in sorted(source_total.items()):
        inv_cnt = source_invalid.get(src_file, 0)
        if total_cnt > 0 and inv_cnt == total_cnt:
            schema_warnings.append(
                {
                    "path": src_file,
                    "dropped_count": inv_cnt,
                    "total_count": total_cnt,
                    "message": (
                        f"100% of items ({inv_cnt}/{total_cnt}) dropped as invalid_location; "
                        "check candidate JSON schema (expected `file` and 1-based `start_line`)."
                    ),
                }
            )
    schema_warning_paths = [w["path"] for w in schema_warnings]

    malformed_paths = [m["path"] for m in malformed_files]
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
            "malformed_input_count": len(malformed_files),
            "malformed_input_files": malformed_paths,
            "schema_warning_files": schema_warning_paths,
        },
        "malformed_inputs": malformed_files,
        "schema_warnings": schema_warnings,
        "filtered_by_policy": filtered_by_policy,
        "invalid_locations": invalid_locations,
        "candidates": surviving,
    }

    if bundle_path and write_judge_bundle:
        resolved_bundle = bundle_path if bundle_path.is_absolute() else (root / bundle_path)
        bundles_dir = resolved_bundle.parent / "bundles"
        judge_dest = bundles_dir / "aicr-judge.json"
        if not surviving:
            judge_dest.unlink(missing_ok=True)
        elif resolved_bundle.is_file():
            try:
                bundle_data = json.loads(resolved_bundle.read_text(encoding="utf-8", errors="replace"))
                if isinstance(bundle_data, dict):
                    judge_bundle = slice_bundle_for_judge(
                        bundle_data, payload, bundles_dir=bundles_dir
                    )
                    judge_dest.parent.mkdir(parents=True, exist_ok=True)
                    judge_dest.write_text(
                        json.dumps(judge_bundle, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8",
                        newline="\n",
                    )
                    payload["judge_bundle_path"] = _format_rel_or_posix(judge_dest, root)
            except (OSError, ValueError):
                pass

    written: Path | None = None
    if out_path:
        written = out_path if out_path.is_absolute() else (root / out_path)
        written.parent.mkdir(parents=True, exist_ok=True)
        written.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return payload, written


def _build_review_sarif(findings: list[dict[str, Any]]) -> dict[str, Any]:
    items: list[SarifItem] = []
    for item in findings:
        rule_id = str(item.get("related_rule_id") or f"aicr/{item.get('category', 'general')}")
        sev = _normalize_severity(item.get("severity"))
        level = "error" if sev in ("P0", "P1") else "warning"
        start_ln = max(1, int(item.get("start_line", 1)))
        end_ln = max(start_ln, int(item.get("end_line", start_ln)))
        items.append(
            SarifItem(
                rule_id=rule_id,
                level=level,
                message=(
                    f"[{sev} | {item.get('confidence', 0)}%] {item.get('title', '')}\n"
                    f"Trigger: {item.get('trigger_path', '')}\n"
                    f"Suggested fix: {item.get('suggested_fix', '')}"
                ),
                file=str(item.get("file", "")),
                start_line=start_ln,
                end_line=end_ln,
                properties={
                    "severity": sev,
                    "confidence": int(item.get("confidence", 0)),
                    "category": item.get("category", ""),
                },
            )
        )
    return build_sarif_document(items, tool_name="veriloop-aicr", information_uri=None)


def _render_markdown(report: dict[str, Any], repo_root: Path) -> str:
    cov = report["coverage"]
    lines: list[str] = [
        f"# Veriloop `aicr` Review Report (Risk: {report['risk_level']})",
        "",
        "## Coverage & Policy Provenance",
        f"- **Review Mode**: `{report.get('review_mode', 'diff')}`",
        f"- **Policy Source**: `{cov['policy_source']}`",
        (
            f"- **Audited Files**: {cov['audited_files_count']}"
            if report.get("review_mode") == "audit" and "audited_files_count" in cov
            else f"- **Changed Files**: {cov['changed_files_count']}"
        ),
        f"- **Inline Strong Signals**: {cov['inline_count']} (budget cap: {cov['max_inline_comments']})",
        f"- **Manual Confirmation (Collapsible)**: {cov['collapsible_count']}",
        f"- **Filtered (Falsified / Duplicate / Inconclusive / Policy Dismissed / Low Confidence / Invalid Line)**: "
        f"{cov['falsified_count']} falsified, {cov.get('duplicate_count', 0)} duplicate, "
        f"{cov.get('inconclusive_count', 0)} inconclusive, {cov['policy_filtered_count']} policy-dismissed, "
        f"{cov['dropped_low_confidence_count']} low-confidence/P3, {cov['invalid_location_count']} invalid-location",
    ]
    if cov.get("policy_modified_in_diff"):
        policy_src = str(cov.get("policy_source") or "")
        if "first-init" in policy_src or "no-base" in policy_src:
            lines.append(
                f"- **SEC-1 Notice**: Policy file added/modified in current diff "
                f"(`{', '.join(cov['policy_modified_in_diff'])}`); base ref has no `.veriloop/` policy yet, "
                f"so working-tree policy was loaded (`{policy_src}`). Strict base-branch enforcement activates after merge."
            )
        elif "working_tree" in policy_src:
            lines.append(
                f"- **SEC-1 Notice**: Policy file modified in current diff "
                f"(`{', '.join(cov['policy_modified_in_diff'])}`); policy loaded from working tree (`{policy_src}`)."
            )
        else:
            lines.append(
                f"- **SEC-1 Alert**: Policy file modified in current diff "
                f"(`{', '.join(cov['policy_modified_in_diff'])}`); review executed against base policy (`{policy_src}`)."
            )
    if cov.get("malformed_input_files"):
        lines.append(
            f"- **Malformed Input Files (Skipped)**: "
            f"`{', '.join(cov['malformed_input_files'])}`"
        )
    if cov.get("schema_warning_files"):
        lines.append(
            f"- **Schema Drift Warning (100% Invalid Locations)**: "
            f"`{', '.join(cov['schema_warning_files'])}` — verify candidate JSON uses `file` and 1-based `start_line`."
        )
    if cov.get("missing_candidate_ids"):
        pref_total = cov.get("prefiltered_count")
        total_str = str(pref_total) if pref_total is not None else str(len(cov["missing_candidate_ids"]))
        lines.append(
            f"- **Incomplete Judge Coverage Warning**: {len(cov['missing_candidate_ids'])} of {total_str} "
            f"prefiltered candidate(s) missing from judge output "
            f"(`{', '.join(cov['missing_candidate_ids'])}`)."
        )
    if cov.get("failed_roles"):
        failed_summary = ", ".join(
            f"`{role}` ({err})" for role, err in sorted(cov["failed_roles"].items())
        )
        lines.append(f"- **Failed Reviewer Roles (Partial Coverage)**: {failed_summary}")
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
            if item.get("trigger_path") or item.get("suggested_fix"):
                lines.append("  <details>")
                lines.append("  <summary>Details (Trigger Path &amp; Suggested Fix)</summary>")
                lines.append("")
                if item.get("trigger_path"):
                    lines.append(f"  - **Trigger Path**: {item['trigger_path']}")
                if item.get("suggested_fix"):
                    lines.append(f"  - **Suggested Fix**: {item['suggested_fix']}")
                lines.append("")
                lines.append("  </details>")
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


def _resolve_trusted_review_mode(
    root: Path,
    explicit_mode: str | None,
    bundle_path: Path | None,
) -> str:
    if explicit_mode and explicit_mode.strip():
        return explicit_mode.strip().lower()
    if bundle_path is not None:
        resolved_b = bundle_path if bundle_path.is_absolute() else (root / bundle_path)
        if resolved_b.is_file():
            try:
                data = json.loads(resolved_b.read_text(encoding="utf-8", errors="replace"))
                if isinstance(data, dict) and isinstance(data.get("review_mode"), str):
                    cand = data["review_mode"].strip().lower()
                    if cand in ("diff", "incremental", "audit"):
                        return cand
            except (OSError, ValueError):
                pass
    return "diff"


def _discover_prefiltered_payload(
    root: Path,
    prefiltered_path: Path | None,
    bundle_path: Path | None,
    input_paths: list[Path],
) -> dict[str, Any] | None:
    """Locate Stage 2 prefiltered payload for Stage 4 candidate completeness checks (VL-M7)."""
    candidates_to_check: list[tuple[Path, bool]] = []
    if prefiltered_path is not None:
        resolved_p = prefiltered_path if prefiltered_path.is_absolute() else (root / prefiltered_path)
        candidates_to_check.append((resolved_p, False))
    elif bundle_path is not None:
        resolved_b = bundle_path if bundle_path.is_absolute() else (root / bundle_path)
        candidates_to_check.append((resolved_b.parent / "bundles" / "aicr-judge.json", True))
        candidates_to_check.append((resolved_b.parent / "prefiltered.json", False))
        candidates_to_check.append((resolved_b.parent / "prefiltered-candidates.json", False))
    elif input_paths:
        first = input_paths[0]
        if not first.exists() and not first.is_absolute() and (root / first).exists():
            first = root / first
        parent = first if first.is_dir() else first.parent
        candidates_to_check.append((parent / "prefiltered.json", False))
        candidates_to_check.append((parent / "prefiltered-candidates.json", False))
        reports_dir = root / REPORTS_DIR_REL
        try:
            parent_res = parent.resolve()
            reports_res = reports_dir.resolve()
            in_reports_subdir = parent_res != reports_res and parent_res.is_relative_to(reports_res)
        except OSError:
            in_reports_subdir = False
        if in_reports_subdir:
            candidates_to_check.append((reports_dir / "prefiltered.json", False))
            candidates_to_check.append((reports_dir / "prefiltered-candidates.json", False))

    for cand_path, is_judge_bundle in candidates_to_check:
        if not cand_path.is_file():
            continue
        try:
            data = json.loads(cand_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if is_judge_bundle:
            pf = data.get("prefiltered")
            if isinstance(pf, dict) and isinstance(pf.get("candidates"), list):
                return pf
        elif data.get("stage") == "prefilter" and isinstance(data.get("candidates"), list):
            return data
    return None


def render_report(
    repo_root: Path | None,
    input_paths: list[Path],
    *,
    base: str | None = None,
    md_path: Path | None = None,
    sarif_path: Path | None = None,
    out_json_path: Path | None = None,
    update_state: bool = True,
    failed_roles: dict[str, str] | None = None,
    review_mode: str | None = None,
    bundle_path: Path | None = None,
    prefiltered_path: Path | None = None,
) -> dict[str, Any]:
    """Stage 4 deterministic synthesizer: threshold triage, display budget, Markdown/SARIF, state update."""
    ctx = RunContext.resolve(repo_root, explicit_base=base)
    root = ctx.repo_root
    resolved_base = ctx.base_ref
    changes = ctx.changes
    policy = ctx.policy

    effective_mode = _resolve_trusted_review_mode(root, review_mode, bundle_path)
    is_audit = effective_mode == "audit"

    review_cfg = policy.profile_cfg.review
    inline_thresh = review_cfg.confidence_inline_threshold
    p0_p1_floor = review_cfg.p0_p1_confidence_floor
    collapse_floor = review_cfg.confidence_collapse_floor
    max_inline = review_cfg.audit_max_findings if is_audit else review_cfg.max_inline_comments
    max_retries = policy.profile_cfg.loop.max_auto_fix_retries

    raw_items, malformed_files = _load_all_inputs_with_errors(input_paths, repo_root=root)

    # VL-M7: Stage 2 -> Stage 4 candidate ID completeness verification
    prefiltered_payload = _discover_prefiltered_payload(root, prefiltered_path, bundle_path, input_paths)
    prefiltered_count: int | None = None
    missing_candidate_ids: list[str] = []
    if prefiltered_payload is not None:
        expected_ids: list[str] = []
        for cand in prefiltered_payload.get("candidates") or []:
            if isinstance(cand, dict):
                cid = str(cand.get("candidate_id") or cand.get("id") or "").strip()
                if cid:
                    expected_ids.append(cid)
        prefiltered_count = len(expected_ids)
        seen_ids: set[str] = set()
        for raw in raw_items:
            for id_key in ("candidate_id", "id"):
                val = str(raw.get(id_key) or "").strip()
                if val:
                    seen_ids.add(val)
        missing_candidate_ids = [cid for cid in expected_ids if cid not in seen_ids]
        # Carry forward any malformed Stage 1 candidate files and schema warnings from prefilter
        seen_malformed = {m["path"] for m in malformed_files}
        for prev_m in prefiltered_payload.get("malformed_inputs") or []:
            if isinstance(prev_m, dict) and prev_m.get("path") and prev_m["path"] not in seen_malformed:
                malformed_files.append(
                    {
                        "path": str(prev_m["path"]),
                        "role": str(prev_m.get("role") or Path(str(prev_m["path"])).stem),
                        "error": str(prev_m.get("error") or "malformed JSON"),
                    }
                )
                seen_malformed.add(str(prev_m["path"]))

    schema_warning_files: list[str] = []
    if prefiltered_payload is not None:
        for prev_sw in prefiltered_payload.get("schema_warnings") or []:
            if isinstance(prev_sw, dict) and prev_sw.get("path"):
                sw_path = str(prev_sw["path"])
                if sw_path not in schema_warning_files:
                    schema_warning_files.append(sw_path)

    effective_failed_roles: dict[str, str] = dict(failed_roles or {})
    for mf in malformed_files:
        role_key = mf["role"] or mf["path"]
        if role_key in effective_failed_roles:
            role_key = mf["path"]
        effective_failed_roles[role_key] = f"malformed input ({mf['path']}): {mf['error']}"

    inline_candidates: list[dict[str, Any]] = []
    collapsible: list[dict[str, Any]] = []

    falsified_count = 0
    duplicate_count = 0
    inconclusive_count = 0
    policy_filtered_count = 0
    invalid_location_count = 0
    dropped_low_conf_count = 0
    render_source_total: dict[str, int] = {}
    render_source_invalid: dict[str, int] = {}

    for raw in raw_items:
        src_file = str(raw.get("_source_file") or "")
        # VL-H7: Strict allowlist — ONLY explicit `"confirmed"` enters the confirmed/SARIF/state flow
        raw_verdict = raw.get("status") if raw.get("status") is not None else raw.get("verdict")
        verdict = str(raw_verdict or "").lower().strip()
        if verdict in ("falsified", "rejected", "dismissed"):
            falsified_count += 1
            continue
        if verdict in ("duplicate", "merged"):
            duplicate_count += 1
            continue
        if verdict != "confirmed":
            inconclusive_count += 1
            continue

        if src_file:
            render_source_total[src_file] = render_source_total.get(src_file, 0) + 1
        raw_rel = _extract_raw_file_path(raw)
        resolved_pair = _resolve_and_read_file_lines_safe(root, raw_rel) if raw_rel else None
        if not raw_rel or resolved_pair is None:
            if src_file:
                render_source_invalid[src_file] = render_source_invalid.get(src_file, 0) + 1
            invalid_location_count += 1
            continue
        rel_file, lines = resolved_pair
        try:
            start_line = int(raw.get("start_line") or raw.get("line") or 0)
            end_line = int(raw.get("end_line") or start_line)
        except (TypeError, ValueError):
            if src_file:
                render_source_invalid[src_file] = render_source_invalid.get(src_file, 0) + 1
            invalid_location_count += 1
            continue
        if start_line < 1 or start_line > len(lines):
            if src_file:
                render_source_invalid[src_file] = render_source_invalid.get(src_file, 0) + 1
            invalid_location_count += 1
            continue
        end_line = max(start_line, min(end_line, len(lines)))

        # Final SEC-1 defense: always filter against base dismissed.md even if prefilter was bypassed
        if _match_dismissed(policy, {**raw, "file": rel_file}):
            policy_filtered_count += 1
            continue

        sev = _normalize_severity(raw.get("severity"))
        try:
            conf = int(raw.get("confidence", 0))
        except (TypeError, ValueError):
            conf = 0
        conf = max(0, min(100, conf))

        rule_ids = _collect_rule_ids(raw)
        primary_rule = raw.get("related_rule_id")
        if (primary_rule is None or not str(primary_rule).strip()) and rule_ids:
            primary_rule = rule_ids[0]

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
            "related_rule_id": primary_rule,
            "related_rule_ids": rule_ids,
            "corroborated_by": _coerce_str_list(raw.get("corroborated_by")),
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

    for src_file, total_cnt in sorted(render_source_total.items()):
        if total_cnt > 0 and render_source_invalid.get(src_file, 0) == total_cnt:
            if src_file not in schema_warning_files:
                schema_warning_files.append(src_file)

    has_p0_p1 = any(item["severity"] in ("P0", "P1") for item in inline_candidates)
    if has_p0_p1 or policy.policy_modified_in_diff:
        risk_level = "HIGH"
    elif inline_candidates or collapsible or effective_failed_roles or missing_candidate_ids or schema_warning_files:
        risk_level = "MEDIUM"
    else:
        risk_level = "LOW"

    # VL-L3: Do not falsely stamp `last_reviewed_sha = HEAD` when reviewed files have uncommitted edits
    dirty_paths = {
        p for p in get_dirty_paths(root) if not p.startswith(f"{REPORTS_DIR_REL}/")
    }
    reviewed_paths = {c.path for c in changes} | {item["file"] for item in inline_candidates}
    working_tree_dirty = bool(dirty_paths & reviewed_paths) if reviewed_paths else bool(dirty_paths)

    newly_resolved: list[dict[str, Any]] = []
    if (
        update_state
        and not is_audit
        and not effective_failed_roles
        and not missing_candidate_ids
        and not schema_warning_files
    ):
        _, newly_resolved = reconcile_open_findings(
            root,
            inline_candidates,
            head_sha=get_head_sha(root),
            max_retries=max_retries,
            working_tree_dirty=working_tree_dirty,
        )

    audited_files_count: int | None = None
    if is_audit and bundle_path:
        resolved_b = bundle_path if bundle_path.is_absolute() else (root / bundle_path)
        if resolved_b.is_file():
            try:
                bdata = json.loads(resolved_b.read_text(encoding="utf-8", errors="replace"))
                if isinstance(bdata, dict) and isinstance(bdata.get("audit_files"), list):
                    audited_files_count = len(bdata["audit_files"])
            except (OSError, ValueError):
                pass

    coverage_dict: dict[str, Any] = {
        "policy_source": policy.policy_source,
        "policy_modified_in_diff": policy.policy_modified_in_diff,
        "changed_files_count": len(changes),
        "working_tree_dirty": working_tree_dirty,
        "inline_count": len(inline_comments),
        "overflow_count": len(overflow_comments),
        "collapsible_count": len(collapsible),
        "max_inline_comments": max_inline,
        "falsified_count": falsified_count,
        "duplicate_count": duplicate_count,
        "inconclusive_count": inconclusive_count,
        "policy_filtered_count": policy_filtered_count,
        "invalid_location_count": invalid_location_count,
        "dropped_low_confidence_count": dropped_low_conf_count,
        "malformed_input_files": [m["path"] for m in malformed_files],
        "schema_warning_files": schema_warning_files,
        "prefiltered_count": prefiltered_count,
        "missing_candidate_ids": missing_candidate_ids,
        "failed_roles": effective_failed_roles,
    }
    if audited_files_count is not None:
        coverage_dict["audited_files_count"] = audited_files_count

    report: dict[str, Any] = {
        "version": 1,
        "tool": "veriloop",
        "tool_version": __version__,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "review_mode": effective_mode,
        "head_sha": get_head_sha(root),
        "base_ref": resolved_base,
        "risk_level": risk_level,
        "coverage": coverage_dict,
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
