"""Gate 3: Blast radius, new third-party dependencies (7 manifests), and formatting noise."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

from veriloop.config import PolicyBundle, match_any_glob
from veriloop.gates.base import Finding, GateResult
from veriloop.git_utils import DiffFile, get_merge_base, read_file_at_ref, ref_exists

_DEP_MANIFEST_NAMES = {
    "package.json",
    "pyproject.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "Cargo.toml",
}


def _is_requirements_file(filename: str) -> bool:
    return filename.startswith("requirements") and filename.endswith(".txt")


def _extract_new_deps_package_json(repo_root: Path, diff_file: DiffFile, base_ref: str | None) -> list[str]:
    new_deps: list[str] = []
    full = repo_root / diff_file.path
    if not full.is_file():
        return new_deps
    try:
        curr = json.loads(full.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return new_deps

    base_data: dict[str, Any] = {}
    if base_ref and ref_exists(repo_root, base_ref):
        base_raw = read_file_at_ref(repo_root, base_ref, diff_file.path)
        if base_raw:
            try:
                parsed = json.loads(base_raw)
                if isinstance(parsed, dict):
                    base_data = parsed
            except ValueError:
                pass

    for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        curr_sec = curr.get(section) or {}
        base_sec = base_data.get(section) or {}
        if isinstance(curr_sec, dict) and isinstance(base_sec, dict):
            for pkg, ver in sorted(curr_sec.items()):
                if pkg not in base_sec:
                    new_deps.append(f"{pkg}@{ver} ({section})")
    return new_deps


def _normalize_pep503(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def _extract_pep508_name(spec: str) -> str:
    head = re.split(r"[\s\[<>=!~;@]", spec.strip(), maxsplit=1)[0]
    return _normalize_pep503(head) if head else ""


def _collect_pyproject_deps(data: dict[str, Any]) -> dict[str, str]:
    deps: dict[str, str] = {}
    project = data.get("project")
    if isinstance(project, dict):
        raw_deps = project.get("dependencies")
        if isinstance(raw_deps, list):
            for entry in raw_deps:
                if isinstance(entry, str):
                    pkg = _extract_pep508_name(entry)
                    if pkg:
                        deps.setdefault(pkg, f"{entry.strip()} (dependencies)")
        opt_deps = project.get("optional-dependencies")
        if isinstance(opt_deps, dict):
            for group_name, entries in sorted(opt_deps.items()):
                if isinstance(entries, list):
                    for entry in entries:
                        if isinstance(entry, str):
                            pkg = _extract_pep508_name(entry)
                            if pkg:
                                deps.setdefault(pkg, f"{entry.strip()} (optional-dependencies.{group_name})")

    dep_groups = data.get("dependency-groups")
    if isinstance(dep_groups, dict):
        for group_name, entries in sorted(dep_groups.items()):
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, str):
                        pkg = _extract_pep508_name(entry)
                        if pkg:
                            deps.setdefault(pkg, f"{entry.strip()} (dependency-groups.{group_name})")

    poetry = (data.get("tool") or {}).get("poetry") if isinstance(data.get("tool"), dict) else None
    if isinstance(poetry, dict):
        for sec_name in ("dependencies", "dev-dependencies"):
            sec = poetry.get(sec_name)
            if isinstance(sec, dict):
                for pkg_raw, ver in sorted(sec.items()):
                    pkg = _normalize_pep503(str(pkg_raw))
                    if pkg and pkg != "python":
                        ver_str = f"@{ver}" if isinstance(ver, str) else ""
                        deps.setdefault(pkg, f"{pkg_raw}{ver_str} (poetry.{sec_name})")
        groups = poetry.get("group")
        if isinstance(groups, dict):
            for grp_name, grp_cfg in sorted(groups.items()):
                sec = grp_cfg.get("dependencies") if isinstance(grp_cfg, dict) else None
                if isinstance(sec, dict):
                    for pkg_raw, ver in sorted(sec.items()):
                        pkg = _normalize_pep503(str(pkg_raw))
                        if pkg and pkg != "python":
                            ver_str = f"@{ver}" if isinstance(ver, str) else ""
                            deps.setdefault(pkg, f"{pkg_raw}{ver_str} (poetry.group.{grp_name})")
    return deps


def _strip_toml_comment(line: str) -> str:
    quote: str | None = None
    out: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote is not None:
            out.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                out.append(line[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "#":
            break
        out.append(ch)
        i += 1
    return "".join(out)


def _collect_pyproject_deps_from_text(text: str) -> dict[str, str]:
    """Pure-stdlib section-aware `pyproject.toml` dependency parser (Python 3.10 fallback)."""
    deps: dict[str, str] = {}
    section = ""
    active_list_label: str | None = None
    bracket_depth = 0

    def _consume_list_fragment(fragment: str, label: str) -> int:
        for m in re.finditer(r"""(?:"([^"]+)"|'([^']+)')""", fragment):
            raw_spec = (m.group(1) or m.group(2) or "").strip()
            pkg = _extract_pep508_name(raw_spec)
            if pkg:
                deps.setdefault(pkg, f"{raw_spec} ({label})")
        # Track bracket nesting outside quoted strings to know when the array closes
        depth_delta = 0
        q: str | None = None
        i = 0
        while i < len(fragment):
            ch = fragment[i]
            if q is not None:
                if ch == "\\" and q == '"' and i + 1 < len(fragment):
                    i += 2
                    continue
                if ch == q:
                    q = None
            elif ch in ('"', "'"):
                q = ch
            elif ch == "[":
                depth_delta += 1
            elif ch == "]":
                depth_delta -= 1
            i += 1
        return depth_delta

    for raw_line in text.splitlines():
        line = _strip_toml_comment(raw_line).strip()
        if not line:
            continue

        if active_list_label is not None:
            bracket_depth += _consume_list_fragment(line, active_list_label)
            if bracket_depth <= 0:
                active_list_label = None
                bracket_depth = 0
            continue

        sec_m = re.match(r"^\[([^\[\]]+)\]\s*$", line)
        if sec_m:
            section = sec_m.group(1).strip().strip('"').strip("'")
            continue

        if "=" not in line:
            continue
        key_raw, val_raw = line.split("=", 1)
        key = key_raw.strip().strip('"').strip("'")
        val = val_raw.strip()

        list_label: str | None = None
        if section == "project" and key == "dependencies":
            list_label = "dependencies"
        elif section == "project.optional-dependencies":
            list_label = f"optional-dependencies.{key}"
        elif section == "dependency-groups":
            list_label = f"dependency-groups.{key}"

        if list_label is not None and val.startswith("["):
            bracket_depth = _consume_list_fragment(val, list_label)
            if bracket_depth > 0:
                active_list_label = list_label
            else:
                bracket_depth = 0
            continue

        is_poetry_deps = section in ("tool.poetry.dependencies", "tool.poetry.dev-dependencies") or (
            section.startswith("tool.poetry.group.") and section.endswith(".dependencies")
        )
        if is_poetry_deps and key:
            pkg = _normalize_pep503(key)
            if pkg and pkg != "python":
                ver_m = re.match(r"""^["']([^"']+)["']$""", val)
                ver_str = f"@{ver_m.group(1)}" if ver_m else ""
                deps.setdefault(pkg, f"{key}{ver_str} ({section.removeprefix('tool.')})")

    return deps


