"""Gate 3: Blast radius, new third-party dependencies (7 manifests), and formatting noise."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

from veriloop.config import PolicyBundle, match_any_glob
from veriloop.gates.base import Finding, GateResult
from veriloop.git_utils import DiffFile, read_file_at_ref, ref_exists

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


def _extract_new_deps_from_diff(repo_root: Path, diff_file: DiffFile, base_ref: str | None) -> list[str]:
    name = Path(diff_file.path).name
    if name == "package.json":
        return _extract_new_deps_package_json(repo_root, diff_file, base_ref)
    if name == "pyproject.toml":
        return _extract_new_deps_pyproject_toml(repo_root, diff_file, base_ref)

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
    elif name == "pom.xml":
        for _, raw in diff_file.added_lines:
            m = re.search(r"<artifactId>([^<]+)</artifactId>", raw)
            if m and m.group(1) not in deleted_text:
                added.append(m.group(1).strip())
    elif name in ("build.gradle", "build.gradle.kts"):
        for _, raw in diff_file.added_lines:
            m = re.search(
                r"""\b(?:implementation|api|compileOnly|runtimeOnly|testImplementation)\s*\(?\s*["']([^"']+)["']""",
                raw,
            )
            if m and m.group(1) not in deleted_text:
                added.append(m.group(1).strip())
    elif name == "Cargo.toml":
        for _, raw in diff_file.added_lines:
            m = re.match(r"""^\s*([A-Za-z0-9_-]+)\s*=\s*(?:["']([^"']+)["']|\{)""", raw)
            if m and m.group(1) not in ("name", "version", "edition", "license", "description", "readme"):
                if m.group(1) not in deleted_text:
                    ver = f"@{m.group(2)}" if m.group(2) else ""
                    added.append(f"{m.group(1)}{ver}")
    return added


def _module_bucket(rel_path: str, policy: PolicyBundle) -> str:
    modules = (policy.architecture or {}).get("modules", []) or []
    for mod in modules:
        if isinstance(mod, dict) and match_any_glob(rel_path, [str(p) for p in mod.get("paths", [])]):
            return str(mod.get("name", "unknown"))
    parts = rel_path.split("/")
    return parts[0] if len(parts) > 1 else "(root)"


def run_gate3(
    repo_root: Path,
    policy: PolicyBundle,
    changes: list[DiffFile],
    *,
    base_ref: str | None = None,
) -> GateResult:
    """Execute Gate 3: Blast radius, new third-party dependencies, and whitespace-only churn."""
    gate_name = "gate-3-scope"
    scope_cfg = (policy.architecture or {}).get("scope_guard", {}) or {}
    max_files = int(scope_cfg.get("max_files_changed_warn", 20))
    max_lines = int(scope_cfg.get("max_lines_changed_warn", 800))
    max_modules = int(scope_cfg.get("max_unrelated_modules_warn", 3))
    flag_new_deps = bool(scope_cfg.get("flag_new_dependencies", True))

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

    status = "warn" if findings else "pass"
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
