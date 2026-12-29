"""Gate 1: Architecture dependency boundaries, circular dependencies, and top-level dirs."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from veriloop.adapters import get_registered_adapters
from veriloop.config import ARCH_REL_PATH, PolicyBundle, match_glob
from veriloop.gates.base import Finding, GateResult
from veriloop.git_utils import DiffFile, list_top_level_dirs, list_tracked_and_untracked_files, to_posix


def _find_matching_brace_alts(pat: str, start: int) -> tuple[int, list[str]] | None:
    """Find matching `}` for `{...}` at `start` and split top-level comma alternatives."""
    depth = 0
    in_bracket = False
    alts: list[str] = []
    cur: list[str] = []
    i = start
    n = len(pat)
    while i < n:
        ch = pat[i]
        if in_bracket:
            cur.append(ch)
            if ch == "]":
                in_bracket = False
        elif ch == "[":
            in_bracket = True
            cur.append(ch)
        elif ch == "{":
            if depth > 0:
                cur.append(ch)
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                alts.append("".join(cur))
                return (i, alts) if len(alts) >= 2 else None
            cur.append(ch)
        elif ch == "," and depth == 1:
            alts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    return None


def _measure_glob_fragment(frag: str) -> tuple[int, int, int]:
    """Return `(literal_chars, wildcard_count, has_specific_token)` for a glob fragment."""
    literal_chars = 0
    wildcard_count = 0
    has_specific_token = 0
    i = 0
    n = len(frag)
    while i < n:
        ch = frag[i]
        if ch == "*":
            if i + 1 < n and frag[i + 1] == "*":
                wildcard_count += 2
                i += 2
            else:
                wildcard_count += 1
                i += 1
        elif ch == "?":
            wildcard_count += 1
            has_specific_token = 1
            i += 1
        elif ch == "[":
            end = frag.find("]", i + 1)
            if end != -1:
                inner = frag[i + 1 : end]
                if inner and inner != "!" and "[" not in inner and "/" not in inner and "..." not in inner:
                    wildcard_count += 1
                    has_specific_token = 1
                    i = end + 1
                    continue
            literal_chars += 1
            has_specific_token = 1
            i += 1
        elif ch == "{":
            brace = _find_matching_brace_alts(frag, i)
            if brace is not None:
                end_idx, alts = brace
                alt_stats = [_measure_glob_fragment(alt) for alt in alts]
                literal_chars += min(s[0] for s in alt_stats)
                wildcard_count += len(alts) + max(s[1] for s in alt_stats)
                has_specific_token = 1
                i = end_idx + 1
                continue
            literal_chars += 1
            has_specific_token = 1
            i += 1
        elif ch == "/":
            i += 1
        else:
            literal_chars += 1
            has_specific_token = 1
            i += 1
    return literal_chars, wildcard_count, has_specific_token


def _pattern_specificity(pattern: str) -> tuple[int, int, int, int]:
    """Score a POSIX glob pattern by specificity (higher is more specific)."""
    pat = to_posix(pattern)
    segments = [seg for seg in pat.split("/") if seg]
    literal_prefix_segments = 0
    for seg in segments:
        if any(ch in seg for ch in "*?[{"):
            break
        literal_prefix_segments += 1
    literal_chars, wildcard_count, has_specific_token = _measure_glob_fragment(pat)
    not_wildcard_only = 1 if (literal_chars > 0 or has_specific_token > 0) else 0
    return (not_wildcard_only, literal_prefix_segments, literal_chars, -wildcard_count)


def _resolve_module(rel_path: str, modules: list[dict[str, Any]]) -> dict[str, Any] | None:
    posix = to_posix(rel_path)
    best_mod: dict[str, Any] | None = None
    best_score: tuple[int, int, int, int, int] | None = None
    for mod_idx, mod in enumerate(modules):
        patterns = [str(p) for p in mod.get("paths", [])]
        for pat in patterns:
            if pat and match_glob(posix, pat):
                score = (*_pattern_specificity(pat), -mod_idx)
                if best_score is None or score > best_score:
                    best_score = score
                    best_mod = mod
    return best_mod


def _find_cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Find elementary directed cycles between modules via deterministic DFS."""
    visited: set[str] = set()
    in_stack: set[str] = set()
    stack: list[str] = []
    cycles: list[list[str]] = []
    seen_canonical: set[tuple[str, ...]] = set()

    def dfs(node: str) -> None:
        visited.add(node)
        in_stack.add(node)
        stack.append(node)
        for nxt in sorted(graph.get(node, ())):
            if nxt not in visited:
                dfs(nxt)
            elif nxt in in_stack:
                idx = stack.index(nxt)
                cyc = stack[idx:]
                # Canonicalize rotation so A->B->A is reported once
                min_pos = min(range(len(cyc)), key=lambda i: cyc[i])
                canon = tuple(cyc[min_pos:] + cyc[:min_pos])
                if canon not in seen_canonical:
                    seen_canonical.add(canon)
                    cycles.append(list(canon) + [canon[0]])
        stack.pop()
        in_stack.remove(node)

    for node in sorted(graph):
        if node not in visited:
            dfs(node)
    return cycles