def _parse_pyproject_deps(text: str) -> dict[str, str]:
    if tomllib is not None:
        try:
            parsed = tomllib.loads(text)
            if isinstance(parsed, dict):
                return _collect_pyproject_deps(parsed)
        except ValueError:
            pass
    return _collect_pyproject_deps_from_text(text)


def _extract_new_deps_pyproject_toml(
    repo_root: Path, diff_file: DiffFile, base_ref: str | None
) -> list[str]:
    full = repo_root / diff_file.path
    if not full.is_file():
        return []
    try:
        curr_text = full.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    curr_deps = _parse_pyproject_deps(curr_text)
    base_deps: dict[str, str] = {}
    if base_ref and ref_exists(repo_root, base_ref):
        base_raw = read_file_at_ref(repo_root, base_ref, diff_file.path)
        if base_raw:
            base_deps = _parse_pyproject_deps(base_raw)

    return [curr_deps[pkg] for pkg in sorted(curr_deps) if pkg not in base_deps]


_CARGO_DEP_SECTIONS = frozenset({"dependencies", "dev-dependencies", "build-dependencies"})


def _collect_cargo_deps_from_mapping(
    table: dict[str, Any], label: str, out: dict[str, str]
) -> None:
    for pkg_raw, val in sorted(table.items()):
        pkg = str(pkg_raw).strip()
        if not pkg:
            continue
        ver_str = ""
        if isinstance(val, str) and val.strip():
            ver_str = f"@{val.strip()}"
        elif isinstance(val, dict) and isinstance(val.get("version"), str) and val["version"].strip():
            ver_str = f"@{val['version'].strip()}"
        out.setdefault(pkg.lower(), f"{pkg}{ver_str} ({label})")


