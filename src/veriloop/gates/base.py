"""Core data models, SARIF 2.1.0 serializer, and terminal formatting for Gates."""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass, field
from typing import Any

from veriloop import __version__


@dataclass
class Finding:
    """Single deterministic guardrail violation or warning with Agent remediation hint."""

    gate: str
    rule_id: str
    level: str  # "ERROR" | "WARNING" | "INFO"
    file: str
    line: int
    message: str
    remediation_hint: str
    related_docs: list[str] = field(default_factory=list)
    escalate_to_signoff: bool = False
    owners: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GateResult:
    """Result summary for a single guardrail gate."""

    gate: str
    status: str  # "pass" | "warn" | "fail" | "skipped"
    findings: list[Finding] = field(default_factory=list)
    summary: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.level == "ERROR")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.level == "WARNING")

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate": self.gate,
            "status": self.status,
            "summary": self.summary,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "metadata": self.metadata,
            "findings": [f.to_dict() for f in self.findings],
        }


@dataclass
class CheckReport:
    """Aggregated report produced by `veriloop check`."""

    tier: str
    mode: str  # "fast" | "full"
    base_ref: str | None
    base_sha: str | None
    policy_source: str
    policy_modified_in_diff: list[str]
    changed_files: list[str]
    gates: list[GateResult]
    contract_pairs: list[dict[str, Any]] = field(default_factory=list)
    test_run_summary: dict[str, Any] | None = None
    generated_at: str = field(
        default_factory=lambda: dt.datetime.now(dt.timezone.utc).isoformat()
    )

    @property
    def all_findings(self) -> list[Finding]:
        items: list[Finding] = []
        for gate in self.gates:
            items.extend(gate.findings)
        return items

    @property
    def error_count(self) -> int:
        return sum(g.error_count for g in self.gates)

    @property
    def warning_count(self) -> int:
        return sum(g.warning_count for g in self.gates)

    @property
    def exit_code(self) -> int:
        if self.error_count > 0:
            return 1
        if self.test_run_summary and int(self.test_run_summary.get("exit_code", 0)) != 0:
            return 1
        return 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "tool": "veriloop",
            "tool_version": __version__,
            "generated_at": self.generated_at,
            "tier": self.tier,
            "mode": self.mode,
            "base_ref": self.base_ref,
            "base_sha": self.base_sha,
            "policy_source": self.policy_source,
            "policy_modified_in_diff": self.policy_modified_in_diff,
            "changed_files": self.changed_files,
            "summary": {
                "errors": self.error_count,
                "warnings": self.warning_count,
                "exit_code": self.exit_code,
            },
            "contract_pairs": self.contract_pairs,
            "test_run_summary": self.test_run_summary,
            "gates": [g.to_dict() for g in self.gates],
        }

    def to_sarif(self) -> dict[str, Any]:
        """Serialize findings to valid SARIF 2.1.0."""
        rules_map: dict[str, dict[str, Any]] = {}
        results: list[dict[str, Any]] = []

        for finding in self.all_findings:
            if finding.rule_id not in rules_map:
                rules_map[finding.rule_id] = {
                    "id": finding.rule_id,
                    "shortDescription": {"text": finding.rule_id},
                    "help": {"text": finding.remediation_hint},
                }
            sarif_level = "error" if finding.level == "ERROR" else ("warning" if finding.level == "WARNING" else "note")
            loc_file = (finding.file or "").strip()
            if not loc_file or loc_file == ".":
                fallback_changed = next((p for p in self.changed_files if p and p != "."), None)
                loc_file = fallback_changed or ".veriloop/profile.yaml"
            line_num = max(1, int(finding.line or 1))
            results.append(
                {
                    "ruleId": finding.rule_id,
                    "level": sarif_level,
                    "message": {
                        "text": f"{finding.message}\nRemediation: {finding.remediation_hint}"
                    },
                    "locations": [
                        {
                            "physicalLocation": {
                                "artifactLocation": {"uri": loc_file},
                                "region": {"startLine": line_num},
                            }
                        }
                    ],
                    "properties": {
                        "gate": finding.gate,
                        "escalate_to_signoff": finding.escalate_to_signoff,
                        "owners": finding.owners,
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
                            "name": "veriloop",
                            "version": __version__,
                            "informationUri": "https://github.com/Run-0/veriloop",
                            "rules": list(rules_map.values()),
                        }
                    },
                    "results": results,
                }
            ],
        }

    def format_terminal(self) -> str:
        lines: list[str] = [
            f"veriloop check ({self.mode}) | tier={self.tier} | policy={self.policy_source} | changed={len(self.changed_files)} file(s)"
        ]
        if self.policy_modified_in_diff:
            lines.append(
                "WARNING [SEC-1]: Policy file modified in current diff "
                f"({', '.join(self.policy_modified_in_diff)}); review executed against base policy."
            )
        lines.append("-" * 72)
        for gate in self.gates:
            tag = gate.status.upper().ljust(7)
            lines.append(f"[{tag}] {gate.gate}: {gate.summary}")
            for finding in gate.findings:
                loc = f"{finding.file}:{finding.line}" if finding.line else finding.file
                owner_str = f" owners={','.join(finding.owners)}" if finding.owners else ""
                lines.append(f"  - [{finding.level}] {finding.rule_id} @ {loc}{owner_str}")
                lines.append(f"      {finding.message}")
                lines.append(f"      Hint: {finding.remediation_hint}")
        if self.test_run_summary:
            t_status = "PASS" if self.test_run_summary.get("exit_code") == 0 else "FAIL"
            lines.append(
                f"[TEST   ] {t_status} ({self.test_run_summary.get('duration_sec', 0)}s): "
                f"{self.test_run_summary.get('command', '')}"
            )
        lines.append("-" * 72)
        lines.append(
            f"Result: {self.error_count} error(s), {self.warning_count} warning(s) | exit_code={self.exit_code}"
        )
        return "\n".join(lines)
