"""TypeScript / JavaScript / SFC dependency adapter (dependency-cruiser bridge + Monorepo static fallback)."""

from __future__ import annotations

import json
import posixpath
import re
import shutil
import subprocess
from pathlib import Path

from veriloop.adapters.base import AdapterScanResult, ImportEdge
from veriloop.git_utils import to_posix

JS_TS_EXTENSIONS: tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte")
_SFC_EXTENSIONS: tuple[str, ...] = (".vue", ".svelte")
_JS_SKIP_DIRS: frozenset[str] = frozenset(
    {"node_modules", "dist", "build", ".nuxt", ".next", ".output", ".vite", "coverage", ".git"}
)
_TSCONFIG_NAMES: tuple[str, ...] = ("tsconfig.app.json", "tsconfig.json", "jsconfig.json")
_VITE_CONFIG_NAMES: tuple[str, ...] = (
    "vite.config.ts",
    "vite.config.mts",
    "vite.config.js",
    "vite.config.mjs",
)

_IMPORT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""(?:^|[\s;])import\s+["']([^"']+)["']"""),
    re.compile(r"""(?:^|[\s;])import\s+(?:type\s+)?(?!["'])[^;]*?\s+from\s+["']([^"']+)["']"""),
    re.compile(r"""(?:^|[\s;])export\s+(?:type\s+)?(?!["'])[^;]*?\s+from\s+["']([^"']+)["']"""),
    re.compile(r"""\brequire\s*\(\s*["']([^"']+)["']\s*\)"""),
    re.compile(r"""\bimport\s*\(\s*["']([^"']+)["']\s*\)"""),
)

