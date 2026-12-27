#!/usr/bin/env sh
# Installed by veriloop init --with-hook
# Runs fast deterministic guardrails before pushing.

if command -v veriloop >/dev/null 2>&1; then
  veriloop check --fast
  exit $?
fi

echo "[veriloop] CLI not found on PATH; skipping pre-push check (fail-open)." >&2
exit 0
