"""Unified SARIF 2.1.0 serializer for deterministic guardrails and `aicr` reviews."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from veriloop import __version__
from veriloop.constants import PROFILE_REL_PATH
from veriloop.git_utils import to_posix

SARIF_SCHEMA_URL = "https://json.schemastore.org/sarif-2.1.0.json"
DEFAULT_INFORMATION_URI = "https://github.com/Run-0/veriloop"


@dataclass(frozen=True)
class SarifItem:
    """Normalized finding record serialized into a SARIF 2.1.0 result."""

    rule_id: str
    level: str  # "error" | "warning" | "note"
    message: str
    file: str
    start_line: int = 1
    end_line: int | None = None
    help_text: str | None = None
    properties: dict[str, Any] = field(default_factory=dict)


def resolve_sarif_uri(
    file_path: str,
    *,
    fallback_files: Sequence[str] = (),
    default_fallback: str = PROFILE_REL_PATH,
) -> str:
    """Resolve a GitHub Code Scanning-safe repository-relative artifact URI (never '.')."""
    normalized = to_posix(str(file_path or "").strip())
    if normalized and normalized != ".":
        return normalized
    for cand in fallback_files:
        cand_norm = to_posix(str(cand or "").strip())
        if cand_norm and cand_norm != ".":
            return cand_norm
    return to_posix(default_fallback)


def build_sarif_document(
    items: Iterable[SarifItem],
    *,
    tool_name: str = "veriloop",
    information_uri: str | None = DEFAULT_INFORMATION_URI,
    fallback_files: Sequence[str] = (),
) -> dict[str, Any]:
    """Serialize normalized `SarifItem` records into a valid SARIF 2.1.0 document."""
    rules_map: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []

    for item in items:
        if item.rule_id not in rules_map:
            rule_entry: dict[str, Any] = {
                "id": item.rule_id,
                "shortDescription": {"text": item.rule_id},
            }
            if item.help_text:
                rule_entry["help"] = {"text": item.help_text}
            rules_map[item.rule_id] = rule_entry

        sarif_level = item.level if item.level in ("error", "warning", "note") else "warning"
        start_line = max(1, int(item.start_line or 1))
        region: dict[str, Any] = {"startLine": start_line}
        if item.end_line is not None:
            region["endLine"] = max(start_line, int(item.end_line))

        artifact_uri = resolve_sarif_uri(item.file, fallback_files=fallback_files)
        result_entry: dict[str, Any] = {
            "ruleId": item.rule_id,
            "level": sarif_level,
            "message": {"text": item.message},
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": artifact_uri},
                        "region": region,
                    }
                }
            ],
        }
        if item.properties:
            result_entry["properties"] = dict(item.properties)
        results.append(result_entry)

    driver: dict[str, Any] = {
        "name": tool_name,
        "version": __version__,
    }
    if information_uri:
        driver["informationUri"] = information_uri
    driver["rules"] = list(rules_map.values())

    return {
        "$schema": SARIF_SCHEMA_URL,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": driver},
                "results": results,
            }
        ],
    }