_SFC_TOKEN_RE = re.compile(
    r"(<!--[\s\S]*?-->)|(<script\b[^>]*>)([\s\S]*?)(</script>)",
    re.IGNORECASE,
)
_ALIAS_BLOCK_RE = re.compile(r"\balias\s*:\s*([{\[])")
_VITE_RESOLVE_CALL_RE = re.compile(r"""(?:path\.)?(?:resolve|join)\s*\(""")
_VITE_TARGET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""fileURLToPath\s*\(\s*new\s+URL\s*\(\s*["']([^"']+)["']\s*,\s*import\.meta\.url\s*\)\s*\)"""),
    re.compile(r"""new\s+URL\s*\(\s*["']([^"']+)["']\s*,\s*import\.meta\.url\s*\)\s*"""),
    re.compile(r"""^\s*["']([^"']+)["']"""),
)
_VITE_KEY_RE = re.compile(r"""^\s*(?:["']([^"']+)["']|([A-Za-z_@$][A-Za-z0-9_@$/-]*))\s*:\s*([\s\S]+)$""")
_JS_REGEX_PREV_KEYWORDS: frozenset[str] = frozenset(
    {"return", "case", "throw", "in", "of", "typeof", "void", "delete", "await", "yield", "else", "do", "new"}
)


def _can_start_js_regex(prev_token: str) -> bool:
    if not prev_token:
        return True
    if prev_token in _JS_REGEX_PREV_KEYWORDS:
        return True
    return prev_token[-1] in "([,{;:!&|?=+-*~%^<>}"


def _strip_js_comments_preserving_lines(source: str) -> str:
    """Remove `//` and `/* ... */` comments while preserving line numbers, strings, and regexes."""
    out: list[str] = []
    i = 0
    n = len(source)
    in_single = False
    in_double = False
    in_template = False
    last_token = ""
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if in_single:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
                last_token = "'"
            i += 1
        elif in_double:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_double = False
                last_token = '"'
            i += 1
        elif in_template:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "`":
                in_template = False
                last_token = "`"
            i += 1
        else:
            if ch == "/" and nxt == "/":
                while i < n and source[i] != "\n":
                    i += 1
            elif ch == "/" and nxt == "*":
                i += 2
                while i < n:
                    if source[i] == "*" and i + 1 < n and source[i + 1] == "/":
                        i += 2
                        break
                    if source[i] == "\n":
                        out.append("\n")
                    i += 1
            elif ch == "/" and _can_start_js_regex(last_token):
                j = i + 1
                in_class = False
                closed = False
                while j < n and source[j] != "\n":
                    rc = source[j]
                    if rc == "\\" and j + 1 < n and source[j + 1] != "\n":
                        j += 2
                        continue
                    if rc == "[":
                        in_class = True
                    elif rc == "]":
                        in_class = False
                    elif rc == "/" and not in_class:
                        j += 1
                        while j < n and source[j].isalpha():
                            j += 1
                        closed = True
                        break
                    j += 1
                if closed:
                    out.append(source[i:j])
                    i = j
                    last_token = ")"
                    continue
                out.append(ch)
                last_token = ch
                i += 1
            elif ch.isalpha() or ch in ("_", "$"):
                tok_start = i
                while i < n and (source[i].isalnum() or source[i] in ("_", "$")):
                    i += 1
                tok = source[tok_start:i]
                out.append(tok)
                last_token = tok
            else:
                if ch == "'":
                    in_single = True
                elif ch == '"':
                    in_double = True
                elif ch == "`":
                    in_template = True
                elif not ch.isspace():
                    last_token = ch
                out.append(ch)
                i += 1
    return "".join(out)


def _extract_sfc_scripts_preserving_lines(source: str) -> str:
    """Extract all `<script>` blocks from `.vue`/`.svelte` files while keeping exact line numbers."""
    chunks: list[str] = []
    pos = 0
    for match in _SFC_TOKEN_RE.finditer(source):
        if match.group(1) is not None:
            # HTML comment outside `<script>`: skip (newline count preserved at next boundary)
            continue
        body_start, body_end = match.span(3)
        chunks.append("\n" * source[pos:body_start].count("\n"))
        chunks.append(match.group(3))
        pos = body_end
    chunks.append("\n" * source[pos:].count("\n"))
    return "".join(chunks)


def _strip_jsonc_comments(raw: str) -> str:
    """Strip comments and trailing commas from tsconfig.json/jsconfig.json."""
    no_comments = _strip_js_comments_preserving_lines(raw)
    return re.sub(r",\s*([}\]])", r"\1", no_comments)


def _normalize_repo_rel(base_dir: str, rel_target: str) -> str | None:
    cleaned = to_posix(rel_target.strip())
    if not cleaned:
        return None
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        return None
    joined = posixpath.join(base_dir, cleaned) if base_dir else cleaned
    norm = to_posix(posixpath.normpath(joined))
    if norm.startswith("../"):
        return None
    return "" if norm == "." else norm


def _expand_alias_entry(alias_key: str, repo_target: str) -> list[tuple[str, list[str]]]:
    key = alias_key.strip()
    if not key:
        return []
    if "*" in key:
        return [(key, [repo_target])]
    clean_key = key.rstrip("/")
    clean_target = repo_target.rstrip("/")
    entries: list[tuple[str, list[str]]] = []
    if clean_key:
        entries.append((f"{clean_key}/*", [f"{clean_target}/*" if clean_target else "*"]))
        entries.append((clean_key, [clean_target]))
    return entries


def _infer_repo_root(cfg_path: Path, cfg_dir: str) -> Path:
    parts = [p for p in to_posix(cfg_dir).split("/") if p and p != "."]
    cur = cfg_path.parent
    for _ in parts:
        cur = cur.parent
    return cur


def _resolve_tsconfig_extends(
    cfg_path: Path,
    extends_spec: str,
    repo_root: Path,
) -> tuple[Path, str] | None:
    cleaned = to_posix(extends_spec.strip())
    if not cleaned or cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        return None
    if not cleaned.startswith(".") and not cleaned.endswith(".json"):
        return None
    candidates: list[Path] = [cfg_path.parent / cleaned]
    if not cleaned.endswith(".json"):
        candidates.append(cfg_path.parent / f"{cleaned}.json")
        candidates.append(cfg_path.parent / cleaned / "tsconfig.json")
    try:
        root_resolved = repo_root.resolve()
    except OSError:
        return None
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if not resolved.is_file():
            continue
        try:
            rel = resolved.relative_to(root_resolved)
        except ValueError:
            continue
        parent_dir = to_posix(rel.parent)
        return resolved, ("" if parent_dir == "." else parent_dir)
    return None


def _parse_tsconfig_file_raw(
    cfg_path: Path,
    cfg_dir: str,
    *,
    repo_root: Path | None = None,
    _seen: set[Path] | None = None,
) -> tuple[str | None, list[tuple[str, list[str], list[str]]]]:
    try:
        resolved_cfg = cfg_path.resolve()
    except OSError:
        return None, []
    seen = set(_seen) if _seen is not None else set()
    if resolved_cfg in seen or len(seen) >= 16:
        return None, []
    seen.add(resolved_cfg)

    try:
        data = json.loads(_strip_jsonc_comments(cfg_path.read_text(encoding="utf-8", errors="replace")))
    except (OSError, ValueError):
        return None, []
    if not isinstance(data, dict):
        return None, []

    effective_root = repo_root if repo_root is not None else _infer_repo_root(cfg_path, cfg_dir)

    # Trace relative `extends` chain (single string or TS 5.0+ array), with cycle protection.
    inherited_base: str | None = None
    inherited_entries: dict[str, tuple[list[str], list[str]]] = {}
    raw_extends = data.get("extends")
    ext_list: list[str] = []
    if isinstance(raw_extends, str):
        ext_list = [raw_extends]
    elif isinstance(raw_extends, list):
        ext_list = [item for item in raw_extends if isinstance(item, str)]

    for ext_spec in ext_list:
        parent_info = _resolve_tsconfig_extends(cfg_path, ext_spec, effective_root)
        if parent_info is None:
            continue
        parent_path, parent_dir = parent_info
        p_base, p_entries = _parse_tsconfig_file_raw(
            parent_path, parent_dir, repo_root=effective_root, _seen=seen
        )
        if p_base is not None:
            inherited_base = p_base
        for pat, p_resolved, p_raw in p_entries:
            inherited_entries[pat] = (p_resolved, p_raw)

    opts = data.get("compilerOptions") or {}
    if not isinstance(opts, dict):
        opts = {}

    raw_base_url = opts.get("baseUrl")
    own_base: str | None = None
    if isinstance(raw_base_url, str) and raw_base_url.strip():
        own_base = _normalize_repo_rel(cfg_dir, raw_base_url)

    resolved_base = own_base if own_base is not None else inherited_base

    # When a child declares `own_base`, re-anchor inherited `paths` against `own_base` first
    # while keeping parent-anchored targets as fallbacks (deduplicated).
    if own_base is not None and inherited_entries:
        reanchored: dict[str, tuple[list[str], list[str]]] = {}
        for pat, (p_resolved, p_raw) in inherited_entries.items():
            combined: list[str] = []
            for raw_t in p_raw:
                norm_child = _normalize_repo_rel(own_base, raw_t)
                if norm_child is not None and norm_child not in combined:
                    combined.append(norm_child)
            for fallback_t in p_resolved:
                if fallback_t not in combined:
                    combined.append(fallback_t)
            reanchored[pat] = (combined, p_raw)
        inherited_entries = reanchored

    raw_paths = opts.get("paths") or {}
    own_entries: dict[str, tuple[list[str], list[str]]] = {}
    if isinstance(raw_paths, dict):
        if own_base is not None:
            anchors = [own_base]
        elif inherited_base is not None and inherited_base != cfg_dir:
            anchors = [cfg_dir, inherited_base]
        else:
            anchors = [cfg_dir]
        for pat, targets in raw_paths.items():
            if not isinstance(targets, list):
                continue
            raw_list = [str(t) for t in targets]
            resolved_targets: list[str] = []
            for t_str in raw_list:
                for anchor in anchors:
                    norm_t = _normalize_repo_rel(anchor, t_str)
                    if norm_t is not None and norm_t not in resolved_targets:
                        resolved_targets.append(norm_t)
            if resolved_targets:
                own_entries[str(pat)] = (resolved_targets, raw_list)

    merged_entries: list[tuple[str, list[str], list[str]]] = [
        (pat, res_targets, raw_list) for pat, (res_targets, raw_list) in own_entries.items()
    ]
    for pat, (res_targets, raw_list) in inherited_entries.items():
        if pat not in own_entries:
            merged_entries.append((pat, res_targets, raw_list))
    return resolved_base, merged_entries


def _parse_tsconfig_file(
    cfg_path: Path,
    cfg_dir: str,
    *,
    repo_root: Path | None = None,
    _seen: set[Path] | None = None,
) -> tuple[str | None, list[tuple[str, list[str]]]]:
    resolved_base, entries = _parse_tsconfig_file_raw(
        cfg_path, cfg_dir, repo_root=repo_root, _seen=_seen
    )
    return resolved_base, [(pat, res_targets) for pat, res_targets, _ in entries]


def _extract_balanced_block(text: str, open_idx: int) -> str:
    opener = text[open_idx]
    closer = "}" if opener == "{" else "]"
    depth = 0
    quote: str | None = None
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in ('"', "'", "`"):
            quote = ch
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return text[open_idx : i + 1]
        i += 1
    return text[open_idx:]


def _extract_vite_target(expr: str) -> str | None:
    stripped = expr.strip()
    rm = _VITE_RESOLVE_CALL_RE.search(stripped)
    if rm:
        paren_idx = rm.end() - 1
        call_block = _extract_balanced_block(stripped, paren_idx)
        inner = call_block[1:-1] if call_block.endswith(")") else call_block[1:]
        args = _split_top_level_commas(inner)
        if len(args) >= 2:
            segs: list[str] = []
            for arg in args[1:]:
                sm = re.match(r"""^\s*["']([^"']+)["']\s*$""", arg)
                if sm:
                    segs.append(sm.group(1).strip())
                else:
                    segs = []
                    break
            if segs:
                return posixpath.join(*segs)
    for pat in _VITE_TARGET_PATTERNS:
        m = pat.search(stripped)
        if m:
            return m.group(1).strip()
    return None


def _split_top_level_commas(text: str) -> list[str]:
    """Split a JS object/array body on top-level commas (outside quotes and nested brackets/parens)."""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in ('"', "'", "`"):
            quote = ch
            buf.append(ch)
        elif ch in ("(", "[", "{"):
            depth += 1
            buf.append(ch)
        elif ch in (")", "]", "}"):
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            chunk = "".join(buf).strip()
            if chunk:
                parts.append(chunk)
            buf = []
        else:
            buf.append(ch)
        i += 1
    chunk = "".join(buf).strip()
    if chunk:
        parts.append(chunk)
    return parts


def _parse_vite_aliases(cfg_path: Path, cfg_dir: str) -> list[tuple[str, list[str]]]:
    """Statically parse common `resolve.alias` definitions in vite.config.* without executing JS."""
    try:
        raw = cfg_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    cleaned = _strip_js_comments_preserving_lines(raw)
    aliases: list[tuple[str, list[str]]] = []

    for match in _ALIAS_BLOCK_RE.finditer(cleaned):
        open_idx = match.start(1)
        block = _extract_balanced_block(cleaned, open_idx)
        if block.startswith("{"):
            inner = block[1:-1] if block.endswith("}") else block[1:]
            for entry in _split_top_level_commas(inner):
                km = _VITE_KEY_RE.match(entry)
                if not km:
                    continue
                key = (km.group(1) or km.group(2) or "").strip()
                target_rel = _extract_vite_target(km.group(3))
                if not key or not target_rel:
                    continue
                norm = _normalize_repo_rel(cfg_dir, target_rel)
                if norm is not None:
                    aliases.extend(_expand_alias_entry(key, norm))
        elif block.startswith("["):
            i = 1
            while i < len(block):
                brace = block.find("{", i)
                if brace == -1:
                    break
                obj = _extract_balanced_block(block, brace)
                i = brace + len(obj)
                inner_obj = obj[1:-1] if obj.endswith("}") else obj[1:]
                fields: dict[str, str] = {}
                for entry in _split_top_level_commas(inner_obj):
                    km = _VITE_KEY_RE.match(entry)
                    if km:
                        k = (km.group(1) or km.group(2) or "").strip()
                        fields[k] = km.group(3).strip()
                find_raw = fields.get("find", "")
                repl_raw = fields.get("replacement", "")
                find_m = re.match(r"""^["']([^"']+)["']$""", find_raw)
                if not find_m or not repl_raw:
                    continue
                target_rel = _extract_vite_target(repl_raw)
                if not target_rel:
                    continue
                norm = _normalize_repo_rel(cfg_dir, target_rel)
                if norm is not None:
                    aliases.extend(_expand_alias_entry(find_m.group(1).strip(), norm))
    return aliases


def _discover_js_configs(
    repo_root: Path, all_repo_files: list[str]
) -> dict[str, tuple[str | None, list[tuple[str, list[str]]]]]:
    """Auto-discover tsconfig/jsconfig/vite.config across arbitrary Monorepo directories."""
    by_dir: dict[str, set[str]] = {}
    config_names = set(_TSCONFIG_NAMES) | set(_VITE_CONFIG_NAMES)

    for rel in all_repo_files:
        posix = to_posix(rel)
        parts = posix.split("/")
        fname = parts[-1]
        if fname not in config_names:
            continue
        if any(seg in _JS_SKIP_DIRS for seg in parts[:-1]):
            continue
        cfg_dir = "/".join(parts[:-1])
        if (repo_root / posix).is_file():
            by_dir.setdefault(cfg_dir, set()).add(fname)

    for fname in config_names:
        if (repo_root / fname).is_file():
            by_dir.setdefault("", set()).add(fname)

    resolved: dict[str, tuple[str | None, list[tuple[str, list[str]]]]] = {}
    for cfg_dir, names in by_dir.items():
        base_url: str | None = None
        merged_aliases: list[tuple[str, list[str]]] = []
        base_dir_path = (repo_root / cfg_dir) if cfg_dir else repo_root

        for ts_name in _TSCONFIG_NAMES:
            if ts_name not in names:
                continue
            b_url, ts_aliases = _parse_tsconfig_file(
                base_dir_path / ts_name, cfg_dir, repo_root=repo_root
            )
            if b_url is not None and base_url is None:
                base_url = b_url
            for entry in ts_aliases:
                if entry not in merged_aliases:
                    merged_aliases.append(entry)

        for vite_name in _VITE_CONFIG_NAMES:
            if vite_name not in names:
                continue
            merged_aliases.extend(_parse_vite_aliases(base_dir_path / vite_name, cfg_dir))

        if base_url is not None or merged_aliases:
            resolved[cfg_dir] = (base_url, merged_aliases)
    return resolved


def _load_tsconfig_aliases(repo_root: Path) -> tuple[str, list[tuple[str, list[str]]]]:
    """Backward-compatible helper returning root tsconfig/jsconfig aliases."""
    configs = _discover_js_configs(repo_root, [])
    base_url, aliases = configs.get("", (None, []))
    return (base_url or "", aliases)


def _ancestor_dirs(rel_file: str) -> list[str]:
    """Return ancestor directories from nearest parent up to repo root `""`."""
    cur = posixpath.dirname(to_posix(rel_file))
    out: list[str] = []
    while True:
        out.append(cur)
        if not cur:
            break
        parent = posixpath.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return out


def _resolve_candidate_path(candidate: str, file_set: set[str]) -> str | None:
    norm = to_posix(posixpath.normpath(candidate))
    if norm.startswith("../") or norm == ".":
        return None
    if norm in file_set:
        return norm
    # Strip .js/.mjs extension TS ESM imports sometimes use for .ts files
    stem = norm
    for ext in (".js", ".jsx", ".mjs", ".cjs"):
        if norm.endswith(ext):
            stem = norm[: -len(ext)]
            break
    for ext in JS_TS_EXTENSIONS:
        if f"{stem}{ext}" in file_set:
            return f"{stem}{ext}"
        if f"{norm}{ext}" in file_set:
            return f"{norm}{ext}"
    for ext in JS_TS_EXTENSIONS:
        idx = f"{norm}/index{ext}"
        if idx in file_set:
            return idx
    return None


def _match_aliases(
    specifier: str,
    file_set: set[str],
    base_url: str,
    aliases: list[tuple[str, list[str]]],
) -> str | None:
    for pat, targets in aliases:
        if "*" in pat:
            prefix, suffix = pat.split("*", 1)
            if specifier.startswith(prefix) and specifier.endswith(suffix):
                mid = specifier[len(prefix) : len(specifier) - len(suffix) if suffix else None]
                for target in targets:
                    replaced = target.replace("*", mid)
                    joined = posixpath.join(base_url, replaced) if base_url else replaced
                    found = _resolve_candidate_path(joined, file_set)
                    if found:
                        return found
        elif specifier == pat:
            for target in targets:
                joined = posixpath.join(base_url, target) if base_url else target
                found = _resolve_candidate_path(joined, file_set)
                if found:
                    return found
    return None


def _resolve_specifier(
    source_file: str,
    specifier: str,
    file_set: set[str],
    dir_configs: dict[str, tuple[str | None, list[tuple[str, list[str]]]]],
    explicit_aliases: list[tuple[str, list[str]]] | None = None,
) -> str | None:
    if specifier.startswith("."):
        src_dir = posixpath.dirname(source_file)
        joined = posixpath.join(src_dir, specifier) if src_dir else specifier
        return _resolve_candidate_path(joined, file_set)

    # 1. Explicit architecture.yaml path_aliases (highest priority)
    if explicit_aliases:
        found = _match_aliases(specifier, file_set, "", explicit_aliases)
        if found:
            return found

    # 2. Nearest ancestor tsconfig/jsconfig/vite.config aliases + baseUrl
    for anc in _ancestor_dirs(source_file):
        cfg = dir_configs.get(anc)
        if not cfg:
            continue
        base_url, aliases = cfg
        found = _match_aliases(specifier, file_set, "", aliases)
        if found:
            return found
        if base_url is not None:
            cand = posixpath.join(base_url, specifier) if base_url else specifier
            found = _resolve_candidate_path(cand, file_set)
            if found:
                return found

    return None


def _find_depcruise_binary(repo_root: Path | None = None) -> str | None:
    """Resolve `depcruise` strictly from system PATH (never execute untrusted repo node_modules/.bin)."""
    _ = repo_root
    return shutil.which("depcruise")


def _find_nearest_tsconfig(repo_root: Path, rel_file: str, file_set: set[str]) -> str | None:
    """Return nearest ancestor tsconfig/jsconfig path (repo-relative POSIX) for `rel_file`."""
    for anc in _ancestor_dirs(rel_file):
        for cfg_name in _TSCONFIG_NAMES:
            cand = f"{anc}/{cfg_name}" if anc else cfg_name
            if cand in file_set or (repo_root / cand).is_file():
                return cand
    return None


def _try_dependency_cruiser(
    repo_root: Path,
    targets: list[str],
    file_set: set[str],
) -> AdapterScanResult | None:
    if not targets:
        return None
    binary = _find_depcruise_binary(repo_root)
    if not binary:
        return None

    grouped_targets: dict[str | None, list[str]] = {}
    for tgt in targets:
        ts_cfg = _find_nearest_tsconfig(repo_root, tgt, file_set)
        grouped_targets.setdefault(ts_cfg, []).append(tgt)

    edges: list[ImportEdge] = []
    seen_edges: set[tuple[str, str, str]] = set()
    used_tsconfigs: list[str] = []

    for ts_cfg, group_targets in grouped_targets.items():
        payload: dict[str, object] | None = None
        cmd = [binary, "--output-type", "json", "--no-config"]
        if ts_cfg:
            cmd.extend(["--ts-config", ts_cfg])
        cmd.extend(group_targets)
        try:
            res = subprocess.run(
                cmd,
                cwd=repo_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if res.returncode == 0 and res.stdout.strip():
                parsed = json.loads(res.stdout)
                if isinstance(parsed, dict):
                    payload = parsed
                    if ts_cfg:
                        used_tsconfigs.append(ts_cfg)
            elif ts_cfg:
                # Retry without --ts-config if external tsconfig extends cannot be resolved
                fallback_cmd = [binary, "--output-type", "json", "--no-config", *group_targets]
                res2 = subprocess.run(
                    fallback_cmd,
                    cwd=repo_root,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                if res2.returncode == 0 and res2.stdout.strip():
                    parsed2 = json.loads(res2.stdout)
                    if isinstance(parsed2, dict):
                        payload = parsed2
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None

        if payload is None:
            return None

        for mod in payload.get("modules", []) or []:
            if not isinstance(mod, dict):
                continue
            src = to_posix(str(mod.get("source", "")))
            if not src:
                continue
            for dep in mod.get("dependencies", []) or []:
                if not isinstance(dep, dict):
                    continue
                resolved = to_posix(str(dep.get("resolved", "")))
                raw_imp = str(dep.get("module", resolved))
                if resolved and resolved in file_set and resolved != src:
                    key = (src, resolved, raw_imp)
                    if key not in seen_edges:
                        seen_edges.add(key)
                        edges.append(
                            ImportEdge(
                                source_file=src,
                                target_file=resolved,
                                line=1,
                                raw_import=raw_imp,
                            )
                        )

    note = (
        f"Resolved TS/JS dependency graph via dependency-cruiser (--ts-config: {', '.join(sorted(set(used_tsconfigs)))})."
        if used_tsconfigs
        else "Resolved TS/JS dependency graph via dependency-cruiser."
    )
    return AdapterScanResult(
        adapter_name="js_ts",
        mode="tool",
        edges=edges,
        notes=[note],
    )


def _build_explicit_aliases(path_aliases: dict[str, str] | None) -> list[tuple[str, list[str]]]:
    if not path_aliases:
        return []
    out: list[tuple[str, list[str]]] = []
    for key, val in path_aliases.items():
        norm = _normalize_repo_rel("", val)
        if norm is not None:
            out.extend(_expand_alias_entry(key, norm))
    return out


class JsTsAdapter:
    """TS/JS/Vue/Svelte adapter: dependency-cruiser bridge + Monorepo static tsconfig/vite fallback."""

    name = "js_ts"
    extensions = JS_TS_EXTENSIONS
    supports_path_aliases = True

    def supports(self, files: list[str]) -> bool:
        return any(to_posix(f).endswith(JS_TS_EXTENSIONS) for f in files)

    def _scan_static(
        self,
        repo_root: Path,
        targets: list[str],
        file_set: set[str],
        dir_configs: dict[str, tuple[str | None, list[tuple[str, list[str]]]]],
        explicit_aliases: list[tuple[str, list[str]]],
    ) -> list[ImportEdge]:
        edges: list[ImportEdge] = []
        for rel in targets:
            full = repo_root / rel
            if not full.is_file():
                continue
            try:
                raw = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if rel.endswith(_SFC_EXTENSIONS):
                raw = _extract_sfc_scripts_preserving_lines(raw)
            cleaned = _strip_js_comments_preserving_lines(raw)
            seen_on_file: set[tuple[str, int]] = set()
            for pat in _IMPORT_PATTERNS:
                for match in pat.finditer(cleaned):
                    spec = match.group(1).strip()
                    if not spec:
                        continue
                    lineno = cleaned.count("\n", 0, match.start(1)) + 1
                    resolved = _resolve_specifier(rel, spec, file_set, dir_configs, explicit_aliases)
                    if resolved and resolved != rel and (resolved, lineno) not in seen_on_file:
                        seen_on_file.add((resolved, lineno))
                        edges.append(
                            ImportEdge(
                                source_file=rel,
                                target_file=resolved,
                                line=lineno,
                                raw_import=spec,
                            )
                        )
        return edges

    def extract_imports(
        self,
        repo_root: Path,
        target_files: list[str],
        all_repo_files: list[str],
        *,
        path_aliases: dict[str, str] | None = None,
    ) -> AdapterScanResult:
        js_targets = [to_posix(f) for f in target_files if to_posix(f).endswith(JS_TS_EXTENSIONS)]
        if not js_targets:
            return AdapterScanResult(adapter_name=self.name, mode="skipped")

        file_set = {to_posix(f) for f in all_repo_files}
        sfc_targets = [f for f in js_targets if f.endswith(_SFC_EXTENSIONS)]
        non_sfc_targets = [f for f in js_targets if not f.endswith(_SFC_EXTENSIONS)]

        tool_result = _try_dependency_cruiser(repo_root, non_sfc_targets, file_set)
        if tool_result is not None:
            if not sfc_targets:
                return tool_result
            dir_configs = _discover_js_configs(repo_root, all_repo_files)
            explicit_aliases = _build_explicit_aliases(path_aliases)
            sfc_edges = self._scan_static(repo_root, sfc_targets, file_set, dir_configs, explicit_aliases)
            return AdapterScanResult(
                adapter_name=self.name,
                mode="tool",
                edges=tool_result.edges + sfc_edges,
                notes=tool_result.notes + ["Scanned .vue/.svelte SFC <script> blocks statically."],
            )

        dir_configs = _discover_js_configs(repo_root, all_repo_files)
        explicit_aliases = _build_explicit_aliases(path_aliases)
        edges = self._scan_static(repo_root, js_targets, file_set, dir_configs, explicit_aliases)

        return AdapterScanResult(
            adapter_name=self.name,
            mode="fallback",
            edges=edges,
            notes=[
                "dependency-cruiser not detected; used static TS/JS/SFC import scanner "
                "(relative + nearest tsconfig/jsconfig/vite aliases). "
                "Dynamic/computed imports require dependency-cruiser."
            ],
        )