def run_gate1(
    repo_root: Path,
    policy: PolicyBundle,
    changes: list[DiffFile],
    *,
    mode: str = "fast",
    all_files: list[str] | None = None,
) -> GateResult:
    """Execute Gate 1 (Architecture boundaries + cycles + registered top-level dirs)."""
    gate_name = "gate-1-architecture"
    arch = policy.architecture
    if not arch:
        return GateResult(
            gate=gate_name,
            status="skipped",
            summary=f"Skipped (no {ARCH_REL_PATH} configured; tier={policy.tier}).",
        )

    repo_files = all_files if all_files is not None else list_tracked_and_untracked_files(repo_root)
    findings: list[Finding] = []
    metadata: dict[str, Any] = {"adapters": []}

    # 1. Check unregistered top-level directories
    registered_dirs = {str(d).strip("/") for d in arch.get("registered_top_dirs", []) if str(d).strip()}
    if registered_dirs:
        if mode == "full":
            dirs_to_check = list_top_level_dirs(repo_root, repo_files)
        else:
            dirs_to_check = list_top_level_dirs(
                repo_root, [c.path for c in changes if not c.is_deleted]
            )
        for top_dir in sorted(dirs_to_check):
            if top_dir not in registered_dirs:
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="arch:unregistered-top-dir",
                        level="WARNING",
                        file=f"{top_dir}/",
                        line=1,
                        message=f"Top-level directory '{top_dir}/' is not registered in architecture.yaml.",
                        remediation_hint=(
                            f"Move files into an existing module or explicitly register '{top_dir}' "
                            f"under `registered_top_dirs` in {ARCH_REL_PATH} after human confirmation."
                        ),
                        related_docs=[ARCH_REL_PATH],
                        escalate_to_signoff=True,
                        owners=policy.resolve_owners(f"{top_dir}/"),
                    )
                )

    # 2. Extract imports via registered LanguageAdapters & check module boundaries
    modules = [m for m in arch.get("modules", []) if isinstance(m, dict)]
    if not modules:
        status = "warn" if findings else "pass"
        return GateResult(
            gate=gate_name,
            status=status,
            findings=findings,
            summary="No module boundaries configured; checked top-level directories only.",
            metadata=metadata,
        )

    adapters = get_registered_adapters()
    supported_exts = tuple(ext for a in adapters for ext in a.extensions)
    source_file_count = (
        sum(1 for f in repo_files if to_posix(f).endswith(supported_exts))
        if supported_exts
        else len(repo_files)
    )
    raw_graph_limit = arch.get("fast_full_graph_max_source_files", 600)
    try:
        fast_full_graph_max = (
            600 if isinstance(raw_graph_limit, bool) else max(1, int(raw_graph_limit))
        )
    except (TypeError, ValueError):
        fast_full_graph_max = 600

    raw_aliases = arch.get("path_aliases")
    path_aliases: dict[str, str] = {}
    if isinstance(raw_aliases, dict):
        for k, v in raw_aliases.items():
            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                path_aliases[k.strip()] = v.strip()

    raw_detect_file_cycles = arch.get("detect_file_cycles", True)
    detect_file_cycles = raw_detect_file_cycles if isinstance(raw_detect_file_cycles, bool) else True

    raw_file_cycle_level = arch.get("file_cycle_level", "WARNING")
    file_cycle_level = (
        raw_file_cycle_level.strip().upper()
        if isinstance(raw_file_cycle_level, str)
        and raw_file_cycle_level.strip().upper() in ("ERROR", "WARNING")
        else "WARNING"
    )

    changed_existing = [c.path for c in changes if not c.is_deleted and (repo_root / c.path).is_file()]
    # In fast mode scan full repo for small/medium projects (<=600 source files) so cycles are caught,
    # while only flagging boundary errors on changed files unless mode == 'full'.
    scan_all_for_graph = mode == "full" or source_file_count <= fast_full_graph_max
    scan_targets = repo_files if scan_all_for_graph else changed_existing
    report_scope = {to_posix(p) for p in (repo_files if mode == "full" else changed_existing)}

    module_graph: dict[str, set[str]] = defaultdict(set)
    edges_by_pair: dict[tuple[str, str], list[tuple[str, int, str]]] = defaultdict(list)
    intra_file_graphs: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    intra_file_edges: dict[tuple[str, str, str], list[tuple[str, int, str]]] = defaultdict(list)

    for adapter in adapters:
        if not adapter.supports(scan_targets):
            continue
        if path_aliases and getattr(adapter, "supports_path_aliases", False):
            scan_res = adapter.extract_imports(
                repo_root, scan_targets, repo_files, path_aliases=path_aliases
            )
        else:
            scan_res = adapter.extract_imports(repo_root, scan_targets, repo_files)
        metadata["adapters"].append(
            {
                "name": scan_res.adapter_name,
                "mode": scan_res.mode,
                "edges": len(scan_res.edges),
                "notes": scan_res.notes,
            }
        )
        for edge in scan_res.edges:
            src_file = to_posix(edge.source_file)
            dst_file = to_posix(edge.target_file)
            if not src_file or not dst_file or src_file == dst_file:
                continue
            src_mod = _resolve_module(src_file, modules)
            dst_mod = _resolve_module(dst_file, modules)
            if not src_mod or not dst_mod:
                continue
            src_name = str(src_mod.get("name", ""))
            dst_name = str(dst_mod.get("name", ""))
            if not src_name or not dst_name:
                continue
            if src_name == dst_name:
                if detect_file_cycles:
                    intra_file_graphs[src_name][src_file].add(dst_file)
                    intra_file_edges[(src_name, src_file, dst_file)].append(
                        (src_file, edge.line, edge.raw_import)
                    )
                continue

            module_graph[src_name].add(dst_name)
            edges_by_pair[(src_name, dst_name)].append((src_file, edge.line, edge.raw_import))

            allow_raw = src_mod.get("allow_imports_from")
            forbid_raw = src_mod.get("forbid_imports_from")
            allow_set = {str(a) for a in allow_raw} if isinstance(allow_raw, list) else None
            forbid_set = {str(f) for f in forbid_raw} if isinstance(forbid_raw, list) else set()

            is_forbidden = dst_name in forbid_set
            is_not_allowed = allow_set is not None and dst_name not in allow_set
            if (is_forbidden or is_not_allowed) and src_file in report_scope:
                related = [ARCH_REL_PATH]
                adr_doc = src_mod.get("adr")
                if isinstance(adr_doc, str) and adr_doc.strip():
                    related.append(adr_doc.strip())
                adr_hint = f" See {adr_doc} and {ARCH_REL_PATH}." if adr_doc else f" See {ARCH_REL_PATH}."
                if is_forbidden:
                    rule_id = f"arch:forbid-{src_name}-to-{dst_name}"
                    hint = (
                        f"Remove or invert the forbidden dependency from '{src_name}' to '{dst_name}' "
                        f"via an interface/port or shared module.{adr_hint}"
                    )
                else:
                    rule_id = f"arch:no-{src_name}-to-{dst_name}"
                    hint = (
                        f"Invert the dependency using an interface/port in '{src_name}' or move shared "
                        f"logic to an allowed module ({', '.join(sorted(allow_set or set())) or 'none'}).{adr_hint}"
                    )
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id=rule_id,
                        level="ERROR",
                        file=src_file,
                        line=edge.line,
                        message=(
                            f"Module '{src_name}' must not import from '{dst_name}' "
                            f"({edge.raw_import} -> {dst_file})."
                        ),
                        remediation_hint=hint,
                        related_docs=related,
                        escalate_to_signoff=False,
                        owners=policy.resolve_owners(src_file),
                    )
                )

    # 3. Circular module dependency detection
    for cycle in _find_cycles(module_graph):
        cycle_edges: list[tuple[str, int, str]] = []
        for i in range(len(cycle) - 1):
            cycle_edges.extend(edges_by_pair.get((cycle[i], cycle[i + 1]), []))
        scoped_edges = [e for e in cycle_edges if e[0] in report_scope]
        if mode == "fast" and report_scope and not scoped_edges:
            continue
        sample_file, sample_line, _ = (
            scoped_edges[0]
            if scoped_edges
            else (cycle_edges[0] if cycle_edges else (ARCH_REL_PATH, 1, ""))
        )
        chain = " -> ".join(cycle)
        findings.append(
            Finding(
                gate=gate_name,
                rule_id="arch:circular-module-dependency",
                level="ERROR",
                file=sample_file,
                line=sample_line,
                message=f"Circular module dependency detected: {chain}.",
                remediation_hint=(
                    f"Break the cycle ({chain}) by extracting shared types/interfaces into a lower layer "
                    f"allowed by {ARCH_REL_PATH}."
                ),
                related_docs=[ARCH_REL_PATH],
                escalate_to_signoff=False,
                owners=policy.resolve_owners(sample_file),
            )
        )

    # 4. Intra-module circular file dependency detection
    if detect_file_cycles:
        for mod_name in sorted(intra_file_graphs):
            file_graph = intra_file_graphs[mod_name]
            for cycle in _find_cycles(file_graph):
                if len(cycle) < 3:
                    continue
                cycle_edges: list[tuple[str, int, str]] = []
                for i in range(len(cycle) - 1):
                    cycle_edges.extend(
                        intra_file_edges.get((mod_name, cycle[i], cycle[i + 1]), [])
                    )
                scoped_edges = [e for e in cycle_edges if e[0] in report_scope]
                if mode == "fast" and not scoped_edges:
                    continue
                sample_file, sample_line, _ = (
                    scoped_edges[0]
                    if scoped_edges
                    else (cycle_edges[0] if cycle_edges else (cycle[0], 1, ""))
                )
                chain = " -> ".join(cycle)
                findings.append(
                    Finding(
                        gate=gate_name,
                        rule_id="arch:circular-file-dependency",
                        level=file_cycle_level,
                        file=sample_file,
                        line=sample_line,
                        message=(
                            f"Circular file dependency detected within module '{mod_name}': {chain}."
                        ),
                        remediation_hint=(
                            f"Break the intra-module file cycle ({chain}) by extracting shared types "
                            f"or helpers into a leaf file with no back-imports (see {ARCH_REL_PATH})."
                        ),
                        related_docs=[ARCH_REL_PATH],
                        escalate_to_signoff=False,
                        owners=policy.resolve_owners(sample_file),
                    )
                )

    errors = sum(1 for f in findings if f.level == "ERROR")
    warnings = sum(1 for f in findings if f.level == "WARNING")
    status = "fail" if errors else ("warn" if warnings else "pass")
    adapter_summary = ", ".join(f"{a['name']}({a['mode']})" for a in metadata["adapters"]) or "none"
    return GateResult(
        gate=gate_name,
        status=status,
        findings=findings,
        summary=f"Checked module boundaries & cycles ({adapter_summary}): {errors} error(s), {warnings} warning(s).",
        metadata=metadata,
    )