def _collect_cargo_deps(data: dict[str, Any]) -> dict[str, str]:
    deps: dict[str, str] = {}
    for sec in ("dependencies", "dev-dependencies", "build-dependencies"):
        tbl = data.get(sec)
        if isinstance(tbl, dict):
            _collect_cargo_deps_from_mapping(tbl, sec, deps)
    ws = data.get("workspace")
    if isinstance(ws, dict) and isinstance(ws.get("dependencies"), dict):
        _collect_cargo_deps_from_mapping(ws["dependencies"], "workspace.dependencies", deps)
    targets = data.get("target")
    if isinstance(targets, dict):
        for cfg_name, cfg_tbl in sorted(targets.items()):
            if not isinstance(cfg_tbl, dict):
                continue
            for sec in ("dependencies", "dev-dependencies", "build-dependencies"):
                sub = cfg_tbl.get(sec)
                if isinstance(sub, dict):
                    _collect_cargo_deps_from_mapping(sub, f"target.{cfg_name}.{sec}", deps)
    return deps


def _split_toml_header(header: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(header):
        ch = header[i]
        if quote is not None:
            if ch == "\\" and quote == '"' and i + 1 < len(header):
                buf.append(header[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
        elif ch in ('"', "'"):
            quote = ch
        elif ch == ".":
            tok = "".join(buf).strip()
            if tok:
                parts.append(tok)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tok = "".join(buf).strip()
    if tok:
        parts.append(tok)
    return parts


def _cargo_table_kind(parts: list[str]) -> tuple[str | None, str | None, str]:
    """Return `(kind, subtable_crate, label)` where kind is 'table' | 'crate' | None."""
    if not parts:
        return None, None, ""
    if len(parts) == 1 and parts[0] in _CARGO_DEP_SECTIONS:
        return "table", None, parts[0]
    if len(parts) == 2 and parts[0] in _CARGO_DEP_SECTIONS:
        return "crate", parts[1], parts[0]
    if parts[:2] == ["workspace", "dependencies"]:
        if len(parts) == 2:
            return "table", None, "workspace.dependencies"
        if len(parts) == 3:
            return "crate", parts[2], "workspace.dependencies"
    if len(parts) >= 3 and parts[0] == "target" and parts[2] in _CARGO_DEP_SECTIONS:
        lbl = f"target.{parts[1]}.{parts[2]}"
        if len(parts) == 3:
            return "table", None, lbl
        if len(parts) == 4:
            return "crate", parts[3], lbl
    return None, None, ""


def _toml_brace_delta(fragment: str) -> int:
    delta = 0
    quote: str | None = None
    i = 0
    while i < len(fragment):
        ch = fragment[i]
        if quote is not None:
            if ch == "\\" and quote == '"' and i + 1 < len(fragment):
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in ('"', "'"):
            quote = ch
        elif ch in ("{", "["):
            delta += 1
        elif ch in ("}", "]"):
            delta -= 1
        i += 1
    return delta


def _collect_cargo_deps_from_text(text: str) -> dict[str, str]:
    """Pure-stdlib section-aware `Cargo.toml` dependency parser (Python 3.10 fallback)."""
    deps: dict[str, str] = {}
    kind: str | None = None
    subtable_crate: str | None = None
    table_label = ""
    nested_depth = 0

    for raw_line in text.splitlines():
        line = _strip_toml_comment(raw_line).strip()
        if not line:
            continue
        if nested_depth > 0:
            nested_depth = max(0, nested_depth + _toml_brace_delta(line))
            continue

        if line.startswith("[["):
            kind, subtable_crate, table_label = None, None, ""
            continue
        sec_m = re.match(r"^\[([^\[\]]+)\]\s*$", line)
        if sec_m:
            parts = _split_toml_header(sec_m.group(1).strip())
            kind, subtable_crate, table_label = _cargo_table_kind(parts)
            if kind == "crate" and subtable_crate:
                deps.setdefault(subtable_crate.lower(), f"{subtable_crate} ({table_label})")
            continue

        if kind is None or "=" not in line:
            continue
        key_raw, val_raw = line.split("=", 1)
        key = key_raw.strip().strip('"').strip("'")
        val = val_raw.strip()
        nested_depth = max(0, _toml_brace_delta(val))

        if kind == "table" and key:
            ver_m = re.match(r"""^["']([^"']+)["']$""", val)
            if ver_m:
                ver_str = f"@{ver_m.group(1)}"
            else:
                iv = re.search(r"""\bversion\s*=\s*["']([^"']+)["']""", val)
                ver_str = f"@{iv.group(1)}" if iv else ""
            deps.setdefault(key.lower(), f"{key}{ver_str} ({table_label})")
        elif kind == "crate" and subtable_crate and key == "version":
            ver_m = re.match(r"""^["']([^"']+)["']$""", val)
            if ver_m:
                deps[subtable_crate.lower()] = f"{subtable_crate}@{ver_m.group(1)} ({table_label})"
    return deps


def _parse_cargo_deps(text: str) -> dict[str, str]:
    if tomllib is not None:
        try:
            parsed = tomllib.loads(text)
            if isinstance(parsed, dict):
                return _collect_cargo_deps(parsed)
        except ValueError:
            pass
    return _collect_cargo_deps_from_text(text)


def _extract_new_deps_cargo_toml(
    repo_root: Path, diff_file: DiffFile, base_ref: str | None
) -> list[str]:
    full = repo_root / diff_file.path
    if not full.is_file():
        return []
    try:
        curr_text = full.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    curr_deps = _parse_cargo_deps(curr_text)
    base_deps: dict[str, str] = {}
    if base_ref and ref_exists(repo_root, base_ref):
        base_raw = read_file_at_ref(repo_root, base_ref, diff_file.path)
        if base_raw:
            base_deps = _parse_cargo_deps(base_raw)
    return [curr_deps[pkg] for pkg in sorted(curr_deps) if pkg not in base_deps]


def _xml_local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _collect_pom_deps(text: str) -> dict[str, str] | None:
    """Parse Maven `pom.xml` `<dependencies>` and `<dependencyManagement>` (excludes plugins/exclusions)."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None

    dep_containers: list[ET.Element] = []

    def _collect_from_holder(holder: ET.Element) -> None:
        for child in holder:
            tag = _xml_local_tag(child.tag)
            if tag == "dependencies":
                dep_containers.append(child)
            elif tag == "dependencyManagement":
                for dm_child in child:
                    if _xml_local_tag(dm_child.tag) == "dependencies":
                        dep_containers.append(dm_child)

    _collect_from_holder(root)
    for child in root:
        if _xml_local_tag(child.tag) == "profiles":
            for profile in child:
                if _xml_local_tag(profile.tag) == "profile":
                    _collect_from_holder(profile)

    deps: dict[str, str] = {}
    for container in dep_containers:
        for dep in container:
            if _xml_local_tag(dep.tag) != "dependency":
                continue
            gid = ""
            aid = ""
            for field in dep:
                ftag = _xml_local_tag(field.tag)
                if ftag == "groupId" and field.text:
                    gid = field.text.strip()
                elif ftag == "artifactId" and field.text:
                    aid = field.text.strip()
            if aid:
                coord = f"{gid}:{aid}" if gid else aid
                deps.setdefault(coord, coord)
    return deps


def _extract_new_deps_pom_xml(
    repo_root: Path, diff_file: DiffFile, base_ref: str | None
) -> list[str]:
    full = repo_root / diff_file.path
    if not full.is_file():
        return []
    try:
        curr_text = full.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    curr_deps = _collect_pom_deps(curr_text)
    if curr_deps is None:
        # Malformed XML fallback to line diff
        deleted_text = "\n".join(line for _, line in diff_file.deleted_lines)
        added: list[str] = []
        for _, raw in diff_file.added_lines:
            m = re.search(r"<artifactId>([^<]+)</artifactId>", raw)
            if m and m.group(1) not in deleted_text:
                added.append(m.group(1).strip())
        return added

    base_deps: dict[str, str] = {}
    if base_ref and ref_exists(repo_root, base_ref):
        base_raw = read_file_at_ref(repo_root, base_ref, diff_file.path)
        if base_raw:
            parsed_base = _collect_pom_deps(base_raw)
            if parsed_base is not None:
                base_deps = parsed_base
    return [curr_deps[k] for k in sorted(curr_deps) if k not in base_deps]


def _extract_new_deps_from_diff(repo_root: Path, diff_file: DiffFile, base_ref: str | None) -> list[str]:
    name = Path(diff_file.path).name
    if name == "package.json":
        return _extract_new_deps_package_json(repo_root, diff_file, base_ref)
    if name == "pyproject.toml":
        return _extract_new_deps_pyproject_toml(repo_root, diff_file, base_ref)
    if name == "Cargo.toml":
        return _extract_new_deps_cargo_toml(repo_root, diff_file, base_ref)
    if name == "pom.xml":
        return _extract_new_deps_pom_xml(repo_root, diff_file, base_ref)

    deleted_text = "\n".join(line for _, line in diff_file.deleted_lines)
    added: list[str] = []

    if _is_requirements_file(name):
        deleted_req_pkgs: set[str] = set()
        for _, raw in diff_file.deleted_lines:
            dline = raw.strip().split("#", 1)[0].strip()
            if dline and not dline.startswith("-"):
                dpkg = _extract_pep508_name(dline)
                if dpkg:
                    deleted_req_pkgs.add(dpkg)
        for _, raw in diff_file.added_lines:
            line = raw.strip().split("#", 1)[0].strip()
            if not line or line.startswith("-"):
                continue
            pkg = _extract_pep508_name(line)
            if pkg and pkg not in deleted_req_pkgs:
                added.append(line)
    elif name == "go.mod":
        for _, raw in diff_file.added_lines:
            m = re.match(r"^\s*(?:require\s+)?([a-zA-Z0-9._-]+/[a-zA-Z0-9._/-]+)\s+(v[0-9][^\s]*)", raw)
            if m and m.group(1) not in deleted_text:
                added.append(f"{m.group(1)}@{m.group(2)}")
    elif name in ("build.gradle", "build.gradle.kts"):
        for _, raw in diff_file.added_lines:
            m = re.search(
                r"""\b(?:implementation|api|compileOnly|runtimeOnly|testImplementation)\s*\(?\s*["']([^"']+)["']""",
                raw,
            )
            if m and m.group(1) not in deleted_text:
                added.append(m.group(1).strip())
    return added


def _module_bucket(rel_path: str, policy: PolicyBundle) -> str:
    modules = (policy.architecture or {}).get("modules", []) or []
    for mod in modules:
        if isinstance(mod, dict) and match_any_glob(rel_path, [str(p) for p in mod.get("paths", [])]):
            return str(mod.get("name", "unknown"))
    parts = rel_path.split("/")
    return parts[0] if len(parts) > 1 else "(root)"


def _count_physical_lines_file(path: Path) -> int | None:
    try:
        if not path.is_file():
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:8192]:
        return None
    return len(raw.decode("utf-8", errors="replace").splitlines())


def _safe_pos_int(raw: object, default: int) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        val = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return val if val >= 1 else default


def run_gate3(
    repo_root: Path,
    policy: PolicyBundle,
    changes: list[DiffFile],
    *,
    base_ref: str | None = None,
) -> GateResult:
    """Execute Gate 3: Blast radius, new third-party dependencies, formatting noise, and file size ratchet."""
    gate_name = "gate-3-scope"
    scope_cfg = (policy.architecture or {}).get("scope_guard", {}) or {}
    max_files = _safe_pos_int(scope_cfg.get("max_files_changed_warn"), 20)
    max_lines = _safe_pos_int(scope_cfg.get("max_lines_changed_warn"), 800)
    max_modules = _safe_pos_int(scope_cfg.get("max_unrelated_modules_warn"), 3)
    raw_flag_deps = scope_cfg.get("flag_new_dependencies")
    flag_new_deps = True if raw_flag_deps is None else bool(raw_flag_deps)

    ratchet_cfg = scope_cfg.get("file_size_ratchet")
    ratchet_enabled = isinstance(ratchet_cfg, dict) and ratchet_cfg.get("enabled") is True
    ratchet_max_lines = 600
    ratchet_forbid_growth = True
    ratchet_level = "ERROR"
    ratchet_include: list[str] = []
    ratchet_exclude: list[str] = []
    diff_base: str | None = None
    if ratchet_enabled and isinstance(ratchet_cfg, dict):
        ratchet_max_lines = _safe_pos_int(ratchet_cfg.get("max_new_file_lines"), 600)
        raw_fg = ratchet_cfg.get("forbid_oversized_growth")
        ratchet_forbid_growth = True if raw_fg is None else bool(raw_fg)
        raw_lvl = str(ratchet_cfg.get("level") or "ERROR").upper().strip()
        ratchet_level = raw_lvl if raw_lvl in ("ERROR", "WARNING") else "ERROR"
        if isinstance(ratchet_cfg.get("include_globs"), list):
            ratchet_include = [str(g) for g in ratchet_cfg["include_globs"]]
        if isinstance(ratchet_cfg.get("exclude_globs"), list):
            ratchet_exclude = [str(g) for g in ratchet_cfg["exclude_globs"]]
        if base_ref and ref_exists(repo_root, base_ref):
            diff_base = get_merge_base(repo_root, base_ref, "HEAD") or base_ref

    findings: list[Finding] = []
    module_counts: Counter[str] = Counter()
    total_added = 0
    total_deleted = 0
    new_deps_all: list[tuple[str, str]] = []
    formatting_files: list[str] = []

    for diff_file in changes:
        total_added += len(diff_file.added_lines)
        total_deleted += len(diff_file.deleted_lines)
        module_counts[_module_bucket(diff_file.path, policy)] += 1

        # New dependency detection
        fname = Path(diff_file.path).name
        if flag_new_deps and (fname in _DEP_MANIFEST_NAMES or _is_requirements_file(fname)):
            for dep in _extract_new_deps_from_diff(repo_root, diff_file, base_ref):
                new_deps_all.append((diff_file.path, dep))

        # Formatting-only noise detection
        if diff_file.status == "M" and (len(diff_file.added_lines) + len(diff_file.deleted_lines)) >= 6:
            del_norm = [txt.strip() for _, txt in diff_file.deleted_lines if txt.strip()]
            add_norm = [txt.strip() for _, txt in diff_file.added_lines if txt.strip()]
            if del_norm and del_norm == add_norm:
                formatting_files.append(diff_file.path)

        # Opt-in incremental physical-line file size ratchet
        if ratchet_enabled and not diff_file.is_deleted:
            in_scope = (not ratchet_include or match_any_glob(diff_file.path, ratchet_include)) and (
                not ratchet_exclude or not match_any_glob(diff_file.path, ratchet_exclude)
            )
            if in_scope:
                cur_lines = _count_physical_lines_file(repo_root / diff_file.path)
                if cur_lines is not None and cur_lines > ratchet_max_lines:
                    owners = policy.resolve_owners(diff_file.path)
                    if diff_file.status in ("A", "?"):
                        findings.append(
                            Finding(
                                gate=gate_name,
                                rule_id="scope:new-file-too-large",
                                level=ratchet_level,
                                file=diff_file.path,
                                line=1,
                                message=(
                                    f"New file '{diff_file.path}' has {cur_lines} lines "
                                    f"(limit: {ratchet_max_lines})."
                                ),
                                remediation_hint=(
                                    f"Split '{diff_file.path}' into smaller cohesive modules under "
                                    f"{ratchet_max_lines} lines."
                                ),
                                related_docs=[".veriloop/arch/architecture.yaml"],
                                escalate_to_signoff=(ratchet_level == "WARNING"),
                                owners=owners,
                                metadata={"lines": cur_lines, "limit": ratchet_max_lines},
                            )
                        )
                    elif diff_file.status in ("M", "R") and ratchet_forbid_growth and diff_base:
                        lookup_path = (
                            diff_file.old_path
                            if (diff_file.status == "R" and diff_file.old_path)
                            else diff_file.path
                        )
                        base_text = read_file_at_ref(repo_root, diff_base, lookup_path)
                        base_lines = len(base_text.splitlines()) if base_text is not None else None
                        if base_lines is not None and cur_lines > base_lines:
                            findings.append(
                                Finding(
                                    gate=gate_name,
                                    rule_id="scope:oversized-file-grew",
                                    level=ratchet_level,
                                    file=diff_file.path,
                                    line=1,
                                    message=(
                                        f"File '{diff_file.path}' grew from {base_lines} to {cur_lines} lines "
                                        f"(ratchet limit: {ratchet_max_lines})."
                                    ),
                                    remediation_hint=(
                                        f"Extract new or refactored logic from '{diff_file.path}' into a separate "
                                        f"module instead of growing it beyond {base_lines} lines."
                                    ),
                                    related_docs=[".veriloop/arch/architecture.yaml"],
                                    escalate_to_signoff=(ratchet_level == "WARNING"),
                                    owners=owners,
                                    metadata={
                                        "base_lines": base_lines,
                                        "current_lines": cur_lines,
                                        "limit": ratchet_max_lines,
                                    },
                                )
                            )

    total_lines = total_added + total_deleted
    if len(changes) > max_files:
        findings.append(
            Finding(
                gate=gate_name,
                rule_id="scope:blast-radius-files",
                level="WARNING",
                file=".",
                line=1,
                message=f"Change touches {len(changes)} files (warning threshold: {max_files}).",
                remediation_hint="Split unrelated refactors into separate focused commits/PRs or confirm during sign-off.",
                escalate_to_signoff=True,
                metadata={"module_heatmap": dict(module_counts)},
            )
        )

    if total_lines > max_lines:
        findings.append(
            Finding(
                gate=gate_name,
                rule_id="scope:blast-radius-lines",
                level="WARNING",
                file=".",
                line=1,
                message=(
                    f"Change size is {total_lines} lines (+{total_added}/-{total_deleted}; "
                    f"warning threshold: {max_lines})."
                ),
                remediation_hint="Keep tasks scoped cleanly; confirm large diffs explicitly in sign-off.",
                escalate_to_signoff=True,
            )
        )

    if len(module_counts) > max_modules:
        findings.append(
            Finding(
                gate=gate_name,
                rule_id="scope:cross-module-spread",
                level="WARNING",
                file=".",
                line=1,
                message=(
                    f"Changes span {len(module_counts)} distinct modules/areas "
                    f"({', '.join(sorted(module_counts))}; threshold: {max_modules})."
                ),
                remediation_hint="Verify no unrelated modules were refactored outside the task scope.",
                escalate_to_signoff=True,
                metadata={"module_heatmap": dict(module_counts)},
            )
        )

    if new_deps_all:
        by_manifest: dict[str, list[str]] = {}
        for mf, dep in new_deps_all:
            by_manifest.setdefault(mf, []).append(dep)
        for mf, deps in sorted(by_manifest.items()):
            findings.append(
                Finding(
                    gate=gate_name,
                    rule_id="scope:new-dependencies",
                    level="WARNING",
                    file=mf,
                    line=1,
                    message=f"New third-party dependencies added in '{mf}': {', '.join(deps)}.",
                    remediation_hint=(
                        "Confirm every newly added dependency is vetted, necessary, and approved during sign-off."
                    ),
                    escalate_to_signoff=True,
                    owners=policy.resolve_owners(mf),
                    metadata={"dependencies": deps},
                )
            )

    for fmt_file in formatting_files:
        findings.append(
            Finding(
                gate=gate_name,
                rule_id="scope:formatting-only-churn",
                level="WARNING",
                file=fmt_file,
                line=1,
                message=f"'{fmt_file}' appears to contain whitespace/formatting-only churn.",
                remediation_hint="Revert formatting-only edits on unrelated files to keep diff noise low and preserve git blame.",
                escalate_to_signoff=True,
            )
        )

    errors = sum(1 for f in findings if f.level == "ERROR")
    warnings = sum(1 for f in findings if f.level == "WARNING")
    status = "fail" if errors else ("warn" if warnings else "pass")
    return GateResult(
        gate=gate_name,
        status=status,
        findings=findings,
        summary=(
            f"{len(changes)} file(s), +{total_added}/-{total_deleted} lines, "
            f"{len(module_counts)} module(s), {len(new_deps_all)} new dep(s)."
        ),
        metadata={
            "files_changed": len(changes),
            "lines_added": total_added,
            "lines_deleted": total_deleted,
            "module_heatmap": dict(module_counts),
            "new_dependencies": [{"manifest": m, "package": d} for m, d in new_deps_all],
        },
    )
