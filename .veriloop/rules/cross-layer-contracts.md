# Cross-Layer Contracts (veriloop self-check)

## Antigravity `hooks.json` <-> `src/veriloop/hooks_cmd.py`
- `SessionStart` MUST emit `{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}` (strict camelCase protojson).
- `PreToolUse` MUST emit `{"decision": "allow" | "ask" | "deny", "reason": "..."}`.
- `hooks_cmd.py` MUST NOT import `yaml` or third-party modules.
